"""Built-in event sinks — the session artifacts built on the event seam.

`TraceSink` writes `events.jsonl` (the timeline: every event, slim lines).
`RunLogSink` writes `runs.jsonl` + `blobs/` (one record per run: the agent
fingerprint — model, backend, tool schemas, stable system prompt — plus the
run's outcome). `CallLogSink` writes `calls.jsonl` (one record per LLM call:
only what varies per call — the projection recipe, injected blocks, the
assembled hash) and interns any messages the projection rewrote into the same
`blobs/`. Call records join to their run record on `run_id`.

Run-level facts live on the run record, not repeated per call — the record
tree (run → call) mirrors the span tree an OTel exporter builds. See
[.claude/specifications/run-scoped-audit-record.md](../.claude/specifications/run-scoped-audit-record.md).

Each sink writes to one scope's `Recording`, so the same sinks record to
files or to a database. Sinks are best-effort: a failed write warns and is
dropped — the run continues, the trail degrades. The emitter catches
anything that still escapes. Nothing here is ever read back into a model
request.

See
[.claude/specifications/observability.md](../.claude/specifications/observability.md).
"""

import logging
from dataclasses import asdict

from ..events import (
    CallRequest,
    Envelope,
    EventType,
    ProjectionEntry,
    RunEnd,
    RunStart,
)
from ..llm.types import Message
from .storage import Log, Recording

logger = logging.getLogger(__name__)

# v3: `projected` is a recipe — stored ranges *and* by-value blob refs for
# messages a rewriting projection invented. v2 records (ranges, or null for a
# rewrite it could not express) still read correctly: an array entry is a
# range, an object is a blob ref, so the grammar needs no version branch.
_CALL_RECORD_VERSION = 3
_RUN_RECORD_VERSION = 1

# Fields owned by the audit artifacts — never written to the trace.
_AUDIT_ONLY: dict[EventType, set[str]] = {
    # System prompt and tool schemas are run-level facts captured by
    # RunLogSink; the trace records the run happened, not its inputs.
    EventType.RUN_START: {"tools_json", "system_prompt"},
    EventType.CALL_REQUEST: {
        "injected_run",
        "injected_call",
        "projected",
    },
}


class TraceSink:
    """Writes every envelope as one line of `events.jsonl` — the timeline."""

    def __init__(self, recording: Recording) -> None:
        self._recording = recording

    def handle(self, env: Envelope) -> None:
        drop = _AUDIT_ONLY.get(env.event.type, set())
        payload = {k: v for k, v in asdict(env.event).items() if k not in drop}
        self._recording.append(
            Log.EVENTS,
            {
                "v": env.v,
                "ts": env.ts,
                "type": env.event.type,
                "run_id": env.run_id,
                "call_id": env.call_id,
                "payload": payload,
            },
        )


class RunLogSink:
    """Writes run records to `runs.jsonl` in two phases, span-style.

    A run's *identity* — model, backend, tool schemas, stable system prompt —
    is written the moment the run opens (`run.start`), exactly as an OTel span
    attaches its attributes at open. The *outcome* — status, call count,
    duration — is appended when the run closes (`run.end`). Two rows per run,
    joined by `run_id`; the reader merges identity forward and lets the close
    row's status supersede.

    Writing identity at open (not close) is what keeps a crashed or in-flight
    run reconstructible: its system prompt and tool schemas are already on disk
    when `run.start` fires, so a run that never reaches `run.end` still yields
    a byte-exact reconstruction of every call it made — it just reads as
    `status: "running"`.

    The tool schemas and system prompt are blob-interned once, at the open row.
    """

    def __init__(self, recording: Recording) -> None:
        self._recording = recording

    def handle(self, env: Envelope) -> None:
        if isinstance(env.event, RunStart):
            self._append_open(env, env.event)
        elif isinstance(env.event, RunEnd):
            self._append_close(env, env.event)

    def _append_open(self, env: Envelope, e: RunStart) -> None:
        self._recording.append(
            Log.RUNS,
            {
                "v": _RUN_RECORD_VERSION,
                "run_id": env.run_id,
                "phase": "open",
                "ts_start": env.ts,
                "model": e.model,
                "backend": e.backend,
                "tools": self._recording.put_blob(e.tools_json),
                "system_prompt": (
                    self._recording.put_blob(e.system_prompt)
                    if e.system_prompt is not None
                    else None
                ),
                "status": "running",
            },
        )

    def _append_close(self, env: Envelope, e: RunEnd) -> None:
        self._recording.append(
            Log.RUNS,
            {
                "v": _RUN_RECORD_VERSION,
                "run_id": env.run_id,
                "phase": "close",
                "ts_end": env.ts,
                "status": e.status,
                "calls": e.calls,
                "duration_ms": e.duration_ms,
            },
        )


class CallLogSink:
    """Writes one audit record per LLM call — only what varies per call.

    Subscribes to `call.request`. Run-level facts (model, backend, tool
    schemas, system prompt) are not repeated here — they live on the run's
    `runs.jsonl` record, joined by `run_id`. This record carries the
    projection recipe, the injected live blocks, and the assembled hash:
    everything needed to reconstruct the call *given its run record*.

    Rewritten messages are blob-interned here, exactly as `RunLogSink` interns
    the system prompt and tool schemas: the event carries them by value (sinks
    own all I/O, so emission stays side-effect-free), and this writes them into
    the shared `blobs/` store, leaving a ref on disk. Content addressing makes
    the common case cheap — a message elided identically across ten calls is
    one blob and ten refs.
    """

    def __init__(self, recording: Recording) -> None:
        self._recording = recording

    def handle(self, env: Envelope) -> None:
        if not isinstance(env.event, CallRequest):
            return
        e = env.event
        self._recording.append(
            Log.CALLS,
            {
                "v": _CALL_RECORD_VERSION,
                "call_id": env.call_id,
                "run_id": env.run_id,
                "ts": env.ts,
                "projected": [self._entry(x) for x in e.projected],
                "store_len": e.store_len,
                "injected": {
                    "run": asdict(e.injected_run) if e.injected_run else None,
                    "call": asdict(e.injected_call) if e.injected_call else None,
                },
                "assembled_sha256": e.assembled_sha256,
            },
        )

    def _entry(self, entry: ProjectionEntry) -> list[int] | dict[str, str]:
        """One recipe entry as it lands on disk: a stored range by reference,
        or a message the model saw but the store never held, by blob ref.

        The two forms are distinguishable without a version branch — an array
        is a range, an object is a blob — which is why the v2 grammar (ranges
        only) reads correctly under v3's reader.
        """
        if isinstance(entry, Message):
            # The same canonical serialization hash_messages() consumes, so
            # the replayed bytes hash to the recorded assembled_sha256.
            return {"blob": self._recording.put_blob(entry.model_dump_json())}
        return list(entry)

"""Request/response Pydantic models for the API."""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..config import Backend
from ..llm.types import ReasoningEffort
from ..sessions import PendingItem

# --- Requests ---


class CreateSessionRequest(BaseModel):
    agent: str | None = Field(
        default=None,
        description=(
            "Registered agent name to bind the session to. Optional when "
            "exactly one agent is registered."
        ),
    )
    variables: dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "Values for the agent's prompt template, such as the user's plan "
            "or language. Saved with the session; the prompt is rendered "
            "with them."
        ),
    )


class AttachmentContent(BaseModel):
    """A base64-encoded file attachment (image or PDF)."""

    data: str = Field(description="Base64 data URI (e.g. 'data:image/png;base64,...').")
    mime_type: str = Field(
        description="MIME type of the attachment (e.g. 'image/png', 'application/pdf')."
    )
    detail: Literal["auto", "low", "high"] | None = Field(
        default=None,
        description="Vision detail level hint (applicable to images).",
    )


class SendMessageRequest(BaseModel):
    message: str = Field(description="The user message to send to the agent.")
    attachments: list[AttachmentContent] | None = Field(
        default=None,
        description="Optional file attachments (images, PDFs) as base64 data URIs.",
    )
    reasoning: bool = Field(
        default=True,
        description="Whether to request a reasoning/thinking trace for the "
        "run this message starts. Ignored when the agent has no reasoning "
        "config, or when the message joins a run already going.",
    )
    effort: ReasoningEffort | None = Field(
        default=None,
        description="Reasoning effort level for the run this message starts "
        "(none|minimal|low|medium|high|xhigh). Ignored when reasoning=false.",
    )
    dedupe_key: str | None = Field(
        default=None,
        description="Send the same key twice and the message is queued once; "
        "the repeat returns the first item_id.",
    )
    backend: Backend | None = Field(
        default=None,
        description="With model: switch the session to this backend, one of "
        "GET /config's backends. Applies from the run this message starts, "
        "or from the next run when it joins one already going.",
    )
    model: str | None = Field(
        default=None,
        description="With backend: the model to switch the session to.",
    )

    @model_validator(mode="after")
    def _backend_with_model(self) -> "SendMessageRequest":
        if (self.backend is None) != (self.model is None):
            raise ValueError("backend and model go together")
        return self


class SessionDefaultRequest(BaseModel):
    backend: Backend = Field(description="One of GET /config's backends.")
    model: str = Field(min_length=1)


class LocalServerRequest(BaseModel):
    base_url: str = Field(
        description="The server's OpenAI-compatible root, such as "
        "http://localhost:11434/v1 for Ollama."
    )
    api_key: str | None = Field(
        default=None,
        description="For servers that need one. Null keeps the saved key; an "
        "empty string removes it.",
    )

    @model_validator(mode="after")
    def _http_url(self) -> "LocalServerRequest":
        self.base_url = self.base_url.strip().rstrip("/")
        if not self.base_url.startswith(("http://", "https://")):
            raise ValueError("base_url must start with http:// or https://")
        return self


# --- Responses ---


class LocalServerInfo(BaseModel):
    """The local server the `localhost` backend talks to. The key itself is
    never sent back."""

    base_url: str
    has_api_key: bool


class LocalServerSaved(LocalServerInfo):
    models: list[str] = Field(description="What the server said it serves.")


class MCPServerEntry(BaseModel):
    """One server in the standard mcpServers format: a command to run
    (stdio) or a URL (streamable HTTP). String values may reference
    environment variables as ${VAR}."""

    model_config = ConfigDict(extra="forbid")

    command: str | None = None
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    url: str | None = None
    headers: dict[str, str] = Field(default_factory=dict)
    require_permission: bool = Field(
        default=True, description="Ask before running the server's tools."
    )

    @model_validator(mode="after")
    def _one_transport(self) -> "MCPServerEntry":
        if (self.command is None) == (self.url is None):
            raise ValueError("give exactly one of command (stdio) or url (HTTP)")
        if self.command is not None and (self.url or self.headers):
            raise ValueError("headers go with url, not command")
        if self.url is not None and (self.args or self.env):
            raise ValueError("args and env go with command, not url")
        return self

    def saved(self) -> dict:
        """The entry as saved: only what was given."""
        return self.model_dump(exclude_defaults=True)


class MCPServerInfo(BaseModel):
    """A server's status in this process. Env and header values are never
    sent back."""

    name: str
    transport: Literal["stdio", "http"]
    target: str = Field(description="The command line it runs, or its URL.")
    connected: bool
    error: str | None
    tools: list[str]
    left_out: list[str] = Field(
        description="Its tools no agent got, because the agent has its own "
        "tool of that name."
    )


class MCPServerList(BaseModel):
    available: bool = Field(
        description="False when the server was installed without the mcp extra."
    )
    servers: list[MCPServerInfo]


class SessionDefault(BaseModel):
    """The model an agent's new sessions start on."""

    backend: str
    model: str
    saved: bool = Field(
        description="True when set from Settings; false when it is the "
        "agent's own LLM, as built in code."
    )


class AgentInfo(BaseModel):
    """One registered agent, as shown to clients."""

    name: str
    display_name: str
    model: str = Field(description="The agent's own LLM, as built in code.")
    backend: str
    tools: list[str]
    session_default: SessionDefault
    compacts: bool = Field(
        description="Whether the agent's sessions compact (its Context is a "
        "CompactingContext), so POST /sessions/{id}/compact does something."
    )


class ConfigResponse(BaseModel):
    """Server facts the UI needs before creating a session."""

    version: str
    agents: list[AgentInfo]
    default_agent: str | None = Field(
        default=None,
        description="Set when exactly one agent is registered.",
    )
    backends: list[str] = Field(
        description="Backends a session can switch to: the agents' own, any "
        "other with an API key in the server's environment, and localhost "
        "once a local server is set.",
    )
    local_server: LocalServerInfo | None = Field(
        default=None, description="Set from Settings; null when none is."
    )


class SessionResponse(BaseModel):
    session_id: str
    agent: str | None = Field(
        default=None,
        description="Registered agent name; null if the sidecar is missing "
        "(e.g. a session recorded by another consumer of the store).",
    )
    model: str
    backend: str
    created_at: datetime
    updated_at: datetime
    usage: dict | None = None


class SessionListResponse(BaseModel):
    sessions: list[SessionResponse]


class MessageResponse(BaseModel):
    role: str
    content: str | list | None = None
    reasoning: str | None = Field(
        default=None,
        description=(
            "The model's reasoning/thinking trace for this message. Null when "
            "the model produced none, or the agent has no reasoning config."
        ),
    )
    tool_call_id: str | None = None
    tool_calls: list[dict] | None = None
    compaction: dict | None = Field(
        default=None,
        description=(
            "Set on a summary: the earlier messages, up to `through`, were "
            "compacted into this one, and later calls send it in their place."
        ),
    )


class SendMessageResponse(BaseModel):
    item_id: str = Field(
        description="The queued message's id. Pass it to DELETE "
        "/sessions/{id}/items/{item_id} to take it back before the agent sees it."
    )


class AwaitingApproval(BaseModel):
    tool_call_id: str
    description: str = Field(description="What the call will do, for the user.")


class DecideRequest(BaseModel):
    allowed: bool


class DecideResponse(BaseModel):
    item_id: str


class PublishRequest(BaseModel):
    event: str = Field(description='The event\'s name, such as "ci.finished".')
    text: str = Field(description="What happened, for the waiting agents.")
    key: str | None = Field(
        None,
        description="Which one, for an event with a key, such as the commit "
        "sha for ci.finished.",
    )


class PublishResponse(BaseModel):
    session_ids: list[str] = Field(description="The sessions that were waiting.")


class SessionStateResponse(BaseModel):
    messages: list[MessageResponse] = Field(description="The saved conversation.")
    pending: list[PendingItem] = Field(
        description="Queued messages, notifications and reminders, waits for "
        "events, and decisions not applied yet, oldest first."
    )
    awaiting_approval: list[AwaitingApproval] = Field(
        description="Tool calls waiting for the user's permission, oldest first."
    )
    running: bool = Field(description="Whether the agent is working.")
    seq: int = Field(
        description="Pass as `after` to GET /sessions/{id}/events to get "
        "everything that happens from here on."
    )


class ToolInfo(BaseModel):
    name: str


class ToolListResponse(BaseModel):
    tools: list[ToolInfo]


# --- Observability (events.jsonl / calls.jsonl / reconstruction) ---


class EventListResponse(BaseModel):
    """The session timeline: raw envelopes from events.jsonl, in order."""

    events: list[dict]


class CallRecordListResponse(BaseModel):
    """Raw audit records from calls.jsonl, one per LLM call."""

    calls: list[dict]


# Mirrors ReconstructedCall.unverified_reason (audit.py), which is the source
# of truth — both call-shaped schemas below carry it, so anything the library
# knows about a call's verifiability, the API says. If _rebuild() grows a third
# producer of the reason, name it here too.
UNVERIFIED_REASON_DESC = (
    "Why this call could not be verified, when it could not. When set, "
    "`messages` is INCOMPLETE — it holds only what the recipe could truthfully "
    "recover (typically the system prompt) and must not be read as the full "
    "model input. Set when the run record is missing (the run never completed, "
    "so the system prompt is unrecoverable), or when the call predates record "
    "v3 and its projection rewrote messages whose bytes were never persisted. "
    "None means the recipe ran fully and `verified` reflects the hash "
    "comparison alone."
)


class ReconstructedCallResponse(BaseModel):
    """One LLM call's exact input, rebuilt from the session directory.

    Self-describing: carries the run-level fingerprint (model, backend, tools)
    inline because the standalone GET /calls/{call_id} endpoint has no run
    wrapper. When nested under a run (GET /runs, /runs/{run_id}), those
    run-level facts live on the run object instead — see CallInputResponse.
    """

    call_id: str
    run_id: str | None = None
    ts: str
    model: str | None = None
    backend: str | None = None
    verified: bool = Field(
        description=(
            "Whether the rebuilt messages hash to the recorded value. False "
            "means unverifiable, not tampered — see unverified_reason."
        )
    )
    unverified_reason: str | None = Field(
        default=None,
        description=UNVERIFIED_REASON_DESC,
    )
    recorded_sha256: str
    computed_sha256: str
    tools: list[dict] | None = Field(
        default=None, description="Tool schemas the model was offered."
    )
    messages: list[MessageResponse] = Field(
        description="Exactly what the model saw on this call, in order."
    )


class CallInputResponse(BaseModel):
    """One call's input as nested under a run — per-call facts only.

    The run-level fingerprint (model, backend, tools, system prompt) lives on
    the enclosing RunViewResponse, not repeated here. `messages` stays
    byte-exact (system prompt included as message[0]) so per-call verification
    and the Phoenix `llm.input_messages` mapping stay whole.
    """

    call_id: str
    run_id: str | None = None
    ts: str
    verified: bool = Field(
        description=(
            "Whether the rebuilt messages hash to the recorded value. False "
            "means unverifiable, not tampered — see unverified_reason."
        )
    )
    unverified_reason: str | None = Field(
        default=None,
        description=UNVERIFIED_REASON_DESC,
    )
    recorded_sha256: str
    computed_sha256: str
    messages: list[MessageResponse] = Field(
        description="Exactly what the model saw on this call, in order."
    )


class ToolExecutionInfo(BaseModel):
    """One tool dispatch within a call."""

    tool_call_id: str
    name: str
    status: str | None = Field(
        default=None, description="Null if the dispatch never returned."
    )
    duration_ms: int | None = None
    children: list[str] = Field(
        default_factory=list,
        description="Agent ids of child scopes this tool call spawned.",
    )


class SpawnedAgentInfo(BaseModel):
    """One nested agent spawned during a call. Its full record lives
    under agents/<agent_id>/ in the session directory."""

    agent_id: str
    spawned_by: str
    task: str
    tool_call_id: str | None = None
    status: str | None = Field(
        default=None,
        description="completed | error | abandoned; null if never closed.",
    )
    duration_ms: int | None = None
    usage: dict | None = None


class CallViewResponse(BaseModel):
    """One LLM call, fully expanded: input, response, and tool activity.

    Run-level facts (model, backend, tools, system prompt) are NOT here —
    they live on the enclosing run. `input` carries only per-call detail.
    """

    call_id: str
    ts: str
    input: CallInputResponse
    response: MessageResponse | None = Field(
        default=None,
        description=(
            "The model's reply to this call. Null if the call never "
            "completed (crash/disconnect before the reply was stored)."
        ),
    )
    latency_ms: int | None = None
    usage: dict | None = None
    tool_executions: list[ToolExecutionInfo]
    spawned_agents: list[SpawnedAgentInfo] = Field(default_factory=list)


class RunViewResponse(BaseModel):
    """One agent run and every LLM call it made.

    Owns the run-level fingerprint — model, backend, tool schemas, and the
    stable system prompt — recorded once per run and shared by all its calls.
    """

    run_id: str
    started_at: str | None = None
    model: str | None = None
    backend: str | None = None
    tools: list[dict] | None = Field(
        default=None,
        description="Tool schemas the agent offered for this run.",
    )
    system_prompt: str | None = Field(
        default=None,
        description="The stable system prompt the model saw across this run.",
    )
    status: str | None = Field(
        default=None,
        description=(
            "completed | max_turns | abandoned | stopped | error; null if the run "
            "never finalized or was recorded without a run frame."
        ),
    )
    duration_ms: int | None = None
    calls: list[CallViewResponse]


class RunSummaryResponse(BaseModel):
    """A run's identity and outcome, without its calls — one row of the
    /runs index. Drill into a run with GET /runs/{run_id}."""

    run_id: str
    started_at: str | None = None
    model: str | None = None
    backend: str | None = None
    status: str | None = Field(
        default=None,
        description=(
            "completed | max_turns | abandoned | stopped | error; null if the run "
            "never finalized or was recorded without a run frame."
        ),
    )
    calls: int | None = Field(
        default=None, description="Number of LLM calls the run made."
    )
    duration_ms: int | None = None


class RunListResponse(BaseModel):
    """The /runs index: one summary row per run, in run order. Each carries
    its id and outcome; fetch a run's full calls via GET /runs/{run_id}."""

    runs: list[RunSummaryResponse]


class AgentRunListResponse(BaseModel):
    """A spawned sub-agent's runs index: the same per-run summaries as
    /runs, plus the agent's own `agent.json` (spawner, task, parentage)."""

    agent: dict | None = Field(
        default=None,
        description="The agent's agent.json — spawner, task, parent linkage.",
    )
    runs: list[RunSummaryResponse]

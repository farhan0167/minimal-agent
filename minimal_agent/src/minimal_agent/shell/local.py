"""LocalShell: commands on this machine, starting in a folder.

Background jobs live in this process's memory. They don't survive a
restart: a job still running when the interpreter exits is killed with its
whole process group, and its output is lost.
"""

import asyncio
import atexit
import codecs
import logging
import os
import re
import signal
import time
import weakref
from collections import deque
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path

from .persistent import PersistentShell
from .shell import Job, JobStatus, OnJobExit, ShellResult, UnknownJob

logger = logging.getLogger(__name__)

KEPT_LINES = 2000
STOP_GRACE_SECONDS = 2.0
READ_CHUNK_BYTES = 64 * 1024

LINE_BREAK = re.compile(r"\r\n|\r|\n")


class LocalShell:
    """Commands on this machine, starting in root. They run one at a time
    in one shell process, started by the first command, so a cd or export
    carries to the next. If that process dies, the next command starts a
    new one in root. for_session() gives each session a LocalShell of its
    own in the same root."""

    def __init__(self, root: Path | str) -> None:
        self._root = Path(root).resolve()
        self._shell: PersistentShell | None = None
        self._jobs: dict[str, _RunningJob] = {}
        _open_shells.add(self)

    def __repr__(self) -> str:
        return f"LocalShell({str(self._root)!r})"

    @property
    def root(self) -> str:
        return str(self._root)

    def for_session(self, session_id: str) -> "LocalShell":
        return LocalShell(self._root)

    async def run(self, command: str, *, timeout_seconds: float) -> ShellResult:
        if self._shell is None or self._shell.has_exited:
            if self._shell is not None:
                await self._shell.close()
            self._shell = PersistentShell(cwd=self._root)
        return await self._shell.execute(
            command, timeout_ms=int(timeout_seconds * 1000)
        )

    async def start(self, command: str, *, on_exit: OnJobExit | None = None) -> Job:
        process = await asyncio.create_subprocess_shell(
            command,
            cwd=self._root,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            start_new_session=True,
        )
        job = _RunningJob(
            id=f"job-{len(self._jobs) + 1}", command=command, process=process
        )
        self._jobs[job.id] = job
        job.watch_task = asyncio.create_task(_watch(job, on_exit))
        return job.snapshot(lines=0)

    async def job(self, job_id: str, *, lines: int) -> Job:
        return self._job(job_id).snapshot(lines)

    async def stop(self, job_id: str) -> Job:
        job = self._job(job_id)
        if job.status is JobStatus.RUNNING:
            await job.stop()
        return job.snapshot(lines=0)

    async def close(self) -> None:
        for job in self._jobs.values():
            if job.status is JobStatus.RUNNING:
                await job.stop()
        if self._shell is not None:
            await self._shell.close()
            self._shell = None
        _open_shells.discard(self)

    def kill_jobs(self) -> None:
        """SIGKILL the process group of every job still running."""
        for job in self._jobs.values():
            if job.process.returncode is None:
                kill_group(job.process.pid, signal.SIGKILL)

    def _job(self, job_id: str) -> "_RunningJob":
        if job_id in self._jobs:
            return self._jobs[job_id]
        if not self._jobs:
            raise UnknownJob(f"No job {job_id}. You have no jobs.")
        raise UnknownJob(f"No job {job_id}. Your jobs: {', '.join(self._jobs)}.")


_open_shells: "weakref.WeakSet[LocalShell]" = weakref.WeakSet()


@atexit.register
def _kill_all_jobs() -> None:
    for shell in list(_open_shells):
        shell.kill_jobs()


@dataclass
class _RunningJob:
    """A command started in its own process group. `output` keeps the last
    KEPT_LINES lines of its stdout and stderr together; `line_count` counts
    every line it wrote."""

    id: str
    command: str
    process: asyncio.subprocess.Process
    started_at: float = field(default_factory=time.monotonic)
    ended_at: float | None = None
    status: JobStatus = JobStatus.RUNNING
    exit_code: int | None = None
    output: deque[str] = field(default_factory=lambda: deque(maxlen=KEPT_LINES))
    line_count: int = 0
    watch_task: asyncio.Task | None = None

    def add_lines(self, lines: list[str]) -> None:
        self.output.extend(lines)
        self.line_count += len(lines)

    def snapshot(self, lines: int) -> Job:
        end = self.ended_at if self.ended_at is not None else time.monotonic()
        return Job(
            id=self.id,
            command=self.command,
            status=self.status,
            exit_code=self.exit_code,
            seconds=end - self.started_at,
            line_count=self.line_count,
            last_lines="\n".join(list(self.output)[-lines:]) if lines else "",
        )

    def end(self, status: JobStatus) -> None:
        self.status = status
        self.exit_code = self.process.returncode
        self.ended_at = time.monotonic()

    async def stop(self) -> None:
        """Mark the job stopped, SIGTERM its process group, and SIGKILL it if
        it is still alive after STOP_GRACE_SECONDS."""
        self.status = JobStatus.STOPPED
        kill_group(self.process.pid, signal.SIGTERM)
        try:
            await asyncio.wait_for(self.process.wait(), STOP_GRACE_SECONDS)
        except TimeoutError:
            kill_group(self.process.pid, signal.SIGKILL)
            await self.process.wait()
        self.end(JobStatus.STOPPED)


def kill_group(pid: int, signal_number: int) -> None:
    with suppress(ProcessLookupError, PermissionError):
        os.killpg(pid, signal_number)


async def _watch(job: _RunningJob, on_exit: OnJobExit | None) -> None:
    await asyncio.gather(_read_output(job), job.process.wait())
    if job.status is not JobStatus.RUNNING:
        return
    job.end(JobStatus.FINISHED)
    if on_exit is None:
        return
    try:
        await on_exit(job.id)
    except Exception:
        logger.exception("on_exit failed for %s", job.id)


async def _read_output(job: _RunningJob) -> None:
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    partial = ""
    while chunk := await job.process.stdout.read(READ_CHUNK_BYTES):
        *lines, partial = LINE_BREAK.split(partial + decoder.decode(chunk))
        job.add_lines(lines)
    partial += decoder.decode(b"", final=True)
    if partial:
        job.add_lines([partial])

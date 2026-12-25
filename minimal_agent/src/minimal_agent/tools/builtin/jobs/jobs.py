"""Background jobs: shell commands that run while the agent gets on with
other work.

Jobs live in this process's memory, in `registry`, by session id and then
job id. They don't survive a restart: a job still running when the
interpreter exits is killed with its whole process group, and its output is
lost.
"""

import asyncio
import atexit
import codecs
import logging
import os
import re
import signal
import time
from collections import deque
from contextlib import suppress
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

from ....agent.wakeup import WakeupFacet

logger = logging.getLogger(__name__)

KEPT_LINES = 2000
NOTIFY_LINES = 20
NOTIFY_CHARS = 2000
STOP_GRACE_SECONDS = 2.0
READ_CHUNK_BYTES = 64 * 1024
SHORT_COMMAND_CHARS = 80

LINE_BREAK = re.compile(r"\r\n|\r|\n")


class JobStatus(StrEnum):
    RUNNING = "running"
    FINISHED = "finished"
    STOPPED = "stopped"


class UnknownJob(LookupError):
    """The session has no job with that id."""


@dataclass
class Job:
    """A shell command started in its own process group. `output` keeps the
    last KEPT_LINES lines of its stdout and stderr together; `line_count`
    counts every line it wrote."""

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

    def tail(self, lines: int) -> str:
        return "\n".join(list(self.output)[-lines:])

    def elapsed_seconds(self) -> float:
        end = self.ended_at if self.ended_at is not None else time.monotonic()
        return end - self.started_at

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


class JobRegistry:
    """Every background job in this process, by session id then job id. A
    session sees only its own jobs; their ids count up from job-1."""

    def __init__(self) -> None:
        self._jobs: dict[str | None, dict[str, Job]] = {}

    async def start(
        self,
        session_id: str | None,
        command: str,
        cwd: Path,
        wakeup: WakeupFacet,
    ) -> Job:
        """Start `command` in `cwd`. When it exits on its own, and
        `wakeup.available`, the session is notified with its exit code and
        last lines of output."""
        process = await asyncio.create_subprocess_shell(
            command,
            cwd=cwd,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            start_new_session=True,
        )
        jobs = self._jobs.setdefault(session_id, {})
        job = Job(id=f"job-{len(jobs) + 1}", command=command, process=process)
        jobs[job.id] = job
        job.watch_task = asyncio.create_task(watch(job, session_id, wakeup))
        return job

    def get(self, session_id: str | None, job_id: str) -> Job:
        jobs = self._jobs.get(session_id, {})
        if job_id in jobs:
            return jobs[job_id]
        if not jobs:
            raise UnknownJob(f"No job {job_id}. You have no jobs.")
        raise UnknownJob(f"No job {job_id}. Your jobs: {', '.join(jobs)}.")

    def kill_all(self) -> None:
        """SIGKILL the process group of every job still running."""
        for jobs in self._jobs.values():
            for job in jobs.values():
                if job.process.returncode is None:
                    kill_group(job.process.pid, signal.SIGKILL)


registry = JobRegistry()
atexit.register(registry.kill_all)


def kill_group(pid: int, signal_number: int) -> None:
    with suppress(ProcessLookupError, PermissionError):
        os.killpg(pid, signal_number)


async def watch(job: Job, session_id: str | None, wakeup: WakeupFacet) -> None:
    await asyncio.gather(read_output(job), job.process.wait())
    if job.status is not JobStatus.RUNNING:
        return
    job.end(JobStatus.FINISHED)
    if not wakeup.available:
        return
    try:
        await wakeup.notify(finished_notification(job))
    except Exception:
        logger.exception(
            "Could not notify session %s that %s finished", session_id, job.id
        )


async def read_output(job: Job) -> None:
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    partial = ""
    while chunk := await job.process.stdout.read(READ_CHUNK_BYTES):
        *lines, partial = LINE_BREAK.split(partial + decoder.decode(chunk))
        job.add_lines(lines)
    partial += decoder.decode(b"", final=True)
    if partial:
        job.add_lines([partial])


def short_command(command: str) -> str:
    if len(command) <= SHORT_COMMAND_CHARS:
        return command
    return command[: SHORT_COMMAND_CHARS - 3] + "..."


def finished_notification(job: Job) -> str:
    tail = job.tail(NOTIFY_LINES)[-NOTIFY_CHARS:]
    heading = (
        f"{job.id} finished with exit code {job.exit_code}: "
        f"{short_command(job.command)}"
    )
    if not tail:
        return f"{heading}\n(no output)"
    return f"{heading}\nLast lines of output:\n{tail}"


def format_duration(seconds: float) -> str:
    whole = int(seconds)
    if whole < 60:
        return f"{whole}s"
    if whole < 3600:
        return f"{whole // 60}m {whole % 60}s"
    return f"{whole // 3600}h {whole % 3600 // 60}m"


def status_line(job: Job) -> str:
    took = format_duration(job.elapsed_seconds())
    command = short_command(job.command)
    match job.status:
        case JobStatus.RUNNING:
            return f"{job.id} is running (for {took}): {command}"
        case JobStatus.FINISHED:
            return (
                f"{job.id} finished with exit code {job.exit_code} "
                f"after {took}: {command}"
            )
        case JobStatus.STOPPED:
            return f"{job.id} was stopped after {took}: {command}"

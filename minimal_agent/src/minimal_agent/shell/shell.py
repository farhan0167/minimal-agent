"""The Shell interface: a machine the agent runs programs on.

A session gets its Shell from its agent (Agent(shell=...)), and run_shell
and the job tools reach it as ctx.session.shell. A Shell keeps its state
between commands, such as the folder a cd moved to, so each session needs
its own: the Shell given to the agent is a template, and each session gets
template.for_session(session_id).
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol, runtime_checkable


@dataclass
class ShellResult:
    stdout: str = ""
    stderr: str = ""
    exit_code: int = 0
    cwd: str = ""
    interrupted: bool = False
    stdout_lines: int = 0
    stderr_lines: int = 0


class JobStatus(StrEnum):
    RUNNING = "running"
    FINISHED = "finished"
    STOPPED = "stopped"


class UnknownJob(LookupError):
    """The shell has no job with that id."""


@dataclass(frozen=True)
class Job:
    """A command running in the background, as it was when asked about.
    last_lines holds up to the number of lines asked for; line_count counts
    every line it wrote."""

    id: str
    command: str
    status: JobStatus
    exit_code: int | None
    seconds: float
    line_count: int
    last_lines: str


OnJobExit = Callable[[str], Awaitable[None]]


@runtime_checkable
class Shell(Protocol):
    @property
    def root(self) -> str:
        """The folder commands start in."""
        ...

    def for_session(self, session_id: str) -> "Shell":
        """A new Shell like this one, for the session with this id."""
        ...

    async def run(self, command: str, *, timeout_seconds: float) -> ShellResult:
        """Run command and wait for it, at most timeout_seconds."""
        ...

    async def start(self, command: str, *, on_exit: OnJobExit | None = None) -> Job:
        """Start command in the background, in root. on_exit is called with
        the job's id when it exits on its own, not when stopped."""
        ...

    async def job(self, job_id: str, *, lines: int) -> Job:
        """The job with its last lines of output. Raises UnknownJob."""
        ...

    async def stop(self, job_id: str) -> Job:
        """Stop the job and everything it started. Raises UnknownJob."""
        ...

    async def close(self) -> None:
        """Stop every job and end the shell."""
        ...

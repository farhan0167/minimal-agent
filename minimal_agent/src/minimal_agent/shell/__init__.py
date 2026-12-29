"""A machine the agent runs programs on: the Shell interface and LocalShell."""

from .local import LocalShell
from .shell import Job, JobStatus, OnJobExit, Shell, ShellResult, UnknownJob

__all__ = [
    "Job",
    "JobStatus",
    "LocalShell",
    "OnJobExit",
    "Shell",
    "ShellResult",
    "UnknownJob",
]

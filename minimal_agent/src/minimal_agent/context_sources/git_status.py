"""Git status — branch, short status, and recent commits, refreshed per run."""

import shlex
from typing import TYPE_CHECKING

from .base import Placement

if TYPE_CHECKING:
    from ..agent.view import SessionView

TIMEOUT_SECONDS = 10
SEPARATOR = "--- minimal-agent ---"
MAX_STATUS_LINES = 50


class GitStatusSource:
    """Gathers current branch, short status, and recent commits, by running
    git in the session's shell, at its root.

    Volatile between runs — the working tree changes as the agent (and the
    user) work — so it rides the message channel, refreshed once per run.
    """

    placement = Placement.RUN

    @property
    def name(self) -> str:
        return "gitStatus"

    async def gather(self, session: "SessionView") -> str | None:
        shell = session.shell
        if shell is None:
            return None
        git = f"git -C {shlex.quote(shell.root)}"
        result = await shell.run(
            f"if {git} rev-parse --is-inside-work-tree >/dev/null 2>&1; then "
            f"{git} branch --show-current; echo {shlex.quote(SEPARATOR)}; "
            f"{git} status --short; echo {shlex.quote(SEPARATOR)}; "
            f"{git} log --oneline -n 5; fi",
            timeout_seconds=TIMEOUT_SECONDS,
        )
        sections = result.stdout.split(SEPARATOR + "\n")
        if len(sections) != 3:
            return None
        branch, status, log = (section.strip() for section in sections)

        status_lines = status.split("\n")
        if len(status_lines) > MAX_STATUS_LINES:
            remaining = len(status_lines) - MAX_STATUS_LINES
            status = (
                "\n".join(status_lines[:MAX_STATUS_LINES]) + f"\n... ({remaining} more)"
            )

        parts: list[str] = []
        if branch:
            parts.append(f"Branch: {branch}")
        if status:
            parts.append(f"Status:\n{status}")
        if log:
            parts.append(f"Recent commits:\n{log}")

        return "\n\n".join(parts) if parts else None

"""WorkspaceSource — workspace metadata as an ordinary SESSION source.

The former system_prompt/env.py, absorbed wholesale: the <workspace> block
is built inside gather(), and the framework dogfoods its own placement
protocol instead of hardcoding the block into a prompt builder.
"""

import datetime
import platform
from typing import TYPE_CHECKING

from .base import Placement

if TYPE_CHECKING:
    from ..agent.view import SessionView


class WorkspaceSource:
    """The <workspace> block — static facts about where the agent acts:
    its shell's working directory and its files.

    Attached unconditionally by the Agent (every identity gets one), so
    the model always knows where it is acting. Gives nothing to a session
    with no files and no shell. SESSION-placed: gathered once at the
    context's first assemble(), a snapshot by design.
    """

    placement = Placement.SESSION
    tag = "workspace"
    name = "workspace"

    async def gather(self, session: "SessionView") -> str | None:
        files, shell = session.files, session.shell
        if files is None and shell is None:
            return None
        lines = []
        if shell is not None:
            lines.append(f"Working directory: {shell.root}")
            lines.append(f"Platform: {platform.system().lower()}")
        if files is not None:
            lines.append(
                "File paths: relative to the root of your files, such as notes/todo.md"
            )
        lines.append(f"Date: {datetime.date.today().isoformat()}")
        if files is not None:
            is_git = await files.info(".git/HEAD") is not None
            lines.append(f"Is git repo: {'yes' if is_git else 'no'}")
        return "\n".join(lines)

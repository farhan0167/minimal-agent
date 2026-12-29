"""AGENTS.md — human-authored project instructions injected per run."""

import re
from typing import TYPE_CHECKING

from ..files import PathOutsideFiles
from .base import Placement

if TYPE_CHECKING:
    from ..agent.view import SessionView
    from ..files import Files


class AgentsMdSource:
    """Injects the AGENTS.md at the root of the session's files as dynamic
    context, once per run.

    AGENTS.md is a human-authored, project-level instruction file (the
    cross-tool convention popularized by Codex; analogous to Claude Code's
    CLAUDE.md). Unlike the behavior prompt, it is NOT baked into the system
    prompt — it rides the message channel as RUN-placed context so edits are
    picked up on the next run without rebuilding the session. It is purely
    additive: it augments the behavior prompt, never replaces it.

    Missing or blank file → None (nothing injected).

    Imports: a line that is exactly `@<path>` (after optional leading
    whitespace) is replaced by the contents of `<path>`, a path in the
    session's files. This lets AGENTS.md pull in a sibling file, e.g.
    `@CLAUDE.md`. Expansion is one level deep (imported files' own `@` lines
    are left literal); a missing target leaves the line as-is.
    """

    placement = Placement.RUN

    _FILENAME = "AGENTS.md"
    _IMPORT_RE = re.compile(r"^\s*@(?P<path>\S+)\s*$")

    @property
    def name(self) -> str:
        return "agentsMd"

    async def gather(self, session: "SessionView") -> str | None:
        files = session.files
        if files is None:
            return None
        raw = await self._read(files, self._FILENAME)
        if raw is None:
            return None
        expanded = await self._expand_imports(raw, files)
        return expanded if expanded.strip() else None

    async def _expand_imports(self, text: str, files: "Files") -> str:
        out: list[str] = []
        for line in text.splitlines():
            match = self._IMPORT_RE.match(line)
            if match is None:
                out.append(line)
                continue
            imported = await self._read(files, match.group("path"))
            # Missing/unreadable target → leave the line literal.
            out.append(imported.rstrip("\n") if imported is not None else line)
        return "\n".join(out)

    async def _read(self, files: "Files", path: str) -> str | None:
        try:
            return (await files.read(path)).decode("utf-8")
        except (OSError, UnicodeDecodeError, PathOutsideFiles):
            return None

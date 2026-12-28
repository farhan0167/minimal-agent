"""Workspace: a session's files and shell."""

from dataclasses import dataclass, field

from ..files import Files
from ..shell import Shell


@dataclass
class Workspace:
    """What a session works on: its files and its shell, either of which
    may be None. file_versions is the version of each file as the session
    last read or wrote it, by path; edit_file and write_file refuse a file
    that changed since. A sub-agent shares its parent's workspace."""

    files: Files | None = None
    shell: Shell | None = None
    file_versions: dict[str, str] = field(default_factory=dict)

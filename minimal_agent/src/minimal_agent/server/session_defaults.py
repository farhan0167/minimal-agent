"""The model each agent's new sessions start on, as set from the UI.

Saved in <settings_dir>/session_defaults.json, so it survives a restart:

    {"default": {"backend": "openrouter", "model": "qwen/qwen3-coder"}}

An agent with nothing saved starts its sessions on its own LLM.
"""

import json
from pathlib import Path

from ..config import Backend

FILE = "session_defaults.json"


class SessionDefaults:
    def __init__(self, settings_dir: Path) -> None:
        self._path = settings_dir / FILE

    def get(self, agent_name: str) -> tuple[Backend, str] | None:
        """The saved (backend, model) for the agent, or None."""
        entry = self._read().get(agent_name)
        if entry is None:
            return None
        return Backend(entry["backend"]), entry["model"]

    def set(self, agent_name: str, backend: Backend, model: str) -> None:
        saved = self._read()
        saved[agent_name] = {"backend": str(backend), "model": model}
        self._write(saved)

    def clear(self, agent_name: str) -> None:
        saved = self._read()
        if saved.pop(agent_name, None) is not None:
            self._write(saved)

    def _read(self) -> dict[str, dict[str, str]]:
        if not self._path.exists():
            return {}
        return json.loads(self._path.read_text())

    def _write(self, saved: dict[str, dict[str, str]]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._path.write_text(json.dumps(saved, indent=2) + "\n")

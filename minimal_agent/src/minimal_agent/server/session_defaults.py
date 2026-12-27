"""The model each agent's new sessions start on, as set from the UI.

Saved as the "session_defaults" setting, so it survives a restart:

    {"default": {"backend": "openrouter", "model": "qwen/qwen3-coder"}}

An agent with nothing saved starts its sessions on its own LLM.
"""

from ..config import Backend
from ..settings_store import SettingsStore

SETTING = "session_defaults"


class SessionDefaults:
    def __init__(self, settings: SettingsStore) -> None:
        self._settings = settings

    async def get(self, agent_name: str) -> tuple[Backend, str] | None:
        """The saved (backend, model) for the agent, or None."""
        entry = (await self._read()).get(agent_name)
        if entry is None:
            return None
        return Backend(entry["backend"]), entry["model"]

    async def set(self, agent_name: str, backend: Backend, model: str) -> None:
        saved = await self._read()
        saved[agent_name] = {"backend": str(backend), "model": model}
        await self._settings.set(SETTING, saved)

    async def clear(self, agent_name: str) -> None:
        saved = await self._read()
        if saved.pop(agent_name, None) is not None:
            await self._settings.set(SETTING, saved)

    async def _read(self) -> dict[str, dict[str, str]]:
        return await self._settings.get(SETTING) or {}

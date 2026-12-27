"""The local OpenAI-compatible server the `localhost` backend talks to, as set
from the UI (vLLM, llama.cpp, LM Studio, Ollama's /v1).

Saved as the "local_server" setting, so it survives a restart:

    {"base_url": "http://localhost:11434/v1", "api_key": null}

Every change reaches the LLMRegistry through the setting's listener, so a
process that didn't make the change picks it up too.
"""

from openai import AsyncOpenAI

from ..settings_store import SettingsStore
from .registry import LLMRegistry

SETTING = "local_server"


class LocalServerStore:
    def __init__(self, settings: SettingsStore, llms: LLMRegistry) -> None:
        self._settings = settings
        self._llms = llms
        settings.subscribe(SETTING, self._apply)

    async def load(self) -> None:
        """Hand the saved server, if any, to the registry."""
        await self._apply(await self._settings.get(SETTING))

    async def get(self) -> tuple[str, str | None] | None:
        """The saved (base_url, api_key), or None."""
        saved = await self._settings.get(SETTING)
        if saved is None:
            return None
        return saved["base_url"], saved.get("api_key")

    async def set(self, base_url: str, api_key: str | None) -> None:
        await self._settings.set(SETTING, {"base_url": base_url, "api_key": api_key})

    async def clear(self) -> None:
        await self._settings.delete(SETTING)

    async def _apply(self, value: dict | None) -> None:
        if value is None:
            self._llms.clear_local_server()
        else:
            self._llms.set_local_server(value["base_url"], value.get("api_key"))


class LocalServerUnreachableError(Exception):
    """The URL didn't answer GET /models like an OpenAI-compatible server."""


async def check_local_server(base_url: str, api_key: str | None) -> list[str]:
    """Ask the server for its models; return their ids. Raises
    LocalServerUnreachableError if it doesn't answer within a few seconds."""
    client = AsyncOpenAI(
        base_url=base_url, api_key=api_key or "not-needed", timeout=5, max_retries=0
    )
    try:
        page = await client.models.list()
    except Exception as e:
        raise LocalServerUnreachableError(
            f"No OpenAI-compatible server answered at {base_url}: {e}"
        ) from e
    finally:
        await client.close()
    return [model.id for model in page.data]

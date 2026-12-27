"""The local OpenAI-compatible server the `localhost` backend talks to, as set
from the UI (vLLM, llama.cpp, LM Studio, Ollama's /v1).

Saved in <settings_dir>/local_server.json, readable only by its owner, so
it survives a restart:

    {"base_url": "http://localhost:11434/v1", "api_key": null}
"""

import json
import os
from pathlib import Path

from openai import AsyncOpenAI

FILE = "local_server.json"


class LocalServerStore:
    def __init__(self, settings_dir: Path) -> None:
        self._path = settings_dir / FILE

    def get(self) -> tuple[str, str | None] | None:
        """The saved (base_url, api_key), or None."""
        if not self._path.exists():
            return None
        saved = json.loads(self._path.read_text())
        return saved["base_url"], saved.get("api_key")

    def set(self, base_url: str, api_key: str | None) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self._path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump({"base_url": base_url, "api_key": api_key}, f, indent=2)
            f.write("\n")

    def clear(self) -> None:
        self._path.unlink(missing_ok=True)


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

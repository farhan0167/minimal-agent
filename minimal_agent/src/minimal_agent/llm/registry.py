"""LLMRegistry — an LLM for any backend and model, chosen while running.

    registry = LLMRegistry([agent.llm])
    registry.backends()                                   # [openai, openrouter]
    llm = registry.get(Backend.OPENROUTER, "qwen/qwen3-coder", default=agent.llm)

One client per backend, built once and shared by every model on it. A
backend some LLM was built for in code (the seeds, and `default`) uses that
LLM's client, so its key, base_url and headers carry over. Any other backend
is built from settings: the active backend (LLM_BACKEND) exactly as `LLM()`
builds it, any other with its own key (settings.api_key_for) and the
provider's standard base URL.

LOCALHOST has no standard URL. It is available once set_local_server() gives
it one (the UI's Settings), or as the active backend with
LLM_BACKEND_BASE_URL.
"""

from collections.abc import Iterable

from ..config import Backend, settings
from .llm import _BACKEND_BASE_URLS, LLM

_OPENAI_BASE_URL = "https://api.openai.com/v1"


class BackendUnavailableError(ValueError):
    """Raised for a backend that has no key, or no base URL, to build from."""


class LLMRegistry:
    def __init__(self, seeds: Iterable[LLM] = ()) -> None:
        self._seeds: dict[Backend, LLM] = {}
        for llm in seeds:
            self._seeds.setdefault(llm.backend, llm)
        self._clients: dict[Backend, LLM] = {}
        self._local_server: tuple[str, str | None] | None = None

    def backends(self) -> list[Backend]:
        """The backends get() can serve, in Backend order."""
        return [b for b in Backend if b in self._seeds or self._can_build(b)]

    def get(self, backend: Backend, model: str, *, default: LLM | None = None) -> LLM:
        """An LLM for *model* on *backend*. *default* is used for its own
        backend in place of the shared client, so an agent's override on
        its own backend keeps that agent's client and reasoning config.
        Raises BackendUnavailableError when the backend can't be built."""
        if default is not None and default.backend == backend:
            return default.with_model(model)
        client = self._clients.get(backend)
        if client is None:
            client = self._clients[backend] = self._build(backend, model)
        return client.with_model(model)

    def set_local_server(self, base_url: str, api_key: str | None = None) -> None:
        """Serve LOCALHOST from this OpenAI-compatible server, such as
        http://localhost:11434/v1 for Ollama. The next get() builds its client;
        an agent whose own LLM is on localhost keeps that one, and so does the
        registry once the server is cleared."""
        self._local_server = (base_url, api_key)
        self._clients.pop(Backend.LOCALHOST, None)

    def clear_local_server(self) -> None:
        self._local_server = None
        self._clients.pop(Backend.LOCALHOST, None)

    def _can_build(self, backend: Backend) -> bool:
        if backend == Backend.LOCALHOST and self._local_server is not None:
            return True
        if backend == settings.LLM_BACKEND:
            return backend == Backend.LOCALHOST or bool(settings.LLM_BACKEND_API_KEY)
        if backend == Backend.LOCALHOST:
            return False
        return bool(settings.api_key_for(backend))

    def _build(self, backend: Backend, model: str) -> LLM:
        local = backend == Backend.LOCALHOST and self._local_server is not None
        if backend in self._seeds and not local:
            return self._seeds[backend]
        if not self._can_build(backend):
            if backend == Backend.LOCALHOST:
                reason = "no local server URL is set"
            else:
                reason = "no API key for it in the environment"
            raise BackendUnavailableError(
                f"Backend {backend.value!r} is not available: {reason}"
            )
        if local:
            base_url, api_key = self._local_server
            return LLM(
                model=model,
                backend=backend,
                api_key=api_key or "not-needed",
                base_url=base_url,
            )
        if backend == settings.LLM_BACKEND:
            return LLM(model=model, backend=backend)
        return LLM(
            model=model,
            backend=backend,
            api_key=settings.api_key_for(backend),
            base_url=_BACKEND_BASE_URLS.get(backend, _OPENAI_BASE_URL),
        )

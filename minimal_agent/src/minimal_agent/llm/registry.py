"""LLMRegistry — an LLM for any backend and model, chosen while running.

    registry = LLMRegistry([agent.llm])
    registry.backends()                                   # [openai, openrouter]
    llm = registry.get(Backend.OPENROUTER, "qwen/qwen3-coder", default=agent.llm)

One client per backend, built once and shared by every model on it. A
backend some LLM was built for in code (the seeds, and `default`) uses that
LLM's client, so its key, base_url and headers carry over. Any other backend
is built from settings: the active backend (LLM_BACKEND) exactly as `LLM()`
builds it, any other with its own key (settings.api_key_for) and the
provider's standard base URL. LOCALHOST needs LLM_BACKEND_BASE_URL, so it is
only available as the active backend.
"""

from collections.abc import Iterable

from ..config import Backend, settings
from .llm import _BACKEND_BASE_URLS, LLM

_OPENAI_BASE_URL = "https://api.openai.com/v1"


class BackendUnavailableError(ValueError):
    """Raised for a backend that has no key, or no base URL, to build from."""


class LLMRegistry:
    def __init__(self, seeds: Iterable[LLM] = ()) -> None:
        self._clients: dict[Backend, LLM] = {}
        for llm in seeds:
            self._clients.setdefault(llm.backend, llm)

    def backends(self) -> list[Backend]:
        """The backends get() can serve, in Backend order."""
        return [b for b in Backend if b in self._clients or _can_build(b)]

    def get(self, backend: Backend, model: str, *, default: LLM | None = None) -> LLM:
        """An LLM for *model* on *backend*. *default* is used for its own
        backend in place of the shared client, so an agent's override on
        its own backend keeps that agent's client and reasoning config.
        Raises BackendUnavailableError when the backend can't be built."""
        if default is not None and default.backend == backend:
            return default.with_model(model)
        client = self._clients.get(backend)
        if client is None:
            client = self._clients[backend] = _build(backend, model)
        return client.with_model(model)


def _can_build(backend: Backend) -> bool:
    if backend == settings.LLM_BACKEND:
        return backend == Backend.LOCALHOST or bool(settings.LLM_BACKEND_API_KEY)
    if backend == Backend.LOCALHOST:
        return False
    return bool(settings.api_key_for(backend))


def _build(backend: Backend, model: str) -> LLM:
    if not _can_build(backend):
        if backend == Backend.LOCALHOST:
            reason = "it needs LLM_BACKEND=localhost and LLM_BACKEND_BASE_URL"
        else:
            reason = "no API key for it in the environment"
        raise BackendUnavailableError(
            f"Backend {backend.value!r} is not available: {reason}"
        )
    if backend == settings.LLM_BACKEND:
        return LLM(model=model, backend=backend)
    return LLM(
        model=model,
        backend=backend,
        api_key=settings.api_key_for(backend),
        base_url=_BACKEND_BASE_URLS.get(backend, _OPENAI_BASE_URL),
    )

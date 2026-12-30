"""LLM.context_window(): asked of the backend, learned from a refusal, or
DEFAULT_CONTEXT_WINDOW."""

import httpx
import pytest
from openai import AsyncOpenAI

from minimal_agent.config import Backend
from minimal_agent.llm import DEFAULT_CONTEXT_WINDOW, LLM, ContextLengthExceeded
from minimal_agent.llm import llm as llm_module
from minimal_agent.llm.llm import OPENROUTER_MODELS_URL
from minimal_agent.llm.types import Message, Role


def llm_on(backend: Backend, base_url: str, routes: dict, model: str = "m"):
    """An LLM whose HTTP requests are answered from `routes` (path → JSON
    body, or an int status), with the requests it made."""
    requests: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        body = routes.get(request.url.path, 404)
        if isinstance(body, int):
            return httpx.Response(body, json={"error": {"message": "nope"}})
        return httpx.Response(200, json=body)

    llm = LLM(model=model, backend=backend, api_key="key", base_url=base_url)
    llm._client = AsyncOpenAI(
        api_key="key",
        base_url=base_url,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(answer)),
    )
    return llm, requests


OPENROUTER_LIST = {
    "openai/gpt-4o-mini": 128_000,
    "qwen/qwen3.7-plus": 1_000_000,
}


async def test_openai_models_are_looked_up_on_openrouter(monkeypatch):
    monkeypatch.setattr(llm_module, "_openrouter_lengths", dict(OPENROUTER_LIST))
    llm, requests = llm_on(
        Backend.OPENAI, "https://api.openai.com/v1", {}, model="gpt-4o-mini"
    )

    assert await llm.context_window() == 128_000
    assert await llm.with_model("gpt-9").context_window() == DEFAULT_CONTEXT_WINDOW
    assert requests == []


async def test_openrouter_models_are_looked_up_in_its_list(monkeypatch):
    monkeypatch.setattr(llm_module, "_openrouter_lengths", dict(OPENROUTER_LIST))
    llm, requests = llm_on(
        Backend.OPENROUTER,
        "https://openrouter.ai/api/v1",
        {},
        model="openai/gpt-4o-mini",
    )

    assert await llm.context_window() == 128_000
    assert await llm.with_model("qwen/qwen3.7-plus").context_window() == 1_000_000
    assert requests == []


def openrouter_serving(monkeypatch, body) -> list[httpx.Request]:
    """Answer the fetch of OpenRouter's list with `body` (JSON, or an int
    status), and return the requests made."""
    requests: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if isinstance(body, int):
            return httpx.Response(body)
        return httpx.Response(200, json=body)

    real_client = httpx.AsyncClient
    monkeypatch.setattr(llm_module, "_openrouter_lengths", None)
    monkeypatch.setattr(
        llm_module.httpx,
        "AsyncClient",
        lambda **kwargs: real_client(transport=httpx.MockTransport(answer), **kwargs),
    )
    return requests


async def test_the_list_is_fetched_once_without_a_key(monkeypatch):
    requests = openrouter_serving(
        monkeypatch,
        {
            "data": [
                {"id": "openai/gpt-4o-mini", "context_length": 128_000},
                {"id": "openai/gpt-4.1", "context_length": 1_047_576},
                {"id": "broken", "context_length": None},
            ]
        },
    )
    llm = LLM(model="gpt-4o-mini", api_key="secret-key")

    assert await llm.context_window() == 128_000
    assert await llm.with_model("gpt-4.1").context_window() == 1_047_576
    assert len(requests) == 1
    assert str(requests[0].url) == OPENROUTER_MODELS_URL
    assert "authorization" not in requests[0].headers


async def test_a_list_that_cannot_be_fetched_gives_the_default(monkeypatch):
    openrouter_serving(monkeypatch, 503)
    llm = LLM(model="gpt-4o-mini", api_key="key")

    assert await llm.context_window() == DEFAULT_CONTEXT_WINDOW


async def test_anthropic_is_asked_with_its_own_headers():
    llm, requests = llm_on(
        Backend.ANTHROPIC,
        "https://api.anthropic.com/v1/",
        {"/v1/models/claude-x": {"id": "claude-x", "max_input_tokens": 200_000}},
        model="claude-x",
    )

    assert await llm.context_window() == 200_000
    assert requests[0].headers["x-api-key"] == "key"
    assert requests[0].headers["anthropic-version"] == "2023-06-01"


async def test_anthropic_without_a_number_falls_back_to_the_default():
    llm, _ = llm_on(
        Backend.ANTHROPIC,
        "https://api.anthropic.com/v1/",
        {"/v1/models/claude-x": {"id": "claude-x", "max_input_tokens": None}},
        model="claude-x",
    )

    assert await llm.context_window() == DEFAULT_CONTEXT_WINDOW


@pytest.mark.parametrize(
    ("routes", "expected"),
    [
        ({"/v1/models": {"data": [{"id": "m", "max_model_len": 32_768}]}}, 32_768),
        (
            {
                "/v1/models": {"data": [{"id": "m"}]},
                "/api/v0/models/m": {
                    "max_context_length": 262_144,
                    "loaded_context_length": 4_096,
                },
            },
            4_096,
        ),
        ({"/props": {"default_generation_settings": {"n_ctx": 8_192}}}, 8_192),
    ],
    ids=["vllm", "lm-studio", "llama.cpp"],
)
async def test_a_local_server_says_what_it_runs_with(routes, expected):
    llm, _ = llm_on(Backend.LOCALHOST, "http://localhost:8080/v1", routes)

    assert await llm.context_window() == expected


async def test_a_backend_that_fails_to_answer_gets_the_default():
    llm, _ = llm_on(
        Backend.ANTHROPIC,
        "https://api.anthropic.com/v1/",
        {"/v1/models/claude-x": 500},
        model="claude-x",
    )

    assert await llm.context_window() == DEFAULT_CONTEXT_WINDOW


@pytest.mark.parametrize(
    ("message", "limit"),
    [
        (
            "This model's maximum context length is 128000 tokens. However, "
            "your messages resulted in 150000 tokens.",
            128_000,
        ),
        ("prompt is too long: 210000 tokens > 200000 maximum", 200_000),
        ("prompt is too long", None),
    ],
)
async def test_a_refusal_that_names_the_limit_teaches_the_window(message, limit):
    def refuse(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400,
            json={"error": {"message": message, "code": "context_length_exceeded"}},
        )

    llm = LLM(model="m", api_key="key", base_url="https://api.openai.com/v1")
    llm._client = AsyncOpenAI(
        api_key="key",
        base_url="https://api.openai.com/v1",
        max_retries=0,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(refuse)),
    )

    with pytest.raises(ContextLengthExceeded) as refused:
        await llm.generate([Message(role=Role.USER, content="hi")])

    assert refused.value.limit == limit
    assert await llm.context_window() == (limit or DEFAULT_CONTEXT_WINDOW)

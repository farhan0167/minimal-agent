import pytest

from minimal_agent.config import Backend, settings
from minimal_agent.llm import LLM, BackendUnavailableError, LLMRegistry, ReasoningConfig


@pytest.fixture
def env(monkeypatch):
    """Settings as if launched on openai with only an OpenAI key."""
    monkeypatch.setattr(settings, "LLM_BACKEND", Backend.OPENAI)
    monkeypatch.setattr(settings, "LLM_BACKEND_API_KEY", "openai-key")
    monkeypatch.setattr(settings, "LLM_BACKEND_BASE_URL", None)
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "openai-key")
    monkeypatch.setattr(settings, "OPENROUTER_API_KEY", None)
    monkeypatch.setattr(settings, "ANTHROPIC_API_KEY", None)
    return monkeypatch


def own_llm() -> LLM:
    return LLM(
        model="gpt-4o-mini",
        backend=Backend.OPENAI,
        api_key="own-key",
        base_url="https://proxy.example/v1",
    )


def test_with_model_shares_the_client_and_reasoning_config():
    config = ReasoningConfig()
    llm = own_llm().construct_with_reasoning(config)

    other = llm.with_model("gpt-4.1")

    assert other.model == "gpt-4.1"
    assert llm.model == "gpt-4o-mini"
    assert other.raw is llm.raw
    assert other._reasoning_config is config


def test_the_default_backend_keeps_the_defaults_client(env):
    own = own_llm()

    llm = LLMRegistry().get(Backend.OPENAI, "gpt-4.1", default=own)

    assert llm.model == "gpt-4.1"
    assert llm.raw is own.raw


def test_a_seeded_backend_keeps_the_seeds_client(env):
    own = own_llm()

    llm = LLMRegistry([own]).get(Backend.OPENAI, "gpt-4.1")

    assert llm.raw is own.raw
    assert str(llm.raw.base_url) == "https://proxy.example/v1/"


def test_another_backend_is_built_with_its_own_key_and_url(env):
    env.setattr(settings, "OPENROUTER_API_KEY", "openrouter-key")

    llm = LLMRegistry([own_llm()]).get(Backend.OPENROUTER, "qwen/qwen3-coder")

    assert llm.backend == Backend.OPENROUTER
    assert llm.model == "qwen/qwen3-coder"
    assert llm.raw.api_key == "openrouter-key"
    assert "openrouter.ai" in str(llm.raw.base_url)


def test_the_active_base_url_stays_with_the_active_backend(env):
    env.setattr(settings, "LLM_BACKEND", Backend.LOCALHOST)
    env.setattr(settings, "LLM_BACKEND_BASE_URL", "http://localhost:8000/v1")

    llm = LLMRegistry().get(Backend.OPENAI, "gpt-4.1")

    assert "api.openai.com" in str(llm.raw.base_url)


def test_one_client_per_backend(env):
    env.setattr(settings, "OPENROUTER_API_KEY", "openrouter-key")
    registry = LLMRegistry()

    first = registry.get(Backend.OPENROUTER, "a")
    second = registry.get(Backend.OPENROUTER, "b")

    assert first.raw is second.raw
    assert (first.model, second.model) == ("a", "b")


def test_backends_are_the_seeded_and_the_keyed(env):
    env.setattr(settings, "ANTHROPIC_API_KEY", "anthropic-key")
    env.setattr(settings, "OPENAI_API_KEY", None)
    env.setattr(settings, "LLM_BACKEND_API_KEY", None)
    seed = LLM(model="m", backend=Backend.OPENROUTER, api_key="k")

    assert LLMRegistry([seed]).backends() == [Backend.OPENROUTER, Backend.ANTHROPIC]


def test_localhost_is_only_there_as_the_active_backend(env):
    assert Backend.LOCALHOST not in LLMRegistry().backends()

    env.setattr(settings, "LLM_BACKEND", Backend.LOCALHOST)
    env.setattr(settings, "LLM_BACKEND_BASE_URL", "http://localhost:8000/v1")
    assert Backend.LOCALHOST in LLMRegistry().backends()


def test_a_backend_without_a_key_is_unavailable(env):
    with pytest.raises(BackendUnavailableError, match="anthropic"):
        LLMRegistry().get(Backend.ANTHROPIC, "claude-sonnet-5-5")


def test_api_key_for_reads_each_backends_own_key(env):
    env.setattr(settings, "OPENROUTER_API_KEY", "openrouter-key")

    assert settings.api_key_for(Backend.OPENAI) == "openai-key"
    assert settings.api_key_for(Backend.OPENROUTER) == "openrouter-key"
    assert settings.api_key_for(Backend.ANTHROPIC) is None


def test_a_local_server_makes_localhost_available(env):
    registry = LLMRegistry()
    assert Backend.LOCALHOST not in registry.backends()

    registry.set_local_server("http://localhost:11434/v1")

    assert Backend.LOCALHOST in registry.backends()
    llm = registry.get(Backend.LOCALHOST, "llama3.2")
    assert "localhost:11434" in str(llm.raw.base_url)
    assert llm.raw.api_key == "not-needed"


def test_a_new_local_server_url_replaces_the_client(env):
    registry = LLMRegistry()
    registry.set_local_server("http://localhost:11434/v1")
    registry.get(Backend.LOCALHOST, "llama3.2")

    registry.set_local_server("http://localhost:8000/v1", "local-key")

    llm = registry.get(Backend.LOCALHOST, "qwen")
    assert "localhost:8000" in str(llm.raw.base_url)
    assert llm.raw.api_key == "local-key"


def test_clearing_the_local_server_makes_localhost_unavailable(env):
    registry = LLMRegistry()
    registry.set_local_server("http://localhost:11434/v1")
    registry.get(Backend.LOCALHOST, "llama3.2")

    registry.clear_local_server()

    assert Backend.LOCALHOST not in registry.backends()
    with pytest.raises(BackendUnavailableError, match="local server"):
        registry.get(Backend.LOCALHOST, "llama3.2")


def test_an_agents_own_localhost_llm_outlives_the_local_server(env):
    own = LLM(model="mine", backend=Backend.LOCALHOST, base_url="http://127.0.0.1:1/v1")
    registry = LLMRegistry([own])
    registry.clear_local_server()
    assert Backend.LOCALHOST in registry.backends()
    assert "127.0.0.1:1" in str(registry.get(Backend.LOCALHOST, "other").raw.base_url)

    registry.set_local_server("http://localhost:11434/v1")
    assert "11434" in str(registry.get(Backend.LOCALHOST, "llama").raw.base_url)
    assert registry.get(Backend.LOCALHOST, "x", default=own).raw is own.raw

    registry.clear_local_server()
    assert "127.0.0.1:1" in str(registry.get(Backend.LOCALHOST, "other").raw.base_url)

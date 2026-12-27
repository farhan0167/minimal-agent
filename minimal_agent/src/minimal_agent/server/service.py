"""Small helpers the routes share."""

from ..agent import Agent
from ..llm import LLMRegistry
from .schemas import SessionDefault
from .session_defaults import SessionDefaults


def display_name(name: str) -> str:
    return name.replace("_", " ").replace("-", " ").title()


async def session_default(
    name: str, agent: Agent, defaults: SessionDefaults, llms: LLMRegistry
) -> SessionDefault:
    """What a new session of the agent starts on: the model saved for it,
    unless its backend can no longer be built, else the agent's own."""
    saved = await defaults.get(name)
    if saved is not None and saved[0] in llms.backends():
        backend, model = saved
        return SessionDefault(backend=str(backend), model=model, saved=True)
    return SessionDefault(
        backend=str(agent.llm.backend), model=agent.llm.model, saved=False
    )

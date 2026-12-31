"""Which registered agent owns a session, saved with the session in its
Storage so a later process can load it with the right agent."""

from collections.abc import Mapping

from ..agent import Agent, Session, SessionNotFoundError, Storage
from ..agent.wakeup import WakeupFacet
from ..prompt import Value

__all__ = [
    "SessionNotFoundError",
    "UnknownAgentError",
    "create_session",
    "find_owner",
    "named_agents",
    "open_session",
    "resolve_agent",
]


class UnknownAgentError(LookupError):
    """The requested agent name is not in the registry."""


def named_agents(agents: Agent | dict[str, Agent]) -> dict[str, Agent]:
    """The registry: agents by name. A single agent is named "default"; a
    dict is used as it is. Every process that shares sessions must name its
    agents the same."""
    if isinstance(agents, Agent):
        return {"default": agents}
    if not agents:
        raise ValueError("At least one agent is needed")
    return agents


def resolve_agent(agents: dict[str, Agent], name: str | None) -> tuple[str, Agent]:
    """Return (name, agent). A None name is allowed only when exactly one
    agent is registered."""
    if name is None:
        if len(agents) == 1:
            return next(iter(agents.items()))
        raise UnknownAgentError(
            "Multiple agents are registered — specify one of: "
            + ", ".join(sorted(agents))
        )
    try:
        return name, agents[name]
    except KeyError:
        raise UnknownAgentError(
            f"Unknown agent {name!r} — registered: " + ", ".join(sorted(agents))
        ) from None


async def create_session(
    agents: dict[str, Agent],
    agent_name: str | None,
    *,
    backend: str | None = None,
    model: str | None = None,
    variables: Mapping[str, Value] | None = None,
) -> tuple[str, Session]:
    name, agent = resolve_agent(agents, agent_name)
    session = await agent.create_session(
        backend=backend, model=model, variables=variables
    )
    storage = agent.session_manager.storage
    storage.save_agent_name(session.session_id, name)
    await storage.flush()
    return name, session


async def find_owner(agents: dict[str, Agent], session_id: str) -> Agent:
    """The registered agent that owns the session. Raises
    SessionNotFoundError if none does."""
    storages: dict[int, Storage] = {
        id(agent.session_manager.storage): agent.session_manager.storage
        for agent in agents.values()
    }
    for storage in storages.values():
        name = await storage.read_agent_name(session_id)
        if name is not None:
            _, agent = resolve_agent(agents, name)
            return agent
    raise SessionNotFoundError(f"No session {session_id!r} for the registered agents")


async def open_session(
    agents: dict[str, Agent], session_id: str, *, wakeup: WakeupFacet | None = None
) -> tuple[Agent, Session]:
    agent = await find_owner(agents, session_id)
    return agent, await agent.load_session(session_id, wakeup=wakeup)

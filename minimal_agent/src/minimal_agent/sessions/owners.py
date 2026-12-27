"""Which registered agent owns a session, recorded in agent_type.json in the
session's folder so a later process can load it with the right agent."""

import json

from ..agent import Agent, Session, SessionManager
from ..agent.wakeup import WakeupFacet

OWNER_FILE = "agent_type.json"


class UnknownAgentError(LookupError):
    """The requested agent name is not in the registry."""


class SessionNotFoundError(LookupError):
    """No registered agent's sessions folder holds this session."""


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


def save_agent_name(manager: SessionManager, session_id: str, name: str) -> None:
    owner_file = manager.base_dir / session_id / OWNER_FILE
    owner_file.write_text(json.dumps({"agent_type": name}))


def load_agent_name(manager: SessionManager, session_id: str) -> str:
    owner_file = manager.base_dir / session_id / OWNER_FILE
    if not owner_file.exists():
        raise FileNotFoundError(f"{OWNER_FILE} not found for session {session_id}")
    return json.loads(owner_file.read_text())["agent_type"]


async def create_session(
    agents: dict[str, Agent],
    agent_name: str | None,
    *,
    backend: str | None = None,
    model: str | None = None,
) -> tuple[str, Session]:
    name, agent = resolve_agent(agents, agent_name)
    session = await agent.create_session(backend=backend, model=model)
    save_agent_name(agent.session_manager, session.session_id, name)
    return name, session


def find_owner(agents: dict[str, Agent], session_id: str) -> Agent:
    managers = {id(a.session_manager): a.session_manager for a in agents.values()}
    for manager in managers.values():
        if (manager.base_dir / session_id / OWNER_FILE).exists():
            _, agent = resolve_agent(agents, load_agent_name(manager, session_id))
            return agent
    raise SessionNotFoundError(f"No session {session_id!r} for the registered agents")


async def open_session(
    agents: dict[str, Agent], session_id: str, *, wakeup: WakeupFacet | None = None
) -> tuple[Agent, Session]:
    agent = find_owner(agents, session_id)
    return agent, await agent.load_session(session_id, wakeup=wakeup)

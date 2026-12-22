"""Session lifecycle against live registered agents.

The example server rebuilt agents per-request from config modules; here
the App holds live Agent instances, so lifecycle reduces to: resolve the
registry entry, delegate to the agent's own session factories, and keep
an agent_type.json sidecar so resumed sessions route back to the same
registry entry.
"""

from ..agent import Agent, Session, SessionManager
from ..sessions.owners import load_agent_name, resolve_agent, save_agent_name

DEFAULT_AGENT_NAME = "default"


def display_name(name: str) -> str:
    return name.replace("_", " ").replace("-", " ").title()


# --- Session lifecycle ---


async def create_session(
    agents: dict[str, Agent],
    manager: SessionManager,
    agent_name: str | None,
) -> tuple[str, Session]:
    """Create a session on the named agent and record which agent owns it."""
    name, agent = resolve_agent(agents, agent_name)
    session = await agent.create_session()
    save_agent_name(manager, session.session_id, name)
    return name, session


async def resume_session(
    agents: dict[str, Agent],
    manager: SessionManager,
    session_id: str,
) -> tuple[Agent, Session]:
    """Route a session back to its live agent and resume it.

    agent.load_session() rebuilds the system prompt fresh and validates
    that the session's model/backend/workspace still match the agent —
    a mismatch (e.g. the user changed the model in their app file)
    surfaces as SessionConfigMismatchError.
    """
    name = load_agent_name(manager, session_id)
    _, agent = resolve_agent(agents, name)
    session = await agent.load_session(session_id)
    return agent, session

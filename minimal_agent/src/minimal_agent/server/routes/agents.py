"""Agent routes: the listing, and the model each agent's new sessions start
on (the UI's Settings)."""

from fastapi import APIRouter, Depends, HTTPException

from ...agent import Agent
from ...llm import LLMRegistry
from ..deps import get_agents, get_llms, get_session_defaults
from ..schemas import SessionDefault, SessionDefaultRequest
from ..service import display_name, session_default
from ..session_defaults import SessionDefaults

router = APIRouter(tags=["agents"])


@router.get("/agents")
async def list_agents_route(agents: dict[str, Agent] = Depends(get_agents)):
    return {
        "agents": [
            {"name": name, "display_name": display_name(name)} for name in agents
        ]
    }


def _agent(agents: dict[str, Agent], name: str) -> Agent:
    try:
        return agents[name]
    except KeyError:
        raise HTTPException(status_code=404, detail=f"Unknown agent {name!r}") from None


@router.put("/agents/{name}/session-default", response_model=SessionDefault)
async def set_session_default_route(
    name: str,
    req: SessionDefaultRequest,
    agents: dict[str, Agent] = Depends(get_agents),
    llms: LLMRegistry = Depends(get_llms),
    defaults: SessionDefaults = Depends(get_session_defaults),
):
    """Start the agent's new sessions on this model. Sessions already open
    keep their own. A backend the server can't build is refused with 400."""
    agent = _agent(agents, name)
    if req.backend not in llms.backends():
        raise HTTPException(
            status_code=400, detail=f"Backend {req.backend.value!r} is not available"
        )
    await defaults.set(name, req.backend, req.model.strip())
    return await session_default(name, agent, defaults, llms)


@router.delete("/agents/{name}/session-default", response_model=SessionDefault)
async def reset_session_default_route(
    name: str,
    agents: dict[str, Agent] = Depends(get_agents),
    llms: LLMRegistry = Depends(get_llms),
    defaults: SessionDefaults = Depends(get_session_defaults),
):
    """Go back to starting new sessions on the agent's own LLM."""
    agent = _agent(agents, name)
    await defaults.clear(name)
    return await session_default(name, agent, defaults, llms)

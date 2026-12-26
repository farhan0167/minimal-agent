"""Server config route — the facts a UI needs before creating a session."""

from importlib.metadata import PackageNotFoundError, version

from fastapi import APIRouter, Depends

from ...agent import Agent
from ...llm import LLMRegistry
from ..deps import get_agents, get_llms, get_session_defaults
from ..schemas import AgentInfo, ConfigResponse
from ..service import display_name, session_default
from ..session_defaults import SessionDefaults

router = APIRouter(tags=["config"])


def _version() -> str:
    try:
        return version("minimal-agent")
    except PackageNotFoundError:
        return "unknown"


@router.get("/config", response_model=ConfigResponse)
async def get_config(
    agents: dict[str, Agent] = Depends(get_agents),
    llms: LLMRegistry = Depends(get_llms),
    defaults: SessionDefaults = Depends(get_session_defaults),
):
    return ConfigResponse(
        version=_version(),
        agents=[
            AgentInfo(
                name=name,
                display_name=display_name(name),
                workspace_root=(
                    str(agent.workspace_root) if agent.workspace_root else None
                ),
                model=agent.llm.model,
                backend=str(agent.llm.backend),
                tools=[t.name for t in agent.tools],
                session_default=session_default(name, agent, defaults, llms),
            )
            for name, agent in agents.items()
        ],
        default_agent=next(iter(agents)) if len(agents) == 1 else None,
        backends=[str(backend) for backend in llms.backends()],
    )

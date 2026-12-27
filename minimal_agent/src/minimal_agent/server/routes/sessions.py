"""Session CRUD routes."""

from fastapi import APIRouter, Depends, HTTPException, Response

from ...agent import SessionManager, SessionMeta
from ...config import Backend
from ...llm import LLMRegistry
from ...sessions import (
    SessionBusyError,
    SessionClient,
    SessionNotFoundError,
    UnknownAgentError,
)
from ...sessions.owners import load_agent_name, resolve_agent
from ..deps import get_client, get_llms, get_manager, get_session_defaults
from ..schemas import CreateSessionRequest, SessionListResponse, SessionResponse
from ..service import session_default
from ..session_defaults import SessionDefaults

router = APIRouter(prefix="/sessions", tags=["sessions"])


def _agent_name_or_none(manager: SessionManager, session_id: str) -> str | None:
    """Sessions written by other consumers of the store have no sidecar —
    list/get views tolerate that instead of failing the whole response."""
    try:
        return load_agent_name(manager, session_id)
    except FileNotFoundError:
        return None


def _session_response(session: SessionMeta, agent: str | None) -> SessionResponse:
    return SessionResponse(
        session_id=session.session_id,
        workspace_root=session.workspace_root,
        agent=agent,
        model=session.model,
        backend=session.backend,
        created_at=session.created_at,
        updated_at=session.updated_at,
        usage=session.usage.model_dump() if session.usage else None,
    )


@router.post("", status_code=201, response_model=SessionResponse)
async def create_session_route(
    req: CreateSessionRequest,
    client: SessionClient = Depends(get_client),
    manager: SessionManager = Depends(get_manager),
    llms: LLMRegistry = Depends(get_llms),
    defaults: SessionDefaults = Depends(get_session_defaults),
):
    """The session starts on the model Settings saved for its agent, if
    any, else on the agent's own LLM."""
    try:
        name, agent = resolve_agent(client.agents, req.agent)
        start = await session_default(name, agent, defaults, llms)
        session_id = await client.create(
            name,
            backend=Backend(start.backend) if start.saved else None,
            model=start.model if start.saved else None,
        )
    except UnknownAgentError as e:
        # No name on a multi-agent App is a malformed request; a name that
        # isn't registered is a missing resource.
        raise HTTPException(
            status_code=422 if req.agent is None else 404, detail=str(e)
        ) from e
    except ValueError as e:
        # e.g. the agent was constructed without a workspace_root.
        raise HTTPException(status_code=422, detail=str(e)) from e
    return _session_response(
        manager.read_meta(session_id), agent=load_agent_name(manager, session_id)
    )


@router.get("", response_model=SessionListResponse)
async def list_sessions_route(manager: SessionManager = Depends(get_manager)):
    return SessionListResponse(
        sessions=[
            _session_response(meta, agent=_agent_name_or_none(manager, meta.session_id))
            for meta in manager.list_sessions()
        ]
    )


@router.get("/{session_id}", response_model=SessionResponse)
async def get_session_route(
    session_id: str,
    manager: SessionManager = Depends(get_manager),
):
    try:
        meta = manager.read_meta(session_id)
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail="Session not found") from e
    return _session_response(meta, agent=_agent_name_or_none(manager, session_id))


@router.delete("/{session_id}", status_code=204)
async def delete_session_route(
    session_id: str, client: SessionClient = Depends(get_client)
):
    """Delete the transcript and everything queued. Refused with 409 while
    the agent is running: stop it first."""
    try:
        await client.delete(session_id)
    except SessionNotFoundError as e:
        raise HTTPException(status_code=404, detail="Session not found") from e
    except SessionBusyError as e:
        raise HTTPException(
            status_code=409, detail="The agent is running. Stop it first."
        ) from e
    return Response(status_code=204)

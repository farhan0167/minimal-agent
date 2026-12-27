"""The local server the `localhost` backend talks to (the UI's Settings)."""

from fastapi import APIRouter, Depends, HTTPException, Response

from ...llm.local_server import (
    LocalServerStore,
    LocalServerUnreachableError,
    check_local_server,
)
from ..deps import get_local_server
from ..schemas import LocalServerRequest, LocalServerSaved

router = APIRouter(prefix="/local-server", tags=["settings"])


@router.put("", response_model=LocalServerSaved)
async def set_local_server_route(
    req: LocalServerRequest,
    store: LocalServerStore = Depends(get_local_server),
):
    """Point the localhost backend at this server, after checking that it
    answers GET /models (400 if not). Sessions on localhost use it from
    their next run."""
    saved = await store.get()
    if req.api_key is None:
        api_key = saved[1] if saved else None
    else:
        api_key = req.api_key or None
    try:
        models = await check_local_server(req.base_url, api_key)
    except LocalServerUnreachableError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    await store.set(req.base_url, api_key)
    return LocalServerSaved(
        base_url=req.base_url, has_api_key=api_key is not None, models=models
    )


@router.delete("", status_code=204)
async def clear_local_server_route(
    store: LocalServerStore = Depends(get_local_server),
):
    """Forget the local server. Sessions on localhost fall back to their
    agent's own model."""
    await store.clear()
    return Response(status_code=204)

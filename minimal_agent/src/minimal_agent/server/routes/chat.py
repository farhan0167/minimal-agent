"""Chat routes: send messages, watch what the agent does, stop it.

A worker in this process runs the agents; these routes only talk to the
App's SessionClient.
"""

import asyncio
import base64
import io
import json
from collections.abc import AsyncIterator
from dataclasses import asdict

import anyio
from fastapi import APIRouter, Depends, HTTPException, Response
from sse_starlette.sse import EventSourceResponse

from ...llm import BackendUnavailableError
from ...llm.types import ContentPart, ImagePart, ImageUrl, TextPart
from ...sessions import (
    ApprovalNotFoundError,
    SessionClient,
    SessionEvent,
    SessionNotFoundError,
)
from ...sessions.approvals import approval_data
from ...sessions.owners import find_owner
from ..deps import get_client
from ..schemas import (
    AttachmentContent,
    AwaitingApproval,
    DecideRequest,
    DecideResponse,
    MessageResponse,
    PublishRequest,
    PublishResponse,
    SendMessageRequest,
    SendMessageResponse,
    SessionStateResponse,
)

# PDF attachments need pdf2image (and system poppler underneath) — too
# heavy to require of every server user, so support is feature-detected.
try:
    from pdf2image import convert_from_bytes

    _PDF_SUPPORT = True
except ImportError:
    _PDF_SUPPORT = False

_PDF_UNAVAILABLE = (
    "PDF attachments require the pdf2image package and poppler "
    '(pip install "mini-agent-kit[pdf]"; apt/brew install poppler)'
)

router = APIRouter(prefix="/sessions", tags=["chat"])


def _not_found() -> HTTPException:
    return HTTPException(status_code=404, detail="Session not found")


def _pdf_to_image_parts(data_uri: str) -> list[ImagePart]:
    """Convert a base64 PDF data URI into ImageParts (one per page)."""
    _, b64data = data_uri.split(",", 1)
    images = convert_from_bytes(base64.b64decode(b64data))
    parts: list[ImagePart] = []
    for page_img in images:
        buf = io.BytesIO()
        page_img.save(buf, format="PNG")
        img_b64 = base64.b64encode(buf.getvalue()).decode()
        parts.append(
            ImagePart(image_url=ImageUrl(url=f"data:image/png;base64,{img_b64}"))
        )
    return parts


def _attachment_to_image_parts(att: AttachmentContent) -> list[ImagePart]:
    if att.mime_type == "application/pdf":
        return _pdf_to_image_parts(att.data)
    return [ImagePart(image_url=ImageUrl(url=att.data, detail=att.detail))]


def _message_content(req: SendMessageRequest) -> str | list[ContentPart]:
    if not req.attachments:
        return req.message
    if not _PDF_SUPPORT and any(
        att.mime_type == "application/pdf" for att in req.attachments
    ):
        raise HTTPException(status_code=422, detail=_PDF_UNAVAILABLE)
    content: list[ContentPart] = [TextPart(text=req.message)]
    for att in req.attachments:
        content.extend(_attachment_to_image_parts(att))
    return content


@router.post(
    "/{session_id}/messages", status_code=202, response_model=SendMessageResponse
)
async def send_message_route(
    session_id: str,
    req: SendMessageRequest,
    client: SessionClient = Depends(get_client),
):
    """Queue a message. If the agent is working, it sees the message once
    its current tool calls finish; otherwise it starts a run. The reply
    comes on GET /sessions/{id}/events. A backend the server can't build
    is refused with 400."""
    content = _message_content(req)
    try:
        item_id = await client.send(
            session_id,
            content,
            dedupe_key=req.dedupe_key,
            reasoning=req.reasoning,
            effort=req.effort,
            backend=req.backend,
            model=req.model,
        )
    except SessionNotFoundError as e:
        raise _not_found() from e
    except BackendUnavailableError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return SendMessageResponse(item_id=item_id)


@router.get("/{session_id}/messages", response_model=SessionStateResponse)
async def session_state_route(
    session_id: str, client: SessionClient = Depends(get_client)
):
    try:
        state = await client.state(session_id)
    except SessionNotFoundError as e:
        raise _not_found() from e
    return SessionStateResponse(
        messages=[
            MessageResponse(**m.model_dump(exclude_none=True)) for m in state.transcript
        ],
        pending=state.pending,
        awaiting_approval=[
            AwaitingApproval(**approval_data(r)) for r in state.awaiting_approval
        ],
        running=state.running,
        seq=state.seq,
    )


@router.get("/{session_id}/events")
async def watch_route(
    session_id: str, after: int = 0, client: SessionClient = Depends(get_client)
):
    """Server-sent events, live. Each event's name is its type, its id is
    its seq, and its data is the whole event as JSON."""
    try:
        await find_owner(client.agents, session_id)
    except SessionNotFoundError as e:
        raise _not_found() from e
    events = client.watch(session_id, after=after)
    shutdown = anyio.Event()
    return EventSourceResponse(
        _to_sse(events, shutdown), shutdown_event=shutdown, shutdown_grace_period=1
    )


async def _to_sse(
    events: AsyncIterator[SessionEvent], shutdown: anyio.Event
) -> AsyncIterator[dict]:
    """The events as SSE messages, until the server shuts down. Ending on
    shutdown closes the response cleanly instead of having it cancelled."""
    iterator = aiter(events)
    stopping = asyncio.ensure_future(shutdown.wait())
    try:
        while True:
            next_event = asyncio.ensure_future(anext(iterator))
            await asyncio.wait(
                {next_event, stopping}, return_when=asyncio.FIRST_COMPLETED
            )
            if not next_event.done():
                next_event.cancel()
                return
            event = next_event.result()
            yield {
                "event": event.type,
                "id": str(event.seq),
                "data": json.dumps(asdict(event)),
            }
    finally:
        stopping.cancel()


@router.post(
    "/{session_id}/compact", status_code=202, response_model=SendMessageResponse
)
async def compact_route(session_id: str, client: SessionClient = Depends(get_client)):
    """Summarize the older part of the conversation, so later calls send the
    summary in its place. Runs once the current run ends; the result comes
    on GET /sessions/{id}/events as compaction.started and compaction.done."""
    try:
        item_id = await client.compact(session_id)
    except SessionNotFoundError as e:
        raise _not_found() from e
    return SendMessageResponse(item_id=item_id)


@router.post("/{session_id}/stop", status_code=204)
async def stop_route(session_id: str, client: SessionClient = Depends(get_client)):
    """End the current run. A reply being written is cut off; a running
    tool call finishes first."""
    try:
        await client.stop(session_id)
    except SessionNotFoundError as e:
        raise _not_found() from e
    return Response(status_code=204)


@router.delete("/{session_id}/items/{item_id}", status_code=204)
async def cancel_item_route(
    session_id: str, item_id: str, client: SessionClient = Depends(get_client)
):
    """Take back a queued message before the agent sees it."""
    try:
        pending = await client.pending(session_id)
    except SessionNotFoundError as e:
        raise _not_found() from e
    if not any(item.id == item_id for item in pending):
        raise HTTPException(status_code=404, detail="No pending item with this id")
    await client.cancel(item_id)
    return Response(status_code=204)


@router.post(
    "/{session_id}/approvals/{tool_call_id}",
    status_code=202,
    response_model=DecideResponse,
)
async def decide_route(
    session_id: str,
    tool_call_id: str,
    req: DecideRequest,
    client: SessionClient = Depends(get_client),
):
    """Allow or deny a tool call waiting for permission. If allowed, the
    call runs; either way the agent then carries on."""
    decide = client.approve if req.allowed else client.deny
    try:
        item_id = await decide(session_id, tool_call_id)
    except SessionNotFoundError as e:
        raise _not_found() from e
    except ApprovalNotFoundError as e:
        raise HTTPException(
            status_code=404, detail="No call with this id is waiting for approval"
        ) from e
    return DecideResponse(item_id=item_id)


events_router = APIRouter(tags=["chat"])


@events_router.post("/events", response_model=PublishResponse)
async def publish_route(
    req: PublishRequest, client: SessionClient = Depends(get_client)
):
    """Something happened: every session waiting for this event and key is
    woken with the text."""
    session_ids = await client.publish(req.event, req.text, req.key)
    return PublishResponse(session_ids=session_ids)

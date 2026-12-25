"""Approvals: a tool call that waits for the user's permission, and how the
worker applies their decision.

Nothing is stored for a waiting call besides the transcript: its result is
the PENDING_APPROVAL placeholder. The decision is an APPROVAL inbox item.
Applying it adds one message for the agent, tagged with the call's id, with
the call's real result when it was allowed.
"""

from ..agent import Agent, Session
from ..llm.types import ContentPart, Message, Role, TextPart, ToolCall
from ..tools import (
    PENDING_APPROVAL,
    Permission,
    PermissionCallback,
    PermissionRequest,
    ToolContext,
    dispatch,
)
from .feed import SessionEventType, SessionFeed
from .items import Claim, Decision


class ApprovalNotFoundError(LookupError):
    """No tool call with this id is waiting for the user's permission."""


def ask_later(feed: SessionFeed, claim: Claim) -> PermissionCallback:
    """The permission callback a worker runs the agent with: it tells
    watchers a call is waiting and pauses the run."""

    async def ask(request: PermissionRequest) -> Permission:
        await feed.publish(
            claim.session_id,
            SessionEventType.APPROVAL_REQUESTED,
            approval_data(request),
            run_id=claim.run_id,
        )
        return Permission.PENDING

    return ask


def awaiting_approval(agent: Agent, messages: list[Message]) -> list[PermissionRequest]:
    """The calls in this transcript still waiting for a decision, oldest
    first."""
    results = {
        m.tool_call_id: m.content
        for m in messages
        if m.role == Role.TOOL and m.tool_call_id is not None
    }
    answered = {
        tool_call_id
        for m in messages
        if m.role == Role.USER and (tool_call_id := _answers(m)) is not None
    }
    return [
        PermissionRequest(call, describe(agent, call))
        for m in messages
        if m.role == Role.ASSISTANT
        for call in m.tool_calls or []
        if results.get(call.id) == PENDING_APPROVAL and call.id not in answered
    ]


async def apply_decision(
    decision: Decision, agent: Agent, session: Session
) -> Message | None:
    """Run the call if it was allowed, and return the message telling the
    agent. None if the call isn't waiting, so a call is never run twice."""
    waiting = awaiting_approval(agent, session.context.store.messages)
    request = next(
        (r for r in waiting if r.tool_call.id == decision.tool_call_id), None
    )
    if request is None:
        return None
    quoted = f'"{request.description}"'
    if not decision.allowed:
        text = (
            f"The user denied {quoted}. Don't work around it. If you're not "
            "sure what they want, ask."
        )
        return _approval_message(request.tool_call, text, [])
    result, parts = await dispatch(
        request.tool_call,
        {tool.name: tool for tool in agent.tools},
        ToolContext(session=session.context.session),
    )
    text = f"The user approved {quoted}. Result:\n{result.content}"
    return _approval_message(request.tool_call, text, parts)


def describe(agent: Agent, call: ToolCall) -> str:
    """The tool's permission_description() for this call, or the tool's
    name if the agent no longer has it or the arguments no longer fit."""
    tool = next((t for t in agent.tools if t.name == call.name), None)
    if tool is None:
        return call.name
    try:
        return tool.permission_description(tool.input_schema(**call.arguments))
    except ValueError:
        return call.name


def approval_data(request: PermissionRequest) -> dict:
    return {
        "tool_call_id": request.tool_call.id,
        "description": request.description,
    }


_TAG_START = '<approval tool_call_id="'


def _approval_message(call: ToolCall, text: str, parts: list[ContentPart]) -> Message:
    tagged = f'{_TAG_START}{call.id}">\n{text}\n</approval>'
    if not parts:
        return Message(role=Role.USER, content=tagged)
    return Message(role=Role.USER, content=[TextPart(text=tagged), *parts])


def _answers(message: Message) -> str | None:
    """The id of the call this message is the approval for, if it is one."""
    content = message.content
    if isinstance(content, list):
        content = next((p.text for p in content if isinstance(p, TextPart)), None)
    if not isinstance(content, str) or not content.startswith(_TAG_START):
        return None
    return content[len(_TAG_START) :].split('"', 1)[0]

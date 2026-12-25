"""Tests for `tools.dispatcher.dispatch`.

Covers every branch the dispatcher can take: unknown tool, Pydantic
validation failure, semantic validation failure, tool raising, and the
happy path. Tools are built inline — no agent loop required.
"""

from typing import ClassVar

import pytest
from pydantic import BaseModel

from minimal_agent.agent.scope import NullScope
from minimal_agent.agent.view import SessionView
from minimal_agent.events import EventEmitter, ToolEnd, ToolStart, ToolStatus
from minimal_agent.llm.types import Role, ToolCall
from minimal_agent.tools import (
    PENDING_APPROVAL,
    BaseTool,
    Permission,
    PermissionRequest,
    ToolContext,
    ValidationErr,
    ValidationOk,
    ValidationResult,
    dispatch,
)


class EchoInput(BaseModel):
    """Echo the given text back."""

    text: str


class EchoTool(BaseTool[EchoInput, str]):
    name: ClassVar[str] = "echo"
    input_schema: ClassVar[type[BaseModel]] = EchoInput
    is_read_only: ClassVar[bool] = True

    async def invoke(self, args: EchoInput, ctx: ToolContext) -> str:
        return args.text


class BoomTool(BaseTool[EchoInput, str]):
    name: ClassVar[str] = "boom"
    input_schema: ClassVar[type[BaseModel]] = EchoInput

    async def invoke(self, args: EchoInput, ctx: ToolContext) -> str:
        raise RuntimeError("kaboom")


class RejectingTool(BaseTool[EchoInput, str]):
    name: ClassVar[str] = "rejecting"
    input_schema: ClassVar[type[BaseModel]] = EchoInput

    async def validate(self, args: EchoInput, ctx: ToolContext) -> ValidationResult:
        return ValidationErr(message="nope")

    async def invoke(self, args: EchoInput, ctx: ToolContext) -> str:
        return "unreachable"


def _call(name: str, arguments: dict) -> ToolCall:
    return ToolCall(id="call_1", name=name, arguments=arguments)


async def test_happy_path_renders_result():
    tools = {"echo": EchoTool()}
    msg, parts = await dispatch(_call("echo", {"text": "hi"}), tools, ToolContext())
    assert msg.role == Role.TOOL
    assert msg.tool_call_id == "call_1"
    assert msg.content == "hi"
    # Text-only tool contributes no relocatable parts.
    assert parts == []


class PartsInput(BaseModel):
    """No fields."""


class PartsTool(BaseTool[PartsInput, str]):
    """Tool that emits a relocatable content part alongside its text."""

    name: ClassVar[str] = "parts"
    input_schema: ClassVar[type[BaseModel]] = PartsInput

    async def invoke(self, args: PartsInput, ctx: ToolContext) -> str:
        return "pointer"

    def render_parts_for_assistant(self, out: str):
        from minimal_agent.llm.types import ImagePart, ImageUrl

        return [ImagePart(image_url=ImageUrl(url="data:image/png;base64,Z"))]


async def test_multimodal_tool_returns_parts():
    tools = {"parts": PartsTool()}
    msg, parts = await dispatch(_call("parts", {}), tools, ToolContext())
    assert msg.content == "pointer"
    assert len(parts) == 1
    assert parts[0].image_url.url == "data:image/png;base64,Z"


async def test_error_path_returns_empty_parts():
    tools = {"boom": BoomTool()}
    _, parts = await dispatch(_call("boom", {"text": "x"}), tools, ToolContext())
    assert parts == []


async def test_unknown_tool_returns_error_message():
    msg, _ = await dispatch(_call("missing", {}), {}, ToolContext())
    assert msg.role == Role.TOOL
    assert "unknown tool" in msg.content
    assert "'missing'" in msg.content


async def test_pydantic_validation_failure_surfaced():
    tools = {"echo": EchoTool()}
    # Missing required `text` field.
    msg, _ = await dispatch(_call("echo", {}), tools, ToolContext())
    assert "invalid arguments" in msg.content


async def test_semantic_validation_failure_surfaced():
    tools = {"rejecting": RejectingTool()}
    msg, _ = await dispatch(_call("rejecting", {"text": "x"}), tools, ToolContext())
    assert "validation failed" in msg.content
    assert "nope" in msg.content


async def test_invoke_exception_becomes_error_message():
    """A raising tool must not bring down the dispatcher — the model sees
    the error and can recover."""
    tools = {"boom": BoomTool()}
    msg, _ = await dispatch(_call("boom", {"text": "x"}), tools, ToolContext())
    assert msg.role == Role.TOOL
    assert "tool error" in msg.content
    assert "RuntimeError" in msg.content
    assert "kaboom" in msg.content


async def test_validation_ok_default_allows_invoke():
    """Default `validate` returns ValidationOk — happy path should reach invoke."""
    result = await EchoTool().validate(EchoInput(text="x"), ToolContext())
    assert isinstance(result, ValidationOk)


# -- Permission tests --------------------------------------------------------


class PermissionTool(BaseTool[EchoInput, str]):
    """A tool that always requires permission."""

    name: ClassVar[str] = "guarded"
    input_schema: ClassVar[type[BaseModel]] = EchoInput

    async def invoke(self, args: EchoInput, ctx: ToolContext) -> str:
        return args.text

    def needs_permission(self, args: EchoInput) -> bool:
        return True

    def permission_description(self, args: EchoInput) -> str:
        return f"Echo '{args.text}'"


async def test_permission_denied_blocks_invoke():
    """When the callback denies, the tool is not executed."""

    async def deny(_request: PermissionRequest) -> Permission:
        return Permission.DENY

    ctx = ToolContext(permission_callback=deny)
    tools = {"guarded": PermissionTool()}
    msg, _ = await dispatch(_call("guarded", {"text": "secret"}), tools, ctx)
    assert "permission denied" in msg.content
    assert "guarded" in msg.content


async def test_permission_allowed_executes():
    """When the callback allows, the tool runs normally."""

    async def allow(_request: PermissionRequest) -> Permission:
        return Permission.ALLOW

    ctx = ToolContext(permission_callback=allow)
    tools = {"guarded": PermissionTool()}
    msg, _ = await dispatch(_call("guarded", {"text": "hello"}), tools, ctx)
    assert msg.content == "hello"


async def test_anything_but_allow_is_a_denial():
    async def old_style(_request: PermissionRequest) -> bool:
        return True

    ctx = ToolContext(permission_callback=old_style)
    msg, _ = await dispatch(
        _call("guarded", {"text": "x"}), {"guarded": PermissionTool()}, ctx
    )
    assert msg.content == "permission denied: user rejected guarded"


async def test_permission_not_checked_when_no_callback():
    """When no callback is set, tools that need permission still execute."""
    ctx = ToolContext()  # no callback
    tools = {"guarded": PermissionTool()}
    msg, _ = await dispatch(_call("guarded", {"text": "hello"}), tools, ctx)
    assert msg.content == "hello"


async def test_permission_not_checked_when_tool_doesnt_need_it():
    """Tools that return needs_permission=False skip the callback entirely."""
    called = False

    async def should_not_be_called(_request: PermissionRequest) -> Permission:
        nonlocal called
        called = True
        return Permission.ALLOW

    ctx = ToolContext(permission_callback=should_not_be_called)
    tools = {"echo": EchoTool()}
    msg, _ = await dispatch(_call("echo", {"text": "hi"}), tools, ctx)
    assert msg.content == "hi"
    assert not called


async def test_permission_callback_receives_the_call_and_description():
    received: list[PermissionRequest] = []

    async def capture(request: PermissionRequest) -> Permission:
        received.append(request)
        return Permission.ALLOW

    ctx = ToolContext(permission_callback=capture)
    tools = {"guarded": PermissionTool()}
    call = _call("guarded", {"text": "yo"})
    await dispatch(call, tools, ctx)
    assert received == [PermissionRequest(call, "Echo 'yo'")]


async def test_pending_permission_pauses_the_run_without_running_the_tool():
    ran = False

    class Guarded(PermissionTool):
        async def invoke(self, args: EchoInput, ctx: ToolContext) -> str:
            nonlocal ran
            ran = True
            return args.text

    async def later(_request: PermissionRequest) -> Permission:
        return Permission.PENDING

    ctx = ToolContext(permission_callback=later)
    msg, parts = await dispatch(
        _call("guarded", {"text": "x"}), {"guarded": Guarded()}, ctx
    )
    assert msg.content == PENDING_APPROVAL
    assert msg.tool_call_id == "call_1"
    assert parts == []
    assert ctx.suspend.is_set()
    assert not ran


async def test_permission_callback_error_surfaces():
    """If the callback itself raises, the error is captured gracefully."""

    async def boom(_request: PermissionRequest) -> Permission:
        raise RuntimeError("prompt crashed")

    ctx = ToolContext(permission_callback=boom)
    tools = {"guarded": PermissionTool()}
    msg, _ = await dispatch(_call("guarded", {"text": "x"}), tools, ctx)
    assert "permission error" in msg.content
    assert "prompt crashed" in msg.content


# -- Event emission (tool.start / tool.end) -----------------------------------


class _Recorder:
    def __init__(self):
        self.envelopes = []

    def handle(self, env) -> None:
        self.envelopes.append(env)


def _recorded_ctx(**kwargs) -> tuple[ToolContext, "_Recorder"]:
    rec = _Recorder()
    scope = NullScope()
    scope.events = EventEmitter(sinks=[rec])
    ctx = ToolContext(session=SessionView(scope=scope), **kwargs)
    return ctx, rec


async def _deny(_request: PermissionRequest) -> Permission:
    return Permission.DENY


async def _later(_request: PermissionRequest) -> Permission:
    return Permission.PENDING


async def _crashing_callback(_request: PermissionRequest) -> Permission:
    raise RuntimeError("prompt crashed")


@pytest.mark.parametrize(
    ("tools", "call", "ctx_kwargs", "expected"),
    [
        pytest.param(
            {"echo": EchoTool()},
            ("echo", {"text": "hi"}),
            {},
            ToolStatus.OK,
            id="ok",
        ),
        pytest.param(
            {}, ("missing", {}), {}, ToolStatus.UNKNOWN_TOOL, id="unknown_tool"
        ),
        pytest.param(
            {"echo": EchoTool()},
            ("echo", {}),
            {},
            ToolStatus.INVALID_ARGS,
            id="invalid_args",
        ),
        pytest.param(
            {"rejecting": RejectingTool()},
            ("rejecting", {"text": "x"}),
            {},
            ToolStatus.VALIDATION_FAILED,
            id="validation_failed",
        ),
        pytest.param(
            {"guarded": PermissionTool()},
            ("guarded", {"text": "x"}),
            {"permission_callback": _crashing_callback},
            ToolStatus.PERMISSION_ERROR,
            id="permission_error",
        ),
        pytest.param(
            {"guarded": PermissionTool()},
            ("guarded", {"text": "x"}),
            {"permission_callback": _deny},
            ToolStatus.DENIED,
            id="denied",
        ),
        pytest.param(
            {"guarded": PermissionTool()},
            ("guarded", {"text": "x"}),
            {"permission_callback": _later},
            ToolStatus.PENDING,
            id="pending",
        ),
        pytest.param(
            {"boom": BoomTool()},
            ("boom", {"text": "x"}),
            {},
            ToolStatus.ERROR,
            id="error",
        ),
    ],
)
async def test_each_pipeline_exit_maps_to_its_status(tools, call, ctx_kwargs, expected):
    ctx, rec = _recorded_ctx(**ctx_kwargs)

    await dispatch(_call(*call), tools, ctx)

    end = next(e.event for e in rec.envelopes if isinstance(e.event, ToolEnd))
    assert end.status is expected


async def test_dispatch_emits_matched_start_end_pair():
    ctx, rec = _recorded_ctx()

    await dispatch(_call("echo", {"text": "hi"}), {"echo": EchoTool()}, ctx)

    start, end = (e.event for e in rec.envelopes)
    assert isinstance(start, ToolStart) and isinstance(end, ToolEnd)
    assert start.tool_call_id == end.tool_call_id == "call_1"
    assert start.name == end.name == "echo"
    assert end.duration_ms >= 0


async def test_dispatch_without_emitter_emits_nothing():
    # No events field set — the plain path all other tests exercise.
    msg, _ = await dispatch(
        _call("echo", {"text": "hi"}), {"echo": EchoTool()}, ToolContext()
    )
    assert msg.content == "hi"

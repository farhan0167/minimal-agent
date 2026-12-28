"""The `run_shell` tool — runs commands in the session's shell."""

from pathlib import Path

from ....shell import ShellResult
from ...base import BaseTool
from ...context import ToolContext
from ...results import ValidationErr, ValidationResult
from .._filesystem import truncate_text
from .helpers import NO_SHELL, is_command_safe, validate_command
from .schema import RunShellInput

DEFAULT_TIMEOUT_MS = 120_000  # 2 minutes


class RunShell(BaseTool[RunShellInput, ShellResult]):
    """Runs commands in ctx.session.shell, so a cd or export carries to the
    session's next command and is never seen by another session."""

    name = "run_shell"
    input_schema = RunShellInput
    is_read_only = False

    async def validate(self, args: RunShellInput, ctx: ToolContext) -> ValidationResult:
        if ctx.session.shell is None:
            return ValidationErr(NO_SHELL)
        if not args.command.strip():
            return ValidationErr("Command cannot be empty.")
        return validate_command(args.command, Path(ctx.session.shell.root))

    async def invoke(self, args: RunShellInput, ctx: ToolContext) -> ShellResult:
        timeout_ms = args.timeout or DEFAULT_TIMEOUT_MS
        result = await ctx.session.shell.run(
            args.command, timeout_seconds=timeout_ms / 1000
        )

        result.stdout, result.stdout_lines = truncate_text(result.stdout)
        result.stderr, result.stderr_lines = truncate_text(result.stderr)

        return result

    def needs_permission(self, args: RunShellInput) -> bool:
        return not is_command_safe(args.command)

    def permission_description(self, args: RunShellInput) -> str:
        cmd = args.command if len(args.command) <= 80 else args.command[:77] + "..."
        return f"Run shell command: {cmd}"

    def render_result_for_assistant(self, out: ShellResult) -> str:
        parts: list[str] = []
        if out.stdout.strip():
            parts.append(out.stdout.strip())
        if out.stderr.strip():
            parts.append(out.stderr.strip())
        if out.interrupted:
            parts.append("<error>Command was aborted before completion</error>")
        if not parts:
            return "(No output)"
        return "\n".join(parts)

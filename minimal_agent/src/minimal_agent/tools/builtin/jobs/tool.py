"""The `start_job`, `job_output` and `stop_job` tools: shell commands that
run in the background, in the session's shell."""

import logging
from pathlib import Path

from ....agent.wakeup import WakeupFacet
from ....shell import JobStatus, OnJobExit, Shell
from ...base import BaseTool
from ...context import ToolContext
from ...results import ValidationErr, ValidationOk, ValidationResult
from .._filesystem import truncate_text
from ..run_shell.helpers import NO_SHELL, is_command_safe, validate_command
from .helpers import NOTIFY_LINES, finished_notification, short_command, status_line
from .schema import JobOutputInput, StartJobInput, StopJobInput

logger = logging.getLogger(__name__)

OUTPUT_LINES = 200


def _needs_shell(ctx: ToolContext) -> ValidationResult:
    if ctx.session.shell is None:
        return ValidationErr(NO_SHELL)
    return ValidationOk()


def _notify_on_exit(
    shell: Shell, wakeup: WakeupFacet, session_id: str | None
) -> OnJobExit:
    async def notify(job_id: str) -> None:
        job = await shell.job(job_id, lines=NOTIFY_LINES)
        try:
            await wakeup.notify(finished_notification(job))
        except Exception:
            logger.exception(
                "Could not notify session %s that %s finished", session_id, job_id
            )

    return notify


class StartJob(BaseTool[StartJobInput, str]):
    """Starts a command in the background in the session's shell and
    returns its job id at once. Where the host can resume the session
    (ctx.session.wakeup.available), the session is notified when the job
    exits on its own."""

    name = "start_job"
    input_schema = StartJobInput

    async def validate(self, args: StartJobInput, ctx: ToolContext) -> ValidationResult:
        if ctx.session.shell is None:
            return ValidationErr(NO_SHELL)
        if not args.command.strip():
            return ValidationErr("Command cannot be empty.")
        return validate_command(args.command, Path(ctx.session.shell.root))

    async def invoke(self, args: StartJobInput, ctx: ToolContext) -> str:
        shell = ctx.session.shell
        wakeup = ctx.session.wakeup
        on_exit = (
            _notify_on_exit(shell, wakeup, ctx.session.id) if wakeup.available else None
        )
        job = await shell.start(args.command, on_exit=on_exit)
        if on_exit is not None:
            return (
                f"Started {job.id}. When it finishes you'll be woken with its result, "
                "so you can end your turn."
            )
        return f"Started {job.id}. Check on it with job_output."

    def needs_permission(self, args: StartJobInput) -> bool:
        return not is_command_safe(args.command)

    def permission_description(self, args: StartJobInput) -> str:
        return f"Run in the background: {short_command(args.command)}"


class JobOutput(BaseTool[JobOutputInput, str]):
    """Reports a job of this session: running, finished or stopped, then the
    last OUTPUT_LINES lines of its output."""

    name = "job_output"
    input_schema = JobOutputInput
    is_read_only = True

    async def validate(
        self, args: JobOutputInput, ctx: ToolContext
    ) -> ValidationResult:
        return _needs_shell(ctx)

    async def invoke(self, args: JobOutputInput, ctx: ToolContext) -> str:
        job = await ctx.session.shell.job(args.job_id, lines=OUTPUT_LINES)
        if job.line_count == 0:
            return f"{status_line(job)}\n(no output)"
        shown = min(job.line_count, OUTPUT_LINES)
        if shown == job.line_count:
            heading = "Output:"
        else:
            heading = f"Output (last {shown} of {job.line_count} lines):"
        output, _ = truncate_text(job.last_lines)
        return f"{status_line(job)}\n{heading}\n{output}"


class StopJob(BaseTool[StopJobInput, str]):
    """Stops a job of this session: SIGTERM to its process group, then
    SIGKILL if it is still alive after a short grace. No notification
    follows."""

    name = "stop_job"
    input_schema = StopJobInput

    async def validate(self, args: StopJobInput, ctx: ToolContext) -> ValidationResult:
        return _needs_shell(ctx)

    async def invoke(self, args: StopJobInput, ctx: ToolContext) -> str:
        shell = ctx.session.shell
        job = await shell.job(args.job_id, lines=0)
        if job.status is JobStatus.STOPPED:
            return f"{job.id} was already stopped."
        if job.status is JobStatus.FINISHED:
            return f"{job.id} already finished with exit code {job.exit_code}."
        await shell.stop(args.job_id)
        return f"Stopped {job.id}."

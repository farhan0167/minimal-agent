"""The `start_job`, `job_output` and `stop_job` tools: shell commands that
run in the background."""

from pathlib import Path

from ...base import BaseTool
from ...context import ToolContext
from ...results import ValidationErr, ValidationResult
from .._filesystem import truncate_text
from ..run_shell.helpers import is_command_safe, validate_command
from .jobs import JobStatus, registry, short_command, status_line
from .schema import JobOutputInput, StartJobInput, StopJobInput

OUTPUT_LINES = 200


class StartJob(BaseTool[StartJobInput, str]):
    """Starts a command in the workspace root, in its own process group, and
    returns its job id at once. Where the host can resume the session
    (ctx.session.wakeup.available), the session is notified when the job
    exits on its own."""

    name = "start_job"
    input_schema = StartJobInput

    def __init__(self, workspace_root: Path) -> None:
        self.workspace_root = workspace_root.resolve()

    async def validate(self, args: StartJobInput, ctx: ToolContext) -> ValidationResult:
        if not args.command.strip():
            return ValidationErr("Command cannot be empty.")
        return validate_command(args.command, self.workspace_root)

    async def invoke(self, args: StartJobInput, ctx: ToolContext) -> str:
        job = await registry.start(
            ctx.session.id, args.command, self.workspace_root, ctx.session.wakeup
        )
        if ctx.session.wakeup.available:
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

    async def invoke(self, args: JobOutputInput, ctx: ToolContext) -> str:
        job = registry.get(ctx.session.id, args.job_id)
        if job.line_count == 0:
            return f"{status_line(job)}\n(no output)"
        shown = min(job.line_count, OUTPUT_LINES)
        if shown == job.line_count:
            heading = "Output:"
        else:
            heading = f"Output (last {shown} of {job.line_count} lines):"
        output, _ = truncate_text(job.tail(OUTPUT_LINES))
        return f"{status_line(job)}\n{heading}\n{output}"


class StopJob(BaseTool[StopJobInput, str]):
    """Stops a job of this session: SIGTERM to its process group, then
    SIGKILL if it is still alive after a short grace. No notification
    follows."""

    name = "stop_job"
    input_schema = StopJobInput

    async def invoke(self, args: StopJobInput, ctx: ToolContext) -> str:
        job = registry.get(ctx.session.id, args.job_id)
        if job.status is JobStatus.STOPPED:
            return f"{job.id} was already stopped."
        if job.status is JobStatus.FINISHED:
            return f"{job.id} already finished with exit code {job.exit_code}."
        await job.stop()
        return f"Stopped {job.id}."

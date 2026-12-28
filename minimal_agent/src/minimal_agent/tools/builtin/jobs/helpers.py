"""How the job tools describe a job to the model."""

from ....shell import Job, JobStatus

NOTIFY_LINES = 20
NOTIFY_CHARS = 2000
SHORT_COMMAND_CHARS = 80


def short_command(command: str) -> str:
    if len(command) <= SHORT_COMMAND_CHARS:
        return command
    return command[: SHORT_COMMAND_CHARS - 3] + "..."


def finished_notification(job: Job) -> str:
    """For a job read with NOTIFY_LINES lines."""
    tail = job.last_lines[-NOTIFY_CHARS:]
    heading = (
        f"{job.id} finished with exit code {job.exit_code}: "
        f"{short_command(job.command)}"
    )
    if not tail:
        return f"{heading}\n(no output)"
    return f"{heading}\nLast lines of output:\n{tail}"


def format_duration(seconds: float) -> str:
    whole = int(seconds)
    if whole < 60:
        return f"{whole}s"
    if whole < 3600:
        return f"{whole // 60}m {whole % 60}s"
    return f"{whole // 3600}h {whole % 3600 // 60}m"


def status_line(job: Job) -> str:
    took = format_duration(job.seconds)
    command = short_command(job.command)
    match job.status:
        case JobStatus.RUNNING:
            return f"{job.id} is running (for {took}): {command}"
        case JobStatus.FINISHED:
            return (
                f"{job.id} finished with exit code {job.exit_code} "
                f"after {took}: {command}"
            )
        case JobStatus.STOPPED:
            return f"{job.id} was stopped after {took}: {command}"

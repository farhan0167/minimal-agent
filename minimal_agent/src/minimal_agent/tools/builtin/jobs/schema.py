"""Input schemas for the `start_job`, `job_output` and `stop_job` tools."""

from pydantic import BaseModel, Field


class StartJobInput(BaseModel):
    """Run a shell command in the background and get on with other work.
    Use it for something slow, such as a build, a test suite or a server;
    use run_shell for quick commands. Returns a job id at once. The reply
    says whether you'll get a notification when the job finishes, or must
    check on it with job_output. Jobs end if the agent's process restarts.
    """

    command: str = Field(..., description="The shell command to run.")


class JobOutputInput(BaseModel):
    """See whether a background job is still running, how it ended, and the
    last lines of its output."""

    job_id: str = Field(..., description='The id start_job gave, such as "job-1".')


class StopJobInput(BaseModel):
    """Stop a background job and everything it started. You get no
    notification for a stopped job."""

    job_id: str = Field(..., description='The id start_job gave, such as "job-1".')

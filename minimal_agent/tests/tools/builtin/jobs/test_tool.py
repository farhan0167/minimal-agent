"""The start_job, job_output and stop_job tools, run through the dispatcher."""

import asyncio
import logging
import time
from pathlib import Path

import pytest

from minimal_agent.agent import NullScope, SessionView, Workspace
from minimal_agent.llm.types import ToolCall
from minimal_agent.shell import LocalShell
from minimal_agent.shell import local as local_shell
from minimal_agent.tools import dispatch
from minimal_agent.tools.builtin.jobs import (
    JobOutput,
    JobOutputInput,
    StartJob,
    StartJobInput,
    StopJob,
    StopJobInput,
)
from minimal_agent.tools.context import ToolContext


class NotifyWakeup:
    def __init__(self, available: bool = True) -> None:
        self.available = available
        self.notifications: list[str] = []

    async def notify(self, text: str) -> None:
        self.notifications.append(text)


class FailingWakeup:
    available = True

    async def notify(self, text: str) -> None:
        raise RuntimeError("inbox is down")


@pytest.fixture
async def shell(tmp_path):
    shell = LocalShell(tmp_path)
    yield shell
    await shell.close()


def context(shell: LocalShell, wakeup=None, session_id: str = "s-1") -> ToolContext:
    return ToolContext(
        session=SessionView(
            scope=NullScope(),
            session_id=session_id,
            wakeup=wakeup,
            workspace=Workspace(shell=shell),
        )
    )


async def call(tool, ctx: ToolContext, **arguments) -> str:
    message, _ = await dispatch(
        ToolCall(id="call_1", name=tool.name, arguments=arguments),
        {tool.name: tool},
        ctx,
    )
    return message.content


async def finished(shell: LocalShell, job_id: str):
    await asyncio.wait_for(shell._jobs[job_id].watch_task, timeout=5)


async def test_a_finished_job_notifies_with_its_exit_code_and_output(
    tmp_path: Path, shell: LocalShell
):
    wakeup = NotifyWakeup()
    ctx = context(shell, wakeup)

    result = await call(StartJob(), ctx, command="echo one; echo two")
    await finished(shell, "job-1")

    assert result == (
        "Started job-1. When it finishes you'll be woken with its result, "
        "so you can end your turn."
    )
    assert wakeup.notifications == [
        "job-1 finished with exit code 0: echo one; echo two\n"
        "Last lines of output:\none\ntwo"
    ]


async def test_a_failing_job_reports_its_exit_code(tmp_path: Path, shell: LocalShell):
    wakeup = NotifyWakeup()

    await call(StartJob(), context(shell, wakeup), command="exit 3")
    await finished(shell, "job-1")

    assert wakeup.notifications == [
        "job-1 finished with exit code 3: exit 3\n(no output)"
    ]


async def test_stderr_is_part_of_the_output(tmp_path: Path, shell: LocalShell):
    wakeup = NotifyWakeup()

    await call(StartJob(), context(shell, wakeup), command="echo oops >&2")
    await finished(shell, "job-1")

    assert wakeup.notifications[0].endswith("Last lines of output:\noops")


async def test_the_job_runs_in_the_shells_root(tmp_path: Path, shell: LocalShell):
    ctx = context(shell, NotifyWakeup())

    await call(StartJob(), ctx, command="pwd")
    await finished(shell, "job-1")
    result = await call(JobOutput(), ctx, job_id="job-1")

    assert result.endswith(f"Output:\n{tmp_path.resolve()}")


async def test_job_ids_count_up_per_shell(tmp_path: Path, shell: LocalShell):
    ctx = context(shell, NotifyWakeup())
    other_shell = LocalShell(tmp_path)
    try:
        first = await call(StartJob(), ctx, command="true")
        second = await call(StartJob(), ctx, command="true")
        other = await call(
            StartJob(), context(other_shell, session_id="s-2"), command="true"
        )
        await finished(shell, "job-1")
        await finished(shell, "job-2")
        await finished(other_shell, "job-1")
    finally:
        await other_shell.close()

    assert first.startswith("Started job-1.")
    assert second.startswith("Started job-2.")
    assert other.startswith("Started job-1.")


async def test_without_wakeup_it_says_to_check_and_never_notifies(
    tmp_path: Path, shell: LocalShell
):
    wakeup = NotifyWakeup(available=False)

    result = await call(StartJob(), context(shell, wakeup), command="echo hi")
    await finished(shell, "job-1")

    assert result == "Started job-1. Check on it with job_output."
    assert wakeup.notifications == []


async def test_a_failing_notify_is_logged_and_the_job_still_finishes(
    tmp_path: Path, shell: LocalShell, caplog
):
    ctx = context(shell, FailingWakeup())

    with caplog.at_level(logging.ERROR):
        await call(StartJob(), ctx, command="echo hi")
        await finished(shell, "job-1")
    result = await call(JobOutput(), ctx, job_id="job-1")

    assert "Could not notify session s-1 that job-1 finished" in caplog.text
    assert result.startswith("job-1 finished with exit code 0 after 0s: echo hi")


async def test_job_output_while_running_and_after(tmp_path: Path, shell: LocalShell):
    ctx = context(shell, NotifyWakeup())
    marker = tmp_path / "go"
    command = f"echo started; while [ ! -f {marker} ]; do sleep 0.05; done; echo done"

    await call(StartJob(), ctx, command=command)
    job = shell._jobs["job-1"]
    while job.line_count == 0:
        await asyncio.sleep(0.01)
    running = await call(JobOutput(), ctx, job_id="job-1")
    marker.touch()
    await finished(shell, "job-1")
    after = await call(JobOutput(), ctx, job_id="job-1")

    assert running.startswith("job-1 is running (for 0s): echo started; while")
    assert running.endswith("\nOutput:\nstarted")
    assert after.startswith("job-1 finished with exit code 0 after 0s: ")
    assert after.endswith("\nOutput:\nstarted\ndone")


async def test_job_output_shows_the_last_lines_of_long_output(
    tmp_path: Path, shell: LocalShell
):
    ctx = context(shell, NotifyWakeup())

    await call(StartJob(), ctx, command="seq 1 500")
    await finished(shell, "job-1")
    result = await call(JobOutput(), ctx, job_id="job-1")

    lines = result.splitlines()
    assert lines[1] == "Output (last 200 of 500 lines):"
    assert lines[2] == "301"
    assert lines[-1] == "500"


async def test_the_notification_keeps_only_the_last_lines(
    tmp_path: Path, shell: LocalShell
):
    wakeup = NotifyWakeup()

    await call(StartJob(), context(shell, wakeup), command="seq 1 100")
    await finished(shell, "job-1")

    tail = wakeup.notifications[0].split("Last lines of output:\n")[1]
    assert tail.splitlines() == [str(n) for n in range(81, 101)]


async def test_an_unknown_job_id_lists_the_sessions_jobs(
    tmp_path: Path, shell: LocalShell
):
    ctx = context(shell, NotifyWakeup())

    none_yet = await call(JobOutput(), ctx, job_id="job-1")
    await call(StartJob(), ctx, command="true")
    await finished(shell, "job-1")
    unknown = await call(StopJob(), ctx, job_id="job-7")

    assert none_yet == "tool error: UnknownJob: No job job-1. You have no jobs."
    assert unknown == "tool error: UnknownJob: No job job-7. Your jobs: job-1."


async def test_stop_job_kills_a_long_job_without_notifying(
    tmp_path: Path, shell: LocalShell
):
    wakeup = NotifyWakeup()
    ctx = context(shell, wakeup)
    await call(StartJob(), ctx, command="sleep 30")

    started = time.monotonic()
    result = await call(StopJob(), ctx, job_id="job-1")
    await finished(shell, "job-1")
    output = await call(JobOutput(), ctx, job_id="job-1")
    again = await call(StopJob(), ctx, job_id="job-1")

    assert result == "Stopped job-1."
    assert time.monotonic() - started < 2
    assert wakeup.notifications == []
    assert output == "job-1 was stopped after 0s: sleep 30\n(no output)"
    assert again == "job-1 was already stopped."


async def test_stop_job_kills_the_whole_process_group(
    tmp_path: Path, shell: LocalShell
):
    ctx = context(shell, NotifyWakeup())
    await call(StartJob(), ctx, command="sleep 30 & sleep 30 & wait")

    await call(StopJob(), ctx, job_id="job-1")

    await finished(shell, "job-1")


async def test_stop_job_sigkills_a_job_that_ignores_sigterm(
    tmp_path: Path, shell: LocalShell, monkeypatch
):
    monkeypatch.setattr(local_shell, "STOP_GRACE_SECONDS", 0.2)
    ctx = context(shell, NotifyWakeup())
    command = "trap '' TERM; echo ready; sleep 30"
    await call(StartJob(), ctx, command=command)
    job = shell._jobs["job-1"]
    while job.line_count == 0:
        await asyncio.sleep(0.01)

    result = await call(StopJob(), ctx, job_id="job-1")
    await finished(shell, "job-1")

    assert result == "Stopped job-1."
    assert job.exit_code == -9


async def test_stopping_a_finished_job_says_it_already_finished(
    tmp_path: Path, shell: LocalShell
):
    ctx = context(shell, NotifyWakeup())
    await call(StartJob(), ctx, command="exit 2")
    await finished(shell, "job-1")

    result = await call(StopJob(), ctx, job_id="job-1")

    assert result == "job-1 already finished with exit code 2."


async def test_one_shells_jobs_are_invisible_to_another(
    tmp_path: Path, shell: LocalShell
):
    await call(StartJob(), context(shell), command="sleep 30")
    other_shell = LocalShell(tmp_path)
    other = context(other_shell, session_id="s-2")

    output = await call(JobOutput(), other, job_id="job-1")
    stop = await call(StopJob(), other, job_id="job-1")
    await call(StopJob(), context(shell), job_id="job-1")
    await finished(shell, "job-1")
    await other_shell.close()

    assert output == "tool error: UnknownJob: No job job-1. You have no jobs."
    assert stop == "tool error: UnknownJob: No job job-1. You have no jobs."


async def test_job_tools_need_a_shell():
    ctx = ToolContext()

    start = await call(StartJob(), ctx, command="true")
    output = await call(JobOutput(), ctx, job_id="job-1")
    stop = await call(StopJob(), ctx, job_id="job-1")

    assert start == output == stop == "validation failed: This session has no shell."


def test_needs_permission_unless_the_command_is_safe():
    tool = StartJob()

    assert not tool.needs_permission(StartJobInput(command="ls -la"))
    assert tool.needs_permission(StartJobInput(command="npm run build"))
    assert not JobOutput().needs_permission(JobOutputInput(job_id="job-1"))
    assert not StopJob().needs_permission(StopJobInput(job_id="job-1"))


def test_permission_description_cuts_long_commands():
    tool = StartJob()
    long_command = "make " + "x" * 100

    short = tool.permission_description(StartJobInput(command="npm test"))
    cut = tool.permission_description(StartJobInput(command=long_command))

    assert short == "Run in the background: npm test"
    assert cut == f"Run in the background: {long_command[:77]}..."


async def test_validate_rejects_an_empty_or_banned_command(shell: LocalShell):
    ctx = context(shell, NotifyWakeup())

    empty = await call(StartJob(), ctx, command="   ")
    banned = await call(StartJob(), ctx, command="curl http://example.com")

    assert empty == "validation failed: Command cannot be empty."
    assert banned.startswith("validation failed: Command 'curl' is not allowed.")

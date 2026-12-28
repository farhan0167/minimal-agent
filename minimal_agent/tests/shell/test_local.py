"""LocalShell: commands on this machine, starting in a folder."""

import asyncio
import time
from pathlib import Path

import pytest

from minimal_agent.shell import JobStatus, LocalShell, Shell, UnknownJob


@pytest.fixture
async def shell(tmp_path: Path):
    shell = LocalShell(tmp_path)
    yield shell
    await shell.close()


def test_it_is_a_shell(tmp_path: Path):
    assert isinstance(LocalShell(tmp_path), Shell)


async def test_for_session_is_a_new_shell_in_the_same_root(
    tmp_path: Path, shell: LocalShell
):
    (tmp_path / "sub").mkdir()
    await shell.run("cd sub", timeout_seconds=5)
    other = shell.for_session("s-2")
    try:
        result = await other.run("pwd", timeout_seconds=5)
    finally:
        await other.close()

    assert other is not shell
    assert result.stdout.strip() == str(tmp_path.resolve())


async def test_commands_start_in_the_root(tmp_path: Path, shell: LocalShell):
    result = await shell.run("pwd", timeout_seconds=5)
    assert result.stdout.strip() == str(tmp_path.resolve())
    assert shell.root == str(tmp_path.resolve())


async def test_a_cd_and_an_export_carry_to_the_next_command(
    tmp_path: Path, shell: LocalShell
):
    (tmp_path / "sub").mkdir()
    await shell.run("cd sub && export COLOR=red", timeout_seconds=5)

    result = await shell.run('pwd && echo "color=$COLOR"', timeout_seconds=5)

    assert result.stdout == f"{(tmp_path / 'sub').resolve()}\ncolor=red\n"


async def test_two_shells_share_nothing(tmp_path: Path, shell: LocalShell):
    (tmp_path / "sub").mkdir()
    other = LocalShell(tmp_path)
    try:
        await shell.run("cd sub && export COLOR=red", timeout_seconds=5)
        result = await other.run('pwd && echo "color=$COLOR"', timeout_seconds=5)
    finally:
        await other.close()

    assert result.stdout == f"{tmp_path.resolve()}\ncolor=\n"


async def test_two_shells_run_at_the_same_time(tmp_path: Path, shell: LocalShell):
    other = LocalShell(tmp_path)
    try:
        started = time.monotonic()
        results = await asyncio.gather(
            shell.run("sleep 1 && echo one", timeout_seconds=5),
            other.run("sleep 1 && echo two", timeout_seconds=5),
        )
    finally:
        await other.close()

    assert time.monotonic() - started < 1.8
    assert [result.stdout.strip() for result in results] == ["one", "two"]


async def test_a_dead_shell_is_replaced_in_the_root(tmp_path: Path, shell):
    (tmp_path / "sub").mkdir()
    await shell.run("cd sub", timeout_seconds=5)
    await shell.run("exit 0", timeout_seconds=5)

    result = await shell.run("pwd", timeout_seconds=5)

    assert result.stdout.strip() == str(tmp_path.resolve())


async def test_a_job_runs_and_reports_its_output(shell: LocalShell):
    exited = asyncio.Event()

    async def on_exit(job_id: str) -> None:
        exited.set()

    started = await shell.start("echo one; echo two", on_exit=on_exit)
    await asyncio.wait_for(exited.wait(), 5)
    job = await shell.job(started.id, lines=1)

    assert started.status == JobStatus.RUNNING
    assert job.status == JobStatus.FINISHED
    assert job.exit_code == 0
    assert job.line_count == 2
    assert job.last_lines == "two"


async def test_stop_ends_a_job_and_on_exit_is_not_called(shell: LocalShell):
    called = []

    async def on_exit(job_id: str) -> None:
        called.append(job_id)

    job = await shell.start("sleep 30", on_exit=on_exit)
    stopped = await shell.stop(job.id)
    await asyncio.sleep(0.1)

    assert stopped.status == JobStatus.STOPPED
    assert called == []


async def test_close_stops_every_job(tmp_path: Path):
    shell = LocalShell(tmp_path)
    job = await shell.start("sleep 30")

    await shell.close()

    assert (await shell.job(job.id, lines=0)).status == JobStatus.STOPPED


async def test_an_unknown_job(shell: LocalShell):
    with pytest.raises(UnknownJob, match="You have no jobs"):
        await shell.job("job-1", lines=0)

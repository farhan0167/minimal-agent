"""Integration tests for the RunShell tool (validate + invoke)."""

from pathlib import Path

from minimal_agent.shell import ShellResult
from minimal_agent.tools.builtin.run_shell import RunShell, RunShellInput
from minimal_agent.tools.context import ToolContext


class TestValidation:
    async def test_valid_command(self, ctx: ToolContext):
        result = await RunShell().validate(RunShellInput(command="echo hi"), ctx)
        assert result.ok is True

    async def test_rejects_a_session_without_a_shell(self):
        args = RunShellInput(command="echo hi")
        result = await RunShell().validate(args, ToolContext())
        assert result.ok is False
        assert result.message == "This session has no shell."

    async def test_rejects_empty_command(self, ctx: ToolContext):
        result = await RunShell().validate(RunShellInput(command="   "), ctx)
        assert result.ok is False
        assert "empty" in result.message.lower()

    async def test_rejects_banned_command(self, ctx: ToolContext):
        args = RunShellInput(command="wget http://example.com")
        assert (await RunShell().validate(args, ctx)).ok is False

    async def test_rejects_cd_outside_the_shells_root(self, ctx: ToolContext):
        result = await RunShell().validate(RunShellInput(command="cd /"), ctx)
        assert result.ok is False
        assert "Cannot cd outside" in result.message


class TestInvoke:
    async def test_executes_command(self, ctx: ToolContext):
        result = await RunShell().invoke(RunShellInput(command="echo hello world"), ctx)
        assert "hello world" in result.stdout
        assert result.exit_code == 0

    async def test_runs_in_the_shells_root(self, tmp_path: Path, ctx: ToolContext):
        result = await RunShell().invoke(RunShellInput(command="pwd"), ctx)
        assert result.stdout.strip() == str(tmp_path.resolve())

    async def test_timeout_parameter_respected(self, ctx: ToolContext):
        args = RunShellInput(command="sleep 999", timeout=500)
        result = await RunShell().invoke(args, ctx)
        assert result.interrupted is True


class TestNeedsPermission:
    def test_safe_command_no_permission(self):
        tool = RunShell()
        assert tool.needs_permission(RunShellInput(command="pwd")) is False
        assert tool.needs_permission(RunShellInput(command="git status")) is False
        assert tool.needs_permission(RunShellInput(command="ls -la")) is False

    def test_unsafe_command_needs_permission(self):
        tool = RunShell()
        assert tool.needs_permission(RunShellInput(command="rm -rf /")) is True
        assert tool.needs_permission(RunShellInput(command="make build")) is True


class TestRenderResult:
    def test_stdout_only(self):
        out = ShellResult(stdout="output\n", stderr="", exit_code=0, cwd="/tmp")
        assert RunShell().render_result_for_assistant(out) == "output"

    def test_stdout_and_stderr(self):
        out = ShellResult(stdout="out\n", stderr="err\n", exit_code=1, cwd="/tmp")
        rendered = RunShell().render_result_for_assistant(out)
        assert "out" in rendered
        assert "err" in rendered

    def test_interrupted(self):
        out = ShellResult(
            stdout="", stderr="", exit_code=143, cwd="/tmp", interrupted=True
        )
        assert "aborted" in RunShell().render_result_for_assistant(out)

    def test_no_output(self):
        out = ShellResult(stdout="", stderr="", exit_code=0, cwd="/tmp")
        assert RunShell().render_result_for_assistant(out) == "(No output)"

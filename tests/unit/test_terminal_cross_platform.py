import sys
import pytest
from backend.tools.terminal import TerminalRunner, decode_output


@pytest.mark.asyncio
async def test_runs_command_and_captures_output(tmp_path):
    res = await TerminalRunner(tmp_path).run_command("echo hello")
    assert res["exit_code"] == 0 and "hello" in res["output"]


@pytest.mark.asyncio
async def test_nonzero_exit_code(tmp_path):
    res = await TerminalRunner(tmp_path).run_command("exit 3")
    assert res["exit_code"] == 3


@pytest.mark.asyncio
async def test_timeout_kills_command(tmp_path):
    cmd = f'"{sys.executable}" -c "import time; time.sleep(30)"'
    res = await TerminalRunner(tmp_path).run_command(cmd, timeout=2)
    assert res["timed_out"] is True


@pytest.mark.asyncio
async def test_stdin_is_closed_so_prompts_cannot_hang(tmp_path):
    cmd = f'"{sys.executable}" -c "import sys; print(repr(sys.stdin.read()))"'
    res = await TerminalRunner(tmp_path).run_command(cmd, timeout=10)
    assert res["exit_code"] == 0 and "''" in res["output"]


def test_decode_output_utf8():
    assert decode_output("zażółć".encode("utf-8")) == "zażółć"


@pytest.mark.asyncio
async def test_git_init_via_tool_executor(tmp_path):
    from backend.agent.tool_executor import ToolExecutor
    ex = ToolExecutor(tmp_path)
    first = await ex.execute_tool("git_init", {})
    assert first["status"] == "initialized"
    again = await ex.execute_tool("git_init", {})
    assert again["status"] == "already_initialized"

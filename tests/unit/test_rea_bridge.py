"""REA integration: MCP client against a fake stdio server, the rea_tools / rea_call gateway, approval rules and configuration."""
import sys
from pathlib import Path

import pytest

from backend.agent.tool_executor import ToolExecutor, get_tool_definitions, resolve_tool_name, describe_tool_call
from backend.rea_bridge.manager import ReaBridge, ReaConfig, ReaError, load_config, save_config
from backend.rea_bridge.mcp_client import McpError, McpStdioClient
from backend.rea_bridge.tools import REA_TOOL_DEFINITIONS, ReaToolRunner

FAKE = str(Path(__file__).with_name("fake_mcp_server.py"))


def fake_cfg(**kw):
    return ReaConfig(enabled=True, command=sys.executable, args=f'"{FAKE}"', **kw)


@pytest.fixture
def bridge(tmp_path):
    b = ReaBridge("p1", tmp_path, fake_cfg())
    yield b
    if b._client:
        b._client.stop()


@pytest.fixture
def runner(tmp_path, bridge):
    return ReaToolRunner("p1", tmp_path, fake_cfg(), bridge_factory=lambda: bridge)


# ------------------------------------------------------------------------------------------------ MCP client
def test_client_handshake_pagination_call_and_errors():
    c = McpStdioClient([sys.executable, FAKE])
    try:
        c.start(timeout=20)
        assert c.running and c.server_info["name"] == "fake-rea"
        assert [t["name"] for t in c.list_tools()] == ["inspect_artifact", "binary_session", "boom", "slow", "analyze_function"]   # followed nextCursor
        res = c.call_tool("inspect_artifact", {"path": "/x"})
        assert res["structuredContent"]["echo"] == {"path": "/x"}
        with pytest.raises(McpError, match="unknown method"):
            c.request("nope")
        with pytest.raises(McpError, match="did not answer"):
            c.call_tool("slow", {}, timeout=0.5)
        assert c.call_tool("inspect_artifact", {"path": "/y"})["structuredContent"]["echo"]["path"] == "/y"   # still usable
    finally:
        c.stop()
    assert not c.running


def test_client_reports_missing_command_and_dead_server():
    with pytest.raises(McpError, match="command not found"):
        McpStdioClient(["definitely-not-a-real-command-xyz"]).start()
    c = McpStdioClient([sys.executable, "-c", "import sys; sys.stderr.write('kaput'); sys.exit(3)"])
    with pytest.raises(McpError, match="kaput|exited|not running"):
        c.start(timeout=10)


# ------------------------------------------------------------------------------------------------ definitions
def test_gateway_tools_are_only_offered_when_enabled():
    base = len(get_tool_definitions())
    assert len(get_tool_definitions(rea_enabled=True)) == base + len(REA_TOOL_DEFINITIONS) == base + 2
    assert not any(t.name.startswith("rea_") for t in get_tool_definitions())
    assert resolve_tool_name("REA-Call") == "rea_call"
    assert describe_tool_call("rea_call", {"tool": "inspect_artifact"}) == "REA: inspect_artifact"


# ------------------------------------------------------------------------------------------------ gateway behaviour
@pytest.mark.asyncio
async def test_list_describe_and_call(runner):
    out = await runner.run("rea_tools", {})
    assert out["total_tools"] == 5 and {t["name"] for t in out["tools"]} == {"inspect_artifact", "binary_session", "boom", "slow", "analyze_function"}
    assert [t["name"] for t in (await runner.run("rea_tools", {"query": "evidence"}))["tools"]] == ["inspect_artifact"]
    d = await runner.run("rea_tools", {"action": "describe", "name": "inspect_artifact"})
    assert not d["destructive"] and d["input_schema"]["required"] == ["path"]
    assert (await runner.run("rea_tools", {"action": "describe", "name": "binary_session"}))["destructive"]   # no annotations -> MCP default
    with pytest.raises(ReaError, match="Did you mean: inspect_artifact"):
        await runner.run("rea_tools", {"action": "describe", "name": "inspect_artefact"})

    res = await runner.run("rea_call", {"tool": "inspect_artifact", "arguments": {"path": "/a/b.exe"}})
    assert res == {"tool": "inspect_artifact", "result": {"evidence_id": "ev-1", "echo": {"path": "/a/b.exe"}}}
    # models that stringify or flatten the arguments still work
    assert (await runner.run("rea_call", {"tool": "inspect_artifact", "arguments": '{"path": "/c"}'}))["result"]["echo"] == {"path": "/c"}
    assert (await runner.run("rea_call", {"tool": "inspect_artifact", "path": "/d"}))["result"]["echo"] == {"path": "/d"}


@pytest.mark.asyncio
async def test_errors_are_raised_for_the_model(runner):
    with pytest.raises(ReaError, match="target not found"):
        await runner.run("rea_call", {"tool": "boom"})
    with pytest.raises(ReaError, match="no tool named"):
        await runner.run("rea_call", {"tool": "nope"})
    with pytest.raises(ReaError, match="'tool' is required"):
        await runner.run("rea_call", {})
    with pytest.raises(ReaError, match="must be an object"):
        await runner.run("rea_call", {"tool": "boom", "arguments": [1]})


@pytest.mark.asyncio
async def test_disabled_runner_refuses(tmp_path):
    r = ReaToolRunner("p", tmp_path, ReaConfig(enabled=False), bridge_factory=lambda: None)
    with pytest.raises(ReaError, match="switched off"):
        await r.run("rea_tools", {})
    with pytest.raises(ValueError, match="not enabled"):
        await ToolExecutor(tmp_path).execute_tool("rea_call", {"tool": "x"})


# ------------------------------------------------------------------------------------------------ approval
@pytest.mark.asyncio
async def test_supervised_approval_rules(tmp_path, runner):
    ex = ToolExecutor(tmp_path, rea=runner)
    call = lambda tool, **a: ex.check_requires_approval("rea_call", {"tool": tool, "arguments": a}, "Supervised")
    assert call("inspect_artifact", path="/somewhere/app.exe")        # catalog not fetched yet -> conservative
    await runner.run("rea_tools", {})
    assert not call("inspect_artifact", path="app.exe")               # read-only, relative path
    assert not call("analyze_function", target="main")                # non-destructive static analysis
    assert not call("inspect_artifact", path=str(tmp_path / "bin" / "a.dll"))   # absolute but inside the workspace
    assert call("inspect_artifact", path="/etc/shadow")               # absolute path outside the workspace
    assert call("inspect_artifact", paths=["ok.exe", {"deep": "C:\\Windows\\x.dll"}])
    assert call("binary_session", action="open")                      # destructive by MCP default (no annotations)
    assert call("not_in_catalog")
    assert not ex.check_requires_approval("rea_tools", {}, "Supervised")
    assert not ex.check_requires_approval("rea_call", {"tool": "binary_session", "arguments": {}}, "Autonomous")


# ------------------------------------------------------------------------------------------------ config
def test_config_roundtrip_and_defaults(isolated_db):
    db = isolated_db()
    try:
        cfg = load_config(db)
        assert cfg.enabled is False and cfg.command == "npx" and "rea-agents@" in cfg.args and "@latest" not in cfg.args
        saved = save_config(db, {"enabled": True, "args": "-y rea-agents@6.10.1 mcp --foo", "call_timeout_seconds": 5, "bogus": 1})
        assert saved.enabled and saved.args.endswith("--foo") and saved.call_timeout_seconds == 30   # clamped
        assert load_config(db).argv()[1:3] == ["-y", "rea-agents@6.10.1"]
        assert saved.to_public()["enabled"] is True
    finally:
        db.close()

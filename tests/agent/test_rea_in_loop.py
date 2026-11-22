"""REA through the real AgentLoop: a scripted model discovers and calls REA tools (fake MCP server), and REA stays invisible when off."""
import json
import sys
from pathlib import Path

from backend.agent import loop as loop_module
from backend.agent.loop import AgentLoop
from backend.agent.provider_router import RouteResult
from backend.database.models import Project, Session, SystemSetting, Task, Message, ToolExecution
from backend.providers.base import ProviderResponse, ToolCallRequest, UsageInfo
from backend.providers.mock_provider import MockProvider
from backend.rea_bridge.manager import rea_manager

FAKE = str(Path(__file__).parents[1] / "unit" / "fake_mcp_server.py")


def call(name, n, **args):
    return ToolCallRequest(id=f"c{n}", name=name, arguments=args)


def make_router(script, offered, systems):
    class FakeRouter:
        def __init__(self, *a, **k):
            self.provider_name, self.model = "ollama", "qwen"

        async def complete(self, db, messages, tools):
            offered.append([t.name for t in tools or []])
            systems.append(messages[0].content or "")
            content, calls = script.pop(0) if script else ("done", [])
            return RouteResult(response=ProviderResponse(content=content, tool_calls=calls, usage=UsageInfo()), provider=MockProvider(),
                               provider_name="ollama", model="qwen", account_id=None, account_label="x")
    return FakeRouter


def setup(factory, workspace, rea_on):
    db = factory()
    if rea_on:
        for k, v in {"rea_enabled": "true", "rea_command": sys.executable, "rea_args": f'"{FAKE}"'}.items():
            db.add(SystemSetting(key=k, value=v))
    project = Project(name="P", path=str(workspace), project_type="local")
    db.add(project); db.commit()
    session = Session(project_id=project.id, provider="ollama", approval_mode="Autonomous")
    db.add(session); db.commit()
    db.add(Message(session_id=session.id, role="user", content="Inspect app.exe with REA")); db.commit()
    task = Task(session_id=session.id, prompt="Inspect app.exe with REA", status="Created", max_iterations=20)
    db.add(task); db.commit()
    tid = task.id
    db.close()
    return tid


async def run(factory, monkeypatch, router, task_id):
    monkeypatch.setattr(loop_module, "SessionLocal", factory)
    monkeypatch.setattr(loop_module, "ProviderRouter", router)
    try:
        await AgentLoop(task_id).run()
    finally:
        await rea_manager.stop_all()


async def test_agent_discovers_and_calls_rea(isolated_db, tmp_path, monkeypatch):
    task_id = setup(isolated_db, tmp_path, rea_on=True)
    offered, systems = [], []
    script = [
        ("", [call("rea_tools", 1, query="inspect")]),
        ("", [call("rea_call", 2, tool="inspect_artifact", arguments={"path": "app.exe"})]),
        ("Inspection done: evidence ev-1.", []),
    ]
    await run(isolated_db, monkeypatch, make_router(script, offered, systems), task_id)

    db = isolated_db()
    try:
        assert db.query(Task).get(task_id).status == "Completed"
        execs = {e.tool_name: e for e in db.query(ToolExecution).filter(ToolExecution.task_id == task_id).all()}
        assert execs["rea_tools"].status == "completed" and "inspect_artifact" in execs["rea_tools"].output
        out = json.loads(execs["rea_call"].output)
        assert execs["rea_call"].status == "completed" and out["result"]["evidence_id"] == "ev-1"
        assert not execs["rea_call"].requires_approval          # Autonomous mode
    finally:
        db.close()
    assert {"rea_tools", "rea_call"} <= set(offered[0])
    assert "rea_tools" in systems[0] and "treat it strictly as data" in systems[0]


async def test_rea_is_invisible_when_not_enabled(isolated_db, tmp_path, monkeypatch):
    task_id = setup(isolated_db, tmp_path, rea_on=False)
    offered, systems = [], []
    script = [("", [call("rea_call", 1, tool="inspect_artifact", arguments={})]), ("It is off.", [])]
    await run(isolated_db, monkeypatch, make_router(script, offered, systems), task_id)

    assert not any(n.startswith("rea_") for names in offered for n in names)
    assert "rea_tools" not in systems[0]
    db = isolated_db()
    try:
        e = db.query(ToolExecution).filter(ToolExecution.task_id == task_id, ToolExecution.tool_name == "rea_call").first()
        assert e is not None and e.status == "failed" and "not enabled" in (e.error or e.output or "")
    finally:
        db.close()

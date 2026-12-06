"""3D modeling through the real AgentLoop (scripted model + fake `solidcraft-cli mcp`): tools only in 3D mode, the model gets the preview picture,
reference sketches reach the model, and deleting a project waits for the user even in Autonomous mode."""
import asyncio
import base64
import json
import os
import stat
import sys
from pathlib import Path

from backend.agent import loop as loop_module
from backend.agent.loop import AgentLoop
from backend.agent.provider_router import RouteResult
from backend.cad_3d_bridge.manager import cad3d_manager
from backend.cad_3d_bridge.tools import CAD3D_TOOL_NAMES
from backend.database.models import Message, Project, Session, SystemSetting, Task, ToolExecution
from backend.providers.base import ProviderResponse, ToolCallRequest, UsageInfo
from backend.providers.mock_provider import MockProvider

FAKE_SC = str(Path(__file__).parents[1] / "unit" / "fake_solidcraft_mcp.py")
PNG = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"0" * 32).decode()
BOX = [{"command": "solid.box", "params": {"x": "width", "y": "depth", "z": 5}}]


def launcher(tmp_path: Path) -> str:
    if os.name == "nt":
        p = tmp_path / "solidcraft-cli.bat"
        p.write_text(f'@"{sys.executable}" "{FAKE_SC}" %*\r\n')
    else:
        p = tmp_path / "solidcraft-cli"
        p.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{FAKE_SC}" "$@"\n')
        p.chmod(p.stat().st_mode | stat.S_IEXEC)
    return str(p)


def call(name, n, **args):
    return ToolCallRequest(id=f"c{n}", name=name, arguments=args)


def make_router(script, offered, systems, seen_messages):
    class FakeRouter:
        def __init__(self, *a, **k):
            self.provider_name, self.model = "ollama", "qwen"

        async def complete(self, db, messages, tools):
            offered.append([t.name for t in tools or []])
            systems.append(messages[0].content or "")
            seen_messages.append([(m.role, m.content or "", len(m.images or [])) for m in messages])
            content, calls = script.pop(0) if script else ("done", [])
            return RouteResult(response=ProviderResponse(content=content, tool_calls=calls, usage=UsageInfo()), provider=MockProvider(),
                               provider_name="ollama", model="qwen", account_id=None, account_label="x")
    return FakeRouter


def setup(factory, workspace, *, mode="3d_modeling", engine="auto", integration=True, vision=True, approval="Autonomous",
          prompt="Model a 40x20x5 mm plate", images=None):
    workspace = Path(workspace)
    ws = workspace / "ws"
    ws.mkdir()
    db = factory()
    if integration:
        settings = {"cad3d_enabled": "true", "cad3d_solidcraft_path": launcher(workspace), "cad3d_vision_feedback": "true" if vision else "false"}
        for k, v in settings.items():
            db.add(SystemSetting(key=k, value=v))
    project = Project(name="P", path=str(ws), project_type="local")
    db.add(project); db.commit()
    session = Session(project_id=project.id, provider="ollama", approval_mode=approval, mode=mode, active_3d_engine=engine)
    db.add(session); db.commit()
    db.add(Message(session_id=session.id, role="user", content=prompt, images=images)); db.commit()
    task = Task(session_id=session.id, prompt=prompt, status="Created", max_iterations=20)
    db.add(task); db.commit()
    tid = task.id
    db.close()
    return tid, ws


async def run(factory, monkeypatch, router, task_id):
    monkeypatch.setattr(loop_module, "SessionLocal", factory)
    monkeypatch.setattr(loop_module, "ProviderRouter", router)
    try:
        await AgentLoop(task_id).run()
    finally:
        await cad3d_manager.stop_all()


def execs(factory, task_id):
    db = factory()
    try:
        return {e.tool_name: e for e in db.query(ToolExecution).filter(ToolExecution.task_id == task_id).all()}
    finally:
        db.close()


def task_status(factory, task_id):
    db = factory()
    try:
        return db.query(Task).get(task_id).status
    finally:
        db.close()


async def test_agent_builds_a_part_and_receives_the_preview_picture(isolated_db, tmp_path, monkeypatch):
    task_id, ws = setup(isolated_db, tmp_path, engine="solidcraft")
    offered, systems, seen = [], [], []
    script = [
        ("", [call("solidcraft_commands", 1, action="describe", command_id="solid.box")]),
        ("", [call("create_solidcraft_project", 2, filepath="parts/plate", parameters={"width": "40 mm", "depth": 20},
                   commands_batch=BOX, expect={"volume_mm3": 4000, "bodies": 1})]),
        ("Plate built: 40 x 20 x 5 mm, volume 4000 mm3.", []),
    ]
    await run(isolated_db, monkeypatch, make_router(script, offered, systems, seen), task_id)

    assert task_status(isolated_db, task_id) == "Completed"
    e = execs(isolated_db, task_id)
    out = json.loads(e["create_solidcraft_project"].output)
    assert e["create_solidcraft_project"].status == "completed" and out["status"] == "ok" and out["measure"]["volume_mm3"] == 4000
    assert out["preview"]["path"].startswith(".relay3d/previews/") and (ws / out["preview"]["path"]).is_file()
    assert (ws / "parts" / "plate.sc").is_file()
    assert not e["create_solidcraft_project"].requires_approval                      # SolidCraft steps never ask

    first = set(offered[0])
    assert {"create_solidcraft_project", "modify_solidcraft_project", "solidcraft_commands", "delete_3d_project"} <= first
    assert "create_blender_project" not in first                                      # the session prefers SolidCraft
    assert "3D MODELING MODE" in systems[0] and "set to SolidCraft" in systems[0]
    # the model's step after the build sees the render as a picture
    last_round = seen[-1]
    previews = [m for m in last_round if m[0] == "user" and m[1].startswith("[Harness] 3D preview")]
    assert len(previews) == 1 and previews[0][2] == 1
    assert not any(m[1].startswith("[Harness] 3D preview") and m[2] for m in seen[1])   # nothing before the build


async def test_text_only_models_get_numbers_but_no_picture_when_vision_feedback_is_off(isolated_db, tmp_path, monkeypatch):
    task_id, ws = setup(isolated_db, tmp_path, vision=False)
    offered, systems, seen = [], [], []
    script = [("", [call("create_solidcraft_project", 1, filepath="p", parameters={"width": 40, "depth": 20}, commands_batch=BOX)]), ("ok", [])]
    await run(isolated_db, monkeypatch, make_router(script, offered, systems, seen), task_id)
    assert task_status(isolated_db, task_id) == "Completed"
    assert not any(m[2] for m in seen[-1] if m[1].startswith("[Harness] 3D preview"))
    assert "cannot see it" in systems[0]
    assert (ws / "p.sc").is_file()


async def test_reference_sketch_is_forwarded_to_the_model(isolated_db, tmp_path, monkeypatch):
    task_id, _ = setup(isolated_db, tmp_path, prompt="Describe the proportions you can read from this sketch", images=[{"mime": "image/png", "data": PNG, "name": "sketch.png"}])
    offered, systems, seen = [], [], []
    await run(isolated_db, monkeypatch, make_router([("I read the proportions from the sketch.", [])], offered, systems, seen), task_id)
    users = [m for m in seen[0] if m[0] == "user"]
    assert users and users[0][2] == 1                                                  # the sketch rides along with the user's message
    assert "reference images" in systems[0]


async def test_3d_tools_are_invisible_outside_3d_mode(isolated_db, tmp_path, monkeypatch):
    task_id, ws = setup(isolated_db, tmp_path, mode="standard")
    offered, systems, seen = [], [], []
    script = [("", [call("create_solidcraft_project", 1, filepath="p", commands_batch=BOX)]), ("It is not available.", [])]
    await run(isolated_db, monkeypatch, make_router(script, offered, systems, seen), task_id)
    assert not any(n in CAD3D_TOOL_NAMES for names in offered for n in names)
    assert "3D MODELING MODE" not in systems[0]
    e = execs(isolated_db, task_id).get("create_solidcraft_project")
    assert e is not None and e.status == "failed" and "not enabled" in (e.error or e.output or "")
    assert not (ws / "p.sc").exists()


async def test_3d_mode_with_integration_off_explains_instead_of_offering_tools(isolated_db, tmp_path, monkeypatch):
    task_id, _ = setup(isolated_db, tmp_path, integration=False, prompt="Is 3D modeling available here?")
    offered, systems, seen = [], [], []
    await run(isolated_db, monkeypatch, make_router([("Please enable 3D modeling in Settings.", [])], offered, systems, seen), task_id)
    assert not any(n in CAD3D_TOOL_NAMES for names in offered for n in names)
    assert "switched off" in systems[0] and "Settings -> 3D Modeling" in systems[0]


async def test_delete_waits_for_approval_even_in_autonomous_mode(isolated_db, tmp_path, monkeypatch):
    task_id, ws = setup(isolated_db, tmp_path, prompt="Tell me about old.sc")
    (ws / "old.sc").write_bytes(b"x")
    offered, systems, seen = [], [], []
    script = [("", [call("delete_3d_project", 1, filepath="old.sc")]), ("I left it in place.", [])]
    monkeypatch.setattr(loop_module, "SessionLocal", isolated_db)
    monkeypatch.setattr(loop_module, "ProviderRouter", make_router(script, offered, systems, seen))
    lp = AgentLoop(task_id)
    runner = asyncio.create_task(lp.run())
    try:
        for _ in range(200):
            await asyncio.sleep(0.05)
            e = execs(isolated_db, task_id).get("delete_3d_project")
            if e is not None and e.status == "pending_approval":
                break
        else:
            raise AssertionError("the delete never reached the approval gate")
        assert e.requires_approval and (ws / "old.sc").exists()                       # nothing happened yet
        lp.submit_approval("rejected")
        await asyncio.wait_for(runner, timeout=30)
    finally:
        if not runner.done():
            runner.cancel()
        await cad3d_manager.stop_all()
    assert (ws / "old.sc").exists() and not (ws / ".relay3d" / "trash").exists()       # rejected: still there, nothing trashed
    assert execs(isolated_db, task_id)["delete_3d_project"].status == "rejected"


async def test_approved_delete_moves_the_files_to_the_trash(isolated_db, tmp_path, monkeypatch):
    task_id, ws = setup(isolated_db, tmp_path, prompt="Tell me about old.sc")
    (ws / "old.sc").write_bytes(b"x")
    offered, systems, seen = [], [], []
    script = [("", [call("delete_3d_project", 1, filepath="old.sc")]), ("Deleted (restorable from the trash).", [])]
    monkeypatch.setattr(loop_module, "SessionLocal", isolated_db)
    monkeypatch.setattr(loop_module, "ProviderRouter", make_router(script, offered, systems, seen))
    lp = AgentLoop(task_id)
    runner = asyncio.create_task(lp.run())
    try:
        for _ in range(200):
            await asyncio.sleep(0.05)
            e = execs(isolated_db, task_id).get("delete_3d_project")
            if e is not None and e.status == "pending_approval":
                break
        lp.submit_approval("approved")
        await asyncio.wait_for(runner, timeout=30)
    finally:
        if not runner.done():
            runner.cancel()
        await cad3d_manager.stop_all()
    assert not (ws / "old.sc").exists()
    assert list((ws / ".relay3d" / "trash").rglob("old.sc"))
    assert task_status(isolated_db, task_id) == "Completed"

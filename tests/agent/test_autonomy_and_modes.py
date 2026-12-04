"""Agent loop: no more 'as an AI I cannot edit files', the step-limit toggle, and Advanced mode."""
import asyncio
import json

import pytest

from backend.agent import loop as loop_module
from backend.agent.loop import AgentLoop
from backend.agent.provider_router import RouteResult
from backend.config.settings import settings
from backend.database.models import Message, Project, ProjectMemory, Session, SystemSetting, Task, ToolExecution
from backend.providers.base import ProviderResponse, ToolCallRequest, UsageInfo
from backend.providers.mock_provider import MockProvider


def call(name, n, **args):
    return ToolCallRequest(id=f"c{n}", name=name, arguments=args)


def make_router(script, provider="ollama", seen=None):
    """script: list of (content, [ToolCallRequest]) consumed by agent calls; planner calls (tools=None) use script['planner']."""
    class FakeRouter:
        def __init__(self, *a, **k):
            self.provider_name = k.get("provider_name", provider)
            self.model = "qwen"
            self.n = 0

        async def complete(self, db, messages, tools):
            if seen is not None:
                seen.append((tools is None, [m.model_copy() for m in messages]))
            if tools is None:
                content, calls = script["planner"].pop(0)
            else:
                self.n += 1
                content, calls = script["agent"].pop(0) if script["agent"] else ("done", [])
            return RouteResult(response=ProviderResponse(content=content, tool_calls=calls, usage=UsageInfo()),
                               provider=MockProvider(), provider_name=provider, model="qwen", account_id=None, account_label="x")
    return FakeRouter


def setup_task(factory, tmp_path, prompt, documents=None, **session_kw):
    db = factory()
    project = Project(name="P", path=str(tmp_path), project_type="local")
    db.add(project); db.commit()
    kw = dict(provider="ollama", approval_mode="Autonomous"); kw.update(session_kw)
    session = Session(project_id=project.id, **kw)
    db.add(session); db.commit()
    db.add(Message(session_id=session.id, role="user", content=prompt, documents=documents)); db.commit()
    task = Task(session_id=session.id, prompt=prompt, status="Created", max_iterations=session_kw.pop("max_iter", 60))
    db.add(task); db.commit()
    ids = (task.id, session.id, project.id)
    db.close()
    return ids


async def run(factory, monkeypatch, router, task_id):
    monkeypatch.setattr(loop_module, "SessionLocal", factory)
    monkeypatch.setattr(loop_module, "ProviderRouter", router)
    await AgentLoop(task_id).run()


def task_of(factory, task_id):
    db = factory(); t = db.query(Task).filter(Task.id == task_id).first(); db.expunge(t); db.close(); return t


# ---------------------------------------------------------------------------------------------- 1. autonomy
async def test_refusal_is_nudged_and_model_then_edits_the_file(isolated_db, tmp_path, monkeypatch):
    (tmp_path / "app.py").write_text("x = 1\n")
    task_id, *_ = setup_task(isolated_db, tmp_path, "Update app.py so that x = 2")
    seen = []
    script = {"agent": [
        ("As an AI model I cannot edit files directly, but here's how you can do it:\n```python\nx = 2\ny\nz\n```", []),
        ("", [call("edit", 2, path="app.py", old_string="x = 1", new_string="x = 2")]),   # alias tool name + alias argument names
        ("Updated app.py: x is now 2.", []),
    ]}
    await run(isolated_db, monkeypatch, make_router(script, seen=seen), task_id)

    assert (tmp_path / "app.py").read_text() == "x = 2\n"
    assert task_of(isolated_db, task_id).status == "Completed"
    second_call_messages = seen[1][1]
    assert any(m.role == "user" and "[Harness]" in (m.content or "") for m in second_call_messages)
    db = isolated_db()
    assert not any("cannot edit files" in (m.content or "") for m in db.query(Message).filter(Message.role == "assistant"))  # junk reply not shown
    db.close()


async def test_nudging_is_bounded(isolated_db, tmp_path, monkeypatch):
    task_id, *_ = setup_task(isolated_db, tmp_path, "Fix the bug in app.py")
    script = {"agent": [("As an AI I cannot edit files.", [])] * 10}
    await run(isolated_db, monkeypatch, make_router(script), task_id)
    t = task_of(isolated_db, task_id)
    # 3 nudges for the refusal, 2 more because "done" without any edit is not accepted, then the task fails honestly
    assert t.status == "Failed" and t.iteration == 6 and "did not change any file" in t.error_message


async def test_questions_are_never_nudged(isolated_db, tmp_path, monkeypatch):
    task_id, *_ = setup_task(isolated_db, tmp_path, "Explain how the queue works")
    script = {"agent": [("It is a FIFO.\n```python\na\nb\nc\n```", [])]}
    await run(isolated_db, monkeypatch, make_router(script), task_id)
    assert task_of(isolated_db, task_id).iteration == 1


# ---------------------------------------------------------------------------------------------- 2. step limit toggle
def endless_lookups(n_calls):
    return {"agent": [("", [call("list_dir", i, max_depth=i % 5 + 1, subpath=f"d{i}")]) for i in range(1, n_calls + 1)]
            + [("All done.", [])]}


async def test_step_limit_stops_a_task_that_makes_no_progress(isolated_db, tmp_path, monkeypatch):
    task_id, *_ = setup_task(isolated_db, tmp_path, "Look around the project", unlimited_steps=False)
    db = isolated_db(); t = db.query(Task).get(task_id); t.max_iterations = 5; db.commit(); db.close()
    await run(isolated_db, monkeypatch, make_router(endless_lookups(30)), task_id)
    assert task_of(isolated_db, task_id).iteration == 5


async def test_unlimited_steps_removes_the_boundary(isolated_db, tmp_path, monkeypatch):
    task_id, *_ = setup_task(isolated_db, tmp_path, "Look around the project", unlimited_steps=True)
    db = isolated_db(); t = db.query(Task).get(task_id); t.max_iterations = 5; db.commit(); db.close()
    seen = []
    await run(isolated_db, monkeypatch, make_router(endless_lookups(14), seen=seen), task_id)
    t = task_of(isolated_db, task_id)
    assert t.iteration == 15 and t.status == "Completed"
    system = seen[0][1][0].content
    assert "NO step limit" in system and "limited number of steps" not in system


# ---------------------------------------------------------------------------------------------- 4. reverse-engineering mode
PLAN = "## Digest\n- device is controlled over a bus\n## Plan\n1. **Import binaries** - ghidra_import bin/\n2. **Find protocol** - strings and xrefs\n"


def enable_ghidra(factory):
    db = factory(); db.add(SystemSetting(key="ghidra_enabled", value="true")); db.add(SystemSetting(key="ghidra_install_dir", value="/nonexistent")); db.commit(); db.close()


async def test_re_mode_autonomous_plans_then_works_the_plan(isolated_db, tmp_path, monkeypatch):
    enable_ghidra(isolated_db)
    doc = {"name": "scanner.md", "kind": "md", "text": "# Scanner\nUses bus X, command 0x10 = scan.\n", "chars": 40}
    (tmp_path / "README.md").write_text("# Repo readme that must NOT be read")
    task_id, sid, pid = setup_task(isolated_db, tmp_path, "Find out how the DLLs control the scanner", documents=[doc],
                                   mode="advanced", unlimited_steps=True)
    seen = []
    script = {"planner": [(PLAN, [])], "agent": [
        ("", [call("update_plan_step", 1, step_number=1, status="completed", note="3 dlls imported")]),
        ("", [call("record_finding", 2, key="scan_cmd", content="command 0x10 starts a scan", category="protocol")]),
        ("Findings recorded; step 1 done.", []),
    ]}
    await run(isolated_db, monkeypatch, make_router(script, seen=seen), task_id)

    assert task_of(isolated_db, task_id).status == "Completed"
    planner_calls = [m for is_planner, m in seen if is_planner]
    assert len(planner_calls) == 1 and "command 0x10 = scan" in planner_calls[0][1].content      # whole doc in ONE request
    assert "must NOT be read" not in planner_calls[0][1].content                                  # the repository is not searched
    db = isolated_db()
    s = db.query(Session).get(sid)
    assert s.re_state["plan_approved"] and [p["status"] for p in s.re_state["plan"]] == ["completed", "pending"]
    assert "bus" in s.re_state["digest"]
    assert db.query(ProjectMemory).filter(ProjectMemory.key == "scan_cmd").count() == 1
    plan_msgs = [m.content for m in db.query(Message).filter(Message.role == "assistant") if "Advanced plan" in (m.content or "")]
    assert len(plan_msgs) == 1
    db.close()
    agent_system = [m for is_planner, m in seen if not is_planner][0][0].content
    assert "Approved plan" in agent_system and "Import binaries" in agent_system and "Documentation digest" in agent_system
    assert "scanner.md" in agent_system and "read_document" in agent_system


async def test_re_mode_big_documentation_is_read_in_chunks(isolated_db, tmp_path, monkeypatch):
    enable_ghidra(isolated_db)
    monkeypatch.setattr(settings, "ollama_num_ctx", 4096)              # budget ~5.5k chars
    big = "".join(f"## Section {i}\n" + ("The scanner frame has field {} ... ".format(i) * 60) + "\n\n" for i in range(12))
    task_id, *_ = setup_task(isolated_db, tmp_path, "Use arch.md to reverse the DLLs", documents=[{"name": "arch.md", "kind": "md", "text": big}],
                             mode="advanced", unlimited_steps=True)
    seen = []
    n_chunks = 0
    script = {"planner": [("- notes\n", [])] * 40, "agent": [("done", [])]}
    # last planner call must return a plan: make the router smart about it
    base = make_router(script, seen=seen)

    class Smart(base):
        async def complete(self, db, messages, tools):
            if tools is None and "# Objective" in (messages[-1].content or "") and "PLANNER" not in messages[0].content and messages[0].content.startswith("You are the lead"):
                script["planner"].insert(0, (PLAN, []))
            return await super().complete(db, messages, tools)

    await run(isolated_db, monkeypatch, Smart, task_id)
    planner = [m for is_planner, m in seen if is_planner]
    chunk_calls = [m for m in planner if "DOCUMENT PART" in m[-1].content]
    final = [m for m in planner if m[0].content.startswith("You are the lead")][0]
    assert len(chunk_calls) >= 3
    assert len(final[-1].content) < len(big)                           # the final planning call carries notes, not the whole document
    assert task_of(isolated_db, task_id).status == "Completed"


async def test_re_mode_supervised_waits_for_review_and_applies_comments_and_edits(isolated_db, tmp_path, monkeypatch):
    enable_ghidra(isolated_db)
    task_id, sid, _ = setup_task(isolated_db, tmp_path, "Use d.md to study the binaries", documents=[{"name": "d.md", "kind": "md", "text": "# Doc\nsmall\n"}], mode="advanced",
                                 approval_mode="Supervised", unlimited_steps=True)
    revised = "## Plan\n1. **Import** - ghidra_import\n2. **Look at firewire layer** - xrefs\n3. **Design** - python\n"
    script = {"planner": [(PLAN, []), (revised, [])], "agent": [("Finished.", [])]}
    monkeypatch.setattr(loop_module, "SessionLocal", isolated_db)
    monkeypatch.setattr(loop_module, "ProviderRouter", make_router(script))
    agent = AgentLoop(task_id)
    runner = asyncio.create_task(agent.run())

    async def wait_review():
        for _ in range(400):
            if agent._awaiting_plan:
                return
            await asyncio.sleep(0.02)
        raise AssertionError("never asked for plan review")

    await wait_review()
    assert task_of(isolated_db, task_id).status == "Awaiting plan approval"
    assert agent.submit_plan_decision("revise", "also look at the firewire layer")
    await asyncio.sleep(0.05)
    await wait_review()
    assert agent.submit_plan_decision("approved", "", ["Import everything", "Check firewire layer - xrefs", "Write the design"])
    await asyncio.wait_for(runner, 20)

    db = isolated_db()
    s = db.query(Session).get(sid)
    assert [p["title"] for p in s.re_state["plan"]] == ["Import everything", "Check firewire layer", "Write the design"]
    assert task_of(isolated_db, task_id).status == "Completed"
    db.close()
    assert not agent.submit_plan_decision("approved")                  # nothing is waiting any more


async def test_re_mode_supervised_cancel_at_review(isolated_db, tmp_path, monkeypatch):
    enable_ghidra(isolated_db)
    task_id, *_ = setup_task(isolated_db, tmp_path, "Study the binaries", mode="advanced", approval_mode="Supervised")
    monkeypatch.setattr(loop_module, "SessionLocal", isolated_db)
    monkeypatch.setattr(loop_module, "ProviderRouter", make_router({"planner": [(PLAN, [])], "agent": []}))
    agent = AgentLoop(task_id)
    runner = asyncio.create_task(agent.run())
    for _ in range(400):
        if agent._awaiting_plan:
            break
        await asyncio.sleep(0.02)
    agent.submit_plan_decision("cancelled")
    await asyncio.wait_for(runner, 10)
    assert task_of(isolated_db, task_id).status == "Cancelled"


async def test_advanced_mode_works_without_ghidra_and_reads_documents_through_the_tool(isolated_db, tmp_path, monkeypatch):
    """Advanced mode is a project framework: no Ghidra needed, and the agent can read the dropped document on demand."""
    doc = {"name": "spec.pdf", "kind": "pdf", "text": "[page 1]\nThe API exposes GET /items.", "chars": 33, "pages": 1}
    task_id, sid, _ = setup_task(isolated_db, tmp_path, "Build the service described in the spec", documents=[doc], mode="advanced", unlimited_steps=True)
    script = {"planner": [(PLAN, [])], "agent": [
        ("", [ToolCallRequest(id="c1", name="read_document", arguments={"name": "spec.pdf"})]),
        ("Read it; step done.", []),
    ]}
    await run(isolated_db, monkeypatch, make_router(script), task_id)
    assert task_of(isolated_db, task_id).status == "Completed"
    db = isolated_db()
    tool_out = [t.output for t in db.query(ToolExecution) if t.tool_name == "read_document"]
    db.close()
    assert tool_out and "GET /items" in tool_out[0]


async def test_legacy_reverse_engineering_mode_value_still_runs_as_advanced(isolated_db, tmp_path, monkeypatch):
    doc = {"name": "d.txt", "kind": "txt", "text": "hello"}
    task_id, *_ = setup_task(isolated_db, tmp_path, "go", documents=[doc], mode="reverse_engineering", unlimited_steps=True)
    await run(isolated_db, monkeypatch, make_router({"planner": [(PLAN, [])], "agent": [("ok", [])]}), task_id)
    assert task_of(isolated_db, task_id).status == "Completed"

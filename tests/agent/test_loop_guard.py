"""A model that keeps repeating itself in Standard mode must be warned, then stopped, instead of spinning forever."""
from backend.agent import loop as loop_module
from backend.agent.loop import AgentLoop
from backend.agent.loop_guard import CallOutcome, LoopGuard, call_signature
from backend.agent.provider_router import RouteResult
from backend.database.models import Message, Project, Session, Task
from backend.providers.base import ProviderResponse, ToolCallRequest, UsageInfo
from backend.providers.mock_provider import MockProvider


def read(path="a.py", **kw):
    return CallOutcome(name="read_file", signature=call_signature("read_file", {"filepath": path}), **kw)


def test_new_reads_are_progress_and_repeats_escalate():
    g = LoopGuard()
    assert g.end_round([read("a.py")]).action == "ok"
    assert g.end_round([read("b.py")]).action == "ok"
    assert g.end_round([read("a.py", duplicate=True)]).action == "ok"      # stalled = 1
    assert g.end_round([read("a.py", duplicate=True)]).action == "warn"
    assert g.end_round([read("a.py", duplicate=True)]).action == "warn"
    v = g.end_round([read("a.py", duplicate=True)])
    assert v.action == "disable" and g.tools_disabled


def test_progress_resets_the_counter():
    g = LoopGuard()
    for _ in range(3):
        g.end_round([read("a.py")])
    assert g.stalled == 2
    edit = CallOutcome(name="edit_file", signature=call_signature("edit_file", {"x": 1}), mutating=True)
    assert g.end_round([edit]).stalled == 0


def test_identical_write_repeated_is_not_progress():
    g = LoopGuard()
    w = lambda: CallOutcome(name="write_file", signature=call_signature("write_file", {"f": "a", "c": "x"}), mutating=True)
    assert g.end_round([w()]).stalled == 0
    assert g.end_round([w()]).stalled == 1


def test_alternating_cycle_is_detected():
    g = LoopGuard()
    verdicts = []
    for i in range(8):
        verdicts.append(g.end_round([read("a.py" if i % 2 == 0 else "b.py")]))
        g.forget_reads()                      # e.g. an unrelated write cleared the lookup cache each time
    assert any(v.action in ("warn", "disable") for v in verdicts)


def make_router(tool_args):
    class FakeRouter:
        def __init__(self, *a, **k):
            self.n = 0
            self.tool_less_calls = 0

        async def complete(self, db, messages, tools):
            self.n += 1
            if not tools:
                self.tool_less_calls += 1
                return RouteResult(
                    response=ProviderResponse(content="I keep re-reading a.py; I am blocked.", tool_calls=[], usage=UsageInfo()),
                    provider=MockProvider(), provider_name="mock", model="m", account_id=None, account_label="mock")
            call = ToolCallRequest(id=f"c{self.n}", name="read_file", arguments=tool_args)
            return RouteResult(
                response=ProviderResponse(content="", tool_calls=[call], usage=UsageInfo()),
                provider=MockProvider(), provider_name="mock", model="m", account_id=None, account_label="mock")
    return FakeRouter


async def _run(isolated_db, tmp_path, monkeypatch, router, unlimited=True):
    factory = isolated_db
    (tmp_path / "a.py").write_text("x = 1\n")
    db = factory()
    project = Project(name="P", path=str(tmp_path), project_type="local")
    db.add(project); db.commit()
    session = Session(project_id=project.id, provider="gemini", approval_mode="Autonomous", unlimited_steps=unlimited)
    db.add(session); db.commit()
    db.add(Message(session_id=session.id, role="user", content="fix a.py")); db.commit()
    task = Task(session_id=session.id, prompt="fix a.py", status="Created")
    db.add(task); db.commit()
    tid = task.id
    db.close()
    monkeypatch.setattr(loop_module, "SessionLocal", factory)
    monkeypatch.setattr(loop_module, "ProviderRouter", router)
    await AgentLoop(tid).run()
    db = factory()
    t = db.query(Task).filter(Task.id == tid).first()
    out = (t.status, t.iteration, t.error_message)
    db.close()
    return out


async def test_repeated_reads_end_quickly_even_with_unlimited_steps(isolated_db, tmp_path, monkeypatch):
    status, iteration, error = await _run(isolated_db, tmp_path, monkeypatch, make_router({"filepath": "a.py"}))
    assert status == "Failed" and iteration <= 8            # not an endless spin
    assert "repeating" in error


def make_stubborn_router(seen_systems):
    """Writes a file first, then re-reads a.py forever - and keeps asking for tools even when they are switched off."""
    class StubbornRouter:
        def __init__(self, *a, **k):
            self.n = 0

        async def complete(self, db, messages, tools):
            self.n += 1
            seen_systems.append(messages[0].content)
            if self.n == 1:
                call = ToolCallRequest(id="c1", name="write_file", arguments={"filepath": "b.py", "content": "y = 2\n"})
            else:
                call = ToolCallRequest(id=f"c{self.n}", name="read_file", arguments={"filepath": "a.py"})
            return RouteResult(
                response=ProviderResponse(content="", tool_calls=[call], usage=UsageInfo()),
                provider=MockProvider(), provider_name="mock", model="m", account_id=None, account_label="mock")
    return StubbornRouter


async def test_work_already_done_is_not_reported_as_a_failure_and_reads_are_remembered(isolated_db, tmp_path, monkeypatch):
    systems = []
    status, iteration, error = await _run(isolated_db, tmp_path, monkeypatch, make_stubborn_router(systems))
    assert status == "Completed", error                       # b.py was written: that work is kept, not thrown away as "Failed"
    assert (tmp_path / "b.py").read_text() == "y = 2\n"
    assert any("ALREADY EXPLORED" in s and "a.py" in s for s in systems)   # what was read survives context compaction

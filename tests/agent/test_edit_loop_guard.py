"""A model that keeps sending failing / no-op edits to one file must be stopped, not allowed to burn the whole step budget."""
import pytest

from backend.agent import loop as loop_module
from backend.agent.loop import AgentLoop
from backend.agent.provider_router import RouteResult
from backend.database.models import Message, Project, Session, Task, ToolExecution
from backend.providers.base import ProviderResponse, ToolCallRequest, UsageInfo
from backend.providers.mock_provider import MockProvider


def make_fake_router(make_args):
    class FakeRouter:
        def __init__(self, *a, **k):
            self.lock_provider = k.get("lock_provider", False)
            self.n = 0

        async def complete(self, db, messages, tools):
            self.n += 1
            call = ToolCallRequest(id=f"c{self.n}", name="edit_file", arguments=make_args(self.n))
            return RouteResult(
                response=ProviderResponse(content="", tool_calls=[call], usage=UsageInfo()),
                provider=MockProvider(), provider_name="mock", model="m", account_id=None, account_label="mock",
            )
    return FakeRouter


async def run_loop(isolated_db, tmp_path, monkeypatch, make_args, router=None):
    factory = isolated_db
    (tmp_path / "storage.py").write_text("def f():\n    return 1\n")
    db = factory()
    project = Project(name="P", path=str(tmp_path), project_type="local")
    db.add(project); db.commit()
    session = Session(project_id=project.id, provider="gemini", approval_mode="Autonomous")
    db.add(session); db.commit()
    db.add(Message(session_id=session.id, role="user", content="fix storage")); db.commit()
    task = Task(session_id=session.id, prompt="fix storage", status="Created")
    db.add(task); db.commit()
    task_id = task.id
    db.close()

    monkeypatch.setattr(loop_module, "SessionLocal", factory)
    monkeypatch.setattr(loop_module, "ProviderRouter", router or make_fake_router(make_args))
    await AgentLoop(task_id).run()

    db = factory()
    t = db.query(Task).filter(Task.id == task_id).first()
    execs = db.query(ToolExecution).filter(ToolExecution.task_id == task_id).order_by(ToolExecution.created_at).all()
    out = (t.status, t.iteration, t.error_message, [e.error for e in execs])
    db.close()
    return out


async def test_failing_edits_with_different_patches_are_stopped_early(isolated_db, tmp_path, monkeypatch):
    status, iteration, error, errors = await run_loop(
        isolated_db, tmp_path, monkeypatch,
        lambda n: {"filepath": "storage.py", "search_block": f"this text does not exist {n}", "replace_block": "x"},
    )
    assert status == "Failed" and iteration == 10                   # not 60: a model that ignores every hint is still stopped
    assert "stopped after 10 edits" in error and "storage.py" in error
    assert "failed in a row" not in errors[0] and "failed in a row" in errors[1]   # escalating hint from the 2nd failure
    assert "switched off for storage.py" in errors[2]                              # 3rd failure: edit_file locked, use write_file
    assert "switched off for storage.py" in errors[3]                              # later calls are refused with the same instruction
    assert "closest" not in errors[0] or "storage.py" in errors[0]


async def test_agent_can_recover_by_rewriting_the_file_after_edit_failures(isolated_db, tmp_path, monkeypatch):
    """After edit_file is locked the model switches to write_file: the task must carry on, not fail."""
    def args(n):
        return {"filepath": "storage.py", "search_block": f"nope {n}", "replace_block": "x"}

    class Router:
        def __init__(self, *a, **k):
            self.n = 0

        async def complete(self, db, messages, tools):
            self.n += 1
            if self.n <= 3:
                call = ToolCallRequest(id=f"c{self.n}", name="edit_file", arguments=args(self.n))
            elif self.n == 4:
                call = ToolCallRequest(id="c4", name="write_file", arguments={"filepath": "storage.py", "content": "def f():\n    return 2\n"})
            else:
                return RouteResult(response=ProviderResponse(content="Done: f now returns 2.", tool_calls=[], usage=UsageInfo()),
                                   provider=MockProvider(), provider_name="mock", model="m", account_id=None, account_label="mock")
            return RouteResult(response=ProviderResponse(content="", tool_calls=[call], usage=UsageInfo()),
                               provider=MockProvider(), provider_name="mock", model="m", account_id=None, account_label="mock")

    status, iteration, error, errors = await run_loop(isolated_db, tmp_path, monkeypatch, args, router=Router)
    assert status == "Completed", error
    assert (tmp_path / "storage.py").read_text() == "def f():\n    return 2\n"


async def test_noop_edits_are_stopped_early(isolated_db, tmp_path, monkeypatch):
    status, iteration, error, _ = await run_loop(
        isolated_db, tmp_path, monkeypatch,
        lambda n: {"filepath": "storage.py", "search_block": "return 1", "replace_block": "return 1"},
    )
    # either the edit guard ("changed nothing") or the general loop guard ("repeating") ends it; it must not run for 60 steps
    assert status == "Failed" and iteration <= 10 and ("changed nothing" in error or "repeating" in error)

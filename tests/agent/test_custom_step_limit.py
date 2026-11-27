"""A custom step limit is exact (no 60/120 auto-extension) and also applies to a task that is already running."""
import pytest

from backend.agent import loop as loop_module
from backend.agent.loop import AgentLoop
from backend.agent.provider_router import RouteResult
from backend.agent.step_limit import clean_step_limit
from backend.database.models import Message, Project, Session, Task
from backend.providers.base import ProviderResponse, ToolCallRequest, UsageInfo
from backend.providers.mock_provider import MockProvider


def test_clean_step_limit():
    assert clean_step_limit(None) is None and clean_step_limit(0) is None
    assert clean_step_limit(25) == 25
    for bad in (-1, 10_001):
        with pytest.raises(ValueError):
            clean_step_limit(bad)


class ExploringRouter:
    """Always asks to read a file it has not read before (a failure with new arguments counts as exploring, not looping)."""
    def __init__(self, *a, **k):
        self.n = 0

    async def complete(self, db, messages, tools):
        self.n += 1
        call = ToolCallRequest(id=f"c{self.n}", name="read_file", arguments={"filepath": f"missing_{self.n}.py"})
        return RouteResult(response=ProviderResponse(content="", tool_calls=[call], usage=UsageInfo()), provider=MockProvider(),
                           provider_name="mock", model="m", account_id=None, account_label="mock")


async def test_custom_limit_is_exact_even_though_the_task_row_says_60(isolated_db, tmp_path, monkeypatch):
    factory = isolated_db
    db = factory()
    project = Project(name="P", path=str(tmp_path), project_type="local")
    db.add(project); db.commit()
    session = Session(project_id=project.id, provider="gemini", approval_mode="Autonomous", step_limit=4)
    db.add(session); db.commit()
    db.add(Message(session_id=session.id, role="user", content="do it")); db.commit()
    task = Task(session_id=session.id, prompt="do it", status="Created")          # max_iterations defaults to 60
    db.add(task); db.commit()
    tid = task.id
    db.close()
    monkeypatch.setattr(loop_module, "SessionLocal", factory)
    monkeypatch.setattr(loop_module, "ProviderRouter", ExploringRouter)
    await AgentLoop(tid).run()
    db = factory()
    t = db.query(Task).filter(Task.id == tid).first()
    assert (t.status, t.iteration, t.max_iterations) == ("Failed", 4, 4)
    assert "all 4 steps" in t.error_message
    db.close()

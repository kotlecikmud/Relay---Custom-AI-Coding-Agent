"""Stop / pause act immediately, "done" without edits is not accepted, the project venv is used, git status is live."""
import asyncio
import subprocess
import sys
import time

from backend.agent import loop as loop_module
from backend.agent.loop import AgentLoop
from backend.agent.provider_router import RouteResult
from backend.database.models import Message, Project, Session, Task
from backend.providers.base import ProviderResponse, ToolCallRequest, UsageInfo
from backend.providers.mock_provider import MockProvider
from backend.tools.terminal import TerminalRunner
from backend.tools.venv import find_venv, venv_note
from backend.vcs.manager import GitManager


def route(content="", calls=None, provider="gemini"):
    return RouteResult(response=ProviderResponse(content=content, tool_calls=calls or [], usage=UsageInfo()),
                       provider=MockProvider(), provider_name=provider, model="m", account_id=None, account_label="x")


def setup(factory, tmp_path, prompt):
    (tmp_path / "a.py").write_text("x = 1\n")
    db = factory()
    project = Project(name="P", path=str(tmp_path), project_type="local")
    db.add(project); db.commit()
    session = Session(project_id=project.id, provider="gemini", approval_mode="Autonomous", unlimited_steps=True)
    db.add(session); db.commit()
    db.add(Message(session_id=session.id, role="user", content=prompt)); db.commit()
    task = Task(session_id=session.id, prompt=prompt, status="Created")
    db.add(task); db.commit()
    tid = task.id
    db.close()
    return tid


def status_of(factory, tid):
    db = factory()
    t = db.query(Task).filter(Task.id == tid).first()
    out = (t.status, t.error_message)
    db.close()
    return out


async def test_done_without_any_edit_is_not_accepted(isolated_db, tmp_path, monkeypatch):
    tid = setup(isolated_db, tmp_path, "Fix the bug in a.py")

    class R:
        def __init__(self, *a, **k): pass
        async def complete(self, db, messages, tools):
            return route("I have fixed the bug.")

    monkeypatch.setattr(loop_module, "SessionLocal", isolated_db)
    monkeypatch.setattr(loop_module, "ProviderRouter", R)
    await AgentLoop(tid).run()
    status, error = status_of(isolated_db, tid)
    assert status == "Failed" and "did not change any file" in error


async def test_no_changes_needed_claim_is_accepted(isolated_db, tmp_path, monkeypatch):
    tid = setup(isolated_db, tmp_path, "Fix the bug in a.py")

    class R:
        def __init__(self, *a, **k): pass
        async def complete(self, db, messages, tools):
            return route("NO CHANGES NEEDED: a.py line 1 already sets x = 1.")

    monkeypatch.setattr(loop_module, "SessionLocal", isolated_db)
    monkeypatch.setattr(loop_module, "ProviderRouter", R)
    await AgentLoop(tid).run()
    assert status_of(isolated_db, tid)[0] == "Completed"


async def test_questions_are_not_gated(isolated_db, tmp_path, monkeypatch):
    tid = setup(isolated_db, tmp_path, "Explain what a.py does")

    class R:
        def __init__(self, *a, **k): pass
        async def complete(self, db, messages, tools):
            return route("It sets x to 1.")

    monkeypatch.setattr(loop_module, "SessionLocal", isolated_db)
    monkeypatch.setattr(loop_module, "ProviderRouter", R)
    await AgentLoop(tid).run()
    assert status_of(isolated_db, tid)[0] == "Completed"


async def test_cancel_interrupts_a_model_call_at_once(isolated_db, tmp_path, monkeypatch):
    tid = setup(isolated_db, tmp_path, "Explain a.py")

    class Slow:
        def __init__(self, *a, **k): pass
        async def complete(self, db, messages, tools):
            await asyncio.sleep(60)

    monkeypatch.setattr(loop_module, "SessionLocal", isolated_db)
    monkeypatch.setattr(loop_module, "ProviderRouter", Slow)
    agent = AgentLoop(tid)
    runner = asyncio.create_task(agent.run())
    await asyncio.sleep(0.6)
    t0 = time.time()
    agent.cancel()
    await asyncio.wait_for(runner, timeout=3)
    assert time.time() - t0 < 1.5
    assert status_of(isolated_db, tid)[0] == "Cancelled"


async def test_pause_parks_at_once_and_resume_continues(isolated_db, tmp_path, monkeypatch):
    tid = setup(isolated_db, tmp_path, "Explain a.py")
    calls = {"n": 0}

    class Slowish:
        def __init__(self, *a, **k): pass
        async def complete(self, db, messages, tools):
            calls["n"] += 1
            if calls["n"] == 1:
                await asyncio.sleep(60)          # the first call is in flight when pause arrives
            return route("It sets x.")

    monkeypatch.setattr(loop_module, "SessionLocal", isolated_db)
    monkeypatch.setattr(loop_module, "ProviderRouter", Slowish)
    agent = AgentLoop(tid)
    runner = asyncio.create_task(agent.run())
    await asyncio.sleep(0.6)
    agent.pause()
    await asyncio.sleep(0.4)
    assert status_of(isolated_db, tid)[0] == "Paused" and not runner.done()
    agent.resume()
    await asyncio.wait_for(runner, timeout=3)
    assert status_of(isolated_db, tid)[0] == "Completed" and calls["n"] == 2


async def test_cancel_kills_a_running_command(tmp_path):
    runner = TerminalRunner(tmp_path)
    task = asyncio.create_task(runner.run_command(f'"{sys.executable}" -c "import time; time.sleep(30)"', timeout=60))
    await asyncio.sleep(1.0)
    t0 = time.time()
    assert runner.kill_running()
    result = await asyncio.wait_for(task, timeout=5)
    assert time.time() - t0 < 3 and "stopped by the user" in result["output"]


async def test_terminal_uses_the_project_venv(tmp_path):
    subprocess.run([sys.executable, "-m", "venv", str(tmp_path / ".venv")], check=True)
    assert find_venv(tmp_path) == tmp_path / ".venv"
    assert ".venv" in venv_note(tmp_path)
    result = await TerminalRunner(tmp_path).run_command('python -c "import sys; print(sys.prefix)"')
    assert str(tmp_path / ".venv") in result["output"]
    pip = await TerminalRunner(tmp_path).run_command("python -m pip --version")
    assert str(tmp_path / ".venv") in pip["output"]


def test_no_venv_note_only_for_python_projects(tmp_path):
    assert venv_note(tmp_path) is None
    (tmp_path / "requirements.txt").write_text("x\n")
    assert "python -m venv .venv" in venv_note(tmp_path)


def test_git_status_is_live_and_hides_venvs(tmp_path):
    sh = lambda c: subprocess.run(c, shell=True, cwd=tmp_path, capture_output=True, text=True)
    sh("git init -q -b main && git config user.email a@b && git config user.name n")
    (tmp_path / "a.py").write_text("1\n"); sh("git add . && git commit -qm i")
    assert GitManager.get_status(tmp_path)["modified"] == []
    (tmp_path / "a.py").write_text("2\n"); (tmp_path / "pkg").mkdir(); (tmp_path / "pkg" / "m.py").write_text("x")
    subprocess.run([sys.executable, "-m", "venv", str(tmp_path / ".venv")], check=True)
    st = GitManager.get_status(tmp_path)
    assert st["modified"] == ["a.py"] and st["untracked"] == ["pkg/m.py"] and st["hidden_untracked"] == [".venv/"]

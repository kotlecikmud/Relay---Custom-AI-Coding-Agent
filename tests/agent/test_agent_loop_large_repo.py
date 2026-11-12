"""End-to-end: AgentLoop on a many-file repo, with a quota failure and key handoff in the middle of the task."""
import pytest

from backend.agent import loop as loop_module
from backend.agent import provider_router
from backend.database.models import Message, Project, ProviderAccount, Session, Task
from backend.providers.base import ProviderResponse, ToolCallRequest, UsageInfo
from backend.providers.errors import ProviderQuotaError
from backend.providers.fallback_queue import fallback_queue_manager
from backend.providers.interface import BaseProvider


class Scripted(BaseProvider):
    def __init__(self, *script):
        self.script, self.calls = list(script), []
    def estimate_tokens(self, t): return 1
    async def chat_stream(self, *a, **k): raise NotImplementedError
    async def chat_complete(self, messages, tools=None, model=None, temperature=0.2):
        self.calls.append({"model": model, "messages": list(messages), "tools": [t.name for t in (tools or [])]})
        item = self.script.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


def resp(text, *calls):
    return ProviderResponse(content=text, tool_calls=[ToolCallRequest(id=i, name=n, arguments=a) for i, n, a in calls], usage=UsageInfo())


@pytest.fixture
def setup(isolated_db, tmp_path, monkeypatch):
    # a repo with lots of files, a venv and node_modules that must stay out of the model's sight
    ws = tmp_path / "repo"
    for i in range(300):
        d = ws / f"pkg{i % 10}"
        d.mkdir(parents=True, exist_ok=True)
        (d / f"m{i}.py").write_text(f"def f{i}():\n    return {i}\n")
    (ws / "billing").mkdir()
    (ws / "billing" / "invoice.py").write_text("def total(items):\n    return sum(i.price for i in items) + 1  # BUG\n")
    (ws / "venv").mkdir(); (ws / "venv" / "pyvenv.cfg").write_text("x")
    (ws / "venv" / "junk.py").write_text("def junk(): pass")
    (ws / "node_modules").mkdir(); (ws / "node_modules" / "j.js").write_text("function j(){}")

    db = isolated_db()
    proj = Project(name="big", path=str(ws), project_type="local"); db.add(proj); db.commit()
    sess = Session(project_id=proj.id, provider="gemini", model="gemini-x", approval_mode="Autonomous"); db.add(sess); db.commit()
    db.add(Message(session_id=sess.id, role="user", content="Fix the bug in invoice total: it adds 1 extra")); db.commit()
    task = Task(session_id=sess.id, prompt="Fix the bug in invoice total: it adds 1 extra", status="Created"); db.add(task); db.commit()

    key_a = Scripted(ProviderQuotaError("429 insufficient_quota"))
    key_b = Scripted(
        resp("1. Find total\n2. Fix it", ("t1", "read_file", {"filepath": "billing/invoice.py"})),
        resp("", ("t2", "edit_file", {"filepath": "billing/invoice.py", "search_block": " + 1  # BUG", "replace_block": ""})),
        resp("Fixed: removed the stray +1 in billing/invoice.py."),
    )
    providers = {}
    for label, prio, prov in (("Key A", 0, key_a), ("Key B", 1, key_b)):
        acc = ProviderAccount(provider_name="gemini", label=label, encrypted_api_key="x", priority_order=prio, enabled=True, status="available")
        db.add(acc); db.commit(); providers[acc.id] = prov

    events = []
    async def record(session_id, event, payload): events.append((event, payload))
    monkeypatch.setattr(loop_module, "SessionLocal", isolated_db)
    monkeypatch.setattr(loop_module.sse_manager, "broadcast_event", record)
    monkeypatch.setattr(fallback_queue_manager, "create_provider_instance", lambda acc: providers[acc.id])
    async def no_sleep(_): return None
    monkeypatch.setattr(provider_router, "_sleep", no_sleep)
    return type("S", (), dict(ws=ws, task_id=task.id, session_id=sess.id, events=events, key_a=key_a, key_b=key_b, factory=isolated_db))


async def test_task_completes_after_key_handoff(setup):
    await loop_module.AgentLoop(setup.task_id).run()

    db = setup.factory()
    task = db.query(Task).filter(Task.id == setup.task_id).first()
    assert task.status == "Completed", task.error_message
    assert "+ 1" not in (setup.ws / "billing" / "invoice.py").read_text()      # the fix was really applied

    # session now points at the key that works
    assert db.query(Session).filter(Session.id == setup.session_id).first().provider == "gemini"
    names = [e for e, _ in setup.events]
    assert "provider_switched" in names and "account_rate_limited" in names

    # the new key was told it is taking over, and was given the repo map (not a raw directory dump)
    first_call_system = setup.key_b.calls[0]["messages"][0].content
    assert "[Handoff]" in first_call_system and "Key A" in first_call_system
    assert "Repository map" in first_call_system and "billing/invoice.py" in first_call_system
    assert "venv/junk.py" not in first_call_system and "node_modules" not in first_call_system.split("Structure")[1]
    assert setup.key_b.calls[0]["model"] is None or setup.key_b.calls[0]["model"] == "gemini-x"


async def test_chat_gets_thinking_and_one_line_progress(setup):
    await loop_module.AgentLoop(setup.task_id).run()
    progress = [p for e, p in setup.events if e == "progress"]
    phases = [p["phase"] for p in progress]
    texts = [p["text"] for p in progress]

    assert phases[0] == "scanning" and phases[-1] == "idle"             # status line is always cleared at the end
    assert "Thinking..." in texts
    assert "Reading billing/invoice.py" in texts and "Editing billing/invoice.py" in texts
    assert any(t.startswith("Quota reached on Key A") for t in texts)
    assert any(t.startswith("Indexed ") and "saved for future sessions" in t for t in texts)
    assert all(len(t) <= 120 for t in texts)                            # genuinely one compact line each
    scanned = next(p for e, p in setup.events if e == "repo_scanned")
    assert scanned["files"] >= 300 and "billing/invoice.py" in scanned["focus_files"]


async def test_all_keys_dead_fails_with_clear_message(setup):
    setup.key_b.script = [ProviderQuotaError("quota B")]
    await loop_module.AgentLoop(setup.task_id).run()
    db = setup.factory()
    task = db.query(Task).filter(Task.id == setup.task_id).first()
    assert task.status == "Failed"
    assert "Key A" in task.error_message and "Key B" in task.error_message


# ---- the "searched for a while, then said Completed" scenario ---------------------------------
def _endless_searcher(setup, n=8, patterns=("thermal", "thermal", "print", "thermal", "label", "print", "barcode", "label")):
    db = setup.factory()
    t = db.query(Task).filter(Task.id == setup.task_id).first()
    t.max_iterations = 6
    db.commit()
    setup.key_a.script = [resp("", (f"s{i}", "search_files", {"pattern": patterns[i % len(patterns)]})) for i in range(n)]


async def test_running_out_of_steps_is_reported_as_not_finished(setup):
    _endless_searcher(setup)
    await loop_module.AgentLoop(setup.task_id).run()

    db = setup.factory()
    task = db.query(Task).filter(Task.id == setup.task_id).first()
    assert task.status == "Failed"                                  # never "Completed" for unfinished work
    assert "NOT complete" in task.error_message and "continue" in task.error_message
    last = db.query(Message).filter(Message.session_id == setup.session_id, Message.role == "assistant").order_by(Message.created_at.desc()).first()
    assert "NOT complete" in last.content                           # and the user sees it in the chat
    statuses = [p["status"] for e, p in setup.events if e == "task_status"]
    assert statuses[-1] == "Failed" and "Completed" not in statuses


async def test_repeated_searches_are_not_re_executed_and_model_is_warned_to_wrap_up(setup):
    _endless_searcher(setup)
    await loop_module.AgentLoop(setup.task_id).run()

    from backend.database.models import ToolExecution
    db = setup.factory()
    execs = db.query(ToolExecution).filter(ToolExecution.task_id == setup.task_id).order_by(ToolExecution.created_at).all()
    outputs = [e.output for e in execs]
    assert '"duplicate": true' not in outputs[0]                    # first "thermal" search really ran
    assert sum('"duplicate": true' in o for o in outputs) >= 2      # repeats of thermal / print were short-circuited

    # at max_iterations-3 the model is told the budget is nearly gone
    assert "[Step budget]" in setup.key_a.calls[3]["messages"][0].content
    assert "[Step budget]" not in setup.key_a.calls[0]["messages"][0].content


def test_default_step_budget_is_larger_for_big_repos():
    assert Task.max_iterations.default.arg == 60


async def test_stuck_searching_withholds_search_tools_until_model_reads_a_file(setup):
    db = setup.factory()
    t = db.query(Task).filter(Task.id == setup.task_id).first(); t.max_iterations = 12; db.commit()
    same = lambda i: resp("", (f"s{i}", "search_files", {"pattern": "billing"}))
    setup.key_a.script = [same(0), same(1), same(2), same(3), same(4), same(5), same(6),
                          resp("Here is what I found: billing/invoice.py has the bug.")]
    await loop_module.AgentLoop(setup.task_id).run()

    assert "search_files" in setup.key_a.calls[0]["tools"]
    locked = [c for c in setup.key_a.calls if "search_files" not in c["tools"]]
    assert locked, "search tools should be withheld after repeated identical lookups"
    assert "read_file" in locked[0]["tools"] and "edit_file" in locked[0]["tools"]
    assert "[Stuck]" in locked[0]["messages"][0].content
    assert any(p["text"].startswith("Repeating searches") for e, p in setup.events if e == "progress")


async def test_agent_that_is_making_progress_extends_its_own_budget(setup):
    db = setup.factory()
    t = db.query(Task).filter(Task.id == setup.task_id).first(); t.max_iterations = 3; db.commit()
    setup.key_a.script = [resp("", (f"w{i}", "write_file", {"filepath": f"notes/n{i}.txt", "content": str(i)})) for i in range(6)] \
        + [resp("All done.")]
    await loop_module.AgentLoop(setup.task_id).run()

    db = setup.factory()
    task = db.query(Task).filter(Task.id == setup.task_id).first()
    assert task.status == "Completed" and task.max_iterations == 33     # extended by 30, no "type continue"
    assert (setup.ws / "notes" / "n5.txt").exists()
    assert any("extended step budget" in p["text"] for e, p in setup.events if e == "progress")


async def test_second_session_reuses_stored_index_instead_of_rescanning(setup, monkeypatch):
    from backend.context import repo_scanner
    await loop_module.AgentLoop(setup.task_id).run()
    first = next(p for e, p in setup.events if e == "repo_scanned")
    assert first["source"] == "built" and first["added"] >= 300

    # a *new session* on the same project, later
    db = setup.factory()
    proj = db.query(Task).filter(Task.id == setup.task_id).first().session.project
    sess2 = Session(project_id=proj.id, provider="gemini", model="gemini-x", approval_mode="Autonomous"); db.add(sess2); db.commit()
    db.add(Message(session_id=sess2.id, role="user", content="explain invoice total")); db.commit()
    task2 = Task(session_id=sess2.id, prompt="explain invoice total", status="Created"); db.add(task2); db.commit()
    setup.key_a.script = [resp("It sums prices.")]
    setup.events.clear()
    parsed = []
    orig = repo_scanner.RepoScanner.extract_symbols
    monkeypatch.setattr(repo_scanner.RepoScanner, "extract_symbols", staticmethod(lambda *a, **k: (parsed.append(1), orig(*a, **k))[1]))
    repo_scanner._SYMBOL_CACHE.clear()

    await loop_module.AgentLoop(task2.id).run()
    second = next(p for e, p in setup.events if e == "repo_scanned")
    # the first task edited billing/invoice.py, so exactly that one file is re-read; the other 300+ come from the stored index
    assert second["source"] == "updated" and second["reparsed"] == 1 and second["reused"] >= 300
    assert len(parsed) == 1
    assert any(p["text"] == "Index updated: 1 changed" for e, p in setup.events if e == "progress")
    assert "Repository map" in setup.key_a.calls[-1]["messages"][0].content        # the model still gets the full map

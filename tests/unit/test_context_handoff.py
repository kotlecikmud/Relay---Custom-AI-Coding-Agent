from backend.context.manager import ContextManager as C
from backend.providers.base import ChatMessage as M, ToolCallRequest as T
from backend.providers.gemini_provider import GeminiProvider
from backend.providers.anthropic_provider import AnthropicProvider


def call(i, name="read_file", **args): return T(id=f"c{i}", name=name, arguments=args or {"filepath": f"f{i}.py"})


def long_history(n=30):
    msgs = [M(role="system", content="sys"), M(role="user", content="first ever request"), M(role="user", content="CURRENT TASK")]
    for i in range(n):
        msgs.append(M(role="assistant", content="", tool_calls=[call(i)]))
        msgs.append(M(role="tool", content="x" * 5000, tool_call_id=f"c{i}"))
    return msgs


def test_compaction_never_splits_tool_call_from_result_and_keeps_current_task():
    out = C.compact_context(long_history(), max_tokens=4000)
    call_ids = [tc.id for m in out if m.tool_calls for tc in m.tool_calls]
    result_ids = [m.tool_call_id for m in out if m.role == "tool"]
    assert call_ids == result_ids and call_ids
    assert any(m.content == "CURRENT TASK" for m in out)           # old code could drop this
    assert any("Already done earlier" in m.content for m in out)   # digest of dropped work
    assert sum(len(m.content) for m in out) < 4000 * 4 * 1.2


def test_sanitize_repairs_interrupted_and_orphaned_tool_messages():
    msgs = [M(role="user", content="u"),
            M(role="assistant", content="", tool_calls=[call(1), call(2)]),
            M(role="tool", content="r1", tool_call_id="c1"),           # c2 never answered (task was cancelled)
            M(role="tool", content="stray", tool_call_id="zzz"),       # orphan
            M(role="user", content="next")]
    out = C.sanitize_history(msgs)
    assert [m.role for m in out] == ["user", "assistant", "tool", "tool", "user"]
    assert out[3].tool_call_id == "c2" and "interrupted" in out[3].content


def test_tool_output_is_bounded():
    big = "a" * 100_000
    assert len(C.truncate_tool_output(big)) < 13_000 and "omitted" in C.truncate_tool_output(big)
    assert C.truncate_tool_output("small") == "small"


def test_gemini_replays_foreign_tool_calls_as_text_but_keeps_own_native():
    g = GeminiProvider(api_key="k")
    msgs = [M(role="system", content="s"), M(role="user", content="go"),
            M(role="assistant", content="", tool_calls=[T(id="a", name="read_file", arguments={"filepath": "x"}, origin_provider="anthropic")]),
            M(role="tool", content="CLAUDE-RESULT", tool_call_id="a"),
            M(role="assistant", content="", tool_calls=[T(id="b", name="list_dir", arguments={}, origin_provider="gemini", thought_signature="sig")]),
            M(role="tool", content="GEM-RESULT", tool_call_id="b")]
    _, contents = g._build_contents(msgs)
    parts = [p for c in contents for p in c["parts"]]
    fcalls = [p["functionCall"]["name"] for p in parts if "functionCall" in p]
    assert fcalls == ["list_dir"]                                        # only Gemini's own, signed call stays structured
    assert any("CLAUDE-RESULT" in p.get("text", "") for p in parts)
    assert any(p.get("thoughtSignature") == "sig" for p in parts)


def test_anthropic_merges_parallel_tool_results_into_one_turn(monkeypatch):
    captured = {}

    class FakeResp:
        status_code = 200; headers = {}
        text = ""
        def json(self): return {"content": [{"type": "text", "text": "ok"}], "usage": {}}

    class FakeClient:
        def __init__(self, *a, **k): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def post(self, url, headers=None, json=None):
            captured.update(json); return FakeResp()

    import backend.providers.anthropic_provider as ap
    monkeypatch.setattr(ap.httpx, "AsyncClient", FakeClient)
    import asyncio
    msgs = [M(role="system", content="s"), M(role="user", content="go"),
            M(role="assistant", content="", tool_calls=[call(1), call(2)]),
            M(role="tool", content="r1", tool_call_id="c1"), M(role="tool", content="r2", tool_call_id="c2")]
    asyncio.run(AnthropicProvider(api_key="k").chat_complete(msgs))
    user_turns = [m for m in captured["messages"] if m["role"] == "user" and isinstance(m["content"], list)]
    assert len(user_turns) == 1 and len(user_turns[0]["content"]) == 2

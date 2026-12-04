"""Native Ollama provider + recovery of tool calls that models write as text."""
import json

import httpx
import pytest

from backend.agent.tool_executor import TOOL_DEFINITIONS, resolve_tool_name
from backend.providers import ollama_provider as op
from backend.providers.base import ChatMessage, ToolCallRequest
from backend.providers.errors import ProviderModelError, ProviderRequestTooLargeError, ProviderTransientError
from backend.providers.ollama_provider import OllamaProvider, is_ollama_endpoint, normalize_ollama_url
from backend.providers.registry import ProviderRegistry
from backend.providers.text_tool_calls import extract_text_tool_calls

KNOWN = {t.name for t in TOOL_DEFINITIONS}


# ------------------------------------------------------------------------------------------------ text tool calls
@pytest.mark.parametrize("text,name,args", [
    ('Fixing.\n<tool_call>\n{"name": "edit_file", "arguments": {"filepath": "a.py", "search_block": "x", "replace_block": "y"}}\n</tool_call>', "edit_file", {"filepath": "a.py", "search_block": "x", "replace_block": "y"}),
    ('```json\n{"name":"write_file","arguments":{"filepath":"b.py","content":"print(1)"}}\n```', "write_file", {"filepath": "b.py", "content": "print(1)"}),
    ('{"tool": "read_file", "parameters": {"filepath": "c.py"}}', "read_file", {"filepath": "c.py"}),
    ('<tool_call>{"name":"run_terminal","arguments":"{\\"command\\": \\"pytest -q\\"}"}</tool_call>', "run_terminal", {"command": "pytest -q"}),
    ('<tool_call>\n<function=write_file>\n<parameter=filepath>\nx.py\n</parameter>\n<parameter=content>\nprint("hi")\n</parameter>\n</function>\n</tool_call>', "write_file", {"filepath": "x.py", "content": 'print("hi")'}),
    ('<tool_call>{"name":"edit","arguments":{"path":"a"}}</tool_call>', "edit_file", {"path": "a"}),   # alias name resolved
])
def test_text_tool_calls_are_recovered(text, name, args):
    clean, calls = extract_text_tool_calls(text, KNOWN, resolve_tool_name)
    assert [(c.name, c.arguments) for c in calls] == [(name, args)]
    assert "tool_call" not in clean


def test_ordinary_json_and_code_are_left_alone():
    text = 'Config: {"name": "my-app", "version": 2}\n```python\nprint(1)\n```'
    assert extract_text_tool_calls(text, KNOWN, resolve_tool_name) == (text, [])
    assert extract_text_tool_calls('{"name": "launch_missiles", "arguments": {}}', KNOWN, resolve_tool_name)[1] == []


def test_several_calls_in_one_reply():
    text = '<tool_call>{"name":"read_file","arguments":{"filepath":"a"}}</tool_call><tool_call>{"name":"read_file","arguments":{"filepath":"b"}}</tool_call>'
    assert [c.arguments["filepath"] for c in extract_text_tool_calls(text, KNOWN)[1]] == ["a", "b"]


# ------------------------------------------------------------------------------------------------ provider
def fake_post(monkeypatch, responses, sent):
    async def _post(self, payload):
        sent.append(json.loads(json.dumps(payload)))
        status, body = responses.pop(0)
        return httpx.Response(status, json=body) if isinstance(body, dict) else httpx.Response(status, text=body)
    monkeypatch.setattr(OllamaProvider, "_post", _post)


def msgs():
    return [ChatMessage(role="system", content="You are an agent."), ChatMessage(role="user", content="update app.py")]


def test_url_helpers():
    assert normalize_ollama_url("http://localhost:11434/v1") == "http://localhost:11434"
    assert normalize_ollama_url("http://h:11434/") == "http://h:11434"
    assert is_ollama_endpoint("http://localhost:11434/v1") and is_ollama_endpoint(None) and not is_ollama_endpoint("http://localhost:8000/v1")


def test_registry_uses_native_provider_for_ollama_and_local_qwen(isolated_db):
    from backend.database.models import ProviderAccount
    from backend.providers.openai_provider import OpenAICompatibleProvider
    reg = ProviderRegistry()
    assert isinstance(reg.get_provider("ollama"), OllamaProvider)
    assert isinstance(reg.get_provider("local_qwen"), OllamaProvider)
    # a non-Ollama server behind local_qwen keeps the OpenAI-compatible client
    db = isolated_db()
    db.add(ProviderAccount(provider_name="local_qwen", label="vllm box", base_url="http://localhost:8000/v1", enabled=True))
    db.commit()
    assert isinstance(reg.get_provider("local_qwen", db=db), OpenAICompatibleProvider)
    db.close()


async def test_request_carries_num_ctx_tools_and_agent_directive(monkeypatch):
    sent = []
    fake_post(monkeypatch, [(200, {"message": {"role": "assistant", "content": "ok"}, "prompt_eval_count": 50, "eval_count": 5})], sent)
    prov = OllamaProvider(num_ctx=12345)
    await prov.chat_complete(msgs(), TOOL_DEFINITIONS, "qwen2.5-coder")
    p = sent[0]
    assert p["options"]["num_ctx"] == 12345 and p["stream"] is False and len(p["tools"]) == len(TOOL_DEFINITIONS)
    assert "CAN read, create, edit" in p["messages"][0]["content"]          # told it really has tools


async def test_native_tool_call_is_returned(monkeypatch):
    sent = []
    body = {"message": {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "read_file", "arguments": {"filepath": "a.py"}}}]},
            "prompt_eval_count": 10, "eval_count": 3}
    fake_post(monkeypatch, [(200, body)], sent)
    r = await OllamaProvider().chat_complete(msgs(), TOOL_DEFINITIONS, "m")
    assert [(c.name, c.arguments) for c in r.tool_calls] == [("read_file", {"filepath": "a.py"})] and r.finish_reason == "tool_calls"


async def test_tool_call_written_as_text_becomes_a_real_call(monkeypatch):
    """The reported bug: qwen answered with the call as text, the agent saw 'no tool call' and stopped."""
    sent = []
    text = '<tool_call>{"name": "edit_file", "arguments": {"filepath": "a.py", "search_block": "1", "replace_block": "2"}}</tool_call>'
    fake_post(monkeypatch, [(200, {"message": {"role": "assistant", "content": text}, "prompt_eval_count": 10, "eval_count": 3})], sent)
    r = await OllamaProvider().chat_complete(msgs(), TOOL_DEFINITIONS, "m")
    assert r.tool_calls and r.tool_calls[0].name == "edit_file" and "tool_call" not in r.content


async def test_model_without_tool_support_falls_back_to_text_protocol(monkeypatch):
    op._NO_NATIVE_TOOLS.discard("plain-model")
    sent = []
    ok = {"message": {"role": "assistant", "content": '<tool_call>{"name":"list_dir","arguments":{}}</tool_call>'}, "prompt_eval_count": 10, "eval_count": 3}
    fake_post(monkeypatch, [(400, {"error": "registry.ollama.ai/library/plain-model does not support tools"}), (200, ok)], sent)
    r = await OllamaProvider().chat_complete(msgs(), TOOL_DEFINITIONS, "plain-model")
    assert "tools" in sent[0] and "tools" not in sent[1]
    assert "<tool_call>" in sent[1]["messages"][0]["content"] and "list_dir" in sent[1]["messages"][0]["content"]
    assert r.tool_calls[0].name == "list_dir"
    assert "plain-model" in op._NO_NATIVE_TOOLS


async def test_history_is_converted_for_native_and_text_mode(monkeypatch):
    history = msgs() + [
        ChatMessage(role="assistant", content="", tool_calls=[ToolCallRequest(id="t1", name="read_file", arguments={"filepath": "a"})]),
        ChatMessage(role="tool", content="file body", tool_call_id="t1"),
    ]
    prov = OllamaProvider()
    native = prov._convert(history, True)
    assert native[2]["tool_calls"][0]["function"] == {"name": "read_file", "arguments": {"filepath": "a"}}
    assert native[3] == {"role": "tool", "content": "file body", "tool_name": "read_file"}
    text = prov._convert(history, False)
    assert "<tool_call>" in text[2]["content"] and text[3]["role"] == "user" and "<tool_response>" in text[3]["content"]


async def test_prompt_larger_than_context_is_reported_as_too_large_not_silently_cut(monkeypatch):
    sent = []
    fake_post(monkeypatch, [], sent)
    big = [ChatMessage(role="system", content="x" * 40000), ChatMessage(role="user", content="go")]
    with pytest.raises(ProviderRequestTooLargeError) as e:
        await OllamaProvider(num_ctx=4096).chat_complete(big, TOOL_DEFINITIONS, "m")
    assert e.value.limit_tokens == 4096 and not sent


async def test_ollama_side_truncation_is_detected(monkeypatch):
    sent = []
    fake_post(monkeypatch, [(200, {"message": {"role": "assistant", "content": "hi"}, "prompt_eval_count": 4096, "eval_count": 3})], sent)
    with pytest.raises(ProviderRequestTooLargeError):
        await OllamaProvider(num_ctx=4096).chat_complete(msgs(), None, "m")


async def test_missing_model_has_an_actionable_message(monkeypatch):
    sent = []
    fake_post(monkeypatch, [(404, {"error": "model 'nope' not found"})], sent)
    with pytest.raises(ProviderModelError) as e:
        await OllamaProvider().chat_complete(msgs(), None, "nope")
    assert "ollama pull nope" in str(e.value)


async def test_unreachable_server_has_an_actionable_message(monkeypatch):
    async def refuse(self, *a, **k):
        raise httpx.ConnectError("refused")
    monkeypatch.setattr(httpx.AsyncClient, "post", refuse)       # the real _post runs, so its ConnectError handling is exercised
    with pytest.raises(ProviderTransientError) as e:
        await OllamaProvider(base_url="http://localhost:11434").chat_complete(msgs(), None, "m")
    assert "ollama serve" in str(e.value)


# ------------------------------------------------------------------------------------------------ Settings -> Local AI readiness test
@pytest.mark.parametrize("msg,expected", [
    ({"content": "", "tool_calls": [{"function": {"name": "write_file", "arguments": {"filepath": "hello.txt", "content": "hi"}}}]}, "native"),
    ({"content": '<tool_call>{"name":"write_file","arguments":{"filepath":"hello.txt","content":"hi"}}</tool_call>'}, "text"),
    ({"content": "Sure! Here is the code:\n```\nhi\n```"}, "none"),
])
async def test_agent_readiness_check_classifies_the_model(monkeypatch, msg, expected):
    from backend.api.routes import _ollama_agent_readiness

    async def fake_post(self, url, json=None, **kw):
        assert json["options"]["num_ctx"] >= 4096 and json["tools"]
        return httpx.Response(200, json={"message": msg}, request=httpx.Request("POST", url))
    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    out = await _ollama_agent_readiness("http://localhost:11434", "qwen2.5-coder")
    assert out["tool_calling"] == expected and out["agent_ready"] == (expected != "none")

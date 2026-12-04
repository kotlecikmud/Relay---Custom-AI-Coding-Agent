"""Groq/OpenAI 'Request too large' (HTTP 413): shrink and retry, never treat it as a quota."""
import pytest

from backend.providers.base import ChatMessage, ToolCallRequest, ToolDefinition
from backend.providers.errors import (
    ProviderRequestTooLargeError, classify_error, parse_retry_seconds, raise_for_http_error,
)
from backend.context.manager import ContextManager

GROQ_413 = (
    '{"error":{"message":"Request too large for model `openai/gpt-oss-120b` in organization `org_x` service tier '
    '`on_demand` on tokens per minute (TPM): Limit 8000, Requested 16311, please reduce your message size and try '
    'again. Need more tokens? Upgrade to Dev Tier today at https://console.groq.com/settings/billing",'
    '"type":"tokens","code":"rate_limit_exceeded"}}'
)


def test_groq_413_is_too_large_not_quota():
    with pytest.raises(ProviderRequestTooLargeError) as exc:
        raise_for_http_error("groq", 413, GROQ_413, {})
    info = classify_error(exc.value)
    assert info.kind == "too_large"
    assert (info.limit_tokens, info.requested_tokens) == (8000, 16311)
    assert info.switch_worthy


def test_plain_text_413_is_also_too_large():
    assert classify_error(RuntimeError("groq error 413: " + GROQ_413)).kind == "too_large"


def test_per_minute_limit_with_used_is_still_a_rate_limit():
    body = "Rate limit reached on tokens per minute (TPM): Limit 8000, Used 7500, Requested 3000. Please try again in 3.75s."
    with pytest.raises(Exception) as exc:
        raise_for_http_error("groq", 429, body, {})
    info = classify_error(exc.value)
    assert info.kind == "rate_limit" and info.cooldown_seconds() == pytest.approx(3.75)


def test_daily_limit_is_a_quota():
    body = "Rate limit reached on tokens per day (TPD): Limit 200000, Used 199900, Requested 500. Please try again in 59m12.5s."
    with pytest.raises(Exception) as exc:
        raise_for_http_error("groq", 429, body, {})
    assert classify_error(exc.value).kind == "quota"


def test_milliseconds_are_not_minutes():
    assert parse_retry_seconds("Please try again in 250ms") in (None, 0.25)


def _convo():
    msgs = [ChatMessage(role="system", content="S " + "repo map line\n" * 1800), ChatMessage(role="user", content="Fix the bug")]
    for i in range(6):
        msgs.append(ChatMessage(role="assistant", content="", tool_calls=[ToolCallRequest(id=f"c{i}", name="read_file", arguments={"filepath": f"f{i}.py"})]))
        msgs.append(ChatMessage(role="tool", tool_call_id=f"c{i}", content="code line\n" * 1100))
    msgs.append(ChatMessage(role="assistant", content="", tool_calls=[ToolCallRequest(id="cw", name="write_file", arguments={"filepath": "a.py", "content": "z" * 20000})]))
    msgs.append(ChatMessage(role="tool", tool_call_id="cw", content='{"status":"ok"}'))
    return msgs


@pytest.mark.parametrize("limit", [8000, 6000, 4000])
def test_fit_to_limit_shrinks_and_keeps_structure(limit):
    tools = [ToolDefinition(name=f"t{i}", description="x" * 300, parameters={"type": "object", "properties": {}}) for i in range(10)]
    msgs = _convo()
    assert ContextManager.estimate_request_tokens(msgs, tools) > limit
    out = ContextManager.fit_to_limit(msgs, tools, limit)
    assert ContextManager.estimate_request_tokens(out, tools) <= limit * 0.85
    assert out[0].role == "system" and any(m.role == "user" and m.content == "Fix the bug" for m in out)
    for i, m in enumerate(out):                       # every tool call still has its result right after it
        if m.role == "assistant" and m.tool_calls:
            ids = {tc.id for tc in m.tool_calls}
            assert ids == {x.tool_call_id for x in out[i + 1:i + 1 + len(ids)] if x.role == "tool"}


def test_small_request_is_left_alone():
    small = [ChatMessage(role="system", content="hi"), ChatMessage(role="user", content="q")]
    assert ContextManager.fit_to_limit(small, None, 8000) is small

from datetime import datetime, timezone

import pytest

from backend.agent import provider_router
from backend.agent.provider_router import AllProvidersExhausted, ProviderRouter
from backend.database.models import ProviderAccount
from backend.providers.base import ChatMessage, ProviderResponse, ToolCallRequest, UsageInfo
from backend.providers.errors import ProviderQuotaError, ProviderRateLimitError, ProviderTransientError
from backend.providers.fallback_queue import fallback_queue_manager
from backend.providers.interface import BaseProvider


class Scripted(BaseProvider):
    """Provider that plays back a list of exceptions / responses and records how it was called."""
    def __init__(self, *script):
        self.script, self.calls = list(script), []

    def estimate_tokens(self, text): return 1
    async def chat_stream(self, *a, **k): raise NotImplementedError

    async def chat_complete(self, messages, tools=None, model=None, temperature=0.2):
        self.calls.append({"model": model, "messages": messages})
        item = self.script.pop(0) if len(self.script) > 1 else self.script[0]
        if isinstance(item, BaseException):
            raise item
        return item


def ok(text="done", tool=False):
    calls = [ToolCallRequest(id="c1", name="list_dir", arguments={})] if tool else []
    return ProviderResponse(content=text, tool_calls=calls, usage=UsageInfo())


@pytest.fixture
def env(isolated_db, monkeypatch):
    db = isolated_db()
    providers, events = {}, []

    def add(provider, label, prio, script, model=None, key="k"):
        acc = ProviderAccount(provider_name=provider, label=label, encrypted_api_key=key, priority_order=prio,
                              default_model=model, enabled=True, status="available")
        db.add(acc); db.commit()
        providers[acc.id] = script
        return acc

    monkeypatch.setattr(fallback_queue_manager, "create_provider_instance", lambda acc: providers[acc.id])
    monkeypatch.setattr(provider_router, "TRANSIENT_RETRY_DELAYS", (0, 0))

    async def fast_sleep(_): return None
    monkeypatch.setattr(provider_router, "_sleep", fast_sleep)

    async def emit(kind, payload): events.append((kind, payload))

    def router(provider="gemini", model=None, cancel=lambda: False):
        return ProviderRouter("s1", provider, model, emit, cancel)

    yield type("Env", (), {"db": db, "add": staticmethod(add), "events": events, "router": staticmethod(router)})
    db.close()


async def test_quota_on_key_a_hands_off_to_key_b(env):
    a = env.add("gemini", "Gemini A", 0, Scripted(ProviderQuotaError("429 quota exhausted: insufficient_quota")))
    env.add("gemini", "Gemini B", 1, Scripted(ok("from B", tool=True)))
    r = env.router()
    res = await r.complete(env.db, [ChatMessage(role="user", content="hi")], None)

    assert res.response.content == "from B" and res.account_label == "Gemini B"
    assert res.response.tool_calls[0].origin_provider == "gemini"
    env.db.refresh(a)
    assert a.status == "rate_limited" and a.enabled
    secs = (a.reset_at.replace(tzinfo=timezone.utc) - datetime.now(timezone.utc)).total_seconds()
    assert 3000 < secs <= 3600                      # quota -> long cooldown, not the old 60s guess
    kinds = [k for k, _ in env.events]
    assert "account_rate_limited" in kinds and "provider_switched" in kinds
    sw = dict(env.events)["provider_switched"]
    assert sw["from"] == "gemini" and sw["to"] == "gemini"      # key rotation inside one provider is reported too
    # the next call sticks to key B and does not touch parked key A
    res2 = await r.complete(env.db, [ChatMessage(role="user", content="again")], None)
    assert res2.account_label == "Gemini B" and not res2.switched


async def test_retry_after_header_sets_cooldown(env):
    a = env.add("openai", "A", 0, Scripted(ProviderRateLimitError("429", retry_after=12)))
    env.add("openai", "B", 1, Scripted(ok()))
    await env.router("openai").complete(env.db, [ChatMessage(role="user", content="x")], None)
    env.db.refresh(a)
    secs = (a.reset_at.replace(tzinfo=timezone.utc) - datetime.now(timezone.utc)).total_seconds()
    assert 8 < secs <= 12


async def test_same_provider_keys_are_tried_before_other_providers(env):
    anth = env.add("anthropic", "Claude", 0, Scripted(ok("claude")))
    env.add("gemini", "G1", 1, Scripted(ProviderQuotaError("quota")))
    env.add("gemini", "G2", 2, Scripted(ok("g2")))
    res = await env.router("gemini").complete(env.db, [ChatMessage(role="user", content="x")], None)
    assert res.response.content == "g2"                       # chose the user's provider, rotated its keys
    assert anth.id not in [e[1].get("account_id") for e in env.events]


async def test_model_name_never_leaks_to_another_provider(env):
    env.add("anthropic", "Claude", 0, Scripted(ProviderQuotaError("quota")), model=None)
    gem = Scripted(ok("g"))
    env.add("gemini", "G", 1, gem)
    res = await env.router("anthropic", model="claude-sonnet-x").complete(env.db, [ChatMessage(role="user", content="x")], None)
    assert res.provider_name == "gemini" and res.switched
    assert gem.calls[0]["model"] is None                      # NOT "claude-sonnet-x"
    assert res.model is None


async def test_transient_error_is_retried_on_same_key(env):
    flaky = Scripted(ProviderTransientError("503"), ProviderTransientError("503"), ok("third time"))
    env.add("gemini", "Flaky", 0, flaky)
    other = Scripted(ok("other"))
    env.add("gemini", "Other", 1, other)
    res = await env.router().complete(env.db, [ChatMessage(role="user", content="x")], None)
    assert res.response.content == "third time" and len(flaky.calls) == 3 and not other.calls


async def test_persistent_outage_parks_key_briefly_and_moves_on(env):
    down = env.add("gemini", "Down", 0, Scripted(ProviderTransientError("503")))
    env.add("gemini", "Up", 1, Scripted(ok("up")))
    res = await env.router().complete(env.db, [ChatMessage(role="user", content="x")], None)
    env.db.refresh(down)
    assert res.account_label == "Up" and down.status == "rate_limited"


async def test_rejected_key_is_disabled_and_next_key_used(env):
    bad = env.add("openai", "Bad", 0, Scripted(PermissionError("401 invalid api key")))
    env.add("openai", "Good", 1, Scripted(ok("good")))
    res = await env.router("openai").complete(env.db, [ChatMessage(role="user", content="x")], None)
    env.db.refresh(bad)
    assert res.account_label == "Good" and bad.enabled is False and bad.status == "error"
    assert "account_error" in [k for k, _ in env.events]


async def test_all_keys_out_of_quota_reports_each_key(env):
    env.add("gemini", "A", 0, Scripted(ProviderQuotaError("quota A")))
    env.add("openai", "B", 1, Scripted(ProviderQuotaError("quota B")))
    with pytest.raises(AllProvidersExhausted) as e:
        await env.router().complete(env.db, [ChatMessage(role="user", content="x")], None)
    msg = str(e.value)
    assert "A (gemini) [quota]" in msg and "B (openai) [quota]" in msg
    assert "becomes available in about" in msg


async def test_short_rate_limits_wait_then_recover(env):
    # both keys are throttled for a fraction of a second; the router waits and then succeeds
    a = Scripted(ProviderRateLimitError("429", retry_after=0.05), ok("recovered"))
    env.add("gemini", "A", 0, a)
    env.add("gemini", "B", 1, Scripted(ProviderRateLimitError("429", retry_after=0.05), ok("recovered B")))
    import asyncio
    async def real_short_sleep(_): await asyncio.sleep(0.08)
    provider_router._sleep = real_short_sleep
    res = await env.router().complete(env.db, [ChatMessage(role="user", content="x")], None)
    assert res.response.content.startswith("recovered")
    assert any(k == "progress" and p["phase"] == "waiting" for k, p in env.events)


async def test_cancel_during_wait_does_not_hang(env):
    env.add("gemini", "A", 0, Scripted(ProviderRateLimitError("429", retry_after=30)))
    with pytest.raises(AllProvidersExhausted):
        await env.router(cancel=lambda: True).complete(env.db, [ChatMessage(role="user", content="x")], None)


async def test_progress_line_announces_the_switch(env):
    env.add("gemini", "A", 0, Scripted(ProviderQuotaError("quota")))
    env.add("gemini", "B", 1, Scripted(ok()))
    await env.router().complete(env.db, [ChatMessage(role="user", content="x")], None)
    texts = [p["text"] for k, p in env.events if k == "progress"]
    assert any("Quota reached on A" in t and "switching to B" in t for t in texts)


async def test_provider_timeout_is_retried_only_once(env):
    import httpx
    slow = Scripted(httpx.ReadTimeout("timed out"))
    env.add("gemini", "Slow", 0, slow)
    env.add("gemini", "Fast", 1, Scripted(ok("fast")))
    res = await env.router().complete(env.db, [ChatMessage(role="user", content="x")], None)
    assert res.account_label == "Fast" and len(slow.calls) == 2     # 1 try + 1 retry, not 3

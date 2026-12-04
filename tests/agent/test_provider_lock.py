"""Provider lock: the agent must stay on the chosen provider and WAIT for its limit to reset instead of falling back."""
import asyncio

import pytest

from backend.agent import provider_router
from backend.agent.provider_router import AllProvidersExhausted, ProviderRouter, format_duration
from backend.database.models import ProviderAccount
from backend.providers.base import ChatMessage, ProviderResponse, UsageInfo
from backend.providers.errors import ProviderQuotaError, ProviderRateLimitError
from backend.providers.fallback_queue import fallback_queue_manager
from backend.providers.interface import BaseProvider

MSG = [ChatMessage(role="user", content="x")]


class Scripted(BaseProvider):
    def __init__(self, *script):
        self.script, self.calls = list(script), []

    def estimate_tokens(self, text): return 1
    async def chat_stream(self, *a, **k): raise NotImplementedError

    async def chat_complete(self, messages, tools=None, model=None, temperature=0.2):
        self.calls.append(model)
        item = self.script.pop(0) if len(self.script) > 1 else self.script[0]
        if isinstance(item, BaseException):
            raise item
        return item


def ok(text="done"):
    return ProviderResponse(content=text, tool_calls=[], usage=UsageInfo())


@pytest.fixture
def env(isolated_db, monkeypatch):
    db = isolated_db()
    scripts, events = {}, []

    def add(provider, label, prio, script):
        acc = ProviderAccount(provider_name=provider, label=label, encrypted_api_key="k", priority_order=prio,
                              enabled=True, status="available")
        db.add(acc); db.commit()
        scripts[acc.id] = script
        return acc

    monkeypatch.setattr(fallback_queue_manager, "create_provider_instance", lambda acc: scripts[acc.id])
    monkeypatch.setattr(provider_router, "TRANSIENT_RETRY_DELAYS", (0, 0))

    async def short_sleep(_): await asyncio.sleep(0.03)   # real (tiny) time so short cooldowns really expire
    monkeypatch.setattr(provider_router, "_sleep", short_sleep)

    async def emit(kind, payload): events.append((kind, payload))

    def router(provider, locked, cancel=lambda: False):
        return ProviderRouter("s1", provider, None, emit, cancel, lock_provider=locked)

    yield type("Env", (), {"db": db, "add": staticmethod(add), "events": events, "router": staticmethod(router)})
    db.close()


async def test_locked_provider_waits_for_reset_instead_of_falling_back(env):
    groq = Scripted(ProviderRateLimitError("429 tokens per minute", retry_after=0.05), ok("groq is back"))
    gemini = Scripted(ok("gemini fallback"))
    env.add("groq", "Groq", 0, groq)
    env.add("gemini", "Gemini", 1, gemini)

    res = await env.router("groq", locked=True).complete(env.db, MSG, None)

    assert res.response.content == "groq is back" and res.provider_name == "groq"
    assert gemini.calls == []                                   # the other provider was never touched
    waits = [p["text"] for k, p in env.events if k == "progress" and p["phase"] == "waiting"]
    assert waits and "locked" in waits[0] and "retrying in" in waits[0]


async def test_unlocked_router_still_falls_back_to_other_provider(env):
    env.add("groq", "Groq", 0, Scripted(ProviderRateLimitError("429", retry_after=60)))
    env.add("gemini", "Gemini", 1, Scripted(ok("gemini fallback")))
    res = await env.router("groq", locked=False).complete(env.db, MSG, None)
    assert res.provider_name == "gemini" and res.switched


async def test_locked_provider_may_still_rotate_between_its_own_keys(env):
    env.add("groq", "Groq A", 0, Scripted(ProviderQuotaError("quota exceeded")))
    env.add("groq", "Groq B", 1, Scripted(ok("from B")))
    env.add("gemini", "Gemini", 2, Scripted(ok("gemini")))
    res = await env.router("groq", locked=True).complete(env.db, MSG, None)
    assert res.account_label == "Groq B"


async def test_locked_with_no_key_for_that_provider_fails_fast_without_calling_others(env):
    gemini = Scripted(ok("gemini"))
    env.add("gemini", "Gemini", 0, gemini)
    with pytest.raises(AllProvidersExhausted) as e:
        await env.router("groq", locked=True).complete(env.db, MSG, None)
    assert "no usable API key" in str(e.value) and e.value.not_usable
    assert gemini.calls == []


async def test_locked_wait_can_be_cancelled(env):
    env.add("groq", "Groq", 0, Scripted(ProviderQuotaError("quota exceeded", retry_after=3600)))
    state = {"calls": 0}

    def cancel():                       # cancel once the router has started waiting
        state["calls"] += 1
        return state["calls"] > 6

    with pytest.raises(AllProvidersExhausted):
        await asyncio.wait_for(env.router("groq", locked=True, cancel=cancel).complete(env.db, MSG, None), timeout=5)


async def test_lock_can_be_switched_on_a_live_router(env):
    env.add("groq", "Groq", 0, Scripted(ProviderRateLimitError("429", retry_after=0.05), ok("groq")))
    env.add("gemini", "Gemini", 1, Scripted(ok("gemini")))
    r = env.router("groq", locked=False)
    r.lock_provider = True              # what the agent loop does every step from the session's toggle
    res = await r.complete(env.db, MSG, None)
    assert res.provider_name == "groq"


def test_format_duration():
    assert format_duration(45) == "45s"
    assert format_duration(750) == "12m 30s"
    assert format_duration(7500) == "2h 5m"
    assert format_duration(-3) == "0s"

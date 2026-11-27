"""
Provider/key routing with correct hand-off.

One call = `ProviderRouter.complete(...)`. It decides *which API key to use*, and when a key fails
it moves to the next one:

  order     : current key -> other keys of the same provider -> keys of other providers
              (each group in the user's queue priority order)
  transient : (5xx / overloaded / network) retried on the same key with short back-off, then the key
              is parked for a few seconds and the next key is used
  too large : the request itself exceeds the key's per-request token limit (HTTP 413 "Request too large", e.g. Groq's
              8000 tokens/min free tier). Not a quota problem: the limit is learned from the error, the context is
              shrunk to fit and the SAME key is retried; the key is never parked for this
  quota     : key is parked until its reset time (parsed from the error, else a long default) and the
              next key is used immediately
  rate limit: same, with a short default cooldown
  auth      : key is disabled and the next key is used
  all gone  : if every key is only briefly rate-limited we wait for the first reset (cancel-aware);
              otherwise AllProvidersExhausted explains exactly what happened to each key

The router never hands one provider's model name to another provider.
"""
from __future__ import annotations

import asyncio
import logging

import httpx
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Dict, List, Optional

from sqlalchemy.orm import Session as DBSession

from backend.database.models import ProviderAccount
from backend.context.manager import ContextManager
from backend.providers.base import ChatMessage, ProviderResponse, ToolDefinition
from backend.providers.errors import ErrorInfo, classify_error
from backend.providers.fallback_queue import fallback_queue_manager
from backend.providers.interface import BaseProvider
from backend.providers.registry import DEFAULT_PRIORITY, provider_registry

logger = logging.getLogger(__name__)


def format_duration(seconds: float) -> str:
    s = int(seconds)
    if s < 60:
        return f"{s}s"
    m = s // 60
    s_rem = s % 60
    if m < 60:
        return f"{m}m {s_rem}s" if s_rem else f"{m}m"
    h = m // 60
    m_rem = m % 60
    return f"{h}h {m_rem}m" if m_rem else f"{h}h"

TOO_LARGE_SAFETY = (0.85, 0.6)       # how much of the learned per-request limit to use on each shrink-and-retry
TRANSIENT_RETRY_DELAYS = (1.0, 3.0)   # seconds between retries on the same key
TRANSIENT_PARK_SECONDS = 30           # a key that stays unreachable is skipped for this long
MAX_WAIT_SECONDS = 90                 # longest we will sit and wait for a key to come back
MAX_WAIT_CYCLES = 3

Emit = Callable[[str, Dict[str, Any]], Awaitable[None]]


async def _sleep(seconds: float) -> None:  # module-level so tests can patch it
    await asyncio.sleep(seconds)


class AllProvidersExhausted(RuntimeError):
    def __init__(self, message: str, errors: List[str], retry_in_seconds: Optional[float] = None, not_usable: bool = False):
        super().__init__(message)
        self.errors = errors
        self.retry_in_seconds = retry_in_seconds
        self.not_usable = not_usable


@dataclass
class RouteResult:
    response: ProviderResponse
    provider: BaseProvider
    provider_name: str
    model: Optional[str]
    account_id: Optional[str]
    account_label: Optional[str]
    switched: bool = False
    from_label: Optional[str] = None
    switch_reason: Optional[str] = None


class ProviderRouter:
    def __init__(
        self,
        session_id: str,
        provider_name: str,
        model: Optional[str],
        emit: Emit,
        should_cancel: Callable[[], bool] = lambda: False,
        handoff_hook: Optional[Callable[[List[ChatMessage], Optional[str], str, Optional[str]], List[ChatMessage]]] = None,
    ):
        # handoff_hook(messages, from_label, to_label, reason) -> messages for the *taking-over* key.
        # Lets the caller tell the new model "you are continuing someone else's task" in its very first call.
        self._handoff_hook = handoff_hook
        self.session_id = session_id
        self.provider_name = provider_name
        self.model = model
        self.account_id: Optional[str] = None
        self.account_label: Optional[str] = None
        self._emit = emit
        self._should_cancel = should_cancel
        self._last_failure: Optional[str] = None
        self._failed_label: Optional[str] = None
        # Optional async callable({"kind": "text"|"tool", ...}) awaited while a reply is generated (live edits in the chat).
        # Only providers that really stream (supports_live_stream) use it; the others deliver the whole reply at once.
        self.on_delta: Optional[Callable[[Dict[str, Any]], Awaitable[None]]] = None

    # ------------------------------------------------------------------ helpers
    async def _progress(self, phase: str, text: str) -> None:
        await self._emit("progress", {"phase": phase, "text": text})

    async def _wait(self, seconds: float) -> None:
        remaining = seconds
        while remaining > 0 and not self._should_cancel():
            step = min(1.0, remaining)
            await _sleep(step)
            remaining -= step

    def _order(self, accounts: List[ProviderAccount]) -> List[ProviderAccount]:
        def rank(a: ProviderAccount) -> int:
            if self.account_id and a.id == self.account_id:
                return 0
            if a.provider_name == self.provider_name:
                return 1
            return 2
        return sorted(accounts, key=rank)  # sorted() is stable: queue priority order kept inside a rank

    def _stream_kwargs(self, provider: BaseProvider) -> Dict[str, Any]:
        if self.on_delta is not None and getattr(provider, "supports_live_stream", False):
            return {"on_delta": self.on_delta}
        return {}

    @staticmethod
    def _label(acc: ProviderAccount) -> str:
        return acc.label or acc.provider_name

    # ------------------------------------------------------------------ main entry
    async def complete(self, db: DBSession, messages: List[ChatMessage], tools: Optional[List[ToolDefinition]]) -> RouteResult:
        if self.provider_name == "mock":
            return await self._complete_mock(messages, tools)
        if not fallback_queue_manager.has_enabled_accounts(db):
            return await self._complete_legacy(db, messages, tools)

        errors: List[str] = []
        for cycle in range(MAX_WAIT_CYCLES + 1):
            queue = self._order(fallback_queue_manager.get_active_queue(db))
            if queue:
                result = await self._try_queue(db, queue, messages, tools, errors)
                if result:
                    return result
                if self._should_cancel():
                    break
                queue = fallback_queue_manager.get_active_queue(db)
                if queue:
                    break  # keys remain but each failed without being parked (e.g. bad request): waiting won't help

            wait = fallback_queue_manager.seconds_until_next_available(db)
            if wait is not None and wait <= MAX_WAIT_SECONDS and cycle < MAX_WAIT_CYCLES and not self._should_cancel():
                secs = int(wait) + 1
                await self._progress("waiting", f"All API keys are rate-limited — retrying in {secs}s...")
                await self._wait(wait + 1)
                continue
            break

        wait = fallback_queue_manager.seconds_until_next_available(db)
        hint = f" The soonest key becomes available in about {int(wait // 60)} min." if wait and wait > MAX_WAIT_SECONDS else ""
        too_large_only = bool(errors) and all("[too_large]" in e for e in errors)
        head = (
            "The request is larger than any available key allows per request, even after shortening the context."
            if too_large_only else "All available API keys failed or are out of quota."
        )
        raise AllProvidersExhausted(
            head + hint + " " + " | ".join(errors),
            errors,
            retry_in_seconds=wait,
        )

    # ------------------------------------------------------------------ queue path
    async def _try_queue(self, db, queue, messages, tools, errors: List[str]) -> Optional[RouteResult]:
        for idx, acc in enumerate(queue):
            remaining = queue[idx + 1:]
            label = self._label(acc)
            try:
                provider = fallback_queue_manager.create_provider_instance(acc)
            except Exception as exc:  # unsupported provider type: permanent
                errors.append(f"{label}: {exc}")
                fallback_queue_manager.mark_error(db, acc.id, str(exc))
                continue

            model = acc.default_model or (self.model if acc.provider_name == self.provider_name else None)
            call_messages = messages
            if self._handoff_hook and self._last_failure:
                try:
                    call_messages = self._handoff_hook(messages, self._failed_label, label, self._last_failure)
                except Exception:
                    logger.exception("handoff hook failed; continuing without a handoff note")
            base_messages = call_messages

            # A limit learned earlier (this run or a previous one) is applied up front, so the call does not fail again
            known_limit = fallback_queue_manager.get_request_limit(acc.id, model)
            if known_limit:
                call_messages = ContextManager.fit_to_limit(base_messages, tools, known_limit)

            info: Optional[ErrorInfo] = None
            transient_tries = 0
            too_large_tries = 0
            used_delay: Optional[float] = None
            while True:
                try:
                    used_delay = await fallback_queue_manager.enforce_delay(db, acc.id)
                    response = await provider.chat_complete(messages=call_messages, tools=tools, model=model, **self._stream_kwargs(provider))
                except Exception as exc:
                    info = classify_error(exc)
                    if info.kind == "too_large" and too_large_tries < len(TOO_LARGE_SAFETY) and not self._should_cancel():
                        sent = ContextManager.estimate_request_tokens(call_messages, tools)
                        limit = info.limit_tokens or max(1500, sent // 2)   # no number in the error: try half the size
                        fallback_queue_manager.set_request_limit(acc.id, model, limit)
                        safety = TOO_LARGE_SAFETY[too_large_tries]
                        too_large_tries += 1
                        smaller = ContextManager.fit_to_limit(base_messages, tools, limit, safety=safety)
                        if ContextManager.estimate_request_tokens(smaller, tools) < sent:   # only retry if it really got smaller
                            await self._progress("thinking", f"{label}: request is over its {limit}-token limit — shortening context and retrying...")
                            call_messages = smaller
                            continue
                    # A call that already waited out a long timeout is retried only once (not several minutes of silence)
                    max_retries = 1 if isinstance(exc, (httpx.TimeoutException, TimeoutError)) else len(TRANSIENT_RETRY_DELAYS)
                    if info.kind == "transient" and transient_tries < max_retries and not self._should_cancel():
                        await self._progress("thinking", f"{label} is unavailable — retrying...")
                        await self._wait(TRANSIENT_RETRY_DELAYS[transient_tries])
                        transient_tries += 1
                        continue
                    break
                else:
                    try:
                        # this delay did not trigger a limit: it feeds the learned median (and maybe a lower probe)
                        fallback_queue_manager.record_call_success(db, acc.id, used_delay)
                    except Exception:
                        logger.exception("could not record pacing for %s", acc.id)
                    return await self._on_success(db, acc, provider, response, model)

            assert info is not None
            errors.append(f"{label} ({acc.provider_name}) [{info.kind}]: {info.reason}")
            self._last_failure = f"{label}: {info.kind.replace('_', ' ')}"
            self._failed_label = label
            await self._handle_failure(db, acc, label, info, remaining)
            if self._should_cancel():
                return None
        return None

    async def _handle_failure(self, db, acc: ProviderAccount, label: str, info: ErrorInfo, remaining) -> None:
        nxt = remaining[0] if remaining else None
        nxt_label = self._label(nxt) if nxt else None
        if info.kind in ("quota", "rate_limit"):
            reset_at = datetime.now(timezone.utc) + timedelta(seconds=info.cooldown_seconds())
            fallback_queue_manager.mark_rate_limited(db, acc.id, info.reason, reset_at, kind=info.kind)
            await self._emit("account_rate_limited", {
                "account_id": acc.id, "label": label, "kind": info.kind,
                "reset_at": reset_at.isoformat(), "reason": info.reason,
            })
            what = "Quota reached" if info.kind == "quota" else "Rate limit hit"
            await self._progress("switching", f"{what} on {label} — " + (f"switching to {nxt_label}..." if nxt_label else "no other key available..."))
        elif info.kind == "auth":
            fallback_queue_manager.mark_error(db, acc.id, info.reason)
            await self._emit("account_error", {"account_id": acc.id, "label": label, "reason": info.reason})
            await self._progress("switching", f"{label} rejected its API key — " + (f"switching to {nxt_label}..." if nxt_label else "no other key available..."))
        elif info.kind == "transient":
            reset_at = datetime.now(timezone.utc) + timedelta(seconds=TRANSIENT_PARK_SECONDS)
            fallback_queue_manager.mark_rate_limited(db, acc.id, f"Temporarily unavailable: {info.reason}", reset_at, kind="transient")
            await self._progress("switching", f"{label} is unreachable — " + (f"switching to {nxt_label}..." if nxt_label else "no other key available..."))
        elif info.kind == "too_large":  # not the key's fault and not a quota: do not park it
            lim = f" (limit {info.limit_tokens} tokens per request)" if info.limit_tokens else ""
            await self._progress("switching", f"Request too large for {label}{lim} even after shortening — " + (f"trying {nxt_label}..." if nxt_label else "no other key available..."))
        else:  # model / context / other: do not penalise the key
            await self._progress("switching", f"{label} failed ({info.kind}) — " + (f"trying {nxt_label}..." if nxt_label else "no other key available..."))

    async def _on_success(self, db, acc: ProviderAccount, provider: BaseProvider, response: ProviderResponse, model: Optional[str]) -> RouteResult:
        for tc in response.tool_calls:
            tc.origin_provider = acc.provider_name
        try:
            fallback_queue_manager.record_rate_limits(db, acc.id, response.rate_limits, acc.provider_name)
        except Exception:
            logger.exception("could not store rate-limit snapshot for %s", acc.id)
        # Any success that follows a failure is a handoff, even on the very first call of a run
        changed = bool(self._last_failure) or (self.account_id is not None and acc.id != self.account_id) \
            or acc.provider_name != self.provider_name
        from_label = self.account_label or self._failed_label
        result = RouteResult(
            response=response, provider=provider, provider_name=acc.provider_name, model=model,
            account_id=acc.id, account_label=self._label(acc),
            switched=changed, from_label=from_label, switch_reason=self._last_failure,
        )
        if changed:
            await self._emit("provider_switched", {
                "from": self.provider_name, "to": acc.provider_name,
                "from_label": from_label, "to_label": self._label(acc),
                "account_label": self._label(acc),
                "account_id": acc.id,
                "reason": self._last_failure or "Previous key unavailable",
            })
        self.provider_name, self.account_id, self.account_label = acc.provider_name, acc.id, self._label(acc)
        self.model = model
        self._last_failure = None
        self._failed_label = None
        return result

    # ------------------------------------------------------------------ mock / legacy
    async def _complete_mock(self, messages, tools) -> RouteResult:
        provider = provider_registry.get_provider("mock")
        response = await provider.chat_complete(messages=messages, tools=tools, model=self.model)
        for tc in response.tool_calls:
            tc.origin_provider = "mock"
        return RouteResult(response=response, provider=provider, provider_name="mock", model=self.model,
                           account_id=None, account_label="mock")

    async def _complete_legacy(self, db, messages, tools) -> RouteResult:
        """No accounts configured: fall back to the static provider chain (local servers etc.)."""
        chain = [self.provider_name] + [p for p in DEFAULT_PRIORITY if p not in (self.provider_name, "mock")]
        errors: List[str] = []
        for p_name in chain:
            primary = p_name == self.provider_name
            try:
                provider = provider_registry.get_provider(p_name, db=db)
                response = await provider.chat_complete(messages=messages, tools=tools, model=self.model if primary else None,
                                                        **self._stream_kwargs(provider))
            except (PermissionError, ValueError) as cfg_err:
                errors.append(f"{p_name}: {cfg_err}")
                if primary:
                    raise AllProvidersExhausted(f"Provider '{p_name}' is not usable: {cfg_err}", errors, not_usable=True)
                continue
            except Exception as exc:
                errors.append(f"{p_name}: {exc}")
                continue
            for tc in response.tool_calls:
                tc.origin_provider = p_name
            if not primary:
                await self._emit("provider_switched", {"from": self.provider_name, "to": p_name, "reason": "Recoverable error fallback"})
            switched = not primary
            self.provider_name = p_name
            self.model = self.model if primary else None
            return RouteResult(response=response, provider=provider, provider_name=p_name, model=self.model,
                               account_id=None, account_label=p_name, switched=switched)
        raise AllProvidersExhausted("All available providers failed: " + " | ".join(errors), errors)

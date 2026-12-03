import asyncio
from datetime import datetime, timezone
import re
from typing import List, Dict, Any, Optional
from sqlalchemy.orm import Session
from backend.database.models import ProviderAccount
from backend.security.manager import security_manager
from backend.providers.interface import BaseProvider
from backend.providers.mock_provider import MockProvider
from backend.providers.openai_provider import OpenAICompatibleProvider
from backend.providers.ollama_provider import OllamaProvider, is_ollama_endpoint
from backend.providers.anthropic_provider import AnthropicProvider
from backend.providers.base import ChatMessage
from backend.providers.gemini_provider import (
    GeminiProvider,
    GeminiModelNotFoundError,
    INVALID_GEMINI_MODELS,
    DEFAULT_GEMINI_MODEL,
)
from backend.providers.gemini_models import discover_text_models, order_candidates
from backend.providers import groq_models
from backend.providers.errors import classify_error
from backend.providers.rate_pacer import (
    DEFAULT_DELAY, MAX_DELAY, PacerState, record_rate_limit, record_success,
)

VERIFY_PROMPT = "what is 2+2"
VERIFY_TIMEOUT_SECONDS = 25  # per model attempt
VERIFY_MAX_ATTEMPTS = 5      # models tried per verification
_ANSWER_RE = re.compile(r"\b4\b|\bfour\b", re.IGNORECASE)


def answer_confirms_connection(text: str) -> bool:
    """True if the model's reply to 'what is 2+2' contains '4' or 'four'."""
    return bool(text and _ANSWER_RE.search(text))


def get_utc_now():
    return datetime.now(timezone.utc)

class FallbackQueueManager:
    # Per-request token limits learned from "Request too large" errors, keyed by "<account id>:<model>".
    # In memory on purpose: plans change (free -> paid), so a restart simply re-learns the limit with one cheap call.
    request_token_limits: Dict[str, int] = {}

    @staticmethod
    def limit_key(account_id: str, model: Optional[str]) -> str:
        return f"{account_id}:{model or ''}"

    def get_request_limit(self, account_id: str, model: Optional[str]) -> Optional[int]:
        return self.request_token_limits.get(self.limit_key(account_id, model))

    def set_request_limit(self, account_id: str, model: Optional[str], limit: int) -> None:
        key = self.limit_key(account_id, model)
        old = self.request_token_limits.get(key)
        self.request_token_limits[key] = min(limit, old) if old else limit

    def record_rate_limits(self, db: Session, account_id: str, rate_limits: Optional[Dict[str, Any]], provider_name: str = "") -> None:
        """Remember the x-ratelimit-* numbers of the latest response so the UI can show real per-key usage."""
        if not rate_limits:
            return
        acc = db.query(ProviderAccount).filter(ProviderAccount.id == account_id).first()
        if not acc:
            return
        snapshot = dict(rate_limits)
        snapshot["captured_at"] = get_utc_now().isoformat()
        if provider_name == "groq":   # Groq: request limit is per day, token limit per minute
            snapshot["windows"] = {"requests": "day", "tokens": "minute"}
        acc.limits_info = snapshot
        db.commit()

    """
    Centralized Global Fallback Queue Manager.
    Coordinates available provider accounts across all sessions and projects,
    tracks quota exhaustion / 429 rate limits, extracts quota reset times,
    and automatically re-enables accounts when their quota reset time expires.
    """
    def get_accounts(self, db: Session, refresh_availability: bool = True) -> List[ProviderAccount]:
        if refresh_availability:
            self.refresh_availabilities(db)
        return db.query(ProviderAccount).order_by(ProviderAccount.priority_order.asc(), ProviderAccount.created_at.asc()).all()

    def refresh_availabilities(self, db: Session):
        """
        Re-enables accounts whose reset_at timestamp has passed.
        """
        now = get_utc_now()
        rate_limited = db.query(ProviderAccount).filter(
            ProviderAccount.status == "rate_limited",
            ProviderAccount.reset_at != None
        ).all()
        changed = False
        for acc in rate_limited:
            if acc.reset_at:
                # ensure timezone aware comparison
                reset_time = acc.reset_at
                if reset_time.tzinfo is None:
                    reset_time = reset_time.replace(tzinfo=timezone.utc)
                if reset_time <= now:
                    acc.status = "available"
                    acc.rate_limit_reason = None
                    acc.reset_at = None
                    changed = True
        if changed:
            db.commit()

    def has_enabled_accounts(self, db: Session) -> bool:
        return db.query(ProviderAccount).filter(ProviderAccount.enabled == True).count() > 0

    def seconds_until_next_available(self, db: Session) -> Optional[float]:
        """Seconds until the soonest rate-limited (enabled) account comes back, or None if none will."""
        self.refresh_availabilities(db)
        now = get_utc_now()
        waits = []
        for acc in db.query(ProviderAccount).filter(
            ProviderAccount.enabled == True,
            ProviderAccount.status == "rate_limited",
            ProviderAccount.reset_at != None,
        ).all():
            t = acc.reset_at if acc.reset_at.tzinfo else acc.reset_at.replace(tzinfo=timezone.utc)
            waits.append(max(0.0, (t - now).total_seconds()))
        return min(waits) if waits else None

    @staticmethod
    def _pacer_state(acc: ProviderAccount) -> PacerState:
        return PacerState.from_columns(
            acc.rate_limit_samples, acc.rate_limit_probe_seconds, acc.rate_limit_ok_streak,
            acc.rate_limit_delay_seconds if acc.rate_limit_samples else None,
        )

    @staticmethod
    def _store_pacer_state(acc: ProviderAccount, state: PacerState) -> None:
        acc.rate_limit_samples = list(state.samples)
        acc.rate_limit_probe_seconds = state.probe
        acc.rate_limit_ok_streak = state.streak
        # The key's limit is the median of the last 200 delays that did not trigger a rate limit.
        # Until there is a sample, the limit shown is simply the delay in use.
        acc.rate_limit_delay_seconds = state.limit if state.limit is not None else state.delay
        acc.rate_limit_delay_updated_at = get_utc_now()

    def current_delay(self, acc: ProviderAccount) -> float:
        """Seconds to wait between two calls on this key: the manual value, or the learned probe."""
        if acc.rate_limit_delay_manual:
            return max(0.0, float(acc.rate_limit_delay_seconds or 0.0))
        state = self._pacer_state(acc)
        if state.probe is None and not state.samples:
            # nothing learned yet: use whatever the column holds (2.0 for a new key)
            return max(0.0, float(acc.rate_limit_delay_seconds if acc.rate_limit_delay_seconds is not None else DEFAULT_DELAY))
        return state.delay

    def mark_rate_limited(self, db: Session, account_id: str, reason: str, reset_at: Optional[datetime] = None,
                          kind: str = "rate_limit"):
        """Park the key until `reset_at`. A genuine rate limit (kind="rate_limit") also teaches the pacer: +0.2 s.
        Quota exhaustion and outages say nothing about call spacing, so they leave the learned delay alone."""
        acc = db.query(ProviderAccount).filter(ProviderAccount.id == account_id).first()
        if acc:
            acc.status = "rate_limited"
            acc.rate_limit_reason = reason[:1000]
            acc.reset_at = reset_at
            if kind == "rate_limit" and not acc.rate_limit_delay_manual:
                state = self._pacer_state(acc)
                if state.probe is None and not state.samples and acc.rate_limit_delay_seconds:
                    state.probe = float(acc.rate_limit_delay_seconds)
                self._store_pacer_state(acc, record_rate_limit(state))
            db.commit()

    def record_call_success(self, db: Session, account_id: str, delay_used: Optional[float] = None):
        """A call went through without a rate limit: remember the delay it used (median window) and maybe probe lower."""
        acc = db.query(ProviderAccount).filter(ProviderAccount.id == account_id).first()
        if not acc or acc.rate_limit_delay_manual:
            return
        state = self._pacer_state(acc)
        if state.probe is None and not state.samples and acc.rate_limit_delay_seconds is not None:
            state.probe = float(acc.rate_limit_delay_seconds)
        self._store_pacer_state(acc, record_success(state, delay_used))
        db.commit()

    def apply_delay_setting(self, db: Session, account_id: str, seconds: Optional[float] = None,
                            manual: Optional[bool] = None) -> None:
        """
        THE one pacing setting of a key: a delay in seconds plus a switch (learn it automatically / keep it fixed).

        * a value in AUTOMATIC mode overrides what is in use right now and drops every learned sample, so the learning
          restarts from exactly that value;
        * a value in MANUAL mode is simply the fixed delay;
        * switching to AUTOMATIC starts learning from the value that is currently saved (or the value sent along);
        * switching to MANUAL freezes the delay that is in use right now (or the value sent along).
        The mode only changes when `manual` is given; a bare value keeps the current mode.
        """
        acc = db.query(ProviderAccount).filter(ProviderAccount.id == account_id).first()
        if not acc:
            return
        was_manual = bool(acc.rate_limit_delay_manual)
        target_manual = was_manual if manual is None else bool(manual)
        if seconds is not None:
            value = max(0.0, min(MAX_DELAY, float(seconds)))
        elif target_manual and not was_manual:
            value = max(0.0, min(MAX_DELAY, self.current_delay(acc)))      # freeze what is being used now
        else:
            value = max(0.0, min(MAX_DELAY, float(acc.rate_limit_delay_seconds if acc.rate_limit_delay_seconds is not None else DEFAULT_DELAY)))
        acc.rate_limit_delay_manual = target_manual
        acc.rate_limit_delay_seconds = value
        if target_manual:
            acc.rate_limit_samples = []
            acc.rate_limit_probe_seconds = None
            acc.rate_limit_ok_streak = 0
        elif seconds is not None or was_manual:
            # automatic: (re)start learning from the saved value; old samples would pull the median away from it
            acc.rate_limit_samples = []
            acc.rate_limit_probe_seconds = value
            acc.rate_limit_ok_streak = 0
        elif acc.rate_limit_probe_seconds is None:
            acc.rate_limit_probe_seconds = value
        acc.rate_limit_delay_updated_at = get_utc_now()
        db.commit()

    # kept as thin wrappers so older callers keep working
    def set_manual_delay(self, db: Session, account_id: str, seconds: float):
        self.apply_delay_setting(db, account_id, seconds, True)

    def set_auto_delay(self, db: Session, account_id: str, start_seconds: Optional[float] = None):
        self.apply_delay_setting(db, account_id, start_seconds, False)

    async def enforce_delay(self, db: Session, account_id: str) -> float:
        """Wait until the key's delay since its previous call has passed. Returns the delay that was applied
        (so the caller can report it back with `record_call_success`)."""
        acc = db.query(ProviderAccount).filter(ProviderAccount.id == account_id).first()
        if not acc:
            return 0.0
        delay = self.current_delay(acc)
        if acc.last_call_at:
            last_call = acc.last_call_at
            if last_call.tzinfo is None:
                last_call = last_call.replace(tzinfo=timezone.utc)
            elapsed = (get_utc_now() - last_call).total_seconds()
            if elapsed < delay:
                await asyncio.sleep(delay - elapsed)
        acc.last_call_at = get_utc_now()
        db.commit()
        return delay

    def get_active_queue(self, db: Session) -> List[ProviderAccount]:
        self.refresh_availabilities(db)
        accounts = db.query(ProviderAccount).filter(
            ProviderAccount.enabled == True,
            ProviderAccount.status == "available"
        ).order_by(ProviderAccount.priority_order.asc(), ProviderAccount.created_at.asc()).all()
        return accounts

    def create_provider_instance(self, acc: ProviderAccount) -> BaseProvider:
        key = None
        if acc.encrypted_api_key:
            try:
                key = security_manager.decrypt_secret(acc.encrypted_api_key)
            except Exception:
                pass

        p_name = acc.provider_name.lower()
        if p_name == "mock":
            return MockProvider()
        elif p_name == "anthropic":
            return AnthropicProvider(
                api_key=key,
                base_url=acc.base_url or "https://api.anthropic.com/v1",
                default_model=acc.default_model or "claude-3-5-sonnet-20241022"
            )
        elif p_name == "gemini":
            return GeminiProvider(
                api_key=key,
                base_url=acc.base_url or "https://generativelanguage.googleapis.com/v1beta",
                default_model=acc.default_model or DEFAULT_GEMINI_MODEL,
            )
        elif p_name in ("ollama", "local_qwen") and (p_name == "ollama" or is_ollama_endpoint(acc.base_url)):
            return OllamaProvider(
                provider_name=p_name,
                base_url=acc.base_url or "http://localhost:11434",
                default_model=acc.default_model or "qwen2.5-coder:latest",
            )
        elif p_name in ("openai", "groq", "ollama", "vllm", "lmstudio", "local_qwen"):
            base_url = acc.base_url
            if not base_url:
                if p_name == "openai":
                    base_url = "https://api.openai.com/v1"
                elif p_name == "groq":
                    base_url = groq_models.DEFAULT_BASE_URL
                elif p_name in ("ollama", "local_qwen"):
                    base_url = "http://localhost:11434/v1"
                elif p_name == "vllm":
                    base_url = "http://localhost:8000/v1"
                elif p_name == "lmstudio":
                    base_url = "http://localhost:1234/v1"
            return OpenAICompatibleProvider(
                provider_name=p_name,
                api_key=(key or "") if p_name == "groq"  # hosted: a missing key must fail loudly, not send a placeholder
                else key or ("ollama" if p_name == "ollama" else "lmstudio" if p_name == "lmstudio" else "vllm" if p_name == "vllm" else "local"),
                base_url=base_url or "https://api.openai.com/v1",
                default_model=acc.default_model or (
                    "gpt-4o" if p_name == "openai"
                    else groq_models.DEFAULT_GROQ_MODEL if p_name == "groq"
                    else "qwen2.5-coder:latest"
                ),
            )
        else:
            raise ValueError(f"Unsupported provider: {acc.provider_name}")

    def mark_error(self, db: Session, account_id: str, reason: str):
        """Disable an account whose credentials/connection are broken until it is edited or re-tested."""
        acc = db.query(ProviderAccount).filter(ProviderAccount.id == account_id).first()
        if acc:
            acc.status = "error"
            acc.enabled = False
            acc.rate_limit_reason = reason[:1000]
            acc.reset_at = None
            db.commit()

    async def _try_models(self, provider: BaseProvider, models: List[Optional[str]], keep_going: bool) -> Dict[str, Any]:
        """Ask 'what is 2+2' with each model in turn until one answers correctly."""
        errors: List[str] = []
        model_problem = False
        for model in models:
            try:
                resp = await asyncio.wait_for(
                    provider.chat_complete(
                        messages=[ChatMessage(role="user", content=VERIFY_PROMPT)],
                        tools=None,
                        model=model,
                    ),
                    timeout=VERIFY_TIMEOUT_SECONDS,
                )
            except asyncio.TimeoutError:
                errors.append(f"{model or 'default'}: no response within {VERIFY_TIMEOUT_SECONDS}s")
                model_problem = True
                if keep_going:
                    continue
                break
            except PermissionError as exc:
                # Bad key: no other model will work either
                return {"ok": False, "model": model, "reply": None, "error": str(exc), "model_problem": False}
            except Exception as exc:
                msg = str(exc) or type(exc).__name__
                errors.append(f"{model or 'default'}: {msg}")
                model_problem = (
                    isinstance(exc, GeminiModelNotFoundError)
                    or "429" in msg
                    or "quota" in msg.lower()
                    or classify_error(exc).kind == "model"  # e.g. Groq "requires terms acceptance"
                )
                if keep_going and model_problem:
                    continue
                break

            reply = (resp.content or "").strip()
            if answer_confirms_connection(reply):
                return {"ok": True, "model": model, "reply": reply[:200], "error": None, "model_problem": False}
            return {
                "ok": False,
                "model": model,
                "reply": reply[:200],
                "error": f"Model replied but the answer to '{VERIFY_PROMPT}' did not contain '4' or 'four': {reply[:200]!r}",
                "model_problem": False,
            }
        return {
            "ok": False, "model": None, "reply": None,
            "error": " | ".join(errors)[:1000] or "Unknown error",
            "model_problem": model_problem,
        }

    async def verify_account(self, acc: ProviderAccount) -> Dict[str, Any]:
        """
        Sends 'what is 2+2' through the account's provider and checks that the reply
        contains '4' or 'four'. Returns {"ok", "model", "reply", "error", "note"}.

        Gemini / Groq: model names, quotas and (for Groq) non-chat models rotate per key, so the
        key is asked which models it can see (ListModels / GET /models). With no model configured, the best candidates are tried in
        order. If the configured model is dead for this key (404 / no quota / timeout), the
        next best working model is used instead and saved, with a note saying so.
        """
        p_name = acc.provider_name.lower()
        if p_name == "mock":
            return {"ok": True, "model": acc.default_model, "reply": "4", "error": None, "note": None}

        try:
            provider = self.create_provider_instance(acc)
        except Exception as exc:
            return {"ok": False, "model": None, "reply": None, "error": f"Could not create provider: {exc}", "note": None}

        explicit_model = (acc.default_model or "").strip()

        if p_name not in ("gemini", "groq"):
            result = await self._try_models(provider, [explicit_model or None], keep_going=False)
            result["note"] = None
            return result

        # Providers whose model lists rotate or mix in non-chat models: ask the key what it can see.
        if p_name == "groq":
            discover, order, invalid = groq_models.discover_text_models, groq_models.order_candidates, groq_models.INVALID_GROQ_MODELS
        else:
            discover, order, invalid = discover_text_models, order_candidates, INVALID_GEMINI_MODELS

        visible: Optional[List[str]] = None
        try:
            visible = await discover(provider.api_key, provider.base_url)
        except PermissionError as exc:
            return {"ok": False, "model": None, "reply": None, "error": str(exc), "note": None}
        except Exception:
            visible = None  # ListModels failed (network?); fall back to the static candidate list

        candidates = order(visible)
        auto_select = not explicit_model or explicit_model in invalid
        if auto_select:
            result = await self._try_models(provider, candidates[:VERIFY_MAX_ATTEMPTS], keep_going=True)
            result["note"] = None
            return result

        result = await self._try_models(provider, [explicit_model], keep_going=False)
        result["note"] = None
        if not result["ok"] and result.get("model_problem"):
            others = [m for m in candidates if m != explicit_model][:VERIFY_MAX_ATTEMPTS]
            alt = await self._try_models(provider, others, keep_going=True)
            if alt["ok"]:
                alt["note"] = (
                    f"Model '{explicit_model}' is not usable on this key ({(result['error'] or '')[:160]}). "
                    f"Switched to '{alt['model']}'."
                )
                return alt
        return result

    async def verify_and_apply(self, db: Session, acc: ProviderAccount) -> Dict[str, Any]:
        """Verify the account and persist the outcome: success enables it, failure disables it."""
        result = await self.verify_account(acc)
        if result["ok"]:
            acc.status = "available"
            acc.enabled = True
            acc.rate_limit_reason = None
            acc.reset_at = None
            current_model = (acc.default_model or "").strip()
            model_unset = not current_model or (
                acc.provider_name.lower() == "gemini" and current_model in INVALID_GEMINI_MODELS
            )
            if result.get("model") and (model_unset or result.get("note")):
                acc.default_model = result["model"]  # remember the model that actually worked
        else:
            acc.status = "error"
            acc.enabled = False
            acc.rate_limit_reason = ("Verification failed: " + (result.get("error") or "unknown error"))[:1000]
            acc.reset_at = None
        db.commit()
        return result

    @staticmethod
    def parse_quota_reset_info(error_text: str, headers: Optional[Dict[str, str]] = None) -> Optional[datetime]:
        """
        Examines error message and HTTP headers (Retry-After, x-ratelimit-reset-requests, etc.)
        to parse when quota/rate limit will reset.
        """
        now = get_utc_now()

        # Check headers first
        if headers:
            # Case insensitive check
            lower_headers = {k.lower(): v for k, v in headers.items()}
            retry_after = lower_headers.get("retry-after")
            if retry_after:
                try:
                    secs = float(retry_after)
                    return datetime.fromtimestamp(now.timestamp() + secs, timezone.utc)
                except Exception:
                    pass

            reset_header = (
                lower_headers.get("x-ratelimit-reset-requests")
                or lower_headers.get("x-ratelimit-reset-tokens")
                or lower_headers.get("x-ratelimit-reset")
            )
            if reset_header:
                try:
                    # check if unix epoch timestamp or duration string (e.g. 6s, 1m)
                    if reset_header.replace(".", "", 1).isdigit():
                        val = float(reset_header)
                        if val > 1000000000: # epoch seconds
                            return datetime.fromtimestamp(val, timezone.utc)
                        else: # relative seconds
                            return datetime.fromtimestamp(now.timestamp() + val, timezone.utc)
                    elif reset_header.endswith("s"):
                        secs = float(reset_header[:-1])
                        return datetime.fromtimestamp(now.timestamp() + secs, timezone.utc)
                    elif reset_header.endswith("m"):
                        secs = float(reset_header[:-1]) * 60
                        return datetime.fromtimestamp(now.timestamp() + secs, timezone.utc)
                except Exception:
                    pass

        m_ra = re.search(r"retry-after:\s*(\d+(?:\.\d+)?)", error_text, re.IGNORECASE)
        if m_ra:
            return datetime.fromtimestamp(now.timestamp() + float(m_ra.group(1)), timezone.utc)

        # Text parsing for messages like "retry in 14h46m41s", "retryDelay": "53201s", or "try again in 30s"
        m_retry_delay = re.search(r'"retryDelay":\s*"(\d+)s"', error_text)
        if m_retry_delay:
            secs = float(m_retry_delay.group(1))
            return datetime.fromtimestamp(now.timestamp() + secs, timezone.utc)

        m_hms = re.search(r"(?:try again in|retry in|reset in)\s*(?:(\d+)h)?(?:(\d+)m)?(?:(\d+(?:\.\d+)?)s)?", error_text, re.IGNORECASE)
        if m_hms and (m_hms.group(1) or m_hms.group(2) or m_hms.group(3)):
            hours = float(m_hms.group(1) or 0)
            mins = float(m_hms.group(2) or 0)
            secs = float(m_hms.group(3) or 0)
            total_sec = hours * 3600 + mins * 60 + secs
            if total_sec > 0:
                return datetime.fromtimestamp(now.timestamp() + total_sec, timezone.utc)

        m_secs = re.search(r"(?:try again in|retry in|reset in)\s+(\d+(?:\.\d+)?)\s*(?:s|sec|seconds?)", error_text, re.IGNORECASE)
        if m_secs:
            secs = float(m_secs.group(1))
            return datetime.fromtimestamp(now.timestamp() + secs, timezone.utc)

        m_mins = re.search(r"(?:try again in|retry in|reset in)\s+(\d+(?:\.\d+)?)\s*(?:m|min|minutes?)", error_text, re.IGNORECASE)
        if m_mins:
            secs = float(m_mins.group(1)) * 60
            return datetime.fromtimestamp(now.timestamp() + secs, timezone.utc)

        # "reset at 2026-11-07 14:00:00" or similar
        m_iso = re.search(r"reset\s+at\s+([0-9]{4}-[0-9]{2}-[0-9]{2}[T\s][0-9]{2}:[0-9]{2}(?::[0-9]{2})?)", error_text, re.IGNORECASE)
        if m_iso:
            try:
                dt = datetime.fromisoformat(m_iso.group(1))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                return dt
            except Exception:
                pass

        # Default fallback: if 429/quota error without exact time, assume 60 seconds
        if any(term in error_text.lower() for term in ["quota", "rate limit", "429", "too many requests"]):
            return datetime.fromtimestamp(now.timestamp() + 60, timezone.utc)

        return None

fallback_queue_manager = FallbackQueueManager()

"""
Typed provider errors + classification.

The agent's handoff logic needs to know *why* a call failed:

  quota       key is out of quota / credits           -> park the key for a long time, use the next key
  rate_limit  too many requests right now             -> park the key briefly, use the next key
  transient   5xx / overloaded / network / timeout    -> retry the same key a couple of times, then next key
  auth        key rejected                            -> disable the key, use the next key
  model       model not found / not available for key -> try the next key
  too_large   one request exceeds the per-request token limit (HTTP 413, Groq/OpenAI "Request too large")
                                                      -> NOT a quota problem: shrink the request and retry, never park the key
  context     prompt too large for this model's context window -> cannot be fixed by switching keys
  other       anything else                           -> next key, but do not penalise this one
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Mapping, Optional

import httpx

# Cooldowns used when the provider does not tell us when the limit resets.
DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS = 60
DEFAULT_QUOTA_COOLDOWN_SECONDS = 3600
MAX_COOLDOWN_SECONDS = 7 * 24 * 3600


class ProviderError(RuntimeError):
    kind = "other"

    def __init__(self, message: str, retry_after: Optional[float] = None):
        super().__init__(message)
        self.retry_after = retry_after


class ProviderRateLimitError(ProviderError):
    kind = "rate_limit"


class ProviderQuotaError(ProviderError):
    kind = "quota"


class ProviderTransientError(ProviderError):
    kind = "transient"


class ProviderModelError(ProviderError):
    kind = "model"


class ProviderRequestTooLargeError(ProviderError):
    """A single request is bigger than the key/model allows per request (e.g. Groq free tier: 8000 tokens/min)."""
    kind = "too_large"

    def __init__(self, message: str, retry_after: Optional[float] = None,
                 limit_tokens: Optional[int] = None, requested_tokens: Optional[int] = None):
        super().__init__(message, retry_after=retry_after)
        self.limit_tokens = limit_tokens
        self.requested_tokens = requested_tokens


@dataclass
class ErrorInfo:
    kind: str
    reason: str
    retry_after_seconds: Optional[float] = None
    limit_tokens: Optional[int] = None       # per-request token limit reported by the provider (too_large only)
    requested_tokens: Optional[int] = None   # what we actually sent (too_large only)

    @property
    def switch_worthy(self) -> bool:
        """Should we try a different key/provider (rather than abort)?"""
        return self.kind != "context"

    def cooldown_seconds(self) -> float:
        if self.retry_after_seconds and self.retry_after_seconds > 0:
            return min(self.retry_after_seconds, MAX_COOLDOWN_SECONDS)
        if self.kind == "quota":
            return DEFAULT_QUOTA_COOLDOWN_SECONDS
        return DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS


_QUOTA_RE = re.compile(
    r"insufficient[_ ]quota|exceeded your current quota|quota (?:exceeded|exhausted|has been|limit)|"
    r"out of quota|no quota|credit balance is too low|insufficient (?:credits|funds|balance)|"
    r"billing (?:details|hard limit|not active)|payment required|\b402\b|per[ _-]?day|daily (?:limit|quota)|limit: 0\b|"
    r"resource[_ ]exhausted.*quota|free[_ ]tier",
    re.IGNORECASE | re.DOTALL,
)
_TOO_LARGE_RE = re.compile(
    r"request too large|reduce your message size|request entity too large|payload too large|\b413\b",
    re.IGNORECASE,
)
_LIMIT_REQUESTED_RE = re.compile(r"limit\s+(\d+)\D+?requested\s+(\d+)", re.IGNORECASE | re.DOTALL)
_RATE_RE = re.compile(r"\b429\b|rate[ _-]?limit|too many requests|requests per minute|tokens per minute", re.IGNORECASE)
_TRANSIENT_RE = re.compile(
    r"\b(?:500|502|503|504|529)\b|overloaded|service unavailable|temporarily unavailable|bad gateway|"
    r"gateway time-?out|timed? ?out|connection (?:reset|refused|error)|network error|internal server error",
    re.IGNORECASE,
)
_CONTEXT_RE = re.compile(r"context (?:window|length)|maximum context|too many tokens|prompt is too long|token limit", re.IGNORECASE)
_AUTH_RE = re.compile(r"\b401\b|invalid api key|unauthorized|api key (?:not valid|is not configured|rejected)", re.IGNORECASE)
_MODEL_RE = re.compile(
    r"model .*(?:not found|not available|does not exist|requires terms acceptance|does not support chat completions)|\b404\b",
    re.IGNORECASE,
)


def parse_retry_seconds(text: str) -> Optional[float]:
    """Pull a 'wait this long' hint out of an error message / body. Returns seconds or None."""
    if not text:
        return None
    m = re.search(r'"retryDelay"\s*:\s*"(\d+(?:\.\d+)?)s"', text)
    if m:
        return float(m.group(1))
    m = re.search(r"retry-after:\s*(\d+(?:\.\d+)?)", text, re.IGNORECASE)
    if m:
        return float(m.group(1))
    m = re.search(
        r"(?:try again in|retry in|reset(?:s)? in|retry after)\s*(?:(\d+)\s*h(?:ours?)?)?\s*(?:(\d+)\s*m(?!s)(?:in(?:ute)?s?)?)?\s*(?:(\d+(?:\.\d+)?)\s*s(?:ec(?:ond)?s?)?)?",
        text,
        re.IGNORECASE,
    )
    if m and (m.group(1) or m.group(2) or m.group(3)):
        total = float(m.group(1) or 0) * 3600 + float(m.group(2) or 0) * 60 + float(m.group(3) or 0)
        if total > 0:
            return total
    return None


def retry_after_from_headers(headers: Optional[Mapping[str, str]]) -> Optional[float]:
    if not headers:
        return None
    low = {k.lower(): v for k, v in headers.items()}
    for key in ("retry-after", "x-ratelimit-reset-requests", "x-ratelimit-reset-tokens", "x-ratelimit-reset"):
        val = low.get(key)
        if not val:
            continue
        try:
            return float(val)
        except ValueError:
            parsed = parse_retry_seconds(f"retry in {val}")
            if parsed:
                return parsed
    return None


def parse_token_limits(text: str):
    """'Limit 8000, Requested 16311' -> (8000, 16311); (None, None) when the text has no such pair."""
    m = _LIMIT_REQUESTED_RE.search(text or "")
    return (int(m.group(1)), int(m.group(2))) if m else (None, None)


def is_too_large(text: str, status: Optional[int] = None) -> bool:
    """True for a request that is simply too big (413 / 'Request too large'), as opposed to a usage limit."""
    if status == 413:
        return True
    if not _TOO_LARGE_RE.search(text or ""):
        return False
    # 'Limit 8000, Used 7500, Requested 3000' is an ordinary per-minute limit, not an oversized request
    if re.search(r"\bused\s+\d+", text or "", re.IGNORECASE):
        return False
    return True


def raise_for_http_error(provider: str, status: int, body: str, headers: Optional[Mapping[str, str]] = None):
    """Map an unsuccessful HTTP status to a typed error (401/403 -> PermissionError, kept as before)."""
    retry = retry_after_from_headers(headers) or parse_retry_seconds(body)
    hdr = headers.get("retry-after") if headers else None
    if status in (401, 403):
        raise PermissionError(f"{provider} rejected the API key ({status}): {body}")
    if status in (400, 413, 429) and is_too_large(body, status):
        limit, requested = parse_token_limits(body)
        raise ProviderRequestTooLargeError(
            f"{provider} {status} request too large"
            + (f" (limit {limit} tokens, sent {requested})" if limit else "") + f": {body}",
            retry_after=None, limit_tokens=limit, requested_tokens=requested,
        )
    if status in (429, 402) or (status == 400 and _QUOTA_RE.search(body or "") and "credit" in (body or "").lower()):
        cls = ProviderQuotaError if _QUOTA_RE.search(body or "") else ProviderRateLimitError
        raise cls(f"{provider} {status} rate limit / quota exceeded (retry-after: {hdr}): {body}", retry_after=retry)
    if status in (500, 502, 503, 504, 529):
        raise ProviderTransientError(f"{provider} error {status}: {body}", retry_after=retry)
    raise ProviderError(f"{provider} error {status}: {body}")


def classify_error(exc: BaseException) -> ErrorInfo:
    text = str(exc) or type(exc).__name__
    short = text[:500]

    if isinstance(exc, PermissionError):
        return ErrorInfo("auth", short)
    if isinstance(exc, ProviderRequestTooLargeError):
        return ErrorInfo("too_large", short, None, exc.limit_tokens, exc.requested_tokens)
    if isinstance(exc, ProviderError) and exc.kind != "other":
        retry = exc.retry_after or parse_retry_seconds(text)
        # A rate-limit body that is really a quota problem (e.g. "limit: 0", per-day) is a quota.
        kind = exc.kind
        if kind == "rate_limit" and _QUOTA_RE.search(text) and not retry:
            kind = "quota"
        return ErrorInfo(kind, short, retry)
    if isinstance(exc, (httpx.HTTPError, ConnectionError, TimeoutError)):
        return ErrorInfo("transient", short)

    retry = getattr(exc, "retry_after", None) or parse_retry_seconds(text)
    if is_too_large(text):
        limit, requested = parse_token_limits(text)
        return ErrorInfo("too_large", short, None, limit, requested)
    if _CONTEXT_RE.search(text):
        return ErrorInfo("context", short)
    if _QUOTA_RE.search(text):
        return ErrorInfo("quota", short, retry)
    if _RATE_RE.search(text):
        return ErrorInfo("rate_limit", short, retry)
    if _TRANSIENT_RE.search(text):
        return ErrorInfo("transient", short, retry)
    if _AUTH_RE.search(text):
        return ErrorInfo("auth", short)
    if _MODEL_RE.search(text):
        return ErrorInfo("model", short)
    return ErrorInfo("other", short)

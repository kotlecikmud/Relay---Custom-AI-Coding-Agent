import httpx
import pytest

from backend.providers.errors import (
    ProviderQuotaError, ProviderRateLimitError, ProviderTransientError,
    classify_error, parse_retry_seconds, raise_for_http_error,
)
from backend.providers.fallback_queue import fallback_queue_manager


@pytest.mark.parametrize("exc,kind", [
    (RuntimeError("429 Too Many Requests: Rate limit exceeded (simulated)"), "rate_limit"),
    (RuntimeError("402 Payment Required: Quota exhausted (simulated)"), "quota"),
    (RuntimeError('openai 429 ... {"error":{"code":"insufficient_quota","message":"You exceeded your current quota"}}'), "quota"),
    (RuntimeError('Anthropic error 400: {"message":"Your credit balance is too low to access the API"}'), "quota"),
    (RuntimeError("Gemini 429 quota exhausted ... limit: 0, model: gemini-x"), "quota"),
    (RuntimeError("Anthropic error 529: overloaded_error"), "transient"),
    (ConnectionError("503 Service Unavailable: Provider backend outage (simulated)"), "transient"),
    (httpx.ConnectError("boom"), "transient"),
    (PermissionError("401 Unauthorized"), "auth"),
    (ValueError("400 Bad Request: Context window limit exceeded"), "context"),
    (RuntimeError("something odd, tokens used: 14290"), "other"),   # '429' inside a number must NOT be a rate limit
])
def test_classification(exc, kind):
    assert classify_error(exc).kind == kind


def test_typed_errors_carry_retry_after():
    info = classify_error(ProviderRateLimitError("slow down", retry_after=12))
    assert info.kind == "rate_limit" and info.cooldown_seconds() == 12
    assert classify_error(ProviderQuotaError("out")).cooldown_seconds() == 3600   # long default for quota
    assert classify_error(ProviderRateLimitError("x")).cooldown_seconds() == 60   # short default for rate limit
    assert classify_error(ProviderTransientError("x")).kind == "transient"


def test_parse_retry_seconds_variants():
    assert parse_retry_seconds('{"retryDelay": "53s"}') == 53
    assert parse_retry_seconds("(retry-after: 12): body") == 12
    assert parse_retry_seconds("Please retry in 53.2s.") == pytest.approx(53.2)
    assert parse_retry_seconds("try again in 1h2m3s") == 3723
    assert parse_retry_seconds("nothing here") is None


def test_http_status_mapping():
    with pytest.raises(PermissionError):
        raise_for_http_error("X", 401, "bad key")
    with pytest.raises(ProviderQuotaError) as e:
        raise_for_http_error("X", 429, '{"code":"insufficient_quota"}', {"retry-after": "30"})
    assert e.value.retry_after == 30
    with pytest.raises(ProviderRateLimitError):
        raise_for_http_error("X", 429, "Too many requests")
    with pytest.raises(ProviderTransientError):
        raise_for_http_error("X", 503, "down")


def test_queue_parser_understands_embedded_retry_after():
    dt = fallback_queue_manager.parse_quota_reset_info("Anthropic 429 rate limit (retry-after: 25): {}")
    assert dt is not None

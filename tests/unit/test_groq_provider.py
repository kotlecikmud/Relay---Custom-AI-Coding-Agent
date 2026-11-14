"""Groq integration: registry, model catalog/filtering, verification, error handling."""
import pytest
from fastapi.testclient import TestClient

from backend.main import app
from backend.database.models import init_db, SessionLocal, ProviderAccount
from backend.providers import groq_models
from backend.providers.errors import classify_error
from backend.providers.fallback_queue import fallback_queue_manager
from backend.providers.openai_provider import OpenAICompatibleProvider
from backend.providers.registry import provider_registry, DEFAULT_PRIORITY

client = TestClient(app)

# Model ids returned by the real key in report.txt
REPORT_MODELS = [
    "canopylabs/orpheus-arabic-saudi",
    "canopylabs/orpheus-v1-english",
    "meta-llama/llama-prompt-guard-2-86m",
    "openai/gpt-oss-120b",
    "meta-llama/llama-prompt-guard-2-22m",
    "allam-2-7b",
    "whisper-large-v3",
    "whisper-large-v3-turbo",
    "qwen/qwen3.8-27b",
    "openai/gpt-oss-20b",
    "openai/gpt-oss-safeguard-20b",
]


@pytest.fixture
def real_verify(monkeypatch):
    """Undo the conftest stub so the real verify_account runs (network calls are mocked per test)."""
    monkeypatch.undo()
    return monkeypatch


def _acc(model=None, key=None):
    return ProviderAccount(provider_name="groq", label="Groq", default_model=model, encrypted_api_key=key)


def test_groq_is_in_priority_chain():
    assert "groq" in DEFAULT_PRIORITY


def test_registry_builds_groq_provider():
    p = provider_registry.get_provider("groq")
    assert isinstance(p, OpenAICompatibleProvider)
    assert p.provider_name == "groq"
    assert p.base_url == "https://api.groq.com/openai/v1"
    assert p.default_model == groq_models.DEFAULT_GROQ_MODEL


def test_queue_builds_groq_instance_without_placeholder_key():
    p = fallback_queue_manager.create_provider_instance(_acc())
    assert p.base_url == "https://api.groq.com/openai/v1"
    assert p.api_key == ""  # never send a placeholder key to a hosted API


@pytest.mark.asyncio
async def test_missing_key_gives_clear_error():
    p = fallback_queue_manager.create_provider_instance(_acc())
    with pytest.raises(PermissionError, match="GROQ_API_KEY"):
        await p.chat_complete([])


def test_non_chat_models_are_filtered_out():
    kept = [m for m in REPORT_MODELS if not groq_models.SKIP_RE.search(m)]
    assert set(kept) == {
        "openai/gpt-oss-120b", "qwen/qwen3.8-27b", "openai/gpt-oss-20b",
        "openai/gpt-oss-safeguard-20b", "allam-2-7b",
    }


def test_candidates_best_coding_model_first_and_specialised_last():
    order = groq_models.order_candidates(REPORT_MODELS)
    assert order[:3] == ["openai/gpt-oss-120b", "qwen/qwen3.8-27b", "openai/gpt-oss-20b"]
    for bad in ("whisper-large-v3", "canopylabs/orpheus-v1-english", "meta-llama/llama-prompt-guard-2-22m"):
        assert bad not in order
    assert order.index("openai/gpt-oss-safeguard-20b") > 2


def test_unknown_new_models_are_still_tried():
    order = groq_models.order_candidates(["openai/gpt-oss-120b", "vendor/brand-new-chat-model"])
    assert order == ["openai/gpt-oss-120b", "vendor/brand-new-chat-model"]


def test_annotate_ranks_chat_ok_first():
    ann = groq_models.annotate(["whisper-large-v3", "allam-2-7b", "openai/gpt-oss-20b"])
    assert [m["name"] for m in ann] == ["openai/gpt-oss-20b", "allam-2-7b", "whisper-large-v3"]


@pytest.mark.parametrize("msg", [
    "Error code: 400 - The model `canopylabs/orpheus-v1-english` requires terms acceptance. Please have the org admin accept",
    "Error code: 400 - The model `whisper-large-v3` does not support chat completions",
])
def test_report_errors_classified_as_model_problem(msg):
    info = classify_error(RuntimeError(msg))
    assert info.kind == "model"


@pytest.mark.asyncio
async def test_verify_auto_selects_best_model(real_verify):
    monkeypatch = real_verify
    tried = []

    async def fake_discover(api_key, base_url=None, timeout=30.0):
        return [m for m in REPORT_MODELS if not groq_models.SKIP_RE.search(m)]

    async def fake_chat(self, messages, tools=None, model=None, temperature=0.2):
        from backend.providers.base import ProviderResponse
        tried.append(model)
        return ProviderResponse(content="4")

    monkeypatch.setattr(groq_models, "discover_text_models", fake_discover)
    monkeypatch.setattr(OpenAICompatibleProvider, "chat_complete", fake_chat)
    from backend.security.manager import security_manager
    acc = _acc(key=security_manager.encrypt_secret("gsk_test"))
    result = await fallback_queue_manager.verify_account(acc)
    assert result["ok"] and result["model"] == "openai/gpt-oss-120b"
    assert tried == ["openai/gpt-oss-120b"]


@pytest.mark.asyncio
async def test_verify_switches_when_configured_model_needs_terms(real_verify):
    monkeypatch = real_verify
    async def fake_discover(api_key, base_url=None, timeout=30.0):
        return ["openai/gpt-oss-120b", "qwen/qwen3.8-27b"]

    async def fake_chat(self, messages, tools=None, model=None, temperature=0.2):
        from backend.providers.base import ProviderResponse
        if model == "canopylabs/orpheus-v1-english":
            raise RuntimeError("Error code: 400 - The model `canopylabs/orpheus-v1-english` requires terms acceptance.")
        return ProviderResponse(content="4")

    monkeypatch.setattr(groq_models, "discover_text_models", fake_discover)
    monkeypatch.setattr(OpenAICompatibleProvider, "chat_complete", fake_chat)
    from backend.security.manager import security_manager
    acc = _acc(model="canopylabs/orpheus-v1-english", key=security_manager.encrypt_secret("gsk_test"))
    result = await fallback_queue_manager.verify_account(acc)
    assert result["ok"] and result["model"] == "openai/gpt-oss-120b"
    assert "Switched to" in result["note"]


@pytest.mark.asyncio
async def test_verify_bad_key_reports_error(real_verify):
    monkeypatch = real_verify
    async def fake_discover(api_key, base_url=None, timeout=30.0):
        raise PermissionError("Groq rejected the API key (401): Invalid API Key")

    monkeypatch.setattr(groq_models, "discover_text_models", fake_discover)
    from backend.security.manager import security_manager
    acc = _acc(key=security_manager.encrypt_secret("bad"))
    result = await fallback_queue_manager.verify_account(acc)
    assert result["ok"] is False and "rejected" in result["error"]


def test_known_models_endpoint():
    res = client.get("/api/providers/groq/models")
    assert res.status_code == 200
    names = [m["name"] for m in res.json()["models"]]
    assert "openai/gpt-oss-120b" in names


def test_discover_requires_key():
    assert client.post("/api/providers/groq/discover", json={}).status_code == 400


def test_discover_endpoint_filters_and_annotates(monkeypatch):
    async def fake_discover(api_key, base_url=None, timeout=30.0):
        return ["allam-2-7b", "openai/gpt-oss-120b"]

    monkeypatch.setattr(groq_models, "discover_text_models", fake_discover)
    res = client.post("/api/providers/groq/discover", json={"api_key": "gsk_x"})
    assert res.status_code == 200
    assert [m["name"] for m in res.json()["models"]] == ["openai/gpt-oss-120b", "allam-2-7b"]


def test_create_groq_account_via_api_keeps_model_empty_and_stores_verified(monkeypatch):
    init_db()

    async def _ok(acc):
        return {"ok": True, "model": "openai/gpt-oss-120b", "reply": "4", "error": None, "note": None}

    monkeypatch.setattr(fallback_queue_manager, "verify_account", _ok)
    res = client.post("/api/settings/fallback-queue/accounts", json={
        "provider_name": "groq", "label": "Groq 1", "api_key": "gsk_test",
    })
    body = res.json()
    assert res.status_code == 200 and body["verified"] is True
    db = SessionLocal()
    try:
        acc = db.query(ProviderAccount).filter(ProviderAccount.id == body["account_id"]).first()
        assert acc.default_model == "openai/gpt-oss-120b"
        assert acc.enabled and acc.status == "available"
    finally:
        db.close()
    providers = client.get("/api/settings/providers").json()
    assert any(p["provider_name"] == "groq" and p["has_key"] for p in providers)
    assert "groq" in client.get("/api/providers/available").json()["providers"]

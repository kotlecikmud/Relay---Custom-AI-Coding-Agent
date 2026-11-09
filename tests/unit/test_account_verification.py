import pytest
from fastapi.testclient import TestClient
from backend.main import app
from backend.database.models import init_db, SessionLocal, ProviderAccount
from backend.providers.fallback_queue import fallback_queue_manager, answer_confirms_connection
from backend.providers.base import ProviderResponse
from backend.providers.gemini_provider import GeminiProvider

client = TestClient(app)


@pytest.mark.parametrize("text,expected", [
    ("4", True), ("2+2 = 4.", True), ("The answer is Four!", True), ("**4**", True),
    ("44", False), ("forty", False), ("I cannot help", False), ("", False),
])
def test_answer_check(text, expected):
    assert answer_confirms_connection(text) is expected


def _get(acc_id):
    db = SessionLocal()
    try:
        acc = db.query(ProviderAccount).filter(ProviderAccount.id == acc_id).first()
        return acc.enabled, acc.status
    finally:
        db.close()


def test_failed_verification_disables_account_and_edit_reenables(monkeypatch):
    init_db()

    async def _fail(acc):
        return {"ok": False, "model": None, "reply": None, "error": "boom"}

    monkeypatch.setattr(fallback_queue_manager, "verify_account", _fail)
    res = client.post("/api/settings/fallback-queue/accounts", json={
        "provider_name": "gemini", "label": "G1", "api_key": "bad-key",
    })
    body = res.json()
    assert res.status_code == 200 and body["verified"] is False
    assert _get(body["account_id"]) == (False, "error")

    async def _ok(acc):
        return {"ok": True, "model": "gemini-flash-latest", "reply": "4", "error": None}

    monkeypatch.setattr(fallback_queue_manager, "verify_account", _ok)
    res = client.patch(f"/api/settings/fallback-queue/accounts/{body['account_id']}", json={"api_key": "good-key"})
    assert res.json()["verified"] is True
    assert _get(body["account_id"]) == (True, "available")


def _gemini_acc(model=None):
    from backend.security.manager import security_manager
    return ProviderAccount(
        provider_name="gemini", label="x", default_model=model,
        encrypted_api_key=security_manager.encrypt_secret("AIzaFAKE"),
    )


@pytest.fixture
def real_verify(monkeypatch):
    """Undo the conftest stub so the real verify_account runs (network calls are mocked per test)."""
    monkeypatch.undo()
    return monkeypatch


@pytest.mark.asyncio
async def test_verify_auto_selects_working_model(real_verify):
    import backend.providers.fallback_queue as fq
    tried = []

    async def fake_discover(key, base_url=None, timeout=30.0):
        return ["gemini-2.5-flash", "gemini-flash-lite-latest", "gemini-3.5-flash"]

    async def fake_chat(self, messages, tools=None, model=None, temperature=0.2):
        tried.append((messages[-1].content, model))
        return ProviderResponse(content="2+2 is 4")

    real_verify.setattr(fq, "discover_text_models", fake_discover)
    real_verify.setattr(GeminiProvider, "chat_complete", fake_chat)
    result = await fallback_queue_manager.verify_account(_gemini_acc())
    assert result["ok"] is True
    assert tried[0] == ("what is 2+2", "gemini-flash-lite-latest")  # best free model first
    assert result["model"] == "gemini-flash-lite-latest"


@pytest.mark.asyncio
async def test_verify_switches_away_from_dead_explicit_model(real_verify):
    import backend.providers.fallback_queue as fq
    from backend.providers.gemini_provider import GeminiModelNotFoundError

    async def fake_discover(key, base_url=None, timeout=30.0):
        return ["gemini-2.5-flash", "gemini-3.5-flash"]

    async def fake_chat(self, messages, tools=None, model=None, temperature=0.2):
        if model == "gemini-2.5-flash":
            raise GeminiModelNotFoundError("404 no longer available to new users")
        return ProviderResponse(content="four")

    real_verify.setattr(fq, "discover_text_models", fake_discover)
    real_verify.setattr(GeminiProvider, "chat_complete", fake_chat)
    result = await fallback_queue_manager.verify_account(_gemini_acc("gemini-2.5-flash"))
    assert result["ok"] is True and result["model"] == "gemini-3.5-flash"
    assert "Switched" in result["note"]


@pytest.mark.asyncio
async def test_verify_rejected_key_fails_fast(real_verify):
    import backend.providers.fallback_queue as fq

    async def fake_discover(key, base_url=None, timeout=30.0):
        raise PermissionError("Gemini rejected the API key (400): API key not valid")

    real_verify.setattr(fq, "discover_text_models", fake_discover)
    result = await fallback_queue_manager.verify_account(_gemini_acc())
    assert result["ok"] is False and "rejected" in result["error"]


def test_catalog_ordering():
    from backend.providers.gemini_models import order_candidates, annotate
    visible = ["gemini-2.5-pro", "gemini-3.5-flash", "gemini-pro-latest", "gemini-flash-lite-latest", "gemini-9-new-flash"]
    order = order_candidates(visible)
    assert order[0] == "gemini-flash-lite-latest"
    assert "gemini-2.5-pro" not in order and "gemini-pro-latest" not in order  # known dead for free keys
    assert "gemini-9-new-flash" in order  # unknown new models are still tried
    assert annotate(visible)[0]["status"] == "free_ok"

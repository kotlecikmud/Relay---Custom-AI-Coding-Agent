import pytest
from backend.providers.fallback_queue import fallback_queue_manager


@pytest.fixture(autouse=True)
def _no_real_provider_verification(monkeypatch):
    """Key verification normally calls the real provider API; keep the test-suite offline."""
    async def _ok(acc):
        return {"ok": True, "model": acc.default_model, "reply": "4", "error": None}

    monkeypatch.setattr(fallback_queue_manager, "verify_account", _ok)

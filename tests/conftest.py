import pytest
from backend.providers.fallback_queue import fallback_queue_manager


@pytest.fixture(autouse=True)
def _no_real_provider_verification(monkeypatch):
    """Key verification normally calls the real provider API; keep the test-suite offline."""
    async def _ok(acc):
        return {"ok": True, "model": acc.default_model, "reply": "4", "error": None}

    monkeypatch.setattr(fallback_queue_manager, "verify_account", _ok)


@pytest.fixture
def isolated_db(tmp_path):
    """A throw-away SQLite database so tests never touch (or depend on) the dev database."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from backend.database.models import Base

    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    yield factory
    engine.dispose()

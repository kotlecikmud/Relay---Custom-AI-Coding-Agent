import pytest
from datetime import datetime, timezone, timedelta
from fastapi.testclient import TestClient
from backend.main import app
from backend.database.models import init_db, SessionLocal, ProviderAccount
from backend.providers.fallback_queue import fallback_queue_manager

client = TestClient(app)

def test_fallback_queue_crud_and_reorder():
    init_db()
    # Add account 1
    res1 = client.post("/api/settings/fallback-queue/accounts", json={
        "provider_name": "openai",
        "label": "OpenAI Primary",
        "api_key": "sk-primary-key",
        "default_model": "gpt-4o",
        "priority_order": 0,
    })
    assert res1.status_code == 200
    acc1_id = res1.json()["account_id"]

    # Add account 2
    res2 = client.post("/api/settings/fallback-queue/accounts", json={
        "provider_name": "anthropic",
        "label": "Claude Sonnet",
        "api_key": "sk-ant-key",
        "default_model": "claude-3-5-sonnet",
        "priority_order": 1,
    })
    assert res2.status_code == 200
    acc2_id = res2.json()["account_id"]

    # Add account 3 (second OpenAI account)
    res3 = client.post("/api/settings/fallback-queue/accounts", json={
        "provider_name": "openai",
        "label": "OpenAI Backup",
        "api_key": "sk-backup-key",
        "default_model": "gpt-4o-mini",
        "priority_order": 2,
    })
    assert res3.status_code == 200
    acc3_id = res3.json()["account_id"]

    # Fetch list
    get_res = client.get("/api/settings/fallback-queue")
    assert get_res.status_code == 200
    accounts = get_res.json()
    ids = [a["id"] for a in accounts]
    assert acc1_id in ids
    assert acc2_id in ids
    assert acc3_id in ids

    # Reorder queue
    reorder_res = client.post("/api/settings/fallback-queue/reorder", json={
        "account_ids": [acc2_id, acc3_id, acc1_id]
    })
    assert reorder_res.status_code == 200

    db = SessionLocal()
    acc2 = db.query(ProviderAccount).filter(ProviderAccount.id == acc2_id).first()
    acc3 = db.query(ProviderAccount).filter(ProviderAccount.id == acc3_id).first()
    assert acc2.priority_order == 0
    assert acc3.priority_order == 1
    db.close()

def test_parse_quota_reset_info():
    now = datetime.now(timezone.utc)
    # retry-after header
    reset_dt = fallback_queue_manager.parse_quota_reset_info("Rate limit reached", headers={"retry-after": "15"})
    assert reset_dt is not None
    assert reset_dt > now

    # regex message
    reset_dt2 = fallback_queue_manager.parse_quota_reset_info("quota end, reset at 2030-01-01T12:00:00")
    assert reset_dt2 is not None
    assert reset_dt2.year == 2030

    # retry in seconds message
    reset_dt3 = fallback_queue_manager.parse_quota_reset_info("Rate limit exceeded. Please try again in 45s.")
    assert reset_dt3 is not None
    assert reset_dt3 > now

def test_auto_restore_rate_limited():
    db = SessionLocal()
    # Create expired rate-limited account
    expired_time = datetime.now(timezone.utc) - timedelta(seconds=10)
    acc = ProviderAccount(
        provider_name="gemini",
        label="Gemini Fast",
        status="rate_limited",
        reset_at=expired_time,
        rate_limit_reason="429 ResourceExhausted",
    )
    db.add(acc)
    db.commit()
    acc_id = acc.id

    # Running refresh should mark it available
    fallback_queue_manager.refresh_availabilities(db)
    refreshed = db.query(ProviderAccount).filter(ProviderAccount.id == acc_id).first()
    assert refreshed.status == "available"
    assert refreshed.reset_at is None
    assert refreshed.rate_limit_reason is None
    db.close()

def test_rate_limit_learning_and_manual_update():
    init_db()
    res = client.post("/api/settings/fallback-queue/accounts", json={
        "provider_name": "openai",
        "label": "Rate Limit Test Account",
        "api_key": "sk-test-rate-limit",
        "default_model": "gpt-4o",
        "rate_limit_delay_seconds": 2.0,
        "rate_limit_delay_manual": False
    })
    assert res.status_code == 200
    acc_id = res.json()["account_id"]

    # Simulate hitting rate limit or learning backoff increase via mark_rate_limited
    db = SessionLocal()
    fallback_queue_manager.mark_rate_limited(db, acc_id, "Rate limit reached 429", None)
    db.close()

    db = SessionLocal()
    acc_updated = db.query(ProviderAccount).filter(ProviderAccount.id == acc_id).first()
    # learn mode: +0.5 s and learn switches itself off
    assert acc_updated.rate_limit_delay_seconds == 2.5
    assert acc_updated.rate_limit_delay_manual is True
    db.close()

    # Now update manually via API settings endpoint
    res2 = client.patch(f"/api/settings/fallback-queue/accounts/{acc_id}", json={
        "label": "Rate Limit Test Account",
        "rate_limit_delay_seconds": 7.5,
        "rate_limit_delay_manual": True
    })
    assert res2.status_code == 200

    db = SessionLocal()
    acc_manual = db.query(ProviderAccount).filter(ProviderAccount.id == acc_id).first()
    assert acc_manual.rate_limit_delay_seconds == 7.5
    assert acc_manual.rate_limit_delay_manual is True
    db.close()


def _new_acc(**extra):
    init_db()
    res = client.post("/api/settings/fallback-queue/accounts", json={
        "provider_name": "openai", "label": "One delay", "api_key": "sk-one-delay", "default_model": "gpt-4o", **extra})
    assert res.status_code == 200
    return res.json()["account_id"]


def _acc(acc_id):
    db = SessionLocal()
    a = db.query(ProviderAccount).filter(ProviderAccount.id == acc_id).first()
    db.expunge(a)
    db.close()
    return a


def test_typing_a_value_keeps_learn_mode_and_restarts_the_probe_from_it():
    acc_id = _new_acc(rate_limit_delay_seconds=2.0)
    db = SessionLocal()
    for _ in range(10):
        fallback_queue_manager.record_call_success(db, acc_id)
    db.close()
    assert _acc(acc_id).rate_limit_delay_seconds == 1.9              # learn: 10 good calls lower the delay by 0.1 s
    r = client.patch(f"/api/settings/fallback-queue/accounts/{acc_id}", json={"rate_limit_delay_seconds": 5.0})
    assert r.status_code == 200
    a = _acc(acc_id)
    assert a.rate_limit_delay_manual is False and a.rate_limit_delay_seconds == 5.0 and a.rate_limit_ok_streak == 0
    db = SessionLocal(); assert fallback_queue_manager.current_delay(db.query(ProviderAccount).get(acc_id)) == 5.0; db.close()


def test_rate_limit_in_learn_mode_adds_half_a_second_and_turns_learn_off():
    acc_id = _new_acc(rate_limit_delay_seconds=2.0)
    db = SessionLocal(); fallback_queue_manager.mark_rate_limited(db, acc_id, "429", None); db.close()
    a = _acc(acc_id)
    assert a.rate_limit_delay_manual is True and a.rate_limit_delay_seconds == 2.5      # learned state
    # a second rate limit on the frozen key changes nothing
    db = SessionLocal(); fallback_queue_manager.mark_rate_limited(db, acc_id, "429", None); db.close()
    assert _acc(acc_id).rate_limit_delay_seconds == 2.5
    # quota exhaustion says nothing about spacing
    acc2 = _new_acc(rate_limit_delay_seconds=2.0)
    db = SessionLocal(); fallback_queue_manager.mark_rate_limited(db, acc2, "quota", None, kind="quota"); db.close()
    b = _acc(acc2)
    assert b.rate_limit_delay_manual is False and b.rate_limit_delay_seconds == 2.0


def test_turning_learn_on_probes_from_the_saved_value():
    acc_id = _new_acc(rate_limit_delay_seconds=3.0, rate_limit_delay_manual=True)
    assert _acc(acc_id).rate_limit_delay_manual is True
    assert client.patch(f"/api/settings/fallback-queue/accounts/{acc_id}", json={"rate_limit_delay_manual": False}).status_code == 200
    a = _acc(acc_id)
    assert a.rate_limit_delay_manual is False and a.rate_limit_delay_seconds == 3.0
    db = SessionLocal()
    for _ in range(10):
        fallback_queue_manager.record_call_success(db, acc_id)
    db.close()
    assert _acc(acc_id).rate_limit_delay_seconds == 2.9


def test_learn_off_keeps_the_typed_value_fixed():
    acc_id = _new_acc(rate_limit_delay_seconds=2.0)
    client.patch(f"/api/settings/fallback-queue/accounts/{acc_id}", json={"rate_limit_delay_manual": True})
    client.patch(f"/api/settings/fallback-queue/accounts/{acc_id}", json={"rate_limit_delay_seconds": 8.0})
    db = SessionLocal()
    for _ in range(25):
        fallback_queue_manager.record_call_success(db, acc_id)
    db.close()
    a = _acc(acc_id)
    assert a.rate_limit_delay_manual is True and a.rate_limit_delay_seconds == 8.0

"""
Custom step limit.

A session may carry its own limit (`Session.step_limit`, any whole number 1..MAX_STEP_LIMIT); otherwise the global default from
Settings applies (`default_step_limit`); otherwise the built-in budget of 60 steps, which is auto-extended twice by 30 while the
agent keeps making progress (the old "60 / 120" behaviour). A custom number is exact: it is never auto-extended, and changing it
also applies to a task that is already running (the loop re-reads it every step).
"""
from __future__ import annotations

from typing import Optional

from sqlalchemy.orm import Session as DBSession

from backend.database.models import Session, SystemSetting

DEFAULT_STEPS = 60
MAX_STEP_LIMIT = 10_000
SETTING_KEY = "default_step_limit"


def clean_step_limit(value: Optional[int]) -> Optional[int]:
    """None / 0 -> None (use the default). Otherwise 1..MAX_STEP_LIMIT, else ValueError."""
    if value is None or int(value) == 0:
        return None
    n = int(value)
    if n < 1 or n > MAX_STEP_LIMIT:
        raise ValueError(f"Step limit must be a whole number between 1 and {MAX_STEP_LIMIT} (or empty for the default).")
    return n


def get_default_step_limit(db: DBSession) -> Optional[int]:
    row = db.query(SystemSetting).filter(SystemSetting.key == SETTING_KEY).first()
    try:
        return clean_step_limit(int(row.value)) if row and str(row.value).strip() else None
    except (TypeError, ValueError):
        return None


def set_default_step_limit(db: DBSession, value: Optional[int]) -> Optional[int]:
    value = clean_step_limit(value)
    row = db.query(SystemSetting).filter(SystemSetting.key == SETTING_KEY).first()
    if value is None:
        if row:
            db.delete(row)
    elif row:
        row.value = str(value)
    else:
        db.add(SystemSetting(key=SETTING_KEY, value=str(value)))
    db.commit()
    return value


def effective_step_limit(db: DBSession, session: Session) -> Optional[int]:
    """The custom limit that applies to this session, or None when the built-in 60 (+auto-extension) applies."""
    return session.step_limit or get_default_step_limit(db)

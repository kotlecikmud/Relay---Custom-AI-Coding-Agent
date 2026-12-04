"""Session modes. "advanced" was called "reverse_engineering" before; the old value is still accepted everywhere."""
from __future__ import annotations

from typing import Optional

STANDARD = "standard"
ADVANCED = "advanced"
VALID_MODES = (STANDARD, ADVANCED)
_LEGACY = {"reverse_engineering": ADVANCED, "reverse engineering": ADVANCED}


def normalize_mode(value: Optional[str]) -> str:
    """'advanced' / 'standard'; the legacy 'reverse_engineering' maps to 'advanced'. Unknown values come back lower-cased unchanged."""
    v = (value or STANDARD).strip().lower()
    return _LEGACY.get(v, v)


def is_advanced(value: Optional[str]) -> bool:
    return normalize_mode(value) == ADVANCED

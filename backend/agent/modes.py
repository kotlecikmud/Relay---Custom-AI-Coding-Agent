"""Session modes. "advanced" was called "reverse_engineering" before; the old value is still accepted everywhere.

"3d_modeling" is a third mode: the agent gets the Blender / SolidCraft tools of backend.cad_3d_bridge and a 3D-modeling prompt."""
from __future__ import annotations

from typing import Optional

STANDARD = "standard"
ADVANCED = "advanced"
MODELING_3D = "3d_modeling"
VALID_MODES = (STANDARD, ADVANCED, MODELING_3D)
_LEGACY = {"reverse_engineering": ADVANCED, "reverse engineering": ADVANCED,
           "3d": MODELING_3D, "3d modeling": MODELING_3D, "3d-modeling": MODELING_3D, "3d modelling": MODELING_3D}

# Which CAD back-end a 3D session prefers. "auto" lets the agent choose by the kind of object (see the 3D system note).
ENGINES_3D = ("auto", "blender", "solidcraft")


def normalize_mode(value: Optional[str]) -> str:
    """'advanced' / 'standard' / '3d_modeling'; the legacy 'reverse_engineering' maps to 'advanced'. Unknown values come back lower-cased unchanged."""
    v = (value or STANDARD).strip().lower()
    return _LEGACY.get(v, v)


def is_advanced(value: Optional[str]) -> bool:
    return normalize_mode(value) == ADVANCED


def is_3d_modeling(value: Optional[str]) -> bool:
    return normalize_mode(value) == MODELING_3D


def normalize_engine_3d(value: Optional[str]) -> str:
    v = (value or "auto").strip().lower()
    if v not in ENGINES_3D:
        raise ValueError(f"3D engine must be one of {', '.join(ENGINES_3D)}")
    return v

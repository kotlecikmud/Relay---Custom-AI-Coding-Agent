"""Version file + semantic-version comparison. The single source of truth is the VERSION file in the repo root."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Optional, Tuple

from .errors import UpdateError

REPO_ROOT = Path(__file__).resolve().parents[2]
_SEMVER = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?$")


def parse(version: str) -> Tuple[int, int, int, Tuple]:
    m = _SEMVER.match((version or "").strip())
    if not m:
        raise UpdateError("bad_version", f"Not a valid version (expected MAJOR.MINOR.PATCH): {version!r}")
    major, minor, patch, pre = int(m[1]), int(m[2]), int(m[3]), m[4]
    # A release (no suffix) sorts AFTER any pre-release of the same number: 1.0.0-beta < 1.0.0
    if pre is None:
        return major, minor, patch, ((1,),)
    parts = tuple((0, int(p)) if p.isdigit() else (1, p) for p in pre.split("."))
    return major, minor, patch, (( 0,),) + parts


def compare(a: str, b: str) -> int:
    pa, pb = parse(a), parse(b)
    return (pa > pb) - (pa < pb)


def is_newer(candidate: str, current: str) -> bool:
    return compare(candidate, current) > 0


def is_valid(version: str) -> bool:
    return bool(_SEMVER.match((version or "").strip()))


def bump(version: str, kind: str) -> str:
    major, minor, patch, _ = parse(version)
    if kind == "major":
        return f"{major + 1}.0.0"
    if kind == "minor":
        return f"{major}.{minor + 1}.0"
    if kind == "patch":
        return f"{major}.{minor}.{patch + 1}"
    raise UpdateError("bad_bump", f"Unknown bump kind: {kind!r}")


def read_version(root: Optional[Path] = None) -> str:
    path = (root or REPO_ROOT) / "VERSION"
    try:
        value = path.read_text(encoding="utf-8").strip()
    except OSError:
        return "0.0.0"
    return value if is_valid(value) else "0.0.0"

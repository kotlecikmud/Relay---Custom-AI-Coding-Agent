"""CHANGELOG.json - bilingual (en/pl), machine-readable release notes.

{
  "schema": 1,
  "unreleased": [ {"type": "added", "en": "...", "pl": "..."} ],
  "entries": [                                   # newest first
    {"version": "1.0.0", "date": "2026-12-03",
     "title": {"en": "...", "pl": "..."},        # optional headline
     "changes": [ {"type": "added|changed|fixed|removed|security", "en": "...", "pl": "..."} ]}
  ]
}
CHANGELOG.md is generated from it by scripts/release.py (for people reading on GitHub).
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import version as ver
from .errors import UpdateError

CHANGE_TYPES = ("added", "changed", "fixed", "removed", "security")
LANGS = ("en", "pl")


def empty() -> Dict[str, Any]:
    return {"schema": 1, "unreleased": [], "entries": []}


def path_for(root: Optional[Path] = None) -> Path:
    return (root or ver.REPO_ROOT) / "CHANGELOG.json"


def parse(text: str) -> Dict[str, Any]:
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise UpdateError("bad_changelog", f"CHANGELOG.json is not valid JSON: {exc}")
    if not isinstance(data, dict) or not isinstance(data.get("entries", []), list):
        raise UpdateError("bad_changelog", "CHANGELOG.json has an unexpected structure")
    data.setdefault("unreleased", [])
    return data


def load(root: Optional[Path] = None) -> Dict[str, Any]:
    p = path_for(root)
    if not p.is_file():
        return empty()
    return parse(p.read_text(encoding="utf-8"))


def save(data: Dict[str, Any], root: Optional[Path] = None) -> None:
    with open(path_for(root), "w", encoding="utf-8", newline="\n") as fh:   # always LF, also on Windows
        fh.write(json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def validate(data: Dict[str, Any], current_version: Optional[str] = None) -> List[str]:
    """Return a list of human-readable problems (empty = fine). English text is mandatory, Polish optional
    (the UI falls back to English), but every released version needs at least one change."""
    problems: List[str] = []
    seen = set()
    prev: Optional[str] = None
    for i, e in enumerate(data.get("entries", [])):
        v = e.get("version", "")
        if not ver.is_valid(v):
            problems.append(f"entry #{i}: invalid version {v!r}")
            continue
        if v in seen:
            problems.append(f"entry {v}: duplicated version")
        seen.add(v)
        if prev is not None and ver.is_valid(prev) and not ver.is_newer(prev, v):
            problems.append(f"entry {v}: entries must be sorted newest first")
        prev = v
        changes = e.get("changes") or []
        if not changes:
            problems.append(f"entry {v}: no changes listed")
        for j, c in enumerate(changes):
            if c.get("type") not in CHANGE_TYPES:
                problems.append(f"entry {v} change #{j}: type must be one of {', '.join(CHANGE_TYPES)}")
            if not str(c.get("en", "")).strip():
                problems.append(f"entry {v} change #{j}: English text is missing")
    if current_version and current_version not in seen:
        problems.append(f"VERSION is {current_version} but CHANGELOG.json has no entry for it")
    return problems


def entry_for(data: Dict[str, Any], version: str) -> Optional[Dict[str, Any]]:
    return next((e for e in data.get("entries", []) if e.get("version") == version), None)


def entries_between(data: Dict[str, Any], after: Optional[str], upto: str, limit: int = 20) -> List[Dict[str, Any]]:
    """Entries with  after < version <= upto , newest first.  `after=None` -> only the `upto` entry."""
    out: List[Dict[str, Any]] = []
    for e in data.get("entries", []):
        v = e.get("version", "")
        if not ver.is_valid(v) or ver.is_newer(v, upto):
            continue
        if after is None:
            if v == upto:
                out.append(e)
            continue
        if ver.is_newer(v, after):
            out.append(e)
    out.sort(key=lambda e: ver.parse(e["version"]), reverse=True)
    return out[:limit]


def render_markdown(data: Dict[str, Any]) -> str:
    titles = {"added": "Added", "changed": "Changed", "fixed": "Fixed", "removed": "Removed", "security": "Security"}
    lines = ["# Changelog", "", "Generated from `CHANGELOG.json` by `scripts/release.py` - do not edit by hand.", ""]
    if data.get("unreleased"):
        lines += ["## Unreleased", ""] + [f"- {c['en']}" for c in data["unreleased"]] + [""]
    for e in data.get("entries", []):
        head = f"## {e['version']} - {e.get('date', '')}".rstrip(" -")
        title = (e.get("title") or {}).get("en")
        lines += [head, ""] + ([f"**{title}**", ""] if title else [])
        for t in CHANGE_TYPES:
            items = [c for c in e.get("changes", []) if c.get("type") == t]
            if items:
                lines += [f"### {titles[t]}"] + [f"- {c['en']}" for c in items] + [""]
    return "\n".join(lines).rstrip() + "\n"

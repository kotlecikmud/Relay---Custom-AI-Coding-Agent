"""'What's new' after an update: compares the installed version with the last one the user acknowledged and reads
the entries from the local CHANGELOG.json (which just arrived with the update)."""
from __future__ import annotations

from typing import Any, Dict

from . import changelog as cl
from . import version as ver
from .config import UpdateConfig
from .state import UpdateState


def whats_new(cfg: UpdateConfig) -> Dict[str, Any]:
    st = UpdateState(cfg)
    current = ver.read_version(cfg.root)
    seen = st.read_seen_version()
    entries = []
    if seen != current:
        data = cl.load(cfg.root)
        if seen is None or not ver.is_valid(seen):
            entries = cl.entries_between(data, None, current)          # first run: welcome + current notes
        elif ver.is_newer(current, seen):
            entries = cl.entries_between(data, seen, current)          # updated (or pulled manually) since last time
    return {
        "show": bool(entries),
        "from_version": seen,
        "to_version": current,
        "first_run": seen is None,
        "entries": entries,
        "result": st.read_result(),
    }


def acknowledge(cfg: UpdateConfig) -> None:
    st = UpdateState(cfg)
    st.write_seen_version(ver.read_version(cfg.root))
    result = st.read_result()
    if result and result.get("status") == "success":
        st.clear_result()

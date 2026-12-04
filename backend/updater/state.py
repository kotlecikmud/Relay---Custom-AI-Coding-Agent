"""Small JSON state files under data/update/ (atomic writes, tolerant reads)."""
from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

from .config import UpdateConfig


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def read_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, ensure_ascii=False)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


class UpdateState:
    """check.json   last result of "is there a newer release?"
    pending.json     a verified update waiting to be applied by the supervisor
    result.json      outcome of the last apply (success / rolled_back / failed), shown once in the UI
    seen.json        the version whose "what's new" the user has already acknowledged
    prefs.json       UI preferences (auto-check)
    """

    def __init__(self, cfg: UpdateConfig):
        self.dir = cfg.state_dir

    def _p(self, name: str) -> Path:
        return self.dir / name

    # check cache
    def read_check(self) -> Optional[Dict[str, Any]]:
        return read_json(self._p("check.json"))

    def write_check(self, data: Dict[str, Any]) -> None:
        write_json(self._p("check.json"), data)

    # pending request
    def read_pending(self) -> Optional[Dict[str, Any]]:
        return read_json(self._p("pending.json"))

    def write_pending(self, data: Dict[str, Any]) -> None:
        write_json(self._p("pending.json"), data)

    def clear_pending(self) -> None:
        try:
            self._p("pending.json").unlink()
        except OSError:
            pass

    # apply outcome
    def read_result(self) -> Optional[Dict[str, Any]]:
        return read_json(self._p("result.json"))

    def write_result(self, data: Dict[str, Any]) -> None:
        write_json(self._p("result.json"), data)

    def clear_result(self) -> None:
        try:
            self._p("result.json").unlink()
        except OSError:
            pass

    # what's new acknowledgement
    def read_seen_version(self) -> Optional[str]:
        data = read_json(self._p("seen.json"), {})
        return data.get("version") if isinstance(data, dict) else None

    def write_seen_version(self, version: str) -> None:
        write_json(self._p("seen.json"), {"version": version, "at": utc_now()})

    # preferences
    def read_prefs(self) -> Dict[str, Any]:
        data = read_json(self._p("prefs.json"), {})
        return data if isinstance(data, dict) else {}

    def write_prefs(self, data: Dict[str, Any]) -> None:
        write_json(self._p("prefs.json"), data)

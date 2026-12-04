"""Temporary configuration backups taken right before an update is applied.

Backed up:   .env (holds SECRET_KEY, which decrypts the stored API keys), the SQLite database (consistent copy via the
             sqlite3 backup API - settings, accounts, projects, chats), the files directly inside data/ and data/update/.
Not backed up: project workspaces, logs, Ghidra projects, node_modules (large and not configuration).
The newest `keep_backups` are retained after a successful update; older ones are deleted ("temporary").
"""
from __future__ import annotations

import shutil
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import List, Optional

from .config import UpdateConfig
from .errors import UpdateError
from .state import utc_now, write_json, read_json

DB_COPY = "database.sqlite"


def _copy_db(src: Path, dst: Path) -> None:
    """Consistent copy even while another connection has the DB open."""
    s = sqlite3.connect(f"file:{src.as_posix()}?mode=ro", uri=True, timeout=10)
    try:
        d = sqlite3.connect(str(dst))
        try:
            s.backup(d)
        finally:
            d.close()
    finally:
        s.close()


def create_backup(cfg: UpdateConfig, from_version: str, to_version: str) -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = cfg.backups_dir / f"update-{stamp}-v{from_version}"
    files = dest / "files"
    try:
        files.mkdir(parents=True, exist_ok=False)
        saved: List[str] = []

        env = cfg.root / ".env"
        if env.is_file():
            shutil.copy2(env, files / ".env")
            saved.append(".env")

        db_rel: Optional[str] = None
        if cfg.db_path and cfg.db_path.is_file():
            _copy_db(cfg.db_path, dest / DB_COPY)
            db_rel = DB_COPY

        for p in sorted(cfg.data_dir.glob("*")):
            if p.is_file():
                (files / "data").mkdir(exist_ok=True)
                shutil.copy2(p, files / "data" / p.name)
                saved.append(f"data/{p.name}")
        for p in sorted(cfg.state_dir.glob("*.json")):
            (files / "data_update").mkdir(exist_ok=True)
            shutil.copy2(p, files / "data_update" / p.name)
            saved.append(f"data/update/{p.name}")

        write_json(dest / "backup.json", {
            "created_at": utc_now(), "from_version": from_version, "to_version": to_version,
            "database": db_rel, "files": saved,
        })
    except Exception as exc:
        shutil.rmtree(dest, ignore_errors=True)
        raise UpdateError("backup_failed", f"Could not back up the configuration: {exc}")
    return dest


def restore_backup(cfg: UpdateConfig, backup_dir: Path) -> List[str]:
    """Put the backed-up configuration back. The server must be stopped. Returns what was restored."""
    meta = read_json(backup_dir / "backup.json")
    if not meta:
        raise UpdateError("restore_failed", f"{backup_dir} is not a valid backup")
    restored: List[str] = []
    files = backup_dir / "files"

    if (files / ".env").is_file():
        shutil.copy2(files / ".env", cfg.root / ".env")
        restored.append(".env")

    if meta.get("database") and cfg.db_path:
        cfg.db_path.parent.mkdir(parents=True, exist_ok=True)
        for suffix in ("-wal", "-shm", "-journal"):
            try:
                Path(str(cfg.db_path) + suffix).unlink()
            except OSError:
                pass
        shutil.copy2(backup_dir / meta["database"], cfg.db_path)
        restored.append("database")

    if (files / "data").is_dir():
        for p in (files / "data").iterdir():
            shutil.copy2(p, cfg.data_dir / p.name)
            restored.append(f"data/{p.name}")
    if (files / "data_update").is_dir():
        cfg.state_dir.mkdir(parents=True, exist_ok=True)
        for p in (files / "data_update").iterdir():
            if p.name in ("pending.json", "result.json"):   # transient state of the update that is being rolled back
                continue
            shutil.copy2(p, cfg.state_dir / p.name)
    return restored


def list_backups(cfg: UpdateConfig) -> List[Path]:
    if not cfg.backups_dir.is_dir():
        return []
    return sorted((p for p in cfg.backups_dir.glob("update-*") if (p / "backup.json").is_file()),
                  key=lambda p: p.name, reverse=True)


def prune_backups(cfg: UpdateConfig, protect: Optional[Path] = None) -> List[str]:
    removed: List[str] = []
    keep = max(1, cfg.keep_backups)
    for p in list_backups(cfg)[keep:]:
        if protect and p.resolve() == protect.resolve():
            continue
        shutil.rmtree(p, ignore_errors=True)
        removed.append(p.name)
    return removed

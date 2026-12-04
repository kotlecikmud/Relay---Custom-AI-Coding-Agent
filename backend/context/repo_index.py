"""
Persistent repository index.

The first time a project is opened (or imported) its workspace is scanned and the resulting file map is stored in the
database. Every later task / session / server restart loads that map and only *verifies* it: one stat() per file, and
only files whose size or mtime changed are re-read. Nothing is written into the user's repository.
"""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session as DBSession

from backend.context.repo_scanner import RepoMap, RepoScanner
from backend.database.models import RepoIndex, get_utc_now

logger = logging.getLogger(__name__)

INDEX_VERSION = 1   # bump when RepoMap.to_dict() changes shape; old rows are then rebuilt automatically


def _changed(stats: Dict[str, int]) -> bool:
    return bool(stats.get("added") or stats.get("reparsed") or stats.get("removed"))


class RepoIndexStore:
    # ------------------------------------------------------------------ primitives
    @staticmethod
    def load(db: DBSession, project_id: str, workspace: Path) -> Optional[RepoMap]:
        """The stored map, or None if there is none / it is for another path / it is an old or damaged format."""
        row = db.query(RepoIndex).filter(RepoIndex.project_id == project_id).first()
        if row is None or row.version != INDEX_VERSION or row.workspace_path != str(Path(workspace).resolve()):
            return None
        try:
            return RepoMap.from_dict(row.data)
        except Exception:
            logger.warning("Stored repo index for project %s is unreadable; it will be rebuilt", project_id)
            return None

    @staticmethod
    def save(db: DBSession, project_id: str, workspace: Path, repo_map: RepoMap, content_changed: bool = True) -> None:
        now = get_utc_now()
        for _ in range(2):  # second pass handles a concurrent insert for the same project
            row = db.query(RepoIndex).filter(RepoIndex.project_id == project_id).first()
            if row is None:
                row = RepoIndex(project_id=project_id, created_at=now, updated_at=now)
                db.add(row)
                content_changed = True
            if content_changed or row.version != INDEX_VERSION:
                row.data = repo_map.to_dict()
                row.file_count = len(repo_map.files)
                row.folder_count = len(repo_map.dir_counts)
                row.updated_at = now
            row.workspace_path = str(Path(workspace).resolve())
            row.version = INDEX_VERSION
            row.last_checked_at = now
            try:
                db.commit()
                return
            except IntegrityError:
                db.rollback()

    @staticmethod
    def clear(db: DBSession, project_id: str) -> None:
        db.query(RepoIndex).filter(RepoIndex.project_id == project_id).delete()
        db.commit()

    @staticmethod
    def summary(db: DBSession, project_id: str) -> Dict[str, Any]:
        row = db.query(RepoIndex).filter(RepoIndex.project_id == project_id).first()
        if row is None:
            return {"indexed": False}
        data = row.data or {}
        return {
            "indexed": True,
            "files": row.file_count,
            "folders": row.folder_count,
            "languages": data.get("languages", {}),
            "key_files": data.get("key_files", [])[:12],
            "ignored_folders": data.get("ignored_dir_names", [])[:15],
            "truncated": data.get("truncated", False),
            "version": row.version,
            "updated_at": row.updated_at.isoformat() if row.updated_at else None,
            "last_checked_at": row.last_checked_at.isoformat() if row.last_checked_at else None,
        }

    # ------------------------------------------------------------------ refresh (verify, then update only what changed)
    @staticmethod
    def _describe(source: str, repo_map: RepoMap) -> str:
        st = repo_map.stats
        n = len(repo_map.files)
        if source == "cached":
            return f"Repository index up to date ({n} files)"
        if source == "built":
            return f"Indexed {n} files in {len(repo_map.dir_counts)} folders (saved for future sessions)"
        parts = [f"{st.get('reparsed', 0)} changed" if st.get("reparsed") else "",
                 f"{st.get('added', 0)} new" if st.get("added") else "",
                 f"{st.get('removed', 0)} removed" if st.get("removed") else ""]
        return "Index updated: " + ", ".join(p for p in parts if p)

    @classmethod
    def refresh_sync(cls, db: DBSession, project_id: str, workspace: Path, force: bool = False) -> Tuple[RepoMap, Dict[str, Any]]:
        previous = None if force else cls.load(db, project_id, workspace)
        repo_map = RepoScanner(workspace).scan(previous=previous)
        return cls._finish(db, project_id, workspace, repo_map, previous)

    @classmethod
    async def refresh(cls, db: DBSession, project_id: str, workspace: Path, force: bool = False) -> Tuple[RepoMap, Dict[str, Any]]:
        """Async variant: the disk walk runs in a worker thread, DB access stays on the caller's thread."""
        previous = None if force else cls.load(db, project_id, workspace)
        repo_map = await asyncio.to_thread(RepoScanner(workspace).scan, previous)
        return cls._finish(db, project_id, workspace, repo_map, previous)

    @classmethod
    def _finish(cls, db, project_id, workspace, repo_map: RepoMap, previous: Optional[RepoMap]):
        if previous is None:
            source = "built"
        elif _changed(repo_map.stats):
            source = "updated"
        else:
            source = "cached"
        try:
            cls.save(db, project_id, workspace, repo_map, content_changed=(source != "cached"))
        except Exception:
            db.rollback()
            logger.exception("Could not persist repo index for project %s (continuing with in-memory map)", project_id)
        return repo_map, {"source": source, "message": cls._describe(source, repo_map), **repo_map.stats}

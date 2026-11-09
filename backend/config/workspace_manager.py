import os
import shutil
import time
import asyncio
from pathlib import Path
from typing import Dict, Any, Optional
from sqlalchemy.orm import Session
from backend.database.models import SystemSetting, Project
from backend.config.settings import settings

class WorkspaceManager:
    """
    Manages the global workspaces directory setting and migration of project directories.
    Migration copies all files first, verifies their presence, and then deletes the old files.
    Allows real-time progress checking and cancellation without corrupting existing files.
    """
    def __init__(self):
        self._migration_state: Dict[str, Any] = {
            "status": "idle", # "idle", "migrating", "completed", "cancelled", "failed"
            "total_files": 0,
            "copied_files": 0,
            "total_bytes": 0,
            "copied_bytes": 0,
            "progress_percent": 0.0,
            "estimated_seconds_left": 0.0,
            "error": None,
            "start_time": None,
        }
        self._cancel_requested = False

    def get_workspaces_dir(self, db: Optional[Session] = None) -> Path:
        if db:
            rec = db.query(SystemSetting).filter(SystemSetting.key == "workspaces_dir").first()
            if rec and rec.value:
                p = Path(rec.value).resolve()
                p.mkdir(parents=True, exist_ok=True)
                return p
        default_dir = (settings.base_dir / "projects").resolve()
        default_dir.mkdir(parents=True, exist_ok=True)
        return default_dir

    def set_workspaces_dir(self, db: Session, new_path: str | Path) -> Path:
        resolved = Path(new_path).resolve()
        resolved.mkdir(parents=True, exist_ok=True)
        rec = db.query(SystemSetting).filter(SystemSetting.key == "workspaces_dir").first()
        if not rec:
            rec = SystemSetting(key="workspaces_dir", value=str(resolved))
            db.add(rec)
        else:
            rec.value = str(resolved)
        db.commit()
        return resolved

    def get_migration_status(self) -> Dict[str, Any]:
        return self._migration_state.copy()

    def cancel_migration(self):
        if self._migration_state["status"] == "migrating":
            self._cancel_requested = True

    async def migrate_workspaces(self, db_factory, old_path: Path, new_path: Path):
        self._cancel_requested = False
        old_dir = Path(old_path).resolve()
        new_dir = Path(new_path).resolve()

        if old_dir == new_dir:
            return

        new_dir.mkdir(parents=True, exist_ok=True)

        # 1. Scan all files to copy
        files_to_copy = []
        total_bytes = 0
        for root, dirs, files in os.walk(old_dir):
            for file in files:
                src_file = Path(root) / file
                rel = src_file.relative_to(old_dir)
                try:
                    size = src_file.stat().st_size
                except Exception:
                    size = 0
                files_to_copy.append((src_file, rel, size))
                total_bytes += size

        self._migration_state = {
            "status": "migrating",
            "total_files": len(files_to_copy),
            "copied_files": 0,
            "total_bytes": total_bytes,
            "copied_bytes": 0,
            "progress_percent": 0.0,
            "estimated_seconds_left": 0.0,
            "error": None,
            "start_time": time.time(),
        }

        newly_copied_files = []

        try:
            start_time = time.time()
            for idx, (src_file, rel, size) in enumerate(files_to_copy):
                if self._cancel_requested:
                    # Cancelled! Clean up copied files and leave old intact
                    self._migration_state["status"] = "cancelled"
                    for dest_file in newly_copied_files:
                        try:
                            if dest_file.exists():
                                dest_file.unlink()
                        except Exception:
                            pass
                    return

                dest_file = new_dir / rel
                dest_file.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_file, dest_file)
                newly_copied_files.append(dest_file)

                copied_files = idx + 1
                copied_bytes = self._migration_state["copied_bytes"] + size
                elapsed = time.time() - start_time
                bytes_per_sec = (copied_bytes / elapsed) if elapsed > 0 else 0
                remaining_bytes = max(0, total_bytes - copied_bytes)
                est_seconds = (remaining_bytes / bytes_per_sec) if bytes_per_sec > 0 else 0.0

                progress = (copied_files / len(files_to_copy) * 100.0) if files_to_copy else 100.0
                self._migration_state["copied_files"] = copied_files
                self._migration_state["copied_bytes"] = copied_bytes
                self._migration_state["progress_percent"] = round(progress, 1)
                self._migration_state["estimated_seconds_left"] = round(est_seconds, 1)

                # Yield control briefly so UI/status endpoints stay snappy
                if idx % 10 == 0:
                    await asyncio.sleep(0.01)

            # 2. Verification step: verify all files exist in new directory with matching size
            for src_file, rel, size in files_to_copy:
                dest_file = new_dir / rel
                if not dest_file.exists() or dest_file.stat().st_size != size:
                    raise IOError(f"Verification failed for {rel}: destination file missing or size mismatch.")

            # 3. Update project paths in database for any projects residing under old_dir
            db: Session = db_factory()
            try:
                projects = db.query(Project).all()
                for proj in projects:
                    try:
                        p_path = Path(proj.path).resolve()
                        if p_path == old_dir or old_dir in p_path.parents:
                            rel = p_path.relative_to(old_dir)
                            proj.path = str((new_dir / rel).resolve())
                    except Exception:
                        pass
                db.commit()
            finally:
                db.close()

            # 4. Remove old files now that verification succeeded
            for src_file, rel, size in files_to_copy:
                try:
                    if src_file.exists():
                        src_file.unlink()
                except Exception:
                    pass
            # Try cleaning empty dirs in old_dir
            for root, dirs, files in os.walk(old_dir, topdown=False):
                for d in dirs:
                    try:
                        os.rmdir(os.path.join(root, d))
                    except Exception:
                        pass

            self._migration_state["status"] = "completed"
            self._migration_state["progress_percent"] = 100.0
            self._migration_state["estimated_seconds_left"] = 0.0

        except Exception as exc:
            self._migration_state["status"] = "failed"
            self._migration_state["error"] = str(exc)
            # Rollback: delete any newly copied files
            for dest_file in newly_copied_files:
                try:
                    if dest_file.exists():
                        dest_file.unlink()
                except Exception:
                    pass

workspace_manager = WorkspaceManager()

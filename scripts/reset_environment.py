#!/usr/bin/env python3
"""
Reset the AI Coding Workstation environment.

FULL reset: removes every project, chat session, message, task, tool execution, checkpoint,
usage record, saved API-key account and setting from the database, deletes the project files
the app created, and re-initializes the database from scratch (the database file is deleted
and re-created).

    python scripts/reset_environment.py --dry-run      # show what would be removed, change nothing
    python scripts/reset_environment.py                # ask for confirmation, then FULL reset
    python scripts/reset_environment.py --yes          # no confirmation prompt
    python scripts/reset_environment.py --keep-keys    # keep saved API-key accounts + settings
    python scripts/reset_environment.py --logs         # ALSO clear data/logs

Stop the backend first (close the start.bat window). Run from anywhere; the script always
works relative to the repository root, like start.bat does.

Safety rules:
  * Project folders are only deleted if they live INSIDE the app's workspaces directory
    (projects created as "empty" or "clone"). Projects you imported from your own folders
    are removed from the app but their files are NEVER touched.
  * Unregistered folders in the workspaces directory are only deleted if their name matches
    the app's naming scheme (<name>_<8 hex chars> or a UUID).
  * The script refuses to run if the workspaces directory is the repo, your home folder,
    a drive root, or a parent of the repo.

Only the Python standard library is needed.
"""

import argparse
import os
import re
import shutil
import socket
import sqlite3
import stat
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent

# Configuration tables that survive a normal reset (wiped only with --everything).
CONFIG_TABLES = {"provider_accounts", "provider_settings", "system_settings", "alembic_version"}
APP_DIR_RE = re.compile(r"(_[0-9a-f]{8}$)|(^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$)")


# ----------------------------------------------------------------------------- helpers
def read_dotenv(path: Path) -> Dict[str, str]:
    values: Dict[str, str] = {}
    if path.is_file():
        for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                values[k.strip()] = v.strip().strip('"').strip("'")
    return values


def resolve_db_path() -> Tuple[Optional[Path], str]:
    env = read_dotenv(REPO_ROOT / ".env")
    url = os.environ.get("DATABASE_URL") or env.get("DATABASE_URL") or "sqlite:///./data/database/agent.db"
    if not url.startswith("sqlite:///"):
        return None, url
    raw = Path(url[len("sqlite:///"):])
    return (raw if raw.is_absolute() else (REPO_ROOT / raw)).resolve(), url


def human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


def dir_stats(path: Path) -> Tuple[int, int]:
    files = size = 0
    for root, _dirs, names in os.walk(path):
        for name in names:
            files += 1
            try:
                size += (Path(root) / name).stat().st_size
            except OSError:
                pass
    return files, size


def is_inside(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
        return child.resolve() != parent.resolve()
    except ValueError:
        return False


def rmtree_force(path: Path) -> Optional[str]:
    """Delete a directory tree (handles read-only files, e.g. .git objects on Windows)."""
    def _fix(func, p, *_exc):
        try:
            os.chmod(p, stat.S_IWRITE)
            func(p)
        except OSError:
            pass
    try:
        try:
            shutil.rmtree(path, onexc=_fix)  # Python 3.12+
        except TypeError:
            shutil.rmtree(path, onerror=_fix)
    except OSError as e:
        return str(e)
    return f"could not fully delete (files in use?): {path}" if path.exists() else None


def backend_running(host: str = "127.0.0.1", port: int = 8000) -> bool:
    try:
        with socket.create_connection((host, port), timeout=1):
            return True
    except OSError:
        return False


def workspace_dir_is_safe(ws: Path) -> Optional[str]:
    ws = ws.resolve()
    if ws == REPO_ROOT or REPO_ROOT.is_relative_to(ws):
        return "it is the repository folder (or a parent of it)"
    if ws == Path.home().resolve():
        return "it is your home folder"
    if ws == Path(ws.anchor):
        return "it is a drive/filesystem root"
    return None


# ----------------------------------------------------------------------------- plan
class Plan:
    def __init__(self):
        self.db_path: Optional[Path] = None
        self.db_url = ""
        self.tables: Dict[str, int] = {}          # table -> row count
        self.workspaces_dir: Optional[Path] = None
        self.delete_dirs: List[Tuple[Path, str]] = []   # (path, why)
        self.keep_dirs: List[Tuple[Path, str]] = []
        self.projects: List[Tuple[str, str, str]] = []  # (id, name, path)
        self.warnings: List[str] = []


def build_plan(everything: bool, clear_logs: bool) -> Plan:
    plan = Plan()
    plan.db_path, plan.db_url = resolve_db_path()
    if plan.db_path is None:
        plan.warnings.append(f"Unsupported database URL (only SQLite is handled): {plan.db_url}")
        return plan

    ws_setting: Optional[str] = None
    if plan.db_path.is_file():
        conn = sqlite3.connect(str(plan.db_path))
        try:
            names = [r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
            for t in names:
                plan.tables[t] = conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]
            if "projects" in names:
                plan.projects = [(r[0], r[1], r[2]) for r in conn.execute("SELECT id, name, path FROM projects")]
            if "system_settings" in names:
                row = conn.execute("SELECT value FROM system_settings WHERE key='workspaces_dir'").fetchone()
                ws_setting = row[0] if row else None
        except sqlite3.Error as e:
            plan.warnings.append(f"Could not read database: {e}")
        finally:
            conn.close()

    plan.workspaces_dir = Path(ws_setting).resolve() if ws_setting else (REPO_ROOT / "projects").resolve()
    problem = workspace_dir_is_safe(plan.workspaces_dir)
    if problem:
        plan.warnings.append(f"Workspaces directory {plan.workspaces_dir} will NOT be touched: {problem}.")
        ws_ok = False
    else:
        ws_ok = True

    registered = set()
    for _pid, name, path in plan.projects:
        p = Path(path).resolve()
        registered.add(p)
        if not p.exists():
            continue
        if ws_ok and is_inside(p, plan.workspaces_dir):
            plan.delete_dirs.append((p, f"project '{name}'"))
        else:
            plan.keep_dirs.append((p, f"project '{name}' (imported from your own folder - files are kept)"))

    if ws_ok and plan.workspaces_dir.is_dir():
        for child in sorted(plan.workspaces_dir.iterdir()):
            if not child.is_dir() or child.resolve() in registered:
                continue
            if APP_DIR_RE.search(child.name):
                plan.delete_dirs.append((child.resolve(), "leftover project folder (not in database)"))
            else:
                plan.keep_dirs.append((child.resolve(), "unrecognized folder (not created by the app)"))

    if clear_logs:
        logs = (REPO_ROOT / "data" / "logs")
        if logs.is_dir():
            for child in sorted(logs.iterdir()):
                plan.delete_dirs.append((child.resolve(), "log file"))
    return plan


def print_plan(plan: Plan, everything: bool) -> None:
    print("=" * 70)
    print("AI Workstation - environment reset")
    print("=" * 70)
    print(f"Repository : {REPO_ROOT}")
    print(f"Database   : {plan.db_path or plan.db_url}"
          + ("" if plan.db_path and plan.db_path.is_file() else "  (does not exist yet)"))
    print(f"Workspaces : {plan.workspaces_dir}")
    for w in plan.warnings:
        print(f"  ! {w}")

    wipe = [t for t in plan.tables if everything or t not in CONFIG_TABLES]
    keep = [t for t in plan.tables if t not in wipe]
    print("\nDatabase tables to be EMPTIED:")
    if wipe:
        for t in wipe:
            print(f"  - {t:<22} {plan.tables[t]:>6} rows")
    else:
        print("  (none)")
    if keep:
        print("Kept as they are (API keys / settings, because of --keep-keys):")
        for t in keep:
            print(f"  - {t:<22} {plan.tables[t]:>6} rows")
    if everything and plan.db_path and plan.db_path.is_file():
        print("  FULL reset: the database FILE (incl. saved API keys) is deleted and re-created from scratch.")

    print("\nFolders to be DELETED:")
    if plan.delete_dirs:
        for p, why in plan.delete_dirs:
            if p.is_dir():
                files, size = dir_stats(p)
                print(f"  - {p}  [{why}; {files} files, {human(size)}]")
            else:
                print(f"  - {p}  [{why}]")
    else:
        print("  (none)")
    if plan.keep_dirs:
        print("Folders left UNTOUCHED:")
        for p, why in plan.keep_dirs:
            print(f"  - {p}  [{why}]")


# ----------------------------------------------------------------------------- execute
def wipe_database(plan: Plan, everything: bool) -> List[str]:
    notes: List[str] = []
    db = plan.db_path
    assert db is not None
    if everything:
        for suffix in ("", "-wal", "-shm", "-journal"):
            f = Path(str(db) + suffix)
            if f.exists():
                try:
                    f.unlink()
                except OSError as e:
                    raise RuntimeError(f"Cannot delete {f.name}: {e}. Is the backend still running?") from e
        notes.append("database file deleted")
    elif db.is_file():
        conn = sqlite3.connect(str(db), timeout=5)
        try:
            conn.execute("PRAGMA foreign_keys=OFF")
            for t in plan.tables:
                if t not in CONFIG_TABLES:
                    conn.execute(f'DELETE FROM "{t}"')
            conn.commit()
            conn.execute("VACUUM")
        except sqlite3.OperationalError as e:
            raise RuntimeError(f"Database is locked or unreadable ({e}). Stop the backend first.") from e
        finally:
            conn.close()
        notes.append("tables emptied (API-key accounts and settings kept)")

    # (Re)create the schema with the app's own models, if its dependencies are installed.
    sys.path.insert(0, str(REPO_ROOT))
    os.chdir(REPO_ROOT)
    try:
        from backend.database.models import init_db  # type: ignore
        init_db()
        notes.append("schema initialized")
    except Exception as e:  # missing packages etc. - the app creates the schema on next start anyway
        notes.append(f"schema will be created when the backend next starts ({type(e).__name__})")
    return notes


def main() -> int:
    ap = argparse.ArgumentParser(description="Reset the workstation: DB, chats, projects and project files.")
    ap.add_argument("--dry-run", action="store_true", help="show what would happen, change nothing")
    ap.add_argument("--yes", "-y", action="store_true", help="skip the confirmation prompt")
    ap.add_argument("--keep-keys", action="store_true",
                    help="keep saved API-key accounts and settings (default: they are deleted too)")
    ap.add_argument("--everything", action="store_true", help=argparse.SUPPRESS)  # old name, now the default
    ap.add_argument("--logs", action="store_true", help="also clear data/logs")
    ap.add_argument("--force", action="store_true", help="run even if the backend seems to be running")
    args = ap.parse_args()

    os.chdir(REPO_ROOT)
    args.everything = not args.keep_keys  # full reset unless --keep-keys
    plan = build_plan(args.everything, args.logs)
    print_plan(plan, args.everything)

    if plan.db_path is None:
        print("\nNothing done.")
        return 1

    running = backend_running()
    if running:
        print("\n! The backend appears to be running on 127.0.0.1:8000. Close the start.bat window first.")
        if not args.dry_run and not args.force:
            print("  Aborting (use --force to override at your own risk).")
            return 1

    if args.dry_run:
        print("\nDry run - nothing was changed.")
        return 0

    if not args.yes:
        print("\nThis cannot be undone.")
        if input('Type RESET to continue: ').strip() != "RESET":
            print("Cancelled.")
            return 1

    errors: List[str] = []
    for path, why in plan.delete_dirs:
        if not path.exists():
            continue
        if path.is_dir():
            err = rmtree_force(path)
        else:
            try:
                path.unlink()
                err = None
            except OSError as e:
                err = str(e)
        print(f"  {'deleted ' if not err else 'FAILED  '} {path}")
        if err:
            errors.append(err)

    try:
        notes = wipe_database(plan, args.everything)
    except RuntimeError as e:
        print(f"\nERROR: {e}")
        return 2
    for n in notes:
        print(f"  database: {n}")

    print()
    if errors:
        print("Finished with problems (close programs using these folders and run again):")
        for e in errors:
            print(f"  - {e}")
        return 3
    print("Reset complete. Start the app with start.bat"
          + (" and add your API keys again in Settings." if args.everything else "."))
    return 0


if __name__ == "__main__":
    sys.exit(main())

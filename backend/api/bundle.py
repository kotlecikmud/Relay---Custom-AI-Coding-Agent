"""
Workstation bundle: settings + API keys + projects in ONE zip that can be imported on another machine.

Layout of the zip
-----------------
manifest.json                  what is inside (counts, project list, how the keys are protected)
settings.json                  every system setting (agent prompt, Ghidra / REA config, command permissions, ...)
accounts.json                  the API keys of the fallback queue, with their pacing; keys are encrypted with the PASSPHRASE
projects/<nnn>/project.json    one project: metadata, sessions, messages, tasks, memories
projects/<nnn>/files/...       optional: the project's working tree (build / dependency folders left out)

API keys are stored encrypted on every machine with that machine's own SECRET_KEY, so a copy of the database row would be
unreadable elsewhere. The bundle therefore decrypts each key and re-encrypts it with a key derived from the passphrase you
type (PBKDF2-HMAC-SHA256 + Fernet). Importing asks for the passphrase and re-encrypts the key for the new machine.
Without the passphrase the keys cannot be read; the rest of the bundle can still be imported.
"""
from __future__ import annotations

import base64
import json
import logging
import os
import shutil
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session as DBSession
from starlette.background import BackgroundTask

from backend.api.project_io import export_project_payload, import_project_payload
from backend.config.workspace_manager import workspace_manager
from backend.context.project_detector import ProjectDetector
from backend.database.models import Project, ProviderAccount, ProviderSetting, SystemSetting, get_db, get_utc_now
from backend.security.manager import security_manager
from backend.tools.ignore_rules import is_ignored_directory

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api")

BUNDLE_FORMAT = "relay-bundle"
BUNDLE_VERSION = 1
KDF_ITERATIONS = 390_000
MIN_PASSPHRASE = 8
CHECK_TEXT = b"relay-bundle-passphrase-check"

# Settings that describe THIS machine (folders, installs). They are exported, but only applied on import when asked to.
MACHINE_SPECIFIC_SETTINGS = {
    "workspaces_dir", "ghidra_install_dir", "ghidra_java_home", "ghidra_python", "ghidra_projects_dir",
}

MAX_FILE_BYTES = 50 * 1024 * 1024            # one file bigger than this is left out of an export
MAX_TOTAL_BYTES = 2 * 1024 * 1024 * 1024     # total size of files in an export / an import (zip-bomb guard)
MAX_ENTRIES = 200_000


# ----------------------------------------------------------------------------------------------- passphrase crypto
def _derive_fernet(passphrase: str, salt: bytes, iterations: int = KDF_ITERATIONS) -> Fernet:
    kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=iterations)
    return Fernet(base64.urlsafe_b64encode(kdf.derive(passphrase.encode("utf-8"))))


def _decrypt_local_key(token: Optional[str]) -> Optional[str]:
    """The key of an account as plain text, or None when there is none / it cannot be decrypted on this machine."""
    if not token:
        return None
    try:
        return security_manager.decrypt_secret(token) or None
    except Exception:
        return None


# ----------------------------------------------------------------------------------------------- export
class BundleExportRequest(BaseModel):
    passphrase: Optional[str] = None          # required when API keys are included
    include_keys: bool = True
    include_settings: bool = True
    include_projects: bool = True
    project_ids: Optional[List[str]] = None   # None = every project
    include_files: bool = False               # also put the working tree of each project into the zip
    include_git: bool = False                 # with include_files: keep the .git folder (history) too


def _add_project_files(zf: zipfile.ZipFile, root: Path, prefix: str, include_git: bool, budget: Dict[str, int]) -> Dict[str, Any]:
    added, skipped_big, skipped_budget = 0, [], False
    if not root.is_dir():
        return {"files": 0, "skipped_large": [], "truncated": False, "missing_root": True}
    for current, dirs, files in os.walk(root):
        cur = Path(current)
        dirs[:] = sorted(
            d for d in dirs
            if (d == ".git" and include_git) or not is_ignored_directory(d, cur)
        )
        for name in sorted(files):
            fp = cur / name
            try:
                if fp.is_symlink() or not fp.is_file():
                    continue
                size = fp.stat().st_size
            except OSError:
                continue
            rel = fp.relative_to(root).as_posix()
            if size > MAX_FILE_BYTES:
                skipped_big.append(rel)
                continue
            if budget["left"] - size < 0:
                skipped_budget = True
                continue
            try:
                zf.write(fp, f"{prefix}/files/{rel}")
            except (OSError, ValueError):
                continue
            budget["left"] -= size
            added += 1
    return {"files": added, "skipped_large": skipped_big[:50], "truncated": skipped_budget}


@router.post("/settings/bundle/export")
def export_bundle(req: BundleExportRequest, db: DBSession = Depends(get_db)):
    accounts = db.query(ProviderAccount).order_by(ProviderAccount.priority_order.asc(), ProviderAccount.created_at.asc()).all()
    legacy = db.query(ProviderSetting).all()
    has_keys = any(a.encrypted_api_key for a in accounts) or any(p.encrypted_api_key for p in legacy)

    passphrase = (req.passphrase or "").strip()
    if req.include_keys and has_keys and len(passphrase) < MIN_PASSPHRASE:
        raise HTTPException(
            status_code=400,
            detail=f"Choose a passphrase of at least {MIN_PASSPHRASE} characters. It protects the API keys inside the zip, and you "
                   "need it again when you import the bundle on the other machine.",
        )

    salt = os.urandom(16)
    fernet = _derive_fernet(passphrase, salt) if (req.include_keys and has_keys) else None

    tmp = tempfile.NamedTemporaryFile(prefix="relay-bundle-", suffix=".zip", delete=False)
    tmp.close()
    manifest: Dict[str, Any] = {
        "format": BUNDLE_FORMAT,
        "version": BUNDLE_VERSION,
        "created_at": get_utc_now().isoformat(),
        "keys": {"included": False, "count": 0},
        "settings": {"included": False, "count": 0},
        "projects": [],
        "warnings": [],
    }
    try:
        with zipfile.ZipFile(tmp.name, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            # --- API keys / accounts
            account_rows: List[Dict[str, Any]] = []
            key_count = 0
            if req.include_keys:
                for a in accounts:
                    plain = _decrypt_local_key(a.encrypted_api_key)
                    if a.encrypted_api_key and plain is None:
                        manifest["warnings"].append(
                            f"The key of '{a.label}' could not be decrypted on this machine (SECRET_KEY changed?) and was left out.")
                    enc = fernet.encrypt(plain.encode("utf-8")).decode("ascii") if (plain and fernet) else None
                    key_count += 1 if enc else 0
                    account_rows.append({
                        "provider_name": a.provider_name,
                        "label": a.label,
                        "base_url": a.base_url,
                        "default_model": a.default_model,
                        "priority_order": a.priority_order,
                        "enabled": bool(a.enabled),
                        "rate_limit_delay_seconds": a.rate_limit_delay_seconds,
                        "rate_limit_delay_manual": bool(a.rate_limit_delay_manual),
                        "rate_limit_samples": a.rate_limit_samples or [],
                        "rate_limit_probe_seconds": a.rate_limit_probe_seconds,
                        "rate_limit_ok_streak": a.rate_limit_ok_streak or 0,
                        "api_key_enc": enc,
                    })
                legacy_rows = []
                for p in legacy:
                    plain = _decrypt_local_key(p.encrypted_api_key)
                    legacy_rows.append({
                        "provider_name": p.provider_name, "enabled": bool(p.enabled), "base_url": p.base_url,
                        "models": p.models, "default_model": p.default_model, "priority": p.priority,
                        "api_key_enc": fernet.encrypt(plain.encode("utf-8")).decode("ascii") if (plain and fernet) else None,
                    })
                zf.writestr("accounts.json", json.dumps({"accounts": account_rows, "provider_settings": legacy_rows}, indent=2))
                manifest["keys"] = {"included": True, "count": key_count, "accounts": len(account_rows)}
                if fernet:
                    manifest["keys"].update({
                        "encrypted": True,
                        "kdf": {"name": "pbkdf2-sha256", "iterations": KDF_ITERATIONS, "salt": base64.b64encode(salt).decode("ascii")},
                        "check": fernet.encrypt(CHECK_TEXT).decode("ascii"),
                    })
                else:
                    manifest["keys"]["encrypted"] = False

            # --- settings
            if req.include_settings:
                rows = [{"key": s.key, "value": s.value} for s in db.query(SystemSetting).order_by(SystemSetting.key).all()]
                zf.writestr("settings.json", json.dumps({"system_settings": rows, "machine_specific": sorted(MACHINE_SPECIFIC_SETTINGS)}, indent=2))
                manifest["settings"] = {"included": True, "count": len(rows)}

            # --- projects
            if req.include_projects:
                q = db.query(Project).order_by(Project.created_at.asc())
                if req.project_ids is not None:
                    q = q.filter(Project.id.in_(req.project_ids))
                budget = {"left": MAX_TOTAL_BYTES}
                for idx, proj in enumerate(q.all(), start=1):
                    prefix = f"projects/{idx:03d}"
                    payload = export_project_payload(db, proj)
                    zf.writestr(f"{prefix}/project.json", json.dumps(payload, indent=2, default=str))
                    entry: Dict[str, Any] = {
                        "index": idx, "name": proj.name, "project_type": proj.project_type, "original_path": proj.path,
                        "remote_url": proj.remote_url, "sessions": len(payload["sessions"]), "has_files": False, "file_count": 0,
                    }
                    if req.include_files:
                        info = _add_project_files(zf, Path(proj.path), prefix, req.include_git, budget)
                        entry["has_files"] = info["files"] > 0
                        entry["file_count"] = info["files"]
                        if info.get("missing_root"):
                            manifest["warnings"].append(f"Project '{proj.name}': folder {proj.path} does not exist, files not included.")
                        if info["skipped_large"]:
                            manifest["warnings"].append(
                                f"Project '{proj.name}': {len(info['skipped_large'])} file(s) over {MAX_FILE_BYTES // 1024 // 1024} MB left out.")
                        if info["truncated"]:
                            manifest["warnings"].append(f"Project '{proj.name}': the {MAX_TOTAL_BYTES // 1024 // 1024 // 1024} GB size cap was reached; some files are missing.")
                    manifest["projects"].append(entry)

            zf.writestr("manifest.json", json.dumps(manifest, indent=2))
    except Exception:
        try:
            os.unlink(tmp.name)
        except OSError:
            pass
        raise

    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    return FileResponse(
        tmp.name,
        media_type="application/zip",
        filename=f"relay-bundle-{stamp}.zip",
        background=BackgroundTask(lambda: os.path.exists(tmp.name) and os.unlink(tmp.name)),
    )


# ----------------------------------------------------------------------------------------------- import helpers
def _save_upload(upload: UploadFile) -> str:
    tmp = tempfile.NamedTemporaryFile(prefix="relay-import-", suffix=".zip", delete=False)
    try:
        shutil.copyfileobj(upload.file, tmp)
    finally:
        tmp.close()
    return tmp.name


def _read_manifest(zf: zipfile.ZipFile) -> Dict[str, Any]:
    try:
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
    except (KeyError, ValueError):
        raise HTTPException(status_code=400, detail="This is not a Relay bundle (manifest.json is missing or unreadable).")
    if manifest.get("format") != BUNDLE_FORMAT:
        raise HTTPException(status_code=400, detail="This zip is not a Relay bundle.")
    if int(manifest.get("version", 0)) > BUNDLE_VERSION:
        raise HTTPException(status_code=400, detail="This bundle was made by a newer version of Relay. Update this installation first.")
    return manifest


def _bundle_fernet(manifest: Dict[str, Any], passphrase: str) -> Optional[Fernet]:
    """Fernet for the bundle's keys. None when the bundle has no encrypted keys; HTTP 400 on a wrong passphrase."""
    keys = manifest.get("keys") or {}
    if not keys.get("included") or not keys.get("encrypted"):
        return None
    if not passphrase:
        raise HTTPException(status_code=400, detail="This bundle contains API keys; enter the passphrase it was exported with.")
    try:
        kdf = keys["kdf"]
        fernet = _derive_fernet(passphrase, base64.b64decode(kdf["salt"]), int(kdf.get("iterations", KDF_ITERATIONS)))
        if fernet.decrypt(keys["check"].encode("ascii")) != CHECK_TEXT:
            raise InvalidToken()
    except (InvalidToken, KeyError, ValueError):
        raise HTTPException(status_code=400, detail="Wrong passphrase.")
    return fernet


def _safe_extract(zf: zipfile.ZipFile, prefix: str, dest: Path) -> int:
    """Extract `<prefix>/files/*` into dest. Refuses paths that would leave dest and stops at the size caps."""
    dest = dest.resolve()
    dest.mkdir(parents=True, exist_ok=True)
    start = f"{prefix}/files/"
    total, count = 0, 0
    for info in zf.infolist():
        if not info.filename.startswith(start) or info.is_dir():
            continue
        rel = info.filename[len(start):]
        if not rel:
            continue
        total += info.file_size
        count += 1
        if total > MAX_TOTAL_BYTES or count > MAX_ENTRIES:
            raise HTTPException(status_code=400, detail="The bundle's project files are larger than the import limit.")
        target = (dest / rel).resolve()
        try:
            target.relative_to(dest)
        except ValueError:
            raise HTTPException(status_code=400, detail=f"Unsafe path in bundle: {info.filename}")
        target.parent.mkdir(parents=True, exist_ok=True)
        with zf.open(info) as src, open(target, "wb") as out:
            shutil.copyfileobj(src, out)
    return count


def _clean_name(name: str) -> str:
    cleaned = "".join(c for c in (name or "project") if c.isalnum() or c in ("-", "_")).strip()
    return cleaned or "project"


def _accounts_by_identity(db: DBSession) -> List[Dict[str, Any]]:
    return [
        {"acc": a, "plain": _decrypt_local_key(a.encrypted_api_key)}
        for a in db.query(ProviderAccount).all()
    ]


def _import_accounts(db: DBSession, zf: zipfile.ZipFile, fernet: Optional[Fernet], result: Dict[str, Any]) -> None:
    try:
        data = json.loads(zf.read("accounts.json").decode("utf-8"))
    except KeyError:
        return
    existing = _accounts_by_identity(db)
    offset = len(existing)
    added = skipped = with_key = 0
    for row in data.get("accounts", []):
        token = row.get("api_key_enc")
        plain: Optional[str] = None
        if token and fernet:
            try:
                plain = fernet.decrypt(token.encode("ascii")).decode("utf-8")
            except InvalidToken:
                result["warnings"].append(f"The key of '{row.get('label')}' could not be decrypted and was skipped.")
        duplicate = any(
            e["acc"].provider_name == row.get("provider_name") and (
                (plain and e["plain"] == plain)
                or (not plain and not e["plain"] and (e["acc"].base_url or None) == (row.get("base_url") or None)
                    and e["acc"].label == row.get("label"))
            )
            for e in existing
        )
        if duplicate:
            skipped += 1
            continue
        acc = ProviderAccount(
            provider_name=row.get("provider_name", "openai"),
            label=row.get("label") or row.get("provider_name", "Imported key"),
            encrypted_api_key=security_manager.encrypt_secret(plain) if plain else None,
            base_url=row.get("base_url") or None,
            default_model=row.get("default_model") or None,
            priority_order=offset + int(row.get("priority_order") or 0),
            enabled=bool(row.get("enabled", True)),
            status="available",
            rate_limit_delay_seconds=row.get("rate_limit_delay_seconds") if row.get("rate_limit_delay_seconds") is not None else 2.0,
            rate_limit_delay_manual=bool(row.get("rate_limit_delay_manual")),
            rate_limit_samples=row.get("rate_limit_samples") or [],
            rate_limit_probe_seconds=row.get("rate_limit_probe_seconds"),
            rate_limit_ok_streak=int(row.get("rate_limit_ok_streak") or 0),
        )
        db.add(acc)
        existing.append({"acc": acc, "plain": plain})
        added += 1
        with_key += 1 if plain else 0
    # legacy per-provider settings (only fill the ones that do not exist yet)
    for row in data.get("provider_settings", []):
        if db.query(ProviderSetting).filter(ProviderSetting.provider_name == row.get("provider_name")).first():
            continue
        plain = None
        if row.get("api_key_enc") and fernet:
            try:
                plain = fernet.decrypt(row["api_key_enc"].encode("ascii")).decode("utf-8")
            except InvalidToken:
                pass
        db.add(ProviderSetting(
            provider_name=row.get("provider_name"), enabled=bool(row.get("enabled", True)),
            encrypted_api_key=security_manager.encrypt_secret(plain) if plain else None,
            base_url=row.get("base_url"), models=row.get("models") or [], default_model=row.get("default_model"),
            priority=row.get("priority") or 100,
        ))
    result["accounts"] = {"added": added, "already_present": skipped, "with_key": with_key}


def _import_settings(db: DBSession, zf: zipfile.ZipFile, apply_machine_paths: bool, result: Dict[str, Any]) -> None:
    try:
        data = json.loads(zf.read("settings.json").decode("utf-8"))
    except KeyError:
        return
    applied, skipped = 0, []
    for row in data.get("system_settings", []):
        key, value = row.get("key"), row.get("value")
        if not key or value is None:
            continue
        if key in MACHINE_SPECIFIC_SETTINGS and not apply_machine_paths:
            skipped.append(key)
            continue
        rec = db.query(SystemSetting).filter(SystemSetting.key == key).first()
        if rec:
            rec.value = value
        else:
            db.add(SystemSetting(key=key, value=value))
        applied += 1
    result["settings"] = {"applied": applied, "skipped_machine_specific": skipped}


def _import_projects(db: DBSession, zf: zipfile.ZipFile, manifest: Dict[str, Any], wanted: Optional[List[int]],
                     path_map: Dict[int, str], result: Dict[str, Any], background: BackgroundTasks) -> None:
    from backend.api.routes import _index_project_in_background     # lazy: routes imports this package's siblings
    workspaces = workspace_manager.get_workspaces_dir(db)
    projects_out: List[Dict[str, Any]] = []
    existing_paths = {(p.name, str(Path(p.path).resolve())) for p in db.query(Project).all() if p.path}
    for entry in manifest.get("projects", []):
        idx = int(entry["index"])
        if wanted is not None and idx not in wanted:
            continue
        prefix = f"projects/{idx:03d}"
        try:
            payload = json.loads(zf.read(f"{prefix}/project.json").decode("utf-8"))
        except KeyError:
            result["warnings"].append(f"Project #{idx} ('{entry.get('name')}') has no data in the bundle; skipped.")
            continue
        name = entry.get("name") or (payload.get("project") or {}).get("name") or f"project-{idx}"
        original = entry.get("original_path") or ""
        needs_root = False
        restored = 0

        if idx in path_map and path_map[idx].strip():
            dest = Path(path_map[idx].strip()).expanduser()
            if not dest.is_absolute():
                raise HTTPException(status_code=400, detail=f"Root directory for '{name}' must be an absolute path.")
            dest.mkdir(parents=True, exist_ok=True)
            if entry.get("has_files"):
                restored = _safe_extract(zf, prefix, dest)
        elif entry.get("has_files"):
            dest = workspaces / f"{_clean_name(name)}_{os.urandom(4).hex()}"
            restored = _safe_extract(zf, prefix, dest)
        elif original and Path(original).is_dir():
            dest = Path(original)                    # same layout on this machine: re-attach to the existing folder
        else:
            dest = workspaces / f"{_clean_name(name)}_{os.urandom(4).hex()}"
            dest.mkdir(parents=True, exist_ok=True)  # placeholder: the real folder is chosen later (Change root directory)
            needs_root = True

        dest = dest.resolve()
        if (name, str(dest)) in existing_paths:
            projects_out.append({"name": name, "status": "already_present", "path": str(dest)})
            continue
        inspection = ProjectDetector.inspect_directory(dest)
        proj = import_project_payload(db, payload, dest, name=name, inspection=inspection)
        db.flush()
        existing_paths.add((name, str(dest)))
        background.add_task(_index_project_in_background, proj.id, proj.path)
        projects_out.append({
            "id": proj.id, "name": name, "status": "imported", "path": str(dest),
            "files_restored": restored, "needs_root": needs_root,
            "remote_url": proj.remote_url, "original_path": original,
        })
    result["projects"] = projects_out


# ----------------------------------------------------------------------------------------------- import endpoints
@router.post("/settings/bundle/inspect")
def inspect_bundle(file: UploadFile = File(...), passphrase: str = Form("")):
    """Look into a bundle without changing anything: what it holds, and whether the passphrase is right."""
    path = _save_upload(file)
    try:
        try:
            zf = zipfile.ZipFile(path)
        except zipfile.BadZipFile:
            raise HTTPException(status_code=400, detail="This file is not a valid zip archive.")
        with zf:
            manifest = _read_manifest(zf)
            keys = manifest.get("keys") or {}
            passphrase_ok: Optional[bool] = None
            if keys.get("included") and keys.get("encrypted") and passphrase:
                try:
                    _bundle_fernet(manifest, passphrase)
                    passphrase_ok = True
                except HTTPException:
                    passphrase_ok = False
            return {
                "created_at": manifest.get("created_at"),
                "version": manifest.get("version"),
                "keys": {"included": bool(keys.get("included")), "count": keys.get("count", 0),
                         "needs_passphrase": bool(keys.get("included") and keys.get("encrypted"))},
                "settings": manifest.get("settings") or {},
                "projects": manifest.get("projects") or [],
                "warnings": manifest.get("warnings") or [],
                "passphrase_ok": passphrase_ok,
            }
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


@router.post("/settings/bundle/import")
def import_bundle(
    background: BackgroundTasks,
    file: UploadFile = File(...),
    passphrase: str = Form(""),
    import_keys: bool = Form(True),
    import_settings: bool = Form(True),
    import_projects: bool = Form(True),
    apply_machine_paths: bool = Form(False),
    project_indexes: str = Form(""),          # comma-separated project numbers from the manifest; empty = all
    project_paths: str = Form(""),            # JSON {"<index>": "<absolute folder>"} to choose a root per project
    db: DBSession = Depends(get_db),
):
    path = _save_upload(file)
    try:
        try:
            zf = zipfile.ZipFile(path)
        except zipfile.BadZipFile:
            raise HTTPException(status_code=400, detail="This file is not a valid zip archive.")
        with zf:
            manifest = _read_manifest(zf)
            wanted: Optional[List[int]] = None
            if project_indexes.strip():
                try:
                    wanted = [int(x) for x in project_indexes.split(",") if x.strip()]
                except ValueError:
                    raise HTTPException(status_code=400, detail="project_indexes must be numbers separated by commas.")
            try:
                path_map = {int(k): str(v) for k, v in (json.loads(project_paths) if project_paths.strip() else {}).items()}
            except (ValueError, AttributeError):
                raise HTTPException(status_code=400, detail="project_paths must be a JSON object.")

            fernet = _bundle_fernet(manifest, passphrase) if (import_keys and (manifest.get("keys") or {}).get("included")) else None
            result: Dict[str, Any] = {"status": "ok", "warnings": list(manifest.get("warnings") or [])}
            try:
                if import_keys and (manifest.get("keys") or {}).get("included"):
                    _import_accounts(db, zf, fernet, result)
                if import_settings and (manifest.get("settings") or {}).get("included"):
                    _import_settings(db, zf, apply_machine_paths, result)
                if import_projects and manifest.get("projects"):
                    _import_projects(db, zf, manifest, wanted, path_map, result, background)
                db.commit()
            except Exception:
                db.rollback()
                raise
            return result
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass

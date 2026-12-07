"""Git-free update channel: for installations that were NOT cloned with git (a ZIP downloaded from the `release` branch).

Every release carries `update-manifest.json` with the SHA-256 of every file. A ZIP of the release branch therefore knows
exactly which files belong to the installed version, and that is all this channel needs:

    installed manifest (in the install folder)  = the baseline: which files are "ours" and what they looked like
    new manifest       (inside the downloaded ZIP) = the target
    plan = files to write / files to delete / conflicts (files the user changed)

Only files listed in a manifest are ever touched. `.env`, `data/`, the virtual environment, `node_modules`, project
workspaces and everything else the user has are never written, deleted or even looked at.

Safety net, mirroring the git channel:
    * the ZIP is verified against its manifest twice (when it is downloaded and again right before it is applied),
    * a user-modified file blocks the update (nothing is changed) instead of being overwritten,
    * before the first file changes, the configuration AND every file that is about to be replaced or deleted are
      copied to the backup folder; a journal marks the apply as "in progress" so a crash half-way is rolled back on
      the next start,
    * every file is replaced atomically (write next to it, then os.replace).

Standard library only (the supervisor imports this before the backend's dependencies are guaranteed to work).
"""
from __future__ import annotations

import json
import os
import shutil
import stat
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Set

from . import manifest as mf
from . import version as ver
from .config import UpdateConfig
from .errors import UpdateError
from .gitops import GENERATED_FILES
from .state import read_json, write_json

MAX_FILES = 20000
MAX_TOTAL_BYTES = 400 * 1024 * 1024
CODE_DIR = "code"            # inside a backup folder: the files that the update replaced / deleted
CODE_INDEX = "code.json"     # what was replaced / deleted / created, so a rollback knows what to undo
JOURNAL = "archive-apply.json"


# --------------------------------------------------------------------------------------------- helpers
def _sha256_file(path: Path) -> Optional[str]:
    try:
        return mf.sha256_bytes(path.read_bytes())
    except OSError:
        return None


def release_dir(cfg: UpdateConfig) -> Path:
    return cfg.state_dir / "release"


def release_zip_path(cfg: UpdateConfig, sha: str) -> Path:
    return release_dir(cfg) / f"{sha}.zip"


def clear_downloads(cfg: UpdateConfig) -> None:
    shutil.rmtree(release_dir(cfg), ignore_errors=True)


def journal_path(cfg: UpdateConfig) -> Path:
    return cfg.state_dir / JOURNAL


# --------------------------------------------------------------------------------------------- the installed baseline
def installed_manifest(root: Path) -> Dict:
    """The manifest that came with the installed release. Raises UpdateError("not_release") when there is none.

    A copy of the `dev` branch, or a ZIP that was edited into something else, has no (valid) manifest: such an
    installation has no baseline, so it cannot tell its own files from the user's and must not update itself.
    """
    path = Path(root) / mf.MANIFEST_NAME
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
        files = manifest["files"]
        version = manifest["version"]
    except (OSError, ValueError, KeyError):
        raise UpdateError("not_release", f"{mf.MANIFEST_NAME} is missing: this is not a release copy")
    if manifest.get("schema") != mf.SCHEMA or manifest.get("app") != "relay" or not isinstance(files, dict):
        raise UpdateError("not_release", f"{mf.MANIFEST_NAME} is not a valid Relay manifest")
    if version != ver.read_version(root):
        raise UpdateError("not_release", "The manifest does not belong to the installed VERSION")
    return manifest


def local_changes(root: Path, manifest: Optional[Dict] = None) -> List[str]:
    """Files of the installed release that the user modified (generated files and missing files do not count)."""
    manifest = manifest or installed_manifest(root)
    changed: List[str] = []
    for rel, digest in sorted(manifest["files"].items()):
        if rel in GENERATED_FILES:
            continue
        actual = _sha256_file(Path(root) / rel)
        if actual is not None and actual != digest:
            changed.append(rel)
    return changed


# --------------------------------------------------------------------------------------------- reading the ZIP
@dataclass
class ReleaseArchive:
    files: Dict[str, bytes] = field(default_factory=dict)       # relative posix path -> bytes (manifest included)
    executable: Set[str] = field(default_factory=set)            # paths that had the executable bit in the ZIP


def read_release_zip(path: Path) -> ReleaseArchive:
    """Safely unpack a release ZIP into memory. Rejects symlinks, unsafe or duplicate paths and oversized archives."""
    try:
        zf = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError) as exc:
        raise UpdateError("archive_invalid", f"The downloaded release is not a valid ZIP file: {exc}")
    with zf:
        infos = [i for i in zf.infolist() if not i.is_dir()]
        if not infos:
            raise UpdateError("archive_invalid", "The release ZIP is empty")
        if len(infos) > MAX_FILES or sum(i.file_size for i in infos) > MAX_TOTAL_BYTES:
            raise UpdateError("archive_invalid", "The release ZIP is larger than the allowed size")

        names = [i.filename for i in infos]
        # GitHub wraps everything in one top folder ("owner-repo-<sha>/", "repo-release/"); the manifest tells where the root is.
        prefix = ""
        if mf.MANIFEST_NAME not in names:
            tops = {n.split("/", 1)[0] for n in names if "/" in n}
            if len(tops) == 1 and all("/" in n for n in names):
                prefix = tops.pop() + "/"
        out = ReleaseArchive()
        for info in infos:
            mode = (info.external_attr >> 16) & 0o170000
            if mode == stat.S_IFLNK:
                raise UpdateError("unsafe_tree", f"Release contains a symbolic link ({info.filename}); refusing")
            rel = info.filename[len(prefix):] if prefix and info.filename.startswith(prefix) else info.filename
            if not rel or (prefix and not info.filename.startswith(prefix)) or not mf._safe_path(rel):
                raise UpdateError("unsafe_tree", f"Release contains an unsafe path: {info.filename}")
            if rel in out.files:
                raise UpdateError("unsafe_tree", f"Release contains the path twice: {rel}")
            try:
                out.files[rel] = zf.read(info)
            except (zipfile.BadZipFile, RuntimeError, OSError, EOFError) as exc:
                raise UpdateError("archive_invalid", f"Could not read {rel} from the release ZIP: {exc}")
            if (info.external_attr >> 16) & 0o111:
                out.executable.add(rel)
    return out


# --------------------------------------------------------------------------------------------- the plan
@dataclass
class Plan:
    write: List[str] = field(default_factory=list)       # new or changed files (the manifest itself is written last, separately)
    delete: List[str] = field(default_factory=list)      # files of the old release that the new one no longer has
    conflicts: List[str] = field(default_factory=list)   # files the user changed that the update would overwrite / delete


def make_plan(root: Path, old_manifest: Dict, new_manifest: Dict) -> Plan:
    root = Path(root)
    old, new = old_manifest["files"], new_manifest["files"]
    plan = Plan()
    for rel, digest in sorted(new.items()):
        actual = _sha256_file(root / rel)
        if actual == digest:
            continue                                                   # already identical
        if actual is not None and rel not in GENERATED_FILES and actual != old.get(rel):
            plan.conflicts.append(rel)                                 # modified by the user, or a foreign file in the way
        else:
            plan.write.append(rel)
    for rel, digest in sorted(old.items()):
        if rel in new:
            continue
        actual = _sha256_file(root / rel)
        if actual is None:
            continue
        if rel not in GENERATED_FILES and actual != digest:
            plan.conflicts.append(rel)
        else:
            plan.delete.append(rel)
    return plan


# --------------------------------------------------------------------------------------------- code backup / restore
def backup_code(backup_dir: Path, root: Path, plan: Plan) -> None:
    """Copy every file the update is about to replace or delete, and remember which files it will create."""
    root, base = Path(root), Path(backup_dir) / CODE_DIR
    replaced, created = [], []
    for rel in plan.write + [mf.MANIFEST_NAME]:
        src = root / rel
        if src.is_file():
            replaced.append(rel)
        else:
            created.append(rel)
    deleted = list(plan.delete)
    for rel in replaced + deleted:
        dst = base / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(root / rel, dst)
    write_json(Path(backup_dir) / CODE_INDEX, {"replaced": replaced, "deleted": deleted, "created": created})


def restore_code(backup_dir: Path, root: Path) -> List[str]:
    """Undo an apply: put replaced and deleted files back, remove files that were created. Idempotent, best effort per file."""
    root, base = Path(root), Path(backup_dir) / CODE_DIR
    index = read_json(Path(backup_dir) / CODE_INDEX)
    if not isinstance(index, dict):
        return []
    restored: List[str] = []
    for rel in list(index.get("replaced", [])) + list(index.get("deleted", [])):
        src = base / rel
        if src.is_file():
            dst = root / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            _atomic_copy(src, dst)
            restored.append(rel)
    for rel in index.get("created", []):
        target = root / rel
        try:
            target.unlink()
        except OSError:
            continue
        _prune_empty_dirs(target.parent, root)
    return restored


# --------------------------------------------------------------------------------------------- writing files
def _atomic_write(dest: Path, data: bytes, executable: bool = False) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".relay-new-{dest.name}")
    try:
        tmp.write_bytes(data)
        if executable and os.name != "nt":
            tmp.chmod(tmp.stat().st_mode | 0o111)
        elif dest.exists() and os.name != "nt":
            shutil.copymode(dest, tmp)
        os.replace(tmp, dest)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def _atomic_copy(src: Path, dest: Path) -> None:
    tmp = dest.with_name(f".relay-restore-{dest.name}")
    try:
        shutil.copy2(src, tmp)
        os.replace(tmp, dest)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def _prune_empty_dirs(directory: Path, root: Path) -> None:
    root = Path(root).resolve()
    directory = Path(directory)
    while directory.resolve() != root and root in directory.resolve().parents:
        try:
            directory.rmdir()
        except OSError:
            return
        directory = directory.parent


def apply_plan(root: Path, plan: Plan, archive: ReleaseArchive) -> None:
    """Write the new files, delete the removed ones, and write the manifest LAST (it marks the new version as installed)."""
    root = Path(root)
    for rel in plan.write:
        _atomic_write(root / rel, archive.files[rel], rel in archive.executable)
    for rel in plan.delete:
        target = root / rel
        try:
            target.unlink()
        except FileNotFoundError:
            pass
        _prune_empty_dirs(target.parent, root)
    _atomic_write(root / mf.MANIFEST_NAME, archive.files[mf.MANIFEST_NAME])


# --------------------------------------------------------------------------------------------- journal (crash recovery)
def write_journal(cfg: UpdateConfig, backup_dir: Path, from_version: str, to_version: str) -> None:
    write_json(journal_path(cfg), {"backup": Path(backup_dir).name, "from_version": from_version, "to_version": to_version})


def read_journal(cfg: UpdateConfig) -> Optional[Dict]:
    data = read_json(journal_path(cfg))
    return data if isinstance(data, dict) and data.get("backup") else None


def clear_journal(cfg: UpdateConfig) -> None:
    try:
        journal_path(cfg).unlink()
    except OSError:
        pass

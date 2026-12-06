"""
Workspace-scoped file handling for 3D projects: path validation, backups, soft delete (trash) and the metadata sidecar.

Everything the 3D tools write lives either next to the project file the agent asked for, or under `<workspace>/.relay3d/`
(previews, trash, scratch). `.relay3d` is ignored by the repository scanner (backend/tools/ignore_rules.py).
"""
from __future__ import annotations

import json
import re
import shutil
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from backend.security.manager import security_manager

STATE_DIR = ".relay3d"
PROJECT_EXTENSIONS = {"blender": ".blend", "solidcraft": ".sc"}
# What delete_3d_project may remove at all: project files and the exchange formats the tools themselves export.
DELETABLE_EXTENSIONS = {".blend", ".sc", ".stl", ".step", ".stp", ".glb", ".obj", ".fbx", ".3mf", ".iges", ".igs", ".urdf"}
EXPORT_FORMATS = {
    # extension -> engines that can write it (SolidCraft `export` formats are step, stp, iges, igs, 3mf, 3mf-tagged, stl, stla, obj, glb, urdf)
    "stl": ("blender", "solidcraft"), "obj": ("blender", "solidcraft"), "glb": ("blender", "solidcraft"), "3mf": ("solidcraft",),
    "step": ("solidcraft",), "stp": ("solidcraft",), "iges": ("solidcraft",), "igs": ("solidcraft",), "fbx": ("blender",),
}
MANIFEST_SUFFIX = ".3d.json"
MAX_SCRIPT_CHARS = 200_000


class FileOpsError(ValueError):
    """Message is written for the model."""


def engine_for_path(path: str) -> Optional[str]:
    ext = Path(path).suffix.lower()
    return next((e for e, x in PROJECT_EXTENSIONS.items() if x == ext), None)


def resolve_project_path(workspace: Path, filepath: str, engine: Optional[str] = None, must_exist: bool = False,
                         allowed: Optional[set] = None) -> Path:
    """Absolute path of a project file inside the workspace. Adds the engine's extension when missing.
    Raises FileOpsError for anything outside the workspace, inside .git / .relay3d, or with a foreign extension."""
    raw = (filepath or "").strip().strip('"').strip("'")
    if not raw:
        raise FileOpsError("filepath is required, e.g. 'models/bracket.sc' or 'models/vase.blend'.")
    if "\0" in raw:
        raise FileOpsError("filepath contains a NUL byte.")
    ext_wanted = PROJECT_EXTENSIONS.get(engine or "")
    suffix = Path(raw).suffix.lower()
    if ext_wanted and not suffix:
        raw += ext_wanted
        suffix = ext_wanted
    exts = allowed if allowed is not None else ({ext_wanted} if ext_wanted else set(DELETABLE_EXTENSIONS))
    if suffix not in exts:
        raise FileOpsError(f"'{filepath}' has extension '{suffix or '(none)'}'; expected one of {', '.join(sorted(exts))}.")
    try:
        target = security_manager.validate_workspace_path(workspace, raw)      # the same jail every other Relay file tool uses
    except PermissionError as exc:
        raise FileOpsError(str(exc))
    rel = target.relative_to(Path(workspace).resolve())
    if rel.parts and rel.parts[0] in (".git", STATE_DIR):
        raise FileOpsError(f"'{rel.as_posix()}' is inside {rel.parts[0]}, which 3D projects must not use. Put it in a normal folder such as models/.")
    if must_exist and not target.is_file():
        raise FileOpsError(f"3D project not found: {rel.as_posix()}. Use cad3d_list to see the existing ones.")
    return target


def rel(workspace: Path, p: Path) -> str:
    try:
        return p.resolve().relative_to(Path(workspace).resolve()).as_posix()
    except ValueError:
        return str(p)


def state_dir(workspace: Path, *parts: str) -> Path:
    d = Path(workspace).resolve().joinpath(STATE_DIR, *parts)
    d.mkdir(parents=True, exist_ok=True)
    return d


def _slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", text).strip("_")[:60] or "project"


def preview_path(workspace: Path, project: Path, label: str = "iso") -> Path:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    return state_dir(workspace, "previews") / f"{_slug(project.stem)}-{_slug(label)}-{stamp}.png"


def prune_previews(workspace: Path, project: Path, keep: int = 6) -> None:
    d = Path(workspace).resolve() / STATE_DIR / "previews"
    if not d.is_dir():
        return
    mine = sorted(d.glob(f"{_slug(project.stem)}-*.png"), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in mine[keep:]:
        try:
            old.unlink()
        except OSError:
            pass


def export_path(project: Path, fmt: str) -> Path:
    return project.with_suffix("." + fmt.lower().lstrip("."))


def clean_formats(formats: Any, engine: str, default: List[str]) -> List[str]:
    """Normalise export_formats; unknown / unsupported-by-engine formats raise a helpful error."""
    if formats in (None, ""):
        formats = default
    if isinstance(formats, str):
        formats = [f for f in re.split(r"[,\s;]+", formats) if f]
    out: List[str] = []
    for f in formats or []:
        f = str(f).lower().lstrip(".")
        if f not in EXPORT_FORMATS:
            raise FileOpsError(f"Unknown export format '{f}'. Known: {', '.join(sorted(EXPORT_FORMATS))}.")
        if engine not in EXPORT_FORMATS[f]:
            raise FileOpsError(f"{engine} cannot export '{f}' (it can be written by: {', '.join(EXPORT_FORMATS[f])}).")
        if f not in out:
            out.append(f)
    return out


# ------------------------------------------------------------------------------------------------ backup / trash
def backup(project: Path) -> Optional[Path]:
    """`<name>.bak` next to the project (one level, overwritten each time: the previous version)."""
    if not project.is_file():
        return None
    bak = project.with_name(project.name + ".bak")
    shutil.copy2(project, bak)
    return bak


def restore_backup(project: Path) -> bool:
    bak = project.with_name(project.name + ".bak")
    if bak.is_file():
        shutil.copy2(bak, project)
        return True
    return False


def related_files(project: Path, include_exports: bool, extra: Optional[List[str]] = None) -> List[Path]:
    """Files that belong to a project: backup, Blender's own .blend1, the sidecar, and (optionally) same-stem exports and listed exports."""
    out: List[Path] = [project]
    for name in (project.name + ".bak", project.name + "1", project.stem + MANIFEST_SUFFIX):
        p = project.with_name(name)
        if p.is_file():
            out.append(p)
    if include_exports:
        for ext in DELETABLE_EXTENSIONS - set(PROJECT_EXTENSIONS.values()):
            p = project.with_suffix(ext)
            if p.is_file():
                out.append(p)
        for e in extra or []:
            p = (project.parent / e).resolve() if not Path(e).is_absolute() else Path(e)
            if p.is_file() and p.suffix.lower() in DELETABLE_EXTENSIONS and p not in out and p.parent == project.parent.resolve():
                out.append(p)
    return out


def move_to_trash(workspace: Path, files: List[Path]) -> Dict[str, Any]:
    """Soft delete: the files go to .relay3d/trash/<timestamp>/ keeping their relative paths, so a mistake can be undone."""
    ws = Path(workspace).resolve()
    bucket = state_dir(ws, "trash", time.strftime("%Y%m%d-%H%M%S"))
    moved: List[Dict[str, str]] = []
    for f in files:
        r = f.resolve().relative_to(ws)
        dest = bucket / r
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(f), str(dest))
        moved.append({"from": r.as_posix(), "to": rel(ws, dest)})
    return {"trash_folder": rel(ws, bucket), "moved": moved}


# ------------------------------------------------------------------------------------------------ sidecar manifest
def manifest_path(project: Path) -> Path:
    return project.with_name(project.stem + MANIFEST_SUFFIX)


def write_manifest(project: Path, data: Dict[str, Any]) -> Path:
    """`<name>.3d.json`: what the repository scanner / project detector shows for a binary project file (objects, parameters, bbox, exports)."""
    old = read_manifest(project) or {}
    merged = {**old, **{k: v for k, v in data.items() if v is not None}}
    merged["updated"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    p = manifest_path(project)
    p.write_text(json.dumps(merged, indent=2, default=str), encoding="utf-8")
    return p


def read_manifest(project: Path) -> Optional[Dict[str, Any]]:
    p = manifest_path(project)
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else None
    except (OSError, ValueError):
        return None


def list_projects(workspace: Path, limit: int = 200) -> List[Dict[str, Any]]:
    from backend.tools.ignore_rules import is_ignored_directory
    import os
    ws = Path(workspace).resolve()
    out: List[Dict[str, Any]] = []
    for root, dirs, names in os.walk(ws):
        dirs[:] = [d for d in dirs if not is_ignored_directory(d, Path(root))]
        for n in sorted(names):
            ext = Path(n).suffix.lower()
            if ext in (".blend", ".sc"):
                p = Path(root) / n
                m = read_manifest(p) or {}
                out.append({"path": rel(ws, p), "engine": engine_for_path(n), "bytes": p.stat().st_size,
                            "objects": m.get("object_count"), "bbox_mm": m.get("bbox_mm") or m.get("bbox"),
                            "exports": m.get("exports"), "updated": m.get("updated")})
                if len(out) >= limit:
                    return out
    return out

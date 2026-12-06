"""
Cheap, binary-safe descriptions of 3D files for the repository map and the project detector.

Nothing here decodes a model file as text or starts Blender / SolidCraft. It reads at most a few KB of header and, when present, the
`<name>.3d.json` sidecar that the 3D tools write after every create / modify (objects, parameters, bounding box, exports).
Anything we cannot know without the real application is simply not reported - there is no guessing about internal formats.
"""
from __future__ import annotations

import gzip
import io
import json
import re
import struct
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional

MODEL_EXTENSIONS = {
    ".blend": "Blender scene", ".sc": "SolidCraft design", ".step": "STEP CAD file", ".stp": "STEP CAD file", ".stl": "STL mesh",
    ".glb": "glTF binary", ".obj": "OBJ mesh", ".fbx": "FBX scene", ".3mf": "3MF model", ".iges": "IGES CAD file", ".igs": "IGES CAD file",
}
MANIFEST_SUFFIX = ".3d.json"
_ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"


def _read(path: Path, n: int) -> bytes:
    try:
        with open(path, "rb") as fh:
            return fh.read(n)
    except OSError:
        return b""


def blender_header(head: bytes) -> Optional[str]:
    """'4.2' from 'BLENDER-v402' (legacy, 3 digits) or 'BLENDER17-01v0500' (Blender 5 header, 4 digits); handles gzip / zstd compressed files."""
    if head[:2] == b"\x1f\x8b":
        try:
            head = gzip.GzipFile(fileobj=io.BytesIO(head)).read(24)
        except Exception:
            return "compressed"
    elif head[:4] == _ZSTD_MAGIC:
        return "compressed"
    if not head.startswith(b"BLENDER"):
        return None
    m = re.search(rb"v(\d{3,4})", head[:24])
    if not m:
        return "unknown version"
    digits = m.group(1).decode()
    return f"{int(digits[0])}.{int(digits[1:])}" if len(digits) == 3 else f"{int(digits[:2])}.{int(digits[2:])}"


def _human(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024.0
    return f"{n} B"


def manifest_for(path: Path) -> Optional[Dict[str, Any]]:
    m = path.with_name(path.stem + MANIFEST_SUFFIX)
    try:
        return json.loads(m.read_text(encoding="utf-8")) if m.is_file() and m.stat().st_size < 512_000 else None
    except (OSError, ValueError):
        return None


def describe_model_file(path: Path) -> List[str]:
    """Short facts (strings) about one 3D file; never raises."""
    ext = path.suffix.lower()
    try:
        size = path.stat().st_size
    except OSError:
        return []
    facts: List[str] = [f"{MODEL_EXTENSIONS.get(ext, '3D file')}, {_human(size)}"]
    head = _read(path, 512)
    if ext == ".blend":
        v = blender_header(head)
        facts[0] = f"Blender scene{' (v' + v + ')' if v else ' (header not recognised)'}, {_human(size)}"
    elif ext == ".stl":
        if head[:5].lower() == b"solid" and b"facet" in head[:300].lower():
            facts.append("ASCII STL")
        elif len(head) >= 84:
            tri = struct.unpack("<I", head[80:84])[0]
            if 84 + 50 * tri == size:
                facts.append(f"binary STL, {tri} triangles")
    elif ext == ".glb" and head[:4] == b"glTF":
        facts.append(f"glTF v{struct.unpack('<I', head[4:8])[0]}" if len(head) >= 8 else "glTF")
    elif ext in (".step", ".stp") and b"ISO-10303" in head[:64]:
        facts.append("ISO-10303-21 text")
    elif ext == ".sc":
        kind = "zip container" if zipfile.is_zipfile(path) else "JSON" if head.lstrip()[:1] == b"{" else None
        if kind:
            facts.append(kind)
    m = manifest_for(path) if ext in (".blend", ".sc") else None
    if m:
        if m.get("object_count") is not None:
            facts.append(f"{m['object_count']} {'bodies' if m.get('engine') == 'solidcraft' else 'objects'}")
        bb = m.get("bbox_mm")
        if isinstance(bb, dict) and isinstance(bb.get("size"), list) and len(bb["size"]) == 3:
            facts.append("bbox " + " x ".join(f"{v:g}" for v in bb["size"]) + " mm")
        params = m.get("parameters")
        if isinstance(params, (dict, list)) and params:
            names = list(params.keys()) if isinstance(params, dict) else [p.get("name") for p in params if isinstance(p, dict)]
            facts.append("parameters: " + ", ".join(str(n) for n in names[:8] if n))
        if m.get("exports"):
            facts.append("exports: " + ", ".join(str(e.get("format")) for e in m["exports"] if isinstance(e, dict)))
        if m.get("status") == "needs_attention":
            facts.append("last build needs attention")
    return facts

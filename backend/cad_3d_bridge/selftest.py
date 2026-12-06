"""'Test connection' for Settings -> 3D Modeling: really starts the engine and does one tiny job, then cleans up."""
from __future__ import annotations

import shutil
import tempfile
import time
from pathlib import Path
from typing import Any, Dict

from backend.cad_3d_bridge.manager import Cad3DConfig, Cad3DError, find_blender, find_solidcraft, resolve_blender_mode

CUBE = "import bpy\nbpy.ops.mesh.primitive_cube_add(size=1)\nbpy.context.active_object.name = 'RelayTestCube'\n"


def test_engine(cfg: Cad3DConfig, engine: str) -> Dict[str, Any]:
    started = time.monotonic()
    scratch = Path(tempfile.mkdtemp(prefix="relay3d-test-"))
    try:
        if engine == "solidcraft":
            from backend.cad_3d_bridge.solidcraft_driver import SolidCraftDriver
            if not find_solidcraft(cfg.solidcraft_path):
                return {"engine": engine, "ok": False, "detail": "solidcraft-cli not found"}
            drv = SolidCraftDriver(scratch, cfg)
            try:
                drv._ensure()
                tools = sorted(drv._tools)
                return {"engine": engine, "ok": True, "mode": cfg.solidcraft_mode, "version": drv.version, "tools": len(tools),
                        "detail": f"MCP server started ({len(tools)} tools{', version ' + drv.version if drv.version else ''}).",
                        "seconds": round(time.monotonic() - started, 1)}
            finally:
                drv.stop()
        if engine == "blender":
            from backend.cad_3d_bridge.blender_driver import BlenderDriver
            drv = BlenderDriver(scratch, cfg)
            mode = resolve_blender_mode(cfg)
            if mode == "headless" and not find_blender(cfg.blender_path):
                return {"engine": engine, "ok": False, "detail": "Blender executable not found"}
            try:
                if mode == "live":
                    drv._ensure_live()
                    return {"engine": engine, "ok": True, "mode": "live", "tools": len(drv._tools),
                            "detail": f"Connected to the Blender add-on through MCP ({len(drv._tools)} tools).", "seconds": round(time.monotonic() - started, 1)}
                target = scratch / "test.blend"
                out = drv._run_headless({"op": "create", "project": str(target), "script": CUBE, "view": "iso", "preview_path": "", "exports": []})
                ok = bool(out.get("ok")) and target.is_file()
                return {"engine": engine, "ok": ok, "mode": "headless", "blender": out.get("blender"),
                        "detail": (f"Headless Blender {out.get('blender')} built and saved a test scene." if ok else str(out.get("error"))[:400]),
                        "seconds": round(time.monotonic() - started, 1)}
            finally:
                drv.stop()
        raise Cad3DError("engine must be 'blender' or 'solidcraft'")
    except Cad3DError as exc:
        return {"engine": engine, "ok": False, "detail": str(exc)[:600], "seconds": round(time.monotonic() - started, 1)}
    finally:
        shutil.rmtree(scratch, ignore_errors=True)

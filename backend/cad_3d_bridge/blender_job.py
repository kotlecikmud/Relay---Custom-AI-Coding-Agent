"""
Runs INSIDE Blender. Not imported by Relay - it is executed by Blender:

    headless:  blender --background --factory-startup --python-exit-code 1 --python blender_job.py -- --relay3d-job job.json
    live:      the part of this file above the "headless-only" marker is sent through the MCP tool `execute_blender_code` in three calls:
               prepare -> the agent's own script (sent as it is, so the add-on's safe mode can validate it) -> finish

One job = (create | modify | inspect) a .blend:
    create   empty scene -> agent script -> save -> exports -> summary -> preview render
    modify   open the .blend -> agent script -> save -> exports -> summary -> preview render
    inspect  open the .blend -> summary -> preview render (nothing is saved)

The result is a plain dict: written to job["result_path"] (headless) or printed after SENTINEL (live; no file I/O, so the add-on's safe mode
accepts it). Keep this file free of Relay imports and of Blender-version-specific operator names without a fallback.
"""
import json
import math
import sys
import traceback

import bpy
import bmesh
import mathutils
from mathutils import Euler, Matrix, Vector

SENTINEL = "@@RELAY3D_RESULT@@"
GEOMETRY_TYPES = ("MESH", "CURVE", "SURFACE", "FONT", "META")
VIEW_DIRS = {
    "iso": (1.0, -1.0, 0.82), "three_quarter": (1.0, -1.0, 0.6), "front": (0.0, -1.0, 0.0), "back": (0.0, 1.0, 0.0),
    "right": (1.0, 0.0, 0.0), "left": (-1.0, 0.0, 0.0), "top": (0.0, 0.0, 1.0), "bottom": (0.0, 0.0, -1.0),
}
MAX_OBJECTS_LISTED = 60
BMESH_FACE_LIMIT = 300_000


# ---------------------------------------------------------------------------------------------- scene helpers
def _clear_scene():
    """Empty the current file WITHOUT resetting preferences / add-ons (live mode must not disable the MCP add-on)."""
    for ob in list(bpy.data.objects):
        bpy.data.objects.remove(ob, do_unlink=True)
    for coll in list(bpy.data.collections):
        bpy.data.collections.remove(coll)
    for block in (bpy.data.meshes, bpy.data.curves, bpy.data.materials, bpy.data.cameras, bpy.data.lights, bpy.data.images):
        for item in list(block):
            if item.users == 0:
                block.remove(item)


def _geometry_objects(scene):
    return [o for o in scene.objects if o.type in GEOMETRY_TYPES]


def _round(v, n=5):
    return round(float(v), n)


def _summarize(scene):
    depsgraph = bpy.context.evaluated_depsgraph_get()
    objects, problems = [], []
    mn = [math.inf] * 3
    mx = [-math.inf] * 3
    total_tris = total_verts = non_manifold_total = 0
    geo = _geometry_objects(scene)
    for ob in geo:
        eo = ob.evaluated_get(depsgraph)
        info = {"name": ob.name, "type": ob.type, "location": [_round(c, 4) for c in ob.location],
                "dimensions": [_round(c, 4) for c in eo.dimensions], "parent": ob.parent.name if ob.parent else None,
                "materials": [s.material.name for s in ob.material_slots if s.material][:6],
                "modifiers": [m.type for m in ob.modifiers][:8], "hidden": bool(ob.hide_viewport or ob.hide_render)}
        try:
            for corner in eo.bound_box:
                w = eo.matrix_world @ Vector(corner)
                for i in range(3):
                    mn[i] = min(mn[i], w[i])
                    mx[i] = max(mx[i], w[i])
        except Exception:
            pass
        me = None
        try:
            me = eo.to_mesh()
            if me is not None:
                me.calc_loop_triangles()
                info.update(vertices=len(me.vertices), faces=len(me.polygons), triangles=len(me.loop_triangles))
                total_tris += len(me.loop_triangles)
                total_verts += len(me.vertices)
                if len(me.polygons) <= BMESH_FACE_LIMIT and len(me.polygons) > 0:
                    bm = bmesh.new()
                    try:
                        bm.from_mesh(me)
                        nm = sum(1 for e in bm.edges if not e.is_manifold)
                    finally:
                        bm.free()
                    info["non_manifold_edges"] = nm
                    non_manifold_total += nm
                if len(me.polygons) == 0 and ob.type == "MESH":
                    problems.append(f"Object '{ob.name}' has no faces (loose vertices / edges only).")
        except Exception:
            pass
        finally:
            if me is not None:
                try:
                    eo.to_mesh_clear()
                except Exception:
                    pass
        if max(info["dimensions"] or [0]) <= 1e-9:
            problems.append(f"Object '{ob.name}' has zero size.")
        objects.append(info)
    if not geo:
        problems.append("The scene contains no geometry objects (mesh / curve / surface / text). Create at least one.")
    bbox = None
    if geo and mn[0] != math.inf:
        bbox = {"min": [_round(v, 4) for v in mn], "max": [_round(v, 4) for v in mx], "size": [_round(mx[i] - mn[i], 4) for i in range(3)]}
    if non_manifold_total:
        problems.append(f"{non_manifold_total} non-manifold / open edge(s): fine for surfaces and thin shells, but a problem for 3D printing (STL).")
    us = scene.unit_settings
    return {"object_count": len(scene.objects), "geometry_object_count": len(geo), "objects": objects[:MAX_OBJECTS_LISTED],
            "objects_truncated": max(0, len(objects) - MAX_OBJECTS_LISTED), "triangles": total_tris, "vertices": total_verts,
            "bbox_units": bbox, "unit_system": us.system, "scale_length": _round(us.scale_length, 6),
            "cameras": [o.name for o in scene.objects if o.type == "CAMERA"][:5], "lights": [o.name for o in scene.objects if o.type == "LIGHT"][:8],
            "problems": problems}


# ---------------------------------------------------------------------------------------------- exports
def _export(fmt, path):
    ops = bpy.ops
    if fmt == "stl":
        if hasattr(ops.wm, "stl_export"):       # Blender 4.2+
            ops.wm.stl_export(filepath=path)
        else:
            ops.export_mesh.stl(filepath=path)
    elif fmt == "obj":
        if hasattr(ops.wm, "obj_export"):       # Blender 3.2+
            ops.wm.obj_export(filepath=path)
        else:
            ops.export_scene.obj(filepath=path)
    elif fmt == "glb":
        ops.export_scene.gltf(filepath=path, export_format="GLB")
    elif fmt == "fbx":
        ops.export_scene.fbx(filepath=path)
    else:
        raise ValueError("unsupported export format: " + fmt)


# ---------------------------------------------------------------------------------------------- preview
def _render_preview(scene, path, view, bbox):
    if not bbox:
        return None
    mn, mx = Vector(bbox["min"]), Vector(bbox["max"])
    center, size = (mn + mx) / 2.0, mx - mn
    diag = max(size.length, 1e-6)
    direction = Vector(VIEW_DIRS.get(view, VIEW_DIRS["iso"])).normalized()
    r = scene.render
    saved = {"engine": r.engine, "camera": scene.camera, "x": r.resolution_x, "y": r.resolution_y, "pct": r.resolution_percentage,
             "fp": r.filepath, "ff": r.image_settings.file_format}
    created_objs, created_data = [], []
    try:
        cam_data = bpy.data.cameras.new("Relay3D_PreviewCam")
        cam_data.type = "ORTHO"
        cam_data.ortho_scale = diag * 1.15
        cam_data.clip_start, cam_data.clip_end = diag * 0.001, diag * 20
        cam = bpy.data.objects.new("Relay3D_PreviewCam", cam_data)
        scene.collection.objects.link(cam)
        created_objs.append(cam)
        created_data.append(cam_data)
        cam.location = center + direction * diag * 3.0
        cam.rotation_euler = (center - cam.location).to_track_quat("-Z", "Y").to_euler()
        scene.camera = cam
        r.resolution_x, r.resolution_y, r.resolution_percentage = 800, 600, 100
        r.image_settings.file_format = "PNG"
        r.filepath = path
        last_error = None
        for engine in ("BLENDER_WORKBENCH", "CYCLES"):       # Workbench is fast and exists in every version; Cycles (CPU) is the fallback
            try:
                r.engine = engine
                if engine == "BLENDER_WORKBENCH":
                    scene.display.shading.light = "STUDIO"
                    scene.display.shading.color_type = "MATERIAL"
                else:
                    scene.cycles.samples = 16
                    scene.cycles.device = "CPU"
                    sun_data = bpy.data.lights.new("Relay3D_PreviewSun", "SUN")
                    sun_data.energy = 3.0
                    sun = bpy.data.objects.new("Relay3D_PreviewSun", sun_data)
                    scene.collection.objects.link(sun)
                    sun.rotation_euler = Euler((math.radians(50), 0, math.radians(35)))
                    created_objs.append(sun)
                    created_data.append(sun_data)
                bpy.ops.render.render(write_still=True)
                return {"path": path, "view": view, "engine": engine}
            except Exception as exc:       # no GPU context, engine missing ...
                last_error = f"{engine}: {exc}"
        return {"error": "Preview render failed (" + str(last_error) + ")"}
    finally:
        for ob in created_objs:
            try:
                bpy.data.objects.remove(ob, do_unlink=True)
            except Exception:
                pass
        for d in created_data:
            try:
                (bpy.data.cameras if isinstance(d, bpy.types.Camera) else bpy.data.lights).remove(d)
            except Exception:
                pass
        try:
            scene.camera = saved["camera"]
            r.engine, r.resolution_x, r.resolution_y = saved["engine"], saved["x"], saved["y"]
            r.resolution_percentage, r.filepath, r.image_settings.file_format = saved["pct"], saved["fp"], saved["ff"]
        except Exception:
            pass


# ---------------------------------------------------------------------------------------------- job stages (live-safe: no exec / compile / open)
def prepare(job):
    """Stage 1: an empty scene (create) or the opened file (modify / inspect)."""
    live, op, project = bool(job.get("live")), job["op"], job["project"]
    try:
        bpy.context.preferences.filepaths.save_version = 0       # no stray .blend1 (Relay keeps its own .bak)
    except Exception:
        pass
    if op == "create":
        if live:
            _clear_scene()
        else:
            bpy.ops.wm.read_factory_settings(use_empty=True)
    else:
        bpy.ops.wm.open_mainfile(filepath=project)
    return {"ok": True, "blender": bpy.app.version_string}


def finish(job):
    """Stage 3: save, exports, summary, preview. The agent's script ran between prepare() and finish()."""
    op, live, project = job["op"], bool(job.get("live")), job["project"]
    saved = False
    if op in ("create", "modify"):
        bpy.ops.wm.save_as_mainfile(filepath=project, compress=False, check_existing=False, copy=bool(live and op == "create"))
        saved = True
    summary = _summarize(bpy.context.scene)
    exports = []
    if saved:
        for item in job.get("exports") or []:
            try:
                _export(item["format"], item["path"])
                exports.append({"format": item["format"], "path": item["path"], "ok": True})
            except Exception as exc:
                exports.append({"format": item["format"], "path": item["path"], "ok": False, "error": str(exc)[:300]})
    preview = None
    if job.get("preview_path"):
        preview = _render_preview(bpy.context.scene, job["preview_path"], job.get("view") or "iso", summary.get("bbox_units"))
    return {"ok": True, "blender": bpy.app.version_string, "saved": saved, "summary": summary, "exports": exports, "preview": preview}


def _relay3d_live_prepare(job):
    try:
        result = prepare(job)
    except BaseException:       # noqa: BLE001
        result = {"ok": False, "stage": "prepare", "error": traceback.format_exc()[-2500:]}
    print(SENTINEL + json.dumps(result))


def _relay3d_live_finish(job):
    try:
        result = finish(job)
    except BaseException:       # noqa: BLE001
        result = {"ok": False, "stage": "finish", "error": traceback.format_exc()[-2500:]}
    print(SENTINEL + json.dumps(result))


# ---- headless-only below: Relay never sends anything after this marker to the live add-on (its safe mode rejects exec / compile / open) ----
def _run_agent_script(code):
    ns = {"__name__": "__relay3d_script__", "bpy": bpy, "bmesh": bmesh, "math": math, "mathutils": mathutils,
          "Vector": Vector, "Matrix": Matrix, "Euler": Euler}
    try:
        exec(compile(code, "<agent_script>", "exec"), ns)
        return None
    except BaseException:       # noqa: BLE001 - SyntaxError, SystemExit and friends must all come back as text
        line = None
        for fr in traceback.extract_tb(sys.exc_info()[2]):
            if fr.filename == "<agent_script>":
                line = fr.lineno
        lines = code.splitlines()
        return {"ok": False, "stage": "script", "line": line, "source_line": lines[line - 1].strip()[:200] if line and line <= len(lines) else None,
                "error": traceback.format_exc()[-2500:]}


def run_job(job):
    first = prepare(job)
    if job.get("script"):
        failure = _run_agent_script(job["script"])
        if failure:
            failure["blender"] = first["blender"]
            return failure
    return finish(job)


def _main_headless():
    path = sys.argv[sys.argv.index("--relay3d-job") + 1]
    with open(path, "r", encoding="utf-8") as fh:
        job = json.load(fh)
    try:
        result = run_job(job)
    except BaseException:       # noqa: BLE001
        result = {"ok": False, "stage": "harness", "error": traceback.format_exc()[-2500:]}
    with open(job["result_path"], "w", encoding="utf-8") as fh:
        json.dump(result, fh)


if "--relay3d-job" in sys.argv:
    _main_headless()

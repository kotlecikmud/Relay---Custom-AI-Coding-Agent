"""Stands in for the `blender` executable in headless tests: understands `--python <job script> -- --relay3d-job job.json`, honours the job
(writes the .blend, exports, a PNG preview) without Blender. `script` containing FAIL_ME produces the structured script-error result Relay expects."""
import json, os, struct, sys, zlib

if "--version" in sys.argv:
    print("Blender 4.2.0 (fake)"); sys.exit(0)
if "--relay3d-job" not in sys.argv:
    print("fake blender: no job", file=sys.stderr); sys.exit(2)
job = json.load(open(sys.argv[sys.argv.index("--relay3d-job") + 1]))
assert "--factory-startup" in sys.argv and "--background" in sys.argv and "--python-exit-code" in sys.argv


def png():
    raw = b"".join(b"\x00" + b"\x20\x60\xa0" * 16 for _ in range(12))
    def chunk(t, d):
        c = struct.pack(">I", len(d)) + t + d
        return c + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 16, 12, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


if job["op"] == "modify" and not os.path.isfile(job["project"]):
    res = {"ok": False, "stage": "harness", "error": "cannot open file"}
elif job.get("script") and "FAIL_ME" in job["script"]:
    line = [i for i, l in enumerate(job["script"].splitlines(), 1) if "FAIL_ME" in l][0]
    res = {"ok": False, "stage": "script", "line": line, "source_line": "FAIL_ME()", "error": "Traceback...\nNameError: name 'FAIL_ME' is not defined", "blender": "4.2.0"}
else:
    summary = {"object_count": 2, "geometry_object_count": 2,
               "objects": [{"name": "Vase", "type": "MESH", "dimensions": [0.1, 0.1, 0.3]}, {"name": "Lid", "type": "MESH", "dimensions": [0.1, 0.1, 0.02]}],
               "objects_truncated": 0, "triangles": 480, "vertices": 242,
               "bbox_units": {"min": [-0.05, -0.05, 0.0], "max": [0.05, 0.05, 0.32], "size": [0.1, 0.1, 0.32]}, "unit_system": "METRIC", "scale_length": 1.0,
               "cameras": [], "lights": [], "problems": ["1 non-manifold / open edge(s): fine for surfaces"] if "OPEN" in (job.get("script") or "") else []}
    saved = job["op"] in ("create", "modify")
    if saved:
        if job["op"] == "modify":
            assert open(job["project"], "rb").read(7) == b"BLENDER"
        open(job["project"], "wb").write(b"BLENDER-v402" + (job.get("script") or "").encode()[:40])
    exports = []
    for e in job.get("exports") or []:
        open(e["path"], "wb").write(b"export"); exports.append({**e, "ok": True})
    prev = None
    if job.get("preview_path"):
        open(job["preview_path"], "wb").write(png()); prev = {"path": job["preview_path"], "view": job.get("view"), "engine": "BLENDER_WORKBENCH"}
    res = {"ok": True, "blender": "4.2.0", "saved": saved, "summary": summary, "exports": exports, "preview": prev}
json.dump(res, open(job["result_path"], "w"))

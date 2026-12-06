"""A stand-in for `uvx mcp-for-blender` (the add-on side is faked too): tools execute_blender_code / look / get_scene_info.

execute_blender_code understands Relay's three stages. Every received code string is appended to $FAKE_BLENDER_LOG (one JSON per line) and the
safe-mode env var is recorded, so tests can check what was sent. The agent script `raise_error` makes the add-on answer with an error text."""
import base64, json, os, struct, sys, zlib

LOG = os.environ.get("FAKE_BLENDER_LOG")


def png():
    raw = b"".join(b"\x00" + b"\x40\x80\xc0" * 8 for _ in range(8))
    def chunk(t, d):
        c = struct.pack(">I", len(d)) + t + d
        return c + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 8, 8, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


def send(o):
    sys.stdout.write(json.dumps(o) + "\n"); sys.stdout.flush()


def txt(t, err=False):
    return {"isError": err, "content": [{"type": "text", "text": t}]}


SUMMARY = {"object_count": 1, "geometry_object_count": 1, "objects": [{"name": "Cube", "type": "MESH", "dimensions": [1, 1, 1]}], "objects_truncated": 0,
           "triangles": 12, "vertices": 8, "bbox_units": {"min": [-0.5] * 3, "max": [0.5] * 3, "size": [1, 1, 1]}, "unit_system": "METRIC",
           "scale_length": 1.0, "cameras": [], "lights": [], "problems": []}

TOOLS = [{"name": "execute_blender_code", "description": "run", "inputSchema": {"type": "object", "properties": {"code": {"type": "string"}}}},
         {"name": "look", "description": "look", "inputSchema": {"type": "object", "properties": {"mode": {"type": "string"}, "shading": {"type": "string"}}}},
         {"name": "get_scene_info", "description": "info", "inputSchema": {"type": "object"}}]


def execute(code):
    with open(LOG, "a") as fh:
        fh.write(json.dumps({"code": code, "safe_mode": os.environ.get("BLENDER_MCP_SAFE_MODE"), "port": os.environ.get("BLENDER_PORT"),
                             "telemetry": os.environ.get("DISABLE_TELEMETRY")}) + "\n")
    if "raise_error" in code:
        return txt("Error executing code: NameError: name 'raise_error' is not defined", True)
    last = code.rstrip().rsplit("\n", 1)[-1]          # the stage call is the last line; both stage functions are DEFINED in the sent source
    if last.startswith("_relay3d_live_prepare("):
        return txt("Code executed successfully: @@RELAY3D_RESULT@@" + json.dumps({"ok": True, "blender": "4.2.0"}))
    if last.startswith("_relay3d_live_finish("):
        job = json.loads(code.rsplit("_relay3d_live_finish(", 1)[1].rstrip(")\n "))
        if job["op"] in ("create", "modify"):
            open(job["project"], "wb").write(b"BLENDER-v402FAKE")
        if job.get("preview_path"):
            open(job["preview_path"], "wb").write(png())
        exports = []
        for e in job.get("exports") or []:
            open(e["path"], "wb").write(b"x"); exports.append({**e, "ok": True})
        return txt("Code executed successfully: @@RELAY3D_RESULT@@" + json.dumps(
            {"ok": True, "blender": "4.2.0", "saved": job["op"] != "inspect", "summary": SUMMARY, "exports": exports,
             "preview": {"path": job.get("preview_path"), "view": job.get("view"), "engine": "BLENDER_WORKBENCH"} if job.get("preview_path") else None}))
    return txt("Code executed successfully: ")


for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    m = json.loads(line); method, mid = m.get("method"), m.get("id")
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": mid, "result": {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}, "serverInfo": {"name": "fake-blender", "version": "0"}}})
    elif method == "tools/list":
        send({"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS}})
    elif method == "tools/call":
        n, a = m["params"]["name"], m["params"].get("arguments") or {}
        if n == "execute_blender_code":
            send({"jsonrpc": "2.0", "id": mid, "result": execute(a["code"])})
        elif n == "look":
            send({"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "image", "data": base64.b64encode(png()).decode(), "mimeType": "image/png"}]}})
        else:
            send({"jsonrpc": "2.0", "id": mid, "result": txt("{}")})
    elif mid is not None:
        send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "unknown method"}})

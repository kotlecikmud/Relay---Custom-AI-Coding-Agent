"""A tiny stand-in for `solidcraft-cli mcp` (stdio MCP). It follows the behaviour documented in SolidCraft's docs/mcp.md:

  * tools new_design / open / save / export / set_parameter / batch / measure / inspect_design / screenshot / list_commands / describe_command / version
  * `batch` is atomic: a failing step rolls everything back and reports failed.{index,command,error}; `expect` is compared with the result and a
    mismatch comes back with isError=true plus the normal reply
  * every path must be absolute and inside an --allow-path folder; anything else is refused with a message that names --allow-path
  * `screenshot` returns a PNG as an image content block
Only `solid.box` {x, y, z} creates geometry; the command `fail.me` always fails. Parameters named in params resolve through set_parameter.
"""
import base64
import json
import os
import re
import struct
import sys
import zlib

ALLOW = []
argv = sys.argv[1:]
for i, a in enumerate(argv):
    if a == "--allow-path" and i + 1 < len(argv):
        ALLOW.append(os.path.realpath(argv[i + 1]))
SEEN_ARGV = argv

TOOLS = [{"name": n, "description": n, "inputSchema": {"type": "object"}} for n in
         ("version", "new_design", "open", "save", "export", "set_parameter", "batch", "measure", "inspect_design", "screenshot",
          "list_commands", "describe_command", "skill_reference")]

design = {"name": None, "params": {}, "bodies": []}


def png(w=8, h=8):
    raw = b"".join(b"\x00" + b"\x90\xa0\xb0" * w for _ in range(h))
    def chunk(t, d):
        c = struct.pack(">I", len(d)) + t + d
        return c + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


def send(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def text(t, err=False):
    return {"isError": err, "content": [{"type": "text", "text": t if isinstance(t, str) else json.dumps(t)}]}


def allowed(path):
    p = os.path.realpath(path)
    return os.path.isabs(path) and any(p == a or p.startswith(a + os.sep) for a in ALLOW)


def num(v):
    if isinstance(v, (int, float)):
        return float(v)
    m = re.match(r"\s*(-?\d+(?:\.\d+)?)", str(v))
    if m:
        return float(m.group(1))
    if str(v) in design["params"]:
        return num(design["params"][str(v)])
    raise ValueError(f"cannot evaluate '{v}'")


def measure():
    bodies = [{"name": b["name"], "volume_mm3": b["vol"], "faces": 6, "closed": True,
               "bbox": {"min": [0, 0, 0], "max": b["size"]}} for b in design["bodies"]]
    return {"body_count": len(bodies), "bodies": bodies, "total": {"volume_mm3": sum(b["vol"] for b in design["bodies"])}}


def call(name, a):
    if name == "version":
        return text({"version": "0.0-fake", "protocol": "2025-06-18"})
    if name == "new_design":
        design.update(name=a.get("name"), params={}, bodies=[])
        return text({"ok": True})
    if name in ("open", "save", "export"):
        p = a.get("path", "")
        if not allowed(p):
            return text(f"path '{p}' is not inside an allowed folder; start the server with --allow-path", True)
        if name == "open":
            if not os.path.isfile(p):
                return text(f"file not found: {p}", True)
            design.update(json.load(open(p)))
            return text({"ok": True, "path": p})
        if name == "save":
            if os.path.exists(p) and not a.get("overwrite"):
                return text("file exists; pass overwrite", True)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            json.dump(design, open(p, "w"))
            return text({"ok": True, "path": p})
        open(p, "wb").write(b"solid fake\nendsolid\n" if a.get("format") == "stl" else b"ISO-10303-21;\nEND-ISO-10303-21;\n")
        return text({"ok": True, "path": p, "format": a.get("format")})
    if name == "set_parameter":
        design["params"][a["name"]] = a["value"]
        return text({"ok": True, "name": a["name"]})
    if name == "batch":
        snapshot = json.loads(json.dumps(design))
        done = 0
        results = []
        for i, step in enumerate(a.get("commands", [])):
            c, p = step.get("command"), step.get("params", {})
            try:
                if c == "fail.me":
                    raise ValueError("unknown command 'fail.me'")
                if c == "solid.box":
                    x, y, z = num(p["x"]), num(p["y"]), num(p["z"])
                    design["bodies"].append({"name": f"Body{len(design['bodies']) + 1}", "size": [x, y, z], "vol": x * y * z})
                results.append({"command": c, "ok": True, **({"param_warnings": ["unused param 'colour'"]} if "colour" in p else {})})
                done += 1
            except Exception as exc:
                design.clear()
                design.update(snapshot)
                return text({"ok": False, "completed": done, "failed": {"index": i, "command": c, "error": str(exc)}, "rolled_back": True}, True)
        reply = {"ok": True, "completed": done, "results": results}
        exp = a.get("expect")
        if exp:
            m = measure()
            vol = m["total"]["volume_mm3"]
            bad = []
            if "volume_mm3" in exp and abs(vol - exp["volume_mm3"]) > abs(exp["volume_mm3"]) * exp.get("tol", 0.002):
                bad.append(f"volume {vol} != {exp['volume_mm3']}")
            if "bodies" in exp and m["body_count"] != exp["bodies"]:
                bad.append(f"bodies {m['body_count']} != {exp['bodies']}")
            reply["expectation"] = {"ok": not bad, "measured": {"volume_mm3": vol, "bodies": m["body_count"]}, "expected": exp, "mismatch": bad}
            if bad:
                return {"isError": True, "content": [{"type": "text", "text": "expectation mismatch: " + "; ".join(bad)},
                                                     {"type": "text", "text": json.dumps(reply)}]}
        return text(reply)
    if name == "measure":
        return text(measure())
    if name == "inspect_design":
        return text({"parameters": [{"name": k, "value": v} for k, v in design["params"].items()],
                     "timeline": [{"name": b["name"], "type": "box"} for b in design["bodies"]]})
    if name == "screenshot":
        if os.environ.get("FAKE_SC_STRICT") and set(a) - {"view"}:
            return text("unknown argument(s): " + ", ".join(sorted(set(a) - {"view"})), True)
        if os.environ.get("FAKE_SC_NO_SCREENSHOT"):
            return text("rendering is not available in this build", True)
        return {"content": [{"type": "image", "data": base64.b64encode(png()).decode(), "mimeType": "image/png"}]}
    if name == "list_commands":
        return text({"commands": [{"id": "solid.box", "summary": "box"}], "filter": a.get("filter")})
    if name == "describe_command":
        return text({"id": a.get("id"), "params": {"x": "length", "y": "length", "z": "length"}})
    if name == "skill_reference":
        return text("# solidcraft-modeling\nfake skill")
    return text(f"no such tool {name}", True)


for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    msg = json.loads(line)
    method, mid = msg.get("method"), msg.get("id")
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": mid, "result": {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
                                                      "serverInfo": {"name": "fake-solidcraft", "version": "0.0.1", "argv": SEEN_ARGV}}})
    elif method == "tools/list":
        send({"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS}})
    elif method == "tools/call":
        send({"jsonrpc": "2.0", "id": mid, "result": call(msg["params"]["name"], msg["params"].get("arguments") or {})})
    elif mid is not None:
        send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "unknown method"}})

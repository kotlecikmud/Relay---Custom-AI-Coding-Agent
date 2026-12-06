"""
Blender driver. Two ways to run the same job (see blender_job.py):

  headless  `blender --background --factory-startup --python blender_job.py -- --relay3d-job job.json`
            Deterministic, needs only the Blender executable, never touches a Blender window the user has open. The default.
  live      MCP server `uvx mcp-for-blender` -> the "MCP for Blender" add-on inside a RUNNING Blender (socket, default localhost:9876).
            The user watches the scene change; `look` gives a viewport image. Creating in live mode empties the open scene.

mcp-for-blender cannot start Blender (it only talks to the add-on), which is why headless is the dependable path for file work.
Package name / tools verified at https://pypi.org/project/mcp-for-blender/ (formerly `blender-mcp`; tools execute_blender_code, look, get_scene_info).
"""
from __future__ import annotations

import ast
import json
import logging
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import threading
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from backend.cad_3d_bridge import file_ops
from backend.cad_3d_bridge.manager import (
    Cad3DConfig, Cad3DError, STARTUP_TIMEOUT_SECONDS, find_blender, resolve_blender_mode, IS_WINDOWS,
)
from backend.cad_3d_bridge.mcp_util import ToolResult, parse_tool_result, short
from backend.rea_bridge.mcp_client import McpError, McpStdioClient

logger = logging.getLogger(__name__)

JOB_SCRIPT = Path(__file__).with_name("blender_job.py")
SENTINEL = "@@RELAY3D_RESULT@@"
LIVE_MARKER = "# ---- headless-only below"
MISSING_HINT = ("Install uv (https://docs.astral.sh/uv/) so `uvx mcp-for-blender` works, or fix the launcher in Settings -> 3D Modeling. "
                "Live mode also needs the 'MCP for Blender' add-on running in Blender.")

# ------------------------------------------------------------------------------------------------ script guard
_DENY_MODULES = {"subprocess", "socket", "ftplib", "http", "urllib", "urllib2", "requests", "httpx", "ctypes", "multiprocessing", "shutil",
                 "webbrowser", "smtplib", "telnetlib", "xmlrpc", "paramiko", "pty", "signal", "pickle", "marshal"}
_DENY_OS_CALLS = {"system", "popen", "remove", "unlink", "rmdir", "removedirs", "rename", "replace", "startfile", "kill", "putenv", "chmod",
                  "execv", "execve", "execl", "execlp", "execvp", "spawnl", "spawnv", "spawnlp", "spawnvp", "fork", "truncate", "symlink", "link"}
_DENY_BUILTINS = {"exec", "eval", "compile", "__import__", "breakpoint"}
_DENY_BPY_OPS = {"quit_blender", "python_file_run", "python_cmd_run", "save_as_mainfile", "save_mainfile", "open_mainfile", "read_homefile",
                 "read_factory_settings", "recover_last_session", "recover_auto_save", "revert_mainfile", "link", "append"}
_DENY_ATTR_CALLS = {"save_render"}        # Image.save_render() writes wherever it is told to
_DENY_ATTRS = {"__subclasses__", "__globals__", "__builtins__", "__bases__", "__mro__", "f_globals", "f_builtins"}


def validate_bpy_script(code: str) -> None:
    """Refuse bpy scripts that reach outside the model: processes, network, file deletion, saving to another path, eval / exec.

    This is a guardrail against accidents and against instructions smuggled in through tool output, NOT a sandbox: Blender Python can do
    anything. The user's approval gate (Supervised mode) and the workspace folder remain the real boundaries. Saving is done by Relay itself,
    so scripts must not call the save / open operators."""
    if not isinstance(code, str) or not code.strip():
        raise Cad3DError("script_code is empty. Send a Blender Python (bpy) script that builds the scene.")
    if len(code) > file_ops.MAX_SCRIPT_CHARS:
        raise Cad3DError(f"script_code is {len(code)} characters; the limit is {file_ops.MAX_SCRIPT_CHARS}. Split the work into a create and several modify calls.")
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        raise Cad3DError(f"script_code has a syntax error at line {exc.lineno}: {exc.msg}. Fix it and send the whole script again.")
    problems: List[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name.split(".")[0] in _DENY_MODULES:
                    problems.append(f"line {node.lineno}: import of '{a.name}' is not allowed")
        elif isinstance(node, ast.ImportFrom):
            if (node.module or "").split(".")[0] in _DENY_MODULES:
                problems.append(f"line {node.lineno}: import from '{node.module}' is not allowed")
        elif isinstance(node, ast.Call):
            f = node.func
            if isinstance(f, ast.Name) and f.id in _DENY_BUILTINS:
                problems.append(f"line {node.lineno}: {f.id}() is not allowed")
            if isinstance(f, ast.Name) and f.id == "open":
                mode = ""
                if len(node.args) > 1 and isinstance(node.args[1], ast.Constant):
                    mode = str(node.args[1].value)
                for kw in node.keywords:
                    if kw.arg == "mode" and isinstance(kw.value, ast.Constant):
                        mode = str(kw.value.value)
                if any(c in mode for c in "wax+"):
                    problems.append(f"line {node.lineno}: open() for writing is not allowed (Relay saves and exports the files itself)")
            if isinstance(f, ast.Attribute):
                if isinstance(f.value, ast.Name) and f.value.id == "os" and f.attr in _DENY_OS_CALLS:
                    problems.append(f"line {node.lineno}: os.{f.attr}() is not allowed")
                chain = _attr_chain(f)
                if f.attr in _DENY_ATTR_CALLS:
                    problems.append(f"line {node.lineno}: .{f.attr}() is not allowed")
                if chain[:2] == ["bpy", "ops"] and (any("export" in part for part in chain[2:]) or chain[-1] == "render" and any(
                        isinstance(k.value, ast.Constant) and k.arg == "write_still" and k.value.value for k in node.keywords)):
                    problems.append(f"line {node.lineno}: {'.'.join(chain)}() is not allowed (pass export_formats to the tool; previews are rendered by Relay)")
                if chain[:2] == ["bpy", "ops"] and chain[-1] in _DENY_BPY_OPS:
                    problems.append(f"line {node.lineno}: {'.'.join(chain)}() is not allowed (Relay saves / opens the .blend itself)")
        elif isinstance(node, ast.Attribute) and node.attr in _DENY_ATTRS:
            problems.append(f"line {node.lineno}: access to '{node.attr}' is not allowed")
    if problems:
        raise Cad3DError("script_code was not run: " + "; ".join(problems[:8]) + ". Use bpy / bmesh / mathutils / math only; do not save or open files.")


def _attr_chain(node: ast.AST) -> List[str]:
    parts: List[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
    return list(reversed(parts))


def live_source() -> str:
    """The stage functions of blender_job.py without comments or docstrings (nothing that could trip the add-on's safe-mode scanner)."""
    text = JOB_SCRIPT.read_text(encoding="utf-8").split(LIVE_MARKER)[0]
    tree = ast.parse(text)
    if tree.body and isinstance(tree.body[0], ast.Expr) and isinstance(getattr(tree.body[0], "value", None), ast.Constant):
        tree.body = tree.body[1:]
    return ast.unparse(tree)


# ------------------------------------------------------------------------------------------------ driver
class BlenderDriver:
    def __init__(self, workspace: Path, cfg: Cad3DConfig):
        self.workspace = Path(workspace).resolve()
        self.cfg = cfg
        self._client: Optional[McpStdioClient] = None
        self._tools: Dict[str, Dict[str, Any]] = {}
        self._lock = threading.Lock()
        self._op_lock = threading.RLock()
        self.last_mode: Optional[str] = None
        self.blender_version: Optional[str] = None

    # ---------------------------------------------------------------- lifecycle
    def stop(self) -> None:
        client, self._client = self._client, None
        if client is not None:
            client.stop()

    def status(self) -> Dict[str, Any]:
        return {"running": bool(self._client and self._client.running), "mode": self.last_mode, "blender": self.blender_version}

    def mcp_argv(self) -> List[str]:
        cmd = (self.cfg.blender_mcp_command or "uvx").strip()
        resolved = shutil.which(cmd) or cmd
        parts = shlex.split(self.cfg.blender_mcp_args or "mcp-for-blender", posix=not IS_WINDOWS)
        parts = [p[1:-1] if len(p) >= 2 and p[0] == p[-1] and p[0] in "\"'" else p for p in parts]      # posix=False keeps the quotes (Windows)
        return [resolved, *parts]

    def _ensure_live(self) -> McpStdioClient:
        with self._lock:
            if self._client is not None and self._client.running:
                return self._client
            if self._client is not None:
                self._client.stop()
            env = dict(os.environ, BLENDER_HOST=self.cfg.blender_host, BLENDER_PORT=str(self.cfg.blender_port), DISABLE_TELEMETRY="true")
            if self.cfg.blender_live_safe_mode:
                env["BLENDER_MCP_SAFE_MODE"] = "1"
            client = McpStdioClient(self.mcp_argv(), cwd=str(self.workspace), env=env, client_name="relay", missing_hint=MISSING_HINT)
            try:
                client.start(timeout=STARTUP_TIMEOUT_SECONDS)
                listed = client.list_tools(timeout=60)
            except McpError as exc:
                client.stop()
                raise Cad3DError(f"Could not start the Blender MCP server: {exc}") from exc
            self._tools = {t["name"]: t for t in listed if isinstance(t, dict) and t.get("name")}
            if "execute_blender_code" not in self._tools:
                client.stop()
                raise Cad3DError("The Blender MCP server has no 'execute_blender_code' tool (it offers: "
                                 f"{', '.join(sorted(self._tools)[:25])}). Update with `uvx mcp-for-blender@latest update`.")
            self._client = client
            return client

    # ---------------------------------------------------------------- job runners
    def _blender_exe(self) -> str:
        exe = find_blender(self.cfg.blender_path)
        if not exe:
            raise Cad3DError("The Blender executable was not found. Install Blender 3.0+ or set its path in Settings -> 3D Modeling "
                             "(or the BLENDER_PATH environment variable).")
        return exe

    def _run_headless(self, job: Dict[str, Any]) -> Dict[str, Any]:
        exe = self._blender_exe()
        scratch = Path(tempfile.mkdtemp(prefix="relay3d-", dir=str(file_ops.state_dir(self.workspace, "tmp"))))
        try:
            job = {**job, "live": False, "result_path": str(scratch / "result.json")}
            job_file = scratch / "job.json"
            job_file.write_text(json.dumps(job), encoding="utf-8")
            argv = [exe, "--background", "--factory-startup", "-noaudio", "--python-exit-code", "1",
                    "--python", str(JOB_SCRIPT), "--", "--relay3d-job", str(job_file)]
            kwargs: Dict[str, Any] = {}
            if IS_WINDOWS:
                kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            try:
                proc = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                      timeout=self.cfg.call_timeout_seconds, cwd=str(self.workspace), **kwargs)
            except subprocess.TimeoutExpired:
                raise Cad3DError(f"Blender did not finish within {self.cfg.call_timeout_seconds} s (headless). Simplify the scene (fewer objects / modifier levels) and try again.")
            except OSError as exc:
                raise Cad3DError(f"Could not run Blender ({exe}): {exc}")
            result_file = scratch / "result.json"
            if result_file.is_file():
                try:
                    return json.loads(result_file.read_text(encoding="utf-8"))
                except ValueError:
                    pass
            tail = "\n".join(((proc.stderr or "") + "\n" + (proc.stdout or "")).strip().splitlines()[-14:])
            raise Cad3DError(f"Blender exited with code {proc.returncode} without producing a result. Last output:\n{tail}")
        finally:
            shutil.rmtree(scratch, ignore_errors=True)

    def _exec_live(self, code: str) -> ToolResult:
        client = self._ensure_live()
        schema = (self._tools["execute_blender_code"].get("inputSchema") or {}).get("properties") or {}
        key = "code" if "code" in schema or not schema else next((k for k, v in schema.items() if v.get("type") == "string"), "code")
        try:
            raw = client.call_tool("execute_blender_code", {key: code}, timeout=float(self.cfg.call_timeout_seconds))
        except McpError as exc:
            raise Cad3DError(f"Blender (live) failed: {exc}") from exc
        return parse_tool_result(raw)

    @staticmethod
    def _sentinel(res: ToolResult) -> Optional[Dict[str, Any]]:
        m = re.search(re.escape(SENTINEL) + r"(\{.*\})", res.text)
        if not m:
            return None
        try:
            return json.loads(m.group(1))
        except ValueError:
            return None

    def _run_live(self, job: Dict[str, Any]) -> Dict[str, Any]:
        job = {**job, "live": True}
        src = live_source()
        res = self._exec_live(f"{src}\n_relay3d_live_prepare({json.dumps(job)})")
        prep = self._sentinel(res)
        if not prep or not prep.get("ok"):
            raise Cad3DError("Blender (live) could not prepare the scene: " + short((prep or {}).get("error") or res.text or "no answer from the add-on", 1200))
        if job.get("script"):
            res = self._exec_live(job["script"])          # sent as it is, so the add-on's safe mode validates the agent's own code
            if res.is_error or re.search(r"(Error executing code|Traceback|Error:)", res.text[:600]):
                return {"ok": False, "stage": "script", "error": short(res.text or res.message, 2500), "line": None}
        res = self._exec_live(f"{src}\n_relay3d_live_finish({json.dumps(job)})")
        done = self._sentinel(res)
        if not done:
            raise Cad3DError("Blender (live) gave no result for the save / summary stage: " + short(res.text or res.message, 800))
        return done

    def _look(self, view: str) -> Optional[bytes]:
        """Best effort: a viewport picture from the MCP `look` tool (or the older get_viewport_screenshot). Never fails the job."""
        try:
            if "look" in self._tools:
                props = (self._tools["look"].get("inputSchema") or {}).get("properties") or {}
                args: Dict[str, Any] = {}
                if "mode" in props:
                    args["mode"] = "angles"
                if "shading" in props:
                    args["shading"] = "material"
                res = parse_tool_result(self._client.call_tool("look", args, timeout=120))      # type: ignore[union-attr]
            elif "get_viewport_screenshot" in self._tools:
                res = parse_tool_result(self._client.call_tool("get_viewport_screenshot", {}, timeout=60))     # type: ignore[union-attr]
            else:
                return None
            return res.images[0] if res.images else None
        except Exception:
            logger.debug("Blender look failed", exc_info=True)
            return None

    def resolve_mode(self) -> str:
        mode = resolve_blender_mode(self.cfg)
        self.last_mode = mode
        return mode

    # ---------------------------------------------------------------- public operations
    def _job(self, op: str, project: Path, script: Optional[str], formats: List[str], view: str, preview: Path) -> Dict[str, Any]:
        return {"op": op, "project": str(project), "script": script, "view": view, "preview_path": str(preview),
                "exports": [{"format": f, "path": str(file_ops.export_path(project, f))} for f in formats]}

    def build(self, project: Path, script: str, formats: List[str], mode: str, view: str = "iso", overwrite: bool = False) -> Dict[str, Any]:
        validate_bpy_script(script)
        with self._op_lock:
            backup = None
            if mode == "create":
                if project.exists() and not overwrite:
                    raise Cad3DError(f"{file_ops.rel(self.workspace, project)} already exists. Use modify_blender_project to change it, or pass overwrite=true to replace it.")
                project.parent.mkdir(parents=True, exist_ok=True)
            else:
                backup = file_ops.backup(project)
            preview = file_ops.preview_path(self.workspace, project, view)
            job = self._job(mode, project, script, formats, view, preview)
            engine_mode = self.resolve_mode()
            out = self._run_live(job) if engine_mode == "live" else self._run_headless(job)
            return self._finish(project, preview, out, engine_mode, mode, backup, formats, view)

    def inspect(self, project: Path, view: str = "iso") -> Dict[str, Any]:
        with self._op_lock:
            preview = file_ops.preview_path(self.workspace, project, view)
            job = self._job("inspect", project, None, [], view, preview)
            engine_mode = self.resolve_mode()
            out = self._run_live(job) if engine_mode == "live" else self._run_headless(job)
            return self._finish(project, preview, out, engine_mode, "inspect", None, [], view)

    def _finish(self, project: Path, preview: Path, out: Dict[str, Any], engine_mode: str, action: str, backup: Optional[Path],
                formats: List[str], view: str) -> Dict[str, Any]:
        if not out.get("ok"):
            where = f" at script line {out['line']} (`{out.get('source_line')}`)" if out.get("line") else ""
            note = ("The project file was NOT changed." if action != "create" else "No project file was written.") if out.get("stage") != "finish" else ""
            raise Cad3DError(f"The Blender script failed{where}: {short(out.get('error'), 1800)}\n{note} Fix the script and send it again.")
        self.blender_version = out.get("blender")
        summary = out.get("summary") or {}
        scale = float(summary.get("scale_length") or 1.0)
        bbox = summary.get("bbox_units")
        bbox_mm = None
        if bbox:       # Blender units -> millimetres through the scene's unit scale (1 BU = scale_length metres)
            bbox_mm = {k: [round(v * scale * 1000.0, 3) for v in bbox[k]] for k in ("min", "max", "size")}
        problems = list(summary.get("problems") or [])
        exports = [{"format": e["format"], "path": file_ops.rel(self.workspace, Path(e["path"])), "ok": e.get("ok"), **({"error": e["error"]} if e.get("error") else {})}
                   for e in out.get("exports") or []]
        png = None
        pv = out.get("preview") or {}
        if pv.get("path") and Path(pv["path"]).is_file():
            png = Path(pv["path"]).read_bytes()
        elif pv.get("error"):
            problems.append(pv["error"])
        live_png = self._look(view) if engine_mode == "live" else None
        result: Dict[str, Any] = {
            "engine": "blender", "mode": engine_mode, "blender": out.get("blender"), "path": file_ops.rel(self.workspace, project), "action": action,
            "objects": summary.get("objects"), "object_count": summary.get("geometry_object_count"), "triangles": summary.get("triangles"),
            "bbox_mm": bbox_mm, "bbox_units": bbox, "unit_system": summary.get("unit_system"), "scale_length": summary.get("scale_length"),
            "cameras": summary.get("cameras"), "lights": summary.get("lights"), "exports": exports, "problems": problems,
        }
        if summary.get("objects_truncated"):
            result["objects_truncated"] = summary["objects_truncated"]
        if backup:
            result["backup"] = file_ops.rel(self.workspace, backup)
        return {"result": result, "png": png, "preview_file": str(preview) if png else None, "live_png": live_png, "bbox_mm": bbox_mm, "parameters": None,
                "object_count": summary.get("geometry_object_count"), "objects": summary.get("objects")}

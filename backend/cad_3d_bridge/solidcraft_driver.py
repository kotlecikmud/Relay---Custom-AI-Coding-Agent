"""
SolidCraft driver: talks to `solidcraft-cli mcp` (stdio MCP) with the tools its documentation lists.

    new_design / open / save / export / set_parameter / batch (rollback + `expect`) / measure / inspect_design / screenshot
    list_commands / describe_command / skill_reference   (discovery: command ids are never hard-coded here)

Docs: https://github.com/tangency-labs/solidcraft/blob/main/docs/mcp.md
Every path sent to the server is absolute and inside the workspace, which is passed as `--allow-path` (SolidCraft refuses anything else).
"""
from __future__ import annotations

import json
import logging
import os
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

from backend.cad_3d_bridge import file_ops
from backend.cad_3d_bridge.manager import Cad3DConfig, Cad3DError, STARTUP_TIMEOUT_SECONDS, find_solidcraft, split_host_port
from backend.cad_3d_bridge.mcp_util import ToolResult, parse_tool_result, short
from backend.rea_bridge.mcp_client import McpError, McpStdioClient

logger = logging.getLogger(__name__)

REQUIRED_TOOLS = ("new_design", "open", "save", "export", "set_parameter", "batch", "measure", "screenshot")
MISSING_HINT = ("Install SolidCraft (https://solidcraft.io/download; the CLI is solidcraft-cli) or set its path in Settings -> 3D Modeling. "
                "Snap installs expose it as 'solidcraft.cli'.")


class SolidCraftDriver:
    def __init__(self, workspace: Path, cfg: Cad3DConfig):
        self.workspace = Path(workspace).resolve()
        self.cfg = cfg
        self._client: Optional[McpStdioClient] = None
        self._tools: Dict[str, Dict[str, Any]] = {}
        self._lock = threading.Lock()          # starting the server
        self._op_lock = threading.RLock()      # one design is open per server: operations must not interleave
        self.version: Optional[str] = None
        self.last_preview_error: Optional[str] = None

    # ---------------------------------------------------------------- lifecycle
    def argv(self) -> List[str]:
        cli = find_solidcraft(self.cfg.solidcraft_path)
        if not cli:
            raise Cad3DError("solidcraft-cli was not found. " + MISSING_HINT)
        argv = [cli, "mcp"]
        if self.cfg.solidcraft_mode == "bridged":
            host, port = split_host_port(self.cfg.solidcraft_connect, 27878)
            argv += ["--connect", f"{host}:{port}"]
        else:
            argv += ["--headless"]               # explicit: without it the CLI would attach to any running app it finds
        argv += ["--allow-path", str(self.workspace)]
        argv += ["--param-check", "warn"]        # typos in command parameters come back as `param_warnings` instead of being ignored
        return argv

    def _ensure(self) -> McpStdioClient:
        with self._lock:
            if self._client is not None and self._client.running:
                return self._client
            if self._client is not None:
                self._client.stop()
            client = McpStdioClient(self.argv(), cwd=str(self.workspace), env=dict(os.environ), client_name="relay", missing_hint=MISSING_HINT)
            try:
                client.start(timeout=STARTUP_TIMEOUT_SECONDS)
                listed = client.list_tools(timeout=60)
            except McpError as exc:
                client.stop()
                raise Cad3DError(f"Could not start SolidCraft: {exc}") from exc
            self._tools = {t["name"]: t for t in listed if isinstance(t, dict) and t.get("name")}
            missing = [n for n in REQUIRED_TOOLS if n not in self._tools]
            if missing:
                client.stop()
                raise Cad3DError(f"This SolidCraft build lacks the MCP tools {', '.join(missing)} (it offers: {', '.join(sorted(self._tools)[:30])}). "
                                 "Update SolidCraft to a current release.")
            self._client = client
            try:
                self.version = (self._call_raw("version", {}, 30).data or {}).get("version")
            except Cad3DError:
                self.version = None
            return client

    def stop(self) -> None:
        client, self._client = self._client, None
        if client is not None:
            client.stop()

    def status(self) -> Dict[str, Any]:
        return {"running": bool(self._client and self._client.running), "mode": self.cfg.solidcraft_mode, "version": self.version,
                "server": dict(self._client.server_info) if self._client else {}}

    # ---------------------------------------------------------------- raw calls
    def _call_raw(self, name: str, args: Dict[str, Any], timeout: Optional[float] = None) -> ToolResult:
        client = self._client or self._ensure()
        try:
            res = client.call_tool(name, args, timeout=float(timeout or self.cfg.call_timeout_seconds))
        except McpError as exc:
            raise Cad3DError(f"SolidCraft '{name}' failed: {exc}") from exc
        return parse_tool_result(res)

    def call(self, name: str, args: Optional[Dict[str, Any]] = None, timeout: Optional[float] = None, allow_error: bool = False) -> ToolResult:
        self._ensure()
        if name not in self._tools:
            raise Cad3DError(f"SolidCraft has no MCP tool '{name}'. Available: {', '.join(sorted(self._tools))}.")
        res = self._call_raw(name, args or {}, timeout)
        if res.is_error and not allow_error:
            raise Cad3DError(f"SolidCraft '{name}' reported an error: {res.message}")
        return res

    # ---------------------------------------------------------------- input normalisation
    @staticmethod
    def normalize_commands(commands: Any) -> List[Dict[str, Any]]:
        if isinstance(commands, str):
            try:
                commands = json.loads(commands)
            except ValueError:
                raise Cad3DError("commands_batch must be a JSON list of {command, params} objects.")
        if isinstance(commands, dict) and "commands" in commands:
            commands = commands["commands"]
        if not isinstance(commands, list):
            raise Cad3DError("commands_batch must be a list of {command, params} objects (see solidcraft_commands).")
        out: List[Dict[str, Any]] = []
        for i, step in enumerate(commands):
            if isinstance(step, str):
                step = {"command": step}
            if not isinstance(step, dict):
                raise Cad3DError(f"commands_batch[{i}] must be an object {{command, params}}.")
            cmd = step.get("command") or step.get("name") or step.get("id")
            if not cmd:
                raise Cad3DError(f"commands_batch[{i}] has no 'command'. Use ids from solidcraft_commands (e.g. 'solid.extrude').")
            params = step.get("params", step.get("parameters", step.get("args")))
            clean = {"command": str(cmd)}
            if params not in (None, {}):
                clean["params"] = params
            out.append(clean)
        return out

    @staticmethod
    def normalize_parameters(parameters: Any) -> List[Dict[str, Any]]:
        """{name: value} | {name: {value, unit, comment}} | [{name, value}] -> [{name, value, unit?, comment?}]"""
        if parameters in (None, "", {}, []):
            return []
        if isinstance(parameters, str):
            try:
                parameters = json.loads(parameters)
            except ValueError:
                raise Cad3DError("parameters must be a JSON object {name: value}.")
        items: List[Dict[str, Any]] = []
        if isinstance(parameters, dict):
            for name, spec in parameters.items():
                items.append({"name": str(name), **(spec if isinstance(spec, dict) else {"value": spec})})
        elif isinstance(parameters, list):
            items = [dict(p) for p in parameters if isinstance(p, dict)]
        else:
            raise Cad3DError("parameters must be an object {name: value}.")
        out = []
        for p in items:
            if not p.get("name") or p.get("value", p.get("expression")) in (None, ""):
                raise Cad3DError(f"Parameter {p!r} needs a name and a value (a number or an expression such as '40 mm').")
            entry = {"name": str(p["name"]), "value": p.get("value", p.get("expression"))}
            for k in ("unit", "comment"):
                if p.get(k):
                    entry[k] = p[k]
            out.append(entry)
        return out

    # ---------------------------------------------------------------- building blocks (call with _op_lock held)
    def _apply_parameters(self, params: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        applied = []
        for p in params:
            res = self.call("set_parameter", p)
            failing = (res.data or {}).get("errors") or (res.data or {}).get("failed")
            applied.append({"name": p["name"], "value": p["value"], **({"warning": short(failing)} if failing else {})})
        return applied

    def _run_batch(self, commands: List[Dict[str, Any]], expect: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        if not commands:
            return {"steps": 0}
        args: Dict[str, Any] = {"commands": commands, "rollback": True, "verbose": False}
        if expect:
            args["expect"] = expect
        res = self.call("batch", args, allow_error=True)
        data = res.data or {}
        failed = data.get("failed")
        if failed or data.get("ok") is False:
            f = failed if isinstance(failed, dict) else {}
            raise Cad3DError(
                f"SolidCraft batch failed at step {f.get('index', '?')} ({f.get('command', '?')}): {f.get('error') or res.message}. "
                f"rolled_back={data.get('rolled_back')}, so the design is back where the batch started. "
                "Fix that step (check its parameters with solidcraft_commands describe) and send the corrected batch.")
        verification: Dict[str, Any] = {}
        exp = data.get("expectation")
        if isinstance(exp, dict):
            verification = {"ok": bool(exp.get("ok")), "measured": exp.get("measured"), "expected": exp.get("expected"), "mismatch": exp.get("mismatch") or []}
        elif res.is_error:
            raise Cad3DError(f"SolidCraft batch reported an error: {res.message}")
        warnings = [w for r in data.get("results") or [] if isinstance(r, dict) for w in (r.get("param_warnings") or [])]
        out: Dict[str, Any] = {"steps": data.get("completed", len(commands))}
        if verification:
            out["verification"] = verification
        if warnings:
            out["param_warnings"] = warnings[:20]
        return out

    def _call_flexible(self, name: str, attempts: List[Dict[str, Any]]) -> ToolResult:
        """Optional arguments differ between SolidCraft releases: try the richest argument set first, then simpler ones, so a renamed option
        degrades the output instead of breaking the build. Returns the last result (possibly an error) when every attempt fails."""
        res = ToolResult(is_error=True, texts=["no attempt made"])
        for args in attempts:
            res = self.call(name, args, allow_error=True)
            if not res.is_error:
                return res
        return res

    def _measure(self) -> Dict[str, Any]:
        res = self._call_flexible("measure", [{"summary": True}, {}])
        d = res.data or {}
        bodies = d.get("bodies") if isinstance(d.get("bodies"), list) else []
        total = d.get("total") if isinstance(d.get("total"), dict) else {}
        boxes = [b.get("bbox") for b in bodies if isinstance(b, dict) and isinstance(b.get("bbox"), dict)]
        bbox = None
        if boxes:
            try:
                mins = [min(b["min"][i] for b in boxes) for i in range(3)]
                maxs = [max(b["max"][i] for b in boxes) for i in range(3)]
                bbox = {"min": [round(v, 4) for v in mins], "max": [round(v, 4) for v in maxs],
                        "size": [round(maxs[i] - mins[i], 4) for i in range(3)]}
            except (KeyError, IndexError, TypeError, ValueError):
                bbox = None
        volume = total.get("volume_mm3")
        problems: List[str] = []
        if res.is_error:
            problems.append(f"measure failed: {res.message}")
        if not bodies:
            problems.append("The design has no bodies (empty model). Add a solid feature (extrude, revolve, box ...).")
        if volume is not None and not volume > 0:
            problems.append("Total volume is 0: the bodies are empty or open surfaces.")
        for b in bodies:
            if isinstance(b, dict) and b.get("closed") is False:
                problems.append(f"Body '{b.get('name')}' is not closed (open surface, no volume).")
            if isinstance(b, dict) and b.get("error"):
                problems.append(f"Body '{b.get('name')}': {short(b['error'], 200)}")
        return {"body_count": d.get("body_count", len(bodies)), "volume_mm3": volume, "bbox_mm": bbox,
                "bodies": [{"name": b.get("name"), "volume_mm3": b.get("volume_mm3"), "faces": b.get("faces"), "closed": b.get("closed")}
                           for b in bodies[:30] if isinstance(b, dict)], "problems": problems}

    def _design_summary(self) -> Dict[str, Any]:
        res = self._call_flexible("inspect_design", [{"measure": False, "sketches": False, "joints": False, "timeline": "summary", "bodies": "names"}, {}])
        d = res.data or {}
        if res.is_error:
            return {}
        params = d.get("parameters")
        timeline = d.get("timeline")
        return {"parameters": params if params else None,
                "timeline": [{"name": f.get("name"), "type": f.get("type"), **({"error": f["error"]} if f.get("error") else {})}
                             for f in timeline[:80] if isinstance(f, dict)] if isinstance(timeline, list) else None}

    def _screenshot(self, view: str = "iso", width: int = 800, height: int = 600) -> Optional[bytes]:
        res = self._call_flexible("screenshot", [{"view": view, "source": "model", "grid": False, "width": width, "height": height}, {"view": view}, {}])
        self.last_preview_error = None if res.images else (res.message if res.is_error or res.texts else "the server returned no image")
        return res.images[0] if res.images else None

    def _export(self, project: Path, formats: List[str]) -> List[Dict[str, Any]]:
        out = []
        for fmt in formats:
            target = file_ops.export_path(project, fmt)
            res = self.call("export", {"path": str(target), "format": fmt}, allow_error=True)
            out.append({"format": fmt, "path": file_ops.rel(self.workspace, target), "ok": (not res.is_error) and target.is_file(),
                        **({"error": res.message} if res.is_error else {})})
        return out

    # ---------------------------------------------------------------- public operations
    def build(self, project: Path, commands: Any, parameters: Any, expect: Optional[Dict[str, Any]], formats: List[str],
              mode: str, view: str = "iso", overwrite: bool = False) -> Dict[str, Any]:
        """mode 'create' (new design) or 'modify' (open the existing .sc, apply parameter overrides and commands, save)."""
        cmds = self.normalize_commands(commands) if commands not in (None, "", []) else []
        params = self.normalize_parameters(parameters)
        if mode == "create" and not cmds:
            raise Cad3DError("commands_batch is empty. Send the modeling steps (sketch -> solid feature ...); see solidcraft_commands.")
        if mode == "modify" and not cmds and not params:
            raise Cad3DError("Nothing to change: give commands_batch and/or param_overrides.")
        with self._op_lock:
            self._ensure()
            backup = None
            if mode == "create":
                if project.exists() and not overwrite:
                    raise Cad3DError(f"{file_ops.rel(self.workspace, project)} already exists. Use modify_solidcraft_project to change it, or pass overwrite=true to replace it.")
                project.parent.mkdir(parents=True, exist_ok=True)
                self.call("new_design", {"name": project.stem})
            else:
                backup = file_ops.backup(project)
                self.call("open", {"path": str(project)})
            applied = self._apply_parameters(params)
            batch = self._run_batch(cmds, expect)
            metrics = self._measure()
            self.call("save", {"path": str(project), "overwrite": True})
            summary = self._design_summary()
            exports = self._export(project, formats)
            png = self._screenshot(view)
        result: Dict[str, Any] = {
            "engine": "solidcraft", "path": file_ops.rel(self.workspace, project), "action": mode,
            "parameters_set": applied, "steps_run": batch.get("steps"), **{k: v for k, v in batch.items() if k != "steps"},
            "measure": metrics, "exports": exports,
        }
        if summary.get("parameters"):
            result["parameter_table"] = summary["parameters"]
        if summary.get("timeline"):
            result["timeline"] = summary["timeline"]
        if backup:
            result["backup"] = file_ops.rel(self.workspace, backup)
        if png is None:
            result["preview_error"] = f"No preview could be rendered ({short(self.last_preview_error or 'unknown reason', 200)}); verify with the measurements instead."
        return {"result": result, "png": png, "bbox_mm": metrics.get("bbox_mm"), "parameters": summary.get("parameters"),
                "object_count": metrics.get("body_count")}

    def inspect(self, project: Path, view: str = "iso") -> Dict[str, Any]:
        with self._op_lock:
            self._ensure()
            self.call("open", {"path": str(project)})
            metrics = self._measure()
            summary = self._design_summary()
            png = self._screenshot(view)
        result = {"engine": "solidcraft", "path": file_ops.rel(self.workspace, project), "action": "inspect", "measure": metrics}
        if summary.get("parameters"):
            result["parameter_table"] = summary["parameters"]
        if summary.get("timeline"):
            result["timeline"] = summary["timeline"]
        if png is None:
            result["preview_error"] = f"No preview could be rendered ({short(self.last_preview_error or 'unknown reason', 200)})."
        return {"result": result, "png": png, "bbox_mm": metrics.get("bbox_mm"), "parameters": summary.get("parameters"),
                "object_count": metrics.get("body_count")}

    def catalog(self, action: str, query: str = "", command_id: str = "", skill: str = "", file: str = "", limit: int = 60) -> Dict[str, Any]:
        """Live command discovery: list / describe / skill. Nothing is cached or hard-coded, so new SolidCraft releases need no Relay change."""
        with self._op_lock:
            self._ensure()
            if action == "describe":
                if not command_id:
                    raise Cad3DError("describe needs command_id, e.g. 'solid.extrude'.")
                res = self.call("describe_command", {"id": command_id})
                return res.data or {"text": res.text}
            if action == "skill":
                args: Dict[str, Any] = {"skill": skill or "solidcraft-modeling"}
                if file:
                    args["file"] = file
                res = self.call("skill_reference", args)
                return {"skill": args["skill"], "text": res.text[:30000]}
            args = {"compact": True, "limit": max(1, min(int(limit), 200))}
            if query:
                args["filter"] = query
            res = self.call("list_commands", args)
            return res.data or {"text": res.text}

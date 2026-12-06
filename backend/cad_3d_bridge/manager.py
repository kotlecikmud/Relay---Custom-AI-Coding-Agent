"""
3D bridge manager: configuration (system_settings, prefix `cad3d_`), binary discovery, diagnostics and the per-project drivers.

Verified against the upstream documentation (not guessed):

* SolidCraft  - `solidcraft-cli mcp [--headless | --connect HOST:PORT] [--allow-path DIR]...` is an MCP server on stdio
  (JSON-RPC, one message per line). The app's control channel defaults to 127.0.0.1:27878 once "Let AI agents connect" is on.
  Tools: batch (rollback + `expect`), execute, measure, inspect_design, set_parameter, screenshot, export, open, save, new_design ...
  Source: https://github.com/tangency-labs/solidcraft/blob/main/docs/mcp.md
* Blender     - PyPI package `mcp-for-blender` (formerly `blender-mcp`), run as `uvx mcp-for-blender [--port N]`; it talks to the
  "MCP for Blender" add-on inside a RUNNING Blender (socket, default localhost:9876). Tools: execute_blender_code, look, get_scene_info ...
  It cannot start Blender, so a headless fallback (`blender --background --python`) is what makes file work reliable.
"""
from __future__ import annotations

import asyncio
import glob
import logging
import os
import shlex
import shutil
import socket
import subprocess
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

IS_WINDOWS = os.name == "nt"
IS_MAC = sys.platform == "darwin"
SETTING_PREFIX = "cad3d_"

DEFAULT_BLENDER_MCP_COMMAND = "uvx"
# `mcp-for-blender` is the current PyPI name; `uvx blender-mcp` still works upstream but is the old name.
DEFAULT_BLENDER_MCP_ARGS = "mcp-for-blender"
DEFAULT_BLENDER_PORT = 9876
DEFAULT_SOLIDCRAFT_COMMAND = "solidcraft-cli"
DEFAULT_SOLIDCRAFT_CONNECT = "127.0.0.1:27878"
STARTUP_TIMEOUT_SECONDS = 120
# SolidCraft's docs: one tool call can block up to 300 s before it reports "still running", so clients need a timeout above 330 s.
DEFAULT_CALL_TIMEOUT_SECONDS = 360

BLENDER_MODES = ("auto", "headless", "live")
SOLIDCRAFT_MODES = ("headless", "bridged")


class Cad3DError(RuntimeError):
    """Anything that goes wrong in the 3D bridge; the message is written for the model and the user."""


# ------------------------------------------------------------------------------------------------ config
@dataclass
class Cad3DConfig:
    enabled: bool = False
    blender_path: str = ""                      # blank = auto-detect
    blender_mode: str = "auto"                  # auto = live when the add-on port answers, else headless
    blender_mcp_command: str = DEFAULT_BLENDER_MCP_COMMAND
    blender_mcp_args: str = DEFAULT_BLENDER_MCP_ARGS
    blender_host: str = "localhost"
    blender_port: int = DEFAULT_BLENDER_PORT
    solidcraft_path: str = ""                   # blank = auto-detect
    solidcraft_mode: str = "headless"
    solidcraft_connect: str = DEFAULT_SOLIDCRAFT_CONNECT
    default_export_formats: str = "stl"
    call_timeout_seconds: int = DEFAULT_CALL_TIMEOUT_SECONDS
    vision_feedback: bool = True                # attach the preview render to the model's next step
    blender_live_safe_mode: bool = True         # BLENDER_MCP_SAFE_MODE=1: the add-on validates every script (no file / network / process access)

    def export_formats(self) -> List[str]:
        return [f.strip().lower().lstrip(".") for f in (self.default_export_formats or "").replace(";", ",").split(",") if f.strip()]

    def signature(self) -> tuple:
        return (self.blender_path, self.blender_mode, self.blender_mcp_command, self.blender_mcp_args, self.blender_host,
                self.blender_port, self.solidcraft_path, self.solidcraft_mode, self.solidcraft_connect, self.blender_live_safe_mode)

    def to_public(self) -> Dict[str, Any]:
        blender = find_blender(self.blender_path)
        sc = find_solidcraft(self.solidcraft_path)
        return {
            "enabled": self.enabled, "blender_path": self.blender_path, "blender_mode": self.blender_mode,
            "blender_mcp_command": self.blender_mcp_command, "blender_mcp_args": self.blender_mcp_args,
            "blender_host": self.blender_host, "blender_port": self.blender_port,
            "solidcraft_path": self.solidcraft_path, "solidcraft_mode": self.solidcraft_mode,
            "solidcraft_connect": self.solidcraft_connect, "default_export_formats": self.default_export_formats,
            "call_timeout_seconds": self.call_timeout_seconds, "vision_feedback": self.vision_feedback,
            "blender_live_safe_mode": self.blender_live_safe_mode,
            "detected_blender": blender, "detected_solidcraft": sc,
            "defaults": {"blender_port": DEFAULT_BLENDER_PORT, "solidcraft_connect": DEFAULT_SOLIDCRAFT_CONNECT,
                         "blender_mcp_args": DEFAULT_BLENDER_MCP_ARGS},
        }


_CONFIG_FIELDS = ("enabled", "blender_path", "blender_mode", "blender_mcp_command", "blender_mcp_args", "blender_host", "blender_port",
                  "solidcraft_path", "solidcraft_mode", "solidcraft_connect", "default_export_formats", "call_timeout_seconds",
                  "vision_feedback", "blender_live_safe_mode")
_BOOL_FIELDS = ("enabled", "vision_feedback", "blender_live_safe_mode")


def _truthy(value: Any) -> bool:
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def load_config(db) -> Cad3DConfig:
    from backend.database.models import SystemSetting
    rows = {r.key: r.value for r in db.query(SystemSetting).filter(SystemSetting.key.like(SETTING_PREFIX + "%")).all()}
    cfg = Cad3DConfig()

    def get(name: str, env: Optional[str] = None, default: Any = None) -> Any:
        value = rows.get(SETTING_PREFIX + name)
        if value in (None, "") and env:
            value = os.environ.get(env)
        return default if value in (None, "") else value

    cfg.enabled = _truthy(get("enabled", "CAD3D_ENABLED", "false"))             # opt-in: never on by default
    cfg.vision_feedback = _truthy(get("vision_feedback", None, "true"))
    cfg.blender_live_safe_mode = _truthy(get("blender_live_safe_mode", None, "true"))
    cfg.blender_path = str(get("blender_path", "BLENDER_PATH", "")).strip()
    cfg.blender_mode = str(get("blender_mode", None, cfg.blender_mode)).strip().lower()
    if cfg.blender_mode not in BLENDER_MODES:
        cfg.blender_mode = "auto"
    cfg.blender_mcp_command = str(get("blender_mcp_command", None, cfg.blender_mcp_command)).strip()
    cfg.blender_mcp_args = str(get("blender_mcp_args", None, cfg.blender_mcp_args)).strip()
    cfg.blender_host = str(get("blender_host", "BLENDER_HOST", cfg.blender_host)).strip()
    cfg.solidcraft_path = str(get("solidcraft_path", "SOLIDCRAFT_CLI", "")).strip()
    cfg.solidcraft_mode = str(get("solidcraft_mode", None, cfg.solidcraft_mode)).strip().lower()
    if cfg.solidcraft_mode not in SOLIDCRAFT_MODES:
        cfg.solidcraft_mode = "headless"
    cfg.solidcraft_connect = str(get("solidcraft_connect", None, cfg.solidcraft_connect)).strip()
    cfg.default_export_formats = str(get("default_export_formats", None, cfg.default_export_formats)).strip()
    for name, lo, hi, attr in (("blender_port", 1, 65535, "blender_port"), ("call_timeout_seconds", 30, 7200, "call_timeout_seconds")):
        try:
            setattr(cfg, attr, max(lo, min(int(get(name, "BLENDER_PORT" if name == "blender_port" else None, getattr(cfg, attr))), hi)))
        except (TypeError, ValueError):
            pass
    return cfg


def save_config(db, values: Dict[str, Any]) -> Cad3DConfig:
    from backend.database.models import SystemSetting
    for key, value in values.items():
        if key not in _CONFIG_FIELDS or value is None:
            continue
        if key == "blender_port":
            value = max(1, min(int(value), 65535))
        elif key == "call_timeout_seconds":
            value = max(30, min(int(value), 7200))
        elif key == "blender_mode" and str(value).lower() not in BLENDER_MODES:
            raise Cad3DError(f"blender_mode must be one of {', '.join(BLENDER_MODES)}")
        elif key == "solidcraft_mode" and str(value).lower() not in SOLIDCRAFT_MODES:
            raise Cad3DError(f"solidcraft_mode must be one of {', '.join(SOLIDCRAFT_MODES)}")
        elif key == "solidcraft_connect" and str(value).strip() and ":" not in str(value):
            raise Cad3DError("solidcraft_connect must look like HOST:PORT, e.g. 127.0.0.1:27878")
        text = ("true" if value else "false") if key in _BOOL_FIELDS else str(value).strip()
        name = SETTING_PREFIX + key
        row = db.query(SystemSetting).filter(SystemSetting.key == name).first()
        if row:
            row.value = text
        else:
            db.add(SystemSetting(key=name, value=text))
    db.commit()
    return load_config(db)


# ------------------------------------------------------------------------------------------------ binary discovery
def _is_file(p: Optional[str]) -> bool:
    return bool(p) and os.path.isfile(p)


def find_blender(configured: str = "") -> Optional[str]:
    """The Blender executable: the configured path (a file, or an install folder), $BLENDER_PATH, PATH, then the usual install places."""
    candidates: List[str] = []
    for raw in (configured, os.environ.get("BLENDER_PATH", "")):
        raw = (raw or "").strip().strip('"')
        if not raw:
            continue
        if os.path.isdir(raw):
            candidates += [os.path.join(raw, n) for n in ("blender.exe", "blender", "Blender", os.path.join("Contents", "MacOS", "Blender"))]
        else:
            candidates.append(raw)
    found = shutil.which("blender")
    if found:
        candidates.append(found)
    if IS_WINDOWS:
        for root in (os.environ.get("ProgramFiles", r"C:\Program Files"), os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")):
            candidates += sorted(glob.glob(os.path.join(root, "Blender Foundation", "Blender *", "blender.exe")), reverse=True)
        candidates += sorted(glob.glob(os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "Blender Foundation", "Blender *", "blender.exe")), reverse=True)
    elif IS_MAC:
        candidates += ["/Applications/Blender.app/Contents/MacOS/Blender"]
    else:
        candidates += ["/usr/bin/blender", "/usr/local/bin/blender", "/snap/bin/blender", os.path.expanduser("~/blender/blender")]
    return next((c for c in candidates if _is_file(c)), None)


def find_solidcraft(configured: str = "") -> Optional[str]:
    """solidcraft-cli: configured path, PATH, the Snap name `solidcraft.cli`, then the default Windows install folder."""
    candidates: List[str] = []
    raw = (configured or os.environ.get("SOLIDCRAFT_CLI", "")).strip().strip('"')
    if raw:
        if os.path.isdir(raw):
            candidates += [os.path.join(raw, "solidcraft-cli.exe"), os.path.join(raw, "solidcraft-cli")]
        else:
            candidates.append(raw)
    for name in ("solidcraft-cli", "solidcraft.cli"):
        found = shutil.which(name)
        if found:
            candidates.append(found)
    if IS_WINDOWS:
        for root in (os.environ.get("ProgramFiles", r"C:\Program Files"), os.environ.get("LOCALAPPDATA", "")):
            if root:
                candidates.append(os.path.join(root, "SolidCraft", "solidcraft-cli.exe"))
    return next((c for c in candidates if _is_file(c)), None)


def _run_version(argv: List[str], timeout: float = 20.0) -> Optional[str]:
    try:
        kwargs: Dict[str, Any] = {}
        if IS_WINDOWS:
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        out = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, encoding="utf-8", errors="replace", **kwargs)
        text = (out.stdout or out.stderr or "").strip()
        return text.splitlines()[0][:120] if text else None
    except Exception:
        return None


def port_open(host: str, port: int, timeout: float = 0.6) -> bool:
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except (OSError, ValueError):
        return False


def split_host_port(value: str, default_port: int) -> tuple:
    value = (value or "").strip()
    if ":" in value:
        host, _, port = value.rpartition(":")
        try:
            return host or "127.0.0.1", int(port)
        except ValueError:
            pass
    return value or "127.0.0.1", default_port


def resolve_blender_mode(cfg: Cad3DConfig) -> str:
    """'live' (drive the open Blender through the add-on) or 'headless'. `auto` picks live only when the add-on's port answers."""
    if cfg.blender_mode in ("live", "headless"):
        return cfg.blender_mode
    return "live" if port_open(cfg.blender_host, cfg.blender_port) else "headless"


def diagnose(cfg: Cad3DConfig) -> Dict[str, Any]:
    """Cheap checks that start no MCP server: binaries, versions, ports, uvx."""
    checks: List[Dict[str, Any]] = []
    blender = find_blender(cfg.blender_path)
    checks.append({"id": "blender", "engine": "blender", "label": "Blender executable", "ok": bool(blender),
                   "detail": (f"{blender} ({_run_version([blender, '--version']) or 'version unknown'})") if blender
                   else "Not found. Install Blender 3.0+ (headless work) or set the path in Settings -> 3D Modeling."})
    uvx = shutil.which(cfg.blender_mcp_command) or (cfg.blender_mcp_command if _is_file(cfg.blender_mcp_command) else None)
    live = port_open(cfg.blender_host, cfg.blender_port)
    checks.append({"id": "blender_addon", "engine": "blender", "label": f"'MCP for Blender' add-on on {cfg.blender_host}:{cfg.blender_port}",
                   "ok": live, "optional": True,
                   "detail": "Add-on server is answering: live mode is available." if live else
                   "Not answering. Only needed for live mode: in Blender enable 'Interface: MCP for Blender' and press Start MCP Server (N panel)."})
    checks.append({"id": "uvx", "engine": "blender", "label": f"Launcher '{cfg.blender_mcp_command}' (runs {cfg.blender_mcp_args})", "ok": bool(uvx),
                   "optional": True,
                   "detail": uvx or "Not found. Only needed for live mode: install uv (https://docs.astral.sh/uv/) so `uvx mcp-for-blender` works."})
    sc = find_solidcraft(cfg.solidcraft_path)
    checks.append({"id": "solidcraft", "engine": "solidcraft", "label": "solidcraft-cli", "ok": bool(sc),
                   "detail": (f"{sc} ({_run_version([sc, '--version']) or 'version unknown'})") if sc
                   else "Not found. Install SolidCraft (https://solidcraft.io/download) or set the path in Settings -> 3D Modeling."})
    if cfg.solidcraft_mode == "bridged":
        host, port = split_host_port(cfg.solidcraft_connect, 27878)
        up = port_open(host, port)
        checks.append({"id": "solidcraft_app", "engine": "solidcraft", "label": f"SolidCraft app control channel {host}:{port}", "ok": up,
                       "detail": "Reachable." if up else "Not listening. Start SolidCraft and turn on Preferences > Assistant > Agents through MCP > "
                                                     f"'Let AI agents connect' (or run `solidcraft --control {port}`)."})
    required_ok = [c["ok"] for c in checks if not c.get("optional") and c["engine"] in _wanted_engines(cfg, checks)]
    return {"ready": bool(any(c["ok"] for c in checks if c["id"] in ("blender", "solidcraft"))) and all(required_ok),
            "engines": {"blender": bool(blender), "solidcraft": bool(sc)}, "blender_live": live, "checks": checks}


def _wanted_engines(cfg: Cad3DConfig, checks: List[Dict[str, Any]]) -> set:
    # A missing engine is only a failure when it is the only one: either engine alone is enough to model.
    have = {c["engine"] for c in checks if c["id"] in ("blender", "solidcraft") and c["ok"]}
    return have or {"blender", "solidcraft"}


# ------------------------------------------------------------------------------------------------ bridge
class Cad3DBridge:
    """Per project: lazily created drivers for both engines. All blocking work runs in threads (like ReaBridge)."""

    def __init__(self, project_id: str, workspace: Path, cfg: Cad3DConfig):
        self.project_id = project_id
        self.workspace = Path(workspace).resolve()
        self.cfg = cfg
        self._lock = threading.Lock()
        self._solidcraft = None
        self._blender = None

    @property
    def solidcraft(self):
        from backend.cad_3d_bridge.solidcraft_driver import SolidCraftDriver
        with self._lock:
            if self._solidcraft is None:
                self._solidcraft = SolidCraftDriver(self.workspace, self.cfg)
            return self._solidcraft

    @property
    def blender(self):
        from backend.cad_3d_bridge.blender_driver import BlenderDriver
        with self._lock:
            if self._blender is None:
                self._blender = BlenderDriver(self.workspace, self.cfg)
            return self._blender

    async def stop(self) -> None:
        drivers = [d for d in (self._solidcraft, self._blender) if d is not None]
        self._solidcraft = self._blender = None
        for d in drivers:
            await asyncio.to_thread(d.stop)

    def status(self) -> Dict[str, Any]:
        return {"solidcraft": self._solidcraft.status() if self._solidcraft else {"running": False},
                "blender": self._blender.status() if self._blender else {"running": False}}


class Cad3DManager:
    def __init__(self):
        self._bridges: Dict[str, Cad3DBridge] = {}

    def bridge(self, project_id: str, workspace: Path, cfg: Cad3DConfig) -> Cad3DBridge:
        existing = self._bridges.get(project_id)
        if existing is not None and existing.cfg.signature() == cfg.signature() and existing.workspace == Path(workspace).resolve():
            existing.cfg = cfg
            return existing
        if existing is not None:
            threading.Thread(target=lambda: asyncio.run(existing.stop()), daemon=True).start()
        bridge = Cad3DBridge(project_id, workspace, cfg)
        self._bridges[project_id] = bridge
        return bridge

    def running_status(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {}
        for pid, b in self._bridges.items():
            out[pid] = b.status()
        return out

    async def stop_all(self) -> None:
        bridges, self._bridges = list(self._bridges.values()), {}
        for b in bridges:
            try:
                await b.stop()
            except Exception:  # pragma: no cover
                logger.debug("failed to stop 3D bridge", exc_info=True)


cad3d_manager = Cad3DManager()

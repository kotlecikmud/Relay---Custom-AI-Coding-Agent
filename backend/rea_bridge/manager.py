"""
REA bridge manager: configuration (stored in system_settings, prefix `rea_`) and the lifecycle of the `rea-agents` MCP server.

REA is a Node.js MCP server (`npx rea-agents mcp`). One server process is started lazily per Relay project (REA keeps its
analysis sessions / retained Evidence per connection) with the project workspace as working directory, and kept alive.
"""
from __future__ import annotations

import asyncio
import logging
import os
import shlex
import shutil
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

from backend.rea_bridge.mcp_client import McpError, McpStdioClient

logger = logging.getLogger(__name__)

IS_WINDOWS = os.name == "nt"
SETTING_PREFIX = "rea_"
# Pinned on purpose: `npx -y rea-agents@latest` would run whatever was published last. Change it in Settings -> REA to update.
DEFAULT_ARGS = "-y rea-agents@6.10.1 mcp"
STARTUP_TIMEOUT_SECONDS = 180      # first run: npx downloads the package
LIST_TIMEOUT_SECONDS = 120


class ReaError(RuntimeError):
    """Raised for anything that goes wrong with REA; the message is written for the model and the user."""


# ------------------------------------------------------------------------------------------------ config
@dataclass
class ReaConfig:
    enabled: bool = False
    command: str = "npx"
    args: str = DEFAULT_ARGS
    call_timeout_seconds: int = 600

    def argv(self) -> List[str]:
        parts = shlex.split(self.args or "", posix=not IS_WINDOWS)
        parts = [p[1:-1] if len(p) >= 2 and p[0] == p[-1] and p[0] in "\"'" else p for p in parts]
        cmd = (self.command or "npx").strip()
        if IS_WINDOWS and cmd.lower() in ("npx", "node", "npm", "bunx", "bun"):
            cmd = shutil.which(cmd) or cmd          # npx is npx.cmd on Windows; Popen needs the resolved name
        elif not os.path.isabs(cmd):
            cmd = shutil.which(cmd) or cmd
        return [cmd, *parts]

    def signature(self) -> tuple:
        return (self.command, self.args)

    def to_public(self) -> Dict[str, Any]:
        return {"enabled": self.enabled, "command": self.command, "args": self.args,
                "call_timeout_seconds": self.call_timeout_seconds,
                "command_line": " ".join(self.argv()), "default_args": DEFAULT_ARGS,
                "command_found": bool(shutil.which(self.command) or os.path.isfile(self.command))}


_CONFIG_FIELDS = ("enabled", "command", "args", "call_timeout_seconds")


def load_config(db) -> ReaConfig:
    from backend.database.models import SystemSetting
    rows = {r.key: r.value for r in db.query(SystemSetting).filter(SystemSetting.key.like(SETTING_PREFIX + "%")).all()}
    cfg = ReaConfig()
    cfg.command = (rows.get(SETTING_PREFIX + "command") or os.environ.get("REA_COMMAND") or cfg.command).strip()
    cfg.args = (rows.get(SETTING_PREFIX + "args") or os.environ.get("REA_ARGS") or cfg.args).strip()
    try:
        cfg.call_timeout_seconds = int(rows.get(SETTING_PREFIX + "call_timeout_seconds") or cfg.call_timeout_seconds)
    except (TypeError, ValueError):
        pass
    value = rows.get(SETTING_PREFIX + "enabled", os.environ.get("REA_ENABLED", ""))
    cfg.enabled = str(value).strip().lower() in ("1", "true", "yes", "on")   # opt-in: never on by default
    return cfg


def save_config(db, values: Dict[str, Any]) -> ReaConfig:
    from backend.database.models import SystemSetting
    for key, value in values.items():
        if key not in _CONFIG_FIELDS or value is None:
            continue
        if key == "call_timeout_seconds":
            value = max(30, min(int(value), 7200))
        name = SETTING_PREFIX + key
        text = ("true" if value else "false") if key == "enabled" else str(value).strip()
        row = db.query(SystemSetting).filter(SystemSetting.key == name).first()
        if row:
            row.value = text
        else:
            db.add(SystemSetting(key=name, value=text))
    db.commit()
    return load_config(db)


# ------------------------------------------------------------------------------------------------ bridge
class ReaBridge:
    """One MCP connection to REA for one project. All blocking work runs in threads."""

    def __init__(self, project_id: str, workspace: Path, cfg: ReaConfig):
        self.project_id = project_id
        self.workspace = Path(workspace)
        self.cfg = cfg
        self._client: Optional[McpStdioClient] = None
        self._lock = threading.Lock()
        self._tools: Optional[Dict[str, Dict[str, Any]]] = None

    @property
    def running(self) -> bool:
        return self._client is not None and self._client.running

    def _ensure_client(self) -> McpStdioClient:
        with self._lock:
            if self._client is not None and self._client.running:
                return self._client
            if self._client is not None:
                self._client.stop()
            self._tools = None
            client = McpStdioClient(self.cfg.argv(), cwd=str(self.workspace) if self.workspace.is_dir() else None,
                                    env=dict(os.environ), client_name="relay")
            try:
                client.start(timeout=STARTUP_TIMEOUT_SECONDS)
            except McpError as exc:
                raise ReaError(f"Could not start REA: {exc}") from exc
            self._client = client
            return client

    def _tools_blocking(self, refresh: bool = False) -> Dict[str, Dict[str, Any]]:
        client = self._ensure_client()
        if self._tools is None or refresh:
            try:
                listed = client.list_tools(timeout=LIST_TIMEOUT_SECONDS)
            except McpError as exc:
                raise ReaError(f"REA did not list its tools: {exc}") from exc
            self._tools = {t["name"]: t for t in listed if isinstance(t, dict) and t.get("name")}
        return self._tools

    def _call_blocking(self, name: str, arguments: Dict[str, Any], timeout: float) -> Dict[str, Any]:
        client = self._ensure_client()
        try:
            return client.call_tool(name, arguments, timeout=timeout)
        except McpError as exc:
            raise ReaError(str(exc)) from exc

    # cached view for the (synchronous) approval check; None when the tool list was never fetched
    def cached_tool(self, name: str) -> Optional[Dict[str, Any]]:
        return (self._tools or {}).get(name)

    async def tools(self, refresh: bool = False) -> Dict[str, Dict[str, Any]]:
        return await asyncio.to_thread(self._tools_blocking, refresh)

    async def call_tool(self, name: str, arguments: Dict[str, Any], timeout: Optional[float] = None) -> Dict[str, Any]:
        return await asyncio.to_thread(self._call_blocking, name, arguments, float(timeout or self.cfg.call_timeout_seconds))

    async def stop(self) -> None:
        client, self._client = self._client, None
        self._tools = None
        if client is not None:
            await asyncio.to_thread(client.stop)

    def server_info(self) -> Dict[str, Any]:
        return dict(self._client.server_info) if self._client else {}


class ReaManager:
    def __init__(self):
        self._bridges: Dict[str, ReaBridge] = {}

    def bridge(self, project_id: str, workspace: Path, cfg: ReaConfig) -> ReaBridge:
        existing = self._bridges.get(project_id)
        if existing is not None and existing.cfg.signature() == cfg.signature() and existing.workspace == Path(workspace):
            existing.cfg = cfg   # timeouts may change without a restart
            return existing
        if existing is not None and existing._client is not None:     # command changed: drop the old process
            threading.Thread(target=existing._client.stop, daemon=True).start()
        bridge = ReaBridge(project_id, workspace, cfg)
        self._bridges[project_id] = bridge
        return bridge

    async def stop_all(self) -> None:
        bridges, self._bridges = list(self._bridges.values()), {}
        for b in bridges:
            try:
                await b.stop()
            except Exception:  # pragma: no cover
                logger.debug("failed to stop REA bridge", exc_info=True)


rea_manager = ReaManager()


def diagnose(cfg: ReaConfig) -> Dict[str, Any]:
    """Cheap checks that do not start REA: is the launcher on PATH, is Node new enough."""
    checks: List[Dict[str, Any]] = []
    launcher = shutil.which(cfg.command) or (cfg.command if os.path.isfile(cfg.command) else None)
    checks.append({"id": "command", "label": f"Launcher '{cfg.command}'", "ok": bool(launcher),
                   "detail": launcher or f"'{cfg.command}' was not found on PATH. Install Node.js 22+ (includes npx)."})
    node = shutil.which("node")
    node_detail, node_ok = "node was not found on PATH (REA needs Node.js 22.23+, 24.22+ or 26.12+).", False
    if node:
        try:
            import subprocess
            out = subprocess.run([node, "--version"], capture_output=True, text=True, timeout=10).stdout.strip()
            major = int(out.lstrip("v").split(".")[0])
            node_ok, node_detail = major >= 22, f"{out}" + ("" if major >= 22 else " - too old, REA needs Node.js 22.23+")
        except Exception as exc:
            node_detail = f"could not run node: {exc}"
    checks.append({"id": "node", "label": "Node.js", "ok": node_ok, "detail": node_detail})
    return {"ready": all(c["ok"] for c in checks), "checks": checks}

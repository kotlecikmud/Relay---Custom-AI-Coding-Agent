"""
Minimal Model Context Protocol client for stdio servers (newline-delimited JSON-RPC 2.0).

Why not the official SDK: Relay only needs initialize / tools/list / tools/call, and a blocking implementation (subprocess +
reader threads, like the Ghidra bridge) works on Windows where uvicorn's reloader installs an event loop that cannot spawn
asyncio subprocesses. Everything here is thread-safe; async callers wrap it with asyncio.to_thread.
"""
from __future__ import annotations

import concurrent.futures
import itertools
import json
import logging
import os
import subprocess
import threading
from collections import deque
from typing import Any, Deque, Dict, List, Optional

logger = logging.getLogger(__name__)

IS_WINDOWS = os.name == "nt"
PROTOCOL_VERSION = "2025-06-18"


class McpError(RuntimeError):
    """Anything that goes wrong talking to an MCP server; the message is written for the model and the user."""

    def __init__(self, message: str, code: Optional[int] = None):
        super().__init__(message)
        self.code = code


class McpStdioClient:
    def __init__(self, command: List[str], cwd: Optional[str] = None, env: Optional[Dict[str, str]] = None,
                 client_name: str = "relay", client_version: str = "1.0", missing_hint: Optional[str] = None):
        self.command = list(command)
        self.missing_hint = missing_hint     # shown when the executable does not exist (default: the REA / Node.js hint)
        self.cwd = cwd
        self.env = env
        self.client_info = {"name": client_name, "version": client_version}
        self.server_info: Dict[str, Any] = {}
        self.server_capabilities: Dict[str, Any] = {}
        self.protocol_version: Optional[str] = None
        self._proc: Optional[subprocess.Popen] = None
        self._ids = itertools.count(1)
        self._pending: Dict[int, concurrent.futures.Future] = {}
        self._pending_lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._stderr: Deque[str] = deque(maxlen=60)
        self._closed_reason: Optional[str] = None

    # ------------------------------------------------------------------ lifecycle
    @property
    def running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None and self._closed_reason is None

    def stderr_tail(self, lines: int = 15) -> str:
        return "\n".join(list(self._stderr)[-lines:])

    def start(self, timeout: float = 120.0) -> Dict[str, Any]:
        """Spawn the server and perform the initialize handshake. Returns the server's initialize result."""
        if self.running:
            return {"serverInfo": self.server_info, "capabilities": self.server_capabilities}
        self._closed_reason = None
        self._stderr.clear()
        kwargs: Dict[str, Any] = {}
        if IS_WINDOWS:
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            self._proc = subprocess.Popen(
                self.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                cwd=self.cwd, env=self.env, text=True, encoding="utf-8", errors="replace", bufsize=1, **kwargs)
        except FileNotFoundError:
            raise McpError(f"Could not start '{self.command[0]}': command not found. "
                           + (self.missing_hint or "Install Node.js 22+ (it provides npx) or fix the command in Settings -> REA."))
        except OSError as exc:
            raise McpError(f"Could not start the MCP server ({' '.join(self.command)}): {exc}")
        proc = self._proc
        threading.Thread(target=self._read_stdout, args=(proc,), daemon=True, name="mcp-stdout").start()
        threading.Thread(target=self._read_stderr, args=(proc,), daemon=True, name="mcp-stderr").start()
        try:
            result = self.request("initialize", {"protocolVersion": PROTOCOL_VERSION, "capabilities": {},
                                                 "clientInfo": self.client_info}, timeout=timeout)
        except McpError:
            self.stop()
            raise
        self.server_info = result.get("serverInfo") or {}
        self.server_capabilities = result.get("capabilities") or {}
        self.protocol_version = result.get("protocolVersion")
        self.notify("notifications/initialized")
        return result

    def stop(self) -> None:
        proc, self._proc = self._proc, None
        self._closed_reason = self._closed_reason or "stopped"
        self._fail_pending(McpError("The MCP server was stopped."))
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()
        except Exception:
            pass
        try:
            proc.wait(timeout=3)
        except Exception:
            try:
                proc.terminate()
                proc.wait(timeout=3)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    # ------------------------------------------------------------------ JSON-RPC
    def _send(self, obj: Dict[str, Any]) -> None:
        proc = self._proc
        if proc is None or proc.stdin is None or proc.poll() is not None:
            raise McpError(self._exit_message())
        data = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
        with self._write_lock:
            try:
                proc.stdin.write(data + "\n")
                proc.stdin.flush()
            except (BrokenPipeError, OSError, ValueError):
                raise McpError(self._exit_message())

    def notify(self, method: str, params: Optional[Dict[str, Any]] = None) -> None:
        msg: Dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        self._send(msg)

    def request(self, method: str, params: Optional[Dict[str, Any]] = None, timeout: float = 60.0) -> Dict[str, Any]:
        req_id = next(self._ids)
        fut: concurrent.futures.Future = concurrent.futures.Future()
        with self._pending_lock:
            self._pending[req_id] = fut
        msg: Dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            msg["params"] = params
        try:
            self._send(msg)
            return fut.result(timeout=timeout)
        except concurrent.futures.TimeoutError:
            with self._pending_lock:
                self._pending.pop(req_id, None)
            try:
                self.notify("notifications/cancelled", {"requestId": req_id, "reason": "client timeout"})
            except McpError:
                pass
            raise McpError(f"The MCP server did not answer '{method}' within {int(timeout)} s.")
        except McpError:
            with self._pending_lock:
                self._pending.pop(req_id, None)
            raise

    # ------------------------------------------------------------------ MCP operations
    def list_tools(self, timeout: float = 60.0) -> List[Dict[str, Any]]:
        tools: List[Dict[str, Any]] = []
        cursor: Optional[str] = None
        for _ in range(50):  # pagination guard
            res = self.request("tools/list", {"cursor": cursor} if cursor else {}, timeout=timeout)
            tools.extend(res.get("tools") or [])
            cursor = res.get("nextCursor")
            if not cursor:
                break
        return tools

    def call_tool(self, name: str, arguments: Optional[Dict[str, Any]] = None, timeout: float = 600.0) -> Dict[str, Any]:
        return self.request("tools/call", {"name": name, "arguments": arguments or {}}, timeout=timeout)

    # ------------------------------------------------------------------ reader threads
    def _exit_message(self) -> str:
        code = self._proc.poll() if self._proc is not None else None
        tail = self.stderr_tail()
        msg = "The MCP server is not running" + (f" (exit code {code})" if code is not None else "") + "."
        return msg + (f" Last output:\n{tail}" if tail else "")

    def _fail_pending(self, exc: Exception) -> None:
        with self._pending_lock:
            pending, self._pending = self._pending, {}
        for fut in pending.values():
            if not fut.done():
                fut.set_exception(exc)

    def _read_stderr(self, proc: subprocess.Popen) -> None:
        try:
            for line in proc.stderr:  # type: ignore[union-attr]
                line = line.rstrip()
                if line:
                    self._stderr.append(line[:500])
        except Exception:
            pass

    def _read_stdout(self, proc: subprocess.Popen) -> None:
        try:
            for line in proc.stdout:  # type: ignore[union-attr]
                line = line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except ValueError:
                    logger.debug("non-JSON line on MCP stdout: %.200s", line)
                    continue
                if isinstance(msg, dict):
                    self._dispatch(msg)
        except Exception as exc:  # pragma: no cover - defensive
            logger.debug("MCP reader stopped: %s", exc)
        finally:
            if proc is self._proc or self._proc is None:
                self._closed_reason = self._closed_reason or "exited"
            try:
                proc.wait(timeout=2)
            except Exception:
                pass
            self._fail_pending(McpError(self._exit_message_for(proc)))

    def _exit_message_for(self, proc: subprocess.Popen) -> str:
        tail = self.stderr_tail()
        msg = f"The MCP server exited (code {proc.poll()})."
        return msg + (f" Last output:\n{tail}" if tail else "")

    def _dispatch(self, msg: Dict[str, Any]) -> None:
        if "method" not in msg:  # a response to one of our requests
            with self._pending_lock:
                fut = self._pending.pop(msg.get("id"), None)  # type: ignore[arg-type]
            if fut is None or fut.done():
                return
            if "error" in msg and msg["error"] is not None:
                err = msg["error"] if isinstance(msg["error"], dict) else {"message": str(msg["error"])}
                fut.set_exception(McpError(str(err.get("message") or "MCP error"), err.get("code")))
            else:
                result = msg.get("result")
                fut.set_result(result if isinstance(result, dict) else {})
            return
        if "id" in msg:  # a request from the server: answer what is trivial, refuse the rest (we declare no capabilities)
            try:
                if msg["method"] == "ping":
                    self._send({"jsonrpc": "2.0", "id": msg["id"], "result": {}})
                else:
                    self._send({"jsonrpc": "2.0", "id": msg["id"],
                                "error": {"code": -32601, "message": f"Method not supported by this client: {msg['method']}"}})
            except McpError:
                pass
        # notifications (progress, logging, list_changed ...) are ignored

import asyncio
import os
import signal
import subprocess
import sys
from pathlib import Path
from typing import Dict, Any, Optional
from backend.security.manager import security_manager

IS_WINDOWS = os.name == "nt"


def shell_description() -> str:
    """Tell the model which shell its commands run in (cmd.exe vs sh behave very differently)."""
    if IS_WINDOWS:
        return "Windows cmd.exe (use 'dir', 'type', '&&'; no 'ls', 'cat', 'grep', 'export'; python is 'python')"
    return "POSIX sh/bash"


def decode_output(data: bytes) -> str:
    """Decode console output: UTF-8 first, then the Windows OEM / locale code page."""
    if not data:
        return ""
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        pass
    encodings = []
    if IS_WINDOWS:
        try:
            import ctypes
            encodings.append(f"cp{ctypes.windll.kernel32.GetOEMCP()}")
        except Exception:
            pass
    import locale
    encodings.append(locale.getpreferredencoding(False))
    for enc in encodings:
        try:
            return data.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", errors="replace")


def kill_process_tree(process: subprocess.Popen) -> None:
    try:
        if IS_WINDOWS:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(process.pid)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10,
            )
        else:
            os.killpg(os.getpgid(process.pid), signal.SIGKILL)
    except Exception:
        try:
            process.kill()
        except Exception:
            pass


class TerminalRunner:
    def __init__(self, workspace_path: Path):
        self.workspace_path = Path(workspace_path).resolve()

    def _run_blocking(self, command: str, timeout: int, env: Dict[str, str]) -> Dict[str, Any]:
        """
        Blocking execution, meant to run in a worker thread. Uses plain subprocess instead of
        asyncio subprocesses: those raise NotImplementedError on Windows when the event loop
        is a SelectorEventLoop (which is what uvicorn's reloader uses), and POSIX-only options
        like os.setsid crash outright on Windows.
        """
        popen_kwargs: Dict[str, Any] = {}
        if IS_WINDOWS:
            popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            popen_kwargs["start_new_session"] = True  # own process group for clean cancellation

        process = subprocess.Popen(
            command,
            shell=True,
            cwd=str(self.workspace_path),
            stdin=subprocess.DEVNULL,  # commands that wait for input fail fast instead of hanging
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            env=env,
            **popen_kwargs,
        )
        try:
            stdout_data, _ = process.communicate(timeout=timeout)
            return {"returncode": process.returncode, "data": stdout_data or b"", "timed_out": False}
        except subprocess.TimeoutExpired:
            kill_process_tree(process)
            try:
                partial, _ = process.communicate(timeout=5)
            except Exception:
                partial = b""
            return {"returncode": -1, "data": partial or b"", "timed_out": True}

    async def run_command(
        self,
        command: str,
        timeout: int = 60,
        max_output_length: int = 50000,
        env_vars: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        """
        Executes a shell command inside the workspace with security validation,
        timeout control, and output truncation. Works on Windows, Linux and macOS.
        """
        # Validate command against destructive commands
        if not security_manager.validate_command(command):
            return {
                "exit_code": -1,
                "output": "Command rejected: Contains potentially hazardous command pattern.",
                "truncated": False,
                "timed_out": False,
            }

        # Validate that workspace is safe
        try:
            security_manager.validate_workspace_path(self.workspace_path, self.workspace_path)
        except PermissionError as e:
            return {
                "exit_code": -1,
                "output": f"Security violation: {str(e)}",
                "truncated": False,
                "timed_out": False,
            }

        try:
            timeout = max(1, min(int(timeout), 600))
        except (TypeError, ValueError):
            timeout = 60

        env = os.environ.copy()
        env.setdefault("PYTHONIOENCODING", "utf-8")  # python scripts print UTF-8, not the console code page
        env.setdefault("PYTHONUTF8", "1")
        env["GIT_TERMINAL_PROMPT"] = "0"             # git must never wait for credentials
        env["GIT_EDITOR"] = "true"                   # ...or for an editor
        if env_vars:
            env.update(env_vars)

        if not self.workspace_path.is_dir():
            return {
                "exit_code": -1,
                "output": f"Workspace folder does not exist: {self.workspace_path}",
                "truncated": False,
                "timed_out": False,
            }

        try:
            result = await asyncio.to_thread(self._run_blocking, command, timeout, env)
        except Exception as e:
            return {
                "exit_code": -1,
                "output": f"Failed to execute command: {type(e).__name__}: {e}",
                "truncated": False,
                "timed_out": False,
            }

        output_str = decode_output(result["data"])
        truncated = False
        if len(output_str) > max_output_length:
            output_str = output_str[:max_output_length] + "\n[OUTPUT TRUNCATED DUE TO SIZE LIMIT]"
            truncated = True

        if result["timed_out"]:
            output_str = (output_str + f"\nCommand timed out after {timeout} seconds.").strip()
        return {
            "exit_code": result["returncode"],
            "output": output_str,
            "truncated": truncated,
            "timed_out": result["timed_out"],
        }

"""
Ghidra bridge manager: configuration, environment diagnostics and the lifecycle of the worker process.

One worker process per Relay project (its Ghidra project directory lives under data/ghidra/<project_id>), started
lazily on the first Ghidra tool call and kept alive afterwards so decompiling / listing is instant.

Everything here is blocking-IO based (subprocess + threads) on purpose: on Windows uvicorn's reloader installs an event
loop that cannot spawn asyncio subprocesses.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import glob
import itertools
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from backend.config.settings import settings

logger = logging.getLogger(__name__)

IS_WINDOWS = os.name == "nt"
WORKER_SCRIPT = Path(__file__).with_name("worker.py")
STARTUP_TIMEOUT_SECONDS = 240      # JVM + Ghidra start (cold disk on Windows can take a minute)
DEFAULT_CALL_TIMEOUT_SECONDS = 180
SETTING_PREFIX = "ghidra_"


class GhidraError(RuntimeError):
    """Raised for anything that goes wrong with Ghidra; the message is written for the model and the user."""


# ------------------------------------------------------------------------------------------------ config
@dataclass
class GhidraConfig:
    enabled: bool = False
    install_dir: str = ""
    java_home: str = ""           # optional: a JDK to use instead of the one on PATH / JAVA_HOME
    python: str = ""              # python that has pyghidra installed (default: the one running Relay)
    max_heap_mb: int = 2048
    projects_dir: str = ""        # default: <data_dir>/ghidra

    def effective_python(self) -> str:
        return self.python.strip() or sys.executable

    def effective_projects_dir(self) -> Path:
        return Path(self.projects_dir.strip()) if self.projects_dir.strip() else Path(settings.data_dir).resolve() / "ghidra"

    def to_public(self) -> Dict[str, Any]:
        return {
            "enabled": self.enabled, "install_dir": self.install_dir, "java_home": self.java_home,
            "python": self.python, "max_heap_mb": self.max_heap_mb, "projects_dir": self.projects_dir,
            "effective_python": self.effective_python(), "effective_projects_dir": str(self.effective_projects_dir()),
        }


_CONFIG_FIELDS = ("enabled", "install_dir", "java_home", "python", "max_heap_mb", "projects_dir")


def load_config(db) -> GhidraConfig:
    """Settings saved in the UI win over environment variables (GHIDRA_INSTALL_DIR / GHIDRA_ENABLED)."""
    from backend.database.models import SystemSetting
    rows = {r.key: r.value for r in db.query(SystemSetting).filter(SystemSetting.key.like(SETTING_PREFIX + "%")).all()}
    cfg = GhidraConfig()
    install = rows.get(SETTING_PREFIX + "install_dir") or os.environ.get("GHIDRA_INSTALL_DIR") or getattr(settings, "ghidra_install_dir", "") or ""
    cfg.install_dir = str(install or "")
    cfg.java_home = rows.get(SETTING_PREFIX + "java_home", "") or ""
    cfg.python = rows.get(SETTING_PREFIX + "python", "") or getattr(settings, "ghidra_python", "") or ""
    cfg.projects_dir = rows.get(SETTING_PREFIX + "projects_dir", "") or ""
    try:
        cfg.max_heap_mb = int(rows.get(SETTING_PREFIX + "max_heap_mb") or getattr(settings, "ghidra_max_heap_mb", 2048))
    except (TypeError, ValueError):
        cfg.max_heap_mb = 2048
    if SETTING_PREFIX + "enabled" in rows:
        cfg.enabled = rows[SETTING_PREFIX + "enabled"].strip().lower() in ("1", "true", "yes", "on")
    else:  # never configured in the UI: on if an install is known (env / .env)
        cfg.enabled = bool(cfg.install_dir) and bool(find_install_dir(cfg.install_dir))
    return cfg


def save_config(db, values: Dict[str, Any]) -> GhidraConfig:
    from backend.database.models import SystemSetting
    for key, value in values.items():
        if key not in _CONFIG_FIELDS or value is None:
            continue
        if key == "install_dir" and str(value).strip():
            resolved = find_install_dir(str(value))
            value = str(resolved) if resolved else str(value).strip()
        if key == "max_heap_mb":
            value = max(512, min(int(value), 262144))
        name = SETTING_PREFIX + key
        text = ("true" if value else "false") if key == "enabled" else str(value).strip()
        row = db.query(SystemSetting).filter(SystemSetting.key == name).first()
        if row:
            row.value = text
        else:
            db.add(SystemSetting(key=name, value=text))
    db.commit()
    return load_config(db)


# ------------------------------------------------------------------------------------------------ install / environment
def _is_install(p: Path) -> bool:
    return (p / "Ghidra" / "application.properties").is_file()


def find_install_dir(path: str = "") -> Optional[Path]:
    """Accepts the Ghidra folder itself, or a folder that contains it (e.g. the unzip target). Auto-detects if empty."""
    candidates: List[Path] = []
    if path and path.strip():
        p = Path(path.strip().strip('"')).expanduser()
        candidates.append(p)
        if p.is_dir():
            candidates += sorted(p.glob("ghidra*"), reverse=True)
    else:
        env = os.environ.get("GHIDRA_INSTALL_DIR")
        if env:
            candidates.append(Path(env))
        home = Path.home()
        patterns = [str(home / "ghidra*"), str(home / "Downloads" / "ghidra*"), "/opt/ghidra*", "/usr/share/ghidra",
                    "/usr/local/ghidra*"]
        if IS_WINDOWS:
            patterns += ["C:/ghidra*", "C:/Program Files/ghidra*", "C:/Tools/ghidra*", "D:/ghidra*", str(home / "Desktop" / "ghidra*")]
        for pat in patterns:
            candidates += [Path(x) for x in sorted(glob.glob(pat), reverse=True)]
    for c in candidates:
        try:
            if c.is_dir() and _is_install(c):
                return c.resolve()
            # one more level: C:\tools\ghidra_12.1_PUBLIC_20260101\ghidra_12.1_PUBLIC
            if c.is_dir():
                for sub in sorted(c.glob("*"), reverse=True):
                    if sub.is_dir() and _is_install(sub):
                        return sub.resolve()
        except OSError:
            continue
    return None


def read_install_properties(install: Path) -> Dict[str, str]:
    props: Dict[str, str] = {}
    try:
        for line in (install / "Ghidra" / "application.properties").read_text(encoding="utf-8", errors="replace").splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                props[k.strip()] = v.strip()
    except OSError:
        pass
    return props


def _run(cmd: List[str], timeout: float = 20, env: Optional[Dict[str, str]] = None) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env,
                          creationflags=(subprocess.CREATE_NO_WINDOW if IS_WINDOWS else 0))


def _java_binaries(java_home: str) -> Dict[str, Optional[str]]:
    exe = ".exe" if IS_WINDOWS else ""
    home = java_home.strip() or os.environ.get("JAVA_HOME", "").strip()
    java = javac = None
    if home:
        j, c = Path(home) / "bin" / f"java{exe}", Path(home) / "bin" / f"javac{exe}"
        java = str(j) if j.is_file() else None
        javac = str(c) if c.is_file() else None
    if java is None:
        java = shutil.which("java")
    if javac is None:
        javac = shutil.which("javac")
    return {"java": java, "javac": javac, "home": home or None}


def _java_major(java: str) -> Optional[int]:
    try:
        out = _run([java, "-version"], timeout=15)
        text = (out.stderr or "") + (out.stdout or "")
        m = re.search(r'version "(\d+)(?:\.(\d+))?', text)
        if not m:
            return None
        major = int(m.group(1))
        return int(m.group(2)) if major == 1 and m.group(2) else major
    except Exception:
        return None


def diagnose(cfg: GhidraConfig) -> Dict[str, Any]:
    """Cheap checks (no JVM start): install dir, JDK, PyGhidra. Same shape as the Local AI diagnostics."""
    checks: List[Dict[str, Any]] = []
    install = find_install_dir(cfg.install_dir) if cfg.install_dir.strip() else find_install_dir("")
    props = read_install_properties(install) if install else {}
    version = props.get("application.version")
    min_java = int(props.get("application.java.min", "21") or 21) if (props.get("application.java.min", "21") or "21").isdigit() else 21
    checks.append({
        "id": "install", "label": "Ghidra installation", "ok": bool(install),
        "detail": (f"{install} (Ghidra {version})" if install else
                   "Ghidra was not found. Download it from https://github.com/NationalSecurityAgency/ghidra/releases, unzip it, "
                   "and enter the folder that contains the 'ghidraRun' file."),
    })

    jb = _java_binaries(cfg.java_home)
    major = _java_major(jb["java"]) if jb["java"] else None
    java_ok = bool(jb["java"]) and major is not None and major >= min_java
    if not jb["java"]:
        java_detail = f"Java was not found. Install a JDK {min_java}+ (not just a JRE) or set the JDK folder below."
    elif major is None:
        java_detail = f"Found {jb['java']} but could not read its version."
    elif major < min_java:
        java_detail = f"Found Java {major} at {jb['java']}; this Ghidra needs JDK {min_java} or newer."
    else:
        java_detail = f"Java {major} at {jb['java']}"
    checks.append({"id": "java", "label": f"Java (JDK {min_java}+)", "ok": java_ok, "detail": java_detail})
    checks.append({
        "id": "jdk", "label": "Full JDK (javac present)", "ok": bool(jb["javac"]),
        "detail": jb["javac"] or "javac was not found: a JRE is not enough, Ghidra refuses to start without a full JDK.",
    })

    py = cfg.effective_python()
    py_ok, py_detail = False, ""
    try:
        res = _run([py, "-c", "import pyghidra, jpype; print(getattr(pyghidra,'__version__','?'))"], timeout=30)
        if res.returncode == 0:
            py_ok, py_detail = True, f"pyghidra {res.stdout.strip()} in {py}"
        else:
            err = (res.stderr or res.stdout or "").strip().splitlines()
            py_detail = f"pyghidra is not installed for {py}. Run:  \"{py}\" -m pip install pyghidra   ({err[-1] if err else ''})"
    except Exception as exc:
        py_detail = f"Could not run {py}: {exc}"
    checks.append({"id": "pyghidra", "label": "PyGhidra (Python package)", "ok": py_ok, "detail": py_detail})

    return {
        "ready": all(c["ok"] for c in checks), "checks": checks, "ghidra_version": version,
        "install_dir": str(install) if install else None, "java_min": min_java,
        "note": "These checks run on the machine hosting the Relay backend.",
    }


# ------------------------------------------------------------------------------------------------ worker process
class GhidraBridge:
    """One worker process = one Ghidra project. All calls are serialised (Ghidra programs are not thread-safe)."""

    def __init__(self, key: str, cfg: GhidraConfig):
        self.key = key
        self.cfg = cfg
        self.project_dir = cfg.effective_projects_dir() / re.sub(r"[^A-Za-z0-9_.-]", "_", key)
        self._proc: Optional[subprocess.Popen] = None
        self._ids = itertools.count(1)
        self._pending: Dict[int, concurrent.futures.Future] = {}
        self._ready = threading.Event()
        self._startup_error: Optional[str] = None
        self._stderr: deque = deque(maxlen=60)
        self._lock: Optional[asyncio.Lock] = None
        self._write_lock = threading.Lock()
        self.started_at: Optional[float] = None

    # ---- state
    @property
    def running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None and self._ready.is_set()

    def stderr_tail(self, n: int = 12) -> str:
        return "\n".join(list(self._stderr)[-n:])

    # ---- process management
    def _spawn(self) -> None:
        install = find_install_dir(self.cfg.install_dir) if self.cfg.install_dir.strip() else find_install_dir("")
        if not install:
            raise GhidraError("Ghidra is not configured: set the Ghidra install folder in Settings -> Ghidra.")
        self.project_dir.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ)
        env["GHIDRA_INSTALL_DIR"] = str(install)
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        if self.cfg.java_home.strip():
            env["JAVA_HOME"] = self.cfg.java_home.strip()
            env["PATH"] = str(Path(self.cfg.java_home.strip()) / "bin") + os.pathsep + env.get("PATH", "")
        cmd = [self.cfg.effective_python(), str(WORKER_SCRIPT), "--install-dir", str(install),
               "--project-dir", str(self.project_dir), "--max-heap-mb", str(self.cfg.max_heap_mb)]
        kwargs: Dict[str, Any] = {}
        if IS_WINDOWS:
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            kwargs["start_new_session"] = True      # own process group so the whole JVM tree can be killed
        self._ready.clear()
        self._startup_error = None
        self._stderr.clear()
        try:
            self._proc = subprocess.Popen(
                cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace", bufsize=1, env=env, **kwargs,
            )
        except OSError as exc:
            raise GhidraError(f"Could not start the Ghidra worker ({cmd[0]}): {exc}")
        proc = self._proc
        threading.Thread(target=self._read_stdout, args=(proc,), daemon=True, name="ghidra-stdout").start()
        threading.Thread(target=self._read_stderr, args=(proc,), daemon=True, name="ghidra-stderr").start()
        self.started_at = time.time()

    def _read_stdout(self, proc: subprocess.Popen) -> None:
        try:
            for line in proc.stdout:                       # type: ignore[union-attr]
                line = line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except ValueError:
                    self._stderr.append(line[:300])
                    continue
                if msg.get("event") == "ready":
                    self._ready.set()
                elif msg.get("event") == "startup_failed":
                    self._startup_error = msg.get("error") or "startup failed"
                    self._stderr.append(msg.get("trace", "")[-800:])
                elif "id" in msg:
                    fut = self._pending.pop(msg["id"], None)
                    if fut is not None and not fut.done():
                        fut.set_result(msg)
        finally:
            # worker gone: fail whatever is waiting for it
            for rid, fut in list(self._pending.items()):
                if not fut.done():
                    fut.set_exception(GhidraError("The Ghidra worker process exited unexpectedly. " + self.stderr_tail(6)))
            self._pending.clear()
            if proc is self._proc:
                self._ready.clear()

    def _read_stderr(self, proc: subprocess.Popen) -> None:
        try:
            for line in proc.stderr:                       # type: ignore[union-attr]
                text = line.rstrip()
                if text:
                    self._stderr.append(text[:400])
        except Exception:
            pass

    def kill(self) -> None:
        proc, self._proc = self._proc, None
        self._ready.clear()
        if proc is None:
            return
        try:
            if IS_WINDOWS:
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, timeout=10,
                               creationflags=subprocess.CREATE_NO_WINDOW)
            else:
                import signal
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    async def stop(self) -> None:
        if self.running:
            try:
                await asyncio.wait_for(self._call_locked("shutdown", {}, 30), 35)
            except Exception:
                pass
        self.kill()

    async def _ensure_started(self) -> None:
        if self.running:
            return
        if self._proc is not None and self._proc.poll() is not None:
            self._proc = None
        if self._proc is None:
            await asyncio.to_thread(self._spawn)
        deadline = time.time() + STARTUP_TIMEOUT_SECONDS
        while not self._ready.is_set():
            if self._startup_error:
                err = self._startup_error
                self.kill()
                raise GhidraError(self._explain_startup_error(err))
            if self._proc is None or self._proc.poll() is not None:
                tail = self.stderr_tail(10)
                self.kill()
                raise GhidraError("The Ghidra worker exited during startup. " + self._explain_startup_error(tail))
            if time.time() > deadline:
                self.kill()
                raise GhidraError(f"Ghidra did not start within {STARTUP_TIMEOUT_SECONDS}s. " + self.stderr_tail(6))
            await asyncio.sleep(0.25)

    @staticmethod
    def _explain_startup_error(text: str) -> str:
        t = text or ""
        if "No module named 'pyghidra'" in t or "ModuleNotFoundError" in t:
            return "PyGhidra is not installed for the configured Python. Run: python -m pip install pyghidra. Details: " + t[-400:]
        if "unsupported java version" in t.lower() or "LaunchSupport" in t:
            return ("Ghidra rejected the installed Java. It needs a full JDK (with javac), version 21 or newer; a JRE is not enough. "
                    "Install a JDK or set its folder in Settings -> Ghidra. Details: " + t[-400:])
        return "Ghidra failed to start: " + (t[-700:] or "no details")

    # ---- calls
    async def call(self, cmd: str, args: Optional[Dict[str, Any]] = None, timeout: float = DEFAULT_CALL_TIMEOUT_SECONDS) -> Any:
        if self._lock is None:
            self._lock = asyncio.Lock()
        async with self._lock:
            return await self._call_locked(cmd, args or {}, timeout)

    async def _call_locked(self, cmd: str, args: Dict[str, Any], timeout: float) -> Any:
        await self._ensure_started()
        rid = next(self._ids)
        fut: concurrent.futures.Future = concurrent.futures.Future()
        self._pending[rid] = fut
        line = json.dumps({"id": rid, "cmd": cmd, "args": args}, default=str) + "\n"
        try:
            with self._write_lock:
                assert self._proc is not None and self._proc.stdin is not None
                self._proc.stdin.write(line)
                self._proc.stdin.flush()
        except Exception as exc:
            self._pending.pop(rid, None)
            self.kill()
            raise GhidraError(f"Lost the connection to the Ghidra worker ({exc}); it will be restarted on the next call.")
        try:
            msg = await asyncio.wait_for(asyncio.wrap_future(fut), timeout)
        except asyncio.TimeoutError:
            self._pending.pop(rid, None)
            self.kill()
            raise GhidraError(
                f"Ghidra command '{cmd}' did not finish within {int(timeout)}s, so the worker was stopped (it restarts on the next "
                "call; your Ghidra project and all saved changes are kept). Retry with a larger timeout or a smaller scope."
            )
        except asyncio.CancelledError:
            self._pending.pop(rid, None)
            self.kill()            # the user cancelled the task: stop a possibly long analysis instead of leaving it running
            raise
        if not msg.get("ok"):
            raise GhidraError(msg.get("error") or "Ghidra command failed")
        return msg.get("result")


class GhidraManager:
    """Registry of bridges, one per Relay project."""

    def __init__(self):
        self._bridges: Dict[str, GhidraBridge] = {}

    def bridge(self, key: str, cfg: GhidraConfig) -> GhidraBridge:
        b = self._bridges.get(key)
        if b is not None and (b.cfg.install_dir != cfg.install_dir or b.cfg.java_home != cfg.java_home or b.cfg.python != cfg.python
                              or b.cfg.max_heap_mb != cfg.max_heap_mb or b.cfg.projects_dir != cfg.projects_dir):
            b.kill()      # configuration changed: restart with the new settings on next use
            b = None
        if b is None:
            b = GhidraBridge(key, cfg)
            self._bridges[key] = b
        return b

    def running_bridges(self) -> List[str]:
        return [k for k, b in self._bridges.items() if b.running]

    async def stop_all(self) -> None:
        for b in list(self._bridges.values()):
            await b.stop()
        self._bridges.clear()


ghidra_manager = GhidraManager()

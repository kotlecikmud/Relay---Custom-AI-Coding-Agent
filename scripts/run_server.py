#!/usr/bin/env python3
"""Relay supervisor: starts the server and applies updates between runs.

    python scripts/run_server.py

start.bat launches this instead of `python -m backend.main`. Standard library only (plus the stdlib-only
backend.updater package), so it works even when the backend's own dependencies are broken.

Loop
  1. If data/update/pending.json exists (a release that the server already fetched AND verified):
       back up configuration -> move code -> pip / npm / frontend build.
     (Two channels: a git clone is moved with `git reset --keep`; a git-free install - a ZIP of the release branch - gets
      the files of the verified release ZIP written one by one. Both roll back automatically.)
  2. Start the server (RELAY_SUPERVISED=1) and, right after an update, wait for GET /api/health to report the
     new version. If it does not come up, the old code and the backed-up configuration are restored automatically
     and the old version is started again.
  3. When the server exits with code 75 the user asked for an update from the UI: go to step 1.
     Any other exit code ends the supervisor (Ctrl+C, crash, normal stop).
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.chdir(ROOT)
if str(ROOT) not in sys.path:
    sys.path.insert(0, ROOT.as_posix())

# Import everything up-front: after the update the files on disk change, but this process keeps running the code
# that was verified and tested with the OLD version, so a rollback never depends on half-updated modules.
from backend.updater import applier as _applier  # noqa: E402
from backend.updater import archive as _archive  # noqa: E402,F401
from backend.updater import backup as _backup  # noqa: E402,F401
from backend.updater import config as _config  # noqa: E402
from backend.updater import errors as _errors  # noqa: E402
from backend.updater import gitops as _gitops  # noqa: E402,F401
from backend.updater import manifest as _manifest  # noqa: E402,F401
from backend.updater import service as _service  # noqa: E402
from backend.updater import state as _state  # noqa: E402
from backend.updater import version as _version  # noqa: E402

EXIT_CODE_UPDATE = _service.EXIT_CODE_UPDATE
HEALTH_TIMEOUT = float(os.environ.get("RELAY_HEALTH_TIMEOUT", "120"))


def log(msg: str) -> None:
    print(msg, flush=True)


def start_server() -> subprocess.Popen:
    env = dict(os.environ)
    env["RELAY_SUPERVISED"] = "1"
    return subprocess.Popen([sys.executable, "-m", "backend.main"], cwd=str(ROOT), env=env)


def stop_server(proc: subprocess.Popen, timeout: float = 20) -> None:
    if proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True)
        else:
            proc.send_signal(signal.SIGTERM)
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
    except OSError:
        pass


def wait_healthy(proc: subprocess.Popen, port: int, expected_version: str) -> tuple[bool, str]:
    url = f"http://127.0.0.1:{port}/api/health"
    deadline = time.time() + HEALTH_TIMEOUT
    last = "no answer"
    while time.time() < deadline:
        code = proc.poll()
        if code is not None:
            return False, f"the new version exited with code {code} while starting"
        try:
            with urllib.request.urlopen(url, timeout=3) as resp:  # noqa: S310 - loopback
                data = json.loads(resp.read().decode("utf-8"))
            if data.get("status") == "ok" and data.get("version") == expected_version:
                return True, "ok"
            last = f"health reported {data}"
        except Exception as exc:  # noqa: BLE001 - server still starting
            last = str(exc)
        time.sleep(1)
    return False, f"the new version did not become healthy within {HEALTH_TIMEOUT:.0f}s ({last})"


def apply_pending(cfg, applier):
    """Returns the ApplyContext when an update was applied, else None."""
    state = _state.UpdateState(cfg)
    pending = state.read_pending()
    if not pending:
        return None
    log("=" * 64)
    log(f"  UPDATE  {pending.get('from_version')} -> {pending.get('version')}")
    log("=" * 64)
    ch = _service.channel_state(cfg)
    if not ch["enabled"]:
        log(f"  Skipped: updates are disabled for this checkout ({ch['reason']}).")
        state.clear_pending()
        return None
    try:
        ctx = applier.begin(pending)
        log("  Files updated; starting the new version ...")
        return ctx
    except _errors.UpdateError as exc:
        rolled = bool(exc.extra.get("rolled_back"))
        log(f"  UPDATE FAILED ({exc.code}): {exc.message}")
        log("  The previous version was restored." if rolled else "  Nothing was changed.")
        applier.record_failure("rolled_back" if rolled else "failed", pending, exc)
        state.clear_pending()
        return None


def main() -> int:
    cfg = _config.load_config(ROOT)
    applier = _applier.Applier(cfg, log)
    state = _state.UpdateState(cfg)
    log(f"Relay {_version.read_version(ROOT)} - supervisor started (Ctrl+C to stop)")
    try:
        if applier.recover_interrupted():      # a git-free update that was cut off half-way is rolled back first
            log("  The interrupted update was rolled back.")
    except Exception as exc:  # noqa: BLE001 - never stop the app from starting
        log(f"  Could not check for an interrupted update: {exc}")

    while True:
        ctx = apply_pending(cfg, applier)
        proc = start_server()
        if ctx is not None:
            ok, why = wait_healthy(proc, cfg.port, ctx.to_version)
            if ok:
                applier.finish(ctx)
                log(f"  Update to {ctx.to_version} complete.")
            else:
                log(f"  Health check failed: {why}")
                stop_server(proc)
                applier.rollback(ctx, why)
                applier.record_failure("rolled_back", {"version": ctx.to_version}, _errors.UpdateError("unhealthy", why), ctx)
                log("  Starting the previous version again ...")
                continue
        try:
            code = proc.wait()
        except KeyboardInterrupt:
            try:
                proc.wait(timeout=25)
            except (KeyboardInterrupt, subprocess.TimeoutExpired):
                stop_server(proc)
            return 0
        if code == EXIT_CODE_UPDATE and state.read_pending():
            log("\nServer stopped for an update ...")
            continue
        return code


if __name__ == "__main__":
    sys.exit(main())

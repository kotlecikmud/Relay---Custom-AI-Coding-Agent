#!/usr/bin/env python3
"""Command-line twin of the in-app updater (for setup.bat or when the server is not running).

    python scripts/relay_update.py --check     is a newer release available?
    python scripts/relay_update.py --apply     fetch, VERIFY, back up configuration and apply it (server must be stopped)

Same checks and the same rollback of code + configuration as the in-app update; the only thing it cannot do is
start the new version and watch its health - start.bat does that next.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.chdir(ROOT)
sys.path.insert(0, ROOT.as_posix())

from backend.updater import applier, config, service  # noqa: E402
from backend.updater.errors import UpdateError  # noqa: E402
from backend.updater.state import UpdateState  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--check", action="store_true")
    g.add_argument("--apply", action="store_true")
    a = ap.parse_args()
    cfg = config.load_config(ROOT)

    ch = service.channel_state(cfg)
    if not ch["enabled"]:
        print(f"Updates are disabled for this checkout ({ch['reason']}, branch '{ch['branch']}'; the update channel is '{cfg.branch}').")
        return 3
    res = service.check(cfg, force=True)
    if not res["ok"]:
        print(f"Could not check for updates: {res['error']['code']} - {res['error']['message']}")
        return 2
    if not res["update_available"]:
        print(f"Relay {res['current']} is up to date.")
        return 0
    print(f"New version available: {res['latest']} (installed {res['current']})")
    if a.check:
        return 10
    try:
        pending = service.request_update(cfg, res["sha"])
        print(f"Verified release {pending['version']} ({pending['sha'][:10]}).")
        ap_ = applier.Applier(cfg, print)
        ctx = ap_.begin(pending)
        ap_.finish(ctx)
        print(f"Updated {ctx.from_version} -> {ctx.to_version}. Start Relay with start.bat.")
        return 0
    except UpdateError as exc:
        UpdateState(cfg).clear_pending()
        print(f"UPDATE FAILED ({exc.code}): {exc.message}")
        if exc.extra.get("rolled_back"):
            print("The previous version and configuration were restored.")
        return 1


if __name__ == "__main__":
    sys.exit(main())

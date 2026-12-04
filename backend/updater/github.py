"""Minimal GitHub client (stdlib urllib). Module-level functions so tests can monkeypatch them."""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any, Dict

from .config import UpdateConfig
from .errors import UpdateError

TIMEOUT = 12


def _headers(cfg: UpdateConfig, accept: str) -> Dict[str, str]:
    h = {"Accept": accept, "User-Agent": "Relay-Updater", "X-GitHub-Api-Version": "2022-11-28"}
    if cfg.token:
        h["Authorization"] = f"Bearer {cfg.token}"
    return h


def http_get(url: str, headers: Dict[str, str]) -> bytes:
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:  # noqa: S310 - https URLs from config
            return resp.read()
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", "replace")[:300]
        except Exception:
            pass
        if exc.code == 404:
            raise UpdateError("not_found", f"Not found: {url}")
        if exc.code in (403, 429) and ("rate limit" in body.lower() or exc.headers.get("X-RateLimit-Remaining") == "0"):
            raise UpdateError("rate_limited", "GitHub API rate limit reached; try again later")
        if exc.code in (401, 403):
            raise UpdateError("unauthorized", f"GitHub refused access ({exc.code})")
        raise UpdateError("http_error", f"GitHub answered HTTP {exc.code}")
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise UpdateError("offline", f"Cannot reach GitHub: {getattr(exc, 'reason', exc)}")


def get_branch_head(cfg: UpdateConfig) -> Dict[str, Any]:
    """Head commit of the release branch as reported by the GitHub REST API (an independent channel from `git fetch`)."""
    url = f"{cfg.api_url}/repos/{cfg.repo}/commits/{cfg.branch}"
    try:
        data = json.loads(http_get(url, _headers(cfg, "application/vnd.github+json")))
    except ValueError:
        raise UpdateError("http_error", "GitHub returned an unreadable answer")
    except UpdateError as exc:
        if exc.code == "not_found":
            raise UpdateError("branch_not_found", f"Branch {cfg.branch!r} not found in {cfg.repo}")
        raise
    sha = data.get("sha", "")
    if len(sha) != 40:
        raise UpdateError("http_error", "GitHub answer has no commit SHA")
    verification = (data.get("commit") or {}).get("verification") or {}
    return {"sha": sha, "signature_verified": bool(verification.get("verified"))}


def get_raw(cfg: UpdateConfig, sha: str, path: str) -> bytes:
    """A file of the repository at an exact commit (immutable URL, so CDN caching cannot serve stale content)."""
    return http_get(f"{cfg.raw_url}/{cfg.repo}/{sha}/{path}", _headers(cfg, "*/*"))

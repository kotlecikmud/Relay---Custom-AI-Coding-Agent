"""Minimal GitHub client (stdlib urllib). Module-level functions so tests can monkeypatch them."""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict

from .config import UpdateConfig
from .errors import UpdateError

TIMEOUT = 12


def _headers(cfg: UpdateConfig, accept: str) -> Dict[str, str]:
    h = {"Accept": accept, "User-Agent": "Relay-Updater", "X-GitHub-Api-Version": "2022-11-28"}
    if cfg.token:
        h["Authorization"] = f"Bearer {cfg.token}"
    return h


def _translate(exc: Exception, url: str) -> UpdateError:
    """Map a urllib failure to a stable UpdateError code."""
    if isinstance(exc, urllib.error.HTTPError):
        body = ""
        try:
            body = exc.read().decode("utf-8", "replace")[:300]
        except Exception:
            pass
        if exc.code == 404:
            return UpdateError("not_found", f"Not found: {url}")
        if exc.code in (403, 429) and ("rate limit" in body.lower() or exc.headers.get("X-RateLimit-Remaining") == "0"):
            return UpdateError("rate_limited", "GitHub API rate limit reached; try again later")
        if exc.code in (401, 403):
            return UpdateError("unauthorized", f"GitHub refused access ({exc.code})")
        return UpdateError("http_error", f"GitHub answered HTTP {exc.code}")
    return UpdateError("offline", f"Cannot reach GitHub: {getattr(exc, 'reason', exc)}")


def http_get(url: str, headers: Dict[str, str]) -> bytes:
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:  # noqa: S310 - https URLs from config
            return resp.read()
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise _translate(exc, url)


MAX_ARCHIVE_BYTES = 300 * 1024 * 1024


def archive_url(cfg: UpdateConfig, sha: str) -> str:
    if cfg.archive_url:
        return cfg.archive_url.replace("{sha}", sha)
    return f"{cfg.api_url}/repos/{cfg.repo}/zipball/{sha}"


def download_archive(cfg: UpdateConfig, sha: str, dest: Path) -> None:
    """Download the release ZIP of the commit `sha` to `dest` (streamed, size-capped, written atomically)."""
    url = archive_url(cfg, sha)
    req = urllib.request.Request(url, headers=_headers(cfg, "application/vnd.github+json"))
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp, open(tmp, "wb") as out:  # noqa: S310 - https URL from config
            total = 0
            while True:
                chunk = resp.read(1024 * 256)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_ARCHIVE_BYTES:
                    raise UpdateError("archive_invalid", "The release archive is larger than the allowed size")
                out.write(chunk)
        os.replace(tmp, dest)
    except UpdateError:
        _silent_unlink(tmp)
        raise
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        _silent_unlink(tmp)
        raise _translate(exc, url)


def _silent_unlink(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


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

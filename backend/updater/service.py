"""Check for updates, fetch + verify a release, and queue it for the supervisor. No server restart happens here."""
from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from . import archive as ar
from . import changelog as cl
from . import github, manifest as mf
from . import version as ver
from .config import UpdateConfig
from .errors import UpdateError
from .gitops import UPDATE_REF, Git
from .state import UpdateState, utc_now

EXIT_CODE_UPDATE = 75      # the server exits with this code to ask the supervisor to apply the pending update


def is_supervised() -> bool:
    return os.environ.get("RELAY_SUPERVISED") == "1"


def channel_state(cfg: UpdateConfig, git: Optional[Git] = None) -> Dict[str, Any]:
    """Can this installation update itself, and how?

    -> {"enabled": bool, "reason": code|None, "branch": str, "mode": "git" | "archive" | "none"}

    * mode "git":     a clone of the repository (root folder is a git repo) that sits on the update branch.
    * mode "archive": no git repository at all (a ZIP of the release branch, or git is not installed) but the folder
                      holds its release manifest, so it knows which files are its own. Updates download a release ZIP.
    * otherwise disabled: developer checkouts (branch dev) never update themselves; a copy without a manifest has no
                      baseline (`not_release`).
    """
    git = git or Git(cfg.root)
    is_repo = False
    branch = ""
    try:
        is_repo = git.is_repo()
        if is_repo:
            branch = git.branch()
    except UpdateError:
        is_repo = False          # git missing or broken: fall through to the git-free channel
    if is_repo:
        if branch != cfg.branch:
            # Developer checkouts (branch `dev`) never update themselves; neither do clones left on another branch.
            return {"enabled": False, "reason": "dev_checkout" if branch == "dev" else "wrong_branch", "branch": branch, "mode": "none"}
        return {"enabled": True, "reason": None, "branch": branch, "mode": "git"}
    try:
        ar.installed_manifest(cfg.root)
    except UpdateError:
        return {"enabled": False, "reason": "not_release", "branch": "", "mode": "none"}
    return {"enabled": True, "reason": None, "branch": cfg.branch, "mode": "archive"}


def status(cfg: UpdateConfig) -> Dict[str, Any]:
    st = UpdateState(cfg)
    ch = channel_state(cfg)
    pending = st.read_pending()
    return {
        "current_version": ver.read_version(cfg.root),
        "channel": cfg.branch,
        "repo": cfg.repo,
        "branch": ch["branch"],
        "enabled": ch["enabled"],
        "mode": ch["mode"],
        "disabled_reason": ch["reason"],
        "supervised": is_supervised(),
        "auto_check": cfg.auto_check,
        "check_interval_hours": cfg.check_interval_hours,
        "pending": pending,
        "last_check": st.read_check(),
        "last_result": st.read_result(),
    }


def check(cfg: UpdateConfig, force: bool = False) -> Dict[str, Any]:
    """Ask GitHub whether a newer release exists. Cheap (two small requests); cached in data/update/check.json."""
    st = UpdateState(cfg)
    cached = st.read_check()
    if cached and not force and cached.get("ok"):
        try:
            age_h = (time.time() - datetime.strptime(cached["checked_at"], "%Y-%m-%dT%H:%M:%SZ")
                     .replace(tzinfo=timezone.utc).timestamp()) / 3600
            if age_h < cfg.check_interval_hours and cached.get("current") == ver.read_version(cfg.root):
                return cached
        except (KeyError, ValueError):
            pass

    current = ver.read_version(cfg.root)
    result: Dict[str, Any] = {"checked_at": utc_now(), "ok": False, "current": current, "update_available": False}
    try:
        head = github.get_branch_head(cfg)
        sha = head["sha"]
        git = Git(cfg.root)
        local_head = git.head() if channel_state(cfg, git)["mode"] == "git" else None
        manifest_raw = github.get_raw(cfg, sha, mf.MANIFEST_NAME)
        remote = json.loads(manifest_raw.decode("utf-8"))
        latest = remote["version"]
        available = ver.is_valid(latest) and ver.is_newer(latest, current) and sha != local_head
        notes = []
        if available:
            try:
                data = cl.parse(github.get_raw(cfg, sha, "CHANGELOG.json").decode("utf-8"))
                notes = cl.entries_between(data, current, latest)
            except UpdateError:
                notes = []   # notes are a bonus; the update itself does not depend on them
        result.update(ok=True, latest=latest, sha=sha, released_at=remote.get("released_at"),
                      signature_verified=head["signature_verified"], update_available=available, notes=notes)
    except UpdateError as exc:
        result.update(error=exc.to_dict())
    except (ValueError, KeyError) as exc:
        result.update(error={"code": "manifest_invalid", "message": f"Remote manifest unreadable: {exc}"})
    st.write_check(result)
    return result


def request_update(cfg: UpdateConfig, expected_sha: Optional[str] = None) -> Dict[str, Any]:
    """Fetch the release branch, verify it and queue it. After this returns the supervisor can apply it offline.

    expected_sha: the SHA the user saw in the update banner; if the branch moved meanwhile the user must look again.
    """
    git = Git(cfg.root)
    ch = channel_state(cfg, git)
    if not ch["enabled"]:
        raise UpdateError(ch["reason"] or "disabled", "Updates are disabled for this checkout", branch=ch["branch"])
    if ch["mode"] == "archive":
        return _request_archive(cfg, expected_sha)
    dirty = git.modified_tracked_files()
    if dirty:
        raise UpdateError("local_changes", "Tracked files were modified locally: " + ", ".join(dirty[:8]), files=dirty[:20])

    current = ver.read_version(cfg.root)
    head = github.get_branch_head(cfg)                      # channel 1: GitHub REST API
    if expected_sha and expected_sha != head["sha"]:
        raise UpdateError("release_changed", "A different release was published since the last check", sha=head["sha"])
    fetched = git.fetch_branch(cfg.git_url, cfg.branch)     # channel 2: git protocol
    if fetched != head["sha"]:
        git.delete_ref(UPDATE_REF)
        raise UpdateError("sha_mismatch", f"Fetched {fetched[:10]} but GitHub reports {head['sha'][:10]}", fetched=fetched, api=head["sha"])
    manifest = mf.verify_release(git, fetched, current)     # content check against the manifest

    pending = {
        "sha": fetched, "version": manifest["version"], "from_version": current, "from_sha": git.head(),
        "requested_at": utc_now(), "files_digest": manifest["files_digest"],
        "signature_verified": head["signature_verified"],
    }
    UpdateState(cfg).write_pending(pending)
    return pending


def _request_archive(cfg: UpdateConfig, expected_sha: Optional[str]) -> Dict[str, Any]:
    """Git-free twin of the fetch step: download the release ZIP, prove it is the published release, queue it.

    Two independent channels must agree before anything is queued: the ZIP (GitHub's archive service) and the manifest
    served raw by the CDN for the same commit; and the ZIP's own files must match the manifest hash by hash.
    """
    baseline = ar.installed_manifest(cfg.root)
    changed = ar.local_changes(cfg.root, baseline)
    if changed:
        raise UpdateError("local_changes", "Files were modified locally: " + ", ".join(changed[:8]), files=changed[:20])

    current = ver.read_version(cfg.root)
    head = github.get_branch_head(cfg)
    sha = head["sha"]
    if expected_sha and expected_sha != sha:
        raise UpdateError("release_changed", "A different release was published since the last check", sha=sha)

    ar.clear_downloads(cfg)
    dest = ar.release_zip_path(cfg, sha)
    github.download_archive(cfg, sha, dest)
    try:
        archive = ar.read_release_zip(dest)
        manifest = mf.verify_files(archive.files, current)
        remote = json.loads(github.get_raw(cfg, sha, mf.MANIFEST_NAME).decode("utf-8"))
        if remote.get("files_digest") != manifest["files_digest"] or remote.get("version") != manifest["version"]:
            raise UpdateError("sha_mismatch", "The downloaded release does not match the manifest GitHub serves for that commit",
                              api=sha)
        plan = ar.make_plan(cfg.root, baseline, manifest)
        if plan.conflicts:
            raise UpdateError("local_changes", "Files were modified locally: " + ", ".join(plan.conflicts[:8]), files=plan.conflicts[:20])
    except (UpdateError, ValueError) as exc:
        ar.clear_downloads(cfg)
        if isinstance(exc, ValueError):
            raise UpdateError("manifest_invalid", f"Remote manifest unreadable: {exc}")
        raise

    pending = {
        "mode": "archive", "sha": sha, "version": manifest["version"], "from_version": current, "from_sha": "",
        "archive": dest.name, "requested_at": utc_now(), "files_digest": manifest["files_digest"],
        "signature_verified": head["signature_verified"],
    }
    UpdateState(cfg).write_pending(pending)
    return pending


def cancel_pending(cfg: UpdateConfig) -> None:
    UpdateState(cfg).clear_pending()
    ar.clear_downloads(cfg)

"""Applies a verified, already-fetched release. Runs inside the supervisor while the server is STOPPED.

    begin()      re-verify -> back up configuration -> move code (git reset --keep) -> pip / npm / frontend build
    rollback()   code back to the previous commit, configuration restored from the backup, old frontend restored
    finish()     discard the temporary frontend copy and old backups

Every step is idempotent enough that a crash in the middle leaves either the old or the new tree, never a mix:
`git reset --keep` is atomic with respect to local changes (it aborts without touching anything on conflict).
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from pathlib import Path
from typing import Callable, Optional

from . import archive as ar
from . import backup as bk
from . import manifest as mf
from . import version as ver
from .config import UpdateConfig
from .errors import UpdateError
from .gitops import PREVIOUS_REF, UPDATE_REF, Git
from .state import UpdateState, utc_now

Log = Callable[[str], None]


@dataclass
class ApplyContext:
    from_version: str
    from_sha: str
    to_version: str
    to_sha: str
    backup_dir: Optional[Path] = None
    requirements_changed: bool = False
    dist_swapped: bool = False
    steps: list = field(default_factory=list)
    mode: str = "git"            # "git" (cloned install) or "archive" (git-free install from a release ZIP)


def _run(cmd, cwd: Path, log: Log, timeout: int = 1800) -> None:
    log("    $ " + (cmd if isinstance(cmd, str) else " ".join(cmd)))
    proc = subprocess.run(cmd, cwd=str(cwd), shell=isinstance(cmd, str), capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=timeout)
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "").strip().splitlines()[-12:]
        raise UpdateError("step_failed", f"{cmd if isinstance(cmd, str) else cmd[0]} exited with {proc.returncode}: " + " | ".join(tail))


def _blob_hash(git: Git, sha: str, path: str) -> Optional[str]:
    try:
        return mf.sha256_bytes(git.show_file(sha, path))
    except UpdateError:
        return None


class Applier:
    def __init__(self, cfg: UpdateConfig, log: Log = print):
        self.cfg, self.log, self.git = cfg, log, Git(cfg.root)
        self.state = UpdateState(cfg)

    # ---------------------------------------------------------------------------------
    def begin(self, pending: dict) -> ApplyContext:
        if pending.get("mode") == "archive":
            return self._begin_archive(pending)
        cfg, git, log = self.cfg, self.git, self.log
        to_sha = pending["sha"]
        current_version = ver.read_version(cfg.root)

        # 1. The commit we are about to apply must be exactly the one that was verified at request time.
        if git.rev(UPDATE_REF) != to_sha:
            raise UpdateError("sha_mismatch", "The fetched release is no longer the one that was approved")
        manifest = mf.verify_release(git, to_sha, current_version)
        if manifest["version"] != pending.get("version"):
            raise UpdateError("version_mismatch", "Pending version does not match the verified release")
        dirty = git.modified_tracked_files()
        if dirty:
            raise UpdateError("local_changes", "Tracked files were modified locally: " + ", ".join(dirty[:8]))

        ctx = ApplyContext(from_version=current_version, from_sha=git.head(), to_version=manifest["version"], to_sha=to_sha)

        try:
            self._apply(ctx, manifest)
        except Exception as exc:  # noqa: BLE001 - anything at all: put the old version back
            self.rollback(ctx, str(exc))
            err = exc if isinstance(exc, UpdateError) else UpdateError("unexpected", str(exc))
            err.extra["rolled_back"] = True
            err.extra["backup"] = ctx.backup_dir.name if ctx.backup_dir else None
            raise err
        return ctx

    def _apply(self, ctx: ApplyContext, manifest: dict) -> None:
        cfg, git, log = self.cfg, self.git, self.log
        to_sha = ctx.to_sha
        # 2. Safety net first: configuration backup + a ref to the code we are leaving.
        log(f"  Backing up configuration ...")
        ctx.backup_dir = bk.create_backup(cfg, ctx.from_version, ctx.to_version)
        log(f"    -> {ctx.backup_dir}")
        git.update_ref(PREVIOUS_REF, ctx.from_sha)

        ctx.requirements_changed = _blob_hash(git, ctx.from_sha, "requirements.txt") != _blob_hash(git, to_sha, "requirements.txt")
        lock_changed = _blob_hash(git, ctx.from_sha, "frontend/package-lock.json") != _blob_hash(git, to_sha, "frontend/package-lock.json")

        # 3. Move the code. (Generated files such as package-lock.json are restored first so they cannot block the reset.)
        log(f"  Applying {ctx.from_version} -> {ctx.to_version} ({to_sha[:10]}) ...")
        git.discard_generated_changes()
        git.reset_keep(to_sha)
        ctx.steps.append("code")

        self._deps_and_frontend(ctx, lock_changed)

    def _deps_and_frontend(self, ctx: ApplyContext, lock_changed: bool) -> None:
        """Python requirements + frontend packages/build, shared by both channels. Runs after the code is in place."""
        cfg, log = self.cfg, self.log
        if ctx.requirements_changed:
            log("  Installing Python requirements ...")
            _run([sys.executable, "-m", "pip", "install", "-q", "--disable-pip-version-check", "-r", "requirements.txt"], cfg.root, log)
            ctx.steps.append("pip")

        frontend = cfg.root / "frontend"
        if frontend.is_dir() and (frontend / "package.json").is_file():
            if lock_changed or not (frontend / "node_modules").is_dir():
                if shutil.which("npm"):
                    log("  Installing frontend packages (npm) ...")
                    _run("npm install --no-audit --no-fund", frontend, log)
                    ctx.steps.append("npm")
            # Rebuild only when a built UI is in use (dev mode serves sources through Vite).
            if (frontend / "dist").is_dir() and shutil.which("npm"):
                log("  Building frontend ...")
                nxt = frontend / "dist-next"
                shutil.rmtree(nxt, ignore_errors=True)
                _run("npm run build -- --outDir dist-next --emptyOutDir", frontend, log)
                prev = frontend / "dist-prev"
                shutil.rmtree(prev, ignore_errors=True)
                os.replace(frontend / "dist", prev)
                os.replace(nxt, frontend / "dist")
                ctx.dist_swapped = True
                ctx.steps.append("frontend")

    def _begin_archive(self, pending: dict) -> ApplyContext:
        """Apply a release that was downloaded as a ZIP (installation without git). Same guarantees as the git path."""
        cfg, log = self.cfg, self.log
        current_version = ver.read_version(cfg.root)

        # 1. Re-verify the stored ZIP: it must still be exactly the release that was approved.
        zip_path = ar.release_dir(cfg) / str(pending.get("archive", ""))
        if not zip_path.is_file():
            raise UpdateError("archive_invalid", "The downloaded release is no longer there")
        archive = ar.read_release_zip(zip_path)
        manifest = mf.verify_files(archive.files, current_version)
        if manifest["version"] != pending.get("version") or manifest["files_digest"] != pending.get("files_digest"):
            raise UpdateError("version_mismatch", "Pending release does not match the verified download")

        # 2. Which files change, and did the user touch any of them?
        old_manifest = ar.installed_manifest(cfg.root)
        plan = ar.make_plan(cfg.root, old_manifest, manifest)
        if plan.conflicts:
            raise UpdateError("local_changes", "Files were modified locally: " + ", ".join(plan.conflicts[:8]), files=plan.conflicts[:20])

        ctx = ApplyContext(from_version=current_version, from_sha="", to_version=manifest["version"], to_sha=pending["sha"], mode="archive")
        old_files, new_files = old_manifest["files"], manifest["files"]
        ctx.requirements_changed = old_files.get("requirements.txt") != new_files.get("requirements.txt")
        lock_changed = old_files.get("frontend/package-lock.json") != new_files.get("frontend/package-lock.json")

        try:
            log("  Backing up configuration ...")
            ctx.backup_dir = bk.create_backup(cfg, ctx.from_version, ctx.to_version)
            log(f"    -> {ctx.backup_dir}")
            ar.backup_code(ctx.backup_dir, cfg.root, plan)
            ar.write_journal(cfg, ctx.backup_dir, ctx.from_version, ctx.to_version)     # from here on a crash is rolled back on the next start

            log(f"  Applying {ctx.from_version} -> {ctx.to_version}: {len(plan.write)} file(s) to write, {len(plan.delete)} to delete ...")
            ctx.steps.append("code")
            ar.apply_plan(cfg.root, plan, archive)
            self._deps_and_frontend(ctx, lock_changed)
        except Exception as exc:  # noqa: BLE001 - anything at all: put the old version back
            self.rollback(ctx, str(exc))
            err = exc if isinstance(exc, UpdateError) else UpdateError("unexpected", str(exc))
            err.extra["rolled_back"] = True
            err.extra["backup"] = ctx.backup_dir.name if ctx.backup_dir else None
            raise err
        return ctx

    def recover_interrupted(self) -> bool:
        """An archive update that was cut off half-way (crash, power loss): put the old files and configuration back.
        Returns True when something was recovered. Called by the supervisor before anything else starts."""
        journal = ar.read_journal(self.cfg)
        if not journal:
            return False
        backup_dir = self.cfg.backups_dir / str(journal["backup"])
        self.log(f"  The previous update ({journal.get('from_version')} -> {journal.get('to_version')}) was interrupted; restoring ...")
        ctx = ApplyContext(from_version=str(journal.get("from_version", "")), from_sha="", to_version=str(journal.get("to_version", "")),
                           to_sha="", backup_dir=backup_dir if backup_dir.is_dir() else None, mode="archive")
        ctx.steps.append("code")
        self.rollback(ctx, "the update was interrupted")
        self.record_failure("rolled_back", {"version": ctx.to_version}, UpdateError("interrupted", "The update was interrupted and rolled back"), ctx)
        return True

    # ---------------------------------------------------------------------------------
    def rollback(self, ctx: ApplyContext, reason: str) -> None:
        """Best effort, never raises: collects problems and logs them."""
        cfg, git, log = self.cfg, self.git, self.log
        log(f"  ROLLBACK: {reason}")
        try:
            if ctx.mode == "archive":
                if ctx.backup_dir and "code" in ctx.steps:
                    n = len(ar.restore_code(ctx.backup_dir, cfg.root))
                    log(f"    code restored to {ctx.from_version} ({n} file(s) put back)")
            elif "code" in ctx.steps or git.head() != ctx.from_sha:
                try:
                    git.reset_keep(ctx.from_sha)
                except UpdateError:
                    git.reset_hard(ctx.from_sha)
                log(f"    code restored to {ctx.from_version} ({ctx.from_sha[:10]})")
        except Exception as exc:  # noqa: BLE001
            log(f"    !! could not restore the code: {exc}")
        try:
            if ctx.backup_dir:
                restored = bk.restore_backup(cfg, ctx.backup_dir)
                log(f"    configuration restored: {', '.join(restored) or 'nothing to restore'}")
        except Exception as exc:  # noqa: BLE001
            log(f"    !! could not restore the configuration: {exc}")
        try:
            fe = cfg.root / "frontend"
            if ctx.dist_swapped and (fe / "dist-prev").is_dir():
                shutil.rmtree(fe / "dist", ignore_errors=True)
                os.replace(fe / "dist-prev", fe / "dist")
                log("    previous frontend build restored")
            shutil.rmtree(fe / "dist-next", ignore_errors=True)
        except Exception as exc:  # noqa: BLE001
            log(f"    !! could not restore the frontend build: {exc}")
        if ctx.requirements_changed:
            try:
                _run([sys.executable, "-m", "pip", "install", "-q", "--disable-pip-version-check", "-r", "requirements.txt"], cfg.root, log)
            except Exception as exc:  # noqa: BLE001
                log(f"    !! could not reinstall the previous requirements: {exc}")
        ar.clear_journal(cfg)
        self.state.clear_pending()

    def finish(self, ctx: ApplyContext) -> None:
        shutil.rmtree(self.cfg.root / "frontend" / "dist-prev", ignore_errors=True)
        removed = bk.prune_backups(self.cfg, protect=ctx.backup_dir)
        if removed:
            self.log(f"  Removed old backups: {', '.join(removed)}")
        if ctx.mode == "archive":
            ar.clear_journal(self.cfg)
            ar.clear_downloads(self.cfg)
        self.state.clear_pending()
        self.state.write_result({
            "status": "success", "from_version": ctx.from_version, "to_version": ctx.to_version,
            "sha": ctx.to_sha, "finished_at": utc_now(), "backup": ctx.backup_dir.name if ctx.backup_dir else None,
        })

    def record_failure(self, status: str, pending: dict, error: UpdateError | Exception, ctx: Optional[ApplyContext] = None) -> None:
        err = error.to_dict() if isinstance(error, UpdateError) else {"code": "unexpected", "message": str(error)}
        self.state.write_result({
            "status": status, "from_version": ctx.from_version if ctx else ver.read_version(self.cfg.root),
            "to_version": pending.get("version"), "error": err, "finished_at": utc_now(),
            "backup": ctx.backup_dir.name if ctx and ctx.backup_dir else None,
        })

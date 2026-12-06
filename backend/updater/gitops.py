"""Thin, dependency-free wrapper around the git CLI."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .errors import UpdateError

# Files that tooling rewrites on every machine (npm touches the lock file on each `npm install`). Local edits to them
# are not "user changes": they never block an update and are simply replaced by the release's version.
GENERATED_FILES = ("frontend/package-lock.json",)

UPDATE_REF = "refs/relay/update"      # the fetched, verified release commit
PREVIOUS_REF = "refs/relay/previous"  # where we were before the last update (rollback target)


class Git:
    def __init__(self, root: Path):
        self.root = Path(root)

    def _env(self) -> Dict[str, str]:
        env = dict(os.environ)
        env["GIT_TERMINAL_PROMPT"] = "0"  # never hang on a credentials prompt
        env["LC_ALL"] = "C"
        return env

    def run(self, *args: str, check: bool = True, timeout: int = 120, input_bytes: Optional[bytes] = None) -> subprocess.CompletedProcess:
        try:
            proc = subprocess.run(
                ["git", "-c", "core.quotepath=false", *args], cwd=str(self.root), env=self._env(),
                input=input_bytes, capture_output=True, timeout=timeout,
            )
        except FileNotFoundError:
            raise UpdateError("git_missing", "git is not installed or not on PATH")
        except subprocess.TimeoutExpired:
            raise UpdateError("git_timeout", f"git {' '.join(args[:2])} timed out after {timeout}s")
        if check and proc.returncode != 0:
            msg = (proc.stderr or proc.stdout).decode("utf-8", "replace").strip()
            raise UpdateError("git_failed", f"git {' '.join(args[:2])} failed: {msg[:500]}")
        return proc

    def text(self, *args: str, **kw) -> str:
        return self.run(*args, **kw).stdout.decode("utf-8", "replace").strip()

    # --- repository state ---------------------------------------------------------------
    def is_repo(self) -> bool:
        try:
            top = self.run("rev-parse", "--show-toplevel", check=False)
        except UpdateError:
            return False
        if top.returncode != 0:
            return False
        # The repo root must be OUR root (not some parent directory that happens to be a repo)
        return Path(top.stdout.decode("utf-8", "replace").strip()).resolve() == self.root.resolve()

    def head(self) -> str:
        return self.text("rev-parse", "HEAD")

    def branch(self) -> str:
        """Current branch name, '' when HEAD is detached."""
        return self.text("branch", "--show-current", check=False)

    def rev(self, ref: str) -> Optional[str]:
        p = self.run("rev-parse", "--verify", "--quiet", ref + "^{commit}", check=False)
        return p.stdout.decode().strip() if p.returncode == 0 else None

    def _status_paths(self) -> List[str]:
        raw = self.run("status", "--porcelain", "-z", "--untracked-files=no").stdout.decode("utf-8", "replace")
        # each record: "XY path"; do NOT strip the output - the first column of the first record may be a space
        return [rec[3:] for rec in raw.split("\0") if len(rec) > 3 and rec[2] == " "]

    def modified_tracked_files(self) -> List[str]:
        """Locally modified tracked files that a user could care about (generated files excluded)."""
        return [p for p in self._status_paths() if p not in GENERATED_FILES]

    def discard_generated_changes(self) -> List[str]:
        """Restore generated files (see GENERATED_FILES) to the committed version so the update can replace them."""
        changed = [p for p in self._status_paths() if p in GENERATED_FILES]
        if changed:
            self.run("checkout", "--", *changed)
        return changed

    # --- fetch / inspect ----------------------------------------------------------------
    def fetch_branch(self, url: str, branch: str, ref: str = UPDATE_REF) -> str:
        self.run("fetch", "--no-tags", "--force", "--quiet", url, f"+refs/heads/{branch}:{ref}", timeout=600)
        sha = self.rev(ref)
        if not sha:
            raise UpdateError("fetch_failed", f"Fetch of {branch} produced no commit")
        return sha

    def update_ref(self, ref: str, sha: str) -> None:
        self.run("update-ref", ref, sha)

    def delete_ref(self, ref: str) -> None:
        self.run("update-ref", "-d", ref, check=False)

    def ls_tree(self, sha: str) -> List[Tuple[str, str, str, str]]:
        """[(mode, type, object_sha, path)] for every entry of the commit's tree, recursively."""
        raw = self.run("ls-tree", "-r", "-z", "--full-tree", sha).stdout
        out = []
        for rec in raw.split(b"\0"):
            if not rec:
                continue
            meta, path = rec.split(b"\t", 1)
            mode, typ, obj = meta.decode().split(" ")
            out.append((mode, typ, obj, path.decode("utf-8", "replace")))
        return out

    def show_file(self, sha: str, path: str) -> bytes:
        p = self.run("show", f"{sha}:{path}", check=False)
        if p.returncode != 0:
            raise UpdateError("file_missing", f"{path} is not present in {sha[:8]}")
        return p.stdout

    def blobs(self, object_shas: List[str]) -> Dict[str, bytes]:
        """Read many blobs with one `git cat-file --batch` process."""
        if not object_shas:
            return {}
        stdin = ("\n".join(object_shas) + "\n").encode()
        raw = self.run("cat-file", "--batch", input_bytes=stdin, timeout=300).stdout
        out: Dict[str, bytes] = {}
        pos = 0
        while pos < len(raw):
            nl = raw.index(b"\n", pos)
            header = raw[pos:nl].decode().split(" ")
            if len(header) != 3:
                raise UpdateError("git_failed", f"Unexpected cat-file output: {header}")
            sha, _typ, size = header[0], header[1], int(header[2])
            start = nl + 1
            out[sha] = raw[start:start + size]
            pos = start + size + 1
        return out

    # --- moving the working tree ----------------------------------------------------------
    def reset_keep(self, sha: str) -> None:
        """`git reset --keep`: move the branch + working tree to `sha`, but ABORT (changing nothing)
        if that would overwrite uncommitted local changes."""
        self.run("reset", "--keep", sha, timeout=300)

    def reset_hard(self, sha: str) -> None:
        self.run("reset", "--hard", sha, timeout=300)

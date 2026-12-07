"""update-manifest.json: written by CI into the `release` branch, verified by every client before anything is applied.

{
  "schema": 1, "app": "relay",
  "version": "1.1.0", "released_at": "2026-12-03T20:00:00Z",
  "source_sha": "<dev commit the release was built from>",
  "requirements_sha256": "...", "frontend_lock_sha256": "...",
  "files_digest": "<sha256 over the sorted file list>",
  "files": { "backend/main.py": "<sha256>", ... }       # every file of the release except this manifest
}

What the client proves before applying (verify_release):
  1. the fetched commit is exactly the SHA the GitHub API reports for the release branch
  2. every file in the commit's tree is listed in the manifest with a matching SHA-256 (nothing added, missing or altered)
  3. files_digest matches; manifest.version == VERSION file == newest CHANGELOG.json entry
  4. no symlinks, submodules, absolute or `..` paths
  5. the version is newer than the installed one
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path, PurePosixPath
from typing import Any, Dict, Iterable, List, Optional

from . import changelog as cl
from . import version as ver
from .errors import UpdateError
from .gitops import Git

MANIFEST_NAME = "update-manifest.json"
SCHEMA = 1


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def files_digest(files: Dict[str, str]) -> str:
    h = hashlib.sha256()
    for path in sorted(files):
        h.update(path.encode("utf-8") + b"\0" + files[path].encode("ascii") + b"\n")
    return h.hexdigest()


def build_manifest(files: Dict[str, bytes], version: str, source_sha: str, released_at: str) -> Dict[str, Any]:
    """`files`: relative posix path -> content, for the whole release tree (without the manifest itself)."""
    hashes = {p: sha256_bytes(c) for p, c in files.items()}
    return {
        "schema": SCHEMA,
        "app": "relay",
        "version": version,
        "released_at": released_at,
        "source_sha": source_sha,
        "requirements_sha256": hashes.get("requirements.txt", ""),
        "frontend_lock_sha256": hashes.get("frontend/package-lock.json", ""),
        "files_digest": files_digest(hashes),
        "files": dict(sorted(hashes.items())),
    }


def _safe_path(path: str) -> bool:
    pp = PurePosixPath(path)
    return not (pp.is_absolute() or ".." in pp.parts or ".git" in pp.parts or "\\" in path or ":" in path.split("/")[0])


def verify_release(git: Git, sha: str, current_version: str) -> Dict[str, Any]:
    """Verify the commit `sha` that is already in the local object store. Returns the manifest or raises UpdateError."""
    tree = git.ls_tree(sha)
    entries: Dict[str, str] = {}
    for mode, typ, obj, path in tree:
        if typ != "blob" or mode not in ("100644", "100755"):
            raise UpdateError("unsafe_tree", f"Release contains a {typ}/{mode} entry ({path}); refusing")
        if not _safe_path(path):
            raise UpdateError("unsafe_tree", f"Release contains an unsafe path: {path}")
        entries[path] = obj

    if MANIFEST_NAME not in entries:
        raise UpdateError("manifest_missing", f"{MANIFEST_NAME} is missing from the release commit")
    blobs = git.blobs(sorted(set(entries.values())))
    return verify_files({path: blobs[obj] for path, obj in entries.items()}, current_version)


def verify_files(contents: Dict[str, bytes], current_version: str) -> Dict[str, Any]:
    """The same proof as `verify_release`, for a release that is NOT in a git repository (the unpacked release archive).

    `contents`: relative posix path -> file bytes, for every file of the release including the manifest itself.
    Returns the manifest or raises UpdateError.
    """
    for path in contents:
        if not _safe_path(path):
            raise UpdateError("unsafe_tree", f"Release contains an unsafe path: {path}")
    if MANIFEST_NAME not in contents:
        raise UpdateError("manifest_missing", f"{MANIFEST_NAME} is missing from the release")
    try:
        manifest = json.loads(contents[MANIFEST_NAME].decode("utf-8"))
        files: Dict[str, str] = manifest["files"]
        mver: str = manifest["version"]
    except (ValueError, KeyError, UnicodeDecodeError):
        raise UpdateError("manifest_invalid", f"{MANIFEST_NAME} is not valid")
    if manifest.get("schema") != SCHEMA or manifest.get("app") != "relay":
        raise UpdateError("manifest_invalid", "Unsupported manifest schema")

    actual = {p: sha256_bytes(c) for p, c in contents.items() if p != MANIFEST_NAME}
    missing = sorted(set(files) - set(actual))
    extra = sorted(set(actual) - set(files))
    changed = sorted(p for p in actual if p in files and actual[p] != files[p])
    if missing or extra or changed:
        raise UpdateError(
            "hash_mismatch",
            "Release content does not match its manifest "
            f"(missing {len(missing)}, unlisted {len(extra)}, altered {len(changed)}; e.g. {(missing + extra + changed)[:3]})",
            missing=missing[:10], extra=extra[:10], changed=changed[:10],
        )
    if files_digest(files) != manifest.get("files_digest"):
        raise UpdateError("hash_mismatch", "files_digest does not match the file list")

    if "VERSION" not in actual or contents["VERSION"].decode("utf-8").strip() != mver:
        raise UpdateError("version_mismatch", "VERSION file differs from the manifest version")
    if not ver.is_valid(mver):
        raise UpdateError("bad_version", f"Invalid version in manifest: {mver!r}")
    if "CHANGELOG.json" in contents:
        data = cl.parse(contents["CHANGELOG.json"].decode("utf-8"))
        if cl.entry_for(data, mver) is None:
            raise UpdateError("version_mismatch", f"CHANGELOG.json has no entry for {mver}")
    else:
        raise UpdateError("version_mismatch", "CHANGELOG.json is missing from the release")

    if not ver.is_newer(mver, current_version):
        raise UpdateError("not_newer", f"Release {mver} is not newer than the installed {current_version}")
    return manifest

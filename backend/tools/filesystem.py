import os
import fnmatch
import re
import shutil
import difflib
import subprocess
import tempfile
import ast
from pathlib import Path
from typing import Dict, Any, List, Optional
from backend.security.manager import security_manager
from backend.tools.ignore_rules import (  # noqa: F401  (IGNORED_DIRECTORIES re-exported)
    IGNORED_DIRECTORIES,
    GitignoreMatcher,
    classify_file,
    is_ignored_directory,
    is_ignored_filename,
    looks_binary,
    MAX_SOURCE_FILE_BYTES,
)

MAX_LIST_ENTRIES = 300      # list_dir never returns more entries than this
MAX_READ_BYTES = 2_000_000  # files bigger than this are only readable by line range


class FilesystemTools:
    def __init__(self, workspace_path: Path):
        self.workspace_path = Path(workspace_path).resolve()

    def _resolve(self, path: str | Path) -> Path:
        return security_manager.validate_workspace_path(self.workspace_path, path)

    def list_dir(self, subpath: str = ".", max_depth: int = 3, max_entries: int = MAX_LIST_ENTRIES) -> Dict[str, Any]:
        target = self._resolve(subpath)
        if not target.exists():
            raise FileNotFoundError(f"Directory not found: {subpath}")
        if not target.is_dir():
            raise NotADirectoryError(f"Path is not a directory: {subpath}")

        budget = {"left": max_entries, "omitted": 0}

        def build_tree(current_path: Path, current_depth: int):
            if current_depth > max_depth:
                return []
            items = []
            try:
                entries = sorted(os.scandir(current_path), key=lambda e: (not e.is_dir(), e.name.lower()))
            except PermissionError:
                return items
            for entry in entries:
                is_dir = entry.is_dir(follow_symlinks=False)
                if is_dir and is_ignored_directory(entry.name, current_path):
                    continue
                if not is_dir and is_ignored_filename(entry.name):
                    continue
                if budget["left"] <= 0:
                    budget["omitted"] += 1
                    continue
                budget["left"] -= 1
                rel_p = str(Path(entry.path).relative_to(self.workspace_path))
                if is_dir:
                    items.append({
                        "name": entry.name,
                        "path": rel_p,
                        "type": "directory",
                        "children": build_tree(Path(entry.path), current_depth + 1),
                    })
                else:
                    try:
                        size = entry.stat().st_size
                    except OSError:
                        size = 0
                    items.append({"name": entry.name, "path": rel_p, "type": "file", "size": size})
            return items

        result: Dict[str, Any] = {
            "root": str(target.relative_to(self.workspace_path)),
            "tree": build_tree(target, 1),
        }
        if budget["omitted"]:
            result["truncated"] = True
            result["omitted_entries"] = budget["omitted"]
            result["note"] = (
                f"Listing capped at {max_entries} entries ({budget['omitted']} omitted). "
                "List a narrower subpath, or use find_files / search_files."
            )
        return result

    def read_file(self, filepath: str, max_lines: int = 1000, start_line: int = 1) -> Dict[str, Any]:
        """Read `max_lines` lines starting at 1-based `start_line` (streamed; safe on big files)."""
        target = self._resolve(filepath)
        if not target.exists():
            raise FileNotFoundError(f"File not found: {filepath}")
        if not target.is_file():
            raise IsADirectoryError(f"Path is a directory, not a file: {filepath}")
        if looks_binary(target):
            raise ValueError(f"{filepath} looks like a binary file; refusing to read it as text.")

        start_line = max(1, int(start_line or 1))
        max_lines = max(1, int(max_lines or 1000))
        picked: List[str] = []
        total = 0
        with open(target, "r", encoding="utf-8", errors="replace") as f:
            for total, line in enumerate(f, start=1):
                if total >= start_line and len(picked) < max_lines:
                    picked.append(line)

        end_line = start_line + len(picked) - 1 if picked else start_line - 1
        return {
            "path": str(target.relative_to(self.workspace_path)),
            "total_lines": total,
            "start_line": start_line,
            "end_line": end_line,
            "content": "".join(picked),
            "truncated": end_line < total or start_line > 1,
        }

    def find_files(self, pattern: str, subpath: str = ".", max_results: int = 100) -> Dict[str, Any]:
        """
        Find files by name. `pattern` is a glob ('*.py', 'test_*.py', 'src/**/auth*') or a plain
        case-insensitive substring of the relative path ('auth', 'routes').
        Skips virtualenvs, VCS/dependency/build folders, lockfiles and binaries.
        """
        target = self._resolve(subpath)
        if not target.is_dir():
            raise NotADirectoryError(f"Path is not a directory: {subpath}")
        gitignore = GitignoreMatcher.from_workspace(self.workspace_path)
        has_glob = any(ch in pattern for ch in "*?[")
        needle = pattern.lower()
        results: List[str] = []
        scanned = 0
        for root, dirs, files in os.walk(target):
            root_p = Path(root)
            dirs[:] = sorted(
                d for d in dirs
                if not is_ignored_directory(d, root_p)
                and not gitignore.ignores(str((root_p / d).relative_to(self.workspace_path)), True)
            )
            for name in sorted(files):
                if is_ignored_filename(name):
                    continue
                scanned += 1
                rel = str((root_p / name).relative_to(self.workspace_path)).replace(os.sep, "/")
                hit = (fnmatch.fnmatch(rel.lower(), pattern.lower()) or fnmatch.fnmatch(name.lower(), pattern.lower())) \
                    if has_glob else needle in rel.lower()
                if hit and not gitignore.ignores(rel, False):
                    results.append(rel)
                    if len(results) >= max_results:
                        return {"pattern": pattern, "files": results, "truncated": True, "scanned": scanned}
        return {"pattern": pattern, "files": results, "truncated": False, "scanned": scanned}

    @staticmethod
    def _atomic_write_text(target: Path, content: str) -> None:
        """Replace a text file atomically so interrupted writes cannot truncate it."""
        target.parent.mkdir(parents=True, exist_ok=True)
        old_mode = None
        try:
            old_mode = target.stat().st_mode
        except OSError:
            pass
        fd, temp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            if old_mode is not None:
                os.chmod(temp_name, old_mode)
            os.replace(temp_name, target)
        except Exception:
            try:
                os.unlink(temp_name)
            except OSError:
                pass
            raise

    @staticmethod
    def _normalized_lines(text: str) -> List[str]:
        # Ignore indentation/trailing-space differences for matching only. The
        # original source slice is retained when applying the replacement.
        return [re.sub(r"\s+", " ", line.strip()) for line in text.splitlines()]

    def write_file(self, filepath: str, content: str) -> Dict[str, Any]:
        target = self._resolve(filepath)
        target.parent.mkdir(parents=True, exist_ok=True)

        existed = target.exists()
        old_content = ""
        if existed:
            with open(target, "r", encoding="utf-8", errors="replace", newline="") as f:
                old_content = f.read()

        self._atomic_write_text(target, content)
        diff = "".join(difflib.unified_diff(
            old_content.splitlines(keepends=True),
            content.splitlines(keepends=True),
            fromfile=f"a/{filepath}",
            tofile=f"b/{filepath}",
        ))

        return {
            "path": str(target.relative_to(self.workspace_path)),
            "created": not existed,
            "bytes_written": len(content.encode("utf-8")),
            "diff": diff,
            "status": "applied",
        }

    def edit_file_diff(self, filepath: str, search_block: str, replace_block: str) -> Dict[str, Any]:
        """Apply a unique exact or whitespace-tolerant block replacement atomically."""
        target = self._resolve(filepath)
        if not target.exists() or not target.is_file():
            raise FileNotFoundError(f"File not found: {filepath}")
        if not search_block:
            raise ValueError("search_block must not be empty")

        with open(target, "r", encoding="utf-8", errors="replace", newline="") as f:
            content = f.read()

        exact_count = content.count(search_block)
        if exact_count > 1:
            raise ValueError(
                f"Search block matches {exact_count} locations in {filepath}. "
                "Include more surrounding lines to identify one unique location."
            )
        match_start = content.find(search_block)
        match_end = match_start + len(search_block) if match_start >= 0 else -1
        match_mode = "exact"

        if match_start < 0:
            # Match whole lines after normalizing indentation and whitespace.
            # Requiring a unique match avoids silently editing the wrong block.
            source_lines = content.splitlines(keepends=True)
            search_lines = search_block.splitlines()
            normalized_source = self._normalized_lines("".join(source_lines))
            normalized_search = self._normalized_lines(search_block)
            candidates = []
            if normalized_search and any(normalized_search):
                width = len(normalized_search)
                for index in range(0, len(normalized_source) - width + 1):
                    if normalized_source[index:index + width] == normalized_search:
                        start = sum(len(line) for line in source_lines[:index])
                        end = start + sum(len(line) for line in source_lines[index:index + width])
                        candidates.append((start, end))
            if len(candidates) == 1:
                match_start, match_end = candidates[0]
                match_mode = "whitespace_normalized"
                # A line-oriented match includes the final source newline; keep
                # it when the model's search snippet omitted that terminator.
                if not search_block.endswith(("\n", "\r")) and content[match_end:match_end + 1] in ("\n", "\r"):
                    replace_block += content[match_end:match_end + 1]
            elif len(candidates) > 1:
                raise ValueError(
                    f"Search block matches {len(candidates)} locations in {filepath} after whitespace normalization. "
                    "Include more surrounding lines to identify one unique location."
                )
            else:
                # Give the model useful diagnostics rather than encouraging it
                # to resend the same failed edit.
                needle = next((line.strip() for line in search_block.splitlines() if line.strip()), "")
                nearby = []
                if needle:
                    for number, line in enumerate(content.splitlines(), start=1):
                        if needle[: min(40, len(needle))] in line.strip():
                            nearby.append(number)
                            if len(nearby) == 5:
                                break
                hint = f" Similar text may be near lines {nearby}." if nearby else " Re-read the target with read_file and use exact current lines."
                raise ValueError(f"Target block not found in {filepath}.{hint}")

        new_content = content[:match_start] + replace_block + content[match_end:]
        if new_content == content:
            return {"path": str(target.relative_to(self.workspace_path)), "diff": "", "status": "unchanged", "match_mode": match_mode}

        # Refuse to introduce a syntax error into a Python file that was valid
        # before the edit. Existing broken files remain editable for repair work.
        if target.suffix.lower() == ".py":
            try:
                ast.parse(content, filename=str(target))
                original_was_valid = True
            except SyntaxError:
                original_was_valid = False
            if original_was_valid:
                try:
                    ast.parse(new_content, filename=str(target))
                except SyntaxError as exc:
                    raise ValueError(
                        f"Edit rejected: it would make {filepath} invalid Python "
                        f"(line {exc.lineno}, {exc.msg}). Correct the replacement and retry."
                    ) from exc

        diff = "".join(difflib.unified_diff(
            content.splitlines(keepends=True),
            new_content.splitlines(keepends=True),
            fromfile=f"a/{filepath}",
            tofile=f"b/{filepath}",
        ))
        self._atomic_write_text(target, new_content)

        # Confirm the on-disk result before reporting success to the agent/UI.
        with open(target, "r", encoding="utf-8", errors="replace", newline="") as f:
            verified = f.read()
        if verified != new_content:
            raise IOError(f"Post-write verification failed for {filepath}")

        return {
            "path": str(target.relative_to(self.workspace_path)),
            "diff": diff,
            "status": "applied",
            "match_mode": match_mode,
            "verified": True,
        }

    def delete_file(self, filepath: str) -> Dict[str, Any]:
        target = self._resolve(filepath)
        if not target.exists():
            raise FileNotFoundError(f"Path not found: {filepath}")

        if target.is_dir():
            shutil.rmtree(target)
            return {"path": filepath, "type": "directory", "status": "deleted"}
        else:
            target.unlink()
            return {"path": filepath, "type": "file", "status": "deleted"}

    def create_directory(self, dirpath: str) -> Dict[str, Any]:
        target = self._resolve(dirpath)
        target.mkdir(parents=True, exist_ok=True)
        return {"path": str(target.relative_to(self.workspace_path)), "status": "created"}

    @staticmethod
    def _looks_like_regex(pattern: str) -> bool:
        return bool(re.search(r"\||\\|\.\*|\.\+|^\^|\$$|\[[^\]]+\]|\(\?", pattern))

    def search_files(self, pattern: str, subpath: str = ".", is_regex: Optional[bool] = None, max_results: int = 60) -> Dict[str, Any]:
        """
        Case-insensitive text search. `is_regex=None` auto-detects: patterns such as 'a|b' or 'foo.*bar' are treated as
        regex, anything else as literal text. Uses ripgrep when available.
        Returns matches (max 5 per file so one noisy file cannot hide the rest) plus a per-file overview.
        """
        target = self._resolve(subpath)
        use_regex = self._looks_like_regex(pattern) if is_regex is None else bool(is_regex)
        note = None
        if use_regex:
            try:
                re.compile(pattern)
            except re.error as exc:
                use_regex, note = False, f"Invalid regex ({exc}); searched for the text literally instead."
        results: List[Dict[str, Any]] = []
        engine = "python"

        try:
            cmd = ["rg", "--json", "-i", "-m", "5"]
            if not use_regex:
                cmd.append("-F")
            for ig in sorted(IGNORED_DIRECTORIES):
                cmd.extend(["-g", f"!**/{ig}/**"])
            cmd.extend(["-g", "!**/*.min.js", "-g", "!**/*.map", "-g", "!**/*.lock",
                        "-g", "!**/package-lock.json", "--max-columns", "300", "--max-filesize", "1M"])
            cmd.extend(["-e", pattern, str(target)])
            proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=15)
            if proc.returncode in (0, 1):
                import json
                engine = "ripgrep"
                for line in proc.stdout.splitlines():
                    try:
                        data = json.loads(line)
                        if data.get("type") != "match":
                            continue
                        m = data["data"]
                        results.append({
                            "file": str(Path(m["path"]["text"]).relative_to(self.workspace_path)),
                            "line": m["line_number"],
                            "text": m["lines"]["text"].strip()[:300],
                        })
                        if len(results) >= max_results:
                            break
                    except Exception:
                        continue
        except Exception:
            engine = "python"

        if engine == "python":
            compiled = re.compile(pattern if use_regex else re.escape(pattern), re.IGNORECASE)
            done = False
            for root, dirs, files in os.walk(target):
                dirs[:] = [d for d in dirs if not is_ignored_directory(d, Path(root))]
                for file in files:
                    if classify_file(file) is None:
                        continue
                    fpath = Path(root) / file
                    try:
                        if fpath.stat().st_size > MAX_SOURCE_FILE_BYTES:
                            continue
                        per_file = 0
                        with open(fpath, "r", encoding="utf-8", errors="ignore") as f:
                            for idx, line in enumerate(f, start=1):
                                if compiled.search(line):
                                    results.append({"file": str(fpath.relative_to(self.workspace_path)), "line": idx, "text": line.strip()[:300]})
                                    per_file += 1
                                    if len(results) >= max_results:
                                        done = True
                                    if per_file >= 5 or done:
                                        break
                    except Exception:
                        continue
                    if done:
                        break
                if done:
                    break

        overview: Dict[str, int] = {}
        for r in results:
            overview[r["file"]] = overview.get(r["file"], 0) + 1
        out: Dict[str, Any] = {
            "pattern": pattern,
            "mode": "regex" if use_regex else "literal",
            "case_sensitive": False,
            "results": results,
            "files_with_matches": [{"file": f, "matches_shown": n} for f, n in sorted(overview.items(), key=lambda kv: -kv[1])],
            "truncated": len(results) >= max_results,
            "engine": engine,
        }
        if note:
            out["note"] = note
        if not results:
            out["hint"] = (
                "No matches. Matching is case-insensitive. Try ONE shorter or different term (an identifier, a UI string, "
                "a Polish/English synonym), or use find_files to locate files by name. Do not repeat the same query."
            )
        return out

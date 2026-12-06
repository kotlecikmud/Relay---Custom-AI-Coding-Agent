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
    MODEL_FILE_EXTENSIONS,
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

    # ---- edit_file helpers ------------------------------------------------------------------------------------------
    FUZZY_MIN_RATIO = 0.90      # a near-miss is applied only when it is at least this similar ...
    FUZZY_MARGIN = 0.05         # ... and clearly better than the next best place in the file
    FUZZY_MIN_SAME_LINES = 0.6  # ... and at least this share of its lines must be identical (a typo, not a different block)
    MAX_FUZZY_CANDIDATES = 300

    @staticmethod
    def _detect_newline(text: str) -> str:
        crlf = text.count("\r\n")
        return "\r\n" if crlf and crlf >= text.count("\n") - crlf else "\n"

    @staticmethod
    def _to_newline(text: str, newline: str) -> str:
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        return text.replace("\n", newline) if newline != "\n" else text

    @staticmethod
    def _indent_of(line: str) -> str:
        return line[: len(line) - len(line.lstrip(" \t"))]

    def _line_window_matches(self, source_lines: List[str], search_lines: List[str]):
        """(exact_whitespace_normalized_starts, best_fuzzy) for a block of lines inside the file's lines.
        best_fuzzy = (ratio, second_ratio, start_index) or None."""
        norm_src = [re.sub(r"\s+", " ", l.strip()) for l in source_lines]
        norm_search = [re.sub(r"\s+", " ", l.strip()) for l in search_lines]
        width = len(norm_search)
        if not width or width > len(norm_src):
            return [], None
        exact = [i for i in range(0, len(norm_src) - width + 1) if norm_src[i:i + width] == norm_search]
        if exact:
            return exact, None

        # Fuzzy: only look at windows that share at least one meaningful line with the search block
        anchors = {}
        for off, line in enumerate(norm_search):
            if len(line) >= 6:
                anchors.setdefault(line, []).append(off)
        starts: set = set()
        for idx, line in enumerate(norm_src):
            for off in anchors.get(line, ()):
                s = idx - off
                if 0 <= s <= len(norm_src) - width:
                    starts.add(s)
            if len(starts) > self.MAX_FUZZY_CANDIDATES:
                break
        if not starts:   # no identical line at all: compare the first line approximately
            head = next((l for l in norm_search if len(l) >= 6), None)
            if head:
                for idx, line in enumerate(norm_src):
                    if difflib.SequenceMatcher(None, head, line).quick_ratio() > 0.8 and \
                            difflib.SequenceMatcher(None, head, line).ratio() > 0.8:
                        s = idx - norm_search.index(head)
                        if 0 <= s <= len(norm_src) - width:
                            starts.add(s)
                    if len(starts) > self.MAX_FUZZY_CANDIDATES:
                        break
        scored = []
        joined_search = "\n".join(norm_search)
        for s in sorted(starts):
            window = norm_src[s:s + width]
            ratio = difflib.SequenceMatcher(None, joined_search, "\n".join(window)).ratio()
            same_lines = sum(1 for a, b in zip(window, norm_search) if a == b) / width
            scored.append((ratio, s, same_lines))
        if not scored:
            return [], None
        scored.sort(reverse=True)
        best = scored[0]
        second = next((r for r, s, _ in scored[1:] if abs(s - best[1]) >= width), 0.0)   # a different place, not an overlapping window
        return [], (best[0], second, best[1], best[2])

    @staticmethod
    def _numbered_excerpt(lines: List[str], start: int, width: int, context: int = 2, cap: int = 60) -> str:
        lo = max(0, start - context)
        hi = min(len(lines), start + width + context)
        if hi - lo > cap:
            hi = lo + cap
        return "\n".join(f"{n + 1:>5}| {lines[n].rstrip()}" for n in range(lo, hi))

    def _reindent(self, replace_block: str, search_first: str, file_first: str) -> str:
        """The block matched in a file whose indentation differs from the model's: shift the replacement the same way."""
        s_ind, f_ind = self._indent_of(search_first), self._indent_of(file_first)
        if s_ind == f_ind:
            return replace_block
        first_rep = next((l for l in replace_block.splitlines() if l.strip()), "")
        if self._indent_of(first_rep) != s_ind:
            return replace_block          # the model already indented the replacement differently: trust it
        out = []
        for line in replace_block.splitlines(keepends=True):
            if not line.strip():
                out.append(line)
            elif f_ind.startswith(s_ind):
                out.append(f_ind[len(s_ind):] + line)
            elif s_ind.startswith(f_ind) and line.startswith(s_ind[len(f_ind):]):
                out.append(line[len(s_ind) - len(f_ind):])
            else:
                out.append(line)
        return "".join(out)

    def edit_file_diff(self, filepath: str, search_block: str, replace_block: str) -> Dict[str, Any]:
        """Apply a unique block replacement atomically.

        Matching is tried from strict to forgiving, and a forgiving match is only used when it is unambiguous:
          1. exact text            2. exact text after converting the model's line endings to the file's (CRLF files)
          3. same lines ignoring indentation / spacing / blank lines at the edges
          4. near-identical lines (>= 90 % similar, clearly better than any other place)
        When nothing matches, the error shows the closest text in the file with line numbers so the next try can copy it.
        """
        target = self._resolve(filepath)
        if not target.exists() or not target.is_file():
            raise FileNotFoundError(f"File not found: {filepath}. To create a new file use write_file; to find the right path use find_files.")
        if not search_block or not search_block.strip():
            raise ValueError("search_block must not be empty. To add text to a file give a few existing lines as search_block "
                             "and the same lines plus the new text as replace_block, or use write_file for the whole file.")

        with open(target, "r", encoding="utf-8", errors="replace", newline="") as f:
            content = f.read()
        newline = self._detect_newline(content)
        search_nl = self._to_newline(search_block, newline)
        replace_nl = self._to_newline(replace_block, newline)

        match_start, match_end, match_mode = -1, -1, "exact"
        for candidate, mode in ((search_block, "exact"), (search_nl, "exact_newline_adjusted")):
            count = content.count(candidate)
            if count > 1:
                raise ValueError(
                    f"Search block matches {count} locations in {filepath}. "
                    "Include more surrounding lines to identify one unique location."
                )
            if count == 1:
                match_start = content.find(candidate)
                match_end = match_start + len(candidate)
                match_mode = mode
                if mode == "exact_newline_adjusted":
                    replace_block = replace_nl
                break

        if match_start < 0:
            source_lines = content.splitlines(keepends=True)
            search_lines = search_block.splitlines()
            while search_lines and not search_lines[0].strip():
                search_lines.pop(0)
            while search_lines and not search_lines[-1].strip():
                search_lines.pop()
            exact_starts, fuzzy = self._line_window_matches(source_lines, search_lines) if search_lines else ([], None)
            width = len(search_lines)
            chosen: Optional[int] = None
            if len(exact_starts) == 1:
                chosen, match_mode = exact_starts[0], "whitespace_normalized"
            elif len(exact_starts) > 1:
                raise ValueError(
                    f"Search block matches {len(exact_starts)} locations in {filepath} after whitespace normalization. "
                    "Include more surrounding lines to identify one unique location."
                )
            elif (fuzzy and width >= 2 and fuzzy[0] >= self.FUZZY_MIN_RATIO and fuzzy[0] - fuzzy[1] >= self.FUZZY_MARGIN
                    and fuzzy[3] >= self.FUZZY_MIN_SAME_LINES):
                # a typo-level difference in a block where most lines are identical: safe to apply, and reported as such
                chosen, match_mode = fuzzy[2], f"fuzzy_{int(fuzzy[0] * 100)}pct"

            if chosen is None:
                if fuzzy:
                    where = f"lines {fuzzy[2] + 1}-{fuzzy[2] + width}"
                    excerpt = self._numbered_excerpt(source_lines, fuzzy[2], width)
                    detail = (f" The closest text in the file is at {where} ({int(fuzzy[0] * 100)}% similar):\n{excerpt}\n"
                              "Copy the lines you want to change exactly from there, or use write_file for the whole file.")
                else:
                    needle = next((l.strip() for l in search_lines if l.strip()), "")
                    nearby = []
                    if needle:
                        for number, line in enumerate(content.splitlines(), start=1):
                            if needle[: min(40, len(needle))] in line.strip():
                                nearby.append(number)
                                if len(nearby) == 5:
                                    break
                    detail = (f" Similar text may be near lines {nearby}." if nearby
                              else " Nothing similar was found. Re-read the target with read_file and use exact current lines.")
                raise ValueError(f"Target block not found in {filepath}.{detail}")

            start = sum(len(l) for l in source_lines[:chosen])
            end = start + sum(len(l) for l in source_lines[chosen:chosen + width])
            file_first = next((l for l in source_lines[chosen:chosen + width] if l.strip()), "")
            search_first = next((l for l in search_lines if l.strip()), "")
            replace_block = self._reindent(replace_nl, search_first, file_first)
            match_start, match_end = start, end
            # a line-oriented match includes the final source newline; keep it when the model's snippet left it out
            if not search_block.rstrip(" \t").endswith(("\n", "\r")) and content[match_start:match_end].endswith(("\n", "\r")) \
                    and not replace_block.endswith(("\n", "\r")):
                replace_block += newline

        new_content = content[:match_start] + replace_block + content[match_end:]
        if new_content == content:
            return {"path": str(target.relative_to(self.workspace_path)), "diff": "", "status": "unchanged", "match_mode": match_mode}

        # Refuse to introduce a syntax error into a Python file that was valid before the edit. Existing broken files
        # remain editable for repair work.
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
                    bad = new_content.splitlines()
                    excerpt = self._numbered_excerpt(bad, max(0, (exc.lineno or 1) - 1), 1, context=2, cap=8) if bad else ""
                    raise ValueError(
                        f"Edit rejected: it would make {filepath} invalid Python "
                        f"(line {exc.lineno}, {exc.msg}). The file was NOT changed. Result around the problem:\n{excerpt}\n"
                        "Correct the replacement (balanced brackets/quotes, complete statements) and retry; if the change needs "
                        "several coordinated edits, use write_file with the whole new file."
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
            for ext in sorted(MODEL_FILE_EXTENSIONS):          # 3D / CAD files (some are ASCII: .obj .stl .step): never grepped as text
                cmd.extend(["-g", f"!**/*{ext}"])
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
                    if classify_file(file) in (None, "model"):      # 3D / CAD files are never grepped as text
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

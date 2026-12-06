"""
Environment understanding for large repositories.

Before the agent touches anything it scans the workspace once and builds a *compact map*:
languages, key files, folder structure and per-file symbol outlines (classes/functions).
Virtualenvs, .git, dependency folders, build output, binaries, lockfiles and anything in the
root .gitignore are skipped (see backend/tools/ignore_rules.py).

The map is rendered into the system prompt within a fixed character budget, together with
a ranked list of files that look relevant to the user's task, so the model starts with a
useful picture of the repo instead of burning iterations on list_dir / blind searching.
"""
from __future__ import annotations

import ast
import os
import re
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from backend.context.model_files import describe_model_file
from backend.tools.ignore_rules import (
    GitignoreMatcher,
    MAX_SOURCE_FILE_BYTES,
    SOURCE_EXTENSIONS,
    classify_file,
    is_ignored_directory,
    looks_binary,
)

MAX_FILES = 20_000            # hard stop for pathological trees
MAX_SYMBOL_FILES = 2_500      # files we open to extract symbols
MAX_SYMBOL_BYTES = 200_000    # per file
SCAN_TIME_BUDGET_SECONDS = 8.0
DEFAULT_MAP_CHARS = 7_000

KEY_FILE_NAMES = {
    "README.md", "README.rst", "README", "AGENTS.md", "CONTRIBUTING.md", "package.json",
    "pyproject.toml", "setup.py", "setup.cfg", "requirements.txt", "Cargo.toml", "go.mod",
    "pom.xml", "build.gradle", "build.gradle.kts", "composer.json", "Gemfile", "Makefile",
    "Dockerfile", "docker-compose.yml", "docker-compose.yaml", "tsconfig.json", "vite.config.ts",
    "pytest.ini", "tox.ini", ".env.example", "alembic.ini",
}
ENTRY_POINT_NAMES = {
    "main.py", "app.py", "manage.py", "wsgi.py", "asgi.py", "__main__.py", "index.js", "index.ts",
    "index.tsx", "main.ts", "main.tsx", "main.js", "server.js", "server.ts", "main.go", "main.rs",
    "lib.rs", "Program.cs", "Main.java",
}
STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "into", "when", "then", "than", "not",
    "are", "was", "were", "has", "have", "had", "bug", "fix", "update", "change", "make", "please",
    "add", "remove", "issue", "error", "problem", "should", "does", "doesn", "don", "can", "cannot",
    "work", "works", "working", "broken", "code", "file", "files", "function", "functionality",
    "feature", "implement", "its", "all", "any", "new", "use", "using", "used", "get", "set",
    "why", "how", "what", "where", "which", "about", "also", "just", "like", "need", "want",
}

_JS_SYMBOL_RE = re.compile(
    r"^\s*(?:export\s+(?:default\s+)?)?(?:async\s+)?"
    r"(?:function\*?\s+([A-Za-z_$][\w$]*)|class\s+([A-Za-z_$][\w$]*)|"
    r"(?:interface|type|enum)\s+([A-Za-z_$][\w$]*)|"
    r"(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*(?::[^=]+)?=\s*(?:async\s*)?(?:\([^)]*\)|[A-Za-z_$][\w$]*)\s*(?::[^=]+)?=>)",
    re.MULTILINE,
)
_GO_SYMBOL_RE = re.compile(r"^(?:func\s+(?:\([^)]*\)\s*)?([A-Za-z_]\w*)|type\s+([A-Za-z_]\w*)\s+(?:struct|interface))", re.MULTILINE)
_RUST_SYMBOL_RE = re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?(?:fn|struct|enum|trait|impl)\s+([A-Za-z_]\w*)", re.MULTILINE)
_GENERIC_SYMBOL_RE = re.compile(
    r"^\s*(?:public|private|protected|static|final|abstract|internal|open|sealed|async|\s)*"
    r"(?:class|interface|enum|struct|trait|def|fun|func|function|fn)\s+([A-Za-z_]\w*)",
    re.MULTILINE,
)

# (path, mtime_ns, size) -> symbols, so repeated scans only re-read changed files.
_SYMBOL_CACHE: Dict[Tuple[str, int, int], List[str]] = {}


@dataclass
class FileInfo:
    path: str                     # posix-style, relative to workspace
    kind: str                     # "source" | "config"
    language: Optional[str]
    size: int
    symbols: List[str] = field(default_factory=list)
    mtime_ns: int = 0


@dataclass
class RepoMap:
    root: str
    files: List[FileInfo]
    languages: Dict[str, int]
    dir_counts: Dict[str, int]    # directory -> number of indexed files directly inside
    key_files: List[str]
    entry_points: List[str]
    test_files: List[str]
    ignored_dir_names: List[str]
    skipped_files: int
    truncated: bool
    scan_seconds: float
    # how this map was produced: reused / reparsed / added / removed (not persisted)
    stats: Dict[str, int] = field(default_factory=dict)

    # ---- persistence -------------------------------------------------------------
    def to_dict(self) -> Dict:
        """Compact JSON-safe form (files as arrays) for storing in the database."""
        return {
            "root": self.root,
            "files": [[f.path, f.kind, f.language, f.size, f.mtime_ns, f.symbols] for f in self.files],
            "languages": self.languages,
            "dir_counts": self.dir_counts,
            "key_files": self.key_files,
            "entry_points": self.entry_points,
            "test_files": self.test_files,
            "ignored_dir_names": self.ignored_dir_names,
            "skipped_files": self.skipped_files,
            "truncated": self.truncated,
            "scan_seconds": self.scan_seconds,
        }

    @classmethod
    def from_dict(cls, d: Dict) -> "RepoMap":
        return cls(
            root=d["root"],
            files=[FileInfo(path=r[0], kind=r[1], language=r[2], size=r[3], mtime_ns=r[4], symbols=list(r[5])) for r in d["files"]],
            languages=dict(d["languages"]),
            dir_counts=dict(d["dir_counts"]),
            key_files=list(d["key_files"]),
            entry_points=list(d["entry_points"]),
            test_files=list(d["test_files"]),
            ignored_dir_names=list(d["ignored_dir_names"]),
            skipped_files=int(d["skipped_files"]),
            truncated=bool(d["truncated"]),
            scan_seconds=float(d["scan_seconds"]),
        )

    # ---- summary -----------------------------------------------------------------
    @property
    def source_file_count(self) -> int:
        return sum(1 for f in self.files if f.kind == "source")

    def one_line_summary(self) -> str:
        langs = ", ".join(l for l, _ in Counter(self.languages).most_common(3)) or "no source files"
        return f"Scanned {len(self.files)} files in {len(self.dir_counts)} folders ({langs})"

    # ---- relevance ---------------------------------------------------------------
    @staticmethod
    def _tokens(text: str) -> List[str]:
        spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)
        parts = re.split(r"[^A-Za-z0-9]+", spaced.lower())
        return [p for p in parts if len(p) >= 3 and p not in STOPWORDS]

    def relevant_files(self, query: str, limit: int = 8) -> List[str]:
        """Rank indexed files by how well their path/symbols match the task description."""
        if not query:
            return []
        by_path = {f.path: f for f in self.files}
        scores: Dict[str, float] = defaultdict(float)

        # 1) explicit mentions: "backend/api/routes.py", "routes.py", "`AgentLoop`"
        for m in re.findall(r"[\w./\\-]+\.\w{1,6}", query):
            m = m.replace("\\", "/").lstrip("./")
            if m in by_path:
                scores[m] += 20
            else:
                for p in by_path:
                    if p.endswith("/" + m) or p.rsplit("/", 1)[-1] == m:
                        scores[p] += 12
        idents = set(re.findall(r"`([^`\n]{2,80})`", query)) | set(re.findall(r"\b[A-Za-z_]\w*_\w+\b|\b[A-Z][a-z]+[A-Z]\w*\b", query))
        for f in self.files:
            for sym in f.symbols:
                if sym in idents:
                    scores[f.path] += 10

        # 2) token overlap with path & symbols
        q_tokens = set(self._tokens(query))
        if q_tokens:
            for f in self.files:
                name_tokens = set(self._tokens(f.path.rsplit("/", 1)[-1]))
                dir_tokens = set(self._tokens(f.path.rsplit("/", 1)[0])) if "/" in f.path else set()
                sym_tokens = set()
                for sym in f.symbols:
                    sym_tokens.update(self._tokens(sym))
                s = 3.0 * len(q_tokens & name_tokens) + 1.0 * len(q_tokens & dir_tokens) + 2.0 * len(q_tokens & sym_tokens)
                if s:
                    if f.kind == "config":
                        s *= 0.4
                    if f.path in self.test_files:
                        s *= 0.8
                    scores[f.path] += s

        ranked = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))
        if not ranked:
            return []
        cutoff = ranked[0][1] * 0.3  # drop weak matches that would only add noise to the prompt
        return [p for p, sc in ranked[:limit] if sc >= cutoff]

    # ---- rendering ---------------------------------------------------------------
    def render(self, focus_files: Optional[List[str]] = None, max_chars: int = DEFAULT_MAP_CHARS) -> str:
        lines: List[str] = []
        lines.append(
            f"Repository map ({len(self.files)} files indexed, {len(self.dir_counts)} folders"
            f"{', scan truncated' if self.truncated else ''}). "
            f"Not scanned: {', '.join(self.ignored_dir_names[:10]) or 'nothing special'}, binaries, lockfiles, .gitignore matches."
        )
        if self.languages:
            lines.append("Languages: " + ", ".join(f"{l} ({n})" for l, n in Counter(self.languages).most_common(6)))
        if self.key_files:
            lines.append("Key files: " + ", ".join(self.key_files[:14]))
        if self.entry_points:
            lines.append("Entry points: " + ", ".join(self.entry_points[:8]))
        if self.test_files:
            lines.append(f"Tests: {len(self.test_files)} files, e.g. " + ", ".join(self.test_files[:4]))

        by_path = {f.path: f for f in self.files}
        if focus_files:
            lines.append("")
            lines.append("Files most likely relevant to this task (verify by reading before editing):")
            for p in focus_files:
                f = by_path.get(p)
                sym = f" -> {', '.join(f.symbols[:8])}" if f and f.symbols else ""
                lines.append(f"  {p}{sym}")

        lines.append("")
        lines.append("Structure (folder: files [symbols]):")
        header = "\n".join(lines)
        budget = max_chars - len(header) - 120
        listed_files = 0

        by_dir: Dict[str, List[FileInfo]] = defaultdict(list)
        for f in self.files:
            by_dir[f.path.rsplit("/", 1)[0] if "/" in f.path else "."].append(f)

        # Show folders with the most source first, but print them in path order for readability.
        priority = sorted(by_dir, key=lambda d: (-sum(1 for x in by_dir[d] if x.kind == "source"), d))
        body: Dict[str, str] = {}
        used = 0
        for d in priority:
            entries = []
            for f in sorted(by_dir[d], key=lambda x: (x.kind != "source", x.path)):
                name = f.path.rsplit("/", 1)[-1]
                sym = f"[{', '.join(f.symbols[:4])}{'…' if len(f.symbols) > 4 else ''}]" if f.symbols else ""
                entries.append(f"{name}{sym}")
            full = f"{d}/: " + ", ".join(entries)
            # progressively degrade: full -> names only -> count only
            names_only = f"{d}/: " + ", ".join(e.split("[", 1)[0] for e in entries)
            count_only = f"{d}/: {len(entries)} files"
            for candidate in (full, names_only, count_only):
                if used + len(candidate) + 1 <= budget:
                    body[d] = candidate
                    used += len(candidate) + 1
                    listed_files += len(entries) if candidate is not count_only else 0
                    break
        omitted = [d for d in by_dir if d not in body]
        out = [header] + [body[d] for d in sorted(body)]
        if omitted:
            out.append(f"(+{len(omitted)} more folders not shown; use list_dir / find_files / search_files)")
        return "\n".join(out)


class RepoScanner:
    def __init__(self, workspace: Path, max_files: int = MAX_FILES, time_budget: float = SCAN_TIME_BUDGET_SECONDS):
        self.workspace = Path(workspace).resolve()
        self.max_files = max_files
        self.time_budget = time_budget

    def scan(self, previous: Optional[RepoMap] = None) -> RepoMap:
        """
        Walk the workspace. With `previous` (the persisted map) only files whose size/mtime changed are re-read;
        everything else keeps its stored symbols, so refreshing a big repo costs a stat() per file.
        """
        started = time.monotonic()
        prev = {f.path: f for f in previous.files} if previous else {}
        stats = {"reused": 0, "reparsed": 0, "added": 0, "removed": 0}
        seen: set = set()
        gitignore = GitignoreMatcher.from_workspace(self.workspace)
        files: List[FileInfo] = []
        ignored_dirs: Counter = Counter()
        skipped = 0
        truncated = False
        symbol_budget = MAX_SYMBOL_FILES

        for root, dirs, names in os.walk(self.workspace):  # followlinks=False: symlink loops are impossible
            root_p = Path(root)
            kept = []
            for d in sorted(dirs):
                rel_d = str((root_p / d).relative_to(self.workspace))
                if is_ignored_directory(d, root_p) or gitignore.ignores(rel_d, True):
                    ignored_dirs[d] += 1
                else:
                    kept.append(d)
            dirs[:] = kept

            for name in sorted(names):
                kind = classify_file(name)
                if kind is None:
                    skipped += 1
                    continue
                full = root_p / name
                rel = str(full.relative_to(self.workspace)).replace(os.sep, "/")
                if gitignore.ignores(rel, False):
                    skipped += 1
                    continue
                try:
                    st = full.stat()
                except OSError:
                    skipped += 1
                    continue
                if (st.st_size > MAX_SOURCE_FILE_BYTES and kind != "model") or full.is_symlink():   # big 3D files are listed, never read
                    skipped += 1
                    continue
                lang = SOURCE_EXTENSIONS.get(full.suffix.lower())
                symbols: List[str] = []
                old = prev.get(rel)
                seen.add(rel)
                if old is not None and old.mtime_ns == st.st_mtime_ns and old.size == st.st_size:
                    symbols = old.symbols            # unchanged since the stored scan: no file read at all
                    stats["reused"] += 1
                else:
                    stats["reparsed" if old is not None else "added"] += 1
                    if kind == "source" and symbol_budget > 0 and time.monotonic() - started < self.time_budget:
                        symbols = self._symbols(full, rel, st)
                        symbol_budget -= 1
                    elif kind == "model":
                        symbols = describe_model_file(full)      # header bytes + the .3d.json sidecar only: no UTF-8 decode of binaries
                files.append(FileInfo(path=rel, kind=kind, language=lang, size=st.st_size, symbols=symbols, mtime_ns=st.st_mtime_ns))
                if len(files) >= self.max_files:
                    truncated = True
                    break
            if truncated or time.monotonic() - started > self.time_budget * 2:
                truncated = True
                break

        languages = Counter(f.language for f in files if f.language)
        dir_counts: Dict[str, int] = defaultdict(int)
        for f in files:
            dir_counts[f.path.rsplit("/", 1)[0] if "/" in f.path else "."] += 1

        key_files = [f.path for f in files if f.path.rsplit("/", 1)[-1] in KEY_FILE_NAMES and f.path.count("/") <= 2]
        key_files.sort(key=lambda p: (p.count("/"), p))
        entry_points = [f.path for f in files if f.path.rsplit("/", 1)[-1] in ENTRY_POINT_NAMES]
        entry_points.sort(key=lambda p: (p.count("/"), p))
        test_files = [f.path for f in files if self._is_test(f.path)]

        return RepoMap(
            root=str(self.workspace),
            files=files,
            languages=dict(languages),
            dir_counts=dict(dir_counts),
            key_files=key_files,
            entry_points=entry_points[:20],
            test_files=test_files,
            ignored_dir_names=[n for n, _ in ignored_dirs.most_common()],
            skipped_files=skipped,
            truncated=truncated,
            scan_seconds=round(time.monotonic() - started, 3),
            stats={**stats, "removed": 0 if truncated else len(set(prev) - seen)},
        )

    # ---- helpers -----------------------------------------------------------------
    @staticmethod
    def _is_test(rel: str) -> bool:
        name = rel.rsplit("/", 1)[-1].lower()
        parts = rel.lower().split("/")
        return (
            name.startswith("test_") or name.endswith(("_test.py", "_test.go", ".test.ts", ".test.tsx", ".test.js", ".spec.ts", ".spec.js", "_spec.rb"))
            or "tests" in parts[:-1] or "__tests__" in parts[:-1]
        )

    def _symbols(self, full: Path, rel: str, st: os.stat_result) -> List[str]:
        key = (str(full), st.st_mtime_ns, st.st_size)
        cached = _SYMBOL_CACHE.get(key)
        if cached is not None:
            return cached
        symbols: List[str] = []
        try:
            if looks_binary(full):
                return []
            with open(full, "r", encoding="utf-8", errors="ignore") as fh:
                text = fh.read(MAX_SYMBOL_BYTES)
            symbols = self.extract_symbols(text, full.suffix.lower())
        except OSError:
            symbols = []
        if len(_SYMBOL_CACHE) > 50_000:
            _SYMBOL_CACHE.clear()
        _SYMBOL_CACHE[key] = symbols
        return symbols

    @staticmethod
    def extract_symbols(text: str, ext: str, limit: int = 40) -> List[str]:
        out: List[str] = []
        if ext in (".py", ".pyi"):
            try:
                tree = ast.parse(text)
            except (SyntaxError, ValueError, RecursionError):
                tree = None
            if tree is not None:
                for node in tree.body:
                    if isinstance(node, ast.ClassDef):
                        out.append(node.name)
                        out.extend(
                            f"{node.name}.{n.name}" for n in node.body
                            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and not n.name.startswith("__")
                        )
                    elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        out.append(node.name)
                return out[:limit]
        if ext in (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".vue", ".svelte"):
            for m in _JS_SYMBOL_RE.finditer(text):
                out.append(next(g for g in m.groups() if g))
        elif ext == ".go":
            for m in _GO_SYMBOL_RE.finditer(text):
                out.append(next(g for g in m.groups() if g))
        elif ext == ".rs":
            out.extend(m.group(1) for m in _RUST_SYMBOL_RE.finditer(text))
        else:
            out.extend(m.group(1) for m in _GENERIC_SYMBOL_RE.finditer(text))
        seen = set()
        deduped = [s for s in out if not (s in seen or seen.add(s))]
        return deduped[:limit]

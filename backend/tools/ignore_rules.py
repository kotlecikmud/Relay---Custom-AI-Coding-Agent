"""
Single source of truth for "what is not source code".

Used by the repository scanner, the filesystem tools (list_dir / search_files / find_files)
and the project detector so that virtualenvs, VCS folders, dependency trees, build output,
binaries and lockfiles are never walked, listed, searched or sent to the model.
"""
from __future__ import annotations

import fnmatch
import os
from pathlib import Path
from typing import Iterable, List, Optional

# Directories that are never source code, wherever they appear in the tree.
IGNORED_DIRECTORIES = {
    # Relay 3D modeling scratch: previews, trash, temp job files
    ".relay3d",
    # VCS
    ".git", ".hg", ".svn",
    # Python environments & caches
    "venv", ".venv", "virtualenv", ".virtualenv", "__pycache__", "site-packages",
    ".pytest_cache", ".ruff_cache", ".mypy_cache", ".tox", ".nox", ".eggs",
    ".ipynb_checkpoints", "htmlcov",
    # JS / TS
    "node_modules", "bower_components", ".next", ".nuxt", ".svelte-kit", ".turbo",
    ".parcel-cache", ".angular", ".yarn",
    # Build output & generic caches
    "dist", "build", "coverage", ".cache", ".gradle", ".terraform",
    # Editors
    ".idea", ".vscode",
    # Third-party code checked into the repo
    "vendor",
}

# Directory names that are only build output when a build manifest sits next to them.
CONDITIONAL_DIRECTORIES = {
    "target": ("Cargo.toml", "pom.xml", "build.gradle", "build.gradle.kts"),
    "env": ("pyvenv.cfg",),      # classic virtualenv name, but may also be a real source folder
    "bin": ("pyvenv.cfg",),
    "out": ("package.json",),
}

# Suffix patterns for directories (e.g. "mypkg.egg-info").
IGNORED_DIRECTORY_GLOBS = ("*.egg-info", "*.dist-info")

# File extensions that are source / config / docs we want the model to be able to see.
SOURCE_EXTENSIONS = {
    ".py": "Python", ".pyi": "Python",
    ".js": "JavaScript", ".mjs": "JavaScript", ".cjs": "JavaScript", ".jsx": "JavaScript (React)",
    ".ts": "TypeScript", ".tsx": "TypeScript (React)", ".vue": "Vue", ".svelte": "Svelte",
    ".go": "Go", ".rs": "Rust", ".java": "Java", ".kt": "Kotlin", ".kts": "Kotlin",
    ".scala": "Scala", ".swift": "Swift", ".m": "Objective-C", ".mm": "Objective-C",
    ".c": "C", ".h": "C/C++ header", ".cc": "C++", ".cpp": "C++", ".cxx": "C++", ".hpp": "C++",
    ".cs": "C#", ".fs": "F#", ".vb": "Visual Basic",
    ".rb": "Ruby", ".php": "PHP", ".pl": "Perl", ".lua": "Lua", ".r": "R", ".jl": "Julia",
    ".dart": "Dart", ".ex": "Elixir", ".exs": "Elixir", ".erl": "Erlang", ".clj": "Clojure",
    ".hs": "Haskell", ".ml": "OCaml", ".zig": "Zig", ".nim": "Nim",
    ".sh": "Shell", ".bash": "Shell", ".zsh": "Shell", ".ps1": "PowerShell", ".bat": "Batch",
    ".cmd": "Batch", ".sql": "SQL", ".graphql": "GraphQL", ".gql": "GraphQL", ".proto": "Protobuf",
    ".html": "HTML", ".htm": "HTML", ".css": "CSS", ".scss": "SCSS", ".sass": "SASS", ".less": "LESS",
    ".tf": "Terraform", ".sol": "Solidity",
}

# Text files that matter for understanding a project but are not "code".
CONFIG_DOC_EXTENSIONS = {
    ".json", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf", ".env.example",
    ".md", ".rst", ".txt", ".xml", ".gradle", ".properties", ".mako",
}

# Extension-less files that are meaningful.
KNOWN_FILENAMES = {
    "Dockerfile", "Makefile", "Procfile", "Jenkinsfile", "Vagrantfile", "Gemfile", "Rakefile",
    "CMakeLists.txt", "requirements.txt", "LICENSE", "README", "CODEOWNERS", ".env.example",
    ".gitignore", ".dockerignore", ".editorconfig",
}

# Never useful to the model: lockfiles, generated artefacts, OS junk.
IGNORED_FILENAMES = {
    "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock", "Pipfile.lock",
    "Cargo.lock", "composer.lock", "Gemfile.lock", "go.sum", "uv.lock", "bun.lockb",
    ".DS_Store", "Thumbs.db",
}
IGNORED_FILE_GLOBS = ("*.min.js", "*.min.css", "*.bundle.js", "*.map", "*.lock", "*.pyc", "*.pyo")

# Large files are almost never hand-written source.
MAX_SOURCE_FILE_BYTES = 1_000_000
BINARY_SNIFF_BYTES = 2048


def is_ignored_directory(name: str, parent: Optional[Path] = None) -> bool:
    """True if a directory called `name` (living in `parent`) must not be walked."""
    if name in IGNORED_DIRECTORIES:
        return True
    if any(fnmatch.fnmatch(name, g) for g in IGNORED_DIRECTORY_GLOBS):
        return True
    if name in CONDITIONAL_DIRECTORIES and parent is not None:
        markers = CONDITIONAL_DIRECTORIES[name]
        if name in ("env", "bin"):
            # A virtualenv always carries pyvenv.cfg *inside* itself.
            return (Path(parent) / name / "pyvenv.cfg").exists()
        return any((Path(parent) / m).exists() for m in markers)
    if parent is not None and (Path(parent) / name / "pyvenv.cfg").exists():
        return True  # any virtualenv, whatever it is called
    return False


def is_ignored_filename(name: str) -> bool:
    if name in IGNORED_FILENAMES:
        return True
    return any(fnmatch.fnmatch(name, g) for g in IGNORED_FILE_GLOBS)


# 3D model / CAD files: listed in the repository map (with header / sidecar facts) but never read as text.
MODEL_FILE_EXTENSIONS = {".blend", ".sc", ".step", ".stp", ".stl", ".glb", ".obj", ".fbx", ".3mf", ".iges", ".igs"}


def classify_file(name: str) -> Optional[str]:
    """
    Returns "source", "config", "model" or None (= not text we want to index).
    Decision is name-based; call `looks_binary` for unknown extensions.
    """
    if is_ignored_filename(name):
        return None
    ext = Path(name).suffix.lower()
    if ext in MODEL_FILE_EXTENSIONS:
        return "model"
    if ext in SOURCE_EXTENSIONS:
        return "source"
    if name in KNOWN_FILENAMES or name.lower().endswith(".env.example"):
        return "config"
    if ext in CONFIG_DOC_EXTENSIONS:
        return "config"
    return None


def looks_binary(path: Path) -> bool:
    try:
        with open(path, "rb") as f:
            return b"\x00" in f.read(BINARY_SNIFF_BYTES)
    except OSError:
        return True


class GitignoreMatcher:
    """
    Small, dependency-free subset of .gitignore semantics (root-level file only):
    basename globs, directory patterns ('build/'), anchored paths ('/docs/gen') and
    path globs ('src/**/*.gen.ts'). Negation ('!') lines are ignored, which errs on the
    side of *indexing* a file rather than hiding it.
    """

    def __init__(self, patterns: Iterable[str] = ()):
        self._dir_names: List[str] = []
        self._globs: List[str] = []
        for raw in patterns:
            line = raw.strip()
            if not line or line.startswith("#") or line.startswith("!"):
                continue
            anchored = line.startswith("/")
            line = line.lstrip("/")
            if line.endswith("/"):
                self._dir_names.append(line.rstrip("/"))
                continue
            self._globs.append(line if (anchored or "/" in line) else f"**/{line}")
            if "/" not in line.rstrip("/"):
                self._globs.append(line)

    @classmethod
    def from_workspace(cls, root: Path) -> "GitignoreMatcher":
        gi = Path(root) / ".gitignore"
        try:
            return cls(gi.read_text(encoding="utf-8", errors="ignore").splitlines())
        except OSError:
            return cls()

    def ignores(self, rel_path: str, is_dir: bool) -> bool:
        rel = rel_path.replace(os.sep, "/")
        name = rel.rsplit("/", 1)[-1]
        if is_dir:
            if any(fnmatch.fnmatch(name, d) or rel == d for d in self._dir_names):
                return True
        for g in self._globs:
            if fnmatch.fnmatch(rel, g) or fnmatch.fnmatch(name, g):
                return True
        return False

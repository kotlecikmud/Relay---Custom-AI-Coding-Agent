"""
Python virtual environment handling for the terminal tool.

If the project folder contains a venv, every command the agent runs gets that venv "activated" (VIRTUAL_ENV set, its scripts folder
first on PATH), so `python`, `pip`, `pytest` ... resolve to the venv and never touch the system interpreter. PIP_REQUIRE_VIRTUALENV
makes pip refuse to install anywhere outside a venv, which also stops commands that spell out the system pip by absolute path.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Dict, Optional

IS_WINDOWS = os.name == "nt"
SCRIPTS_DIR = "Scripts" if IS_WINDOWS else "bin"
COMMON_NAMES = (".venv", "venv", "env", ".env", "virtualenv", ".virtualenv")
_SKIP_DIRS = {"node_modules", ".git", "__pycache__", "dist", "build", ".idea", ".vscode", "site-packages"}


def _python_in(venv: Path) -> Optional[Path]:
    names = ("python.exe", "pythonw.exe") if IS_WINDOWS else ("python", "python3")
    for n in names:
        p = venv / SCRIPTS_DIR / n
        if p.exists():
            return p
    return None


def is_venv(path: Path) -> bool:
    try:
        return path.is_dir() and (path / "pyvenv.cfg").is_file() and _python_in(path) is not None
    except OSError:
        return False


def find_venv(workspace: Path) -> Optional[Path]:
    """The project's virtual environment: a conventionally named folder first, then any direct subfolder that is one."""
    root = Path(workspace)
    for name in COMMON_NAMES:
        if is_venv(root / name):
            return root / name
    try:
        for child in sorted(root.iterdir()):
            if child.name in _SKIP_DIRS or child.name.startswith(".git"):
                continue
            if is_venv(child):
                return child
    except OSError:
        pass
    return None


def apply_venv(env: Dict[str, str], venv: Path) -> Dict[str, str]:
    """Activate `venv` inside an environment dict (in place) the way `activate` would."""
    scripts = str(venv / SCRIPTS_DIR)
    env["VIRTUAL_ENV"] = str(venv)
    env.pop("PYTHONHOME", None)                       # would send the venv python to the wrong standard library
    path_key = next((k for k in env if k.upper() == "PATH"), "PATH")
    current = env.get(path_key, "")
    parts = [p for p in current.split(os.pathsep) if p and os.path.normcase(p) != os.path.normcase(scripts)]
    env[path_key] = os.pathsep.join([scripts, *parts])
    env["PIP_REQUIRE_VIRTUALENV"] = "1"
    env["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
    return env


def looks_like_python_project(workspace: Path) -> bool:
    root = Path(workspace)
    try:
        if any((root / f).exists() for f in ("requirements.txt", "pyproject.toml", "setup.py", "setup.cfg", "Pipfile", "poetry.lock")):
            return True
        return any(p.suffix == ".py" for p in list(root.iterdir())[:300] if p.is_file())
    except OSError:
        return False


def venv_note(workspace: Path) -> Optional[str]:
    """System-prompt paragraph about the Python environment, or None when it is irrelevant (not a Python project)."""
    venv = find_venv(workspace)
    if venv is not None:
        try:
            rel = venv.relative_to(Path(workspace)).as_posix()
        except ValueError:
            rel = str(venv)
        return (
            f"[Python environment] This project has a virtual environment at '{rel}'. run_terminal already runs with it activated, so "
            "plain `python`, `pip` and `pytest` use it. Install packages ONLY with `pip install ...` / `python -m pip install ...` "
            "(they go into the venv). Never use the system Python, `sudo`, `--user` or `--break-system-packages`, and do not create "
            "another virtual environment."
        )
    if looks_like_python_project(workspace):
        return (
            "[Python environment] This project has no virtual environment yet. If you must install Python packages, first create one "
            "with `python -m venv .venv` (and add `.venv/` to .gitignore); from then on run_terminal uses it automatically. Never "
            "install packages into the system Python (no `--user`, no `--break-system-packages`)."
        )
    return None

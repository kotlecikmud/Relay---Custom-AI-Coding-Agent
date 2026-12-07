"""Update-channel configuration: environment variables, then .env, then built-in defaults.

    RELAY_UPDATE_REPO      owner/name of the GitHub repository      (default: the project repository)
    RELAY_UPDATE_BRANCH    branch users follow                       (default: release)
    RELAY_UPDATE_TOKEN     optional GitHub token (private repo / higher API rate limit)
    RELAY_UPDATE_GIT_URL / RELAY_UPDATE_API_URL / RELAY_UPDATE_RAW_URL   override endpoints (mirrors, tests)
    RELAY_UPDATE_ARCHIVE_URL   where the git-free channel downloads a release ZIP; "{sha}" is replaced by the commit
                               (default: <api>/repos/<repo>/zipball/<sha>)

User preferences changed in the UI (auto-check on/off, interval) live in data/update/prefs.json.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Optional

from .version import REPO_ROOT

DEFAULT_REPO = "kotlecikmud/Relay---Custom-AI-Coding-Agent"
DEFAULT_BRANCH = "release"
DEV_BRANCH = "dev"


def read_dotenv(path: Path) -> Dict[str, str]:
    values: Dict[str, str] = {}
    try:
        lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return values
    for line in lines:
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            values[k.strip()] = v.strip().strip('"').strip("'")
    return values


@dataclass
class UpdateConfig:
    root: Path
    data_dir: Path
    repo: str = DEFAULT_REPO
    branch: str = DEFAULT_BRANCH
    git_url: str = ""
    api_url: str = "https://api.github.com"
    raw_url: str = "https://raw.githubusercontent.com"
    archive_url: str = ""
    token: str = ""
    auto_check: bool = True
    check_interval_hours: float = 6.0
    port: int = 8000
    db_path: Optional[Path] = None
    keep_backups: int = 2

    @property
    def state_dir(self) -> Path:
        return self.data_dir / "update"

    @property
    def backups_dir(self) -> Path:
        return self.data_dir / "backups"


def _flag(value: str, default: bool) -> bool:
    if value is None or value == "":
        return default
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def load_config(root: Optional[Path] = None, environ: Optional[Dict[str, str]] = None) -> UpdateConfig:
    root = Path(root or REPO_ROOT).resolve()
    env = dict(read_dotenv(root / ".env"))
    env.update(os.environ if environ is None else environ)

    data_dir = Path(env.get("DATA_DIR") or "./data")
    data_dir = (data_dir if data_dir.is_absolute() else root / data_dir).resolve()

    repo = env.get("RELAY_UPDATE_REPO", DEFAULT_REPO).strip() or DEFAULT_REPO
    cfg = UpdateConfig(
        root=root,
        data_dir=data_dir,
        repo=repo,
        branch=env.get("RELAY_UPDATE_BRANCH", DEFAULT_BRANCH).strip() or DEFAULT_BRANCH,
        git_url=env.get("RELAY_UPDATE_GIT_URL", "").strip() or f"https://github.com/{repo}.git",
        api_url=env.get("RELAY_UPDATE_API_URL", "https://api.github.com").rstrip("/"),
        raw_url=env.get("RELAY_UPDATE_RAW_URL", "https://raw.githubusercontent.com").rstrip("/"),
        archive_url=env.get("RELAY_UPDATE_ARCHIVE_URL", "").strip(),
        token=env.get("RELAY_UPDATE_TOKEN", "").strip(),
    )
    try:
        cfg.port = int(env.get("APP_PORT", "8000"))
    except ValueError:
        pass

    url = env.get("DATABASE_URL") or "sqlite:///./data/database/agent.db"
    if url.startswith("sqlite:///"):
        raw = Path(url[len("sqlite:///"):])
        cfg.db_path = (raw if raw.is_absolute() else root / raw).resolve()

    # UI preferences override the defaults
    try:
        prefs = json.loads((cfg.state_dir / "prefs.json").read_text(encoding="utf-8"))
        cfg.auto_check = bool(prefs.get("auto_check", cfg.auto_check))
        cfg.check_interval_hours = float(prefs.get("check_interval_hours", cfg.check_interval_hours))
    except (OSError, ValueError):
        pass
    cfg.auto_check = _flag(env.get("RELAY_UPDATE_AUTO_CHECK", ""), cfg.auto_check)
    return cfg

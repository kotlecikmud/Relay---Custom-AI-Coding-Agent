#!/usr/bin/env python3
"""
Gemini free-model finder.

Reads the Gemini API keys saved in the app's database (Settings -> Global Fallback Queue),
asks Google which models each key can see (ListModels), then sends "what is 2+2" to the
candidate text models to find out which ones ACTUALLY answer for that key right now.
A model that answers "4" works on your key's current tier. A 429 with "limit: 0" means that
model has no free quota for the key.

Needs only the Python standard library, plus `cryptography` (already in requirements.txt)
to decrypt saved keys. Run it from the repository root (same folder you run start.bat in):

    python scripts/list_gemini_free_models.py                 # all saved Gemini keys
    python scripts/list_gemini_free_models.py --key AIza...   # a key you pass directly
    python scripts/list_gemini_free_models.py --apply         # also save the best working model
    python scripts/list_gemini_free_models.py --list-only     # just list models, no test calls

Keys are never printed in full.
"""

import argparse
import base64
import hashlib
import json
import os
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
DEFAULT_SECRET = "agent-secret-key-salt-32-chars-long"  # same default as backend/config/settings.py
PROMPT = "what is 2+2"
ANSWER_RE = re.compile(r"\b4\b|\bfour\b", re.IGNORECASE)

# Models that are not plain text chat models, or that the agent can't use
# (e.g. Gemma rejects system instructions, which the agent always sends).
SKIP_RE = re.compile(
    r"image|imagen|veo|tts|audio|live|embed|aqa|robotics|computer-use|lyria|omni|"
    r"native|banana|learnlm|gemma|deep-research|antigravity",
    re.IGNORECASE,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


# ----------------------------------------------------------------------------- helpers
def mask(key: str) -> str:
    return f"{key[:6]}...{key[-4:]}" if len(key) > 12 else "****"


def read_dotenv(path: Path) -> Dict[str, str]:
    values: Dict[str, str] = {}
    if path.is_file():
        for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                values[k.strip()] = v.strip().strip('"').strip("'")
    return values


def get_fernet():
    try:
        from cryptography.fernet import Fernet
    except ImportError:
        return None
    env = read_dotenv(REPO_ROOT / ".env")
    secret = os.environ.get("SECRET_KEY") or env.get("SECRET_KEY") or DEFAULT_SECRET
    derived = hashlib.sha256(secret.encode()).digest()
    return Fernet(base64.urlsafe_b64encode(derived))


def candidate_db_paths(cli_db: Optional[str]) -> List[Path]:
    paths: List[Path] = []
    if cli_db:
        paths.append(Path(cli_db))
    env = read_dotenv(REPO_ROOT / ".env")
    url = os.environ.get("DATABASE_URL") or env.get("DATABASE_URL") or "sqlite:///./data/database/agent.db"
    if url.startswith("sqlite:///"):
        raw = Path(url[len("sqlite:///"):])
        paths.append(raw if raw.is_absolute() else Path.cwd() / raw)
        paths.append(REPO_ROOT / raw)
    paths.append(REPO_ROOT / "data" / "database" / "agent.db")
    paths.append(REPO_ROOT / "agent_workstation.db")
    seen, unique = set(), []
    for p in paths:
        rp = p.resolve()
        if rp not in seen:
            seen.add(rp)
            unique.append(rp)
    return unique


def load_saved_keys(cli_db: Optional[str]) -> Tuple[List[Dict[str, Any]], Optional[Path]]:
    fernet = get_fernet()
    for db_path in candidate_db_paths(cli_db):
        if not db_path.is_file():
            continue
        try:
            conn = sqlite3.connect(str(db_path))
            rows = conn.execute(
                "SELECT id, label, encrypted_api_key, default_model FROM provider_accounts "
                "WHERE lower(provider_name) = 'gemini' ORDER BY priority_order"
            ).fetchall()
            conn.close()
        except sqlite3.Error:
            continue  # no provider_accounts table here, try the next candidate
        keys = []
        for acc_id, label, enc, model in rows:
            if not enc:
                continue
            if fernet is None:
                print("  ! `cryptography` is not installed, cannot decrypt saved keys "
                      "(pip install cryptography) - use --key instead.")
                return [], db_path
            try:
                key = fernet.decrypt(enc.encode()).decode()
            except Exception:
                print(f"  ! Could not decrypt key of account '{label}'. If you changed SECRET_KEY "
                      "since saving it, re-enter the key in Settings or pass --key.")
                continue
            keys.append({"account_id": acc_id, "label": label, "key": key, "model": model, "db": db_path})
        return keys, db_path
    return [], None


def http_json(method: str, url: str, key: str, body: Optional[dict] = None, timeout: int = 40):
    """Returns (status, parsed_json_or_text, error_text). status 0 = network failure."""
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        url, data=data, method=method,
        headers={"x-goog-api-key": key, "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return resp.status, json.loads(raw), ""
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        try:
            return e.code, json.loads(raw), raw
        except ValueError:
            return e.code, raw, raw
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        return 0, None, f"{type(e).__name__}: {e}"


def err_message(payload: Any, raw: str) -> str:
    if isinstance(payload, dict):
        msg = (payload.get("error") or {}).get("message")
        if msg:
            return str(msg).replace("\n", " ")
    return (raw or "unknown error")[:300].replace("\n", " ")


def list_models(key: str) -> Tuple[Optional[List[dict]], str]:
    models: List[dict] = []
    token = ""
    while True:
        url = f"{BASE_URL}/models?pageSize=1000" + (f"&pageToken={token}" if token else "")
        status, payload, raw = http_json("GET", url, key)
        if status != 200:
            if status == 0:
                return None, f"network error ({raw})"
            return None, f"HTTP {status}: {err_message(payload, raw)}"
        models.extend(payload.get("models", []))
        token = payload.get("nextPageToken", "")
        if not token:
            return models, ""


def sort_priority(name: str) -> Tuple[int, str]:
    """Cheap/fast models first - they are the most likely to be on the free tier."""
    n = name.lower()
    if n in ("gemini-flash-lite-latest", "gemini-flash-latest"):
        rank = 0
    elif "flash-lite" in n:
        rank = 1
    elif "flash" in n:
        rank = 2
    elif "pro" in n:
        rank = 4
    else:
        rank = 3
    if "preview" in n or "exp" in n:
        rank += 5  # preview/experimental models have tighter limits
    return rank, n


def test_model(key: str, model: str) -> Tuple[str, str]:
    """Returns (verdict, detail). verdict: OK | NO_FREE_QUOTA | RATE_LIMITED | NO_ACCESS | WRONG | ERROR"""
    url = f"{BASE_URL}/models/{model}:generateContent"
    body = {"contents": [{"role": "user", "parts": [{"text": PROMPT}]}]}
    for attempt in (1, 2):
        status, payload, raw = http_json("POST", url, key, body)
        if status == 200:
            parts = (((payload.get("candidates") or [{}])[0]).get("content") or {}).get("parts") or []
            text = "".join(p.get("text", "") for p in parts if not p.get("thought")).strip()
            if ANSWER_RE.search(text):
                return "OK", f'answered "{text[:40]}"'
            return "WRONG", f'unexpected answer: "{text[:60]}"'
        if status == 0:
            return "ERROR", f"network error ({raw})"
        msg = err_message(payload, raw)
        if status == 429:
            if re.search(r"limit:\s*0\b", raw or ""):
                return "NO_FREE_QUOTA", "429 'limit: 0' - this model has no free quota for this key"
            delay = re.search(r'"retryDelay":\s*"(\d+(?:\.\d+)?)s"', raw or "")
            wait = float(delay.group(1)) if delay else 0
            if attempt == 1 and 0 < wait <= 30:
                time.sleep(wait + 1)
                continue
            return "RATE_LIMITED", f"429 quota used up for now (retry in ~{int(wait)}s)" if wait else "429 quota used up for now"
        if status in (401, 403):
            return "NO_ACCESS", f"{status}: {msg[:120]}"
        if status == 404:
            return "NO_ACCESS", f"404 model not available: {msg[:100]}"
        return "ERROR", f"{status}: {msg[:140]}"
    return "ERROR", "gave up"


ICON = {"OK": "[ OK ]", "NO_FREE_QUOTA": "[ -- ]", "RATE_LIMITED": "[ ~~ ]",
        "NO_ACCESS": "[ xx ]", "WRONG": "[ ?? ]", "ERROR": "[ !! ]"}


def apply_model(db_path: Path, account_id: str, model: str) -> None:
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        "UPDATE provider_accounts SET default_model=?, enabled=1, status='available', "
        "rate_limit_reason=NULL, reset_at=NULL WHERE id=?",
        (model, account_id),
    )
    conn.commit()
    conn.close()


# ----------------------------------------------------------------------------- main
def main() -> int:
    ap = argparse.ArgumentParser(description="Find which Gemini models work on your saved API keys.")
    ap.add_argument("--key", action="append", default=[], help="API key to test (repeatable)")
    ap.add_argument("--db", help="path to the app's SQLite database (auto-detected by default)")
    ap.add_argument("--list-only", action="store_true", help="only list models, don't send test requests")
    ap.add_argument("--all", action="store_true", help="also test image/audio/embedding/Gemma etc. models")
    ap.add_argument("--max-tests", type=int, default=15, help="max models to test per key (default 15)")
    ap.add_argument("--apply", action="store_true",
                    help="save the best working model (and re-enable the account) in the database")
    args = ap.parse_args()

    entries: List[Dict[str, Any]] = []
    print("=" * 70)
    print("Gemini free-model finder")
    print("=" * 70)

    saved, db_used = load_saved_keys(args.db)
    if db_used:
        print(f"Database: {db_used}  ({len(saved)} Gemini key(s) with a saved key)")
    else:
        print("Database: not found / no provider_accounts table (run the app once and add keys in Settings).")
    entries.extend(saved)

    env_key = os.environ.get("GEMINI_API_KEY") or read_dotenv(REPO_ROOT / ".env").get("GEMINI_API_KEY")
    if env_key:
        entries.append({"label": "GEMINI_API_KEY (env/.env)", "key": env_key, "account_id": None, "db": None, "model": None})
    for i, k in enumerate(args.key, 1):
        entries.append({"label": f"--key #{i}", "key": k.strip(), "account_id": None, "db": None, "model": None})

    if not entries:
        print("\nNo Gemini keys found. Add one in Settings, or pass --key AIza...")
        return 1

    exit_code = 0
    for entry in entries:
        key = entry["key"]
        print(f"\n--- {entry['label']}  [{mask(key)}]  saved model: {entry['model'] or '(none)'}")
        models, err = list_models(key)
        if models is None:
            print(f"  Could not list models -> {err}")
            if "API key" in err or "403" in err or "401" in err:
                print("  This key looks invalid, restricted, or its project has the Generative Language API disabled.")
            exit_code = 2
            continue

        usable = []
        for m in models:
            if "generateContent" not in (m.get("supportedGenerationMethods") or []):
                continue
            name = m["name"].split("/", 1)[-1]
            if not args.all and SKIP_RE.search(name):
                continue
            usable.append(name)
        usable.sort(key=sort_priority)
        print(f"  {len(models)} models visible, {len(usable)} text models support generateContent:")
        for name in usable:
            print(f"    - {name}")

        if args.list_only:
            continue

        print(f"\n  Testing with \"{PROMPT}\" (up to {args.max_tests} models, cheapest first):")
        working: List[str] = []
        for name in usable[: args.max_tests]:
            verdict, detail = test_model(key, name)
            print(f"  {ICON[verdict]} {name:<36} {detail}")
            if verdict == "OK":
                working.append(name)
            time.sleep(1.5)  # stay under per-minute limits

        print()
        if working:
            best = working[0]
            print(f"  RESULT: {len(working)} model(s) work on this key. Recommended: {best}")
            print(f"          Put '{best}' in the account's 'Model Identifier' field (Settings).")
            if args.apply and entry["account_id"] and entry["db"]:
                apply_model(entry["db"], entry["account_id"], best)
                print(f"          --apply: saved '{best}' on account '{entry['label']}' and re-enabled it.")
            elif args.apply:
                print("          --apply skipped (this key is not from the database).")
        else:
            exit_code = max(exit_code, 3)
            print("  RESULT: no tested model answered on this key right now.")
            print("          [ -- ] = no free quota for that model, [ ~~ ] = daily/minute quota used up (try later),")
            print("          [ xx ] = no access. Free-tier quotas are per Google project (not per key) and the")
            print("          daily quota resets at midnight Pacific time.")

    print("\nTip: two keys created in the SAME Google Cloud project share one quota. "
          "Create the second key under a different project/account to double your free usage.")
    return exit_code


if __name__ == "__main__":
    sys.exit(main())

"""
Gemini model catalog + live discovery.

KNOWN_GEMINI_MODELS comes from a real probe of a free-tier key (utility script
scripts/list_gemini_free_models.py, Nov 2026). Google rotates model names and quotas are
per Google project, so this list is only a starting point: discover_text_models() asks
Google what a given key can actually see, and verification tests models in a smart order.

status values:
  free_ok               answered "what is 2+2" on a free-tier key
  unverified            exists, but the probe timed out (try it, may just have been slow)
  untested              exists, was not reached by the probe
  unavailable_new_users 404 "no longer available to new users" (older accounts may still have it)
  no_free_quota         429 "limit: 0" on a free-tier key (needs billing)
  not_chat              not a chat model (e.g. transcription)
"""
import re
from typing import Any, Dict, List, Optional

import httpx

DEFAULT_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
VERIFIED_ON = "2026-11"

KNOWN_GEMINI_MODELS: List[Dict[str, str]] = [
    {"name": "gemini-flash-lite-latest", "status": "free_ok", "note": "Alias that follows the newest Flash-Lite. Best default."},
    {"name": "gemini-3.1-flash-lite", "status": "free_ok", "note": "Fast, cheap, free tier"},
    {"name": "gemini-3.5-flash-lite", "status": "free_ok", "note": "Fast, cheap, free tier"},
    {"name": "gemini-3.5-flash", "status": "free_ok", "note": "Stronger than Flash-Lite, free tier"},
    {"name": "gemini-3.6-flash", "status": "free_ok", "note": "Stronger than Flash-Lite, free tier"},
    {"name": "gemini-3.1-flash-lite-preview", "status": "free_ok", "note": "Preview - tighter limits"},
    {"name": "gemini-flash-latest", "status": "unverified", "note": "Timed out in probe - may work, may be slow"},
    {"name": "gemini-3.7-flash", "status": "unverified", "note": "Timed out in probe"},
    {"name": "gemini-3.8-flash", "status": "unverified", "note": "Exists; timed out in probe"},
    {"name": "gemini-3-flash-preview", "status": "untested", "note": "Preview - tighter limits"},
    {"name": "gemini-3.1-pro-preview", "status": "untested", "note": "Pro models are often paid-only"},
    {"name": "gemini-2.5-flash", "status": "unavailable_new_users", "note": "404 for new users"},
    {"name": "gemini-2.5-flash-lite", "status": "unavailable_new_users", "note": "404 for new users"},
    {"name": "gemini-2.5-pro", "status": "unavailable_new_users", "note": "404 for new users"},
    {"name": "gemini-pro-latest", "status": "no_free_quota", "note": "429 limit 0 on free keys (paid)"},
    {"name": "gemini-4-argon", "status": "no_free_quota", "note": "429 limit 0 on free keys (paid)"},
    {"name": "gemini-3.5-transcribe", "status": "not_chat", "note": "Transcription model, not chat"},
]

_BY_NAME = {m["name"]: m for m in KNOWN_GEMINI_MODELS}

FREE_OK_MODELS: List[str] = [m["name"] for m in KNOWN_GEMINI_MODELS if m["status"] == "free_ok"]
DEFAULT_GEMINI_MODEL = "gemini-flash-lite-latest"
# Order in which an unconfigured Gemini account is tested.
GEMINI_MODEL_CANDIDATES: List[str] = FREE_OK_MODELS + ["gemini-flash-latest"]
INVALID_GEMINI_MODELS = {""}

# Not plain text-chat models, or unusable by the agent (Gemma rejects system instructions).
SKIP_RE = re.compile(
    r"image|imagen|veo|tts|audio|live|embed|aqa|robotics|computer-use|lyria|omni|"
    r"native|banana|learnlm|gemma|deep-research|antigravity|transcribe",
    re.IGNORECASE,
)
_SKIP_STATUSES = {"unavailable_new_users", "no_free_quota", "not_chat"}


def sort_priority(name: str):
    """Cheap/fast models first - most likely to be free."""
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
        rank += 5
    return rank, n


def model_status(name: str) -> Dict[str, str]:
    return _BY_NAME.get(name) or {"name": name, "status": "untested", "note": "Visible to your key, not tested yet"}


def annotate(names: List[str]) -> List[Dict[str, Any]]:
    """Visible model names -> dicts with status/note, best candidates first."""
    out = [dict(model_status(n)) for n in names]
    rank = {"free_ok": 0, "unverified": 1, "untested": 2, "unavailable_new_users": 3, "no_free_quota": 4, "not_chat": 5}
    out.sort(key=lambda m: (rank.get(m["status"], 2), sort_priority(m["name"])))
    return out


def order_candidates(visible: Optional[List[str]]) -> List[str]:
    """Models to try, best first. `visible` = names the key can see (None = unknown, use static list)."""
    if visible is None:
        return list(GEMINI_MODEL_CANDIDATES)
    seen = set(visible)
    ordered = [n for n in GEMINI_MODEL_CANDIDATES if n in seen]
    extra = [
        n for n in sorted(visible, key=sort_priority)
        if n not in ordered and model_status(n)["status"] not in _SKIP_STATUSES
    ]
    return ordered + extra


async def discover_text_models(api_key: str, base_url: Optional[str] = None, timeout: float = 30.0) -> List[str]:
    """
    Ask Google which text-generation models this key can see (ListModels).
    Raises PermissionError for a rejected key, RuntimeError for anything else.
    """
    if not api_key:
        raise PermissionError("No Gemini API key available.")
    base = (base_url or DEFAULT_BASE_URL).rstrip("/")
    headers = {"x-goog-api-key": api_key}
    names: List[str] = []
    token = ""
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            while True:
                params = {"pageSize": "1000"}
                if token:
                    params["pageToken"] = token
                resp = await client.get(f"{base}/models", params=params, headers=headers)
                if resp.status_code != 200:
                    try:
                        msg = resp.json().get("error", {}).get("message") or resp.text[:300]
                    except Exception:
                        msg = resp.text[:300]
                    if resp.status_code in (400, 401, 403):
                        raise PermissionError(f"Gemini rejected the API key ({resp.status_code}): {msg}")
                    raise RuntimeError(f"Gemini ListModels error {resp.status_code}: {msg}")
                body = resp.json()
                for m in body.get("models", []):
                    if "generateContent" not in (m.get("supportedGenerationMethods") or []):
                        continue
                    name = str(m.get("name", "")).split("/", 1)[-1]
                    if name and not SKIP_RE.search(name):
                        names.append(name)
                token = body.get("nextPageToken", "")
                if not token:
                    break
    except httpx.HTTPError as e:
        raise RuntimeError(f"Network error listing Gemini models ({type(e).__name__}: {e or 'no details'})") from e
    return names

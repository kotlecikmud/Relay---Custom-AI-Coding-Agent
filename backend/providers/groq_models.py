"""
Groq model catalog + live discovery.

Groq exposes an OpenAI-compatible API (https://api.groq.com/openai/v1), so chat goes through
OpenAICompatibleProvider. What Groq adds is a *mixed* model list: GET /models also returns
speech-to-text, text-to-speech and safety-classifier models that cannot act as a coding agent.

KNOWN_GROQ_MODELS comes from a real probe of a key (test_groq_models.py, Nov 2026,
prompt "What is 4+8?"). Groq rotates models, and visibility is per organisation, so this
list is only a starting point: discover_text_models() asks Groq what a given key can see.

status values:
  chat_ok          answered the probe correctly - usable as a chat / coding model
  chat_limited     answered, but is a specialised model (safety policy, Arabic-focused)
  needs_terms      400 "requires terms acceptance" - the org admin must accept the terms in the
                   Groq console playground first; then it works
  not_chat         does not support /chat/completions (speech-to-text, text-to-speech, classifiers)
"""
import re
from typing import Any, Dict, List, Optional

import httpx

DEFAULT_BASE_URL = "https://api.groq.com/openai/v1"
VERIFIED_ON = "2026-11"

KNOWN_GROQ_MODELS: List[Dict[str, str]] = [
    {"name": "openai/gpt-oss-120b", "status": "chat_ok", "note": "Strongest chat model that answered. Best default for coding."},
    {"name": "qwen/qwen3.8-27b", "status": "chat_ok", "note": "Fastest in the probe (0.10s). Good coding alternative."},
    {"name": "openai/gpt-oss-20b", "status": "chat_ok", "note": "Smaller and cheaper than 120b."},
    {"name": "openai/gpt-oss-safeguard-20b", "status": "chat_limited", "note": "Safety-policy model, not tuned for coding."},
    {"name": "allam-2-7b", "status": "chat_limited", "note": "Arabic-focused 7B; weak for coding."},
    {"name": "canopylabs/orpheus-v1-english", "status": "needs_terms", "note": "Text-to-speech; org admin must accept terms. Not a chat model."},
    {"name": "canopylabs/orpheus-arabic-saudi", "status": "needs_terms", "note": "Text-to-speech; org admin must accept terms. Not a chat model."},
    {"name": "meta-llama/llama-prompt-guard-2-86m", "status": "not_chat", "note": "Prompt-injection classifier; returns a score, not an answer."},
    {"name": "meta-llama/llama-prompt-guard-2-22m", "status": "not_chat", "note": "Prompt-injection classifier; returns a score, not an answer."},
    {"name": "whisper-large-v3", "status": "not_chat", "note": "Speech-to-text, no chat completions."},
    {"name": "whisper-large-v3-turbo", "status": "not_chat", "note": "Speech-to-text, no chat completions."},
]

_BY_NAME = {m["name"]: m for m in KNOWN_GROQ_MODELS}

DEFAULT_GROQ_MODEL = "openai/gpt-oss-120b"
# Order in which an unconfigured Groq account is tested (best coding model first).
GROQ_MODEL_CANDIDATES: List[str] = [
    "openai/gpt-oss-120b",
    "qwen/qwen3.8-27b",
    "openai/gpt-oss-20b",
]
INVALID_GROQ_MODELS = {""}

# Not plain text-chat models: speech, TTS, classifiers/guards, embeddings, moderation.
SKIP_RE = re.compile(
    r"whisper|orpheus|playai|tts|prompt-guard|llama-guard|embed|moderation|transcribe",
    re.IGNORECASE,
)
_SKIP_STATUSES = {"not_chat", "needs_terms"}


def sort_priority(name: str):
    """Strong general/coding models first, specialised ones last."""
    n = name.lower()
    if n in GROQ_MODEL_CANDIDATES:
        return GROQ_MODEL_CANDIDATES.index(n), n
    if "safeguard" in n or "allam" in n:
        return 90, n
    return 10, n


def model_status(name: str) -> Dict[str, str]:
    return _BY_NAME.get(name) or {"name": name, "status": "untested", "note": "Visible to your key, not tested yet"}


def annotate(names: List[str]) -> List[Dict[str, Any]]:
    """Visible model names -> dicts with status/note, best candidates first."""
    out = [dict(model_status(n)) for n in names]
    rank = {"chat_ok": 0, "untested": 1, "chat_limited": 2, "needs_terms": 3, "not_chat": 4}
    out.sort(key=lambda m: (rank.get(m["status"], 1), sort_priority(m["name"])))
    return out


def order_candidates(visible: Optional[List[str]]) -> List[str]:
    """Models to try, best first. `visible` = names the key can see (None = unknown, use static list)."""
    if visible is None:
        return list(GROQ_MODEL_CANDIDATES)
    seen = set(visible)
    ordered = [n for n in GROQ_MODEL_CANDIDATES if n in seen]
    extra = [
        n for n in sorted(visible, key=sort_priority)
        if n not in ordered and model_status(n)["status"] not in _SKIP_STATUSES
    ]
    return ordered + extra


async def discover_text_models(api_key: str, base_url: Optional[str] = None, timeout: float = 30.0) -> List[str]:
    """
    Ask Groq which chat-capable models this key can see (GET /models).
    Raises PermissionError for a rejected key, RuntimeError for anything else.
    """
    if not api_key:
        raise PermissionError("No Groq API key available.")
    base = (base_url or DEFAULT_BASE_URL).rstrip("/")
    headers = {"Authorization": f"Bearer {api_key}"}
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.get(f"{base}/models", headers=headers)
    except httpx.HTTPError as e:
        raise RuntimeError(f"Network error listing Groq models ({type(e).__name__}: {e or 'no details'})") from e

    if resp.status_code != 200:
        try:
            err = resp.json().get("error", {})
            msg = err.get("message") if isinstance(err, dict) else None
        except Exception:
            msg = None
        msg = msg or resp.text[:300]
        if resp.status_code in (401, 403):
            raise PermissionError(f"Groq rejected the API key ({resp.status_code}): {msg}")
        raise RuntimeError(f"Groq list-models error {resp.status_code}: {msg}")

    names: List[str] = []
    for m in resp.json().get("data", []):
        name = str(m.get("id", "")).strip()
        if not name or m.get("active") is False or SKIP_RE.search(name):
            continue
        names.append(name)
    return names

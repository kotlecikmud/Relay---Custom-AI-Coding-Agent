"""
Per-key model listing: "which models can THIS API key use, by ID?"

Every provider has its own listing endpoint and field names; this module hides that and returns one shape:

    {"id": "openai/gpt-oss-120b", "kind": "chat" | "other", "status": "...", "note": "...",
     "context_window": 131072 | None, "max_output": 65536 | None, "owned_by": "OpenAI" | None}

`kind == "other"` marks things that are listed by the provider but cannot act as a coding agent
(speech-to-text, text-to-speech, embeddings, moderation / prompt-guard classifiers ...). They are still returned so the
list is complete, just flagged.
"""
from __future__ import annotations

import re
import time
from typing import Any, Dict, List, Optional, Tuple

import httpx

from backend.providers import groq_models
from backend.providers import gemini_models

NON_CHAT_RE = re.compile(
    r"whisper|orpheus|playai|tts|prompt-guard|llama-guard|guard|embed|moderation|transcribe|dall-e|image|"
    r"davinci|babbage|audio|realtime|speech|rerank",
    re.IGNORECASE,
)
LOCAL_PROVIDERS = ("ollama", "lmstudio", "vllm", "local_qwen")
_CACHE: Dict[str, Tuple[float, List[Dict[str, Any]]]] = {}
CACHE_TTL_SECONDS = 300


def _entry(model_id: str, *, kind: Optional[str] = None, status: str = "listed", note: str = "",
           context_window: Optional[int] = None, max_output: Optional[int] = None, owned_by: Optional[str] = None) -> Dict[str, Any]:
    return {
        "id": model_id,
        "kind": kind or ("other" if NON_CHAT_RE.search(model_id) else "chat"),
        "status": status,
        "note": note,
        "context_window": context_window,
        "max_output": max_output,
        "owned_by": owned_by,
    }


def _int(value: Any) -> Optional[int]:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


async def _get_json(url: str, headers: Dict[str, str], params: Optional[Dict[str, str]] = None, timeout: float = 30.0) -> Dict[str, Any]:
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.get(url, headers=headers, params=params)
    except httpx.HTTPError as e:
        raise RuntimeError(f"Network error listing models ({type(e).__name__}: {e or 'no details'})") from e
    if resp.status_code != 200:
        try:
            err = resp.json().get("error", {})
            msg = (err.get("message") if isinstance(err, dict) else None) or resp.text[:300]
        except Exception:
            msg = resp.text[:300]
        if resp.status_code in (401, 403):
            raise PermissionError(f"The provider rejected the API key ({resp.status_code}): {msg}")
        raise RuntimeError(f"Model list error {resp.status_code}: {msg}")
    return resp.json()


async def _list_groq(api_key: str, base_url: Optional[str]) -> List[Dict[str, Any]]:
    base = (base_url or groq_models.DEFAULT_BASE_URL).rstrip("/")
    body = await _get_json(f"{base}/models", {"Authorization": f"Bearer {api_key}"})
    out = []
    for m in body.get("data", []):
        mid = str(m.get("id", "")).strip()
        if not mid or m.get("active") is False:
            continue
        info = groq_models.model_status(mid)
        kind = "other" if (groq_models.SKIP_RE.search(mid) or info["status"] in ("not_chat", "needs_terms")) else "chat"
        out.append(_entry(mid, kind=kind, status=info["status"], note=info["note"] if info["status"] != "untested" else "",
                          context_window=_int(m.get("context_window")), max_output=_int(m.get("max_completion_tokens")),
                          owned_by=m.get("owned_by")))
    return out


async def _list_openai_like(api_key: str, base_url: str, headers_key: bool = True) -> List[Dict[str, Any]]:
    headers = {"Authorization": f"Bearer {api_key}"} if headers_key and api_key else {}
    body = await _get_json(f"{base_url.rstrip('/')}/models", headers)
    return [
        _entry(str(m["id"]), owned_by=m.get("owned_by"), context_window=_int(m.get("context_window") or m.get("context_length")))
        for m in body.get("data", []) if m.get("id")
    ]


async def _list_anthropic(api_key: str, base_url: Optional[str]) -> List[Dict[str, Any]]:
    base = (base_url or "https://api.anthropic.com/v1").rstrip("/")
    body = await _get_json(f"{base}/models", {"x-api-key": api_key, "anthropic-version": "2023-06-01"}, {"limit": "1000"})
    return [_entry(str(m["id"]), kind="chat", note=m.get("display_name") or "") for m in body.get("data", []) if m.get("id")]


async def _list_gemini(api_key: str, base_url: Optional[str]) -> List[Dict[str, Any]]:
    base = (base_url or gemini_models.DEFAULT_BASE_URL).rstrip("/")
    out: List[Dict[str, Any]] = []
    token = ""
    while True:
        params = {"pageSize": "1000"}
        if token:
            params["pageToken"] = token
        body = await _get_json(f"{base}/models", {"x-goog-api-key": api_key}, params)
        for m in body.get("models", []):
            mid = str(m.get("name", "")).split("/", 1)[-1]
            if not mid:
                continue
            can_chat = "generateContent" in (m.get("supportedGenerationMethods") or [])
            known = gemini_models.model_status(mid)
            kind = "chat" if (can_chat and not gemini_models.SKIP_RE.search(mid)) else "other"
            out.append(_entry(mid, kind=kind, status=known["status"], note=known["note"] if known["status"] != "untested" else "",
                              context_window=_int(m.get("inputTokenLimit")), max_output=_int(m.get("outputTokenLimit"))))
        token = body.get("nextPageToken", "")
        if not token:
            break
    return out


def _sort(models: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return sorted(models, key=lambda m: (m["kind"] != "chat", m["id"].lower()))


async def list_models(account_id: str, provider_name: str, api_key: Optional[str], base_url: Optional[str], refresh: bool = False) -> Dict[str, Any]:
    """Models available to one key, by ID. Cached for a few minutes so opening the list repeatedly is free."""
    name = provider_name.lower()
    cached = _CACHE.get(account_id)
    if cached and not refresh and time.time() - cached[0] < CACHE_TTL_SECONDS:
        return {"models": cached[1], "cached": True, "fetched_at": cached[0]}

    if name == "mock":
        models = [_entry("mock-model", kind="chat", status="simulation")]
    elif name in LOCAL_PROVIDERS:
        default = {"vllm": "http://localhost:8000/v1", "lmstudio": "http://localhost:1234/v1"}.get(name, "http://localhost:11434/v1")
        models = await _list_openai_like(api_key or "", base_url or default, headers_key=False)
    else:
        if not api_key:
            raise PermissionError("This account has no API key saved.")
        if name == "groq":
            models = await _list_groq(api_key, base_url)
        elif name == "gemini":
            models = await _list_gemini(api_key, base_url)
        elif name == "anthropic":
            models = await _list_anthropic(api_key, base_url)
        elif name == "openai":
            models = await _list_openai_like(api_key, base_url or "https://api.openai.com/v1")
        else:
            raise ValueError(f"Listing models is not supported for provider '{provider_name}'.")
    models = _sort(models)
    now = time.time()
    _CACHE[account_id] = (now, models)
    return {"models": models, "cached": False, "fetched_at": now}


def forget(account_id: str) -> None:
    _CACHE.pop(account_id, None)

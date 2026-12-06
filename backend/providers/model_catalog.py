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

# Recommended local models for the "3D Modeling" session mode (Settings -> Local AI Setup). Facts checked against the upstream model cards / docs:
#  - qwen2.5-coder, codellama, gemma3, qwen2.5vl are Ollama library tags (`ollama pull <id>`).
#  - BlenderLLM (FreedomIntelligence/BlenderLLM, Apache-2.0, ~7.6B, Qwen2.5-Coder-7B base) writes bpy scripts; weights are safetensors on Hugging Face.
#  - CAD-Coder (several unrelated releases) emits CadQuery Python, NOT SolidCraft commands or bpy, so it is listed as "specialist / advanced" only.
# `tool_calling`: "yes" = works with Relay's agent loop directly; "check" = depends on the build, use the inference test in the wizard;
# "no" = a plain generator (needs a tool-calling model in front of it).
RECOMMENDED_3D_MODELS: List[Dict[str, Any]] = [
    {"id": "qwen2.5-coder:14b", "name": "Qwen2.5-Coder 14B", "runtime": "ollama", "role": "Agent for SolidCraft batches and bpy scripts", "vision": False,
     "tool_calling": "yes", "vram_gb": 10, "note": "Best default: dependable structured JSON and Python."},
    {"id": "codellama:13b", "name": "CodeLlama 13B", "runtime": "ollama", "role": "Alternative code model", "vision": False,
     "tool_calling": "no", "vram_gb": 9, "note": "Older; no native tool calling, so it is a weaker agent than Qwen2.5-Coder."},
    {"id": "gemma3:12b", "name": "Gemma 3 12B", "runtime": "ollama", "role": "Vision: reads reference pictures and checks preview renders", "vision": True,
     "tool_calling": "check", "vram_gb": 10, "note": "A session uses one model: pick it when pictures matter more than raw coding strength."},
    {"id": "qwen2.5vl:7b", "name": "Qwen2.5-VL 7B", "runtime": "ollama", "role": "Smaller vision model", "vision": True,
     "tool_calling": "check", "vram_gb": 8, "note": "Lighter option for sketches and renders on 8 GB cards."},
    {"id": "FreedomIntelligence/BlenderLLM", "name": "BlenderLLM", "runtime": "openai-compatible", "role": "Specialist: writes Blender bpy scripts from text", "vision": False,
     "tool_calling": "no", "vram_gb": 16, "source": "https://huggingface.co/FreedomIntelligence/BlenderLLM",
     "serve": "vllm serve FreedomIntelligence/BlenderLLM --port 8000", "note": "Apache-2.0, ~7.6B parameters. Serve with vLLM (add it as a vLLM provider)."},
    {"id": "CAD-Coder", "name": "CAD-Coder", "runtime": "openai-compatible", "role": "Research model: text / image to CadQuery code", "vision": True,
     "tool_calling": "no", "vram_gb": 16, "source": "https://arxiv.org/abs/2505.14646",
     "note": "Outputs CadQuery, not SolidCraft or bpy: it cannot drive the 3D tools. Releases share the name; check the model card first."},
]


def recommended_3d_models() -> List[Dict[str, Any]]:
    return [dict(m) for m in RECOMMENDED_3D_MODELS]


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

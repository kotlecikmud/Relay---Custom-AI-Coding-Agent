"""
Ollama provider using Ollama's NATIVE /api/chat endpoint (not the OpenAI-compatible /v1 one).

Why native: the /v1 endpoint cannot set the context window. Ollama then uses its default (2048-4096 tokens) and silently cuts
the start of the prompt - i.e. the system prompt and the tool list - so the model never learns it is an agent and answers like
a chatbot ("as an AI I cannot edit files, here is the code..."). /api/chat accepts options.num_ctx, so we always request a
context large enough for the agent prompt + tools.

Also handled here:
  * tool calls the model wrote as text (Qwen etc.) are recovered into real tool calls;
  * models whose template has no tool support ("does not support tools") fall back to a text tool protocol;
  * a prompt that would not fit num_ctx is reported as "too large" so the router shrinks the history instead of truncating it.
"""
from __future__ import annotations

import json
import uuid
from typing import Any, AsyncIterator, Dict, List, Optional

import httpx

from backend.config.settings import settings
from backend.providers.base import ChatMessage, ProviderResponse, StreamChunk, ToolCallRequest, ToolDefinition, UsageInfo
from backend.providers.errors import (
    ProviderError, ProviderModelError, ProviderRequestTooLargeError, ProviderTransientError, raise_for_http_error,
)
from backend.providers.interface import BaseProvider
from backend.providers.text_tool_calls import LOCAL_AGENT_DIRECTIVE, extract_text_tool_calls, text_tool_protocol

CHARS_PER_TOKEN = 3
COMPLETION_RESERVE = 1024
_NO_NATIVE_TOOLS: set = set()     # models learned to lack tool support (per process)


def normalize_ollama_url(url: Optional[str]) -> str:
    u = (url or settings.ollama_base_url or "http://localhost:11434").strip().rstrip("/")
    for suffix in ("/v1", "/api"):
        if u.endswith(suffix):
            u = u[: -len(suffix)]
    return u


def is_ollama_endpoint(url: Optional[str]) -> bool:
    """True for the usual Ollama address (port 11434). Used to decide whether `local_qwen` can use the native API."""
    u = (url or "").strip().rstrip("/")
    return not u or ":11434" in u


class OllamaProvider(BaseProvider):
    def __init__(self, provider_name: str = "ollama", base_url: Optional[str] = None, default_model: str = "qwen2.5-coder:latest",
                 num_ctx: Optional[int] = None):
        self.provider_name = provider_name
        self.base_url = normalize_ollama_url(base_url)
        self.default_model = default_model
        self.num_ctx = int(num_ctx or settings.ollama_num_ctx or 16384)
        self.api_key = "ollama"

    def estimate_tokens(self, text: str) -> int:
        return max(1, len(text) // CHARS_PER_TOKEN)

    # ---------------------------------------------------------------- conversion
    @staticmethod
    def _tools_payload(tools: Optional[List[ToolDefinition]]) -> Optional[List[Dict[str, Any]]]:
        if not tools:
            return None
        return [{"type": "function", "function": {"name": t.name, "description": t.description, "parameters": t.parameters}} for t in tools]

    @staticmethod
    def _with_directive(messages: List[ChatMessage], extra: str) -> List[ChatMessage]:
        block = LOCAL_AGENT_DIRECTIVE + ("\n\n" + extra if extra else "")
        out = list(messages)
        if out and out[0].role == "system":
            out[0] = out[0].model_copy(update={"content": (out[0].content or "") + "\n\n" + block})
        else:
            out.insert(0, ChatMessage(role="system", content=block))
        return out

    def _convert(self, messages: List[ChatMessage], native_tools: bool) -> List[Dict[str, Any]]:
        names: Dict[str, str] = {}
        out: List[Dict[str, Any]] = []
        for m in messages:
            if m.role == "assistant" and m.tool_calls:
                for tc in m.tool_calls:
                    names[tc.id] = tc.name
                if native_tools:
                    out.append({"role": "assistant", "content": m.content or "",
                                "tool_calls": [{"function": {"name": tc.name, "arguments": tc.arguments or {}}} for tc in m.tool_calls]})
                else:
                    calls = "".join(f'<tool_call>{json.dumps({"name": tc.name, "arguments": tc.arguments}, ensure_ascii=False)}</tool_call>'
                                    for tc in m.tool_calls)
                    out.append({"role": "assistant", "content": ((m.content or "") + "\n" + calls).strip()})
            elif m.role == "tool":
                if native_tools:
                    out.append({"role": "tool", "content": m.content or "", "tool_name": names.get(m.tool_call_id or "", "")})
                else:
                    out.append({"role": "user", "content": f"<tool_response>\n{m.content or ''}\n</tool_response>"})
            else:
                entry: Dict[str, Any] = {"role": m.role, "content": m.content or ""}
                if m.images and m.role == "user":
                    entry["images"] = [im.data for im in m.images]     # Ollama takes raw base64 strings
                out.append(entry)
        return out

    # ---------------------------------------------------------------- call
    async def _post(self, payload: Dict[str, Any]) -> httpx.Response:
        timeout = httpx.Timeout(900.0, connect=10.0)   # local models can be slow; a long read is normal
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                return await client.post(f"{self.base_url}/api/chat", json=payload)
        except httpx.ConnectError as exc:
            raise ProviderTransientError(
                f"Cannot connect to Ollama at {self.base_url} ({exc}). Is Ollama running (`ollama serve`)? "
                "If Relay runs in Docker/WSL/a VM, 'localhost' is not your desktop - set the Ollama URL in Settings."
            )

    async def chat_complete(self, messages: List[ChatMessage], tools: Optional[List[ToolDefinition]] = None,
                            model: Optional[str] = None, temperature: float = 0.2) -> ProviderResponse:
        model_name = model or self.default_model
        use_native = bool(tools) and model_name not in _NO_NATIVE_TOOLS
        for attempt in range(2):
            native = use_native and attempt == 0 or (use_native and model_name not in _NO_NATIVE_TOOLS)
            extra = text_tool_protocol(tools) if tools and not native else ""
            msgs = self._with_directive(messages, extra) if tools else list(messages)
            payload: Dict[str, Any] = {
                "model": model_name,
                "messages": self._convert(msgs, native),
                "stream": False,
                "options": {"temperature": temperature, "num_ctx": self.num_ctx},
                "keep_alive": settings.ollama_keep_alive,
            }
            if native:
                payload["tools"] = self._tools_payload(tools)
            self._check_fits(payload)
            resp = await self._post(payload)
            if resp.status_code == 200:
                return self._parse(resp.json(), tools, native)
            body = resp.text
            low = body.lower()
            if resp.status_code == 400 and "does not support tools" in low and tools and native:
                _NO_NATIVE_TOOLS.add(model_name)         # remember, then retry once with the text protocol
                use_native = False
                continue
            if resp.status_code == 404 or "not found" in low and "model" in low:
                raise ProviderModelError(f"Ollama model '{model_name}' not found (404). Install it with: ollama pull {model_name}")
            raise_for_http_error(self.provider_name, resp.status_code, body, resp.headers)
        raise ProviderError("Ollama request failed after retry")

    def _check_fits(self, payload: Dict[str, Any]) -> None:
        chars = len(json.dumps(payload["messages"], ensure_ascii=False)) + len(json.dumps(payload.get("tools") or []))
        est = chars // CHARS_PER_TOKEN + 1
        if est > self.num_ctx - COMPLETION_RESERVE:
            raise ProviderRequestTooLargeError(
                f"Request too large for Ollama's context window (limit {self.num_ctx} tokens, requested {est}). "
                "Raise 'Ollama context size' in Settings or let Relay shorten the history.",
                limit_tokens=self.num_ctx, requested_tokens=est,
            )

    def _parse(self, data: Dict[str, Any], tools: Optional[List[ToolDefinition]], native: bool) -> ProviderResponse:
        msg = data.get("message") or {}
        content = msg.get("content") or ""
        calls: List[ToolCallRequest] = []
        for tc in msg.get("tool_calls") or []:
            fn = tc.get("function") or {}
            args = fn.get("arguments")
            if isinstance(args, str):
                try:
                    args = json.loads(args or "{}")
                except ValueError:
                    args = {}
            if fn.get("name"):
                calls.append(ToolCallRequest(id=tc.get("id") or f"call_{uuid.uuid4().hex[:10]}", name=fn["name"], arguments=args or {}))
        if tools and not calls:
            from backend.agent.tool_executor import resolve_tool_name   # lazy: avoid an import cycle at start-up
            content, calls = extract_text_tool_calls(content, [t.name for t in tools], resolve_tool_name)
        prompt_tokens = int(data.get("prompt_eval_count") or 0)
        completion_tokens = int(data.get("eval_count") or 0)
        if prompt_tokens and prompt_tokens >= self.num_ctx - 16:
            # Ollama cut the prompt to fit: the model did not see all of it. Make the router shrink the history and retry.
            raise ProviderRequestTooLargeError(
                f"Ollama truncated the prompt to its {self.num_ctx}-token context (limit {self.num_ctx} tokens, requested {prompt_tokens}).",
                limit_tokens=self.num_ctx, requested_tokens=prompt_tokens,
            )
        usage = UsageInfo(prompt_tokens=prompt_tokens, completion_tokens=completion_tokens,
                          total_tokens=prompt_tokens + completion_tokens, is_simulated=False, is_estimated=not prompt_tokens, cost_usd=0.0)
        return ProviderResponse(content=content, tool_calls=calls, usage=usage,
                                finish_reason="tool_calls" if calls else (data.get("done_reason") or "stop"))

    async def chat_stream(self, messages: List[ChatMessage], tools: Optional[List[ToolDefinition]] = None,
                          model: Optional[str] = None, temperature: float = 0.2) -> AsyncIterator[StreamChunk]:
        resp = await self.chat_complete(messages, tools, model, temperature)
        yield StreamChunk(content_delta=resp.content)
        for tc in resp.tool_calls:
            yield StreamChunk(tool_call_delta=tc)
        yield StreamChunk(finish_reason=resp.finish_reason, usage=resp.usage)

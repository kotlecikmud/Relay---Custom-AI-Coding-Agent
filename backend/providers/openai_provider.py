import json
import httpx
from typing import List, Dict, Any, Optional, AsyncIterator
from backend.providers.interface import BaseProvider
from backend.providers.errors import raise_for_http_error
from backend.providers.text_tool_calls import LOCAL_AGENT_DIRECTIVE, extract_text_tool_calls
from backend.providers.base import (
    ChatMessage,
    ToolDefinition,
    ProviderResponse,
    StreamChunk,
    UsageInfo,
    ToolCallRequest,
)

def _num(value: Any) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def parse_rate_limit_headers(headers: Any) -> Optional[Dict[str, Any]]:
    """
    x-ratelimit-limit-requests / -tokens, x-ratelimit-remaining-*, x-ratelimit-reset-* (Groq, OpenAI).
    Groq: requests are per DAY, tokens per MINUTE. Returns None if the provider sent none of them.
    """
    if not headers:
        return None
    low = {str(k).lower(): v for k, v in dict(headers).items()}
    out: Dict[str, Any] = {}
    for kind in ("requests", "tokens"):
        limit = _num(low.get(f"x-ratelimit-limit-{kind}"))
        remaining = _num(low.get(f"x-ratelimit-remaining-{kind}"))
        if limit is None and remaining is None:
            continue
        out[kind] = {"limit": limit, "remaining": remaining, "reset": low.get(f"x-ratelimit-reset-{kind}")}
    return out or None


class OpenAICompatibleProvider(BaseProvider):
    """
    Adapter for OpenAI, Groq, Ollama (/v1), LM Studio (/v1), and vLLM (/v1).
    """
    supports_live_stream = True   # chat_complete(on_delta=...) reports text and tool-call arguments while they are generated
    def __init__(
        self,
        provider_name: str = "openai",
        api_key: Optional[str] = None,
        base_url: str = "https://api.openai.com/v1",
        default_model: str = "gpt-4o",
    ):
        self.provider_name = provider_name
        # Local servers (ollama, lmstudio, vllm) get a placeholder key from the registry;
        # for real OpenAI an empty key is rejected in chat_complete.
        self.api_key = api_key or ""
        self.base_url = base_url.rstrip("/")
        self.default_model = default_model

    def estimate_tokens(self, text: str) -> int:
        return max(1, len(text) // 4)

    def _convert_tools(self, tools: Optional[List[ToolDefinition]]) -> Optional[List[Dict[str, Any]]]:
        if not tools:
            return None
        return [
            {
                "type": "function",
                "function": {
                    "name": t.name,
                    "description": t.description,
                    "parameters": t.parameters,
                },
            }
            for t in tools
        ]

    def _convert_messages(self, messages: List[ChatMessage]) -> List[Dict[str, Any]]:
        result = []
        for m in messages:
            msg: Dict[str, Any] = {"role": m.role, "content": m.content}
            if m.images and m.role == "user":
                msg["content"] = [{"type": "text", "text": m.content or "(see the attached image)"}] + [
                    {"type": "image_url", "image_url": {"url": f"data:{im.mime};base64,{im.data}"}} for im in m.images
                ]
            if m.tool_call_id:
                msg["tool_call_id"] = m.tool_call_id
            if m.tool_calls:
                msg["tool_calls"] = [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {
                            "name": tc.name,
                            "arguments": json.dumps(tc.arguments),
                        },
                    }
                    for tc in m.tool_calls
                ]
            result.append(msg)
        return result

    @staticmethod
    def _safe_args(raw: Any) -> Dict[str, Any]:
        if isinstance(raw, dict):
            return raw
        try:
            val = json.loads(raw or "{}")
            return val if isinstance(val, dict) else {}
        except (TypeError, ValueError):
            return {}

    async def _post_streaming(self, headers: Dict[str, str], payload: Dict[str, Any], on_delta: Any):
        """POST with stream=true, report deltas, and rebuild the dict a non-streaming call would have returned."""
        payload = {**payload, "stream": True}
        if self.provider_name in ("openai", "groq"):
            payload["stream_options"] = {"include_usage": True}
        content_parts: List[str] = []
        calls: Dict[int, Dict[str, Any]] = {}
        finish_reason: Optional[str] = None
        usage: Dict[str, Any] = {}
        # connect/read timeouts apply between chunks, so a long generation is fine; a dead connection still fails
        timeout = httpx.Timeout(120.0, connect=30.0)
        async with httpx.AsyncClient(timeout=timeout) as client:
            async with client.stream("POST", f"{self.base_url}/chat/completions", headers=headers, json=payload) as response:
                if response.status_code != 200:
                    body = (await response.aread()).decode("utf-8", errors="replace")
                    raise_for_http_error(self.provider_name, response.status_code, body, response.headers)
                rate_limits = parse_rate_limit_headers(response.headers)
                async for line in response.aiter_lines():
                    line = line.strip()
                    if not line.startswith("data:"):
                        continue
                    chunk_text = line[5:].strip()
                    if chunk_text == "[DONE]":
                        break
                    try:
                        chunk = json.loads(chunk_text)
                    except ValueError:
                        continue
                    if chunk.get("error"):
                        raise_for_http_error(self.provider_name, int(chunk["error"].get("code") or 500) if str(chunk["error"].get("code") or "").isdigit() else 500,
                                             json.dumps(chunk), response.headers)
                    if chunk.get("usage"):
                        usage = chunk["usage"]
                    for choice in chunk.get("choices") or []:
                        delta = choice.get("delta") or {}
                        if choice.get("finish_reason"):
                            finish_reason = choice["finish_reason"]
                        text = delta.get("content")
                        if text:
                            content_parts.append(text)
                            await on_delta({"kind": "text", "delta": text})
                        for tcd in delta.get("tool_calls") or []:
                            idx = int(tcd.get("index") or 0)
                            slot = calls.setdefault(idx, {"id": "", "name": "", "arguments": ""})
                            if tcd.get("id"):
                                slot["id"] = tcd["id"]
                            fn = tcd.get("function") or {}
                            if fn.get("name"):
                                slot["name"] += fn["name"] if slot["name"] != fn["name"] else ""
                            if fn.get("arguments"):
                                slot["arguments"] += fn["arguments"]
                            await on_delta({"kind": "tool", "index": idx, "id": slot["id"], "name": slot["name"],
                                            "arguments_text": slot["arguments"]})
        message: Dict[str, Any] = {"content": "".join(content_parts)}
        if calls:
            message["tool_calls"] = [
                {"id": c["id"] or f"call_{i}", "type": "function", "function": {"name": c["name"], "arguments": c["arguments"]}}
                for i, c in sorted(calls.items())
            ]
        return {"choices": [{"message": message, "finish_reason": finish_reason or "stop"}], "usage": usage}, rate_limits

    async def chat_complete(
        self,
        messages: List[ChatMessage],
        tools: Optional[List[ToolDefinition]] = None,
        model: Optional[str] = None,
        temperature: float = 0.2,
        on_delta: Optional[Any] = None,
    ) -> ProviderResponse:
        """`on_delta` (async callable, optional) is awaited with {"kind": "text", "delta"} / {"kind": "tool", "index", "id",
        "name", "arguments_text"} while the reply is generated. The returned response is the same either way."""
        if not self.api_key:
            raise PermissionError(
                f"{self.provider_name} API key is not configured. "
                f"Set it in .env ({self.provider_name.upper()}_API_KEY) or in the app settings."
            )
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        if tools and self.provider_name in ("lmstudio", "vllm", "local_qwen"):
            # Local servers: tell the model it really has tools (see LOCAL_AGENT_DIRECTIVE)
            messages = list(messages)
            if messages and messages[0].role == "system":
                messages[0] = messages[0].model_copy(update={"content": (messages[0].content or "") + "\n\n" + LOCAL_AGENT_DIRECTIVE})
            else:
                messages.insert(0, ChatMessage(role="system", content=LOCAL_AGENT_DIRECTIVE))
        payload = {
            "model": model or self.default_model,
            "messages": self._convert_messages(messages),
            "temperature": temperature,
        }
        converted_tools = self._convert_tools(tools)
        if converted_tools:
            payload["tools"] = converted_tools

        if on_delta is not None:
            data, rate_limits = await self._post_streaming(headers, payload, on_delta)
        else:
            async with httpx.AsyncClient(timeout=120.0) as client:
                response = await client.post(
                    f"{self.base_url}/chat/completions",
                    headers=headers,
                    json=payload,
                )
                if response.status_code != 200:
                    raise_for_http_error(self.provider_name, response.status_code, response.text, response.headers)
                data = response.json()
                rate_limits = parse_rate_limit_headers(response.headers)

        choice = data["choices"][0]
        content = choice["message"].get("content") or ""
        tool_calls = []
        if choice["message"].get("tool_calls"):
            for tc in choice["message"]["tool_calls"]:
                tool_calls.append(ToolCallRequest(
                    id=tc["id"],
                    name=tc["function"]["name"],
                    arguments=self._safe_args(tc["function"].get("arguments")),
                ))

        if tools and not tool_calls and content:
            # Models whose template does not parse tool calls write them as text: recover them (known tool names only)
            from backend.agent.tool_executor import resolve_tool_name
            content, tool_calls = extract_text_tool_calls(content, [t.name for t in tools], resolve_tool_name)

        raw_usage = data.get("usage", {})
        usage = UsageInfo(
            prompt_tokens=raw_usage.get("prompt_tokens", 0),
            completion_tokens=raw_usage.get("completion_tokens", 0),
            total_tokens=raw_usage.get("total_tokens", 0),
            is_simulated=False,
            is_estimated=False,
            cost_usd=0.0,
        )

        return ProviderResponse(
            content=content,
            tool_calls=tool_calls,
            usage=usage,
            finish_reason=choice.get("finish_reason", "stop"),
            rate_limits=rate_limits,
        )

    async def chat_stream(
        self,
        messages: List[ChatMessage],
        tools: Optional[List[ToolDefinition]] = None,
        model: Optional[str] = None,
        temperature: float = 0.2,
    ) -> AsyncIterator[StreamChunk]:
        # For simplicity and robustness, complete and yield chunks
        resp = await self.chat_complete(messages, tools, model, temperature)
        yield StreamChunk(content_delta=resp.content)
        for tc in resp.tool_calls:
            yield StreamChunk(tool_call_delta=tc)
        yield StreamChunk(finish_reason=resp.finish_reason, usage=resp.usage)

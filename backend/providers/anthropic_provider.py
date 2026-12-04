import json
import httpx
from typing import List, Dict, Any, Optional, AsyncIterator
from backend.providers.interface import BaseProvider
from backend.providers.errors import ProviderTransientError, raise_for_http_error
from backend.providers.base import (
    ChatMessage,
    ToolDefinition,
    ProviderResponse,
    StreamChunk,
    UsageInfo,
    ToolCallRequest,
)

def max_output_tokens(model: str) -> int:
    """Largest reply we ask for. 4096 cut big write_file / edit_file calls off in the middle (the tool call then arrived
    without its arguments), so ask for as much as the model family allows without risking an HTTP 400 for a too-high value."""
    m = (model or "").lower()
    if "claude-3-opus" in m or "claude-3-haiku" in m or "claude-3-sonnet" in m or "claude-2" in m:
        return 4096
    if "claude-3-5" in m or "claude-3.5" in m:
        return 8192
    return 16000      # Claude 3.7 and the 4.x families


class AnthropicProvider(BaseProvider):
    provider_name = "anthropic"
    supports_live_stream = True   # chat_complete(on_delta=...) reports text and tool-call arguments while they are generated

    def __init__(
        self,
        api_key: Optional[str] = None,
        base_url: str = "https://api.anthropic.com/v1",
        default_model: str = "claude-3-5-sonnet-20241022",
    ):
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
                "name": t.name,
                "description": t.description,
                "input_schema": t.parameters,
            }
            for t in tools
        ]

    async def _post_streaming(self, headers: Dict[str, str], payload: Dict[str, Any], on_delta: Any) -> Dict[str, Any]:
        """POST with stream=true, report deltas, and rebuild the dict a non-streaming call would have returned."""
        payload = {**payload, "stream": True}
        blocks: Dict[int, Dict[str, Any]] = {}
        usage: Dict[str, int] = {}
        stop_reason: Optional[str] = None
        timeout = httpx.Timeout(120.0, connect=30.0)
        async with httpx.AsyncClient(timeout=timeout) as client:
            async with client.stream("POST", f"{self.base_url}/messages", headers=headers, json=payload) as response:
                if response.status_code != 200:
                    body = (await response.aread()).decode("utf-8", errors="replace")
                    raise_for_http_error("Anthropic", response.status_code, body, response.headers)
                async for line in response.aiter_lines():
                    line = line.strip()
                    if not line.startswith("data:"):
                        continue
                    try:
                        event = json.loads(line[5:].strip())
                    except ValueError:
                        continue
                    kind = event.get("type")
                    if kind == "message_start":
                        usage.update({k: v for k, v in (event.get("message", {}).get("usage") or {}).items() if isinstance(v, int)})
                    elif kind == "content_block_start":
                        idx = int(event.get("index", 0))
                        block = event.get("content_block") or {}
                        if block.get("type") == "tool_use":
                            blocks[idx] = {"type": "tool_use", "id": block.get("id", ""), "name": block.get("name", ""), "json": ""}
                            await on_delta({"kind": "tool", "index": idx, "id": block.get("id", ""), "name": block.get("name", ""), "arguments_text": ""})
                        else:
                            blocks[idx] = {"type": "text", "text": block.get("text", "") or ""}
                    elif kind == "content_block_delta":
                        idx = int(event.get("index", 0))
                        delta = event.get("delta") or {}
                        blk = blocks.setdefault(idx, {"type": "text", "text": ""})
                        if delta.get("type") == "text_delta" and blk["type"] == "text":
                            blk["text"] += delta.get("text", "")
                            await on_delta({"kind": "text", "delta": delta.get("text", "")})
                        elif delta.get("type") == "input_json_delta" and blk["type"] == "tool_use":
                            blk["json"] += delta.get("partial_json", "")
                            await on_delta({"kind": "tool", "index": idx, "id": blk["id"], "name": blk["name"], "arguments_text": blk["json"]})
                    elif kind == "message_delta":
                        stop_reason = (event.get("delta") or {}).get("stop_reason") or stop_reason
                        usage.update({k: v for k, v in (event.get("usage") or {}).items() if isinstance(v, int)})
                    elif kind == "error":
                        err = event.get("error") or {}
                        raise ProviderTransientError(f"Anthropic stream error ({err.get('type', 'error')}): {err.get('message', '')}")
        content: List[Dict[str, Any]] = []
        for idx in sorted(blocks):
            blk = blocks[idx]
            if blk["type"] == "text":
                content.append({"type": "text", "text": blk["text"]})
            else:
                try:
                    parsed = json.loads(blk["json"]) if blk["json"].strip() else {}
                except ValueError:
                    parsed = {}      # cut off mid-argument (output limit): the agent loop explains that to the model
                content.append({"type": "tool_use", "id": blk["id"], "name": blk["name"], "input": parsed if isinstance(parsed, dict) else {}})
        return {"content": content, "usage": usage, "stop_reason": stop_reason or "end_turn"}

    async def chat_complete(
        self,
        messages: List[ChatMessage],
        tools: Optional[List[ToolDefinition]] = None,
        model: Optional[str] = None,
        temperature: float = 0.2,
        on_delta: Optional[Any] = None,
    ) -> ProviderResponse:
        if not self.api_key:
            raise PermissionError("Anthropic API key is not configured.")

        system_prompt = "\n".join(m.content for m in messages if m.role == "system")
        claude_messages = []
        for m in messages:
            if m.role == "system":
                continue
            if m.role == "tool":
                block = {
                    "type": "tool_result",
                    "tool_use_id": m.tool_call_id or "call_unknown",
                    "content": m.content or "(no output)",
                }
                prev = claude_messages[-1] if claude_messages else None
                if prev and prev["role"] == "user" and isinstance(prev["content"], list) \
                        and prev["content"] and prev["content"][0].get("type") == "tool_result":
                    prev["content"].append(block)  # parallel tool results share one user turn
                else:
                    claude_messages.append({"role": "user", "content": [block]})
            elif m.role == "assistant" and m.tool_calls:
                content_blocks: List[Dict[str, Any]] = []
                if m.content:
                    content_blocks.append({"type": "text", "text": m.content})
                for tc in m.tool_calls:
                    content_blocks.append({
                        "type": "tool_use",
                        "id": tc.id,
                        "name": tc.name,
                        "input": tc.arguments,
                    })
                claude_messages.append({"role": "assistant", "content": content_blocks})
            else:
                if m.images and m.role == "user":
                    blocks: List[Dict[str, Any]] = [
                        {"type": "image", "source": {"type": "base64", "media_type": im.mime, "data": im.data}}
                        for im in m.images
                    ]
                    if (m.content or "").strip():
                        blocks.append({"type": "text", "text": m.content})
                    claude_messages.append({"role": "user", "content": blocks})
                    continue
                if not (m.content or "").strip():
                    continue  # Anthropic rejects empty text blocks
                claude_messages.append({"role": m.role, "content": m.content})

        headers = {
            "x-api-key": self.api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }
        payload = {
            "model": model or self.default_model,
            "max_tokens": max_output_tokens(model or self.default_model),
            "messages": claude_messages,
            "temperature": temperature,
        }
        if system_prompt:
            payload["system"] = system_prompt
        converted_tools = self._convert_tools(tools)
        if converted_tools:
            payload["tools"] = converted_tools

        if on_delta is not None:
            data = await self._post_streaming(headers, payload, on_delta)
        else:
            async with httpx.AsyncClient(timeout=120.0) as client:
                response = await client.post(
                    f"{self.base_url}/messages",
                    headers=headers,
                    json=payload,
                )
                if response.status_code != 200:
                    raise_for_http_error("Anthropic", response.status_code, response.text, response.headers)
                data = response.json()

        text_content = ""
        tool_calls = []
        for block in data.get("content", []):
            if block.get("type") == "text":
                text_content += block.get("text", "")
            elif block.get("type") == "tool_use":
                tool_calls.append(ToolCallRequest(
                    id=block["id"],
                    name=block["name"],
                    arguments=block.get("input", {}),
                ))

        raw_usage = data.get("usage", {})
        usage = UsageInfo(
            prompt_tokens=raw_usage.get("input_tokens", 0),
            completion_tokens=raw_usage.get("output_tokens", 0),
            total_tokens=raw_usage.get("input_tokens", 0) + raw_usage.get("output_tokens", 0),
            is_simulated=False,
            is_estimated=False,
            cost_usd=0.0,
        )

        return ProviderResponse(
            content=text_content,
            tool_calls=tool_calls,
            usage=usage,
            finish_reason=data.get("stop_reason", "stop"),
        )

    async def chat_stream(
        self,
        messages: List[ChatMessage],
        tools: Optional[List[ToolDefinition]] = None,
        model: Optional[str] = None,
        temperature: float = 0.2,
    ) -> AsyncIterator[StreamChunk]:
        resp = await self.chat_complete(messages, tools, model, temperature)
        yield StreamChunk(content_delta=resp.content)
        for tc in resp.tool_calls:
            yield StreamChunk(tool_call_delta=tc)
        yield StreamChunk(finish_reason=resp.finish_reason, usage=resp.usage)

import json
import httpx
from typing import List, Dict, Any, Optional, AsyncIterator
from backend.providers.interface import BaseProvider
from backend.providers.base import (
    ChatMessage,
    ToolDefinition,
    ProviderResponse,
    StreamChunk,
    UsageInfo,
    ToolCallRequest,
)

class AnthropicProvider(BaseProvider):
    provider_name = "anthropic"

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

    async def chat_complete(
        self,
        messages: List[ChatMessage],
        tools: Optional[List[ToolDefinition]] = None,
        model: Optional[str] = None,
        temperature: float = 0.2,
    ) -> ProviderResponse:
        if not self.api_key:
            raise PermissionError("Anthropic API key is not configured.")

        system_prompt = "\n".join(m.content for m in messages if m.role == "system")
        claude_messages = []
        for m in messages:
            if m.role == "system":
                continue
            if m.role == "tool":
                claude_messages.append({
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": m.tool_call_id or "call_unknown",
                            "content": m.content,
                        }
                    ],
                })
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
                claude_messages.append({"role": m.role, "content": m.content})

        headers = {
            "x-api-key": self.api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }
        payload = {
            "model": model or self.default_model,
            "max_tokens": 4096,
            "messages": claude_messages,
            "temperature": temperature,
        }
        if system_prompt:
            payload["system"] = system_prompt
        converted_tools = self._convert_tools(tools)
        if converted_tools:
            payload["tools"] = converted_tools

        async with httpx.AsyncClient(timeout=120.0) as client:
            response = await client.post(
                f"{self.base_url}/messages",
                headers=headers,
                json=payload,
            )
            if response.status_code in (401, 403):
                raise PermissionError(f"Anthropic rejected the API key ({response.status_code}): {response.text}")
            if response.status_code == 429:
                # Quota or rate limit error
                retry_header = response.headers.get("retry-after") or response.headers.get("x-ratelimit-reset")
                raise RuntimeError(f"Anthropic 429 rate limit / quota exceeded (retry-after: {retry_header}): {response.text}")
            if response.status_code != 200:
                raise RuntimeError(f"Anthropic error {response.status_code}: {response.text}")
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

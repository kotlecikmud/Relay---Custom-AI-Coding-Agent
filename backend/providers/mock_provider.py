import asyncio
import uuid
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

class MockProvider(BaseProvider):
    provider_name = "mock"

    def __init__(
        self,
        simulate_error: Optional[str] = None,
        custom_responses: Optional[List[ProviderResponse]] = None,
    ):
        self.simulate_error = simulate_error
        self.custom_responses = custom_responses or []
        self._call_count = 0

    def estimate_tokens(self, text: str) -> int:
        return max(1, len(text) // 4)

    def _check_simulation_errors(self):
        if self.simulate_error == "rate_limit":
            raise RuntimeError("429 Too Many Requests: Rate limit exceeded (simulated)")
        elif self.simulate_error == "quota_exhausted":
            raise RuntimeError("402 Payment Required: Quota exhausted (simulated)")
        elif self.simulate_error == "auth_error":
            raise PermissionError("401 Unauthorized: Invalid API key credentials (simulated)")
        elif self.simulate_error == "outage":
            raise ConnectionError("503 Service Unavailable: Provider backend outage (simulated)")
        elif self.simulate_error == "context_limit":
            raise ValueError("400 Bad Request: Context window limit exceeded (simulated)")

    async def chat_complete(
        self,
        messages: List[ChatMessage],
        tools: Optional[List[ToolDefinition]] = None,
        model: Optional[str] = None,
        temperature: float = 0.2,
    ) -> ProviderResponse:
        self._check_simulation_errors()
        self._call_count += 1

        if self.custom_responses and len(self.custom_responses) >= self._call_count:
            return self.custom_responses[self._call_count - 1]

        last_user_msg = next((m.content for m in reversed(messages) if m.role == "user"), "")
        last_tool_msg = next((m.content for m in reversed(messages) if m.role == "tool"), None)

        # Autonomous simulation logic:
        # If user asks to do something, emit a plan and tool call
        if not last_tool_msg:
            # First turn: planning & initial tool call
            tool_calls = []
            if tools:
                # Pick list_dir or read_file if available
                has_list = any(t.name == "list_dir" for t in tools)
                if has_list:
                    tool_calls.append(ToolCallRequest(
                        id=f"call_{uuid.uuid4().hex[:8]}",
                        name="list_dir",
                        arguments={"subpath": "."},
                    ))

            content = (
                "I will analyze the workspace to address your request.\n\n"
                "**Plan:**\n"
                "1. Inspect repository files and structure\n"
                "2. Apply necessary modifications\n"
                "3. Validate changes with tests\n"
            )
            return ProviderResponse(
                content=content,
                tool_calls=tool_calls,
                usage=UsageInfo(
                    prompt_tokens=self.estimate_tokens(str(messages)),
                    completion_tokens=self.estimate_tokens(content),
                    total_tokens=self.estimate_tokens(str(messages)) + self.estimate_tokens(content),
                    is_simulated=True,
                    is_estimated=True,
                    cost_usd=0.0,
                ),
                finish_reason="tool_calls" if tool_calls else "stop",
            )
        else:
            # Tool returned result -> finish task
            content = (
                "I have inspected the project workspace and verified the context. "
                "The task steps have been successfully completed."
            )
            return ProviderResponse(
                content=content,
                tool_calls=[],
                usage=UsageInfo(
                    prompt_tokens=self.estimate_tokens(str(messages)),
                    completion_tokens=self.estimate_tokens(content),
                    total_tokens=self.estimate_tokens(str(messages)) + self.estimate_tokens(content),
                    is_simulated=True,
                    is_estimated=True,
                    cost_usd=0.0,
                ),
                finish_reason="stop",
            )

    async def chat_stream(
        self,
        messages: List[ChatMessage],
        tools: Optional[List[ToolDefinition]] = None,
        model: Optional[str] = None,
        temperature: float = 0.2,
    ) -> AsyncIterator[StreamChunk]:
        resp = await self.chat_complete(messages, tools, model, temperature)
        words = resp.content.split(" ")
        for i, word in enumerate(words):
            yield StreamChunk(content_delta=word + (" " if i < len(words) - 1 else ""))
            await asyncio.sleep(0.01)

        for tc in resp.tool_calls:
            yield StreamChunk(tool_call_delta=tc)

        yield StreamChunk(finish_reason=resp.finish_reason, usage=resp.usage)

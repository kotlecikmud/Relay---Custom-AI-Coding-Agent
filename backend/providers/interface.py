from abc import ABC, abstractmethod
from typing import List, Dict, Any, Optional, AsyncIterator
from backend.providers.base import (
    ChatMessage,
    ToolDefinition,
    ProviderResponse,
    StreamChunk,
    UsageInfo,
)

class BaseProvider(ABC):
    provider_name: str

    @abstractmethod
    async def chat_complete(
        self,
        messages: List[ChatMessage],
        tools: Optional[List[ToolDefinition]] = None,
        model: Optional[str] = None,
        temperature: float = 0.2,
    ) -> ProviderResponse:
        """Standard non-streaming completion."""
        pass

    @abstractmethod
    async def chat_stream(
        self,
        messages: List[ChatMessage],
        tools: Optional[List[ToolDefinition]] = None,
        model: Optional[str] = None,
        temperature: float = 0.2,
    ) -> AsyncIterator[StreamChunk]:
        """Streaming completion yielding deltas."""
        pass

    @abstractmethod
    def estimate_tokens(self, text: str) -> int:
        """Estimates token count for context management."""
        pass

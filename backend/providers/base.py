from typing import List, Dict, Any, Optional, AsyncIterator
from pydantic import BaseModel, Field

class ToolDefinition(BaseModel):
    name: str
    description: str
    parameters: Dict[str, Any]

class ToolCallRequest(BaseModel):
    id: str
    name: str
    arguments: Dict[str, Any]
    # Opaque provider-specific token that must be echoed back (Gemini "thoughtSignature")
    thought_signature: Optional[str] = None
    # Which provider generated this call. Lets a *different* provider decide whether the call can be
    # replayed natively after a handoff (e.g. Gemini needs its own thought signatures).
    origin_provider: Optional[str] = None

class ImageAttachment(BaseModel):
    """A picture the person attached to a message (reference screenshot, mock-up, error dialog ...)."""
    mime: str            # image/png | image/jpeg | image/webp | image/gif
    data: str            # base64, no "data:" prefix
    name: Optional[str] = None

class ChatMessage(BaseModel):
    role: str # system, user, assistant, tool
    content: str
    tool_call_id: Optional[str] = None
    tool_calls: Optional[List[ToolCallRequest]] = None
    images: Optional[List[ImageAttachment]] = None

class UsageInfo(BaseModel):
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    is_simulated: bool = False
    is_estimated: bool = False
    cost_usd: float = 0.0

class ProviderResponse(BaseModel):
    content: str
    tool_calls: List[ToolCallRequest] = Field(default_factory=list)
    usage: UsageInfo = Field(default_factory=UsageInfo)
    finish_reason: Optional[str] = None
    # Live per-key limits reported by the provider's response headers (x-ratelimit-*), when it sends them.
    rate_limits: Optional[Dict[str, Any]] = None

class StreamChunk(BaseModel):
    content_delta: str = ""
    tool_call_delta: Optional[ToolCallRequest] = None
    finish_reason: Optional[str] = None
    usage: Optional[UsageInfo] = None

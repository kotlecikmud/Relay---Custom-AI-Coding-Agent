import json
import uuid
import httpx
from typing import List, Dict, Any, Optional, AsyncIterator
from backend.providers.interface import BaseProvider
from backend.providers.errors import (
    ProviderModelError,
    ProviderQuotaError,
    ProviderRateLimitError,
    ProviderTransientError,
    parse_retry_seconds,
    retry_after_from_headers,
)
from backend.providers.base import (
    ChatMessage,
    ToolDefinition,
    ProviderResponse,
    StreamChunk,
    UsageInfo,
    ToolCallRequest,
)

from backend.providers.gemini_models import (  # noqa: F401  (re-exported for other modules)
    DEFAULT_GEMINI_MODEL,
    GEMINI_MODEL_CANDIDATES,
    INVALID_GEMINI_MODELS,
)


class GeminiModelNotFoundError(ProviderModelError):
    """The requested model does not exist or is not available to this key."""


def _short_error(response: httpx.Response) -> str:
    """Extract the human readable message from a Google API error body."""
    try:
        body = response.json()
        err = body.get("error", {}) if isinstance(body, dict) else {}
        msg = err.get("message")
        if msg:
            return str(msg)
    except Exception:
        pass
    return response.text[:500]


class GeminiProvider(BaseProvider):
    provider_name = "gemini"

    def __init__(
        self,
        api_key: Optional[str] = None,
        base_url: str = "https://generativelanguage.googleapis.com/v1beta",
        default_model: str = DEFAULT_GEMINI_MODEL,
    ):
        self.api_key = (api_key or "").strip()
        self.base_url = (base_url or "https://generativelanguage.googleapis.com/v1beta").rstrip("/")
        if not default_model or default_model in INVALID_GEMINI_MODELS:
            default_model = DEFAULT_GEMINI_MODEL
        self.default_model = default_model

    def estimate_tokens(self, text: str) -> int:
        return max(1, len(text) // 4)

    def _convert_tools(self, tools: Optional[List[ToolDefinition]]) -> Optional[List[Dict[str, Any]]]:
        if not tools:
            return None
        declarations = []
        for t in tools:
            decl: Dict[str, Any] = {"name": t.name, "description": t.description}
            props = (t.parameters or {}).get("properties")
            # Gemini rejects an OBJECT schema with empty "properties"; omit parameters instead.
            if props:
                decl["parameters"] = t.parameters
            declarations.append(decl)
        return [{"function_declarations": declarations}]

    @staticmethod
    def _flatten_foreign_tool_calls(messages: List[ChatMessage]) -> List[ChatMessage]:
        """
        After a handoff from another provider, earlier tool calls carry no Gemini thoughtSignature and
        Gemini 3 rejects such functionCall parts. Replay those calls and their results as plain text;
        calls Gemini produced itself stay native.
        """
        foreign = {
            tc.id: tc for m in messages if m.tool_calls for tc in m.tool_calls
            if tc.origin_provider not in (None, "gemini") and not tc.thought_signature
        }
        if not foreign:
            return messages
        out: List[ChatMessage] = []
        for m in messages:
            if m.role == "assistant" and m.tool_calls:
                native = [tc for tc in m.tool_calls if tc.id not in foreign]
                notes = [
                    f"[Earlier action by another model] {tc.name}({json.dumps(tc.arguments)[:1500]})"
                    for tc in m.tool_calls if tc.id in foreign
                ]
                text = "\n".join(x for x in [m.content, *notes] if x)
                out.append(ChatMessage(role="assistant", content=text, tool_calls=native or None))
            elif m.role == "tool" and m.tool_call_id in foreign:
                name = foreign[m.tool_call_id].name
                out.append(ChatMessage(role="user", content=f"[Result of {name}]\n{(m.content or '')[:6000]}"))
            else:
                out.append(m)
        return out

    def _build_contents(self, messages: List[ChatMessage]):
        """Convert internal messages to Gemini `systemInstruction` + `contents`."""
        messages = self._flatten_foreign_tool_calls(messages)
        # Gemini matches function results by function NAME, not by call id
        id_to_name = {tc.id: tc.name for m in messages if m.tool_calls for tc in m.tool_calls}
        system_texts = [m.content for m in messages if m.role == "system" and m.content]
        contents: List[Dict[str, Any]] = []

        def add(role: str, parts: List[Dict[str, Any]]):
            if not parts:
                return  # Gemini rejects contents with empty parts
            if contents and contents[-1]["role"] == role:
                contents[-1]["parts"].extend(parts)  # keep turns strictly alternating
            else:
                contents.append({"role": role, "parts": parts})

        for m in messages:
            if m.role == "system":
                continue
            if m.role == "tool":
                add("user", [{
                    "functionResponse": {
                        "name": id_to_name.get(m.tool_call_id or "", "tool"),
                        "response": {"result": m.content},
                    }
                }])
            elif m.role == "assistant":
                parts: List[Dict[str, Any]] = []
                if m.content:
                    parts.append({"text": m.content})
                for tc in (m.tool_calls or []):
                    part: Dict[str, Any] = {"functionCall": {"name": tc.name, "args": tc.arguments}}
                    if tc.thought_signature:
                        part["thoughtSignature"] = tc.thought_signature
                    parts.append(part)
                add("model", parts)
            else:
                user_parts: List[Dict[str, Any]] = [{"text": m.content}] if m.content else []
                for im in (m.images or []):
                    user_parts.append({"inlineData": {"mimeType": im.mime, "data": im.data}})
                add("user", user_parts)

        if not contents:
            contents.append({"role": "user", "parts": [{"text": "Hello"}]})
        system_instruction = {"parts": [{"text": "\n\n".join(system_texts)}]} if system_texts else None
        return system_instruction, contents

    async def chat_complete(
        self,
        messages: List[ChatMessage],
        tools: Optional[List[ToolDefinition]] = None,
        model: Optional[str] = None,
        temperature: float = 0.2,
    ) -> ProviderResponse:
        if not self.api_key:
            raise PermissionError("Gemini API key is not configured.")

        model_name = model or self.default_model
        if model_name in INVALID_GEMINI_MODELS:
            model_name = DEFAULT_GEMINI_MODEL
        if model_name.startswith("models/"):
            model_name = model_name[len("models/"):]

        system_instruction, contents = self._build_contents(messages)
        payload: Dict[str, Any] = {
            "contents": contents,
            "generationConfig": {"temperature": temperature},
        }
        if system_instruction:
            payload["systemInstruction"] = system_instruction
        converted_tools = self._convert_tools(tools)
        if converted_tools:
            payload["tools"] = converted_tools

        url = f"{self.base_url}/models/{model_name}:generateContent"
        # Key goes in a header, not the URL, so it can't leak into logs / error messages.
        headers = {"x-goog-api-key": self.api_key, "Content-Type": "application/json"}
        try:
            async with httpx.AsyncClient(timeout=120.0) as client:
                response = await client.post(url, json=payload, headers=headers)
        except httpx.HTTPError as net_err:
            raise RuntimeError(
                f"Network error contacting Gemini ({type(net_err).__name__}: {net_err or 'no details'}). "
                "Check your internet connection / proxy / firewall."
            ) from net_err

        status = response.status_code
        if status != 200:
            msg = _short_error(response)
            if status in (401, 403) or (status == 400 and "API key" in msg):
                raise PermissionError(f"Gemini rejected the API key ({status}): {msg}")
            if status == 404:
                raise GeminiModelNotFoundError(
                    f"Gemini model '{model_name}' was not found or is not available for this key (404): {msg}"
                )
            if status == 429:
                retry_header = response.headers.get("retry-after")
                retry = retry_after_from_headers(response.headers) or parse_retry_seconds(response.text)
                # "limit: 0" / per-day style bodies mean the key is out of quota, not just throttled.
                is_quota = "limit: 0" in response.text or "PerDay" in response.text or "per day" in response.text.lower()
                cls = ProviderQuotaError if is_quota else ProviderRateLimitError
                raise cls(
                    f"Gemini 429 quota exhausted / rate limit for model '{model_name}' "
                    f"(retry-after: {retry_header}): {response.text}",
                    retry_after=retry,
                )
            if status in (500, 502, 503, 504):
                raise ProviderTransientError(f"Gemini error {status} (model '{model_name}'): {msg}")
            raise RuntimeError(f"Gemini error {status} (model '{model_name}'): {msg}")

        data = response.json()

        block_reason = (data.get("promptFeedback") or {}).get("blockReason")
        if block_reason:
            raise RuntimeError(f"Gemini blocked the prompt (blockReason={block_reason}).")

        candidates = data.get("candidates") or [{}]
        candidate = candidates[0]
        content_parts = (candidate.get("content") or {}).get("parts") or []
        text_content = ""
        tool_calls: List[ToolCallRequest] = []
        for part in content_parts:
            if part.get("thought") is True:
                continue  # skip thought summaries, keep real answer text only
            if "text" in part:
                text_content += part["text"]
            elif "functionCall" in part:
                fc = part["functionCall"]
                tool_calls.append(ToolCallRequest(
                    id=f"call_{uuid.uuid4().hex[:8]}",
                    name=fc.get("name"),
                    arguments=fc.get("args", {}) or {},
                    thought_signature=part.get("thoughtSignature"),
                ))

        raw_finish = candidate.get("finishReason", "STOP")
        if not text_content and not tool_calls:
            raise RuntimeError(f"Gemini returned an empty response (finishReason={raw_finish}).")

        metadata = data.get("usageMetadata", {})
        usage = UsageInfo(
            prompt_tokens=metadata.get("promptTokenCount", 0),
            completion_tokens=metadata.get("candidatesTokenCount", 0),
            total_tokens=metadata.get("totalTokenCount", 0),
            is_simulated=False,
            is_estimated=False,
            cost_usd=0.0,
        )

        return ProviderResponse(
            content=text_content,
            tool_calls=tool_calls,
            usage=usage,
            finish_reason="tool_calls" if tool_calls else str(raw_finish).lower(),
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

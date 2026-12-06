"""Helpers to read an MCP `tools/call` result: text blocks, JSON payloads, and image blocks (base64 PNG) - the REA gateway drops images, 3D needs them."""
from __future__ import annotations

import base64
import binascii
import json
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class ToolResult:
    is_error: bool = False
    texts: List[str] = field(default_factory=list)
    data: Dict[str, Any] = field(default_factory=dict)       # the last JSON object found in a text block (or structuredContent)
    images: List[bytes] = field(default_factory=list)         # decoded image bytes, in order

    @property
    def text(self) -> str:
        return "\n".join(t for t in self.texts if t).strip()

    @property
    def message(self) -> str:
        """The most useful one-liner for an error: first text block, cut."""
        return (self.texts[0] if self.texts else json.dumps(self.data, default=str))[:1500]


def _json_object(text: str) -> Optional[Dict[str, Any]]:
    text = (text or "").strip()
    if not text or text[0] not in "{[":
        return None
    try:
        value = json.loads(text)
    except ValueError:
        return None
    return value if isinstance(value, dict) else {"value": value}


def parse_tool_result(res: Dict[str, Any]) -> ToolResult:
    out = ToolResult(is_error=bool(res.get("isError")))
    structured = res.get("structuredContent")
    if isinstance(structured, dict):
        out.data = structured
    for block in res.get("content") or []:
        if not isinstance(block, dict):
            continue
        kind = block.get("type")
        if kind == "text":
            t = str(block.get("text") or "")
            out.texts.append(t)
            obj = _json_object(t)
            if obj is not None and not isinstance(structured, dict):
                out.data = obj
        elif kind == "image" and block.get("data"):
            try:
                out.images.append(base64.b64decode(block["data"], validate=False))
            except (binascii.Error, ValueError):
                pass
    return out


def png_size(data: bytes) -> Optional[tuple]:
    """(width, height) of a PNG without Pillow; None if it is not a PNG."""
    if len(data) >= 24 and data[:8] == b"\x89PNG\r\n\x1a\n":
        return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    return None


def short(value: Any, limit: int = 600) -> str:
    text = value if isinstance(value, str) else json.dumps(value, default=str)
    return text if len(text) <= limit else text[: limit - 1] + "…"

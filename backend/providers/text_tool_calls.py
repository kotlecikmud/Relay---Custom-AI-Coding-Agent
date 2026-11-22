"""
Recover tool calls that a model wrote as TEXT instead of as structured tool calls.

Local models (Qwen via Ollama / LM Studio / vLLM, ...) frequently answer with
    <tool_call>{"name": "edit_file", "arguments": {...}}</tool_call>
or a ```json fenced block, or qwen3-coder's XML
    <function=edit_file><parameter=filepath>a.py</parameter></function>
when the server's chat template does not parse them into `tool_calls`. The agent loop then sees "no tool call" and treats the
reply as the final answer, so the model appears to "only talk about code". This module turns such text back into real calls.

Only calls whose (alias-resolved) name is one of the offered tools are accepted, so ordinary JSON in an answer is left alone.
"""
from __future__ import annotations

import json
import re
import uuid
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from backend.providers.base import ToolCallRequest

_NAME_KEYS = ("name", "tool", "tool_name", "function_name", "function", "action", "command_name")
_ARG_KEYS = ("arguments", "parameters", "args", "input", "params", "tool_input", "action_input")

_TAG_BLOCK = re.compile(r"<(tool_call|function_call|tool_use|tools?)>\s*(.*?)\s*</\1>", re.DOTALL | re.IGNORECASE)
_FENCE = re.compile(r"```[ \t]*(?:json|tool_call|tool_code|tool|function|python|javascript)?[ \t]*\n(.*?)```", re.DOTALL | re.IGNORECASE)
_XML_FUNC = re.compile(r"<function=([\w.\-]+)>\s*(.*?)\s*</function>", re.DOTALL)
_XML_PARAM = re.compile(r"<parameter=([\w.\-]+)>\s*(.*?)\s*</parameter>", re.DOTALL)
_LONE_OPEN_TAG = re.compile(r"</?(?:tool_call|function_call|tool_use|tools?)>", re.IGNORECASE)


def _balanced_json_spans(text: str) -> List[Tuple[int, int]]:
    """(start, end) of every top-level {...} or [...] that is brace-balanced, respecting JSON strings."""
    spans, i, n = [], 0, len(text)
    while i < n:
        ch = text[i]
        if ch in "{[":
            close = "}" if ch == "{" else "]"
            depth, j, in_str, esc = 0, i, False, False
            while j < n:
                c = text[j]
                if in_str:
                    if esc:
                        esc = False
                    elif c == "\\":
                        esc = True
                    elif c == '"':
                        in_str = False
                else:
                    if c == '"':
                        in_str = True
                    elif c in "{[":
                        depth += 1
                    elif c in "}]":
                        depth -= 1
                        if depth == 0:
                            if c == close:
                                spans.append((i, j + 1))
                            break
                j += 1
            i = j + 1 if depth == 0 and j < n else i + 1
        else:
            i += 1
    return spans


def _loads(s: str) -> Any:
    try:
        return json.loads(s)
    except (TypeError, ValueError):
        pass
    try:  # tolerate trailing commas / single quotes written by small models
        fixed = re.sub(r",\s*([}\]])", r"\1", s)
        return json.loads(fixed)
    except (TypeError, ValueError):
        return None


def _as_call(obj: Any, known: set, resolve: Callable[[str], str]) -> Optional[Tuple[str, Dict[str, Any]]]:
    if not isinstance(obj, dict):
        return None
    # OpenAI shape: {"type":"function","function":{"name":..,"arguments":..}}
    inner = obj.get("function")
    if isinstance(inner, dict):
        obj = inner
    name = None
    for k in _NAME_KEYS:
        v = obj.get(k)
        if isinstance(v, str) and v.strip():
            name = v.strip()
            break
    if not name:
        return None
    resolved = resolve(name)
    if resolved not in known:
        return None
    args: Any = None
    for k in _ARG_KEYS:
        if k in obj:
            args = obj[k]
            break
    if args is None:   # arguments given inline next to the name
        args = {k: v for k, v in obj.items() if k not in _NAME_KEYS and k not in ("type", "id")}
    if isinstance(args, str):
        args = _loads(args) if args.strip() else {}
    if not isinstance(args, dict):
        return None
    return resolved, args


def _xml_calls(block: str, known: set, resolve: Callable[[str], str]) -> List[Tuple[str, Dict[str, Any]]]:
    out = []
    for m in _XML_FUNC.finditer(block):
        name = resolve(m.group(1))
        if name not in known:
            continue
        args = {pm.group(1): pm.group(2) for pm in _XML_PARAM.finditer(m.group(2))}
        for k, v in list(args.items()):   # numbers / booleans / JSON given as text
            if v.strip().lower() in ("true", "false"):
                args[k] = v.strip().lower() == "true"
            elif re.fullmatch(r"-?\d+", v.strip()):
                args[k] = int(v.strip())
        out.append((name, args))
    return out


def extract_text_tool_calls(
    content: str,
    known_tools: Iterable[str],
    resolve: Optional[Callable[[str], str]] = None,
    max_calls: int = 8,
) -> Tuple[str, List[ToolCallRequest]]:
    """Return (content without the call markup, calls). If nothing usable is found the content is returned untouched."""
    if not content or not content.strip():
        return content or "", []
    known = set(known_tools)
    resolve = resolve or (lambda n: n)
    found: List[Tuple[int, int, str, Dict[str, Any]]] = []   # start, end, name, args

    def overlaps(s: int, e: int) -> bool:
        return any(s < fe and e > fs for fs, fe, _, _ in found)

    # 1) <tool_call> ... </tool_call>  (JSON or qwen3-coder XML inside)
    for m in _TAG_BLOCK.finditer(content):
        body = m.group(2)
        calls = _xml_calls(body, known, resolve)
        if not calls:
            parsed = _loads(body)
            for obj in (parsed if isinstance(parsed, list) else [parsed]):
                c = _as_call(obj, known, resolve)
                if c:
                    calls.append(c)
        for name, args in calls:
            found.append((m.start(), m.end(), name, args))
    # 2) bare qwen3-coder XML without the outer tag
    for m in _XML_FUNC.finditer(content):
        if overlaps(m.start(), m.end()):
            continue
        for name, args in _xml_calls(m.group(0), known, resolve):
            found.append((m.start(), m.end(), name, args))
    # 3) fenced code blocks that contain a call
    for m in _FENCE.finditer(content):
        if overlaps(m.start(), m.end()):
            continue
        parsed = _loads(m.group(1).strip())
        calls = [c for c in (_as_call(o, known, resolve) for o in (parsed if isinstance(parsed, list) else [parsed])) if c]
        for name, args in calls:
            found.append((m.start(), m.end(), name, args))
    # 4) bare JSON objects anywhere in the text
    for s, e in _balanced_json_spans(content):
        if overlaps(s, e):
            continue
        parsed = _loads(content[s:e])
        for obj in (parsed if isinstance(parsed, list) else [parsed]):
            c = _as_call(obj, known, resolve)
            if c:
                found.append((s, e, c[0], c[1]))

    if not found:
        return content, []
    found.sort(key=lambda t: t[0])
    found = found[:max_calls]
    clean = content
    for s, e in sorted({(s, e) for s, e, _, _ in found}, reverse=True):
        clean = clean[:s] + clean[e:]
    clean = _LONE_OPEN_TAG.sub("", clean).strip()
    calls = [ToolCallRequest(id=f"call_{uuid.uuid4().hex[:10]}", name=n, arguments=a) for _, _, n, a in found]
    return clean, calls


# ---------------------------------------------------------------------------------------------------------------
# Prompting for local models
# ---------------------------------------------------------------------------------------------------------------
LOCAL_AGENT_DIRECTIVE = (
    "## How you act (read carefully)\n"
    "You are running inside an agent harness that gives you REAL tools. You CAN read, create, edit and delete files and run "
    "commands on the user's machine by calling those tools. Never say that you are an AI that cannot edit files, and never "
    "answer by pasting code for the user to copy. When asked to change something: inspect with the tools, apply the change "
    "yourself with edit_file / write_file, then verify it (run tests or re-read the file). Show code in the chat only if the "
    "user explicitly asks to see it. Keep calling tools until the task is finished, then reply with a short summary of what "
    "you changed and how you verified it."
)


def text_tool_protocol(tools: List[Any]) -> str:
    """For models/servers without native tool support: describe the tools and the exact text format to call them."""
    lines = [
        "## Tool-calling format",
        "To use a tool, reply with one or more blocks of exactly this form and nothing else after them:",
        '<tool_call>{"name": "<tool name>", "arguments": {<arguments as JSON>}}</tool_call>',
        "You will then receive the result in a <tool_response> message. Available tools:",
    ]
    for t in tools:
        props = (t.parameters or {}).get("properties", {})
        req = set((t.parameters or {}).get("required", []))
        sig = ", ".join(f"{k}{'*' if k in req else ''}: {v.get('type', 'any')}" for k, v in props.items())
        lines.append(f"- {t.name}({sig}): {t.description.split('. ')[0][:140]}")
    lines.append("(* = required)")
    return "\n".join(lines)

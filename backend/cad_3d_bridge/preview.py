"""Turns the preview PNGs the 3D tools rendered into one in-memory message the model can look at.

The message starts with "[Harness]" like Relay's other harness nudges, so the context manager never mistakes it for the user's task. Only the newest
preview keeps its picture: older ones are stripped, so a long modelling session does not resend dozens of images every step."""
from __future__ import annotations

import base64
from pathlib import Path
from typing import Any, Dict, List

from backend.providers.base import ChatMessage, ImageAttachment

MARK = "[Harness] 3D preview"
MAX_PREVIEW_BYTES = 2 * 1024 * 1024


def preview_attachments(workspace: Path, previews: List[Dict[str, Any]], messages: List[ChatMessage]) -> ChatMessage:
    ws = Path(workspace).resolve()
    images: List[ImageAttachment] = []
    names: List[str] = []
    for p in previews[-2:]:                      # at most the two newest of this round
        f = (ws / p["path"]).resolve()
        try:
            f.relative_to(ws)
            data = f.read_bytes()
        except (ValueError, OSError):
            continue
        if not data or len(data) > MAX_PREVIEW_BYTES:
            continue
        images.append(ImageAttachment(mime="image/png", data=base64.b64encode(data).decode("ascii"), name=Path(p["path"]).name))
        names.append(f"{p.get('project')} ({p.get('engine')})")
    for m in messages:                           # drop the pictures of earlier previews (text stays as a record)
        if m.role == "user" and m.images and (m.content or "").startswith(MARK):
            m.images = None
            m.content = m.content.split("\n", 1)[0] + "\n(picture removed: a newer preview follows)"
    if not images:
        return ChatMessage(role="user", content=f"{MARK}: no picture could be read; use the numbers in the tool result.")
    return ChatMessage(
        role="user",
        content=(f"{MARK} of {', '.join(names)}. This is the render of what the last tool call just built. Check proportions, orientation, holes, "
                 "thickness and that every part you intended is present; fix anything wrong with modify_*; otherwise carry on."),
        images=images,
    )

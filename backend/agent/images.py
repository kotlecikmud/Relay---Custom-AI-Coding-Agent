"""Validation of images attached to a chat message."""
from __future__ import annotations

import base64
import binascii
import re
from typing import Any, Dict, List, Optional

ALLOWED_MIMES = {"image/png", "image/jpeg", "image/webp", "image/gif"}
MAX_IMAGES = 4
MAX_IMAGE_BYTES = 5 * 1024 * 1024
_DATA_URL = re.compile(r"^data:([\w/+.-]+);base64,", re.IGNORECASE)


class ImageError(ValueError):
    pass


def normalize_images(images: Optional[List[Any]]) -> List[Dict[str, Any]]:
    """Returns clean [{mime, data, name}] dicts or raises ImageError with a message fit for the user."""
    out: List[Dict[str, Any]] = []
    if not images:
        return out
    if len(images) > MAX_IMAGES:
        raise ImageError(f"You can attach at most {MAX_IMAGES} images to one message.")
    for img in images:
        mime = (getattr(img, "mime", None) or "").lower().strip()
        data = (getattr(img, "data", None) or "").strip()
        name = getattr(img, "name", None)
        m = _DATA_URL.match(data)
        if m:
            mime = mime or m.group(1).lower()
            data = data[m.end():]
        if mime == "image/jpg":
            mime = "image/jpeg"
        if mime not in ALLOWED_MIMES:
            raise ImageError(f"Unsupported image type '{mime or 'unknown'}'. Use PNG, JPEG, WebP or GIF.")
        try:
            raw = base64.b64decode(data, validate=True)
        except (binascii.Error, ValueError):
            raise ImageError("An attached image is not valid base64 data.")
        if not raw:
            raise ImageError("An attached image is empty.")
        if len(raw) > MAX_IMAGE_BYTES:
            raise ImageError(f"'{name or 'image'}' is larger than {MAX_IMAGE_BYTES // (1024 * 1024)} MB.")
        out.append({"mime": mime, "data": data, "name": (name or "")[:200] or None})
    return out

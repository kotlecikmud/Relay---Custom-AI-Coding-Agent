"""Documents dropped onto the chat (TXT / MD / PDF): validation and text extraction.

The text is stored with the message (Message.documents), so Advanced mode never has to look for files in the repository.
"""
from __future__ import annotations

import base64
import binascii
import io
import re
from typing import Any, Dict, List, Optional

ALLOWED_EXTENSIONS = {".txt": "txt", ".md": "md", ".markdown": "md", ".pdf": "pdf"}
MAX_DOCUMENTS = 8
MAX_DOCUMENT_BYTES = 25 * 1024 * 1024
MAX_DOCUMENT_CHARS = 3_000_000
_DATA_URL = re.compile(r"^data:[\w/+.-]*;base64,", re.IGNORECASE)


class DocumentError(ValueError):
    pass


def _kind(name: str, mime: str) -> str:
    low = (name or "").lower()
    for ext, kind in ALLOWED_EXTENSIONS.items():
        if low.endswith(ext):
            return kind
    m = (mime or "").lower()
    if m == "application/pdf":
        return "pdf"
    if m in ("text/markdown", "text/x-markdown"):
        return "md"
    if m == "text/plain":
        return "txt"
    raise DocumentError(f"'{name or 'file'}' is not a TXT, MD or PDF document.")


def _pdf_text(raw: bytes, name: str) -> Dict[str, Any]:
    try:
        from pypdf import PdfReader
    except ImportError:
        raise DocumentError("PDF support needs the 'pypdf' package (pip install pypdf).")
    try:
        reader = PdfReader(io.BytesIO(raw))
        if reader.is_encrypted:
            try:
                reader.decrypt("")
            except Exception:
                raise DocumentError(f"'{name}' is password protected.")
        parts: List[str] = []
        for i, page in enumerate(reader.pages, 1):
            try:
                t = page.extract_text() or ""
            except Exception:
                t = ""
            if t.strip():
                parts.append(f"[page {i}]\n{t.strip()}")
        return {"text": "\n\n".join(parts), "pages": len(reader.pages)}
    except DocumentError:
        raise
    except Exception as exc:
        raise DocumentError(f"Could not read '{name}' as a PDF ({exc}).")


def extract_text(name: str, mime: str, raw: bytes) -> Dict[str, Any]:
    kind = _kind(name, mime)
    extra: Dict[str, Any] = {}
    if kind == "pdf":
        got = _pdf_text(raw, name)
        text, extra["pages"] = got["text"], got["pages"]
        if not text.strip():
            raise DocumentError(f"'{name}' has no extractable text (a scanned PDF?). Run OCR on it first.")
    else:
        text = raw.decode("utf-8-sig", errors="replace")
        if "\x00" in text[:4096]:
            raise DocumentError(f"'{name}' looks like a binary file, not text.")
    text = text.replace("\r\n", "\n")
    truncated = len(text) > MAX_DOCUMENT_CHARS
    if truncated:
        text = text[:MAX_DOCUMENT_CHARS] + "\n[... document truncated ...]"
    return {"name": (name or "document")[:200], "kind": kind, "text": text, "chars": len(text), "truncated": truncated, **extra}


def normalize_documents(docs: Optional[List[Any]]) -> List[Dict[str, Any]]:
    """[{name, mime, data(base64)}] -> [{name, kind, text, chars, pages?}]; raises DocumentError with a user-facing message."""
    out: List[Dict[str, Any]] = []
    if not docs:
        return out
    if len(docs) > MAX_DOCUMENTS:
        raise DocumentError(f"You can attach at most {MAX_DOCUMENTS} documents to one message.")
    for d in docs:
        name = getattr(d, "name", None) or "document"
        data = (getattr(d, "data", None) or "").strip()
        m = _DATA_URL.match(data)
        if m:
            data = data[m.end():]
        try:
            raw = base64.b64decode(data, validate=True)
        except (binascii.Error, ValueError):
            raise DocumentError(f"'{name}' is not valid base64 data.")
        if not raw:
            raise DocumentError(f"'{name}' is empty.")
        if len(raw) > MAX_DOCUMENT_BYTES:
            raise DocumentError(f"'{name}' is larger than {MAX_DOCUMENT_BYTES // (1024 * 1024)} MB.")
        out.append(extract_text(name, getattr(d, "mime", "") or "", raw))
    return out

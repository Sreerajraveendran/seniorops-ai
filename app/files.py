"""Upload validation, PDF text extraction, and composing the text the LLM sees."""

from __future__ import annotations

import io
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

log = logging.getLogger("seniorops.files")

MAX_PDF_PAGES = 300
MAX_STORED_TEXT = 200_000

_IMAGE_SIGNATURES: list[tuple[bytes, str]] = [
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
]


def sniff(data: bytes) -> tuple[str, str] | None:
    """(kind, content_type) from the file's magic bytes, never from the client's claims."""
    if data.startswith(b"%PDF-"):
        return "pdf", "application/pdf"
    for sig, ctype in _IMAGE_SIGNATURES:
        if data.startswith(sig):
            return "image", ctype
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image", "image/webp"
    return None


def safe_filename(name: str) -> str:
    name = name.replace("\\", "/").rsplit("/", 1)[-1]
    name = re.sub(r"[^A-Za-z0-9._ ()-]", "_", name).strip(" .")
    return (name or "file")[:120]


@dataclass
class PdfText:
    text: str
    pages: int
    note: str = ""


def extract_pdf_text(data: bytes) -> PdfText:
    """Synchronous (CPU-bound); call via asyncio.to_thread."""
    from pypdf import PdfReader

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            return PdfText("", len(reader.pages), "PDF is encrypted; text not extracted.")
        pages = len(reader.pages)
        parts: list[str] = []
        total = 0
        for page in reader.pages[:MAX_PDF_PAGES]:
            chunk = page.extract_text() or ""
            parts.append(chunk)
            total += len(chunk)
            if total >= MAX_STORED_TEXT:
                break
        text = "\n\n".join(parts).strip()[:MAX_STORED_TEXT]
        note = "" if text else "No extractable text (scanned PDF?)."
        if pages > MAX_PDF_PAGES:
            note = f"Only the first {MAX_PDF_PAGES} of {pages} pages were read."
        return PdfText(text, pages, note)
    except Exception as e:  # malformed PDFs must not fail the upload
        log.warning("pdf extraction failed: %s", e)
        return PdfText("", 0, "Could not read this PDF.")


class AttachmentLike(Protocol):
    filename: str
    kind: str
    extracted_text: str
    note: str


def compose_user_turn(message: str, attachments: Sequence[AttachmentLike], max_chars: int) -> str:
    """The user turn as the LLM sees it. Used for new turns and for rebuilding history."""
    if not attachments:
        return message
    blocks: list[str] = []
    for a in attachments:
        if a.kind == "pdf":
            body = a.extracted_text or f"[{a.note or 'No text could be extracted from this PDF.'}]"
            if len(body) > max_chars:
                body = body[:max_chars] + f"\n[... truncated, {len(a.extracted_text)} characters total]"
            blocks.append(f'<document name="{a.filename}">\n{body}\n</document>')
        else:
            blocks.append(f'[User attached image "{a.filename}" - image contents are not visible to you]')
    return "\n\n".join(blocks) + "\n\n" + message

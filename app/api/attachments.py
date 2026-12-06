"""Upload PDFs/images to S3 and serve them back to their owner."""

from __future__ import annotations

import asyncio
import hashlib
import uuid
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, Depends, HTTPException, UploadFile
from fastapi.responses import Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.conversations import attachment_out
from app.db import repo
from app.db.models import Attachment, User
from app.deps import current_user, db_session, rate_limited_user, state
from app.files import extract_pdf_text, safe_filename, sniff
from app.storage.blob import BlobStore

if TYPE_CHECKING:
    from app.main import AppState

router = APIRouter(prefix="/v1/attachments", tags=["attachments"])


def blobs_or_503(s: AppState) -> BlobStore:
    if s.blobs is None:
        raise HTTPException(503, "uploads are not configured (S3_BUCKET)")
    return s.blobs


@router.post("", status_code=201)
async def upload(
    file: UploadFile,
    user: User = Depends(rate_limited_user),
    db: AsyncSession = Depends(db_session),
    s: AppState = Depends(state),
) -> dict[str, Any]:
    blobs = blobs_or_503(s)
    max_bytes = s.settings.max_upload_mb * 1024 * 1024
    data = await file.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise HTTPException(413, f"file is larger than {s.settings.max_upload_mb} MB")
    if not data:
        raise HTTPException(400, "empty file")
    sniffed = sniff(data)
    if not sniffed:
        raise HTTPException(415, "only PDF, PNG, JPEG, GIF and WEBP files are supported")
    kind, content_type = sniffed
    used = await repo.user_storage_bytes(db, user.id)
    if used + len(data) > s.settings.user_storage_limit_mb * 1024 * 1024:
        raise HTTPException(413, f"storage limit of {s.settings.user_storage_limit_mb} MB reached")

    att_id = uuid.uuid4()
    filename = safe_filename(file.filename or f"upload.{content_type.split('/')[-1]}")
    key = f"users/{user.id}/{att_id}/{filename}"
    await blobs.put(key, data, content_type)

    text, pages, note = "", 0, ""
    if kind == "pdf":
        pdf = await asyncio.to_thread(extract_pdf_text, data)
        text, pages, note = pdf.text, pdf.pages, pdf.note

    att = Attachment(
        id=att_id,
        user_id=user.id,
        s3_key=key,
        filename=filename,
        content_type=content_type,
        kind=kind,
        size_bytes=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        pages=pages,
        extracted_text=text,
        note=note,
    )
    db.add(att)
    await db.commit()
    return attachment_out(att)


@router.get("/{att_id}/content")
async def content(
    att_id: uuid.UUID,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(db_session),
    s: AppState = Depends(state),
) -> Response:
    att = await repo.get_attachment(db, user.id, att_id)
    if not att:
        raise HTTPException(404, "attachment not found")
    data = await blobs_or_503(s).get(att.s3_key)
    disposition = "inline" if att.kind == "image" else "attachment"
    return Response(
        data,
        media_type=att.content_type,
        headers={
            "Content-Disposition": f'{disposition}; filename="{att.filename}"',
            "Cache-Control": "private, max-age=3600",
        },
    )


@router.delete("/{att_id}")
async def delete_unsent(
    att_id: uuid.UUID,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(db_session),
    s: AppState = Depends(state),
) -> dict[str, str]:
    """Remove an uploaded file that was not sent yet (the chip's x button)."""
    att = await repo.get_attachment(db, user.id, att_id)
    if not att or att.message_id is not None:
        raise HTTPException(404, "attachment not found")
    key = att.s3_key
    await db.delete(att)
    await db.commit()
    if s.blobs:
        await s.blobs.delete(key)
    return {"status": "deleted"}

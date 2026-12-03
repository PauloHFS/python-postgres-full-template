"""Serviço de arquivos em Object Storage (S3 / Cloudflare R2 via Presigned URLs)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID, uuid4

from fastapi import HTTPException, status
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.schemas import PageOut, build_page
from app.core.audit import record_audit
from app.core.config import settings
from app.core.logging import get_logger
from app.core.realtime import publish_event
from app.core.storage import build_object_key, get_storage
from app.db.pagination import execute_scoped_page
from app.jobs.app import defer_job
from app.jobs.tasks.storage import delete_storage_object
from app.permissions import Action, Actor, Resource, authorize, authorize_class, to_sql
from app.services.errors import NotFoundError

log = get_logger("files")

_COUNT_FILES_SQL = """
SELECT COUNT(*)::int
  FROM stored_files
 WHERE __SCOPE__
   AND org_id = :oid
   AND status = 'ready'
"""

_LIST_FILES_SQL = """
SELECT id, org_id, uploaded_by, object_key, filename, content_type, size_bytes,
       status, created_at, confirmed_at
  FROM stored_files
 WHERE __SCOPE__
   AND org_id = :oid
   AND status = 'ready'
 ORDER BY created_at DESC
 LIMIT :lim OFFSET :off
"""


class StoredFileOut(BaseModel):
    id: UUID
    org_id: UUID
    uploaded_by: UUID | None = None
    object_key: str
    filename: str
    content_type: str
    size_bytes: int
    status: Literal["pending", "ready", "deleted"]
    created_at: datetime
    confirmed_at: datetime | None = None


class FilePresignUploadOut(BaseModel):
    file: StoredFileOut
    upload_url: str
    upload_headers: dict[str, str]
    expires_in_seconds: int


class FileDownloadUrlOut(BaseModel):
    url: str
    expires_in_seconds: int


def _validate_upload_constraints(*, content_type: str, size_bytes: int) -> str:
    norm_type = content_type.split(";", 1)[0].strip().lower()
    allowed = settings.allowed_upload_content_types
    if allowed and norm_type not in allowed:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="content type not allowed",
        )
    if size_bytes <= 0 or size_bytes > settings.s3_max_upload_bytes:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="file size exceeds limit",
        )
    return norm_type


async def presign_file_upload(
    session: AsyncSession,
    actor: Actor,
    *,
    org_id: UUID,
    actor_user_id: UUID | None,
    filename: str,
    content_type: str,
    size_bytes: int,
) -> FilePresignUploadOut:
    authorize(actor, Action.CREATE, Resource.FILE, {"org_id": org_id})
    storage = get_storage()
    norm_type = _validate_upload_constraints(content_type=content_type, size_bytes=size_bytes)
    file_id = uuid4()
    object_key = build_object_key(org_id, file_id, filename)
    clean_name = object_key.rsplit("/", 1)[-1]

    row = (
        (
            await session.execute(
                text(
                    """
                    INSERT INTO stored_files
                        (id, org_id, uploaded_by, object_key, filename, content_type, size_bytes, status)
                    VALUES (:fid, :oid, :uid, :okey, :fname, :ctype, :sz, 'pending')
                    RETURNING id, org_id, uploaded_by, object_key, filename, content_type,
                              size_bytes, status, created_at, confirmed_at
                    """
                ),
                {
                    "fid": file_id,
                    "oid": org_id,
                    "uid": actor_user_id,
                    "okey": object_key,
                    "fname": clean_name,
                    "ctype": norm_type,
                    "sz": size_bytes,
                },
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        raise RuntimeError("falha ao registrar upload")

    ttl = settings.s3_presign_ttl_seconds
    upload_url, upload_headers = storage.presign_put(
        object_key,
        content_type=norm_type,
        content_length=size_bytes,
        expires_s=ttl,
    )
    await session.commit()
    log.info("files.presign_upload", org_id=str(org_id), file_id=str(file_id))
    return FilePresignUploadOut(
        file=StoredFileOut(**dict(row)),
        upload_url=upload_url,
        upload_headers=upload_headers,
        expires_in_seconds=ttl,
    )


async def confirm_file_upload(
    session: AsyncSession,
    actor: Actor,
    *,
    org_id: UUID,
    file_id: UUID,
    actor_user_id: UUID | None,
) -> StoredFileOut:
    authorize(actor, Action.CREATE, Resource.FILE, {"id": file_id, "org_id": org_id})
    storage = get_storage()

    row = (
        (
            await session.execute(
                text(
                    """
                    SELECT id, org_id, object_key, size_bytes, status
                      FROM stored_files
                     WHERE id = :fid
                       AND org_id = :oid
                       AND status != 'deleted'
                    """
                ),
                {"fid": file_id, "oid": org_id},
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        raise NotFoundError("file")

    meta = await storage.head_object(str(row["object_key"]))
    if meta is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="file not found in storage",
        )
    if meta.content_length <= 0 or meta.content_length > settings.s3_max_upload_bytes:
        await storage.delete_object(str(row["object_key"]))
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="file size exceeds limit",
        )

    updated = (
        (
            await session.execute(
                text(
                    """
                    UPDATE stored_files
                       SET status = 'ready',
                           size_bytes = :sz,
                           confirmed_at = COALESCE(confirmed_at, now())
                     WHERE id = :fid
                       AND org_id = :oid
                    RETURNING id, org_id, uploaded_by, object_key, filename, content_type,
                              size_bytes, status, created_at, confirmed_at
                    """
                ),
                {"fid": file_id, "oid": org_id, "sz": meta.content_length},
            )
        )
        .mappings()
        .first()
    )
    if updated is None:
        raise NotFoundError("file")

    await record_audit(
        session,
        entity_type="stored_file",
        entity_id=file_id,
        action="file.uploaded",
        actor_id=actor_user_id,
        org_id=org_id,
        metadata={"size_bytes": meta.content_length},
    )
    await publish_event(
        session,
        event_type="file.uploaded",
        org_id=org_id,
        user_id=actor_user_id,
        entity_id=file_id,
    )
    await session.commit()
    log.info("files.confirmed", org_id=str(org_id), file_id=str(file_id))
    return StoredFileOut(**dict(updated))


async def list_org_files(
    session: AsyncSession,
    actor: Actor,
    *,
    org_id: UUID,
    limit: int = 50,
    offset: int = 0,
) -> PageOut[StoredFileOut]:
    authorize_class(actor, Action.LIST, Resource.FILE)
    authorize(actor, Action.LIST, Resource.FILE, {"org_id": org_id})
    scope = to_sql(actor, Action.READ, Resource.FILE)
    rows, total = await execute_scoped_page(
        session,
        scope=scope,
        count_sql=_COUNT_FILES_SQL,
        list_sql=_LIST_FILES_SQL,
        params={"oid": org_id},
        limit=limit,
        offset=offset,
    )
    items = [StoredFileOut(**r) for r in rows]
    return build_page(items, total=total, limit=limit, offset=offset)


async def get_file_download_url(
    session: AsyncSession,
    actor: Actor,
    *,
    org_id: UUID,
    file_id: UUID,
) -> FileDownloadUrlOut:
    authorize(actor, Action.READ, Resource.FILE, {"id": file_id, "org_id": org_id})
    storage = get_storage()

    row = (
        (
            await session.execute(
                text(
                    """
                    SELECT object_key, filename
                      FROM stored_files
                     WHERE id = :fid
                       AND org_id = :oid
                       AND status = 'ready'
                    """
                ),
                {"fid": file_id, "oid": org_id},
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        raise NotFoundError("file")

    ttl = settings.s3_presign_ttl_seconds
    url = storage.presign_get(
        str(row["object_key"]),
        expires_s=ttl,
        download_filename=str(row["filename"]),
    )
    return FileDownloadUrlOut(url=url, expires_in_seconds=ttl)


async def delete_org_file(
    session: AsyncSession,
    actor: Actor,
    *,
    org_id: UUID,
    file_id: UUID,
    actor_user_id: UUID | None,
) -> None:
    authorize(actor, Action.DELETE, Resource.FILE, {"id": file_id, "org_id": org_id})
    row = (
        (
            await session.execute(
                text(
                    """
                    UPDATE stored_files
                       SET status = 'deleted'
                     WHERE id = :fid
                       AND org_id = :oid
                       AND status != 'deleted'
                    RETURNING object_key
                    """
                ),
                {"fid": file_id, "oid": org_id},
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        raise NotFoundError("file")

    await record_audit(
        session,
        entity_type="stored_file",
        entity_id=file_id,
        action="file.deleted",
        actor_id=actor_user_id,
        org_id=org_id,
    )
    await publish_event(
        session,
        event_type="file.deleted",
        org_id=org_id,
        user_id=actor_user_id,
        entity_id=file_id,
    )
    await session.commit()

    object_key = str(row["object_key"])
    try:
        await defer_job(delete_storage_object, object_key=object_key)
    except Exception:  # noqa: BLE001 — registro já marcado como deleted; não falha o DELETE
        log.exception("files.delete_enqueue_failed", org_id=str(org_id), file_id=str(file_id))
    log.info("files.deleted", org_id=str(org_id), file_id=str(file_id))

"""Endpoints de arquivos em Object Storage (S3 / Cloudflare R2 via Presigned URLs)."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, status
from pydantic import BaseModel, Field

from app.api.deps import (
    DB,
    CurrentAuthActor,
    effective_user_id,
    require_api_key_scope,
)
from app.api.schemas import PageOut
from app.core.ratelimit import rate_limit
from app.services import files as files_service
from app.services.files import FileDownloadUrlOut, FilePresignUploadOut, StoredFileOut

router = APIRouter()


class FilePresignUploadIn(BaseModel):
    filename: str = Field(min_length=1, max_length=255)
    content_type: str = Field(min_length=3, max_length=120)
    size_bytes: int = Field(gt=0)


@router.post(
    "/{org_id}/files/presign-upload",
    response_model=FilePresignUploadOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(rate_limit("files.presign", limit=30, window_s=60))],
)
async def presign_upload(
    org_id: UUID,
    payload: FilePresignUploadIn,
    request: Request,
    actor: CurrentAuthActor,
    session: DB,
) -> FilePresignUploadOut:
    require_api_key_scope(request, "files:write")
    return await files_service.presign_file_upload(
        session,
        actor,
        org_id=org_id,
        actor_user_id=effective_user_id(request, actor),
        filename=payload.filename,
        content_type=payload.content_type,
        size_bytes=payload.size_bytes,
    )


@router.post("/{org_id}/files/{file_id}/confirm", response_model=StoredFileOut)
async def confirm_upload(
    org_id: UUID,
    file_id: UUID,
    request: Request,
    actor: CurrentAuthActor,
    session: DB,
) -> StoredFileOut:
    require_api_key_scope(request, "files:write")
    return await files_service.confirm_file_upload(
        session,
        actor,
        org_id=org_id,
        file_id=file_id,
        actor_user_id=effective_user_id(request, actor),
    )


@router.get("/{org_id}/files", response_model=PageOut[StoredFileOut])
async def list_files(
    org_id: UUID,
    request: Request,
    actor: CurrentAuthActor,
    session: DB,
    *,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> PageOut[StoredFileOut]:
    require_api_key_scope(request, "files:read")
    return await files_service.list_org_files(
        session, actor, org_id=org_id, limit=limit, offset=offset
    )


@router.get("/{org_id}/files/{file_id}/download-url", response_model=FileDownloadUrlOut)
async def get_download_url(
    org_id: UUID,
    file_id: UUID,
    request: Request,
    actor: CurrentAuthActor,
    session: DB,
) -> FileDownloadUrlOut:
    require_api_key_scope(request, "files:read")
    return await files_service.get_file_download_url(session, actor, org_id=org_id, file_id=file_id)


@router.delete("/{org_id}/files/{file_id}", status_code=204, response_model=None)
async def delete_file(
    org_id: UUID,
    file_id: UUID,
    request: Request,
    actor: CurrentAuthActor,
    session: DB,
) -> None:
    require_api_key_scope(request, "files:write")
    await files_service.delete_org_file(
        session,
        actor,
        org_id=org_id,
        file_id=file_id,
        actor_user_id=effective_user_id(request, actor),
    )

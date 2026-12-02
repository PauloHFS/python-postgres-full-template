"""Tasks de limpeza assíncrona de objetos no S3 / Cloudflare R2."""

from __future__ import annotations

import procrastinate

from app.core.logging import get_logger
from app.core.storage import StorageNotConfiguredError, get_storage
from app.jobs.app import register_task

log = get_logger("jobs.storage")


@register_task("storage", "delete_object", max_retries=3)
async def delete_storage_object(
    ctx: procrastinate.JobContext,
    object_key: str,
) -> dict[str, str]:
    """Remove o objeto físico do S3/R2 após exclusão lógica no banco."""
    del ctx
    try:
        await get_storage().delete_object(object_key)
    except StorageNotConfiguredError:
        log.warning("storage.delete_object.skipped_unconfigured", object_key=object_key)
        return {"status": "skipped", "object_key": object_key}
    return {"status": "deleted", "object_key": object_key}

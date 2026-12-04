from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from typing import BinaryIO, Protocol


@dataclass(frozen=True, slots=True)
class PresignedUpload:
    """Short-lived upload grant plus the canonical tenant-namespaced key."""

    storage_key: str
    upload_url: str
    expires_in_seconds: int
    content_type: str


class IObjectStore(Protocol):
    """Port for tenant-isolated object storage (MinIO / S3)."""

    async def upload(
        self,
        tenant_id: uuid.UUID,
        category: str,
        entity_id: uuid.UUID,
        filename: str,
        data: BinaryIO,
        content_type: str,
    ) -> str:
        """Uploads a file into tenant namespace and returns a storage key."""
        ...

    async def generate_presigned_url(self, storage_key: str, expires_in_seconds: int = 900) -> str:
        """Generates a temporary, scoped URL for authorized download."""
        ...

    async def generate_presigned_upload(
        self,
        *,
        tenant_id: uuid.UUID,
        category: str,
        entity_id: uuid.UUID,
        filename: str,
        content_type: str = "application/octet-stream",
        expires_in_seconds: int = 900,
    ) -> PresignedUpload:
        """Grants a time-bound upload to one key under /{tenant_id}/{category}/{entity_id}/."""
        ...


def build_storage_key(
    *, tenant_id: uuid.UUID, category: str, entity_id: uuid.UUID, filename: str
) -> str:
    """Pure, deterministic key builder shared by every adapter (no I/O)."""
    if not category.strip():
        raise ValueError("Storage category is required.")
    safe_category = re.sub(r"[^a-z0-9_-]", "", category.strip().lower())
    if not safe_category:
        raise ValueError("Invalid storage category.")

    # Strip any path component so a caller cannot escape its tenant prefix.
    safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", filename.strip().replace("\\", "/").split("/")[-1])
    safe_name = safe_name.lstrip(".")[:128]
    if not safe_name:
        raise ValueError("Invalid attachment filename.")

    return f"{tenant_id}/{safe_category}/{entity_id}/{safe_name}"

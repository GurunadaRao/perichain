from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

from minio import Minio
from minio.commonconfig import CopySource
from minio.datatypes import PostPolicy
from minio.error import S3Error

from perichain.application.ports.storage import IObjectStore, PresignedUpload, build_storage_key


class MinioObjectStore(IObjectStore):
    """S3-compatible storage. The client is synchronous, so network calls run in a thread.

    ``endpoint`` is also the host in the links handed to users, so it must be reachable
    by them, not only by the API.
    """

    def __init__(
        self, *, endpoint: str, access_key: str, secret_key: str, bucket: str, secure: bool
    ) -> None:
        # A fixed region keeps signing local: no lookup request before each link.
        self._client = Minio(
            endpoint, access_key=access_key, secret_key=secret_key, secure=secure, region="us-east-1"
        )
        self._base_url = f"{'https' if secure else 'http'}://{endpoint}/{bucket}"
        self._bucket = bucket
        self._bucket_ready = False

    def _ensure_bucket(self) -> None:
        if not self._bucket_ready:
            if not self._client.bucket_exists(self._bucket):
                self._client.make_bucket(self._bucket)
            self._bucket_ready = True

    async def generate_presigned_url(self, storage_key: str, expires_in_seconds: int = 900) -> str:
        return self._client.presigned_get_object(
            self._bucket, storage_key, expires=timedelta(seconds=expires_in_seconds)
        )

    async def generate_presigned_upload(
        self,
        *,
        tenant_id: uuid.UUID,
        category: str,
        entity_id: uuid.UUID,
        filename: str,
        content_type: str,
        max_bytes: int,
        expires_in_seconds: int = 300,
    ) -> PresignedUpload:
        key = build_storage_key(
            tenant_id=tenant_id, category=category, entity_id=entity_id, filename=filename
        )
        await asyncio.to_thread(self._ensure_bucket)
        policy = PostPolicy(self._bucket, datetime.now(UTC) + timedelta(seconds=expires_in_seconds))
        policy.add_equals_condition("key", key)
        policy.add_equals_condition("Content-Type", content_type)
        policy.add_content_length_range_condition(1, max_bytes)
        fields = self._client.presigned_post_policy(policy)
        return PresignedUpload(
            storage_key=key,
            upload_url=self._base_url,
            expires_in_seconds=expires_in_seconds,
            content_type=content_type,
            fields={**fields, "key": key, "Content-Type": content_type},
        )

    async def seal(self, source_key: str, sealed_key: str) -> bool:
        try:
            await asyncio.to_thread(
                self._client.copy_object,
                self._bucket,
                sealed_key,
                CopySource(self._bucket, source_key),
            )
        except S3Error as exc:
            if exc.code in ("NoSuchKey", "NoSuchBucket"):
                return False
            raise
        return True


class InMemoryObjectStore(IObjectStore):
    """For tests: remembers which keys were granted and "uploaded"."""

    def __init__(self) -> None:
        self.objects: set[str] = set()

    async def generate_presigned_url(self, storage_key: str, expires_in_seconds: int = 900) -> str:
        return f"memory://{storage_key}"

    async def generate_presigned_upload(
        self,
        *,
        tenant_id: uuid.UUID,
        category: str,
        entity_id: uuid.UUID,
        filename: str,
        content_type: str,
        max_bytes: int,
        expires_in_seconds: int = 300,
    ) -> PresignedUpload:
        key = build_storage_key(
            tenant_id=tenant_id, category=category, entity_id=entity_id, filename=filename
        )
        return PresignedUpload(key, "memory://upload", expires_in_seconds, content_type, {"key": key})

    async def seal(self, source_key: str, sealed_key: str) -> bool:
        if source_key not in self.objects:
            return False
        self.objects.add(sealed_key)
        return True

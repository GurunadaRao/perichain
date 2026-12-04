from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime

from perichain.domain.contracts.network_post import NetworkPost, PostVisibility


@dataclass(frozen=True, slots=True)
class AttachmentUploadCommand:
    filename: str
    content_type: str = "application/octet-stream"


@dataclass(frozen=True, slots=True)
class CreatePostCommand:
    title: str
    body: str
    commodity_tags: tuple[str, ...]
    visibility: PostVisibility
    attachments: tuple[AttachmentUploadCommand, ...] = ()


@dataclass(frozen=True, slots=True)
class AttachmentUploadResult:
    filename: str
    content_type: str
    storage_key: str
    upload_url: str
    expires_in_seconds: int


@dataclass(frozen=True, slots=True)
class PostAttachmentResult:
    filename: str
    content_type: str
    # Foreign NETWORK projections never expose a key (the key embeds tenant id).
    storage_key: str | None = None
    upload_url: str | None = None
    expires_in_seconds: int | None = None


@dataclass(frozen=True, slots=True)
class PostResult:
    id: uuid.UUID
    title: str
    body: str
    visibility: str
    commodity_tags: tuple[str, ...]
    attachments: tuple[PostAttachmentResult, ...]
    is_own: bool
    # Redacted (None) for cross-tenant public projections.
    tenant_id: uuid.UUID | None
    author_id: uuid.UUID | None
    created_at: datetime

    @classmethod
    def from_entity(
        cls, post: NetworkPost, *, requesting_tenant_id: uuid.UUID, grants: tuple[AttachmentUploadResult, ...] = ()
    ) -> "PostResult":
        is_own = post.tenant_id == requesting_tenant_id
        grant_by_filename = {grant.filename: grant for grant in grants}
        attachments: list[PostAttachmentResult] = []
        for attachment in post.attachments:
            if is_own:
                grant = grant_by_filename.get(attachment.filename)
                attachments.append(
                    PostAttachmentResult(
                        filename=attachment.filename,
                        content_type=attachment.content_type,
                        storage_key=attachment.storage_key,
                        upload_url=grant.upload_url if grant else None,
                        expires_in_seconds=grant.expires_in_seconds if grant else None,
                    )
                )
            else:
                attachments.append(
                    PostAttachmentResult(
                        filename=attachment.filename,
                        content_type=attachment.content_type,
                    )
                )
        return cls(
            id=post.id,
            title=post.title,
            body=post.body,
            visibility=post.visibility.value,
            commodity_tags=post.commodity_tags,
            attachments=tuple(attachments),
            is_own=is_own,
            tenant_id=post.tenant_id if is_own else None,
            author_id=post.author_id if is_own else None,
            created_at=post.created_at,
        )


@dataclass(frozen=True, slots=True)
class PostPage:
    items: tuple[PostResult, ...]
    total: int
    limit: int
    offset: int

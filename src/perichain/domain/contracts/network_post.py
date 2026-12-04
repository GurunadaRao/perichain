from __future__ import annotations

import uuid
from dataclasses import dataclass
from enum import Enum

from perichain.domain.common.entity import BaseEntity
from perichain.domain.common.exceptions import InvariantViolationException


class PostVisibility(str, Enum):
    """TENANT posts stay private; NETWORK posts are public portfolio projections."""

    TENANT = "TENANT"
    NETWORK = "NETWORK"


MAX_TAGS = 12
MAX_ATTACHMENTS = 8


@dataclass(frozen=True, slots=True)
class PostAttachment:
    """A redaction-safe descriptor of an uploaded document/image."""

    filename: str
    storage_key: str
    content_type: str

    def __post_init__(self) -> None:
        if not self.filename.strip() or not self.storage_key.strip():
            raise InvariantViolationException(
                "Attachment filename and storage key are required.",
                details=[{"field": "attachments", "issue": "Invalid descriptor."}],
            )


@dataclass(kw_only=True)
class NetworkPost(BaseEntity):
    """Portfolio update in the business social network (Research Module 2)."""

    tenant_id: uuid.UUID
    author_id: uuid.UUID
    title: str
    body: str
    visibility: PostVisibility = PostVisibility.TENANT
    commodity_tags: tuple[str, ...] = ()
    attachments: tuple[PostAttachment, ...] = ()

    def __post_init__(self) -> None:
        if not self.title.strip():
            raise InvariantViolationException(
                "Post title is required.",
                details=[{"field": "title", "issue": "Cannot be empty."}],
            )
        if not self.body.strip():
            raise InvariantViolationException(
                "Post body is required.",
                details=[{"field": "body", "issue": "Cannot be empty."}],
            )
        if not self.commodity_tags:
            raise InvariantViolationException(
                "At least one commodity tag is required.",
                details=[{"field": "commodity_tags", "issue": "Cannot be empty."}],
            )
        if len(self.commodity_tags) > MAX_TAGS:
            raise InvariantViolationException(
                f"At most {MAX_TAGS} commodity tags are allowed.",
                details=[{"field": "commodity_tags", "issue": "Too many tags."}],
            )
        if len(self.attachments) > MAX_ATTACHMENTS:
            raise InvariantViolationException(
                f"At most {MAX_ATTACHMENTS} attachments are allowed.",
                details=[{"field": "attachments", "issue": "Too many attachments."}],
            )

    @property
    def is_network_visible(self) -> bool:
        return self.visibility is PostVisibility.NETWORK

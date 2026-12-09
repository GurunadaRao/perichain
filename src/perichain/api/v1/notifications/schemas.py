from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class NotificationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    kind: str = Field(description="CONTRACT or SHIPMENT: which event log it came from")
    action: str
    contract_id: uuid.UUID | None
    shipment_id: uuid.UUID | None
    actor_role: str = Field(description="BUYER, SELLER, CARRIER or PLATFORM")
    actor_name: str | None
    text: str
    occurred_at: datetime
    unread: bool


class UnreadCountResponse(BaseModel):
    unread: int


class PendingResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    kind: str = Field(
        description="ANSWER_OFFER, ANSWER_COUNTER, APPROVE_AMENDMENT, INSPECT_DELIVERY, "
        "SHIPMENT_ASSIGNED or CONFIRM_PAYMENT"
    )
    contract_id: uuid.UUID | None
    shipment_id: uuid.UUID | None
    text: str
    since: datetime
    deadline: datetime | None = Field(description="Set when the item lapses on its own (the inspection window)")

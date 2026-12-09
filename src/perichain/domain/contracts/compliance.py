from __future__ import annotations

import math
import uuid
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal

from perichain.domain.contracts.terms import ContractTerms

PROOF = "PROOF"  # the buyer recorded what arrived
SILENCE = "SILENCE"  # the inspection window passed; the contracted quantity counts as received
UNDELIVERED = "UNDELIVERED"  # closed with nothing delivered, so nothing is owed
NOT_MEASURED = "NOT_MEASURED"  # temperature readings arrive with the cold-chain phase

_CENT = Decimal("0.01")


@dataclass(frozen=True, slots=True)
class ComplianceReport:
    """What was delivered against what was agreed, and the amount owed. No money moves here."""

    contract_id: uuid.UUID
    basis: str
    delay_hours: int
    contracted_kg: Decimal
    received_kg: Decimal
    contracted_grade: str
    received_grade: str | None
    grade_matches: bool | None  # None when no grade was recorded
    temperature_status: str
    currency: str
    gross: Decimal  # received kg x price
    penalty: Decimal  # late hours x the per-hour rate, never more than gross
    amount_due: Decimal
    created_at: datetime | None = None


def late_hours(terms: ContractTerms, delivered_at: datetime | None) -> int:
    """Whole hours past the end of the delivery window; a part hour counts as a full one."""
    if delivered_at is None or delivered_at <= terms.delivery_window_end:
        return 0
    return math.ceil((delivered_at - terms.delivery_window_end).total_seconds() / 3600)


def evaluate(
    contract_id: uuid.UUID,
    terms: ContractTerms,
    *,
    delivered_at: datetime | None,
    received_kg: float | None,
    received_grade: str | None,
    proved: bool,
) -> ComplianceReport:
    """``received_kg`` is None when the buyer recorded nothing."""
    if proved and received_kg is not None:
        basis, received = PROOF, Decimal(str(received_kg))
    elif delivered_at is not None:
        basis, received = SILENCE, terms.quantity_kg
    else:
        basis, received = UNDELIVERED, Decimal(0)
    hours = late_hours(terms, delivered_at)
    gross = (received * terms.price_per_kg.amount).quantize(_CENT, ROUND_HALF_UP)
    penalty = min(gross, (hours * terms.penalty_per_hour_delay.amount).quantize(_CENT, ROUND_HALF_UP))
    grade = received_grade.strip() if received_grade and received_grade.strip() else None
    return ComplianceReport(
        contract_id=contract_id,
        basis=basis,
        delay_hours=hours,
        contracted_kg=terms.quantity_kg,
        received_kg=received,
        contracted_grade=terms.quality_grade,
        received_grade=grade,
        grade_matches=None if grade is None else grade.casefold() == terms.quality_grade.strip().casefold(),
        temperature_status=NOT_MEASURED,
        currency=terms.price_per_kg.currency,
        gross=gross,
        penalty=penalty,
        amount_due=gross - penalty,
    )

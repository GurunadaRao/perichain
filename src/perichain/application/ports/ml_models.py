from __future__ import annotations

import uuid
from typing import Protocol

from perichain.domain.risk.shelf_life import SpoilageRiskScore


class ISpoilageRiskModel(Protocol):
    """Port for machine learning and kinetic spoilage-risk estimation."""

    async def predict_risk(
        self,
        shipment_id: uuid.UUID,
        commodity: str,
        baseline_shelf_life_days: float,
        actual_avg_temp_c: float,
        cumulative_excursion_hours: float,
        transit_duration_hours: float,
    ) -> SpoilageRiskScore:
        """Infers spoilage probability, category, and remaining shelf life."""
        ...


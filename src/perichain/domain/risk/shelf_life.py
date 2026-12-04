from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass(frozen=True)
class SpoilageRiskScore:
    """Calculated risk metrics and shelf life degradation."""

    probability: float  # 0.0 to 1.0
    risk_category: str  # LOW, MEDIUM, HIGH, CRITICAL
    remaining_shelf_life_days: float
    confidence: float
    explanation: str


class KineticShelfLifeCalculator:
    """Biological kinetic decay calculator using the Q10 temperature coefficient model.

    The rate of quality loss increases exponentially when temperature rises above optimal storage.
    Formula: k(T) = k_ref * Q10 ^ ((T - T_ref) / 10)
    """

    DEFAULT_Q10 = 2.5

    @classmethod
    def estimate_remaining_shelf_life(
        cls,
        baseline_shelf_life_days: float,
        reference_temp_c: float,
        actual_avg_temp_c: float,
        elapsed_transit_hours: float,
        q10: float = DEFAULT_Q10,
    ) -> float:
        """Estimates remaining days of shelf-life given actual storage/transit temperatures."""
        delta_t = max(0.0, actual_avg_temp_c - reference_temp_c)
        acceleration_factor = math.pow(q10, delta_t / 10.0)

        effective_consumed_days = (elapsed_transit_hours / 24.0) * acceleration_factor
        remaining_days = max(0.0, baseline_shelf_life_days - effective_consumed_days)
        return round(remaining_days, 2)

    @classmethod
    def compute_risk_score(
        cls,
        baseline_shelf_life_days: float,
        remaining_shelf_life_days: float,
        excursion_duration_hours: float,
    ) -> SpoilageRiskScore:
        """Calculates categorical spoilage risk based on shelf-life exhaustion and excursion length."""
        fraction_remaining = remaining_shelf_life_days / max(0.1, baseline_shelf_life_days)

        # Baseline loss probability
        loss_prob = 1.0 - fraction_remaining
        if excursion_duration_hours > 0:
            loss_prob += min(0.4, excursion_duration_hours * 0.05)
        loss_prob = max(0.0, min(1.0, loss_prob))

        if loss_prob >= 0.85:
            category = "CRITICAL"
            explanation = "Severe shelf-life depletion and prolonged excursion detected."
        elif loss_prob >= 0.60:
            category = "HIGH"
            explanation = "Elevated risk of spoilage before scheduled retail delivery."
        elif loss_prob >= 0.30:
            category = "MEDIUM"
            explanation = "Moderate temperature excursion observed; quality buffer reduced."
        else:
            category = "LOW"
            explanation = "Cold-chain conditions optimal; shelf-life decay within safe tolerances."

        return SpoilageRiskScore(
            probability=round(loss_prob, 3),
            risk_category=category,
            remaining_shelf_life_days=remaining_shelf_life_days,
            confidence=0.92,
            explanation=explanation,
        )


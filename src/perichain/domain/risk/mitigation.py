from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class MitigationActionType(str, Enum):
    EXPEDITE_DELIVERY = "EXPEDITE_DELIVERY"
    REROUTE_CLOSER_BUYER = "REROUTE_CLOSER_BUYER"
    PRIORITIZE_INSPECTION = "PRIORITIZE_INSPECTION"
    DISCOUNT_SALE = "DISCOUNT_SALE"
    DIVERT_TO_PROCESSING = "DIVERT_TO_PROCESSING"
    DONATE = "DONATE"
    MAINTAIN_ROUTE = "MAINTAIN_ROUTE"


@dataclass(frozen=True)
class MitigationRecommendation:
    """Actionable intervention recommendation to avoid waste."""

    action: MitigationActionType
    rationale: str
    requires_human_approval: bool
    estimated_waste_cost_avoided_pct: float


class MitigationEngine:
    """Deterministic recommendation engine mapping risk severity to intervention protocols."""

    @staticmethod
    def recommend(risk_category: str, remaining_shelf_life_days: float) -> list[MitigationRecommendation]:
        recommendations: list[MitigationRecommendation] = []

        if risk_category == "CRITICAL":
            recommendations.append(
                MitigationRecommendation(
                    action=MitigationActionType.DIVERT_TO_PROCESSING,
                    rationale="Quality will degrade below grade threshold before retail; immediate diversion to food processor preserves commercial value.",
                    requires_human_approval=True,
                    estimated_waste_cost_avoided_pct=65.0,
                )
            )
            recommendations.append(
                MitigationRecommendation(
                    action=MitigationActionType.EXPEDITE_DELIVERY,
                    rationale="Express transit to immediate consumer channel or local cold-storage hub.",
                    requires_human_approval=True,
                    estimated_waste_cost_avoided_pct=40.0,
                )
            )
        elif risk_category == "HIGH":
            recommendations.append(
                MitigationRecommendation(
                    action=MitigationActionType.PRIORITIZE_INSPECTION,
                    rationale="Pre-alert receiving warehouse quality inspectors to prioritize immediate unloading into blast coolers.",
                    requires_human_approval=False,
                    estimated_waste_cost_avoided_pct=30.0,
                )
            )
            recommendations.append(
                MitigationRecommendation(
                    action=MitigationActionType.DISCOUNT_SALE,
                    rationale="Apply dynamic discount to accelerate turnover upon arrival.",
                    requires_human_approval=True,
                    estimated_waste_cost_avoided_pct=50.0,
                )
            )
        else:
            recommendations.append(
                MitigationRecommendation(
                    action=MitigationActionType.MAINTAIN_ROUTE,
                    rationale="Shipment is within safe operational tolerances.",
                    requires_human_approval=False,
                    estimated_waste_cost_avoided_pct=0.0,
                )
            )

        return recommendations


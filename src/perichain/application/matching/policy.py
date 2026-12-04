from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from perichain.domain.catalog.matching import MatchingWeights
from perichain.domain.common.exceptions import InvariantViolationException


@dataclass(frozen=True, slots=True)
class MatchingPolicy:
    """Application-owned policy; never a SQL constant or an API-layer value."""

    default_weights: MatchingWeights = field(default_factory=lambda: MatchingWeights(0.50, 0.25, 0.25))
    category_weights: Mapping[str, MatchingWeights] = field(default_factory=dict)
    default_max_distance_km: float = 100.0
    max_results: int = 50

    def __post_init__(self) -> None:
        if self.default_max_distance_km <= 0:
            raise InvariantViolationException(
                "Default search radius must be positive.",
                details=[{"field": "max_distance_km", "issue": "Invalid radius."}],
            )
        if not 1 <= self.max_results <= 100:
            raise InvariantViolationException(
                "Maximum result count must be between 1 and 100.",
                details=[{"field": "limit", "issue": "Invalid limit."}],
            )

    def weights_for(self, category: str) -> MatchingWeights:
        key = category.strip().upper()
        if key in self.category_weights:
            return self.category_weights[key]
        if not key:
            return self.default_weights
        return MatchingWeights.for_commodity(category)

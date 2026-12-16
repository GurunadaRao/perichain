from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from perichain.domain.common.exceptions import InvariantViolationException
from perichain.domain.common.value_objects import GeoCoordinates

#: Research equations 1-5 use Earth's mean radius in kilometres.
EARTH_RADIUS_KM = 6371.0

#: Commodity profiles from the action plan: short-shelf-life produce is heavily
#: proximity weighted, while durable grain/pulses tolerate longer distances.
_PROFILE_WEIGHTS: Mapping[str, tuple[float, float, float]] = {
    "PERISHABLE": (0.60, 0.20, 0.20),
    "BERRY": (0.60, 0.20, 0.20),
    "BERRIES": (0.60, 0.20, 0.20),
    "STRAWBERRY": (0.60, 0.20, 0.20),
    "GRAIN": (0.30, 0.35, 0.35),
    "PULSE": (0.30, 0.35, 0.35),
    "PULSES": (0.30, 0.35, 0.35),
    "CEREAL": (0.30, 0.35, 0.35),
}
_DEFAULT_WEIGHTS = (0.50, 0.25, 0.25)
_WEIGHT_TOLERANCE = 1e-9

#: Listable products. A capability/interest vector is one-hot over this tuple, so a
#: request's ``interest_vector`` must have ``len(PRODUCT_CATEGORIES)`` entries.
PRODUCT_CATEGORIES: tuple[str, ...] = ("STRAWBERRY", "GRAIN", "PULSE", "VEGETABLE", "FRUIT", "DAIRY")


def category_vector(category: str) -> tuple[float, ...]:
    key = category.strip().upper()
    return tuple(1.0 if name == key else 0.0 for name in PRODUCT_CATEGORIES)


def _validate_non_negative(name: str, value: float) -> None:
    if not math.isfinite(value) or value < 0:
        raise InvariantViolationException(
            f"{name} must be a finite non-negative number.",
            details=[{"field": name, "issue": "Invalid numeric value."}],
        )


def haversine_km(origin: GeoCoordinates, destination: GeoCoordinates) -> float:
    """Great-circle distance in kilometres (research equation 1).

    The canonical implementation lives on the shared value object; this named
    domain function keeps the research terminology available to callers.
    """
    return origin.distance_to_km(destination)


def proximity_score(distance_km: float) -> float:
    """S_geo = 1 / (d + 1); equals 1.0 when coordinates coincide."""
    _validate_non_negative("distance_km", distance_km)
    return 1.0 / (distance_km + 1.0)


def jurisdiction_score(origin_country: str, candidate_country: str) -> float:
    """S_nat = 1 for the same two-letter jurisdiction, else 0 (equation 2)."""
    left = origin_country.strip().upper()
    right = candidate_country.strip().upper()
    if len(left) != 2 or len(right) != 2:
        raise InvariantViolationException(
            "Country codes must be 2-letter ISO codes.",
            details=[{"field": "country", "issue": "Invalid country code."}],
        )
    return 1.0 if left == right else 0.0


def cosine_similarity(left: Sequence[float], right: Sequence[float]) -> float:
    """S_int: cosine similarity between requirement and capability vectors."""
    if not left or not right:
        raise InvariantViolationException(
            "Similarity vectors cannot be empty.",
            details=[{"field": "interest_vector", "issue": "At least one dimension is required."}],
        )
    if len(left) != len(right):
        raise InvariantViolationException(
            "Similarity vectors must have the same dimension.",
            details=[{"field": "interest_vector", "issue": "Vector dimensions do not match."}],
        )
    if not all(math.isfinite(value) for value in (*left, *right)):
        raise InvariantViolationException(
            "Similarity vectors must contain finite numbers.",
            details=[{"field": "interest_vector", "issue": "Non-finite value detected."}],
        )

    dot = sum(a * b for a, b in zip(left, right, strict=True))
    left_norm = math.sqrt(sum(value * value for value in left))
    right_norm = math.sqrt(sum(value * value for value in right))
    if left_norm == 0.0 or right_norm == 0.0:
        raise InvariantViolationException(
            "Similarity vectors cannot have zero magnitude.",
            details=[{"field": "interest_vector", "issue": "Vector magnitude is zero."}],
        )
    # Guard against floating point drift outside the mathematical range.
    return max(-1.0, min(1.0, dot / (left_norm * right_norm)))


@dataclass(frozen=True, slots=True)
class MatchingWeights:
    """The w_geo, w_nat and w_int weights of research equation 4."""

    geo: float
    nat: float
    intent: float

    def __post_init__(self) -> None:
        for name in ("geo", "nat", "intent"):
            _validate_non_negative(name, getattr(self, name))
        if abs(self.geo + self.nat + self.intent - 1.0) > _WEIGHT_TOLERANCE:
            raise InvariantViolationException(
                "Matching weights must sum to 1.0.",
                details=[{"field": "weights", "issue": "Weights do not sum to 1.0."}],
            )

    @classmethod
    def for_commodity(cls, category: str) -> MatchingWeights:
        """Returns the parameterized profile for a product category."""
        key = category.strip().upper()
        geo, nat, intent = _PROFILE_WEIGHTS.get(key, _DEFAULT_WEIGHTS)
        return cls(geo=geo, nat=nat, intent=intent)


@dataclass(frozen=True, slots=True)
class ScoreBreakdown:
    """Transparent components of a match decision (FR-MAT-004)."""

    distance_km: float
    s_geo: float
    s_nat: float
    s_int: float
    s_total: float


def score_match(
    *,
    origin: GeoCoordinates,
    candidate_coordinates: GeoCoordinates,
    origin_country: str,
    candidate_country: str,
    interest_vector: Sequence[float],
    capability_vector: Sequence[float],
    weights: MatchingWeights,
) -> ScoreBreakdown:
    """Computes all four research scores in one deterministic pure function."""
    distance = haversine_km(origin, candidate_coordinates)
    s_geo = proximity_score(distance)
    s_nat = jurisdiction_score(origin_country, candidate_country)
    s_int = cosine_similarity(interest_vector, capability_vector)
    s_total = weights.geo * s_geo + weights.nat * s_nat + weights.intent * s_int
    return ScoreBreakdown(
        distance_km=distance,
        s_geo=s_geo,
        s_nat=s_nat,
        s_int=s_int,
        s_total=s_total,
    )

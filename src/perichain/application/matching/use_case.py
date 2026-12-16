from __future__ import annotations

import math
import uuid

from perichain.application.matching.dto import (
    CandidateMatch,
    MatchDemandCommand,
    MatchDemandResult,
)
from perichain.application.matching.policy import MatchingPolicy
from perichain.application.ports.matching import (
    CounterpartySearchCriteria,
    ICounterpartySearchPort,
)
from perichain.domain.catalog.matching import MatchingWeights, ScoreBreakdown, score_match
from perichain.domain.catalog.models import MATCHABLE_VERIFICATION_STATUSES
from perichain.domain.common.exceptions import InvariantViolationException
from perichain.domain.common.value_objects import GeoCoordinates


def _validate_command(command: MatchDemandCommand, policy: MatchingPolicy) -> None:
    if not command.product_category.strip():
        raise InvariantViolationException(
            "Product category is required.",
            details=[{"field": "product_category", "issue": "Category cannot be empty."}],
        )
    if not math.isfinite(command.quantity_kg) or command.quantity_kg <= 0:
        raise InvariantViolationException(
            "Quantity must be a finite positive number.",
            details=[{"field": "quantity_kg", "issue": "Invalid quantity."}],
        )
    if not command.interest_vector:
        raise InvariantViolationException(
            "Interest vector is required.",
            details=[{"field": "interest_vector", "issue": "At least one dimension is required."}],
        )
    if not all(math.isfinite(value) for value in command.interest_vector):
        raise InvariantViolationException(
            "Interest vector must contain finite numbers.",
            details=[{"field": "interest_vector", "issue": "Non-finite value detected."}],
        )
    if math.sqrt(sum(value * value for value in command.interest_vector)) == 0.0:
        raise InvariantViolationException(
            "Interest vector cannot have zero magnitude.",
            details=[{"field": "interest_vector", "issue": "Vector magnitude is zero."}],
        )
    if command.max_distance_km is not None and (
        not math.isfinite(command.max_distance_km) or command.max_distance_km <= 0
    ):
        raise InvariantViolationException(
            "Search radius must be a finite positive number.",
            details=[{"field": "max_distance_km", "issue": "Invalid radius."}],
        )
    if command.limit is not None and not 1 <= command.limit <= policy.max_results:
        raise InvariantViolationException(
            f"Limit must be between 1 and {policy.max_results}.",
            details=[{"field": "limit", "issue": "Invalid limit."}],
        )


def _factors(
    breakdown: ScoreBreakdown, weights: MatchingWeights, candidate_country: str, origin_country: str
) -> tuple[str, ...]:
    return (
        f"distance_km={breakdown.distance_km:.2f}",
        f"same_jurisdiction={'yes' if breakdown.s_nat == 1.0 else 'no'}",
        f"affinity={breakdown.s_int:.3f}",
        f"weights=geo:{weights.geo:.2f}/nat:{weights.nat:.2f}/int:{weights.intent:.2f}",
        f"jurisdiction={origin_country.strip().upper()}->{candidate_country.strip().upper()}",
    )


class MatchDemandUseCase:
    """Scores and ranks verified counterparties for one buyer demand."""

    def __init__(self, *, search: ICounterpartySearchPort, policy: MatchingPolicy) -> None:
        self._search = search
        self._policy = policy

    async def execute(self, *, tenant_id: uuid.UUID, command: MatchDemandCommand) -> MatchDemandResult:
        _validate_command(command, self._policy)
        origin = GeoCoordinates(latitude=command.latitude, longitude=command.longitude)
        category = command.product_category.strip().upper()
        radius = command.max_distance_km or self._policy.default_max_distance_km
        limit = command.limit or self._policy.max_results
        weights = self._policy.weights_for(category)

        criteria = CounterpartySearchCriteria(
            requesting_tenant_id=tenant_id,
            origin=origin,
            product_category=category,
            country=command.country.strip().upper(),
            max_distance_km=radius,
        )
        candidates = await self._search.search(criteria)

        matches: list[CandidateMatch] = []
        for candidate in candidates:
            # Defense in depth: adapters enforce these filters, but the use case
            # never trusts an adapter to have done so.
            if candidate.verification_status not in MATCHABLE_VERIFICATION_STATUSES:
                continue
            if candidate.product_category.strip().upper() != category:
                continue
            # A hold takes the full quantity from one listing, so a short seller cannot fill it.
            if candidate.available_kg < command.quantity_kg or len(candidate.capability_vector) != len(
                command.interest_vector
            ):
                continue

            breakdown = score_match(
                origin=origin,
                candidate_coordinates=candidate.coordinates,
                origin_country=command.country,
                candidate_country=candidate.country,
                interest_vector=command.interest_vector,
                capability_vector=candidate.capability_vector,
                weights=weights,
            )
            if breakdown.distance_km > radius:
                continue

            matches.append(
                CandidateMatch(
                    profile_id=candidate.profile_id,
                    legal_name=candidate.legal_name,
                    country=candidate.country.strip().upper(),
                    verification_status=candidate.verification_status,
                    available_kg=candidate.available_kg,
                    distance_km=breakdown.distance_km,
                    s_geo=breakdown.s_geo,
                    s_nat=breakdown.s_nat,
                    s_int=breakdown.s_int,
                    s_total=breakdown.s_total,
                    factors=_factors(breakdown, weights, candidate.country, command.country),
                )
            )

        # Deterministic ordering: score descending, then stable UUID tie-break.
        matches.sort(key=lambda item: (-item.s_total, str(item.profile_id)))
        return MatchDemandResult(
            tenant_id=tenant_id,
            product_category=category,
            evaluated_count=len(matches),
            items=tuple(matches[:limit]),
        )

"""Phase 2 research equations 1-5: pure math, no infrastructure."""

from __future__ import annotations

import pytest

from perichain.domain.catalog.matching import (
    MatchingWeights,
    cosine_similarity,
    haversine_km,
    jurisdiction_score,
    proximity_score,
    score_match,
)
from perichain.domain.common.exceptions import InvariantViolationException
from perichain.domain.common.value_objects import GeoCoordinates

BHIMAVARAM = GeoCoordinates(latitude=16.5388, longitude=81.7411)
HYDERABAD = GeoCoordinates(latitude=17.3850, longitude=78.4867)


def test_haversine_bhimavaram_to_hyderabad() -> None:
    assert haversine_km(BHIMAVARAM, HYDERABAD) == pytest.approx(358.6846, abs=0.01)


def test_haversine_is_symmetric() -> None:
    assert haversine_km(BHIMAVARAM, HYDERABAD) == pytest.approx(
        haversine_km(HYDERABAD, BHIMAVARAM), abs=1e-9
    )


def test_coincident_coordinates_produce_maximum_proximity() -> None:
    assert haversine_km(BHIMAVARAM, BHIMAVARAM) == 0.0
    assert proximity_score(0.0) == 1.0


def test_proximity_decreases_with_distance() -> None:
    assert proximity_score(1.0) == pytest.approx(0.5)
    assert proximity_score(10.0) < proximity_score(1.0)
    with pytest.raises(InvariantViolationException):
        proximity_score(-1.0)


def test_cosine_similarity_boundaries() -> None:
    assert cosine_similarity((1.0, 0.0), (1.0, 0.0)) == pytest.approx(1.0)
    assert cosine_similarity((1.0, 0.0), (0.0, 1.0)) == pytest.approx(0.0)
    assert cosine_similarity((1.0, 0.0), (-1.0, 0.0)) == pytest.approx(-1.0)


def test_cosine_similarity_rejects_invalid_vectors() -> None:
    with pytest.raises(InvariantViolationException):
        cosine_similarity((), (1.0,))
    with pytest.raises(InvariantViolationException):
        cosine_similarity((1.0,), (1.0, 2.0))
    with pytest.raises(InvariantViolationException):
        cosine_similarity((0.0, 0.0), (1.0, 1.0))


def test_jurisdiction_score_is_binary_and_case_insensitive() -> None:
    assert jurisdiction_score("in", "IN") == 1.0
    assert jurisdiction_score("IN", "US") == 0.0
    with pytest.raises(InvariantViolationException):
        jurisdiction_score("IND", "IN")


def test_weights_must_be_finite_non_negative_and_normalized() -> None:
    assert MatchingWeights(0.6, 0.2, 0.2).geo == 0.6
    with pytest.raises(InvariantViolationException):
        MatchingWeights(0.6, 0.3, 0.2)
    with pytest.raises(InvariantViolationException):
        MatchingWeights(-0.1, 0.6, 0.5)


def test_commodity_profiles_match_action_plan() -> None:
    assert MatchingWeights.for_commodity("strawberry") == MatchingWeights(0.60, 0.20, 0.20)
    assert MatchingWeights.for_commodity("GRAIN") == MatchingWeights(0.30, 0.35, 0.35)
    assert MatchingWeights.for_commodity("unknown") == MatchingWeights(0.50, 0.25, 0.25)


def test_composite_score_exposes_all_four_research_values() -> None:
    breakdown = score_match(
        origin=BHIMAVARAM,
        candidate_coordinates=HYDERABAD,
        origin_country="IN",
        candidate_country="IN",
        interest_vector=(1.0, 0.0),
        capability_vector=(1.0, 0.0),
        weights=MatchingWeights(0.60, 0.20, 0.20),
    )
    assert breakdown.distance_km == pytest.approx(358.6846, abs=0.01)
    assert breakdown.s_geo == pytest.approx(1.0 / (358.6846 + 1.0), abs=1e-6)
    assert breakdown.s_nat == 1.0
    assert breakdown.s_int == pytest.approx(1.0)
    assert breakdown.s_total == pytest.approx(
        0.60 * breakdown.s_geo + 0.20 * breakdown.s_nat + 0.20 * breakdown.s_int
    )

from perichain.domain.risk.mitigation import MitigationActionType, MitigationEngine
from perichain.domain.risk.shelf_life import KineticShelfLifeCalculator


def test_kinetic_decay_normal_conditions():
    # 10 days baseline at 4°C, kept at 4°C for 24 hours
    remaining = KineticShelfLifeCalculator.estimate_remaining_shelf_life(
        baseline_shelf_life_days=10.0,
        reference_temp_c=4.0,
        actual_avg_temp_c=4.0,
        elapsed_transit_hours=24.0,
    )
    # Exactly 1 day consumed -> 9.0 days remaining
    assert remaining == 9.0


def test_kinetic_decay_accelerated_by_temperature():
    # 10 days baseline at 4°C, exposed to 14°C (10°C delta -> Q10 = 2.5x acceleration) for 24 hours
    remaining = KineticShelfLifeCalculator.estimate_remaining_shelf_life(
        baseline_shelf_life_days=10.0,
        reference_temp_c=4.0,
        actual_avg_temp_c=14.0,
        elapsed_transit_hours=24.0,
    )
    # Consumes 2.5 effective days in 24 hours -> 7.5 days remaining
    assert remaining == 7.5


def test_critical_risk_scoring_and_recommendation():
    # Severely depleted shelf-life with 5 hours excursion
    score = KineticShelfLifeCalculator.compute_risk_score(
        baseline_shelf_life_days=10.0,
        remaining_shelf_life_days=1.0,
        excursion_duration_hours=5.0,
    )
    assert score.risk_category == "CRITICAL"
    assert score.probability >= 0.85

    recommendations = MitigationEngine.recommend(
        risk_category=score.risk_category,
        remaining_shelf_life_days=score.remaining_shelf_life_days,
    )
    assert len(recommendations) > 0
    actions = [r.action for r in recommendations]
    assert MitigationActionType.DIVERT_TO_PROCESSING in actions


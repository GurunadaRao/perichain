"""Phase 0: the RLS statement helpers (pure SQL text; no database needed)."""

from __future__ import annotations

import pytest

from perichain.infrastructure.database.rls import (
    BUSINESS_RLS_STATEMENTS,
    CONTRACTS_RLS_STATEMENTS,
    LISTINGS_RLS_STATEMENTS,
    MATCHING_RLS_STATEMENTS,
    ONBOARDING_RLS_STATEMENTS,
    RLS_STATEMENTS,
    apply_rls_policies,
    participant_policy_statements,
)


class _RecordingSession:
    def __init__(self) -> None:
        self.statements: list[str] = []

    async def execute(self, statement: object) -> None:
        self.statements.append(str(statement))


@pytest.mark.asyncio
async def test_apply_rls_policies_covers_identity_and_matching_tables() -> None:
    """Regression: the helper once looped over RLS_STATEMENTS only."""
    session = _RecordingSession()
    await apply_rls_policies(session)  # type: ignore[arg-type]
    assert session.statements == [
        *RLS_STATEMENTS,
        *MATCHING_RLS_STATEMENTS,
        *ONBOARDING_RLS_STATEMENTS,
        *BUSINESS_RLS_STATEMENTS,
        *LISTINGS_RLS_STATEMENTS,
        *CONTRACTS_RLS_STATEMENTS,
    ]
    assert any("match_candidates" in s for s in session.statements)
    assert any("registration_applications" in s for s in session.statements)


def test_participant_policy_requires_either_party_and_repeats_check_on_update() -> None:
    enable, force, select, update = participant_policy_statements("contracts")
    assert enable == "ALTER TABLE contracts ENABLE ROW LEVEL SECURITY"
    assert force == "ALTER TABLE contracts FORCE ROW LEVEL SECURITY"
    for statement in (select, update):
        assert "buyer_tenant_id" in statement and "seller_tenant_id" in statement
    assert "WITH CHECK" in update
    assert select.startswith("CREATE POLICY contracts_participant_select ON contracts FOR SELECT")

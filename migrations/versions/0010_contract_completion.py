"""counter-offers, amendments, compliance reports and settlement

Frozen DDL: never imports live models.

* ``contracts`` gains who sent the latest version and at most one pending amendment.
* ``contract_versions`` (still insert-only) records how each version came about.
* ``delivery_proofs`` gains the grade the buyer received.
* ``reservations``: a seller may now resize or re-point its own hold; the contract and the
  parties stay fixed.
* ``contract_compliance`` (one row per contract, insert-only) and ``contract_settlements``
  (one row per party, insert-only). Both parties read them; the platform reads and writes a
  compliance row only for a disputed contract.

Revision ID: 0010_contract_completion
Revises: 0009_shipments
Create Date: 2026-12-09
"""

from alembic import op

revision = "0010_contract_completion"
down_revision = "0009_shipments"
branch_labels = None
depends_on = None

_TENANT = "NULLIF(current_setting('app.tenant_id', true), '')::uuid"
_PLATFORM = "current_setting('app.scope', true) = 'platform'"
_PARTY = f"(buyer_tenant_id = {_TENANT} OR seller_tenant_id = {_TENANT})"
_PARENT_FK = (
    "FOREIGN KEY (contract_id, buyer_tenant_id, seller_tenant_id) "
    "REFERENCES contracts (id, buyer_tenant_id, seller_tenant_id)"
)
_DISPUTED_PARENT = (
    f"({_PLATFORM} AND EXISTS (SELECT 1 FROM contracts c "
    "WHERE c.id = contract_compliance.contract_id AND c.disputed_at IS NOT NULL))"
)
_OWN_SIDE = (
    f"((party = 'BUYER' AND buyer_tenant_id = {_TENANT}) OR (party = 'SELLER' AND seller_tenant_id = {_TENANT}))"
)

COLUMNS = (
    "ALTER TABLE contracts ADD COLUMN proposed_by VARCHAR(8), ADD COLUMN pending_terms JSONB, "
    "ADD COLUMN pending_by VARCHAR(8), ADD COLUMN pending_reason VARCHAR(256), "
    "ADD CONSTRAINT ck_contracts_proposed_by CHECK (proposed_by IN ('BUYER', 'SELLER')), "
    "ADD CONSTRAINT ck_contracts_pending_by CHECK (pending_by IN ('BUYER', 'SELLER'))",
    "ALTER TABLE contract_versions ADD COLUMN kind VARCHAR(16) NOT NULL DEFAULT 'INITIAL', "
    "ADD COLUMN proposed_by VARCHAR(8)",
    "ALTER TABLE delivery_proofs ADD COLUMN received_grade VARCHAR(32)",
)

TABLES = (
    f"""
    CREATE TABLE contract_compliance (
        contract_id UUID NOT NULL,
        buyer_tenant_id UUID NOT NULL,
        seller_tenant_id UUID NOT NULL,
        basis VARCHAR(16) NOT NULL,
        delay_hours INTEGER NOT NULL,
        contracted_kg NUMERIC(14, 3) NOT NULL,
        received_kg NUMERIC(14, 3) NOT NULL,
        contracted_grade VARCHAR(32) NOT NULL,
        received_grade VARCHAR(32),
        grade_matches BOOLEAN,
        temperature_status VARCHAR(16) NOT NULL,
        currency CHAR(3) NOT NULL,
        gross NUMERIC(16, 2) NOT NULL,
        penalty NUMERIC(16, 2) NOT NULL,
        amount_due NUMERIC(16, 2) NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
        PRIMARY KEY (contract_id),
        CONSTRAINT ck_contract_compliance_amounts CHECK (
            delay_hours >= 0 AND received_kg >= 0 AND penalty >= 0 AND amount_due = gross - penalty
        ),
        CONSTRAINT fk_contract_compliance_parent {_PARENT_FK}
    )
    """,
    f"""
    CREATE TABLE contract_settlements (
        contract_id UUID NOT NULL,
        party VARCHAR(8) NOT NULL,
        buyer_tenant_id UUID NOT NULL,
        seller_tenant_id UUID NOT NULL,
        confirmed_by_user_id UUID NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
        PRIMARY KEY (contract_id, party),
        CONSTRAINT ck_contract_settlements_party CHECK (party IN ('BUYER', 'SELLER')),
        CONSTRAINT fk_contract_settlements_parent {_PARENT_FK}
    )
    """,
)

_RESERVATION_GUARD = """
    CREATE OR REPLACE FUNCTION reservations_only_status_changes() RETURNS trigger AS $$
    BEGIN
        IF NEW.contract_id IS DISTINCT FROM OLD.contract_id
           OR NEW.buyer_tenant_id IS DISTINCT FROM OLD.buyer_tenant_id
           OR NEW.seller_tenant_id IS DISTINCT FROM OLD.seller_tenant_id THEN
            RAISE EXCEPTION 'a reservation''s contract and parties are immutable' USING ERRCODE = '23514';
        END IF;
        RETURN NEW;
    END;
    $$ LANGUAGE plpgsql
"""

_OLD_RESERVATION_GUARD = """
    CREATE OR REPLACE FUNCTION reservations_only_status_changes() RETURNS trigger AS $$
    BEGIN
        IF NEW.contract_id IS DISTINCT FROM OLD.contract_id
           OR NEW.listing_id IS DISTINCT FROM OLD.listing_id
           OR NEW.quantity_kg IS DISTINCT FROM OLD.quantity_kg
           OR NEW.buyer_tenant_id IS DISTINCT FROM OLD.buyer_tenant_id
           OR NEW.seller_tenant_id IS DISTINCT FROM OLD.seller_tenant_id THEN
            RAISE EXCEPTION 'only the status of a reservation can change' USING ERRCODE = '23514';
        END IF;
        RETURN NEW;
    END;
    $$ LANGUAGE plpgsql
"""

POLICIES = (
    *(
        f"ALTER TABLE {t} {mode} ROW LEVEL SECURITY"
        for t in ("contract_compliance", "contract_settlements")
        for mode in ("ENABLE", "FORCE")
    ),
    f"CREATE POLICY contract_compliance_party_select ON contract_compliance FOR SELECT USING {_PARTY}",
    f"CREATE POLICY contract_compliance_party_insert ON contract_compliance FOR INSERT WITH CHECK {_PARTY}",
    f"CREATE POLICY contract_compliance_platform_select ON contract_compliance FOR SELECT USING {_DISPUTED_PARENT}",
    f"CREATE POLICY contract_compliance_platform_insert ON contract_compliance FOR INSERT "
    f"WITH CHECK {_DISPUTED_PARENT}",
    f"CREATE POLICY contract_settlements_party_select ON contract_settlements FOR SELECT USING {_PARTY}",
    f"CREATE POLICY contract_settlements_own_insert ON contract_settlements FOR INSERT WITH CHECK {_OWN_SIDE}",
)


def upgrade() -> None:
    for statement in (*COLUMNS, *TABLES, _RESERVATION_GUARD, *POLICIES):
        op.execute(statement)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS contract_settlements")
    op.execute("DROP TABLE IF EXISTS contract_compliance")
    op.execute("ALTER TABLE delivery_proofs DROP COLUMN IF EXISTS received_grade")
    op.execute("ALTER TABLE contract_versions DROP COLUMN IF EXISTS kind, DROP COLUMN IF EXISTS proposed_by")
    op.execute(
        "ALTER TABLE contracts DROP COLUMN IF EXISTS proposed_by, DROP COLUMN IF EXISTS pending_terms, "
        "DROP COLUMN IF EXISTS pending_by, DROP COLUMN IF EXISTS pending_reason"
    )
    op.execute(_OLD_RESERVATION_GUARD)

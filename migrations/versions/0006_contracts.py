"""contracts between two tenants, their versions, reservations and event chain

Frozen DDL: never imports live models.

* ``contracts``: visible to and updatable by either party; insertable only by a verified
  business that is one of the parties and is the creator. A trigger makes the parties and
  the initiator immutable (without it a party could swap the other side for a third tenant).
* ``contract_versions`` and ``contract_events``: insert-only (no UPDATE/DELETE policy), each
  carrying the parent's party columns through a composite foreign key so a row can never
  belong to a pair other than its contract's.
* ``reservations``: written only by the seller; the buyer may only flip a reservation to
  RELEASED (so a buyer who cancels frees the stock without touching the seller's listing).

Revision ID: 0006_contracts
Revises: 0005_listings_match_policies
Create Date: 2026-12-06
"""

from alembic import op

revision = "0006_contracts"
down_revision = "0005_listings_match_policies"
branch_labels = None
depends_on = None

_TENANT = "NULLIF(current_setting('app.tenant_id', true), '')::uuid"
_PARTY = f"(buyer_tenant_id = {_TENANT} OR seller_tenant_id = {_TENANT})"
_VERIFIED_PROFILE = (
    f"EXISTS (SELECT 1 FROM business_profiles bp WHERE bp.tenant_id = {_TENANT} AND bp.status = 'VERIFIED')"
)
_PARENT_FK = (
    "FOREIGN KEY (contract_id, buyer_tenant_id, seller_tenant_id) "
    "REFERENCES contracts (id, buyer_tenant_id, seller_tenant_id)"
)

TABLES = (
    """
    CREATE TABLE contracts (
        id UUID NOT NULL,
        buyer_tenant_id UUID NOT NULL,
        seller_tenant_id UUID NOT NULL,
        creator_tenant_id UUID NOT NULL,
        initiated_by VARCHAR(8) NOT NULL,
        created_by_user_id UUID NOT NULL,
        buyer_name VARCHAR(255) NOT NULL,
        seller_name VARCHAR(255) NOT NULL,
        state VARCHAR(32) NOT NULL,
        current_version INTEGER NOT NULL,
        terms JSONB NOT NULL,
        locked_listing_id UUID,
        locked_at TIMESTAMP WITH TIME ZONE,
        created_at TIMESTAMP WITH TIME ZONE NOT NULL,
        updated_at TIMESTAMP WITH TIME ZONE NOT NULL,
        PRIMARY KEY (id),
        CONSTRAINT uq_contracts_id_parties UNIQUE (id, buyer_tenant_id, seller_tenant_id),
        CONSTRAINT ck_contracts_distinct_parties CHECK (buyer_tenant_id <> seller_tenant_id),
        CONSTRAINT ck_contracts_creator_is_party
            CHECK (creator_tenant_id IN (buyer_tenant_id, seller_tenant_id)),
        CONSTRAINT ck_contracts_initiated_by CHECK (initiated_by IN ('BUYER', 'SELLER')),
        CONSTRAINT fk_contracts_buyer_tenant_id FOREIGN KEY (buyer_tenant_id) REFERENCES tenants (id),
        CONSTRAINT fk_contracts_seller_tenant_id FOREIGN KEY (seller_tenant_id) REFERENCES tenants (id),
        CONSTRAINT fk_contracts_locked_listing_id FOREIGN KEY (locked_listing_id) REFERENCES listings (id)
    )
    """,
    "CREATE INDEX ix_contracts_buyer_tenant_id ON contracts (buyer_tenant_id)",
    "CREATE INDEX ix_contracts_seller_tenant_id ON contracts (seller_tenant_id)",
    f"""
    CREATE TABLE contract_versions (
        id UUID NOT NULL,
        contract_id UUID NOT NULL,
        buyer_tenant_id UUID NOT NULL,
        seller_tenant_id UUID NOT NULL,
        version_number INTEGER NOT NULL,
        terms JSONB NOT NULL,
        created_by_user_id UUID NOT NULL,
        change_reason VARCHAR(256) NOT NULL,
        status VARCHAR(16) NOT NULL,
        approved_by_user_id UUID,
        created_at TIMESTAMP WITH TIME ZONE NOT NULL,
        updated_at TIMESTAMP WITH TIME ZONE NOT NULL,
        PRIMARY KEY (id),
        CONSTRAINT uq_contract_versions_number UNIQUE (contract_id, version_number),
        CONSTRAINT fk_contract_versions_parent {_PARENT_FK}
    )
    """,
    f"""
    CREATE TABLE reservations (
        id UUID NOT NULL,
        contract_id UUID NOT NULL,
        listing_id UUID NOT NULL,
        buyer_tenant_id UUID NOT NULL,
        seller_tenant_id UUID NOT NULL,
        quantity_kg NUMERIC(14, 3) NOT NULL,
        status VARCHAR(16) NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE NOT NULL,
        updated_at TIMESTAMP WITH TIME ZONE NOT NULL,
        PRIMARY KEY (id),
        CONSTRAINT uq_reservations_contract UNIQUE (contract_id),
        CONSTRAINT ck_reservations_quantity CHECK (quantity_kg > 0),
        CONSTRAINT ck_reservations_status CHECK (status IN ('ACTIVE', 'RELEASED')),
        CONSTRAINT fk_reservations_listing_id FOREIGN KEY (listing_id) REFERENCES listings (id),
        CONSTRAINT fk_reservations_parent {_PARENT_FK}
    )
    """,
    "CREATE INDEX ix_reservations_listing_id ON reservations (listing_id)",
    f"""
    CREATE TABLE contract_events (
        id UUID NOT NULL,
        contract_id UUID NOT NULL,
        seq INTEGER NOT NULL,
        prev_hash VARCHAR(64) NOT NULL,
        hash VARCHAR(64) NOT NULL,
        actor_tenant_id UUID NOT NULL,
        actor_user_id UUID NOT NULL,
        action VARCHAR(32) NOT NULL,
        payload JSONB NOT NULL,
        occurred_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
        buyer_tenant_id UUID NOT NULL,
        seller_tenant_id UUID NOT NULL,
        PRIMARY KEY (id),
        CONSTRAINT uq_contract_events_seq UNIQUE (contract_id, seq),
        CONSTRAINT fk_contract_events_parent {_PARENT_FK}
    )
    """,
)

TRIGGERS = (
    """
    CREATE OR REPLACE FUNCTION contracts_parties_immutable() RETURNS trigger AS $$
    BEGIN
        IF NEW.buyer_tenant_id IS DISTINCT FROM OLD.buyer_tenant_id
           OR NEW.seller_tenant_id IS DISTINCT FROM OLD.seller_tenant_id
           OR NEW.creator_tenant_id IS DISTINCT FROM OLD.creator_tenant_id
           OR NEW.initiated_by IS DISTINCT FROM OLD.initiated_by THEN
            RAISE EXCEPTION 'contract parties are immutable' USING ERRCODE = '23514';
        END IF;
        RETURN NEW;
    END;
    $$ LANGUAGE plpgsql
    """,
    "CREATE TRIGGER trg_contracts_parties_immutable BEFORE UPDATE ON contracts "
    "FOR EACH ROW EXECUTE FUNCTION contracts_parties_immutable()",
    """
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
    """,
    "CREATE TRIGGER trg_reservations_only_status_changes BEFORE UPDATE ON reservations "
    "FOR EACH ROW EXECUTE FUNCTION reservations_only_status_changes()",
)

POLICIES = (
    *(
        f"ALTER TABLE {t} {mode} ROW LEVEL SECURITY"
        for t in ("contracts", "contract_versions", "reservations", "contract_events")
        for mode in ("ENABLE", "FORCE")
    ),
    # contracts
    f"CREATE POLICY contracts_participant_select ON contracts FOR SELECT USING {_PARTY}",
    f"CREATE POLICY contracts_participant_update ON contracts FOR UPDATE USING {_PARTY} WITH CHECK {_PARTY}",
    f"CREATE POLICY contracts_insert ON contracts FOR INSERT WITH CHECK "
    f"(creator_tenant_id = {_TENANT} AND {_PARTY} AND {_VERIFIED_PROFILE})",
    # contract_versions: insert-only
    f"CREATE POLICY contract_versions_participant_select ON contract_versions FOR SELECT USING {_PARTY}",
    f"CREATE POLICY contract_versions_insert ON contract_versions FOR INSERT WITH CHECK {_PARTY}",
    # contract_events: insert-only; the actor is the writer
    f"CREATE POLICY contract_events_participant_select ON contract_events FOR SELECT USING {_PARTY}",
    f"CREATE POLICY contract_events_insert ON contract_events FOR INSERT "
    f"WITH CHECK (actor_tenant_id = {_TENANT} AND {_PARTY})",
    # reservations: the seller writes; the buyer may only release
    f"CREATE POLICY reservations_participant_select ON reservations FOR SELECT USING {_PARTY}",
    f"CREATE POLICY reservations_insert ON reservations FOR INSERT WITH CHECK (seller_tenant_id = {_TENANT})",
    f"CREATE POLICY reservations_seller_update ON reservations FOR UPDATE "
    f"USING (seller_tenant_id = {_TENANT}) WITH CHECK (seller_tenant_id = {_TENANT})",
    f"CREATE POLICY reservations_buyer_release ON reservations FOR UPDATE "
    f"USING (buyer_tenant_id = {_TENANT}) WITH CHECK (buyer_tenant_id = {_TENANT} AND status = 'RELEASED')",
)


def upgrade() -> None:
    for statement in (*TABLES, *TRIGGERS, *POLICIES):
        op.execute(statement)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS contract_events")
    op.execute("DROP TABLE IF EXISTS reservations")
    op.execute("DROP TABLE IF EXISTS contract_versions")
    op.execute("DROP TABLE IF EXISTS contracts")
    op.execute("DROP FUNCTION IF EXISTS reservations_only_status_changes()")
    op.execute("DROP FUNCTION IF EXISTS contracts_parties_immutable()")

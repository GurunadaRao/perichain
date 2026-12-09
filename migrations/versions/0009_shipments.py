"""shipments, their event chain, delivery proofs and the public carrier directory

Frozen DDL: never imports live models.

* ``shipments``: visible to and updatable by buyer, seller and carrier; only the seller
  inserts. A trigger keeps the contract, parties and details fixed, and the carrier fixed
  once the goods are picked up.
* ``shipment_events`` and ``delivery_proofs``: insert-only. Whoever can see the shipment
  can read them; only the buyer writes a proof.
* The platform sees a shipment only when its contract was disputed.
* ``carrier_directory``: the public name and location of approved logistics providers.

Revision ID: 0009_shipments
Revises: 0008_profile_status_guard
Create Date: 2026-12-08
"""

from alembic import op

revision = "0009_shipments"
down_revision = "0008_profile_status_guard"
branch_labels = None
depends_on = None

_TENANT = "NULLIF(current_setting('app.tenant_id', true), '')::uuid"
_PLATFORM = "current_setting('app.scope', true) = 'platform'"


def _member(prefix: str) -> str:
    return (
        f"({prefix}buyer_tenant_id = {_TENANT} OR {prefix}seller_tenant_id = {_TENANT} "
        f"OR {prefix}carrier_tenant_id = {_TENANT})"
    )


_MEMBER = _member("")
_DISPUTED = (
    f"({_PLATFORM} AND EXISTS (SELECT 1 FROM contracts c "
    "WHERE c.id = shipments.contract_id AND c.disputed_at IS NOT NULL))"
)


def _visible_parent(table: str) -> str:
    return f"EXISTS (SELECT 1 FROM shipments s WHERE s.id = {table}.shipment_id AND {_member('s.')})"


def _disputed_parent(table: str) -> str:
    return (
        f"({_PLATFORM} AND EXISTS (SELECT 1 FROM shipments s JOIN contracts c ON c.id = s.contract_id "
        f"WHERE s.id = {table}.shipment_id AND c.disputed_at IS NOT NULL))"
    )


TABLES = (
    """
    CREATE TABLE shipments (
        id UUID NOT NULL,
        contract_id UUID NOT NULL,
        buyer_tenant_id UUID NOT NULL,
        seller_tenant_id UUID NOT NULL,
        carrier_tenant_id UUID,
        carrier_name VARCHAR(255),
        state VARCHAR(16) NOT NULL,
        resume_state VARCHAR(16),
        problem_by_tenant_id UUID,
        details JSONB NOT NULL,
        vehicle_number VARCHAR(32) NOT NULL,
        driver_name VARCHAR(128) NOT NULL,
        driver_phone VARCHAR(20) NOT NULL,
        planned_pickup_at TIMESTAMP WITH TIME ZONE NOT NULL,
        delivered_at TIMESTAMP WITH TIME ZONE,
        created_at TIMESTAMP WITH TIME ZONE NOT NULL,
        updated_at TIMESTAMP WITH TIME ZONE NOT NULL,
        PRIMARY KEY (id),
        CONSTRAINT uq_shipments_contract UNIQUE (contract_id),
        CONSTRAINT fk_shipments_parent FOREIGN KEY (contract_id, buyer_tenant_id, seller_tenant_id)
            REFERENCES contracts (id, buyer_tenant_id, seller_tenant_id),
        CONSTRAINT fk_shipments_carrier FOREIGN KEY (carrier_tenant_id) REFERENCES tenants (id)
    )
    """,
    "CREATE INDEX ix_shipments_buyer_tenant_id ON shipments (buyer_tenant_id)",
    "CREATE INDEX ix_shipments_seller_tenant_id ON shipments (seller_tenant_id)",
    "CREATE INDEX ix_shipments_carrier_tenant_id ON shipments (carrier_tenant_id)",
    """
    CREATE TABLE shipment_events (
        id UUID NOT NULL,
        shipment_id UUID NOT NULL,
        seq INTEGER NOT NULL,
        prev_hash VARCHAR(64) NOT NULL,
        hash VARCHAR(64) NOT NULL,
        actor_tenant_id UUID NOT NULL,
        actor_user_id UUID NOT NULL,
        action VARCHAR(32) NOT NULL,
        payload JSONB NOT NULL,
        occurred_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
        PRIMARY KEY (id),
        CONSTRAINT uq_shipment_events_seq UNIQUE (shipment_id, seq),
        CONSTRAINT fk_shipment_events_parent FOREIGN KEY (shipment_id) REFERENCES shipments (id)
    )
    """,
    """
    CREATE TABLE delivery_proofs (
        shipment_id UUID NOT NULL,
        quantity_received_kg NUMERIC(14, 3) NOT NULL,
        condition VARCHAR(256) NOT NULL,
        accepted BOOLEAN NOT NULL,
        notes VARCHAR(1000),
        photo_keys JSONB NOT NULL,
        recorded_by_user_id UUID NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
        PRIMARY KEY (shipment_id),
        CONSTRAINT ck_delivery_proofs_quantity CHECK (quantity_received_kg >= 0),
        CONSTRAINT fk_delivery_proofs_parent FOREIGN KEY (shipment_id) REFERENCES shipments (id)
    )
    """,
    """
    CREATE TABLE carrier_directory (
        profile_id UUID NOT NULL,
        tenant_id UUID NOT NULL,
        legal_name VARCHAR(255) NOT NULL,
        latitude DOUBLE PRECISION NOT NULL,
        longitude DOUBLE PRECISION NOT NULL,
        PRIMARY KEY (profile_id),
        CONSTRAINT uq_carrier_directory_tenant UNIQUE (tenant_id),
        CONSTRAINT fk_carrier_directory_tenant FOREIGN KEY (tenant_id) REFERENCES tenants (id)
    )
    """,
)

TRIGGERS = (
    """
    CREATE OR REPLACE FUNCTION shipments_guard() RETURNS trigger AS $$
    BEGIN
        IF NEW.contract_id IS DISTINCT FROM OLD.contract_id
           OR NEW.buyer_tenant_id IS DISTINCT FROM OLD.buyer_tenant_id
           OR NEW.seller_tenant_id IS DISTINCT FROM OLD.seller_tenant_id
           OR NEW.details IS DISTINCT FROM OLD.details THEN
            RAISE EXCEPTION 'a shipment''s contract and parties are immutable' USING ERRCODE = '23514';
        END IF;
        IF NEW.carrier_tenant_id IS DISTINCT FROM OLD.carrier_tenant_id
           AND OLD.state NOT IN ('PLANNED', 'ASSIGNED') THEN
            RAISE EXCEPTION 'the carrier is fixed after pickup' USING ERRCODE = '23514';
        END IF;
        RETURN NEW;
    END;
    $$ LANGUAGE plpgsql
    """,
    "CREATE TRIGGER trg_shipments_guard BEFORE UPDATE ON shipments "
    "FOR EACH ROW EXECUTE FUNCTION shipments_guard()",
)

_OWN_CARRIER_ROW = (
    f"({_PLATFORM} OR (tenant_id = {_TENANT} AND EXISTS (SELECT 1 FROM business_profiles bp "
    f"WHERE bp.tenant_id = {_TENANT} AND bp.status = 'VERIFIED' AND bp.role = 'LOGISTICS_PROVIDER')))"
)
_REMOVE_CARRIER_ROW = f"({_PLATFORM} OR tenant_id = {_TENANT})"

POLICIES = (
    *(
        f"ALTER TABLE {t} {mode} ROW LEVEL SECURITY"
        for t in ("shipments", "shipment_events", "delivery_proofs", "carrier_directory")
        for mode in ("ENABLE", "FORCE")
    ),
    f"CREATE POLICY shipments_member_select ON shipments FOR SELECT USING {_MEMBER}",
    f"CREATE POLICY shipments_member_update ON shipments FOR UPDATE USING {_MEMBER} WITH CHECK {_MEMBER}",
    f"CREATE POLICY shipments_seller_insert ON shipments FOR INSERT WITH CHECK (seller_tenant_id = {_TENANT})",
    f"CREATE POLICY shipments_platform_select ON shipments FOR SELECT USING {_DISPUTED}",
    f"CREATE POLICY shipments_platform_update ON shipments FOR UPDATE USING {_DISPUTED} WITH CHECK {_DISPUTED}",
    "CREATE POLICY shipment_events_member_select ON shipment_events FOR SELECT "
    f"USING ({_visible_parent('shipment_events')})",
    "CREATE POLICY shipment_events_insert ON shipment_events FOR INSERT "
    f"WITH CHECK (actor_tenant_id = {_TENANT} AND {_visible_parent('shipment_events')})",
    "CREATE POLICY shipment_events_platform_select ON shipment_events FOR SELECT "
    f"USING {_disputed_parent('shipment_events')}",
    "CREATE POLICY shipment_events_platform_insert ON shipment_events FOR INSERT "
    f"WITH CHECK (actor_tenant_id = {_TENANT} AND {_disputed_parent('shipment_events')})",
    "CREATE POLICY delivery_proofs_member_select ON delivery_proofs FOR SELECT "
    f"USING ({_visible_parent('delivery_proofs')})",
    "CREATE POLICY delivery_proofs_buyer_insert ON delivery_proofs FOR INSERT WITH CHECK "
    "(EXISTS (SELECT 1 FROM shipments s WHERE s.id = delivery_proofs.shipment_id "
    f"AND s.buyer_tenant_id = {_TENANT}))",
    "CREATE POLICY delivery_proofs_platform_select ON delivery_proofs FOR SELECT "
    f"USING {_disputed_parent('delivery_proofs')}",
    "CREATE POLICY carrier_directory_select ON carrier_directory FOR SELECT "
    f"USING ({_PLATFORM} OR {_TENANT} IS NOT NULL)",
    f"CREATE POLICY carrier_directory_insert ON carrier_directory FOR INSERT WITH CHECK {_OWN_CARRIER_ROW}",
    f"CREATE POLICY carrier_directory_update ON carrier_directory FOR UPDATE "
    f"USING {_REMOVE_CARRIER_ROW} WITH CHECK {_OWN_CARRIER_ROW}",
    f"CREATE POLICY carrier_directory_delete ON carrier_directory FOR DELETE USING {_REMOVE_CARRIER_ROW}",
)

# Businesses approved before this revision. The migration role is subject to RLS too.
BACKFILL = (
    "SELECT set_config('app.scope', 'platform', true)",
    "INSERT INTO carrier_directory (profile_id, tenant_id, legal_name, latitude, longitude) "
    "SELECT id, tenant_id, legal_name, latitude, longitude FROM business_profiles "
    "WHERE role = 'LOGISTICS_PROVIDER' AND status = 'VERIFIED' AND geocode_status = 'OK'",
)


def upgrade() -> None:
    for statement in (*TABLES, *TRIGGERS, *POLICIES, *BACKFILL):
        op.execute(statement)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS carrier_directory")
    op.execute("DROP TABLE IF EXISTS delivery_proofs")
    op.execute("DROP TABLE IF EXISTS shipment_events")
    op.execute("DROP TABLE IF EXISTS shipments")
    op.execute("DROP FUNCTION IF EXISTS shipments_guard()")

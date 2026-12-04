#!/usr/bin/env bash
set -euo pipefail

# Runtime DB role. It is explicitly NOT a superuser and cannot bypass RLS, so
# PostgreSQL enforces tenant isolation even if an application query forgets a
# tenant_id predicate. The bootstrap superuser is reserved for migrations only.
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<-EOSQL
DO \$\$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '${POSTGRES_APP_USER}') THEN
        CREATE ROLE ${POSTGRES_APP_USER} LOGIN PASSWORD '${POSTGRES_APP_PASSWORD}'
            NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
    END IF;
END
\$\$;

GRANT CONNECT ON DATABASE ${POSTGRES_DB} TO ${POSTGRES_APP_USER};
GRANT USAGE, CREATE ON SCHEMA public TO ${POSTGRES_APP_USER};
EOSQL

# Integration/e2e database. Created at bootstrap so the non-superuser runtime
# role can own its tables; the test fixture only resets schema contents.
if ! psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres -tAc \
    "SELECT 1 FROM pg_database WHERE datname = 'perichain_test_db'" | grep -q 1; then
    psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres \
        -c "CREATE DATABASE perichain_test_db"
fi

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname perichain_test_db <<-EOSQL
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";
CREATE EXTENSION IF NOT EXISTS "vector";

GRANT CONNECT ON DATABASE perichain_test_db TO ${POSTGRES_APP_USER};
GRANT USAGE, CREATE ON SCHEMA public TO ${POSTGRES_APP_USER};
EOSQL

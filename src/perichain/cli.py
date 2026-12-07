"""Operator CLI. Usage: ``python -m perichain.cli create-admin --email ... --name ...``

The only way to create a PLATFORM_ADMIN. It connects with ``DATABASE_URL`` (the
runtime role) in ``system`` scope, the same scope public registration uses, so no
RLS policy is bypassed. The password is read from ``PERICHAIN_ADMIN_PASSWORD`` or
prompted for; it is never accepted as an argument (it would land in shell history).
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import os
import sys

from perichain.application.common.context import SCOPE_SYSTEM
from perichain.application.identity.provision_admin import ProvisionPlatformAdminUseCase
from perichain.domain.common.exceptions import DomainException
from perichain.infrastructure.config import settings
from perichain.infrastructure.database.engine import (
    apply_rls_context,
    async_session_factory,
    engine,
)
from perichain.infrastructure.persistence.audit_sinks import SQLAlchemyAuditSink
from perichain.infrastructure.persistence.sqlalchemy_repositories import (
    SQLAlchemyTenantRepository,
    SQLAlchemyUserRepository,
)
from perichain.infrastructure.security.password_hasher import Argon2idPasswordHasher


async def _create_admin(args: argparse.Namespace, password: str) -> None:
    async with async_session_factory() as session:
        await apply_rls_context(session, tenant_id=None, scope=SCOPE_SYSTEM)
        use_case = ProvisionPlatformAdminUseCase(
            users=SQLAlchemyUserRepository(session),
            tenants=SQLAlchemyTenantRepository(session),
            hasher=Argon2idPasswordHasher(max_concurrency=settings.ARGON2_MAX_CONCURRENCY),
            audit=SQLAlchemyAuditSink(session),
        )
        admin = await use_case.execute(
            email=args.email,
            password=password,
            full_name=args.name,
            phone_number=args.phone,
            country=args.country,
            tenant_name=args.tenant_name,
        )
        await session.commit()
    await engine.dispose()
    print(f"Created platform admin {admin.email} (user {admin.id}, tenant {admin.tenant_id}).")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="perichain")
    sub = parser.add_subparsers(dest="command", required=True)
    create = sub.add_parser("create-admin", help="Create the platform tenant and admin user.")
    create.add_argument("--email", required=True)
    create.add_argument("--name", required=True, help="Full name.")
    create.add_argument("--phone", required=True, help="E.g. +919876543210.")
    create.add_argument("--country", default="IN")
    create.add_argument("--tenant-name", default="Platform Operations")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    password = os.environ.get("PERICHAIN_ADMIN_PASSWORD") or getpass.getpass("Admin password: ")
    try:
        asyncio.run(_create_admin(args, password))
    except DomainException as exc:
        print(f"error: {exc.message}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

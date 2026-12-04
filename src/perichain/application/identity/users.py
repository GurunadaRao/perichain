from __future__ import annotations

import uuid

from perichain.application.common.pagination import PaginatedList
from perichain.application.identity.dto import UserProfile
from perichain.application.identity.mappers import to_user_profile
from perichain.application.ports.repositories import IUserRepository
from perichain.domain.common.exceptions import InvariantViolationException


class ListTenantUsersUseCase:
    """Lists users strictly within the authenticated tenant (RBAC at the API edge)."""

    def __init__(self, *, users: IUserRepository) -> None:
        self._users = users

    async def execute(
        self, *, tenant_id: uuid.UUID, page: int, page_size: int
    ) -> PaginatedList[UserProfile]:
        if page < 1 or not 1 <= page_size <= 100:
            raise InvariantViolationException("Invalid pagination parameters.")
        offset = (page - 1) * page_size
        items = await self._users.list_for_tenant(tenant_id, limit=page_size, offset=offset)
        total = await self._users.count_for_tenant(tenant_id)
        return PaginatedList(
            items=[to_user_profile(user) for user in items],
            total_count=total,
            page=page,
            page_size=page_size,
        )

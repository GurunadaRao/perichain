from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True, slots=True)
class RateLimitDecision:
    """Outcome of one rate-limit check. Contains no client-identifying material."""

    allowed: bool
    limit: int
    remaining: int
    retry_after_seconds: int
    reset_at_epoch: int


class IRateLimiter(Protocol):
    """Sliding-window request limiter used by the HTTP edge."""

    async def acquire(self, key: str, *, limit: int, window_seconds: int) -> RateLimitDecision:
        """Records one request for ``key`` and reports whether it is within budget."""
        ...

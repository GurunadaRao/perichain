from __future__ import annotations

from dataclasses import dataclass
from typing import Generic, TypeVar

T = TypeVar("T")


@dataclass(frozen=True)
class Result(Generic[T]):
    """Standard application result envelope."""

    is_success: bool
    value: T | None = None
    error_code: str | None = None
    error_message: str | None = None

    @classmethod
    def success(cls, value: T) -> Result[T]:
        return cls(is_success=True, value=value)

    @classmethod
    def failure(cls, error_code: str, error_message: str) -> Result[T]:
        return cls(is_success=False, error_code=error_code, error_message=error_message)


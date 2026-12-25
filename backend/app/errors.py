from __future__ import annotations

from typing import Any


class ApiError(Exception):
    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        *,
        extra: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.extra = extra or {}
        self.headers = headers or {}


class ServiceError(Exception):
    """A failure with a stable code that can be shown in the job timeline."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        needs_attention: bool = False,
        retryable: bool = False,
        outcome_unknown: bool = False,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.needs_attention = needs_attention
        self.retryable = retryable
        self.outcome_unknown = outcome_unknown

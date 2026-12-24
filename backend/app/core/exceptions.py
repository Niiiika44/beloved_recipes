from typing import ClassVar
from uuid import UUID


class AppError(Exception):
    """Base class for all domain-level exceptions."""

    code: ClassVar[str | None] = None

    def __init__(self, message: str):
        self.message = message
        super().__init__(self.message)


class NotFoundError(AppError):
    pass


class WorkspaceNotFoundError(NotFoundError):
    code = "workspace_not_found"

    def __init__(self) -> None:
        super().__init__("Workspace is not found")


class PermissionDeniedError(AppError):
    pass


class ConflictError(AppError):
    pass


class QuotaExceededError(ConflictError):
    code = "quota_exceeded"

    def __init__(self, quota: str, limit: int):
        super().__init__(f"Quota {quota} of {limit} is exhausted")
        self.quota = quota
        self.limit = limit


class AlreadyExistsError(ConflictError):
    def __init__(self, existing_id: UUID):
        super().__init__(f"Already exists as {existing_id}")
        self.existing_id = existing_id


class EditConflictError(ConflictError):
    code = "edit_conflict"

    def __init__(self, fields: tuple[str, ...]):
        super().__init__(f"Changed by someone else meanwhile: {', '.join(fields)}")
        self.fields = fields


class InvalidInputError(AppError):
    pass


class FieldError(InvalidInputError):
    """Invalid value of one input field; reason names the rule it broke."""

    field: ClassVar[str]

    def __init__(self, message: str, reason: str, loc: tuple[str | int, ...] | None = None):
        super().__init__(message)
        self.reason = reason
        self.loc = loc or (self.field,)


class InvalidCursorError(InvalidInputError):
    code = "cursor_invalid"

    def __init__(self) -> None:
        super().__init__("Cursor is malformed or belongs to another sort")


class NotAuthenticatedError(AppError):
    pass


class DependencyUnavailableError(AppError):
    pass


class RateLimitedError(AppError):
    code = "rate_limited"

    def __init__(self, message: str, retry_after_seconds: int):
        super().__init__(message)
        self.retry_after_seconds = retry_after_seconds


class IdempotencyKeyInvalidError(InvalidInputError):
    code = "idempotency_key_invalid"


class IdempotencyKeyReusedError(InvalidInputError):
    code = "idempotency_key_reused"


class IdempotencyInProgressError(ConflictError):
    code = "idempotency_key_in_progress"

    def __init__(self, message: str, retry_after_seconds: int):
        super().__init__(message)
        self.retry_after_seconds = retry_after_seconds


class RequestAlreadyAppliedError(ConflictError):
    code = "request_already_applied"

from uuid import UUID

import structlog

from app.core.metrics import SECURITY_EVENTS
from app.modules.identity.domain.enums import LoginMethod


class StructlogSecurityEvents:
    def __init__(self) -> None:
        self._logger = structlog.get_logger("security")

    def _record(self, event: str, **fields: object) -> None:
        _count(event, fields)
        self._logger.info(event, **fields)

    def _warn(self, event: str, **fields: object) -> None:
        _count(event, fields)
        self._logger.warning(event, **fields)

    def rate_limited(self, action: str, scope: str) -> None:
        self._warn("security.rate_limited", action=action, scope=scope)

    def breach_check_unavailable(self) -> None:
        self._warn("security.breach_check_unavailable")

    def email_confirmed(self, user_id: UUID) -> None:
        self._record("security.email_confirmed", user_id=str(user_id))

    def login_succeeded(self, user_id: UUID, method: LoginMethod) -> None:
        self._record("security.login_succeeded", user_id=str(user_id), method=method.value)

    def login_failed(self, user_id: UUID | None, reason: str) -> None:
        self._record(
            "security.login_failed", user_id=str(user_id) if user_id else None, reason=reason
        )

    def logout(self, user_id: UUID | None) -> None:
        self._record("security.logout", user_id=str(user_id) if user_id else None)

    def password_reset_requested(self, user_id: UUID | None) -> None:
        self._record("security.password_reset_requested", user_id=str(user_id) if user_id else None)

    def password_reset_completed(self, user_id: UUID) -> None:
        self._record("security.password_reset_completed", user_id=str(user_id))

    def password_changed(self, user_id: UUID) -> None:
        self._record("security.password_changed", user_id=str(user_id))

    def reset_token_cleanup_failed(self) -> None:
        self._warn("security.reset_token_cleanup_failed")

    def google_linked(self, user_id: UUID, subject: str) -> None:
        self._record("security.google_linked", user_id=str(user_id), subject=subject)

    def account_relinked(self, user_id: UUID, old_subject: str, new_subject: str) -> None:
        self._record(
            "security.account_relinked",
            user_id=str(user_id),
            old_subject=old_subject,
            new_subject=new_subject,
        )

    def unverified_account_claimed(self, user_id: UUID) -> None:
        self._record("security.unverified_account_claimed", user_id=str(user_id))

    def google_login_rejected(self, user_id: UUID | None, reason: str) -> None:
        log = self._warn if reason.startswith("provider:") else self._record
        log(
            "security.google_login_rejected",
            user_id=str(user_id) if user_id else None,
            reason=reason,
        )

    def google_disowned(self, user_id: UUID) -> None:
        self._record("security.google_disowned", user_id=str(user_id))

    def invite_rejected(self, user_id: UUID | None, reason: str) -> None:
        self._record(
            "security.invite_rejected", user_id=str(user_id) if user_id else None, reason=reason
        )


def _count(event: str, fields: dict[str, object]) -> None:
    SECURITY_EVENTS.labels(event.removeprefix("security."), str(fields.get("reason", ""))).inc()

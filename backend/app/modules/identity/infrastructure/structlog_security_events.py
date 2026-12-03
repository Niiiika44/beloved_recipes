from uuid import UUID

import structlog

from app.modules.identity.domain.enums import LoginMethod


class StructlogSecurityEvents:
    def __init__(self) -> None:
        self._logger = structlog.get_logger("security")

    def rate_limited(self, action: str, scope: str) -> None:
        self._logger.warning("security.rate_limited", action=action, scope=scope)

    def breach_check_unavailable(self) -> None:
        self._logger.warning("security.breach_check_unavailable")

    def email_confirmed(self, user_id: UUID) -> None:
        self._logger.info("security.email_confirmed", user_id=str(user_id))

    def login_succeeded(self, user_id: UUID, method: LoginMethod) -> None:
        self._logger.info("security.login_succeeded", user_id=str(user_id), method=method.value)

    def login_failed(self, user_id: UUID | None, reason: str) -> None:
        self._logger.info(
            "security.login_failed", user_id=str(user_id) if user_id else None, reason=reason
        )

    def logout(self, user_id: UUID | None) -> None:
        self._logger.info("security.logout", user_id=str(user_id) if user_id else None)

    def password_reset_requested(self, user_id: UUID | None) -> None:
        self._logger.info(
            "security.password_reset_requested", user_id=str(user_id) if user_id else None
        )

    def password_reset_completed(self, user_id: UUID) -> None:
        self._logger.info("security.password_reset_completed", user_id=str(user_id))

    def password_changed(self, user_id: UUID) -> None:
        self._logger.info("security.password_changed", user_id=str(user_id))

    def reset_token_cleanup_failed(self) -> None:
        self._logger.warning("security.reset_token_cleanup_failed")

    def google_linked(self, user_id: UUID, subject: str) -> None:
        self._logger.info("security.google_linked", user_id=str(user_id), subject=subject)

    def account_relinked(self, user_id: UUID, old_subject: str, new_subject: str) -> None:
        self._logger.info(
            "security.account_relinked",
            user_id=str(user_id),
            old_subject=old_subject,
            new_subject=new_subject,
        )

    def unverified_account_claimed(self, user_id: UUID) -> None:
        self._logger.info("security.unverified_account_claimed", user_id=str(user_id))

    def google_login_rejected(self, user_id: UUID | None, reason: str) -> None:
        log = self._logger.warning if reason.startswith("provider:") else self._logger.info
        log(
            "security.google_login_rejected",
            user_id=str(user_id) if user_id else None,
            reason=reason,
        )

    def google_disowned(self, user_id: UUID) -> None:
        self._logger.info("security.google_disowned", user_id=str(user_id))

    def invite_rejected(self, user_id: UUID | None, reason: str) -> None:
        self._logger.info(
            "security.invite_rejected", user_id=str(user_id) if user_id else None, reason=reason
        )

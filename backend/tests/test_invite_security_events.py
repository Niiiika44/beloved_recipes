import uuid

import pytest
import structlog

from app.modules.identity.infrastructure.structlog_security_events import StructlogSecurityEvents


@pytest.mark.parametrize("reason", ["malformed", "unknown", "used", "revoked", "expired"])
def test_rejected_invite_names_the_user_and_the_reason(reason: str) -> None:
    user_id = uuid.uuid7()

    with structlog.testing.capture_logs() as records:
        StructlogSecurityEvents().invite_rejected(user_id, reason)

    assert records == [
        {
            "event": "security.invite_rejected",
            "user_id": str(user_id),
            "reason": reason,
            "log_level": "info",
        }
    ]


def test_rejected_invite_of_an_anonymous_visitor_has_no_user() -> None:
    with structlog.testing.capture_logs() as records:
        StructlogSecurityEvents().invite_rejected(None, "unknown")

    assert records == [
        {
            "event": "security.invite_rejected",
            "user_id": None,
            "reason": "unknown",
            "log_level": "info",
        }
    ]

import uuid

import structlog

from app.modules.identity.infrastructure.structlog_audit_events import StructlogAuditEvents
from app.modules.identity.service.ports.audit_events import AuditEvents


def test_satisfies_the_port() -> None:
    audit: AuditEvents = StructlogAuditEvents()

    assert isinstance(audit, StructlogAuditEvents)


def test_workspace_created_names_the_workspace_and_the_user() -> None:
    workspace_id = uuid.uuid7()
    user_id = uuid.uuid7()

    with structlog.testing.capture_logs() as records:
        StructlogAuditEvents().workspace_created(workspace_id, user_id)

    assert records == [
        {
            "event": "audit.workspace_created",
            "workspace_id": str(workspace_id),
            "user_id": str(user_id),
            "log_level": "info",
        }
    ]


def test_workspace_updated_names_the_fields_but_not_their_values() -> None:
    workspace_id = uuid.uuid7()
    user_id = uuid.uuid7()

    with structlog.testing.capture_logs() as records:
        StructlogAuditEvents().workspace_updated(workspace_id, user_id, ["name", "theme"])

    assert records == [
        {
            "event": "audit.workspace_updated",
            "workspace_id": str(workspace_id),
            "user_id": str(user_id),
            "fields_updated": ["name", "theme"],
            "log_level": "info",
        }
    ]


def test_invite_created_names_the_workspace_the_user_and_the_invite() -> None:
    workspace_id = uuid.uuid7()
    user_id = uuid.uuid7()
    invite_id = uuid.uuid7()

    with structlog.testing.capture_logs() as records:
        StructlogAuditEvents().invite_created(workspace_id, user_id, invite_id)

    assert records == [
        {
            "event": "audit.invite_created",
            "workspace_id": str(workspace_id),
            "user_id": str(user_id),
            "invite_id": str(invite_id),
            "log_level": "info",
        }
    ]


def test_invite_revoked_names_the_workspace_the_user_and_the_invite() -> None:
    workspace_id = uuid.uuid7()
    user_id = uuid.uuid7()
    invite_id = uuid.uuid7()

    with structlog.testing.capture_logs() as records:
        StructlogAuditEvents().invite_revoked(workspace_id, user_id, invite_id)

    assert records == [
        {
            "event": "audit.invite_revoked",
            "workspace_id": str(workspace_id),
            "user_id": str(user_id),
            "invite_id": str(invite_id),
            "log_level": "info",
        }
    ]


def test_member_joined_names_the_workspace_the_user_and_the_invite() -> None:
    workspace_id = uuid.uuid7()
    user_id = uuid.uuid7()
    invite_id = uuid.uuid7()

    with structlog.testing.capture_logs() as records:
        StructlogAuditEvents().member_joined(workspace_id, user_id, invite_id)

    assert records == [
        {
            "event": "audit.member_joined",
            "workspace_id": str(workspace_id),
            "user_id": str(user_id),
            "invite_id": str(invite_id),
            "log_level": "info",
        }
    ]

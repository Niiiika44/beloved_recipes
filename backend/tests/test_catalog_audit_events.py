import uuid

import structlog

from app.modules.catalog.infrastructure.structlog_audit_events import StructlogAuditEvents
from app.modules.catalog.service.ports.audit_events import AuditEvents


def test_ingredient_events_name_who_where_and_what_but_no_values() -> None:
    workspace_id, user_id, ingredient_id = uuid.uuid7(), uuid.uuid7(), uuid.uuid7()
    audit: AuditEvents = StructlogAuditEvents()

    with structlog.testing.capture_logs() as records:
        audit.ingredient_created(workspace_id, user_id, ingredient_id)
        audit.ingredient_updated(workspace_id, user_id, ingredient_id, ["name", "category_id"])
        audit.ingredient_deleted(workspace_id, user_id, ingredient_id)

    common = {
        "workspace_id": str(workspace_id),
        "user_id": str(user_id),
        "ingredient_id": str(ingredient_id),
        "log_level": "info",
    }
    assert records == [
        {"event": "audit.ingredient_created", **common},
        {
            "event": "audit.ingredient_updated",
            "fields_updated": ["name", "category_id"],
            **common,
        },
        {"event": "audit.ingredient_deleted", **common},
    ]

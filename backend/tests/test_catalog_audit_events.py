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


def test_recipe_event_names_who_where_and_which_recipe() -> None:
    workspace_id, user_id, recipe_id = uuid.uuid7(), uuid.uuid7(), uuid.uuid7()
    audit: AuditEvents = StructlogAuditEvents()

    with structlog.testing.capture_logs() as records:
        audit.recipe_created(workspace_id, user_id, recipe_id)

    assert records == [
        {
            "event": "audit.recipe_created",
            "workspace_id": str(workspace_id),
            "user_id": str(user_id),
            "recipe_id": str(recipe_id),
            "log_level": "info",
        }
    ]


def test_recipe_edit_event_names_the_changed_fields_but_no_values() -> None:
    workspace_id, user_id, recipe_id = uuid.uuid7(), uuid.uuid7(), uuid.uuid7()
    audit: AuditEvents = StructlogAuditEvents()

    with structlog.testing.capture_logs() as records:
        audit.recipe_updated(workspace_id, user_id, recipe_id, ["title", "ingredients"])

    assert records == [
        {
            "event": "audit.recipe_updated",
            "workspace_id": str(workspace_id),
            "user_id": str(user_id),
            "recipe_id": str(recipe_id),
            "fields_updated": ["title", "ingredients"],
            "log_level": "info",
        }
    ]


def test_recipe_deletion_event_names_who_where_and_which_recipe() -> None:
    workspace_id, user_id, recipe_id = uuid.uuid7(), uuid.uuid7(), uuid.uuid7()
    audit: AuditEvents = StructlogAuditEvents()

    with structlog.testing.capture_logs() as records:
        audit.recipe_deleted(workspace_id, user_id, recipe_id)

    assert records == [
        {
            "event": "audit.recipe_deleted",
            "workspace_id": str(workspace_id),
            "user_id": str(user_id),
            "recipe_id": str(recipe_id),
            "log_level": "info",
        }
    ]


def test_tag_events_name_who_where_and_which_tag() -> None:
    workspace_id, user_id, tag_id = uuid.uuid7(), uuid.uuid7(), uuid.uuid7()
    audit: AuditEvents = StructlogAuditEvents()

    with structlog.testing.capture_logs() as records:
        audit.tag_created(workspace_id, user_id, tag_id)
        audit.tag_renamed(workspace_id, user_id, tag_id)
        audit.tag_deleted(workspace_id, user_id, tag_id)

    common = {
        "workspace_id": str(workspace_id),
        "user_id": str(user_id),
        "tag_id": str(tag_id),
        "log_level": "info",
    }
    assert records == [
        {"event": "audit.tag_created", **common},
        {"event": "audit.tag_renamed", **common},
        {"event": "audit.tag_deleted", **common},
    ]


def test_image_event_names_who_where_and_which_image() -> None:
    workspace_id, user_id, image_id = uuid.uuid7(), uuid.uuid7(), uuid.uuid7()
    audit: AuditEvents = StructlogAuditEvents()

    with structlog.testing.capture_logs() as records:
        audit.image_upload_requested(workspace_id, user_id, image_id)

    assert records == [
        {
            "event": "audit.image_upload_requested",
            "workspace_id": str(workspace_id),
            "user_id": str(user_id),
            "image_id": str(image_id),
            "log_level": "info",
        }
    ]


def test_processing_events_name_the_image_and_the_outcome() -> None:
    workspace_id, image_id = uuid.uuid7(), uuid.uuid7()
    audit: AuditEvents = StructlogAuditEvents()

    with structlog.testing.capture_logs() as records:
        audit.image_processed(workspace_id, image_id, 1280, 960, 777)
        audit.image_rejected(workspace_id, image_id, "decode_error")

    common = {
        "workspace_id": str(workspace_id),
        "image_id": str(image_id),
        "log_level": "info",
    }
    assert records == [
        {
            "event": "audit.image_processed",
            "width": 1280,
            "height": 960,
            "stored_bytes": 777,
            **common,
        },
        {"event": "audit.image_rejected", "reason": "decode_error", **common},
    ]

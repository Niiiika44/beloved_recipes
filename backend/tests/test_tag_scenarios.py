import inspect
import uuid

import pytest
from catalog_fakes import (
    FakeCatalogAudit,
    FakeCatalogUnitOfWork,
    FakeGuard,
    FakeIngredients,
    FakeTags,
)

from app.core.exceptions import QuotaExceededError, WorkspaceNotFoundError
from app.modules.catalog.domain.exceptions import (
    InvalidTagNameError,
    TagExistsError,
    TagNotFoundError,
)
from app.modules.catalog.domain.quotas import TAGS_PER_WORKSPACE
from app.modules.catalog.service.dto import TagDTO
from app.modules.catalog.service.tags import create_tag, delete_tag, list_tags, rename_tag
from app.modules.identity.domain.enums import WorkspaceRole
from app.modules.identity.service.dto import WorkspaceAccessDTO


class Kitchen:
    def __init__(self, workspace: bool = True, member: bool = True) -> None:
        self.access = WorkspaceAccessDTO(
            workspace_id=uuid.uuid7(), user_id=uuid.uuid7(), role=WorkspaceRole.MEMBER
        )
        self.tags = FakeTags()
        self.guard = FakeGuard(workspace, member)
        self.uow = FakeCatalogUnitOfWork(FakeIngredients(), guard=self.guard, tags=self.tags)
        self.audit = FakeCatalogAudit()

    def own(self, name: str) -> TagDTO:
        return self.tags.keep(name, self.access.workspace_id)

    async def create(self, name: str, quota: int = 100) -> TagDTO:
        return await create_tag(self.access, name, self.uow, self.audit, quota)

    async def rename(self, tag_id: uuid.UUID, name: str) -> TagDTO:
        return await rename_tag(self.access, tag_id, name, self.uow, self.audit)

    async def delete(self, tag_id: uuid.UUID) -> None:
        await delete_tag(self.access, tag_id, self.uow, self.audit)

    def names(self) -> list[str]:
        return [tag.dto.name for tag in self.tags.stored.values()]

    def event(self, name: str, tag_id: uuid.UUID) -> tuple[object, ...]:
        return (name, self.access.workspace_id, self.access.user_id, tag_id)

    def untouched(self) -> bool:
        return self.uow.commits == 0 and self.audit.events == []


@pytest.fixture
def kitchen() -> Kitchen:
    return Kitchen()


async def test_created_tag_is_trimmed_stored_by_its_key_and_audited(kitchen: Kitchen) -> None:
    created = await kitchen.create("  Ёжик ")

    stored = kitchen.tags.stored[created.id]
    assert created.name == "Ёжик"
    assert (stored.search_name, stored.workspace_id, stored.created_by) == (
        "ежик",
        kitchen.access.workspace_id,
        kitchen.access.user_id,
    )
    assert kitchen.uow.commits == 1
    assert kitchen.audit.events == [kitchen.event("tag_created", created.id)]


async def test_same_name_in_another_case_is_the_same_tag(kitchen: Kitchen) -> None:
    breakfast = kitchen.own("завтрак")

    with pytest.raises(TagExistsError) as caught:
        await kitchen.create("ЗАВТРАК")

    assert caught.value.existing_id == breakfast.id
    assert kitchen.names() == ["завтрак"]
    assert kitchen.untouched()


async def test_taken_name_is_reported_before_the_full_quota(kitchen: Kitchen) -> None:
    kitchen.own("Завтрак")

    with pytest.raises(TagExistsError):
        await kitchen.create("завтрак", quota=1)


async def test_quota_allows_the_last_tag_and_refuses_the_next(kitchen: Kitchen) -> None:
    kitchen.tags.keep("Чужой", uuid.uuid7())
    await kitchen.create("Завтрак", quota=2)
    await kitchen.create("Обед", quota=2)

    with pytest.raises(QuotaExceededError) as caught:
        await kitchen.create("Ужин", quota=2)

    assert (caught.value.quota, caught.value.limit) == ("tags", 2)
    assert kitchen.uow.commits == 2


def test_default_tag_quota_is_one_hundred() -> None:
    default = inspect.signature(create_tag).parameters["quota"].default

    assert default == TAGS_PER_WORKSPACE == 100


async def test_list_asks_for_one_tag_over_the_quota_and_takes_no_lock(kitchen: Kitchen) -> None:
    breakfast = kitchen.own("Завтрак")
    kitchen.tags.keep("Чужой", uuid.uuid7())

    listed = await list_tags(kitchen.access, kitchen.uow)

    assert [usage.tag for usage in listed] == [breakfast]
    assert kitchen.tags.listed == [(kitchen.access.workspace_id, 101)]
    assert kitchen.guard.calls == []


async def test_renamed_tag_gets_a_new_key_and_is_audited(kitchen: Kitchen) -> None:
    breakfast = kitchen.own("Завтрак")

    renamed = await kitchen.rename(breakfast.id, " Ланч ")

    assert renamed == TagDTO(id=breakfast.id, name="Ланч")
    assert kitchen.tags.stored[breakfast.id].search_name == "ланч"
    assert kitchen.uow.commits == 1
    assert kitchen.audit.events == [kitchen.event("tag_renamed", breakfast.id)]


async def test_change_of_case_does_not_conflict_with_the_tag_itself(kitchen: Kitchen) -> None:
    breakfast = kitchen.own("завтрак")

    renamed = await kitchen.rename(breakfast.id, "Завтрак")

    assert renamed.name == "Завтрак"
    assert kitchen.uow.commits == 1


async def test_rename_to_a_taken_name_points_at_its_holder(kitchen: Kitchen) -> None:
    breakfast, lunch = kitchen.own("Завтрак"), kitchen.own("Обед")

    with pytest.raises(TagExistsError) as caught:
        await kitchen.rename(breakfast.id, "ОБЕД")

    assert caught.value.existing_id == lunch.id
    assert kitchen.names() == ["Завтрак", "Обед"]
    assert kitchen.untouched()


async def test_rename_to_the_same_name_writes_nothing(kitchen: Kitchen) -> None:
    breakfast = kitchen.own("Завтрак")

    assert await kitchen.rename(breakfast.id, " Завтрак ") == breakfast
    assert kitchen.untouched()


async def test_deleted_tag_is_gone_and_audited(kitchen: Kitchen) -> None:
    breakfast = kitchen.own("Завтрак")

    await kitchen.delete(breakfast.id)

    assert kitchen.names() == []
    assert kitchen.uow.commits == 1
    assert kitchen.audit.events == [kitchen.event("tag_deleted", breakfast.id)]


async def test_foreign_or_missing_tag_is_not_found(kitchen: Kitchen) -> None:
    foreign = kitchen.tags.keep("Чужой", uuid.uuid7())

    for tag_id in (foreign.id, uuid.uuid7()):
        with pytest.raises(TagNotFoundError):
            await kitchen.rename(tag_id, "Мой")
        with pytest.raises(TagNotFoundError):
            await kitchen.delete(tag_id)

    assert kitchen.names() == ["Чужой"]
    assert kitchen.untouched()


async def test_bad_name_is_refused_before_the_workspace_is_locked(kitchen: Kitchen) -> None:
    breakfast = kitchen.own("Завтрак")

    with pytest.raises(InvalidTagNameError):
        await kitchen.create(" ")
    with pytest.raises(InvalidTagNameError):
        await kitchen.rename(breakfast.id, "я" * 51)

    assert kitchen.guard.calls == []


@pytest.mark.parametrize("action", ["create", "rename", "delete"])
async def test_every_change_locks_the_workspace_before_membership(
    kitchen: Kitchen, action: str
) -> None:
    breakfast = kitchen.own("Завтрак")

    if action == "create":
        await kitchen.create("Обед")
    elif action == "rename":
        await kitchen.rename(breakfast.id, "Обед")
    else:
        await kitchen.delete(breakfast.id)

    assert kitchen.guard.calls == ["lock_workspace", "hold_membership"]


@pytest.mark.parametrize(
    ("workspace", "member"), [(False, True), (True, False)], ids=["no_workspace", "no_membership"]
)
async def test_nothing_changes_once_access_is_gone(workspace: bool, member: bool) -> None:
    kitchen = Kitchen(workspace, member)
    breakfast = kitchen.own("Завтрак")

    with pytest.raises(WorkspaceNotFoundError):
        await kitchen.create("Обед")
    with pytest.raises(WorkspaceNotFoundError):
        await kitchen.rename(breakfast.id, "Обед")
    with pytest.raises(WorkspaceNotFoundError):
        await kitchen.delete(breakfast.id)

    assert kitchen.names() == ["Завтрак"]
    assert kitchen.untouched()

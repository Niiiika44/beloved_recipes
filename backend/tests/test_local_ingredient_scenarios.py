import uuid

import pytest
from catalog_fakes import (
    FakeCatalogAudit,
    FakeCatalogUnitOfWork,
    FakeCategories,
    FakeGuard,
    FakeIngredients,
)

from app.core.exceptions import QuotaExceededError, WorkspaceNotFoundError
from app.modules.catalog.domain.enums import Unit
from app.modules.catalog.domain.exceptions import (
    CategoryNotFoundError,
    IngredientExistsError,
    IngredientInUseError,
    IngredientNotFoundError,
    IngredientReadOnlyError,
    InvalidIngredientNameError,
)
from app.modules.catalog.domain.quotas import LOCAL_INGREDIENTS_PER_WORKSPACE
from app.modules.catalog.service.dto import IngredientChangesDTO, IngredientDTO, NewIngredientDTO
from app.modules.catalog.service.ingredients import (
    create_local_ingredient,
    delete_local_ingredient,
    list_local_ingredients,
    update_local_ingredient,
)
from app.modules.identity.domain.enums import WorkspaceRole
from app.modules.identity.service.dto import WorkspaceAccessDTO

SAUCES = uuid.uuid7()
MEAT = uuid.uuid7()


class Kitchen:
    def __init__(self, workspace: bool = True, member: bool = True) -> None:
        self.access = WorkspaceAccessDTO(
            workspace_id=uuid.uuid7(), user_id=uuid.uuid7(), role=WorkspaceRole.MEMBER
        )
        self.ingredients = FakeIngredients()
        self.guard = FakeGuard(workspace, member)
        self.uow = FakeCatalogUnitOfWork(
            self.ingredients, FakeCategories([SAUCES, MEAT]), self.guard
        )
        self.audit = FakeCatalogAudit()

    def own(
        self, name: str, category_id: uuid.UUID | None = None, unit: Unit | None = None
    ) -> IngredientDTO:
        return self.ingredients.keep(name, self.access.workspace_id, category_id, unit)

    async def create(
        self,
        name: str,
        category_id: uuid.UUID | None = None,
        unit: Unit | None = None,
        quota: int = LOCAL_INGREDIENTS_PER_WORKSPACE,
    ) -> IngredientDTO:
        new = NewIngredientDTO(name=name, category_id=category_id, default_unit=unit)
        return await create_local_ingredient(self.access, new, self.uow, self.audit, quota)

    async def update(
        self, ingredient_id: uuid.UUID, changes: IngredientChangesDTO
    ) -> IngredientDTO:
        return await update_local_ingredient(
            self.access, ingredient_id, changes, self.uow, self.audit
        )

    async def delete(self, ingredient_id: uuid.UUID) -> None:
        await delete_local_ingredient(self.access, ingredient_id, self.uow, self.audit)

    def untouched(self) -> bool:
        return self.uow.commits == 0 and self.audit.events == []


@pytest.fixture
def kitchen() -> Kitchen:
    return Kitchen()


async def test_created_ingredient_is_stored_normalized_and_audited(kitchen: Kitchen) -> None:
    created = await kitchen.create("  Мёд лесной ", SAUCES, Unit.TBSP)

    [stored] = kitchen.ingredients.stored.values()
    assert created == IngredientDTO(
        id=created.id, name="Мёд лесной", category_id=SAUCES, default_unit=Unit.TBSP, is_local=True
    )
    assert stored.dto == created
    assert stored.search_name == "мед лесной"
    assert stored.workspace_id == kitchen.access.workspace_id
    assert stored.created_by == kitchen.access.user_id
    assert kitchen.uow.commits == 1
    assert kitchen.audit.events == [
        ("created", kitchen.access.workspace_id, kitchen.access.user_id, created.id)
    ]


async def test_name_taken_by_a_shared_ingredient_is_refused_with_its_id(kitchen: Kitchen) -> None:
    potato = kitchen.ingredients.keep("Картофель")

    with pytest.raises(IngredientExistsError) as caught:
        await kitchen.create("КАРТОФЕЛЬ")

    assert caught.value.existing_id == potato.id
    assert kitchen.untouched()


async def test_name_taken_by_an_alias_is_refused_with_its_ingredient(kitchen: Kitchen) -> None:
    potato = kitchen.ingredients.keep("Картофель")
    kitchen.ingredients.aliases["картошка"] = potato.id

    with pytest.raises(IngredientExistsError) as caught:
        await kitchen.create("Картошка")

    assert caught.value.existing_id == potato.id


async def test_name_taken_by_an_own_ingredient_is_refused_with_its_id(kitchen: Kitchen) -> None:
    kimchi = kitchen.own("Кимчи")

    with pytest.raises(IngredientExistsError) as caught:
        await kitchen.create("кимчи")

    assert caught.value.existing_id == kimchi.id


async def test_quota_counts_only_own_ingredients_and_stops_at_the_limit(kitchen: Kitchen) -> None:
    kitchen.ingredients.keep("Соль")
    kitchen.ingredients.keep("Чужое", uuid.uuid7())
    kitchen.own("Первое")
    await kitchen.create("Второе", quota=2)

    with pytest.raises(QuotaExceededError) as caught:
        await kitchen.create("Третье", quota=2)

    assert (caught.value.quota, caught.value.limit) == ("local_ingredients", 2)
    assert kitchen.uow.commits == 1


def test_workspace_may_have_three_hundred_ingredients() -> None:
    assert LOCAL_INGREDIENTS_PER_WORKSPACE == 300


async def test_creation_in_an_unknown_category_is_refused(kitchen: Kitchen) -> None:
    with pytest.raises(CategoryNotFoundError) as caught:
        await kitchen.create("Кимчи", uuid.uuid7())

    assert (caught.value.field, caught.value.reason) == ("category_id", "not_found")
    assert kitchen.untouched()


async def test_bad_name_is_refused_before_any_lock(kitchen: Kitchen) -> None:
    kimchi = kitchen.own("Кимчи")

    with pytest.raises(InvalidIngredientNameError):
        await kitchen.create("  ")
    with pytest.raises(InvalidIngredientNameError):
        await kitchen.update(kimchi.id, IngredientChangesDTO(name="  "))

    assert kitchen.guard.calls == []


async def test_changes_touch_only_the_given_fields(kitchen: Kitchen) -> None:
    kimchi = kitchen.own("Кимчи", SAUCES, Unit.G)

    renamed = await kitchen.update(kimchi.id, IngredientChangesDTO(name=" Кимчи острые "))
    moved = await kitchen.update(kimchi.id, IngredientChangesDTO(category_id=MEAT))
    weighed = await kitchen.update(kimchi.id, IngredientChangesDTO(default_unit=Unit.KG))

    assert (renamed.name, renamed.category_id, renamed.default_unit) == (
        "Кимчи острые",
        SAUCES,
        Unit.G,
    )
    assert (moved.name, moved.category_id, moved.default_unit) == ("Кимчи острые", MEAT, Unit.G)
    assert (weighed.name, weighed.category_id, weighed.default_unit) == (
        "Кимчи острые",
        MEAT,
        Unit.KG,
    )
    assert kitchen.ingredients.stored[kimchi.id].search_name == "кимчи острые"
    actor = (kitchen.access.workspace_id, kitchen.access.user_id, kimchi.id)
    assert kitchen.audit.events == [
        ("updated", *actor, "name"),
        ("updated", *actor, "category_id"),
        ("updated", *actor, "default_unit"),
    ]


async def test_none_clears_category_and_unit(kitchen: Kitchen) -> None:
    kimchi = kitchen.own("Кимчи", SAUCES, Unit.G)

    updated = await kitchen.update(
        kimchi.id, IngredientChangesDTO(category_id=None, default_unit=None)
    )

    assert (updated.name, updated.category_id, updated.default_unit) == ("Кимчи", None, None)
    assert kitchen.audit.events[0][-2:] == ("category_id", "default_unit")


async def test_renaming_only_the_case_does_not_conflict_with_itself(kitchen: Kitchen) -> None:
    kimchi = kitchen.own("кимчи")

    updated = await kitchen.update(kimchi.id, IngredientChangesDTO(name="Кимчи"))

    assert updated.name == "Кимчи"


async def test_renaming_to_a_taken_name_is_refused(kitchen: Kitchen) -> None:
    salt = kitchen.ingredients.keep("Соль")
    kimchi = kitchen.own("Кимчи")

    with pytest.raises(IngredientExistsError) as caught:
        await kitchen.update(kimchi.id, IngredientChangesDTO(name="Соль"))

    assert caught.value.existing_id == salt.id
    assert kitchen.untouched()


async def test_moving_to_an_unknown_category_is_refused(kitchen: Kitchen) -> None:
    kimchi = kitchen.own("Кимчи")

    with pytest.raises(CategoryNotFoundError):
        await kitchen.update(kimchi.id, IngredientChangesDTO(category_id=uuid.uuid7()))

    assert kitchen.untouched()


@pytest.mark.parametrize(
    "changes",
    [
        IngredientChangesDTO(),
        IngredientChangesDTO(name="Кимчи", category_id=SAUCES, default_unit=Unit.G),
    ],
    ids=["nothing_given", "same_values"],
)
async def test_change_without_effect_writes_nothing(
    kitchen: Kitchen, changes: IngredientChangesDTO
) -> None:
    kimchi = kitchen.own("Кимчи", SAUCES, Unit.G)

    assert await kitchen.update(kimchi.id, changes) == kimchi
    assert kitchen.untouched()


async def test_deleted_ingredient_disappears_and_is_audited(kitchen: Kitchen) -> None:
    kimchi = kitchen.own("Кимчи")

    await kitchen.delete(kimchi.id)

    assert kitchen.ingredients.stored == {}
    assert kitchen.uow.commits == 1
    assert kitchen.audit.events == [
        ("deleted", kitchen.access.workspace_id, kitchen.access.user_id, kimchi.id)
    ]


async def test_ingredient_used_in_a_recipe_is_not_deleted(kitchen: Kitchen) -> None:
    kimchi = kitchen.own("Кимчи")
    kitchen.ingredients.used.add(kimchi.id)

    with pytest.raises(IngredientInUseError):
        await kitchen.delete(kimchi.id)

    assert kitchen.ingredients.stored[kimchi.id].dto == kimchi
    assert kitchen.untouched()


async def test_shared_ingredient_can_be_neither_changed_nor_deleted(kitchen: Kitchen) -> None:
    salt = kitchen.ingredients.keep("Соль")

    with pytest.raises(IngredientReadOnlyError):
        await kitchen.update(salt.id, IngredientChangesDTO(name="Сахар"))
    with pytest.raises(IngredientReadOnlyError):
        await kitchen.delete(salt.id)

    assert kitchen.ingredients.stored[salt.id].dto == salt
    assert kitchen.untouched()


async def test_foreign_ingredient_looks_like_a_missing_one(kitchen: Kitchen) -> None:
    foreign = kitchen.ingredients.keep("Кимчи", uuid.uuid7())

    for ingredient_id in (foreign.id, uuid.uuid7()):
        with pytest.raises(IngredientNotFoundError):
            await kitchen.update(ingredient_id, IngredientChangesDTO(name="Соус"))
        with pytest.raises(IngredientNotFoundError):
            await kitchen.delete(ingredient_id)

    assert kitchen.ingredients.stored[foreign.id].dto == foreign
    assert kitchen.untouched()


async def test_locks_are_taken_in_the_common_order(kitchen: Kitchen) -> None:
    kimchi = await kitchen.create("Кимчи")
    assert kitchen.guard.calls == ["lock_workspace", "hold_membership"]

    kitchen.guard.calls.clear()
    await kitchen.update(kimchi.id, IngredientChangesDTO(name="Соус"))
    assert kitchen.guard.calls == ["lock_workspace", "hold_membership"]

    kitchen.guard.calls.clear()
    await kitchen.delete(kimchi.id)
    assert kitchen.guard.calls == ["lock_workspace", "hold_membership"]


@pytest.mark.parametrize(
    ("workspace", "member"), [(False, True), (True, False)], ids=["no_workspace", "no_membership"]
)
async def test_nothing_is_written_once_access_is_gone(workspace: bool, member: bool) -> None:
    kitchen = Kitchen(workspace, member)
    kimchi = kitchen.own("Кимчи")

    with pytest.raises(WorkspaceNotFoundError):
        await kitchen.create("Соус")
    with pytest.raises(WorkspaceNotFoundError):
        await kitchen.update(kimchi.id, IngredientChangesDTO(name="Соус"))
    if not member:
        with pytest.raises(WorkspaceNotFoundError):
            await kitchen.delete(kimchi.id)

    assert [item.dto for item in kitchen.ingredients.stored.values()] == [kimchi]
    assert kitchen.untouched()


async def test_list_is_bounded_by_the_quota(kitchen: Kitchen) -> None:
    kimchi = kitchen.own("Кимчи")
    kitchen.ingredients.keep("Соль")

    assert await list_local_ingredients(kitchen.access, kitchen.uow) == [kimchi]
    assert kitchen.ingredients.listed == [(kitchen.access.workspace_id, 301)]
    assert kitchen.uow.commits == 0


class BrokenCommitUnitOfWork(FakeCatalogUnitOfWork):
    async def commit(self) -> None:
        raise ConnectionError("connection is lost")


async def test_only_what_was_committed_is_audited(kitchen: Kitchen) -> None:
    kimchi = kitchen.own("Кимчи")
    kitchen.uow = BrokenCommitUnitOfWork(kitchen.ingredients)

    with pytest.raises(ConnectionError):
        await kitchen.create("Соус")
    with pytest.raises(ConnectionError):
        await kitchen.update(kimchi.id, IngredientChangesDTO(name="Рагу"))
    with pytest.raises(ConnectionError):
        await kitchen.delete(kimchi.id)

    assert kitchen.audit.events == []

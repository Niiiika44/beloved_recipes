import inspect
import uuid
from decimal import Decimal

import pytest
from catalog_fakes import (
    FakeCatalogAudit,
    FakeCatalogUnitOfWork,
    FakeGuard,
    FakeIngredients,
    FakeRecipes,
)

from app.core.exceptions import AppError, QuotaExceededError, WorkspaceNotFoundError
from app.modules.catalog.domain.enums import Unit
from app.modules.catalog.domain.exceptions import (
    InvalidActiveTimeError,
    InvalidAmountError,
    InvalidNoteError,
    InvalidRecipeTitleError,
    RecipeNotFoundError,
    TooManyIngredientsError,
    UnknownIngredientError,
)
from app.modules.catalog.domain.quotas import RECIPES_PER_WORKSPACE
from app.modules.catalog.service.dto import RecipeDTO, RecipeInputDTO, RecipeLineInputDTO
from app.modules.catalog.service.recipes import create_recipe, get_recipe
from app.modules.identity.domain.enums import WorkspaceRole
from app.modules.identity.service.dto import WorkspaceAccessDTO


class Kitchen:
    def __init__(self, workspace: bool = True, member: bool = True) -> None:
        self.access = WorkspaceAccessDTO(
            workspace_id=uuid.uuid7(), user_id=uuid.uuid7(), role=WorkspaceRole.MEMBER
        )
        self.ingredients = FakeIngredients()
        self.guard = FakeGuard(workspace, member)
        self.recipes = FakeRecipes(self.ingredients)
        self.uow = FakeCatalogUnitOfWork(self.ingredients, guard=self.guard, recipes=self.recipes)
        self.audit = FakeCatalogAudit()
        self.salt = self.ingredients.keep("Соль")
        self.kimchi = self.ingredients.keep("Кимчи", self.access.workspace_id)
        self.foreign = self.ingredients.keep("Чужое", uuid.uuid7())

    async def create(self, recipe: RecipeInputDTO, quota: int = 500) -> RecipeDTO:
        return await create_recipe(self.access, recipe, self.uow, self.audit, quota)

    def stored(self) -> list[RecipeDTO]:
        return [recipe for _, recipe in self.recipes.stored.values()]

    def untouched(self) -> bool:
        return not self.stored() and self.uow.commits == 0 and self.audit.events == []


def _line(
    ingredient_id: uuid.UUID,
    amount: str | None = "1",
    unit: Unit = Unit.G,
    note: str | None = None,
) -> RecipeLineInputDTO:
    return RecipeLineInputDTO(
        ingredient_id, None if amount is None else Decimal(amount), unit, note
    )


def _recipe(
    *lines: RecipeLineInputDTO, title: str = "Рамен", minutes: int | None = 15
) -> RecipeInputDTO:
    return RecipeInputDTO(title, "Варить", minutes, tuple(lines))


@pytest.fixture
def kitchen() -> Kitchen:
    return Kitchen()


async def test_recipe_is_stored_cleaned_and_audited_after_commit(kitchen: Kitchen) -> None:
    recipe = RecipeInputDTO(
        "  Рамен ",
        "Сва\u00adрить\r\nподать",
        15,
        (
            _line(kitchen.kimchi.id, "0.1", Unit.KG, "  "),
            _line(kitchen.salt.id, None, Unit.TO_TASTE),
        ),
    )

    created = await kitchen.create(recipe)

    assert (created.title, created.instructions, created.active_time_minutes) == (
        "Рамен",
        "Сварить\nподать",
        15,
    )
    assert [
        (line.ingredient, line.amount, line.unit, line.note) for line in created.ingredients
    ] == [
        (kitchen.kimchi, Decimal("0.1"), Unit.KG, None),
        (kitchen.salt, None, Unit.TO_TASTE, None),
    ]
    assert kitchen.stored() == [created]
    assert kitchen.uow.commits == 1
    assert kitchen.audit.events == [
        ("recipe_created", kitchen.access.workspace_id, kitchen.access.user_id, created.id)
    ]


async def test_one_ingredient_may_fill_several_lines(kitchen: Kitchen) -> None:
    created = await kitchen.create(
        _recipe(_line(kitchen.kimchi.id, "100", note="в тесто"), _line(kitchen.kimchi.id, "50"))
    )

    assert [line.ingredient.id for line in created.ingredients] == [kitchen.kimchi.id] * 2


async def test_recipe_may_have_no_ingredients(kitchen: Kitchen) -> None:
    created = await kitchen.create(_recipe(minutes=None))

    assert created.ingredients == ()


@pytest.mark.parametrize(
    ("recipe", "error"),
    [
        (_recipe(title=" "), InvalidRecipeTitleError),
        (_recipe(minutes=0), InvalidActiveTimeError),
        (_recipe(*[_line(uuid.uuid7())] * 41), TooManyIngredientsError),
        (_recipe(_line(uuid.uuid7(), amount=None)), InvalidAmountError),
        (_recipe(_line(uuid.uuid7(), note="я" * 201)), InvalidNoteError),
    ],
    ids=["title", "time", "too_many_lines", "amount", "note"],
)
async def test_form_is_checked_before_the_workspace_is_locked(
    kitchen: Kitchen, recipe: RecipeInputDTO, error: type[AppError]
) -> None:
    with pytest.raises(error):
        await kitchen.create(recipe)

    assert kitchen.guard.calls == []
    assert kitchen.untouched()


@pytest.mark.parametrize(
    ("recipe", "error"),
    [
        (_recipe(_line(uuid.uuid7(), amount=None), title=" ", minutes=0), InvalidRecipeTitleError),
        (_recipe(_line(uuid.uuid7(), amount=None), minutes=0), InvalidActiveTimeError),
        (_recipe(*[_line(uuid.uuid7(), amount=None)] * 41), TooManyIngredientsError),
    ],
    ids=["title_before_time", "time_before_lines", "line_count_before_lines"],
)
async def test_first_problem_in_form_order_is_reported(
    kitchen: Kitchen, recipe: RecipeInputDTO, error: type[AppError]
) -> None:
    with pytest.raises(error):
        await kitchen.create(recipe)


async def test_workspace_is_locked_before_membership(kitchen: Kitchen) -> None:
    await kitchen.create(_recipe(_line(kitchen.kimchi.id)))

    assert kitchen.guard.calls == ["lock_workspace", "hold_membership"]


@pytest.mark.parametrize(
    ("workspace", "member"), [(False, True), (True, False)], ids=["no_workspace", "no_membership"]
)
async def test_nothing_is_written_once_access_is_gone(workspace: bool, member: bool) -> None:
    kitchen = Kitchen(workspace, member)

    with pytest.raises(WorkspaceNotFoundError):
        await kitchen.create(_recipe(_line(kitchen.kimchi.id)))

    assert kitchen.untouched()


async def test_last_free_place_of_the_quota_can_be_taken(kitchen: Kitchen) -> None:
    await kitchen.create(_recipe(), quota=2)
    await kitchen.create(_recipe(), quota=2)

    assert len(kitchen.stored()) == 2


async def test_full_workspace_refuses_a_recipe(kitchen: Kitchen) -> None:
    await kitchen.create(_recipe(), quota=1)

    with pytest.raises(QuotaExceededError) as caught:
        await kitchen.create(_recipe(), quota=1)

    assert (caught.value.quota, caught.value.limit) == ("recipes", 1)
    assert len(kitchen.stored()) == 1
    assert kitchen.uow.commits == 1


def test_default_recipe_quota_is_five_hundred() -> None:
    default = inspect.signature(create_recipe).parameters["quota"].default

    assert default == RECIPES_PER_WORKSPACE == 500


@pytest.mark.parametrize("unknown", ["foreign", "missing"])
async def test_first_line_with_an_ingredient_out_of_reach_is_reported(
    kitchen: Kitchen, unknown: str
) -> None:
    bad = kitchen.foreign.id if unknown == "foreign" else uuid.uuid7()
    recipe = _recipe(
        _line(kitchen.salt.id), _line(kitchen.kimchi.id), _line(bad), _line(uuid.uuid7())
    )

    with pytest.raises(UnknownIngredientError) as caught:
        await kitchen.create(recipe)

    assert caught.value.loc == ("ingredients", 2, "ingredient_id")
    assert kitchen.untouched()


async def test_recipe_is_read_without_any_lock(kitchen: Kitchen) -> None:
    created = await kitchen.create(_recipe(_line(kitchen.kimchi.id)))
    kitchen.guard.calls.clear()

    found = await get_recipe(kitchen.access, created.id, kitchen.uow)

    assert found == created
    assert kitchen.guard.calls == []


async def test_recipe_of_another_workspace_is_not_found(kitchen: Kitchen) -> None:
    created = await kitchen.create(_recipe())
    stranger = WorkspaceAccessDTO(
        workspace_id=uuid.uuid7(), user_id=kitchen.access.user_id, role=WorkspaceRole.OWNER
    )

    with pytest.raises(RecipeNotFoundError):
        await get_recipe(stranger, created.id, kitchen.uow)
    with pytest.raises(RecipeNotFoundError):
        await get_recipe(kitchen.access, uuid.uuid7(), kitchen.uow)

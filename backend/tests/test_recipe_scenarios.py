import inspect
import uuid
from collections.abc import Sequence
from decimal import Decimal

import pytest
from catalog_fakes import (
    FakeCatalogAudit,
    FakeCatalogUnitOfWork,
    FakeGuard,
    FakeImageUrls,
    FakeIngredients,
    FakeRecipes,
    FakeTags,
)

from app.core.exceptions import (
    AppError,
    EditConflictError,
    QuotaExceededError,
    WorkspaceNotFoundError,
)
from app.modules.catalog.domain.enums import ImageStatus, Unit
from app.modules.catalog.domain.exceptions import (
    InvalidActiveTimeError,
    InvalidAmountError,
    InvalidNoteError,
    InvalidRecipeTitleError,
    RecipeNotFoundError,
    TooManyIngredientsError,
    TooManyTagsError,
    UnknownImageError,
    UnknownIngredientError,
    UnknownTagError,
)
from app.modules.catalog.domain.quotas import RECIPES_PER_WORKSPACE
from app.modules.catalog.service.dto import (
    FieldChangeDTO,
    ImageUrlsDTO,
    RecipeChangesDTO,
    RecipeDTO,
    RecipeInputDTO,
    RecipeLineInputDTO,
)
from app.modules.catalog.service.recipes import (
    create_recipe,
    delete_recipe,
    get_recipe,
    update_recipe,
)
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
        self.tags = FakeTags()
        self.images = self.recipes.images
        self.urls = FakeImageUrls()
        self.uow = FakeCatalogUnitOfWork(
            self.ingredients,
            guard=self.guard,
            recipes=self.recipes,
            tags=self.tags,
            images=self.images,
        )
        self.audit = FakeCatalogAudit()
        self.salt = self.ingredients.keep("Соль")
        self.kimchi = self.ingredients.keep("Кимчи", self.access.workspace_id)
        self.foreign = self.ingredients.keep("Чужое", uuid.uuid7())

    def tag_ids(self, count: int) -> list[uuid.UUID]:
        return [
            self.tags.keep(f"тег {number}", self.access.workspace_id).id for number in range(count)
        ]

    async def create(self, recipe: RecipeInputDTO, quota: int = 500) -> RecipeDTO:
        return await create_recipe(self.access, recipe, self.uow, self.audit, self.urls, quota)

    async def update(self, recipe_id: uuid.UUID, changes: RecipeChangesDTO) -> RecipeDTO:
        return await update_recipe(self.access, recipe_id, changes, self.uow, self.audit, self.urls)

    def current(self, recipe_id: uuid.UUID) -> RecipeDTO:
        return self.recipes.stored[recipe_id][1]

    def stored(self) -> list[RecipeDTO]:
        return [recipe for _, recipe in self.recipes.stored.values()]

    def untouched(self) -> bool:
        return not self.stored() and self.untouched_since_setup()

    def untouched_since_setup(self) -> bool:
        return self.uow.commits == 0 and self.audit.events == []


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

    found = await get_recipe(kitchen.access, created.id, kitchen.uow, kitchen.urls)

    assert found == created
    assert kitchen.guard.calls == []


async def test_recipe_of_another_workspace_is_not_found(kitchen: Kitchen) -> None:
    created = await kitchen.create(_recipe())
    stranger = WorkspaceAccessDTO(
        workspace_id=uuid.uuid7(), user_id=kitchen.access.user_id, role=WorkspaceRole.OWNER
    )

    with pytest.raises(RecipeNotFoundError):
        await get_recipe(stranger, created.id, kitchen.uow, kitchen.urls)
    with pytest.raises(RecipeNotFoundError):
        await get_recipe(kitchen.access, uuid.uuid7(), kitchen.uow, kitchen.urls)


def _pair[T](old: T, new: T) -> FieldChangeDTO[T]:
    return FieldChangeDTO(old=old, new=new)


@pytest.fixture
async def ramen(kitchen: Kitchen) -> RecipeDTO:
    created = await kitchen.create(_recipe(_line(kitchen.kimchi.id, "0.1", Unit.KG, "острое")))
    kitchen.audit.events.clear()
    kitchen.guard.calls.clear()
    kitchen.uow.commits = 0
    return created


def _lines(recipe: RecipeDTO) -> tuple[RecipeLineInputDTO, ...]:
    return tuple(
        RecipeLineInputDTO(line.ingredient.id, line.amount, line.unit, line.note)
        for line in recipe.ingredients
    )


async def test_edit_of_one_field_keeps_the_others(kitchen: Kitchen, ramen: RecipeDTO) -> None:
    updated = await kitchen.update(
        ramen.id, RecipeChangesDTO(title=_pair("Рамен", "  Рамен с яйцом "))
    )

    assert updated.title == "Рамен с яйцом"
    assert (updated.instructions, updated.active_time_minutes) == ("Варить", 15)
    assert updated.ingredients == ramen.ingredients
    assert kitchen.current(ramen.id) == updated
    assert kitchen.uow.commits == 1
    assert kitchen.audit.events == [
        ("recipe_updated", kitchen.access.workspace_id, kitchen.access.user_id, ramen.id, "title")
    ]


async def test_new_lines_replace_all_old_ones(kitchen: Kitchen, ramen: RecipeDTO) -> None:
    new = (_line(kitchen.salt.id, None, Unit.TO_TASTE), _line(kitchen.kimchi.id, "2", note=" "))

    updated = await kitchen.update(
        ramen.id, RecipeChangesDTO(ingredients=_pair(_lines(ramen), new))
    )

    assert [(line.ingredient.id, line.note) for line in updated.ingredients] == [
        (kitchen.salt.id, None),
        (kitchen.kimchi.id, None),
    ]
    assert kitchen.audit.events[-1][4:] == ("ingredients",)


async def test_time_can_be_removed_and_lines_emptied(kitchen: Kitchen, ramen: RecipeDTO) -> None:
    changes = RecipeChangesDTO(
        active_time_minutes=_pair(15, None), ingredients=_pair(_lines(ramen), ())
    )

    updated = await kitchen.update(ramen.id, changes)

    assert (updated.active_time_minutes, updated.ingredients) == (None, ())
    assert kitchen.audit.events[-1][4:] == ("active_time_minutes", "ingredients")


async def test_edits_of_different_fields_from_one_reading_both_stay(
    kitchen: Kitchen, ramen: RecipeDTO
) -> None:
    await kitchen.update(ramen.id, RecipeChangesDTO(title=_pair("Рамен", "Рамен с яйцом")))
    await kitchen.update(ramen.id, RecipeChangesDTO(active_time_minutes=_pair(15, 20)))

    current = kitchen.current(ramen.id)
    assert (current.title, current.active_time_minutes) == ("Рамен с яйцом", 20)


async def test_field_changed_meanwhile_stops_the_whole_edit(
    kitchen: Kitchen, ramen: RecipeDTO
) -> None:
    await kitchen.update(ramen.id, RecipeChangesDTO(title=_pair("Рамен", "Рамен с яйцом")))
    before = kitchen.current(ramen.id)
    late = RecipeChangesDTO(title=_pair("Рамен", "Мисо-рамен"), active_time_minutes=_pair(15, 30))

    with pytest.raises(EditConflictError) as caught:
        await kitchen.update(ramen.id, late)

    assert caught.value.fields == ("title",)
    assert kitchen.current(ramen.id) == before
    assert kitchen.uow.commits == 1
    assert len(kitchen.audit.events) == 1


async def test_every_field_changed_meanwhile_is_named(kitchen: Kitchen, ramen: RecipeDTO) -> None:
    await kitchen.update(
        ramen.id,
        RecipeChangesDTO(instructions=_pair("Варить", "Жарить"), active_time_minutes=_pair(15, 5)),
    )

    with pytest.raises(EditConflictError) as caught:
        await kitchen.update(
            ramen.id,
            RecipeChangesDTO(
                instructions=_pair("Варить", "Тушить"), active_time_minutes=_pair(15, 40)
            ),
        )

    assert caught.value.fields == ("instructions", "active_time_minutes")


async def test_old_value_is_compared_as_sent(kitchen: Kitchen, ramen: RecipeDTO) -> None:
    with pytest.raises(EditConflictError):
        await kitchen.update(ramen.id, RecipeChangesDTO(title=_pair(" Рамен ", "Мисо-рамен")))


async def test_value_already_in_place_is_not_a_conflict_and_not_a_write(
    kitchen: Kitchen, ramen: RecipeDTO
) -> None:
    await kitchen.update(ramen.id, RecipeChangesDTO(title=_pair("Рамен", "Мисо-рамен")))
    kitchen.audit.events.clear()

    again = await kitchen.update(ramen.id, RecipeChangesDTO(title=_pair("Рамен", "Мисо-рамен")))
    nothing = await kitchen.update(ramen.id, RecipeChangesDTO())

    assert again == nothing == kitchen.current(ramen.id)
    assert kitchen.recipes.replaced == [ramen.id]
    assert kitchen.uow.commits == 1
    assert kitchen.audit.events == []


async def test_lines_are_compared_by_value(kitchen: Kitchen, ramen: RecipeDTO) -> None:
    old = (_line(kitchen.kimchi.id, "0.100", Unit.KG, "острое"),)
    new = (_line(kitchen.kimchi.id, "0.2", Unit.KG, "острое"),)

    updated = await kitchen.update(ramen.id, RecipeChangesDTO(ingredients=_pair(old, new)))

    assert updated.ingredients[0].amount == Decimal("0.2")


@pytest.mark.parametrize(
    ("changes", "error"),
    [
        (RecipeChangesDTO(title=_pair("Рамен", " ")), InvalidRecipeTitleError),
        (RecipeChangesDTO(active_time_minutes=_pair(15, 0)), InvalidActiveTimeError),
        (
            RecipeChangesDTO(ingredients=_pair((), (_line(uuid.uuid7(), amount=None),))),
            InvalidAmountError,
        ),
    ],
    ids=["title", "time", "amount"],
)
async def test_new_values_are_checked_before_the_workspace_is_locked(
    kitchen: Kitchen, ramen: RecipeDTO, changes: RecipeChangesDTO, error: type[AppError]
) -> None:
    with pytest.raises(error):
        await kitchen.update(ramen.id, changes)

    assert kitchen.guard.calls == []
    assert kitchen.current(ramen.id) == ramen


async def test_edit_locks_the_workspace_before_membership(
    kitchen: Kitchen, ramen: RecipeDTO
) -> None:
    await kitchen.update(ramen.id, RecipeChangesDTO(title=_pair("Рамен", "Мисо-рамен")))

    assert kitchen.guard.calls == ["lock_workspace", "hold_membership"]


async def test_new_line_with_an_ingredient_out_of_reach_is_reported(
    kitchen: Kitchen, ramen: RecipeDTO
) -> None:
    new = (_line(kitchen.salt.id), _line(kitchen.foreign.id))

    with pytest.raises(UnknownIngredientError) as caught:
        await kitchen.update(ramen.id, RecipeChangesDTO(ingredients=_pair(_lines(ramen), new)))

    assert caught.value.loc == ("ingredients", 1, "ingredient_id")
    assert kitchen.current(ramen.id) == ramen


async def test_conflict_is_reported_before_unknown_ingredients(
    kitchen: Kitchen, ramen: RecipeDTO
) -> None:
    stale = (_line(kitchen.salt.id),)

    with pytest.raises(EditConflictError):
        await kitchen.update(
            ramen.id, RecipeChangesDTO(ingredients=_pair(stale, (_line(kitchen.foreign.id),)))
        )


async def test_edit_of_a_missing_recipe_finds_nothing(kitchen: Kitchen, ramen: RecipeDTO) -> None:
    stranger = WorkspaceAccessDTO(
        workspace_id=uuid.uuid7(), user_id=kitchen.access.user_id, role=WorkspaceRole.OWNER
    )
    stale = RecipeChangesDTO(title=_pair("Борщ", "Щи"))

    with pytest.raises(RecipeNotFoundError):
        await kitchen.update(uuid.uuid7(), stale)
    with pytest.raises(RecipeNotFoundError):
        await update_recipe(stranger, ramen.id, stale, kitchen.uow, kitchen.audit, kitchen.urls)

    assert kitchen.current(ramen.id) == ramen


@pytest.mark.parametrize(
    ("workspace", "member"), [(False, True), (True, False)], ids=["no_workspace", "no_membership"]
)
async def test_edit_after_access_is_gone_writes_nothing(workspace: bool, member: bool) -> None:
    kitchen = Kitchen()
    ramen = await kitchen.create(_recipe())
    kitchen.guard.workspace, kitchen.guard.member = workspace, member

    with pytest.raises(WorkspaceNotFoundError):
        await kitchen.update(ramen.id, RecipeChangesDTO(title=_pair("Рамен", "Мисо-рамен")))

    assert kitchen.current(ramen.id) == ramen


async def test_deleted_recipe_is_gone_and_audited(kitchen: Kitchen, ramen: RecipeDTO) -> None:
    await delete_recipe(kitchen.access, ramen.id, kitchen.uow, kitchen.audit)

    assert kitchen.stored() == []
    assert kitchen.uow.commits == 1
    assert kitchen.guard.calls == ["lock_workspace", "hold_membership"]
    assert kitchen.audit.events == [
        ("recipe_deleted", kitchen.access.workspace_id, kitchen.access.user_id, ramen.id)
    ]


async def test_recipe_deleted_before_or_never_here_is_not_found(
    kitchen: Kitchen, ramen: RecipeDTO
) -> None:
    stranger = WorkspaceAccessDTO(
        workspace_id=uuid.uuid7(), user_id=kitchen.access.user_id, role=WorkspaceRole.OWNER
    )
    await delete_recipe(kitchen.access, ramen.id, kitchen.uow, kitchen.audit)
    other = await kitchen.create(_recipe())
    kitchen.audit.events.clear()
    kitchen.uow.commits = 0

    for access, recipe_id in [(kitchen.access, ramen.id), (stranger, other.id)]:
        with pytest.raises(RecipeNotFoundError):
            await delete_recipe(access, recipe_id, kitchen.uow, kitchen.audit)

    assert kitchen.stored() == [other]
    assert kitchen.untouched_since_setup()


@pytest.mark.parametrize(
    ("workspace", "member"), [(False, True), (True, False)], ids=["no_workspace", "no_membership"]
)
async def test_delete_after_access_is_gone_keeps_the_recipe(workspace: bool, member: bool) -> None:
    kitchen = Kitchen()
    ramen = await kitchen.create(_recipe())
    kitchen.guard.workspace, kitchen.guard.member = workspace, member

    with pytest.raises(WorkspaceNotFoundError):
        await delete_recipe(kitchen.access, ramen.id, kitchen.uow, kitchen.audit)

    assert kitchen.stored() == [ramen]


def _tagged(*tag_ids: uuid.UUID) -> RecipeInputDTO:
    return RecipeInputDTO("Рамен", "Варить", 15, (), tag_ids)


def _tags(old: Sequence[uuid.UUID], new: Sequence[uuid.UUID]) -> RecipeChangesDTO:
    return RecipeChangesDTO(tag_ids=_pair(tuple(old), tuple(new)))


async def test_created_recipe_keeps_each_tag_once(kitchen: Kitchen) -> None:
    first, second = kitchen.tag_ids(2)

    created = await kitchen.create(_tagged(second, first, second))

    assert created.tag_ids == (first, second)
    assert kitchen.current(created.id).tag_ids == (first, second)


async def test_unknown_tag_is_reported_at_its_place_in_the_sent_list(kitchen: Kitchen) -> None:
    [own] = kitchen.tag_ids(1)
    foreign = kitchen.tags.keep("Чужой", uuid.uuid7()).id

    for unknown in (foreign, uuid.uuid7()):
        with pytest.raises(UnknownTagError) as caught:
            await kitchen.create(_tagged(own, own, unknown, uuid.uuid7()))
        assert caught.value.loc == ("tag_ids", 2)

    assert kitchen.untouched()


async def test_ten_different_tags_fit_however_many_are_sent(kitchen: Kitchen) -> None:
    tag_ids = kitchen.tag_ids(11)

    created = await kitchen.create(_tagged(*tag_ids[:10], tag_ids[0]))
    kitchen.guard.calls.clear()
    with pytest.raises(TooManyTagsError):
        await kitchen.create(_tagged(*tag_ids))

    assert len(created.tag_ids) == 10
    assert kitchen.guard.calls == []


async def test_edits_of_other_fields_keep_the_tags(kitchen: Kitchen) -> None:
    tag_ids = tuple(kitchen.tag_ids(2))
    recipe = await kitchen.create(_tagged(*tag_ids))

    renamed = await kitchen.update(recipe.id, RecipeChangesDTO(title=_pair("Рамен", "Мисо")))
    refilled = await kitchen.update(
        recipe.id, RecipeChangesDTO(ingredients=_pair((), (_line(kitchen.salt.id),)))
    )

    assert renamed.tag_ids == refilled.tag_ids == tag_ids
    assert kitchen.current(recipe.id).tag_ids == tag_ids


async def test_edit_adds_and_removes_tags_and_is_audited(kitchen: Kitchen) -> None:
    kept, dropped, added = kitchen.tag_ids(3)
    recipe = await kitchen.create(_tagged(kept, dropped))

    updated = await kitchen.update(recipe.id, _tags([kept, dropped], [added, kept]))

    assert updated.tag_ids == (kept, added)
    assert (updated.title, updated.active_time_minutes) == ("Рамен", 15)
    assert kitchen.audit.events[-1][4:] == ("tag_ids",)


async def test_tags_added_by_two_people_from_one_reading_both_stay(kitchen: Kitchen) -> None:
    first, second, third, fourth = kitchen.tag_ids(4)
    recipe = await kitchen.create(_tagged(first, second))

    await kitchen.update(recipe.id, _tags([first, second], [first, second, third]))
    updated = await kitchen.update(recipe.id, _tags([first, second], [second, fourth]))

    assert updated.tag_ids == (second, third, fourth)


async def test_form_with_a_tag_deleted_meanwhile_is_saved_without_it(kitchen: Kitchen) -> None:
    first, second = kitchen.tag_ids(2)
    recipe = await kitchen.create(_tagged())
    gone = uuid.uuid7()

    updated = await kitchen.update(recipe.id, _tags([gone], [gone, first, second]))

    assert updated.tag_ids == (first, second)


async def test_only_added_tags_are_looked_up_and_reported_by_their_place(
    kitchen: Kitchen,
) -> None:
    first, second = kitchen.tag_ids(2)
    recipe = await kitchen.create(_tagged(first))
    before = kitchen.current(recipe.id)
    unknown = uuid.uuid7()

    with pytest.raises(UnknownTagError) as caught:
        await kitchen.update(recipe.id, _tags([first], [first, second, second, unknown]))

    assert caught.value.loc == ("tag_ids", 3)
    assert kitchen.tags.looked_up[-1] == {second, unknown}
    assert kitchen.current(recipe.id) == before


async def test_limit_of_tags_applies_to_the_merged_set(kitchen: Kitchen) -> None:
    tag_ids = kitchen.tag_ids(12)
    recipe = await kitchen.create(_tagged(*tag_ids[:9]))

    full = await kitchen.update(recipe.id, _tags([], [tag_ids[9]]))
    with pytest.raises(TooManyTagsError):
        await kitchen.update(recipe.id, _tags([], [tag_ids[10]]))
    swapped = await kitchen.update(recipe.id, _tags([tag_ids[0]], [tag_ids[11]]))

    assert len(full.tag_ids) == 10
    assert set(swapped.tag_ids) == {*tag_ids[1:10], tag_ids[11]}


async def test_same_tags_in_another_order_are_not_an_edit(kitchen: Kitchen) -> None:
    first, second = kitchen.tag_ids(2)
    recipe = await kitchen.create(_tagged(first, second))
    kitchen.uow.commits = 0
    kitchen.audit.events.clear()

    reordered = await kitchen.update(recipe.id, _tags([first, second], [second, first]))
    already_there = await kitchen.update(recipe.id, _tags([first], [first, second]))

    assert reordered == already_there == recipe
    assert kitchen.recipes.replaced == []
    assert kitchen.uow.commits == 0
    assert kitchen.audit.events == []


async def test_conflict_is_reported_before_too_many_tags(kitchen: Kitchen) -> None:
    recipe = await kitchen.create(_tagged())
    changes = RecipeChangesDTO(
        title=_pair("Борщ", "Щи"), tag_ids=_pair((), tuple(kitchen.tag_ids(11)))
    )

    with pytest.raises(EditConflictError) as caught:
        await kitchen.update(recipe.id, changes)

    assert caught.value.fields == ("title",)


async def test_search_title_follows_the_title(kitchen: Kitchen) -> None:
    recipe = await kitchen.create(_recipe(title=" Салат «Оливье» "))
    created_key = kitchen.recipes.search_titles[recipe.id]

    await kitchen.update(recipe.id, RecipeChangesDTO(title=_pair("Салат «Оливье»", "Ёжики")))
    renamed_key = kitchen.recipes.search_titles[recipe.id]
    await kitchen.update(recipe.id, RecipeChangesDTO(active_time_minutes=_pair(15, 20)))

    assert (created_key, renamed_key) == (" салат оливье", " ежики")
    assert kitchen.recipes.search_titles[recipe.id] == " ежики"


def _photo(kitchen: Kitchen, status: ImageStatus = ImageStatus.PENDING) -> uuid.UUID:
    return kitchen.images.keep(kitchen.access.workspace_id, status).id


def _with_photo(image_id: uuid.UUID | None) -> RecipeInputDTO:
    return RecipeInputDTO("Рамен", "", None, (), image_id=image_id)


def _swap(old: uuid.UUID | None, new: uuid.UUID | None) -> RecipeChangesDTO:
    return RecipeChangesDTO(image_id=FieldChangeDTO(old, new))


@pytest.mark.parametrize(
    "status", [ImageStatus.AWAITING_UPLOAD, ImageStatus.PENDING, ImageStatus.READY]
)
async def test_recipe_takes_an_image_without_waiting_for_its_processing(
    kitchen: Kitchen, status: ImageStatus
) -> None:
    image_id = _photo(kitchen, status)

    created = await kitchen.create(_with_photo(image_id))
    opened = await get_recipe(kitchen.access, created.id, kitchen.uow, kitchen.urls)

    assert created.image is not None
    assert (created.image.id, created.image.status) == (image_id, status)
    ready = ImageUrlsDTO(small=f"small/{image_id}", large=f"large/{image_id}")
    assert created.image.urls == (ready if status is ImageStatus.READY else None)
    assert opened == created


@pytest.mark.parametrize("status", [ImageStatus.FAILED, ImageStatus.DELETING])
async def test_unusable_image_is_unknown(kitchen: Kitchen, status: ImageStatus) -> None:
    foreign = kitchen.images.keep(uuid.uuid7(), ImageStatus.READY).id

    for image_id in (_photo(kitchen, status), foreign, uuid.uuid7()):
        with pytest.raises(UnknownImageError) as refused:
            await kitchen.create(_with_photo(image_id))
        assert refused.value.loc == ("image_id",)

    assert kitchen.untouched()


async def test_replaced_image_is_released_and_the_new_one_is_not(kitchen: Kitchen) -> None:
    old, new = _photo(kitchen), _photo(kitchen)
    recipe = await kitchen.create(_with_photo(old))

    updated = await kitchen.update(recipe.id, _swap(old, new))

    assert updated.image is not None
    assert updated.image.id == new
    assert kitchen.images.released == [old]
    assert kitchen.audit.events[-1][-1] == "image_id"


async def test_removed_image_is_released(kitchen: Kitchen) -> None:
    old = _photo(kitchen)
    recipe = await kitchen.create(_with_photo(old))

    updated = await kitchen.update(recipe.id, _swap(old, None))

    assert updated.image is None
    assert kitchen.images.released == [old]


async def test_deleted_recipe_releases_its_image(kitchen: Kitchen) -> None:
    image_id = _photo(kitchen)
    recipe = await kitchen.create(_with_photo(image_id))

    await delete_recipe(kitchen.access, recipe.id, kitchen.uow, kitchen.audit)

    assert kitchen.images.released == [image_id]


async def test_edit_of_another_field_keeps_even_a_failed_image(kitchen: Kitchen) -> None:
    image_id = _photo(kitchen)
    recipe = await kitchen.create(_with_photo(image_id))
    kitchen.images.set_status(image_id, ImageStatus.FAILED)

    updated = await kitchen.update(
        recipe.id, RecipeChangesDTO(title=FieldChangeDTO("Рамен", "Мисо-рамен"))
    )

    assert updated.image is not None
    assert updated.image.status is ImageStatus.FAILED
    assert kitchen.images.released == []


async def test_image_changed_by_someone_else_is_a_conflict(kitchen: Kitchen) -> None:
    recipe = await kitchen.create(_with_photo(_photo(kitchen)))

    with pytest.raises(EditConflictError) as refused:
        await kitchen.update(recipe.id, _swap(None, _photo(kitchen)))

    assert refused.value.fields == ("image_id",)

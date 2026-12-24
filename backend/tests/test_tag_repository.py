import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import dispose_engine, get_engine, get_session_factory
from app.core.text import search_key
from app.modules.catalog.infrastructure.models import Tag
from app.modules.catalog.infrastructure.repositories.recipes import SqlRecipeRepository
from app.modules.catalog.infrastructure.repositories.tags import SqlTagRepository
from app.modules.catalog.service.dto import RecipeInputDTO, TagDTO, TagUsageDTO
from app.modules.identity.infrastructure.models import User, Workspace


@pytest.fixture
async def session(migrated_schema: None) -> AsyncIterator[AsyncSession]:
    get_engine.cache_clear()
    get_session_factory.cache_clear()

    async with get_session_factory()() as opened:
        yield opened
        await opened.rollback()

    await dispose_engine()


async def _workspace(session: AsyncSession) -> uuid.UUID:
    workspace = Workspace(name="Дом")
    session.add(workspace)
    await session.flush()
    return workspace.id


async def _user(session: AsyncSession) -> uuid.UUID:
    user = User(email=f"{uuid.uuid4().hex}@example.com", display_name="Cook")
    session.add(user)
    await session.flush()
    return user.id


async def _tag(session: AsyncSession, workspace_id: uuid.UUID, name: str) -> TagDTO:
    tag = Tag(name=name, search_name=search_key(name), workspace_id=workspace_id)
    session.add(tag)
    await session.flush()
    return TagDTO(id=tag.id, name=name)


async def _recipe(session: AsyncSession, workspace_id: uuid.UUID, *tags: TagDTO) -> uuid.UUID:
    recipe = RecipeInputDTO("Рамен", "", None, (), tuple(tag.id for tag in tags))
    created = await SqlRecipeRepository(session).create(
        workspace_id, await _user(session), recipe, " рецепт"
    )
    return created.id


async def test_created_tag_is_stored_with_its_key_and_author(session: AsyncSession) -> None:
    workspace_id, author = await _workspace(session), await _user(session)
    repository = SqlTagRepository(session)

    created = await repository.create(workspace_id, author, "Ёжик", "ежик")

    stored = (
        await session.execute(
            select(Tag.name, Tag.search_name, Tag.workspace_id, Tag.created_by).where(
                Tag.id == created.id
            )
        )
    ).one()
    assert created.name == "Ёжик"
    assert tuple(stored) == ("Ёжик", "ежик", workspace_id, author)
    assert await repository.get(workspace_id, created.id) == created


async def test_tag_is_found_by_its_exact_key_in_its_workspace(session: AsyncSession) -> None:
    workspace_id, other = await _workspace(session), await _workspace(session)
    breakfast = await _tag(session, workspace_id, "Завтрак")
    repository = SqlTagRepository(session)

    assert await repository.find_by_key(workspace_id, "завтрак") == breakfast.id
    assert await repository.find_by_key(workspace_id, "Завтрак") is None
    assert await repository.find_by_key(other, "завтрак") is None


async def test_tags_are_seen_and_counted_only_in_their_workspace(session: AsyncSession) -> None:
    workspace_id, other = await _workspace(session), await _workspace(session)
    breakfast = await _tag(session, workspace_id, "Завтрак")
    await _tag(session, workspace_id, "Обед")
    await _tag(session, other, "Завтрак")
    repository = SqlTagRepository(session)

    assert await repository.count(workspace_id) == 2
    assert await repository.count(other) == 1
    assert await repository.get(other, breakfast.id) is None
    assert len(await repository.list_all(other, 101)) == 1


async def test_rename_changes_only_the_given_tag(session: AsyncSession) -> None:
    workspace_id = await _workspace(session)
    breakfast = await _tag(session, workspace_id, "Завтрак")
    lunch = await _tag(session, workspace_id, "Обед")
    long_ago = datetime(2026, 1, 1, tzinfo=UTC)
    await session.execute(update(Tag).values(updated_at=long_ago))
    repository = SqlTagRepository(session)

    renamed = await repository.rename(breakfast.id, "Ланч", "ланч")

    assert renamed == TagDTO(id=breakfast.id, name="Ланч")
    assert await repository.find_by_key(workspace_id, "ланч") == breakfast.id
    assert await repository.find_by_key(workspace_id, "завтрак") is None
    assert await repository.get(workspace_id, lunch.id) == lunch
    stamped = await session.scalar(select(Tag.updated_at).where(Tag.id == breakfast.id))
    assert stamped is not None
    assert stamped > long_ago


async def test_tag_is_deleted_only_from_its_workspace(session: AsyncSession) -> None:
    workspace_id, other = await _workspace(session), await _workspace(session)
    breakfast = await _tag(session, workspace_id, "Завтрак")
    lunch = await _tag(session, workspace_id, "Обед")
    repository = SqlTagRepository(session)

    assert not await repository.delete(other, breakfast.id)
    assert await repository.get(workspace_id, breakfast.id) == breakfast
    assert await repository.delete(workspace_id, breakfast.id)
    assert not await repository.delete(workspace_id, breakfast.id)
    assert await repository.get(workspace_id, lunch.id) == lunch


async def test_tags_are_listed_in_russian_alphabetical_order(session: AsyncSession) -> None:
    workspace_id = await _workspace(session)
    for name in ["Tabasco", "Иванушка", "Ёжик", "Иван-чай", "Еда"]:
        await _tag(session, workspace_id, name)
    repository = SqlTagRepository(session)

    listed = await repository.list_all(workspace_id, 101)

    assert [usage.tag.name for usage in listed] == [
        "Еда",
        "Ёжик",
        "Иван-чай",
        "Иванушка",
        "Tabasco",
    ]
    assert await repository.list_all(workspace_id, 2) == listed[:2]


async def test_list_counts_recipes_and_keeps_unused_tags(session: AsyncSession) -> None:
    workspace_id = await _workspace(session)
    quick = await _tag(session, workspace_id, "Быстро")
    breakfast = await _tag(session, workspace_id, "Завтрак")
    unused = await _tag(session, workspace_id, "Обед")
    await _recipe(session, workspace_id, quick, breakfast)
    dropped = await _recipe(session, workspace_id, quick)
    repository = SqlTagRepository(session)

    assert await repository.list_all(workspace_id, 101) == [
        TagUsageDTO(quick, 2),
        TagUsageDTO(breakfast, 1),
        TagUsageDTO(unused, 0),
    ]
    await SqlRecipeRepository(session).delete(workspace_id, dropped)
    assert (await repository.list_all(workspace_id, 101))[0] == TagUsageDTO(quick, 1)


async def test_existing_tags_are_only_those_of_the_workspace(session: AsyncSession) -> None:
    workspace_id, other = await _workspace(session), await _workspace(session)
    own = await _tag(session, workspace_id, "Завтрак")
    foreign = await _tag(session, other, "Обед")
    repository = SqlTagRepository(session)

    found = await repository.find_existing(workspace_id, {own.id, foreign.id, uuid.uuid7()})

    assert found == {own.id}
    assert await repository.find_existing(workspace_id, ()) == set()

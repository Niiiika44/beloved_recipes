import json
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from redis.asyncio import Redis
from sqlalchemy import delete

from app.core.config import get_settings
from app.core.db import get_session_factory
from app.core.rate_limit import RedisRateLimiter
from app.core.redis import get_redis
from app.modules.catalog.infrastructure.models import IngredientCategory
from app.modules.identity.infrastructure.models import User
from app.modules.identity.infrastructure.redis_session_store import RedisSessionStore
from app.modules.identity.routes.dependencies import get_rate_limiter

CATEGORIES = "/api/v1/categories"
PROBLEM_JSON = "application/problem+json"
SEED_SNAPSHOT = Path(__file__).resolve().parents[1] / "alembic/versions/data/0012_ingredients.json"
LAST_POSITION = 900


@pytest.fixture
async def headers(app: FastAPI) -> dict[str, str]:
    async with get_session_factory()() as session:
        user = User(email="cook@example.com", display_name="Cook", nickname=None)
        session.add(user)
        await session.commit()
    settings = get_settings().session
    store = RedisSessionStore(
        client=get_redis(),
        idle_ttl_seconds=settings.idle_ttl_seconds,
        absolute_ttl_seconds=settings.absolute_ttl_seconds,
        operation_timeout_seconds=settings.operation_timeout_seconds,
        now=lambda: datetime.now(UTC),
    )
    token = await store.create(user.id, user.credentials_version)
    return {"Cookie": f"{settings.cookie_name}={token}"}


@pytest.fixture
async def categories_in_one_position(app: FastAPI) -> AsyncIterator[None]:
    names = ["Tabasco", "Иванушка", "Иван чай", "Ёжик", "Еда"]
    async with get_session_factory()() as session:
        session.add_all(
            IngredientCategory(id=uuid.uuid7(), name=name, position=LAST_POSITION) for name in names
        )
        await session.commit()

    yield

    async with get_session_factory()() as session:
        await session.execute(
            delete(IngredientCategory).where(IngredientCategory.position == LAST_POSITION)
        )
        await session.commit()


def _by_id(items: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {item["id"]: item for item in items}


async def test_lists_every_seeded_category_to_a_user_without_nickname(
    client: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    response = await client.get(CATEGORIES, headers=headers)

    expected = json.loads(SEED_SNAPSHOT.read_text(encoding="utf-8"))["categories"]
    body = response.json()
    assert response.status_code == 200
    assert set(body) == {"items"}
    assert len(body["items"]) == len(expected)
    assert _by_id(body["items"]) == _by_id(expected)


async def test_categories_go_by_position(
    client: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    response = await client.get(CATEGORIES, headers=headers)

    positions = [item["position"] for item in response.json()["items"]]
    assert positions == sorted(positions)
    assert len(set(positions)) > 1


@pytest.mark.usefixtures("categories_in_one_position")
async def test_categories_in_one_position_go_by_the_russian_alphabet(
    client: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    response = await client.get(CATEGORIES, headers=headers)

    names = [item["name"] for item in response.json()["items"] if item["position"] == LAST_POSITION]
    assert names == ["Еда", "Ёжик", "Иван чай", "Иванушка", "Tabasco"]


async def test_browser_may_keep_categories_for_an_hour(
    client: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    response = await client.get(CATEGORIES, headers=headers)

    assert response.headers["cache-control"] == "private, max-age=3600"


async def test_categories_need_a_session(client: httpx.AsyncClient) -> None:
    response = await client.get(CATEGORIES)

    assert response.status_code == 401
    assert response.headers["content-type"] == PROBLEM_JSON
    assert response.headers["cache-control"] == "no-store"


async def test_unavailable_rate_limiter_is_not_cached(
    app: FastAPI, client: httpx.AsyncClient, headers: dict[str, str], dead_redis: Redis
) -> None:
    app.dependency_overrides[get_rate_limiter] = lambda: RedisRateLimiter(
        client=dead_redis, operation_timeout_seconds=0.2
    )

    response = await client.get(CATEGORIES, headers=headers)

    assert response.status_code == 503
    assert response.headers["cache-control"] == "no-store"


def test_openapi_documents_categories(app: FastAPI) -> None:
    schema = app.openapi()
    operation = schema["paths"][CATEGORIES]["get"]
    item = schema["components"]["schemas"]["CategoryResponse"]

    assert set(schema["paths"][CATEGORIES]) == {"get"}
    assert operation["summary"]
    assert set(operation["responses"]) == {"200", "401", "429", "503"}
    assert set(item["required"]) == {"id", "name", "parent_id", "position"}

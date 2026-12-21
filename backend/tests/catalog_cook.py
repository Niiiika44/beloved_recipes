import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx

from app.core.config import get_settings
from app.core.db import get_session_factory
from app.core.redis import get_redis
from app.core.text import search_key
from app.modules.catalog.infrastructure.models import Ingredient
from app.modules.identity.domain.enums import WorkspaceRole
from app.modules.identity.infrastructure.models import Membership, User, Workspace
from app.modules.identity.infrastructure.redis_session_store import RedisSessionStore

INGREDIENTS = "/api/v1/workspaces/{workspace_id}/ingredients"


@dataclass(frozen=True)
class Cook:
    user_id: uuid.UUID
    workspace_id: uuid.UUID
    headers: dict[str, str]
    client: httpx.AsyncClient

    @property
    def path(self) -> str:
        return INGREDIENTS.format(workspace_id=self.workspace_id)

    async def search(self, workspace_id: uuid.UUID | str | None = None, **params: Any) -> Any:
        path = INGREDIENTS.format(workspace_id=workspace_id or self.workspace_id)
        return await self.client.get(path, params=params, headers=self.headers)

    async def names(self, q: str, **params: Any) -> list[str]:
        response = await self.search(q=q, **params)
        assert response.status_code == 200
        return [item["name"] for item in response.json()["items"]]

    async def send(
        self, method: str, path: str, json: Any = None, key: str | None = None
    ) -> httpx.Response:
        headers = self.headers if key is None else {**self.headers, "Idempotency-Key": key}
        return await self.client.request(method, path, json=json, headers=headers)


async def new_cook(client: httpx.AsyncClient, nickname: str | None) -> Cook:
    async with get_session_factory()() as session:
        user = User(email=f"{uuid.uuid4().hex}@example.com", display_name="Cook", nickname=nickname)
        workspace = Workspace(name="Дом")
        session.add_all([user, workspace])
        await session.flush()
        session.add(
            Membership(user_id=user.id, workspace_id=workspace.id, role=WorkspaceRole.OWNER)
        )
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
    return Cook(user.id, workspace.id, {"Cookie": f"{settings.cookie_name}={token}"}, client)


async def add_local(cook: Cook, name: str) -> uuid.UUID:
    async with get_session_factory()() as session:
        ingredient = Ingredient(
            name=name, search_name=search_key(name), workspace_id=cook.workspace_id
        )
        session.add(ingredient)
        await session.commit()
        return ingredient.id

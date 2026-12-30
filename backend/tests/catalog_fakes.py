import asyncio
import uuid
from collections.abc import Callable, Collection, Generator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import timedelta
from pathlib import Path
from types import TracebackType
from typing import Self
from uuid import UUID

from app.core.exceptions import DependencyUnavailableError
from app.core.limits import RateLimit
from app.core.queues import QueueStateDTO
from app.core.text import search_key
from app.modules.catalog.domain.enums import ImageStatus, RecipeSort, Unit
from app.modules.catalog.service.dto import (
    CategoryDTO,
    DoomedImageDTO,
    ImageDTO,
    ImageJobDTO,
    ImageUrlsDTO,
    IngredientDTO,
    IngredientMatchDTO,
    RecipeCursorDTO,
    RecipeDTO,
    RecipeFiltersDTO,
    RecipeInputDTO,
    RecipeLineDTO,
    RecipeSummaryDTO,
    TagDTO,
    TagUsageDTO,
    UploadTicketDTO,
)
from app.modules.catalog.service.ports.category_repository import CategoryRepository
from app.modules.catalog.service.ports.image_repository import ImageRepository
from app.modules.catalog.service.ports.image_telemetry import ImageOutcome
from app.modules.catalog.service.ports.ingredient_repository import IngredientRepository
from app.modules.catalog.service.ports.recipe_repository import RecipeRepository
from app.modules.catalog.service.ports.tag_repository import TagRepository
from app.modules.catalog.service.ports.workspace_guard import WorkspaceGuard


class FakeCategories:
    def __init__(self, known: Collection[UUID] = ()) -> None:
        self.known = set(known)

    async def list_all(self) -> list[CategoryDTO]:
        return []

    async def exists(self, category_id: UUID) -> bool:
        return category_id in self.known


@dataclass(frozen=True)
class StoredIngredient:
    dto: IngredientDTO
    search_name: str
    workspace_id: UUID | None = None
    created_by: UUID | None = None


class FakeIngredients:
    def __init__(self, matches: Sequence[IngredientMatchDTO] = ()) -> None:
        self.matches = list(matches)
        self.searches: list[tuple[UUID, str, int]] = []
        self.stored: dict[UUID, StoredIngredient] = {}
        self.aliases: dict[str, UUID] = {}
        self.listed: list[tuple[UUID, int]] = []
        self.used: set[UUID] = set()

    async def search(self, workspace_id: UUID, prefix: str, limit: int) -> list[IngredientMatchDTO]:
        self.searches.append((workspace_id, prefix, limit))
        return list(self.matches)

    def keep(
        self,
        name: str,
        workspace_id: UUID | None = None,
        category_id: UUID | None = None,
        default_unit: Unit | None = None,
    ) -> IngredientDTO:
        dto = IngredientDTO(
            id=uuid.uuid7(),
            name=name,
            category_id=category_id,
            default_unit=default_unit,
            is_local=workspace_id is not None,
        )
        self.stored[dto.id] = StoredIngredient(dto, search_key(name), workspace_id)
        return dto

    def _local(self, workspace_id: UUID) -> list[StoredIngredient]:
        return [item for item in self.stored.values() if item.workspace_id == workspace_id]

    async def find_conflict(self, workspace_id: UUID, search_name: str) -> UUID | None:
        for item in self.stored.values():
            if item.search_name == search_name and item.workspace_id in (None, workspace_id):
                return item.dto.id
        return self.aliases.get(search_name)

    async def count_local(self, workspace_id: UUID) -> int:
        return len(self._local(workspace_id))

    async def create_local(
        self,
        workspace_id: UUID,
        user_id: UUID,
        name: str,
        search_name: str,
        category_id: UUID | None,
        default_unit: Unit | None,
    ) -> UUID:
        if any(item.search_name == search_name for item in self._local(workspace_id)):
            raise AssertionError(f"{search_name} is created twice")
        dto = IngredientDTO(
            id=uuid.uuid7(),
            name=name,
            category_id=category_id,
            default_unit=default_unit,
            is_local=True,
        )
        self.stored[dto.id] = StoredIngredient(dto, search_name, workspace_id, user_id)
        return dto.id

    async def get_local_for_update(
        self, workspace_id: UUID, ingredient_id: UUID
    ) -> IngredientDTO | None:
        item = self.stored.get(ingredient_id)
        return item.dto if item is not None and item.workspace_id == workspace_id else None

    async def is_global(self, ingredient_id: UUID) -> bool:
        item = self.stored.get(ingredient_id)
        return item is not None and item.workspace_id is None

    async def update_local(
        self,
        ingredient_id: UUID,
        name: str,
        search_name: str,
        category_id: UUID | None,
        default_unit: Unit | None,
    ) -> IngredientDTO:
        item = self.stored[ingredient_id]
        dto = replace(item.dto, name=name, category_id=category_id, default_unit=default_unit)
        self.stored[ingredient_id] = replace(item, dto=dto, search_name=search_name)
        return dto

    async def delete_local(self, ingredient_id: UUID) -> None:
        del self.stored[ingredient_id]

    async def list_local(self, workspace_id: UUID, limit: int) -> list[IngredientDTO]:
        self.listed.append((workspace_id, limit))
        return [item.dto for item in self._local(workspace_id)][:limit]

    async def find_usable(self, workspace_id: UUID, ingredient_ids: Collection[UUID]) -> set[UUID]:
        return {
            ingredient_id
            for ingredient_id in ingredient_ids
            if ingredient_id in self.stored
            and self.stored[ingredient_id].workspace_id in (None, workspace_id)
        }

    async def is_used(self, ingredient_id: UUID) -> bool:
        return ingredient_id in self.used


class FakeRecipes:
    def __init__(self, ingredients: FakeIngredients) -> None:
        self.ingredients = ingredients
        self.stored: dict[UUID, tuple[UUID, RecipeDTO]] = {}
        self.replaced: list[UUID] = []
        self.search_titles: dict[UUID, str] = {}
        self.summaries: list[RecipeSummaryDTO] = []
        self.asked: list[tuple[object, ...]] = []
        self.images = FakeImages()

    async def list_page(
        self,
        workspace_id: UUID,
        sort: RecipeSort,
        filters: RecipeFiltersDTO,
        words: tuple[str, ...],
        after: RecipeCursorDTO | None,
        limit: int,
    ) -> list[RecipeSummaryDTO]:
        self.asked.append((workspace_id, sort, filters, words, after, limit))
        return self.summaries[:limit]

    async def find_used_images(self, image_ids: Collection[UUID]) -> set[UUID]:
        raise NotImplementedError

    async def count(self, workspace_id: UUID) -> int:
        return sum(1 for owner, _ in self.stored.values() if owner == workspace_id)

    def _build(self, recipe_id: UUID, recipe: RecipeInputDTO) -> RecipeDTO:
        lines = tuple(
            RecipeLineDTO(
                ingredient=self.ingredients.stored[line.ingredient_id].dto,
                amount=line.amount,
                unit=line.unit,
                note=line.note,
            )
            for line in recipe.ingredients
        )
        return RecipeDTO(
            id=recipe_id,
            title=recipe.title,
            instructions=recipe.instructions,
            active_time_minutes=recipe.active_time_minutes,
            ingredients=lines,
            tag_ids=tuple(sorted(recipe.tag_ids)),
            image=None if recipe.image_id is None else self.images.stored[recipe.image_id][1],
        )

    async def create(
        self, workspace_id: UUID, user_id: UUID, recipe: RecipeInputDTO, search_title: str
    ) -> RecipeDTO:
        created = self._build(uuid.uuid7(), recipe)
        self.search_titles[created.id] = search_title
        self.stored[created.id] = (workspace_id, created)
        self.ingredients.used.update(line.ingredient_id for line in recipe.ingredients)
        return created

    async def replace(
        self, recipe_id: UUID, recipe: RecipeInputDTO, search_title: str
    ) -> RecipeDTO:
        self.search_titles[recipe_id] = search_title
        workspace_id, _ = self.stored[recipe_id]
        replaced = self._build(recipe_id, recipe)
        self.stored[recipe_id] = (workspace_id, replaced)
        self.replaced.append(recipe_id)
        return replaced

    async def get(self, workspace_id: UUID, recipe_id: UUID) -> RecipeDTO | None:
        owner, recipe = self.stored.get(recipe_id, (None, None))
        return recipe if owner == workspace_id else None

    async def delete(self, workspace_id: UUID, recipe_id: UUID) -> bool:
        if await self.get(workspace_id, recipe_id) is None:
            return False
        del self.stored[recipe_id]
        return True


@dataclass(frozen=True)
class StoredTag:
    dto: TagDTO
    search_name: str
    workspace_id: UUID
    created_by: UUID | None = None


class FakeTags:
    def __init__(self) -> None:
        self.stored: dict[UUID, StoredTag] = {}
        self.listed: list[tuple[UUID, int]] = []
        self.looked_up: list[set[UUID]] = []

    def keep(self, name: str, workspace_id: UUID) -> TagDTO:
        dto = TagDTO(id=uuid.uuid7(), name=name)
        self.stored[dto.id] = StoredTag(dto, search_key(name), workspace_id)
        return dto

    async def count(self, workspace_id: UUID) -> int:
        return sum(1 for tag in self.stored.values() if tag.workspace_id == workspace_id)

    async def find_by_key(self, workspace_id: UUID, search_name: str) -> UUID | None:
        for tag in self.stored.values():
            if tag.workspace_id == workspace_id and tag.search_name == search_name:
                return tag.dto.id
        return None

    async def create(
        self, workspace_id: UUID, user_id: UUID, name: str, search_name: str
    ) -> TagDTO:
        if await self.find_by_key(workspace_id, search_name) is not None:
            raise AssertionError(f"{search_name} is created twice")
        dto = TagDTO(id=uuid.uuid7(), name=name)
        self.stored[dto.id] = StoredTag(dto, search_name, workspace_id, user_id)
        return dto

    async def get(self, workspace_id: UUID, tag_id: UUID) -> TagDTO | None:
        tag = self.stored.get(tag_id)
        return tag.dto if tag is not None and tag.workspace_id == workspace_id else None

    async def rename(self, tag_id: UUID, name: str, search_name: str) -> TagDTO:
        dto = TagDTO(id=tag_id, name=name)
        self.stored[tag_id] = replace(self.stored[tag_id], dto=dto, search_name=search_name)
        return dto

    async def delete(self, workspace_id: UUID, tag_id: UUID) -> bool:
        if await self.get(workspace_id, tag_id) is None:
            return False
        del self.stored[tag_id]
        return True

    async def list_all(self, workspace_id: UUID, limit: int) -> list[TagUsageDTO]:
        self.listed.append((workspace_id, limit))
        own = [tag.dto for tag in self.stored.values() if tag.workspace_id == workspace_id]
        return [TagUsageDTO(tag=dto, recipe_count=0) for dto in own][:limit]

    async def find_existing(self, workspace_id: UUID, tag_ids: Collection[UUID]) -> set[UUID]:
        self.looked_up.append(set(tag_ids))
        return {i for i in tag_ids if await self.get(workspace_id, i) is not None}


class FakeImages:
    def __init__(self) -> None:
        self.stored: dict[UUID, tuple[UUID, ImageDTO]] = {}
        self.marked: list[UUID] = []
        self.jobs: list[ImageJobDTO] = []
        self.claims: list[tuple[int, timedelta]] = []
        self.ready: list[tuple[UUID, int, int, int]] = []
        self.retried: list[tuple[UUID, timedelta, str]] = []
        self.failed: list[tuple[UUID, str]] = []
        self.still_pending = True
        self.released: list[UUID] = []

    def keep(
        self,
        workspace_id: UUID,
        status: ImageStatus = ImageStatus.AWAITING_UPLOAD,
        declared_bytes: int = 1024,
    ) -> ImageDTO:
        image = ImageDTO(id=uuid.uuid7(), status=status, declared_bytes=declared_bytes)
        self.stored[image.id] = (workspace_id, image)
        return image

    def set_status(self, image_id: UUID, status: ImageStatus) -> None:
        workspace_id, image = self.stored[image_id]
        self.stored[image_id] = (workspace_id, replace(image, status=status))

    async def used_bytes(self, workspace_id: UUID, pending_estimate: int) -> int:
        waiting = (ImageStatus.AWAITING_UPLOAD, ImageStatus.PENDING)
        return sum(
            pending_estimate
            for owner, image in self.stored.values()
            if owner == workspace_id and image.status in waiting
        )

    async def create(self, workspace_id: UUID, user_id: UUID, declared_bytes: int) -> UUID:
        return self.keep(workspace_id, declared_bytes=declared_bytes).id

    async def get(self, workspace_id: UUID, image_id: UUID) -> ImageDTO | None:
        owner, image = self.stored.get(image_id, (None, None))
        return image if owner == workspace_id else None

    async def mark_uploaded(self, workspace_id: UUID, image_id: UUID) -> bool:
        image = await self.get(workspace_id, image_id)
        if image is None or image.status is not ImageStatus.AWAITING_UPLOAD:
            return False
        self.set_status(image_id, ImageStatus.PENDING)
        self.marked.append(image_id)
        return True

    async def lock_attachable(self, workspace_id: UUID, image_id: UUID) -> bool:
        image = await self.get(workspace_id, image_id)
        return image is not None and image.status in (
            ImageStatus.AWAITING_UPLOAD,
            ImageStatus.PENDING,
            ImageStatus.READY,
        )

    async def release(self, image_id: UUID) -> None:
        self.released.append(image_id)

    async def claim(self, batch: int, lease: timedelta) -> list[ImageJobDTO]:
        self.claims.append((batch, lease))
        taken, self.jobs = self.jobs[:batch], self.jobs[batch:]
        return taken

    async def mark_ready(self, image_id: UUID, size: int, width: int, height: int) -> bool:
        self.ready.append((image_id, size, width, height))
        return self.still_pending

    async def retry(self, image_id: UUID, delay: timedelta, error: str) -> None:
        self.retried.append((image_id, delay, error))

    async def queue_state(self) -> QueueStateDTO:
        raise NotImplementedError

    async def fail(self, image_id: UUID, error: str) -> None:
        self.failed.append((image_id, error))

    async def lock_abandoned(self, age: timedelta, limit: int) -> list[UUID]:
        raise NotImplementedError

    async def reject_uploads(self, image_ids: Collection[UUID], error: str) -> None:
        raise NotImplementedError

    async def lock_detached(self, rest: timedelta, limit: int) -> list[UUID]:
        raise NotImplementedError

    async def mark_deleting(self, image_ids: Collection[UUID]) -> None:
        raise NotImplementedError

    async def list_deleting(self, after: UUID | None, limit: int) -> list[DoomedImageDTO]:
        raise NotImplementedError

    async def delete(self, image_ids: Collection[UUID]) -> None:
        raise NotImplementedError


class FakeGuard:
    def __init__(self, workspace: bool = True, member: bool = True) -> None:
        self.workspace = workspace
        self.member = member
        self.calls: list[str] = []

    async def lock_workspace(self, workspace_id: UUID) -> bool:
        self.calls.append("lock_workspace")
        return self.workspace

    async def hold_membership(self, workspace_id: UUID, user_id: UUID) -> bool:
        self.calls.append("hold_membership")
        return self.member


class FakeCatalogUnitOfWork:
    def __init__(
        self,
        ingredients: FakeIngredients,
        categories: FakeCategories | None = None,
        guard: FakeGuard | None = None,
        recipes: FakeRecipes | None = None,
        tags: FakeTags | None = None,
        images: FakeImages | None = None,
    ) -> None:
        self.ingredients: IngredientRepository = ingredients
        self.recipes: RecipeRepository = recipes or FakeRecipes(ingredients)
        self.tags: TagRepository = tags or FakeTags()
        self.images: ImageRepository = images or FakeImages()
        self.categories: CategoryRepository = categories or FakeCategories()
        self.guard: WorkspaceGuard = guard or FakeGuard()
        self.commits = 0
        self.is_open = False

    async def commit(self) -> None:
        self.commits += 1

    async def __aenter__(self) -> Self:
        self.is_open = True
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        self.is_open = False


class FakeImageUrls:
    def for_image(self, workspace_id: UUID, image_id: UUID) -> ImageUrlsDTO:
        return ImageUrlsDTO(small=f"small/{image_id}", large=f"large/{image_id}")


class FakeObjectStorage:
    def __init__(self, uow: FakeCatalogUnitOfWork) -> None:
        self.uow = uow
        self.sizes: dict[str, int] = {}
        self.asked: list[str] = []
        self.signed: list[tuple[str, int, timedelta]] = []
        self.commits_at_signing: list[int] = []
        self.failure: Exception | None = None
        self.files: dict[str, bytes] = {}
        self.deleted: list[str] = []
        self.failing: set[str] = set()
        self.on_size_of: Callable[[], None] = lambda: None

    def _outside_transaction(self) -> None:
        assert not self.uow.is_open, "storage is called inside a transaction"

    async def presign_upload(self, key: str, size: int, ttl: timedelta) -> UploadTicketDTO:
        self._outside_transaction()
        self.commits_at_signing.append(self.uow.commits)
        self.signed.append((key, size, ttl))
        return UploadTicketDTO(method="PUT", url=f"https://files/{key}", headers={})

    async def size_of(self, key: str) -> int | None:
        self._outside_transaction()
        self.asked.append(key)
        if self.failure is not None:
            raise self.failure
        self.on_size_of()
        return self.sizes.get(key)

    def _enter(self, operation: str) -> None:
        self._outside_transaction()
        if operation in self.failing:
            raise DependencyUnavailableError("down")

    async def download(self, key: str, target: Path, max_bytes: int) -> int | None:
        self._enter("download")
        content = self.files.get(key)
        if content is None or len(content) > max_bytes:
            return None
        await asyncio.to_thread(target.write_bytes, content)
        return len(content)

    async def upload_variant(self, key: str, content: bytes) -> None:
        self._enter("upload_variant")
        self.files[key] = content

    async def delete(self, keys: Collection[str]) -> None:
        self._enter("delete")
        for key in keys:
            self.files.pop(key, None)
            self.deleted.append(key)

    async def delete_folder(self, prefix: str) -> int:
        raise NotImplementedError

    async def list_folders(self, prefix: str) -> list[str]:
        raise NotImplementedError

    async def has_files(self, prefix: str) -> bool:
        raise NotImplementedError


class FakeCatalogLimiter:
    def __init__(self, retry_after: int | None = None) -> None:
        self.retry_after = retry_after
        self.hits: list[tuple[str, RateLimit]] = []

    async def hit(self, key: str, rule: RateLimit) -> int | None:
        self.hits.append((key, rule))
        return self.retry_after


class FakeCatalogAudit:
    def __init__(self) -> None:
        self.events: list[tuple[object, ...]] = []

    def ingredient_created(self, workspace_id: UUID, user_id: UUID, ingredient_id: UUID) -> None:
        self.events.append(("created", workspace_id, user_id, ingredient_id))

    def ingredient_updated(
        self, workspace_id: UUID, user_id: UUID, ingredient_id: UUID, fields: Sequence[str]
    ) -> None:
        self.events.append(("updated", workspace_id, user_id, ingredient_id, *fields))

    def ingredient_deleted(self, workspace_id: UUID, user_id: UUID, ingredient_id: UUID) -> None:
        self.events.append(("deleted", workspace_id, user_id, ingredient_id))

    def recipe_created(self, workspace_id: UUID, user_id: UUID, recipe_id: UUID) -> None:
        self.events.append(("recipe_created", workspace_id, user_id, recipe_id))

    def recipe_updated(
        self, workspace_id: UUID, user_id: UUID, recipe_id: UUID, fields: Sequence[str]
    ) -> None:
        self.events.append(("recipe_updated", workspace_id, user_id, recipe_id, *fields))

    def recipe_deleted(self, workspace_id: UUID, user_id: UUID, recipe_id: UUID) -> None:
        self.events.append(("recipe_deleted", workspace_id, user_id, recipe_id))

    def image_upload_requested(self, workspace_id: UUID, user_id: UUID, image_id: UUID) -> None:
        self.events.append(("image_upload_requested", workspace_id, user_id, image_id))

    def image_processed(
        self, workspace_id: UUID, image_id: UUID, width: int, height: int, size: int
    ) -> None:
        self.events.append(("image_processed", workspace_id, image_id, width, height, size))

    def image_rejected(self, workspace_id: UUID, image_id: UUID, reason: str) -> None:
        self.events.append(("image_rejected", workspace_id, image_id, reason))

    def tag_created(self, workspace_id: UUID, user_id: UUID, tag_id: UUID) -> None:
        self.events.append(("tag_created", workspace_id, user_id, tag_id))

    def tag_renamed(self, workspace_id: UUID, user_id: UUID, tag_id: UUID) -> None:
        self.events.append(("tag_renamed", workspace_id, user_id, tag_id))

    def tag_deleted(self, workspace_id: UUID, user_id: UUID, tag_id: UUID) -> None:
        self.events.append(("tag_deleted", workspace_id, user_id, tag_id))


class FakeImageTelemetry:
    def __init__(self) -> None:
        self.attempts: list[tuple[str, str | None]] = []
        self.durations: list[float] = []
        self.open_job: UUID | None = None

    @contextmanager
    def job(self, image_id: UUID) -> Generator[None]:
        self.open_job = image_id
        yield
        self.open_job = None

    def attempt_finished(self, outcome: ImageOutcome, reason: str | None = None) -> None:
        assert self.open_job is not None
        self.attempts.append((outcome, reason))

    def attempt_took(self, seconds: float) -> None:
        self.durations.append(seconds)

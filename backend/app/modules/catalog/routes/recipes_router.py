from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response, status

from app.api.idempotency import with_idempotency
from app.api.pagination import decode_cursor, encode_cursor
from app.api.paths import API_V1_PREFIX, WORKSPACES_PATH
from app.modules.catalog.domain.enums import RecipeSort
from app.modules.catalog.routes.dependencies import (
    get_audit_events,
    get_idempotent_uow,
    get_image_urls,
    get_uow,
)
from app.modules.catalog.routes.schemas.images import ImageCardResponse
from app.modules.catalog.routes.schemas.recipes import (
    RECIPE_CURSORS,
    CreateRecipeRequest,
    FieldChange,
    RecipeLineRequest,
    RecipeListQuery,
    RecipePageResponse,
    RecipeResponse,
    RecipeSummaryResponse,
    UpdateRecipeRequest,
)
from app.modules.catalog.service.dto import (
    FieldChangeDTO,
    RecipeChangesDTO,
    RecipeCursorDTO,
    RecipeDTO,
    RecipeFiltersDTO,
    RecipeInputDTO,
    RecipeLineInputDTO,
    RecipeSummaryDTO,
)
from app.modules.catalog.service.ports.audit_events import AuditEvents
from app.modules.catalog.service.ports.image_urls import ImageUrls
from app.modules.catalog.service.ports.unit_of_work import UnitOfWork
from app.modules.catalog.service.recipes import (
    create_recipe,
    delete_recipe,
    get_recipe,
    list_recipes,
    update_recipe,
)
from app.modules.identity.routes.dependencies import require_workspace_member
from app.modules.identity.service.dto import WorkspaceAccessDTO

router = APIRouter(
    prefix=WORKSPACES_PATH + "/{workspace_id}/recipes",
    tags=["recipes"],
    responses={
        401: {"description": "Missing, expired or invalid session"},
        403: {"description": "Nickname is not set yet"},
        404: {"description": "No such workspace, or the user is not its member"},
        429: {
            "description": "Too many requests from this user or in this workspace; see Retry-After"
        },
        503: {"description": "Session store or rate limiter is unavailable"},
    },
)


def _recipe(recipe: RecipeDTO) -> RecipeResponse:
    return RecipeResponse.model_validate(recipe, from_attributes=True)


def _summary(recipe: RecipeSummaryDTO) -> RecipeSummaryResponse:
    image = recipe.image
    return RecipeSummaryResponse(
        id=recipe.id,
        title=recipe.title,
        active_time_minutes=recipe.active_time_minutes,
        tag_ids=list(recipe.tag_ids),
        image=None
        if image is None
        else ImageCardResponse(
            id=image.id,
            status=image.status,
            url=None if image.urls is None else image.urls.small,
        ),
    )


def _lines(lines: list[RecipeLineRequest]) -> tuple[RecipeLineInputDTO, ...]:
    return tuple(RecipeLineInputDTO(**line.model_dump()) for line in lines)


def _input(body: CreateRecipeRequest) -> RecipeInputDTO:
    return RecipeInputDTO(
        title=body.title,
        instructions=body.instructions,
        active_time_minutes=body.active_time_minutes,
        ingredients=_lines(body.ingredients),
        tag_ids=tuple(body.tag_ids),
        image_id=body.image_id,
    )


def _change[T](change: FieldChange[T] | None) -> FieldChangeDTO[T] | None:
    return None if change is None else FieldChangeDTO(old=change.old, new=change.new)


def _changes(body: UpdateRecipeRequest) -> RecipeChangesDTO:
    lines, tags = body.ingredients, body.tag_ids
    return RecipeChangesDTO(
        title=_change(body.title),
        instructions=_change(body.instructions),
        active_time_minutes=_change(body.active_time_minutes),
        ingredients=None
        if lines is None
        else FieldChangeDTO(old=_lines(lines.old), new=_lines(lines.new)),
        tag_ids=None if tags is None else FieldChangeDTO(old=tuple(tags.old), new=tuple(tags.new)),
        image_id=_change(body.image_id),
    )


def _after(query: RecipeListQuery) -> RecipeCursorDTO | None:
    if query.cursor is None:
        return None
    cursor = decode_cursor(query.cursor, RECIPE_CURSORS[query.sort])
    return RecipeCursorDTO(key=cursor.k, id=cursor.id)


def _filters(query: RecipeListQuery) -> RecipeFiltersDTO:
    return RecipeFiltersDTO(
        tag_ids=tuple(query.tag_id),
        ingredient_ids=tuple(query.ingredient_id),
        category_ids=tuple(query.category_id),
        max_active_time=query.max_active_time,
    )


def _next_cursor(cursor: RecipeCursorDTO | None, sort: RecipeSort) -> str | None:
    if cursor is None:
        return None
    return encode_cursor(RECIPE_CURSORS[sort].model_validate({"k": cursor.key, "id": cursor.id}))


@router.get(
    "",
    response_model=RecipePageResponse,
    summary="List and filter recipes of a workspace page by page",
    responses={
        422: {
            "description": "Workspace id is not a UUID, a query parameter is unknown or invalid,"
            " or the cursor is malformed or belongs to another sort (cursor-invalid)"
        }
    },
)
async def get_recipes(
    query: Annotated[RecipeListQuery, Query()],
    access: Annotated[WorkspaceAccessDTO, Depends(require_workspace_member)],
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    urls: Annotated[ImageUrls, Depends(get_image_urls)],
) -> RecipePageResponse:
    page = await list_recipes(
        access=access,
        sort=query.sort,
        filters=_filters(query),
        title=query.q,
        after=_after(query),
        limit=query.limit,
        uow=uow,
        urls=urls,
    )
    return RecipePageResponse(
        items=[_summary(item) for item in page.items],
        next_cursor=_next_cursor(page.next_cursor, query.sort),
    )


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=RecipeResponse,
    summary="Add a recipe to a workspace",
    responses=with_idempotency(
        {
            201: {"description": "Recipe is created; Location points to it"},
            409: {"description": "The workspace has too many recipes (quota-exceeded)"},
            422: {
                "description": "Invalid workspace id or request body, a field breaks a recipe rule,"
                " there are too many tags (too-many-tags),"
                " or an ingredient, a tag or an image is not available in this workspace"
                " (unknown-ingredient, unknown-tag, unknown-image);"
                " errors[].loc names the field and the line"
            },
        }
    ),
)
async def post_recipe(
    body: CreateRecipeRequest,
    response: Response,
    access: Annotated[WorkspaceAccessDTO, Depends(require_workspace_member)],
    uow: Annotated[UnitOfWork, Depends(get_idempotent_uow)],
    audit: Annotated[AuditEvents, Depends(get_audit_events)],
    urls: Annotated[ImageUrls, Depends(get_image_urls)],
) -> RecipeResponse:
    created = await create_recipe(
        access=access, recipe=_input(body), uow=uow, audit=audit, urls=urls
    )
    response.headers["Location"] = (
        f"{API_V1_PREFIX}{WORKSPACES_PATH}/{access.workspace_id}/recipes/{created.id}"
    )
    return _recipe(created)


@router.get(
    "/{recipe_id}",
    response_model=RecipeResponse,
    summary="Open a recipe of a workspace",
    responses={
        404: {"description": "No such workspace or recipe, or the user is not a member"},
        422: {"description": "Workspace id or recipe id is not a UUID"},
    },
)
async def get_one_recipe(
    recipe_id: UUID,
    access: Annotated[WorkspaceAccessDTO, Depends(require_workspace_member)],
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    urls: Annotated[ImageUrls, Depends(get_image_urls)],
) -> RecipeResponse:
    return _recipe(await get_recipe(access=access, recipe_id=recipe_id, uow=uow, urls=urls))


@router.patch(
    "/{recipe_id}",
    response_model=RecipeResponse,
    summary="Edit a recipe of a workspace",
    responses=with_idempotency(
        {
            200: {"description": "Recipe as it is now; unchanged if nothing differed"},
            404: {"description": "No such workspace or recipe, or the user is not a member"},
            409: {
                "description": "Someone else has changed these fields meanwhile, see fields"
                " (edit-conflict); nothing is written"
            },
            422: {
                "description": "Invalid ids or request body, a new value breaks a recipe rule,"
                " there are too many tags (too-many-tags),"
                " or an ingredient, a tag or an image is not available in this workspace"
                " (unknown-ingredient, unknown-tag, unknown-image)"
            },
        }
    ),
)
async def patch_recipe(
    recipe_id: UUID,
    body: UpdateRecipeRequest,
    access: Annotated[WorkspaceAccessDTO, Depends(require_workspace_member)],
    uow: Annotated[UnitOfWork, Depends(get_idempotent_uow)],
    audit: Annotated[AuditEvents, Depends(get_audit_events)],
    urls: Annotated[ImageUrls, Depends(get_image_urls)],
) -> RecipeResponse:
    updated = await update_recipe(
        access=access, recipe_id=recipe_id, changes=_changes(body), uow=uow, audit=audit, urls=urls
    )
    return _recipe(updated)


@router.delete(
    "/{recipe_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    summary="Delete a recipe of a workspace",
    responses=with_idempotency(
        {
            204: {"description": "Recipe and its lines are deleted"},
            404: {
                "description": "No such workspace or recipe, or the user is not a member;"
                " a recipe deleted before is not found either"
            },
            422: {"description": "Workspace id or recipe id is not a UUID"},
        }
    ),
)
async def delete_one_recipe(
    recipe_id: UUID,
    access: Annotated[WorkspaceAccessDTO, Depends(require_workspace_member)],
    uow: Annotated[UnitOfWork, Depends(get_idempotent_uow)],
    audit: Annotated[AuditEvents, Depends(get_audit_events)],
) -> None:
    await delete_recipe(access=access, recipe_id=recipe_id, uow=uow, audit=audit)

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response, status

from app.api.idempotency import with_idempotency
from app.api.paths import API_V1_PREFIX, WORKSPACES_PATH
from app.modules.catalog.domain.ingredients import INGREDIENT_NAME_MAX_LENGTH
from app.modules.catalog.routes.dependencies import (
    get_audit_events,
    get_idempotent_uow,
    get_uow,
)
from app.modules.catalog.routes.schemas.ingredients import (
    CreateIngredientRequest,
    IngredientMatchesResponse,
    IngredientMatchResponse,
    IngredientResponse,
    LocalIngredientsResponse,
    UpdateIngredientRequest,
)
from app.modules.catalog.service.dto import (
    IngredientChangesDTO,
    IngredientDTO,
    IngredientMatchDTO,
    NewIngredientDTO,
)
from app.modules.catalog.service.ingredients import (
    INGREDIENT_SEARCH_MAX,
    create_local_ingredient,
    delete_local_ingredient,
    list_local_ingredients,
    search_ingredients,
    update_local_ingredient,
)
from app.modules.catalog.service.ports.audit_events import AuditEvents
from app.modules.catalog.service.ports.unit_of_work import UnitOfWork
from app.modules.identity.routes.dependencies import require_workspace_member
from app.modules.identity.service.dto import WorkspaceAccessDTO

router = APIRouter(
    prefix=WORKSPACES_PATH + "/{workspace_id}/ingredients",
    tags=["ingredients"],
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


def _ingredient(ingredient: IngredientDTO) -> IngredientResponse:
    return IngredientResponse.model_validate(ingredient, from_attributes=True)


def _match(match: IngredientMatchDTO) -> IngredientMatchResponse:
    return IngredientMatchResponse(
        **_ingredient(match.ingredient).model_dump(), matched_alias=match.matched_alias
    )


@router.get(
    "",
    response_model=IngredientMatchesResponse,
    summary="Search ingredients by the beginning of a word",
    responses={
        422: {
            "description": "Workspace id is not a UUID, the query is missing or too long,"
            " or limit is out of range"
        },
    },
)
async def get_ingredients(
    q: Annotated[
        str,
        Query(
            max_length=INGREDIENT_NAME_MAX_LENGTH,
            description="Text as typed by the user; a blank one finds nothing",
        ),
    ],
    access: Annotated[WorkspaceAccessDTO, Depends(require_workspace_member)],
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    limit: Annotated[
        int, Query(ge=1, le=INGREDIENT_SEARCH_MAX, description="How many ingredients to return")
    ] = 10,
) -> IngredientMatchesResponse:
    matches = await search_ingredients(access=access, query=q, uow=uow, limit=limit)
    return IngredientMatchesResponse(items=[_match(match) for match in matches])


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=IngredientResponse,
    summary="Add an ingredient to a workspace",
    responses=with_idempotency(
        {
            201: {"description": "Ingredient is created; Location points to it"},
            409: {
                "description": "There is a shared or own ingredient with this name or alias, see"
                " existing_id (ingredient-exists), or the workspace has too many ingredients"
                " (quota-exceeded)"
            },
            422: {
                "description": "Invalid workspace id, request body or ingredient name, or there is"
                " no such category"
            },
        }
    ),
)
async def post_ingredient(
    body: CreateIngredientRequest,
    response: Response,
    access: Annotated[WorkspaceAccessDTO, Depends(require_workspace_member)],
    uow: Annotated[UnitOfWork, Depends(get_idempotent_uow)],
    audit: Annotated[AuditEvents, Depends(get_audit_events)],
) -> IngredientResponse:
    created = await create_local_ingredient(
        access=access, new=NewIngredientDTO(**body.model_dump()), uow=uow, audit=audit
    )
    response.headers["Location"] = (
        f"{API_V1_PREFIX}{WORKSPACES_PATH}/{access.workspace_id}/ingredients/{created.id}"
    )
    return _ingredient(created)


@router.get(
    "/local",
    response_model=LocalIngredientsResponse,
    summary="List ingredients added in a workspace",
    responses={422: {"description": "Workspace id is not a UUID"}},
)
async def get_local_ingredients(
    access: Annotated[WorkspaceAccessDTO, Depends(require_workspace_member)],
    uow: Annotated[UnitOfWork, Depends(get_uow)],
) -> LocalIngredientsResponse:
    ingredients = await list_local_ingredients(access=access, uow=uow)
    return LocalIngredientsResponse(items=[_ingredient(ingredient) for ingredient in ingredients])


@router.patch(
    "/{ingredient_id}",
    response_model=IngredientResponse,
    summary="Edit an ingredient of a workspace",
    responses=with_idempotency(
        {
            403: {
                "description": "Nickname is not set yet, or the ingredient is shared"
                " (ingredient-read-only)"
            },
            404: {"description": "No such workspace or ingredient, or the user is not a member"},
            409: {
                "description": "There is a shared or own ingredient with this name or alias, see"
                " existing_id (ingredient-exists)"
            },
            422: {
                "description": "Invalid workspace id, ingredient id, request body or ingredient"
                " name, or there is no such category"
            },
        }
    ),
)
async def patch_ingredient(
    ingredient_id: UUID,
    body: UpdateIngredientRequest,
    access: Annotated[WorkspaceAccessDTO, Depends(require_workspace_member)],
    uow: Annotated[UnitOfWork, Depends(get_idempotent_uow)],
    audit: Annotated[AuditEvents, Depends(get_audit_events)],
) -> IngredientResponse:
    updated = await update_local_ingredient(
        access=access,
        ingredient_id=ingredient_id,
        changes=IngredientChangesDTO(**body.model_dump(exclude_unset=True)),
        uow=uow,
        audit=audit,
    )
    return _ingredient(updated)


@router.delete(
    "/{ingredient_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    summary="Delete an ingredient of a workspace",
    responses=with_idempotency(
        {
            204: {"description": "Ingredient is deleted"},
            403: {
                "description": "Nickname is not set yet, or the ingredient is shared"
                " (ingredient-read-only)"
            },
            404: {"description": "No such workspace or ingredient, or the user is not a member"},
            409: {"description": "The ingredient is used in recipes (ingredient-in-use)"},
            422: {"description": "Workspace id or ingredient id is not a UUID"},
        }
    ),
)
async def delete_ingredient(
    ingredient_id: UUID,
    access: Annotated[WorkspaceAccessDTO, Depends(require_workspace_member)],
    uow: Annotated[UnitOfWork, Depends(get_idempotent_uow)],
    audit: Annotated[AuditEvents, Depends(get_audit_events)],
) -> None:
    await delete_local_ingredient(access=access, ingredient_id=ingredient_id, uow=uow, audit=audit)

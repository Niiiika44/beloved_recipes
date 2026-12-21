from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.api.paths import WORKSPACES_PATH
from app.modules.catalog.domain.ingredients import INGREDIENT_NAME_MAX_LENGTH
from app.modules.catalog.routes.dependencies import get_uow
from app.modules.catalog.routes.schemas.ingredients import (
    IngredientMatchesResponse,
    IngredientMatchResponse,
)
from app.modules.catalog.service.dto import IngredientMatchDTO
from app.modules.catalog.service.ingredients import INGREDIENT_SEARCH_MAX, search_ingredients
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


def _match(match: IngredientMatchDTO) -> IngredientMatchResponse:
    ingredient = match.ingredient
    return IngredientMatchResponse(
        id=ingredient.id,
        name=ingredient.name,
        category_id=ingredient.category_id,
        default_unit=ingredient.default_unit,
        is_local=ingredient.is_local,
        matched_alias=match.matched_alias,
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

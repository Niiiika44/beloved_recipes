from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Response, status

from app.api.idempotency import with_idempotency
from app.api.paths import API_V1_PREFIX, WORKSPACES_PATH
from app.modules.catalog.routes.dependencies import get_audit_events, get_idempotent_uow, get_uow
from app.modules.catalog.routes.schemas.recipes import CreateRecipeRequest, RecipeResponse
from app.modules.catalog.service.dto import RecipeDTO, RecipeInputDTO, RecipeLineInputDTO
from app.modules.catalog.service.ports.audit_events import AuditEvents
from app.modules.catalog.service.ports.unit_of_work import UnitOfWork
from app.modules.catalog.service.recipes import create_recipe, get_recipe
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


def _input(body: CreateRecipeRequest) -> RecipeInputDTO:
    return RecipeInputDTO(
        title=body.title,
        instructions=body.instructions,
        active_time_minutes=body.active_time_minutes,
        ingredients=tuple(RecipeLineInputDTO(**line.model_dump()) for line in body.ingredients),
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
                " or an ingredient is not available in this workspace (unknown-ingredient);"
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
) -> RecipeResponse:
    created = await create_recipe(access=access, recipe=_input(body), uow=uow, audit=audit)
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
) -> RecipeResponse:
    return _recipe(await get_recipe(access=access, recipe_id=recipe_id, uow=uow))

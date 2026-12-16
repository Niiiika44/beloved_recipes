from typing import Annotated

from fastapi import APIRouter, Depends, Response

from app.modules.catalog.routes.dependencies import get_uow
from app.modules.catalog.routes.schemas.categories import CategoriesResponse, CategoryResponse
from app.modules.catalog.service.categories import list_categories
from app.modules.catalog.service.ports.unit_of_work import UnitOfWork
from app.modules.identity.routes.dependencies import get_current_user

CATEGORIES_CACHE_CONTROL = "private, max-age=3600"

router = APIRouter(
    prefix="/categories",
    tags=["ingredients"],
    responses={
        401: {"description": "Missing, expired or invalid session"},
    },
)


@router.get(
    "",
    response_model=CategoriesResponse,
    summary="List ingredient categories",
    dependencies=[Depends(get_current_user)],
    responses={
        429: {"description": "Too many requests from this user; see Retry-After"},
        503: {"description": "Session store or rate limiter is unavailable"},
    },
)
async def get_ingredient_categories(
    response: Response,
    uow: Annotated[UnitOfWork, Depends(get_uow)],
) -> CategoriesResponse:
    categories = await list_categories(uow)
    response.headers["Cache-Control"] = CATEGORIES_CACHE_CONTROL
    return CategoriesResponse(
        items=[
            CategoryResponse.model_validate(category, from_attributes=True)
            for category in categories
        ]
    )

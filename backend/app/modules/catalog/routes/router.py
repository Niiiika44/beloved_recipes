from fastapi import APIRouter

from app.modules.catalog.routes.categories_router import router as categories_router
from app.modules.catalog.routes.ingredients_router import router as ingredients_router

router = APIRouter()
router.include_router(categories_router)
router.include_router(ingredients_router)

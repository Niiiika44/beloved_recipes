from fastapi import APIRouter

from app.modules.catalog.routes.categories_router import router as categories_router
from app.modules.catalog.routes.images_router import router as images_router
from app.modules.catalog.routes.ingredients_router import router as ingredients_router
from app.modules.catalog.routes.recipes_router import router as recipes_router
from app.modules.catalog.routes.tags_router import router as tags_router

router = APIRouter()
router.include_router(categories_router)
router.include_router(images_router)
router.include_router(ingredients_router)
router.include_router(recipes_router)
router.include_router(tags_router)

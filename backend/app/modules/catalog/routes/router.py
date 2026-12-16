from fastapi import APIRouter

from app.modules.catalog.routes.categories_router import router as categories_router

router = APIRouter()
router.include_router(categories_router)

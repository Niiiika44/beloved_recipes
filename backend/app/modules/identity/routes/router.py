from fastapi import APIRouter

from app.modules.identity.routes.auth_router import router as auth_router
from app.modules.identity.routes.google_router import router as google_router
from app.modules.identity.routes.invites_router import router as invites_router
from app.modules.identity.routes.nicknames_router import router as nickname_router
from app.modules.identity.routes.users_router import router as users_router
from app.modules.identity.routes.workspaces_router import router as workspaces_router

router = APIRouter()
router.include_router(auth_router)
router.include_router(google_router)
router.include_router(users_router)
router.include_router(nickname_router)
router.include_router(workspaces_router)
router.include_router(invites_router)

from collections.abc import AsyncGenerator
from contextlib import AsyncExitStack, asynccontextmanager

import httpx
import structlog
from fastapi import APIRouter, FastAPI

from app.api.body_limit import BodyLimitMiddleware
from app.api.exceptions import register_exception_handlers
from app.api.health import router as health_router
from app.api.idempotency_middleware import save_idempotent_response
from app.api.paths import API_V1_PREFIX, GOOGLE_CALLBACK_PATH
from app.api.security_headers import security_headers
from app.core.config import get_settings
from app.core.db import dispose_engine, get_engine, get_session_factory
from app.core.logging import configure_logging
from app.core.metrics import start_metrics_server
from app.core.middleware import request_context
from app.core.redis import close_redis, get_redis
from app.core.storage import open_storage_client
from app.core.tracing import instrument_requests, start_tracing
from app.modules.catalog.routes.router import router as catalog_router
from app.modules.identity.infrastructure.argon2_password_hasher import Argon2PasswordHasher
from app.modules.identity.infrastructure.google_oidc_provider import (
    GOOGLE_TIMEOUT_SECONDS,
    GoogleOidcProvider,
    JwksCache,
)
from app.modules.identity.routes.router import router as identity_router

logger = structlog.get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    configure_logging()
    settings = get_settings()
    storage = settings.storage
    access_key, secret_key = storage.require_api_credentials()
    stop_metrics = start_metrics_server(settings, settings.metrics.api_port, get_engine())
    stop_tracing = start_tracing(settings.tracing, "beloved-recipes-api", get_engine())
    storage_clients = AsyncExitStack[bool | None]()
    app.state.storage_client = await storage_clients.enter_async_context(
        open_storage_client(storage, storage.endpoint_url, access_key, secret_key)
    )
    app.state.storage_signing_client = await storage_clients.enter_async_context(
        open_storage_client(storage, storage.public_endpoint_url, access_key, secret_key)
    )
    get_session_factory()
    get_redis()
    app.state.password_hasher = Argon2PasswordHasher()
    google_http = httpx.AsyncClient(timeout=GOOGLE_TIMEOUT_SECONDS)
    app.state.oidc_provider = GoogleOidcProvider(
        client_id=settings.google.client_id,
        client_secret=settings.google.client_secret.get_secret_value(),
        redirect_uri=settings.app.public_base_url + API_V1_PREFIX + GOOGLE_CALLBACK_PATH,
        http=google_http,
        jwks=JwksCache(google_http),
    )
    try:
        yield
    finally:
        stop_metrics()
        try:
            await dispose_engine()
        except Exception as exc:
            logger.warning("app.dispose_engine_unavailable", error=str(exc))
        try:
            await close_redis()
        except Exception as exc:
            logger.warning("app.redis_close_unavailable", error=str(exc))
        try:
            await google_http.aclose()
        except Exception as exc:
            logger.warning("app.google_http_close_unavailable", error=str(exc))
        try:
            await storage_clients.aclose()
        except Exception as exc:
            logger.warning("app.storage_close_unavailable", error=str(exc))
        stop_tracing()


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title=settings.app.name,
        lifespan=lifespan,
        docs_url=None if settings.app.is_prod else "/docs",
        redoc_url=None if settings.app.is_prod else "/redoc",
        openapi_url=None if settings.app.is_prod else "/openapi.json",
    )
    register_exception_handlers(app)
    app.middleware("http")(save_idempotent_response)
    app.add_middleware(BodyLimitMiddleware)
    app.middleware("http")(security_headers)
    app.middleware("http")(request_context)
    api_router = APIRouter(prefix=API_V1_PREFIX)
    app.include_router(api_router)
    app.include_router(health_router)
    api_router.include_router(identity_router)
    api_router.include_router(catalog_router)
    instrument_requests(app, settings.tracing)
    return app


app = create_app()

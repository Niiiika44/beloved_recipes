from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import Depends, Request
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.idempotency import CLAIM_STATE, make_idempotency_dependency
from app.core.config import Settings, get_settings
from app.core.db import get_session_factory
from app.core.idempotency import IdempotencyClaim
from app.core.rate_limit import RedisRateLimiter
from app.core.redis import get_redis
from app.modules.identity.infrastructure.pwned_passwords_checker import PwnedPasswordsChecker
from app.modules.identity.infrastructure.redis_login_state_store import RedisLoginStateStore
from app.modules.identity.infrastructure.redis_one_time_token_store import RedisOneTimeTokenStore
from app.modules.identity.infrastructure.redis_session_store import RedisSessionStore
from app.modules.identity.infrastructure.structlog_audit_events import StructlogAuditEvents
from app.modules.identity.infrastructure.structlog_security_events import StructlogSecurityEvents
from app.modules.identity.infrastructure.uow import SqlAlchemyUnitOfWork
from app.modules.identity.service.auth import authenticate
from app.modules.identity.service.dto import UserDTO, WorkspaceAccessDTO
from app.modules.identity.service.google_login import GoogleLoginService
from app.modules.identity.service.nicknames import ensure_nickname
from app.modules.identity.service.password_change import PasswordChangeService
from app.modules.identity.service.password_login import PasswordLoginService
from app.modules.identity.service.password_reset import PasswordResetService
from app.modules.identity.service.ports.audit_events import AuditEvents
from app.modules.identity.service.ports.breached_password_checker import BreachedPasswordChecker
from app.modules.identity.service.ports.login_state_store import LoginStateStore
from app.modules.identity.service.ports.oidc_provider import OidcProvider
from app.modules.identity.service.ports.one_time_token_store import OneTimeTokenStore
from app.modules.identity.service.ports.password_hasher import PasswordHasher
from app.modules.identity.service.ports.rate_limiter import RateLimiter
from app.modules.identity.service.ports.security_events import SecurityEvents
from app.modules.identity.service.ports.session_store import SessionStore
from app.modules.identity.service.ports.unit_of_work import UnitOfWork
from app.modules.identity.service.registration import RegistrationService
from app.modules.identity.service.request_limits import (
    limit_token_attempt,
    limit_user_request,
    limit_workspace_action,
)
from app.modules.identity.service.workspace_access import resolve_access

READ_METHODS = ("GET", "HEAD")


def get_session_store(
    client: Annotated[Redis, Depends(get_redis)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> SessionStore:
    return RedisSessionStore(
        client=client,
        idle_ttl_seconds=settings.session.idle_ttl_seconds,
        absolute_ttl_seconds=settings.session.absolute_ttl_seconds,
        operation_timeout_seconds=settings.session.operation_timeout_seconds,
        now=lambda: datetime.now(UTC),
    )


def get_rate_limiter(
    client: Annotated[Redis, Depends(get_redis)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> RateLimiter:
    return RedisRateLimiter(
        client=client, operation_timeout_seconds=settings.rate_limit.operation_timeout_seconds
    )


def get_one_time_token_store(
    client: Annotated[Redis, Depends(get_redis)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> OneTimeTokenStore:
    return RedisOneTimeTokenStore(
        client=client, operation_timeout_seconds=settings.token.operation_timeout_seconds
    )


def get_uow(
    session_factory: Annotated[async_sessionmaker[AsyncSession], Depends(get_session_factory)],
) -> UnitOfWork:
    return SqlAlchemyUnitOfWork(session_factory)


async def get_current_user(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    store: Annotated[SessionStore, Depends(get_session_store)],
    limiter: Annotated[RateLimiter, Depends(get_rate_limiter)],
    events: Annotated[SecurityEvents, Depends(get_security_events)],
) -> UserDTO:
    token = request.cookies.get(settings.session.cookie_name)
    user = await authenticate(token=token, store=store, uow=uow)
    request.state.user_id = user.id
    await limit_user_request(user.id, request.method in READ_METHODS, limiter, events)
    return user


async def get_current_user_id(user: Annotated[UserDTO, Depends(get_current_user)]) -> UUID:
    return user.id


idempotency_claim = make_idempotency_dependency(get_current_user_id)


def get_idempotent_uow(
    request: Request,
    session_factory: Annotated[async_sessionmaker[AsyncSession], Depends(get_session_factory)],
    claim: Annotated[IdempotencyClaim | None, Depends(idempotency_claim)],
) -> UnitOfWork:
    if claim is None:
        return SqlAlchemyUnitOfWork(session_factory)

    def remember_claim() -> None:
        setattr(request.state, CLAIM_STATE, claim)

    return SqlAlchemyUnitOfWork(session_factory, idempotency=claim, on_claimed=remember_claim)


async def require_nickname(
    user: Annotated[
        UserDTO,
        Depends(get_current_user),
    ],
) -> UserDTO:
    return ensure_nickname(user)


async def require_workspace_member(
    workspace_id: UUID,
    request: Request,
    user: Annotated[UserDTO, Depends(require_nickname)],
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    limiter: Annotated[RateLimiter, Depends(get_rate_limiter)],
    events: Annotated[SecurityEvents, Depends(get_security_events)],
) -> WorkspaceAccessDTO:
    access = await resolve_access(user, workspace_id, uow)
    request.state.workspace_id = access.workspace_id
    await limit_workspace_action(workspace_id, limiter, events)
    return access


async def get_password_hasher(request: Request) -> PasswordHasher:
    hasher: PasswordHasher = request.app.state.password_hasher
    return hasher


async def get_oidc_provider(request: Request) -> OidcProvider:
    provider: OidcProvider = request.app.state.oidc_provider
    return provider


def get_breach_checker() -> BreachedPasswordChecker:
    return PwnedPasswordsChecker()


def get_security_events() -> SecurityEvents:
    return StructlogSecurityEvents()


def get_audit_events() -> AuditEvents:
    return StructlogAuditEvents()


def get_public_base_url(settings: Annotated[Settings, Depends(get_settings)]) -> str:
    return settings.app.public_base_url


def get_secret(settings: Annotated[Settings, Depends(get_settings)]) -> bytes:
    return settings.security.secret_key.get_secret_value().encode()


async def limit_token_ip(
    request: Request,
    limiter: Annotated[RateLimiter, Depends(get_rate_limiter)],
    events: Annotated[SecurityEvents, Depends(get_security_events)],
) -> None:
    client_ip = request.client.host if request.client else None
    await limit_token_attempt(client_ip, limiter, events)


def get_registration_service(
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    limiter: Annotated[RateLimiter, Depends(get_rate_limiter)],
    hasher: Annotated[PasswordHasher, Depends(get_password_hasher)],
    breach_checker: Annotated[BreachedPasswordChecker, Depends(get_breach_checker)],
    events: Annotated[SecurityEvents, Depends(get_security_events)],
    secret: Annotated[bytes, Depends(get_secret)],
) -> RegistrationService:
    return RegistrationService(
        uow=uow,
        limiter=limiter,
        hasher=hasher,
        breach_checker=breach_checker,
        events=events,
        secret=secret,
    )


def get_password_login_service(
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    limiter: Annotated[RateLimiter, Depends(get_rate_limiter)],
    hasher: Annotated[PasswordHasher, Depends(get_password_hasher)],
    sessions: Annotated[SessionStore, Depends(get_session_store)],
    events: Annotated[SecurityEvents, Depends(get_security_events)],
    secret: Annotated[bytes, Depends(get_secret)],
) -> PasswordLoginService:
    return PasswordLoginService(
        uow=uow,
        limiter=limiter,
        hasher=hasher,
        sessions=sessions,
        events=events,
        secret=secret,
    )


def get_password_reset_service(
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    tokens: Annotated[OneTimeTokenStore, Depends(get_one_time_token_store)],
    hasher: Annotated[PasswordHasher, Depends(get_password_hasher)],
    breach_checker: Annotated[BreachedPasswordChecker, Depends(get_breach_checker)],
    events: Annotated[SecurityEvents, Depends(get_security_events)],
) -> PasswordResetService:
    return PasswordResetService(
        uow=uow, tokens=tokens, hasher=hasher, breach_checker=breach_checker, events=events
    )


def get_password_change_service(
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    limiter: Annotated[RateLimiter, Depends(get_rate_limiter)],
    breach_checker: Annotated[BreachedPasswordChecker, Depends(get_breach_checker)],
    hasher: Annotated[PasswordHasher, Depends(get_password_hasher)],
    sessions: Annotated[SessionStore, Depends(get_session_store)],
    events: Annotated[SecurityEvents, Depends(get_security_events)],
) -> PasswordChangeService:
    return PasswordChangeService(
        uow=uow,
        limiter=limiter,
        hasher=hasher,
        breach_checker=breach_checker,
        sessions=sessions,
        events=events,
    )


def get_login_state_store(
    client: Annotated[Redis, Depends(get_redis)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> LoginStateStore:
    return RedisLoginStateStore(
        client=client, operation_timeout_seconds=settings.login_state.operation_timeout_seconds
    )


def get_google_login_service(
    uow: Annotated[UnitOfWork, Depends(get_uow)],
    provider: Annotated[OidcProvider, Depends(get_oidc_provider)],
    states: Annotated[LoginStateStore, Depends(get_login_state_store)],
    sessions: Annotated[SessionStore, Depends(get_session_store)],
    events: Annotated[SecurityEvents, Depends(get_security_events)],
    limiter: Annotated[RateLimiter, Depends(get_rate_limiter)],
) -> GoogleLoginService:
    return GoogleLoginService(
        uow=uow,
        provider=provider,
        states=states,
        sessions=sessions,
        events=events,
        limiter=limiter,
    )

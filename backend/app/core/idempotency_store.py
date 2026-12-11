from uuid import UUID

from sqlalchemy import delete, func, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.idempotency import (
    IDEMPOTENCY_PURGE_BATCH,
    IDEMPOTENCY_TTL,
    IdempotencyClaim,
    StoredIdempotencyDTO,
)
from app.core.idempotency_models import IdempotencyKey


async def find(session: AsyncSession, user_id: UUID, key: str) -> StoredIdempotencyDTO | None:
    query = select(IdempotencyKey).where(
        IdempotencyKey.user_id == user_id, IdempotencyKey.key == key
    )
    result = await session.execute(query)
    idempotency_key = result.scalar_one_or_none()
    if idempotency_key is None:
        return None
    return StoredIdempotencyDTO(
        fingerprint=idempotency_key.fingerprint,
        response_status=idempotency_key.response_status,
        response_headers=idempotency_key.response_headers,
        response_body=idempotency_key.response_body,
        created_at=idempotency_key.created_at,
    )


async def claim(session: AsyncSession, claim: IdempotencyClaim) -> bool:
    query = (
        insert(IdempotencyKey)
        .values(
            user_id=claim.user_id,
            key=claim.key,
            fingerprint=claim.fingerprint,
            expires_at=func.now() + IDEMPOTENCY_TTL,
            created_at=func.now(),
        )
        .on_conflict_do_nothing(index_elements=[IdempotencyKey.user_id, IdempotencyKey.key])
        .returning(IdempotencyKey.user_id)
    )
    result = await session.execute(query)
    return result.scalar_one_or_none() is not None


async def save_response(
    session: AsyncSession,
    claim: IdempotencyClaim,
    status: int,
    headers: dict[str, str],
    body: bytes | None,
) -> None:
    query = (
        update(IdempotencyKey)
        .where(IdempotencyKey.user_id == claim.user_id, IdempotencyKey.key == claim.key)
        .values(response_status=status, response_headers=headers, response_body=body)
    )
    await session.execute(query)


async def purge_expired(session: AsyncSession, batch: int = IDEMPOTENCY_PURGE_BATCH) -> int:
    expired = (
        select(IdempotencyKey.user_id, IdempotencyKey.key)
        .where(IdempotencyKey.expires_at < func.now())
        .limit(batch)
        .with_for_update(skip_locked=True)
    )
    query = (
        delete(IdempotencyKey)
        .where(tuple_(IdempotencyKey.user_id, IdempotencyKey.key).in_(expired))
        .returning(IdempotencyKey.key)
    )
    result = await session.execute(query)
    return len(result.all())

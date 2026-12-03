import hashlib
import secrets
from datetime import datetime, timedelta

from app.modules.identity.domain.enums import InviteStatus

INVITE_TTL = timedelta(days=7)
ACTIVE_INVITES_PER_WORKSPACE = 10


def new_invite_token() -> str:
    return secrets.token_urlsafe(32)


def invite_token_hash(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


def invite_status(
    *,
    used_at: datetime | None,
    revoked_at: datetime | None,
    expires_at: datetime,
    now: datetime,
) -> InviteStatus:
    if revoked_at is not None:
        return InviteStatus.REVOKED
    if used_at is not None:
        return InviteStatus.USED
    if now >= expires_at:
        return InviteStatus.EXPIRED
    return InviteStatus.ACTIVE

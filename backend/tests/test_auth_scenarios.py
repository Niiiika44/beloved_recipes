import uuid
from dataclasses import replace
from datetime import UTC, datetime

import pytest
from fakes import FakeEvents, FakeUnitOfWork, make_user

from app.core.exceptions import DependencyUnavailableError, NotAuthenticatedError
from app.modules.identity.service.auth import authenticate, logout
from app.modules.identity.service.dto import SessionDTO, UserDTO
from app.modules.identity.service.ports.session_store import SessionStore
from app.modules.identity.service.ports.unit_of_work import UnitOfWork

TOKEN = "T" * 43
OTHER_TOKEN = "O" * 43
CREATED_AT = datetime(2026, 10, 16, 9, 0, tzinfo=UTC)


class FakeStore:
    def __init__(
        self,
        sessions: dict[str, SessionDTO] | None = None,
        uow: FakeUnitOfWork | None = None,
        resolve_failure: Exception | None = None,
        revoke_failure: Exception | None = None,
    ) -> None:
        self.sessions = dict(sessions or {})
        self.uow = uow
        self.resolve_failure = resolve_failure
        self.revoke_failure = revoke_failure
        self.resolved: list[str] = []
        self.revoked: list[str] = []
        self.revoked_inside_uow: list[bool] = []

    async def create(self, user_id: uuid.UUID, credentials_version: int) -> str:
        raise AssertionError("scenarios under test must not create sessions")

    async def resolve(self, token: str) -> SessionDTO | None:
        self.resolved.append(token)
        if self.resolve_failure is not None:
            raise self.resolve_failure
        return self.sessions.get(token)

    async def revoke(self, token: str) -> None:
        self.revoked.append(token)
        self.revoked_inside_uow.append(self.uow is not None and self.uow.active)
        if self.revoke_failure is not None:
            raise self.revoke_failure
        self.sessions.pop(token, None)


def _session_of(user_id: uuid.UUID, credentials_version: int = 0) -> SessionDTO:
    return SessionDTO(
        user_id=user_id, created_at=CREATED_AT, credentials_version=credentials_version
    )


def _world(
    *users: UserDTO, sessions: dict[str, SessionDTO] | None = None
) -> tuple[FakeStore, FakeUnitOfWork]:
    uow = FakeUnitOfWork(list(users))
    return FakeStore(sessions, uow), uow


def test_fakes_satisfy_ports() -> None:
    uow: UnitOfWork = FakeUnitOfWork()
    store: SessionStore = FakeStore()

    assert uow is not None
    assert store is not None


@pytest.mark.parametrize("token", [None, ""], ids=["none", "empty"])
async def test_missing_token_is_rejected_without_asking_the_store(token: str | None) -> None:
    store, uow = _world()

    with pytest.raises(NotAuthenticatedError):
        await authenticate(token, store, uow)

    assert store.resolved == []


async def test_unknown_session_is_rejected() -> None:
    store, uow = _world(make_user())

    with pytest.raises(NotAuthenticatedError):
        await authenticate(TOKEN, store, uow)

    assert store.resolved == [TOKEN]
    assert store.revoked == []


async def test_valid_session_yields_itsmake_user() -> None:
    owner = make_user("Owner")
    stranger = make_user("Stranger")
    store, uow = _world(stranger, owner, sessions={TOKEN: _session_of(owner.id)})

    found = await authenticate(TOKEN, store, uow)

    assert found == owner
    assert store.revoked == []


@pytest.mark.parametrize(("session_version", "user_version"), [(0, 1), (2, 3), (4, 3)])
async def test_session_of_another_credentials_version_is_revoked_and_rejected(
    session_version: int, user_version: int
) -> None:
    owner = replace(make_user("Owner"), credentials_version=user_version)
    store, uow = _world(owner, sessions={TOKEN: _session_of(owner.id, session_version)})

    with pytest.raises(NotAuthenticatedError) as caught:
        await authenticate(TOKEN, store, uow)

    assert store.revoked == [TOKEN]
    assert TOKEN not in store.sessions
    assert store.revoked_inside_uow == [False]
    assert str(caught.value) == "Session is missing or invalid"


async def test_session_of_the_current_credentials_version_passes() -> None:
    owner = replace(make_user("Owner"), credentials_version=5)
    store, uow = _world(owner, sessions={TOKEN: _session_of(owner.id, 5)})

    assert await authenticate(TOKEN, store, uow) == owner
    assert store.revoked == []


async def test_authentication_does_not_commit() -> None:
    owner = make_user()
    store, uow = _world(owner, sessions={TOKEN: _session_of(owner.id)})

    await authenticate(TOKEN, store, uow)

    assert uow.commits == 0
    assert uow.active is False


async def test_session_of_deleted_user_is_revoked_and_rejected() -> None:
    store, uow = _world(make_user(), sessions={TOKEN: _session_of(uuid.uuid7())})

    with pytest.raises(NotAuthenticatedError):
        await authenticate(TOKEN, store, uow)

    assert store.revoked == [TOKEN]


async def test_orphan_session_is_revoked_outside_the_unit_of_work() -> None:
    store, uow = _world(sessions={TOKEN: _session_of(uuid.uuid7())})

    with pytest.raises(NotAuthenticatedError):
        await authenticate(TOKEN, store, uow)

    assert store.revoked_inside_uow == [False]


async def _rejection_message(token: str | None, store: FakeStore, uow: FakeUnitOfWork) -> str:
    with pytest.raises(NotAuthenticatedError) as caught:
        await authenticate(token, store, uow)
    return caught.value.message


async def test_every_rejection_reads_the_same() -> None:
    orphan_owner = uuid.uuid7()
    store, uow = _world(sessions={OTHER_TOKEN: _session_of(orphan_owner)})

    messages = {
        await _rejection_message(None, store, uow),
        await _rejection_message(TOKEN, store, uow),
        await _rejection_message(OTHER_TOKEN, store, uow),
    }

    assert len(messages) == 1
    assert messages.pop()


async def test_rejection_reveals_no_identifiers() -> None:
    orphan_owner = uuid.uuid7()
    store, uow = _world(sessions={TOKEN: _session_of(orphan_owner)})

    message = await _rejection_message(TOKEN, store, uow)

    assert str(orphan_owner) not in message
    assert orphan_owner.hex not in message
    assert TOKEN not in message


async def test_store_outage_during_resolve_is_not_disguised_as_rejection() -> None:
    outage = DependencyUnavailableError("Session store is unavailable")
    uow = FakeUnitOfWork()
    store = FakeStore(uow=uow, resolve_failure=outage)

    with pytest.raises(DependencyUnavailableError) as caught:
        await authenticate(TOKEN, store, uow)

    assert caught.value is outage


async def test_store_outage_while_revoking_orphan_is_not_disguised_as_rejection() -> None:
    outage = DependencyUnavailableError("Session store is unavailable")
    uow = FakeUnitOfWork()
    store = FakeStore({TOKEN: _session_of(uuid.uuid7())}, uow, revoke_failure=outage)

    with pytest.raises(DependencyUnavailableError) as caught:
        await authenticate(TOKEN, store, uow)

    assert caught.value is outage


async def test_logout_revokes_the_session() -> None:
    owner = make_user()
    store, _ = _world(owner, sessions={TOKEN: _session_of(owner.id)})

    await logout(TOKEN, store, FakeEvents())

    assert store.revoked == [TOKEN]
    assert TOKEN not in store.sessions


async def test_logout_names_the_user_of_the_session() -> None:
    owner = make_user()
    store, _ = _world(owner, sessions={TOKEN: _session_of(owner.id)})
    events = FakeEvents()

    await logout(TOKEN, store, events)

    assert events.recorded == [("logout", str(owner.id))]


async def test_logout_with_dead_token_is_an_anonymous_event() -> None:
    store, _ = _world(sessions={OTHER_TOKEN: _session_of(uuid.uuid7())})
    events = FakeEvents()

    await logout(TOKEN, store, events)

    assert store.revoked == [TOKEN]
    assert events.recorded == [("logout", "-")]
    assert OTHER_TOKEN in store.sessions


@pytest.mark.parametrize("token", [None, ""], ids=["none", "empty"])
async def test_logout_without_token_touches_nothing(token: str | None) -> None:
    store, _ = _world()
    events = FakeEvents()

    await logout(token, store, events)

    assert store.resolved == []
    assert store.revoked == []
    assert events.recorded == []


async def test_store_outage_during_logout_is_reported() -> None:
    outage = DependencyUnavailableError("Session store is unavailable")
    store = FakeStore(revoke_failure=outage)

    with pytest.raises(DependencyUnavailableError) as caught:
        await logout(TOKEN, store, FakeEvents())

    assert caught.value is outage


async def test_store_outage_while_resolving_on_logout_is_reported_without_event() -> None:
    outage = DependencyUnavailableError("Session store is unavailable")
    store = FakeStore(resolve_failure=outage)
    events = FakeEvents()

    with pytest.raises(DependencyUnavailableError) as caught:
        await logout(TOKEN, store, events)

    assert caught.value is outage
    assert events.recorded == []

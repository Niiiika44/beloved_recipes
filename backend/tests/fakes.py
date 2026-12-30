import uuid
from collections.abc import Collection, Generator, Iterable, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from types import TracebackType
from typing import Self

from app.core.limits import RateLimit
from app.core.queues import QueueStateDTO
from app.modules.identity.domain.enums import (
    EmailPurpose,
    IdentityProvider,
    LoginMethod,
    TokenPurpose,
    WorkspaceRole,
    WorkspaceTheme,
)
from app.modules.identity.service.dto import (
    EmailJobDTO,
    InviteAuthorDTO,
    InviteDTO,
    InvitePreviewDTO,
    InviteRecordDTO,
    MembershipDTO,
    OidcIdentityDTO,
    OneTimeTokenDTO,
    PasswordCheckDTO,
    PendingLoginDTO,
    ProviderRejectionDTO,
    ReleasedNicknameDTO,
    SessionDTO,
    UserDTO,
    WorkspaceDTO,
    WorkspaceMemberDTO,
)
from app.modules.identity.service.ports.deleted_workspace_repository import (
    DeletedWorkspaceRepository,
)
from app.modules.identity.service.ports.delivery_telemetry import DeliveryOutcome
from app.modules.identity.service.ports.email_job_repository import EmailJobRepository
from app.modules.identity.service.ports.invite_repository import InviteRepository
from app.modules.identity.service.ports.membership_repository import MembershipRepository
from app.modules.identity.service.ports.nickname_repository import NicknameRepository
from app.modules.identity.service.ports.password_repository import PasswordRepository
from app.modules.identity.service.ports.user_repository import UserRepository
from app.modules.identity.service.ports.workspace_repository import WorkspaceRepository

VERIFIED_AT = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
WORKSPACE_CREATED_AT = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
INVITE_CREATED_AT = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
INVITE_REVOKED_AT = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
INVITE_USED_AT = datetime(2026, 12, 2, 13, 0, tzinfo=UTC)


def make_user(name: str = "Cook", nickname: str | None = None) -> UserDTO:
    return UserDTO(
        id=uuid.uuid7(),
        nickname=nickname,
        email=f"{name.lower()}@example.com",
        display_name=name,
        avatar_url=None,
        email_verified_at=None,
        credentials_version=0,
    )


class FakeUsers:
    def __init__(self, uow: FakeUnitOfWork) -> None:
        self._uow = uow

    async def get(self, user_id: uuid.UUID) -> UserDTO | None:
        self._uow.record("get")
        return self._uow.stored.get(user_id)

    async def get_for_update(self, user_id: uuid.UUID) -> UserDTO | None:
        self._uow.record("get_for_update")
        return self._uow.stored.get(user_id)

    async def create(
        self,
        email: str,
        display_name: str,
        avatar_url: str | None = None,
        email_verified: bool = False,
    ) -> uuid.UUID | None:
        self._uow.record("create")
        if self._uow.find_email(email) is not None:
            return None
        user = UserDTO(
            id=uuid.uuid7(),
            nickname=None,
            email=email,
            display_name=display_name,
            avatar_url=avatar_url,
            email_verified_at=VERIFIED_AT if email_verified else None,
            credentials_version=0,
        )
        self._uow.stored[user.id] = user
        self._uow.created.append(user)
        return user.id

    async def find_by_email(self, email: str) -> UserDTO | None:
        self._uow.record("find_by_email")
        return self._uow.find_email(email)

    async def mark_email_verified(self, user_id: uuid.UUID) -> None:
        self._uow.record("mark_email_verified")
        self._uow.verified.append(user_id)
        user = self._uow.stored.get(user_id)
        if user is not None and user.email_verified_at is None:
            self._uow.stored[user_id] = replace(user, email_verified_at=VERIFIED_AT)

    async def find_by_identity(self, provider: IdentityProvider, subject: str) -> UserDTO | None:
        self._uow.record("find_by_identity")
        for (user_id, linked_provider), linked_subject in self._uow.identities.items():
            if linked_provider == provider and linked_subject == subject:
                return self._uow.stored.get(user_id)
        return None

    async def get_identity_subject(
        self, user_id: uuid.UUID, provider: IdentityProvider
    ) -> str | None:
        self._uow.record("get_identity_subject")
        return self._uow.identities.get((user_id, provider))

    async def link_identity(
        self, user_id: uuid.UUID, provider: IdentityProvider, subject: str
    ) -> None:
        self._uow.record("link_identity")
        for (owner, linked_provider), linked_subject in self._uow.identities.items():
            if linked_provider == provider and linked_subject == subject and owner != user_id:
                raise AssertionError("unique (provider, subject) violated")
        self._uow.identities[(user_id, provider)] = subject

    async def unlink_identity(self, user_id: uuid.UUID, provider: IdentityProvider) -> None:
        self._uow.record("unlink_identity")
        self._uow.identities.pop((user_id, provider), None)

    async def update_profile(
        self, user_id: uuid.UUID, email: str, display_name: str, avatar_url: str | None
    ) -> None:
        self._uow.record("update_profile")
        user = self._uow.stored[user_id]
        self._uow.stored[user_id] = replace(
            user, email=email, display_name=display_name, avatar_url=avatar_url
        )

    async def bump_credentials_version(self, user_id: uuid.UUID) -> int:
        self._uow.record("bump_credentials_version")
        user = self._uow.stored[user_id]
        bumped = replace(user, credentials_version=user.credentials_version + 1)
        self._uow.stored[user_id] = bumped
        return bumped.credentials_version


class FakeNicknames:
    def __init__(self, uow: FakeUnitOfWork) -> None:
        self._uow = uow

    async def lock(self, nicknames: Collection[str]) -> None:
        self._uow.record("lock")
        self._uow.locked.append(sorted(nicknames))

    async def get_owner(self, nickname: str) -> uuid.UUID | None:
        self._uow.record("get_owner")
        owners = [user.id for user in self._uow.stored.values() if user.nickname == nickname]
        return owners[0] if owners else None

    async def get_release(self, nickname: str) -> ReleasedNicknameDTO | None:
        self._uow.record("get_release")
        return self._uow.releases.get(nickname)

    async def change(self, user_id: uuid.UUID, current: str | None, new: str) -> None:
        self._uow.record("change")
        self._uow.changes.append((user_id, current, new))

    async def purge_released(self, older_than: timedelta) -> None:
        self._uow.record("purge_released")
        self._uow.purged.append(("released_nicknames", older_than))


class FakePasswords:
    def __init__(self, uow: FakeUnitOfWork) -> None:
        self._uow = uow

    async def set_hash(self, user_id: uuid.UUID, password_hash: str) -> None:
        self._uow.record("set_hash")
        self._uow.password_hashes[user_id] = password_hash

    async def get_hash(self, user_id: uuid.UUID) -> str | None:
        self._uow.record("get_hash")
        return self._uow.password_hashes.get(user_id)

    async def delete(self, user_id: uuid.UUID) -> None:
        self._uow.record("delete_password")
        self._uow.password_hashes.pop(user_id, None)


class FakeEmailJobs:
    def __init__(self, uow: FakeUnitOfWork) -> None:
        self._uow = uow

    async def enqueue(self, purpose: EmailPurpose, user_id: uuid.UUID) -> None:
        self._uow.record("enqueue")
        self._uow.jobs.append((purpose, user_id))

    async def claim(self, batch: int, lease: timedelta) -> list[EmailJobDTO]:
        self._uow.record("claim")
        self._uow.claims.append((batch, lease))
        taken = self._uow.queued[:batch]
        del self._uow.queued[:batch]
        return taken

    async def complete(self, job_id: uuid.UUID) -> None:
        self._uow.record("complete")
        self._uow.outcomes.append(("complete", job_id, None, None))

    async def retry(self, job_id: uuid.UUID, delay: timedelta, error: str) -> None:
        self._uow.record("retry")
        self._uow.outcomes.append(("retry", job_id, delay, error))

    async def fail(self, job_id: uuid.UUID, error: str) -> None:
        self._uow.record("fail")
        self._uow.outcomes.append(("fail", job_id, None, error))

    async def purge_failed(self, older_than: timedelta) -> None:
        self._uow.record("purge_failed")
        self._uow.purged.append(("email_jobs", older_than))

    async def queue_state(self) -> QueueStateDTO:
        raise NotImplementedError


class FakeDeletedWorkspaces:
    def __init__(self, uow: FakeUnitOfWork) -> None:
        self._uow = uow

    async def add(self, workspace_id: uuid.UUID) -> None:
        self._uow.record("note_deletion")
        self._uow.deletion_notes[workspace_id] = False

    async def list_unfinished(self, limit: int) -> list[uuid.UUID]:
        return [key for key, finished in self._uow.deletion_notes.items() if not finished][:limit]

    async def list_finished(self) -> list[uuid.UUID]:
        return [key for key, finished in self._uow.deletion_notes.items() if finished]

    async def finish(self, workspace_id: uuid.UUID) -> None:
        self._uow.deletion_notes[workspace_id] = True

    async def purge_finished(self, older_than: timedelta) -> None:
        self._uow.purged.append(("deleted_workspaces", older_than))

    async def find(self, workspace_ids: Collection[uuid.UUID]) -> set[uuid.UUID]:
        return set(workspace_ids) & set(self._uow.deletion_notes)


class FakeWorkspaces:
    def __init__(self, uow: FakeUnitOfWork) -> None:
        self._uow = uow

    async def create(self, name: str, theme: WorkspaceTheme) -> WorkspaceDTO:
        self._uow.record("create_workspace")
        workspace = WorkspaceDTO(
            id=uuid.uuid7(), name=name, theme=theme, created_at=WORKSPACE_CREATED_AT
        )
        self._uow.workspace_records[workspace.id] = workspace
        return workspace

    async def get(self, workspace_id: uuid.UUID) -> WorkspaceDTO | None:
        self._uow.record("get_workspace")
        return self._uow.workspace_records.get(workspace_id)

    async def lock(self, workspace_id: uuid.UUID) -> bool:
        self._uow.record("lock_workspace")
        return workspace_id in self._uow.workspace_records

    async def update(
        self, workspace_id: uuid.UUID, name: str | None, theme: WorkspaceTheme | None
    ) -> WorkspaceDTO | None:
        self._uow.record("update_workspace")
        self._uow.workspace_updates.append((workspace_id, name, theme))
        current = self._uow.workspace_records.get(workspace_id)
        if current is None:
            return None
        updated = replace(
            current,
            name=current.name if name is None else name,
            theme=current.theme if theme is None else theme,
        )
        self._uow.workspace_records[workspace_id] = updated
        return updated

    async def find(self, workspace_ids: Collection[uuid.UUID]) -> set[uuid.UUID]:
        return set(workspace_ids) & set(self._uow.workspace_records)

    async def delete(self, workspace_id: uuid.UUID) -> None:
        self._uow.record("delete_workspace")
        self._uow.workspace_records.pop(workspace_id, None)
        self._uow.membership_records = {
            user_id: membership
            for user_id, membership in self._uow.membership_records.items()
            if membership.workspace_id != workspace_id
        }
        self._uow.invite_records = {
            invite_id: invite
            for invite_id, invite in self._uow.invite_records.items()
            if invite.workspace_id != workspace_id
        }


class FakeMemberships:
    def __init__(self, uow: FakeUnitOfWork) -> None:
        self._uow = uow

    async def add(self, workspace_id: uuid.UUID, user_id: uuid.UUID, role: WorkspaceRole) -> bool:
        self._uow.record("add_membership")
        if self._uow.membership_conflict or user_id in self._uow.membership_records:
            return False
        workspace = self._uow.workspace_records[workspace_id]
        self._uow.membership_records[user_id] = MembershipDTO(
            workspace_id=workspace_id, workspace_name=workspace.name, role=role
        )
        return True

    async def get_by_user(self, user_id: uuid.UUID) -> MembershipDTO | None:
        self._uow.record("get_by_user")
        return self._uow.membership_records.get(user_id)

    async def get_role(self, workspace_id: uuid.UUID, user_id: uuid.UUID) -> WorkspaceRole | None:
        self._uow.record("get_role")
        membership = self._uow.membership_records.get(user_id)
        if membership is None or membership.workspace_id != workspace_id:
            return None
        return membership.role

    async def list_members(self, workspace_id: uuid.UUID, limit: int) -> list[WorkspaceMemberDTO]:
        self._uow.record("list_members")
        self._uow.member_limits.append(limit)
        return self._uow.member_rows.get(workspace_id, [])[:limit]

    async def count(self, workspace_id: uuid.UUID) -> int:
        self._uow.record("count_members")
        return sum(
            membership.workspace_id == workspace_id
            for membership in self._uow.membership_records.values()
        )

    async def remove(self, workspace_id: uuid.UUID, user_id: uuid.UUID) -> None:
        self._uow.record("remove_membership")
        membership = self._uow.membership_records.get(user_id)
        if membership is not None and membership.workspace_id == workspace_id:
            del self._uow.membership_records[user_id]

    async def set_role(
        self, workspace_id: uuid.UUID, user_id: uuid.UUID, role: WorkspaceRole
    ) -> None:
        self._uow.record("set_role")
        self._uow.role_changes.append((user_id, role))
        membership = self._uow.membership_records.get(user_id)
        if membership is not None and membership.workspace_id == workspace_id:
            self._uow.membership_records[user_id] = replace(membership, role=role)


@dataclass
class StoredInvite:
    workspace_id: uuid.UUID
    invite: InviteDTO
    token_hash: bytes = b""
    author_id: uuid.UUID | None = None
    used_at: datetime | None = None
    used_by: uuid.UUID | None = None
    revoked_at: datetime | None = None

    def is_active(self, now: datetime) -> bool:
        return self.used_at is None and self.revoked_at is None and self.invite.expires_at > now

    def record(self) -> InviteRecordDTO:
        return InviteRecordDTO(
            id=self.invite.id,
            workspace_id=self.workspace_id,
            used_at=self.used_at,
            revoked_at=self.revoked_at,
            expires_at=self.invite.expires_at,
        )


class FakeInvites:
    def __init__(self, uow: FakeUnitOfWork) -> None:
        self._uow = uow

    async def create(
        self, workspace_id: uuid.UUID, created_by: uuid.UUID, token_hash: bytes, ttl: timedelta
    ) -> InviteDTO:
        self._uow.record("create_invite")
        author = self._uow.stored.get(created_by)
        invite = InviteDTO(
            id=uuid.uuid7(),
            created_by=None
            if author is None
            else InviteAuthorDTO(nickname=author.nickname, display_name=author.display_name),
            created_at=INVITE_CREATED_AT,
            expires_at=INVITE_CREATED_AT + ttl,
        )
        self._uow.invite_records[invite.id] = StoredInvite(
            workspace_id=workspace_id, invite=invite, token_hash=token_hash, author_id=created_by
        )
        return invite

    async def count_active(self, workspace_id: uuid.UUID, now: datetime) -> int:
        self._uow.record("count_active_invites")
        return sum(
            stored.workspace_id == workspace_id and stored.is_active(now)
            for stored in self._uow.invite_records.values()
        )

    async def list_active(
        self, workspace_id: uuid.UUID, now: datetime, limit: int
    ) -> list[InviteDTO]:
        self._uow.record("list_active_invites")
        self._uow.invite_limits.append(limit)
        active = [
            stored.invite
            for stored in reversed(self._uow.invite_records.values())
            if stored.workspace_id == workspace_id and stored.is_active(now)
        ]
        return active[:limit]

    async def get_record_for_update(
        self, workspace_id: uuid.UUID, invite_id: uuid.UUID
    ) -> InviteRecordDTO | None:
        self._uow.record("lock_invite")
        stored = self._uow.invite_records.get(invite_id)
        if stored is None or stored.workspace_id != workspace_id:
            return None
        return stored.record()

    async def mark_revoked(self, invite_id: uuid.UUID) -> None:
        self._uow.record("revoke_invite")
        self._uow.invite_records[invite_id].revoked_at = INVITE_REVOKED_AT

    async def find_by_token_hash(self, token_hash: bytes) -> InviteRecordDTO | None:
        self._uow.record("find_invite")
        for stored in self._uow.invite_records.values():
            if stored.token_hash == token_hash:
                return stored.record()
        return None

    async def get_preview(self, invite_id: uuid.UUID) -> InvitePreviewDTO | None:
        self._uow.record("get_preview")
        stored = self._uow.invite_records.get(invite_id)
        if stored is None:
            return None
        workspace = self._uow.workspace_records[stored.workspace_id]
        return InvitePreviewDTO(
            workspace_name=workspace.name,
            member_count=sum(
                membership.workspace_id == stored.workspace_id
                for membership in self._uow.membership_records.values()
            ),
            inviter=stored.invite.created_by,
            expires_at=stored.invite.expires_at,
        )

    async def mark_used(self, invite_id: uuid.UUID, user_id: uuid.UUID) -> None:
        self._uow.record("use_invite")
        stored = self._uow.invite_records[invite_id]
        stored.used_at = INVITE_USED_AT
        stored.used_by = user_id

    async def purge(self, older_than: timedelta) -> None:
        self._uow.record("purge_invites")
        self._uow.purged.append(("invites", older_than))

    async def revoke_created_by(
        self, workspace_id: uuid.UUID, user_id: uuid.UUID, now: datetime
    ) -> list[uuid.UUID]:
        self._uow.record("revoke_created_by")
        revoked: list[uuid.UUID] = []
        for stored in self._uow.invite_records.values():
            if (
                stored.workspace_id == workspace_id
                and stored.author_id == user_id
                and stored.is_active(now)
            ):
                stored.revoked_at = INVITE_REVOKED_AT
                revoked.append(stored.invite.id)
        return revoked


class FakeUnitOfWork:
    users: UserRepository
    nicknames: NicknameRepository
    passwords: PasswordRepository
    email_jobs: EmailJobRepository
    workspaces: WorkspaceRepository
    deleted_workspaces: DeletedWorkspaceRepository
    memberships: MembershipRepository
    invites: InviteRepository

    def __init__(
        self,
        users: Iterable[UserDTO] = (),
        memberships: dict[uuid.UUID, MembershipDTO] | None = None,
        releases: dict[str, ReleasedNicknameDTO] | None = None,
    ) -> None:
        self.stored = {user.id: user for user in users}
        self.membership_records = dict(memberships or {})
        self.workspace_records: dict[uuid.UUID, WorkspaceDTO] = {}
        self.deletion_notes: dict[uuid.UUID, bool] = {}
        self.membership_conflict = False
        self.member_rows: dict[uuid.UUID, list[WorkspaceMemberDTO]] = {}
        self.member_limits: list[int] = []
        self.workspace_updates: list[tuple[uuid.UUID, str | None, WorkspaceTheme | None]] = []
        self.role_changes: list[tuple[uuid.UUID, WorkspaceRole]] = []
        self.invite_records: dict[uuid.UUID, StoredInvite] = {}
        self.invite_limits: list[int] = []
        self.releases = dict(releases or {})
        self.active = False
        self.commits = 0
        self.calls: list[str] = []
        self.locked: list[list[str]] = []
        self.changes: list[tuple[uuid.UUID, str | None, str]] = []
        self.created: list[UserDTO] = []
        self.password_hashes: dict[uuid.UUID, str] = {}
        self.jobs: list[tuple[EmailPurpose, uuid.UUID]] = []
        self.verified: list[uuid.UUID] = []
        self.identities: dict[tuple[uuid.UUID, IdentityProvider], str] = {}
        self.purged: list[tuple[str, timedelta]] = []
        self.queued: list[EmailJobDTO] = []
        self.claims: list[tuple[int, timedelta]] = []
        self.outcomes: list[tuple[str, uuid.UUID, timedelta | None, str | None]] = []
        self.users = FakeUsers(self)
        self.nicknames = FakeNicknames(self)
        self.passwords = FakePasswords(self)
        self.email_jobs = FakeEmailJobs(self)
        self.workspaces = FakeWorkspaces(self)
        self.deleted_workspaces = FakeDeletedWorkspaces(self)
        self.memberships = FakeMemberships(self)
        self.invites = FakeInvites(self)

    def find_email(self, email: str) -> UserDTO | None:
        found = [user for user in self.stored.values() if user.email.lower() == email.lower()]
        return found[0] if found else None

    def record(self, call: str) -> None:
        assert self.active, f"{call} used outside the unit of work"
        self.calls.append(call)

    async def commit(self) -> None:
        self.record("commit")
        self.commits += 1

    async def __aenter__(self) -> Self:
        self.active = True
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        self.active = False


class FakeLimiter:
    def __init__(
        self,
        uow: FakeUnitOfWork | None = None,
        retry_after: int | None = None,
        failure: Exception | None = None,
        refusing: str = "",
    ) -> None:
        self.uow = uow
        self.retry_after = retry_after
        self.failure = failure
        self.refusing = refusing
        self.hits: list[tuple[str, RateLimit]] = []
        self.hit_inside_uow: list[bool] = []

    async def hit(self, key: str, rule: RateLimit) -> int | None:
        self.hits.append((key, rule))
        if self.uow is not None:
            self.uow.calls.append("hit")
            self.hit_inside_uow.append(self.uow.active)
        if self.failure is not None:
            raise self.failure
        return self.retry_after if key.startswith(self.refusing) else None


class FakeHasher:
    def __init__(
        self,
        uow: FakeUnitOfWork | None = None,
        accepted: Mapping[str, str] | None = None,
        outdated: Collection[str] = (),
    ) -> None:
        self.uow = uow
        self.accepted = dict(accepted or {})
        self.outdated = set(outdated)
        self.passwords: list[str] = []
        self.verified: list[tuple[str, str]] = []
        self.dummies: list[str] = []
        self.inside_uow: list[bool] = []

    def _record(self, call: str) -> None:
        if self.uow is not None:
            self.uow.calls.append(call)
            self.inside_uow.append(self.uow.active)

    async def hash_password(self, password: str) -> str:
        self.passwords.append(password)
        self._record("hash")
        return f"$argon2id$fake${len(self.passwords)}"

    async def verify(self, password_hash: str, password: str) -> PasswordCheckDTO:
        self.verified.append((password_hash, password))
        self._record("verify")
        matches = self.accepted.get(password_hash) == password
        return PasswordCheckDTO(
            matches=matches, needs_rehash=matches and password_hash in self.outdated
        )

    async def verify_dummy(self, password: str) -> None:
        self.dummies.append(password)
        self._record("verify_dummy")


class FakeBreachChecker:
    def __init__(self, answer: bool | None = False, uow: FakeUnitOfWork | None = None) -> None:
        self.answer = answer
        self.uow = uow
        self.passwords: list[str] = []

    async def is_breached(self, password: str) -> bool | None:
        self.passwords.append(password)
        if self.uow is not None:
            self.uow.calls.append("is_breached")
        return self.answer


class FakeEvents:
    def __init__(self) -> None:
        self.recorded: list[tuple[str, ...]] = []

    def rate_limited(self, action: str, scope: str) -> None:
        self.recorded.append(("rate_limited", action, scope))

    def breach_check_unavailable(self) -> None:
        self.recorded.append(("breach_check_unavailable",))

    def email_confirmed(self, user_id: uuid.UUID) -> None:
        self.recorded.append(("email_confirmed", str(user_id)))

    def login_succeeded(self, user_id: uuid.UUID, method: LoginMethod) -> None:
        self.recorded.append(("login_succeeded", str(user_id), method.value))

    def login_failed(self, user_id: uuid.UUID | None, reason: str) -> None:
        self.recorded.append(("login_failed", str(user_id) if user_id else "-", reason))

    def logout(self, user_id: uuid.UUID | None) -> None:
        self.recorded.append(("logout", str(user_id) if user_id else "-"))

    def password_reset_requested(self, user_id: uuid.UUID | None) -> None:
        self.recorded.append(("password_reset_requested", str(user_id) if user_id else "-"))

    def password_reset_completed(self, user_id: uuid.UUID) -> None:
        self.recorded.append(("password_reset_completed", str(user_id)))

    def password_changed(self, user_id: uuid.UUID) -> None:
        self.recorded.append(("password_changed", str(user_id)))

    def reset_token_cleanup_failed(self) -> None:
        self.recorded.append(("reset_token_cleanup_failed",))

    def google_linked(self, user_id: uuid.UUID, subject: str) -> None:
        self.recorded.append(("google_linked", str(user_id), subject))

    def account_relinked(self, user_id: uuid.UUID, old_subject: str, new_subject: str) -> None:
        self.recorded.append(("account_relinked", str(user_id), old_subject, new_subject))

    def unverified_account_claimed(self, user_id: uuid.UUID) -> None:
        self.recorded.append(("unverified_account_claimed", str(user_id)))

    def google_login_rejected(self, user_id: uuid.UUID | None, reason: str) -> None:
        self.recorded.append(("google_login_rejected", str(user_id) if user_id else "-", reason))

    def google_disowned(self, user_id: uuid.UUID) -> None:
        self.recorded.append(("google_disowned", str(user_id)))

    def invite_rejected(self, user_id: uuid.UUID | None, reason: str) -> None:
        self.recorded.append(("invite_rejected", str(user_id) if user_id else "-", reason))


class FakeAudit:
    def __init__(self, uow: FakeUnitOfWork | None = None) -> None:
        self.uow = uow
        self.recorded: list[tuple[str, ...]] = []

    def workspace_created(self, workspace_id: uuid.UUID, user_id: uuid.UUID) -> None:
        self.recorded.append(("workspace_created", str(workspace_id), str(user_id)))
        if self.uow is not None:
            self.uow.calls.append("workspace_created")

    def workspace_updated(
        self, workspace_id: uuid.UUID, user_id: uuid.UUID, fields: Sequence[str]
    ) -> None:
        self.recorded.append(
            ("workspace_updated", str(workspace_id), str(user_id), ",".join(sorted(fields)))
        )
        if self.uow is not None:
            self.uow.calls.append("workspace_updated")

    def invite_created(
        self, workspace_id: uuid.UUID, user_id: uuid.UUID, invite_id: uuid.UUID
    ) -> None:
        self.recorded.append(("invite_created", str(workspace_id), str(user_id), str(invite_id)))
        if self.uow is not None:
            self.uow.calls.append("invite_created")

    def invite_revoked(
        self, workspace_id: uuid.UUID, user_id: uuid.UUID, invite_id: uuid.UUID
    ) -> None:
        self.recorded.append(("invite_revoked", str(workspace_id), str(user_id), str(invite_id)))
        if self.uow is not None:
            self.uow.calls.append("invite_revoked")

    def member_joined(
        self, workspace_id: uuid.UUID, user_id: uuid.UUID, invite_id: uuid.UUID
    ) -> None:
        self.recorded.append(("member_joined", str(workspace_id), str(user_id), str(invite_id)))
        if self.uow is not None:
            self.uow.calls.append("member_joined")

    def member_left(self, workspace_id: uuid.UUID, user_id: uuid.UUID) -> None:
        self.recorded.append(("member_left", str(workspace_id), str(user_id)))
        if self.uow is not None:
            self.uow.calls.append("member_left")

    def member_removed(
        self, workspace_id: uuid.UUID, actor_id: uuid.UUID, user_id: uuid.UUID
    ) -> None:
        self.recorded.append(("member_removed", str(workspace_id), str(actor_id), str(user_id)))
        if self.uow is not None:
            self.uow.calls.append("member_removed")

    def ownership_transferred(
        self, workspace_id: uuid.UUID, from_user_id: uuid.UUID, to_user_id: uuid.UUID
    ) -> None:
        self.recorded.append(
            ("ownership_transferred", str(workspace_id), str(from_user_id), str(to_user_id))
        )
        if self.uow is not None:
            self.uow.calls.append("ownership_transferred")

    def workspace_deleted(self, workspace_id: uuid.UUID, user_id: uuid.UUID) -> None:
        self.recorded.append(("workspace_deleted", str(workspace_id), str(user_id)))
        if self.uow is not None:
            self.uow.calls.append("workspace_deleted")


class FakeSessions:
    def __init__(
        self,
        uow: FakeUnitOfWork | None = None,
        live: Mapping[str, uuid.UUID] | None = None,
        failure: Exception | None = None,
    ) -> None:
        self.uow = uow
        self.failure = failure
        self.live = dict(live or {})
        self.versions: dict[str, int] = {}
        self.created: list[tuple[uuid.UUID, str]] = []
        self.revoked: list[str] = []
        self.order: list[str] = []
        self.inside_uow: list[bool] = []

    def _record(self, call: str) -> None:
        self.order.append(call)
        if self.uow is not None:
            self.uow.calls.append(call)
            self.inside_uow.append(self.uow.active)
        if self.failure is not None:
            raise self.failure

    async def create(self, user_id: uuid.UUID, credentials_version: int) -> str:
        self._record("create_session")
        token = f"session-{len(self.created) + 1}"
        self.created.append((user_id, token))
        self.live[token] = user_id
        self.versions[token] = credentials_version
        return token

    async def resolve(self, token: str) -> SessionDTO | None:
        self._record("resolve_session")
        user_id = self.live.get(token)
        if user_id is None:
            return None
        return SessionDTO(
            user_id=user_id,
            created_at=datetime(2026, 11, 23, tzinfo=UTC),
            credentials_version=self.versions.get(token, 0),
        )

    async def revoke(self, token: str) -> None:
        self._record("revoke_session")
        self.revoked.append(token)
        self.live.pop(token, None)


class FakeTokens:
    def __init__(
        self,
        uow: FakeUnitOfWork | None = None,
        failure: Exception | None = None,
        peek_failure: Exception | None = None,
        consume_failure: Exception | None = None,
    ) -> None:
        self.uow = uow
        self.failure = failure
        self.peek_failure = peek_failure
        self.consume_failure = consume_failure
        self.issued: list[tuple[TokenPurpose, uuid.UUID, timedelta, str]] = []
        self.versions: list[int] = []
        self.live: dict[tuple[TokenPurpose, str], OneTimeTokenDTO] = {}
        self.consumed: list[tuple[TokenPurpose, str]] = []

    def _record(self, call: str) -> None:
        if self.uow is not None:
            self.uow.calls.append(call)

    def plant(
        self, purpose: TokenPurpose, token: str, user_id: uuid.UUID, credentials_version: int
    ) -> None:
        self.live[(purpose, token)] = OneTimeTokenDTO(user_id, credentials_version)

    async def issue(
        self, purpose: TokenPurpose, user_id: uuid.UUID, credentials_version: int, ttl: timedelta
    ) -> str:
        self._record("issue")
        if self.failure is not None:
            raise self.failure
        token = f"token-{len(self.issued) + 1}"
        self.issued.append((purpose, user_id, ttl, token))
        self.versions.append(credentials_version)
        self.plant(purpose, token, user_id, credentials_version)
        return token

    async def peek(self, purpose: TokenPurpose, token: str) -> OneTimeTokenDTO | None:
        self._record("peek")
        if self.peek_failure is not None:
            raise self.peek_failure
        return self.live.get((purpose, token))

    async def consume(self, purpose: TokenPurpose, token: str) -> OneTimeTokenDTO | None:
        self._record("consume")
        self.consumed.append((purpose, token))
        if self.consume_failure is not None:
            raise self.consume_failure
        return self.live.pop((purpose, token), None)


class FakeMailer:
    def __init__(
        self, uow: FakeUnitOfWork | None = None, failures: Iterable[Exception] = ()
    ) -> None:
        self.uow = uow
        self.failures = list(failures)
        self.sent: list[tuple[str, str, EmailPurpose, str | None]] = []
        self.sent_inside_uow: list[bool] = []

    async def send(
        self, recipient: str, recipient_name: str, purpose: EmailPurpose, link: str | None
    ) -> None:
        if self.uow is not None:
            self.uow.calls.append("send")
            self.sent_inside_uow.append(self.uow.active)
        if self.failures:
            raise self.failures.pop(0)
        self.sent.append((recipient, recipient_name, purpose, link))


class FakeOidcProvider:
    def __init__(
        self,
        answer: OidcIdentityDTO | ProviderRejectionDTO | None = None,
        failure: Exception | None = None,
        uow: FakeUnitOfWork | None = None,
    ) -> None:
        self.answer = answer
        self.failure = failure
        self.uow = uow
        self.authorized: list[tuple[str, str, str]] = []
        self.exchanged: list[tuple[str, str]] = []
        self.exchanged_inside_uow: list[bool] = []

    def authorization_url(self, state: str, nonce: str, code_challenge: str) -> str:
        self.authorized.append((state, nonce, code_challenge))
        return f"https://accounts.example/auth?state={state}"

    async def exchange_code(
        self, code: str, code_verifier: str
    ) -> OidcIdentityDTO | ProviderRejectionDTO:
        self.exchanged.append((code, code_verifier))
        if self.uow is not None:
            self.uow.calls.append("exchange_code")
            self.exchanged_inside_uow.append(self.uow.active)
        if self.failure is not None:
            raise self.failure
        assert self.answer is not None
        return self.answer


class FakeLoginStates:
    def __init__(self, failure: Exception | None = None) -> None:
        self.failure = failure
        self.saved: dict[str, PendingLoginDTO] = {}
        self.ttls: list[timedelta] = []
        self.popped: list[str] = []

    async def save(self, state: str, pending: PendingLoginDTO, ttl: timedelta) -> None:
        if self.failure is not None:
            raise self.failure
        self.saved[state] = pending
        self.ttls.append(ttl)

    async def pop(self, state: str) -> PendingLoginDTO | None:
        self.popped.append(state)
        if self.failure is not None:
            raise self.failure
        return self.saved.pop(state, None)


class FakeDeliveryTelemetry:
    def __init__(self) -> None:
        self.attempts: list[tuple[EmailPurpose, str]] = []
        self.open_job: uuid.UUID | None = None

    @contextmanager
    def job(self, job_id: uuid.UUID, purpose: EmailPurpose) -> Generator[None]:
        self.open_job = job_id
        yield
        self.open_job = None

    def attempt_finished(self, purpose: EmailPurpose, outcome: DeliveryOutcome) -> None:
        assert self.open_job is not None
        self.attempts.append((purpose, outcome))

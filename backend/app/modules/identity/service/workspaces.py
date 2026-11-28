from app.core.exceptions import RateLimitedError
from app.modules.identity.domain.enums import WorkspaceRole
from app.modules.identity.domain.exceptions import AlreadyInWorkspaceError, InvalidSessionError
from app.modules.identity.domain.limits import WORKSPACE_CREATE_LIMIT
from app.modules.identity.domain.workspaces import normalize_workspace_name
from app.modules.identity.service.dto import MyWorkspaceDTO, NewWorkspaceDTO, UserDTO
from app.modules.identity.service.ports.audit_events import AuditEvents
from app.modules.identity.service.ports.rate_limiter import RateLimiter
from app.modules.identity.service.ports.security_events import SecurityEvents
from app.modules.identity.service.ports.unit_of_work import UnitOfWork

WORKSPACE_CREATE_PREFIX = "workspace_create:"


async def create_workspace(
    user: UserDTO,
    new: NewWorkspaceDTO,
    uow: UnitOfWork,
    limiter: RateLimiter,
    events: SecurityEvents,
    audit: AuditEvents,
) -> MyWorkspaceDTO:
    name = normalize_workspace_name(new.name)
    async with uow:
        if await uow.users.get_for_update(user.id) is None:
            raise InvalidSessionError()
        if await uow.memberships.get_by_user(user.id) is not None:
            raise AlreadyInWorkspaceError()
        retry_after = await limiter.hit(
            WORKSPACE_CREATE_PREFIX + str(user.id), WORKSPACE_CREATE_LIMIT
        )
        if retry_after is not None:
            events.rate_limited("workspace_create", "user")
            raise RateLimitedError("Workspace creation rate limit exceeded", retry_after)
        workspace = await uow.workspaces.create(name, new.theme)
        if not await uow.memberships.add(workspace.id, user.id, WorkspaceRole.OWNER):
            raise AlreadyInWorkspaceError()
        await uow.commit()
    audit.workspace_created(workspace.id, user.id)
    return MyWorkspaceDTO(workspace=workspace, role=WorkspaceRole.OWNER)

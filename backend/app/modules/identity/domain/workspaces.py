from datetime import timedelta

from app.core.text import line_problem, normalize_line
from app.modules.identity.domain.exceptions import InvalidWorkspaceNameError

WORKSPACE_NAME_MAX_LENGTH = 100
MEMBERS_PER_WORKSPACE = 10
DELETED_WORKSPACE_RETENTION = timedelta(days=30)


def normalize_workspace_name(raw: str) -> str:
    name = normalize_line(raw)
    problem = line_problem(name, WORKSPACE_NAME_MAX_LENGTH)
    if problem is not None:
        raise InvalidWorkspaceNameError(problem)
    return name

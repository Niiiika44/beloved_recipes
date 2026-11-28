from app.modules.identity.domain.exceptions import InvalidWorkspaceNameError
from app.modules.identity.domain.text import line_problem, normalize_line

WORKSPACE_NAME_MAX_LENGTH = 100


def normalize_workspace_name(raw: str) -> str:
    name = normalize_line(raw)
    problem = line_problem(name, WORKSPACE_NAME_MAX_LENGTH)
    if problem is not None:
        raise InvalidWorkspaceNameError(problem)
    return name

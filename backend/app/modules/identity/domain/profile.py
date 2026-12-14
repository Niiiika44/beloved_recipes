from app.core.text import line_problem, normalize_line
from app.modules.identity.domain.exceptions import InvalidDisplayNameError

DISPLAY_NAME_MAX_LENGTH = 100


def normalize_display_name(raw: str) -> str:
    display_name = normalize_line(raw)
    problem = line_problem(display_name, DISPLAY_NAME_MAX_LENGTH)
    if problem is not None:
        raise InvalidDisplayNameError(problem)
    return display_name

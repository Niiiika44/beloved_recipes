from app.core.text import line_problem, normalize_line
from app.modules.catalog.domain.exceptions import InvalidTagNameError

TAG_NAME_MAX_LENGTH = 50


def normalize_tag_name(raw: str) -> str:
    tag = normalize_line(raw)
    problem = line_problem(tag, TAG_NAME_MAX_LENGTH)
    if problem is not None:
        raise InvalidTagNameError(problem)
    return tag

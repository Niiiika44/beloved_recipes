from app.core.text import line_problem, normalize_line
from app.modules.catalog.domain.exceptions import InvalidIngredientNameError

INGREDIENT_NAME_MAX_LENGTH = 100


def normalize_ingredient_name(raw: str) -> str:
    name = normalize_line(raw)
    problem = line_problem(name, INGREDIENT_NAME_MAX_LENGTH)
    if problem is not None:
        raise InvalidIngredientNameError(problem)
    return name

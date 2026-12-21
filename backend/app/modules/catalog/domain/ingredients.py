from app.core.text import line_problem, normalize_line
from app.modules.catalog.domain.enums import MatchRank
from app.modules.catalog.domain.exceptions import InvalidIngredientNameError

INGREDIENT_NAME_MAX_LENGTH = 100


def normalize_ingredient_name(raw: str) -> str:
    name = normalize_line(raw)
    problem = line_problem(name, INGREDIENT_NAME_MAX_LENGTH)
    if problem is not None:
        raise InvalidIngredientNameError(problem)
    return name


def match_rank(key: str, search_name: str, alias_key: str | None) -> MatchRank:
    if key in (search_name, alias_key):
        return MatchRank.EXACT
    if search_name.startswith(key):
        return MatchRank.NAME_START
    if alias_key is not None and alias_key.startswith(key):
        return MatchRank.ALIAS_START
    return MatchRank.WORD_START

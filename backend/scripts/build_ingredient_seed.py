import json
import sys
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.core.text import search_key
from app.modules.catalog.domain.enums import Unit
from app.modules.catalog.domain.exceptions import InvalidIngredientNameError
from app.modules.catalog.domain.ingredients import normalize_ingredient_name

BACKEND = Path(__file__).resolve().parents[1]
SOURCE = BACKEND / "scripts" / "seed" / "ingredients.source.json"
SNAPSHOT = BACKEND / "alembic" / "versions" / "data" / "0012_ingredients.json"
SEED_NAMESPACE = uuid.UUID("2025690b-a189-4bcc-aa2c-00b566790353")

Snapshot = dict[str, list[dict[str, Any]]]


class SeedSourceError(ValueError):
    def __init__(self, problems: list[str]):
        super().__init__("\n".join(problems))
        self.problems = problems


class _SourceModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    slug: str = Field(pattern=r"^[a-z0-9]+([.-][a-z0-9]+)*$")
    name: str


class SourceSubcategory(_SourceModel):
    pass


class SourceCategory(_SourceModel):
    children: list[SourceSubcategory] = []


class SourceIngredient(_SourceModel):
    category: str
    default_unit: Unit | None = None
    aliases: list[str] = []


class SeedSource(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    categories: list[SourceCategory]
    ingredients: list[SourceIngredient]


def category_id(slug: str) -> str:
    return str(uuid.uuid5(SEED_NAMESPACE, f"category:{slug}"))


def ingredient_id(slug: str) -> str:
    return str(uuid.uuid5(SEED_NAMESPACE, f"ingredient:{slug}"))


def _flat_categories(source: SeedSource) -> Iterator[_SourceModel]:
    for category in source.categories:
        yield category
        yield from category.children


def _repeated_slugs(kind: str, items: list[_SourceModel]) -> Iterator[str]:
    seen: set[str] = set()
    for item in items:
        if item.slug in seen:
            yield f"{kind} {item.slug}: slug is repeated"
        seen.add(item.slug)


def _name_problems(owner: str, name: str) -> Iterator[str]:
    try:
        normalized = normalize_ingredient_name(name)
    except InvalidIngredientNameError as error:
        yield f"{owner}: {name!r} is invalid ({error.reason})"
        return
    if normalized != name:
        yield f"{owner}: {name!r} is not normalized"


def _repeated_keys(source: SeedSource) -> Iterator[str]:
    owners: dict[str, str] = {}
    named = [(f"ingredient {item.slug}", item.name) for item in source.ingredients]
    aliased = [
        (f"alias {alias!r} of {item.slug}", alias)
        for item in source.ingredients
        for alias in item.aliases
    ]
    for owner, value in named + aliased:
        key = search_key(value)
        if key in owners:
            yield f"{owner}: same search key as {owners[key]}"
        else:
            owners[key] = owner


def find_problems(source: SeedSource) -> list[str]:
    categories = list(_flat_categories(source))
    known = {category.slug for category in categories}
    problems = [
        *_repeated_slugs("category", categories),
        *_repeated_slugs("ingredient", list(source.ingredients)),
    ]
    for category in categories:
        problems += _name_problems(f"category {category.slug}", category.name)
    for item in source.ingredients:
        owner = f"ingredient {item.slug}"
        if item.category not in known:
            problems.append(f"{owner}: unknown category {item.category!r}")
        for value in (item.name, *item.aliases):
            problems += _name_problems(owner, value)
    problems += _repeated_keys(source)
    return problems


def _category_row(category: _SourceModel, position: int, parent: str | None) -> dict[str, Any]:
    return {
        "id": category_id(category.slug),
        "name": category.name,
        "parent_id": None if parent is None else category_id(parent),
        "position": position,
    }


def build_snapshot(source: SeedSource) -> Snapshot:
    problems = find_problems(source)
    if problems:
        raise SeedSourceError(problems)

    parents = [_category_row(item, index, None) for index, item in enumerate(source.categories)]
    children = [
        _category_row(child, index, parent.slug)
        for parent in source.categories
        for index, child in enumerate(parent.children)
    ]
    return {
        "categories": parents + children,
        "ingredients": [
            {
                "id": ingredient_id(item.slug),
                "name": item.name,
                "search_name": search_key(item.name),
                "category_id": category_id(item.category),
                "default_unit": item.default_unit,
            }
            for item in source.ingredients
        ],
        "aliases": [
            {
                "ingredient_id": ingredient_id(item.slug),
                "alias": alias,
                "search_alias": search_key(alias),
            }
            for item in source.ingredients
            for alias in item.aliases
        ],
    }


def load_source(path: Path = SOURCE) -> SeedSource:
    return SeedSource.model_validate_json(path.read_text(encoding="utf-8"))


def render(snapshot: Snapshot) -> str:
    return json.dumps(snapshot, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def main() -> None:
    snapshot = build_snapshot(load_source())
    SNAPSHOT.parent.mkdir(exist_ok=True)
    SNAPSHOT.write_text(render(snapshot), encoding="utf-8")
    counts = ", ".join(f"{len(rows)} {kind}" for kind, rows in snapshot.items())
    sys.stdout.write(f"{SNAPSHOT.relative_to(BACKEND)}: {counts}\n")


if __name__ == "__main__":
    main()

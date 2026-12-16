import copy
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from app.core.text import search_key
from app.modules.catalog.domain.enums import Unit
from app.modules.catalog.domain.ingredients import normalize_ingredient_name
from scripts import build_ingredient_seed
from scripts.build_ingredient_seed import (
    SNAPSHOT,
    SeedSource,
    SeedSourceError,
    build_snapshot,
    category_id,
    ingredient_id,
    load_source,
    render,
)

Json = dict[str, Any]
Change = Callable[[Json], None]


@pytest.fixture(scope="module")
def snapshot() -> Json:
    loaded: Json = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    return loaded


@pytest.fixture
def source() -> Json:
    return {
        "categories": [
            {
                "slug": "meat",
                "name": "Мясо",
                "children": [{"slug": "meat.beef", "name": "Говядина"}],
            },
            {"slug": "sweets", "name": "Сладкое"},
        ],
        "ingredients": [
            {"slug": "beef", "name": "Говядина", "category": "meat.beef", "default_unit": "g"},
            {"slug": "honey", "name": "Мёд", "category": "sweets", "aliases": ["медок"]},
        ],
    }


def _build(source: Json) -> Json:
    return build_snapshot(SeedSource.model_validate(source))


def test_snapshot_is_exactly_what_the_script_builds_from_the_source() -> None:
    assert SNAPSHOT.read_text(encoding="utf-8") == render(build_snapshot(load_source()))


def test_seed_identifiers_never_change() -> None:
    assert ingredient_id("potato") == "9d2db47a-2a40-5ae9-8e7f-00a2450aaa6f"
    assert category_id("vegetables") == "2032695e-ea6f-57c5-9e33-621243a29b08"


def test_category_and_ingredient_with_one_slug_have_different_identifiers() -> None:
    assert category_id("beef") != ingredient_id("beef")


def test_seed_has_the_agreed_size(snapshot: Json) -> None:
    assert 200 <= len(snapshot["ingredients"]) <= 300
    assert len(snapshot["categories"]) < 200


def test_seed_search_keys_follow_the_domain_rule(snapshot: Json) -> None:
    stale = [
        row["name"]
        for row in snapshot["ingredients"]
        if row["search_name"] != search_key(row["name"])
    ]
    stale += [
        row["alias"]
        for row in snapshot["aliases"]
        if row["search_alias"] != search_key(row["alias"])
    ]

    assert stale == []


def test_every_seed_search_key_leads_to_one_ingredient(snapshot: Json) -> None:
    keys = [row["search_name"] for row in snapshot["ingredients"]]
    keys += [row["search_alias"] for row in snapshot["aliases"]]

    assert sorted(keys) == sorted(set(keys))


def test_seed_names_are_already_normalized(snapshot: Json) -> None:
    names = [row["name"] for row in snapshot["ingredients"] + snapshot["categories"]]
    names += [row["alias"] for row in snapshot["aliases"]]

    assert [name for name in names if normalize_ingredient_name(name) != name] == []


def test_seed_units_are_known(snapshot: Json) -> None:
    units = {row["default_unit"] for row in snapshot["ingredients"]}

    assert units - {None} <= {unit.value for unit in Unit}


def test_seed_references_exist(snapshot: Json) -> None:
    categories = {row["id"] for row in snapshot["categories"]}
    ingredients = {row["id"] for row in snapshot["ingredients"]}

    assert {row["category_id"] for row in snapshot["ingredients"]} <= categories
    assert {row["ingredient_id"] for row in snapshot["aliases"]} <= ingredients


def test_seed_categories_have_at_most_two_levels(snapshot: Json) -> None:
    top = {row["id"] for row in snapshot["categories"] if row["parent_id"] is None}
    parents = {row["parent_id"] for row in snapshot["categories"]} - {None}

    assert parents <= top


def test_script_builds_rows_for_the_migration(source: Json) -> None:
    built = _build(source)

    assert built == {
        "categories": [
            {"id": category_id("meat"), "name": "Мясо", "parent_id": None, "position": 0},
            {"id": category_id("sweets"), "name": "Сладкое", "parent_id": None, "position": 1},
            {
                "id": category_id("meat.beef"),
                "name": "Говядина",
                "parent_id": category_id("meat"),
                "position": 0,
            },
        ],
        "ingredients": [
            {
                "id": ingredient_id("beef"),
                "name": "Говядина",
                "search_name": "говядина",
                "category_id": category_id("meat.beef"),
                "default_unit": "g",
            },
            {
                "id": ingredient_id("honey"),
                "name": "Мёд",
                "search_name": "мед",
                "category_id": category_id("sweets"),
                "default_unit": None,
            },
        ],
        "aliases": [
            {
                "ingredient_id": ingredient_id("honey"),
                "alias": "медок",
                "search_alias": "медок",
            }
        ],
    }


def _ingredient(index: int, **fields: Any) -> Change:
    return lambda source: source["ingredients"][index].update(fields)


def _category(index: int, **fields: Any) -> Change:
    return lambda source: source["categories"][index].update(fields)


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        (_ingredient(1, slug="beef"), "ingredient beef: slug is repeated"),
        (_category(1, slug="meat.beef"), "category meat.beef: slug is repeated"),
        (_ingredient(0, category="fish"), "ingredient beef: unknown category 'fish'"),
        (_ingredient(1, name="говядина"), "ingredient honey: same search key as ingredient beef"),
        (_ingredient(1, aliases=["мед"]), "alias 'мед' of honey: same search key"),
        (_ingredient(1, aliases=["ГОВЯДИНА"]), "alias 'ГОВЯДИНА' of honey: same search key"),
        (_ingredient(0, aliases=["медок"]), "alias 'медок' of honey: same search key"),
        (_ingredient(1, aliases=["медок", "медок"]), "alias 'медок' of honey: same search key"),
        (_ingredient(0, name=" "), "ingredient beef: ' ' is invalid (empty)"),
        (_ingredient(0, name="я" * 101), "is invalid (too_long)"),
        (_ingredient(0, name="Говядина "), "ingredient beef: 'Говядина ' is not normalized"),
        (_ingredient(1, aliases=[" медок"]), "ingredient honey: ' медок' is not normalized"),
        (_category(1, name=""), "category sweets: '' is invalid (empty)"),
    ],
    ids=[
        "ingredient_slug_repeated",
        "category_slug_repeated",
        "unknown_category",
        "name_repeated",
        "alias_differs_from_its_name_only_by_yo",
        "alias_is_another_name",
        "alias_of_two_ingredients",
        "alias_repeated_in_one_ingredient",
        "blank_name",
        "long_name",
        "name_with_spaces",
        "alias_with_spaces",
        "category_without_name",
    ],
)
def test_script_refuses_an_inconsistent_source(source: Json, change: Change, problem: str) -> None:
    change(source)

    with pytest.raises(SeedSourceError) as caught:
        _build(source)

    assert any(problem in found for found in caught.value.problems)


@pytest.mark.parametrize(
    ("change", "location"),
    [
        (_ingredient(0, default_unit="cup"), ("ingredients", 0, "default_unit")),
        (_ingredient(0, alias=["мясо"]), ("ingredients", 0, "alias")),
        (_ingredient(0, slug="Говядина"), ("ingredients", 0, "slug")),
        (
            lambda source: source["categories"][0]["children"][0].update(
                children=[{"slug": "meat.beef.steak", "name": "Стейк"}]
            ),
            ("categories", 0, "children", 0, "children"),
        ),
    ],
    ids=["unknown_unit", "misspelled_field", "slug_not_latin", "third_level"],
)
def test_script_refuses_a_malformed_source(
    source: Json, change: Change, location: tuple[str | int, ...]
) -> None:
    change(source)

    with pytest.raises(ValidationError) as caught:
        _build(source)

    assert [error["loc"] for error in caught.value.errors()] == [location]


def test_script_reports_all_problems_at_once(source: Json) -> None:
    broken = copy.deepcopy(source)
    broken["ingredients"][0]["category"] = "fish"
    broken["ingredients"][1]["name"] = " "

    with pytest.raises(SeedSourceError) as caught:
        _build(broken)

    assert len(caught.value.problems) == 2
    assert "unknown category 'fish'" in str(caught.value)
    assert "is invalid (empty)" in str(caught.value)


def test_script_writes_the_snapshot_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "data" / "seed.json"
    monkeypatch.setattr(build_ingredient_seed, "BACKEND", tmp_path)
    monkeypatch.setattr(build_ingredient_seed, "SNAPSHOT", target)

    build_ingredient_seed.main()

    assert target.read_text(encoding="utf-8") == SNAPSHOT.read_text(encoding="utf-8")
    assert "data/seed.json" in capsys.readouterr().out

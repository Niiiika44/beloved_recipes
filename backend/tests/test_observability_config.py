import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from prometheus_client.metrics import MetricWrapperBase

from app.core import metrics
from app.core.db import get_engine
from app.core.metrics import DatabasePoolCollector

INFRA = Path(__file__).resolve().parents[2] / "infra"
RULES = INFRA / "prometheus" / "rules.yml"
DASHBOARD = INFRA / "grafana" / "dashboards" / "api.json"

SUFFIXES = {"counter": ("_total",), "gauge": ("",), "histogram": ("_bucket", "_sum", "_count")}
SCRAPE_LABELS = {"job", "instance", "le"}
FROM_PROMETHEUS = {"up": SCRAPE_LABELS, "ALERTS": {"alertname", "alertstate", "severity"}}
SELECTOR = re.compile(r'(\w+)\{((?:[^"}]|"[^"]*")*)\}')
GROUPING = re.compile(r"\b(?:by|without|on|ignoring)\s*\(([^)]*)\)")
WORDS = {"and", "or", "unless", "bool", "offset"}


def _exported() -> dict[str, set[str]]:
    found = {name: set(labels) for name, labels in FROM_PROMETHEUS.items()}
    for metric in vars(metrics).values():
        if isinstance(metric, MetricWrapperBase):
            [described] = metric.describe()
            for suffix in SUFFIXES[described.type]:
                found[described.name + suffix] = {*metric._labelnames, *SCRAPE_LABELS}
    for pool in DatabasePoolCollector(get_engine(), 15).collect():
        found[pool.name] = set(SCRAPE_LABELS)
    return found


def _rule_queries() -> list[str]:
    lines = RULES.read_text().splitlines()
    queries: list[str] = []
    for number, line in enumerate(lines):
        if "expr:" not in line:
            continue
        depth, query = line.index("expr:"), line.partition("expr:")[2]
        for following in lines[number + 1 :]:
            if len(following) - len(following.lstrip()) <= depth:
                break
            query += " " + following.strip()
        queries.append(query.removeprefix(" >-"))
    return queries


def _panels() -> list[dict[str, Any]]:
    panels: list[dict[str, Any]] = json.loads(DASHBOARD.read_text())["panels"]
    return [panel for panel in panels if panel["type"] != "row"]


def _dashboard_queries() -> list[str]:
    return [target["expr"] for panel in _panels() for target in panel["targets"]]


def _metric_names(query: str) -> set[str]:
    bare = GROUPING.sub(" ", SELECTOR.sub(r"\1 ", query))
    bare = re.sub(r"\[[^\]]*\]", " ", bare)
    names = re.findall(r"\b[A-Za-z_]\w*\b(?!\s*\()", bare)
    return set(names) - WORDS - {"sum", "count", "absent"}


def _labels(query: str) -> Iterator[tuple[str, str]]:
    for name, body in SELECTOR.findall(query):
        for label in re.findall(r'(\w+)\s*(?:=~|!~|!=|=)\s*"', body):
            yield name, label


QUERIES = [*_rule_queries(), *_dashboard_queries()]


def test_every_query_is_found() -> None:
    assert len(_rule_queries()) == RULES.read_text().count("- alert:") == 8
    assert all(panel["targets"] for panel in _panels())


@pytest.mark.parametrize("query", QUERIES)
def test_queries_use_only_metrics_and_labels_the_application_has(query: str) -> None:
    exported = _exported()

    names = _metric_names(query)
    grouped = {label.strip() for found in GROUPING.findall(query) for label in found.split(",")}

    assert names
    assert names <= exported.keys()
    assert all(label in exported[name] for name, label in _labels(query))
    assert grouped <= set().union(*(exported[name] for name in names))


def test_panels_do_not_overlap() -> None:
    cells = [
        (x, y)
        for panel in _panels()
        for place in [panel["gridPos"]]
        for x in range(place["x"], place["x"] + place["w"])
        for y in range(place["y"], place["y"] + place["h"])
    ]

    assert len(cells) == len(set(cells))
    assert max(x for x, _ in cells) < 24

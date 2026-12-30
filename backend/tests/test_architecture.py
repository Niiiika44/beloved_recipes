import ast
import dataclasses
import importlib
import inspect
import re
import sys
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import pytest

BACKEND = Path(__file__).resolve().parents[1]
MODULES = BACKEND / "app" / "modules"
MODULE_NAMES = sorted(
    path.name for path in MODULES.iterdir() if path.is_dir() and (path / "__init__.py").exists()
)

SERVICE_FORBIDDEN = (
    "sqlalchemy",
    "fastapi",
    "starlette",
    "pydantic",
    "pydantic_settings",
    "redis",
    "httpx",
    "aiobotocore",
    "botocore",
    "app.core.db",
    "app.core.redis",
    "app.core.storage",
    "app.core.metrics",
    "app.core.tracing",
    "prometheus_client",
    "opentelemetry",
)
INFRASTRUCTURE_FORBIDDEN = ("fastapi", "starlette")
DOMAIN_ALLOWED_CORE = ("app.core.exceptions", "app.core.limits", "app.core.text")


def _module_name(path: Path) -> str:
    parts = path.relative_to(BACKEND).with_suffix("").parts
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _imported_names(path: Path) -> set[str]:
    module = _module_name(path)
    package = module if path.name == "__init__.py" else module.rsplit(".", 1)[0]
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base_parts = package.split(".")
                base = ".".join(base_parts[: len(base_parts) - node.level + 1])
                source = f"{base}.{node.module}" if node.module else base
            else:
                source = node.module or ""
            names.add(source)
            names.update(f"{source}.{alias.name}" for alias in node.names)
    return names


def _matches(name: str, prefixes: Iterable[str]) -> bool:
    return any(name == prefix or name.startswith(f"{prefix}.") for prefix in prefixes)


def _layer_files(module: str, layer: str) -> list[Path]:
    return sorted((MODULES / module / layer).rglob("*.py"))


def _violations(files: Iterable[Path], forbidden: Iterable[str]) -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for path in files:
        bad = sorted(name for name in _imported_names(path) if _matches(name, forbidden))
        if bad:
            found[str(path.relative_to(BACKEND))] = bad
    return found


@pytest.mark.parametrize("module", MODULE_NAMES)
def test_domain_imports_only_stdlib_and_pure_core(module: str) -> None:
    own_domain = f"app.modules.{module}.domain"
    found: dict[str, list[str]] = {}
    for path in _layer_files(module, "domain"):
        bad = sorted(
            name
            for name in _imported_names(path)
            if name.split(".")[0] not in sys.stdlib_module_names
            and not _matches(name, (*DOMAIN_ALLOWED_CORE, own_domain))
        )
        if bad:
            found[str(path.relative_to(BACKEND))] = bad

    assert found == {}


@pytest.mark.parametrize("module", MODULE_NAMES)
def test_service_knows_nothing_about_frameworks_and_outer_layers(module: str) -> None:
    forbidden = (
        *SERVICE_FORBIDDEN,
        f"app.modules.{module}.infrastructure",
        f"app.modules.{module}.routes",
    )

    assert _violations(_layer_files(module, "service"), forbidden) == {}


@pytest.mark.parametrize("module", MODULE_NAMES)
def test_infrastructure_does_not_depend_on_http_layer(module: str) -> None:
    forbidden = (*INFRASTRUCTURE_FORBIDDEN, f"app.modules.{module}.routes")

    assert _violations(_layer_files(module, "infrastructure"), forbidden) == {}


@pytest.mark.parametrize("module", MODULE_NAMES)
def test_routes_reach_infrastructure_only_through_dependencies(module: str) -> None:
    files = [path for path in _layer_files(module, "routes") if path.name != "dependencies.py"]

    assert _violations(files, (f"app.modules.{module}.infrastructure",)) == {}


PUBLIC_TO_ALL_LAYERS = ("service", "domain.enums")
PUBLIC_TO_ROUTES = (*PUBLIC_TO_ALL_LAYERS, "routes.dependencies")
WORKSPACE_GUARDS = sorted(MODULES.glob("*/infrastructure/workspace_guard.py"))
MODELS_OPEN_TO_GUARDS = {
    "app.modules.identity.infrastructure.models",
    "app.modules.identity.infrastructure.models.Membership",
    "app.modules.identity.infrastructure.models.Workspace",
}
WRITING_CALLS = {"insert", "update", "delete", "add", "add_all", "merge", "text", "commit"}


def _foreign_imports(module: str, layer: str, public: Iterable[str]) -> dict[str, list[str]]:
    others = [name for name in MODULE_NAMES if name != module]
    allowed = [f"app.modules.{other}.{part}" for other in others for part in public]
    foreign = [f"app.modules.{other}" for other in others]
    guards = {str(path.relative_to(BACKEND)) for path in WORKSPACE_GUARDS}
    return {
        path: closed
        for path, names in _violations(_layer_files(module, layer), foreign).items()
        if (
            closed := [
                name
                for name in names
                if not _matches(name, allowed)
                and not (path in guards and name in MODELS_OPEN_TO_GUARDS)
            ]
        )
    }


@pytest.mark.parametrize("module", MODULE_NAMES)
@pytest.mark.parametrize(
    ("layer", "public"),
    [
        ("domain", ()),
        ("service", PUBLIC_TO_ALL_LAYERS),
        ("infrastructure", PUBLIC_TO_ALL_LAYERS),
        ("routes", PUBLIC_TO_ROUTES),
    ],
    ids=["domain", "service", "infrastructure", "routes"],
)
def test_modules_reach_each_other_only_through_public_parts(
    module: str, layer: str, public: tuple[str, ...]
) -> None:
    assert _foreign_imports(module, layer, public) == {}


def test_workspace_guards_only_read() -> None:
    called = {
        node.func.id if isinstance(node.func, ast.Name) else node.func.attr
        for path in WORKSPACE_GUARDS
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name | ast.Attribute)
    }

    assert "with_for_update" in called
    assert called & WRITING_CALLS == set()


def _repository_files(module: str) -> list[Path]:
    files = sorted((MODULES / module / "infrastructure" / "repositories").rglob("*.py"))
    if not files:
        pytest.skip("module has no repositories yet")
    return files


def _classes(path: Path) -> list[ast.ClassDef]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return [node for node in tree.body if isinstance(node, ast.ClassDef)]


def _base_names(node: ast.ClassDef) -> set[str]:
    return {
        base.id if isinstance(base, ast.Name) else base.attr
        for base in node.bases
        if isinstance(base, ast.Name | ast.Attribute)
    }


def _snake_case(name: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()


@pytest.mark.parametrize("module", MODULE_NAMES)
def test_repositories_do_not_know_about_errors(module: str) -> None:
    forbidden = ("app.core.exceptions", f"app.modules.{module}.domain.exceptions")

    assert _violations(_repository_files(module), forbidden) == {}


@pytest.mark.parametrize("module", MODULE_NAMES)
def test_repositories_never_raise(module: str) -> None:
    raising = {
        str(path.relative_to(BACKEND)): node.lineno
        for path in _repository_files(module)
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Raise)
    }

    assert raising == {}


@pytest.mark.parametrize("module", MODULE_NAMES)
def test_repositories_live_in_the_repositories_package(module: str) -> None:
    package = MODULES / module / "infrastructure" / "repositories"
    stray = sorted(
        f"{path.relative_to(BACKEND)}:{node.name}"
        for path in _layer_files(module, "infrastructure")
        if not path.is_relative_to(package)
        for node in _classes(path)
        if node.name.endswith("Repository")
    )

    assert stray == []


@pytest.mark.parametrize("module", MODULE_NAMES)
def test_each_port_lives_in_its_own_file(module: str) -> None:
    ports = MODULES / module / "service" / "ports"
    misplaced = sorted(
        f"{path.relative_to(BACKEND)}:{node.name}"
        for path in _layer_files(module, "service")
        for node in _classes(path)
        if "Protocol" in _base_names(node) and path != ports / f"{_snake_case(node.name)}.py"
    )

    assert misplaced == []


@pytest.mark.parametrize("module", MODULE_NAMES)
def test_request_and_response_schemas_live_in_the_schemas_package(module: str) -> None:
    package = MODULES / module / "routes" / "schemas"
    stray = sorted(
        f"{path.relative_to(BACKEND)}:{node.name}"
        for path in _layer_files(module, "routes")
        if not path.is_relative_to(package)
        for node in _classes(path)
        if "BaseModel" in _base_names(node)
    )

    assert stray == []


def _accepts_assignment(dto: type[Any]) -> bool:
    instance = object.__new__(dto)
    field_name = dataclasses.fields(instance)[0].name
    try:
        setattr(instance, field_name, None)
    except dataclasses.FrozenInstanceError:
        return False
    return True


@pytest.mark.parametrize("module", MODULE_NAMES)
def test_service_dtos_are_frozen(module: str) -> None:
    if not (MODULES / module / "service" / "dto.py").exists():
        pytest.skip("module has no DTOs yet")
    dto_module = importlib.import_module(f"app.modules.{module}.service.dto")
    dtos = [
        member
        for _, member in inspect.getmembers(dto_module, inspect.isclass)
        if member.__module__ == dto_module.__name__ and dataclasses.is_dataclass(member)
    ]

    assert dtos
    assert [dto.__name__ for dto in dtos if _accepts_assignment(dto)] == []


ACCESS_CHECK = MODULES / "identity" / "service" / "workspace_access.py"


def _workspace_access_builders(paths: Iterable[Path]) -> list[str]:
    return sorted(
        f"{path.relative_to(BACKEND)}:{node.lineno}"
        for path in paths
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name | ast.Attribute)
        and (node.func.id if isinstance(node.func, ast.Name) else node.func.attr)
        == "WorkspaceAccessDTO"
    )


def test_workspace_access_is_built_only_by_the_access_check() -> None:
    others = [path for path in (BACKEND / "app").rglob("*.py") if path != ACCESS_CHECK]

    assert _workspace_access_builders(others) == []


def test_access_check_is_where_workspace_access_is_built() -> None:
    assert _workspace_access_builders([ACCESS_CHECK]) != []


@pytest.mark.parametrize("layer", ["core", "api"])
def test_shared_layers_know_nothing_about_modules(layer: str) -> None:
    files = sorted((BACKEND / "app" / layer).rglob("*.py"))

    assert files
    assert _violations(files, ("app.modules",)) == {}

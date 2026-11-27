"""防止 R1 建立的层次边界被后续功能悄悄破坏。"""

import ast
from collections.abc import Iterator
from pathlib import Path

from app.application.context import ActorContext

APP_ROOT = Path(__file__).resolve().parents[1] / "app"


def _python_files(path: Path) -> Iterator[Path]:
    if path.is_file():
        yield path
        return
    yield from path.rglob("*.py")


def _imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module)
    return modules


def _violations(paths: list[Path], forbidden_prefixes: tuple[str, ...]) -> list[str]:
    return [
        f"{path.relative_to(APP_ROOT)} -> {module}"
        for path in paths
        for module in sorted(_imported_modules(path))
        if any(
            module == prefix or module.startswith(f"{prefix}.")
            for prefix in forbidden_prefixes
        )
    ]


def test_application_and_services_do_not_import_api_layer() -> None:
    paths = [
        *_python_files(APP_ROOT / "application"),
        *_python_files(APP_ROOT / "services"),
    ]

    assert _violations(paths, ("app.api",)) == []


def test_models_do_not_import_outer_layers() -> None:
    model_path = APP_ROOT / "models.py"
    paths = (
        list(_python_files(model_path))
        if model_path.exists()
        else list(_python_files(APP_ROOT / "models"))
    )

    assert (
        _violations(
            paths,
            (
                "app.api",
                "app.application",
                "app.infrastructure",
                "app.services",
            ),
        )
        == []
    )


def test_table_models_do_not_import_schemas_or_application_layers() -> None:
    paths = [
        path
        for path in _python_files(APP_ROOT / "models")
        if path.name != "__init__.py"
    ]

    assert (
        _violations(
            paths,
            (
                "app.api",
                "app.application",
                "app.infrastructure",
                "app.schemas",
                "app.services",
            ),
        )
        == []
    )


def test_schemas_do_not_import_services_or_http_layers() -> None:
    paths = list(_python_files(APP_ROOT / "schemas"))

    assert (
        _violations(
            paths,
            (
                "app.api",
                "app.application",
                "app.infrastructure",
                "app.services",
            ),
        )
        == []
    )


def test_active_routes_do_not_own_transactions() -> None:
    violations: list[str] = []
    for path in _python_files(APP_ROOT / "api" / "routes"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "commit"
            ):
                violations.append(
                    f"{path.relative_to(APP_ROOT)}:{node.lineno} -> commit()"
                )

    assert violations == []


def test_production_code_uses_application_modules_instead_of_legacy_crud() -> None:
    paths = [path for path in _python_files(APP_ROOT) if path != APP_ROOT / "crud.py"]

    assert _violations(paths, ("app.crud",)) == []


def test_code_imports_specific_model_and_schema_modules() -> None:
    paths = [
        *(
            path
            for path in _python_files(APP_ROOT)
            if path != APP_ROOT / "alembic" / "env.py"
        ),
        *_python_files(Path(__file__).resolve().parents[1] / "tests"),
    ]
    violations = [
        f"{path.name} -> app.models"
        for path in paths
        if "app.models" in _imported_modules(path)
    ]

    assert violations == []


def test_code_does_not_import_removed_crud_facade() -> None:
    paths = [
        *_python_files(APP_ROOT),
        *_python_files(Path(__file__).resolve().parents[1] / "tests"),
    ]
    violations = [
        f"{path.name} -> app.crud"
        for path in paths
        if "app.crud" in _imported_modules(path)
    ]

    assert violations == []


def test_production_code_does_not_import_service_compatibility_facades() -> None:
    paths = [
        path
        for path in _python_files(APP_ROOT)
        if APP_ROOT / "services" not in path.parents
    ]

    assert _violations(paths, ("app.services",)) == []


def test_service_compatibility_modules_only_reexport_application_code() -> None:
    violations: list[str] = []
    for path in _python_files(APP_ROOT / "services"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                violations.append(f"{path.relative_to(APP_ROOT)}:{node.lineno}")

    assert violations == []


def test_refactored_application_modules_stay_under_size_guard() -> None:
    paths = [
        path
        for path in _python_files(APP_ROOT / "application")
        if path.name != "__init__.py"
    ]

    oversized = [
        f"{path.relative_to(APP_ROOT)}={len(path.read_text(encoding='utf-8').splitlines())}"
        for path in paths
        if len(path.read_text(encoding="utf-8").splitlines()) > 500
    ]

    assert oversized == []


def test_actor_context_is_owned_by_application_layer() -> None:
    assert ActorContext.__module__ == "app.application.context"

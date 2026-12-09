"""AST architecture boundary tests ensuring domain purity."""

from __future__ import annotations

import ast
from pathlib import Path

FORBIDDEN_IMPORT_PREFIXES = (
    "sqlalchemy",
    "fastapi",
    "pydantic",
    "redis",
    "pyomo",
    "highspy",
    "argon2",
    "jwt",
    "cloud_dss.adapters",
    "cloud_dss.service_layer",
    "cloud_dss.entrypoints",
)


def _extract_imported_modules(file_path: Path) -> list[str]:
    tree = ast.parse(file_path.read_text(encoding="utf-8"), filename=str(file_path))
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            imported.append(node.module)
    return imported


def test_domain_package_has_no_forbidden_imports_when_scanned_with_ast() -> None:
    domain_dir = Path(__file__).resolve().parents[2] / "src" / "cloud_dss" / "domain"
    py_files = sorted(domain_dir.rglob("*.py"))

    assert len(py_files) > 0, "Expected domain Python modules to exist"

    violations: list[str] = []
    for py_file in py_files:
        for mod in _extract_imported_modules(py_file):
            if any(mod == prefix or mod.startswith(f"{prefix}.") for prefix in FORBIDDEN_IMPORT_PREFIXES):
                violations.append(f"{py_file.name}: {mod}")

    assert violations == []

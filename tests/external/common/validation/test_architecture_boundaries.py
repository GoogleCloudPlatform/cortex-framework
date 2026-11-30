# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Architectural boundary and offline resolution enforcement tests (PR 1 + PR 2a Rules 1-4)."""

from __future__ import annotations

import ast
import os
import pathlib
import re
import subprocess
import sys
from collections.abc import Mapping

import pytest

_REPO_ROOT = pathlib.Path(__file__).resolve().parents[4]
_BUILT_IN_NAMESPACES = frozenset(
    p.name
    for p in (_REPO_ROOT / "src" / "data_modules").iterdir()
    if p.is_dir() and not p.name.startswith((".", "_"))
)
_VENDOR_TOKENS = frozenset({"sap", "sfdc", "qlik", "tcurx", "mandt", "dd03l", "systemmodstamp"})
_SUBWORD_SPLIT_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z]|\d|\b)|[A-Z]?[a-z]+|\d+")
_FIRST_PARTY_DOMAIN_PLUGIN_REL_PATHS = frozenset(
    {
        "src/common/builders/sap_product_builder.py",
        "src/common/schemas/sap_schemas.py",
    }
)
_FIRST_PARTY_DOMAIN_PLUGIN_FILES = frozenset(
    _REPO_ROOT / rel for rel in _FIRST_PARTY_DOMAIN_PLUGIN_REL_PATHS
)
_FIRST_PARTY_DOMAIN_PLUGIN_MODULES = frozenset(
    {
        "common.builders.sap_product_builder",
        "common.schemas.sap_schemas",
    }
)


def _iter_python_files(root: pathlib.Path) -> list[pathlib.Path]:
    return sorted(p for p in root.rglob("*.py") if "__pycache__" not in p.parts)


def _docstring_node_ids(tree: ast.AST) -> set[int]:
    """Returns object ids of AST Constant nodes that serve as module/class/function docstrings."""
    ids: set[int] = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
            and node.body
        ):
            first = node.body[0]
            if (
                isinstance(first, ast.Expr)
                and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)
            ):
                ids.add(id(first.value))
    return ids


def _find_vendor_tokens(text: str) -> list[str]:
    """Extracts any banned vendor tokens from snake_case, camelCase, or prose strings."""
    lowered = text.lower()
    hits: set[str] = set()
    # Exact compound tokens that do not collide with English words
    for exact_tok in ("sfdc", "qlik", "tcurx", "mandt", "dd03l", "systemmodstamp"):
        if exact_tok in lowered:
            hits.add(exact_tok)
    # Word/camelCase-segmented check (catches sap, sapVersion, SAPModule without 'disappear')
    for part in _SUBWORD_SPLIT_RE.findall(text):
        p_low = part.lower()
        if p_low in _VENDOR_TOKENS:
            hits.add(p_low)
    return sorted(hits)


def _package_parts_for_file(py_file: pathlib.Path, repo_root: pathlib.Path) -> tuple[str, ...]:
    """Returns the enclosing Python package tuple (`__package__`) for `py_file` under `repo_root`.

    Both `<pkg>/<mod>.py` and `<pkg>/__init__.py` have enclosing package `<pkg>`, which matches
    `rel.parent.parts` relative to the active `sys.path` root (`src/data_modules`, `src`, or
    `repo_root`).
    """
    resolved_file = py_file.resolve()
    resolved_root = repo_root.resolve()
    for base in (
        resolved_root / "src" / "data_modules",
        resolved_root / "src",
        resolved_root,
    ):
        if resolved_file.is_relative_to(base):
            return resolved_file.relative_to(base).parent.parts
    return ()


def _is_type_checking_guard(test: ast.expr) -> bool:
    """Returns True if `test` is `TYPE_CHECKING` or `<alias>.TYPE_CHECKING`."""
    return (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or (
        isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"
    )


def _extract_dynamic_import_target(
    node: ast.Call,
    package_parts: tuple[str, ...],
) -> str | None:
    """Extracts string-literal target of `importlib.import_module(...)` or `__import__(...)`."""
    func = node.func
    is_import_call = (
        isinstance(func, ast.Name) and func.id in {"import_module", "__import__"}
    ) or (isinstance(func, ast.Attribute) and func.attr in {"import_module", "__import__"})
    if not is_import_call:
        return None

    raw_name: str | None = None
    if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
        raw_name = node.args[0].value
    else:
        for kw in node.keywords:
            if (
                kw.arg == "name"
                and isinstance(kw.value, ast.Constant)
                and isinstance(kw.value.value, str)
            ):
                raw_name = kw.value.value
                break
    if raw_name is None:
        return None
    raw_name = raw_name.strip()
    if not raw_name:
        return None

    if not raw_name.startswith("."):
        return raw_name

    pkg_arg: str | None = None
    if (
        len(node.args) >= 2
        and isinstance(node.args[1], ast.Constant)
        and isinstance(node.args[1].value, str)
    ):
        pkg_arg = node.args[1].value.strip()
    else:
        for kw in node.keywords:
            if (
                kw.arg == "package"
                and isinstance(kw.value, ast.Constant)
                and isinstance(kw.value.value, str)
            ):
                pkg_arg = kw.value.value.strip()
                break

    eff_pkg = tuple(p for p in pkg_arg.split(".") if p) if pkg_arg else package_parts
    level = len(raw_name) - len(raw_name.lstrip("."))
    rem = raw_name[level:]
    if len(eff_pkg) >= level:
        anchor = eff_pkg[: len(eff_pkg) - (level - 1)]
        mod_parts = tuple(p for p in rem.split(".") if p)
        return ".".join((*anchor, *mod_parts))
    return raw_name


def _iter_imports(
    tree: ast.AST,
    *,
    package_parts: tuple[str, ...] = (),
) -> list[tuple[int, str, bool]]:
    """Returns `(lineno, imported_module_path, is_top_level_outside_type_checking)` tuples."""
    results: list[tuple[int, str, bool]] = []

    def _visit(node: ast.AST, *, in_func: bool, in_type_checking: bool) -> None:
        is_eager_top_level = (not in_func) and (not in_type_checking)
        if isinstance(node, ast.Import):
            for alias in node.names:
                results.append((node.lineno, alias.name, is_eager_top_level))
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module:
                if not node.names:
                    results.append((node.lineno, node.module, is_eager_top_level))
                for alias in node.names:
                    suffix = "*" if alias.name == "*" else alias.name
                    results.append(
                        (
                            node.lineno,
                            f"{node.module}.{suffix}",
                            is_eager_top_level,
                        )
                    )
            elif node.level > 0 and len(package_parts) >= node.level:
                anchor = package_parts[: len(package_parts) - (node.level - 1)]
                mod_parts = tuple(node.module.split(".")) if node.module else ()
                resolved_module = ".".join((*anchor, *mod_parts))
                if resolved_module and not node.names:
                    results.append((node.lineno, resolved_module, is_eager_top_level))
                for alias in node.names:
                    suffix = "*" if alias.name == "*" else alias.name
                    qual = f"{resolved_module}.{suffix}" if resolved_module else suffix
                    results.append((node.lineno, qual, is_eager_top_level))
            else:
                base = "." * node.level + (node.module or "")
                sep = "" if base.endswith(".") else "."
                for alias in node.names:
                    suffix = f"{sep}*" if alias.name == "*" else f"{sep}{alias.name}"
                    results.append((node.lineno, f"{base}{suffix}", is_eager_top_level))
        elif isinstance(node, ast.Call):
            dyn_mod = _extract_dynamic_import_target(node, package_parts)
            if dyn_mod is not None:
                results.append((node.lineno, dyn_mod, is_eager_top_level))

        if isinstance(node, ast.If) and _is_type_checking_guard(node.test):
            _visit(node.test, in_func=in_func, in_type_checking=in_type_checking)
            for stmt in node.body:
                _visit(stmt, in_func=in_func, in_type_checking=True)
            for stmt in node.orelse:
                _visit(stmt, in_func=in_func, in_type_checking=in_type_checking)
            return

        child_in_func = in_func or isinstance(
            node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
        )
        for child in ast.iter_child_nodes(node):
            _visit(child, in_func=child_in_func, in_type_checking=in_type_checking)

    _visit(tree, in_func=False, in_type_checking=False)
    return results


def _is_beyond_top_level_relative_import(mod: str) -> bool:
    """Returns True if `mod` is an unresolved relative import escaping its top-level package."""
    return mod.startswith(".")


def test_zero_legacy_registry_or_data_modules_imports(repo_root: pathlib.Path) -> None:
    """Enforces zero `common.registry` and zero `data_modules.*` Python imports across repo."""
    violations: list[str] = []

    for scan_dir in (repo_root / "src", repo_root / "tests"):
        for py_file in _iter_python_files(scan_dir):
            source = py_file.read_text(encoding="utf-8")
            try:
                tree = ast.parse(source, filename=str(py_file))
            except SyntaxError as exc:
                violations.append(f"{py_file.relative_to(repo_root)}: SyntaxError: {exc}")
                continue

            rel = py_file.relative_to(repo_root)
            pkg_parts = _package_parts_for_file(py_file, repo_root)
            for lineno, mod, _ in _iter_imports(tree, package_parts=pkg_parts):
                if _is_beyond_top_level_relative_import(mod):
                    violations.append(
                        f"{rel}:{lineno} uses beyond-top-level relative import '{mod}'"
                    )
                if mod == "common.registry" or mod.startswith("common.registry."):
                    violations.append(f"{rel}:{lineno} imports deleted '{mod}'")
                if mod == "data_modules" or mod.startswith("data_modules."):
                    violations.append(f"{rel}:{lineno} uses banned multi-coordinate import '{mod}'")

    assert not (repo_root / "src" / "common" / "registry.py").exists()
    assert not (repo_root / "src" / "cortex").exists()

    if violations:
        pytest.fail("Architectural import violations:\n" + "\n".join(violations))


def test_rule1_vendor_free_kernel(repo_root: pathlib.Path) -> None:
    """Rule 1: `src/common/**` never imports tools/namespaces; kernel packages are vendor-free."""
    violations: list[str] = []
    common_root = repo_root / "src" / "common"
    schemas_root = common_root / "schemas"
    metadata_root = common_root / "metadata"
    builders_root = common_root / "builders"
    utils_root = common_root / "utils"
    sdk_file = common_root / "sdk.py"
    domain_plugin_files = frozenset(repo_root / rel for rel in _FIRST_PARTY_DOMAIN_PLUGIN_REL_PATHS)

    # 1A. Kernel import & domain-literal boundaries across ALL of src/common/**
    for py_file in _iter_python_files(common_root):
        rel = py_file.relative_to(repo_root)
        source = py_file.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(py_file))
        doc_ids_all = _docstring_node_ids(tree)
        in_schemas = py_file.is_relative_to(schemas_root)
        in_metadata = py_file.is_relative_to(metadata_root)
        in_builders = py_file.is_relative_to(builders_root)
        in_utils = py_file.is_relative_to(utils_root)
        is_domain_plugin = py_file in domain_plugin_files
        own_connector = _connector_for_parts((py_file.name,)) if is_domain_plugin else None
        pkg_parts = _package_parts_for_file(py_file, repo_root)

        for lineno, mod, is_eager in _iter_imports(tree, package_parts=pkg_parts):
            if _is_beyond_top_level_relative_import(mod):
                violations.append(f"{rel}:{lineno} uses beyond-top-level relative import '{mod}'")
                continue
            top = mod.split(".", 1)[0]
            if top == "tools":
                violations.append(f"{rel}:{lineno} imports CLI layer '{mod}'")
            elif top == "argparse":
                violations.append(f"{rel}:{lineno} kernel module imports CLI parser '{mod}'")
            elif top in _BUILT_IN_NAMESPACES or top == "data_modules":
                violations.append(f"{rel}:{lineno} imports content namespace '{mod}'")
            if not is_domain_plugin and py_file != sdk_file:
                for plugin_mod in _FIRST_PARTY_DOMAIN_PLUGIN_MODULES:
                    if mod == plugin_mod or mod.startswith(f"{plugin_mod}."):
                        violations.append(
                            f"{rel}:{lineno} kernel file imports first-party domain plugin '{mod}'"
                        )
            if is_domain_plugin:
                if mod == "common.sdk" or mod.startswith("common.sdk."):
                    violations.append(
                        f"{rel}:{lineno} domain plugin in src/common/ imports 'common.sdk' "
                        f"('{mod}'); import underlying common.* modules directly"
                    )
                if in_metadata and (mod == "common.builders" or mod.startswith("common.builders.")):
                    violations.append(f"{rel}:{lineno} metadata module upward-imports '{mod}'")
                if (
                    in_builders
                    and is_eager
                    and (
                        mod.startswith("common.metadata.sap_")
                        or mod.startswith("common.metadata.sfdc_")
                        or mod.endswith("_metadata_provider")
                    )
                ):
                    violations.append(
                        f"{rel}:{lineno} builder module eagerly imports metadata provider '{mod}'"
                    )
                if own_connector is not None:
                    for plugin_mod in _FIRST_PARTY_DOMAIN_PLUGIN_MODULES:
                        if mod == plugin_mod or mod.startswith(f"{plugin_mod}."):
                            target_conn = _connector_for_parts((plugin_mod.rsplit(".", 1)[-1],))
                            if target_conn is not None and target_conn != own_connector:
                                violations.append(
                                    f"{rel}:{lineno} ('{own_connector}' plugin) imports sibling "
                                    f"'{target_conn}' plugin module '{mod}'"
                                )
            if in_schemas:
                for forbidden_layer in (
                    "common.sdk",
                    "common.services",
                    "common.clients",
                    "common.deployers",
                    "common.builders",
                    "common.metadata",
                ):
                    if mod == forbidden_layer or mod.startswith(f"{forbidden_layer}."):
                        violations.append(
                            f"{rel}:{lineno} schema module imports forbidden layer '{mod}'"
                        )
            if in_utils:
                for forbidden_layer in (
                    "common.sdk",
                    "common.schemas",
                    "common.services",
                    "common.clients",
                    "common.deployers",
                    "common.builders",
                ):
                    if mod == forbidden_layer or mod.startswith(f"{forbidden_layer}."):
                        violations.append(f"{rel}:{lineno} utils module upward-imports '{mod}'")

        if py_file == sdk_file:
            for stmt in tree.body:
                if (
                    isinstance(stmt, ast.Expr)
                    and isinstance(stmt.value, ast.Constant)
                    and id(stmt.value) in doc_ids_all
                ):
                    continue
                if isinstance(stmt, ast.ImportFrom) and (stmt.module or "").startswith("common."):
                    continue
                if (
                    isinstance(stmt, ast.Assign)
                    and len(stmt.targets) == 1
                    and isinstance(stmt.targets[0], ast.Name)
                    and stmt.targets[0].id == "__all__"
                ):
                    continue
                violations.append(
                    f"{rel}:{getattr(stmt, 'lineno', 0)} sdk.py contains non-reexport statement "
                    f"{type(stmt).__name__}"
                )

        id_utils_file = common_root / "utils" / "id_utils.py"
        version_file = common_root / "utils" / "version.py"
        builder_resolver_file = common_root / "services" / "builder_resolver.py"
        zero_exempt_plugin_surface = in_builders or in_schemas or in_metadata or py_file == sdk_file
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Constant)
                and id(node) not in doc_ids_all
                and isinstance(node.value, str)
            ):
                val = node.value
                is_ns_literal = (
                    val in _BUILT_IN_NAMESPACES
                    or any(val.startswith((f"{ns}.", f"{ns}/")) for ns in _BUILT_IN_NAMESPACES)
                    or "cortex.sap" in val
                    or "cortex.sfdc" in val
                )
                if not is_ns_literal:
                    continue
                if not zero_exempt_plugin_surface:
                    if py_file == id_utils_file and val in (
                        *_BUILT_IN_NAMESPACES,
                        "cortex.namespaces",
                        "cortex.builders",
                    ):
                        continue
                    if py_file == version_file and val == "cortex":
                        continue
                    if py_file == builder_resolver_file and val in ("cortex", "cortex.builders"):
                        continue
                violations.append(
                    f"{rel}:{getattr(node, 'lineno', 0)} in src/common/ references content "
                    f"namespace literal {val!r}"
                )

    # 1B. Vendor token scan across vendor-free kernel packages
    # Explicit stacked-PR exemptions:
    # - Retires in PR 3 (ADR-04): metadata_schema.py, metadata_extractors/*,
    #   erd_service.py, lineage_service.py, metadata_manager.py
    # - Retires in PR 2b: ParityConversion class in schemas/enums.py
    # - First-party domain plugin files (_FIRST_PARTY_DOMAIN_PLUGIN_FILES), common/sdk.py,
    #   and _BUILTIN_MODULE_BUILDER_SPECS in services/builder_resolver.py
    vendor_free_dirs = (
        common_root / "builders",
        common_root / "metadata",
        common_root / "schemas",
        common_root / "utils",
        common_root / "services",
        common_root / "clients",
        common_root / "deployers",
    )
    pr3_adr04_exempt_files = frozenset(
        {
            common_root / "schemas" / "metadata_schema.py",  # Retires in PR 3 (ADR-04)
            common_root / "services" / "erd_service.py",  # Retires in PR 3 (ADR-04)
            common_root / "services" / "lineage_service.py",  # Retires in PR 3 (ADR-04)
            common_root / "services" / "metadata_manager.py",  # Retires in PR 3 (ADR-04)
        }
    )
    pr3_adr04_exempt_dir = (
        common_root / "services" / "metadata_extractors"  # Retires in PR 3 (ADR-04)
    )
    enums_file = common_root / "schemas" / "enums.py"  # ParityConversion retires in PR 2b
    builder_resolver_file = common_root / "services" / "builder_resolver.py"
    flat_product_builder_file = common_root / "builders" / "flat_product_builder.py"

    if (repo_root / "pyproject.toml").is_file():
        assert len(_FIRST_PARTY_DOMAIN_PLUGIN_REL_PATHS) == 2
        assert len(_FIRST_PARTY_DOMAIN_PLUGIN_MODULES) == 2

    vendor_free_files: list[pathlib.Path] = []
    for scan_dir in vendor_free_dirs:
        if scan_dir.is_dir():
            vendor_free_files.extend(_iter_python_files(scan_dir))

    for py_file in vendor_free_files:
        if (
            py_file in domain_plugin_files
            or py_file in pr3_adr04_exempt_files
            or py_file.is_relative_to(pr3_adr04_exempt_dir)
        ):
            continue
        source = py_file.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(py_file))
        doc_ids = _docstring_node_ids(tree)
        rel = py_file.relative_to(repo_root)

        excluded_ranges: list[tuple[int, int]] = []
        if py_file == enums_file:
            for stmt in tree.body:
                if isinstance(stmt, ast.ClassDef) and stmt.name == "ParityConversion":
                    excluded_ranges.append((stmt.lineno, stmt.end_lineno or stmt.lineno))
        elif py_file == builder_resolver_file:
            for stmt in tree.body:
                if (
                    isinstance(stmt, ast.AnnAssign)
                    and isinstance(stmt.target, ast.Name)
                    and stmt.target.id == "_BUILTIN_MODULE_BUILDER_SPECS"
                ):
                    excluded_ranges.append((stmt.lineno, stmt.end_lineno or stmt.lineno))
        elif py_file == flat_product_builder_file:
            for stmt in tree.body:
                if isinstance(stmt, ast.ClassDef) and stmt.name == "FlatProductBuilder":
                    for body_stmt in stmt.body:
                        if (
                            isinstance(body_stmt, ast.AnnAssign)
                            and isinstance(body_stmt.target, ast.Name)
                            and body_stmt.target.id == "legacy_aliases"
                        ):
                            excluded_ranges.append(
                                (body_stmt.lineno, body_stmt.end_lineno or body_stmt.lineno)
                            )

        for node in ast.walk(tree):
            lineno = getattr(node, "lineno", 0)
            if lineno and any(lo <= lineno <= hi for lo, hi in excluded_ranges):
                continue

            candidates: list[tuple[str, str]] = []
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                candidates.append(("def", node.name))
            elif isinstance(node, ast.arg):
                candidates.append(("arg", node.arg))
            elif isinstance(node, ast.keyword) and node.arg is not None:
                candidates.append(("kwarg", node.arg))
            elif isinstance(node, ast.alias):
                candidates.append(("alias", node.name))
                if node.asname is not None:
                    candidates.append(("alias", node.asname))
            elif isinstance(node, ast.Name):
                candidates.append(("name", node.id))
            elif isinstance(node, ast.Attribute):
                candidates.append(("attr", node.attr))
            elif (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and id(node) not in doc_ids
            ):
                candidates.append(("literal", node.value))

            for kind, text in candidates:
                found = _find_vendor_tokens(text)
                if found:
                    snippet = text if len(text) <= 60 else text[:57] + "..."
                    violations.append(
                        f"{rel}:{lineno} {kind} {snippet!r} contains vendor token(s) {found}"
                    )

    if violations:
        pytest.fail("Rule 1 (Vendor-Free Kernel) violations:\n" + "\n".join(violations))


def test_rule2_isolated_thin_clis(repo_root: pathlib.Path) -> None:
    """Rule 2: `src/tools/*.py` never imports sibling `tools.*` or `<namespace>.*`."""
    violations: list[str] = []
    tools_root = repo_root / "src" / "tools"

    for py_file in _iter_python_files(tools_root):
        rel = py_file.relative_to(repo_root)
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        pkg_parts = _package_parts_for_file(py_file, repo_root)
        for lineno, mod, _ in _iter_imports(tree, package_parts=pkg_parts):
            if _is_beyond_top_level_relative_import(mod):
                violations.append(f"{rel}:{lineno} uses beyond-top-level relative import '{mod}'")
                continue
            top = mod.split(".", 1)[0]
            if top == "tools" or mod.startswith("."):
                violations.append(f"{rel}:{lineno} CLI imports sibling CLI module '{mod}'")
            elif top in _BUILT_IN_NAMESPACES or top == "data_modules":
                violations.append(f"{rel}:{lineno} CLI imports content namespace '{mod}'")

    if violations:
        pytest.fail("Rule 2 (Isolated Thin CLIs) violations:\n" + "\n".join(violations))


def test_rule3_common_sdk_firewall(repo_root: pathlib.Path) -> None:
    """Rule 3: `src/data_modules/<ns>/**` imports `common` ONLY via `common.sdk`."""
    violations: list[str] = []
    dm_root = repo_root / "src" / "data_modules"
    dm_py_files = _iter_python_files(dm_root)

    if (repo_root / "pyproject.toml").is_file() and (dm_root / "cortex").is_dir():
        assert len(dm_py_files) >= 7, (
            f"Expected >= 7 Python extension files under src/data_modules/, got {len(dm_py_files)}"
        )

    for py_file in dm_py_files:
        rel = py_file.relative_to(repo_root)
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        pkg_parts = _package_parts_for_file(py_file, repo_root)
        for lineno, mod, is_eager_top_level in _iter_imports(tree, package_parts=pkg_parts):
            if _is_beyond_top_level_relative_import(mod):
                violations.append(f"{rel}:{lineno} uses beyond-top-level relative import '{mod}'")
                continue
            if mod == "common.sdk" or mod.startswith("common.sdk."):
                continue
            if mod == "common" or mod.startswith("common."):
                if mod.startswith("common.clients.") and not is_eager_top_level:
                    continue
                violations.append(
                    f"{rel}:{lineno} bypasses 'common.sdk' firewall via '{mod}' "
                    f"(top_level={is_eager_top_level})"
                )
            elif mod == "tools" or mod.startswith("tools."):
                violations.append(f"{rel}:{lineno} content module imports CLI '{mod}'")

    if violations:
        pytest.fail("Rule 3 (common.sdk Firewall) violations:\n" + "\n".join(violations))


def test_rule4_offline_builder_and_workspace_resolution(repo_root: pathlib.Path) -> None:
    """Rule 4: Static + dynamic offline resolution guarantee (zero `google.cloud.bigquery`)."""
    violations: list[str] = []
    src_root = repo_root / "src"

    # 4A. Static AST check on all builder modules
    for py_file in _iter_python_files(src_root):
        is_builder_mod = py_file.name == "builder.py" or "builders" in py_file.parts
        if not is_builder_mod:
            continue
        rel = py_file.relative_to(repo_root)
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        pkg_parts = _package_parts_for_file(py_file, repo_root)
        for lineno, mod, is_eager_top_level in _iter_imports(tree, package_parts=pkg_parts):
            if _is_beyond_top_level_relative_import(mod):
                violations.append(f"{rel}:{lineno} uses beyond-top-level relative import '{mod}'")
                continue
            if not is_eager_top_level:
                continue
            if mod == "google.cloud.bigquery" or mod.startswith("google.cloud.bigquery."):
                violations.append(f"{rel}:{lineno} eagerly imports '{mod}' at module top-level")
            if mod == "common.metadata.base" or mod.startswith("common.metadata.base."):
                continue
            if (
                mod.endswith(".metadata_provider")
                or mod.endswith("_metadata_provider")
                or ".metadata_provider." in mod
                or "_metadata_provider." in mod
                or mod == "metadata_provider"
                or mod.startswith("metadata_provider.")
                or ".metadata." in mod
                or mod.endswith(".metadata")
            ):
                violations.append(f"{rel}:{lineno} eagerly imports '{mod}' at module top-level")

    if violations:
        pytest.fail("Rule 4 static offline builder violations:\n" + "\n".join(violations))

    # 4B. Dynamic subprocess check across ModuleCatalog + BuilderResolver + WorkspaceResolver
    script = (
        "import pathlib, sys\n"
        "import common\n"
        "from common.schemas.config_schema import GlobalConfig\n"
        "from common.services.module_catalog import ModuleCatalog\n"
        "from common.services.builder_resolver import BuilderResolver\n"
        "from common.services.workspace_resolver import WorkspaceResolver\n"
        "catalog = ModuleCatalog.from_workspace_namespaces()\n"
        "resolver = BuilderResolver(module_catalog=catalog)\n"
        "assert len(catalog.blueprints) >= 70, (\n"
        "    f'Expected >=70 blueprints, got {len(catalog.blueprints)}'\n"
        ")\n"
        "for bp in catalog.blueprints.values():\n"
        "    resolver.resolve_module_builder(bp.manifest, blueprint=bp)\n"
        "for cat_type in ('lakehouse_delta_share', 'analytics_hub'):\n"
        "    resolver.resolve_catalog_builder(cat_type)\n"
        "cfg = GlobalConfig.model_validate({\n"
        "    'data': {\n"
        "        'bigQueryLocation': 'US',\n"
        "        'datasets': [\n"
        "            {'id': 'r', 'projectId': 'p', 'datasetId': 'r'},\n"
        "            {'id': 'c', 'projectId': 'p', 'datasetId': 'c'},\n"
        "            {'id': 't', 'projectId': 'p', 'datasetId': 't'},\n"
        "        ],\n"
        "        'modules': {\n"
        "            'foundations': [{\n"
        "                'moduleId': 'erp',\n"
        "                'modulePath': 'cortex.sap.foundations.sap',\n"
        "                'dataSourceId': 'r',\n"
        "                'dataTargetId': 'c',\n"
        "                'moduleSettings': {'sapVersion': 's4', 'mandt': '100'},\n"
        "            }],\n"
        "            'products': [{\n"
        "                'moduleId': 'cust',\n"
        "                'modulePath': 'cortex.sap.products.customers',\n"
        "                'dataTargetId': 't',\n"
        "                'dependencyBindings': {'sapModule': 'erp'},\n"
        "            }],\n"
        "        },\n"
        "    }\n"
        "})\n"
        "ws = WorkspaceResolver.resolve(cfg, module_catalog=catalog)\n"
        "assert not ws.resolution_errors, ws.resolution_errors\n"
        "loaded_bq = [\n"
        "    m for m in sys.modules\n"
        "    if m == 'google.cloud.bigquery' or m.startswith('google.cloud.bigquery.')\n"
        "]\n"
        "assert not loaded_bq, f'Offline resolution imported BigQuery modules: {loaded_bq}'\n"
    )
    env = dict(os.environ)
    src_path = str(repo_root / "src")
    dm_path = str(repo_root / "src" / "data_modules")
    existing_pp = env.get("PYTHONPATH")
    prefix = f"{src_path}{os.pathsep}{dm_path}"
    env["PYTHONPATH"] = f"{prefix}{os.pathsep}{existing_pp}" if existing_pp else prefix

    proc = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(repo_root),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, (
        f"Offline resolution failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    )


def test_builtin_namespaces_dynamic_discovery_and_relative_foundation_providers(
    repo_root: pathlib.Path,
) -> None:
    """Covers [L-01] & [L-02]: dynamic _BUILT_IN_NAMESPACES discovery and lazy
    metadata_provider imports in SAP and SFDC foundation builders.
    """
    from unittest.mock import MagicMock, patch

    assert {"cortex", "cortex_samples", "cortex_v6_compatibility"} <= _BUILT_IN_NAMESPACES

    for rel_builder, expected_resolved in (
        (
            "src/data_modules/cortex/builders/sap_foundation_builder.py",
            "cortex.metadata.sap_metadata_provider",
        ),
        (
            "src/data_modules/cortex/builders/sfdc_foundation_builder.py",
            "cortex.metadata.sfdc_metadata_provider",
        ),
    ):
        b_path = repo_root / rel_builder
        tree = ast.parse(b_path.read_text(encoding="utf-8"), filename=str(b_path))
        resolved_imports = _iter_imports(
            tree,
            package_parts=_package_parts_for_file(b_path, repo_root),
        )
        assert any(
            (mod == expected_resolved or mod.startswith(f"{expected_resolved}.")) and not is_eager
            for _, mod, is_eager in resolved_imports
        ), f"Expected lazy resolved import {expected_resolved} in {resolved_imports}"
        assert not any(
            (mod == expected_resolved or mod.startswith(f"{expected_resolved}.")) and is_eager
            for _, mod, is_eager in resolved_imports
        ), f"Unexpected eager top-level import of {expected_resolved} in {resolved_imports}"

    # Verify unittest.mock.patch against canonical module paths still intercepts cleanly
    from cortex.builders.sap_foundation_builder import SapDataFoundationBuilder
    from cortex.builders.sfdc_foundation_builder import SfdcFoundationBuilder

    with patch("cortex.metadata.sap_metadata_provider.BigQueryMetadataProvider") as mock_sap_cls:
        mock_sap_inst = MagicMock()
        mock_sap_cls.return_value = mock_sap_inst
        res_sap = SapDataFoundationBuilder.create_metadata_provider(
            source_project_id="p",
            source_dataset_id="ds",
            table_mappings=[("t001", "t001")],
            bq_client=MagicMock(),
        )
        assert res_sap is mock_sap_inst
        mock_sap_inst.fetch.assert_called_once()

    with patch("cortex.metadata.sfdc_metadata_provider.SfdcMetadataProvider") as mock_sfdc_cls:
        mock_sfdc_inst = MagicMock()
        mock_sfdc_cls.return_value = mock_sfdc_inst
        res_sfdc = SfdcFoundationBuilder.create_metadata_provider(
            source_project_id="p",
            source_dataset_id="ds",
            table_names=["Account"],
            bq_manager=MagicMock(),
            bq_client=MagicMock(),
        )
        assert res_sfdc is mock_sfdc_inst
        mock_sfdc_inst.fetch.assert_called_once()


def test_ast_import_scanner_catches_relative_imports_and_type_checking_else(
    repo_root: pathlib.Path,
) -> None:
    """Self-test for `_package_parts_for_file` and `_iter_imports` relative/`TYPE_CHECKING` AST."""
    assert _package_parts_for_file(
        repo_root / "src/data_modules/cortex/builders/sap_foundation_builder.py",
        repo_root,
    ) == ("cortex", "builders")
    assert _package_parts_for_file(
        repo_root / "src/data_modules/cortex/sap/builders/sap_foundation_builder.py",
        repo_root,
    ) == ("cortex", "sap", "builders")
    assert _package_parts_for_file(
        repo_root / "src/data_modules/cortex/sap/__init__.py",
        repo_root,
    ) == ("cortex", "sap")
    assert _package_parts_for_file(
        repo_root / "src/common/schemas/foo.py",
        repo_root,
    ) == ("common", "schemas")
    assert _package_parts_for_file(
        repo_root / "src/common/schemas/__init__.py",
        repo_root,
    ) == ("common", "schemas")
    assert _package_parts_for_file(
        repo_root / "src/tools/build.py",
        repo_root,
    ) == ("tools",)
    assert _package_parts_for_file(
        repo_root / "tests/external/common/validation/test_architecture_boundaries.py",
        repo_root,
    ) == ("tests", "external", "common", "validation")

    # 1. Single-dot relative import inside a foundation builder vs empty package_parts
    rel_dot_one = ast.parse("from .metadata_provider import Foo\n")
    assert _iter_imports(
        rel_dot_one,
        package_parts=("cortex", "sap", "foundations", "sap"),
    ) == [
        (1, "cortex.sap.foundations.sap.metadata_provider.Foo", True),
    ]
    assert _iter_imports(rel_dot_one) == [(1, ".metadata_provider.Foo", True)]

    # 2. Multi-dot relative upward import inside src/common/schemas/foo.py vs shallow package
    rel_dot_two = ast.parse("from ..services import bar\n")
    assert _iter_imports(rel_dot_two, package_parts=("common", "schemas")) == [
        (1, "common.services.bar", True),
    ]
    assert _iter_imports(rel_dot_two, package_parts=("common",)) == [
        (1, "..services.bar", True),
    ]
    assert _iter_imports(ast.parse("from common import *\n")) == [
        (1, "common.*", True),
    ]
    assert _iter_imports(ast.parse("from common import sdk\n")) == [
        (1, "common.sdk", True),
    ]

    # 2b. Beyond-top-level relative escape from a content builder emits a leading-dot string
    # and is caught by `_is_beyond_top_level_relative_import`.
    escape_rel = ast.parse("from ....common import services\n")
    escaped_scanned = _iter_imports(
        escape_rel,
        package_parts=("cortex", "sap", "builders"),
    )
    assert escaped_scanned == [(1, "....common.services", True)]
    assert all(_is_beyond_top_level_relative_import(mod) for _, mod, _ in escaped_scanned)

    # 3. `if TYPE_CHECKING:` body vs `else:` runtime branch (both bare & attribute forms)
    tc_snippet = ast.parse(
        "if TYPE_CHECKING:\n"
        "    import x\n"
        "else:\n"
        "    import y\n"
        "if typing.TYPE_CHECKING:\n"
        "    from . import tc_only\n"
        "else:\n"
        "    from . import runtime_mod\n"
    )
    scanned = _iter_imports(tc_snippet, package_parts=("common", "schemas"))
    assert (2, "x", False) in scanned
    assert (4, "y", True) in scanned
    assert (6, "common.schemas.tc_only", False) in scanned
    assert (8, "common.schemas.runtime_mod", True) in scanned

    # 4. String-literal `importlib.import_module(...)` and `__import__(...)` calls
    dyn_snippet = ast.parse(
        "import importlib\n"
        "importlib.import_module('cortex.metadata.sap_metadata_provider')\n"
        "__import__('cortex.schemas.sfdc_schemas')\n"
        "importlib.import_module('..metadata.sap_metadata_provider', __package__)\n"
        "def _lazy():\n"
        "    return importlib.import_module('.oracle_schemas', 'cortex.schemas')\n"
    )
    dyn_scanned = _iter_imports(dyn_snippet, package_parts=("cortex", "builders"))
    assert (2, "cortex.metadata.sap_metadata_provider", True) in dyn_scanned
    assert (3, "cortex.schemas.sfdc_schemas", True) in dyn_scanned
    assert (4, "cortex.metadata.sap_metadata_provider", True) in dyn_scanned
    assert (6, "cortex.schemas.oracle_schemas", False) in dyn_scanned

    # 5. Dynamic connector prefix extraction without hardcoded connector list
    assert _connector_for_parts(("sap_schemas.py",)) == "sap"
    assert _connector_for_parts(("sap_schemas", "SapFoundationSettings")) == "sap"
    assert _connector_for_parts(("sfdc_product_builder",)) == "sfdc"
    assert _connector_for_parts(("oracle_metadata_provider.py",)) == "oracle"
    assert _connector_for_parts(("oracle.py",)) == "oracle"
    assert _connector_for_parts(("oracle", "OracleSettings")) == "oracle"
    assert _connector_for_parts(("workday", "product_builder.py")) == "workday"
    assert _connector_for_parts(("shared_utils.py",)) is None
    assert _connector_for_parts(("types.py",)) is None
    assert _connector_for_parts(("types", "MyType")) is None


def test_schemas_free_of_legacy_catalog_shape_helpers(repo_root: pathlib.Path) -> None:
    """Enforces that deleted legacy catalog shape helpers do not exist in `src/common/schemas`."""
    schemas_root = repo_root / "src" / "common" / "schemas"
    for py_file in _iter_python_files(schemas_root):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name == "_extract_foundation_item_names":
                pytest.fail(
                    f"{py_file.relative_to(repo_root)}:{node.lineno} defines deleted helper"
                )


def test_zero_import_cycles_across_src(repo_root: pathlib.Path) -> None:
    """Enforces 0 Tarjan strongly connected import cycles across all `.py` files in `src/`."""
    src_root = repo_root / "src"
    files = _iter_python_files(src_root)
    mod_to_file: dict[str, pathlib.Path] = {}
    for py_file in files:
        rel = py_file.relative_to(src_root)
        parts = list(rel.with_suffix("").parts)
        if parts[-1] == "__init__":
            parts = parts[:-1]
        if parts:
            mod_to_file[".".join(parts)] = py_file
            if len(parts) >= 2 and parts[0] == "data_modules":
                mod_to_file[".".join(parts[1:])] = py_file

    adj: dict[pathlib.Path, set[pathlib.Path]] = {py_file: set() for py_file in files}
    for py_file in files:
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        pkg_parts = _package_parts_for_file(py_file, repo_root)
        by_line: dict[int, list[pathlib.Path]] = {}
        for lineno, mod, _ in _iter_imports(tree, package_parts=pkg_parts):
            tgt = mod_to_file.get(mod)
            if tgt is None and "." in mod:
                tgt = mod_to_file.get(mod.rsplit(".", 1)[0])
            if tgt is not None and tgt != py_file:
                by_line.setdefault(lineno, []).append(tgt)
        for targets in by_line.values():
            non_ancestor = [
                t
                for t in targets
                if not (t.name == "__init__.py" and py_file.is_relative_to(t.parent))
            ]
            adj[py_file].update(non_ancestor if non_ancestor else targets)

    index = 0
    indices: dict[pathlib.Path, int] = {}
    lowlink: dict[pathlib.Path, int] = {}
    on_stack: set[pathlib.Path] = set()
    stack: list[pathlib.Path] = []
    cycles: list[list[str]] = []

    def _strongconnect(vertex: pathlib.Path) -> None:
        nonlocal index
        indices[vertex] = lowlink[vertex] = index
        index += 1
        stack.append(vertex)
        on_stack.add(vertex)

        for neighbor in sorted(adj[vertex]):
            if neighbor not in indices:
                _strongconnect(neighbor)
                lowlink[vertex] = min(lowlink[vertex], lowlink[neighbor])
            elif neighbor in on_stack:
                lowlink[vertex] = min(lowlink[vertex], indices[neighbor])

        if lowlink[vertex] == indices[vertex]:
            scc: list[pathlib.Path] = []
            while True:
                popped = stack.pop()
                on_stack.remove(popped)
                scc.append(popped)
                if popped == vertex:
                    break
            if len(scc) > 1:
                cycles.append(sorted(str(p.relative_to(repo_root)) for p in scc))

    for py_file in files:
        if py_file not in indices:
            _strongconnect(py_file)

    assert not cycles, f"Import cycle SCC(s) detected in src/: {cycles}"


def test_builtin_namespace_packaging_four_way_parity(repo_root: pathlib.Path) -> None:
    """The shipped namespaces match across id_utils, entry points and wheel, and are on disk."""
    import tomllib

    from common.utils.id_utils import BUILTIN_CORTEX_NAMESPACES

    data_modules_dir = repo_root / "src" / "data_modules"
    on_disk_namespaces = frozenset(
        p.name
        for p in data_modules_dir.iterdir()
        if p.is_dir() and not p.name.startswith((".", "_"))
    )

    pyproject = tomllib.loads((repo_root / "pyproject.toml").read_text(encoding="utf-8"))
    ep_table = pyproject["project"]["entry-points"]["cortex.namespaces"]
    ep_namespaces = frozenset(ep_table.keys())
    for ns_key, ns_val in ep_table.items():
        assert ns_val == ns_key, (
            f"Expected [project.entry-points.'cortex.namespaces'] {ns_key!r} == {ns_key!r}, "
            f"got {ns_val!r}"
        )

    wheel_packages = pyproject["tool"]["hatch"]["build"]["targets"]["wheel"]["packages"]
    wheel_namespaces = frozenset(
        pkg.removeprefix("src/data_modules/")
        for pkg in wheel_packages
        if pkg.startswith("src/data_modules/")
    )

    # A source checkout may hold further namespaces next to the shipped ones, for example in
    # a customer fork. Those are local namespaces registered with a 'path', not built-ins.
    # That the upstream tree holds only the shipped set is checked in tests/internal.
    assert on_disk_namespaces >= BUILTIN_CORTEX_NAMESPACES
    assert ep_namespaces == BUILTIN_CORTEX_NAMESPACES
    assert wheel_namespaces == BUILTIN_CORTEX_NAMESPACES


_ALLOWED_EXTENSION_DIRS = frozenset({"builders", "metadata", "schemas"})
_NON_CONNECTOR_PREFIXES = frozenset(
    {"", "base", "common", "shared", "types", "utils", "helpers", "constants"}
)


def _connector_for_parts(parts: tuple[str, ...]) -> str | None:
    """Extracts connector identity from `<connector>/...`, `<connector>_*`, or `<connector>.py`."""
    if not parts:
        return None
    raw_first = parts[0].removesuffix(".py").strip()
    if "_" in raw_first:
        prefix = raw_first.lower().split("_", 1)[0]
        return prefix if prefix not in _NON_CONNECTOR_PREFIXES else None
    if raw_first.islower() and raw_first not in _NON_CONNECTOR_PREFIXES:
        return raw_first
    return None


def test_rule5_namespace_extension_layout_and_layer_dag(repo_root: pathlib.Path) -> None:
    """Rule 5: `<namespace>/{builders,metadata,schemas}/` layout, zero `__init__.py`, & DAG."""
    data_modules_root = repo_root / "src" / "data_modules"
    violations: list[str] = []

    for pure_content_ns in ("cortex_samples", "cortex_v6_compatibility"):
        pure_ns_dir = data_modules_root / pure_content_ns
        if pure_ns_dir.is_dir():
            for pure_py in _iter_python_files(pure_ns_dir):
                violations.append(
                    f"{pure_py.relative_to(repo_root)} violates pure-content namespace contract: "
                    f"src/data_modules/{pure_content_ns}/ must contain 0 .py files"
                )

    if (repo_root / "pyproject.toml").is_file() and (data_modules_root / "cortex").is_dir():
        cortex_py_files = _iter_python_files(data_modules_root / "cortex")
        assert len(cortex_py_files) >= 7, (
            f"Expected >= 7 Python files in src/data_modules/cortex/, got {len(cortex_py_files)}"
        )

    # 5.1 & 5.2: Zero __init__.py files and zero .py files outside <ns>/{builders,metadata,schemas}/
    for py_file in sorted(
        p for p in data_modules_root.rglob("*.py") if "__pycache__" not in p.parts
    ):
        rel_dm = py_file.relative_to(data_modules_root)
        rel_repo = py_file.relative_to(repo_root)
        if py_file.name == "__init__.py":
            violations.append(f"{rel_repo} violates PEP-420 purity (zero __init__.py allowed)")
            continue
        if len(rel_dm.parts) < 3 or rel_dm.parts[1] not in _ALLOWED_EXTENSION_DIRS:
            violations.append(
                f"{rel_repo} is outside '<namespace>/{{builders,metadata,schemas}}/' "
                "(pure-content blueprints and folders must contain zero .py files)"
            )
            continue

        ns_name = rel_dm.parts[0]
        layer = rel_dm.parts[1]
        sub_parts = rel_dm.parts[2:]
        own_connector = _connector_for_parts(sub_parts)

        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        pkg_parts = _package_parts_for_file(py_file, repo_root)
        for lineno, mod, is_eager in _iter_imports(tree, package_parts=pkg_parts):
            if _is_beyond_top_level_relative_import(mod):
                violations.append(f"{rel_repo}:{lineno} uses escaping relative import '{mod}'")
                continue

            # 5.3 Vertical layer DAG inside <ns>/
            if layer == "schemas":
                if (
                    mod == f"{ns_name}.metadata"
                    or mod.startswith(f"{ns_name}.metadata.")
                    or mod == f"{ns_name}.builders"
                    or mod.startswith(f"{ns_name}.builders.")
                    or mod == "common.clients"
                    or mod.startswith("common.clients.")
                    or mod == "google.cloud"
                    or mod.startswith("google.cloud.")
                ):
                    violations.append(
                        f"{rel_repo}:{lineno} (<ns>/schemas) imports forbidden module '{mod}'"
                    )
            elif layer == "metadata":
                if mod == f"{ns_name}.builders" or mod.startswith(f"{ns_name}.builders."):
                    violations.append(
                        f"{rel_repo}:{lineno} (<ns>/metadata) imports upward into '{mod}'"
                    )
            elif (
                layer == "builders"
                and (mod == f"{ns_name}.metadata" or mod.startswith(f"{ns_name}.metadata."))
                and is_eager
            ):
                violations.append(
                    f"{rel_repo}:{lineno} (<ns>/builders) eagerly imports '{mod}' at module "
                    "top level (must be imported lazily inside factory methods)"
                )

            # 5.4 Horizontal connector isolation inside <ns>/{builders,metadata,schemas}/
            if own_connector is not None and mod.startswith(f"{ns_name}."):
                mod_parts = tuple(mod.split("."))
                if len(mod_parts) >= 3 and mod_parts[1] in _ALLOWED_EXTENSION_DIRS:
                    target_conn = _connector_for_parts(mod_parts[2:])
                    if target_conn is not None and target_conn != own_connector:
                        violations.append(
                            f"{rel_repo}:{lineno} ('{own_connector}' connector) imports sibling "
                            f"'{target_conn}' connector module '{mod}'"
                        )

    # 5.5 Root-only `<namespace>/includes/` directories across `src/data_modules/`
    for inc_dir in sorted(
        p
        for p in data_modules_root.rglob("includes")
        if p.is_dir() and "__pycache__" not in p.parts
    ):
        rel_dm_inc = inc_dir.relative_to(data_modules_root)
        if len(rel_dm_inc.parts) != 2 or rel_dm_inc.parts[1] != "includes":
            violations.append(
                f"{inc_dir.relative_to(repo_root)} violates Rule 5.5: Dataform 'includes/' "
                f"directories must live strictly at '<namespace>/includes/' "
                f"(move files to 'src/data_modules/{rel_dm_inc.parts[0]}/includes/')"
            )

    # 5.6 Two-boundary `<namespace>/assertions/` or leaf `<module>/assertions/` directories
    for assertions_dir in sorted(
        p
        for p in data_modules_root.rglob("assertions")
        if p.is_dir() and "__pycache__" not in p.parts
    ):
        rel_dm_assert = assertions_dir.relative_to(data_modules_root)
        is_ns_root_assertions = (
            len(rel_dm_assert.parts) == 2 and rel_dm_assert.parts[1] == "assertions"
        )
        is_leaf_module_assertions = (assertions_dir.parent / "manifest.yaml").is_file()
        if not (is_ns_root_assertions or is_leaf_module_assertions):
            violations.append(
                f"{assertions_dir.relative_to(repo_root)} violates Rule 5.6: SQL 'assertions/' "
                f"directories must live strictly at '<namespace>/assertions/' or inside a leaf "
                f"blueprint with 'manifest.yaml' (move shared templates to "
                f"'src/data_modules/{rel_dm_assert.parts[0]}/assertions/')"
            )

    if violations:
        pytest.fail("Rule 5 namespace layout / layer DAG violations:\n" + "\n".join(violations))


def _scan_rule6_cross_namespace_static_violations(
    repo_root: pathlib.Path,
    known_namespaces: frozenset[str],
) -> tuple[list[str], list[tuple[str, pathlib.Path]], int, int]:
    """Static scanner for Rule 6.1 (cross-namespace imports) & 6.2 (manifest builder refs)."""
    import yaml

    data_modules_root = (repo_root / "src" / "data_modules").resolve()
    violations: list[str] = []
    shipped_ns_dirs: list[tuple[str, pathlib.Path]] = []
    total_manifest_files = 0
    total_python_files = 0

    for ns_dir in sorted(p for p in data_modules_root.iterdir() if p.is_dir()):
        if ns_dir.name.startswith((".", "_")):
            continue
        ns_a = ns_dir.name
        shipped_ns_dirs.append((ns_a, ns_dir))
        peer_namespaces = known_namespaces - {ns_a}

        # 6.1 Zero cross-namespace Python imports (including dynamic import_module/__import__)
        for py_file in _iter_python_files(ns_dir):
            total_python_files += 1
            rel_repo = py_file.relative_to(repo_root)
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            pkg_parts = _package_parts_for_file(py_file, repo_root)
            for lineno, mod, _ in _iter_imports(tree, package_parts=pkg_parts):
                top_pkg = mod.split(".", 1)[0]
                if top_pkg in peer_namespaces:
                    violations.append(
                        f"{rel_repo}:{lineno} in namespace '{ns_a}' imports peer namespace '{mod}'"
                    )

        # 6.2 Zero cross-namespace `builder:` references in manifest.yaml
        for mf in sorted(ns_dir.rglob("manifest.yaml")):
            total_manifest_files += 1
            rel_repo = mf.relative_to(repo_root)
            raw = yaml.safe_load(mf.read_text(encoding="utf-8")) or {}
            builder_val = raw.get("builder")
            if isinstance(builder_val, str):
                stripped_builder = builder_val.strip()
                head_ns = stripped_builder.split(":", 1)[0].split(".", 1)[0]
                if head_ns in peer_namespaces:
                    violations.append(
                        f"{rel_repo} in namespace '{ns_a}' declares cross-namespace "
                        f"builder '{builder_val}'"
                    )

    return violations, shipped_ns_dirs, total_manifest_files, total_python_files


def test_rule6_shipped_peer_namespace_isolation(
    repo_root: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Rule 6: Zero cross-namespace imports or `builder:` refs + standalone BuilderResolver across
    all shipped blueprints.
    """
    from common.services import builder_resolver as br_mod
    from common.services import namespace_import as ni_mod
    from common.services.builder_resolver import BuilderResolver
    from common.services.module_catalog import ModuleCatalog
    from common.services.namespace_import import LocalNamespaceFinder
    from common.utils import namespace_discovery as nd_mod

    data_modules_root = (repo_root / "src" / "data_modules").resolve()
    violations, shipped_ns_dirs, total_manifest_files, total_python_files = (
        _scan_rule6_cross_namespace_static_violations(repo_root, _BUILT_IN_NAMESPACES)
    )
    assert total_python_files >= 7, (
        "Expected Rule 6.1 to scan >= 7 Python files across src/data_modules/, "
        f"got {total_python_files}"
    )

    # 6.3 Isolated single-namespace BuilderResolver across every shipped manifest (blocks Tier 7
    # built-in fallback from silently rescuing a bare peer builder like `sfdc` or `sap_product`).
    cleaned_sys_path = [p for p in sys.path if pathlib.Path(p).resolve() != data_modules_root]
    monkeypatch.setattr(sys, "path", cleaned_sys_path)
    for target_mod in (nd_mod, ni_mod, br_mod):
        for fn_name in (
            "discover_builtin_namespace_roots",
            "discover_entry_point_namespaces",
            "discover_default_namespace_roots",
        ):
            if hasattr(target_mod, fn_name):
                monkeypatch.setattr(target_mod, fn_name, lambda **_kwargs: {})

    saved_builtin_mods = {
        k: sys.modules.pop(k)
        for k in list(sys.modules)
        if k.split(".", 1)[0] in _BUILT_IN_NAMESPACES
    }
    total_resolved_blueprints = 0
    try:
        for ns_a, ns_dir in shipped_ns_dirs:
            peer_namespaces = _BUILT_IN_NAMESPACES - {ns_a}
            for k in list(sys.modules):
                if k.split(".", 1)[0] in peer_namespaces:
                    sys.modules.pop(k, None)
            LocalNamespaceFinder.reconcile([(ns_a, ns_dir)])
            isolated_cat = ModuleCatalog([(ns_a, ns_dir)], fallback_roots={})
            isolated_resolver = BuilderResolver(module_catalog=isolated_cat)
            for bp in isolated_cat.blueprints.values():
                total_resolved_blueprints += 1
                try:
                    resolved_cls = isolated_resolver.resolve_module_builder(
                        bp.manifest,
                        blueprint=bp,
                    )
                except Exception as exc:  # noqa: BLE001
                    violations.append(
                        f"{bp.module_dir.relative_to(repo_root)}/manifest.yaml in isolated "
                        f"namespace '{ns_a}' failed standalone BuilderResolver: {exc}"
                    )
                    continue
                owner_pkg = resolved_cls.__module__.split(".", 1)[0]
                if owner_pkg not in {ns_a, "common"}:
                    violations.append(
                        f"{bp.module_dir.relative_to(repo_root)}/manifest.yaml in namespace "
                        f"'{ns_a}' resolved builder '{resolved_cls.__module__}:"
                        f"{resolved_cls.__name__}' owned by peer package '{owner_pkg}'"
                    )
    finally:
        for k in list(sys.modules):
            if k.split(".", 1)[0] in _BUILT_IN_NAMESPACES:
                sys.modules.pop(k, None)
        sys.modules.update(saved_builtin_mods)
        monkeypatch.undo()
        LocalNamespaceFinder.reconcile(())

    assert total_manifest_files >= 78
    assert total_resolved_blueprints == total_manifest_files

    # 6.4 Enforce that BuilderResolver rejects cross-namespace builder references
    from common.errors import CortexConfigError
    from common.schemas.enums import ModuleCategory
    from common.schemas.manifest_schema import ManifestConfig

    full_resolver = BuilderResolver()
    with pytest.raises(CortexConfigError, match="Cross-namespace builder reference"):
        full_resolver.resolve_module_builder(
            ManifestConfig(category=ModuleCategory.COMPOSITE_PRODUCT, builder="cortex.sap_product"),
            module_path="cortex_samples.sap.products.sales_performance",
        )
    with pytest.raises(CortexConfigError, match="Cross-namespace builder reference"):
        full_resolver.resolve_module_builder(
            ManifestConfig(
                category=ModuleCategory.COMPOSITE_PRODUCT,
                builder="cortex.builders.sap_product_builder:SapProductBuilder",
            ),
            module_path="cortex_samples.sap.products.sales_performance",
        )

    if violations:
        pytest.fail("Rule 6 peer namespace isolation violations:\n" + "\n".join(violations))


def test_rule6_standalone_peer_namespaces_mount_validate_and_build(
    tmp_path: pathlib.Path,
    repo_root: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Rule 6 (runtime): `cortex_samples` and `cortex_v6_compatibility` validate & build with
    `cortex` completely absent from `ModuleCatalog`, `LocalNamespaceFinder`, and `sys.path`.
    """
    from common.schemas.config_schema import GlobalConfig
    from common.services import builder_resolver as br_mod
    from common.services import namespace_import as ni_mod
    from common.services import workspace_resolver as wr_mod
    from common.services.config_validator import ConfigValidator
    from common.services.dataform_workspace_builder import DataformWorkspaceBuilder
    from common.services.module_catalog import ModuleCatalog
    from common.services.namespace_import import LocalNamespaceFinder
    from common.services.workspace_resolver import WorkspaceResolver
    from common.utils import namespace_discovery as nd_mod

    dm_root = (repo_root / "src" / "data_modules").resolve()
    samples_root = dm_root / "cortex_samples"
    v6_root = dm_root / "cortex_v6_compatibility"

    # Strip src/data_modules from sys.path and block built-in/entry-point discovery of `cortex`
    cleaned_sys_path = [p for p in sys.path if pathlib.Path(p).resolve() != dm_root]
    monkeypatch.setattr(sys, "path", cleaned_sys_path)
    for target_mod in (nd_mod, ni_mod, br_mod, wr_mod):
        for fn_name in (
            "discover_builtin_namespace_roots",
            "discover_entry_point_namespaces",
            "discover_default_namespace_roots",
        ):
            if hasattr(target_mod, fn_name):
                monkeypatch.setattr(target_mod, fn_name, lambda **_kwargs: {})

    saved_cortex_mods = {
        k: sys.modules.pop(k) for k in list(sys.modules) if k == "cortex" or k.startswith("cortex.")
    }
    try:
        # --- Part A: Standalone `cortex_samples` ---
        LocalNamespaceFinder.reconcile([("cortex_samples", samples_root)])
        samples_catalog = ModuleCatalog([("cortex_samples", samples_root)], fallback_roots={})
        assert "cortex" not in samples_catalog.namespaces
        assert "cortex" not in LocalNamespaceFinder.get_active_namespaces()

        samples_cfg_dict: dict[str, object] = {
            "buildEnvironment": {"buildProjectId": "p-build"},
            "data": {
                "bigQueryLocation": "US",
                "datasets": [
                    {"id": "tgt_samples", "projectId": "p-tgt", "datasetId": "samples_ds"},
                ],
                "modules": {
                    "catalogs": [
                        {
                            "id": "sap_hub",
                            "type": "analytics_hub",
                            "connectionSettings": {
                                "projectId": "p-hub",
                                "datasetId": "sap_share",
                            },
                            "bindsNamespaces": ["cortex.sap.products"],
                            "variants": {"sap": "s4"},
                            "inlineTableSettings": {
                                "tables": [
                                    "customers",
                                    "sales_documents",
                                    "delivery_documents",
                                    "sales_organizational_structure",
                                    "materials",
                                    "purchasing_documents",
                                    "purchasing_organizational_structure",
                                    "vendors",
                                ]
                            },
                        },
                        {
                            "id": "sap_bdc_hub",
                            "type": "analytics_hub",
                            "connectionSettings": {
                                "projectId": "p-hub",
                                "datasetId": "sap_bdc_raw",
                            },
                            "bindsNamespaces": ["sap_bdc"],
                            "inlineTableSettings": {
                                "tables": [
                                    "company",
                                    "organizationaddress",
                                    "plant",
                                    "product",
                                    "productdescription",
                                    "purchaseorder",
                                    "purchaseorderitem",
                                    "purchaseorderscheduleline",
                                    "supplier",
                                    "target_1",
                                    "target_2_delivery_header",
                                ]
                            },
                        },
                        {
                            "id": "ah_dnb",
                            "type": "analytics_hub",
                            "connectionSettings": {
                                "projectId": "p-hub",
                                "datasetId": "dnb_raw",
                            },
                            "bindsNamespaces": ["cortex.external.dnb"],
                            "inlineTableSettings": {"tables": ["shipping_insights_sample_shrd"]},
                        },
                        {
                            "id": "ah_wn",
                            "type": "analytics_hub",
                            "connectionSettings": {
                                "projectId": "p-hub",
                                "datasetId": "wn_raw",
                            },
                            "bindsNamespaces": ["cortex.external.weathernext"],
                            "inlineTableSettings": {"tables": ["weathernext_3_2026_table"]},
                        },
                    ],
                    "products": [
                        {
                            "moduleId": "sales_perf",
                            "modulePath": "cortex_samples.sap.products.sales_performance",
                            "dataTargetId": "tgt_samples",
                            "dependencyBindings": {
                                "sapCustomers": "sap_hub",
                                "sapSalesDocuments": "sap_hub",
                                "sapDeliveryDocuments": "sap_hub",
                                "sapSalesOrganizationalStructure": "sap_hub",
                                "sapMaterials": "sap_hub",
                            },
                        },
                        {
                            "moduleId": "spend_perf",
                            "modulePath": "cortex_samples.sap.products.supplier_spend_analysis",
                            "dataTargetId": "tgt_samples",
                            "dependencyBindings": {
                                "sapMaterials": "sap_hub",
                                "sapPurchasingDocuments": "sap_hub",
                                "sapPurchasingOrganizationalStructure": "sap_hub",
                                "sapVendors": "sap_hub",
                            },
                        },
                        {
                            "moduleId": "bdc_plant_weather",
                            "modulePath": (
                                "cortex_samples.sap_bdc.products."
                                "supplier_plant_weather_risk_insights"
                            ),
                            "dataTargetId": "tgt_samples",
                            "dependencyBindings": {
                                "sapBdcPurchaseOrder": "sap_bdc_hub",
                                "sapBdcSupplier": "sap_bdc_hub",
                                "sapBdcPlant": "sap_bdc_hub",
                                "sapBdcAddress": "sap_bdc_hub",
                                "sapBdcProduct": "sap_bdc_hub",
                                "sapBdcCompany": "sap_bdc_hub",
                                "sapBdcDeliveryHeader": "sap_bdc_hub",
                                "sapBdcDeliveryItem": "sap_bdc_hub",
                                "weatherNext": "ah_wn.weathernext_3_2026_table",
                            },
                        },
                        {
                            "moduleId": "bdc_inbound_weather",
                            "modulePath": (
                                "cortex_samples.sap_bdc.products."
                                "supplier_inbound_delivery_weather_risk_insights"
                            ),
                            "dataTargetId": "tgt_samples",
                            "dependencyBindings": {
                                "supplierPlantWeatherRiskInsights": "bdc_plant_weather",
                                "dnbShipping": "ah_dnb.shipping_insights_sample_shrd",
                                "weatherNext": "ah_wn.weathernext_3_2026_table",
                            },
                        },
                    ],
                },
            },
        }
        samples_cfg = GlobalConfig.model_validate(samples_cfg_dict)
        samples_ws = WorkspaceResolver.resolve(samples_cfg, module_catalog=samples_catalog)
        assert not samples_ws.resolution_errors, samples_ws.resolution_errors
        assert ConfigValidator.validate(samples_ws) == []

        out_samples = tmp_path / "dist_samples"
        assert (
            DataformWorkspaceBuilder(
                workspace=samples_ws,
                output_dir=out_samples,
                write_credentials=False,
            ).build()
            is True
        )
        assert (out_samples / "workflow_settings.yaml").is_file()
        assert (out_samples / "includes" / "weathernext_spatial_common.js").is_file()
        assert (out_samples / "includes" / "world_port_index_seed.js").is_file()
        assert "cortex" not in sys.modules

        # Typo override section `eec` on standalone `sales_performance` is rejected cleanly
        base_data = samples_cfg_dict["data"]
        assert isinstance(base_data, dict)
        base_modules = base_data["modules"]
        assert isinstance(base_modules, dict)
        base_catalogs = base_modules["catalogs"]
        assert isinstance(base_catalogs, list)
        base_products = base_modules["products"]
        assert isinstance(base_products, list)

        bad_sec_dict = {
            **samples_cfg_dict,
            "data": {
                **base_data,
                "modules": {
                    "catalogs": base_catalogs,
                    "products": [
                        {
                            **base_products[0],
                            "inlineTableSettings": {
                                "eec": {"sales_performance": {"enabled": True}}
                            },
                        }
                    ],
                },
            },
        }
        bad_sec_ws = WorkspaceResolver.resolve(
            GlobalConfig.model_validate(bad_sec_dict),
            module_catalog=samples_catalog,
        )
        assert any(
            "Unsupported section 'eec' in versioned product table settings; "
            "expected one of: common, ecc, s4" in err
            for err in bad_sec_ws.resolution_errors
        ), bad_sec_ws.resolution_errors

        # Invalid upstream variant `s4hana` on standalone `sales_performance` is rejected cleanly
        bad_var_dict = {
            **samples_cfg_dict,
            "data": {
                **base_data,
                "modules": {
                    "catalogs": [
                        {
                            **base_catalogs[0],
                            "variants": {"sap": "s4hana"},
                        }
                    ],
                    "products": [base_products[0]],
                },
            },
        }
        bad_var_ws = WorkspaceResolver.resolve(
            GlobalConfig.model_validate(bad_var_dict),
            module_catalog=samples_catalog,
        )
        assert not bad_var_ws.resolution_errors, bad_var_ws.resolution_errors
        bad_var_errs = ConfigValidator.validate(bad_var_ws)
        assert any(
            "resolved active variant 's4hana', which is not supported by blueprint "
            "'cortex_samples.sap.products.sales_performance' (supported variants: [ecc, s4])" in err
            for err in bad_var_errs
        ), bad_var_errs

        # --- Part B: Standalone `cortex_v6_compatibility` ---
        LocalNamespaceFinder.reconcile([("cortex_v6_compatibility", v6_root)])
        v6_catalog = ModuleCatalog([("cortex_v6_compatibility", v6_root)], fallback_roots={})
        assert "cortex" not in v6_catalog.namespaces
        assert "cortex" not in LocalNamespaceFinder.get_active_namespaces()

        all_v6_raw_tables: set[str] = set()
        for bp in v6_catalog.blueprints.values():
            for dep in bp.manifest.dependencies.values():
                all_v6_raw_tables.update(dep.get_required_tables("s4"))

        v6_cfg = GlobalConfig.model_validate(
            {
                "buildEnvironment": {"buildProjectId": "p-build"},
                "data": {
                    "bigQueryLocation": "US",
                    "datasets": [
                        {"id": "tgt_v6", "projectId": "p-tgt", "datasetId": "v6_ds"},
                    ],
                    "modules": {
                        "catalogs": [
                            {
                                "id": "sap_cdc_hub",
                                "type": "analytics_hub",
                                "connectionSettings": {
                                    "projectId": "p-hub",
                                    "datasetId": "sap_cdc",
                                },
                                "bindsNamespaces": ["cortex.sap.foundations.sap"],
                                "variants": {"sap": "s4"},
                                "inlineTableSettings": {"tables": sorted(all_v6_raw_tables)},
                            }
                        ],
                        "products": [
                            {
                                "moduleId": "v6_md",
                                "modulePath": "cortex_v6_compatibility.sap.products.master_data",
                                "dataTargetId": "tgt_v6",
                                "dependencyBindings": {"sapModule": "sap_cdc_hub"},
                            },
                            {
                                "moduleId": "v6_fin",
                                "modulePath": "cortex_v6_compatibility.sap.products.finance",
                                "dataTargetId": "tgt_v6",
                                "dependencyBindings": {
                                    "sapMasterData": "v6_md",
                                    "sapModule": "sap_cdc_hub",
                                },
                            },
                        ],
                    },
                },
            }
        )
        v6_ws = WorkspaceResolver.resolve(v6_cfg, module_catalog=v6_catalog)
        assert not v6_ws.resolution_errors, v6_ws.resolution_errors
        assert ConfigValidator.validate(v6_ws) == []

        out_v6 = tmp_path / "dist_v6"
        assert (
            DataformWorkspaceBuilder(
                workspace=v6_ws,
                output_dir=out_v6,
                write_credentials=False,
            ).build()
            is True
        )
        assert (out_v6 / "workflow_settings.yaml").is_file()
        assert "cortex" not in sys.modules

        # --- Part C: Standalone `acme` namespace (`cortex`-scoped builders fail at resolution;
        # kernel `sap_product`, `flat_product`, and deprecated `sap_bdc_product` build cleanly) ---
        from common.errors import CortexConfigError
        from common.services.builder_resolver import BuilderResolver

        acme_root = tmp_path / "acme_ns"
        bad_fnd_dir = acme_root / "sap" / "foundations" / "sap"
        bad_fnd_dir.mkdir(parents=True)
        (bad_fnd_dir / "manifest.yaml").write_text(
            "displayName: Acme SAP Foundation\n"
            "description: Test foundation\n"
            "category: foundation\n"
            "builder: sap_foundation\n",
            encoding="utf-8",
        )

        sap_prod_dir = acme_root / "sap" / "products" / "orders"
        (sap_prod_dir / "definitions" / "s4").mkdir(parents=True)
        (sap_prod_dir / "manifest.yaml").write_text(
            "displayName: Acme Orders\n"
            "description: Test SAP product\n"
            "category: source_aligned_product\n"
            "builder: sap_product\n"
            "dependencies:\n"
            "  sapModule:\n"
            "    supportedVersions:\n"
            "      - s4\n"
            "    tables:\n"
            "      s4:\n"
            "        - vbak\n"
            "    modulePath: cortex.sap.foundations.sap\n",
            encoding="utf-8",
        )
        (sap_prod_dir / "table_settings.default.yaml").write_text(
            "s4:\n  orders:\n    materializationType: view\n",
            encoding="utf-8",
        )
        (sap_prod_dir / "definitions" / "s4" / "orders.js").write_text(
            "publish('orders').query(ctx => 'SELECT 1 AS id');\n",
            encoding="utf-8",
        )

        flat_prod_dir = acme_root / "analytics" / "products" / "flat_kpi"
        (flat_prod_dir / "definitions").mkdir(parents=True)
        (flat_prod_dir / "manifest.yaml").write_text(
            "displayName: Acme Flat KPI\n"
            "description: Test flat product\n"
            "category: consumption_product\n"
            "builder: flat_product\n",
            encoding="utf-8",
        )
        (flat_prod_dir / "table_settings.default.yaml").write_text(
            "flat_kpi:\n  materializationType: view\n",
            encoding="utf-8",
        )
        (flat_prod_dir / "definitions" / "flat_kpi.js").write_text(
            "publish('flat_kpi').query(ctx => 'SELECT 1 AS kpi');\n",
            encoding="utf-8",
        )

        bdc_prod_dir = acme_root / "analytics" / "products" / "legacy_bdc"
        (bdc_prod_dir / "definitions").mkdir(parents=True)
        (bdc_prod_dir / "manifest.yaml").write_text(
            "displayName: Acme Legacy BDC\n"
            "description: Test legacy sap_bdc_product alias\n"
            "category: consumption_product\n"
            "builder: sap_bdc_product\n",
            encoding="utf-8",
        )
        (bdc_prod_dir / "table_settings.default.yaml").write_text(
            "legacy_bdc:\n  materializationType: view\n",
            encoding="utf-8",
        )
        (bdc_prod_dir / "definitions" / "legacy_bdc.js").write_text(
            "publish('legacy_bdc').query(ctx => 'SELECT 1 AS bdc');\n",
            encoding="utf-8",
        )

        LocalNamespaceFinder.reconcile([("acme", acme_root)])
        acme_catalog = ModuleCatalog([("acme", acme_root)], fallback_roots={})
        acme_resolver = BuilderResolver(module_catalog=acme_catalog)
        bad_fnd_bp = acme_catalog.get_blueprint("acme.sap.foundations.sap")
        assert bad_fnd_bp is not None

        with pytest.raises(CortexConfigError, match="sap_foundation"):
            acme_resolver.resolve_module_builder(bad_fnd_bp.manifest, blueprint=bad_fnd_bp)

        bad_acme_cfg = GlobalConfig.model_validate(
            {
                "buildEnvironment": {"buildProjectId": "p-build"},
                "data": {
                    "bigQueryLocation": "US",
                    "datasets": [
                        {"id": "raw_acme", "projectId": "p-raw", "datasetId": "raw_ds"},
                        {"id": "cdc_acme", "projectId": "p-cdc", "datasetId": "cdc_ds"},
                    ],
                    "modules": {
                        "foundations": [
                            {
                                "moduleId": "acme_fnd",
                                "modulePath": "acme.sap.foundations.sap",
                                "dataSourceId": "raw_acme",
                                "dataTargetId": "cdc_acme",
                            }
                        ]
                    },
                },
            }
        )
        bad_acme_ws = WorkspaceResolver.resolve(bad_acme_cfg, module_catalog=acme_catalog)
        assert any("sap_foundation" in err for err in bad_acme_ws.resolution_errors), (
            bad_acme_ws.resolution_errors
        )

        good_acme_cfg = GlobalConfig.model_validate(
            {
                "buildEnvironment": {"buildProjectId": "p-build"},
                "data": {
                    "bigQueryLocation": "US",
                    "datasets": [
                        {"id": "tgt_acme", "projectId": "p-tgt", "datasetId": "acme_ds"},
                    ],
                    "modules": {
                        "catalogs": [
                            {
                                "id": "sap_cdc_hub",
                                "type": "analytics_hub",
                                "connectionSettings": {
                                    "projectId": "p-hub",
                                    "datasetId": "sap_cdc",
                                },
                                "bindsNamespaces": ["cortex.sap.foundations.sap"],
                                "variants": {"sap": "s4"},
                                "inlineTableSettings": {"tables": ["vbak"]},
                            }
                        ],
                        "products": [
                            {
                                "moduleId": "acme_orders",
                                "modulePath": "acme.sap.products.orders",
                                "dataTargetId": "tgt_acme",
                                "dependencyBindings": {"sapModule": "sap_cdc_hub"},
                            },
                            {
                                "moduleId": "acme_flat",
                                "modulePath": "acme.analytics.products.flat_kpi",
                                "dataTargetId": "tgt_acme",
                            },
                            {
                                "moduleId": "acme_bdc",
                                "modulePath": "acme.analytics.products.legacy_bdc",
                                "dataTargetId": "tgt_acme",
                            },
                        ],
                    },
                },
            }
        )
        with pytest.warns(DeprecationWarning, match="flat_product"):
            good_acme_ws = WorkspaceResolver.resolve(good_acme_cfg, module_catalog=acme_catalog)
        assert not good_acme_ws.resolution_errors, good_acme_ws.resolution_errors
        assert ConfigValidator.validate(good_acme_ws) == []

        out_acme = tmp_path / "dist_acme"
        assert (
            DataformWorkspaceBuilder(
                workspace=good_acme_ws,
                output_dir=out_acme,
                write_credentials=False,
            ).build()
            is True
        )
        emitted_js = {p.name for p in (out_acme / "definitions").rglob("*.js")}
        assert {"orders.js", "flat_kpi.js", "legacy_bdc.js"} <= emitted_js
        assert "cortex" not in sys.modules
    finally:
        for k in list(sys.modules):
            if k == "acme" or k.startswith("acme."):
                sys.modules.pop(k, None)
        sys.modules.update(saved_cortex_mods)
        monkeypatch.undo()
        LocalNamespaceFinder.reconcile(())


def test_rule5_rejects_nested_includes_and_intermediate_assertions(
    tmp_path: pathlib.Path,
) -> None:
    """Rule 5.5 & 5.6: `<ns>/includes/` and `<ns>/assertions/` + leaf `<module>/assertions/` pass;
    nested `includes/` or intermediate `<ns>/<seg>/assertions/` fail.
    """
    fake_repo = tmp_path / "repo"
    ns_dir = fake_repo / "src" / "data_modules" / "acme"
    (ns_dir / "includes").mkdir(parents=True)
    (ns_dir / "assertions").mkdir(parents=True)
    leaf_mod = ns_dir / "sap" / "products" / "orders"
    (leaf_mod / "assertions").mkdir(parents=True)
    (leaf_mod / "manifest.yaml").write_text("modulePath: acme.sap.products.orders\n")

    # Canonical layout passes cleanly
    test_rule5_namespace_extension_layout_and_layer_dag(fake_repo)

    # Nested `<ns>/<seg>/includes/` fails Rule 5.5
    bad_inc = ns_dir / "sap" / "includes"
    bad_inc.mkdir(parents=True)
    with pytest.raises(pytest.fail.Exception, match=r"violates Rule 5\.5"):
        test_rule5_namespace_extension_layout_and_layer_dag(fake_repo)
    bad_inc.rmdir()

    # Blueprint-local `<module>/includes/` also fails Rule 5.5
    bad_leaf_inc = leaf_mod / "includes"
    bad_leaf_inc.mkdir(parents=True)
    with pytest.raises(pytest.fail.Exception, match=r"violates Rule 5\.5"):
        test_rule5_namespace_extension_layout_and_layer_dag(fake_repo)
    bad_leaf_inc.rmdir()

    # Intermediate `<ns>/<seg>/assertions/` (no manifest.yaml) fails Rule 5.6
    bad_assert = ns_dir / "sap" / "assertions"
    bad_assert.mkdir(parents=True)
    with pytest.raises(pytest.fail.Exception, match=r"violates Rule 5\.6"):
        test_rule5_namespace_extension_layout_and_layer_dag(fake_repo)


def test_rule1_catches_seeded_vendor_token_and_namespace_import(
    tmp_path: pathlib.Path,
) -> None:
    """Synthetic negative test proving Rule 1 catches vendor tokens and namespace imports."""
    fake_repo = tmp_path / "repo"
    svc_dir = fake_repo / "src" / "common" / "services"
    svc_dir.mkdir(parents=True)
    (svc_dir / "clean_service.py").write_text("value = 42\n", encoding="utf-8")

    # Clean kernel tree passes
    test_rule1_vendor_free_kernel(fake_repo)

    # Seeded vendor token in kernel module fails Rule 1B
    bad_vendor = svc_dir / "bad_vendor.py"
    bad_vendor.write_text("sap_magic = 1\n", encoding="utf-8")
    with pytest.raises(pytest.fail.Exception, match=r"contains vendor token"):
        test_rule1_vendor_free_kernel(fake_repo)
    bad_vendor.unlink()

    # Seeded content-namespace import in kernel module fails Rule 1A
    bad_import = svc_dir / "bad_import.py"
    bad_import.write_text("from cortex.schemas import sfdc_schemas\n", encoding="utf-8")
    with pytest.raises(pytest.fail.Exception, match=r"imports content namespace"):
        test_rule1_vendor_free_kernel(fake_repo)


def test_rule3_catches_seeded_common_sdk_bypass(tmp_path: pathlib.Path) -> None:
    """Synthetic negative test proving Rule 3 catches internal `common.*` imports."""
    fake_repo = tmp_path / "repo"
    builders_dir = fake_repo / "src" / "data_modules" / "acme" / "builders"
    builders_dir.mkdir(parents=True)
    (builders_dir / "good_builder.py").write_text(
        "from common.sdk import FlatProductBuilder\n",
        encoding="utf-8",
    )

    test_rule3_common_sdk_firewall(fake_repo)

    bad_builder = builders_dir / "bad_builder.py"
    bad_builder.write_text(
        "from common.services.workspace_resolver import WorkspaceResolver\n",
        encoding="utf-8",
    )
    with pytest.raises(pytest.fail.Exception, match=r"bypasses 'common\.sdk' firewall"):
        test_rule3_common_sdk_firewall(fake_repo)


def test_rule6_catches_seeded_cross_namespace_import_and_manifest_builder(
    tmp_path: pathlib.Path,
) -> None:
    """Synthetic negative test proving Rules 6.1 and 6.2 catch peer-namespace coupling."""
    fake_repo = tmp_path / "repo"
    acme_builders = fake_repo / "src" / "data_modules" / "acme" / "builders"
    cortex_schemas = fake_repo / "src" / "data_modules" / "cortex" / "schemas"
    acme_builders.mkdir(parents=True)
    cortex_schemas.mkdir(parents=True)

    (cortex_schemas / "sfdc_schemas.py").write_text(
        "from common.sdk import SfdcProductTableSettings as X  # noop\n",
        encoding="utf-8",
    )
    (acme_builders / "good.py").write_text(
        "from common.sdk import FlatProductBuilder\n",
        encoding="utf-8",
    )
    known = frozenset({"acme", "cortex"})

    clean_violations, _, _, py_count = _scan_rule6_cross_namespace_static_violations(
        fake_repo, known
    )
    assert clean_violations == []
    assert py_count == 2

    # Seed cross-namespace Python import (Rule 6.1)
    bad_py = acme_builders / "bad_peer.py"
    bad_py.write_text(
        "from cortex.schemas.sfdc_schemas import SfdcProductTableSettings\n",
        encoding="utf-8",
    )
    v_import, _, _, _ = _scan_rule6_cross_namespace_static_violations(fake_repo, known)
    assert any("imports peer namespace 'cortex.schemas.sfdc_schemas" in v for v in v_import), (
        v_import
    )
    bad_py.unlink()

    # Seed cross-namespace manifest builder reference (Rule 6.2)
    bad_mod = fake_repo / "src" / "data_modules" / "acme" / "products" / "kpi"
    bad_mod.mkdir(parents=True)
    (bad_mod / "manifest.yaml").write_text(
        "modulePath: acme.products.kpi\n"
        "category: composite_product\n"
        "builder: cortex.sfdc_product\n",
        encoding="utf-8",
    )
    v_mf, _, _, _ = _scan_rule6_cross_namespace_static_violations(fake_repo, known)
    assert any("declares cross-namespace builder 'cortex.sfdc_product'" in v for v in v_mf), v_mf


_PYTEST_SCRATCH_ROOTS = frozenset({"tmp_path", "temp_dir", "fake_repo", "tmpdir"})
_PATH_CONSTRUCTOR_NAMES = frozenset(
    {"Path", "PurePath", "PosixPath", "PurePosixPath", "WindowsPath"}
)
_STAGING_INTERNAL_MOD_PREFIX = ".".join(("tests", "internal"))
_STAGING_INTERNAL_PATH_SUBSTR = "/".join(("tests", "internal"))
_STAGING_CONFIG_UNITTEST_NAME = ".".join(("config", "unittest", "yaml"))
_STAGING_REVIEW_ITEMS_NAME = ".".join(("review_items", "yml"))
_STAGING_REVIEW_YAML_SUFFIX = "".join((".", "review", ".yaml"))
_STAGING_INTERNAL_INFIX = "".join((".", "internal", "."))


def _is_path_constructor_call(node: ast.Call) -> bool:
    func = node.func
    return (isinstance(func, ast.Name) and func.id in _PATH_CONSTRUCTOR_NAMES) or (
        isinstance(func, ast.Attribute) and func.attr in _PATH_CONSTRUCTOR_NAMES
    )


def _is_joinpath_call(node: ast.Call) -> bool:
    return isinstance(node.func, ast.Attribute) and node.func.attr == "joinpath"


def _is_os_path_join_call(node: ast.Call) -> bool:
    func = node.func
    if not (isinstance(func, ast.Attribute) and func.attr == "join"):
        return False
    val = func.value
    if isinstance(val, ast.Attribute) and val.attr == "path":
        return True
    return isinstance(val, ast.Name) and val.id in {"os_path", "posixpath", "ntpath"}


_PathCandidate = tuple[list[str], bool]
_PathEnv = dict[str, list[_PathCandidate]]


def _clone_path_env(env: Mapping[str, list[_PathCandidate]]) -> _PathEnv:
    return {k: [(list(s), sc) for s, sc in v] for k, v in env.items()}


def _dedup_candidates(cands: list[_PathCandidate]) -> list[_PathCandidate]:
    seen: set[tuple[tuple[str, ...], bool]] = set()
    out: list[_PathCandidate] = []
    for segs, sc in cands:
        key = (tuple(segs), sc)
        if key not in seen:
            seen.add(key)
            out.append((list(segs), sc))
    return out


def _merge_path_envs(target: _PathEnv, branches: list[_PathEnv]) -> None:
    keys = set(target.keys())
    for br in branches:
        keys.update(br.keys())
    for k in keys:
        merged: list[_PathCandidate] = list(target.get(k, []))
        for br in branches:
            merged.extend(br.get(k, []))
        if merged:
            target[k] = _dedup_candidates(merged)


def _resolve_static_str(expr: ast.AST) -> str | None:
    if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
        return expr.value
    if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Add):
        left = _resolve_static_str(expr.left)
        right = _resolve_static_str(expr.right)
        if left is not None and right is not None:
            return left + right
    if (
        isinstance(expr, ast.Call)
        and isinstance(expr.func, ast.Attribute)
        and expr.func.attr == "join"
        and len(expr.args) == 1
        and isinstance(expr.args[0], (ast.Tuple, ast.List))
    ):
        sep = _resolve_static_str(expr.func.value)
        if sep is not None:
            parts: list[str] = []
            for elt in expr.args[0].elts:
                part = _resolve_static_str(elt)
                if part is None:
                    return None
                parts.append(part)
            return sep.join(parts)
    return None


def _resolve_path_expr(
    expr: ast.expr,
    env: Mapping[str, list[_PathCandidate]],
    *,
    is_root: bool = True,
) -> list[_PathCandidate] | None:
    """Resolves static path segment candidates and scratch-root origin for path expressions."""
    if isinstance(expr, ast.Name):
        if expr.id in _PYTEST_SCRATCH_ROOTS:
            return [([], True)]
        if expr.id in env and env[expr.id]:
            return [(list(segs), is_scratch) for segs, is_scratch in env[expr.id]]
        return [([], False)] if is_root else [([""], False)]

    static_str = _resolve_static_str(expr)
    if static_str is not None:
        parts = [p for p in re.split(r"[/\\]+", static_str) if p]
        return [(parts, False)]

    if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Div):
        left_cands = _resolve_path_expr(expr.left, env, is_root=is_root) or [([""], False)]
        right_cands = _resolve_path_expr(expr.right, env, is_root=False) or [([""], False)]
        return _dedup_candidates(
            [(l_segs + r_segs, l_sc) for l_segs, l_sc in left_cands for r_segs, _ in right_cands]
        )

    if isinstance(expr, ast.Call):
        if _is_path_constructor_call(expr) or _is_os_path_join_call(expr):
            if not expr.args:
                return [([], False)]
            acc: list[_PathCandidate] = [([], False)]
            for idx, arg in enumerate(expr.args):
                arg_cands = _resolve_path_expr(arg, env, is_root=(idx == 0)) or [([""], False)]
                acc = _dedup_candidates(
                    [
                        (prev_segs + a_segs, a_sc if idx == 0 else prev_sc)
                        for prev_segs, prev_sc in acc
                        for a_segs, a_sc in arg_cands
                    ]
                )
            return acc

        if _is_joinpath_call(expr) and isinstance(expr.func, ast.Attribute):
            acc = _resolve_path_expr(expr.func.value, env, is_root=True) or [([""], False)]
            for arg in expr.args:
                arg_cands = _resolve_path_expr(arg, env, is_root=False) or [([""], False)]
                acc = _dedup_candidates(
                    [
                        (prev_segs + a_segs, prev_sc)
                        for prev_segs, prev_sc in acc
                        for a_segs, _ in arg_cands
                    ]
                )
            return acc

    return None


def _check_resolved_segments(
    segs: list[str],
    *,
    rel: pathlib.Path,
    lineno: int,
    violations: list[str],
) -> None:
    clean_segs = [s.strip("/") for s in segs]
    for idx in range(len(clean_segs) - 1):
        if clean_segs[idx] == "tests" and clean_segs[idx + 1] == "internal":
            violations.append(
                f"{rel}:{lineno} constructs internal-only path 'tests / internal' "
                "in OSS-staged file"
            )
            break

    for seg in clean_segs:
        if not seg:
            continue
        if (
            seg in (_STAGING_CONFIG_UNITTEST_NAME, _STAGING_REVIEW_ITEMS_NAME)
            or seg.endswith(_STAGING_REVIEW_YAML_SUFFIX)
            or _STAGING_INTERNAL_INFIX in seg
        ):
            violations.append(
                f"{rel}:{lineno} constructs internal-only exclusion path segment {seg!r} "
                "in OSS-staged file"
            )


def _check_string_value(
    raw_value: str,
    *,
    rel: pathlib.Path,
    lineno: int,
    violations: list[str],
) -> None:
    norm = raw_value.replace("\\", "/")
    if _STAGING_INTERNAL_PATH_SUBSTR in norm or _STAGING_INTERNAL_MOD_PREFIX in norm:
        violations.append(
            f"{rel}:{lineno} references internal-only test path/module literal {raw_value!r}"
        )
    elif (
        _STAGING_CONFIG_UNITTEST_NAME in norm
        or _STAGING_REVIEW_ITEMS_NAME in norm
        or _STAGING_REVIEW_YAML_SUFFIX in norm
        or _STAGING_INTERNAL_INFIX in norm
    ):
        violations.append(
            f"{rel}:{lineno} references internal-only exclusion literal {raw_value!r}"
        )


def _scan_expr_for_staging_violations(
    expr: ast.AST,
    *,
    env: Mapping[str, list[_PathCandidate]],
    doc_ids: set[int],
    rel: pathlib.Path,
    violations: list[str],
    in_scratch_path: bool = False,
) -> None:
    """Walks expressions (without crossing scope boundaries) for staged-tree violations."""
    if isinstance(expr, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return

    node_is_scratch = in_scratch_path
    is_path_node = (isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Div)) or (
        isinstance(expr, ast.Call)
        and (
            _is_path_constructor_call(expr)
            or _is_joinpath_call(expr)
            or _is_os_path_join_call(expr)
        )
    )
    if is_path_node and isinstance(expr, ast.expr):
        resolved = _resolve_path_expr(expr, env, is_root=True)
        if resolved is not None:
            non_scratch = [segs for segs, is_sc in resolved if not is_sc]
            if not non_scratch:
                node_is_scratch = True
            else:
                for segs in non_scratch:
                    _check_resolved_segments(
                        segs,
                        rel=rel,
                        lineno=getattr(expr, "lineno", 0),
                        violations=violations,
                    )

    if not node_is_scratch and id(expr) not in doc_ids:
        static_val = _resolve_static_str(expr)
        if static_val is not None:
            _check_string_value(
                static_val,
                rel=rel,
                lineno=getattr(expr, "lineno", 0),
                violations=violations,
            )

    for child in ast.iter_child_nodes(expr):
        _scan_expr_for_staging_violations(
            child,
            env=env,
            doc_ids=doc_ids,
            rel=rel,
            violations=violations,
            in_scratch_path=node_is_scratch,
        )


def _scan_function_signature(
    stmt: ast.FunctionDef | ast.AsyncFunctionDef,
    *,
    env: Mapping[str, list[_PathCandidate]],
    doc_ids: set[int],
    rel: pathlib.Path,
    violations: list[str],
) -> None:
    args = stmt.args
    all_args = list(args.posonlyargs) + list(args.args) + list(args.kwonlyargs)
    if args.vararg is not None:
        all_args.append(args.vararg)
    if args.kwarg is not None:
        all_args.append(args.kwarg)
    for arg in all_args:
        if arg.annotation is not None:
            _scan_expr_for_staging_violations(
                arg.annotation, env=env, doc_ids=doc_ids, rel=rel, violations=violations
            )
    for default in list(args.defaults) + [d for d in args.kw_defaults if d is not None]:
        _scan_expr_for_staging_violations(
            default, env=env, doc_ids=doc_ids, rel=rel, violations=violations
        )
    if stmt.returns is not None:
        _scan_expr_for_staging_violations(
            stmt.returns, env=env, doc_ids=doc_ids, rel=rel, violations=violations
        )


def _scan_stmt_block_for_staging_violations(
    stmts: list[ast.stmt],
    *,
    env: _PathEnv,
    doc_ids: set[int],
    rel: pathlib.Path,
    violations: list[str],
    is_this_file: bool,
) -> None:
    """Scans statements sequentially, propagating local path bindings across control flow."""
    for stmt in stmts:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if is_this_file and stmt.name.startswith("test_oss_staged_tree_guard_"):
                continue
            for dec in stmt.decorator_list:
                _scan_expr_for_staging_violations(
                    dec, env=env, doc_ids=doc_ids, rel=rel, violations=violations
                )
            _scan_function_signature(stmt, env=env, doc_ids=doc_ids, rel=rel, violations=violations)
            inner_env = _clone_path_env(env)
            _scan_stmt_block_for_staging_violations(
                stmt.body,
                env=inner_env,
                doc_ids=doc_ids,
                rel=rel,
                violations=violations,
                is_this_file=is_this_file,
            )
        elif isinstance(stmt, ast.ClassDef):
            for dec in stmt.decorator_list:
                _scan_expr_for_staging_violations(
                    dec, env=env, doc_ids=doc_ids, rel=rel, violations=violations
                )
            for base in stmt.bases:
                _scan_expr_for_staging_violations(
                    base, env=env, doc_ids=doc_ids, rel=rel, violations=violations
                )
            for kw in stmt.keywords:
                _scan_expr_for_staging_violations(
                    kw.value, env=env, doc_ids=doc_ids, rel=rel, violations=violations
                )
            inner_env = _clone_path_env(env)
            _scan_stmt_block_for_staging_violations(
                stmt.body,
                env=inner_env,
                doc_ids=doc_ids,
                rel=rel,
                violations=violations,
                is_this_file=is_this_file,
            )
        elif isinstance(stmt, ast.If):
            _scan_expr_for_staging_violations(
                stmt.test, env=env, doc_ids=doc_ids, rel=rel, violations=violations
            )
            b_env = _clone_path_env(env)
            o_env = _clone_path_env(env)
            _scan_stmt_block_for_staging_violations(
                stmt.body,
                env=b_env,
                doc_ids=doc_ids,
                rel=rel,
                violations=violations,
                is_this_file=is_this_file,
            )
            _scan_stmt_block_for_staging_violations(
                stmt.orelse,
                env=o_env,
                doc_ids=doc_ids,
                rel=rel,
                violations=violations,
                is_this_file=is_this_file,
            )
            _merge_path_envs(env, [b_env, o_env])
        elif isinstance(stmt, (ast.For, ast.AsyncFor)):
            _scan_expr_for_staging_violations(
                stmt.iter, env=env, doc_ids=doc_ids, rel=rel, violations=violations
            )
            b_env = _clone_path_env(env)
            o_env = _clone_path_env(env)
            _scan_stmt_block_for_staging_violations(
                stmt.body,
                env=b_env,
                doc_ids=doc_ids,
                rel=rel,
                violations=violations,
                is_this_file=is_this_file,
            )
            _scan_stmt_block_for_staging_violations(
                stmt.orelse,
                env=o_env,
                doc_ids=doc_ids,
                rel=rel,
                violations=violations,
                is_this_file=is_this_file,
            )
            _merge_path_envs(env, [b_env, o_env])
        elif isinstance(stmt, ast.While):
            _scan_expr_for_staging_violations(
                stmt.test, env=env, doc_ids=doc_ids, rel=rel, violations=violations
            )
            b_env = _clone_path_env(env)
            o_env = _clone_path_env(env)
            _scan_stmt_block_for_staging_violations(
                stmt.body,
                env=b_env,
                doc_ids=doc_ids,
                rel=rel,
                violations=violations,
                is_this_file=is_this_file,
            )
            _scan_stmt_block_for_staging_violations(
                stmt.orelse,
                env=o_env,
                doc_ids=doc_ids,
                rel=rel,
                violations=violations,
                is_this_file=is_this_file,
            )
            _merge_path_envs(env, [b_env, o_env])
        elif isinstance(stmt, (ast.With, ast.AsyncWith)):
            with_env = _clone_path_env(env)
            for item in stmt.items:
                _scan_expr_for_staging_violations(
                    item.context_expr,
                    env=with_env,
                    doc_ids=doc_ids,
                    rel=rel,
                    violations=violations,
                )
            _scan_stmt_block_for_staging_violations(
                stmt.body,
                env=with_env,
                doc_ids=doc_ids,
                rel=rel,
                violations=violations,
                is_this_file=is_this_file,
            )
            _merge_path_envs(env, [with_env])
        elif isinstance(stmt, ast.Try):
            t_branches: list[_PathEnv] = []
            b_env = _clone_path_env(env)
            _scan_stmt_block_for_staging_violations(
                stmt.body,
                env=b_env,
                doc_ids=doc_ids,
                rel=rel,
                violations=violations,
                is_this_file=is_this_file,
            )
            t_branches.append(b_env)
            for handler in stmt.handlers:
                h_env = _clone_path_env(env)
                _scan_stmt_block_for_staging_violations(
                    handler.body,
                    env=h_env,
                    doc_ids=doc_ids,
                    rel=rel,
                    violations=violations,
                    is_this_file=is_this_file,
                )
                t_branches.append(h_env)
            o_env = _clone_path_env(env)
            _scan_stmt_block_for_staging_violations(
                stmt.orelse,
                env=o_env,
                doc_ids=doc_ids,
                rel=rel,
                violations=violations,
                is_this_file=is_this_file,
            )
            t_branches.append(o_env)
            f_env = _clone_path_env(env)
            _scan_stmt_block_for_staging_violations(
                stmt.finalbody,
                env=f_env,
                doc_ids=doc_ids,
                rel=rel,
                violations=violations,
                is_this_file=is_this_file,
            )
            t_branches.append(f_env)
            _merge_path_envs(env, t_branches)
        elif isinstance(stmt, ast.Assign):
            if (
                is_this_file
                and len(stmt.targets) == 1
                and isinstance(stmt.targets[0], ast.Name)
                and stmt.targets[0].id.startswith("_STAGING_")
            ):
                continue
            _scan_expr_for_staging_violations(
                stmt.value, env=env, doc_ids=doc_ids, rel=rel, violations=violations
            )
            if len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
                resolved = _resolve_path_expr(stmt.value, env, is_root=True)
                if resolved is not None:
                    env[stmt.targets[0].id] = resolved
        elif isinstance(stmt, ast.AnnAssign):
            if stmt.annotation is not None:
                _scan_expr_for_staging_violations(
                    stmt.annotation, env=env, doc_ids=doc_ids, rel=rel, violations=violations
                )
            if stmt.value is not None:
                _scan_expr_for_staging_violations(
                    stmt.value, env=env, doc_ids=doc_ids, rel=rel, violations=violations
                )
                if isinstance(stmt.target, ast.Name):
                    resolved = _resolve_path_expr(stmt.value, env, is_root=True)
                    if resolved is not None:
                        env[stmt.target.id] = resolved
        elif isinstance(stmt, ast.AugAssign):
            if isinstance(stmt.op, ast.Div) and isinstance(stmt.target, ast.Name):
                synth = ast.copy_location(
                    ast.BinOp(
                        left=ast.Name(id=stmt.target.id, ctx=ast.Load()),
                        op=ast.Div(),
                        right=stmt.value,
                    ),
                    stmt,
                )
                _scan_expr_for_staging_violations(
                    synth, env=env, doc_ids=doc_ids, rel=rel, violations=violations
                )
                resolved = _resolve_path_expr(synth, env, is_root=True)
                if resolved is not None:
                    env[stmt.target.id] = resolved
            else:
                _scan_expr_for_staging_violations(
                    stmt.value, env=env, doc_ids=doc_ids, rel=rel, violations=violations
                )
        else:
            _scan_expr_for_staging_violations(
                stmt, env=env, doc_ids=doc_ids, rel=rel, violations=violations
            )


def _iter_oss_staged_python_files(repo_root: pathlib.Path) -> list[pathlib.Path]:
    """Enumerates all `.py` files staged for OSS under `repo_root` per `staging.textproto`."""
    staged: list[pathlib.Path] = []
    for py_file in sorted(repo_root.rglob("*.py")):
        rel = py_file.relative_to(repo_root)
        parts = rel.parts
        if any(part.startswith(".") for part in parts):
            continue
        if "__pycache__" in parts:
            continue
        if parts[0] in {"tmp", "dist", "build"} or "tmp" in parts:
            continue
        if parts[:2] == ("tests", "internal"):
            continue
        if _STAGING_INTERNAL_INFIX in py_file.name:
            continue
        staged.append(py_file)
    return staged


def _scan_oss_staged_tree_internal_test_violations(repo_root: pathlib.Path) -> list[str]:
    """Scans all OSS-staged `.py` files under `repo_root` for internal-only exclusions."""
    this_file = pathlib.Path(__file__).resolve()
    violations: list[str] = []

    for py_file in _iter_oss_staged_python_files(repo_root):
        rel = py_file.relative_to(repo_root)
        is_this_file = py_file.resolve() == this_file
        source = py_file.read_text(encoding="utf-8")
        try:
            tree = ast.parse(source, filename=str(py_file))
        except SyntaxError as exc:
            violations.append(f"{rel}: SyntaxError: {exc}")
            continue

        pkg_parts = _package_parts_for_file(py_file, repo_root)
        for lineno, mod, _ in _iter_imports(tree, package_parts=pkg_parts):
            if mod == _STAGING_INTERNAL_MOD_PREFIX or mod.startswith(
                f"{_STAGING_INTERNAL_MOD_PREFIX}."
            ):
                violations.append(
                    f"{rel}:{lineno} imports internal-only test module '{mod}' "
                    "(excluded from OSS staged-package by staging.textproto)"
                )

        doc_ids = _docstring_node_ids(tree)
        _scan_stmt_block_for_staging_violations(
            tree.body,
            env={},
            doc_ids=doc_ids,
            rel=rel,
            violations=violations,
            is_this_file=is_this_file,
        )

    return sorted(dict.fromkeys(violations))


def test_oss_staged_tree_never_imports_or_references_internal_tests(
    repo_root: pathlib.Path,
) -> None:
    """Ensures OSS-staged `.py` files never depend on `staging.textproto` internal exclusions."""
    violations = _scan_oss_staged_tree_internal_test_violations(repo_root)
    if violations:
        pytest.fail(
            "OSS staging boundary violations (`staging.textproto` internal-only exclusions):\n"
            + "\n".join(violations)
        )


def test_oss_staged_tree_guard_catches_seeded_internal_test_import_and_path(
    tmp_path: pathlib.Path,
) -> None:
    """Synthetic negative test verifying imports, paths, and staging exclusions fail."""
    fake_repo = tmp_path / "repo"
    common_tests = fake_repo / "tests" / "common"
    common_tests.mkdir(parents=True)
    (common_tests / "test_clean.py").write_text(
        "def test_ok() -> None:\n    assert True\n", encoding="utf-8"
    )
    assert _scan_oss_staged_tree_internal_test_violations(fake_repo) == []

    bad_import = common_tests / "test_bad_import.py"
    bad_import.write_text(
        "from tests.internal.e2e.e2e_common import replace_placeholders\n",
        encoding="utf-8",
    )
    v_imp = _scan_oss_staged_tree_internal_test_violations(fake_repo)
    assert any("imports internal-only test module" in v for v in v_imp), v_imp
    bad_import.unlink()

    bad_path = common_tests / "test_bad_path.py"
    bad_path.write_text(
        "import pathlib\np = pathlib.Path('.') / 'tests' / 'internal' / 'e2e'\n",
        encoding="utf-8",
    )
    v_path = _scan_oss_staged_tree_internal_test_violations(fake_repo)
    assert any("constructs internal-only path" in v for v in v_path), v_path
    bad_path.unlink()


def test_oss_staged_tree_guard_covers_all_staged_roots_and_path_forms(
    tmp_path: pathlib.Path,
) -> None:
    """Negative self-tests for staged roots, path constructors, var chains, and exclusions."""
    fake_repo = tmp_path / "repo"
    tests_dir = fake_repo / "tests"
    tools_tests = tests_dir / "tools"
    tools_tests.mkdir(parents=True)

    # 1. tests/conftest.py importing tests.internal
    conftest_py = tests_dir / "conftest.py"
    conftest_py.write_text(
        "import tests.internal.conftest\n",
        encoding="utf-8",
    )
    v_conftest = _scan_oss_staged_tree_internal_test_violations(fake_repo)
    assert any("tests/conftest.py" in v and "imports internal-only" in v for v in v_conftest), (
        v_conftest
    )
    conftest_py.unlink()

    # 2. tests/tools/ and oss/ overlay with Path("tests", "internal")
    bad_tools_path = tools_tests / "test_tool_helper.py"
    bad_tools_path.write_text(
        "from pathlib import Path\np = Path('tests', 'internal')\n",
        encoding="utf-8",
    )
    v_tools = _scan_oss_staged_tree_internal_test_violations(fake_repo)
    assert any("tests/tools/test_tool_helper.py" in v for v in v_tools), v_tools
    bad_tools_path.unlink()

    oss_dir = fake_repo / "oss"
    oss_dir.mkdir(parents=True)
    bad_oss_py = oss_dir / "setup_helper.py"
    bad_oss_py.write_text(
        "import tests.internal.e2e.e2e_common\n",
        encoding="utf-8",
    )
    v_oss = _scan_oss_staged_tree_internal_test_violations(fake_repo)
    assert any("oss/setup_helper.py" in v for v in v_oss), v_oss
    bad_oss_py.unlink()

    # 3. .joinpath(...)
    bad_joinpath = tools_tests / "test_joinpath.py"
    bad_joinpath.write_text(
        "from pathlib import Path\n"
        "def f(r: Path) -> Path:\n"
        "    return r.joinpath('tests', 'internal')\n",
        encoding="utf-8",
    )
    v_jp = _scan_oss_staged_tree_internal_test_violations(fake_repo)
    assert any("test_joinpath.py" in v for v in v_jp), v_jp
    bad_joinpath.unlink()

    # 4. os.path.join(...)
    bad_os_join = tools_tests / "test_os_join.py"
    bad_os_join.write_text(
        "import os\ndef f(r: str) -> str:\n    return os.path.join(r, 'tests', 'internal')\n",
        encoding="utf-8",
    )
    v_os = _scan_oss_staged_tree_internal_test_violations(fake_repo)
    assert any("test_os_join.py" in v for v in v_os), v_os
    bad_os_join.unlink()

    # 5. Two-step variable chain: tests_dir = repo_root / "tests"; p = tests_dir / "internal"
    bad_var_chain = tools_tests / "test_var_chain.py"
    bad_var_chain.write_text(
        "from pathlib import Path\ndef f(repo_root: Path) -> Path:\n"
        "    tests_dir = repo_root / 'tests'\n"
        "    return tests_dir / 'internal'\n",
        encoding="utf-8",
    )
    v_chain = _scan_oss_staged_tree_internal_test_violations(fake_repo)
    assert any("test_var_chain.py" in v for v in v_chain), v_chain
    bad_var_chain.unlink()

    # 6. Other staging.textproto exclusions: config.unittest.yaml, review_items.yml, .review.yaml,
    # and <stem>.internal.<ext>
    for filename, content in (
        ("test_cfg.py", "p = repo_root / 'tests' / 'config.unittest.yaml'\n"),
        ("test_rev_items.py", "p = repo_root / 'tests' / 'review_items.yml'\n"),
        ("test_rev_yaml.py", "p = repo_root / 'foo.review.yaml'\n"),
        ("test_internal_ext.py", "p = repo_root / 'suite.internal.yaml'\n"),
        ("test_default_arg.py", "def f(p: str = 'tests/internal/fixtures/x.yaml') -> None: pass\n"),
        ("test_ret_ann.py", "def f() -> 'tests.internal.e2e.Foo': raise NotImplementedError\n"),
        (
            "test_if_aug.py",
            "from pathlib import Path\n"
            "def f(r: Path, flag: bool) -> Path:\n"
            "    if flag:\n"
            "        d = r / 'tests'\n"
            "    else:\n"
            "        d = r / 'src'\n"
            "    d /= 'internal'\n"
            "    return d\n",
        ),
        ("test_str_join.py", "m = '.'.join(('tests', 'internal', 'e2e'))\n"),
    ):
        target = tools_tests / filename
        target.write_text(content, encoding="utf-8")
        v_excl = _scan_oss_staged_tree_internal_test_violations(fake_repo)
        assert any(filename in v for v in v_excl), (filename, v_excl)
        target.unlink()

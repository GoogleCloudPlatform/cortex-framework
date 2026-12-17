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

"""Unit tests for the Tier 3 public plugin facade (common.sdk)."""

from __future__ import annotations

import importlib

import common.sdk as sdk


def test_sdk_exports_all_public_symbols_cleanly() -> None:
    """Every symbol listed in common.sdk.__all__ exists and is non-None."""
    assert len(sdk.__all__) >= 50
    assert list(sdk.__all__) == sorted(sdk.__all__)

    for symbol_name in sdk.__all__:
        assert hasattr(sdk, symbol_name), f"common.sdk.__all__ missing attribute '{symbol_name}'"
        obj = getattr(sdk, symbol_name)
        assert obj is not None


def test_sdk_core_plugin_types_and_helpers_present() -> None:
    """Core Tier 3 builder, schema, protocol, and utility exports are accessible via common.sdk."""
    expected = {
        "BaseBuilder",
        "BuildContext",
        "CatalogBuilder",
        "FoundationBuilder",
        "ModuleBuilder",
        "FlatProductBuilder",
        "SapProductBuilder",
        "VersionedProductBuilder",
        "ModuleVariant",
        "ParityConversion",
        "PartitionPruning",
        "PluginOverrides",
        "ProductTableSettingsBase",
        "ResolvedWorkspace",
        "ResolvedFoundationModule",
        "ResolvedProductModule",
        "ResolvedCatalog",
        "ResolvedCatalogBinding",
        "DataformVar",
        "get_module_labels",
        "sanitize_labels",
        "pascal_to_snake",
    }
    assert expected.issubset(set(sdk.__all__))

    removed_domain_and_legacy_symbols = {
        "SapDataFoundationBuilder",
        "SfdcFoundationBuilder",
        "SfdcProductBuilder",
        "SapBdcProductBuilder",
        "GenericProductBuilder",
        "SAPModuleSettings",
        "SapFoundationSource",
        "SapFoundationTarget",
        "SapFoundationTableItem",
        "SapFoundationTableSettings",
        "SfdcFoundationSource",
        "SfdcFoundationTarget",
        "SfdcFoundationTableConfig",
        "SfdcFoundationTableSettings",
        "SfdcProductTableSettings",
        "GenericProductTableSettings",
    }
    assert removed_domain_and_legacy_symbols.isdisjoint(set(sdk.__all__))
    for sym in removed_domain_and_legacy_symbols:
        assert not hasattr(sdk, sym), f"Removed symbol '{sym}' leaked onto common.sdk"

    reloaded = importlib.import_module("common.sdk")
    assert reloaded is sdk


def _classify_sdk_symbol(obj: object) -> str:
    """Classifies a runtime common.sdk export into its documented Section 6 Kind."""
    import dataclasses
    import enum
    import inspect

    import pydantic

    if not isinstance(obj, type):
        return "Function" if inspect.isfunction(obj) else "Type Alias"
    if issubclass(obj, BaseException):
        return "Exception"
    if issubclass(obj, enum.Enum):
        return "StrEnum" if issubclass(obj, str) else "Enum"
    if issubclass(obj, pydantic.BaseModel):
        return "Pydantic Model"
    if dataclasses.is_dataclass(obj):
        return "Dataclass"
    if getattr(obj, "_is_protocol", False):
        return "Protocol"
    if issubclass(obj, tuple) and hasattr(obj, "_fields"):
        return "NamedTuple"
    if inspect.isabstract(obj):
        return "ABC"
    return "Class"


def test_plugin_sdk_docs_match_all_1_to_1() -> None:
    """docs/plugin_sdk.md documents every symbol and runtime Kind in common.sdk.__all__ 1:1."""
    import pathlib
    import re
    import tomllib

    repo_root = pathlib.Path(__file__).resolve().parents[2]
    doc_path = repo_root / "docs" / "plugin_sdk.md"
    assert doc_path.is_file(), f"Missing Tier 3 SDK documentation: {doc_path}"

    content = doc_path.read_text(encoding="utf-8")
    _, sep, ref_section = content.partition("## 6. Complete `common.sdk.__all__` Symbol Reference")
    assert sep, "Expected Section 6 symbol reference table in docs/plugin_sdk.md"

    rows = re.findall(
        r"^\|\s*`([A-Za-z_][A-Za-z0-9_]*)`\s*\|\s*([^|]+?)\s*\|",
        ref_section,
        re.MULTILINE,
    )
    documented_symbols = [sym for sym, _ in rows]
    assert len(documented_symbols) == len(set(documented_symbols)), (
        "Duplicate symbol rows found in docs/plugin_sdk.md reference table"
    )
    assert set(documented_symbols) == set(sdk.__all__)

    for sym, documented_kind in rows:
        expected_kind = _classify_sdk_symbol(getattr(sdk, sym))
        assert documented_kind == expected_kind, (
            f"docs/plugin_sdk.md Kind mismatch for '{sym}': "
            f"documented {documented_kind!r}, runtime {expected_kind!r}"
        )

    pyproject = tomllib.loads((repo_root / "pyproject.toml").read_text(encoding="utf-8"))
    runtime_deps = pyproject["project"]["dependencies"]
    assert any(dep.startswith("sqlglot") for dep in runtime_deps), (
        "sqlglot must be declared in [project].dependencies for production wheel installs"
    )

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

"""Unit tests for ConfigValidator and ConfigLoader semantic validation."""

from __future__ import annotations

import logging
import pathlib
import warnings
from typing import Any
from unittest.mock import MagicMock

import pytest
import yaml
from cortex.schemas.sfdc_schemas import SfdcFoundationTableSettings

from common.schemas.config_schema import GlobalConfig
from common.schemas.sap_schemas import SapProductTableSettings
from common.schemas.table_settings_schema import FlatProductTableSettings
from common.services.catalog_service import CatalogService
from common.services.config_loader import ConfigLoader
from common.services.config_validator import ConfigValidator
from common.services.module_catalog import ModuleCatalog
from common.services.namespace_import import LocalNamespaceFinder
from common.services.workspace_resolver import WorkspaceResolver


@pytest.fixture(autouse=True)
def _restore_mounts():
    LocalNamespaceFinder.reconcile(())
    yield
    LocalNamespaceFinder.reconcile(())


@pytest.fixture
def temp_config_path(tmp_path: pathlib.Path) -> pathlib.Path:
    """Fixture to provide a temporary config file path."""
    return tmp_path / "config.yaml"


def _write_yaml(path: pathlib.Path, data: Any) -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def _write_py(path: pathlib.Path, code: str) -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(code, encoding="utf-8")
    return path


_DUMMY_FND_BUILDER_CODE = """\
from typing import Any, ClassVar
from common.sdk import (
    BuildContext,
    FoundationBuilder,
    ResolvedFoundationModule,
)
from cortex.builders.sap_foundation_builder import SapDataFoundationBuilder
from cortex.schemas.sap_foundation_schemas import SapFoundationTableSettings

class DummyFoundationBuilder(FoundationBuilder):
    plugin_id: ClassVar[str | None] = "dummy_foundation"
    table_settings_schema: ClassVar[type[Any] | None] = SapFoundationTableSettings

    def build(self, node: ResolvedFoundationModule, ctx: BuildContext) -> None:
        del node, ctx

class TestSapFoundationBuilder(SapDataFoundationBuilder):
    plugin_id: ClassVar[str | None] = "sap_foundation"
"""


def _build_custom_catalog(
    base_dir: pathlib.Path,
    modules: dict[str, tuple[dict[str, Any], Any | None]],
    *,
    ns_name: str = "testns",
) -> ModuleCatalog:
    """Creates a clean temporary namespace with builders, manifests, and optional default TS."""
    ns_root = base_dir / f"_ns_{ns_name}"
    _write_py(ns_root / "builders" / "dummy_fnd.py", _DUMMY_FND_BUILDER_CODE)
    for rel_mod, (manifest_dict, default_ts) in modules.items():
        parts = rel_mod.split(".")
        if parts[0] == ns_name:
            parts = parts[1:]
        mod_dir = ns_root.joinpath(*parts)
        _write_yaml(mod_dir / "manifest.yaml", manifest_dict)
        if default_ts is not None:
            _write_yaml(mod_dir / "table_settings.default.yaml", default_ts)
    return ModuleCatalog.from_workspace_namespaces([(ns_name, ns_root)])


def test_config_validator_valid(temp_config_path: pathlib.Path, tmp_path: pathlib.Path) -> None:
    """Test ConfigValidator with a completely valid configuration."""
    cat = _build_custom_catalog(
        tmp_path,
        {
            "sap.foundations.sap": (
                {"category": "foundation", "builder": "sap_foundation"},
                {"common": [{"source": {"tableName": "dummy_table"}}]},
            ),
            "sap.products.purchasing": (
                {
                    "category": "source_aligned_product",
                    "builder": "sap_product",
                    "dependencies": {
                        "sapModule": {
                            "modulePath": "testns.sap.foundations.sap",
                            "tables": {"common": ["dummy_table"]},
                            "supportedVersions": ["ecc", "s4"],
                        }
                    },
                },
                {"common": {"dummy_table": {"enabled": True}}},
            ),
        },
    )
    valid_config = {
        "buildEnvironment": {"buildProjectId": "my-build-project"},
        "data": {
            "bigQueryLocation": "US",
            "datasets": [
                {"id": "sap_raw", "projectId": "raw-proj", "datasetId": "raw-ds"},
                {"id": "sap_foundation", "projectId": "tgt-proj", "datasetId": "tgt-ds"},
                {"id": "product_target", "projectId": "tgt-proj", "datasetId": "prod-ds"},
            ],
            "modules": {
                "foundation": [
                    {
                        "moduleId": "erp",
                        "modulePath": "testns.sap.foundations.sap",
                        "dataSourceId": "sap_raw",
                        "dataTargetId": "sap_foundation",
                        "moduleSettings": {"sapVersion": "ecc", "mandt": "100"},
                    }
                ],
                "product": [
                    {
                        "moduleId": "purchasing",
                        "modulePath": "testns.sap.products.purchasing",
                        "dependencyBindings": {"sapModule": "erp"},
                        "dataTargetId": "product_target",
                    }
                ],
            },
        },
    }
    _write_yaml(temp_config_path, valid_config)
    parsed, errors = ConfigLoader.load_and_validate(temp_config_path, module_catalog=cat)
    assert parsed is not None, f"Validation failed with errors: {errors}"
    assert not errors


def test_config_validator_indentation_error(temp_config_path: pathlib.Path) -> None:
    """Test ConfigValidator detects indentation errors (e.g. data inside buildEnvironment)."""
    bad_config = {
        "buildEnvironment": {
            "buildProjectId": "my-build-project",
            "data": {
                "bigQueryLocation": "US",
            },
        }
    }
    _write_yaml(temp_config_path, bad_config)
    parsed, errors = ConfigLoader.load_and_validate(temp_config_path)
    assert parsed is None
    assert any("incorrectly indented" in err for err in errors)
    assert any("Did you mean to place it under 'root'?" in err for err in errors)


def test_config_validator_duplicate_ids(temp_config_path: pathlib.Path) -> None:
    """Test ConfigValidator detects duplicate IDs across sources, targets, and modules."""
    config_with_duplicates = {
        "buildEnvironment": {"buildProjectId": "my-build-project"},
        "data": {
            "bigQueryLocation": "US",
            "datasets": [
                {"id": "duplicate_id", "projectId": "raw-proj", "datasetId": "raw-ds"},
                {"id": "duplicate_id", "projectId": "tgt-proj", "datasetId": "tgt-ds"},
            ],
            "modules": {
                "foundation": [
                    {
                        "moduleId": "duplicate_id",
                        "modulePath": "cortex.sap.foundations.sap",
                        "dataSourceId": "duplicate_id",
                        "dataTargetId": "duplicate_id",
                        "moduleSettings": {"sapVersion": "ecc", "mandt": "100"},
                    }
                ]
            },
        },
    }
    _write_yaml(temp_config_path, config_with_duplicates)
    parsed, errors = ConfigLoader.load_and_validate(temp_config_path)
    assert parsed is None
    assert any("Duplicate ID 'duplicate_id'" in err for err in errors)


def test_config_validator_referential_integrity(temp_config_path: pathlib.Path) -> None:
    """Test ConfigValidator detects unknown references with spelling suggestions."""
    config_with_bad_refs = {
        "buildEnvironment": {"buildProjectId": "my-build-project"},
        "data": {
            "bigQueryLocation": "US",
            "datasets": [
                {"id": "sap_raw_correct", "projectId": "raw-proj", "datasetId": "raw-ds"},
                {"id": "sap_foundation_correct", "projectId": "tgt-proj", "datasetId": "tgt-ds"},
            ],
            "modules": {
                "foundation": [
                    {
                        "moduleId": "erp",
                        "modulePath": "cortex.sap.foundations.sap",
                        "dataSourceId": "sap_raw_typo",
                        "dataTargetId": "sap_foundation_correct",
                        "moduleSettings": {"sapVersion": "ecc", "mandt": "100"},
                    }
                ]
            },
        },
    }
    _write_yaml(temp_config_path, config_with_bad_refs)
    parsed, errors = ConfigLoader.load_and_validate(temp_config_path)
    assert parsed is None
    assert any("references unknown dataSourceId 'sap_raw_typo'" in err for err in errors)
    assert any("Did you mean one of these" in err for err in errors)
    assert any("sap_raw_correct" in err for err in errors)


def test_config_validator_nonexistent_explicit_table_settings(
    temp_config_path: pathlib.Path,
    tmp_path: pathlib.Path,
) -> None:
    """Test ConfigValidator detects missing explicit table settings files."""
    non_existent_settings_file = tmp_path / "non_existent_table_settings.yaml"
    config_with_missing_settings = {
        "buildEnvironment": {"buildProjectId": "my-build-project"},
        "data": {
            "bigQueryLocation": "US",
            "datasets": [
                {"id": "sap_raw", "projectId": "raw-proj", "datasetId": "raw-ds"},
                {"id": "sap_foundation", "projectId": "tgt-proj", "datasetId": "tgt-ds"},
            ],
            "modules": {
                "foundation": [
                    {
                        "moduleId": "erp",
                        "modulePath": "cortex.sap.foundations.sap",
                        "dataSourceId": "sap_raw",
                        "dataTargetId": "sap_foundation",
                        "moduleSettings": {"sapVersion": "ecc", "mandt": "100"},
                        "tableSettings": str(non_existent_settings_file),
                    }
                ]
            },
        },
    }
    _write_yaml(temp_config_path, config_with_missing_settings)
    parsed, errors = ConfigLoader.load_and_validate(temp_config_path)
    assert parsed is None
    assert any("specifies a tableSettings file" in err for err in errors)
    assert any("does not exist" in err for err in errors)


def test_config_validator_valid_explicit_table_settings(
    temp_config_path: pathlib.Path,
    tmp_path: pathlib.Path,
) -> None:
    """Test ConfigValidator successfully validates an existing explicit table settings file."""
    valid_settings_file = tmp_path / "valid_table_settings.yaml"
    _write_yaml(valid_settings_file, {"common": []})
    config_with_valid_settings = {
        "buildEnvironment": {"buildProjectId": "my-build-project"},
        "data": {
            "bigQueryLocation": "US",
            "datasets": [
                {"id": "sap_raw", "projectId": "raw-proj", "datasetId": "raw-ds"},
                {"id": "sap_foundation", "projectId": "tgt-proj", "datasetId": "tgt-ds"},
            ],
            "modules": {
                "foundation": [
                    {
                        "moduleId": "erp",
                        "modulePath": "cortex.sap.foundations.sap",
                        "dataSourceId": "sap_raw",
                        "dataTargetId": "sap_foundation",
                        "moduleSettings": {"sapVersion": "ecc", "mandt": "100"},
                        "tableSettings": str(valid_settings_file),
                    }
                ]
            },
        },
    }
    _write_yaml(temp_config_path, config_with_valid_settings)
    parsed, errors = ConfigLoader.load_and_validate(temp_config_path)
    assert parsed is not None
    assert not errors


def test_config_validator_relative_table_settings(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test ConfigValidator resolves relative table settings against config file directory."""
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    config_path = config_dir / "config.yaml"
    _write_yaml(config_dir / "my_table_settings.yaml", {"common": []})

    config_with_relative_settings = {
        "buildEnvironment": {"buildProjectId": "my-build-project"},
        "data": {
            "bigQueryLocation": "US",
            "datasets": [
                {"id": "sap_raw", "projectId": "raw-proj", "datasetId": "raw-ds"},
                {"id": "sap_foundation", "projectId": "tgt-proj", "datasetId": "tgt-ds"},
            ],
            "modules": {
                "foundation": [
                    {
                        "moduleId": "erp",
                        "modulePath": "cortex.sap.foundations.sap",
                        "dataSourceId": "sap_raw",
                        "dataTargetId": "sap_foundation",
                        "moduleSettings": {"sapVersion": "ecc", "mandt": "100"},
                        "tableSettings": "my_table_settings.yaml",
                    }
                ]
            },
        },
    }
    _write_yaml(config_path, config_with_relative_settings)
    monkeypatch.chdir(tmp_path)
    parsed, errors = ConfigLoader.load_and_validate(config_path)
    assert parsed is not None
    assert not errors


def test_config_validator_invalid_yaml_table_settings(
    temp_config_path: pathlib.Path,
    tmp_path: pathlib.Path,
) -> None:
    """Test ConfigValidator catches invalid YAML in explicit table settings files."""
    invalid_settings_file = tmp_path / "invalid_table_settings.yaml"
    invalid_settings_file.write_text("invalid: [yaml: content", encoding="utf-8")

    config_with_invalid_settings = {
        "buildEnvironment": {"buildProjectId": "my-build-project"},
        "data": {
            "bigQueryLocation": "US",
            "datasets": [
                {"id": "sap_raw", "projectId": "raw-proj", "datasetId": "raw-ds"},
                {"id": "sap_foundation", "projectId": "tgt-proj", "datasetId": "tgt-ds"},
            ],
            "modules": {
                "foundation": [
                    {
                        "moduleId": "erp",
                        "modulePath": "cortex.sap.foundations.sap",
                        "dataSourceId": "sap_raw",
                        "dataTargetId": "sap_foundation",
                        "moduleSettings": {"sapVersion": "ecc", "mandt": "100"},
                        "tableSettings": str(invalid_settings_file),
                    }
                ]
            },
        },
    }
    _write_yaml(temp_config_path, config_with_invalid_settings)
    parsed, errors = ConfigLoader.load_and_validate(temp_config_path)
    assert parsed is None
    assert any("specifies a tableSettings file" in err for err in errors)
    assert any("has invalid YAML syntax" in err for err in errors)


def test_config_validator_snake_case_error(temp_config_path: pathlib.Path) -> None:
    """Test ConfigValidator rejects snake_case keys and recommends camelCase."""
    snake_case_config = {
        "build_environment": {"buildProjectId": "my-build-project"},
        "data": {
            "bigQueryLocation": "US",
            "datasets": [{"id": "sap_raw", "project_id": "raw-proj", "datasetId": "raw-ds"}],
        },
    }
    _write_yaml(temp_config_path, snake_case_config)
    parsed, errors = ConfigLoader.load_and_validate(temp_config_path)
    assert parsed is None
    assert any(
        "Invalid key casing: 'build_environment' under 'root'. "
        "Please use camelCase format: 'buildEnvironment'." in err
        for err in errors
    )
    assert any(
        "Invalid key casing: 'project_id' under 'data -> datasets[0]'. "
        "Please use camelCase format: 'projectId'." in err
        for err in errors
    )


def test_config_validator_missing_required_fields(temp_config_path: pathlib.Path) -> None:
    """Test ConfigValidator detects missing required fields at various levels."""
    incomplete_config = {
        "buildEnvironment": {"buildProjectId": "my-build-project"},
        "data": {
            "datasets": [{"id": "sap_raw", "datasetId": "raw-ds"}],
        },
    }
    _write_yaml(temp_config_path, incomplete_config)
    parsed, errors = ConfigLoader.load_and_validate(temp_config_path)
    assert parsed is None
    assert any("Missing required field 'bigQueryLocation' under 'data'." in err for err in errors)
    assert any("Missing required field 'modules' under 'data'." in err for err in errors)
    assert any(
        "Missing required field 'projectId' under 'data -> datasets[0]'." in err for err in errors
    )


def test_config_validator_multiple_sources_targets_modules(
    temp_config_path: pathlib.Path,
    tmp_path: pathlib.Path,
) -> None:
    """Test ConfigValidator with complex multi-foundation and multi-product configurations."""
    cat = _build_custom_catalog(
        tmp_path,
        {
            "sap.foundations.sap": (
                {"category": "foundation", "builder": "sap_foundation"},
                {"common": [{"source": {"tableName": "dummy_table"}}]},
            ),
            "generic.foundations.dummy": (
                {"category": "foundation", "builder": "dummy_foundation"},
                {"common": [{"source": {"tableName": "dummy_table"}}]},
            ),
            "sap.products.purchasing": (
                {
                    "category": "source_aligned_product",
                    "builder": "sap_product",
                    "dependencies": {
                        "sapModule": {
                            "modulePath": "testns.sap.foundations.sap",
                            "tables": {"common": ["dummy_table"]},
                            "supportedVersions": ["ecc", "s4"],
                        }
                    },
                },
                {"common": {"dummy_table": {"enabled": True}}},
            ),
            "generic.products.roi": (
                {
                    "category": "source_aligned_product",
                    "builder": "flat_product",
                    "dependencies": {
                        "marketingModule": {
                            "modulePath": "testns.generic.foundations.dummy",
                            "tables": ["dummy_table"],
                        }
                    },
                },
                {"dummy_table": {"enabled": True}},
            ),
            "generic.products.dashboard": (
                {
                    "category": "consumption_product",
                    "builder": "flat_product",
                    "dependencies": {
                        "purchasingModule": {"modulePath": "testns.sap.products.purchasing"},
                        "roiModule": {"modulePath": "testns.generic.products.roi"},
                    },
                },
                {"dashboard_view": {"enabled": True}},
            ),
        },
    )

    complex_config = {
        "buildEnvironment": {"buildProjectId": "my-build-project"},
        "data": {
            "bigQueryLocation": "US",
            "datasets": [
                {"id": "sap_raw", "projectId": "raw-proj-1", "datasetId": "raw-ds-1"},
                {"id": "marketing_raw", "projectId": "raw-proj-2", "datasetId": "raw-ds-2"},
                {"id": "sap_foundation", "projectId": "tgt-proj", "datasetId": "fnd-ds-1"},
                {"id": "marketing_foundation", "projectId": "tgt-proj", "datasetId": "fnd-ds-2"},
                {"id": "product_target", "projectId": "tgt-proj", "datasetId": "prod-ds"},
            ],
            "modules": {
                "foundation": [
                    {
                        "moduleId": "erp",
                        "modulePath": "testns.sap.foundations.sap",
                        "dataSourceId": "sap_raw",
                        "dataTargetId": "sap_foundation",
                        "moduleSettings": {"sapVersion": "s4", "mandt": "100"},
                    },
                    {
                        "moduleId": "ads",
                        "modulePath": "testns.generic.foundations.dummy",
                        "dataSourceId": "marketing_raw",
                        "dataTargetId": "marketing_foundation",
                    },
                ],
                "product": [
                    {
                        "moduleId": "sap_purchasing",
                        "modulePath": "testns.sap.products.purchasing",
                        "dependencyBindings": {"sapModule": "erp"},
                        "dataTargetId": "product_target",
                    },
                    {
                        "moduleId": "marketing_roi",
                        "modulePath": "testns.generic.products.roi",
                        "dependencyBindings": {"marketingModule": "ads"},
                        "dataTargetId": "product_target",
                    },
                    {
                        "moduleId": "consolidated_dashboard",
                        "modulePath": "testns.generic.products.dashboard",
                        "dependencyBindings": {
                            "purchasingModule": "sap_purchasing",
                            "roiModule": "marketing_roi",
                        },
                        "dataTargetId": "product_target",
                    },
                ],
            },
        },
    }
    _write_yaml(temp_config_path, complex_config)
    parsed, errors = ConfigLoader.load_and_validate(temp_config_path, module_catalog=cat)
    assert parsed is not None, f"Validation failed with errors: {errors}"
    assert not errors


def test_config_validator_multiple_sources_targets_modules_structural_errors(
    temp_config_path: pathlib.Path,
) -> None:
    """Test ConfigValidator with multiple structural errors across multiple components."""
    complex_error_config = {
        "buildEnvironment": {"buildProjectId": "my-build-project"},
        "data": {
            "bigQueryLocation": "US",
            "datasets": [
                {"id": "raw_1", "projectId": "raw-proj-1", "datasetId": "raw-ds-1"},
                {"id": "sap_foundation", "projectId": "tgt-proj", "datasetId": "fnd-ds-1"},
                {"id": "marketing_foundation", "projectId": "tgt-proj"},
                {"id": "product_target", "projectId": "tgt-proj", "datasetId": "prod-ds"},
            ],
            "modules": {
                "foundation": [
                    {
                        "moduleId": "erp",
                        "modulePath": "cortex.sap.foundations.sap",
                        "dataSourceId": "raw_1",
                        "dataTargetId": "sap_foundation",
                        "moduleSettings": {"sapVersion": "s4", "mandt": "100"},
                    },
                    {
                        "moduleId": "ads",
                        "modulePath": "cortex.sfdc.foundations.sfdc",
                        "dataSourceId": "raw_1",
                        "dataTargetId": "sap_foundation",
                        "buildProjectId": "misplaced-id",
                    },
                ],
            },
        },
    }
    _write_yaml(temp_config_path, complex_error_config)
    parsed, errors = ConfigLoader.load_and_validate(temp_config_path)
    assert parsed is None
    assert any(
        "Missing required field 'datasetId' under 'data -> datasets[2]'." in err for err in errors
    )
    assert any(
        "Unexpected field 'buildProjectId'" in err and "data -> modules -> foundation" in err
        for err in errors
    )


def test_config_validator_multiple_sources_targets_modules_business_rule_errors(
    temp_config_path: pathlib.Path,
    tmp_path: pathlib.Path,
) -> None:
    """Test ConfigValidator with multiple business rule errors across multiple components."""
    cat = _build_custom_catalog(
        tmp_path,
        {
            "sap.foundations.sap": (
                {"category": "foundation", "builder": "sap_foundation"},
                {"common": []},
            ),
            "generic.foundations.dummy": (
                {"category": "foundation", "builder": "dummy_foundation"},
                {"common": []},
            ),
            "sap.products.purchasing": (
                {"category": "source_aligned_product", "builder": "sap_product"},
                {"common": {}},
            ),
        },
    )
    complex_error_config = {
        "buildEnvironment": {"buildProjectId": "my-build-project"},
        "data": {
            "bigQueryLocation": "US",
            "datasets": [
                {"id": "erp", "projectId": "raw-proj-1", "datasetId": "raw-ds-1"},
                {"id": "marketing_raw", "projectId": "raw-proj-2", "datasetId": "raw-ds-2"},
                {"id": "sap_foundation", "projectId": "tgt-proj", "datasetId": "fnd-ds-1"},
                {"id": "marketing_foundation", "projectId": "tgt-proj", "datasetId": "fnd-ds-2"},
                {"id": "product_target", "projectId": "tgt-proj", "datasetId": "prod-ds"},
            ],
            "modules": {
                "foundation": [
                    {
                        "moduleId": "erp",
                        "modulePath": "testns.sap.foundations.sap",
                        "dataSourceId": "erp",
                        "dataTargetId": "sap_foundation",
                        "moduleSettings": {"sapVersion": "s4", "mandt": "100"},
                    },
                    {
                        "moduleId": "ads",
                        "modulePath": "testns.generic.foundations.dummy",
                        "dataSourceId": "marketing_raw",
                        "dataTargetId": "marketing_foundation",
                    },
                ],
                "product": [
                    {
                        "moduleId": "sap_purchasing",
                        "modulePath": "testns.sap.products.purchasing",
                        "dependencyBindings": {"sapModule": "erp"},
                        "dataTargetId": "product_target_typo",
                    }
                ],
            },
        },
    }
    _write_yaml(temp_config_path, complex_error_config)
    parsed, errors = ConfigLoader.load_and_validate(temp_config_path, module_catalog=cat)
    assert parsed is None
    assert any("Duplicate ID 'erp' found across the configuration" in err for err in errors)
    assert any(
        "Product module 'sap_purchasing' references unknown "
        "dataTargetId 'product_target_typo'." in err
        for err in errors
    )


def test_config_validator_build_environment_timeout_valid(temp_config_path: pathlib.Path) -> None:
    """Test ConfigValidator accepts timeout field with integer value."""
    valid_config = {
        "buildEnvironment": {"buildProjectId": "my-build-project", "timeout": 120},
        "data": {
            "bigQueryLocation": "US",
            "datasets": [
                {"id": "sap_raw", "projectId": "raw-proj", "datasetId": "raw-ds"},
                {"id": "sap_foundation", "projectId": "tgt-proj", "datasetId": "tgt-ds"},
            ],
            "modules": {
                "foundation": [
                    {
                        "moduleId": "erp",
                        "modulePath": "cortex.sap.foundations.sap",
                        "dataSourceId": "sap_raw",
                        "dataTargetId": "sap_foundation",
                        "moduleSettings": {"sapVersion": "ecc", "mandt": "100"},
                    }
                ]
            },
        },
    }
    _write_yaml(temp_config_path, valid_config)
    parsed, errors = ConfigLoader.load_and_validate(temp_config_path)
    assert parsed is not None
    assert not errors


def test_config_validator_build_environment_timeout_invalid_type(
    temp_config_path: pathlib.Path,
) -> None:
    """Test ConfigValidator rejects timeout field if it is not an integer."""
    invalid_config = {
        "buildEnvironment": {"buildProjectId": "my-build-project", "timeout": "not-an-integer"},
        "data": {
            "bigQueryLocation": "US",
            "datasets": [
                {"id": "sap_raw", "projectId": "raw-proj", "datasetId": "raw-ds"},
                {"id": "sap_foundation", "projectId": "tgt-proj", "datasetId": "tgt-ds"},
            ],
            "modules": {
                "foundation": [
                    {
                        "moduleId": "erp",
                        "modulePath": "cortex.sap.foundations.sap",
                        "dataSourceId": "sap_raw",
                        "dataTargetId": "sap_foundation",
                        "moduleSettings": {"sapVersion": "ecc", "mandt": "100"},
                    }
                ]
            },
        },
    }
    _write_yaml(temp_config_path, invalid_config)
    parsed, errors = ConfigLoader.load_and_validate(temp_config_path)
    assert parsed is None
    assert any("Input should be a valid integer" in err for err in errors)


def test_config_validator_nonexistent_dependency(
    temp_config_path: pathlib.Path,
    tmp_path: pathlib.Path,
) -> None:
    """Test ConfigValidator detects dependencies mapping to non-existent module IDs."""
    cat = _build_custom_catalog(
        tmp_path,
        {
            "sap.foundations.sap": (
                {"category": "foundation", "builder": "sap_foundation"},
                {"common": []},
            ),
            "sap.products.purchasing": (
                {"category": "source_aligned_product", "builder": "sap_product"},
                {"common": {}},
            ),
        },
    )
    invalid_config = {
        "buildEnvironment": {"buildProjectId": "my-build-project"},
        "data": {
            "bigQueryLocation": "US",
            "datasets": [
                {"id": "sap_raw", "projectId": "raw-proj", "datasetId": "raw-ds"},
                {"id": "sap_foundation", "projectId": "tgt-proj", "datasetId": "tgt-ds"},
                {"id": "product_target", "projectId": "tgt-proj", "datasetId": "prod-ds"},
            ],
            "modules": {
                "foundation": [
                    {
                        "moduleId": "erp",
                        "modulePath": "testns.sap.foundations.sap",
                        "dataSourceId": "sap_raw",
                        "dataTargetId": "sap_foundation",
                        "moduleSettings": {"sapVersion": "ecc", "mandt": "100"},
                    }
                ],
                "product": [
                    {
                        "moduleId": "purchasing",
                        "modulePath": "testns.sap.products.purchasing",
                        "dependencyBindings": {"sapModule": "nonexistent_module_id"},
                        "dataTargetId": "product_target",
                    }
                ],
            },
        },
    }
    _write_yaml(temp_config_path, invalid_config)
    parsed, errors = ConfigLoader.load_and_validate(temp_config_path, module_catalog=cat)
    assert parsed is None
    assert any(
        "Product module 'purchasing' dependencyBindings key 'sapModule' maps to unknown module ID "
        "'nonexistent_module_id'" in err
        for err in errors
    )


def test_config_validator_disabled_dependency(
    temp_config_path: pathlib.Path,
    tmp_path: pathlib.Path,
) -> None:
    """Test ConfigValidator detects dependencies mapping to disabled module IDs."""
    cat = _build_custom_catalog(
        tmp_path,
        {
            "sap.foundations.sap": (
                {"category": "foundation", "builder": "sap_foundation"},
                {"common": []},
            ),
            "sap.products.purchasing": (
                {"category": "source_aligned_product", "builder": "sap_product"},
                {"common": {}},
            ),
        },
    )
    invalid_config = {
        "buildEnvironment": {"buildProjectId": "my-build-project"},
        "data": {
            "bigQueryLocation": "US",
            "datasets": [
                {"id": "sap_raw", "projectId": "raw-proj", "datasetId": "raw-ds"},
                {"id": "sap_foundation", "projectId": "tgt-proj", "datasetId": "tgt-ds"},
                {"id": "product_target", "projectId": "tgt-proj", "datasetId": "prod-ds"},
            ],
            "modules": {
                "foundation": [
                    {
                        "moduleId": "erp",
                        "enabled": False,
                        "modulePath": "testns.sap.foundations.sap",
                        "dataSourceId": "sap_raw",
                        "dataTargetId": "sap_foundation",
                        "moduleSettings": {"sapVersion": "ecc", "mandt": "100"},
                    }
                ],
                "product": [
                    {
                        "moduleId": "purchasing",
                        "modulePath": "testns.sap.products.purchasing",
                        "dependencyBindings": {"sapModule": "erp"},
                        "dataTargetId": "product_target",
                    }
                ],
            },
        },
    }
    _write_yaml(temp_config_path, invalid_config)
    parsed, errors = ConfigLoader.load_and_validate(temp_config_path, module_catalog=cat)
    assert parsed is None
    assert any(
        "Product module 'purchasing' dependencyBindings key 'sapModule' maps to module 'erp' "
        "which is disabled" in err
        for err in errors
    )


def test_config_validator_circular_dependency(
    temp_config_path: pathlib.Path,
    tmp_path: pathlib.Path,
) -> None:
    """Test ConfigValidator detects circular dependencies between enabled modules."""
    cat = _build_custom_catalog(
        tmp_path,
        {
            "generic.products.dummy": (
                {"category": "consumption_product", "builder": "flat_product"},
                {},
            ),
        },
    )
    circular_config = {
        "buildEnvironment": {"buildProjectId": "my-build-project"},
        "data": {
            "bigQueryLocation": "US",
            "datasets": [
                {"id": "product_target", "projectId": "tgt-proj", "datasetId": "prod-ds"},
            ],
            "modules": {
                "product": [
                    {
                        "moduleId": "module_a",
                        "modulePath": "testns.generic.products.dummy",
                        "dependencyBindings": {"dep_b": "module_b"},
                        "dataTargetId": "product_target",
                    },
                    {
                        "moduleId": "module_b",
                        "modulePath": "testns.generic.products.dummy",
                        "dependencyBindings": {"dep_c": "module_c"},
                        "dataTargetId": "product_target",
                    },
                    {
                        "moduleId": "module_c",
                        "modulePath": "testns.generic.products.dummy",
                        "dependencyBindings": {"dep_a": "module_a"},
                        "dataTargetId": "product_target",
                    },
                ],
            },
        },
    }
    _write_yaml(temp_config_path, circular_config)
    parsed, errors = ConfigLoader.load_and_validate(temp_config_path, module_catalog=cat)
    assert parsed is None
    assert any("Circular dependency detected in module configuration" in err for err in errors)


def test_validate_external_catalog_dependency_valid(
    temp_config_path: pathlib.Path,
    tmp_path: pathlib.Path,
) -> None:
    """Verify passing validation when product depends on existing catalog schema and tables."""
    cat = _build_custom_catalog(
        tmp_path,
        {
            "sap.products.my_prod_type": (
                {
                    "category": "source_aligned_product",
                    "builder": "flat_product",
                    "dependencies": {
                        "extShare": {
                            "modulePath": "sap_bdc.schema_1",
                            "tables": ["table_a", "table_b"],
                        }
                    },
                },
                {},
            ),
        },
    )
    config_dict = {
        "buildEnvironment": {"buildProjectId": "my-build-project"},
        "data": {
            "bigQueryLocation": "US",
            "datasets": [
                {"id": "prod_tgt", "projectId": "tgt-proj", "datasetId": "prod-ds"},
            ],
            "modules": {
                "catalogs": [
                    {
                        "id": "my_catalog",
                        "type": "lakehouse_delta_share",
                        "bindsNamespaces": ["sap_bdc"],
                        "connectionSettings": {
                            "catalogId": "my_catalog_phys",
                            "projectId": "cat_proj",
                            "location": "US",
                            "shares": [{"shareId": "share_1"}],
                        },
                    }
                ],
                "product": [
                    {
                        "moduleId": "my_prod",
                        "modulePath": "testns.sap.products.my_prod_type",
                        "dataTargetId": "prod_tgt",
                        "dependencyBindings": {"extShare": "my_catalog.share_1.schema_1"},
                    }
                ],
            },
        },
    }
    _write_yaml(temp_config_path, config_dict)

    mock_cat_svc = MagicMock(spec=CatalogService)
    mock_cat_svc.has_schema.return_value = True
    mock_cat_svc.get_tables_for_module.return_value = {"table_a", "table_b"}

    parsed, errors = ConfigLoader.load_and_validate(
        temp_config_path,
        module_catalog=cat,
        catalog_service=mock_cat_svc,
    )
    assert parsed is not None, f"Errors: {errors}"
    assert not errors


def test_validate_external_catalog_dependency_missing_table(
    temp_config_path: pathlib.Path,
    tmp_path: pathlib.Path,
) -> None:
    """Verify validation failure when a manifest requires a table not present in catalog."""
    cat = _build_custom_catalog(
        tmp_path,
        {
            "sap.products.my_prod_type": (
                {
                    "category": "source_aligned_product",
                    "builder": "flat_product",
                    "dependencies": {
                        "extShare": {
                            "modulePath": "sap_bdc.schema_1",
                            "tables": ["table_a", "table_b"],
                        }
                    },
                },
                {},
            ),
        },
    )
    config_dict = {
        "buildEnvironment": {"buildProjectId": "my-build-project"},
        "data": {
            "bigQueryLocation": "US",
            "datasets": [
                {"id": "prod_tgt", "projectId": "tgt-proj", "datasetId": "prod-ds"},
            ],
            "modules": {
                "catalogs": [
                    {
                        "id": "my_catalog",
                        "type": "lakehouse_delta_share",
                        "bindsNamespaces": ["sap_bdc"],
                        "connectionSettings": {
                            "catalogId": "my_catalog_phys",
                            "projectId": "cat_proj",
                            "location": "US",
                            "shares": [{"shareId": "share_1"}],
                        },
                    }
                ],
                "product": [
                    {
                        "moduleId": "my_prod",
                        "modulePath": "testns.sap.products.my_prod_type",
                        "dataTargetId": "prod_tgt",
                        "dependencyBindings": {"extShare": "my_catalog.share_1.schema_1"},
                    }
                ],
            },
        },
    }
    _write_yaml(temp_config_path, config_dict)

    mock_cat_svc = MagicMock(spec=CatalogService)
    mock_cat_svc.has_schema.return_value = True
    mock_cat_svc.get_tables_for_module.return_value = {"table_a"}

    parsed, errors = ConfigLoader.load_and_validate(
        temp_config_path,
        module_catalog=cat,
        catalog_service=mock_cat_svc,
    )
    assert parsed is None
    assert any(
        "requires table 'table_b'" in err and "was not found in the external catalog share" in err
        for err in errors
    )


def test_validate_standard_dependency_missing_table(
    temp_config_path: pathlib.Path,
    tmp_path: pathlib.Path,
) -> None:
    """Verify validation failure when a manifest requires a table missing in standard dependency."""
    table_settings_file = tmp_path / "ts.yaml"
    _write_yaml(
        table_settings_file,
        {"common": [{"source": {"tableName": "table_a"}, "target": {}}]},
    )

    cat = _build_custom_catalog(
        tmp_path,
        {
            "generic.foundations.dummy": (
                {"category": "foundation", "builder": "dummy_foundation"},
                {"common": []},
            ),
            "sap.products.my_prod_type": (
                {
                    "category": "source_aligned_product",
                    "builder": "flat_product",
                    "dependencies": {
                        "fndDep": {
                            "modulePath": "testns.generic.foundations.dummy",
                            "tables": ["table_a", "table_missing"],
                        }
                    },
                },
                {},
            ),
        },
    )
    config_dict = {
        "buildEnvironment": {"buildProjectId": "my-build-project"},
        "data": {
            "bigQueryLocation": "US",
            "datasets": [
                {"id": "sap_raw", "projectId": "raw-proj", "datasetId": "raw-ds"},
                {"id": "fnd_tgt", "projectId": "tgt-proj", "datasetId": "fnd-ds"},
                {"id": "prod_tgt", "projectId": "tgt-proj", "datasetId": "prod-ds"},
            ],
            "modules": {
                "foundation": [
                    {
                        "moduleId": "fnd_mod",
                        "modulePath": "testns.generic.foundations.dummy",
                        "dataSourceId": "sap_raw",
                        "dataTargetId": "fnd_tgt",
                        "tableSettings": str(table_settings_file),
                    }
                ],
                "product": [
                    {
                        "moduleId": "my_prod",
                        "modulePath": "testns.sap.products.my_prod_type",
                        "dataTargetId": "prod_tgt",
                        "dependencyBindings": {"fndDep": "fnd_mod"},
                    }
                ],
            },
        },
    }
    _write_yaml(temp_config_path, config_dict)
    parsed, errors = ConfigLoader.load_and_validate(temp_config_path, module_catalog=cat)
    assert parsed is None
    assert any(
        "requires table 'table_missing'" in err and "missing or disabled" in err for err in errors
    )


def test_validate_external_catalog_dependency_type_valid(
    temp_config_path: pathlib.Path,
    tmp_path: pathlib.Path,
) -> None:
    """Verify validation passes when catalog bindsNamespaces matches expected dependency path."""
    cat = _build_custom_catalog(
        tmp_path,
        {
            "sap.products.my_prod_type": (
                {
                    "category": "source_aligned_product",
                    "builder": "flat_product",
                    "dependencies": {
                        "extShare": {
                            "modulePath": "sap.bdc.sales",
                            "tables": ["table_a"],
                        }
                    },
                },
                {},
            ),
        },
    )
    config_dict = {
        "buildEnvironment": {"buildProjectId": "my-build-project"},
        "data": {
            "bigQueryLocation": "US",
            "datasets": [
                {"id": "prod_tgt", "projectId": "tgt-proj", "datasetId": "prod-ds"},
            ],
            "modules": {
                "catalogs": [
                    {
                        "id": "my_catalog",
                        "type": "lakehouse_delta_share",
                        "bindsNamespaces": ["sap.bdc.sales"],
                        "connectionSettings": {
                            "catalogId": "my_catalog_phys",
                            "projectId": "cat_proj",
                            "location": "US",
                            "shares": [{"shareId": "share_1"}],
                        },
                    }
                ],
                "product": [
                    {
                        "moduleId": "my_prod",
                        "modulePath": "testns.sap.products.my_prod_type",
                        "dataTargetId": "prod_tgt",
                        "dependencyBindings": {"extShare": "my_catalog.share_1.sales"},
                    }
                ],
            },
        },
    }
    _write_yaml(temp_config_path, config_dict)
    mock_cat_svc = MagicMock(spec=CatalogService)
    mock_cat_svc.has_schema.return_value = True
    mock_cat_svc.get_tables_for_module.return_value = {"table_a"}

    parsed, errors = ConfigLoader.load_and_validate(
        temp_config_path,
        module_catalog=cat,
        catalog_service=mock_cat_svc,
    )
    assert parsed is not None
    assert not errors


def test_validate_external_catalog_dependency_type_invalid(
    temp_config_path: pathlib.Path,
    tmp_path: pathlib.Path,
) -> None:
    """Verify validation fails when catalog bindsNamespaces does not match expected path."""
    cat = _build_custom_catalog(
        tmp_path,
        {
            "sap.products.my_prod_type": (
                {
                    "category": "source_aligned_product",
                    "builder": "flat_product",
                    "dependencies": {
                        "extShare": {
                            "modulePath": "sap.bdc.marketing",
                            "tables": ["table_a"],
                        }
                    },
                },
                {},
            ),
        },
    )
    config_dict = {
        "buildEnvironment": {"buildProjectId": "my-build-project"},
        "data": {
            "bigQueryLocation": "US",
            "datasets": [
                {"id": "prod_tgt", "projectId": "tgt-proj", "datasetId": "prod-ds"},
            ],
            "modules": {
                "catalogs": [
                    {
                        "id": "my_catalog",
                        "type": "lakehouse_delta_share",
                        "bindsNamespaces": ["sap.bdc.sales"],
                        "connectionSettings": {
                            "catalogId": "my_catalog_phys",
                            "projectId": "cat_proj",
                            "location": "US",
                            "shares": [{"shareId": "share_1"}],
                        },
                    }
                ],
                "product": [
                    {
                        "moduleId": "my_prod",
                        "modulePath": "testns.sap.products.my_prod_type",
                        "dataTargetId": "prod_tgt",
                        "dependencyBindings": {"extShare": "my_catalog.share_1.sales"},
                    }
                ],
            },
        },
    }
    _write_yaml(temp_config_path, config_dict)
    parsed, errors = ConfigLoader.load_and_validate(temp_config_path, module_catalog=cat)
    assert parsed is None
    assert any(
        "expects dependency 'extShare' to be of type 'sap.bdc.marketing'" in err
        and "is configured to provide types: ['sap.bdc.sales']" in err
        for err in errors
    )


def test_validate_sap_dependency_with_generic_foundation(
    temp_config_path: pathlib.Path,
    tmp_path: pathlib.Path,
) -> None:
    """Verify validation fails when a product expects SAP variant but foundation has no variant."""
    cat = _build_custom_catalog(
        tmp_path,
        {
            "sap.foundations.sap": (
                {"category": "foundation", "builder": "sap_foundation"},
                {"common": []},
            ),
            "generic.foundations.some_found": (
                {"category": "foundation", "builder": "dummy_foundation"},
                {"common": [{"source": {"tableName": "table_a"}}]},
            ),
            "sap.products.my_prod_type": (
                {
                    "category": "source_aligned_product",
                    "builder": "sap_product",
                    "dependencies": {
                        "sapFound": {
                            "modulePath": "testns.sap.foundations.sap",
                            "supportedVersions": ["ecc", "s4"],
                            "tables": {"ecc": ["table_a"], "s4": ["table_a"]},
                        }
                    },
                },
                {"common": {}},
            ),
        },
    )
    config_dict = {
        "buildEnvironment": {"buildProjectId": "my-build-project"},
        "data": {
            "bigQueryLocation": "US",
            "datasets": [
                {"id": "sap_raw", "projectId": "raw-proj", "datasetId": "raw-ds"},
                {"id": "prod_tgt", "projectId": "tgt-proj", "datasetId": "prod-ds"},
            ],
            "modules": {
                "foundation": [
                    {
                        "moduleId": "my_generic_found",
                        "modulePath": "testns.generic.foundations.some_found",
                        "dataSourceId": "sap_raw",
                        "dataTargetId": "prod_tgt",
                    }
                ],
                "product": [
                    {
                        "moduleId": "my_prod",
                        "modulePath": "testns.sap.products.my_prod_type",
                        "dataTargetId": "prod_tgt",
                        "dependencyBindings": {"sapFound": "my_generic_found"},
                    }
                ],
            },
        },
    }
    _write_yaml(temp_config_path, config_dict)
    parsed, errors = ConfigLoader.load_and_validate(temp_config_path, module_catalog=cat)
    assert parsed is None
    assert any("expects an upstream module providing a 'sap' variant" in err for err in errors)


def test_validate_sap_dependency_version_mismatch(
    temp_config_path: pathlib.Path,
    tmp_path: pathlib.Path,
) -> None:
    """Verify validation fails when a product expects SAP S4 but the foundation is ECC."""
    cat = _build_custom_catalog(
        tmp_path,
        {
            "sap.foundations.sap": (
                {"category": "foundation", "builder": "sap_foundation"},
                {"common": [{"source": {"tableName": "table_a"}}]},
            ),
            "sap.products.my_prod_type": (
                {
                    "category": "source_aligned_product",
                    "builder": "sap_product",
                    "dependencies": {
                        "sapFound": {
                            "modulePath": "testns.sap.foundations.sap",
                            "supportedVersions": ["s4"],
                            "tables": {"s4": ["table_a"]},
                        }
                    },
                },
                {"common": {}},
            ),
        },
    )
    config_dict = {
        "buildEnvironment": {"buildProjectId": "my-build-project"},
        "data": {
            "bigQueryLocation": "US",
            "datasets": [
                {"id": "sap_raw", "projectId": "raw-proj", "datasetId": "raw-ds"},
                {"id": "prod_tgt", "projectId": "tgt-proj", "datasetId": "prod-ds"},
            ],
            "modules": {
                "foundation": [
                    {
                        "moduleId": "my_sap_found",
                        "modulePath": "testns.sap.foundations.sap",
                        "dataSourceId": "sap_raw",
                        "dataTargetId": "prod_tgt",
                        "moduleSettings": {"sapVersion": "ecc", "mandt": "100"},
                    }
                ],
                "product": [
                    {
                        "moduleId": "my_prod",
                        "modulePath": "testns.sap.products.my_prod_type",
                        "dataTargetId": "prod_tgt",
                        "dependencyBindings": {"sapFound": "my_sap_found"},
                    }
                ],
            },
        },
    }
    _write_yaml(temp_config_path, config_dict)
    parsed, errors = ConfigLoader.load_and_validate(temp_config_path, module_catalog=cat)
    assert parsed is None
    assert any("depends on foundation 'my_sap_found' with variant 'ecc'" in err for err in errors)


def test_config_validator_inline_table_settings_success(
    temp_config_path: pathlib.Path,
    tmp_path: pathlib.Path,
) -> None:
    cat = _build_custom_catalog(
        tmp_path,
        {
            "generic.foundations.dummy": (
                {"category": "foundation", "builder": "dummy_foundation"},
                {"common": []},
            ),
        },
    )
    config_dict = {
        "buildEnvironment": {"buildProjectId": "my-build-project"},
        "data": {
            "bigQueryLocation": "US",
            "datasets": [
                {"id": "sap_raw", "projectId": "raw-proj", "datasetId": "raw-ds"},
                {"id": "fnd_tgt", "projectId": "tgt-proj", "datasetId": "fnd-ds"},
            ],
            "modules": {
                "foundation": [
                    {
                        "moduleId": "fnd_mod",
                        "modulePath": "testns.generic.foundations.dummy",
                        "dataSourceId": "sap_raw",
                        "dataTargetId": "fnd_tgt",
                        "inlineTableSettings": {
                            "common": [
                                {
                                    "source": {"tableName": "table_a"},
                                    "target": {"tableName": "table_a"},
                                }
                            ]
                        },
                    }
                ],
            },
        },
    }
    _write_yaml(temp_config_path, config_dict)
    parsed, errors = ConfigLoader.load_and_validate(temp_config_path, module_catalog=cat)
    assert parsed is not None, f"Validation failed unexpectedly: {errors}"
    assert len(errors) == 0


def test_validate_external_catalog_dependency_with_inline_table_settings(
    temp_config_path: pathlib.Path,
    tmp_path: pathlib.Path,
) -> None:
    cat = _build_custom_catalog(
        tmp_path,
        {
            "sap.products.my_prod_type": (
                {
                    "category": "source_aligned_product",
                    "builder": "flat_product",
                    "dependencies": {
                        "extShare": {
                            "modulePath": "sap_bdc.schema_1",
                            "tables": ["table_a"],
                        }
                    },
                },
                {},
            ),
        },
    )
    config_dict = {
        "buildEnvironment": {"buildProjectId": "my-build-project"},
        "data": {
            "bigQueryLocation": "US",
            "datasets": [
                {"id": "prod_tgt", "projectId": "tgt-proj", "datasetId": "prod-ds"},
            ],
            "modules": {
                "catalogs": [
                    {
                        "id": "my_catalog",
                        "type": "lakehouse_delta_share",
                        "bindsNamespaces": ["sap_bdc"],
                        "connectionSettings": {
                            "catalogId": "my_catalog_phys",
                            "projectId": "cat_proj",
                            "location": "US",
                            "shares": [{"shareId": "share_1"}],
                        },
                        "inlineTableSettings": {
                            "tables": ["table_a"],
                        },
                    }
                ],
                "product": [
                    {
                        "moduleId": "my_prod",
                        "modulePath": "testns.sap.products.my_prod_type",
                        "dataTargetId": "prod_tgt",
                        "dependencyBindings": {"extShare": "my_catalog.share_1.schema_1"},
                    }
                ],
            },
        },
    }
    _write_yaml(temp_config_path, config_dict)
    mock_cat_svc = MagicMock(spec=CatalogService)
    parsed, errors = ConfigLoader.load_and_validate(
        temp_config_path,
        module_catalog=cat,
        catalog_service=mock_cat_svc,
    )
    assert parsed is not None, f"Validation failed unexpectedly: {errors}"
    assert not errors
    mock_cat_svc.get_tables_for_module.assert_not_called()


def test_table_settings_get_enabled_tables_flat_sectioned_and_sfdc() -> None:
    """Verify typed TableSettingsProtocol models extract enabled tables accurately."""
    sectioned = SapProductTableSettings.model_validate(
        {
            "common": {"t001": {"enabled": True}, "t002": {"enabled": False}},
            "ecc": {"bsik": {"enabled": True}},
        }
    )
    assert sectioned.get_enabled_tables() == {"t001", "bsik"}

    flat = FlatProductTableSettings.model_validate(
        {
            "sales_performance": {"materializationType": "view", "enabled": True},
            "disabled_view": {"materializationType": "view", "enabled": False},
        }
    )
    assert flat.get_enabled_tables() == {"sales_performance"}

    list_settings = SfdcFoundationTableSettings.model_validate(
        [
            {"source": {"tableName": "Account"}},
            {"source": {"tableName": "raw_contact"}, "target": {"tableName": "Contact"}},
        ]
    )
    assert list_settings.get_enabled_tables() == {"account", "raw_contact", "contact"}
    assert list_settings.get_enabled_tables(include_source_aliases=False) == {
        "account",
        "contact",
    }


def test_validate_analytics_hub_catalog_dependency_1part_id_valid(
    temp_config_path: pathlib.Path,
    tmp_path: pathlib.Path,
) -> None:
    """Verify validation succeeds with 1-part catalog ID and inline whitelisted tables."""
    cat = _build_custom_catalog(
        tmp_path,
        {
            "sap.products.my_prod_type": (
                {
                    "category": "source_aligned_product",
                    "builder": "flat_product",
                    "dependencies": {
                        "dnbAuth": {
                            "modulePath": "cortex.external.dnb",
                            "tables": ["company_profile"],
                        }
                    },
                },
                {},
            ),
        },
    )
    config_dict = {
        "buildEnvironment": {"buildProjectId": "my-build-project"},
        "data": {
            "bigQueryLocation": "US",
            "datasets": [
                {"id": "prod_tgt", "projectId": "tgt-proj", "datasetId": "prod-ds"},
            ],
            "modules": {
                "catalogs": [
                    {
                        "id": "ah_dnb_catalog",
                        "type": "analytics_hub",
                        "enabled": True,
                        "bindsNamespaces": ["cortex.external.dnb"],
                        "connectionSettings": {
                            "projectId": "dnb-proj",
                            "datasetId": "dnb_ds",
                        },
                        "inlineTableSettings": {
                            "tables": ["Company_Profile", "contact_authority"],
                        },
                    }
                ],
                "product": [
                    {
                        "moduleId": "my_prod",
                        "modulePath": "testns.sap.products.my_prod_type",
                        "dataTargetId": "prod_tgt",
                        "dependencyBindings": {"dnbAuth": "ah_dnb_catalog"},
                    }
                ],
            },
        },
    }
    _write_yaml(temp_config_path, config_dict)
    parsed, errors = ConfigLoader.load_and_validate(temp_config_path, module_catalog=cat)
    assert parsed is not None, f"Validation failed unexpectedly: {errors}"
    assert not errors


def test_validate_analytics_hub_catalog_dependency_missing_table_fails(
    temp_config_path: pathlib.Path,
    tmp_path: pathlib.Path,
) -> None:
    """Verify validation fails when product requires a table not in Analytics Hub tables."""
    cat = _build_custom_catalog(
        tmp_path,
        {
            "sap.products.my_prod_type": (
                {
                    "category": "source_aligned_product",
                    "builder": "flat_product",
                    "dependencies": {
                        "dnbAuth": {
                            "modulePath": "cortex.external.dnb",
                            "tables": ["unregistered_table"],
                        }
                    },
                },
                {},
            ),
        },
    )
    config_dict = {
        "buildEnvironment": {"buildProjectId": "my-build-project"},
        "data": {
            "bigQueryLocation": "US",
            "datasets": [
                {"id": "prod_tgt", "projectId": "tgt-proj", "datasetId": "prod-ds"},
            ],
            "modules": {
                "catalogs": [
                    {
                        "id": "ah_dnb_catalog",
                        "type": "analytics_hub",
                        "enabled": True,
                        "bindsNamespaces": ["cortex.external.dnb"],
                        "connectionSettings": {
                            "projectId": "dnb-proj",
                            "datasetId": "dnb_ds",
                        },
                        "inlineTableSettings": {
                            "tables": ["company_profile"],
                        },
                    }
                ],
                "product": [
                    {
                        "moduleId": "my_prod",
                        "modulePath": "testns.sap.products.my_prod_type",
                        "dataTargetId": "prod_tgt",
                        "dependencyBindings": {"dnbAuth": "ah_dnb_catalog"},
                    }
                ],
            },
        },
    }
    _write_yaml(temp_config_path, config_dict)
    parsed, errors = ConfigLoader.load_and_validate(temp_config_path, module_catalog=cat)
    assert parsed is None
    assert any("requires table 'unregistered_table'" in err for err in errors)


def test_validate_analytics_hub_catalog_disabled_fails(
    temp_config_path: pathlib.Path,
    tmp_path: pathlib.Path,
) -> None:
    """Verify validation fails when product binds to a disabled Analytics Hub catalog."""
    cat = _build_custom_catalog(
        tmp_path,
        {
            "sap.products.my_prod_type": (
                {
                    "category": "source_aligned_product",
                    "builder": "flat_product",
                    "dependencies": {
                        "dnbAuth": {
                            "modulePath": "cortex.external.dnb",
                            "tables": ["company_profile"],
                        }
                    },
                },
                {},
            ),
        },
    )
    config_dict = {
        "buildEnvironment": {"buildProjectId": "my-build-project"},
        "data": {
            "bigQueryLocation": "US",
            "datasets": [
                {"id": "prod_tgt", "projectId": "tgt-proj", "datasetId": "prod-ds"},
            ],
            "modules": {
                "catalogs": [
                    {
                        "id": "ah_dnb_catalog",
                        "type": "analytics_hub",
                        "enabled": False,
                        "bindsNamespaces": ["cortex.external.dnb"],
                        "connectionSettings": {
                            "projectId": "dnb-proj",
                            "datasetId": "dnb_ds",
                        },
                        "inlineTableSettings": {
                            "tables": ["company_profile"],
                        },
                    }
                ],
                "product": [
                    {
                        "moduleId": "my_prod",
                        "modulePath": "testns.sap.products.my_prod_type",
                        "dataTargetId": "prod_tgt",
                        "dependencyBindings": {"dnbAuth": "ah_dnb_catalog"},
                    }
                ],
            },
        },
    }
    _write_yaml(temp_config_path, config_dict)
    parsed, errors = ConfigLoader.load_and_validate(temp_config_path, module_catalog=cat)
    assert parsed is None
    assert any("maps to catalog 'ah_dnb_catalog' which is disabled" in err for err in errors)


def test_table_settings_get_enabled_tables_resolves_table_name_override() -> None:
    sectioned = SapProductTableSettings.model_validate(
        {
            "s4": {
                "stock_monthly_snapshots_pe": {
                    "tableName": "StockMonthlySnapshots",
                    "enabled": True,
                },
                "disabled_tbl": {
                    "tableName": "DisabledPublished",
                    "enabled": False,
                },
            }
        }
    )
    assert sectioned.get_enabled_tables() == {"stockmonthlysnapshots"}

    flat = FlatProductTableSettings.model_validate(
        {
            "sales_orders_v2": {"tableName": "SalesOrders_V2", "enabled": True},
            "plain_table": {"enabled": True},
        }
    )
    assert flat.get_enabled_tables() == {"salesorders_v2", "plain_table"}


def _setup_version_scoped_catalog(tmp_path: pathlib.Path) -> ModuleCatalog:
    return _build_custom_catalog(
        tmp_path,
        {
            "sap.foundations.sap": (
                {"category": "foundation", "builder": "sap_foundation"},
                {"common": []},
            ),
            "generic.foundations.dummy": (
                {"category": "foundation", "builder": "dummy_foundation"},
                {"common": []},
            ),
            "sap.products.general_ledger_accounts": (
                {
                    "category": "source_aligned_product",
                    "builder": "sap_product",
                    "dependencies": {
                        "sapModule": {
                            "modulePath": "testns.sap.foundations.sap",
                            "supportedVersions": ["ecc", "s4"],
                            "tables": {"common": ["ska1"]},
                        }
                    },
                },
                {"common": {}},
            ),
            "sap.products.universal_journal": (
                {
                    "category": "source_aligned_product",
                    "builder": "sap_product",
                    "dependencies": {
                        "sapModule": {
                            "modulePath": "testns.sap.foundations.sap",
                            "supportedVersions": ["s4"],
                            "tables": {"s4": ["acdoca"]},
                        }
                    },
                },
                {"common": {}},
            ),
            "sap.products.general_ledger_items": (
                {
                    "category": "source_aligned_product",
                    "builder": "sap_product",
                    "dependencies": {
                        "sapModule": {
                            "modulePath": "testns.sap.foundations.sap",
                            "supportedVersions": ["ecc"],
                            "tables": {"ecc": ["bseg"]},
                        }
                    },
                },
                {"common": {}},
            ),
            "sap.products.my_prod_type": (
                {
                    "category": "consumption_product",
                    "builder": "sap_product",
                    "dependencies": {
                        "sapGeneralLedgerAccounts": {
                            "modulePath": "testns.sap.products.general_ledger_accounts",
                            "tables": ["general_ledger_accounts"],
                        },
                        "sapUniversalJournal": {
                            "supportedVersions": ["s4"],
                            "modulePath": "testns.sap.products.universal_journal",
                            "tables": ["universal_journal_entry_line_items"],
                        },
                        "sapGeneralLedgerItems": {
                            "supportedVersions": ["ecc"],
                            "modulePath": "testns.sap.products.general_ledger_items",
                            "tables": ["general_ledger_line_items"],
                        },
                    },
                },
                {"common": {}},
            ),
        },
    )


def test_validate_version_scoped_dependencies_s4_and_disabled_ecc_binding(
    temp_config_path: pathlib.Path,
    tmp_path: pathlib.Path,
) -> None:
    """Verify ConfigValidator accepts S/4 config omitting ECC key or binding disabled module."""
    cat = _setup_version_scoped_catalog(tmp_path)
    config_dict = {
        "buildEnvironment": {"buildProjectId": "my-build-project"},
        "data": {
            "bigQueryLocation": "US",
            "datasets": [
                {"id": "sap_raw", "projectId": "raw-proj", "datasetId": "raw-ds"},
                {"id": "fnd_tgt", "projectId": "tgt-proj", "datasetId": "fnd-ds"},
                {"id": "prod_tgt", "projectId": "tgt-proj", "datasetId": "prod-ds"},
            ],
            "modules": {
                "foundation": [
                    {
                        "moduleId": "sap_fnd_s4",
                        "modulePath": "testns.sap.foundations.sap",
                        "dataSourceId": "sap_raw",
                        "dataTargetId": "fnd_tgt",
                        "moduleSettings": {"sapVersion": "s4", "mandt": "100"},
                        "inlineTableSettings": {
                            "common": [{"source": {"tableName": "ska1"}, "target": {}}],
                            "s4": [{"source": {"tableName": "acdoca"}, "target": {}}],
                        },
                    }
                ],
                "product": [
                    {
                        "moduleId": "sap_gl_accounts",
                        "modulePath": "testns.sap.products.general_ledger_accounts",
                        "dataTargetId": "prod_tgt",
                        "dependencyBindings": {"sapModule": "sap_fnd_s4"},
                        "inlineTableSettings": {
                            "common": {"general_ledger_accounts": {"enabled": True}}
                        },
                    },
                    {
                        "moduleId": "sap_universal_journal",
                        "modulePath": "testns.sap.products.universal_journal",
                        "dataTargetId": "prod_tgt",
                        "dependencyBindings": {"sapModule": "sap_fnd_s4"},
                        "inlineTableSettings": {
                            "s4": {"universal_journal_entry_line_items": {"enabled": True}}
                        },
                    },
                    {
                        "moduleId": "sap_gl_items_disabled",
                        "modulePath": "testns.sap.products.general_ledger_items",
                        "enabled": False,
                        "dataTargetId": "prod_tgt",
                        "dependencyBindings": {"sapModule": "sap_fnd_s4"},
                        "inlineTableSettings": {
                            "ecc": {"general_ledger_line_items": {"enabled": True}}
                        },
                    },
                    {
                        "moduleId": "sap_financial_statements",
                        "modulePath": "testns.sap.products.my_prod_type",
                        "dataTargetId": "prod_tgt",
                        "dependencyBindings": {
                            "sapGeneralLedgerAccounts": "sap_gl_accounts",
                            "sapUniversalJournal": "sap_universal_journal",
                            "sapGeneralLedgerItems": "sap_gl_items_disabled",
                        },
                        "inlineTableSettings": {"common": {"balance_sheet": {"enabled": True}}},
                    },
                ],
            },
        },
    }
    _write_yaml(temp_config_path, config_dict)
    parsed, errors = ConfigLoader.load_and_validate(temp_config_path, module_catalog=cat)
    assert parsed is not None, f"Expected valid config, got errors: {errors}"
    assert not errors


def test_validate_version_scoped_dependencies_fails_when_active_version_omitted(
    temp_config_path: pathlib.Path,
    tmp_path: pathlib.Path,
) -> None:
    """Verify ConfigValidator fails when active version-scoped dependency is missing."""
    cat = _setup_version_scoped_catalog(tmp_path)
    config_dict = {
        "buildEnvironment": {"buildProjectId": "my-build-project"},
        "data": {
            "bigQueryLocation": "US",
            "datasets": [
                {"id": "sap_raw", "projectId": "raw-proj", "datasetId": "raw-ds"},
                {"id": "fnd_tgt", "projectId": "tgt-proj", "datasetId": "fnd-ds"},
                {"id": "prod_tgt", "projectId": "tgt-proj", "datasetId": "prod-ds"},
            ],
            "modules": {
                "foundation": [
                    {
                        "moduleId": "sap_fnd_s4",
                        "modulePath": "testns.sap.foundations.sap",
                        "dataSourceId": "sap_raw",
                        "dataTargetId": "fnd_tgt",
                        "moduleSettings": {"sapVersion": "s4", "mandt": "100"},
                        "inlineTableSettings": {
                            "common": [{"source": {"tableName": "ska1"}, "target": {}}],
                        },
                    }
                ],
                "product": [
                    {
                        "moduleId": "sap_gl_accounts",
                        "modulePath": "testns.sap.products.general_ledger_accounts",
                        "dataTargetId": "prod_tgt",
                        "dependencyBindings": {"sapModule": "sap_fnd_s4"},
                        "inlineTableSettings": {
                            "common": {"general_ledger_accounts": {"enabled": True}}
                        },
                    },
                    {
                        "moduleId": "sap_financial_statements",
                        "modulePath": "testns.sap.products.my_prod_type",
                        "dataTargetId": "prod_tgt",
                        "dependencyBindings": {
                            "sapGeneralLedgerAccounts": "sap_gl_accounts",
                        },
                        "inlineTableSettings": {"common": {"balance_sheet": {"enabled": True}}},
                    },
                ],
            },
        },
    }
    _write_yaml(temp_config_path, config_dict)
    parsed, errors = ConfigLoader.load_and_validate(temp_config_path, module_catalog=cat)
    assert parsed is None
    assert any(
        "requires dependency 'sapUniversalJournal'" in err and "sapGeneralLedgerItems" not in err
        for err in errors
    )


def test_validate_version_scoped_dependencies_checks_upstream_version_tables(
    temp_config_path: pathlib.Path,
    tmp_path: pathlib.Path,
) -> None:
    """Verify ConfigValidator checks upstream SAP product tables for the active SAP version only."""
    cat = _setup_version_scoped_catalog(tmp_path)
    config_dict = {
        "buildEnvironment": {"buildProjectId": "my-build-project"},
        "data": {
            "bigQueryLocation": "US",
            "datasets": [
                {"id": "sap_raw", "projectId": "raw-proj", "datasetId": "raw-ds"},
                {"id": "fnd_tgt", "projectId": "tgt-proj", "datasetId": "fnd-ds"},
                {"id": "prod_tgt", "projectId": "tgt-proj", "datasetId": "prod-ds"},
            ],
            "modules": {
                "foundation": [
                    {
                        "moduleId": "sap_fnd_s4",
                        "modulePath": "testns.sap.foundations.sap",
                        "dataSourceId": "sap_raw",
                        "dataTargetId": "fnd_tgt",
                        "moduleSettings": {"sapVersion": "s4", "mandt": "100"},
                        "inlineTableSettings": {
                            "common": [{"source": {"tableName": "ska1"}, "target": {}}],
                            "s4": [{"source": {"tableName": "acdoca"}, "target": {}}],
                        },
                    }
                ],
                "product": [
                    {
                        "moduleId": "sap_gl_accounts",
                        "modulePath": "testns.sap.products.general_ledger_accounts",
                        "dataTargetId": "prod_tgt",
                        "dependencyBindings": {"sapModule": "sap_fnd_s4"},
                        "inlineTableSettings": {
                            "common": {"general_ledger_accounts": {"enabled": True}}
                        },
                    },
                    {
                        "moduleId": "sap_universal_journal",
                        "modulePath": "testns.sap.products.universal_journal",
                        "dataTargetId": "prod_tgt",
                        "dependencyBindings": {"sapModule": "sap_fnd_s4"},
                        "inlineTableSettings": {
                            "s4": {"universal_journal_entry_line_items": {"enabled": False}},
                            "ecc": {"universal_journal_entry_line_items": {"enabled": True}},
                        },
                    },
                    {
                        "moduleId": "sap_financial_statements",
                        "modulePath": "testns.sap.products.my_prod_type",
                        "dataTargetId": "prod_tgt",
                        "dependencyBindings": {
                            "sapGeneralLedgerAccounts": "sap_gl_accounts",
                            "sapUniversalJournal": "sap_universal_journal",
                        },
                        "inlineTableSettings": {"common": {"balance_sheet": {"enabled": True}}},
                    },
                ],
            },
        },
    }
    _write_yaml(temp_config_path, config_dict)
    parsed, errors = ConfigLoader.load_and_validate(temp_config_path, module_catalog=cat)
    assert parsed is None
    assert any("requires table 'universal_journal_entry_line_items'" in err for err in errors)


def test_resolved_module_variant_returns_none_on_conflicting_enabled_bindings(
    tmp_path: pathlib.Path,
) -> None:
    """Verify node.variant('sap') returns None regardless of binding order on conflicts."""
    from common.schemas.config_schema import GlobalConfig
    from common.services.workspace_resolver import WorkspaceResolver

    cat = _build_custom_catalog(
        tmp_path,
        {
            "sap.foundations.sap": (
                {"category": "foundation", "builder": "sap_foundation"},
                {"common": []},
            ),
            "sap.products.my_prod_type": (
                {"category": "consumption_product", "builder": "sap_product"},
                {"common": {}},
            ),
        },
    )
    config = GlobalConfig.model_validate(
        {
            "buildEnvironment": {"buildProjectId": "my-build-project"},
            "data": {
                "bigQueryLocation": "US",
                "datasets": [
                    {"id": "sap_raw", "projectId": "raw-proj", "datasetId": "raw-ds"},
                    {"id": "fnd_ecc", "projectId": "tgt-proj", "datasetId": "fnd-ecc"},
                    {"id": "fnd_s4", "projectId": "tgt-proj", "datasetId": "fnd-s4"},
                    {"id": "prod_tgt_1", "projectId": "tgt-proj", "datasetId": "prod-ds-1"},
                    {"id": "prod_tgt_2", "projectId": "tgt-proj", "datasetId": "prod-ds-2"},
                ],
                "modules": {
                    "foundation": [
                        {
                            "moduleId": "sap_fnd_ecc",
                            "modulePath": "testns.sap.foundations.sap",
                            "dataSourceId": "sap_raw",
                            "dataTargetId": "fnd_ecc",
                            "moduleSettings": {"sapVersion": "ecc", "mandt": "100"},
                        },
                        {
                            "moduleId": "sap_fnd_s4",
                            "modulePath": "testns.sap.foundations.sap",
                            "dataSourceId": "sap_raw",
                            "dataTargetId": "fnd_s4",
                            "moduleSettings": {"sapVersion": "s4", "mandt": "100"},
                        },
                    ],
                    "product": [
                        {
                            "moduleId": "sap_ecc_first",
                            "modulePath": "testns.sap.products.my_prod_type",
                            "dataTargetId": "prod_tgt_1",
                            "dependencyBindings": {
                                "depA": "sap_fnd_ecc",
                                "depB": "sap_fnd_s4",
                            },
                        },
                        {
                            "moduleId": "sap_s4_first",
                            "modulePath": "testns.sap.products.my_prod_type",
                            "dataTargetId": "prod_tgt_2",
                            "dependencyBindings": {
                                "depA": "sap_fnd_s4",
                                "depB": "sap_fnd_ecc",
                            },
                        },
                    ],
                },
            },
        }
    )
    ws = WorkspaceResolver.resolve(config, config_dir=tmp_path, module_catalog=cat)
    m1 = ws.get_module("sap_ecc_first")
    m2 = ws.get_module("sap_s4_first")
    assert m1 is not None and m1.variant("sap") is None
    assert m2 is not None and m2.variant("sap") is None


def test_validate_version_scoped_dependencies_avoids_contradictory_errors_when_fnd_disabled(
    temp_config_path: pathlib.Path,
    tmp_path: pathlib.Path,
) -> None:
    """When upstream foundation is disabled, validator does not demand both S4 and ECC keys."""
    cat = _setup_version_scoped_catalog(tmp_path)
    config_dict = {
        "buildEnvironment": {"buildProjectId": "my-build-project"},
        "data": {
            "bigQueryLocation": "US",
            "datasets": [
                {"id": "sap_raw", "projectId": "raw-proj", "datasetId": "raw-ds"},
                {"id": "fnd_tgt", "projectId": "tgt-proj", "datasetId": "fnd-ds"},
                {"id": "prod_tgt", "projectId": "tgt-proj", "datasetId": "prod-ds"},
            ],
            "modules": {
                "foundation": [
                    {
                        "moduleId": "sap_fnd_s4",
                        "modulePath": "testns.sap.foundations.sap",
                        "enabled": False,
                        "dataSourceId": "sap_raw",
                        "dataTargetId": "fnd_tgt",
                        "moduleSettings": {"sapVersion": "s4", "mandt": "100"},
                    }
                ],
                "product": [
                    {
                        "moduleId": "sap_gl_accounts",
                        "modulePath": "testns.sap.products.general_ledger_accounts",
                        "dataTargetId": "prod_tgt",
                        "dependencyBindings": {"sapModule": "sap_fnd_s4"},
                        "inlineTableSettings": {
                            "common": {"general_ledger_accounts": {"enabled": True}}
                        },
                    },
                    {
                        "moduleId": "sap_universal_journal",
                        "modulePath": "testns.sap.products.universal_journal",
                        "dataTargetId": "prod_tgt",
                        "dependencyBindings": {"sapModule": "sap_fnd_s4"},
                        "inlineTableSettings": {
                            "s4": {"universal_journal_entry_line_items": {"enabled": True}}
                        },
                    },
                    {
                        "moduleId": "sap_financial_statements",
                        "modulePath": "testns.sap.products.my_prod_type",
                        "dataTargetId": "prod_tgt",
                        "dependencyBindings": {
                            "sapGeneralLedgerAccounts": "sap_gl_accounts",
                            "sapUniversalJournal": "sap_universal_journal",
                        },
                        "inlineTableSettings": {"common": {"balance_sheet": {"enabled": True}}},
                    },
                ],
            },
        },
    }
    _write_yaml(temp_config_path, config_dict)
    parsed, errors = ConfigLoader.load_and_validate(temp_config_path, module_catalog=cat)
    assert parsed is None
    assert not any("requires dependency 'sapGeneralLedgerItems'" in err for err in errors)
    assert any("maps to module 'sap_fnd_s4' which is disabled" in err for err in errors)


def test_validate_manifest_contracts_rejects_version_scoped_dep_without_sap_version(
    temp_config_path: pathlib.Path,
    tmp_path: pathlib.Path,
) -> None:
    """When an active version-scoped dependency resolves to sap_version None, report an error."""
    cat = _build_custom_catalog(
        tmp_path,
        {
            "sap.foundations.sap": (
                {"category": "foundation", "builder": "sap_foundation"},
                {"common": []},
            ),
            "generic.foundations.dummy": (
                {"category": "foundation", "builder": "dummy_foundation"},
                {"common": []},
            ),
            "sap.products.general_ledger_accounts": (
                {
                    "category": "source_aligned_product",
                    "builder": "sap_product",
                    "dependencies": {
                        "sapModule": {
                            "modulePath": "testns.sap.foundations.sap",
                            "supportedVersions": ["ecc", "s4"],
                            "tables": {"common": ["ska1"]},
                        }
                    },
                },
                {"common": {}},
            ),
            "sap.products.universal_journal": (
                {
                    "category": "source_aligned_product",
                    "builder": "flat_product",
                    "dependencies": {
                        "genericModule": {
                            "modulePath": "testns.generic.foundations.dummy",
                            "tables": ["acdoca"],
                        }
                    },
                },
                {},
            ),
            "sap.products.general_ledger_items": (
                {
                    "category": "source_aligned_product",
                    "builder": "sap_product",
                    "dependencies": {
                        "sapModule": {
                            "modulePath": "testns.sap.foundations.sap",
                            "supportedVersions": ["ecc"],
                            "tables": {"ecc": ["bseg"]},
                        }
                    },
                },
                {"common": {}},
            ),
            "sap.products.my_prod_type": (
                {
                    "category": "consumption_product",
                    "builder": "sap_product",
                    "dependencies": {
                        "sapGeneralLedgerAccounts": {
                            "modulePath": "testns.sap.products.general_ledger_accounts",
                            "tables": ["general_ledger_accounts"],
                        },
                        "sapUniversalJournal": {
                            "supportedVersions": ["s4"],
                            "modulePath": "testns.sap.products.universal_journal",
                            "tables": ["universal_journal_entry_line_items"],
                        },
                        "sapGeneralLedgerItems": {
                            "supportedVersions": ["ecc"],
                            "modulePath": "testns.sap.products.general_ledger_items",
                            "tables": ["general_ledger_line_items"],
                        },
                    },
                },
                {"common": {}},
            ),
        },
    )
    config_dict = {
        "buildEnvironment": {"buildProjectId": "my-build-project"},
        "data": {
            "bigQueryLocation": "US",
            "datasets": [
                {"id": "sap_raw", "projectId": "raw-proj", "datasetId": "raw-ds"},
                {"id": "fnd_tgt", "projectId": "tgt-proj", "datasetId": "fnd-ds"},
                {"id": "fnd_tgt_2", "projectId": "tgt-proj", "datasetId": "fnd-ds-2"},
                {"id": "prod_tgt", "projectId": "tgt-proj", "datasetId": "prod-ds"},
            ],
            "modules": {
                "foundation": [
                    {
                        "moduleId": "sap_fnd_s4",
                        "modulePath": "testns.sap.foundations.sap",
                        "dataSourceId": "sap_raw",
                        "dataTargetId": "fnd_tgt",
                        "moduleSettings": {"sapVersion": "s4", "mandt": "100"},
                        "inlineTableSettings": {
                            "common": [{"source": {"tableName": "ska1"}, "target": {}}],
                        },
                    },
                    {
                        "moduleId": "gen_fnd",
                        "modulePath": "testns.generic.foundations.dummy",
                        "dataSourceId": "sap_raw",
                        "dataTargetId": "fnd_tgt_2",
                        "inlineTableSettings": {
                            "common": [{"source": {"tableName": "acdoca"}, "target": {}}],
                        },
                    },
                ],
                "product": [
                    {
                        "moduleId": "sap_gl_accounts",
                        "modulePath": "testns.sap.products.general_ledger_accounts",
                        "dataTargetId": "prod_tgt",
                        "dependencyBindings": {"sapModule": "sap_fnd_s4"},
                        "inlineTableSettings": {
                            "common": {"general_ledger_accounts": {"enabled": True}}
                        },
                    },
                    {
                        "moduleId": "sap_universal_journal",
                        "modulePath": "testns.sap.products.universal_journal",
                        "dataTargetId": "prod_tgt",
                        "dependencyBindings": {"genericModule": "gen_fnd"},
                        "inlineTableSettings": {
                            "universal_journal_entry_line_items": {"enabled": True}
                        },
                    },
                    {
                        "moduleId": "sap_financial_statements",
                        "modulePath": "testns.sap.products.my_prod_type",
                        "dataTargetId": "prod_tgt",
                        "dependencyBindings": {
                            "sapGeneralLedgerAccounts": "sap_gl_accounts",
                            "sapUniversalJournal": "sap_universal_journal",
                        },
                        "inlineTableSettings": {"common": {"balance_sheet": {"enabled": True}}},
                    },
                ],
            },
        },
    }
    _write_yaml(temp_config_path, config_dict)
    parsed, errors = ConfigLoader.load_and_validate(temp_config_path, module_catalog=cat)
    assert parsed is None
    assert any("does not resolve to an active 'sap' variant" in err for err in errors)


def test_table_settings_get_enabled_tables_filters_by_sap_version() -> None:
    """Verify SapProductTableSettings.get_enabled_tables filters sectioned tables by version."""
    sectioned = SapProductTableSettings.model_validate(
        {
            "common": {"t001": {"enabled": True}},
            "ecc": {"bseg": {"enabled": True}},
            "s4": {"acdoca": {"enabled": True}},
        }
    )
    assert sectioned.get_enabled_tables(version="s4") == {"t001", "acdoca"}
    assert sectioned.get_enabled_tables(version="ecc") == {"t001", "bseg"}


# ---------------------------------------------------------------------------
# PR 2a Targeted ConfigValidator Contracts
# ---------------------------------------------------------------------------


def test_variant_conflict_rejected_on_versioned_product_but_allowed_on_composite_product(
    temp_config_path: pathlib.Path,
    tmp_path: pathlib.Path,
) -> None:
    """Variant conflict (ecc vs s4) fails on VersionedProductBuilder (variant_domain='sap')
    but succeeds on GenericProductBuilder (variant_domain=None) for cross-instance consolidation.
    """
    cat = _build_custom_catalog(
        tmp_path,
        {
            "sap.foundations.sap": (
                {"category": "foundation", "builder": "sap_foundation"},
                {"common": [{"source": {"tableName": "kna1"}}]},
            ),
            "sap.products.customers": (
                {
                    "category": "source_aligned_product",
                    "builder": "sap_product",
                    "dependencies": {
                        "sapModule": {
                            "modulePath": "testns.sap.foundations.sap",
                            "supportedVersions": ["ecc", "s4"],
                            "tables": {"common": ["kna1"]},
                        }
                    },
                },
                {"common": {"customers_md": {"enabled": True}}},
            ),
            "sap.products.bad_sap_consolidation": (
                {
                    "category": "consumption_product",
                    "builder": "sap_product",
                    "dependencies": {
                        "eccCust": {"modulePath": "testns.sap.products.customers"},
                        "s4Cust": {"modulePath": "testns.sap.products.customers"},
                    },
                },
                {"common": {"consolidated": {"enabled": True}}},
            ),
            "cross.products.ok_generic_consolidation": (
                {
                    "category": "consumption_product",
                    "builder": "flat_product",
                    "dependencies": {
                        "eccCust": {"modulePath": "testns.sap.products.customers"},
                        "s4Cust": {"modulePath": "testns.sap.products.customers"},
                    },
                },
                {"consolidated": {"enabled": True}},
            ),
        },
    )

    def _cfg_for_consumer(consumer_path: str) -> dict[str, Any]:
        return {
            "buildEnvironment": {"buildProjectId": "my-build-project"},
            "data": {
                "bigQueryLocation": "US",
                "datasets": [
                    {"id": "raw_ecc", "projectId": "p", "datasetId": "raw_ecc"},
                    {"id": "raw_s4", "projectId": "p", "datasetId": "raw_s4"},
                    {"id": "fnd_ecc", "projectId": "p", "datasetId": "fnd_ecc"},
                    {"id": "fnd_s4", "projectId": "p", "datasetId": "fnd_s4"},
                    {"id": "prod_ecc", "projectId": "p", "datasetId": "prod_ecc"},
                    {"id": "prod_s4", "projectId": "p", "datasetId": "prod_s4"},
                    {"id": "cons_ds", "projectId": "p", "datasetId": "cons_ds"},
                ],
                "modules": {
                    "foundation": [
                        {
                            "moduleId": "erp_ecc",
                            "modulePath": "testns.sap.foundations.sap",
                            "dataSourceId": "raw_ecc",
                            "dataTargetId": "fnd_ecc",
                            "moduleSettings": {"sapVersion": "ecc", "mandt": "100"},
                        },
                        {
                            "moduleId": "erp_s4",
                            "modulePath": "testns.sap.foundations.sap",
                            "dataSourceId": "raw_s4",
                            "dataTargetId": "fnd_s4",
                            "moduleSettings": {"sapVersion": "s4", "mandt": "100"},
                        },
                    ],
                    "product": [
                        {
                            "moduleId": "cust_ecc",
                            "modulePath": "testns.sap.products.customers",
                            "dependencyBindings": {"sapModule": "erp_ecc"},
                            "dataTargetId": "prod_ecc",
                        },
                        {
                            "moduleId": "cust_s4",
                            "modulePath": "testns.sap.products.customers",
                            "dependencyBindings": {"sapModule": "erp_s4"},
                            "dataTargetId": "prod_s4",
                        },
                        {
                            "moduleId": "consolidated",
                            "modulePath": consumer_path,
                            "dependencyBindings": {"eccCust": "cust_ecc", "s4Cust": "cust_s4"},
                            "dataTargetId": "cons_ds",
                        },
                    ],
                },
            },
        }

    # 1. Versioned product rejects conflicting {'ecc', 's4'} variants
    _write_yaml(temp_config_path, _cfg_for_consumer("testns.sap.products.bad_sap_consolidation"))
    parsed_bad, errors_bad = ConfigLoader.load_and_validate(temp_config_path, module_catalog=cat)
    assert parsed_bad is None
    assert any("different 'sap' variants" in err for err in errors_bad)

    # 2. Generic composite product (variant_domain=None) allows consolidating ECC + S/4 products
    _write_yaml(
        temp_config_path,
        _cfg_for_consumer("testns.cross.products.ok_generic_consolidation"),
    )
    parsed_ok, errors_ok = ConfigLoader.load_and_validate(temp_config_path, module_catalog=cat)
    assert parsed_ok is not None, f"Unexpected errors: {errors_ok}"
    assert not errors_ok


def test_foundation_supported_versions_without_sectioned_tables_rejected(
    temp_config_path: pathlib.Path,
    tmp_path: pathlib.Path,
) -> None:
    """Foundation dependency declaring supportedVersions with flat tables list is rejected."""
    cat = _build_custom_catalog(
        tmp_path,
        {
            "sap.foundations.sap": (
                {"category": "foundation", "builder": "sap_foundation"},
                {"common": [{"source": {"tableName": "kna1"}}]},
            ),
            "sap.products.bad_flat_dep": (
                {
                    "category": "consumption_product",
                    "builder": "flat_product",
                    "dependencies": {
                        "sapModule": {
                            "modulePath": "testns.sap.foundations.sap",
                            "supportedVersions": ["ecc", "s4"],
                            "tables": ["kna1"],
                        }
                    },
                },
                {"customers": {"enabled": True}},
            ),
        },
    )
    cfg = {
        "buildEnvironment": {"buildProjectId": "my-build-project"},
        "data": {
            "bigQueryLocation": "US",
            "datasets": [
                {"id": "raw_ds", "projectId": "p", "datasetId": "raw"},
                {"id": "fnd_ds", "projectId": "p", "datasetId": "fnd"},
                {"id": "prod_ds", "projectId": "p", "datasetId": "prod"},
            ],
            "modules": {
                "foundation": [
                    {
                        "moduleId": "erp",
                        "modulePath": "testns.sap.foundations.sap",
                        "dataSourceId": "raw_ds",
                        "dataTargetId": "fnd_ds",
                        "moduleSettings": {"sapVersion": "ecc", "mandt": "100"},
                    }
                ],
                "product": [
                    {
                        "moduleId": "bad_prod",
                        "modulePath": "testns.sap.products.bad_flat_dep",
                        "dependencyBindings": {"sapModule": "erp"},
                        "dataTargetId": "prod_ds",
                    }
                ],
            },
        },
    }
    _write_yaml(temp_config_path, cfg)
    parsed, errors = ConfigLoader.load_and_validate(temp_config_path, module_catalog=cat)
    assert parsed is None
    assert any("must use sectioned tables" in err for err in errors)


def test_forked_module_path_emits_warning_not_error(
    temp_config_path: pathlib.Path,
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Binding a forked foundation with a custom modulePath emits a warning, not an error."""
    cat = _build_custom_catalog(
        tmp_path,
        {
            "custom.forked_sap_foundation": (
                {"category": "foundation", "builder": "sap_foundation"},
                {"common": [{"source": {"tableName": "kna1"}}]},
            ),
            "sap.products.customers": (
                {
                    "category": "source_aligned_product",
                    "builder": "sap_product",
                    "dependencies": {
                        "sapModule": {
                            "modulePath": "cortex.sap.foundations.sap",
                            "supportedVersions": ["ecc", "s4"],
                            "tables": {"common": ["kna1"]},
                        }
                    },
                },
                {"common": {"customers_md": {"enabled": True}}},
            ),
        },
    )
    cfg = {
        "buildEnvironment": {"buildProjectId": "my-build-project"},
        "data": {
            "bigQueryLocation": "US",
            "datasets": [
                {"id": "raw_ds", "projectId": "p", "datasetId": "raw"},
                {"id": "fnd_ds", "projectId": "p", "datasetId": "fnd"},
                {"id": "prod_ds", "projectId": "p", "datasetId": "prod"},
            ],
            "modules": {
                "foundation": [
                    {
                        "moduleId": "forked_erp",
                        "modulePath": "testns.custom.forked_sap_foundation",
                        "dataSourceId": "raw_ds",
                        "dataTargetId": "fnd_ds",
                        "moduleSettings": {"sapVersion": "s4", "mandt": "100"},
                    }
                ],
                "product": [
                    {
                        "moduleId": "cust_prod",
                        "modulePath": "testns.sap.products.customers",
                        "dependencyBindings": {"sapModule": "forked_erp"},
                        "dataTargetId": "prod_ds",
                    }
                ],
            },
        },
    }
    _write_yaml(temp_config_path, cfg)
    with caplog.at_level(logging.WARNING):
        parsed, errors = ConfigLoader.load_and_validate(temp_config_path, module_catalog=cat)
    assert parsed is not None, f"Unexpected errors: {errors}"
    assert not errors
    assert "declares modulePath 'cortex.sap.foundations.sap'" in caplog.text


def test_ambiguous_multi_instance_product_reference_in_agent_rejected(
    temp_config_path: pathlib.Path,
    tmp_path: pathlib.Path,
) -> None:
    """Referencing shared module_name ('orders') when two instances exist fails cleanly."""
    agent_settings = tmp_path / "agent_settings.yaml"
    _write_yaml(
        agent_settings,
        {
            "displayName": "Orders Agent",
            "description": "Orders conversational agent.",
            "inlineSystemInstruction": "Help with orders.",
            "dataProducts": [{"id": "orders"}],
        },
    )
    cat = _build_custom_catalog(
        tmp_path,
        {
            "sales.orders": (
                {"category": "consumption_product", "builder": "flat_product"},
                {"orders_view": {"enabled": True}},
            ),
        },
    )
    cfg = {
        "buildEnvironment": {"buildProjectId": "my-build-project"},
        "conversationalAnalytics": {
            "enabled": True,
            "location": "global",
            "agents": [
                {
                    "agentId": "orders-agent",
                    "enabled": True,
                    "agentSettings": str(agent_settings),
                }
            ],
        },
        "data": {
            "bigQueryLocation": "US",
            "datasets": [
                {"id": "ds_eu", "projectId": "p", "datasetId": "orders_eu"},
                {"id": "ds_us", "projectId": "p", "datasetId": "orders_us"},
            ],
            "modules": {
                "product": [
                    {
                        "moduleId": "orders_eu",
                        "modulePath": "testns.sales.orders",
                        "dataTargetId": "ds_eu",
                    },
                    {
                        "moduleId": "orders_us",
                        "modulePath": "testns.sales.orders",
                        "dataTargetId": "ds_us",
                    },
                ],
            },
        },
    }
    _write_yaml(temp_config_path, cfg)
    parsed, errors = ConfigLoader.load_and_validate(temp_config_path, module_catalog=cat)
    assert parsed is None
    assert any("Ambiguous data product reference 'orders'" in err for err in errors)


def test_broken_manifest_error_not_duplicated_by_validate_manifest_contracts(
    tmp_path: pathlib.Path,
) -> None:
    """Broken manifest.yaml is reported once without re-reading/duplicating in contract checks."""
    ns_dir = tmp_path / "dup_ns"
    broken_prod_dir = ns_dir / "products" / "broken_prod"
    broken_prod_dir.mkdir(parents=True)
    (broken_prod_dir / "manifest.yaml").write_text(
        "category: not_a_valid_category\n",
        encoding="utf-8",
    )

    broken_fnd_dir = ns_dir / "foundations" / "broken_fnd"
    broken_fnd_dir.mkdir(parents=True)
    (broken_fnd_dir / "manifest.yaml").write_text(
        "category: invalid_fnd_category\n",
        encoding="utf-8",
    )

    downstream_dir = ns_dir / "products" / "downstream_prod"
    downstream_dir.mkdir(parents=True)
    (downstream_dir / "manifest.yaml").write_text(
        "category: source_aligned_product\n"
        "builder: flat_product\n"
        "dependencies:\n"
        "  fnd_dep:\n"
        "    modulePath: dup_ns.foundations.broken_fnd\n",
        encoding="utf-8",
    )

    raw_cfg = {
        "data": {
            "bigQueryLocation": "US",
            "namespaces": [{"name": "dup_ns", "path": "dup_ns"}],
            "datasets": [
                {"id": "raw_ds", "projectId": "demo-proj", "datasetId": "raw_bq"},
                {"id": "tgt_ds", "projectId": "demo-proj", "datasetId": "tgt_bq"},
            ],
            "modules": {
                "foundations": [
                    {
                        "moduleId": "f_broken",
                        "modulePath": "dup_ns.foundations.broken_fnd",
                        "dataSourceId": "raw_ds",
                        "dataTargetId": "tgt_ds",
                    }
                ],
                "products": [
                    {
                        "moduleId": "p_broken",
                        "modulePath": "dup_ns.products.broken_prod",
                        "dataTargetId": "tgt_ds",
                    },
                    {
                        "moduleId": "p_downstream",
                        "modulePath": "dup_ns.products.downstream_prod",
                        "dataTargetId": "tgt_ds",
                        "dependencyBindings": {"fnd_dep": "f_broken"},
                    },
                ],
            },
        },
        "deployment": {"targets": []},
    }

    parsed, errors = ConfigLoader.load_and_validate_dict(raw_cfg, config_dir=tmp_path)
    assert parsed is None
    assert sum("p_broken" in e for e in errors) == 1
    assert not any("Failed to load manifest for product module 'p_broken'" in e for e in errors)
    assert not any("depends on module 'f_broken', but its manifest is invalid" in e for e in errors)


def test_builder_resolution_failure_single_diagnostic_no_table_settings_cascade(
    tmp_path: pathlib.Path,
) -> None:
    """Review #214460: failing builder resolution emits 1 diagnostic without TS cascade."""
    ns_dir = tmp_path / "bad_bld_ns"
    mod_dir = ns_dir / "products" / "bad_builder_prod"
    _write_yaml(
        mod_dir / "manifest.yaml",
        {"category": "source_aligned_product", "builder": "nonexistent_builder_xyz"},
    )
    _write_yaml(
        mod_dir / "table_settings.default.yaml",
        {"invalid_section": "not_a_table_dict", "bad_num": 123},
    )

    raw_cfg = {
        "data": {
            "bigQueryLocation": "US",
            "namespaces": [{"name": "bad_bld_ns", "path": "bad_bld_ns"}],
            "datasets": [
                {"id": "tgt_ds", "projectId": "demo-proj", "datasetId": "tgt_bq"},
            ],
            "modules": {
                "foundations": [],
                "products": [
                    {
                        "moduleId": "p_bad_builder",
                        "modulePath": "bad_bld_ns.products.bad_builder_prod",
                        "dataTargetId": "tgt_ds",
                        "inlineTableSettings": {"another_bad_key": [1, 2, 3]},
                    }
                ],
            },
        },
        "deployment": {"targets": []},
    }

    parsed, errors = ConfigLoader.load_and_validate_dict(raw_cfg, config_dir=tmp_path)
    assert parsed is None
    assert len(errors) == 1, f"Expected single builder diagnostic, got: {errors}"
    assert "Failed to resolve builder for module 'p_bad_builder'" in errors[0]
    assert "Invalid table settings format" not in errors[0]


def test_config_validator_nonexistent_namespace_directory(temp_config_path: pathlib.Path) -> None:
    """Configuring a namespace directory that does not exist fails validation clearly."""
    missing_dir = temp_config_path.parent / "missing_git_submodule"
    config_data = {
        "data": {
            "bigQueryLocation": "US",
            "namespaces": [
                {"name": "cortex"},
                {"name": "acme_fork", "path": str(missing_dir)},
            ],
            "datasets": [
                {"id": "raw_ds", "projectId": "demo-proj", "datasetId": "raw_bq"},
                {"id": "tgt_ds", "projectId": "demo-proj", "datasetId": "tgt_bq"},
            ],
            "modules": {"foundation": [], "product": []},
        }
    }
    temp_config_path.write_text(yaml.dump(config_data), encoding="utf-8")

    parsed, errors = ConfigLoader.load_and_validate(temp_config_path)
    assert parsed is None
    assert any(
        "Namespace 'acme_fork' at data -> namespaces[1] points to a directory that does not exist"
        in e
        and str(missing_dir.resolve()) in e
        for e in errors
    )


def test_config_validator_regular_file_namespace_and_absolute_resolve_path(
    temp_config_path: pathlib.Path,
) -> None:
    """NamespaceConfig.resolve_path normalizes absolute paths; file paths report file error."""
    from common.schemas.config_schema import NamespaceConfig

    real_dir = temp_config_path.parent / "real_ns_dir"
    real_dir.mkdir()
    symlink_dir = temp_config_path.parent / "symlink_ns_dir"
    symlink_dir.symlink_to(real_dir)
    unnormalized_abs = str(symlink_dir / ".." / symlink_dir.name)
    ns_cfg = NamespaceConfig(name="acme_abs", path=unnormalized_abs)
    assert ns_cfg.resolve_path(temp_config_path.parent) == real_dir.resolve()

    regular_file = temp_config_path.parent / "not_a_dir.txt"
    regular_file.write_text("file content\n", encoding="utf-8")
    config_data = {
        "data": {
            "bigQueryLocation": "US",
            "namespaces": [
                {"name": "cortex"},
                {"name": "acme_file", "path": str(regular_file)},
            ],
            "datasets": [
                {"id": "raw_ds", "projectId": "demo-proj", "datasetId": "raw_bq"},
                {"id": "tgt_ds", "projectId": "demo-proj", "datasetId": "tgt_bq"},
            ],
            "modules": {"foundation": [], "product": []},
        }
    }
    temp_config_path.write_text(yaml.dump(config_data), encoding="utf-8")

    parsed, errors = ConfigLoader.load_and_validate(temp_config_path)
    assert parsed is None
    assert any(
        "Namespace 'acme_file' at data -> namespaces[1] points to a file rather than a directory"
        in e
        and str(regular_file.resolve()) in e
        for e in errors
    )


def test_broken_entry_point_namespace_surfaces_load_error_only_when_referenced(
    temp_config_path: pathlib.Path,
) -> None:
    """Broken cortex.namespaces entry points surface load diagnostics iff referenced (#219993)."""
    import importlib
    import importlib.metadata
    import sys

    from common.schemas.config_schema import GlobalConfig
    from common.services.config_validator import ConfigValidator
    from common.services.workspace_resolver import WorkspaceResolver

    ep_site = temp_config_path.parent / "broken_ep_site"
    pkg_dir = ep_site / "broken_ep_pkg"
    pkg_dir.mkdir(parents=True)
    (pkg_dir / "__init__.py").write_text(
        "def get_root():\n    raise RuntimeError('missing vendor SDK credentials')\n",
        encoding="utf-8",
    )
    dist_info = ep_site / "broken_ep_pkg-0.1.0.dist-info"
    dist_info.mkdir(parents=True)
    (dist_info / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: broken-ep-pkg\nVersion: 0.1.0\n",
        encoding="utf-8",
    )
    (dist_info / "top_level.txt").write_text("broken_ep_pkg\n", encoding="utf-8")
    (dist_info / "entry_points.txt").write_text(
        "[cortex.namespaces]\nbroken_ep_ns = broken_ep_pkg:get_root\n",
        encoding="utf-8",
    )

    orig_sys_path = list(sys.path)
    try:
        sys.path.insert(0, str(ep_site))
        importlib.invalidate_caches()

        # 1. Unreferenced broken entry point is non-fatal for valid cortex.* configurations
        unreferenced_cfg = {
            "buildEnvironment": {"buildProjectId": "my-build-project"},
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [{"name": "cortex"}],
                "datasets": [
                    {"id": "sap_raw", "projectId": "raw-proj", "datasetId": "raw-ds"},
                    {"id": "sap_cdc", "projectId": "cdc-proj", "datasetId": "cdc-ds"},
                ],
                "modules": {
                    "foundation": [
                        {
                            "moduleId": "sap_base",
                            "modulePath": "cortex.sap.foundations.sap",
                            "dataSourceId": "sap_raw",
                            "dataTargetId": "sap_cdc",
                            "moduleSettings": {"sapVersion": "ecc", "mandt": "100"},
                        }
                    ],
                    "product": [],
                },
            },
        }
        temp_config_path.write_text(yaml.dump(unreferenced_cfg), encoding="utf-8")
        parsed_ok, errors_ok = ConfigLoader.load_and_validate(temp_config_path)
        assert parsed_ok is not None, errors_ok
        assert errors_ok == []

        # 2. Referencing broken_ep_ns.sales.orders (no healthy roots) surfaces ep.load() error
        referenced_cfg = {
            "buildEnvironment": {"buildProjectId": "my-build-project"},
            "data": {
                "bigQueryLocation": "US",
                "datasets": [
                    {"id": "tgt_ds", "projectId": "rep-proj", "datasetId": "rep-ds"},
                ],
                "modules": {
                    "foundation": [],
                    "product": [
                        {
                            "moduleId": "orders_prod",
                            "modulePath": "broken_ep_ns.sales.orders",
                            "dataTargetId": "tgt_ds",
                        }
                    ],
                },
            },
        }
        temp_config_path.write_text(yaml.dump(referenced_cfg), encoding="utf-8")
        parsed_bad, errors_bad = ConfigLoader.load_and_validate(temp_config_path)
        assert parsed_bad is None
        assert any(
            "Module 'orders_prod' ('broken_ep_ns.sales.orders') could not be resolved:" in e
            and (
                "Namespace 'broken_ep_ns' could not be loaded from its "
                "'cortex.namespaces' entry point"
            )
            in e
            and "missing vendor SDK credentials" in e
            for e in errors_bad
        )

        # Verify direct WorkspaceResolver + ConfigValidator.validate surfaces the same diagnostic
        direct_global = GlobalConfig.model_validate(
            {
                "data": {
                    "bigQueryLocation": "US",
                    "datasets": [{"id": "tgt_ds", "projectId": "rep-proj", "datasetId": "rep-ds"}],
                    "modules": {
                        "foundation": [],
                        "product": [
                            {
                                "moduleId": "orders_prod",
                                "modulePath": "broken_ep_ns.sales.orders",
                                "dataTargetId": "tgt_ds",
                            }
                        ],
                    },
                }
            }
        )
        direct_ws = WorkspaceResolver.resolve(direct_global, config_dir=temp_config_path.parent)
        validator_errors = ConfigValidator.validate(direct_ws)
        assert any(
            "Namespace 'broken_ep_ns' could not be loaded from its 'cortex.namespaces' entry point"
            in e
            and "missing vendor SDK credentials" in e
            for e in validator_errors
        )

        # 3. Overriding broken_ep_ns explicitly in data.namespaces bypasses the broken entry point
        local_override = temp_config_path.parent / "local_broken_ep_override"
        (local_override / "sales" / "orders").mkdir(parents=True)
        (local_override / "sales" / "orders" / "manifest.yaml").write_text(
            "category: consumption_product\nbuilder: flat_product\n",
            encoding="utf-8",
        )
        override_cfg = {
            "buildEnvironment": {"buildProjectId": "my-build-project"},
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [{"name": "broken_ep_ns", "path": str(local_override)}],
                "datasets": [{"id": "tgt_ds", "projectId": "rep-proj", "datasetId": "rep-ds"}],
                "modules": {
                    "foundation": [],
                    "product": [
                        {
                            "moduleId": "orders_prod",
                            "modulePath": "broken_ep_ns.sales.orders",
                            "dataTargetId": "tgt_ds",
                        }
                    ],
                },
            },
        }
        temp_config_path.write_text(yaml.dump(override_cfg), encoding="utf-8")
        parsed_ov, errors_ov = ConfigLoader.load_and_validate(temp_config_path)
        assert parsed_ov is not None
        assert errors_ov == []

        # 4. Partial multi-portion failure ('cortex' built-in healthy + broken 'cortex' extension):
        #    - healthy 'cortex.sap.foundations.sap' validates with 0 errors
        #    - missing 'cortex.sap.products.from_broken_ext' surfaces the broken extension note
        #    - typo 'cortex.sap.foundation.sap' preserves difflib suggestion AND broken ext note!
        #    - get_manifest_error stays strictly for manifest.yaml; get_namespace_error is separate
        ext_site = temp_config_path.parent / "broken_cortex_ext_site"
        ext_dist = ext_site / "broken_cortex_ext-0.1.0.dist-info"
        ext_dist.mkdir(parents=True)
        (ext_dist / "METADATA").write_text(
            "Metadata-Version: 2.1\nName: broken-cortex-ext\nVersion: 0.1.0\n",
            encoding="utf-8",
        )
        (ext_dist / "entry_points.txt").write_text(
            "[cortex.namespaces]\ncortex = broken_ep_pkg:get_root\n",
            encoding="utf-8",
        )
        sys.path.insert(0, str(ext_site))
        importlib.invalidate_caches()

        partial_ok_cfg = {
            "buildEnvironment": {"buildProjectId": "my-build-project"},
            "data": {
                "bigQueryLocation": "US",
                "datasets": [
                    {"id": "sap_raw", "projectId": "raw-proj", "datasetId": "raw-ds"},
                    {"id": "sap_cdc", "projectId": "cdc-proj", "datasetId": "cdc-ds"},
                ],
                "modules": {
                    "foundation": [
                        {
                            "moduleId": "sap_base",
                            "modulePath": "cortex.sap.foundations.sap",
                            "dataSourceId": "sap_raw",
                            "dataTargetId": "sap_cdc",
                            "moduleSettings": {"sapVersion": "ecc", "mandt": "100"},
                        }
                    ],
                    "product": [],
                },
            },
        }
        temp_config_path.write_text(yaml.dump(partial_ok_cfg), encoding="utf-8")
        parsed_part_ok, errs_part_ok = ConfigLoader.load_and_validate(temp_config_path)
        assert parsed_part_ok is not None, errs_part_ok
        assert errs_part_ok == []

        partial_bad_cfg = {
            "buildEnvironment": {"buildProjectId": "my-build-project"},
            "data": {
                "bigQueryLocation": "US",
                "datasets": [{"id": "tgt_ds", "projectId": "rep-proj", "datasetId": "rep-ds"}],
                "modules": {
                    "foundation": [],
                    "product": [
                        {
                            "moduleId": "missing_addon_prod",
                            "modulePath": "cortex.sap.products.from_broken_ext",
                            "dataTargetId": "tgt_ds",
                        }
                    ],
                },
            },
        }
        temp_config_path.write_text(yaml.dump(partial_bad_cfg), encoding="utf-8")
        parsed_part_bad, errs_part_bad = ConfigLoader.load_and_validate(temp_config_path)
        assert parsed_part_bad is None
        assert any(
            "(Note: an extension entry point for namespace 'cortex' also failed to load:" in e
            and "missing vendor SDK credentials" in e
            for e in errs_part_bad
        )

        # Review #219993: typo on healthy 'cortex' namespace preserves difflib suggestion AND note!
        typo_cfg = {
            "buildEnvironment": {"buildProjectId": "my-build-project"},
            "data": {
                "bigQueryLocation": "US",
                "datasets": [
                    {"id": "sap_raw", "projectId": "raw-proj", "datasetId": "raw-ds"},
                    {"id": "sap_cdc", "projectId": "cdc-proj", "datasetId": "cdc-ds"},
                ],
                "modules": {
                    "foundation": [
                        {
                            "moduleId": "sap_typo",
                            "modulePath": "cortex.sap.foundation.sap",
                            "dataSourceId": "sap_raw",
                            "dataTargetId": "sap_cdc",
                        }
                    ],
                    "product": [],
                },
            },
        }
        temp_config_path.write_text(yaml.dump(typo_cfg), encoding="utf-8")
        parsed_typo, errs_typo = ConfigLoader.load_and_validate(temp_config_path)
        assert parsed_typo is None
        assert any(
            "Did you mean one of these: ['cortex.sap.foundations.sap'" in e
            and "(Note: an extension entry point for namespace 'cortex' also failed to load:" in e
            and "missing vendor SDK credentials" in e
            for e in errs_typo
        ), f"Expected difflib hint + broken extension note, got: {errs_typo}"

        # Dedicated get_manifest_error vs get_namespace_error on ModuleCatalog
        mod_cat = ModuleCatalog.from_workspace_namespaces(())
        assert mod_cat.get_manifest_error("cortex.sap.products.from_broken_ext") is None
        assert mod_cat.get_namespace_error("cortex.sap.foundations.sap") is None
        assert mod_cat.get_namespace_error("cortex.sap.products.from_broken_ext") is not None
    finally:
        sys.path[:] = orig_sys_path
        importlib.invalidate_caches()
        for k in [m for m in sys.modules if m == "broken_ep_pkg" or m.startswith("broken_ep_pkg.")]:
            sys.modules.pop(k, None)
        LocalNamespaceFinder.reconcile(())


def test_pr584_r221728_invalid_foundation_table_settings_suppresses_downstream_table_cascade(
    tmp_path: pathlib.Path,
) -> None:
    """#221728: Invalid inlineTableSettings on sap_cdc emits 1 root-cause error and 0 cascades."""
    cfg = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "datasets": [
                    {"id": "sap_raw", "projectId": "p", "datasetId": "raw"},
                    {"id": "sap_cdc", "projectId": "p", "datasetId": "cdc"},
                    {"id": "sap_prod", "projectId": "p", "datasetId": "prod"},
                ],
                "modules": {
                    "foundation": [
                        {
                            "moduleId": "sap_cdc_mod",
                            "modulePath": "cortex.sap.foundations.sap",
                            "dataSourceId": "sap_raw",
                            "dataTargetId": "sap_cdc",
                            "moduleSettings": {"sapVersion": "s4", "mandt": "100"},
                            "inlineTableSettings": {"common": "not-a-valid-table-list"},
                        }
                    ],
                    "product": [
                        {
                            "moduleId": "sap_customers",
                            "modulePath": "cortex.sap.products.customers",
                            "dataTargetId": "sap_prod",
                            "dependencyBindings": {"sapModule": "sap_cdc_mod"},
                        },
                        {
                            "moduleId": "sap_gl_accounts",
                            "modulePath": "cortex.sap.products.general_ledger_accounts",
                            "dataTargetId": "sap_prod",
                            "dependencyBindings": {"sapModule": "sap_cdc_mod"},
                        },
                        {
                            "moduleId": "sap_universal_journal",
                            "modulePath": "cortex.sap.products.universal_journal",
                            "dataTargetId": "sap_prod",
                            "dependencyBindings": {"sapModule": "sap_cdc_mod"},
                        },
                    ],
                },
            }
        }
    )

    ws = WorkspaceResolver.resolve(cfg, config_dir=tmp_path)
    fnd = ws.foundations[0]
    assert fnd.has_table_settings_error is True

    errors = ConfigValidator.validate(ws)
    assert len(errors) == 1
    assert (
        "Invalid table settings format in inlineTableSettings for module 'sap_cdc_mod'" in errors[0]
    )
    assert not any("missing or disabled" in e for e in errors)


def test_pr584_r221731_legacy_builtin_namespace_missing_path_warns_while_fork_typo_fails(
    tmp_path: pathlib.Path,
) -> None:
    """#221731: Legacy 7.0 data_modules/<builtin> missing path warns; fork typo fails."""
    moved_cfg_dir = tmp_path / "isolated" / "customer" / "cfg"
    moved_cfg_dir.mkdir(parents=True)
    assert not (moved_cfg_dir / "../src/data_modules/cortex").resolve().exists()

    legacy_cfg = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [
                    {"name": "cortex", "path": "../src/data_modules/cortex"},
                    {"name": "cortex_samples", "path": "../src/data_modules/cortex_samples"},
                    {
                        "name": "cortex_v6_compatibility",
                        "path": "../src/data_modules/cortex_v6_compatibility",
                    },
                ],
                "datasets": [
                    {"id": "sfdc_raw", "projectId": "p", "datasetId": "raw"},
                    {"id": "sfdc_cdc", "projectId": "p", "datasetId": "cdc"},
                    {"id": "sfdc_prod", "projectId": "p", "datasetId": "prod"},
                ],
                "modules": {
                    "foundation": [
                        {
                            "moduleId": "sfdc_fnd",
                            "modulePath": "cortex.sfdc.foundations.sfdc",
                            "dataSourceId": "sfdc_raw",
                            "dataTargetId": "sfdc_cdc",
                        }
                    ],
                    "product": [
                        {
                            "moduleId": "sfdc_accounts",
                            "modulePath": "cortex.sfdc.products.accounts",
                            "dataTargetId": "sfdc_prod",
                            "dependencyBindings": {"sfdcModule": "sfdc_fnd"},
                        }
                    ],
                },
            }
        }
    )

    try:
        with warnings.catch_warnings(record=True) as rec_ws:
            warnings.simplefilter("always", DeprecationWarning)
            ws_legacy = WorkspaceResolver.resolve(legacy_cfg, config_dir=moved_cfg_dir)
        legacy_ws_warns = [w for w in rec_ws if "auto-discovered in Cortex 7.1" in str(w.message)]
        assert len(legacy_ws_warns) == 3
        expected_caller_file = pathlib.Path(__file__).resolve()
        for w in legacy_ws_warns:
            assert pathlib.Path(w.filename).resolve() == expected_caller_file
        assert ws_legacy.resolution_errors == ()
        assert len(ws_legacy.foundations) == 1
        assert len(ws_legacy.products) == 1

        with warnings.catch_warnings():
            warnings.simplefilter("error", DeprecationWarning)
            val_legacy = ConfigValidator.validate(ws_legacy)
        assert val_legacy == []

        # #225717: ConfigLoader.load_and_resolve_dict resolves namespaces in a single owner pass
        # (3 configured legacy entries -> 3 warnings, not 6), attributed to the caller frame.
        legacy_raw = legacy_cfg.model_dump(by_alias=True, exclude_none=True)
        with warnings.catch_warnings(record=True) as rec_loader:
            warnings.simplefilter("always", DeprecationWarning)
            ws_from_loader, loader_errs = ConfigLoader.load_and_resolve_dict(
                legacy_raw,
                config_dir=moved_cfg_dir,
            )
        assert loader_errs == []
        assert ws_from_loader is not None
        legacy_loader_warns = [
            w for w in rec_loader if "auto-discovered in Cortex 7.1" in str(w.message)
        ]
        assert len(legacy_loader_warns) == 3
        for w in legacy_loader_warns:
            assert pathlib.Path(w.filename).resolve() == expected_caller_file

        # Direct ModuleCatalog.from_workspace_namespaces call also emits 3 warnings at stacklevel=2.
        with warnings.catch_warnings(record=True) as rec_cat:
            warnings.simplefilter("always", DeprecationWarning)
            ModuleCatalog.from_workspace_namespaces(
                legacy_cfg.data.namespaces or (),
                config_dir=moved_cfg_dir,
            )
        legacy_cat_warns = [w for w in rec_cat if "auto-discovered in Cortex 7.1" in str(w.message)]
        assert len(legacy_cat_warns) == 3
        for w in legacy_cat_warns:
            assert pathlib.Path(w.filename).resolve() == expected_caller_file

        # Shared pre-built ModuleCatalog() (without legacy_cfg.data.namespaces) still warns once.
        shared_empty_cat = ModuleCatalog.from_workspace_namespaces(())
        with warnings.catch_warnings(record=True) as rec_shared:
            warnings.simplefilter("always", DeprecationWarning)
            ws_shared = WorkspaceResolver.resolve(
                legacy_cfg,
                config_dir=moved_cfg_dir,
                module_catalog=shared_empty_cat,
            )
        assert ws_shared.resolution_errors == ()
        legacy_shared_warns = [
            w for w in rec_shared if "auto-discovered in Cortex 7.1" in str(w.message)
        ]
        assert len(legacy_shared_warns) == 3
        for w in legacy_shared_warns:
            assert pathlib.Path(w.filename).resolve() == expected_caller_file

        # Intentional local fork override with a typo MUST still fail fast!
        typo_fork_cfg = GlobalConfig.model_validate(
            {
                "data": {
                    "bigQueryLocation": "US",
                    "namespaces": [{"name": "cortex", "path": "./my_typo_fork"}],
                    "datasets": [
                        {"id": "sfdc_raw", "projectId": "p", "datasetId": "raw"},
                        {"id": "sfdc_cdc", "projectId": "p", "datasetId": "cdc"},
                    ],
                    "modules": {
                        "foundation": [
                            {
                                "moduleId": "sfdc_fnd",
                                "modulePath": "cortex.sfdc.foundations.sfdc",
                                "dataSourceId": "sfdc_raw",
                                "dataTargetId": "sfdc_cdc",
                            }
                        ],
                        "product": [],
                    },
                }
            }
        )
        ws_typo = WorkspaceResolver.resolve(typo_fork_cfg, config_dir=moved_cfg_dir)
        assert any(
            "Namespace 'cortex' at data -> namespaces[0] points to a directory that does not exist"
            in e
            for e in ws_typo.resolution_errors
        )
        val_typo = ConfigValidator.validate(ws_typo)
        assert any(
            "Namespace 'cortex' at data -> namespaces[0] points to a directory that does not exist"
            in e
            for e in val_typo
        )
    finally:
        LocalNamespaceFinder.reconcile(())


def test_pr584_multi_domain_versioned_dependency_edge_contract_suppression(
    tmp_path: pathlib.Path,
) -> None:
    """VersionedDependencyInfo edge contract suppresses only matching-domain upstream errors."""
    from typing import ClassVar

    import pydantic
    import yaml

    from common.builders.context import BuildContext
    from common.schemas.protocols import ModuleVariant
    from common.sdk import (
        CortexBaseModel,
        FlatProductBuilder,
        FoundationBuilder,
        ResolvedFoundationModule,
        VersionedProductBuilder,
    )
    from common.services.builder_resolver import BuilderResolver, PluginOverrides

    class DomSettings(CortexBaseModel):
        ver: str = pydantic.Field(min_length=1)

    class CrmFndBuilder(FoundationBuilder):
        plugin_id: ClassVar[str | None] = "cv_crm_fnd"
        variant_domain: ClassVar[str | None] = "crm"
        module_settings_schema_cls = DomSettings

        @classmethod
        def get_module_variant(cls, module_settings: Any) -> ModuleVariant | None:
            if isinstance(module_settings, DomSettings):
                return ModuleVariant("crm", module_settings.ver)
            return None

        def build(self, node: ResolvedFoundationModule, ctx: BuildContext) -> None:
            del node, ctx

    class SapFndBuilder(FoundationBuilder):
        plugin_id: ClassVar[str | None] = "cv_sap_fnd"
        variant_domain: ClassVar[str | None] = "sap"
        module_settings_schema_cls = DomSettings

        @classmethod
        def get_module_variant(cls, module_settings: Any) -> ModuleVariant | None:
            if isinstance(module_settings, DomSettings):
                return ModuleVariant("sap", module_settings.ver)
            return None

        def build(self, node: ResolvedFoundationModule, ctx: BuildContext) -> None:
            del node, ctx

    class FlatMid(FlatProductBuilder):
        plugin_id: ClassVar[str | None] = "cv_flat_mid"

    class SapVerCons(VersionedProductBuilder):
        plugin_id: ClassVar[str | None] = "cv_sap_ver_cons"
        variant_domain: ClassVar[str | None] = "sap"

    ns_dir = tmp_path / "cv_md_ns"
    for rel, manifest_obj, ts_obj in [
        ("foundations/crm", {"category": "foundation", "builder": "cv_crm_fnd"}, None),
        ("foundations/sap", {"category": "foundation", "builder": "cv_sap_fnd"}, None),
        (
            "products/mid",
            {
                "category": "consumption_product",
                "builder": "cv_flat_mid",
                "dependencies": {"up": {"modulePath": "cv_md_ns.foundations.crm"}},
            },
            {"t1": {"enabled": True}},
        ),
        (
            "products/sap_ver_dep",
            {
                "category": "consumption_product",
                "builder": "cv_sap_ver_cons",
                "dependencies": {
                    "mid": {
                        "modulePath": "cv_md_ns.products.mid",
                        "supportedVersions": ["ecc", "s4"],
                        "tables": {"ecc": ["t1"], "s4": ["t1"]},
                    }
                },
            },
            {"ecc": {"t1": {"enabled": True}}, "s4": {"t1": {"enabled": True}}},
        ),
    ]:
        d = ns_dir / rel
        d.mkdir(parents=True)
        (d / "manifest.yaml").write_text(yaml.safe_dump(manifest_obj), encoding="utf-8")
        if ts_obj is not None:
            (d / "definitions").mkdir()
            (d / "definitions" / "t1.js").write_text("// ok\n", encoding="utf-8")
            (d / "table_settings.default.yaml").write_text(yaml.safe_dump(ts_obj), encoding="utf-8")

    plugins = PluginOverrides(
        builders={
            "cv_crm_fnd": CrmFndBuilder,
            "cv_sap_fnd": SapFndBuilder,
            "cv_flat_mid": FlatMid,
            "cv_sap_ver_cons": SapVerCons,
        }
    )
    cat = ModuleCatalog.from_workspace_namespaces([("cv_md_ns", ns_dir)], config_dir=tmp_path)
    br = BuilderResolver(module_catalog=cat, plugin_overrides=plugins)

    # Broken 'crm' upstream -> flat mid -> 'sap' VersionedDependencyInfo consumer:
    # MUST NOT suppress missing 'sap' variant on 'sap_ver_dep'
    cfg_cross = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [{"name": "cv_md_ns", "path": str(ns_dir)}],
                "datasets": [
                    {"id": "raw", "projectId": "p", "datasetId": "raw"},
                    {"id": "tgt", "projectId": "p", "datasetId": "tgt"},
                ],
                "modules": {
                    "foundation": [
                        {
                            "moduleId": "crm1",
                            "modulePath": "cv_md_ns.foundations.crm",
                            "dataSourceId": "raw",
                            "external": True,
                            "moduleSettings": {"ver": ""},
                        }
                    ],
                    "product": [
                        {
                            "moduleId": "mid1",
                            "modulePath": "cv_md_ns.products.mid",
                            "dataTargetId": "tgt",
                            "dependencyBindings": {"up": "crm1"},
                        },
                        {
                            "moduleId": "sap1",
                            "modulePath": "cv_md_ns.products.sap_ver_dep",
                            "dataTargetId": "tgt",
                            "dependencyBindings": {"mid": "mid1"},
                        },
                    ],
                },
            }
        }
    )
    ws_cross = WorkspaceResolver.resolve(
        cfg_cross, config_dir=tmp_path, module_catalog=cat, builder_resolver=br
    )
    errs_cross = ConfigValidator.validate(ws_cross)
    assert any("crm1" in e for e in errs_cross)
    assert any(
        "module 'sap1' dependency 'mid' expects an upstream module providing a 'sap' variant" in e
        for e in errs_cross
    )

    # Broken 'sap' upstream -> flat mid -> 'sap' VersionedDependencyInfo consumer:
    # MUST suppress cascading missing 'sap' variant on 'sap1'
    cfg_same = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [{"name": "cv_md_ns", "path": str(ns_dir)}],
                "datasets": [
                    {"id": "raw", "projectId": "p", "datasetId": "raw"},
                    {"id": "tgt", "projectId": "p", "datasetId": "tgt"},
                ],
                "modules": {
                    "foundation": [
                        {
                            "moduleId": "sap_fnd1",
                            "modulePath": "cv_md_ns.foundations.sap",
                            "dataSourceId": "raw",
                            "external": True,
                            "moduleSettings": {"ver": ""},
                        }
                    ],
                    "product": [
                        {
                            "moduleId": "mid1",
                            "modulePath": "cv_md_ns.products.mid",
                            "dataTargetId": "tgt",
                            "dependencyBindings": {"up": "sap_fnd1"},
                        },
                        {
                            "moduleId": "sap1",
                            "modulePath": "cv_md_ns.products.sap_ver_dep",
                            "dataTargetId": "tgt",
                            "dependencyBindings": {"mid": "mid1"},
                        },
                    ],
                },
            }
        }
    )
    ws_same = WorkspaceResolver.resolve(
        cfg_same, config_dir=tmp_path, module_catalog=cat, builder_resolver=br
    )
    errs_same = ConfigValidator.validate(ws_same)
    assert len(errs_same) == 1
    assert "sap_fnd1" in errs_same[0]
    assert not any("sap1" in e for e in errs_same)
    LocalNamespaceFinder.reconcile(())


def test_pr584_high3_config_validator_purity_and_unbound_dependency_domains(
    tmp_path: pathlib.Path,
) -> None:
    """ConfigValidator has zero BuilderResolver/ModuleCatalog coupling on unbound edges."""
    import ast
    import inspect
    from typing import ClassVar

    import pydantic

    import common.services.config_validator as cv_mod
    from common.sdk import (
        BuildContext,
        FlatProductBuilder,
        FoundationBuilder,
        ModuleVariant,
    )
    from common.services.builder_resolver import BuilderResolver, PluginOverrides
    from common.services.module_catalog import ModuleCatalog
    from common.services.namespace_import import LocalNamespaceFinder
    from common.services.workspace_resolver import WorkspaceResolver

    # 1. AST & signature purity verification on src/common/services/config_validator.py
    cv_path = pathlib.Path(inspect.getfile(cv_mod)).resolve()
    tree = ast.parse(cv_path.read_text(encoding="utf-8"), filename=str(cv_path))
    forbidden_modules = {
        "common.services.builder_resolver",
        "common.services.module_catalog",
        "common.services.workspace_resolver",
        "common.utils.namespace_discovery",
    }
    forbidden_names = {
        "BuilderResolver",
        "ModuleCatalog",
        "WorkspaceResolver",
        "resolve_configured_namespaces",
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            assert node.module not in forbidden_modules
            for alias in node.names:
                assert alias.name not in forbidden_names
        elif isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name not in forbidden_modules

    sig = inspect.signature(ConfigValidator.validate)
    assert "builder_resolver" not in sig.parameters
    assert not hasattr(ConfigValidator, "_build_default_resolver")

    # 2. Multi-domain composite product with unbound versioned manifest dependencies
    class _DomainSettings(pydantic.BaseModel):
        ver: str

    class _SapFndBuilder(FoundationBuilder):
        plugin_id: ClassVar[str] = "cv_pure_sap_fnd"
        variant_domain: ClassVar[str] = "sap"
        module_settings_schema_cls = _DomainSettings

        @classmethod
        def get_module_variant(cls, module_settings: Any) -> ModuleVariant | None:
            if isinstance(module_settings, _DomainSettings) and module_settings.ver:
                return ModuleVariant("sap", module_settings.ver)
            return None

        def build(self, node: Any, ctx: BuildContext) -> None:
            del node, ctx

    class _CrmFndBuilder(FoundationBuilder):
        plugin_id: ClassVar[str] = "cv_pure_crm_fnd"
        variant_domain: ClassVar[str] = "crm"
        module_settings_schema_cls = _DomainSettings

        @classmethod
        def get_module_variant(cls, module_settings: Any) -> ModuleVariant | None:
            if isinstance(module_settings, _DomainSettings) and module_settings.ver:
                return ModuleVariant("crm", module_settings.ver)
            return None

        def build(self, node: Any, ctx: BuildContext) -> None:
            del node, ctx

    class _SapOnlyProdBuilder(FlatProductBuilder):
        plugin_id: ClassVar[str] = "cv_pure_sap_prod"
        variant_domain: ClassVar[str] = "sap"

    class _CrmOnlyProdBuilder(FlatProductBuilder):
        plugin_id: ClassVar[str] = "cv_pure_crm_prod"
        variant_domain: ClassVar[str] = "crm"

    ns_dir = tmp_path / "cv_pure_ns"
    for rel, yaml_text in {
        "foundations/sap": "category: foundation\nbuilder: cv_pure_sap_fnd\n",
        "foundations/crm": "category: foundation\nbuilder: cv_pure_crm_fnd\n",
        "products/sap_ecc_aux": "category: source_aligned_product\nbuilder: cv_pure_sap_prod\n",
        "products/crm_v2_aux": "category: source_aligned_product\nbuilder: cv_pure_crm_prod\n",
        "products/composite": (
            "category: consumption_product\n"
            "builder: flat_product\n"
            "dependencies:\n"
            "  sapBase:\n"
            "    modulePath: cv_pure_ns.foundations.sap\n"
            "  crmBase:\n"
            "    modulePath: cv_pure_ns.foundations.crm\n"
            "  sapEccOnly:\n"
            "    modulePath: cv_pure_ns.products.sap_ecc_aux\n"
            "    supportedVersions: [ecc]\n"
            "  crmV2Only:\n"
            "    modulePath: cv_pure_ns.products.crm_v2_aux\n"
            "    supportedVersions: [v2]\n"
        ),
    }.items():
        mod_dir = ns_dir / rel
        mod_dir.mkdir(parents=True, exist_ok=True)
        (mod_dir / "manifest.yaml").write_text(yaml_text, encoding="utf-8")

    (ns_dir / "products/composite/definitions").mkdir(parents=True, exist_ok=True)
    (ns_dir / "products/composite/definitions/comp_out.js").write_text("// ok\n", encoding="utf-8")
    (ns_dir / "products/composite/table_settings.default.yaml").write_text(
        "comp_out:\n  enabled: true\n",
        encoding="utf-8",
    )

    try:
        overrides = PluginOverrides(
            builders={
                "cv_pure_sap_fnd": _SapFndBuilder,
                "cv_pure_crm_fnd": _CrmFndBuilder,
                "cv_pure_sap_prod": _SapOnlyProdBuilder,
                "cv_pure_crm_prod": _CrmOnlyProdBuilder,
            }
        )
        cat = ModuleCatalog.from_workspace_namespaces([("cv_pure_ns", ns_dir)])
        br = BuilderResolver(module_catalog=cat, plugin_overrides=overrides)

        cfg = GlobalConfig.model_validate(
            {
                "data": {
                    "bigQueryLocation": "US",
                    "namespaces": [{"name": "cv_pure_ns", "path": str(ns_dir)}],
                    "datasets": [
                        {"id": "raw", "projectId": "p", "datasetId": "raw"},
                        {"id": "tgt", "projectId": "p", "datasetId": "tgt"},
                    ],
                    "modules": {
                        "foundation": [
                            {
                                "moduleId": "sap1",
                                "modulePath": "cv_pure_ns.foundations.sap",
                                "dataSourceId": "raw",
                                "external": True,
                                "moduleSettings": {"ver": "s4"},
                            },
                            {
                                "moduleId": "crm1",
                                "modulePath": "cv_pure_ns.foundations.crm",
                                "dataSourceId": "raw",
                                "external": True,
                                "moduleSettings": {"ver": "v2"},
                            },
                        ],
                        "product": [
                            {
                                "moduleId": "comp1",
                                "modulePath": "cv_pure_ns.products.composite",
                                "dataTargetId": "tgt",
                                "dependencyBindings": {
                                    "sapBase": "sap1",
                                    "crmBase": "crm1",
                                },
                            }
                        ],
                    },
                }
            }
        )

        ws = WorkspaceResolver.resolve(
            cfg,
            config_dir=tmp_path,
            module_catalog=cat,
            builder_resolver=br,
        )
        comp_mod = ws.products[0]
        assert dict(comp_mod.dependency_domains) == {
            "cv_pure_ns.foundations.sap": "sap",
            "cv_pure_ns.foundations.crm": "crm",
            "cv_pure_ns.products.sap_ecc_aux": "sap",
            "cv_pure_ns.products.crm_v2_aux": "crm",
        }

        # Reconcile namespaces away BEFORE calling ConfigValidator.validate(ws) to prove
        # ConfigValidator never touches filesystem / ModuleCatalog / BuilderResolver!
        LocalNamespaceFinder.reconcile(())
        errs = ConfigValidator.validate(ws)
        assert not any("sapEccOnly" in e for e in errs)
        assert len(errs) == 1
        assert "requires dependency 'crmV2Only'" in errs[0]
    finally:
        LocalNamespaceFinder.reconcile(())


def test_catalog_binding_schema_validation_on_empty_required_tables_and_online_has_schema(
    tmp_path: pathlib.Path,
) -> None:
    """2.2 regression: (a) empty `required_tables` dependency bound to invalid Analytics Hub or
    Lakehouse schema fails validation, and (b) `catalog_service.has_schema(target_id) == False`
    fails even when `cat.table_settings is not None`.
    """
    from unittest.mock import MagicMock

    from common.services.module_catalog import ModuleCatalog
    from common.services.namespace_import import LocalNamespaceFinder
    from common.services.workspace_resolver import WorkspaceResolver

    ns_dir = tmp_path / "cat_schema_ns"
    prod_dir = ns_dir / "products" / "empty_tables_consumer"
    prod_dir.mkdir(parents=True)
    (prod_dir / "manifest.yaml").write_text(
        "category: consumption_product\n"
        "builder: flat_product\n"
        "dependencies:\n"
        "  ahDep:\n"
        "    modulePath: ext.weather\n"
        "  lhDep:\n"
        "    modulePath: ext.erp\n",
        encoding="utf-8",
    )
    (prod_dir / "definitions").mkdir(parents=True)
    (prod_dir / "definitions" / "out_view.js").write_text("// ok\n", encoding="utf-8")
    (prod_dir / "table_settings.default.yaml").write_text(
        "out_view:\n  enabled: true\n",
        encoding="utf-8",
    )

    try:
        cat = ModuleCatalog.from_workspace_namespaces([("cat_schema_ns", ns_dir)])

        # (a) Empty `required_tables` (`tables` omitted -> `[]`) bound to `ah_wn.nonexistent_table`
        # and `lh_cat.bad_share.bad_schema` fails offline schema validation
        cfg_invalid = GlobalConfig.model_validate(
            {
                "data": {
                    "bigQueryLocation": "US",
                    "namespaces": [{"name": "cat_schema_ns", "path": str(ns_dir)}],
                    "datasets": [{"id": "tgt", "projectId": "p", "datasetId": "tgt"}],
                    "modules": {
                        "catalogs": [
                            {
                                "id": "ah_wn",
                                "type": "analytics_hub",
                                "connectionSettings": {
                                    "projectId": "p-ah",
                                    "datasetId": "wn_ds",
                                },
                                "bindsNamespaces": ["ext.weather"],
                                "inlineTableSettings": {"tables": ["valid_weather_tbl"]},
                            },
                            {
                                "id": "lh_cat",
                                "type": "lakehouse_delta_share",
                                "connectionSettings": {
                                    "projectId": "p-lh",
                                    "location": "US",
                                    "catalogId": "phys_cat",
                                    "shares": [{"shareId": "good_share"}],
                                },
                                "bindsNamespaces": ["ext.erp"],
                                "inlineTableSettings": {"tables": ["vbak"]},
                            },
                        ],
                        "products": [
                            {
                                "moduleId": "p_empty_req",
                                "modulePath": "cat_schema_ns.products.empty_tables_consumer",
                                "dataTargetId": "tgt",
                                "dependencyBindings": {
                                    "ahDep": "ah_wn.nonexistent_table",
                                    "lhDep": "lh_cat.bad_share.bad_schema",
                                },
                            }
                        ],
                    },
                }
            }
        )
        ws_invalid = WorkspaceResolver.resolve(cfg_invalid, config_dir=tmp_path, module_catalog=cat)
        errs_invalid = ConfigValidator.validate(ws_invalid)
        assert any("ah_wn.nonexistent_table" in e for e in errs_invalid), errs_invalid
        assert any("lh_cat.bad_share.bad_schema" in e for e in errs_invalid), errs_invalid

        # (b) `catalog_service.has_schema(target_id) == False` fails even when
        # `cat.table_settings is not None`
        cfg_online = GlobalConfig.model_validate(
            {
                "data": {
                    "bigQueryLocation": "US",
                    "namespaces": [{"name": "cat_schema_ns", "path": str(ns_dir)}],
                    "datasets": [{"id": "tgt", "projectId": "p", "datasetId": "tgt"}],
                    "modules": {
                        "catalogs": [
                            {
                                "id": "ah_wn",
                                "type": "analytics_hub",
                                "connectionSettings": {
                                    "projectId": "p-ah",
                                    "datasetId": "wn_ds",
                                },
                                "bindsNamespaces": ["ext.weather"],
                                "inlineTableSettings": {"tables": ["valid_weather_tbl"]},
                            },
                            {
                                "id": "lh_cat",
                                "type": "lakehouse_delta_share",
                                "connectionSettings": {
                                    "projectId": "p-lh",
                                    "location": "US",
                                    "catalogId": "phys_cat",
                                    "shares": [{"shareId": "good_share"}],
                                },
                                "bindsNamespaces": ["ext.erp"],
                                "inlineTableSettings": {"tables": ["vbak"]},
                            },
                        ],
                        "products": [
                            {
                                "moduleId": "p_online",
                                "modulePath": "cat_schema_ns.products.empty_tables_consumer",
                                "dataTargetId": "tgt",
                                "dependencyBindings": {
                                    "ahDep": "ah_wn.valid_weather_tbl",
                                    "lhDep": "lh_cat.good_share.missing_online_schema",
                                },
                            }
                        ],
                    },
                }
            }
        )
        ws_online = WorkspaceResolver.resolve(cfg_online, config_dir=tmp_path, module_catalog=cat)
        assert ConfigValidator.validate(ws_online) == []

        mock_cat_svc = MagicMock()
        mock_cat_svc.has_schema.side_effect = lambda binding: (
            binding != "lh_cat.good_share.missing_online_schema"
        )
        errs_online = ConfigValidator.validate(ws_online, catalog_service=mock_cat_svc)
        assert len(errs_online) == 1
        assert "lh_cat.good_share.missing_online_schema" in errs_online[0]
    finally:
        LocalNamespaceFinder.reconcile(())

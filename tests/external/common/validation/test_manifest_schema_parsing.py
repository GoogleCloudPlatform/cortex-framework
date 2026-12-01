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

import pydantic
import pytest

from common.schemas.manifest_schema import (
    ManifestConfig,
    ModuleDependencyInfo,
    VersionedDependencyInfo,
    get_dependency_type_tag,
)

pytestmark = pytest.mark.filterwarnings(
    "ignore:'type' .* in manifest.yaml is deprecated:DeprecationWarning"
)


def test_manifest_schema_versioned_rejects_list_for_tables_on_foundation_or_foundational_product():
    """Verify foundation/source_aligned_product manifests reject flat supportedVersions tables."""
    yaml_with_list_for_foundation = {
        "category": "foundation",
        "type": "test_product",
        "dependencies": {
            "erpModule": {
                "modulePath": "cortex.sap.foundations.sap",
                "supportedVersions": ["ecc", "s4"],
                "tables": ["t1"],
            }
        },
    }
    with pytest.raises(pydantic.ValidationError, match="must use sectioned tables"):
        ManifestConfig(**yaml_with_list_for_foundation)

    yaml_source_aligned_with_list = {
        "category": "source_aligned_product",
        "type": "test_product",
        "dependencies": {
            "erpModule": {
                "modulePath": "cortex.sap.foundations.sap",
                "supportedVersions": ["ecc", "s4"],
                "tables": ["t1"],
            }
        },
    }
    with pytest.raises(pydantic.ValidationError, match="must use sectioned tables"):
        ManifestConfig(**yaml_source_aligned_with_list)


def test_manifest_schema_versioned_accepts_nested_tables_common():
    """Verify VersionedDependencyInfo accepts nested 'common' tables."""
    yaml_with_common = {
        "category": "foundation",
        "type": "test_product",
        "dependencies": {
            "erpModule": {
                "modulePath": "cortex.sap.foundations.sap",
                "supportedVersions": ["ecc", "s4"],
                "tables": {"common": ["t1", "t2"]},
            }
        },
    }
    config = ManifestConfig(**yaml_with_common)
    dep = config.dependencies["erpModule"]
    assert isinstance(dep, VersionedDependencyInfo)
    assert dep.tables["common"] == ["t1", "t2"]


def test_manifest_schema_versioned_accepts_nested_tables_s4_ecc():
    """Verify VersionedDependencyInfo accepts nested 's4' and 'ecc' tables."""
    yaml_with_s4_ecc = {
        "category": "foundation",
        "type": "test_product",
        "dependencies": {
            "erpModule": {
                "modulePath": "cortex.sap.foundations.sap",
                "supportedVersions": ["ecc", "s4"],
                "tables": {"s4": ["t1"], "ecc": ["t2"]},
            }
        },
    }
    config = ManifestConfig(**yaml_with_s4_ecc)
    dep = config.dependencies["erpModule"]
    assert isinstance(dep, VersionedDependencyInfo)
    assert dep.tables["s4"] == ["t1"]
    assert dep.tables["ecc"] == ["t2"]


def test_manifest_schema_versioned_rejects_empty_tables_object():
    """Verify VersionedDependencyInfo rejects empty tables dict."""
    yaml_with_empty_tables = {
        "category": "foundation",
        "type": "test_product",
        "dependencies": {
            "erpModule": {
                "modulePath": "cortex.sap.foundations.sap",
                "supportedVersions": ["ecc", "s4"],
                "tables": {},
            }
        },
    }
    with pytest.raises(pydantic.ValidationError):
        ManifestConfig(**yaml_with_empty_tables)


def test_manifest_schema_versioned_rejects_empty_lists_in_tables():
    """Verify VersionedDependencyInfo rejects empty lists within tables dict."""
    yaml_with_empty_list = {
        "category": "foundation",
        "type": "test_product",
        "dependencies": {
            "erpModule": {
                "modulePath": "cortex.sap.foundations.sap",
                "supportedVersions": ["ecc", "s4"],
                "tables": {"common": []},
            }
        },
    }
    with pytest.raises(pydantic.ValidationError):
        ManifestConfig(**yaml_with_empty_list)


def test_manifest_schema_module_dependency_accepts_tables():
    """Verify ModuleDependencyInfo accepts flat tables."""
    yaml_with_generic = {
        "category": "foundation",
        "type": "test_product",
        "dependencies": {"genericModule": {"modulePath": "generic", "tables": ["t1", "t2"]}},
    }
    config = ManifestConfig(**yaml_with_generic)
    dep = config.dependencies["genericModule"]
    assert isinstance(dep, ModuleDependencyInfo)
    assert dep.tables == ["t1", "t2"]


def test_manifest_schema_module_dependency_rejects_empty_tables():
    """Verify ModuleDependencyInfo rejects empty tables list."""
    yaml_with_empty_generic = {
        "category": "foundation",
        "type": "test_product",
        "dependencies": {"genericModule": {"modulePath": "generic", "tables": []}},
    }
    with pytest.raises(pydantic.ValidationError):
        ManifestConfig(**yaml_with_empty_generic)


def test_manifest_schema_versioned_rejects_s4_only_with_ecc_tables():
    """Verify VersionedDependencyInfo rejects s4-only if ecc tables are provided."""
    yaml_with_contradiction = {
        "category": "foundation",
        "type": "test_product",
        "dependencies": {
            "erpModule": {
                "modulePath": "cortex.sap.foundations.sap",
                "supportedVersions": ["s4"],
                "tables": {"ecc": ["t1"]},
            }
        },
    }
    with pytest.raises(pydantic.ValidationError):
        ManifestConfig(**yaml_with_contradiction)


def test_manifest_schema_versioned_rejects_ecc_only_with_s4_tables():
    """Verify VersionedDependencyInfo rejects ecc-only if s4 tables are provided."""
    yaml_with_contradiction = {
        "category": "foundation",
        "type": "test_product",
        "dependencies": {
            "erpModule": {
                "modulePath": "cortex.sap.foundations.sap",
                "supportedVersions": ["ecc"],
                "tables": {"s4": ["t1"]},
            }
        },
    }
    with pytest.raises(pydantic.ValidationError):
        ManifestConfig(**yaml_with_contradiction)


def test_versioned_dependency_validator_rejects_ecc_tables_for_s4_only():
    """Test that specifying ECC tables while only supporting S4 raises an error."""
    bad_data = {
        "modulePath": "cortex.sap.foundations.sap",
        "supportedVersions": ["s4"],
        "tables": {"ecc": ["mseg"]},
    }

    with pytest.raises(pydantic.ValidationError) as exc_info:
        VersionedDependencyInfo(**bad_data)

    assert "Dependency provides ECC tables, but ECC is not in supported_versions" in str(
        exc_info.value
    )


def test_versioned_dependency_validator_accepts_valid_config():
    """Test that a valid VersionedDependencyInfo config passes validation."""
    good_data = {
        "modulePath": "cortex.sap.foundations.sap",
        "supportedVersions": ["s4", "ecc"],
        "tables": {"ecc": ["mseg"], "s4": ["matdoc"]},
    }

    parsed = VersionedDependencyInfo(**good_data)
    assert parsed.supported_versions == ["s4", "ecc"]


def test_manifest_schema_labels_valid():
    """Verify ManifestConfig accepts compliant GCP label keys and values."""
    valid_data = {
        "type": "sales_orders",
        "category": "source_aligned_product",
        "labels": {
            "line_of_business": "sales",
            "domain_module": ["mod_a", "mod_b"],
            "custom_env-1": "prod_1",
        },
    }
    cfg = ManifestConfig.model_validate(valid_data)
    assert cfg.labels == {
        "line_of_business": "sales",
        "domain_module": ["mod_a", "mod_b"],
        "custom_env-1": "prod_1",
    }


def test_manifest_schema_labels_rejects_invalid_key():
    """Verify ManifestConfig rejects label keys starting with digits or uppercase."""
    bad_key_data = {
        "type": "sales_orders",
        "category": "source_aligned_product",
        "labels": {
            "123_invalid": "value",
        },
    }
    with pytest.raises(pydantic.ValidationError) as excinfo:
        ManifestConfig.model_validate(bad_key_data)
    assert "Invalid label key '123_invalid'" in str(excinfo.value)

    bad_upper_data = {
        "type": "sales_orders",
        "category": "source_aligned_product",
        "labels": {
            "Line_Of_Business": "value",
        },
    }
    with pytest.raises(pydantic.ValidationError) as excinfo:
        ManifestConfig.model_validate(bad_upper_data)
    assert "Invalid label key 'Line_Of_Business'" in str(excinfo.value)


def test_manifest_schema_labels_rejects_invalid_value():
    """Verify ManifestConfig rejects non-compliant label values or empty lists."""
    bad_value_data = {
        "type": "sales_orders",
        "category": "source_aligned_product",
        "labels": {
            "line_of_business": "Sales Domain!",
        },
    }
    with pytest.raises(pydantic.ValidationError) as excinfo:
        ManifestConfig.model_validate(bad_value_data)
    assert "Invalid label value 'Sales Domain!'" in str(excinfo.value)

    empty_list_data = {
        "type": "sales_orders",
        "category": "source_aligned_product",
        "labels": {
            "line_of_business": [],
        },
    }
    with pytest.raises(pydantic.ValidationError) as excinfo:
        ManifestConfig.model_validate(empty_list_data)
    assert "must have a non-empty string or list value" in str(excinfo.value)


def test_get_dependency_type_tag_routes_versioned_and_module():
    """Verify discriminator routing across VersionedDependencyInfo and ModuleDependencyInfo."""
    assert (
        get_dependency_type_tag(
            {
                "modulePath": "cortex.sap.foundations.sap",
                "supportedVersions": ["ecc", "s4"],
                "tables": {"common": ["t001"]},
            }
        )
        == "versioned"
    )
    assert (
        get_dependency_type_tag(
            {
                "modulePath": "cortex.sap.products.general_ledger_accounts",
                "tables": ["general_ledger_accounts"],
            }
        )
        == "module"
    )
    assert (
        get_dependency_type_tag(
            {
                "modulePath": "cortex.sap.products.universal_journal",
                "supportedVersions": ["s4"],
                "tables": ["universal_journal_entry_line_items"],
            }
        )
        == "module"
    )
    assert (
        get_dependency_type_tag(
            {
                "modulePath": "cortex.sap.products.universal_journal",
                "supportedVersions": ["s4"],
            }
        )
        == "module"
    )


def test_manifest_schema_accepts_version_scoped_module_dependencies():
    """Verify consumption_product manifest parses version-scoped ModuleDependencyInfo entries."""
    manifest_data = {
        "category": "consumption_product",
        "type": "financial_statements",
        "builder": "versioned_product",
        "dependencies": {
            "generalLedgerAccounts": {
                "modulePath": "cortex.sap.products.general_ledger_accounts",
                "tables": ["general_ledger_accounts"],
            },
            "universalJournal": {
                "supportedVersions": ["s4"],
                "modulePath": "cortex.sap.products.universal_journal",
                "tables": ["universal_journal_entry_line_items"],
            },
            "generalLedgerItems": {
                "supportedVersions": ["ecc"],
                "modulePath": "cortex.sap.products.general_ledger_items",
                "tables": ["general_ledger_line_items"],
            },
        },
    }
    config = ManifestConfig.model_validate(manifest_data)
    assert isinstance(config.dependencies["generalLedgerAccounts"], ModuleDependencyInfo)

    uj_dep = config.dependencies["universalJournal"]
    assert isinstance(uj_dep, ModuleDependencyInfo)
    assert uj_dep.supported_versions == ["s4"]
    assert uj_dep.get_required_tables() == ["universal_journal_entry_line_items"]

    gli_dep = config.dependencies["generalLedgerItems"]
    assert isinstance(gli_dep, ModuleDependencyInfo)
    assert gli_dep.supported_versions == ["ecc"]
    assert gli_dep.get_required_tables() == ["general_ledger_line_items"]


def test_module_dependency_info_rejects_empty_supported_versions_or_tables():
    """Verify ModuleDependencyInfo rejects empty supportedVersions or empty tables lists."""
    with pytest.raises(pydantic.ValidationError, match="supported_versions cannot be empty"):
        ModuleDependencyInfo.model_validate(
            {
                "modulePath": "cortex.sap.products.universal_journal",
                "supportedVersions": [],
                "tables": ["universal_journal_entry_line_items"],
            }
        )

    with pytest.raises(pydantic.ValidationError, match="tables list cannot be empty"):
        ModuleDependencyInfo.model_validate(
            {
                "modulePath": "cortex.sap.products.universal_journal",
                "supportedVersions": ["s4"],
                "tables": [],
            }
        )

    with pytest.raises(
        pydantic.ValidationError,
        match="'common' is not a valid version in supportedVersions",
    ):
        ModuleDependencyInfo.model_validate(
            {
                "modulePath": "cortex.sap.products.universal_journal",
                "supportedVersions": ["common"],
                "tables": ["universal_journal_entry_line_items"],
            }
        )

    with pytest.raises(
        pydantic.ValidationError,
        match="'common' is not a valid version in supportedVersions",
    ):
        VersionedDependencyInfo.model_validate(
            {
                "modulePath": "cortex.sap.foundations.sap",
                "supportedVersions": ["common"],
                "tables": {"common": ["t001"]},
            }
        )


def test_manifest_and_dependency_schemas_forbid_unknown_keys():
    """Verify ManifestConfig and dependency schemas reject extra keys."""
    with pytest.raises(pydantic.ValidationError) as manifest_exc:
        ManifestConfig.model_validate(
            {
                "category": "source_aligned_product",
                "ownerEmails": ["owner@example.com"],
            }
        )
    assert manifest_exc.value.errors()[0]["type"] == "extra_forbidden"

    with pytest.raises(pydantic.ValidationError) as mod_dep_exc:
        ModuleDependencyInfo.model_validate(
            {
                "modulePath": "cortex.sap.products.customers",
                "tables": ["customers"],
                "unexpectedKey": True,
            }
        )
    assert mod_dep_exc.value.errors()[0]["type"] == "extra_forbidden"

    with pytest.raises(pydantic.ValidationError) as ver_dep_exc:
        VersionedDependencyInfo.model_validate(
            {
                "modulePath": "cortex.sap.foundations.sap",
                "supportedVersions": ["ecc"],
                "tables": {"ecc": ["t001"]},
                "unexpectedKey": "x",
            }
        )
    assert ver_dep_exc.value.errors()[0]["type"] == "extra_forbidden"


def test_manifest_deprecated_type_warns_and_validates_under_extra_forbid():
    """Verify deprecated 'type' warns and strips cleanly while unknown keys remain rejected."""
    with pytest.warns(DeprecationWarning, match="'type' .* in manifest.yaml is deprecated"):
        cfg = ManifestConfig.model_validate(
            {
                "category": "source_aligned_product",
                "type": "legacy_product",
                "displayName": "Legacy Product",
            }
        )
    assert cfg.display_name == "Legacy Product"

    with (
        pytest.warns(DeprecationWarning, match="'type' .* in manifest.yaml is deprecated"),
        pytest.raises(pydantic.ValidationError) as exc_info,
    ):
        ManifestConfig.model_validate(
            {
                "category": "source_aligned_product",
                "type": "legacy_product",
                "unknownField": 123,
            }
        )
    assert exc_info.value.errors()[0]["type"] == "extra_forbidden"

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

"""Tests for inlineTableSettings syntactic parsing and WorkspaceResolver schema validation."""

import pathlib

import pytest
from pydantic import ValidationError

from common.schemas.config_schema import (
    CatalogConfig,
    DataFoundationModuleConfig,
    DataProductModuleConfig,
    GlobalConfig,
)
from common.services.workspace_resolver import WorkspaceResolver

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]


def _resolve_single_module(foundation_list=None, product_list=None):
    cfg = GlobalConfig.model_validate(
        {
            "buildEnvironment": {"buildProjectId": "test-proj"},
            "data": {
                "bigQueryLocation": "US",
                "datasets": [
                    {"id": "src_ds", "projectId": "test-proj", "datasetId": "raw_ds"},
                    {"id": "tgt_ds", "projectId": "test-proj", "datasetId": "tgt_ds"},
                ],
                "modules": {
                    "foundations": foundation_list or [],
                    "products": product_list or [],
                },
            },
        }
    )
    return WorkspaceResolver.resolve(cfg, config_dir=REPO_ROOT / "config", workspace_root=REPO_ROOT)


def test_foundation_module_valid_inline_table_settings():
    config = DataFoundationModuleConfig.model_validate(
        {
            "moduleId": "sap_erp",
            "modulePath": "cortex.sap.foundations.sap",
            "dataSourceId": "sap_raw",
            "moduleSettings": {"sapVersion": "ecc", "mandt": "100"},
            "inlineTableSettings": {
                "ecc": [
                    {
                        "source": {"tableName": "KNA1"},
                        "target": {"tableName": "kna1"},
                    }
                ]
            },
        }
    )
    assert config.inline_table_settings is not None
    assert config.table_settings is None


def test_product_module_valid_inline_table_settings():
    config = DataProductModuleConfig.model_validate(
        {
            "moduleId": "sap_addresses",
            "modulePath": "cortex.sap.products.addresses",
            "dataTargetId": "product_target",
            "inlineTableSettings": {
                "ecc": {"KNA1": {"enabled": True, "materializationType": "table"}}
            },
        }
    )
    assert config.inline_table_settings is not None
    assert config.table_settings is None


def test_catalog_valid_inline_table_settings():
    config = CatalogConfig.model_validate(
        {
            "id": "cat1",
            "connectionSettings": {
                "catalogId": "c1",
                "projectId": "p1",
                "location": "us",
            },
            "inlineTableSettings": {
                "tables": ["tcurc"],
                "variants": {"s4": ["acdoca"]},
            },
        }
    )
    assert config.inline_table_settings is not None
    assert config.inline_table_settings.get_enabled_tables("s4") == {"tcurc", "acdoca"}
    assert config.table_settings is None

    with pytest.raises(ValidationError):
        CatalogConfig.model_validate(
            {
                "id": "cat_legacy",
                "connectionSettings": {
                    "catalogId": "c1",
                    "projectId": "p1",
                    "location": "us",
                },
                "inlineTableSettings": {
                    "common": [
                        {
                            "source": {"tableName": "tcurc"},
                            "target": {"tableName": "tcurc"},
                        }
                    ]
                },
            }
        )


def test_mutual_exclusivity_foundation_module():
    with pytest.raises(ValidationError) as exc_info:
        DataFoundationModuleConfig.model_validate(
            {
                "moduleId": "mod1",
                "modulePath": "cortex.sap.foundations.sap",
                "dataSourceId": "src",
                "tableSettings": "custom_table_settings.yaml",
                "inlineTableSettings": {
                    "ecc": [
                        {
                            "source": {"tableName": "KNA1"},
                            "target": {"tableName": "kna1"},
                        }
                    ]
                },
            }
        )
    assert "Cannot specify both 'tableSettings' and 'inlineTableSettings'" in str(exc_info.value)


def test_mutual_exclusivity_product_module():
    with pytest.raises(ValidationError) as exc_info:
        DataProductModuleConfig.model_validate(
            {
                "moduleId": "sap_addresses",
                "modulePath": "cortex.sap.products.addresses",
                "dataTargetId": "product_target",
                "tableSettings": "custom_table_settings.yaml",
                "inlineTableSettings": {"ecc": {"KNA1": {"enabled": True}}},
            }
        )
    assert "Cannot specify both 'tableSettings' and 'inlineTableSettings'" in str(exc_info.value)


def test_mutual_exclusivity_catalog():
    with pytest.raises(ValidationError) as exc_info:
        CatalogConfig.model_validate(
            {
                "id": "cat1",
                "connectionSettings": {
                    "catalogId": "c1",
                    "projectId": "p1",
                    "location": "us",
                },
                "tableSettings": "cat_table_settings.yaml",
                "inlineTableSettings": {"tables": ["tcurc"]},
            }
        )
    assert "Cannot specify both 'tableSettings' and 'inlineTableSettings'" in str(exc_info.value)


def test_foundation_module_invalid_inline_table_settings_format():
    ws = _resolve_single_module(
        foundation_list=[
            {
                "moduleId": "sap_erp",
                "modulePath": "cortex.sap.foundations.sap",
                "dataSourceId": "src_ds",
                "dataTargetId": "tgt_ds",
                "moduleSettings": {"sapVersion": "ecc"},
                "inlineTableSettings": {"ecc": "invalid_string_instead_of_list"},
            }
        ]
    )
    assert any("sap_erp" in err for err in ws.resolution_errors)


def test_product_module_invalid_inline_table_settings_format():
    ws = _resolve_single_module(
        foundation_list=[
            {
                "moduleId": "sap_erp",
                "modulePath": "cortex.sap.foundations.sap",
                "dataSourceId": "src_ds",
                "dataTargetId": "tgt_ds",
                "moduleSettings": {"sapVersion": "ecc"},
            }
        ],
        product_list=[
            {
                "moduleId": "sap_addresses",
                "modulePath": "cortex.sap.products.addresses",
                "dataTargetId": "tgt_ds",
                "dependencyBindings": {"sapModule": "sap_erp"},
                "inlineTableSettings": {"ecc": [{"invalid": "list_instead_of_dict"}]},
            }
        ],
    )
    assert any("sap_addresses" in err for err in ws.resolution_errors)


def test_sfdc_foundation_module_valid_inline_table_settings():
    ws = _resolve_single_module(
        foundation_list=[
            {
                "moduleId": "sfdc_crm",
                "modulePath": "cortex.sfdc.foundations.sfdc",
                "dataSourceId": "src_ds",
                "dataTargetId": "tgt_ds",
                "inlineTableSettings": [
                    {
                        "source": {"tableName": "Account", "isCdc": True},
                        "target": {"clusterDetails": {"columns": ["Id"]}},
                    },
                    {
                        "source": {"tableName": "RecordType", "isCdc": False},
                    },
                ],
            }
        ]
    )
    assert ws.resolution_errors == ()
    assert len(ws.foundations) == 1
    assert ws.foundations[0].get_enabled_tables() == {"account", "record_type", "recordtype"}


def test_sfdc_foundation_module_invalid_inline_table_settings_format():
    ws = _resolve_single_module(
        foundation_list=[
            {
                "moduleId": "sfdc_crm",
                "modulePath": "cortex.sfdc.foundations.sfdc",
                "dataSourceId": "src_ds",
                "dataTargetId": "tgt_ds",
                "inlineTableSettings": [{"invalidKey": "missing_source"}],
            }
        ]
    )
    assert any("sfdc_crm" in err for err in ws.resolution_errors)


def test_product_table_settings_base_rejects_duplicate_resolved_table_names():
    from common.schemas.table_settings_schema import (
        ProductTableItem,
        ProductTableSettingsBase,
    )

    class CustomProductSettings(ProductTableSettingsBase):
        tables: dict[str, ProductTableItem]

        def get_table_map(self, version: str | None = None) -> dict[str, ProductTableItem]:
            del version
            return self.tables

    with pytest.raises(ValidationError, match="same tableName: shared_orders"):
        CustomProductSettings.model_validate(
            {
                "tables": {
                    "orders_a": {"enabled": True, "tableName": "shared_orders"},
                    "orders_b": {"enabled": True, "tableName": "shared_orders"},
                }
            }
        )

    valid = CustomProductSettings.model_validate(
        {
            "tables": {
                "orders_a": {"enabled": True, "tableName": "shared_orders"},
                "orders_b": {"enabled": False, "tableName": "shared_orders"},
            }
        }
    )
    assert valid.get_enabled_tables() == {"shared_orders"}


def test_versioned_product_table_settings_iter_enabled_table_items_uses_merged_map():
    from common.schemas.table_settings_schema import VersionedProductTableSettings

    settings = VersionedProductTableSettings.model_validate(
        {
            "common": {"shared_tbl": {"enabled": True, "tableName": "PublishedShared"}},
            "ecc": {"ecc_tbl": {"enabled": True}, "disabled_tbl": {"enabled": False}},
            "s4": {"s4_tbl": {"enabled": True}},
        }
    )
    ecc_items = dict(settings.iter_enabled_table_items("ecc"))
    assert set(ecc_items.keys()) == {"PublishedShared", "ecc_tbl"}
    all_items = dict(settings.iter_enabled_table_items(None))
    assert set(all_items.keys()) == {"PublishedShared", "ecc_tbl", "s4_tbl"}

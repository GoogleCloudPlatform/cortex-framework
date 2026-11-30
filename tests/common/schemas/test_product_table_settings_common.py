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

"""Tests for product table settings common section semantics and WorkspaceResolver validation."""

import pathlib

import pytest
import yaml
from cortex.schemas.sfdc_schemas import SfdcProductTableSettings
from pydantic import ValidationError

from common.builders.sap_product_builder import SapProductBuilder
from common.schemas.config_schema import GlobalConfig
from common.schemas.sap_schemas import SapProductTableSettings
from common.schemas.table_settings_schema import (
    FlatProductTableSettings,
    GenericProductTableSettings,
    ProductTableItem,
    VersionedProductTableSettings,
    extract_enabled_tables,
    iter_enabled_product_table_items,
)
from common.services.config_loader import ConfigLoader
from common.services.workspace_resolver import WorkspaceResolver

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]


def test_product_table_settings_allows_disjoint_common_and_version_sections():
    settings = VersionedProductTableSettings.model_validate(
        {
            "common": {"Shared_Table": {"enabled": True, "materializationType": "view"}},
            "ecc": {"ecc_table": {"enabled": True}},
            "s4": {"s4_table": {"enabled": False}},
        }
    )

    assert settings.get_enabled_tables("ecc") == {"shared_table", "ecc_table"}
    assert settings.get_enabled_tables("ecc", lowercase=False) == {"Shared_Table", "ecc_table"}
    assert settings.get_enabled_tables("s4") == {"shared_table"}
    assert settings.get_enabled_tables("s4", lowercase=False) == {"Shared_Table"}

    flat_settings = GenericProductTableSettings.model_validate(
        {
            "MixedCase_Table": {"enabled": True},
            "Disabled_Table": {"enabled": False},
        }
    )
    assert flat_settings.get_enabled_tables() == {"mixedcase_table"}
    assert flat_settings.get_enabled_tables(lowercase=False) == {"MixedCase_Table"}


@pytest.mark.parametrize(
    ("payload", "expected_tables", "expected_sections"),
    [
        pytest.param(
            {
                "common": {"table1": {"enabled": True}},
                "s4": {"table1": {"enabled": False}},
            },
            ["table1"],
            ["s4"],
            id="exact_overlap_in_s4",
        ),
        pytest.param(
            {
                "common": {"Table1": {"enabled": True}},
                "ecc": {"table1": {"enabled": True}},
            },
            ["table1"],
            ["ecc"],
            id="case_insensitive_overlap_in_ecc",
        ),
        pytest.param(
            {
                "common": {"t1": {"enabled": True}, "t2": {"enabled": True}},
                "ecc": {"T1": {"enabled": False}},
                "s4": {"t2": {"enabled": False}},
            },
            ["t1", "t2"],
            ["ecc", "s4"],
            id="overlap_across_both_ecc_and_s4",
        ),
    ],
)
def test_product_table_settings_rejects_common_and_version_overlap(
    payload, expected_tables, expected_sections
):
    with pytest.raises(ValidationError) as exc_info:
        VersionedProductTableSettings.model_validate(payload)

    errors = exc_info.value.errors()
    assert len(errors) == 1
    assert errors[0]["type"] == "overlapping_common_and_version_tables"
    assert errors[0]["ctx"]["overlapping_tables"] == expected_tables
    assert errors[0]["ctx"]["sections"] == expected_sections


@pytest.mark.parametrize(
    ("schema_cls", "expected_label"),
    [
        (FlatProductTableSettings, "Flat"),
        (GenericProductTableSettings, "Generic"),
        (SfdcProductTableSettings, "SFDC"),
    ],
)
@pytest.mark.parametrize("section_key", ["common", "ecc", "s4", "Common", "ECC", "S4"])
def test_flat_product_schemas_reject_section_keys(schema_cls, expected_label, section_key):
    with pytest.raises(ValidationError) as exc_info:
        schema_cls.model_validate({section_key: {"my_table": {"materializationType": "table"}}})

    errors = exc_info.value.errors()
    assert len(errors) == 1
    assert errors[0]["type"] == "section_keys_not_allowed"
    assert errors[0]["ctx"]["product_label"] == expected_label
    assert errors[0]["ctx"]["section_keys"] == [section_key]


@pytest.mark.parametrize(
    "module_path",
    [
        "cortex_samples.sap_bdc.products.sales_performance",
        "cortex.sfdc.products.accounts",
    ],
)
def test_workspace_resolver_rejects_inline_section_keys_for_flat_products(module_path: str):
    cfg = GlobalConfig.model_validate(
        {
            "buildEnvironment": {"buildProjectId": "test-proj"},
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [
                    {"name": "cortex"},
                    {"name": "cortex_samples"},
                ],
                "datasets": [
                    {"id": "target_ds", "projectId": "test-proj", "datasetId": "target_ds"}
                ],
                "modules": {
                    "products": [
                        {
                            "moduleId": "mod_1",
                            "modulePath": module_path,
                            "dataTargetId": "target_ds",
                            "inlineTableSettings": {"common": {"my_table": {"enabled": True}}},
                        }
                    ]
                },
            },
        }
    )
    ws = WorkspaceResolver.resolve(cfg, config_dir=REPO_ROOT / "config", workspace_root=REPO_ROOT)
    assert any("mod_1" in err and "common" in err for err in ws.resolution_errors)


def test_workspace_resolver_rejects_section_keys_in_flat_product_default_settings(
    tmp_path: pathlib.Path,
):
    overlay_root = tmp_path / "cortex_overlay"
    module_dir = overlay_root / "sfdc" / "products" / "custom_pipeline"
    (module_dir / "definitions").mkdir(parents=True)
    (module_dir / "definitions" / "opportunity.js").write_text("// sql", encoding="utf-8")
    (module_dir / "manifest.yaml").write_text(
        yaml.dump(
            {
                "category": "source_aligned_product",
                "builder": "sfdc_product",
            }
        ),
        encoding="utf-8",
    )
    (module_dir / "table_settings.default.yaml").write_text(
        yaml.dump({"common": {"opportunity": {"enabled": True}}}),
        encoding="utf-8",
    )

    cfg = GlobalConfig.model_validate(
        {
            "buildEnvironment": {"buildProjectId": "test-proj"},
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [
                    {"name": "cortex", "path": str(overlay_root)},
                    {"name": "cortex"},
                ],
                "datasets": [{"id": "tgt", "projectId": "test-proj", "datasetId": "tgt"}],
                "modules": {
                    "products": [
                        {
                            "moduleId": "pipe_1",
                            "modulePath": "cortex.sfdc.products.custom_pipeline",
                            "dataTargetId": "tgt",
                        }
                    ]
                },
            },
        }
    )
    ws = WorkspaceResolver.resolve(cfg, config_dir=tmp_path, workspace_root=REPO_ROOT)
    assert any("pipe_1" in err and "SFDC" in err for err in ws.resolution_errors)


def test_config_loader_rejects_sectioned_table_settings_file_for_generic_product(
    tmp_path: pathlib.Path,
):
    module_dir = tmp_path / "acme" / "cross_domain" / "products" / "customer_360"
    (module_dir / "definitions").mkdir(parents=True)
    (module_dir / "definitions" / "customer_360.js").write_text("// sql", encoding="utf-8")
    (module_dir / "manifest.yaml").write_text(
        yaml.dump(
            {
                "category": "consumption_product",
                "builder": "generic_product",
                "dependencies": {},
            }
        ),
        encoding="utf-8",
    )
    custom_settings_path = tmp_path / "custom_settings.yaml"
    custom_settings_path.write_text(
        yaml.dump({"common": {"customer_360": {"enabled": True}}}),
        encoding="utf-8",
    )

    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        yaml.dump(
            {
                "buildEnvironment": {"buildProjectId": "test-proj"},
                "data": {
                    "bigQueryLocation": "US",
                    "namespaces": [{"name": "acme", "path": str(tmp_path / "acme")}],
                    "datasets": [
                        {
                            "id": "tgt_ds",
                            "projectId": "test-proj",
                            "datasetId": "tgt_dataset",
                        }
                    ],
                    "modules": {
                        "products": [
                            {
                                "moduleId": "cust_360",
                                "modulePath": "acme.cross_domain.products.customer_360",
                                "dataTargetId": "tgt_ds",
                                "tableSettings": str(custom_settings_path),
                            }
                        ]
                    },
                },
            }
        ),
        encoding="utf-8",
    )

    with pytest.warns(DeprecationWarning, match="flat_product"):
        is_valid, errors = ConfigLoader.load_and_validate(config_path)
    assert not is_valid
    assert any("cust_360" in err for err in errors)


def test_product_table_settings_rejects_extra_keys() -> None:
    with pytest.raises(ValidationError) as exc_info:
        SapProductTableSettings.model_validate({"ecc": {"t1": {}}, "unexpected_section": {}})
    assert any(err["type"] == "invalid_version_section" for err in exc_info.value.errors())

    with pytest.raises(ValidationError) as exc_info_flat:
        SapProductTableSettings.model_validate({"my_flat_table": {"enabled": True}})
    assert any(err["type"] == "invalid_version_section" for err in exc_info_flat.value.errors())


def test_product_table_item_rejects_duplicate_label_keys() -> None:
    with pytest.raises(
        ValidationError, match="Duplicate BigQueryLabel keys found in bigQueryLabels"
    ):
        SapProductTableSettings.model_validate(
            {
                "ecc": {
                    "t1": {
                        "bigQueryLabels": [
                            {"key": "line_of_business", "value": "sales"},
                            {"key": "line_of_business", "value": "manufacturing"},
                        ]
                    }
                }
            }
        )


def test_product_table_item_rejects_duplicate_dataform_tags() -> None:
    with pytest.raises(ValidationError, match="Duplicate entries found in dataformTags: sap"):
        SapProductTableSettings.model_validate(
            {
                "ecc": {
                    "t1": {
                        "dataformTags": [
                            "sap",
                            "sap",
                            "finance",
                            "sap_fi",
                            "source_aligned_product",
                            "transactional",
                            "hourly",
                        ]
                    }
                }
            }
        )


def test_extract_enabled_tables_and_iter_items_for_custom_models() -> None:
    import pydantic

    class CustomFlatRootSettings(pydantic.RootModel[dict[str, ProductTableItem]]):
        pass

    class CustomMethodSettings(pydantic.BaseModel):
        tables: list[str]

        def get_enabled_tables(
            self,
            version: str | None = None,
            *,
            lowercase: bool = True,
            include_source_aliases: bool = True,
        ) -> set[str]:
            del version, include_source_aliases
            return {t.lower() if lowercase else t for t in self.tables}

    class PlainCustomSettings(pydantic.BaseModel):
        bucket: str

    assert SapProductBuilder.table_settings_schema is SapProductTableSettings
    assert extract_enabled_tables(None) == set()
    assert list(iter_enabled_product_table_items(None)) == []

    root_model = CustomFlatRootSettings.model_validate(
        {
            "Orders_Raw": {"enabled": True, "tableName": "Orders_Published"},
            "Customers": {"enabled": True},
            "Archived": {"enabled": False},
        }
    )
    assert extract_enabled_tables(root_model, lowercase=False) == {
        "Orders_Published",
        "Customers",
    }
    assert extract_enabled_tables(root_model, lowercase=True) == {
        "orders_published",
        "customers",
    }
    items = list(iter_enabled_product_table_items(root_model))
    assert [name for name, _ in items] == ["Orders_Published", "Customers"]

    method_model = CustomMethodSettings(tables=["Sales_Fact"])
    assert extract_enabled_tables(method_model, lowercase=False) == {"Sales_Fact"}
    assert extract_enabled_tables(method_model, lowercase=True) == {"sales_fact"}

    plain_model = PlainCustomSettings(bucket="gs://demo")
    assert extract_enabled_tables(plain_model, lowercase=True) == set()
    assert list(iter_enabled_product_table_items(plain_model)) == []


def test_versioned_get_table_map_none_preserves_enabled_across_variants() -> None:
    """VersionedProductTableSettings.get_table_map(None) preserves enabled=True entries."""
    from common.schemas.table_settings_schema import (
        ProductTableSettingsBase,
        VersionedProductTableSettings,
        extract_product_table_map,
    )

    versioned = VersionedProductTableSettings.model_validate(
        {
            "s4": {"Orders": {"enabled": True, "tableName": "S4_Orders"}},
            "ecc": {"Orders": {"enabled": False, "tableName": "ECC_Orders"}},
        }
    )
    merged = versioned.get_table_map(version=None)
    assert merged["Orders"].enabled is True
    assert merged["Orders"].table_name == "S4_Orders"

    versioned_rev = VersionedProductTableSettings.model_validate(
        {
            "ecc": {"Orders": {"enabled": False, "tableName": "ECC_Orders"}},
            "s4": {"Orders": {"enabled": True, "tableName": "S4_Orders"}},
        }
    )
    merged_rev = versioned_rev.get_table_map(version=None)
    assert merged_rev["Orders"].enabled is True
    assert merged_rev["Orders"].table_name == "S4_Orders"

    class CustomBaseProductSettings(ProductTableSettingsBase):
        include_orders: bool = True

        def get_table_map(self, version: str | None = None) -> dict[str, ProductTableItem]:
            del version
            return {"Orders": ProductTableItem(enabled=self.include_orders, tableName="Pub_Orders")}

    custom = CustomBaseProductSettings.model_validate({"includeOrders": True})
    assert custom.get_enabled_tables(lowercase=False) == {"Pub_Orders"}
    assert custom.get_enabled_tables(lowercase=True) == {"pub_orders"}
    assert list(extract_product_table_map(custom)) == ["Orders"]


def test_product_table_settings_base_frozen_and_populate_by_name() -> None:
    """ProductTableSettingsBase supports Python field names + camelCase aliases and is frozen."""
    from common.schemas.table_settings_schema import ProductTableSettingsBase

    class DemoSettings(ProductTableSettingsBase):
        include_orders: bool = True

        def get_table_map(self, version: str | None = None) -> dict[str, ProductTableItem]:
            del version
            return {"orders": ProductTableItem(enabled=self.include_orders)}

    by_python = DemoSettings(include_orders=True)
    by_camel = DemoSettings.model_validate({"includeOrders": True})
    by_snake_dict = DemoSettings.model_validate({"include_orders": False})

    assert by_python.include_orders is True
    assert by_camel.include_orders is True
    assert by_snake_dict.include_orders is False

    with pytest.raises(ValidationError) as exc_frozen:
        by_python.include_orders = False  # type: ignore[misc]
    assert any(err["type"] == "frozen_instance" for err in exc_frozen.value.errors())

    with pytest.raises(ValidationError) as exc_extra:
        DemoSettings.model_validate({"includeOrders": True, "unknownExtra": 1})
    assert any(err["type"] == "extra_forbidden" for err in exc_extra.value.errors())


def test_flat_and_versioned_default_table_settings_validation_empty_and_none_schema(
    tmp_path: pathlib.Path,
) -> None:
    """Covers invalid default YAML, valid empty {} default YAML, and table_settings_schema=None."""
    from types import MappingProxyType
    from unittest.mock import MagicMock

    from common.builders.flat_product_builder import FlatProductBuilder
    from common.builders.versioned_product_builder import VersionedProductBuilder
    from common.errors import CortexConfigError
    from common.services.workspace_resolver import _EmptyTableSettings

    def _make_node(
        mod_dir: pathlib.Path,
        *,
        active_variant: str | None = None,
        table_settings: object = None,
    ) -> MagicMock:
        return MagicMock(
            module_id="demo_prod",
            module_dir=mod_dir,
            active_variant=active_variant,
            domain_variants=MappingProxyType({"sap": ("s4",)} if active_variant else {}),
            table_settings=table_settings,
        )

    # 1. Invalid table_settings.default.yaml raises CortexConfigError on BOTH builders
    bad_flat_dir = tmp_path / "bad_flat"
    bad_flat_dir.mkdir(parents=True)
    (bad_flat_dir / "table_settings.default.yaml").write_text(
        yaml.dump({"orders": {"materializationType": "BOGUS"}}),
        encoding="utf-8",
    )
    with pytest.raises(CortexConfigError, match="Invalid default table settings"):
        FlatProductBuilder().get_effective_table_settings(_make_node(bad_flat_dir))
    with pytest.raises(CortexConfigError, match="Invalid default table settings"):
        FlatProductBuilder().load_default_table_settings(_make_node(bad_flat_dir))

    bad_ver_dir = tmp_path / "bad_ver"
    bad_ver_dir.mkdir(parents=True)
    (bad_ver_dir / "table_settings.default.yaml").write_text(
        yaml.dump({"s4": {"orders": {"materializationType": "BOGUS"}}}),
        encoding="utf-8",
    )
    with pytest.raises(CortexConfigError, match="Invalid default table settings"):
        VersionedProductBuilder().get_effective_table_settings(
            _make_node(bad_ver_dir, active_variant="s4")
        )
    with pytest.raises(CortexConfigError, match="Invalid default table settings"):
        VersionedProductBuilder().load_default_table_settings(
            _make_node(bad_ver_dir, active_variant="s4")
        )

    # 2. Valid empty {} table_settings.default.yaml returns {} cleanly on BOTH builders
    empty_flat_dir = tmp_path / "empty_flat"
    empty_flat_dir.mkdir(parents=True)
    (empty_flat_dir / "table_settings.default.yaml").write_text("{}\n", encoding="utf-8")
    assert FlatProductBuilder().get_effective_table_settings(_make_node(empty_flat_dir)) == {}
    assert (
        FlatProductBuilder().get_effective_table_settings(
            _make_node(empty_flat_dir, table_settings=_EmptyTableSettings())
        )
        == {}
    )

    empty_ver_dir = tmp_path / "empty_ver"
    empty_ver_dir.mkdir(parents=True)
    (empty_ver_dir / "table_settings.default.yaml").write_text("{}\n", encoding="utf-8")
    assert (
        VersionedProductBuilder().get_effective_table_settings(
            _make_node(empty_ver_dir, active_variant="s4")
        )
        == {}
    )
    assert (
        VersionedProductBuilder().get_effective_table_settings(
            _make_node(
                empty_ver_dir,
                active_variant="s4",
                table_settings=_EmptyTableSettings(),
            )
        )
        == {}
    )

    # 3. Subclasses with table_settings_schema = None return {} cleanly without raising
    class NoSchemaFlatBuilder(FlatProductBuilder):
        table_settings_schema = None

    class NoSchemaVersionedBuilder(VersionedProductBuilder):
        table_settings_schema = None

    missing_dir = tmp_path / "no_defaults_dir"
    missing_dir.mkdir(parents=True)
    assert NoSchemaFlatBuilder().get_effective_table_settings(_make_node(missing_dir)) == {}
    assert NoSchemaFlatBuilder().load_default_table_settings(_make_node(missing_dir)) == {}
    assert (
        NoSchemaVersionedBuilder().get_effective_table_settings(
            _make_node(missing_dir, active_variant="s4")
        )
        == {}
    )
    assert (
        NoSchemaVersionedBuilder().load_default_table_settings(
            _make_node(missing_dir, active_variant="s4")
        )
        == {}
    )

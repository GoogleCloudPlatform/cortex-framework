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

"""Unit tests for SapProductBuilder, VersionedProductBuilder, and SAP variant resolution."""

from __future__ import annotations

import dataclasses
import json
import pathlib
import re
from types import MappingProxyType
from typing import Any
from unittest import mock

import pydantic
import pytest
import yaml

from common.builders.assertion_resolver import BlockingAssertions, SeverityPolicy
from common.builders.base import AssertionBuildContext, BuildContext
from common.builders.flat_product_builder import FlatProductBuilder
from common.builders.generic_product_builder import GenericProductBuilder
from common.builders.sap_product_builder import SapProductBuilder
from common.errors import CortexBuildError
from common.schemas.config_schema import DataProductModuleConfig, DatasetConfig, GlobalConfig
from common.schemas.enums import ConfigModuleCategory, ModuleCategory
from common.schemas.manifest_schema import ManifestConfig, VersionedDependencyInfo
from common.schemas.protocols import ProductTableSettingsProtocol, UpstreamSourceBindingProtocol
from common.schemas.sap_schemas import SapProductTableSettings
from common.schemas.table_settings_schema import (
    ClusterDetails,
    GenericProductTableSettings,
    ProductTableItem,
    VersionedProductTableSettings,
)
from common.schemas.workspace_schema import ResolvedProductModule
from common.services.config_validator import ConfigValidator
from common.services.workspace_resolver import WorkspaceResolver
from common.utils.dataform_js import DataformVar


class _DummySapUpstream:
    def __init__(self, ver: str = "s4") -> None:
        self._ver = ver

    def variant(self, domain: str | None) -> str | None:
        return self._ver if domain == "sap" else None

    def build_source_config(self, **kwargs: Any) -> dict[str, Any]:
        del kwargs
        return {"projectId": "source-proj", "datasetId": "source-ds", "tables": ["mara"]}


def _make_sap_manifest() -> ManifestConfig:
    return ManifestConfig(
        category=ModuleCategory.FOUNDATIONAL_PRODUCT,
        builder="cortex.sap_product",
        dependencies={
            "sapModule": VersionedDependencyInfo.model_validate(
                {
                    "supportedVersions": ["ecc", "s4"],
                    "modulePath": "cortex.sap.foundations.sap",
                    "tables": {"common": ["mara"]},
                }
            )
        },
    )


def _make_resolved_sap_product(
    *,
    module_id: str,
    module_dir: pathlib.Path,
    output_dir: pathlib.Path,
    module_path: str = "cortex.sap.products.material_ledger",
    sap_version: str | None = "s4",
    table_settings: ProductTableSettingsProtocol | None = None,
    table_settings_file: pathlib.Path | None = None,
    manifest: ManifestConfig | None = None,
    resolved_dependencies: dict[str, UpstreamSourceBindingProtocol] | None = None,
) -> tuple[ResolvedProductModule, BuildContext]:
    eff_manifest = manifest or _make_sap_manifest()
    if table_settings is None:
        if table_settings_file is not None and table_settings_file.exists():
            raw = yaml.safe_load(table_settings_file.read_text(encoding="utf-8")) or {}
            table_settings = SapProductTableSettings.model_validate(raw)
        else:
            table_settings = SapProductTableSettings.model_validate({"common": {}})

    deps = (
        resolved_dependencies
        if resolved_dependencies is not None
        else {"sapModule": _DummySapUpstream(sap_version or "s4")}
    )
    domain_variants: dict[str, frozenset[str]] = (
        {"sap": frozenset({sap_version})} if sap_version else {}
    )
    mod_cfg = DataProductModuleConfig.model_validate(
        {
            "moduleId": module_id,
            "modulePath": module_path,
            "dataTargetId": "tgt_ds",
            "dependencyBindings": {k: "erp" for k in deps},
        }
    )
    resolved_mod = ResolvedProductModule(
        module_id=module_id,
        module_path=module_path,
        namespace="cortex",
        enabled=True,
        category=eff_manifest.category,
        manifest=eff_manifest,
        module_dir=module_dir,
        namespace_root=module_dir.parent,
        definitions_dir=f"definitions/cortex/sap/products/{module_id}",
        builder_cls=SapProductBuilder,
        module_settings=None,
        table_settings=table_settings,
        table_settings_file=table_settings_file,
        domain_variants=MappingProxyType(domain_variants),
        resolved_dependencies=MappingProxyType(deps),
        config=mod_cfg,
        target_dataset=DatasetConfig(id="tgt_ds", projectId="proj", datasetId="ds"),
    )
    global_cfg = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "datasets": [{"id": "tgt_ds", "projectId": "proj", "datasetId": "ds"}],
                "modules": {"foundation": [], "product": []},
            }
        }
    )
    ws = mock.MagicMock()
    ws.global_config = global_cfg
    ws.workspace_root = module_dir.parent
    ctx = BuildContext(output_dir=output_dir, workspace=ws)
    return resolved_mod, ctx


def test_build_skips_disabled_tables(tmp_path: pathlib.Path) -> None:
    module_src_dir = tmp_path / "src"
    definitions_dir = module_src_dir / "definitions" / "s4"
    definitions_dir.mkdir(parents=True)

    (definitions_dir / "table1.js").write_text(
        "// ___MODULE_CONTEXT___\n// ___TABLE_CONFIG___\nconsole.log('table1');",
        encoding="utf-8",
    )
    (definitions_dir / "table2.js").write_text(
        "// ___MODULE_CONTEXT___\n// ___TABLE_CONFIG___\nconsole.log('table2');",
        encoding="utf-8",
    )

    table_settings_file = tmp_path / "table_settings.yaml"
    settings = {
        "s4": {
            "table1": {"enabled": True, "tags": ["tag1"]},
            "table2": {"enabled": False, "tags": ["tag2"]},
        }
    }
    table_settings_file.write_text(yaml.dump(settings), encoding="utf-8")

    output_dir = tmp_path / "dist"
    output_dir.mkdir()
    (module_src_dir / "annotations").mkdir()

    resolved_mod, ctx = _make_resolved_sap_product(
        module_id="sap_material_ledger",
        module_dir=module_src_dir,
        output_dir=output_dir,
        table_settings_file=table_settings_file,
    )
    SapProductBuilder().build(resolved_mod, ctx)

    mod_out = ctx.module_output_dir(resolved_mod)
    assert (mod_out / "table1.js").exists()
    assert not (mod_out / "table2.js").exists()
    assert "tag1" in (mod_out / "table1.js").read_text(encoding="utf-8")


def test_build_copies_all_enabled_tables_by_default(tmp_path: pathlib.Path) -> None:
    module_src_dir = tmp_path / "src"
    definitions_dir = module_src_dir / "definitions" / "s4"
    definitions_dir.mkdir(parents=True)

    (definitions_dir / "table1.js").write_text(
        "// ___MODULE_CONTEXT___\n// ___TABLE_CONFIG___\nconsole.log('table1');",
        encoding="utf-8",
    )
    (definitions_dir / "table2.js").write_text(
        "// ___MODULE_CONTEXT___\n// ___TABLE_CONFIG___\nconsole.log('table2');",
        encoding="utf-8",
    )

    table_settings_file = tmp_path / "table_settings.yaml"
    table_settings_file.write_text(yaml.dump({"common": {}}), encoding="utf-8")

    output_dir = tmp_path / "dist"
    output_dir.mkdir()
    (module_src_dir / "annotations").mkdir()

    resolved_mod, ctx = _make_resolved_sap_product(
        module_id="sap_material_ledger",
        module_dir=module_src_dir,
        output_dir=output_dir,
        table_settings_file=table_settings_file,
    )
    SapProductBuilder().build(resolved_mod, ctx)

    mod_out = ctx.module_output_dir(resolved_mod)
    assert (mod_out / "table1.js").exists()
    assert (mod_out / "table2.js").exists()


def test_build_injects_table_settings(tmp_path: pathlib.Path) -> None:
    module_src_dir = tmp_path / "src"
    definitions_dir = module_src_dir / "definitions" / "s4"
    definitions_dir.mkdir(parents=True)

    (definitions_dir / "table1.js").write_text(
        "// ___MODULE_CONTEXT___\n// ___TABLE_CONFIG___\nconsole.log('table1');",
        encoding="utf-8",
    )

    table_settings_file = tmp_path / "table_settings.yaml"
    settings = {
        "s4": {
            "table1": {
                "tags": ["custom_tag"],
                "materializationType": "table",
                "partitionDetails": {
                    "column": "date_field",
                    "partitionType": "time",
                    "dataType": "DATE",
                    "timeGrain": "day",
                },
                "clusterDetails": {"columns": ["id_field"]},
                "extraProperty": "extra_val",
            }
        }
    }
    table_settings_file.write_text(yaml.dump(settings), encoding="utf-8")

    output_dir = tmp_path / "dist"
    output_dir.mkdir()
    (module_src_dir / "annotations").mkdir()

    resolved_mod, ctx = _make_resolved_sap_product(
        module_id="sap_material_ledger",
        module_path="cortex.product.sap.material_ledger",
        module_dir=module_src_dir,
        output_dir=output_dir,
        table_settings_file=table_settings_file,
    )
    SapProductBuilder().build(resolved_mod, ctx)

    mod_out = ctx.module_output_dir(resolved_mod)
    content = (mod_out / "table1.js").read_text(encoding="utf-8")
    match = re.search(r"const tableConfig = (\{.*?\});", content, re.DOTALL)
    assert match is not None
    table_config = json.loads(match.group(1))

    assert table_config["tableName"] == "table1"
    assert table_config["tags"] == ["custom_tag"]
    assert table_config["materializationType"] == "table"
    assert table_config["extraProperty"] == "extra_val"
    assert table_config["partitionDetails"] == {
        "column": "date_field",
        "partitionType": "time",
        "dataType": "DATE",
        "timeGrain": "day",
    }
    assert "partitionBy" not in table_config["bigquery"]
    assert table_config["bigquery"]["clusterBy"] == ["id_field"]
    assert table_config["bigquery"]["labels"]["module_type"] == "material_ledger"
    assert table_config["bigquery"]["labels"]["module_id"] == "sap_material_ledger"
    assert (
        table_config["bigquery"]["labels"]["namespaced_module_type"]
        == "cortex_product_sap_material_ledger"
    )


def test_build_merges_common_and_version_settings(tmp_path: pathlib.Path) -> None:
    module_src_dir = tmp_path / "src"
    common_definitions_dir = module_src_dir / "definitions"
    s4_definitions_dir = common_definitions_dir / "s4"
    s4_definitions_dir.mkdir(parents=True)

    (common_definitions_dir / "common_table.js").write_text(
        "// ___MODULE_CONTEXT___\n// ___TABLE_CONFIG___\nconsole.log('common_table');",
        encoding="utf-8",
    )
    (s4_definitions_dir / "s4_table.js").write_text(
        "// ___MODULE_CONTEXT___\n// ___TABLE_CONFIG___\nconsole.log('s4_table');",
        encoding="utf-8",
    )

    table_settings_file = tmp_path / "table_settings.yaml"
    settings = {
        "common": {
            "common_table": {
                "dataformTags": ["common_tag"],
                "materializationType": "view",
            }
        },
        "s4": {"s4_table": {"dataformTags": ["s4_tag"]}},
    }
    table_settings_file.write_text(yaml.dump(settings), encoding="utf-8")

    output_dir = tmp_path / "dist"
    output_dir.mkdir()
    (module_src_dir / "annotations").mkdir()

    resolved_mod, ctx = _make_resolved_sap_product(
        module_id="sap_material_ledger",
        module_dir=module_src_dir,
        output_dir=output_dir,
        table_settings_file=table_settings_file,
    )
    SapProductBuilder().build(resolved_mod, ctx)

    mod_out = ctx.module_output_dir(resolved_mod)
    common_content = (mod_out / "common_table.js").read_text(encoding="utf-8")
    common_match = re.search(r"const tableConfig = (\{.*?\});", common_content, re.DOTALL)
    assert common_match is not None
    common_config = json.loads(common_match.group(1))
    assert common_config["tags"] == ["common_tag"]
    assert common_config["materializationType"] == "view"

    s4_content = (mod_out / "s4_table.js").read_text(encoding="utf-8")
    s4_match = re.search(r"const tableConfig = (\{.*?\});", s4_content, re.DOTALL)
    assert s4_match is not None
    s4_config = json.loads(s4_match.group(1))
    assert s4_config["tags"] == ["s4_tag"]
    assert s4_config["materializationType"] == "incremental"


def test_rejects_overlapping_common_and_version_table_settings() -> None:
    settings = {
        "common": {
            "table1": {
                "dataformTags": ["common_tag"],
                "materializationType": "view",
            }
        },
        "s4": {"table1": {"dataformTags": ["s4_tag"]}},
    }
    with pytest.raises(pydantic.ValidationError) as exc_info:
        SapProductTableSettings.model_validate(settings)

    cause_errors = exc_info.value.errors()
    assert len(cause_errors) == 1
    assert cause_errors[0]["type"] == "overlapping_common_and_version_tables"
    assert cause_errors[0]["ctx"]["overlapping_tables"] == ["table1"]
    assert cause_errors[0]["ctx"]["sections"] == ["s4"]


def test_build_injects_annotations(tmp_path: pathlib.Path) -> None:
    module_src_dir = tmp_path / "src"
    definitions_dir = module_src_dir / "definitions" / "s4"
    definitions_dir.mkdir(parents=True)

    (definitions_dir / "table1.js").write_text(
        "// ___MODULE_CONTEXT___\n// ___TABLE_CONFIG___\nconsole.log('table1');",
        encoding="utf-8",
    )

    table_settings_file = tmp_path / "table_settings.yaml"
    table_settings_file.write_text(yaml.dump({"common": {}}), encoding="utf-8")

    output_dir = tmp_path / "dist"
    output_dir.mkdir()

    s4_annotations_dir = module_src_dir / "annotations" / "s4"
    s4_annotations_dir.mkdir(parents=True)
    annotation_content = {
        "description": "Table description from S4 annotation file",
        "fields": [
            {"name": "col1", "description": "col1 description"},
            {"name": "col2", "description": "col2 description"},
        ],
    }
    (s4_annotations_dir / "table1.yaml").write_text(yaml.dump(annotation_content), encoding="utf-8")

    resolved_mod, ctx = _make_resolved_sap_product(
        module_id="sap_material_ledger",
        module_dir=module_src_dir,
        output_dir=output_dir,
        table_settings_file=table_settings_file,
    )
    SapProductBuilder().build(resolved_mod, ctx)

    mod_out = ctx.module_output_dir(resolved_mod)
    content = (mod_out / "table1.js").read_text(encoding="utf-8")
    match = re.search(r"const tableConfig = (\{.*?\});", content, re.DOTALL)
    assert match is not None
    table_config = json.loads(match.group(1))

    assert table_config["description"] == "Table description from S4 annotation file"
    assert table_config["columns"] == {
        "col1": "col1 description",
        "col2": "col2 description",
    }


def test_raises_validation_error_on_invalid_settings_format() -> None:
    with pytest.raises(pydantic.ValidationError):
        SapProductTableSettings.model_validate({"s4": [{"table1": {"enabled": True}}]})


def test_sap_product_builder_with_assertions(tmp_path: pathlib.Path) -> None:
    module_src_dir = tmp_path / "src"
    definitions_dir = module_src_dir / "definitions" / "s4"
    definitions_dir.mkdir(parents=True)

    (definitions_dir / "material_ledger.js").write_text(
        "// ___MODULE_CONTEXT___\n// ___TABLE_CONFIG___\n",
        encoding="utf-8",
    )

    template_file = module_src_dir / "assertions" / "check_ledger.sql"
    template_file.parent.mkdir(parents=True)
    template_file.write_text(
        "SELECT * FROM ${self()} WHERE balance > ${threshold}",
        encoding="utf-8",
    )

    table_settings_file = tmp_path / "table_settings.yaml"
    settings = {
        "s4": {
            "material_ledger": {
                "materializationType": "table",
                "assertions": {
                    "enabled": True,
                    "lookbackDays": 3,
                    "standardRules": [
                        {"ruleType": "non_null", "columns": ["matnr"], "blocking": True}
                    ],
                    "customRules": [
                        {
                            "name": "ledger_balance_check",
                            "templateFile": "assertions/check_ledger.sql",
                            "params": {"threshold": 0},
                            "blocking": True,
                        }
                    ],
                },
            }
        }
    }
    table_settings_file.write_text(yaml.dump(settings), encoding="utf-8")

    output_dir = tmp_path / "dist"
    output_dir.mkdir()
    (module_src_dir / "annotations").mkdir()

    resolved_mod, ctx = _make_resolved_sap_product(
        module_id="sap_material_ledger",
        module_dir=module_src_dir,
        output_dir=output_dir,
        table_settings_file=table_settings_file,
    )
    SapProductBuilder().build(resolved_mod, ctx)

    mod_out = ctx.module_output_dir(resolved_mod)
    content = (mod_out / "material_ledger.js").read_text(encoding="utf-8")
    match = re.search(r"const tableConfig = (\{.*?\});", content, re.DOTALL)
    assert match, f"tableConfig not found in content: {content}"
    config = json.loads(match.group(1))

    assert "assertions" in config
    assertions = config["assertions"]
    assert assertions["enabled"] is True
    assert len(assertions["standardRules"]) == 1
    assert assertions["standardRules"][0]["ruleType"] == "non_null"
    assert assertions["standardRules"][0]["columns"] == ["matnr"]

    assert len(assertions["customRules"]) == 1
    custom_rule = assertions["customRules"][0]
    assert custom_rule["name"] == "ledger_balance_check"
    assert custom_rule["sqlExpression"] == "SELECT * FROM ${self()} WHERE balance > 0"
    assert custom_rule["blocking"] is True


def test_sap_product_builder_emits_partition_details_in_table_config(
    tmp_path: pathlib.Path,
) -> None:
    module_src_dir = tmp_path / "src"
    definitions_dir = module_src_dir / "definitions" / "s4"
    definitions_dir.mkdir(parents=True)
    (definitions_dir / "material_ledger.js").write_text(
        "// ___MODULE_CONTEXT___\n// ___TABLE_CONFIG___\n",
        encoding="utf-8",
    )

    table_settings_file = tmp_path / "table_settings.yaml"
    settings = {
        "s4": {
            "material_ledger": {
                "materializationType": "incremental",
                "partitionDetails": {
                    "column": "created_date",
                    "partitionType": "time",
                    "dataType": "DATE",
                    "timeGrain": "MONTH",
                },
            }
        }
    }
    table_settings_file.write_text(yaml.dump(settings), encoding="utf-8")

    output_dir = tmp_path / "dist"
    output_dir.mkdir()
    (module_src_dir / "annotations").mkdir()

    resolved_mod, ctx = _make_resolved_sap_product(
        module_id="sap_material_ledger",
        module_dir=module_src_dir,
        output_dir=output_dir,
        table_settings_file=table_settings_file,
    )
    SapProductBuilder().build(resolved_mod, ctx)

    mod_out = ctx.module_output_dir(resolved_mod)
    content = (mod_out / "material_ledger.js").read_text(encoding="utf-8")
    match = re.search(r"const tableConfig = (\{.*?\});", content, re.DOTALL)
    assert match is not None
    config = json.loads(match.group(1))

    assert "partitionBy" not in config["bigquery"]
    assert config["partitionDetails"] == {
        "column": "created_date",
        "partitionType": "time",
        "dataType": "DATE",
        "timeGrain": "MONTH",
    }


def test_sap_product_builder_empty_cluster_columns_omitted() -> None:
    builder = SapProductBuilder()
    item = ProductTableItem(cluster_details=ClusterDetails(columns=[]))
    assert builder._get_cluster_config(item) == {}


def test_sap_product_builder_preserves_user_bigquery_block() -> None:
    builder = SapProductBuilder()
    t_config = ProductTableItem.model_validate(
        {
            "materializationType": "table",
            "partitionDetails": {
                "column": "date_field",
                "partitionType": "time",
                "dataType": "DATE",
                "timeGrain": "day",
            },
            "bigquery": {
                "requirePartitionFilter": True,
                "labels": {"custom_sap_label": "yes"},
            },
        }
    )

    table_config = builder.build_table_config(
        table_name="table1",
        t_config=t_config,
        module_id="sap_material_ledger",
        module_path="cortex.sap.products.material_ledger",
        manifest=_make_sap_manifest(),
    )

    assert table_config["bigquery"]["requirePartitionFilter"] is True
    assert "partitionBy" not in table_config["bigquery"]
    assert table_config["partitionDetails"] == {
        "column": "date_field",
        "partitionType": "time",
        "dataType": "DATE",
        "timeGrain": "day",
    }
    assert table_config["bigquery"]["labels"]["custom_sap_label"] == "yes"
    assert table_config["bigquery"]["labels"]["module_id"] == "sap_material_ledger"


def test_sap_build_table_config_omits_materialization_without_settings_entry() -> None:
    builder = SapProductBuilder()
    table_config = builder.build_table_config(
        table_name="unconfigured_table",
        t_config=None,
        module_id="sap_material_ledger",
        module_path="cortex.sap.products.material_ledger",
        manifest=_make_sap_manifest(),
    )
    assert "materializationType" not in table_config


def test_sap_build_table_config_entry_without_materialization_uses_schema_default() -> None:
    builder = SapProductBuilder()
    t_config = ProductTableItem.model_validate({"dataformTags": ["sap"]})

    table_config = builder.build_table_config(
        table_name="material_ledger_header",
        t_config=t_config,
        module_id="sap_material_ledger",
        module_path="cortex.sap.products.material_ledger",
        manifest=_make_sap_manifest(),
    )
    assert table_config["materializationType"] == "incremental"


def test_sap_version_dependent_steps_raise_when_active_variant_missing(
    tmp_path: pathlib.Path,
) -> None:
    module_src_dir = tmp_path / "src"
    module_src_dir.mkdir(parents=True)
    resolved_mod, _ = _make_resolved_sap_product(
        module_id="sap_material_ledger",
        module_dir=module_src_dir,
        output_dir=tmp_path / "dist",
        sap_version=None,
    )
    builder = SapProductBuilder()
    with pytest.raises(CortexBuildError, match="Active variant for domain 'sap'"):
        builder.get_effective_table_settings(resolved_mod)
    with pytest.raises(CortexBuildError, match="Active variant for domain 'sap'"):
        builder.discover_definitions(resolved_mod)


@pytest.mark.parametrize(
    "builder_cls", [SapProductBuilder, FlatProductBuilder, GenericProductBuilder]
)
def test_assertion_outputs_are_identical_across_product_builders(
    builder_cls: type[Any],
) -> None:
    t_config = ProductTableItem.model_validate(
        {
            "materializationType": "table",
            "partitionDetails": {"column": "budat", "partitionType": "time", "dataType": "DATE"},
            "assertions": {
                "standardRules": [{"ruleType": "non_null", "columns": ["matnr"]}],
            },
        }
    )
    context = AssertionBuildContext(
        module_id="mod", search_dirs=(), severity_policy=SeverityPolicy()
    )

    table_config = builder_cls().build_table_config(
        table_name="material_ledger",
        t_config=t_config,
        module_id="sap_material_ledger",
        module_path="cortex.sap.products.material_ledger",
        manifest=_make_sap_manifest(),
        assertion_context=context,
    )

    assert table_config["partitionDetails"] == {
        "column": "budat",
        "partitionType": "time",
        "dataType": "DATE",
    }
    assert table_config["assertions"]["standardRules"][0]["columns"] == ["matnr"]
    assert table_config["assertions"]["standardRules"][0]["blocking"] is False
    assert "dependencies" not in table_config


def test_product_table_item_table_name_and_enabled_tables() -> None:
    item_default = ProductTableItem.model_validate({"materializationType": "table"})
    assert item_default.table_name is None

    item_override = ProductTableItem.model_validate(
        {"tableName": "SalesOrders_V2", "materializationType": "table"}
    )
    assert item_override.table_name == "SalesOrders_V2"

    with pytest.raises(pydantic.ValidationError, match="tableName in product table settings"):
        ProductTableItem.model_validate({"tableName": "Invalid-Name!"})

    sectioned = VersionedProductTableSettings.model_validate(
        {
            "s4": {
                "stock_monthly_snapshots": {"materializationType": "incremental"},
                "stock_monthly_snapshots_legacy": {
                    "tableName": "StockMonthlySnapshots",
                    "materializationType": "view",
                },
                "disabled_table": {
                    "tableName": "DisabledTable",
                    "enabled": False,
                },
            }
        }
    )
    assert sectioned.get_enabled_tables("s4", lowercase=False) == {
        "stock_monthly_snapshots",
        "StockMonthlySnapshots",
    }
    assert sectioned.get_enabled_tables("s4", lowercase=True) == {
        "stock_monthly_snapshots",
        "stockmonthlysnapshots",
    }

    flat = GenericProductTableSettings.model_validate(
        {
            "sales_orders_v2": {
                "tableName": "SalesOrders_V2",
                "materializationType": "table",
            }
        }
    )
    assert flat.get_enabled_tables(lowercase=False) == {"SalesOrders_V2"}
    assert flat.get_enabled_tables(lowercase=True) == {"salesorders_v2"}


def test_build_distinguishes_same_dataset_snake_and_legacy_pascal_case_tables(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    module_src_dir = tmp_path / "src"
    common_defs = module_src_dir / "definitions"
    s4_defs = common_defs / "s4"
    s4_defs.mkdir(parents=True)

    (s4_defs / "stock_monthly_snapshots.js").write_text(
        "// ___MODULE_CONTEXT___\n// ___TABLE_CONFIG___\n"
        'publisher.publish("stock_monthly_snapshots", publishConfig);',
        encoding="utf-8",
    )
    (common_defs / "stock_monthly_snapshots_legacy.js").write_text(
        "// ___MODULE_CONTEXT___\n// ___TABLE_CONFIG___\n"
        'publisher.publish("stock_monthly_snapshots_legacy", publishConfig);',
        encoding="utf-8",
    )
    (s4_defs / "orders.js").write_text(
        "// ___MODULE_CONTEXT___\n// ___TABLE_CONFIG___\n"
        'publisher.publish("orders", publishConfig);',
        encoding="utf-8",
    )
    (common_defs / "orders_legacy.js").write_text(
        "// ___MODULE_CONTEXT___\n// ___TABLE_CONFIG___\n"
        'publisher.publish("orders_legacy", publishConfig);',
        encoding="utf-8",
    )

    (module_src_dir / "annotations").mkdir()

    table_settings_file = tmp_path / "table_settings.yaml"
    settings = {
        "s4": {
            "stock_monthly_snapshots": {"materializationType": "incremental"},
            "stock_monthly_snapshots_legacy": {
                "tableName": "StockMonthlySnapshots",
                "materializationType": "view",
            },
            "orders": {"materializationType": "incremental"},
            "orders_legacy": {
                "tableName": "Orders",
                "materializationType": "view",
            },
        }
    }
    table_settings_file.write_text(yaml.dump(settings), encoding="utf-8")

    output_dir = tmp_path / "dist"
    output_dir.mkdir()

    resolved_mod, ctx = _make_resolved_sap_product(
        module_id="sap_inventory_v6",
        module_dir=module_src_dir,
        output_dir=output_dir,
        table_settings_file=table_settings_file,
    )
    with caplog.at_level("WARNING"):
        SapProductBuilder().build(resolved_mod, ctx)

    assert "contain entries with no matching definition file" not in caplog.text

    mod_out = ctx.module_output_dir(resolved_mod)
    inc_cfg = json.loads(
        re.search(
            r"const tableConfig = (\{.*?\});",
            (mod_out / "stock_monthly_snapshots.js").read_text(encoding="utf-8"),
            re.DOTALL,
        ).group(1)  # type: ignore[union-attr]
    )
    assert inc_cfg["tableName"] == "stock_monthly_snapshots"
    assert inc_cfg["materializationType"] == "incremental"

    view_cfg = json.loads(
        re.search(
            r"const tableConfig = (\{.*?\});",
            (mod_out / "stock_monthly_snapshots_legacy.js").read_text(encoding="utf-8"),
            re.DOTALL,
        ).group(1)  # type: ignore[union-attr]
    )
    assert view_cfg["tableName"] == "StockMonthlySnapshots"
    assert view_cfg["materializationType"] == "view"

    orders_inc_cfg = json.loads(
        re.search(
            r"const tableConfig = (\{.*?\});",
            (mod_out / "orders.js").read_text(encoding="utf-8"),
            re.DOTALL,
        ).group(1)  # type: ignore[union-attr]
    )
    assert orders_inc_cfg["tableName"] == "orders"
    assert orders_inc_cfg["materializationType"] == "incremental"

    orders_view_cfg = json.loads(
        re.search(
            r"const tableConfig = (\{.*?\});",
            (mod_out / "orders_legacy.js").read_text(encoding="utf-8"),
            re.DOTALL,
        ).group(1)  # type: ignore[union-attr]
    )
    assert orders_view_cfg["tableName"] == "Orders"
    assert orders_view_cfg["materializationType"] == "view"


def test_build_resolves_published_table_name_for_assertions_and_settings(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    module_src_dir = tmp_path / "src"
    definitions_dir = module_src_dir / "definitions" / "s4"
    definitions_dir.mkdir(parents=True)

    for stem in ("sales_orders_v2", "sd_status_items", "sales_orders"):
        (definitions_dir / f"{stem}.js").write_text(
            "// ___MODULE_CONTEXT___\n// ___TABLE_CONFIG___\n"
            f'publisher.publish("{stem}", publishConfig);',
            encoding="utf-8",
        )

    s4_annotations_dir = module_src_dir / "annotations" / "s4"
    s4_annotations_dir.mkdir(parents=True)
    (s4_annotations_dir / "sales_orders_v2.yaml").write_text(
        yaml.dump(
            {
                "description": "Sales orders v2 compatibility table",
                "fields": [{"name": "SalesDocument_VBELN", "description": "Sales Document"}],
            }
        ),
        encoding="utf-8",
    )

    table_settings_file = tmp_path / "table_settings.yaml"
    settings = {
        "s4": {
            "sales_orders_v2": {
                "tableName": "SalesOrders_V2",
                "materializationType": "table",
                "assertions": {
                    "standardRules": [
                        {
                            "ruleType": "non_null",
                            "columns": ["SalesDocument_VBELN"],
                            "blocking": True,
                        }
                    ]
                },
            },
            "sd_status_items": {
                "tableName": "SDStatus_Items",
                "materializationType": "table",
                "assertions": {
                    "standardRules": [
                        {
                            "ruleType": "foreign_key",
                            "columns": ["SalesDocument_VBELN"],
                            "parentTable": "SalesOrders_V2",
                            "parentColumns": ["SalesDocument_VBELN"],
                        },
                        {
                            "ruleType": "foreign_key",
                            "name": "fk_sibling_by_published_name",
                            "columns": ["SalesDocument_VBELN"],
                            "parentTable": "SalesOrders",
                            "parentColumns": ["SalesDocument_VBELN"],
                        },
                    ]
                },
            },
            "sales_orders": {
                "tableName": "SalesOrders",
                "materializationType": "table",
            },
        }
    }
    table_settings_file.write_text(yaml.dump(settings), encoding="utf-8")

    output_dir = tmp_path / "dist"
    output_dir.mkdir()

    resolved_mod, ctx = _make_resolved_sap_product(
        module_id="sap_sales_v6",
        module_dir=module_src_dir,
        output_dir=output_dir,
        table_settings_file=table_settings_file,
    )
    with caplog.at_level("WARNING"):
        SapProductBuilder().build(resolved_mod, ctx)

    assert "contain entries with no matching definition file" not in caplog.text

    mod_out = ctx.module_output_dir(resolved_mod)
    content = (mod_out / "sales_orders_v2.js").read_text(encoding="utf-8")
    table_config = json.loads(
        re.search(r"const tableConfig = (\{.*?\});", content, re.DOTALL).group(1)  # type: ignore[union-attr]
    )

    assert table_config["tableName"] == "SalesOrders_V2"
    assert table_config["description"] == "Sales orders v2 compatibility table"
    assert table_config["columns"] == {"SalesDocument_VBELN": "Sales Document"}
    assert (
        table_config["assertions"]["standardRules"][0]["assertionName"]
        == "sap_sales_v6_SalesOrders_V2_assert_non_null_SalesDocument_VBELN"
    )

    sibling_content = (mod_out / "sales_orders.js").read_text(encoding="utf-8")
    sibling_cfg = json.loads(
        re.search(r"const tableConfig = (\{.*?\});", sibling_content, re.DOTALL).group(1)  # type: ignore[union-attr]
    )
    assert sibling_cfg["tableName"] == "SalesOrders"

    assert ctx.blocking_assertions == [
        BlockingAssertions(
            category=ConfigModuleCategory.PRODUCT,
            module_id="sap_sales_v6",
            table_name="SalesOrders_V2",
            assertion_names=("sap_sales_v6_SalesOrders_V2_assert_non_null_SalesDocument_VBELN",),
        )
    ]


def test_product_table_settings_rejects_duplicate_resolved_table_names() -> None:
    with pytest.raises(pydantic.ValidationError, match="resolve to the same tableName"):
        SapProductTableSettings.model_validate(
            {
                "s4": {
                    "Orders": {"materializationType": "table"},
                    "orders_legacy": {"tableName": "Orders", "materializationType": "view"},
                }
            }
        )

    with pytest.raises(pydantic.ValidationError, match="resolve to the same tableName"):
        SapProductTableSettings.model_validate(
            {
                "common": {"Orders": {"materializationType": "table"}},
                "s4": {"orders_legacy": {"tableName": "Orders", "materializationType": "view"}},
            }
        )

    valid = SapProductTableSettings.model_validate(
        {
            "s4": {
                "Orders": {"materializationType": "table"},
                "orders_legacy": {
                    "tableName": "Orders",
                    "enabled": False,
                    "materializationType": "view",
                },
            }
        }
    )
    assert valid.root["s4"] is not None

    with pytest.raises(pydantic.ValidationError, match="resolve to the same tableName"):
        GenericProductTableSettings.model_validate(
            {
                "Orders": {"materializationType": "table"},
                "orders_legacy": {"tableName": "Orders", "materializationType": "view"},
            }
        )


def test_build_preserves_default_table_names_with_partial_inline_settings(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    module_src_dir = tmp_path / "src"
    definitions_dir = module_src_dir / "definitions" / "s4"
    definitions_dir.mkdir(parents=True)

    for stem in ("sales_orders_v2", "deliveries_v2", "stock_monthly_snapshots_pe"):
        (definitions_dir / f"{stem}.js").write_text(
            "// ___MODULE_CONTEXT___\n// ___TABLE_CONFIG___\n"
            f'publisher.publish("{stem}", publishConfig);',
            encoding="utf-8",
        )

    default_settings = {
        "s4": {
            "sales_orders_v2": {"tableName": "SalesOrders_V2", "materializationType": "table"},
            "deliveries_v2": {"tableName": "Deliveries_V2", "materializationType": "table"},
            "stock_monthly_snapshots_pe": {
                "tableName": "StockMonthlySnapshots",
                "materializationType": "table",
            },
        }
    }
    (module_src_dir / "table_settings.default.yaml").write_text(
        yaml.dump(default_settings), encoding="utf-8"
    )

    inline_ts = SapProductTableSettings.model_validate(
        {
            "s4": {
                "sales_orders_v2": {"materializationType": "view"},
                "StockMonthlySnapshots": {"materializationType": "view"},
            }
        }
    )

    (module_src_dir / "annotations").mkdir(parents=True)
    output_dir = tmp_path / "dist"
    output_dir.mkdir()

    resolved_mod, ctx = _make_resolved_sap_product(
        module_id="sap_sales_v6",
        module_dir=module_src_dir,
        output_dir=output_dir,
        table_settings=inline_ts,
    )
    with caplog.at_level("WARNING"):
        SapProductBuilder().build(resolved_mod, ctx)

    assert "contain entries with no matching definition file" not in caplog.text

    mod_out = ctx.module_output_dir(resolved_mod)
    expected = {
        "sales_orders_v2.js": ("SalesOrders_V2", "view"),
        "stock_monthly_snapshots_pe.js": ("StockMonthlySnapshots", "view"),
        "deliveries_v2.js": ("Deliveries_V2", "table"),
    }
    for filename, (exp_name, exp_mat) in expected.items():
        content = (mod_out / filename).read_text(encoding="utf-8")
        cfg = json.loads(
            re.search(r"const tableConfig = (\{.*?\});", content, re.DOTALL).group(1)  # type: ignore[union-attr]
        )
        assert cfg["tableName"] == exp_name
        assert cfg.get("materializationType") == exp_mat


def test_build_annotation_fallback_does_not_steal_sibling_stem_annotations(
    tmp_path: pathlib.Path,
) -> None:
    module_src_dir = tmp_path / "src"
    definitions_dir = module_src_dir / "definitions" / "s4"
    definitions_dir.mkdir(parents=True)

    (definitions_dir / "orders.js").write_text(
        "// ___MODULE_CONTEXT___\n// ___TABLE_CONFIG___\n",
        encoding="utf-8",
    )
    (definitions_dir / "orders_legacy.js").write_text(
        "// ___MODULE_CONTEXT___\n// ___TABLE_CONFIG___\n",
        encoding="utf-8",
    )

    s4_annotations_dir = module_src_dir / "annotations" / "s4"
    s4_annotations_dir.mkdir(parents=True)
    (s4_annotations_dir / "orders.yaml").write_text(
        yaml.dump(
            {
                "description": "Annotations belonging strictly to orders.js",
                "fields": [{"name": "order_id", "description": "Order ID"}],
            }
        ),
        encoding="utf-8",
    )

    table_settings_file = tmp_path / "table_settings.yaml"
    table_settings_file.write_text(
        yaml.dump(
            {
                "s4": {
                    "orders": {"materializationType": "table"},
                    "orders_legacy": {"tableName": "Orders", "materializationType": "view"},
                }
            }
        ),
        encoding="utf-8",
    )

    output_dir = tmp_path / "dist"
    output_dir.mkdir()

    resolved_mod, ctx = _make_resolved_sap_product(
        module_id="sap_orders",
        module_dir=module_src_dir,
        output_dir=output_dir,
        table_settings_file=table_settings_file,
    )
    SapProductBuilder().build(resolved_mod, ctx)

    mod_out = ctx.module_output_dir(resolved_mod)
    orders_cfg = json.loads(
        re.search(
            r"const tableConfig = (\{.*?\});",
            (mod_out / "orders.js").read_text(encoding="utf-8"),
            re.DOTALL,
        ).group(1)  # type: ignore[union-attr]
    )
    assert orders_cfg["tableName"] == "orders"
    assert orders_cfg["description"] == "Annotations belonging strictly to orders.js"

    legacy_cfg = json.loads(
        re.search(
            r"const tableConfig = (\{.*?\});",
            (mod_out / "orders_legacy.js").read_text(encoding="utf-8"),
            re.DOTALL,
        ).group(1)  # type: ignore[union-attr]
    )
    assert legacy_cfg["tableName"] == "Orders"
    assert "description" not in legacy_cfg
    assert "columns" not in legacy_cfg


def test_financial_statements_version_scoped_dependencies_via_workspace_resolver(
    tmp_path: pathlib.Path,
) -> None:
    """Verifies S/4 vs ECC optional version-scoped dependencies and conflict detection."""
    ns_dir = tmp_path / "custom_fin"
    fin_dir = ns_dir / "sap" / "products" / "financial_statements"
    fin_dir.mkdir(parents=True)
    (fin_dir / "manifest.yaml").write_text(
        yaml.dump(
            {
                "category": "consumption_product",
                "builder": "sap_product",
                "dependencies": {
                    "sapGeneralLedgerAccounts": {
                        "modulePath": "cortex.sap.products.general_ledger_accounts",
                        "tables": ["general_ledger_accounts"],
                    },
                    "sapUniversalJournal": {
                        "supportedVersions": ["s4"],
                        "modulePath": "cortex.sap.products.universal_journal",
                        "tables": ["universal_journal_entry_line_items"],
                    },
                    "sapGeneralLedgerItems": {
                        "supportedVersions": ["ecc"],
                        "modulePath": "cortex.sap.products.general_ledger_items",
                        "tables": ["general_ledger_line_items"],
                    },
                },
            }
        ),
        encoding="utf-8",
    )
    (fin_dir / "table_settings.default.yaml").write_text(
        yaml.dump({"common": {"financial_statements": {"materializationType": "view"}}}),
        encoding="utf-8",
    )
    namespaces = [{"name": "cortex"}, {"name": "custom_fin", "path": str(ns_dir)}]
    datasets = [
        {"id": "raw_ds", "projectId": "p", "datasetId": "raw"},
        {"id": "cdc_ds", "projectId": "p", "datasetId": "cdc"},
        {"id": "prod_ds", "projectId": "p", "datasetId": "prod"},
    ]

    # 1. S/4 succeeds when ECC dependency is omitted
    cfg_s4 = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "datasets": datasets,
                "namespaces": namespaces,
                "modules": {
                    "foundation": [
                        {
                            "moduleId": "erp",
                            "modulePath": "cortex.sap.foundations.sap",
                            "dataSourceId": "raw_ds",
                            "dataTargetId": "cdc_ds",
                            "moduleSettings": {"sapVersion": "s4", "mandt": "100"},
                        }
                    ],
                    "product": [
                        {
                            "moduleId": "sap_gl_accounts",
                            "modulePath": "cortex.sap.products.general_ledger_accounts",
                            "dataTargetId": "prod_ds",
                            "dependencyBindings": {"sapModule": "erp"},
                        },
                        {
                            "moduleId": "sap_universal_journal",
                            "modulePath": "cortex.sap.products.universal_journal",
                            "dataTargetId": "prod_ds",
                            "dependencyBindings": {"sapModule": "erp"},
                        },
                        {
                            "moduleId": "sap_financial_statements",
                            "modulePath": "custom_fin.sap.products.financial_statements",
                            "dataTargetId": "prod_ds",
                            "dependencyBindings": {
                                "sapGeneralLedgerAccounts": "sap_gl_accounts",
                                "sapUniversalJournal": "sap_universal_journal",
                            },
                        },
                    ],
                },
            }
        }
    )
    ws_s4 = WorkspaceResolver.resolve(cfg_s4, config_dir=tmp_path)
    fin_mod = ws_s4.get_module("sap_financial_statements")
    assert fin_mod is not None
    assert fin_mod.active_variant == "s4"
    assert ConfigValidator.validate(ws_s4) == []

    # 2. Missing active S/4 dependency fails validation
    cfg_missing = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "datasets": datasets,
                "namespaces": namespaces,
                "modules": {
                    "foundation": [
                        {
                            "moduleId": "erp",
                            "modulePath": "cortex.sap.foundations.sap",
                            "dataSourceId": "raw_ds",
                            "dataTargetId": "cdc_ds",
                            "moduleSettings": {"sapVersion": "s4", "mandt": "100"},
                        }
                    ],
                    "product": [
                        {
                            "moduleId": "sap_gl_accounts",
                            "modulePath": "cortex.sap.products.general_ledger_accounts",
                            "dataTargetId": "prod_ds",
                            "dependencyBindings": {"sapModule": "erp"},
                        },
                        {
                            "moduleId": "sap_financial_statements",
                            "modulePath": "custom_fin.sap.products.financial_statements",
                            "dataTargetId": "prod_ds",
                            "dependencyBindings": {
                                "sapGeneralLedgerAccounts": "sap_gl_accounts",
                            },
                        },
                    ],
                },
            }
        }
    )
    ws_missing = WorkspaceResolver.resolve(cfg_missing, config_dir=tmp_path)
    errs_missing = ConfigValidator.validate(ws_missing)
    assert any("sapUniversalJournal" in e for e in errs_missing)

    # 3. Conflicting ECC + S/4 upstream SAP versions rejected on SapProductBuilder
    cfg_conflict = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "datasets": datasets,
                "namespaces": namespaces,
                "modules": {
                    "foundation": [
                        {
                            "moduleId": "erp_s4",
                            "modulePath": "cortex.sap.foundations.sap",
                            "dataSourceId": "raw_ds",
                            "dataTargetId": "cdc_ds",
                            "moduleSettings": {"sapVersion": "s4", "mandt": "100"},
                        },
                        {
                            "moduleId": "erp_ecc",
                            "modulePath": "cortex.sap.foundations.sap",
                            "dataSourceId": "raw_ds",
                            "dataTargetId": "cdc_ds",
                            "moduleSettings": {"sapVersion": "ecc", "mandt": "100"},
                        },
                    ],
                    "product": [
                        {
                            "moduleId": "sap_gl_accounts",
                            "modulePath": "cortex.sap.products.general_ledger_accounts",
                            "dataTargetId": "prod_ds",
                            "dependencyBindings": {"sapModule": "erp_s4"},
                        },
                        {
                            "moduleId": "sap_universal_journal",
                            "modulePath": "cortex.sap.products.universal_journal",
                            "dataTargetId": "prod_ds",
                            "dependencyBindings": {"sapModule": "erp_s4"},
                        },
                        {
                            "moduleId": "sap_gl_items_ecc",
                            "modulePath": "cortex.sap.products.general_ledger_items",
                            "dataTargetId": "prod_ds",
                            "dependencyBindings": {"sapModule": "erp_ecc"},
                        },
                        {
                            "moduleId": "sap_financial_statements",
                            "modulePath": "custom_fin.sap.products.financial_statements",
                            "dataTargetId": "prod_ds",
                            "dependencyBindings": {
                                "sapGeneralLedgerAccounts": "sap_gl_accounts",
                                "sapUniversalJournal": "sap_universal_journal",
                                "sapGeneralLedgerItems": "sap_gl_items_ecc",
                            },
                        },
                    ],
                },
            }
        }
    )
    ws_conflict = WorkspaceResolver.resolve(cfg_conflict, config_dir=tmp_path)
    errs_conflict = ConfigValidator.validate(ws_conflict)
    assert any("different 'sap' variants" in e for e in errs_conflict)


def test_sap_product_builder_registers_module_settings_in_config_entry(
    tmp_path: pathlib.Path,
) -> None:
    module_src_dir = tmp_path / "src"
    definitions_dir = module_src_dir / "definitions" / "s4"
    definitions_dir.mkdir(parents=True)
    (definitions_dir / "material_ledger.js").write_text(
        "// ___MODULE_CONTEXT___\n// ___TABLE_CONFIG___\n",
        encoding="utf-8",
    )
    (module_src_dir / "annotations").mkdir()
    table_settings_file = tmp_path / "table_settings.yaml"
    table_settings_file.write_text(
        yaml.dump({"s4": {"material_ledger": {"materializationType": "view"}}}),
        encoding="utf-8",
    )
    output_dir = tmp_path / "dist"
    output_dir.mkdir()

    resolved_mod, ctx = _make_resolved_sap_product(
        module_id="sap_compat_ap",
        module_dir=module_src_dir,
        output_dir=output_dir,
        table_settings_file=table_settings_file,
    )
    resolved_with_ms = dataclasses.replace(
        resolved_mod,
        module_settings=MappingProxyType(
            {
                "targetCurrencies": ["EUR", "CHF"],
                "rateType": "P",
                "paymentDocTypes": ["KZ"],
            }
        ),
    )

    SapProductBuilder().build(resolved_with_ms, ctx)

    entry = ctx.config_entries[ConfigModuleCategory.PRODUCT.value]["sap_compat_ap"]
    ms_var = entry["moduleSettings"]
    assert isinstance(ms_var, DataformVar)
    assert ms_var.fallbacks == []
    assert ms_var.value == {
        "targetCurrencies": ["EUR", "CHF"],
        "rateType": "P",
        "paymentDocTypes": ["KZ"],
    }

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

"""Unit tests for FlatProductBuilder and legacy `sap_bdc_product` alias."""

from __future__ import annotations

import json
import pathlib
import re
from types import MappingProxyType
from typing import Any
from unittest import mock

import pydantic
import pytest
import yaml

from common.builders.base import BuildContext
from common.builders.flat_product_builder import FlatProductBuilder
from common.schemas.config_schema import DataProductModuleConfig, DatasetConfig, GlobalConfig
from common.schemas.enums import ModuleCategory
from common.schemas.manifest_schema import ManifestConfig, ModuleDependencyInfo
from common.schemas.table_settings_schema import (
    ClusterDetails,
    FlatProductTableSettings,
    ProductTableItem,
)
from common.schemas.workspace_schema import ResolvedProductModule
from common.services.builder_resolver import BuilderResolver


class _DummyUpstreamBinding:
    def variant(self, domain: str | None) -> str | None:
        del domain
        return None

    def build_source_config(self, **kwargs: Any) -> dict[str, Any]:
        del kwargs
        return {"projectId": "p", "datasetId": "d", "tables": ["customer"]}


def _make_manifest() -> ManifestConfig:
    return ManifestConfig(
        category=ModuleCategory.COMPOSITE_PRODUCT,
        builder="flat_product",
        dependencies={
            "sapBdcCustomer": ModuleDependencyInfo.model_validate(
                {
                    "modulePath": "sap_bdc.customer_v1.customer",
                    "tables": ["customer"],
                }
            ),
            "sapBdcSalesOrder": ModuleDependencyInfo.model_validate(
                {
                    "modulePath": "sap_bdc.salesorder_v1.salesorder",
                    "tables": ["salesorder"],
                }
            ),
        },
    )


def _make_resolved_and_ctx(
    module_dir: pathlib.Path,
    output_dir: pathlib.Path,
    table_settings_file: pathlib.Path,
) -> tuple[ResolvedProductModule, BuildContext]:
    raw = yaml.safe_load(table_settings_file.read_text(encoding="utf-8")) or {}
    ts = FlatProductTableSettings.model_validate(raw)
    manifest = _make_manifest()
    mod_cfg = DataProductModuleConfig.model_validate(
        {
            "moduleId": "sap_bdc_sales_performance",
            "modulePath": "cortex_samples.sap_bdc.products.sales_performance",
            "dataTargetId": "tgt_ds",
            "dependencyBindings": {
                "sapBdcCustomer": "sap_bdc_catalog.customer_v1.customer",
                "sapBdcSalesOrder": "sap_bdc_catalog.salesorder_v1.salesorder",
            },
        }
    )
    resolved_mod = ResolvedProductModule(
        module_id="sap_bdc_sales_performance",
        module_path="cortex_samples.sap_bdc.products.sales_performance",
        namespace="cortex_samples",
        enabled=True,
        category=manifest.category,
        manifest=manifest,
        module_dir=module_dir,
        namespace_root=module_dir.parent,
        definitions_dir="definitions/cortex_samples/sap_bdc/products/sales_performance",
        builder_cls=FlatProductBuilder,
        module_settings=None,
        table_settings=ts,
        table_settings_file=table_settings_file,
        domain_variants=MappingProxyType({}),
        resolved_dependencies=MappingProxyType(
            {
                "sapBdcCustomer": _DummyUpstreamBinding(),
                "sapBdcSalesOrder": _DummyUpstreamBinding(),
            }
        ),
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


def test_legacy_sap_bdc_product_alias_resolves_to_flat_product_builder() -> None:
    manifest = ManifestConfig(
        category=ModuleCategory.COMPOSITE_PRODUCT,
        builder="sap_bdc_product",
        dependencies={},
    )
    with pytest.warns(DeprecationWarning, match="flat_product"):
        resolved_cls = BuilderResolver().resolve_module_builder(
            manifest,
            module_path="cortex_samples.sap_bdc.products.sales_performance",
        )
    assert resolved_cls is FlatProductBuilder


def test_build_sap_bdc_product_success(tmp_path: pathlib.Path) -> None:
    module_src_dir = tmp_path / "src"
    definitions_dir = module_src_dir / "definitions"
    definitions_dir.mkdir(parents=True)

    (definitions_dir / "sales_performance.js").write_text(
        "// ___MODULE_CONTEXT___\n// ___TABLE_CONFIG___\nconsole.log('sales_performance');",
        encoding="utf-8",
    )

    table_settings_file = tmp_path / "table_settings.yaml"
    table_settings_file.write_text(
        yaml.dump(
            {
                "sales_performance": {
                    "dataformTags": ["bdc_tag"],
                    "materializationType": "view",
                }
            }
        ),
        encoding="utf-8",
    )

    output_dir = tmp_path / "dist"
    output_dir.mkdir()
    annotations_dir = module_src_dir / "annotations"
    annotations_dir.mkdir()
    (annotations_dir / "sales_performance.yaml").write_text(
        yaml.dump(
            {
                "description": "Sales performance report",
                "fields": [{"name": "sales_order", "description": "Sales order ID"}],
            }
        ),
        encoding="utf-8",
    )

    resolved_mod, ctx = _make_resolved_and_ctx(module_src_dir, output_dir, table_settings_file)
    FlatProductBuilder().build(resolved_mod, ctx)

    out_file = ctx.module_output_dir(resolved_mod) / "sales_performance.js"
    assert out_file.exists()

    content = out_file.read_text(encoding="utf-8")
    match = re.search(r"const tableConfig = (\{.*?\});", content, re.DOTALL)
    assert match is not None
    table_config = json.loads(match.group(1))

    assert table_config["tableName"] == "sales_performance"
    assert table_config["tags"] == ["bdc_tag"]
    assert table_config["description"] == "Sales performance report"
    assert table_config["columns"] == {"sales_order": "Sales order ID"}


def test_build_sap_bdc_product_with_assertions(tmp_path: pathlib.Path) -> None:
    module_src_dir = tmp_path / "src"
    templates_dir = module_src_dir / "assertions" / "templates"
    templates_dir.mkdir(parents=True)
    (templates_dir / "revenue_threshold.sql").write_text(
        "SELECT * FROM ${self()} WHERE revenue < ${min_revenue} OR flag != '{{ flag_val }}'",
        encoding="utf-8",
    )

    definitions_dir = module_src_dir / "definitions"
    definitions_dir.mkdir(parents=True)
    (definitions_dir / "sales_performance.js").write_text(
        "// ___MODULE_CONTEXT___\n// ___TABLE_CONFIG___\nconsole.log('sales_performance');",
        encoding="utf-8",
    )

    table_settings_file = tmp_path / "table_settings.yaml"
    settings = {
        "sales_performance": {
            "dataformTags": ["bdc_tag"],
            "materializationType": "view",
            "assertions": {
                "enabled": True,
                "standardRules": [
                    {
                        "ruleType": "non_null",
                        "columns": ["sales_order"],
                        "blocking": True,
                    }
                ],
                "customRules": [
                    {
                        "name": "revenue_check",
                        "templateFile": "assertions/templates/revenue_threshold.sql",
                        "params": {"min_revenue": 500, "flag_val": "ACTIVE"},
                        "blocking": False,
                    }
                ],
            },
        }
    }
    table_settings_file.write_text(yaml.dump(settings), encoding="utf-8")

    output_dir = tmp_path / "dist"
    output_dir.mkdir()
    annotations_dir = module_src_dir / "annotations"
    annotations_dir.mkdir()
    (annotations_dir / "sales_performance.yaml").write_text(
        yaml.dump(
            {
                "description": "Sales performance report",
                "fields": [{"name": "sales_order", "description": "Sales order ID"}],
            }
        ),
        encoding="utf-8",
    )

    resolved_mod, ctx = _make_resolved_and_ctx(module_src_dir, output_dir, table_settings_file)
    FlatProductBuilder().build(resolved_mod, ctx)

    out_file = ctx.module_output_dir(resolved_mod) / "sales_performance.js"
    assert out_file.exists()

    content = out_file.read_text(encoding="utf-8")
    match = re.search(r"const tableConfig = (\{.*?\});", content, re.DOTALL)
    assert match is not None
    table_config = json.loads(match.group(1))

    assert "assertions" in table_config
    assertions = table_config["assertions"]
    assert assertions["enabled"] is True
    assert len(assertions["standardRules"]) == 1
    assert assertions["standardRules"][0]["ruleType"] == "non_null"
    assert assertions["standardRules"][0]["columns"] == ["sales_order"]
    assert assertions["standardRules"][0]["blocking"] is True

    assert len(assertions["customRules"]) == 1
    custom_rule = assertions["customRules"][0]
    assert custom_rule["name"] == "revenue_check"
    assert custom_rule["blocking"] is False
    assert (
        custom_rule["sqlExpression"]
        == "SELECT * FROM ${self()} WHERE revenue < 500 OR flag != 'ACTIVE'"
    )
    assert "templateFile" not in custom_rule
    assert "params" not in custom_rule


def test_sap_bdc_product_builder_empty_cluster_columns_omitted() -> None:
    builder = FlatProductBuilder()
    item = ProductTableItem(cluster_details=ClusterDetails(columns=[]))
    assert builder._get_cluster_config(item) == {}


def test_sap_bdc_build_table_config_omits_materialization_without_settings_entry() -> None:
    builder = FlatProductBuilder()
    table_config = builder.build_table_config(
        table_name="unconfigured_table",
        t_config=None,
        module_id="sales_performance",
        module_path="cortex_samples.sap_bdc.products.sales_performance",
        manifest=_make_manifest(),
    )
    assert "materializationType" not in table_config


@pytest.mark.parametrize("section_key", ["common", "ecc", "s4", "Common"])
def test_sap_bdc_flat_settings_reject_section_keys(section_key: str) -> None:
    schema_cls = FlatProductBuilder.table_settings_schema
    assert schema_cls is FlatProductTableSettings
    with pytest.raises(pydantic.ValidationError) as exc_info:
        schema_cls.model_validate(
            {section_key: {"sales_performance": {"materializationType": "view"}}}
        )

    cause_errors = exc_info.value.errors()
    assert len(cause_errors) == 1
    assert cause_errors[0]["type"] == "section_keys_not_allowed"
    assert cause_errors[0]["ctx"]["section_keys"] == [section_key]

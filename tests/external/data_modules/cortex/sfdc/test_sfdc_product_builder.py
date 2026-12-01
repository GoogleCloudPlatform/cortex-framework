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

"""Unit tests for the Salesforce data product builder (cortex.sfdc)."""

from __future__ import annotations

import json
import logging
import pathlib
import re
from types import MappingProxyType
from typing import Any
from unittest import mock

import pydantic
import pytest
import yaml
from cortex.builders.sfdc_product_builder import SfdcProductBuilder
from cortex.schemas.sfdc_schemas import SfdcProductTableSettings

from common.builders.base import BuildContext
from common.errors import CortexConfigError
from common.schemas.config_schema import DataProductModuleConfig, DatasetConfig, GlobalConfig
from common.schemas.enums import MaterializationType, ModuleCategory
from common.schemas.manifest_schema import ManifestConfig, ModuleDependencyInfo
from common.schemas.protocols import TableSettingsProtocol, UpstreamSourceBindingProtocol
from common.schemas.workspace_schema import ResolvedProductModule
from common.services.builder_resolver import BuilderResolver
from common.services.workspace_resolver import WorkspaceResolver

MODULE_ID = "sfdc_sales_pipeline"
DEFINITION_TEMPLATE = "// ___MODULE_CONTEXT___\n// ___TABLE_CONFIG___\n"


class _DummySfdcUpstream:
    def variant(self, domain: str | None) -> str | None:
        del domain
        return None

    def build_source_config(self, **kwargs: Any) -> dict[str, Any]:
        del kwargs
        return {"projectId": "p", "datasetId": "d", "tables": ["opportunity", "account"]}


@pytest.fixture
def manifest() -> ManifestConfig:
    return ManifestConfig(
        category=ModuleCategory.FOUNDATIONAL_PRODUCT,
        builder="cortex.sfdc_product",
        dependencies={
            "sfdcModule": ModuleDependencyInfo.model_validate(
                {
                    "modulePath": "cortex.sfdc.foundations.sfdc",
                    "tables": ["opportunity", "account"],
                }
            )
        },
    )


def _make_module(tmp_path: pathlib.Path, *table_names: str) -> tuple[pathlib.Path, pathlib.Path]:
    """Creates definition files for the given tables; returns (annotations_dir, output_dir)."""
    definitions_dir = tmp_path / "src" / "definitions"
    definitions_dir.mkdir(parents=True)
    for table_name in table_names:
        (definitions_dir / f"{table_name}.js").write_text(DEFINITION_TEMPLATE, encoding="utf-8")
    annotations_dir = tmp_path / "src" / "annotations"
    annotations_dir.mkdir()
    output_dir = tmp_path / "dist"
    output_dir.mkdir()
    return annotations_dir, output_dir


def _write_yaml(path: pathlib.Path, data: Any) -> pathlib.Path:
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def _build(
    manifest: ManifestConfig,
    annotations_dir: pathlib.Path,
    output_dir: pathlib.Path,
    *,
    settings_file: pathlib.Path | None = None,
    resolved_dependencies: dict[str, UpstreamSourceBindingProtocol] | None = None,
) -> pathlib.Path:
    module_dir = annotations_dir.parent
    ts: TableSettingsProtocol
    eff_ts_file = settings_file
    if settings_file is not None and settings_file.exists():
        raw = yaml.safe_load(settings_file.read_text(encoding="utf-8")) or {}
        ts = SfdcProductTableSettings.model_validate(raw)
    elif (module_dir / "table_settings.default.yaml").exists():
        eff_ts_file = module_dir / "table_settings.default.yaml"
        raw = yaml.safe_load(eff_ts_file.read_text(encoding="utf-8")) or {}
        ts = SfdcProductTableSettings.model_validate(raw)
    else:
        ts = SfdcProductTableSettings.model_validate({})

    deps = (
        resolved_dependencies
        if resolved_dependencies is not None
        else {"sfdcModule": _DummySfdcUpstream()}
    )
    mod_cfg = DataProductModuleConfig.model_validate(
        {
            "moduleId": MODULE_ID,
            "modulePath": "cortex.sfdc.products.sales_pipeline",
            "dataTargetId": "tgt_ds",
            "dependencyBindings": {k: "sfdc" for k in deps},
        }
    )
    resolved_mod = ResolvedProductModule(
        module_id=MODULE_ID,
        module_path="cortex.sfdc.products.sales_pipeline",
        namespace="cortex",
        enabled=True,
        category=manifest.category,
        manifest=manifest,
        module_dir=module_dir,
        namespace_root=module_dir.parent,
        definitions_dir=f"definitions/cortex/sfdc/products/{MODULE_ID}",
        builder_cls=SfdcProductBuilder,
        module_settings=None,
        table_settings=ts,
        table_settings_file=eff_ts_file,
        domain_variants=MappingProxyType({}),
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
    SfdcProductBuilder().build(resolved_mod, ctx)
    return ctx.module_output_dir(resolved_mod)


def _read_injected(mod_output_dir: pathlib.Path, table_name: str, variable: str) -> Any:
    content = (mod_output_dir / f"{table_name}.js").read_text(encoding="utf-8")
    match = re.search(rf"const {variable} = (\{{.*?\}});", content, re.DOTALL)
    assert match is not None
    return json.loads(match.group(1))


@pytest.mark.parametrize("builder_ref", ["cortex.sfdc_product", "sfdc_product"])
def test_resolver_resolves_sfdc_product_builder(builder_ref: str) -> None:
    m = ManifestConfig(
        category=ModuleCategory.FOUNDATIONAL_PRODUCT,
        builder=builder_ref,
        dependencies={},
    )
    builder_cls = BuilderResolver().resolve_module_builder(
        m, module_path="cortex.sfdc.products.sales_pipeline"
    )
    from cortex.builders.sfdc_product_builder import (
        SfdcProductBuilder as CurrentSfdcProductBuilder,
    )
    from cortex.schemas.sfdc_schemas import (
        SfdcProductTableSettings as CurrentSfdcProductTableSettings,
    )

    assert builder_cls is CurrentSfdcProductBuilder
    assert builder_cls.table_settings_schema is CurrentSfdcProductTableSettings
    assert builder_cls.default_materialization_type is None


def test_build_sfdc_product_success(tmp_path: pathlib.Path, manifest: ManifestConfig) -> None:
    annotations_dir, output_dir = _make_module(tmp_path, "opportunity")
    _write_yaml(
        annotations_dir / "opportunity.yaml",
        {
            "description": "Salesforce opportunities",
            "fields": [{"name": "opportunity_id", "description": "Opportunity ID"}],
        },
    )
    settings_file = _write_yaml(
        tmp_path / "table_settings.yaml",
        {
            "opportunity": {
                "dataformTags": ["sfdc", "pipeline"],
                "materializationType": "table",
                "bigQueryLabels": [{"key": "env", "value": "test"}],
            }
        },
    )

    mod_out = _build(manifest, annotations_dir, output_dir, settings_file=settings_file)

    table_config = _read_injected(mod_out, "opportunity", "tableConfig")
    assert table_config["tableName"] == "opportunity"
    assert table_config["tags"] == ["sfdc", "pipeline"]
    assert table_config["materializationType"] == "table"
    assert table_config["description"] == "Salesforce opportunities"
    assert table_config["columns"] == {"opportunity_id": "Opportunity ID"}
    assert table_config["labels"]["env"] == "test"
    assert _read_injected(mod_out, "opportunity", "moduleContext") == {"moduleId": MODULE_ID}


def test_build_skips_disabled_table(tmp_path: pathlib.Path, manifest: ManifestConfig) -> None:
    annotations_dir, output_dir = _make_module(tmp_path, "opportunity", "account")
    settings_file = _write_yaml(
        tmp_path / "table_settings.yaml",
        {"opportunity": {"enabled": False}, "account": {"materializationType": "view"}},
    )

    mod_out = _build(manifest, annotations_dir, output_dir, settings_file=settings_file)

    assert not (mod_out / "opportunity.js").exists()
    assert _read_injected(mod_out, "account", "tableConfig")["materializationType"] == "view"


def test_definition_without_settings_entry_omits_materialization(
    tmp_path: pathlib.Path, manifest: ManifestConfig
) -> None:
    annotations_dir, output_dir = _make_module(tmp_path, "opportunity", "account")
    settings_file = _write_yaml(
        tmp_path / "table_settings.yaml", {"opportunity": {"materializationType": "table"}}
    )

    mod_out = _build(manifest, annotations_dir, output_dir, settings_file=settings_file)

    assert "materializationType" not in _read_injected(mod_out, "account", "tableConfig")


def test_entry_without_materialization_type_gets_schema_default(
    tmp_path: pathlib.Path, manifest: ManifestConfig
) -> None:
    annotations_dir, output_dir = _make_module(tmp_path, "opportunity")
    settings_file = _write_yaml(
        tmp_path / "table_settings.yaml", {"opportunity": {"dataformTags": ["sfdc"]}}
    )

    mod_out = _build(manifest, annotations_dir, output_dir, settings_file=settings_file)

    table_config = _read_injected(mod_out, "opportunity", "tableConfig")
    assert table_config["materializationType"] == MaterializationType.INCREMENTAL.value


def test_default_settings_file_is_used_as_fallback(tmp_path: pathlib.Path) -> None:
    ns_dir = tmp_path / "cortex_overlay"
    mod_dir = ns_dir / "sfdc" / "products" / "custom_sales_pipeline"
    (mod_dir / "definitions").mkdir(parents=True)
    (mod_dir / "definitions" / "opportunity.js").write_text(DEFINITION_TEMPLATE, encoding="utf-8")
    _write_yaml(
        mod_dir / "manifest.yaml",
        {
            "category": "source_aligned_product",
            "builder": "sfdc_product",
            "dependencies": {},
        },
    )
    _write_yaml(
        mod_dir / "table_settings.default.yaml",
        {"opportunity": {"materializationType": "view", "dataformTags": ["default_tag"]}},
    )

    # Non-cortex namespace cannot resolve cortex-scoped `sfdc_product`
    bad_cfg = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "datasets": [{"id": "tgt_ds", "projectId": "proj", "datasetId": "ds"}],
                "namespaces": [{"name": "custom_sfdc", "path": str(ns_dir)}],
                "modules": {
                    "foundation": [],
                    "product": [
                        {
                            "moduleId": MODULE_ID,
                            "modulePath": "custom_sfdc.sfdc.products.custom_sales_pipeline",
                            "dataTargetId": "tgt_ds",
                            "dependencyBindings": {},
                        }
                    ],
                },
            }
        }
    )
    bad_ws = WorkspaceResolver.resolve(bad_cfg, config_dir=tmp_path)
    assert any("sfdc_product" in err for err in bad_ws.resolution_errors), bad_ws.resolution_errors

    cfg = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "datasets": [{"id": "tgt_ds", "projectId": "proj", "datasetId": "ds"}],
                "namespaces": [
                    {"name": "cortex", "path": str(ns_dir)},
                    {"name": "cortex"},
                ],
                "modules": {
                    "foundation": [],
                    "product": [
                        {
                            "moduleId": MODULE_ID,
                            "modulePath": "cortex.sfdc.products.custom_sales_pipeline",
                            "dataTargetId": "tgt_ds",
                            "dependencyBindings": {},
                        }
                    ],
                },
            }
        }
    )
    ws = WorkspaceResolver.resolve(cfg, config_dir=tmp_path)
    assert not ws.resolution_errors, ws.resolution_errors
    output_dir = tmp_path / "dist"
    ctx = BuildContext(output_dir=output_dir, workspace=ws)
    SfdcProductBuilder().build(ws.products[0], ctx)

    mod_out = ctx.module_output_dir(ws.products[0])
    table_config = _read_injected(mod_out, "opportunity", "tableConfig")
    assert table_config["materializationType"] == "view"
    assert table_config["tags"] == ["default_tag"]


@pytest.mark.parametrize("expected_key", ["common", "Common", "ecc", "s4"])
def test_section_keys_raise_validation_error(expected_key: str) -> None:
    payload = {expected_key: {"opportunity": {"materializationType": "table"}}}
    with pytest.raises(pydantic.ValidationError) as exc_info:
        SfdcProductTableSettings.model_validate(payload)

    cause_errors = exc_info.value.errors()
    assert len(cause_errors) == 1
    assert cause_errors[0]["type"] == "section_keys_not_allowed"
    assert cause_errors[0]["ctx"]["product_label"] == "SFDC"
    assert cause_errors[0]["ctx"]["section_keys"] == [expected_key]


def test_unmatched_table_settings_key_logs_warning(
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
    manifest: ManifestConfig,
) -> None:
    annotations_dir, output_dir = _make_module(tmp_path, "opportunity")
    settings_file = _write_yaml(
        tmp_path / "table_settings.yaml",
        {
            "opportunity": {"materializationType": "table"},
            "nonexistent_table": {"materializationType": "view"},
        },
    )
    caplog.set_level(logging.WARNING)

    mod_out = _build(manifest, annotations_dir, output_dir, settings_file=settings_file)

    assert (mod_out / "opportunity.js").exists()
    assert any(
        record.levelname == "WARNING" and "nonexistent_table" in record.getMessage()
        for record in caplog.records
    )


def test_missing_dependency_binding_raises(
    tmp_path: pathlib.Path, manifest: ManifestConfig
) -> None:
    annotations_dir, output_dir = _make_module(tmp_path, "opportunity")
    with pytest.raises(CortexConfigError, match="missing required dependency 'sfdcModule'"):
        _build(manifest, annotations_dir, output_dir, resolved_dependencies={})


def test_partition_and_cluster_settings_pass_through(
    tmp_path: pathlib.Path, manifest: ManifestConfig
) -> None:
    annotations_dir, output_dir = _make_module(tmp_path, "opportunity")
    settings_file = _write_yaml(
        tmp_path / "table_settings.yaml",
        {
            "opportunity": {
                "partitionDetails": {
                    "column": "close_date",
                    "partitionType": "time",
                    "dataType": "DATE",
                    "timeGrain": "MONTH",
                },
                "clusterDetails": {"columns": ["account_id", "stage_name"]},
            }
        },
    )

    mod_out = _build(manifest, annotations_dir, output_dir, settings_file=settings_file)

    table_config = _read_injected(mod_out, "opportunity", "tableConfig")
    assert table_config["partitionDetails"] == {
        "column": "close_date",
        "partitionType": "time",
        "dataType": "DATE",
        "timeGrain": "MONTH",
    }
    assert "partitionBy" not in table_config["bigquery"]
    assert table_config["bigquery"]["clusterBy"] == ["account_id", "stage_name"]

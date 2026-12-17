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

"""Unit tests for GenericProductBuilder and FlatProductBuilder."""

from __future__ import annotations

import dataclasses
import datetime
import decimal
import enum
import json
import logging
import pathlib
import re
import uuid
from types import MappingProxyType
from typing import Any
from unittest import mock

import pydantic
import pytest
import yaml

from common.builders.assertion_resolver import BlockingAssertions
from common.builders.base import BuildContext
from common.builders.flat_product_builder import FlatProductBuilder
from common.builders.generic_product_builder import GenericProductBuilder
from common.errors import CortexConfigError
from common.schemas.config_schema import (
    CortexBaseModel,
    DataProductModuleConfig,
    DatasetConfig,
    GlobalConfig,
)
from common.schemas.enums import ConfigModuleCategory, ModuleCategory
from common.schemas.manifest_schema import ManifestConfig, ModuleDependencyInfo
from common.schemas.protocols import ProductTableSettingsProtocol, UpstreamSourceBindingProtocol
from common.schemas.table_settings_schema import (
    ClusterDetails,
    GenericProductTableSettings,
    ProductTableItem,
)
from common.schemas.workspace_schema import ResolvedProductModule
from common.services.workspace_resolver import WorkspaceResolver
from common.utils.dataform_js import DataformVar

pytestmark = pytest.mark.filterwarnings(
    "ignore:Builder alias 'generic_product' is deprecated:DeprecationWarning"
)


class _DummyUpstreamBinding:
    """Minimal UpstreamSourceBindingProtocol test double."""

    def variant(self, domain: str | None) -> str | None:
        del domain
        return None

    def build_source_config(self, **kwargs: Any) -> dict[str, Any]:
        del kwargs
        return {"projectId": "p", "datasetId": "d", "tables": ["contacts"]}


def _make_global_config() -> GlobalConfig:
    return GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "datasets": [{"id": "tgt_ds", "projectId": "proj", "datasetId": "ds"}],
                "modules": {"foundation": [], "product": []},
            }
        }
    )


def _make_manifest() -> ManifestConfig:
    return ManifestConfig(
        category=ModuleCategory.COMPOSITE_PRODUCT,
        builder="generic_product",
        dependencies={
            "crmCatalog": ModuleDependencyInfo.model_validate(
                {
                    "modulePath": "custom.crm.catalogs.crm_catalog",
                    "tables": ["Contacts"],
                }
            )
        },
    )


def _make_resolved_product_and_ctx(
    *,
    module_dir: pathlib.Path,
    output_dir: pathlib.Path,
    manifest: ManifestConfig | None = None,
    table_settings: ProductTableSettingsProtocol | None = None,
    table_settings_file: pathlib.Path | None = None,
    resolved_dependencies: dict[str, UpstreamSourceBindingProtocol] | None = None,
    builder_cls: type[GenericProductBuilder] = GenericProductBuilder,
) -> tuple[ResolvedProductModule, BuildContext]:
    global_config = _make_global_config()
    eff_manifest = manifest or _make_manifest()
    if table_settings is None:
        if table_settings_file is not None and table_settings_file.exists():
            raw = yaml.safe_load(table_settings_file.read_text(encoding="utf-8")) or {}
            table_settings = GenericProductTableSettings.model_validate(raw)
        else:
            table_settings = GenericProductTableSettings.model_validate({})

    deps = (
        resolved_dependencies
        if resolved_dependencies is not None
        else {"crmCatalog": _DummyUpstreamBinding()}
    )
    mod_cfg = DataProductModuleConfig.model_validate(
        {
            "moduleId": "customer_contacts",
            "modulePath": "custom.crm.products.customer_contacts",
            "dataTargetId": "tgt_ds",
            "dependencyBindings": {k: "crm_catalog" for k in deps},
        }
    )
    resolved_mod = ResolvedProductModule(
        module_id="customer_contacts",
        module_path="custom.crm.products.customer_contacts",
        namespace="custom",
        enabled=True,
        category=eff_manifest.category,
        manifest=eff_manifest,
        module_dir=module_dir,
        namespace_root=module_dir.parent,
        definitions_dir="definitions/custom/crm/products/customer_contacts",
        builder_cls=builder_cls,
        module_settings=None,
        table_settings=table_settings,
        table_settings_file=table_settings_file,
        domain_variants=MappingProxyType({}),
        resolved_dependencies=MappingProxyType(deps),
        config=mod_cfg,
        target_dataset=DatasetConfig(id="tgt_ds", projectId="proj", datasetId="ds"),
    )
    workspace = mock.MagicMock()
    workspace.global_config = global_config
    workspace.workspace_root = module_dir.parent
    ctx = BuildContext(output_dir=output_dir, workspace=workspace)
    return resolved_mod, ctx


def test_build_generic_product_success(tmp_path: pathlib.Path) -> None:
    module_src_dir = tmp_path / "src"
    definitions_dir = module_src_dir / "definitions"
    definitions_dir.mkdir(parents=True)

    table_file = definitions_dir / "customer_contacts.js"
    table_file.write_text(
        "// ___MODULE_CONTEXT___\n// ___TABLE_CONFIG___\nconsole.log('customer_contacts');",
        encoding="utf-8",
    )

    table_settings_file = tmp_path / "table_settings.yaml"
    settings = {
        "customer_contacts": {
            "dataformTags": ["crm", "contacts"],
            "materializationType": "table",
            "bigQueryLabels": [{"key": "env", "value": "test"}],
        }
    }
    table_settings_file.write_text(yaml.dump(settings), encoding="utf-8")

    output_dir = tmp_path / "dist"
    output_dir.mkdir()

    annotations_dir = module_src_dir / "annotations"
    annotations_dir.mkdir()
    annotation_content = {
        "description": "Customer contacts composite report",
        "fields": [
            {"name": "contact_id", "description": "Contact ID"},
            {"name": "full_name", "description": "Full Name"},
        ],
    }
    (annotations_dir / "customer_contacts.yaml").write_text(
        yaml.dump(annotation_content), encoding="utf-8"
    )

    resolved_mod, ctx = _make_resolved_product_and_ctx(
        module_dir=module_src_dir,
        output_dir=output_dir,
        table_settings_file=table_settings_file,
    )
    GenericProductBuilder().build(resolved_mod, ctx)

    out_file = ctx.module_output_dir(resolved_mod) / "customer_contacts.js"
    assert out_file.exists()

    content = out_file.read_text(encoding="utf-8")
    match = re.search(r"const tableConfig = (\{.*?\});", content, re.DOTALL)
    assert match is not None
    table_config = json.loads(match.group(1))

    assert table_config["tableName"] == "customer_contacts"
    assert table_config["tags"] == ["crm", "contacts"]
    assert table_config["materializationType"] == "table"
    assert table_config["description"] == "Customer contacts composite report"
    assert table_config["columns"] == {
        "contact_id": "Contact ID",
        "full_name": "Full Name",
    }
    assert table_config["labels"]["env"] == "test"

    match_ctx = re.search(r"const moduleContext = (\{.*?\});", content, re.DOTALL)
    assert match_ctx is not None
    module_ctx = json.loads(match_ctx.group(1))
    assert module_ctx["moduleId"] == "customer_contacts"


@pytest.mark.parametrize("section_key", ["common", "ecc", "s4", "Common"])
def test_build_generic_product_rejects_section_keys(section_key: str) -> None:
    import pydantic

    settings = {
        section_key: {
            "customer_contacts": {
                "dataformTags": ["common_tag"],
                "materializationType": "view",
            }
        }
    }
    with pytest.raises(pydantic.ValidationError) as exc_info:
        GenericProductTableSettings.model_validate(settings)

    cause_errors = exc_info.value.errors()
    assert len(cause_errors) == 1
    assert cause_errors[0]["type"] == "section_keys_not_allowed"
    assert cause_errors[0]["ctx"]["product_label"] == "Generic"
    assert cause_errors[0]["ctx"]["section_keys"] == [section_key]


def test_build_generic_product_default_materialization_table(tmp_path: pathlib.Path) -> None:
    module_src_dir = tmp_path / "src"
    definitions_dir = module_src_dir / "definitions"
    definitions_dir.mkdir(parents=True)
    (definitions_dir / "customer_contacts.js").write_text(
        "// ___MODULE_CONTEXT___\n// ___TABLE_CONFIG___\n",
        encoding="utf-8",
    )

    table_settings_file = tmp_path / "table_settings.yaml"
    table_settings_file.write_text(
        yaml.dump({"customer_contacts": {"dataformTags": ["tag1"]}}),
        encoding="utf-8",
    )

    output_dir = tmp_path / "dist"
    output_dir.mkdir()
    (module_src_dir / "annotations").mkdir()

    resolved_mod, ctx = _make_resolved_product_and_ctx(
        module_dir=module_src_dir,
        output_dir=output_dir,
        table_settings_file=table_settings_file,
    )
    GenericProductBuilder().build(resolved_mod, ctx)

    out_file = ctx.module_output_dir(resolved_mod) / "customer_contacts.js"
    assert out_file.exists()
    content = out_file.read_text(encoding="utf-8")
    assert '"materializationType": "table"' in content


def test_build_generic_product_missing_table_settings_raises_error(
    tmp_path: pathlib.Path,
) -> None:
    ns_dir = tmp_path / "custom"
    mod_dir = ns_dir / "crm" / "products" / "customer_contacts"
    (mod_dir / "definitions").mkdir(parents=True)
    (mod_dir / "definitions" / "customer_contacts.js").write_text(
        "// ___MODULE_CONTEXT___\n// ___TABLE_CONFIG___\n", encoding="utf-8"
    )
    (mod_dir / "manifest.yaml").write_text(
        yaml.dump(
            {
                "category": "consumption_product",
                "builder": "generic_product",
                "dependencies": {},
            }
        ),
        encoding="utf-8",
    )
    cfg = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "datasets": [{"id": "tgt_ds", "projectId": "proj", "datasetId": "ds"}],
                "namespaces": [{"name": "custom", "path": str(ns_dir)}],
                "modules": {
                    "foundation": [],
                    "product": [
                        {
                            "moduleId": "customer_contacts",
                            "modulePath": "custom.crm.products.customer_contacts",
                            "dataTargetId": "tgt_ds",
                            "dependencyBindings": {},
                        }
                    ],
                },
            }
        }
    )
    ws = WorkspaceResolver.resolve(cfg, config_dir=tmp_path)
    ctx = BuildContext(output_dir=tmp_path / "dist", workspace=ws)
    with pytest.raises(CortexConfigError, match="No table settings found for module"):
        GenericProductBuilder().build(ws.products[0], ctx)


def test_build_generic_product_missing_dependency(tmp_path: pathlib.Path) -> None:
    module_src_dir = tmp_path / "src"
    module_src_dir.mkdir(parents=True)
    resolved_mod, ctx = _make_resolved_product_and_ctx(
        module_dir=module_src_dir,
        output_dir=tmp_path / "dist",
        resolved_dependencies={},
    )
    with pytest.raises(CortexConfigError, match="missing required dependency 'crmCatalog'"):
        GenericProductBuilder().build(resolved_mod, ctx)


def test_build_generic_product_skips_disabled_table(tmp_path: pathlib.Path) -> None:
    module_src_dir = tmp_path / "src"
    definitions_dir = module_src_dir / "definitions"
    definitions_dir.mkdir(parents=True)
    (definitions_dir / "customer_contacts.js").write_text(
        "// ___MODULE_CONTEXT___\n// ___TABLE_CONFIG___", encoding="utf-8"
    )

    table_settings_file = tmp_path / "table_settings.yaml"
    table_settings_file.write_text(
        yaml.dump({"customer_contacts": {"enabled": False}}),
        encoding="utf-8",
    )

    output_dir = tmp_path / "dist"
    output_dir.mkdir()
    (module_src_dir / "annotations").mkdir()

    resolved_mod, ctx = _make_resolved_product_and_ctx(
        module_dir=module_src_dir,
        output_dir=output_dir,
        table_settings_file=table_settings_file,
    )
    GenericProductBuilder().build(resolved_mod, ctx)

    out_file = ctx.module_output_dir(resolved_mod) / "customer_contacts.js"
    assert not out_file.exists()


def test_build_generic_product_partition_and_cluster(tmp_path: pathlib.Path) -> None:
    module_src_dir = tmp_path / "src"
    definitions_dir = module_src_dir / "definitions"
    definitions_dir.mkdir(parents=True)
    (definitions_dir / "customer_contacts.js").write_text(
        "// ___MODULE_CONTEXT___\n// ___TABLE_CONFIG___\n",
        encoding="utf-8",
    )

    table_settings_file = tmp_path / "table_settings.yaml"
    settings = {
        "customer_contacts": {
            "partitionDetails": {
                "column": "created_date",
                "partitionType": "time",
                "dataType": "DATE",
                "timeGrain": "MONTH",
            },
            "clusterDetails": {
                "columns": ["contact_id", "country"],
            },
        }
    }
    table_settings_file.write_text(yaml.dump(settings), encoding="utf-8")

    output_dir = tmp_path / "dist"
    output_dir.mkdir()
    (module_src_dir / "annotations").mkdir()

    resolved_mod, ctx = _make_resolved_product_and_ctx(
        module_dir=module_src_dir,
        output_dir=output_dir,
        table_settings_file=table_settings_file,
    )
    GenericProductBuilder().build(resolved_mod, ctx)

    out_file = ctx.module_output_dir(resolved_mod) / "customer_contacts.js"
    assert out_file.exists()
    content = out_file.read_text(encoding="utf-8")

    match = re.search(r"const tableConfig = (\{.*?\});", content, re.DOTALL)
    assert match is not None
    table_config = json.loads(match.group(1))

    # The partition expression is rendered from `partitionDetails` by publish_config.js.
    assert table_config["partitionDetails"] == {
        "column": "created_date",
        "partitionType": "time",
        "dataType": "DATE",
        "timeGrain": "MONTH",
    }
    assert "partitionBy" not in table_config["bigquery"]
    assert table_config["bigquery"]["clusterBy"] == ["contact_id", "country"]


def test_subclassing_generic_product_builder(tmp_path: pathlib.Path) -> None:
    class CustomReportingBuilder(GenericProductBuilder):
        def build_module_context(self, resolved_module: ResolvedProductModule) -> dict[str, Any]:
            context = super().build_module_context(resolved_module)
            context["customEnv"] = "production"
            return context

        def build_table_config(self, **kwargs: Any) -> dict[str, Any]:
            config = super().build_table_config(**kwargs)
            config["customFlag"] = True
            return config

    module_src_dir = tmp_path / "src"
    definitions_dir = module_src_dir / "definitions"
    definitions_dir.mkdir(parents=True)
    (definitions_dir / "customer_contacts.js").write_text(
        "// ___MODULE_CONTEXT___\n// ___TABLE_CONFIG___\n",
        encoding="utf-8",
    )

    table_settings_file = tmp_path / "table_settings.yaml"
    table_settings_file.write_text(
        yaml.dump({"customer_contacts": {"materializationType": "table"}}),
        encoding="utf-8",
    )

    output_dir = tmp_path / "dist"
    output_dir.mkdir()
    (module_src_dir / "annotations").mkdir()

    resolved_mod, ctx = _make_resolved_product_and_ctx(
        module_dir=module_src_dir,
        output_dir=output_dir,
        table_settings_file=table_settings_file,
        builder_cls=CustomReportingBuilder,
    )
    CustomReportingBuilder().build(resolved_mod, ctx)

    out_file = ctx.module_output_dir(resolved_mod) / "customer_contacts.js"
    assert out_file.exists()
    content = out_file.read_text(encoding="utf-8")

    match_cfg = re.search(r"const tableConfig = (\{.*?\});", content, re.DOTALL)
    assert match_cfg is not None
    table_config = json.loads(match_cfg.group(1))
    assert table_config["customFlag"] is True

    match_ctx = re.search(r"const moduleContext = (\{.*?\});", content, re.DOTALL)
    assert match_ctx is not None
    module_ctx = json.loads(match_ctx.group(1))
    assert module_ctx["customEnv"] == "production"


def _item_with_partition(partition_details: dict[str, Any]) -> ProductTableItem:
    """Returns a product table item with ``partitionDetails`` as written in table settings."""
    return ProductTableItem.model_validate({"partitionDetails": partition_details})


def test_resolve_partition_details_returns_none_without_partition_details() -> None:
    item = ProductTableItem()
    assert GenericProductBuilder._resolve_partition_details(item, "test_table") is None


@pytest.mark.parametrize(
    "partition_details",
    [
        {"column": "c", "partitionType": "time", "dataType": "DATE"},
        {"column": "c", "partitionType": "time", "dataType": "DATE", "timeGrain": "DAY"},
        {"column": "c", "partitionType": "time", "dataType": "DATE", "timeGrain": "MONTH"},
        {"column": "c", "partitionType": "time", "dataType": "DATE", "timeGrain": "YEAR"},
        {"column": "c", "partitionType": "time", "dataType": "DATETIME"},
        {"column": "c", "partitionType": "time", "dataType": "DATETIME", "timeGrain": "HOUR"},
        {"column": "c", "partitionType": "time", "dataType": "DATETIME", "timeGrain": "DAY"},
        {"column": "c", "partitionType": "time", "dataType": "DATETIME", "timeGrain": "MONTH"},
        {"column": "c", "partitionType": "time", "dataType": "DATETIME", "timeGrain": "YEAR"},
        {"column": "c", "partitionType": "time", "dataType": "TIMESTAMP"},
        {"column": "c", "partitionType": "time", "dataType": "TIMESTAMP", "timeGrain": "HOUR"},
        {"column": "c", "partitionType": "time", "dataType": "TIMESTAMP", "timeGrain": "DAY"},
        {"column": "c", "partitionType": "time", "dataType": "TIMESTAMP", "timeGrain": "MONTH"},
        {"column": "c", "partitionType": "time", "dataType": "TIMESTAMP", "timeGrain": "YEAR"},
        {
            "column": "c",
            "partitionType": "integer",
            "rangeStart": 1990,
            "rangeEnd": 2100,
            "rangeInterval": 1,
        },
    ],
)
def test_resolve_partition_details_returns_valid_details_as_declared(
    partition_details: dict[str, Any],
) -> None:
    """Valid product partition details are published as written."""
    item = _item_with_partition(partition_details)
    assert GenericProductBuilder._resolve_partition_details(item, "test_table") == partition_details


@pytest.mark.parametrize(
    ("data_type", "time_grain"),
    [("DATE", "month"), ("DATETIME", "Hour"), ("TIMESTAMP", "year")],
)
def test_resolve_partition_details_keeps_time_grain_as_written(
    data_type: str, time_grain: str
) -> None:
    item = _item_with_partition(
        {"column": "c", "partitionType": "time", "dataType": data_type, "timeGrain": time_grain}
    )
    assert GenericProductBuilder._resolve_partition_details(item, "test_table") == {
        "column": "c",
        "partitionType": "time",
        "dataType": data_type,
        "timeGrain": time_grain,
    }


@pytest.mark.parametrize("time_grain", [None, "day", "MONTH"])
def test_resolve_partition_details_time_without_data_type_is_deprecated_and_unpartitioned(
    time_grain: str | None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Omitting 'dataType' with 'partitionType: time' warns and leaves the table unpartitioned."""
    item = _item_with_partition(
        {"column": "bq_loaded_at", "partitionType": "time", "timeGrain": time_grain}
    )
    message = (
        "Omitting 'dataType' with 'partitionType: time' on product table 'test_table' is "
        "deprecated and leaves the table unpartitioned. Set 'dataType' to 'DATE', "
        "'DATETIME' or 'TIMESTAMP' for column 'bq_loaded_at'."
    )
    deprecation = f"{message} Scheduled for removal in Cortex 8.0."

    with (
        caplog.at_level(logging.WARNING),
        pytest.warns(DeprecationWarning, match=f"^{re.escape(deprecation)}$"),
    ):
        details = GenericProductBuilder._resolve_partition_details(item, "test_table")

    assert details is None
    assert caplog.record_tuples == [
        ("common.builders.flat_product_builder", logging.WARNING, message)
    ]


@pytest.mark.parametrize(
    ("partition_details", "column_type", "expected_problem"),
    [
        (
            {"partitionType": "time", "dataType": "DATE", "timeGrain": "HOUR"},
            "DATE",
            "cannot be partitioned by 'timeGrain' 'HOUR'.",
        ),
        (
            {"partitionType": "time", "dataType": "DATE", "timeGrain": "hour"},
            "DATE",
            "cannot be partitioned by 'timeGrain' 'hour'.",
        ),
    ],
)
def test_resolve_partition_details_rejects_settings_bigquery_would_not_accept(
    partition_details: dict[str, Any],
    column_type: str,
    expected_problem: str,
) -> None:
    """Invalid details fail the build instead of silently leaving the table unpartitioned."""
    item = _item_with_partition({"column": "c", **partition_details})

    with pytest.raises(CortexConfigError) as exc_info:
        GenericProductBuilder._resolve_partition_details(item, "test_table")

    assert exc_info.value.message == (
        f"Partition column 'c' ({column_type}) of table 'test_table' {expected_problem}"
    )


@pytest.mark.parametrize(
    ("partition_details", "message"),
    [
        (
            {"partitionType": "time", "dataType": "DATE", "timeGrain": "WEEK"},
            "'timeGrain' 'WEEK' of column 'c' is not supported",
        ),
        ({"partitionType": "integer"}, "needs 'rangeStart', 'rangeEnd' and 'rangeInterval'"),
    ],
)
def test_partition_settings_no_column_could_satisfy_are_rejected_when_settings_load(
    partition_details: dict[str, Any], message: str
) -> None:
    """These never reach the build, also for a view or a disabled table."""
    for table_settings in ({}, {"materializationType": "view"}, {"enabled": False}):
        with pytest.raises(pydantic.ValidationError, match=re.escape(message)):
            ProductTableItem.model_validate(
                {**table_settings, "partitionDetails": {"column": "c", **partition_details}}
            )


def _make_customer_contacts_product(
    tmp_path: pathlib.Path, table_settings: dict[str, Any]
) -> tuple[ResolvedProductModule, BuildContext]:
    """Lays out a product with one `customer_contacts` table and the given table settings."""
    module_src_dir = tmp_path / "src"
    definitions_dir = module_src_dir / "definitions"
    definitions_dir.mkdir(parents=True)
    (definitions_dir / "customer_contacts.js").write_text(
        "// ___MODULE_CONTEXT___\n// ___TABLE_CONFIG___\n",
        encoding="utf-8",
    )
    (module_src_dir / "annotations").mkdir()

    table_settings_file = tmp_path / "table_settings.yaml"
    table_settings_file.write_text(
        yaml.dump({"customer_contacts": table_settings}), encoding="utf-8"
    )

    output_dir = tmp_path / "dist"
    output_dir.mkdir()

    return _make_resolved_product_and_ctx(
        module_dir=module_src_dir,
        output_dir=output_dir,
        table_settings_file=table_settings_file,
    )


def test_build_generic_product_time_without_data_type_is_deprecated_and_unpartitioned(
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    resolved_mod, ctx = _make_customer_contacts_product(
        tmp_path,
        {
            "partitionDetails": {
                "column": "bq_loaded_at",
                "partitionType": "time",
                "timeGrain": "day",
            },
            "clusterDetails": {"columns": ["contact_id"]},
        },
    )
    message = (
        "Omitting 'dataType' with 'partitionType: time' on product table 'customer_contacts' "
        "is deprecated and leaves the table unpartitioned. Set 'dataType' to 'DATE', "
        "'DATETIME' or 'TIMESTAMP' for column 'bq_loaded_at'."
    )
    deprecation = f"{message} Scheduled for removal in Cortex 8.0."

    with (
        caplog.at_level(logging.WARNING),
        pytest.warns(DeprecationWarning, match=f"^{re.escape(deprecation)}$"),
    ):
        GenericProductBuilder().build(resolved_mod, ctx)

    assert caplog.messages.count(message) == 1

    out_file = ctx.module_output_dir(resolved_mod) / "customer_contacts.js"
    content = out_file.read_text(encoding="utf-8")
    match = re.search(r"const tableConfig = (\{.*?\});", content, re.DOTALL)
    assert match is not None
    table_config = json.loads(match.group(1))

    assert "partitionDetails" not in table_config
    assert "partitionBy" not in table_config["bigquery"]
    assert table_config["bigquery"]["clusterBy"] == ["contact_id"]


def test_build_generic_product_view_skips_partition_resolution(
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    resolved_mod, ctx = _make_customer_contacts_product(
        tmp_path,
        {
            "materializationType": "view",
            "partitionDetails": {
                "column": "bq_loaded_at",
                "partitionType": "time",
                "timeGrain": "day",
            },
        },
    )
    with caplog.at_level(logging.WARNING):
        GenericProductBuilder().build(resolved_mod, ctx)

    assert caplog.messages == []
    out_file = ctx.module_output_dir(resolved_mod) / "customer_contacts.js"
    content = out_file.read_text(encoding="utf-8")
    match = re.search(r"const tableConfig = (\{.*?\});", content, re.DOTALL)
    assert match is not None
    table_config = json.loads(match.group(1))
    assert table_config["materializationType"] == "view"
    assert "partitionDetails" not in table_config


def test_build_generic_product_invalid_partition_time_grain_raises_error(
    tmp_path: pathlib.Path,
) -> None:
    resolved_mod, ctx = _make_customer_contacts_product(
        tmp_path,
        {
            "partitionDetails": {
                "column": "created_date",
                "partitionType": "time",
                "dataType": "DATE",
                "timeGrain": "HOUR",
            },
        },
    )

    with pytest.raises(CortexConfigError) as exc_info:
        GenericProductBuilder().build(resolved_mod, ctx)

    assert exc_info.value.message == (
        "Partition column 'created_date' (DATE) of table 'customer_contacts' cannot be "
        "partitioned by 'timeGrain' 'HOUR'."
    )
    assert not (ctx.module_output_dir(resolved_mod) / "customer_contacts.js").exists()


def test_build_generic_product_inline_settings_merge_with_defaults_and_sparse_override(
    tmp_path: pathlib.Path,
) -> None:
    ns_dir = tmp_path / "custom"
    mod_dir = ns_dir / "crm" / "products" / "customer_contacts"
    (mod_dir / "definitions").mkdir(parents=True)
    (mod_dir / "definitions" / "customer_contacts.js").write_text(
        "// ___MODULE_CONTEXT___\n// ___TABLE_CONFIG___\n",
        encoding="utf-8",
    )
    (mod_dir / "manifest.yaml").write_text(
        yaml.dump(
            {
                "category": "consumption_product",
                "builder": "generic_product",
                "dependencies": {},
            }
        ),
        encoding="utf-8",
    )
    (mod_dir / "table_settings.default.yaml").write_text(
        yaml.dump(
            {
                "customer_contacts": {
                    "materializationType": "view",
                    "dataformTags": ["default_tag"],
                }
            }
        ),
        encoding="utf-8",
    )

    # 1. Empty override preserves defaults from table_settings.default.yaml
    cfg_empty = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "datasets": [{"id": "tgt_ds", "projectId": "proj", "datasetId": "ds"}],
                "namespaces": [{"name": "custom", "path": str(ns_dir)}],
                "modules": {
                    "foundation": [],
                    "product": [
                        {
                            "moduleId": "customer_contacts",
                            "modulePath": "custom.crm.products.customer_contacts",
                            "dataTargetId": "tgt_ds",
                            "dependencyBindings": {},
                            "inlineTableSettings": {},
                        }
                    ],
                },
            }
        }
    )
    ws_empty = WorkspaceResolver.resolve(cfg_empty, config_dir=tmp_path)
    ctx_empty = BuildContext(output_dir=tmp_path / "dist_empty", workspace=ws_empty)
    GenericProductBuilder().build(ws_empty.products[0], ctx_empty)

    out_empty = ctx_empty.module_output_dir(ws_empty.products[0]) / "customer_contacts.js"
    assert out_empty.exists()
    content_empty = out_empty.read_text(encoding="utf-8")
    assert '"materializationType": "view"' in content_empty
    assert "default_tag" in content_empty

    # 2. Explicit sparse override replaces overridden fields cleanly
    cfg_override = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "datasets": [{"id": "tgt_ds", "projectId": "proj", "datasetId": "ds"}],
                "namespaces": [{"name": "custom", "path": str(ns_dir)}],
                "modules": {
                    "foundation": [],
                    "product": [
                        {
                            "moduleId": "customer_contacts",
                            "modulePath": "custom.crm.products.customer_contacts",
                            "dataTargetId": "tgt_ds",
                            "dependencyBindings": {},
                            "inlineTableSettings": {
                                "customer_contacts": {
                                    "materializationType": "table",
                                    "dataformTags": [],
                                }
                            },
                        }
                    ],
                },
            }
        }
    )
    ws_over = WorkspaceResolver.resolve(cfg_override, config_dir=tmp_path)
    ctx_over = BuildContext(output_dir=tmp_path / "dist_over", workspace=ws_over)
    GenericProductBuilder().build(ws_over.products[0], ctx_over)

    out_over = ctx_over.module_output_dir(ws_over.products[0]) / "customer_contacts.js"
    content_over = out_over.read_text(encoding="utf-8")
    assert '"materializationType": "table"' in content_over
    assert "default_tag" not in content_over


def test_build_generic_product_inline_empty_settings_without_default_file(
    tmp_path: pathlib.Path,
) -> None:
    module_src_dir = tmp_path / "src"
    definitions_dir = module_src_dir / "definitions"
    definitions_dir.mkdir(parents=True)
    (definitions_dir / "customer_contacts.js").write_text(
        "// ___MODULE_CONTEXT___\n// ___TABLE_CONFIG___\n",
        encoding="utf-8",
    )

    output_dir = tmp_path / "dist"
    output_dir.mkdir()
    (module_src_dir / "annotations").mkdir()

    resolved_mod, ctx = _make_resolved_product_and_ctx(
        module_dir=module_src_dir,
        output_dir=output_dir,
        table_settings=GenericProductTableSettings.model_validate({}),
    )
    GenericProductBuilder().build(resolved_mod, ctx)

    out_file = ctx.module_output_dir(resolved_mod) / "customer_contacts.js"
    assert out_file.exists()
    content = out_file.read_text(encoding="utf-8")
    assert '"materializationType": "table"' in content


def test_build_generic_product_with_assertions(tmp_path: pathlib.Path) -> None:
    module_src_dir = tmp_path / "src"
    definitions_dir = module_src_dir / "definitions"
    definitions_dir.mkdir(parents=True)
    (definitions_dir / "customer_contacts.js").write_text(
        "// ___MODULE_CONTEXT___\n// ___TABLE_CONFIG___\n",
        encoding="utf-8",
    )

    template_file = module_src_dir / "assertions" / "contact_count.sql"
    template_file.parent.mkdir(parents=True)
    template_file.write_text(
        "SELECT * FROM ${self()} WHERE count > ${max_count}",
        encoding="utf-8",
    )

    table_settings_file = tmp_path / "table_settings.yaml"
    settings = {
        "customer_contacts": {
            "materializationType": "table",
            "assertions": {
                "enabled": True,
                "lookbackDays": 5,
                "standardRules": [
                    {"ruleType": "non_null", "columns": ["contact_id"], "blocking": True}
                ],
                "customRules": [
                    {
                        "name": "max_contacts_check",
                        "templateFile": "assertions/contact_count.sql",
                        "params": {"max_count": 1000},
                        "blocking": False,
                    }
                ],
            },
        }
    }
    table_settings_file.write_text(yaml.dump(settings), encoding="utf-8")

    output_dir = tmp_path / "dist"
    output_dir.mkdir()
    (module_src_dir / "annotations").mkdir()

    resolved_mod, ctx = _make_resolved_product_and_ctx(
        module_dir=module_src_dir,
        output_dir=output_dir,
        table_settings_file=table_settings_file,
    )
    GenericProductBuilder().build(resolved_mod, ctx)

    out_file = ctx.module_output_dir(resolved_mod) / "customer_contacts.js"
    assert out_file.exists()
    content = out_file.read_text(encoding="utf-8")

    match = re.search(r"const tableConfig = (\{.*?\});", content, re.DOTALL)
    assert match, f"tableConfig not found in content: {content}"
    config = json.loads(match.group(1))

    assert "assertions" in config
    assertions = config["assertions"]
    assert assertions["enabled"] is True
    assert assertions["lookbackDays"] == 5
    assert len(assertions["standardRules"]) == 1
    assert assertions["standardRules"][0]["ruleType"] == "non_null"
    assert assertions["standardRules"][0]["columns"] == ["contact_id"]
    assert assertions["standardRules"][0]["blocking"] is True

    assert len(assertions["customRules"]) == 1
    custom_rule = assertions["customRules"][0]
    assert custom_rule["name"] == "max_contacts_check"
    assert custom_rule["blocking"] is False

    assert ctx.blocking_assertions == [
        BlockingAssertions(
            ConfigModuleCategory.PRODUCT,
            "customer_contacts",
            "customer_contacts",
            (assertions["standardRules"][0]["assertionName"],),
        )
    ]
    assert custom_rule["sqlExpression"] == "SELECT * FROM ${self()} WHERE count > 1000"
    assert "templateFile" not in custom_rule
    assert "params" not in custom_rule
    assert "dependencies" not in config


def test_load_annotations_catches_oserror_on_open(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    module_src_dir = tmp_path / "src"
    annotations_dir = module_src_dir / "annotations"
    annotations_dir.mkdir(parents=True)
    (annotations_dir / "customer_contacts.yaml").write_text("description: test\n", encoding="utf-8")
    resolved_mod, _ = _make_resolved_product_and_ctx(
        module_dir=module_src_dir, output_dir=tmp_path / "dist"
    )

    builder = GenericProductBuilder()
    with (
        mock.patch("builtins.open", side_effect=OSError("Permission denied")),
        caplog.at_level("WARNING"),
    ):
        result = builder.load_annotations(resolved_mod, "customer_contacts")

    assert result is None
    assert len(caplog.records) == 1
    assert "Failed to load or validate annotations" in caplog.text


def test_cluster_config_empty_columns_omits_cluster_by() -> None:
    builder = GenericProductBuilder()
    item = ProductTableItem(cluster_details=ClusterDetails(columns=[]))
    assert builder._get_cluster_config(item) == {}


def test_build_table_config_preserves_user_bigquery_block() -> None:
    builder = GenericProductBuilder()
    t_config = ProductTableItem.model_validate(
        {
            "materializationType": "table",
            "partitionDetails": {
                "column": "created_date",
                "partitionType": "time",
                "dataType": "DATE",
                "timeGrain": "DAY",
            },
            "clusterDetails": {"columns": ["contact_id"]},
            "bigQueryLabels": [{"key": "env", "value": "prod"}],
            "bigquery": {
                "requirePartitionFilter": True,
                "partitionExpirationDays": 90,
                "labels": {"custom_bq_label": "retained"},
            },
        }
    )

    table_config = builder.build_table_config(
        table_name="customer_contacts",
        t_config=t_config,
        module_id="customer_contacts",
        module_path="custom.crm.products.customer_contacts",
        manifest=_make_manifest(),
    )

    assert table_config["bigquery"]["requirePartitionFilter"] is True
    assert table_config["bigquery"]["partitionExpirationDays"] == 90
    assert "partitionBy" not in table_config["bigquery"]
    assert table_config["partitionDetails"] == {
        "column": "created_date",
        "partitionType": "time",
        "dataType": "DATE",
        "timeGrain": "DAY",
    }
    assert table_config["bigquery"]["clusterBy"] == ["contact_id"]
    assert table_config["bigquery"]["labels"]["custom_bq_label"] == "retained"
    assert table_config["bigquery"]["labels"]["env"] == "prod"
    assert table_config["bigquery"]["labels"]["module_id"] == "customer_contacts"


def test_build_table_config_defaults_table_without_settings_entry() -> None:
    builder = GenericProductBuilder()
    table_config = builder.build_table_config(
        table_name="customer_contacts",
        t_config=None,
        module_id="customer_contacts",
        module_path="custom.crm.products.customer_contacts",
        manifest=_make_manifest(),
    )

    assert table_config["materializationType"] == "table"


@pytest.mark.parametrize(
    "settings_entry",
    [
        {"materializationType": "incremental"},
        {"materialization_type": "incremental"},
    ],
    ids=["camel_case_alias", "field_name"],
)
def test_build_table_config_explicit_incremental_overrides_generic_default(
    settings_entry: dict[str, Any],
) -> None:
    builder = GenericProductBuilder()
    t_config = ProductTableItem.model_validate(settings_entry)

    table_config = builder.build_table_config(
        table_name="customer_contacts",
        t_config=t_config,
        module_id="customer_contacts",
        module_path="custom.crm.products.customer_contacts",
        manifest=_make_manifest(),
    )

    assert table_config["materializationType"] == "incremental"


def test_build_table_config_entry_without_materialization_uses_generic_default() -> None:
    builder = GenericProductBuilder()
    t_config = ProductTableItem.model_validate({"dataformTags": ["tag1"]})

    table_config = builder.build_table_config(
        table_name="customer_contacts",
        t_config=t_config,
        module_id="customer_contacts",
        module_path="custom.crm.products.customer_contacts",
        manifest=_make_manifest(),
    )

    assert table_config["materializationType"] == "table"
    assert table_config["tags"] == ["tag1"]


@pytest.mark.parametrize(
    "invalid_yaml",
    [
        "1: orphan\ndescription: Customer contacts\n",
        "table: customer_contacts\ndescription: Customer contacts\n",
        (
            "description: Customer contacts\n"
            "fields:\n"
            "  - name: id\n"
            "    description: ID\n"
            "    type: STRING\n"
        ),
        "description: Customer contacts\nfields:\n  - name: '   '\n    description: Blank name\n",
        (
            "description: Customer contacts\n"
            "fields:\n"
            "  - name: id\n"
            "    description: First\n"
            "  - name: id\n"
            "    description: Duplicate\n"
        ),
    ],
    ids=[
        "non_string_top_level_key",
        "extra_string_top_level_key",
        "extra_field_annotation_key",
        "blank_field_name",
        "duplicate_field_names",
    ],
)
def test_load_annotations_rejects_unknown_yaml_keys(
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
    invalid_yaml: str,
) -> None:
    module_src_dir = tmp_path / "src"
    annotations_dir = module_src_dir / "annotations"
    annotations_dir.mkdir(parents=True)
    (annotations_dir / "customer_contacts.yaml").write_text(invalid_yaml, encoding="utf-8")
    resolved_mod, _ = _make_resolved_product_and_ctx(
        module_dir=module_src_dir, output_dir=tmp_path / "dist"
    )

    builder = GenericProductBuilder()
    with caplog.at_level("WARNING"):
        result = builder.load_annotations(resolved_mod, "customer_contacts")

    assert result is None
    assert len(caplog.records) == 1
    assert "Failed to load or validate annotations" in caplog.text


def test_build_table_config_without_assertion_context_skips_assertion_outputs() -> None:
    t_config = ProductTableItem.model_validate(
        {"assertions": {"standardRules": [{"ruleType": "non_null", "columns": ["id"]}]}}
    )

    table_config = GenericProductBuilder().build_table_config(
        table_name="customer_contacts",
        t_config=t_config,
        module_id="customer_contacts",
        module_path="custom.crm.products.customer_contacts",
        manifest=_make_manifest(),
    )

    assert "assertions" not in table_config


def test_flat_product_builder_emits_schemaless_module_settings_as_literal_var(
    tmp_path: pathlib.Path,
) -> None:
    module_src_dir = tmp_path / "src"
    definitions_dir = module_src_dir / "definitions"
    definitions_dir.mkdir(parents=True)
    (definitions_dir / "customer_contacts.js").write_text(
        "// ___MODULE_CONTEXT___\n// ___TABLE_CONFIG___\n",
        encoding="utf-8",
    )
    (module_src_dir / "annotations").mkdir()
    table_settings_file = tmp_path / "table_settings.yaml"
    table_settings_file.write_text(
        yaml.dump({"customer_contacts": {"materializationType": "view"}}),
        encoding="utf-8",
    )
    output_dir = tmp_path / "dist"
    output_dir.mkdir()

    resolved_mod, ctx = _make_resolved_product_and_ctx(
        module_dir=module_src_dir,
        output_dir=output_dir,
        table_settings_file=table_settings_file,
    )
    settings_payload = MappingProxyType(
        {
            "targetCurrencies": ["EUR", "GBP"],
            "rateType": "P",
            "nested": MappingProxyType(
                {
                    "freezing_temp_c": 0.0,
                    "forecast_init_lookback_days": None,
                    "enabled": False,
                    "empty_str": "",
                    "cutoff_date": datetime.date(2026, 1, 15),
                    "threshold": decimal.Decimal("12.5"),
                }
            ),
        }
    )
    resolved_with_ms = dataclasses.replace(resolved_mod, module_settings=settings_payload)

    FlatProductBuilder().build(resolved_with_ms, ctx)

    entry = ctx.config_entries[ConfigModuleCategory.PRODUCT.value]["customer_contacts"]
    assert "moduleSettings" in entry
    ms_var = entry["moduleSettings"]
    assert isinstance(ms_var, DataformVar)
    assert ms_var.fallbacks == []
    assert ms_var.value == {
        "targetCurrencies": ["EUR", "GBP"],
        "rateType": "P",
        "nested": {
            "freezing_temp_c": 0.0,
            "forecast_init_lookback_days": None,
            "enabled": False,
            "empty_str": "",
            "cutoff_date": "2026-01-15",
            "threshold": 12.5,
        },
    }


def test_flat_product_builder_emits_typed_pydantic_module_settings_by_alias(
    tmp_path: pathlib.Path,
) -> None:
    class _TypedProductSettings(CortexBaseModel):
        reporting_currency: str = pydantic.Field(alias="reportingCurrency")
        fiscal_year_start_month: int = pydantic.Field(default=1, alias="fiscalYearStartMonth")
        sap_client: str | None = pydantic.Field(default=None, alias="sapClient")

    module_src_dir = tmp_path / "src"
    definitions_dir = module_src_dir / "definitions"
    definitions_dir.mkdir(parents=True)
    (definitions_dir / "customer_contacts.js").write_text(
        "// ___MODULE_CONTEXT___\n// ___TABLE_CONFIG___\n",
        encoding="utf-8",
    )
    (module_src_dir / "annotations").mkdir()
    table_settings_file = tmp_path / "table_settings.yaml"
    table_settings_file.write_text(
        yaml.dump({"customer_contacts": {"materializationType": "view"}}),
        encoding="utf-8",
    )
    output_dir = tmp_path / "dist"
    output_dir.mkdir()

    resolved_mod, ctx = _make_resolved_product_and_ctx(
        module_dir=module_src_dir,
        output_dir=output_dir,
        table_settings_file=table_settings_file,
    )
    typed_settings = _TypedProductSettings.model_validate({"reportingCurrency": "EUR"})
    resolved_with_ms = dataclasses.replace(resolved_mod, module_settings=typed_settings)

    FlatProductBuilder().build(resolved_with_ms, ctx)

    entry = ctx.config_entries[ConfigModuleCategory.PRODUCT.value]["customer_contacts"]
    ms_var = entry["moduleSettings"]
    assert isinstance(ms_var, DataformVar)
    assert ms_var.fallbacks == []
    assert ms_var.value == {
        "reportingCurrency": "EUR",
        "fiscalYearStartMonth": 1,
        "sapClient": None,
    }


def test_flat_product_builder_omits_module_settings_when_none_and_emits_empty_dict(
    tmp_path: pathlib.Path,
) -> None:
    module_src_dir = tmp_path / "src"
    definitions_dir = module_src_dir / "definitions"
    definitions_dir.mkdir(parents=True)
    (definitions_dir / "customer_contacts.js").write_text(
        "// ___MODULE_CONTEXT___\n// ___TABLE_CONFIG___\n",
        encoding="utf-8",
    )
    (module_src_dir / "annotations").mkdir()
    table_settings_file = tmp_path / "table_settings.yaml"
    table_settings_file.write_text(
        yaml.dump({"customer_contacts": {"materializationType": "view"}}),
        encoding="utf-8",
    )

    out_none = tmp_path / "dist_none"
    out_none.mkdir()
    resolved_none, ctx_none = _make_resolved_product_and_ctx(
        module_dir=module_src_dir,
        output_dir=out_none,
        table_settings_file=table_settings_file,
    )
    FlatProductBuilder().build(resolved_none, ctx_none)
    assert (
        "moduleSettings"
        not in ctx_none.config_entries[ConfigModuleCategory.PRODUCT.value]["customer_contacts"]
    )

    out_empty = tmp_path / "dist_empty"
    out_empty.mkdir()
    resolved_empty, ctx_empty = _make_resolved_product_and_ctx(
        module_dir=module_src_dir,
        output_dir=out_empty,
        table_settings_file=table_settings_file,
    )
    FlatProductBuilder().build(
        dataclasses.replace(resolved_empty, module_settings=MappingProxyType({})),
        ctx_empty,
    )
    empty_entry = ctx_empty.config_entries[ConfigModuleCategory.PRODUCT.value]["customer_contacts"]
    assert isinstance(empty_entry["moduleSettings"], DataformVar)
    assert empty_entry["moduleSettings"].fallbacks == []
    assert empty_entry["moduleSettings"].value == {}


def test_serialize_module_settings_normalizes_basemodel_and_mapping_identically() -> None:
    class _RateMode(enum.Enum):
        SPOT = "M"

    class _NestedSchema(CortexBaseModel):
        amount_value: decimal.Decimal = pydantic.Field(alias="amountValue")

    class _ModelWithProxy(pydantic.BaseModel):
        model_config = pydantic.ConfigDict(arbitrary_types_allowed=True)

        threshold_amount: decimal.Decimal = pydantic.Field(alias="thresholdAmount")
        rate_mode: _RateMode = pydantic.Field(alias="rateMode")
        cutoff_date: datetime.date = pydantic.Field(alias="cutoffDate")
        source_path: pathlib.PurePosixPath = pydantic.Field(alias="sourcePath")
        trace_id: uuid.UUID = pydantic.Field(alias="traceId")
        allowed_codes: frozenset[str] = pydantic.Field(alias="allowedCodes")
        nested_proxy: MappingProxyType[str, Any] = pydantic.Field(alias="nestedProxy")

    fixed_uuid = uuid.UUID("12345678-1234-5678-1234-567812345678")
    inner_model = _NestedSchema.model_validate({"amountValue": decimal.Decimal("9.25")})
    raw_fields: dict[str, Any] = {
        "thresholdAmount": decimal.Decimal("12.50"),
        "rateMode": _RateMode.SPOT,
        "cutoffDate": datetime.date(2026, 2, 1),
        "sourcePath": pathlib.PurePosixPath("data/rates.yaml"),
        "traceId": fixed_uuid,
        "allowedCodes": frozenset({"ZP", "KZ"}),
        "nestedProxy": MappingProxyType({"nested": inner_model}),
    }

    from_model = FlatProductBuilder._serialize_module_settings(
        _ModelWithProxy(**raw_fields),
        module_id="prod_fin",
    )
    from_mapping = FlatProductBuilder._serialize_module_settings(
        MappingProxyType(raw_fields),
        module_id="prod_fin",
    )

    expected = {
        "thresholdAmount": 12.5,
        "rateMode": "M",
        "cutoffDate": "2026-02-01",
        "sourcePath": "data/rates.yaml",
        "traceId": str(fixed_uuid),
        "allowedCodes": ["KZ", "ZP"],
        "nestedProxy": {"nested": {"amountValue": 9.25}},
    }
    assert from_model == expected
    assert from_mapping == expected
    assert type(from_model["thresholdAmount"]) is float
    assert type(from_mapping["thresholdAmount"]) is float
    json.dumps(from_model, allow_nan=False)


@pytest.mark.parametrize(
    ("bad_value", "expected_msg"),
    [
        (float("nan"), "Non-finite float value"),
        (float("inf"), "Non-finite float value"),
        (float("-inf"), "Non-finite float value"),
        (decimal.Decimal("NaN"), "Non-finite Decimal value"),
        (decimal.Decimal("sNaN"), "Non-finite Decimal value"),
        (decimal.Decimal("Infinity"), "Non-finite Decimal value"),
        (decimal.Decimal("-Infinity"), "Non-finite Decimal value"),
        (decimal.Decimal("1e400"), "overflows float"),
        (b"raw-bytes", "Unsupported moduleSettings value of type 'bytes'"),
        (bytearray(b"raw"), "Unsupported moduleSettings value of type 'bytearray'"),
        (complex(1, 2), "Unsupported moduleSettings value of type 'complex'"),
        (object(), "Unsupported moduleSettings value of type 'object'"),
    ],
)
def test_serialize_module_settings_rejects_non_json_and_non_finite_values(
    bad_value: Any,
    expected_msg: str,
) -> None:
    class _ArbitrarySettings(pydantic.BaseModel):
        model_config = pydantic.ConfigDict(arbitrary_types_allowed=True)
        nested: dict[str, Any]

    with pytest.raises(CortexConfigError) as mapping_exc:
        FlatProductBuilder._serialize_module_settings(
            MappingProxyType({"nested": {"bad": bad_value}}),
            module_id="mod_bad",
        )
    assert expected_msg in mapping_exc.value.message
    assert "mod_bad" in mapping_exc.value.message
    assert "moduleSettings.nested.bad" in mapping_exc.value.message

    with pytest.raises(CortexConfigError) as model_exc:
        FlatProductBuilder._serialize_module_settings(
            _ArbitrarySettings(nested={"bad": bad_value}),
            module_id="mod_bad",
        )
    assert expected_msg in model_exc.value.message
    assert "mod_bad" in model_exc.value.message
    assert "moduleSettings.nested.bad" in model_exc.value.message


def test_serialize_module_settings_rejects_bad_keys_cycles_and_non_object_roots() -> None:
    with pytest.raises(CortexConfigError, match="mapping key type 'bytes'.*mod_keys"):
        FlatProductBuilder._serialize_module_settings(
            {b"k": "v"},  # type: ignore[dict-item]
            module_id="mod_keys",
        )

    with pytest.raises(CortexConfigError, match="Non-finite float key.*mod_keys"):
        FlatProductBuilder._serialize_module_settings(
            {float("nan"): "v"},  # type: ignore[dict-item]
            module_id="mod_keys",
        )

    cyclic_dict: dict[str, Any] = {}
    cyclic_dict["self"] = cyclic_dict
    with pytest.raises(CortexConfigError, match="Circular reference.*mod_cycle"):
        FlatProductBuilder._serialize_module_settings(cyclic_dict, module_id="mod_cycle")

    cyclic_list: list[Any] = []
    cyclic_list.append(cyclic_list)
    with pytest.raises(CortexConfigError, match="Circular reference.*mod_cycle"):
        FlatProductBuilder._serialize_module_settings({"items": cyclic_list}, module_id="mod_cycle")

    class _ListRoot(pydantic.RootModel[list[str]]):
        pass

    with pytest.raises(CortexConfigError, match="Expected object payload.*mod_root"):
        FlatProductBuilder._serialize_module_settings(
            _ListRoot(["a"]),
            module_id="mod_root",
        )

    with pytest.raises(CortexConfigError, match="Unsupported moduleSettings type.*mod_root"):
        FlatProductBuilder._serialize_module_settings(
            "invalid",  # type: ignore[arg-type]
            module_id="mod_root",
        )


def test_flat_product_builder_sparse_override_partition_pruning_end_to_end(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Sparse declarative partitionPruning compiles and propagates cleanly through builder -> JS."""
    import subprocess

    from common.schemas.table_settings_schema import merge_product_table_maps

    part = {"column": "budat", "partitionType": "time", "dataType": "DATE", "timeGrain": "month"}
    default_item = ProductTableItem.model_validate(
        {
            "materializationType": "incremental",
            "partitionDetails": part,
            "partitionPruning": {"lookbackDays": 30},
            "bigquery": {"requirePartitionFilter": True},
        }
    )
    override_item = ProductTableItem.model_validate(
        {
            "partitionPruning": {"lookbackDays": 90, "timeZone": "America/New_York"},
            "lookbackMinutes": 1440,
        }
    )
    merged = merge_product_table_maps({"journal": default_item}, {"journal": override_item})

    with caplog.at_level("WARNING"):
        table_config = FlatProductBuilder().build_table_config(
            table_name="journal",
            t_config=merged["journal"],
            module_id="fin",
            module_path="cortex.sap.products.universal_journal",
            manifest=ManifestConfig(category=ModuleCategory.FOUNDATIONAL_PRODUCT),
        )

    expected_sql = (
        "`budat` >= DATE_TRUNC(DATE_SUB(CURRENT_DATE('America/New_York'), INTERVAL 90 DAY), MONTH)"
    )
    assert "enables opt-in 'partitionPruning'" in caplog.text
    assert "steady-state 'lookbackMinutes' (1440 minutes)" in caplog.text
    assert "default to timeZone='UTC'" not in caplog.text
    assert "cortex_partition_filter_mode=disabled" in caplog.text
    assert "cortex_watermark_override=2025-01-01T00:00:00Z" in caplog.text
    assert "cortex_lookback_minutes" in caplog.text
    assert table_config["lookbackMinutes"] == 1440
    assert table_config["bigquery"]["requirePartitionFilter"] is True
    assert table_config["bigquery"]["updatePartitionFilter"] == expected_sql

    # Omitted lookbackMinutes and timeZone report the 30-minute product default and UTC reminder.
    caplog.clear()
    with caplog.at_level("WARNING"):
        FlatProductBuilder().build_table_config(
            table_name="journal",
            t_config=default_item,
            module_id="fin",
            module_path="cortex.sap.products.universal_journal",
            manifest=ManifestConfig(category=ModuleCategory.FOUNDATIONAL_PRODUCT),
        )
    assert "steady-state 'lookbackMinutes' (30 minutes)" in caplog.text
    assert "default to timeZone='UTC'" in caplog.text

    from common.schemas.enums import MaterializationType

    # Rolling window <= effective lookbackMinutes fails closed even if model validation was skipped.
    narrow_item = ProductTableItem.model_construct(
        materialization_type=MaterializationType.INCREMENTAL,
        partition_details=default_item.partition_details,
        partition_pruning=default_item.partition_pruning.model_copy(update={"lookback_days": 1}),  # type: ignore[union-attr]
        lookback_minutes=1440,
    )
    with pytest.raises(CortexConfigError, match="must strictly exceed"):
        FlatProductBuilder().build_table_config(
            table_name="journal",
            t_config=narrow_item,
            module_id="fin",
            module_path="cortex.sap.products.universal_journal",
            manifest=ManifestConfig(category=ModuleCategory.FOUNDATIONAL_PRODUCT),
        )

    repo_root = pathlib.Path(__file__).resolve().parents[4]
    publish_cfg_js = repo_root / "src" / "dataform_includes" / "publish_config.js"
    script = (
        f"const pc = require({json.dumps(str(publish_cfg_js))});"
        f"const out = pc.getPublishConfig('incremental', {json.dumps(table_config)}, "
        "{targetProjectId: 'p', targetDatasetId: 'd'}, ['id']);"
        "console.log(JSON.stringify("
        "{bigquery: out.bigquery, lookbackMinutes: out.lookbackMinutes}));"
    )
    res = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)
    js_out = json.loads(res.stdout)
    assert js_out["lookbackMinutes"] == 1440
    assert js_out["bigquery"]["requirePartitionFilter"] is True
    assert js_out["bigquery"]["updatePartitionFilter"] == expected_sql


def test_generic_product_builder_rejects_incremental_only_settings_under_table_default() -> None:
    """GenericProductBuilder defaults omitted materializationType to table."""
    part = {"column": "budat", "partitionType": "time", "dataType": "DATE"}
    for payload in (
        {"partitionDetails": part, "partitionPruning": {"minValue": "2026-01-01"}},
        {"lookbackMinutes": 60},
    ):
        item = ProductTableItem.model_validate(payload)
        with pytest.raises(CortexConfigError, match="incremental.*table"):
            GenericProductBuilder().build_table_config(
                table_name="contacts",
                t_config=item,
                module_id="crm",
                module_path="custom.crm.products.contacts",
                manifest=_make_manifest(),
            )

    # Legacy bigquery.updatePartitionFilter warns on load and remains an untouched 7.0 pass-through.
    with pytest.warns(DeprecationWarning, match="bigquery.updatePartitionFilter"):
        legacy_item = ProductTableItem.model_validate(
            {
                "materializationType": "incremental",
                "partitionDetails": part,
                "bigquery": {
                    "requirePartitionFilter": True,
                    "updatePartitionFilter": "budat >= DATE '2026-01-01'",
                },
            }
        )
    built = FlatProductBuilder().build_table_config(
        table_name="contacts",
        t_config=legacy_item,
        module_id="crm",
        module_path="custom.crm.products.contacts",
        manifest=_make_manifest(),
    )
    assert built["bigquery"]["requirePartitionFilter"] is True
    assert built["bigquery"]["updatePartitionFilter"] == "budat >= DATE '2026-01-01'"

    # Unpartitioned table with partitionPruning fails closed in builder.
    unpart_item = ProductTableItem.model_validate({"partitionPruning": {"lookbackDays": 30}})
    with pytest.raises(CortexConfigError, match="partitionDetails"):
        FlatProductBuilder().build_table_config(
            table_name="journal",
            t_config=unpart_item,
            module_id="fin",
            module_path="cortex.sap.products.universal_journal",
            manifest=ManifestConfig(category=ModuleCategory.FOUNDATIONAL_PRODUCT),
        )

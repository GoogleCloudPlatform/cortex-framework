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

"""Unit tests for SapDataFoundationBuilder."""

from __future__ import annotations

import json
import pathlib
import re
import subprocess
from types import MappingProxyType
from typing import Any
from unittest import mock

import pydantic
import pytest
import yaml
from cortex.builders.sap_foundation_builder import (
    SapDataFoundationBuilder,
    _render_data_foundation_js,
)
from cortex.schemas.sap_foundation_schemas import (
    SapFoundationTableItem,
    SapFoundationTableSettings,
    SAPModuleSettings,
)

from common.builders.assertion_resolver import BlockingAssertions
from common.builders.base import BuildContext
from common.builders.foundation_builder import FoundationBuilder
from common.errors import CortexBuildError, CortexConfigError
from common.schemas.annotation_schema import TableAnnotation
from common.schemas.config_schema import (
    DataFoundationModuleConfig,
    DatasetConfig,
    GlobalConfig,
)
from common.schemas.enums import ConfigModuleCategory, ModuleCategory
from common.schemas.manifest_schema import ManifestConfig
from common.schemas.workspace_schema import ResolvedFoundationModule
from common.services.workspace_resolver import WorkspaceResolver
from common.utils import labels as labels_util


def _make_sap_foundation_node_and_ctx(
    *,
    module_dir: pathlib.Path,
    output_dir: pathlib.Path,
    table_settings_file: pathlib.Path,
    sap_version: str = "ecc",
    required_tables: set[str] | None = None,
    definitions_dir: str = "definitions/cortex/sap/foundations/erp",
) -> tuple[ResolvedFoundationModule, BuildContext]:
    raw = yaml.safe_load(table_settings_file.read_text(encoding="utf-8")) or {}
    ts = SapFoundationTableSettings.model_validate(raw)
    manifest = ManifestConfig(
        category=ModuleCategory.FOUNDATION,
        builder="cortex.sap_foundation",
        dependencies={},
    )
    mod_settings = SAPModuleSettings.model_validate({"sapVersion": sap_version, "mandt": "100"})
    mod_cfg = DataFoundationModuleConfig.model_validate(
        {
            "moduleId": "erp",
            "modulePath": "cortex.sap.foundations.sap",
            "dataSourceId": "sap_source",
            "dataTargetId": "sap_target",
            "moduleSettings": {"sapVersion": sap_version, "mandt": "100"},
        }
    )
    resolved_mod = ResolvedFoundationModule(
        module_id="erp",
        module_path="cortex.sap.foundations.sap",
        namespace="cortex",
        enabled=True,
        category=ModuleCategory.FOUNDATION,
        manifest=manifest,
        module_dir=module_dir,
        namespace_root=module_dir.parent,
        definitions_dir=definitions_dir,
        builder_cls=SapDataFoundationBuilder,
        module_settings=mod_settings,
        table_settings=ts,
        table_settings_file=table_settings_file,
        domain_variants=MappingProxyType({"sap": frozenset({sap_version})}),
        resolved_dependencies=MappingProxyType({}),
        required_tables=frozenset(t.lower() for t in required_tables)
        if required_tables is not None
        else None,
        config=mod_cfg,
        source_dataset=DatasetConfig(
            id="sap_source", projectId="source-proj", datasetId="source-ds"
        ),
        target_dataset=DatasetConfig(
            id="sap_target", projectId="target-proj", datasetId="target-ds"
        ),
    )
    global_cfg = GlobalConfig.model_validate(
        {
            "buildEnvironment": {"buildProjectId": "build-proj"},
            "data": {
                "bigQueryLocation": "US",
                "datasets": [
                    {"id": "sap_source", "projectId": "source-proj", "datasetId": "source-ds"},
                    {"id": "sap_target", "projectId": "target-proj", "datasetId": "target-ds"},
                ],
                "modules": {"foundation": [], "product": []},
            },
        }
    )
    ws = mock.MagicMock()
    ws.global_config = global_cfg
    ws.workspace_root = module_dir
    ctx = BuildContext(output_dir=output_dir, workspace=ws)
    return resolved_mod, ctx


def test_build_with_required_tables_filters_output(tmp_path: pathlib.Path) -> None:
    table_settings_file = tmp_path / "table_settings.yaml"
    settings = {
        "common": [
            {"source": {"tableName": "MARA"}, "target": {"tableName": "mara"}},
            {"source": {"tableName": "KNA1"}, "target": {"tableName": "kna1"}},
        ]
    }
    table_settings_file.write_text(yaml.dump(settings), encoding="utf-8")

    output_dir = tmp_path / "dist"
    output_dir.mkdir()

    mock_provider = mock.MagicMock()
    mock_provider.get_schema_and_keys.return_value = ([], [], {})

    node, ctx = _make_sap_foundation_node_and_ctx(
        module_dir=tmp_path,
        output_dir=output_dir,
        table_settings_file=table_settings_file,
        required_tables={"KNA1"},
    )
    SapDataFoundationBuilder().build(node, ctx, provider=mock_provider)

    assert len(ctx.sources) == 1
    source = next(iter(ctx.sources))
    assert source.table == "KNA1"


def test_build_with_deploy_always_ignores_filter(tmp_path: pathlib.Path) -> None:
    table_settings_file = tmp_path / "table_settings.yaml"
    settings = {
        "common": [
            {
                "source": {"tableName": "MARA"},
                "target": {"tableName": "mara"},
                "deployAlways": True,
            },
            {"source": {"tableName": "KNA1"}, "target": {"tableName": "kna1"}},
        ]
    }
    table_settings_file.write_text(yaml.dump(settings), encoding="utf-8")

    output_dir = tmp_path / "dist"
    output_dir.mkdir()

    mock_provider = mock.MagicMock()
    mock_provider.get_schema_and_keys.return_value = ([], [], {})

    node, ctx = _make_sap_foundation_node_and_ctx(
        module_dir=tmp_path,
        output_dir=output_dir,
        table_settings_file=table_settings_file,
        required_tables={"KNA1"},
    )
    SapDataFoundationBuilder().build(node, ctx, provider=mock_provider)

    assert len(ctx.sources) == 2
    tables = {s.table for s in ctx.sources}
    assert "MARA" in tables
    assert "KNA1" in tables


def test_workspace_resolver_records_error_on_invalid_yaml(tmp_path: pathlib.Path) -> None:
    table_settings_file = tmp_path / "table_settings.yaml"
    table_settings_file.write_text("invalid: yaml: : :", encoding="utf-8")

    cfg = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "datasets": [
                    {"id": "raw_ds", "projectId": "p", "datasetId": "raw"},
                    {"id": "cdc_ds", "projectId": "p", "datasetId": "cdc"},
                ],
                "modules": {
                    "foundation": [
                        {
                            "moduleId": "erp",
                            "modulePath": "cortex.sap.foundations.sap",
                            "dataSourceId": "raw_ds",
                            "dataTargetId": "cdc_ds",
                            "moduleSettings": {"sapVersion": "ecc", "mandt": "100"},
                            "tableSettings": str(table_settings_file),
                        }
                    ],
                    "product": [],
                },
            }
        }
    )
    ws = WorkspaceResolver.resolve(cfg, config_dir=tmp_path)
    assert any("erp" in err for err in ws.resolution_errors)


def test_sap_foundation_table_settings_rejects_invalid_schema() -> None:
    import pytest

    with pytest.raises(pydantic.ValidationError):
        SapFoundationTableSettings.model_validate({"common": [{"source": "invalid_format"}]})


def test_render_data_foundation_js_escapes_injection_payloads() -> None:
    table_item = SapFoundationTableItem.model_validate(
        {
            "source": {"tableName": 'MARA"); process.exit(1); //'},
            "target": {"tableName": "mara", "dataformTags": ["sap", "ecc"]},
        }
    )
    annotations = TableAnnotation(description="Test table description")

    payload_module_id = 'erp"]; require("child_process").execSync("whoami"); //'
    js_content = _render_data_foundation_js(
        module_id=payload_module_id,
        table_config=table_item,
        columns=["mandt", "matnr"],
        keys=["mandt", "matnr"],
        column_types={"mandt": "STRING", "matnr": "STRING"},
        annotations=annotations,
    )

    escaped_module = 'erp\\"]; require(\\"child_process\\").execSync(\\"whoami\\"); //'
    escaped_source = 'MARA\\"); process.exit(1); //'
    assert f'database: config.foundation["{escaped_module}"].targetProjectId' in js_content
    assert f'schema: config.foundation["{escaped_module}"].targetDatasetId' in js_content
    assert f'config.foundation["{escaped_module}"].sourceDatasetId' in js_content
    assert f'"{escaped_source}"' in js_content
    assert 'config.foundation.erp"]' not in js_content


def test_sap_cdc_js_escapes_bigquery_string() -> None:
    sap_cdc_path = (
        pathlib.Path(__file__).parents[5]
        / "src"
        / "data_modules"
        / "cortex"
        / "includes"
        / "sap_cdc.js"
    )
    assert sap_cdc_path.exists()
    content = sap_cdc_path.read_text(encoding="utf-8")

    assert "function escapeBigQueryString(str)" in content
    assert "escapeBigQueryString(config.table_description)" in content
    assert "escapeBigQueryString(d)" in content


def test_build_with_custom_sap_table_name(tmp_path: pathlib.Path) -> None:
    table_settings_file = tmp_path / "table_settings.yaml"
    settings = {
        "common": [
            {
                "source": {"tableName": "raw_bkpf", "sapTableName": "bkpf"},
                "target": {"tableName": "bkpf"},
            }
        ]
    }
    table_settings_file.write_text(yaml.dump(settings), encoding="utf-8")

    ann_dir = tmp_path / "annotations"
    ann_dir.mkdir()
    (ann_dir / "bkpf.yaml").write_text(
        yaml.dump({"description": "Accounting Header description"}), encoding="utf-8"
    )

    output_dir = tmp_path / "dist"
    output_dir.mkdir()

    mock_provider = mock.MagicMock()
    mock_provider.get_schema_and_keys.return_value = (
        ["mandt", "bukrs", "belnr", "gjahr"],
        ["mandt", "bukrs", "belnr", "gjahr"],
        {"mandt": "STRING", "bukrs": "STRING", "belnr": "STRING", "gjahr": "STRING"},
    )

    node, ctx = _make_sap_foundation_node_and_ctx(
        module_dir=tmp_path,
        output_dir=output_dir,
        table_settings_file=table_settings_file,
        required_tables={"bkpf"},
    )
    SapDataFoundationBuilder().build(node, ctx, provider=mock_provider)

    assert len(ctx.sources) == 1
    assert next(iter(ctx.sources)).table == "raw_bkpf"

    assert mock_provider.get_schema_and_keys.call_count == 2
    mock_provider.get_schema_and_keys.assert_called_with(
        "source-proj",
        "source-ds",
        "raw_bkpf",
        is_cdc=True,
        sap_table="bkpf",
        keys_override=None,
    )

    mod_out = ctx.module_output_dir(node)
    js_file = mod_out / "bkpf.js"
    assert js_file.exists()
    assert not (mod_out / "bkpf.sqlx").exists()
    assert not (mod_out / "bkpf_assertions.js").exists()
    js_content = js_file.read_text(encoding="utf-8")
    assert 'const publisher = require("includes/publisher.js");' in js_content
    assert 'publisher.operate(\n  "bkpf",' in js_content
    assert "target_ref: ctx.self()," in js_content
    assert 'config.foundation["erp"].sourceDatasetId,\n      "raw_bkpf"' in js_content
    assert '"Accounting Header description"' in js_content


def test_render_data_foundation_js_with_assertions() -> None:
    table_item = SapFoundationTableItem.model_validate(
        {
            "source": {"tableName": "MARA"},
            "target": {"tableName": "mara", "dataformTags": ["sap", "ecc"]},
        }
    )
    annotations = TableAnnotation(description="MARA material table")
    assertions = {
        "enabled": True,
        "standardRules": [
            {
                "ruleType": "non_null",
                "columns": ["matnr"],
                "blocking": True,
            }
        ],
        "customRules": [
            {
                "name": "valid_matnr_pattern",
                "sqlExpression": (
                    "SELECT * FROM ${self()} WHERE REGEXP_CONTAINS(matnr, r'^[0-9]+$')"
                ),
                "blocking": False,
            }
        ],
    }

    js_content = _render_data_foundation_js(
        module_id="erp",
        table_config=table_item,
        columns=["mandt", "matnr"],
        keys=["mandt", "matnr"],
        column_types={"mandt": "STRING", "matnr": "STRING"},
        annotations=annotations,
        assertions=assertions,
    )

    assert 'const sap_cdc = require("includes/sap_cdc.js");' in js_content
    assert 'const publisher = require("includes/publisher.js");' in js_content
    assert 'const assertion_helper = require("includes/assertion_helper.js");' in js_content
    assert js_content.count("const tableAssertions =") == 1
    assert js_content.count('"valid_matnr_pattern"') == 1
    assert "assertions: tableAssertions," in js_content
    assert 'table_name: "mara",' in js_content
    assert 'module_config: config.foundation["erp"],' in js_content
    assert "assertion_helper.createTableAssertions(" in js_content
    assert 'tableName: "mara"' in js_content
    assert 'tags: ["sap", "ecc"]' in js_content
    assert 'config.foundation["erp"],' in js_content
    assert '["mandt", "matnr"]' in js_content
    assert '"ruleType": "non_null"' in js_content
    assert '"columns"' in js_content
    assert '"matnr"' in js_content
    assert "SELECT * FROM ${self()} WHERE REGEXP_CONTAINS(matnr," in js_content
    assert "^[0-9]+$" in js_content


def test_render_data_foundation_js_omits_assertions_when_disabled() -> None:
    table_item = SapFoundationTableItem.model_validate(
        {"source": {"tableName": "MARA"}, "target": {"tableName": "mara"}}
    )
    annotations = TableAnnotation(description="MARA material table")
    for assertions in (None, {"enabled": False}):
        js_content = _render_data_foundation_js(
            module_id="erp",
            table_config=table_item,
            columns=["mandt"],
            keys=["mandt"],
            column_types={"mandt": "STRING"},
            annotations=annotations,
            assertions=assertions,
        )
        assert "publisher.operate(" in js_content
        assert "assertion_helper" not in js_content
        assert "tableAssertions" not in js_content
        assert "createTableAssertions" not in js_content


def test_render_data_foundation_js_treats_an_empty_cluster_column_list_as_unclustered() -> None:
    table_item = SapFoundationTableItem.model_validate(
        {
            "source": {"tableName": "T001"},
            "target": {"tableName": "t001", "clusterDetails": {"columns": []}},
        }
    )
    js_content = _render_data_foundation_js(
        module_id="erp",
        table_config=table_item,
        columns=["mandt", "bukrs"],
        keys=["mandt", "bukrs"],
        column_types={"mandt": "STRING", "bukrs": "STRING"},
        annotations=TableAnnotation(),
    )
    # sap_cdc.js renders CLUSTER BY from `cluster`; an empty list would leave it without columns.
    assert "cluster:" not in js_content


def test_render_data_foundation_js_keeps_partition_type_and_resolves_physical_data_type() -> None:
    table_item = SapFoundationTableItem.model_validate(
        {
            "source": {"tableName": "BKPF"},
            "target": {
                "tableName": "bkpf",
                "partitionDetails": {
                    "column": "budat",
                    "partitionType": "time",
                    "dataType": "DATE",
                },
            },
        }
    )
    js_content = _render_data_foundation_js(
        module_id="erp",
        table_config=table_item,
        columns=["mandt", "belnr", "budat"],
        keys=["mandt", "belnr"],
        column_types={"BUDAT": "TIMESTAMP"},
        annotations=TableAnnotation(),
        assertions={"enabled": True, "standardRules": [], "customRules": []},
    )
    assert '"column": "budat"' in js_content
    # The physical schema type overrides any fallback dataType.
    assert js_content.count('"partitionType": "time"') == 2
    assert js_content.count('"dataType": "TIMESTAMP"') == 2


def test_render_data_foundation_js_partitions_a_time_declaration_by_the_column_type() -> None:
    table_item = SapFoundationTableItem.model_validate(
        {
            "source": {"tableName": "BKPF"},
            "target": {
                "tableName": "bkpf",
                "partitionDetails": {"column": "budat", "partitionType": "time"},
            },
        }
    )
    js_content = _render_data_foundation_js(
        module_id="erp",
        table_config=table_item,
        columns=["mandt", "belnr", "budat"],
        keys=["mandt", "belnr"],
        column_types={"budat": "DATE"},
        annotations=TableAnnotation(),
    )
    assert '"partitionType": "time"' in js_content
    assert '"dataType": "DATE"' in js_content


def test_resolve_partition_details_adds_data_type_only_when_schema_has_the_column() -> None:
    table_item = SapFoundationTableItem.model_validate(
        {
            "source": {"tableName": "BKPF"},
            "target": {
                "tableName": "bkpf",
                "partitionDetails": {
                    "column": "gjahr",
                    "partitionType": "integer",
                    "rangeStart": 1990,
                    "rangeEnd": 2100,
                    "rangeInterval": 1,
                },
            },
        }
    )
    resolved = FoundationBuilder.resolve_partition_details(table_item, {"GJAHR": "INT64"}, "bkpf")
    assert resolved is not None
    assert resolved["partitionType"] == "integer"
    assert resolved["dataType"] == "INT64"
    assert (resolved["rangeStart"], resolved["rangeEnd"], resolved["rangeInterval"]) == (
        1990,
        2100,
        1,
    )

    unknown = FoundationBuilder.resolve_partition_details(table_item, {}, "bkpf", log_missing=False)
    assert unknown is not None
    assert unknown["partitionType"] == "integer"
    assert "dataType" not in unknown


_INTEGER_RANGE = {"rangeStart": 1990, "rangeEnd": 2100, "rangeInterval": 1}


def _item_partitioned_by(partition: dict[str, Any]) -> SapFoundationTableItem:
    return SapFoundationTableItem.model_validate(
        {
            "source": {"tableName": "BKPF"},
            "target": {"tableName": "bkpf", "partitionDetails": {"column": "budat", **partition}},
        }
    )


@pytest.mark.parametrize(
    ("partition", "column_type", "message"),
    [
        # A type BigQuery cannot partition on, whatever is declared.
        (
            {"partitionType": "time", "dataType": "DATE"},
            "STRING",
            "has a type BigQuery cannot partition on",
        ),
        (
            {"partitionType": "time", "dataType": "TIMESTAMP"},
            "NUMERIC",
            "has a type BigQuery cannot partition on",
        ),
        (
            {"partitionType": "integer", **_INTEGER_RANGE},
            "FLOAT64",
            "has a type BigQuery cannot partition on",
        ),
        # Declared integer on a column that is not an integer.
        (
            {"partitionType": "integer", **_INTEGER_RANGE},
            "DATE",
            "is not an integer column, but 'partitionType' is 'integer'",
        ),
        (
            {"partitionType": "integer", **_INTEGER_RANGE},
            "TIMESTAMP",
            "is not an integer column, but 'partitionType' is 'integer'",
        ),
        # An integer column declared as time. The API names INT64 as INTEGER.
        (
            {"partitionType": "time", "dataType": "DATE"},
            "INT64",
            "is an integer column, but 'partitionType' is 'time'",
        ),
        ({"partitionType": "time"}, "INT64", "is an integer column, but 'partitionType' is 'time'"),
        ({"partitionType": "time"}, "STRING", "has a type BigQuery cannot partition on"),
        (
            {"partitionType": "time", "timeGrain": "hour"},
            "DATE",
            "cannot be partitioned by 'timeGrain' 'hour'",
        ),
        (
            {"partitionType": "time", "dataType": "TIMESTAMP", "timeGrain": "month"},
            "INTEGER",
            "is an integer column, but 'partitionType' is 'time'",
        ),
        # A time grain BigQuery does not accept for the column's type.
        (
            {"partitionType": "time", "dataType": "DATE", "timeGrain": "hour"},
            "DATE",
            "cannot be partitioned by 'timeGrain' 'hour'",
        ),
        # The column's physical type decides which grains apply, not the fallback dataType.
        (
            {"partitionType": "time", "dataType": "TIMESTAMP", "timeGrain": "hour"},
            "DATE",
            "cannot be partitioned by 'timeGrain' 'hour'",
        ),
    ],
)
def test_resolve_partition_details_rejects_settings_bigquery_would_reject(
    partition: dict[str, Any], column_type: str, message: str
) -> None:
    with pytest.raises(CortexConfigError) as exc_info:
        FoundationBuilder.resolve_partition_details(
            _item_partitioned_by(partition), {"mandt": "STRING", "BUDAT": column_type}, "bkpf"
        )
    error = exc_info.value
    assert message in error.message
    assert f"Partition column 'budat' ({column_type}) of table 'bkpf'" in error.message
    assert error.hint is not None
    assert "Change 'partitionDetails' of 'bkpf' in the table settings" in error.hint


@pytest.mark.parametrize(
    ("partition", "message"),
    [
        ({"partitionType": "integer"}, "needs 'rangeStart', 'rangeEnd' and 'rangeInterval'"),
        ({"partitionType": "time", **_INTEGER_RANGE}, "has no 'rangeStart', 'rangeEnd' or"),
        ({"partitionType": "time", "timeGrain": "week"}, "'timeGrain' 'week' of column 'budat'"),
    ],
)
def test_partition_settings_no_column_could_satisfy_are_rejected_when_settings_load(
    partition: dict[str, Any], message: str
) -> None:
    """These never reach the build: the table settings do not validate."""
    with pytest.raises(pydantic.ValidationError, match=re.escape(message)):
        _item_partitioned_by(partition)


def test_resolve_partition_details_warns_when_data_type_differs_from_the_column(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The column's type is used; a 'dataType' that states another type is reported."""
    stated_date = _item_partitioned_by({"partitionType": "time", "dataType": "DATE"})

    with caplog.at_level("WARNING"):
        resolved = FoundationBuilder.resolve_partition_details(
            stated_date, {"budat": "TIMESTAMP"}, "bkpf"
        )
    assert resolved is not None and resolved["dataType"] == "TIMESTAMP"
    assert caplog.messages == [
        "Partition column 'budat' of target 'bkpf' is TIMESTAMP in the source table, but "
        "'dataType' states DATE. The source table's type is used."
    ]

    caplog.clear()
    with caplog.at_level("WARNING"):
        FoundationBuilder.resolve_partition_details(stated_date, {"budat": "date"}, "bkpf")
        FoundationBuilder.resolve_partition_details(
            _item_partitioned_by({"partitionType": "time"}), {"budat": "TIMESTAMP"}, "bkpf"
        )
    assert caplog.messages == []


@pytest.mark.parametrize(
    ("partition", "expected_partition_type"),
    [
        ({"partitionType": "time", "dataType": "DATE"}, "DATE"),
        ({"partitionType": "time"}, "time"),
        ({"partitionType": "integer", **_INTEGER_RANGE}, "integer"),
    ],
)
def test_foundation_metadata_reports_the_stated_partition_data_type(
    partition: dict[str, Any], expected_partition_type: str
) -> None:
    from types import SimpleNamespace

    from common.schemas.metadata_schema import TableMetadata
    from common.services.metadata_extractors.foundation_extractor import (
        _enrich_from_resolved_foundation,
    )

    item = _item_partitioned_by(partition)
    module = SimpleNamespace(
        table_settings=SimpleNamespace(get_table_items=lambda version=None: [item]),
        active_variant=None,
        domain_variants={},
    )
    meta = TableMetadata(project_id="p", dataset_id="d", table_name="bkpf")

    _enrich_from_resolved_foundation(meta, module)  # type: ignore[arg-type]

    assert meta.table_properties.partition_column == "budat"
    assert meta.table_properties.partition_type == expected_partition_type


@pytest.mark.parametrize(
    ("partition", "column_type"),
    [
        ({"partitionType": "time"}, "DATE"),
        ({"partitionType": "time", "timeGrain": "day"}, "DATE"),
        ({"partitionType": "time", "timeGrain": "month"}, "DATE"),
        ({"partitionType": "time", "timeGrain": "YEAR"}, "DATE"),
        ({"partitionType": "time", "timeGrain": "day"}, "TIMESTAMP"),
        ({"partitionType": "time", "timeGrain": "HOUR"}, "DATETIME"),
        # Physical schema type overrides any declared fallback dataType.
        ({"partitionType": "time", "dataType": "DATE"}, "TIMESTAMP"),
        ({"partitionType": "time", "dataType": "DATE", "timeGrain": "hour"}, "TIMESTAMP"),
        ({"partitionType": "time", "dataType": "TIMESTAMP", "timeGrain": "month"}, "DATE"),
        ({"partitionType": "time", "dataType": "TIMESTAMP", "timeGrain": "HOUR"}, "TIMESTAMP"),
        ({"partitionType": "time", "dataType": "DATETIME", "timeGrain": "month"}, "DATETIME"),
        ({"partitionType": "integer", **_INTEGER_RANGE}, "INT64"),
        ({"partitionType": "integer", **_INTEGER_RANGE}, "INTEGER"),
        ({"partitionType": "integer", "rangeStart": 0, "rangeEnd": 1, "rangeInterval": 1}, "INT64"),
        ({"partitionType": "time", "dataType": "DATE", "timeGrain": "month"}, "date"),
        ({"partitionType": "integer", **_INTEGER_RANGE}, "int64"),
    ],
)
def test_resolve_partition_details_accepts_settings_that_suit_the_column(
    partition: dict[str, Any], column_type: str
) -> None:
    resolved = FoundationBuilder.resolve_partition_details(
        _item_partitioned_by(partition), {"budat": column_type}, "bkpf"
    )
    assert resolved == {"column": "budat", **partition, "dataType": column_type}


def test_resolve_partition_details_leaves_the_type_open_for_time_without_data_type(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A source table that does not exist yet is not a configuration error."""
    fallback_types = {"mandt": "STRING", "recordstamp": "TIMESTAMP", "operation_flag": "STRING"}
    partition = {"partitionType": "time", "timeGrain": "month"}
    item = _item_partitioned_by(partition)

    for column_types in (fallback_types, {}, None):
        caplog.clear()
        with caplog.at_level("WARNING"):
            resolved = FoundationBuilder.resolve_partition_details(item, column_types, "bkpf")
        # No 'dataType' is added: the type stays unknown and the Dataform include assumes one.
        assert resolved == {"column": "budat", **partition}
        assert caplog.messages == [
            "Partition column 'budat' defined for target 'bkpf', but not found in schema. "
            "'partitionType: time' states no 'dataType', so the partition expression assumes "
            "a DATE column (TIMESTAMP for 'timeGrain: hour') until a build finds the column in "
            "the source table. Set 'dataType' if it is another type."
        ]

        caplog.clear()
        with caplog.at_level("WARNING"):
            resolved = FoundationBuilder.resolve_partition_details(
                item, column_types, "bkpf", log_missing=False
            )
        assert resolved == {"column": "budat", **partition}
        assert caplog.messages == []


def test_resolve_partition_details_validates_fallback_and_warns_when_column_is_missing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """When the raw table is absent, valid fallback settings warn and invalid ones fail."""
    fallback_types = {"mandt": "STRING", "recordstamp": "TIMESTAMP", "operation_flag": "STRING"}
    valid_time_fallback = {"partitionType": "time", "dataType": "DATE", "timeGrain": "month"}
    valid_int_fallback = {"partitionType": "integer", **_INTEGER_RANGE}

    for column_types in (fallback_types, {}, None):
        for partition in (valid_time_fallback, valid_int_fallback):
            caplog.clear()
            with caplog.at_level("WARNING"):
                resolved = FoundationBuilder.resolve_partition_details(
                    _item_partitioned_by(partition), column_types, "bkpf"
                )
            assert resolved == {"column": "budat", **partition}
            assert (
                "Partition column 'budat' defined for target 'bkpf', but not found in schema."
                in caplog.text
            )

        with pytest.raises(CortexConfigError, match="cannot be partitioned by 'timeGrain' 'hour'"):
            FoundationBuilder.resolve_partition_details(
                _item_partitioned_by(
                    {"partitionType": "time", "dataType": "DATE", "timeGrain": "hour"}
                ),
                column_types,
                "bkpf",
            )


def test_build_fails_on_partition_settings_the_column_type_rejects(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    """The SAP build validates partition settings and uses dataType fallback when absent."""
    from cortex.metadata.sap_metadata_provider import BigQueryMetadataProvider

    table_settings_file = tmp_path / "table_settings.yaml"
    settings = {
        "common": [
            {
                "source": {"tableName": "bkpf"},
                "target": {
                    "tableName": "bkpf",
                    "partitionDetails": {
                        "column": "budat",
                        "partitionType": "time",
                        "dataType": "DATE",
                        "timeGrain": "day",
                    },
                },
            }
        ]
    }
    table_settings_file.write_text(yaml.dump(settings), encoding="utf-8")

    def build_with(provider: Any, output_name: str) -> pathlib.Path:
        output_dir = tmp_path / output_name
        output_dir.mkdir()
        node, ctx = _make_sap_foundation_node_and_ctx(
            module_dir=tmp_path,
            output_dir=output_dir,
            table_settings_file=table_settings_file,
            required_tables={"bkpf"},
        )
        SapDataFoundationBuilder().build(node, ctx, provider=provider)
        return ctx.module_output_dir(node) / "bkpf.js"

    string_provider = mock.MagicMock()
    string_provider.get_schema_and_keys.return_value = (
        ["mandt", "belnr", "budat"],
        ["mandt", "belnr"],
        {"mandt": "STRING", "belnr": "STRING", "budat": "STRING"},
    )
    with pytest.raises(CortexConfigError, match=r"'budat' \(STRING\) of table 'bkpf'"):
        build_with(string_provider, "dist_string")

    absent_provider = BigQueryMetadataProvider("source-proj", "source-ds", client=mock.MagicMock())
    absent_provider.table_pks = {"BKPF": ["mandt", "belnr"]}
    with caplog.at_level("WARNING"):
        js_file = build_with(absent_provider, "dist_absent")
    assert "Partition column 'budat' defined for target 'bkpf', but not found in schema." in (
        caplog.text
    )
    content = js_file.read_text(encoding="utf-8")
    assert '"partitionType": "time"' in content
    assert '"dataType": "DATE"' in content


def _generate_sap_cdc_script(config: dict[str, Any]) -> str:
    """Runs ``sap_cdc.generateIncrementalMergeScript`` in Node and returns the SQL script."""
    repo_root = pathlib.Path(__file__).parents[5]
    sap_cdc_path = repo_root / "src" / "data_modules" / "cortex" / "includes" / "sap_cdc.js"
    resolver_path = repo_root / "tests" / "dataform_includes" / "include_test_resolver.js"
    node_script = f"""
    const sap_cdc = require({json.dumps(str(sap_cdc_path))});
    const ctx = {{ ref: (...parts) => "`" + parts.join(".") + "`" }};
    console.log(sap_cdc.generateIncrementalMergeScript(ctx, {json.dumps(config)}));
    """
    res = subprocess.run(
        ["node", "-r", str(resolver_path), "-e", node_script],
        capture_output=True,
        text=True,
        check=True,
    )
    return res.stdout


def _sap_cdc_config(**overrides: Any) -> dict[str, Any]:
    return {
        "target_ref": "`proj.cdc.bkpf`",
        "source_ref": "`proj.raw.bkpf`",
        "keys": ["mandt", "belnr"],
        "columns": ["mandt", "belnr", "budat", "gjahr", "recordstamp", "operation_flag"],
        "is_cdc": True,
        "table_description": "",
        "column_descriptions": {},
        **overrides,
    }


def _table_partition_clauses(sql: str) -> list[str]:
    """Returns table-level PARTITION BY clauses, leaving out the key deduplication windows."""
    return [
        line.strip()
        for line in sql.splitlines()
        if line.strip().startswith("PARTITION BY") and "`mandt`" not in line
    ]


def test_sap_cdc_js_partition_clause_follows_the_column_data_type() -> None:
    integer_range = {"rangeStart": 1990, "rangeEnd": 2100, "rangeInterval": 1}
    range_bucket = (
        "PARTITION BY RANGE_BUCKET(CAST(`gjahr` AS INT64), GENERATE_ARRAY(1990, 2100, 1))"
    )
    cases: list[tuple[dict[str, Any], list[str]]] = [
        # BigQuery only accepts an integer column through RANGE_BUCKET.
        (
            {"column": "gjahr", "partitionType": "integer", "dataType": "INT64", **integer_range},
            [range_bucket],
        ),
        # Schema unknown: the declared type is used.
        ({"column": "gjahr", "partitionType": "integer", **integer_range}, [range_bucket]),
        # Schema unknown and no type stated: a DATE column is assumed, TIMESTAMP for hour.
        ({"column": "budat", "partitionType": "time"}, ["PARTITION BY `budat`"]),
        (
            {"column": "budat", "partitionType": "time", "timeGrain": "month"},
            ["PARTITION BY DATE_TRUNC(`budat`, MONTH)"],
        ),
        (
            {"column": "recordstamp", "partitionType": "time", "timeGrain": "hour"},
            ["PARTITION BY TIMESTAMP_TRUNC(`recordstamp`, HOUR)"],
        ),
        # Without a complete range there is no valid integer partitioning to emit.
        ({"column": "gjahr", "partitionType": "integer", "dataType": "INT64"}, []),
        # The physical type wins over the declared one.
        (
            {"column": "budat", "partitionType": "DATE", "dataType": "TIMESTAMP"},
            ["PARTITION BY DATE(`budat`)"],
        ),
        (
            {"column": "budat", "partitionType": "DATE", "dataType": "DATE"},
            ["PARTITION BY `budat`"],
        ),
        (
            {"column": "budat", "partitionType": "DATE", "timeGrain": "month"},
            ["PARTITION BY DATE_TRUNC(`budat`, MONTH)"],
        ),
    ]
    for partition, expected in cases:
        sql = _generate_sap_cdc_script(_sap_cdc_config(partition=partition))
        assert _table_partition_clauses(sql) == expected, partition


def test_sap_cdc_js_copies_a_non_cdc_table_without_keys_as_is() -> None:
    """A full-reload table without known keys is copied; there is nothing to deduplicate by."""
    blocking_assertions = {
        "enabled": True,
        "standardRules": [
            {
                "ruleType": "non_null",
                "columns": ["tabname"],
                "blocking": True,
                "assertionName": "dd03l_assert_non_null_tabname",
            }
        ],
        "customRules": [],
    }
    with_checks = {
        "table_name": "dd03l",
        "module_config": {"targetProjectId": "proj", "targetDatasetId": "cdc"},
        "assertions": blocking_assertions,
    }
    for extra in ({}, with_checks):
        keyless = _generate_sap_cdc_script(
            _sap_cdc_config(is_cdc=False, keys=[], columns=["tabname", "fieldname"], **extra)
        )
        assert "SELECT `tabname`, `fieldname`" in keyless
        assert "QUALIFY" not in keyless
        assert "PARTITION BY" not in keyless

        keyed = _generate_sap_cdc_script(
            _sap_cdc_config(
                is_cdc=False, keys=["tabname"], columns=["tabname", "fieldname"], **extra
            )
        )
        assert "QUALIFY ROW_NUMBER() OVER (" in keyed
        assert "PARTITION BY `tabname`" in keyed


def test_sap_metadata_provider_prefers_configured_keys_over_dd03l() -> None:
    from cortex.metadata.sap_metadata_provider import BigQueryMetadataProvider

    provider = BigQueryMetadataProvider("proj", "raw", client=mock.MagicMock())
    provider.table_columns = {"MARA": ["mandt", "matnr"], "ZCUSTOM": ["mandt", "zid"]}
    provider.table_column_types = {
        "MARA": {"mandt": "STRING", "matnr": "STRING"},
        "ZCUSTOM": {"mandt": "STRING", "zid": "STRING"},
    }
    provider.table_pks = {"MARA": ["mandt", "matnr"]}

    # DD03L has no keys for the custom table, so a CDC build needs them configured.
    with pytest.raises(CortexBuildError, match="configure 'keys"):
        provider.get_schema_and_keys("proj", "raw", "zcustom")
    _, keys, _ = provider.get_schema_and_keys(
        "proj", "raw", "zcustom", keys_override=["MANDT", "ZID"]
    )
    assert keys == ["mandt", "zid"]

    # Configured keys win over DD03L; without them DD03L is used.
    _, keys, _ = provider.get_schema_and_keys("proj", "raw", "mara", keys_override=["matnr"])
    assert keys == ["matnr"]
    _, keys, _ = provider.get_schema_and_keys("proj", "raw", "mara")
    assert keys == ["mandt", "matnr"]

    # A non-CDC table may have no keys at all.
    _, keys, _ = provider.get_schema_and_keys("proj", "raw", "zcustom", is_cdc=False)
    assert keys == []


def test_build_passes_configured_source_keys_to_the_provider(tmp_path: pathlib.Path) -> None:
    table_settings_file = tmp_path / "table_settings.yaml"
    table_settings_file.write_text(
        yaml.dump(
            {
                "common": [
                    {
                        "source": {"tableName": "zcustom", "keys": ["mandt", "zid"]},
                        "target": {"tableName": "zcustom"},
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    output_dir = tmp_path / "dist"
    output_dir.mkdir()
    mock_provider = mock.MagicMock()
    mock_provider.get_schema_and_keys.return_value = (
        ["mandt", "zid", "recordstamp", "operation_flag"],
        ["mandt", "zid"],
        {"mandt": "STRING", "zid": "STRING"},
    )
    node, ctx = _make_sap_foundation_node_and_ctx(
        module_dir=tmp_path,
        output_dir=output_dir,
        table_settings_file=table_settings_file,
        required_tables={"zcustom"},
    )
    SapDataFoundationBuilder().build(node, ctx, provider=mock_provider)

    assert mock_provider.get_schema_and_keys.call_args.kwargs["keys_override"] == ["mandt", "zid"]
    assert (ctx.module_output_dir(node) / "zcustom.js").exists()


def test_build_sap_foundation_with_assertions(tmp_path: pathlib.Path) -> None:
    templates_dir = tmp_path / "assertions" / "templates"
    templates_dir.mkdir(parents=True)
    (templates_dir / "valid_mandt.sql").write_text(
        "SELECT * FROM ${self()} WHERE mandt != '${expected_mandt}'",
        encoding="utf-8",
    )

    table_settings_file = tmp_path / "table_settings.yaml"
    settings = {
        "common": [
            {
                "source": {"tableName": "MARA"},
                "target": {
                    "tableName": "mara",
                    "assertions": {
                        "enabled": True,
                        "standardRules": [
                            {
                                "ruleType": "non_null",
                                "columns": ["matnr"],
                                "blocking": True,
                            }
                        ],
                        "customRules": [
                            {
                                "name": "check_mandt",
                                "templateFile": "assertions/templates/valid_mandt.sql",
                                "params": {"expected_mandt": "100"},
                                "blocking": True,
                            }
                        ],
                    },
                },
            }
        ]
    }
    table_settings_file.write_text(yaml.dump(settings), encoding="utf-8")

    output_dir = tmp_path / "dist"
    output_dir.mkdir()

    mock_provider = mock.MagicMock()
    mock_provider.get_schema_and_keys.return_value = (
        ["mandt", "matnr"],
        ["mandt", "matnr"],
        {"mandt": "STRING", "matnr": "STRING"},
    )

    node, ctx = _make_sap_foundation_node_and_ctx(
        module_dir=tmp_path,
        output_dir=output_dir,
        table_settings_file=table_settings_file,
    )
    SapDataFoundationBuilder().build(node, ctx, provider=mock_provider)

    mod_out = ctx.module_output_dir(node)
    js_file = mod_out / "mara.js"
    assert js_file.exists()
    assert not (mod_out / "mara.sqlx").exists()
    assert not (mod_out / "mara_assertions.js").exists()
    content = js_file.read_text(encoding="utf-8")

    assert 'const publisher = require("includes/publisher.js");' in content
    assert 'const assertion_helper = require("includes/assertion_helper.js");' in content
    assert "publisher.operate(" in content
    assert "assertion_helper.createTableAssertions(" in content
    assert 'tableName: "mara"' in content
    assert '"ruleType": "non_null"' in content
    assert '"columns"' in content
    assert '"matnr"' in content
    assert '"name": "check_mandt"' in content
    assert "SELECT * FROM ${self()} WHERE mandt !=" in content
    assert "100" in content

    assert ctx.blocking_assertions == [
        BlockingAssertions(
            ConfigModuleCategory.FOUNDATION,
            "erp",
            "mara",
            ("erp_mara_assert_non_null_matnr", "erp_mara_assert_check_mandt"),
        )
    ]


def test_default_sap_foundation_high_risk_unique_key_assertions_non_blocking(
    tmp_path: pathlib.Path,
) -> None:
    """High-risk SAP foundation tables emit non-blocking unique_key audits with 0 blocking edges."""
    default_settings = (
        pathlib.Path(__file__).resolve().parents[5]
        / "src"
        / "data_modules"
        / "cortex"
        / "sap"
        / "foundations"
        / "sap"
        / "table_settings.default.yaml"
    )
    output_dir = tmp_path / "dist"
    output_dir.mkdir()

    mock_provider = mock.MagicMock()
    mock_provider.get_schema_and_keys.side_effect = lambda _p, _d, table, **_kw: (
        ["mandt", "key1"],
        ["mandt", "key1"],
        {"mandt": "STRING", "key1": "STRING"},
    )
    mock_provider.get_key_field_metadata.return_value = None

    node, ctx = _make_sap_foundation_node_and_ctx(
        module_dir=default_settings.parent,
        output_dir=output_dir,
        table_settings_file=default_settings,
        sap_version="s4",
        required_tables={"tka02", "bpja", "cooi", "faat_doc_it", "matdoc"},
    )
    SapDataFoundationBuilder().build(node, ctx, provider=mock_provider)

    assert ctx.blocking_assertions == []
    mod_out = ctx.module_output_dir(node)
    for enabled_table in ("tka02", "bpja"):
        content = (mod_out / f"{enabled_table}.js").read_text(encoding="utf-8")
        assert "assertion_helper.createTableAssertions(" in content
        assert '"ruleType": "unique_key"' in content
        assert '"blocking": false' in content
        assert f"erp_{enabled_table}_assert_unique_key" in content

    for opt_in_table in ("cooi", "faat_doc_it", "matdoc"):
        content = (mod_out / f"{opt_in_table}.js").read_text(encoding="utf-8")
        assert "assertion_helper.createTableAssertions(" not in content


def test_build_renders_partition_details_with_reconciled_keys(tmp_path: pathlib.Path) -> None:
    table_settings_file = tmp_path / "table_settings.yaml"
    settings = {
        "common": [
            {
                "source": {"tableName": "bkpf"},
                "target": {
                    "tableName": "bkpf",
                    "partitionDetails": {
                        "column": "budat",
                        "partitionType": "time",
                        "timeGrain": "day",
                    },
                },
            }
        ]
    }
    table_settings_file.write_text(yaml.dump(settings), encoding="utf-8")

    output_dir = tmp_path / "dist"
    output_dir.mkdir()

    mock_provider = mock.MagicMock()
    mock_provider.get_schema_and_keys.return_value = (
        ["mandt", "budat"],
        ["mandt"],
        {"mandt": "STRING", "budat": "DATE"},
    )

    node, ctx = _make_sap_foundation_node_and_ctx(
        module_dir=tmp_path,
        output_dir=output_dir,
        table_settings_file=table_settings_file,
        required_tables={"bkpf"},
    )
    SapDataFoundationBuilder().build(node, ctx, provider=mock_provider)

    js_file = ctx.module_output_dir(node) / "bkpf.js"
    assert js_file.exists()
    content = js_file.read_text(encoding="utf-8")
    assert '"partitionType": "time"' in content


def test_render_data_foundation_js_clamps_long_labels_and_sap_cdc_js_sanitizes() -> None:
    fqn_supplier = "cortex_samples.sap_bdc.products.supplier_plant_weather_risk_insights"
    table_item = SapFoundationTableItem.model_validate(
        {
            "source": {"tableName": "MARA"},
            "target": {
                "tableName": "mara",
                "bigQueryLabels": [
                    {
                        "key": "data_class",
                        "value": "master_data",
                    }
                ],
            },
        }
    )
    annotations = TableAnnotation(description="Test table description")
    js_content = _render_data_foundation_js(
        module_id="Custom.ERP_" + ("X" * 60),
        table_config=table_item,
        columns=["mandt", "matnr"],
        keys=["mandt", "matnr"],
        column_types={"mandt": "STRING", "matnr": "STRING"},
        annotations=annotations,
        namespaced_type=fqn_supplier,
    )

    expected_supplier = labels_util.sanitize_label_value(fqn_supplier)
    assert expected_supplier in js_content
    assert "cortex_samples_sap_bdc_products_supplier_plant_weather_risk_insights" not in js_content

    sap_cdc_path = (
        pathlib.Path(__file__).parents[5]
        / "src"
        / "data_modules"
        / "cortex"
        / "includes"
        / "sap_cdc.js"
    )
    node_script = f"""
    const sap_cdc = require({json.dumps(str(sap_cdc_path))});
    const sql = sap_cdc.generateIncrementalMergeScript({{}}, {{
      target_ref: "`proj.ds.mara`",
      source_ref: "`proj.raw.mara`",
      keys: ["mandt", "matnr"],
      columns: ["mandt", "matnr"],
      is_cdc: false,
      table_description: "Path C:\\\\SAP\\\\Desc",
      labels: {{
        namespaced_module_type: {json.dumps(fqn_supplier)},
        env: "Prod.EU:2026",
      }},
    }});
    console.log(sql);
    """
    resolver_path = (
        pathlib.Path(__file__).parents[5]
        / "tests"
        / "dataform_includes"
        / "include_test_resolver.js"
    )
    res = subprocess.run(
        ["node", "-r", str(resolver_path), "-e", node_script],
        capture_output=True,
        text=True,
        check=True,
    )
    generated_sql = res.stdout
    expected_labels_clause = (
        "ALTER TABLE `proj.ds.mara` SET OPTIONS "
        f'(labels=[("""namespaced_module_type""", """{expected_supplier}"""), '
        '("""env""", """prod_eu_2026""")]);'
    )
    assert expected_labels_clause in generated_sql
    assert r'description="""Path C:\\SAP\\Desc"""' in generated_sql


def test_generated_sap_foundation_js_executes_end_to_end_in_node(tmp_path: pathlib.Path) -> None:
    """Executes a builder-generated SAP foundation .js file against real Dataform includes."""
    import shutil

    repo_root = pathlib.Path(__file__).parents[5]
    includes_dir = tmp_path / "includes"
    includes_dir.mkdir()
    for include_file in (repo_root / "src" / "dataform_includes").glob("*.js"):
        shutil.copy2(include_file, includes_dir / include_file.name)
    for cortex_include in (repo_root / "src" / "data_modules" / "cortex" / "includes").glob("*.js"):
        shutil.copy2(cortex_include, includes_dir / cortex_include.name)
    (includes_dir / "config.js").write_text(
        """module.exports = {
  foundation: {
    erp: {
      sourceProjectId: "raw-proj",
      sourceDatasetId: "raw_sap",
      targetProjectId: "cdc-proj",
      targetDatasetId: "cdc_sap",
    },
  },
  product: {},
  blockingAssertions: [
    {
      category: "foundation",
      moduleId: "erp",
      tableName: "raw_mara",
      assertionNames: ["raw_mara_blocking_check"],
    },
  ],
};
""",
        encoding="utf-8",
    )

    table_settings_file = tmp_path / "table_settings.yaml"
    table_settings_file.write_text(
        yaml.dump(
            {
                "common": [
                    {
                        "source": {"tableName": "raw_mara", "isCdc": True},
                        "target": {
                            "tableName": "mara",
                            "dataformTags": ["sap", "ecc"],
                            "assertions": {
                                "enabled": True,
                                "standardRules": [
                                    {
                                        "ruleType": "non_null",
                                        "columns": ["matnr"],
                                        "blocking": True,
                                    }
                                ],
                            },
                        },
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    mock_provider = mock.MagicMock()
    mock_provider.get_schema_and_keys.return_value = (
        ["mandt", "matnr", "ernam", "recordstamp", "operation_flag"],
        ["mandt", "matnr"],
        {"mandt": "STRING", "matnr": "STRING", "ernam": "STRING"},
    )

    node, ctx = _make_sap_foundation_node_and_ctx(
        module_dir=tmp_path,
        output_dir=tmp_path,
        table_settings_file=table_settings_file,
        definitions_dir="definitions",
    )
    SapDataFoundationBuilder().build(node, ctx, provider=mock_provider)

    mara_js = tmp_path / "definitions" / "mara.js"
    assert mara_js.exists()

    harness = tmp_path / "run_harness.js"
    harness.write_text(
        """const path = require("node:path");
const Module = require("node:module");

const origResolve = Module._resolveFilename;
Module._resolveFilename = function (request, parent, isMain, options) {
  if (request.startsWith("includes/")) {
    return path.join(__dirname, request);
  }
  return origResolve.call(this, request, parent, isMain, options);
};

global.config = require("includes/config.js");

const operations = [];
const assertions = [];

global.operate = (name, cfg) => {
  const op = {
    name,
    cfg,
    queriesFn: null,
    queries(fn) {
      this.queriesFn = fn;
      return this;
    },
  };
  operations.push(op);
  return op;
};

global.assert = (name, cfg) => {
  const a = {
    name,
    cfg,
    queryFn: null,
    query(fn) {
      this.queryFn = fn;
      return this;
    },
  };
  assertions.push(a);
  return a;
};

require("./definitions/mara.js");

const ctx = {
  refs: [],
  deps: [],
  self: () => "`cdc-proj.cdc_sap.mara`",
  ref(...args) {
    this.refs.push(args);
    return "`raw-proj." + args.join(".") + "`";
  },
  dependencies(dep) {
    this.deps.push(dep);
    return "";
  },
};

const mergeSql = operations[0].queriesFn(ctx);
const assertSql = assertions[0].queryFn(ctx);

console.log(JSON.stringify({
  opCount: operations.length,
  opName: operations[0].name,
  opCfg: operations[0].cfg,
  assertNames: assertions.map((a) => a.name),
  refs: ctx.refs,
  mergeSql,
  assertSql,
}));
""",
        encoding="utf-8",
    )

    res = subprocess.run(
        ["node", str(harness)],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, f"Node harness failed:\n{res.stdout}\n{res.stderr}"
    payload = json.loads(res.stdout)
    assert payload["opCount"] == 1
    assert payload["opName"] == "mara"
    assert payload["opCfg"] == {
        "type": "operations",
        "hasOutput": True,
        "database": "cdc-proj",
        "schema": "cdc_sap",
        "tags": ["sap", "ecc"],
    }
    assert payload["assertNames"] == ["erp_mara_assert_non_null_matnr"]
    assert "MERGE `cdc-proj.cdc_sap.mara` T" in payload["mergeSql"]
    assert "FROM `raw-proj.raw_sap.raw_mara`" in payload["mergeSql"]
    assert "Blocking Assertion Check: erp_mara_assert_non_null_matnr" in payload["mergeSql"]
    assert "`matnr` IS NULL" in payload["assertSql"]


def test_custom_foundation_builder_template_method_auto_registers_config_b4(
    tmp_path: pathlib.Path,
) -> None:
    """Regression test for B4: custom FoundationBuilder subclasses automatically register
    `config.foundation[<module_id>]` via `FoundationBuilder.build` without calling
    `ctx.add_config_entry` themselves, while `external: true` foundations omit it.
    """

    class _MinimalCustomFoundationBuilder(FoundationBuilder):
        plugin_id = "custom_fnd_test"

        def get_typed_table_items(self, node: ResolvedFoundationModule) -> list[Any]:
            assert isinstance(node.table_settings, SapFoundationTableSettings)
            return list(node.table_settings.ecc)

        def render_table_js(self, **kwargs: Any) -> str:
            return f"// generated {kwargs['target_name']}\n"

    module_dir = tmp_path / "src_mod"
    module_dir.mkdir(parents=True)
    ts_file = tmp_path / "ts.yaml"
    ts_file.write_text(
        "ecc:\n  - source:\n      tableName: raw_orders\n    target:\n      tableName: orders\n",
        encoding="utf-8",
    )

    out_internal = tmp_path / "out_internal"
    node_internal, ctx_internal = _make_sap_foundation_node_and_ctx(
        module_dir=module_dir,
        output_dir=out_internal,
        table_settings_file=ts_file,
    )
    _MinimalCustomFoundationBuilder().build(node_internal, ctx_internal)

    assert ConfigModuleCategory.FOUNDATION.value in ctx_internal.config_entries
    assert "erp" in ctx_internal.config_entries[ConfigModuleCategory.FOUNDATION.value]
    fnd_entry = ctx_internal.config_entries[ConfigModuleCategory.FOUNDATION.value]["erp"]
    assert set(fnd_entry.keys()) == {
        "targetProjectId",
        "targetDatasetId",
        "sourceProjectId",
        "sourceDatasetId",
    }
    assert (ctx_internal.module_output_dir(node_internal) / "orders.js").read_text(
        encoding="utf-8"
    ) == "// generated orders\n"

    # External foundation omits config.foundation[<id>] and skips JS emission
    out_external = tmp_path / "out_external"
    node_ext_base, ctx_external = _make_sap_foundation_node_and_ctx(
        module_dir=module_dir,
        output_dir=out_external,
        table_settings_file=ts_file,
    )
    import dataclasses

    node_external = dataclasses.replace(node_ext_base, external=True, target_dataset=None)
    _MinimalCustomFoundationBuilder().build(node_external, ctx_external)

    assert (
        ctx_external.config_entries.get(ConfigModuleCategory.FOUNDATION.value, {}).get("erp")
        is None
    )
    assert not (ctx_external.module_output_dir(node_external) / "orders.js").exists()


def test_foundation_builder_registers_sources_with_the_metadata_provider(
    tmp_path: pathlib.Path,
) -> None:
    """Sources are registered after the metadata is prepared, and receive its provider.

    A builder whose source table names depend on metadata (here: the exact case of the table
    in the source dataset) can therefore declare them in ``register_table_sources``. An
    external foundation reads no metadata and registers its sources without a provider.
    """
    calls: list[str] = []

    class _PhysicalNames:
        def physical_name(self, configured: str) -> str:
            return configured.upper()

    class _ResolvingFoundationBuilder(FoundationBuilder):
        plugin_id = "resolving_fnd_test"

        def get_typed_table_items(self, node: ResolvedFoundationModule) -> list[Any]:
            assert isinstance(node.table_settings, SapFoundationTableSettings)
            return list(node.table_settings.ecc)

        def prepare_metadata(
            self,
            node: ResolvedFoundationModule,
            tables_to_process: Any,
            ctx: BuildContext,
            **kwargs: Any,
        ) -> Any:
            calls.append("prepare_metadata")
            return _PhysicalNames()

        def register_table_sources(
            self,
            node: ResolvedFoundationModule,
            tables_to_process: Any,
            ctx: BuildContext,
            *,
            provider: Any = None,
        ) -> None:
            calls.append("register_table_sources")
            for table in tables_to_process:
                name = table.resolved_source_table_name
                ctx.add_source(
                    node.source_dataset.project_id,
                    node.source_dataset.dataset_id,
                    provider.physical_name(name) if provider is not None else name,
                )

        def render_table_js(self, **kwargs: Any) -> str:
            calls.append("render_table_js")
            return f"// generated {kwargs['target_name']}\n"

    ts_file = tmp_path / "ts.yaml"
    ts_file.write_text(
        "ecc:\n  - source:\n      tableName: raw_orders\n    target:\n      tableName: orders\n",
        encoding="utf-8",
    )
    node, ctx = _make_sap_foundation_node_and_ctx(
        module_dir=tmp_path, output_dir=tmp_path / "out", table_settings_file=ts_file
    )
    _ResolvingFoundationBuilder().build(node, ctx)
    assert calls == ["prepare_metadata", "register_table_sources", "render_table_js"]
    assert [source.table for source in ctx.sources] == ["RAW_ORDERS"]

    # External: no metadata is read, so the sources are registered without a provider.
    import dataclasses

    calls.clear()
    node_ext_base, ctx_external = _make_sap_foundation_node_and_ctx(
        module_dir=tmp_path, output_dir=tmp_path / "out_external", table_settings_file=ts_file
    )
    node_external = dataclasses.replace(node_ext_base, external=True, target_dataset=None)
    _ResolvingFoundationBuilder().build(node_external, ctx_external)
    assert calls == ["register_table_sources"]
    assert [source.table for source in ctx_external.sources] == ["raw_orders"]


def test_foundation_builder_build_foundation_injects_a_provider(
    tmp_path: pathlib.Path,
) -> None:
    """The public ``build_foundation`` hands ``provider`` and further keyword arguments to
    ``prepare_metadata``, so a builder needs no ``build`` override to compile offline.
    """
    seen: dict[str, Any] = {}

    class _ProviderAwareFoundationBuilder(FoundationBuilder):
        plugin_id = "custom_fnd_provider_test"

        def get_typed_table_items(self, node: ResolvedFoundationModule) -> list[Any]:
            assert isinstance(node.table_settings, SapFoundationTableSettings)
            return list(node.table_settings.ecc)

        def prepare_metadata(
            self,
            node: ResolvedFoundationModule,
            tables_to_process: Any,
            ctx: BuildContext,
            **kwargs: Any,
        ) -> Any:
            seen["prepare_kwargs"] = dict(kwargs)
            return super().prepare_metadata(node, tables_to_process, ctx, **kwargs)

        def render_table_js(self, **kwargs: Any) -> str:
            seen["render_provider"] = kwargs["provider"]
            return f"// generated {kwargs['target_name']}\n"

    assert "build" not in vars(_ProviderAwareFoundationBuilder)

    module_dir = tmp_path / "src_mod"
    module_dir.mkdir(parents=True)
    ts_file = tmp_path / "ts.yaml"
    ts_file.write_text(
        "ecc:\n  - source:\n      tableName: raw_orders\n    target:\n      tableName: orders\n",
        encoding="utf-8",
    )

    def build(name: str, **kwargs: Any) -> None:
        seen.clear()
        node, ctx = _make_sap_foundation_node_and_ctx(
            module_dir=module_dir,
            output_dir=tmp_path / name,
            table_settings_file=ts_file,
        )
        builder = _ProviderAwareFoundationBuilder()
        if kwargs:
            builder.build_foundation(node, ctx, **kwargs)
        else:
            # The framework's call.
            builder.build(node, ctx)
        assert (ctx.module_output_dir(node) / "orders.js").exists()

    injected = object()
    build("out_injected", provider=injected)
    assert seen["prepare_kwargs"] == {"provider": injected}
    assert seen["render_provider"] is injected

    # Through ``build`` no provider is injected, and prepare_metadata is told so.
    build("out_framework")
    assert seen == {"prepare_kwargs": {"provider": None}, "render_provider": None}

    # Further keyword arguments reach prepare_metadata unchanged.
    build("out_extra", provider=injected, bq_manager="manager")
    assert seen["prepare_kwargs"] == {"provider": injected, "bq_manager": "manager"}
    assert seen["render_provider"] is injected

    # The underscore-prefixed entry point it replaces is gone, not aliased.
    assert not hasattr(FoundationBuilder, "_build_foundation")


def test_custom_foundation_builder_protocol_end_to_end(
    tmp_path: pathlib.Path,
    caplog: Any,
) -> None:
    """End-to-end regression test: a custom FoundationBuilder plugin implementing
    FoundationTableSettingsProtocol + FoundationTableItemProtocol compiles cleanly via
    DataformWorkspaceBuilder, resolves transitive SQL assertions in both build() and
    warn_partition_drift(), and enriches TableMetadata.
    """
    import dataclasses
    from collections.abc import Sequence
    from types import MappingProxyType, SimpleNamespace

    from common.schemas.assertion_schema import CustomRuleConfig, TableAssertionsConfig
    from common.schemas.metadata_schema import TableMetadata
    from common.sdk import (
        BaseFoundationTarget,
        BigQueryLabel,
        ClusterDetails,
        FoundationTableItemProtocol,
        PartitionDetails,
        PartitionType,
        PluginOverrides,
    )
    from common.services.config_loader import ConfigLoader
    from common.services.dataform_workspace_builder import DataformWorkspaceBuilder
    from common.services.metadata_extractors.foundation_extractor import (
        _enrich_from_resolved_foundation,
    )
    from common.services.partition_drift import warn_partition_drift

    class _CustomFoundationItem(pydantic.BaseModel):
        raw_table: str = ""
        target: BaseFoundationTarget = pydantic.Field(default_factory=BaseFoundationTarget)
        assertions: TableAssertionsConfig | None = None
        deploy_always: bool = False

        @property
        def source(self) -> str:
            return self.raw_table

        @property
        def partition_details(self) -> PartitionDetails | None:
            return self.target.partition_details

        @property
        def cluster_details(self) -> ClusterDetails | None:
            return self.target.cluster_details

        @property
        def labels(self) -> Sequence[BigQueryLabel]:
            return self.target.big_query_labels

        @property
        def resolved_source_table_name(self) -> str:
            return self.raw_table

        @property
        def resolved_target_table_name(self) -> str:
            return (self.target.table_name or self.raw_table).lower()

        @property
        def match_names(self) -> frozenset[str]:
            names = {self.resolved_target_table_name}
            if self.raw_table:
                names.add(self.raw_table.lower())
            return frozenset(n for n in names if n)

    class _CustomFoundationSettings(pydantic.BaseModel):
        tables: list[_CustomFoundationItem] = pydantic.Field(default_factory=list)

        def get_table_items(
            self,
            version: str | None = None,
        ) -> Sequence[_CustomFoundationItem]:
            del version
            return list(self.tables)

        def get_enabled_tables(
            self,
            version: str | None = None,
            *,
            lowercase: bool = True,
            include_source_aliases: bool = True,
        ) -> set[str]:
            del version
            names: set[str] = set()
            for item in self.tables:
                if not item.resolved_source_table_name:
                    continue
                tgt = item.resolved_target_table_name
                if tgt:
                    names.add(tgt.lower() if lowercase else tgt)
                if include_source_aliases and item.raw_table:
                    names.add(item.raw_table.lower() if lowercase else item.raw_table)
            return names

    rendered_calls: list[tuple[str, dict[str, Any] | None, dict[str, str], str | None]] = []

    class _CustomFoundationBuilder(FoundationBuilder):
        plugin_id = "custom_protocol_fnd"
        table_settings_schema = _CustomFoundationSettings

        def prepare_metadata(
            self,
            node: ResolvedFoundationModule,
            tables_to_process: Sequence[FoundationTableItemProtocol],
            ctx: BuildContext,
            **kwargs: Any,
        ) -> dict[str, list[str]]:
            del node, ctx, kwargs
            return {
                item.resolved_source_table_name: ["id", "amount"]
                for item in tables_to_process
                if item.resolved_source_table_name
            }

        def render_table_js(
            self,
            *,
            node: ResolvedFoundationModule,
            table_config: _CustomFoundationItem,
            target_name: str,
            provider: Any,
            annotations: TableAnnotation,
            assertions: dict[str, Any] | None,
            cluster_details: dict[str, Any] | None,
            merged_labels: dict[str, str],
        ) -> str:
            del node, assertions
            cols = provider.get(table_config.resolved_source_table_name, [])
            rendered_calls.append(
                (target_name, cluster_details, dict(merged_labels), annotations.description)
            )
            return (
                f"publish({json.dumps(target_name)}, "
                f"{{ cols: {json.dumps(cols)}, cluster: {json.dumps(cluster_details)} }});\n"
            )

    ns_root = tmp_path / "custom_ns"
    mod_dir = ns_root / "foundations" / "erp_custom"
    (mod_dir / "annotations").mkdir(parents=True)
    (mod_dir / "assertions").mkdir(parents=True)
    (mod_dir / "manifest.yaml").write_text(
        yaml.safe_dump({"category": "foundation", "builder": "custom_protocol_fnd"}),
        encoding="utf-8",
    )
    (mod_dir / "annotations" / "orders.yaml").write_text(
        yaml.safe_dump({"description": "Orders foundation table"}),
        encoding="utf-8",
    )
    (mod_dir / "assertions" / "chk_inv.sql").write_text(
        "SELECT * FROM ${ref('orders')} o LEFT JOIN ${ref('invoices')} i USING (id)\n",
        encoding="utf-8",
    )
    settings_model = _CustomFoundationSettings(
        tables=[
            _CustomFoundationItem(
                raw_table="raw_orders",
                target=BaseFoundationTarget(table_name="orders"),
                assertions=TableAssertionsConfig(
                    custom_rules=[CustomRuleConfig(name="chk_inv", template_file="chk_inv.sql")]
                ),
            ),
            _CustomFoundationItem(
                raw_table="raw_invoices",
                target=BaseFoundationTarget(
                    table_name="invoices",
                    cluster_details=ClusterDetails(columns=["invoice_id"]),
                    big_query_labels=[BigQueryLabel(key="tier", value="gold")],
                    partition_details=PartitionDetails(
                        column="created_dt",
                        partition_type=PartitionType.TIME,
                        time_grain="DAY",
                    ),
                ),
            ),
            _CustomFoundationItem(
                raw_table="",
                target=BaseFoundationTarget(table_name="skipped_empty_src"),
            ),
        ]
    )
    (mod_dir / "table_settings.default.yaml").write_text(
        yaml.safe_dump(settings_model.model_dump(mode="json", by_alias=True, exclude_none=True)),
        encoding="utf-8",
    )

    prod_dir = ns_root / "products" / "consumer_prod"
    (prod_dir / "definitions").mkdir(parents=True)
    (prod_dir / "definitions" / "summary.js").write_text("// ok\n", encoding="utf-8")
    (prod_dir / "manifest.yaml").write_text(
        yaml.safe_dump(
            {
                "category": "consumption_product",
                "builder": "flat_product",
                "dependencies": {
                    "erp": {
                        "modulePath": "custom_ns.foundations.erp_custom",
                        "tables": ["orders"],
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    (prod_dir / "table_settings.default.yaml").write_text(
        yaml.safe_dump({"summary": {"enabled": True}}),
        encoding="utf-8",
    )

    overrides = PluginOverrides(
        builders=MappingProxyType({"custom_protocol_fnd": _CustomFoundationBuilder})
    )
    config_dict = {
        "data": {
            "bigQueryLocation": "US",
            "assertionsEnabled": True,
            "namespaces": [{"name": "custom_ns", "path": str(ns_root)}],
            "datasets": [
                {"id": "raw_ds", "projectId": "raw-proj", "datasetId": "raw_erp"},
                {"id": "cdc_ds", "projectId": "cdc-proj", "datasetId": "cdc_erp"},
                {"id": "prod_ds", "projectId": "prod-proj", "datasetId": "prod_erp"},
            ],
            "modules": {
                "foundation": [
                    {
                        "moduleId": "custom_fnd",
                        "modulePath": "custom_ns.foundations.erp_custom",
                        "dataSourceId": "raw_ds",
                        "dataTargetId": "cdc_ds",
                        "enabled": True,
                    }
                ],
                "product": [
                    {
                        "moduleId": "cons_prod",
                        "modulePath": "custom_ns.products.consumer_prod",
                        "dataTargetId": "prod_ds",
                        "dependencyBindings": {"erp": "custom_fnd"},
                        "enabled": True,
                    }
                ],
            },
        }
    }

    ws, errors = ConfigLoader.load_and_resolve_dict(
        config_dict,
        config_dir=tmp_path,
        plugins=overrides,
    )
    assert ws is not None and errors == []
    f_node = ws.foundations[0]
    assert f_node.required_tables == frozenset({"orders", "invoices"})

    caplog.set_level("INFO")
    caplog.clear()
    dist_e2e = tmp_path / "dist_e2e"
    assert (
        DataformWorkspaceBuilder(
            workspace=ws,
            output_dir=dist_e2e,
            write_credentials=False,
        ).build()
        is True
    )
    # Transitive SQL assertion chk_inv.sql pulls in 'invoices'; empty source is skipped
    assert [c[0] for c in rendered_calls] == ["orders", "invoices"]
    assert rendered_calls[0][3] == "Orders foundation table"
    assert rendered_calls[1][1] == {"columns": ["invoice_id"]}
    assert rendered_calls[1][2]["tier"] == "gold"
    e2e_mod_out = dist_e2e / f_node.definitions_dir
    assert (e2e_mod_out / "orders.js").exists()
    assert (e2e_mod_out / "invoices.js").exists()
    assert not (e2e_mod_out / "skipped_empty_src.js").exists()
    assert "Successfully built 2 data foundation tables for custom_fnd." in caplog.text

    class _FakeBqClient:
        def list_tables(self, dataset_fqn: str) -> list[Any]:
            del dataset_fqn
            return [SimpleNamespace(table_id="orders"), SimpleNamespace(table_id="invoices")]

        def get_table(self, table_fqn: str) -> Any:
            del table_fqn
            return SimpleNamespace(
                table_type="TABLE",
                time_partitioning=None,
                range_partitioning=None,
            )

    class _FakeBqManager:
        def get_client(self, project_id: str) -> _FakeBqClient:
            del project_id
            return _FakeBqClient()

    drift = warn_partition_drift(
        ws,
        bq_manager=_FakeBqManager(),  # type: ignore[arg-type]
    )
    assert len(drift) == 1
    assert "cdc-proj.cdc_erp.invoices" in drift[0]

    meta_invoices = TableMetadata(
        project_id="cdc-proj",
        dataset_id="cdc_erp",
        table_name="invoices",
    )
    _enrich_from_resolved_foundation(meta_invoices, f_node)
    assert meta_invoices.table_properties.cluster_columns == ["invoice_id"]
    assert meta_invoices.table_properties.partition_column == "created_dt"
    assert meta_invoices.labels["tier"] == "gold"

    class _ExplodingSettings(_CustomFoundationSettings):
        def get_table_items(self, version: str | None = None) -> Sequence[_CustomFoundationItem]:
            del version
            raise RuntimeError("settings_boom")

    boom_fnd = dataclasses.replace(f_node, table_settings=_ExplodingSettings())
    ws_boom = dataclasses.replace(ws, foundations=(boom_fnd,))
    assert (
        warn_partition_drift(
            ws_boom,
            bq_manager=_FakeBqManager(),  # type: ignore[arg-type]
        )
        == []
    )


def test_sap_foundation_builder_emits_and_validates_partition_pruning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """SapDataFoundationBuilder compiles target.partitionPruning and forwards lookbackMinutes."""
    cdc_item = SapFoundationTableItem.model_validate(
        {
            "source": {"tableName": "ACDOCA", "isCdc": True},
            "target": {
                "tableName": "acdoca",
                "partitionDetails": {
                    "column": "budat",
                    "partitionType": "time",
                    "dataType": "DATE",
                    "timeGrain": "month",
                },
                "partitionPruning": {"lookbackDays": 365},
                "lookbackMinutes": 120,
            },
        }
    )
    with caplog.at_level("WARNING"):
        js_content = _render_data_foundation_js(
            module_id="erp",
            table_config=cdc_item,
            columns=["mandt", "belnr", "budat", "recordstamp"],
            keys=["mandt", "belnr"],
            column_types={
                "mandt": "STRING",
                "belnr": "STRING",
                "budat": "DATE",
                "recordstamp": "TIMESTAMP",
            },
            annotations=TableAnnotation(),
        )
    assert (
        'update_partition_filter: "`budat` >= DATE_TRUNC('
        "DATE_SUB(CURRENT_DATE('UTC'), INTERVAL 365 DAY), MONTH)\"," in js_content
    )
    assert "lookback_minutes: 120," in js_content
    assert "enables opt-in 'target.partitionPruning'" in caplog.text
    assert "steady-state 'lookbackMinutes' (120 minutes)" in caplog.text
    assert "default to timeZone='UTC'" in caplog.text
    assert "cortex_partition_filter_mode=disabled" in caplog.text
    assert "cortex_watermark_override=2025-01-01T00:00:00Z" in caplog.text
    assert "cortex_lookback_minutes" in caplog.text

    # Omitted lookbackMinutes reports SAP's 0-minute default; explicit timeZone omits the UTC note.
    caplog.clear()
    explicit_tz_item = SapFoundationTableItem.model_validate(
        {
            "source": {"tableName": "ACDOCA", "isCdc": True},
            "target": {
                "tableName": "acdoca",
                "partitionDetails": {
                    "column": "budat",
                    "partitionType": "time",
                    "dataType": "DATE",
                    "timeGrain": "month",
                },
                "partitionPruning": {"lookbackDays": 365, "timeZone": "Europe/Berlin"},
            },
        }
    )
    with caplog.at_level("WARNING"):
        _render_data_foundation_js(
            module_id="erp",
            table_config=explicit_tz_item,
            columns=["mandt", "belnr", "budat", "recordstamp"],
            keys=["mandt", "belnr"],
            column_types={
                "mandt": "STRING",
                "belnr": "STRING",
                "budat": "DATE",
                "recordstamp": "TIMESTAMP",
            },
            annotations=TableAnnotation(),
        )
    assert "steady-state 'lookbackMinutes' (0 minutes)" in caplog.text
    assert "default to timeZone='UTC'" not in caplog.text

    # Rolling window <= default_lookback_minutes fails closed in FoundationBuilder.
    narrow_hours_item = SapFoundationTableItem.model_validate(
        {
            "source": {"tableName": "ACDOCA", "isCdc": True},
            "target": {
                "tableName": "acdoca",
                "partitionDetails": {
                    "column": "recordstamp",
                    "partitionType": "time",
                    "dataType": "TIMESTAMP",
                    "timeGrain": "hour",
                },
                "partitionPruning": {"lookbackHours": 1},
            },
        }
    )
    with pytest.raises(CortexConfigError, match="must strictly exceed"):
        FoundationBuilder.resolve_partition_pruning(
            narrow_hours_item,
            "acdoca",
            default_lookback_minutes=60,
        )

    # Mismatched physical source column type fails closed when partitionPruning is enabled.
    with pytest.raises(CortexConfigError, match="mismatched column type"):
        _render_data_foundation_js(
            module_id="erp",
            table_config=cdc_item,
            columns=["mandt", "belnr", "budat", "recordstamp"],
            keys=["mandt", "belnr"],
            column_types={
                "mandt": "STRING",
                "belnr": "STRING",
                "budat": "TIMESTAMP",
                "recordstamp": "TIMESTAMP",
            },
            annotations=TableAnnotation(),
        )

    # Non-CDC item mutated post-validation still fails closed in FoundationBuilder.
    non_cdc_item = cdc_item.model_copy(
        update={"source": cdc_item.source.model_copy(update={"is_cdc": False})}  # type: ignore[union-attr]
    )
    with pytest.raises(CortexConfigError, match="isCdc"):
        _render_data_foundation_js(
            module_id="erp",
            table_config=non_cdc_item,
            columns=["mandt", "belnr", "budat"],
            keys=["mandt", "belnr"],
            column_types={"mandt": "STRING", "belnr": "STRING", "budat": "DATE"},
            annotations=TableAnnotation(),
        )

    # Missing source object fails closed on resolve_partition_pruning & lookback_minutes.
    sourceless_item = cdc_item.model_copy(update={"source": None})
    with pytest.raises(CortexConfigError, match="isCdc"):
        FoundationBuilder.resolve_partition_pruning(sourceless_item, "acdoca")
    with pytest.raises(CortexConfigError, match="isCdc"):
        FoundationBuilder.resolve_lookback_minutes(sourceless_item, "acdoca")


def test_sap_foundation_null_primary_key_handling_precedence_and_policy_helpers(
    tmp_path: pathlib.Path,
) -> None:
    """Verifies moduleSettings, include/excludeTables, external=true, and fail-closed guards."""
    from cortex.builders.sap_foundation_builder import (
        _parse_module_null_pk_policy,
        _resolve_table_null_pk_mode,
    )
    from cortex.schemas.sap_foundation_schemas import (
        NullPrimaryKeyHandlingConfig,
        NullPrimaryKeyHandlingMode,
    )

    assert _parse_module_null_pk_policy(
        SAPModuleSettings.model_validate({"sapVersion": "s4", "mandt": "100"})
    ) == NullPrimaryKeyHandlingConfig(mode=NullPrimaryKeyHandlingMode.PRESERVE)
    assert _parse_module_null_pk_policy(
        SAPModuleSettings.model_validate(
            {
                "sapVersion": "s4",
                "mandt": "100",
                "nullPrimaryKeyHandling": "sap_initial_value",
            }
        )
    ) == NullPrimaryKeyHandlingConfig(mode=NullPrimaryKeyHandlingMode.SAP_INITIAL_VALUE)
    assert _parse_module_null_pk_policy(
        {"nullPrimaryKeyHandling": "sap_initial_value"}
    ) == NullPrimaryKeyHandlingConfig(mode=NullPrimaryKeyHandlingMode.SAP_INITIAL_VALUE)
    assert _parse_module_null_pk_policy(
        {
            "null_primary_key_handling": {
                "mode": "sap_initial_value",
                "excludeTables": ["vbpa"],
            }
        }
    ) == NullPrimaryKeyHandlingConfig.model_validate(
        {"mode": "sap_initial_value", "excludeTables": ["vbpa"]}
    )
    assert _parse_module_null_pk_policy(None) == NullPrimaryKeyHandlingConfig(
        mode=NullPrimaryKeyHandlingMode.PRESERVE
    )

    with pytest.raises(CortexConfigError, match="Invalid 'nullPrimaryKeyHandling' mode"):
        _parse_module_null_pk_policy({"nullPrimaryKeyHandling": "invalid_mode"})

    # Legacy normalizeNullableStringKeys flag has no alias and fails schema validation.
    with pytest.raises(pydantic.ValidationError):
        SAPModuleSettings.model_validate(
            {"sapVersion": "s4", "mandt": "100", "normalizeNullableStringKeys": True}
        )
    with pytest.raises(pydantic.ValidationError):
        SapFoundationTableItem.model_validate(
            {
                "source": {"tableName": "vbpa", "isCdc": True},
                "target": {"tableName": "vbpa", "normalizeNullableStringKeys": True},
            }
        )
    with pytest.raises(pydantic.ValidationError):
        NullPrimaryKeyHandlingConfig.model_validate(
            {
                "mode": "sap_initial_value",
                "includeTables": ["glt0"],
                "excludeTables": ["vbpa"],
            }
        )
    with pytest.raises(pydantic.ValidationError):
        NullPrimaryKeyHandlingConfig.model_validate({"mode": "preserve", "includeTables": ["glt0"]})
    for bad_empty in (
        {"mode": "sap_initial_value", "includeTables": []},
        {"mode": "sap_initial_value", "excludeTables": []},
        {"mode": "preserve", "includeTables": []},
        {"mode": "preserve", "excludeTables": []},
    ):
        with pytest.raises(pydantic.ValidationError, match="cannot be empty"):
            NullPrimaryKeyHandlingConfig.model_validate(bad_empty)
    with pytest.raises(pydantic.ValidationError):
        NullPrimaryKeyHandlingConfig.model_validate(
            {"mode": "sap_initial_value", "includeTables": ["   "]}
        )

    default_item = SapFoundationTableItem.model_validate(
        {"source": {"tableName": "GLTO", "isCdc": True}, "target": {"tableName": "glt0"}}
    )
    opt_in_item = SapFoundationTableItem.model_validate(
        {
            "source": {"tableName": "GLT0", "isCdc": True},
            "target": {"tableName": "glt0", "nullPrimaryKeyHandling": "sap_initial_value"},
        }
    )
    opt_out_item = SapFoundationTableItem.model_validate(
        {
            "source": {"tableName": "VBPA", "isCdc": True},
            "target": {"tableName": "vbpa", "nullPrimaryKeyHandling": "preserve"},
        }
    )

    exclude_policy = NullPrimaryKeyHandlingConfig.model_validate(
        {"mode": "sap_initial_value", "excludeTables": ["vbpa"]}
    )
    plain_vbpa = SapFoundationTableItem.model_validate(
        {"source": {"tableName": "vbpa", "isCdc": True}, "target": {"tableName": "vbpa"}}
    )
    assert _resolve_table_null_pk_mode(default_item, exclude_policy) == (
        NullPrimaryKeyHandlingMode.SAP_INITIAL_VALUE,
        False,
    )
    assert _resolve_table_null_pk_mode(plain_vbpa, exclude_policy) == (
        NullPrimaryKeyHandlingMode.PRESERVE,
        False,
    )

    include_policy = NullPrimaryKeyHandlingConfig.model_validate(
        {"mode": "sap_initial_value", "includeTables": ["glt0"]}
    )
    assert _resolve_table_null_pk_mode(default_item, include_policy) == (
        NullPrimaryKeyHandlingMode.SAP_INITIAL_VALUE,
        False,
    )
    assert _resolve_table_null_pk_mode(plain_vbpa, include_policy) == (
        NullPrimaryKeyHandlingMode.PRESERVE,
        False,
    )

    col_types = {"mandt": "STRING", "rbusa": "STRING"}
    default_js = _render_data_foundation_js(
        module_id="erp",
        table_config=default_item,
        columns=["mandt", "rbusa"],
        keys=["mandt", "rbusa"],
        column_types=col_types,
        annotations=TableAnnotation(),
    )
    assert "null_primary_key_handling" not in default_js
    assert "column_types" not in default_js

    module_on_js = _render_data_foundation_js(
        module_id="erp",
        table_config=default_item,
        columns=["mandt", "rbusa"],
        keys=["mandt", "rbusa"],
        column_types=col_types,
        annotations=TableAnnotation(),
        null_primary_key_handling=NullPrimaryKeyHandlingMode.SAP_INITIAL_VALUE,
    )
    assert 'null_primary_key_handling: "sap_initial_value",' in module_on_js
    assert '"rbusa": "STRING"' in module_on_js
    assert "normalized_key_defaults: {}," in module_on_js

    target_off_wins = _render_data_foundation_js(
        module_id="erp",
        table_config=opt_out_item,
        columns=["mandt", "rbusa"],
        keys=["mandt", "rbusa"],
        column_types=col_types,
        annotations=TableAnnotation(),
        null_primary_key_handling=NullPrimaryKeyHandlingMode.SAP_INITIAL_VALUE,
    )
    assert "null_primary_key_handling" not in target_off_wins
    assert "column_types" not in target_off_wins

    target_on_wins = _render_data_foundation_js(
        module_id="erp",
        table_config=opt_in_item,
        columns=["mandt", "rbusa"],
        keys=["mandt", "rbusa"],
        column_types=col_types,
        annotations=TableAnnotation(),
        null_primary_key_handling=NullPrimaryKeyHandlingMode.PRESERVE,
    )
    assert 'null_primary_key_handling: "sap_initial_value",' in target_on_wins
    assert '"mandt": "STRING"' in target_on_wins
    assert "normalized_key_defaults" not in target_on_wins

    # Missing BigQuery column type for a key fails closed during Python build when enabled.
    with pytest.raises(CortexBuildError, match="missing physical BigQuery column type"):
        _render_data_foundation_js(
            module_id="erp",
            table_config=default_item,
            columns=["mandt", "rbusa"],
            keys=["mandt", "rbusa"],
            column_types={"mandt": "STRING"},
            annotations=TableAnnotation(),
            null_primary_key_handling=NullPrimaryKeyHandlingMode.SAP_INITIAL_VALUE,
        )

    # Verify render_table_js + validate_foundation_node wiring (external: true & scoping checks).
    ts_path = tmp_path / "table_settings.yaml"
    ts_path.write_text(
        yaml.safe_dump(
            {
                "ecc": [
                    {"source": {"tableName": "glt0"}, "target": {"tableName": "glt0"}},
                    {
                        "source": {"tableName": "vbpa"},
                        "target": {"tableName": "vbpa", "nullPrimaryKeyHandling": "preserve"},
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    node, _ = _make_sap_foundation_node_and_ctx(
        module_dir=tmp_path,
        output_dir=tmp_path / "out",
        table_settings_file=ts_path,
    )
    node_on = ResolvedFoundationModule(
        module_id=node.module_id,
        module_path=node.module_path,
        namespace=node.namespace,
        enabled=node.enabled,
        category=node.category,
        manifest=node.manifest,
        module_dir=node.module_dir,
        namespace_root=node.namespace_root,
        definitions_dir=node.definitions_dir,
        builder_cls=node.builder_cls,
        module_settings=SAPModuleSettings.model_validate(
            {"sapVersion": "ecc", "mandt": "100", "nullPrimaryKeyHandling": "sap_initial_value"}
        ),
        table_settings=node.table_settings,
        table_settings_file=node.table_settings_file,
        domain_variants=node.domain_variants,
        resolved_dependencies=node.resolved_dependencies,
        config=node.config,
        source_dataset=node.source_dataset,
        target_dataset=node.target_dataset,
    )
    provider = mock.MagicMock()
    provider.get_schema_and_keys.return_value = (
        ["mandt", "rbusa", "hsl01"],
        ["mandt", "rbusa"],
        {"mandt": "STRING", "rbusa": "STRING", "hsl01": "NUMERIC"},
    )
    builder = SapDataFoundationBuilder()
    builder.validate_foundation_node(node_on)

    ext_cfg = node_on.config.model_copy(update={"external": True})
    with pytest.raises(CortexConfigError, match="external: true"):
        builder.validate_foundation_node(
            ResolvedFoundationModule(
                module_id=node_on.module_id,
                module_path=node_on.module_path,
                namespace=node_on.namespace,
                enabled=node_on.enabled,
                category=node_on.category,
                manifest=node_on.manifest,
                module_dir=node_on.module_dir,
                namespace_root=node_on.namespace_root,
                definitions_dir=node_on.definitions_dir,
                builder_cls=node_on.builder_cls,
                module_settings=node_on.module_settings,
                table_settings=node_on.table_settings,
                table_settings_file=node_on.table_settings_file,
                domain_variants=node_on.domain_variants,
                resolved_dependencies=node_on.resolved_dependencies,
                config=ext_cfg,
                external=True,
                source_dataset=node_on.source_dataset,
                target_dataset=node_on.target_dataset,
            )
        )

    node_ext_table_opt_in = ResolvedFoundationModule(
        module_id=node.module_id,
        module_path=node.module_path,
        namespace=node.namespace,
        enabled=node.enabled,
        category=node.category,
        manifest=node.manifest,
        module_dir=node.module_dir,
        namespace_root=node.namespace_root,
        definitions_dir=node.definitions_dir,
        builder_cls=node.builder_cls,
        module_settings=node.module_settings,
        table_settings=SapFoundationTableSettings.model_validate(
            {
                "ecc": [
                    {
                        "source": {"tableName": "glt0"},
                        "target": {
                            "tableName": "glt0",
                            "nullPrimaryKeyHandling": "sap_initial_value",
                        },
                    }
                ]
            }
        ),
        table_settings_file=node.table_settings_file,
        domain_variants=node.domain_variants,
        resolved_dependencies=node.resolved_dependencies,
        config=ext_cfg,
        external=True,
        source_dataset=node.source_dataset,
        target_dataset=node.target_dataset,
    )
    with pytest.raises(CortexConfigError, match="external: true"):
        builder.validate_foundation_node(node_ext_table_opt_in)

    node_bad_scope = ResolvedFoundationModule(
        module_id=node.module_id,
        module_path=node.module_path,
        namespace=node.namespace,
        enabled=node.enabled,
        category=node.category,
        manifest=node.manifest,
        module_dir=node.module_dir,
        namespace_root=node.namespace_root,
        definitions_dir=node.definitions_dir,
        builder_cls=node.builder_cls,
        module_settings=SAPModuleSettings.model_validate(
            {
                "sapVersion": "ecc",
                "mandt": "100",
                "nullPrimaryKeyHandling": {
                    "mode": "sap_initial_value",
                    "excludeTables": ["nonexistent_sap_table"],
                },
            }
        ),
        table_settings=node.table_settings,
        table_settings_file=node.table_settings_file,
        domain_variants=node.domain_variants,
        resolved_dependencies=node.resolved_dependencies,
        config=node.config,
        source_dataset=node.source_dataset,
        target_dataset=node.target_dataset,
    )
    with pytest.raises(CortexConfigError, match="Unknown table\\(s\\).*excludeTables"):
        builder.validate_foundation_node(node_bad_scope)

    assert isinstance(node_on.table_settings, SapFoundationTableSettings)
    glt0_item, vbpa_item = node_on.table_settings.ecc
    glt0_js = builder.render_table_js(
        node=node_on,
        table_config=glt0_item,
        target_name="glt0",
        provider=provider,
        annotations=TableAnnotation(),
        assertions=None,
        cluster_details=None,
        merged_labels={},
    )
    vbpa_js = builder.render_table_js(
        node=node_on,
        table_config=vbpa_item,
        target_name="vbpa",
        provider=provider,
        annotations=TableAnnotation(),
        assertions=None,
        cluster_details=None,
        merged_labels={},
    )
    assert 'null_primary_key_handling: "sap_initial_value",' in glt0_js
    assert "normalized_key_defaults: {}," in glt0_js
    assert "null_primary_key_handling" not in vbpa_js


def test_sap_cdc_normalized_string_keys_bigquery_sqlglot_parse() -> None:
    """Validates generated BigQuery SQL syntax across all normalized sap_cdc.js branches."""
    import sqlglot

    blocking = {
        "enabled": True,
        "standardRules": [
            {
                "assertionName": "fdsb_assert_non_null",
                "ruleType": "non_null",
                "columns": ["mandt"],
                "blocking": True,
                "enabled": True,
            }
        ],
    }
    rls = {
        "rowAccessPolicies": [
            {
                "name": "rls_pol",
                "grantees": ["group:fin@example.com"],
                "filterPredicate": "TRUE",
            }
        ]
    }

    scripts = [
        # CDC MERGE + mixed STRING(3) / lowercase string / DATE / ARRAY<STRING> + duplicate key
        _generate_sap_cdc_script(
            {
                "target_ref": "`proj.cdc.fdsb`",
                "source_ref": "`proj.raw.fdsb`",
                "keys": ["mandt", "bukrs", "MANDT", "avdat"],
                "columns": ["mandt", "bukrs", "avdat", "tags", "recordstamp", "operation_flag"],
                "columnTypes": {
                    "MANDT": "STRING(3)",
                    "bukrs": "string",
                    "avdat": "DATE",
                    "tags": "ARRAY<STRING>",
                },
                "nullPrimaryKeyHandling": "sap_initial_value",
                "is_cdc": True,
            }
        ),
        # Non-CDC ungoverned
        _generate_sap_cdc_script(
            {
                "target_ref": "`proj.cdc.dd03l`",
                "source_ref": "`proj.raw.dd03l`",
                "keys": ["tabname", "fieldname"],
                "columns": ["tabname", "fieldname", "position"],
                "column_types": {"tabname": "STRING", "fieldname": "STRING", "position": "INT64"},
                "null_primary_key_handling": "sap_initial_value",
                "is_cdc": False,
            }
        ),
        # Non-CDC blocking-only cold-start else branch
        _generate_sap_cdc_script(
            {
                "target_ref": "`proj.cdc.dd03l`",
                "source_ref": "`proj.raw.dd03l`",
                "keys": ["tabname", "fieldname"],
                "columns": ["tabname", "fieldname", "position"],
                "column_types": {"tabname": "STRING", "fieldname": "STRING", "position": "INT64"},
                "null_primary_key_handling": "sap_initial_value",
                "assertions": blocking,
                "is_cdc": False,
            }
        ),
        # Non-CDC RLS cold-start + forceFullRefresh
        _generate_sap_cdc_script(
            {
                "target_ref": "`proj.cdc.dd03l`",
                "source_ref": "`proj.raw.dd03l`",
                "keys": ["tabname", "fieldname"],
                "columns": ["tabname", "fieldname", "position"],
                "column_types": {"tabname": "STRING", "fieldname": "STRING", "position": "INT64"},
                "null_primary_key_handling": "sap_initial_value",
                "security": rls,
                "is_cdc": False,
            }
        ),
        # CDC fullRefresh branch:
        _generate_sap_cdc_script(
            {
                "target_ref": "`proj.cdc.glt0`",
                "source_ref": "`proj.raw.glt0`",
                "keys": ["mandt", "rbusa"],
                "columns": ["mandt", "rbusa", "hsl01", "recordstamp", "operation_flag"],
                "column_types": {"mandt": "STRING", "rbusa": "STRING", "hsl01": "NUMERIC"},
                "null_primary_key_handling": "sap_initial_value",
                "fullRefresh": True,
                "is_cdc": True,
            }
        ),
    ]

    import importlib.util

    opts = None
    zapi: Any = None
    analyzer_fdsb: Any = None
    if importlib.util.find_spec("zetasql") is not None:
        from zetasql import api as _zapi  # type: ignore[import-untyped]
        from zetasql import types as _zt  # type: ignore[import-untyped]
        from zetasql.types import LanguageOptions  # type: ignore[import-untyped]

        zapi = _zapi
        opts = LanguageOptions()
        opts.enable_maximum_language_features()
        if hasattr(opts, "enable_supports_all_statement_kinds"):
            opts.enable_supports_all_statement_kinds()

        tf = _zapi.TypeFactory()
        str_t = tf.create_simple_type(_zt.TypeKind.TYPE_STRING)
        date_t = tf.create_simple_type(_zt.TypeKind.TYPE_DATE)
        ts_t = tf.create_simple_type(_zt.TypeKind.TYPE_TIMESTAMP)
        arr_str_t = tf.create_array_type(str_t)
        cb = (
            _zapi.CatalogBuilder("root")
            .add_table(
                _zapi.TableBuilder("proj.cdc.fdsb")
                .add_column("mandt", str_t)
                .add_column("bukrs", str_t)
                .add_column("avdat", date_t)
                .add_column("tags", arr_str_t)
                .add_column("recordstamp", ts_t)
                .add_column("operation_flag", str_t)
                .build()
            )
            .add_table(
                _zapi.TableBuilder("proj.raw.fdsb")
                .add_column("mandt", str_t)
                .add_column("bukrs", str_t)
                .add_column("avdat", date_t)
                .add_column("tags", arr_str_t)
                .add_column("recordstamp", ts_t)
                .add_column("operation_flag", str_t)
                .build()
            )
            .add_table(
                _zapi.TableBuilder("proj.cdc.INFORMATION_SCHEMA.TABLES")
                .add_column("table_name", str_t)
                .build()
            )
            .add_table(
                _zapi.TableBuilder("proj.cdc.INFORMATION_SCHEMA.TABLE_OPTIONS")
                .add_column("table_name", str_t)
                .add_column("option_name", str_t)
                .add_column("option_value", str_t)
                .build()
            )
            .add_table(
                _zapi.TableBuilder("proj.cdc.INFORMATION_SCHEMA.PARTITIONS")
                .add_column("table_name", str_t)
                .add_column("total_rows", tf.create_simple_type(_zt.TypeKind.TYPE_INT64))
                .build()
            )
            .with_builtin_functions(_zt.ZetaSQLBuiltinFunctionOptions(opts))
        )
        analyzer_fdsb = _zapi.Analyzer(_zt.AnalyzerOptions(language_options=opts), cb.build())

    stmt_pattern = re.compile(
        r"(?mi)^\s*((?:CREATE\s+(?:OR\s+REPLACE\s+)?TABLE|INSERT\s+INTO|MERGE)\b[\s\S]*?);"
    )
    for script in scripts:
        if zapi is not None and opts is not None:
            assert zapi.Parser.parse_script_static(script, opts) is not None, script
        extracted = [m.group(1).strip() for m in stmt_pattern.finditer(script)]
        assert extracted, f"Expected executable DDL/DML statements in:\n{script}"
        for stmt in extracted:
            parsed = sqlglot.parse_one(
                stmt,
                read="bigquery",
                error_level=sqlglot.ErrorLevel.RAISE,
            )
            assert not isinstance(parsed, sqlglot.exp.Command), stmt
            assert isinstance(
                parsed,
                (sqlglot.exp.Merge, sqlglot.exp.Insert, sqlglot.exp.Create),
            ), stmt

    # ZetaSQL semantic type/column validation on CREATE SELECT, MERGE, and TABLE_OPTIONS guard.
    if analyzer_fdsb is not None:
        fdsb_merge_m = re.search(r"(?mi)^\s*(MERGE\b[\s\S]*?);", scripts[0])
        assert fdsb_merge_m is not None
        assert analyzer_fdsb.analyze_statement(fdsb_merge_m.group(1)) is not None
        guard_expr_m = re.search(r"IF\s+(EXISTS\s*\([\s\S]*?\))\s+THEN", scripts[0])
        assert guard_expr_m is not None
        assert analyzer_fdsb.analyze_statement(f"SELECT {guard_expr_m.group(1)}") is not None
        ctas_select_m = re.search(
            r"CREATE OR REPLACE TABLE `proj\.cdc\.fdsb`[\s\S]*?\bAS\s+(SELECT[\s\S]*?);",
            scripts[0],
        )
        assert ctas_select_m is not None
        assert analyzer_fdsb.analyze_statement(ctas_select_m.group(1)) is not None

        # Also validate preserve-mode reverse TABLE_OPTIONS guard via ZetaSQL Analyzer.
        preserve_fdsb = _generate_sap_cdc_script(
            {
                "target_ref": "`proj.cdc.fdsb`",
                "source_ref": "`proj.raw.fdsb`",
                "keys": ["mandt", "avdat"],
                "columns": ["mandt", "avdat", "recordstamp", "operation_flag"],
                "column_types": {"mandt": "STRING", "avdat": "DATE"},
                "null_primary_key_handling": "preserve",
                "is_cdc": True,
            }
        )
        assert zapi.Parser.parse_script_static(preserve_fdsb, opts) is not None
        rev_guard_m = re.search(r"IF\s+(EXISTS\s*\([\s\S]*?\))\s+THEN", preserve_fdsb)
        assert rev_guard_m is not None
        assert analyzer_fdsb.analyze_statement(f"SELECT {rev_guard_m.group(1)}") is not None

        # Validate governed forward guard with NOT emptyPrecreatedSubquery via ZetaSQL Analyzer.
        gov_fdsb = _generate_sap_cdc_script(
            {
                "target_ref": "`proj.cdc.fdsb`",
                "source_ref": "`proj.raw.fdsb`",
                "keys": ["mandt", "avdat"],
                "columns": ["mandt", "avdat", "recordstamp", "operation_flag"],
                "column_types": {"mandt": "STRING", "avdat": "DATE"},
                "null_primary_key_handling": "sap_initial_value",
                "security": rls,
                "is_cdc": True,
            }
        )
        assert zapi.Parser.parse_script_static(gov_fdsb, opts) is not None
        gov_guard_m = re.search(
            r"IF\s+(EXISTS\s*\([\s\S]*?INFORMATION_SCHEMA\.TABLE_OPTIONS[\s\S]*?\))\s+THEN",
            gov_fdsb,
        )
        assert gov_guard_m is not None
        assert "INFORMATION_SCHEMA.PARTITIONS" in gov_guard_m.group(1)
        assert analyzer_fdsb.analyze_statement(f"SELECT {gov_guard_m.group(1)}") is not None

    assert (
        "SELECT * REPLACE (COALESCE(`mandt`, '') AS `mandt`, COALESCE(`bukrs`, '') AS `bukrs`),"
        in scripts[0]
    )
    assert (
        "ON T.`mandt` = S.`mandt` AND T.`bukrs` = S.`bukrs` AND T.`MANDT` = S.`MANDT`" in scripts[0]
    )
    assert "COALESCE(T.`mandt`" not in scripts[0]
    assert "(T.`avdat` = S.`avdat` OR (T.`avdat` IS NULL AND S.`avdat` IS NULL))" in scripts[0]
    update_match = re.search(r"THEN UPDATE SET([\s\S]*?)WHEN NOT MATCHED", scripts[0])
    assert update_match is not None
    assert "`mandt` = S.`mandt`" not in update_match.group(1)
    assert "`bukrs` = S.`bukrs`" not in update_match.group(1)
    assert "`avdat` = S.`avdat`" not in update_match.group(1)
    assert "`tags` = S.`tags`" in update_match.group(1)
    assert "INFORMATION_SCHEMA.TABLE_OPTIONS" in scripts[0]
    assert "cortex_null_pk_handling" in scripts[0]
    assert "PARTITION BY COALESCE(`tabname`, ''), COALESCE(`fieldname`, '')" in scripts[2]


def test_config_yaml_example_inline_table_settings_parses_cleanly() -> None:
    """Validates inlineTableSettings and nullPrimaryKeyHandling docs in config.yaml.example."""
    core_root = pathlib.Path(__file__).resolve().parents[5]
    raw_text = (core_root / "config" / "config.yaml.example").read_text(encoding="utf-8")
    assert "# nullPrimaryKeyHandling: preserve" in raw_text
    lines = raw_text.splitlines()
    start_idx = next(i for i, ln in enumerate(lines) if "# inlineTableSettings:" in ln)
    end_idx = next(
        i for i in range(start_idx + 1, len(lines)) if not lines[i].lstrip().startswith("#")
    )
    # Strip leading `# ` inside commented YAML lines while keeping indentation intact.
    cleaned_lines = []
    for ln in lines[start_idx + 1 : end_idx]:
        stripped = ln[8:]  # Remove leading 8 spaces under module block.
        if stripped.startswith("# "):
            stripped = stripped[2:]
        cleaned_lines.append(stripped)
    uncommented = "\n".join(cleaned_lines)

    class _UniqueKeyLoader(yaml.SafeLoader):
        pass

    def _no_dup_mapping(loader: _UniqueKeyLoader, node: yaml.nodes.MappingNode) -> dict[Any, Any]:
        mapping: dict[Any, Any] = {}
        for key_node, val_node in node.value:
            key = loader.construct_object(key_node)
            assert key not in mapping, f"Duplicate YAML key '{key}' in example snippet"
            mapping[key] = loader.construct_object(val_node)
        return mapping

    _UniqueKeyLoader.add_constructor(
        yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _no_dup_mapping
    )
    parsed = yaml.load(uncommented, Loader=_UniqueKeyLoader)
    ts = SapFoundationTableSettings.model_validate(parsed)
    s4_names = [item.target.table_name for item in ts.s4]
    assert s4_names == ["acdoca"]
    assert ts.s4[0].target.security is not None


def test_ddic_aware_key_normalization_resolves_char_numc_and_fail_closed_defaults(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Verifies DDIC CHAR->'', NUMC(L)->'0'*L, fail-closed skips, and ZetaSQL/SQLGlot parsing."""
    import importlib.util

    import sqlglot

    from common.metadata.base import MetadataProvider

    class _FakeSapProvider(MetadataProvider):
        def get_schema_and_keys(
            self,
            project_id: str,
            dataset_id: str,
            table: str,
            is_cdc: bool = True,
            **kwargs: Any,
        ) -> tuple[list[str], list[str], dict[str, str]]:
            del project_id, dataset_id, is_cdc, kwargs
            if table.lower() == "vbpa":
                return (
                    ["mandt", "vbeln", "posnr", "parvw", "kunnr", "recordstamp", "operation_flag"],
                    ["mandt", "vbeln", "posnr", "parvw"],
                    {
                        "mandt": "STRING",
                        "vbeln": "STRING",
                        "posnr": "STRING",
                        "parvw": "STRING",
                        "kunnr": "STRING",
                    },
                )
            return (
                ["mandt", "rfha", "dcrdat", "missing_len_numc", "recordstamp", "operation_flag"],
                ["mandt", "rfha", "dcrdat", "missing_len_numc"],
                {
                    "mandt": "STRING",
                    "rfha": "STRING",
                    "dcrdat": "STRING",
                    "missing_len_numc": "STRING",
                },
            )

        def get_key_field_metadata(
            self, table: str, **kwargs: Any
        ) -> dict[str, dict[str, Any]] | None:
            del kwargs
            if table.lower() == "vbpa":
                return {
                    "mandt": {"datatype": "CLNT", "length": 3},
                    "vbeln": {"datatype": "CHAR", "length": 10},
                    "posnr": {"datatype": "NUMC", "length": 6},
                    "parvw": {"datatype": "CHAR", "length": 2},
                }
            if table.lower() == "t009b_nometa":
                return None
            return {
                "mandt": {"datatype": "CLNT", "length": 3},
                "rfha": {"datatype": "CHAR", "length": 13},
                "dcrdat": {"datatype": "DATS", "length": 8},
                "missing_len_numc": {"datatype": "NUMC"},
            }

    ts_path = tmp_path / "table_settings.yaml"
    ts_path.write_text(
        yaml.safe_dump(
            {
                "ecc": [
                    {"source": {"tableName": "vbpa"}, "target": {"tableName": "vbpa"}},
                    {"source": {"tableName": "t009b"}, "target": {"tableName": "t009b"}},
                ]
            }
        ),
        encoding="utf-8",
    )
    base_node, _ = _make_sap_foundation_node_and_ctx(
        module_dir=tmp_path,
        output_dir=tmp_path / "out",
        table_settings_file=ts_path,
    )
    node_on = ResolvedFoundationModule(
        module_id=base_node.module_id,
        module_path=base_node.module_path,
        namespace=base_node.namespace,
        enabled=base_node.enabled,
        category=base_node.category,
        manifest=base_node.manifest,
        module_dir=base_node.module_dir,
        namespace_root=base_node.namespace_root,
        definitions_dir=base_node.definitions_dir,
        builder_cls=base_node.builder_cls,
        module_settings=SAPModuleSettings.model_validate(
            {"sapVersion": "ecc", "mandt": "100", "nullPrimaryKeyHandling": "sap_initial_value"}
        ),
        table_settings=base_node.table_settings,
        table_settings_file=base_node.table_settings_file,
        domain_variants=base_node.domain_variants,
        resolved_dependencies=base_node.resolved_dependencies,
        config=base_node.config,
        source_dataset=base_node.source_dataset,
        target_dataset=base_node.target_dataset,
    )
    provider = _FakeSapProvider()
    builder = SapDataFoundationBuilder()
    assert isinstance(node_on.table_settings, SapFoundationTableSettings)
    vbpa_item, other_item = node_on.table_settings.ecc

    vbpa_js = builder.render_table_js(
        node=node_on,
        table_config=vbpa_item,
        target_name="vbpa",
        provider=provider,
        annotations=TableAnnotation(),
        assertions=None,
        cluster_details=None,
        merged_labels={},
    )
    assert '"mandt": ""' in vbpa_js
    assert '"vbeln": ""' in vbpa_js
    assert '"posnr": "000000"' in vbpa_js
    assert '"parvw": ""' in vbpa_js

    with caplog.at_level("WARNING"):
        other_js = builder.render_table_js(
            node=node_on,
            table_config=other_item,
            target_name="t009b",
            provider=provider,
            annotations=TableAnnotation(),
            assertions=None,
            cluster_details=None,
            merged_labels={},
        )
    assert "Skipping NUMC primary key normalization for t009b.missing_len_numc" in caplog.text
    defaults_match = re.search(r"normalized_key_defaults:\s*(\{[\s\S]*?\})", other_js)
    assert defaults_match is not None
    assert json.loads(defaults_match.group(1)) == {"mandt": "", "rfha": ""}

    # Verify module-level fails closed when get_key_field_metadata returns None (stripped DD03L).
    caplog.clear()
    with caplog.at_level("WARNING"):
        fallback_js = _render_data_foundation_js(
            module_id="erp",
            table_config=other_item,
            columns=["mandt", "bdatj", "recordstamp", "operation_flag"],
            keys=["mandt", "bdatj"],
            column_types={"mandt": "STRING", "bdatj": "STRING"},
            annotations=TableAnnotation(),
            null_primary_key_handling="sap_initial_value",
            key_field_metadata=None,
        )
    assert "skipping module-level sap_initial_value normalization" in caplog.text
    assert "normalized_key_defaults: {}," in fallback_js
    fail_closed_sql = _generate_sap_cdc_script(
        {
            "target_ref": "`proj.cdc.t009b`",
            "source_ref": "`proj.raw.t009b`",
            "keys": ["mandt", "bdatj"],
            "columns": ["mandt", "bdatj", "recordstamp", "operation_flag"],
            "column_types": {"mandt": "STRING", "bdatj": "STRING"},
            "null_primary_key_handling": "sap_initial_value",
            "normalized_key_defaults": {},
            "is_cdc": True,
        }
    )
    assert "COALESCE(" not in fail_closed_sql
    assert "(T.`bdatj` = S.`bdatj` OR (T.`bdatj` IS NULL AND S.`bdatj` IS NULL))" in fail_closed_sql

    # Verify explicit per-table target.nullPrimaryKeyHandling keeps legacy '' fallback.
    caplog.clear()
    explicit_item = SapFoundationTableItem.model_validate(
        {
            "source": {"tableName": "glt0"},
            "target": {"tableName": "glt0", "nullPrimaryKeyHandling": "sap_initial_value"},
        }
    )
    with caplog.at_level("WARNING"):
        explicit_fallback_js = _render_data_foundation_js(
            module_id="erp",
            table_config=explicit_item,
            columns=["mandt", "rbusa", "recordstamp", "operation_flag"],
            keys=["mandt", "rbusa"],
            column_types={"mandt": "STRING", "rbusa": "STRING"},
            annotations=TableAnnotation(),
            null_primary_key_handling="preserve",
            key_field_metadata=None,
        )
    assert "applying explicit target.nullPrimaryKeyHandling empty-string fallback" in caplog.text
    assert "normalized_key_defaults" not in explicit_fallback_js

    # Verify unmapped source.keys override under DDIC mode skips fail-closed with warning.
    caplog.clear()
    with caplog.at_level("WARNING"):
        override_js = _render_data_foundation_js(
            module_id="erp",
            table_config=other_item,
            columns=["mandt", "zcustom_key", "recordstamp", "operation_flag"],
            keys=["mandt", "zcustom_key"],
            column_types={"mandt": "STRING", "zcustom_key": "STRING"},
            annotations=TableAnnotation(),
            null_primary_key_handling="sap_initial_value",
            key_field_metadata={"mandt": {"datatype": "CLNT", "length": 3}},
        )
    assert "Skipping primary key normalization for t009b.zcustom_key" in caplog.text
    override_match = re.search(r"normalized_key_defaults:\s*(\{[\s\S]*?\})", override_js)
    assert override_match is not None
    assert json.loads(override_match.group(1)) == {"mandt": ""}

    # Verify compiled SQL from NUMC-normalized script parses in SQLGlot and ZetaSQL.
    vbpa_sql = _generate_sap_cdc_script(
        {
            "target_ref": "`proj.cdc.vbpa`",
            "source_ref": "`proj.raw.vbpa`",
            "keys": ["mandt", "vbeln", "posnr", "parvw"],
            "columns": [
                "mandt",
                "vbeln",
                "posnr",
                "parvw",
                "kunnr",
                "recordstamp",
                "operation_flag",
            ],
            "column_types": {
                "mandt": "STRING",
                "vbeln": "STRING",
                "posnr": "STRING",
                "parvw": "STRING",
                "kunnr": "STRING",
            },
            "null_primary_key_handling": "sap_initial_value",
            "normalized_key_defaults": {
                "mandt": "",
                "vbeln": "",
                "posnr": "000000",
                "parvw": "",
            },
            "is_cdc": True,
        }
    )
    assert (
        "ON T.`mandt` = S.`mandt` AND T.`vbeln` = S.`vbeln` "
        "AND T.`posnr` = S.`posnr` AND T.`parvw` = S.`parvw`" in vbpa_sql
    )
    assert "COALESCE(`posnr`, '000000') AS `posnr`" in vbpa_sql
    assert "INFORMATION_SCHEMA.TABLE_OPTIONS" in vbpa_sql
    if importlib.util.find_spec("zetasql") is not None:
        from zetasql import api as _zapi  # type: ignore[import-untyped]
        from zetasql.types import LanguageOptions  # type: ignore[import-untyped]

        opts = LanguageOptions()
        opts.enable_maximum_language_features()
        if hasattr(opts, "enable_supports_all_statement_kinds"):
            opts.enable_supports_all_statement_kinds()
        assert _zapi.Parser.parse_script_static(vbpa_sql, opts) is not None
    stmt_pattern = re.compile(
        r"(?mi)^\s*((?:CREATE\s+(?:OR\s+REPLACE\s+)?TABLE|INSERT\s+INTO|MERGE)\b[\s\S]*?);"
    )
    for stmt in [m.group(1).strip() for m in stmt_pattern.finditer(vbpa_sql)]:
        parsed_stmt = sqlglot.parse_one(stmt, read="bigquery", error_level=sqlglot.ErrorLevel.RAISE)
        assert not isinstance(parsed_stmt, sqlglot.exp.Command)


def test_sap_cdc_sqlite_row_execution_and_downstream_gdatu_t009b_safety() -> None:
    """Executes SQLite row equivalents for sap_cdc initial/delta twins and gdatu/t009b casts."""
    import datetime as dt
    import sqlite3

    vbpa_sql = _generate_sap_cdc_script(
        {
            "target_ref": "`proj.cdc.vbpa`",
            "source_ref": "`proj.raw.vbpa`",
            "keys": ["mandt", "vbeln", "posnr", "parvw"],
            "columns": [
                "mandt",
                "vbeln",
                "posnr",
                "parvw",
                "kunnr",
                "recordstamp",
                "operation_flag",
            ],
            "column_types": {
                "mandt": "STRING",
                "vbeln": "STRING",
                "posnr": "STRING",
                "parvw": "STRING",
                "kunnr": "STRING",
            },
            "null_primary_key_handling": "sap_initial_value",
            "normalized_key_defaults": {
                "mandt": "",
                "vbeln": "",
                "posnr": "000000",
                "parvw": "",
            },
            "is_cdc": True,
        }
    )
    assert "COALESCE(`posnr`, '000000')" in vbpa_sql
    assert (
        "ON T.`mandt` = S.`mandt` AND T.`vbeln` = S.`vbeln` "
        "AND T.`posnr` = S.`posnr` AND T.`parvw` = S.`parvw`" in vbpa_sql
    )

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE raw_vbpa (
          mandt TEXT, vbeln TEXT, posnr TEXT, parvw TEXT,
          kunnr TEXT, recordstamp TEXT, operation_flag TEXT
        );
        INSERT INTO raw_vbpa VALUES
          ('100', '10', NULL, 'AG', 'K_OLD', '2026-01-01T00:00:00Z', 'I'),
          ('100', '10', '000000', 'AG', 'K_TWIN', '2026-01-02T00:00:00Z', 'U'),
          (NULL, NULL, NULL, NULL, 'K_NULL', '2026-01-01T00:00:00Z', 'I');
        """
    )
    conn.execute(
        """
        CREATE TABLE cdc_vbpa AS
        WITH ranked AS (
          SELECT
            COALESCE(mandt, '') AS mandt,
            COALESCE(vbeln, '') AS vbeln,
            COALESCE(posnr, '000000') AS posnr,
            COALESCE(parvw, '') AS parvw,
            kunnr, recordstamp, operation_flag,
            ROW_NUMBER() OVER (
              PARTITION BY COALESCE(mandt, ''), COALESCE(vbeln, ''),
                           COALESCE(posnr, '000000'), COALESCE(parvw, '')
              ORDER BY recordstamp DESC,
                       CASE WHEN operation_flag = 'D' THEN 'ZZ' ELSE operation_flag END DESC
            ) AS rn
          FROM raw_vbpa
        )
        SELECT mandt, vbeln, posnr, parvw, kunnr, recordstamp, operation_flag
        FROM ranked WHERE rn = 1 AND COALESCE(operation_flag, 'I') != 'D'
        """
    )
    initial_rows = [
        dict(r) for r in conn.execute("SELECT * FROM cdc_vbpa ORDER BY mandt, vbeln").fetchall()
    ]
    assert len(initial_rows) == 2
    assert initial_rows[0]["mandt"] == "" and initial_rows[0]["posnr"] == "000000"
    assert initial_rows[1]["kunnr"] == "K_TWIN" and initial_rows[1]["posnr"] == "000000"

    conn.executescript(
        """
        CREATE TABLE delta_vbpa AS
        WITH src AS (
          SELECT '100' AS mandt, '10' AS vbeln, NULL AS posnr, 'AG' AS parvw,
                 'K_DELTA' AS kunnr, '2026-01-03T00:00:00Z' AS recordstamp, 'U' AS operation_flag
          UNION ALL
          SELECT NULL, NULL, NULL, NULL, NULL, '2026-01-03T00:00:00Z', 'D'
        ),
        dedup AS (
          SELECT
            COALESCE(mandt, '') AS mandt,
            COALESCE(vbeln, '') AS vbeln,
            COALESCE(posnr, '000000') AS posnr,
            COALESCE(parvw, '') AS parvw,
            kunnr, recordstamp, operation_flag,
            ROW_NUMBER() OVER (
              PARTITION BY COALESCE(mandt, ''), COALESCE(vbeln, ''),
                           COALESCE(posnr, '000000'), COALESCE(parvw, '')
              ORDER BY recordstamp DESC,
                       CASE WHEN operation_flag = 'D' THEN 'ZZ' ELSE operation_flag END DESC
            ) AS rn
          FROM src
        )
        SELECT mandt, vbeln, posnr, parvw, kunnr, recordstamp, operation_flag
        FROM dedup WHERE rn = 1;

        DELETE FROM cdc_vbpa
        WHERE EXISTS (
          SELECT 1 FROM delta_vbpa s
          WHERE cdc_vbpa.mandt = s.mandt AND cdc_vbpa.vbeln = s.vbeln
            AND cdc_vbpa.posnr = s.posnr AND cdc_vbpa.parvw = s.parvw
            AND s.operation_flag = 'D'
        );
        UPDATE cdc_vbpa
        SET kunnr = (
              SELECT s.kunnr FROM delta_vbpa s
              WHERE cdc_vbpa.mandt = s.mandt AND cdc_vbpa.vbeln = s.vbeln
                AND cdc_vbpa.posnr = s.posnr AND cdc_vbpa.parvw = s.parvw
            ),
            recordstamp = (
              SELECT s.recordstamp FROM delta_vbpa s
              WHERE cdc_vbpa.mandt = s.mandt AND cdc_vbpa.vbeln = s.vbeln
                AND cdc_vbpa.posnr = s.posnr AND cdc_vbpa.parvw = s.parvw
            )
        WHERE EXISTS (
          SELECT 1 FROM delta_vbpa s
          WHERE cdc_vbpa.mandt = s.mandt AND cdc_vbpa.vbeln = s.vbeln
            AND cdc_vbpa.posnr = s.posnr AND cdc_vbpa.parvw = s.parvw
            AND s.operation_flag != 'D'
        );
        """
    )
    after_delta = [dict(r) for r in conn.execute("SELECT * FROM cdc_vbpa").fetchall()]
    assert len(after_delta) == 1
    assert after_delta[0]["kunnr"] == "K_DELTA"

    repo_root = pathlib.Path(__file__).parents[5]
    for rel_path in (
        "src/data_modules/cortex/sap/products/currency_conversion/definitions/exchange_rates.js",
        "src/data_modules/cortex_v6_compatibility/sap/products/master_data/definitions/currency_conversion.js",
        "src/data_modules/cortex_v6_compatibility/includes/cortex_v6_compatibility_currency.js",
        "src/data_modules/cortex_v6_compatibility/includes/cortex_v6_compatibility_receivables.js",
        "src/data_modules/cortex_v6_compatibility/sap/products/master_data/definitions/fiscal_date_dim.js",
    ):
        text = (repo_root / rel_path).read_text(encoding="utf-8")
        assert "SAFE_CAST" in text, rel_path
        assert "SAFE.PARSE_DATE" in text, rel_path
        if not rel_path.endswith("fiscal_date_dim.js"):
            assert "TRIM(CAST(" in text, rel_path

    def _safe_int(val: str | None) -> int | None:
        if val is None:
            return None
        s = val.strip()
        if not s:
            return None
        try:
            return int(s)
        except ValueError:
            return None

    def _safe_parse_yyyymmdd(val: str | None) -> str | None:
        if not val:
            return None
        try:
            return dt.datetime.strptime(val, "%Y%m%d").date().isoformat()
        except ValueError:
            return None

    def _safe_parse_iso_date(val: str | None) -> str | None:
        if not val:
            return None
        try:
            return dt.date.fromisoformat(val).isoformat()
        except ValueError:
            return None

    conn.create_function("SAFE_CAST_INT", 1, _safe_int)
    conn.create_function("SAFE_PARSE_YYYYMMDD", 1, _safe_parse_yyyymmdd)
    conn.create_function("SAFE_PARSE_ISO_DATE", 1, _safe_parse_iso_date)

    conn.executescript(
        """
        CREATE TABLE tcurr (gdatu TEXT);
        INSERT INTO tcurr VALUES (''), ('   '), ('00000000'), ('NULL'), ('79759884');
        CREATE TABLE t009b (bdatj TEXT, bumon TEXT, butag TEXT, reljr TEXT);
        INSERT INTO t009b VALUES
          ('', '', '', ''),
          ('0000', '00', '00', '+0'),
          ('2025', '02', '15', '-1');
        """
    )
    gdatu_rows = conn.execute(
        "SELECT gdatu, SAFE_PARSE_YYYYMMDD(CAST(99999999 - SAFE_CAST_INT(gdatu) AS TEXT)) AS dt "
        "FROM tcurr"
    ).fetchall()
    assert [r["dt"] for r in gdatu_rows] == [None, None, None, None, "2024-01-15"]

    t009b_rows = conn.execute(
        """
        SELECT
          (SAFE_CAST_INT(bdatj) + SAFE_CAST_INT(reljr)) AS fy,
          SAFE_PARSE_ISO_DATE(
            printf('%04d-%02d-%02d',
                   SAFE_CAST_INT(bdatj), SAFE_CAST_INT(bumon), SAFE_CAST_INT(butag))
          ) AS end_dt
        FROM t009b
        """
    ).fetchall()
    assert [(r["fy"], r["end_dt"]) for r in t009b_rows] == [
        (None, None),
        (0, None),
        (2024, "2025-02-15"),
    ]

    # Verify intermediate invalid gdatu is filtered before LEAD so windows never overlap.
    conn.executescript(
        """
        CREATE TABLE tcurr_win (gdatu TEXT, ukurs REAL);
        INSERT INTO tcurr_win VALUES ('79769898', 1.08), ('79759999', 1.09), ('79759798', 1.12);
        """
    )
    win_rows = conn.execute(
        """
        WITH parsed AS (
          SELECT
            SAFE_PARSE_YYYYMMDD(CAST(99999999 - SAFE_CAST_INT(gdatu) AS TEXT)) AS start_date,
            ukurs
          FROM tcurr_win
        )
        SELECT
          start_date,
          COALESCE(
            date(LEAD(start_date) OVER (ORDER BY start_date ASC), '-1 day'),
            '9999-12-31'
          ) AS end_date
        FROM parsed
        WHERE start_date IS NOT NULL
        ORDER BY start_date ASC
        """
    ).fetchall()
    assert [(r["start_date"], r["end_date"]) for r in win_rows] == [
        ("2023-01-01", "2024-01-31"),
        ("2024-02-01", "9999-12-31"),
    ]

    # Verify blank reljr coalesces to 0 and invalid 00/00/000 rows are dropped before MIN windows.
    conn.executescript(
        """
        CREATE TABLE t009b_win (bdatj TEXT, bumon TEXT, butag TEXT, poper TEXT, reljr TEXT);
        INSERT INTO t009b_win VALUES
          ('0000', '00', '00', '000', ''),
          ('', '01', '31', '001', '');
        """
    )
    fisc_rows = conn.execute(
        """
        WITH valid AS (
          SELECT
            COALESCE(NULLIF(TRIM(bdatj), ''), '0000') AS bdatj,
            bumon, butag, poper,
            COALESCE(SAFE_CAST_INT(reljr), 0) AS reljr
          FROM t009b_win
          WHERE SAFE_CAST_INT(bumon) BETWEEN 1 AND 12
            AND SAFE_CAST_INT(butag) BETWEEN 1 AND 31
            AND SAFE_CAST_INT(poper) > 0
        )
        SELECT bdatj, MIN(bumon) OVER () AS mb, 2025 + reljr AS fy
        FROM valid
        """
    ).fetchall()
    assert [(r["bdatj"], r["mb"], r["fy"]) for r in fisc_rows] == [("0000", "01", 2025)]

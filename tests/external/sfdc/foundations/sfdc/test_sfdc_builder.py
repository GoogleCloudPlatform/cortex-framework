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

"""Unit tests for SfdcFoundationBuilder."""

from __future__ import annotations

import pathlib
from types import MappingProxyType
from unittest import mock

import pydantic
import pytest
import yaml
from cortex.builders.sfdc_foundation_builder import (
    SfdcFoundationBuilder,
    _render_data_foundation_js,
)
from cortex.schemas.sfdc_schemas import SfdcFoundationTableConfig, SfdcFoundationTableSettings

from common.builders.assertion_resolver import BlockingAssertions
from common.builders.base import BuildContext
from common.errors import CortexConfigError
from common.schemas import annotation_schema
from common.schemas.config_schema import (
    DataFoundationModuleConfig,
    DatasetConfig,
    GlobalConfig,
)
from common.schemas.enums import ConfigModuleCategory, ModuleCategory
from common.schemas.manifest_schema import ManifestConfig
from common.schemas.workspace_schema import ResolvedFoundationModule
from common.services.config_validator import ConfigValidator
from common.services.workspace_resolver import WorkspaceResolver


def _make_sfdc_foundation_node_and_ctx(
    *,
    module_dir: pathlib.Path,
    output_dir: pathlib.Path,
    table_settings_file: pathlib.Path,
    external: bool = False,
    required_tables: set[str] | None = None,
    definitions_dir: str = "definitions/cortex/sfdc/foundations/sfdc_foundation",
) -> tuple[ResolvedFoundationModule, BuildContext, pathlib.Path]:
    raw = yaml.safe_load(table_settings_file.read_text(encoding="utf-8")) or []
    ts = SfdcFoundationTableSettings.model_validate(raw)
    manifest = ManifestConfig(
        category=ModuleCategory.FOUNDATION,
        builder="cortex.sfdc_foundation",
        dependencies={},
    )
    mod_cfg_dict: dict[str, object] = {
        "moduleId": "sfdc_foundation",
        "modulePath": "cortex.sfdc.foundations.sfdc",
        "dataSourceId": "sfdc_source",
        "external": external,
    }
    if not external:
        mod_cfg_dict["dataTargetId"] = "sfdc_target"
    mod_cfg = DataFoundationModuleConfig.model_validate(mod_cfg_dict)

    source_ds = DatasetConfig(
        id="sfdc_source",
        projectId="source-proj",
        datasetId="sfdc_raw",
    )
    target_ds = (
        None
        if external
        else DatasetConfig(
            id="sfdc_target",
            projectId="target-proj",
            datasetId="sfdc_foundation",
        )
    )
    resolved_mod = ResolvedFoundationModule(
        module_id="sfdc_foundation",
        module_path="cortex.sfdc.foundations.sfdc",
        namespace="cortex",
        enabled=True,
        category=ModuleCategory.FOUNDATION,
        manifest=manifest,
        module_dir=module_dir,
        namespace_root=module_dir.parent,
        definitions_dir=definitions_dir,
        builder_cls=SfdcFoundationBuilder,
        module_settings=None,
        table_settings=ts,
        table_settings_file=table_settings_file,
        domain_variants=MappingProxyType({}),
        resolved_dependencies=MappingProxyType({}),
        required_tables=frozenset(t.lower() for t in required_tables)
        if required_tables is not None
        else None,
        config=mod_cfg,
        source_dataset=source_ds,
        target_dataset=target_ds,
        external=external,
    )
    datasets = [{"id": "sfdc_source", "projectId": "source-proj", "datasetId": "sfdc_raw"}]
    if not external:
        datasets.append(
            {"id": "sfdc_target", "projectId": "target-proj", "datasetId": "sfdc_foundation"}
        )
    global_cfg = GlobalConfig.model_validate(
        {
            "buildEnvironment": {"buildProjectId": "build-proj"},
            "data": {
                "bigQueryLocation": "US",
                "datasets": datasets,
                "modules": {"foundation": [], "product": []},
            },
        }
    )
    ws = mock.MagicMock()
    ws.global_config = global_cfg
    ws.workspace_root = module_dir
    ctx = BuildContext(output_dir=output_dir, workspace=ws)
    mod_out_dir = ctx.module_output_dir(resolved_mod)
    return resolved_mod, ctx, mod_out_dir


@pytest.fixture
def mock_provider() -> mock.MagicMock:
    provider = mock.MagicMock()
    provider.get_schema_and_keys.return_value = (
        ["Id", "Name", "SystemModstamp", "IsDeleted"],
        ["Id"],
        {
            "Id": "STRING",
            "Name": "STRING",
            "SystemModstamp": "TIMESTAMP",
            "IsDeleted": "BOOLEAN",
        },
    )
    provider.get_watermark_column.return_value = "SystemModstamp"
    return provider


def test_build_external_mode_registers_sources_only(
    tmp_path: pathlib.Path,
    mock_provider: mock.MagicMock,
) -> None:
    """Verifies external mode registers sources but generates no JS files."""
    table_settings_file = tmp_path / "table_settings.yaml"
    settings = [
        {"source": {"tableName": "Account"}},
        {"source": {"tableName": "Contact"}},
    ]
    table_settings_file.write_text(yaml.dump(settings), encoding="utf-8")

    output_dir = tmp_path / "dist"
    output_dir.mkdir()
    node, ctx, mod_out_dir = _make_sfdc_foundation_node_and_ctx(
        module_dir=tmp_path,
        output_dir=output_dir,
        table_settings_file=table_settings_file,
        external=True,
    )

    SfdcFoundationBuilder().build(node, ctx, provider=mock_provider)

    assert len(ctx.sources) == 2
    tables = {s.table for s in ctx.sources}
    assert tables == {"Account", "Contact"}
    assert not mod_out_dir.exists() or list(mod_out_dir.glob("*.js")) == []
    mock_provider.get_schema_and_keys.assert_not_called()


def test_build_internal_mode_with_required_tables_filters_output(
    tmp_path: pathlib.Path,
    mock_provider: mock.MagicMock,
) -> None:
    """Verifies internal mode filters tables by required_tables."""
    table_settings_file = tmp_path / "table_settings.yaml"
    settings = [
        {"source": {"tableName": "Account"}},
        {"source": {"tableName": "Opportunity"}},
        {"source": {"tableName": "Contact"}},
    ]
    table_settings_file.write_text(yaml.dump(settings), encoding="utf-8")

    output_dir = tmp_path / "dist"
    output_dir.mkdir()
    node, ctx, mod_out_dir = _make_sfdc_foundation_node_and_ctx(
        module_dir=tmp_path,
        output_dir=output_dir,
        table_settings_file=table_settings_file,
        required_tables={"Opportunity"},
    )

    SfdcFoundationBuilder().build(node, ctx, provider=mock_provider)

    assert len(ctx.sources) == 1
    assert next(iter(ctx.sources)).table == "Opportunity"

    generated_files = list(mod_out_dir.glob("*.js"))
    assert len(generated_files) == 1
    assert generated_files[0].name == "opportunity.js"

    content = generated_files[0].read_text(encoding="utf-8")
    assert 'publish(\n  "opportunity"' in content
    assert "sfdc_cdc.getPublishConfig" in content
    assert "sfdc_cdc.generateFoundationQuery" in content


def test_build_with_deploy_always_included_in_filter(
    tmp_path: pathlib.Path,
    mock_provider: mock.MagicMock,
) -> None:
    """Verifies deployAlways tables are included regardless of required_tables filter."""
    table_settings_file = tmp_path / "table_settings.yaml"
    settings = [
        {"source": {"tableName": "Account"}, "deployAlways": True},
        {"source": {"tableName": "Opportunity"}},
        {"source": {"tableName": "Contact"}},
    ]
    table_settings_file.write_text(yaml.dump(settings), encoding="utf-8")

    output_dir = tmp_path / "dist"
    output_dir.mkdir()
    node, ctx, mod_out_dir = _make_sfdc_foundation_node_and_ctx(
        module_dir=tmp_path,
        output_dir=output_dir,
        table_settings_file=table_settings_file,
        required_tables={"Contact"},
    )

    SfdcFoundationBuilder().build(node, ctx, provider=mock_provider)

    assert len(ctx.sources) == 2
    tables = {s.table for s in ctx.sources}
    assert tables == {"Account", "Contact"}

    file_names = {f.name for f in mod_out_dir.glob("*.js")}
    assert file_names == {"account.js", "contact.js"}


def test_build_all_tables_when_no_required_tables_filter(
    tmp_path: pathlib.Path,
    mock_provider: mock.MagicMock,
) -> None:
    """Verifies all configured tables are built when required_tables is None."""
    table_settings_file = tmp_path / "table_settings.yaml"
    settings = [
        {"source": {"tableName": "Account"}},
        {"source": {"tableName": "Lead"}},
    ]
    table_settings_file.write_text(yaml.dump(settings), encoding="utf-8")

    output_dir = tmp_path / "dist"
    output_dir.mkdir()
    node, ctx, mod_out_dir = _make_sfdc_foundation_node_and_ctx(
        module_dir=tmp_path,
        output_dir=output_dir,
        table_settings_file=table_settings_file,
    )

    SfdcFoundationBuilder().build(node, ctx, provider=mock_provider)

    assert len(ctx.sources) == 2
    file_names = {f.name for f in mod_out_dir.glob("*.js")}
    assert file_names == {"account.js", "lead.js"}


def test_build_handles_non_cdc_tables(tmp_path: pathlib.Path) -> None:
    """Verifies non-CDC static reference tables pass isCdc: false and watermark null."""
    table_settings_file = tmp_path / "table_settings.yaml"
    settings = [
        {"source": {"tableName": "Organization", "isCdc": False}},
    ]
    table_settings_file.write_text(yaml.dump(settings), encoding="utf-8")

    output_dir = tmp_path / "dist"
    output_dir.mkdir()
    node, ctx, mod_out_dir = _make_sfdc_foundation_node_and_ctx(
        module_dir=tmp_path,
        output_dir=output_dir,
        table_settings_file=table_settings_file,
    )

    provider = mock.MagicMock()
    provider.get_schema_and_keys.return_value = (
        ["Id", "Name", "PrimaryContact"],
        ["Id"],
        {"Id": "STRING", "Name": "STRING", "PrimaryContact": "STRING"},
    )
    provider.get_watermark_column.return_value = None

    SfdcFoundationBuilder().build(node, ctx, provider=provider)

    file = mod_out_dir / "organization.js"
    assert file.exists()
    content = file.read_text(encoding="utf-8")
    assert "isCdc: false" in content
    assert "watermarkColumn: null" in content
    provider.get_watermark_column.assert_not_called()


def test_workspace_resolver_records_error_on_invalid_yaml(tmp_path: pathlib.Path) -> None:
    """Verifies invalid YAML syntax in tableSettings is recorded in resolution_errors."""
    table_settings_file = tmp_path / "table_settings.yaml"
    table_settings_file.write_text("invalid: yaml: : :", encoding="utf-8")

    cfg = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "datasets": [
                    {"id": "sfdc_source", "projectId": "source-proj", "datasetId": "sfdc_raw"},
                    {
                        "id": "sfdc_target",
                        "projectId": "target-proj",
                        "datasetId": "sfdc_foundation",
                    },
                ],
                "modules": {
                    "foundation": [
                        {
                            "moduleId": "sfdc_foundation",
                            "modulePath": "cortex.sfdc.foundations.sfdc",
                            "dataSourceId": "sfdc_source",
                            "dataTargetId": "sfdc_target",
                            "tableSettings": str(table_settings_file),
                        }
                    ],
                    "product": [],
                },
            }
        }
    )
    ws = WorkspaceResolver.resolve(cfg, config_dir=tmp_path)
    assert any("invalid YAML syntax" in err for err in ws.resolution_errors)


def test_sfdc_foundation_table_settings_rejects_invalid_schema() -> None:
    """Verifies invalid schema format raises ValidationError on SfdcFoundationTableSettings."""
    with pytest.raises(pydantic.ValidationError):
        SfdcFoundationTableSettings.model_validate([{"source": "not_a_dictionary"}])


def test_config_validator_reports_missing_source_dataset(tmp_path: pathlib.Path) -> None:
    """Verifies ConfigValidator reports missing dataSourceId dataset."""
    cfg = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "datasets": [
                    {
                        "id": "sfdc_target",
                        "projectId": "target-proj",
                        "datasetId": "sfdc_foundation",
                    }
                ],
                "modules": {
                    "foundation": [
                        {
                            "moduleId": "sfdc_foundation",
                            "modulePath": "cortex.sfdc.foundations.sfdc",
                            "dataSourceId": "sfdc_source",
                            "dataTargetId": "sfdc_target",
                        }
                    ],
                    "product": [],
                },
            }
        }
    )
    ws = WorkspaceResolver.resolve(cfg, config_dir=tmp_path)
    errors = ConfigValidator.validate(ws)
    assert any("sfdc_source" in err for err in errors)


def test_render_data_foundation_js_with_partitioning_clustering_and_labels() -> None:
    """Verifies partitioning, clustering, and labels are correctly serialized into JS."""
    table_config = SfdcFoundationTableConfig.model_validate(
        {
            "source": {"tableName": "Opportunity"},
            "target": {
                "tableName": "opportunity",
                "partitionDetails": {
                    "column": "CloseDate",
                    "timeGrain": "MONTH",
                    "partitionType": "time",
                },
                "clusterDetails": {"columns": ["AccountId", "Id"]},
                "bigQueryLabels": [{"key": "env", "value": "prod"}],
            },
        }
    )
    annotations = annotation_schema.TableAnnotation(description="Sales opportunity table")
    manifest = ManifestConfig(category=ModuleCategory.FOUNDATION)

    js = _render_data_foundation_js(
        module_id="sfdc_foundation",
        table_config=table_config,
        columns=["Id", "AccountId", "CloseDate", "Amount"],
        keys=["Id"],
        column_types={
            "Id": "STRING",
            "AccountId": "STRING",
            "CloseDate": "DATE",
            "Amount": "FLOAT64",
        },
        annotations=annotations,
        manifest=manifest,
        namespaced_type="cortex.sfdc.foundations.sfdc",
        watermark_column="SystemModstamp",
    )

    assert 'publish(\n  "opportunity"' in js
    assert 'description: "Sales opportunity table"' in js
    assert '"partitionType": "time"' in js
    assert '"dataType": "DATE"' in js
    assert "cluster: {" in js
    assert '"AccountId"' in js
    assert '"Id"' in js
    assert '"env": "prod"' in js
    assert 'module_id": "sfdc_foundation"' in js


def test_render_data_foundation_js_rejects_a_cluster_column_bigquery_cannot_cluster_by() -> None:
    table_config = SfdcFoundationTableConfig.model_validate(
        {
            "source": {"tableName": "Opportunity"},
            "target": {"tableName": "opportunity", "clusterDetails": {"columns": ["Amount"]}},
        }
    )

    with pytest.raises(
        CortexConfigError, match=r"Cluster column 'Amount' \(FLOAT64\) of table 'opportunity'"
    ):
        _render_data_foundation_js(
            module_id="sfdc_foundation",
            table_config=table_config,
            columns=["Id", "Amount"],
            keys=["Id"],
            column_types={"Id": "STRING", "Amount": "FLOAT64"},
            annotations=annotation_schema.TableAnnotation(),
            # As the builder passes them: already serialized from the table settings.
            cluster_details={"columns": ["Amount"]},
        )


def test_render_data_foundation_js_validates_partition_settings_against_the_column_type(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Partition settings the column's type rejects fail the build; a missing column warns."""
    table_config = SfdcFoundationTableConfig.model_validate(
        {
            "source": {"tableName": "Opportunity"},
            "target": {
                "tableName": "opportunity",
                "partitionDetails": {
                    "column": "CloseDate",
                    "timeGrain": "HOUR",
                    "partitionType": "time",
                    "dataType": "TIMESTAMP",
                },
            },
        }
    )

    def render(column_types: dict[str, str]) -> str:
        return _render_data_foundation_js(
            module_id="sfdc_foundation",
            table_config=table_config,
            columns=list(column_types),
            keys=["Id"],
            column_types=column_types,
            annotations=annotation_schema.TableAnnotation(),
            watermark_column="SystemModstamp",
        )

    # HOUR suits a TIMESTAMP column (the BigQuery API's type names are used as they come).
    assert '"dataType": "TIMESTAMP"' in render({"Id": "STRING", "CloseDate": "TIMESTAMP"})

    with pytest.raises(CortexConfigError) as exc_info:
        render({"Id": "STRING", "CloseDate": "DATE"})
    assert exc_info.value.message == (
        "Partition column 'CloseDate' (DATE) of table 'opportunity' cannot be partitioned by "
        "'timeGrain' 'HOUR'."
    )
    with pytest.raises(CortexConfigError, match=r"'CloseDate' \(STRING\) of table 'opportunity'"):
        render({"Id": "STRING", "CloseDate": "STRING"})

    with caplog.at_level("WARNING"):
        js = render({"Id": "STRING"})
    assert '"dataType": "TIMESTAMP"' in js
    assert "Partition column 'CloseDate' defined for target 'opportunity'" in caplog.text


def test_render_data_foundation_js_escapes_injection_payloads() -> None:
    """Verifies module_id, target_name, and base_table cannot execute code injection."""
    table_config = SfdcFoundationTableConfig.model_validate(
        {
            "source": {"tableName": 'Account"; console.log("pwned"); //'},
            "target": {"tableName": 'account"; console.log("pwned"); //'},
        }
    )
    annotations = annotation_schema.TableAnnotation()

    payload_module_id = 'sfdc"; console.log("module_rce"); //'
    js = _render_data_foundation_js(
        module_id=payload_module_id,
        table_config=table_config,
        columns=["Id", "Name"],
        keys=["Id"],
        column_types={"Id": "STRING", "Name": "STRING"},
        annotations=annotations,
    )

    assert 'sfdc\\"; console.log(\\"module_rce\\"); //' in js
    assert 'console.log("module_rce"); //' not in js


def test_build_raises_error_when_cdc_has_no_watermark_column(
    tmp_path: pathlib.Path,
    mock_provider: mock.MagicMock,
) -> None:
    """Verifies build raises CortexConfigError when CDC table has no watermark column."""
    mock_provider.get_watermark_column.return_value = None
    table_settings_file = tmp_path / "table_settings.yaml"
    settings = [{"source": {"tableName": "CustomObject", "isCdc": True}}]
    table_settings_file.write_text(yaml.dump(settings), encoding="utf-8")

    output_dir = tmp_path / "dist"
    output_dir.mkdir()
    node, ctx, _ = _make_sfdc_foundation_node_and_ctx(
        module_dir=tmp_path,
        output_dir=output_dir,
        table_settings_file=table_settings_file,
    )

    with pytest.raises(CortexConfigError) as exc_info:
        SfdcFoundationBuilder().build(node, ctx, provider=mock_provider)

    assert "no valid watermark column was found" in str(exc_info.value)


def test_build_preserves_is_deleted_without_postops(
    tmp_path: pathlib.Path,
    mock_provider: mock.MagicMock,
) -> None:
    """Verifies build preserves IsDeleted in-place without removeIsDeleted or postOps."""
    table_settings_file = tmp_path / "table_settings.yaml"
    settings = [{"source": {"tableName": "Account", "isCdc": True}}]
    table_settings_file.write_text(yaml.dump(settings), encoding="utf-8")

    output_dir = tmp_path / "dist"
    output_dir.mkdir()
    node, ctx, mod_out_dir = _make_sfdc_foundation_node_and_ctx(
        module_dir=tmp_path,
        output_dir=output_dir,
        table_settings_file=table_settings_file,
    )

    SfdcFoundationBuilder().build(node, ctx, provider=mock_provider)

    account_js = (mod_out_dir / "account.js").read_text(encoding="utf-8")
    assert '"IsDeleted"' in account_js
    assert "removeIsDeleted" not in account_js
    assert ".postOps" not in account_js
    assert "generatePostOps" not in account_js


def test_build_initializes_metadata_provider_via_bq_manager(tmp_path: pathlib.Path) -> None:
    """Verifies that when provider is None, builder obtains client via BigQueryManager."""
    table_settings_file = tmp_path / "table_settings.yaml"
    settings = [{"source": {"tableName": "Account", "isCdc": True}}]
    table_settings_file.write_text(yaml.dump(settings), encoding="utf-8")

    output_dir = tmp_path / "dist"
    output_dir.mkdir()
    node, ctx, mod_out_dir = _make_sfdc_foundation_node_and_ctx(
        module_dir=tmp_path,
        output_dir=output_dir,
        table_settings_file=table_settings_file,
    )

    mock_bq_manager = mock.MagicMock()
    mock_bq_client = mock.MagicMock()
    mock_bq_manager.get_client.return_value = mock_bq_client

    with mock.patch(
        "cortex.metadata.sfdc_metadata_provider.SfdcMetadataProvider"
    ) as mock_provider_cls:
        mock_provider_instance = mock.MagicMock()
        mock_provider_instance.get_schema_and_keys.return_value = (
            ["Id", "Name", "SystemModstamp"],
            ["Id"],
            {"Id": "STRING", "Name": "STRING", "SystemModstamp": "TIMESTAMP"},
        )
        mock_provider_instance.get_watermark_column.return_value = "SystemModstamp"
        mock_provider_cls.return_value = mock_provider_instance

        SfdcFoundationBuilder().build(
            node,
            ctx,
            provider=None,
            bq_manager=mock_bq_manager,
        )

        mock_bq_manager.get_client.assert_called_once_with("build-proj")
        mock_provider_cls.assert_called_once_with(
            "source-proj",
            "sfdc_raw",
            tables=["Account"],
            client=mock_bq_client,
            bq_manager=mock_bq_manager,
        )
        mock_provider_instance.fetch.assert_called_once()
        assert (mod_out_dir / "account.js").exists()


def test_build_creates_default_bq_manager_when_unspecified(tmp_path: pathlib.Path) -> None:
    """Verifies that when bq_manager is None, builder instantiates BigQueryManager."""
    table_settings_file = tmp_path / "table_settings.yaml"
    settings = [{"source": {"tableName": "Account", "isCdc": True}}]
    table_settings_file.write_text(yaml.dump(settings), encoding="utf-8")

    output_dir = tmp_path / "dist"
    output_dir.mkdir()
    node, ctx, mod_out_dir = _make_sfdc_foundation_node_and_ctx(
        module_dir=tmp_path,
        output_dir=output_dir,
        table_settings_file=table_settings_file,
    )

    with (
        mock.patch("common.clients.bq.bigquery.BigQueryManager") as mock_bq_mgr_cls,
        mock.patch(
            "cortex.metadata.sfdc_metadata_provider.SfdcMetadataProvider"
        ) as mock_provider_cls,
    ):
        mock_bq_mgr_instance = mock.MagicMock()
        mock_bq_mgr_cls.return_value = mock_bq_mgr_instance
        mock_bq_client = mock.MagicMock()
        mock_bq_mgr_instance.get_client.return_value = mock_bq_client

        mock_provider_instance = mock.MagicMock()
        mock_provider_instance.get_schema_and_keys.return_value = (
            ["Id", "Name", "SystemModstamp"],
            ["Id"],
            {"Id": "STRING", "Name": "STRING", "SystemModstamp": "TIMESTAMP"},
        )
        mock_provider_instance.get_watermark_column.return_value = "SystemModstamp"
        mock_provider_cls.return_value = mock_provider_instance

        SfdcFoundationBuilder().build(node, ctx, provider=None)

        mock_bq_mgr_cls.assert_called_once()
        mock_bq_mgr_instance.get_client.assert_called_once_with("build-proj")
        mock_provider_cls.assert_called_once_with(
            "source-proj",
            "sfdc_raw",
            tables=["Account"],
            client=mock_bq_client,
            bq_manager=mock_bq_mgr_instance,
        )
        mock_provider_instance.fetch.assert_called_once()
        assert (mod_out_dir / "account.js").exists()


def test_render_data_foundation_js_with_assertions() -> None:
    """Verifies that assertion_helper is imported and called when assertions are present."""
    table_config = SfdcFoundationTableConfig.model_validate(
        {
            "source": {"tableName": "Account"},
            "target": {"tableName": "account"},
        }
    )
    annotations = annotation_schema.TableAnnotation(description="Account foundation table")
    assertions = {
        "enabled": True,
        "standardRules": [
            {
                "ruleType": "non_null",
                "columns": ["Id"],
                "blocking": True,
            }
        ],
        "customRules": [
            {
                "name": "check_account_active",
                "sqlExpression": "SELECT * FROM ${self()} WHERE IsDeleted IS NULL",
                "blocking": False,
            }
        ],
    }

    js = _render_data_foundation_js(
        module_id="sfdc_foundation",
        table_config=table_config,
        columns=["Id", "Name"],
        keys=["Id"],
        column_types={"Id": "STRING", "Name": "STRING"},
        annotations=annotations,
        assertions=assertions,
    )

    assert 'const assertion_helper = require("includes/assertion_helper.js");' in js
    assert "assertion_helper.createTableAssertions(" in js
    assert 'tableName: "account"' in js
    assert 'config.foundation["sfdc_foundation"],' in js
    assert '"ruleType": "non_null"' in js
    assert '"columns"' in js
    assert '"Id"' in js
    assert '"name": "check_account_active"' in js
    assert '"sqlExpression": "SELECT * FROM ${self()} WHERE IsDeleted IS NULL"' in js

    disabled_js = _render_data_foundation_js(
        module_id="sfdc_foundation",
        table_config=table_config,
        columns=["Id", "Name"],
        keys=["Id"],
        column_types={"Id": "STRING", "Name": "STRING"},
        annotations=annotations,
        assertions={"enabled": False},
    )
    assert "assertion_helper" not in disabled_js


def test_build_sfdc_foundation_with_assertions(
    tmp_path: pathlib.Path,
    mock_provider: mock.MagicMock,
) -> None:
    """Verifies build resolves template assertions and renders them in generated JS."""
    templates_dir = tmp_path / "assertions" / "templates"
    templates_dir.mkdir(parents=True)
    template_file = templates_dir / "check_name.sql"
    template_file.write_text(
        "SELECT * FROM ${self()} WHERE Name = '${forbidden_name}'",
        encoding="utf-8",
    )

    table_settings_file = tmp_path / "table_settings.yaml"
    settings = [
        {
            "source": {"tableName": "Account", "isCdc": True},
            "target": {
                "tableName": "account",
                "assertions": {
                    "enabled": True,
                    "standardRules": [
                        {
                            "ruleType": "unique_key",
                            "columns": ["Id"],
                            "blocking": True,
                        }
                    ],
                    "customRules": [
                        {
                            "name": "no_forbidden_name",
                            "templateFile": "assertions/templates/check_name.sql",
                            "params": {"forbidden_name": "TEST_ENTRY"},
                            "blocking": False,
                        }
                    ],
                },
            },
        }
    ]
    table_settings_file.write_text(yaml.dump(settings), encoding="utf-8")

    output_dir = tmp_path / "dist"
    output_dir.mkdir()
    node, ctx, mod_out_dir = _make_sfdc_foundation_node_and_ctx(
        module_dir=tmp_path,
        output_dir=output_dir,
        table_settings_file=table_settings_file,
    )

    SfdcFoundationBuilder().build(node, ctx, provider=mock_provider)

    account_js = (mod_out_dir / "account.js").read_text(encoding="utf-8")
    assert 'const assertion_helper = require("includes/assertion_helper.js");' in account_js
    assert "assertion_helper.createTableAssertions(" in account_js
    assert '"ruleType": "unique_key"' in account_js
    assert '"name": "no_forbidden_name"' in account_js
    assert "SELECT * FROM ${self()} WHERE Name =" in account_js
    assert "TEST_ENTRY" in account_js

    assert ctx.blocking_assertions == [
        BlockingAssertions(
            ConfigModuleCategory.FOUNDATION,
            "sfdc_foundation",
            "account",
            ("sfdc_foundation_account_assert_unique_key_Id",),
        )
    ]


def test_build_sfdc_foundation_retains_parent_table_during_required_tables_pruning(
    tmp_path: pathlib.Path,
    mock_provider: mock.MagicMock,
) -> None:
    """Verifies SfdcFoundationBuilder retains assertion parentTable targets during pruning."""
    table_settings_file = tmp_path / "table_settings.yaml"
    settings = [
        {"source": {"tableName": "Lead", "isCdc": True}, "target": {"tableName": "lead"}},
        {"source": {"tableName": "Account", "isCdc": True}, "target": {"tableName": "account"}},
        {
            "source": {"tableName": "Contact", "isCdc": True},
            "target": {
                "tableName": "contact",
                "assertions": {
                    "enabled": True,
                    "standardRules": [
                        {
                            "ruleType": "foreign_key",
                            "columns": ["AccountId"],
                            "parentTable": "account",
                            "parentColumns": ["Id"],
                        }
                    ],
                },
            },
        },
    ]
    table_settings_file.write_text(yaml.dump(settings), encoding="utf-8")

    output_dir = tmp_path / "dist"
    output_dir.mkdir()
    node, ctx, mod_out_dir = _make_sfdc_foundation_node_and_ctx(
        module_dir=tmp_path,
        output_dir=output_dir,
        table_settings_file=table_settings_file,
        required_tables={"contact"},
    )

    SfdcFoundationBuilder().build(node, ctx, provider=mock_provider)

    assert (mod_out_dir / "contact.js").exists()
    assert (mod_out_dir / "account.js").exists()
    assert not (mod_out_dir / "lead.js").exists()


def test_sfdc_foundation_builder_emits_and_validates_partition_pruning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """SfdcFoundationBuilder compiles target.partitionPruning and forwards lookbackMinutes."""
    cdc_item = SfdcFoundationTableConfig.model_validate(
        {
            "source": {"tableName": "Opportunity", "isCdc": True},
            "target": {
                "tableName": "opportunity",
                "partitionDetails": {
                    "column": "CloseDate",
                    "partitionType": "time",
                    "dataType": "DATE",
                },
                "partitionPruning": {"lookbackDays": 365},
                "lookbackMinutes": 60,
            },
        }
    )
    with caplog.at_level("WARNING"):
        js_content = _render_data_foundation_js(
            module_id="sfdc_foundation",
            table_config=cdc_item,
            columns=["Id", "CloseDate", "SystemModstamp"],
            keys=["Id"],
            column_types={"Id": "STRING", "CloseDate": "DATE", "SystemModstamp": "TIMESTAMP"},
            annotations=annotation_schema.TableAnnotation(),
            watermark_column="SystemModstamp",
        )
    assert (
        "updatePartitionFilter: \"`CloseDate` >= DATE_SUB(CURRENT_DATE('UTC'), INTERVAL 365 DAY)\","
        in js_content
    )
    assert js_content.count("lookbackMinutes: 60,") == 2
    assert "enables opt-in 'target.partitionPruning'" in caplog.text
    assert "steady-state 'lookbackMinutes' (60 minutes)" in caplog.text
    assert "default to timeZone='UTC'" in caplog.text
    assert "cortex_partition_filter_mode=disabled" in caplog.text
    assert "cortex_watermark_override=2025-01-01T00:00:00Z" in caplog.text
    assert "cortex_lookback_minutes" in caplog.text

    # Omitted lookbackMinutes interpolates SFDC's 10-minute default.
    caplog.clear()
    default_lb_item = SfdcFoundationTableConfig.model_validate(
        {
            "source": {"tableName": "Opportunity", "isCdc": True},
            "target": {
                "tableName": "opportunity",
                "partitionDetails": {
                    "column": "CloseDate",
                    "partitionType": "time",
                    "dataType": "DATE",
                },
                "partitionPruning": {"lookbackDays": 365},
            },
        }
    )
    with caplog.at_level("WARNING"):
        _render_data_foundation_js(
            module_id="sfdc_foundation",
            table_config=default_lb_item,
            columns=["Id", "CloseDate", "SystemModstamp"],
            keys=["Id"],
            column_types={"Id": "STRING", "CloseDate": "DATE", "SystemModstamp": "TIMESTAMP"},
            annotations=annotation_schema.TableAnnotation(),
            watermark_column="SystemModstamp",
        )
    assert "steady-state 'lookbackMinutes' (10 minutes)" in caplog.text

    # Rolling window <= lookbackMinutes fails closed in builder even if mutated post-validation.
    narrow_item = cdc_item.model_copy(
        update={
            "target": cdc_item.target.model_copy(
                update={
                    "partition_pruning": cdc_item.target.partition_pruning.model_copy(  # type: ignore[union-attr]
                        update={"lookback_days": 1}
                    ),
                    "lookback_minutes": 1440,
                }
            )
        }
    )
    with pytest.raises(CortexConfigError, match="must strictly exceed"):
        _render_data_foundation_js(
            module_id="sfdc_foundation",
            table_config=narrow_item,
            columns=["Id", "CloseDate", "SystemModstamp"],
            keys=["Id"],
            column_types={"Id": "STRING", "CloseDate": "DATE", "SystemModstamp": "TIMESTAMP"},
            annotations=annotation_schema.TableAnnotation(),
            watermark_column="SystemModstamp",
        )

    non_cdc_item = cdc_item.model_copy(
        update={"source": cdc_item.source.model_copy(update={"is_cdc": False})}
    )
    with pytest.raises(CortexConfigError, match="isCdc"):
        _render_data_foundation_js(
            module_id="sfdc_foundation",
            table_config=non_cdc_item,
            columns=["Id", "CloseDate"],
            keys=["Id"],
            column_types={"Id": "STRING", "CloseDate": "DATE"},
            annotations=annotation_schema.TableAnnotation(),
        )

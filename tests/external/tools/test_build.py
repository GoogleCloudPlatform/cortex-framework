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

"""Unit and integration tests for tools/build.py and DataformWorkspaceBuilder."""

from __future__ import annotations

import json
import logging
import pathlib
from typing import Any
from unittest import mock

import pytest
import yaml

from common.builders.base import BuildContext, Source
from common.errors import CortexBuildError, CortexConfigError, CortexGcpError
from common.schemas.config_schema import GlobalConfig
from common.schemas.enums import ConfigModuleCategory
from common.schemas.workspace_schema import ResolvedFoundationModule, ResolvedWorkspace
from common.services.catalog_service import CatalogService
from common.services.config_loader import ConfigLoader
from common.services.dataform_workspace_builder import (
    DataformWorkspaceBuilder,
    dict_to_js_with_vars,
)
from common.services.module_catalog import ModuleCatalog
from common.services.namespace_import import LocalNamespaceFinder
from common.services.workspace_resolver import WorkspaceResolver
from tools.build import main


@pytest.fixture(autouse=True)
def _restore_mounts():
    import sys

    LocalNamespaceFinder.reconcile(())
    for k in [m for m in sys.modules if m == "custom_ns" or m.startswith("custom_ns.")]:
        sys.modules.pop(k, None)
    yield
    for k in [m for m in sys.modules if m == "custom_ns" or m.startswith("custom_ns.")]:
        sys.modules.pop(k, None)
    LocalNamespaceFinder.reconcile(())


def _write_yaml(path: pathlib.Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def _write_custom_ns_foundation_builders(ns_root: pathlib.Path) -> None:
    builders_file = ns_root / "builders" / "custom_foundations.py"
    builders_file.parent.mkdir(parents=True, exist_ok=True)
    builders_file.write_text(
        "from cortex.builders.sap_foundation_builder import SapDataFoundationBuilder\n"
        "from cortex.builders.sfdc_foundation_builder import SfdcFoundationBuilder\n"
        "class CustomSapFoundationBuilder(SapDataFoundationBuilder):\n"
        "    plugin_id = 'sap_foundation'\n"
        "class CustomSfdcFoundationBuilder(SfdcFoundationBuilder):\n"
        "    plugin_id = 'sfdc_foundation'\n",
        encoding="utf-8",
    )


def _resolve_empty_workspace(tmp_path: pathlib.Path, **data_overrides: Any) -> ResolvedWorkspace:
    data: dict[str, Any] = {
        "bigQueryLocation": "US",
        "datasets": [],
        "modules": {"foundation": [], "product": []},
    }
    data.update(data_overrides)
    cfg = GlobalConfig.model_validate({"data": data}, context={"config_dir": tmp_path})
    return WorkspaceResolver.resolve(cfg, config_dir=tmp_path)


@pytest.fixture
def mock_config_content() -> dict[str, Any]:
    return {
        "data": {
            "bigQueryLocation": "US",
            "datasets": [
                {"id": "source_1", "projectId": "source_project", "datasetId": "source_dataset"},
                {"id": "target_1", "projectId": "target_project", "datasetId": "target_dataset"},
                {"id": "target_2", "projectId": "target_project", "datasetId": "target_dataset_2"},
            ],
            "modules": {
                "foundation": [
                    {
                        "enabled": True,
                        "modulePath": "cortex.sap.foundations.sap",
                        "moduleId": "test_foundation",
                        "dataSourceId": "source_1",
                        "dataTargetId": "target_1",
                        "moduleSettings": {"sapVersion": "s4", "mandt": "100"},
                    }
                ],
                "product": [
                    {
                        "enabled": True,
                        "modulePath": "cortex.sap.products.general_ledger_accounts",
                        "moduleId": "test_product",
                        "dependencyBindings": {"sapModule": "test_foundation"},
                        "dataTargetId": "target_2",
                    }
                ],
            },
        }
    }


def test_dataform_builder_initialization(
    tmp_path: pathlib.Path,
    mock_config_content: dict[str, Any],
) -> None:
    global_config = GlobalConfig.model_validate(mock_config_content)
    workspace = WorkspaceResolver.resolve(global_config, config_dir=tmp_path)
    output_dir = tmp_path / "test_output"
    assertions_path = tmp_path / "assertions.sqlx"

    builder = DataformWorkspaceBuilder(
        workspace=workspace,
        output_dir=output_dir,
        assertions_path=assertions_path,
    )

    assert builder.workspace is workspace
    assert builder.output_dir == output_dir
    assert builder.assertions_path == assertions_path


@mock.patch("common.services.dataform_workspace_builder.google.auth.default")
def test_build_success(
    mock_google_auth_default: mock.MagicMock,
    tmp_path: pathlib.Path,
    mock_config_content: dict[str, Any],
) -> None:
    mock_google_auth_default.return_value = (None, "mock_project_id")
    global_config = GlobalConfig.model_validate(mock_config_content)
    workspace = WorkspaceResolver.resolve(global_config, config_dir=tmp_path)

    output_dir = tmp_path / "output"
    builder = DataformWorkspaceBuilder(workspace=workspace, output_dir=output_dir)

    with (
        mock.patch.object(ResolvedFoundationModule, "execute_build") as mock_fnd_exec,
        mock.patch(
            "common.schemas.workspace_schema.ResolvedProductModule.execute_build"
        ) as mock_prod_exec,
    ):
        result = builder.build()

    assert result is True
    mock_fnd_exec.assert_called_once()
    mock_prod_exec.assert_called_once()
    mock_google_auth_default.assert_called_once()
    assert (output_dir / "workflow_settings.yaml").exists()
    assert (output_dir / "includes" / "config.js").exists()
    assert (output_dir / "build_info.yaml").exists()


_DATAFORM_DEPLOYMENT: dict[str, Any] = {
    "targets": [
        {
            "type": "dataform",
            "enabled": True,
            "targetSettings": {
                "repositoryProjectId": "test-project",
                "repositoryRegion": "us-central1",
                "repositoryName": "repo",
                "workspaceName": "ws",
            },
        }
    ]
}

_GIT_DEPLOYMENT: dict[str, Any] = {
    "targets": [
        {
            "type": "git",
            "enabled": True,
            "targetSettings": {"repositoryUrl": "https://example.com/repo.git"},
        }
    ]
}


@mock.patch("tools.build.ConfigLoader")
@mock.patch("tools.build.GcpEnvironmentChecker")
@mock.patch("tools.build.DataformWorkspaceBuilder.build")
def test_main_success(
    mock_build: mock.MagicMock,
    mock_checker: mock.MagicMock,
    mock_loader: mock.MagicMock,
    tmp_path: pathlib.Path,
    mock_config_content: dict[str, Any],
) -> None:
    cfg_file = tmp_path / "config.yaml"
    _write_yaml(cfg_file, mock_config_content)
    ws = WorkspaceResolver.resolve(
        GlobalConfig.model_validate(mock_config_content),
        config_dir=tmp_path,
    )
    mock_build.return_value = True
    mock_loader.load_and_resolve.return_value = (ws, [])
    mock_checker.return_value.validate_build_inputs.return_value = True

    main(["--config", str(cfg_file), "--output-dir", str(tmp_path / "dist")])

    mock_build.assert_called_once()
    mock_checker.assert_called_once_with(ws.global_config, enable_apis=False)
    mock_checker.return_value.validate_build_inputs.assert_called_once_with()


@pytest.mark.parametrize("deployment", [_GIT_DEPLOYMENT, _DATAFORM_DEPLOYMENT, None])
@mock.patch("builtins.input")
@mock.patch("common.services.gcp_environment_checker.BigQueryManager")
@mock.patch("common.services.gcp_environment_checker.ServiceUsageClient")
@mock.patch("tools.build.ConfigLoader")
@mock.patch("tools.build.DataformWorkspaceBuilder.build")
def test_main_checks_build_inputs_only_regardless_of_deployment(
    mock_build: mock.MagicMock,
    mock_loader: mock.MagicMock,
    mock_su_cls: mock.MagicMock,
    mock_bq_cls: mock.MagicMock,
    mock_input: mock.MagicMock,
    tmp_path: pathlib.Path,
    mock_config_content: dict[str, Any],
    deployment: dict[str, Any] | None,
) -> None:
    if deployment is not None:
        mock_config_content["deployment"] = deployment
    cfg_file = tmp_path / "config.yaml"
    _write_yaml(cfg_file, mock_config_content)
    ws = WorkspaceResolver.resolve(
        GlobalConfig.model_validate(mock_config_content),
        config_dir=tmp_path,
    )
    mock_build.return_value = True
    mock_loader.load_and_resolve.return_value = (ws, [])
    mock_su_cls.return_value.is_api_enabled.return_value = True
    mock_bq_cls.return_value.get_dataset.return_value = mock.Mock(location="US")
    mock_bq_cls.return_value.is_dataset_in_location.return_value = True

    main(["--config", str(cfg_file), "--output-dir", str(tmp_path / "dist")])

    mock_build.assert_called_once()
    api_calls = {
        (c.args[0], c.args[1]) for c in mock_su_cls.return_value.is_api_enabled.call_args_list
    }
    assert api_calls == {("source_project", "bigquery.googleapis.com")}
    ds_calls = {(c.args[0], c.args[1]) for c in mock_bq_cls.return_value.get_dataset.call_args_list}
    assert ds_calls == {("source_project", "source_dataset")}
    mock_bq_cls.return_value.create_dataset.assert_not_called()
    mock_input.assert_not_called()


@mock.patch("common.services.gcp_environment_checker.BigQueryManager")
@mock.patch("common.services.gcp_environment_checker.ServiceUsageClient")
@mock.patch("tools.build.ConfigLoader")
@mock.patch("tools.build.DataformWorkspaceBuilder.build")
def test_main_git_only_missing_source_dataset_stops_before_build(
    mock_build: mock.MagicMock,
    mock_loader: mock.MagicMock,
    mock_su_cls: mock.MagicMock,
    mock_bq_cls: mock.MagicMock,
    tmp_path: pathlib.Path,
    mock_config_content: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    mock_config_content["deployment"] = _GIT_DEPLOYMENT
    cfg_file = tmp_path / "config.yaml"
    _write_yaml(cfg_file, mock_config_content)
    ws = WorkspaceResolver.resolve(
        GlobalConfig.model_validate(mock_config_content),
        config_dir=tmp_path,
    )
    mock_loader.load_and_resolve.return_value = (ws, [])
    mock_su_cls.return_value.is_api_enabled.return_value = True
    mock_bq_cls.return_value.get_dataset.return_value = None

    with pytest.raises(SystemExit) as excinfo:
        main(["--config", str(cfg_file), "--output-dir", str(tmp_path / "dist")])

    assert excinfo.value.code == 1
    assert "Source datasets are missing" in capsys.readouterr().out
    mock_build.assert_not_called()


@mock.patch("tools.build.ConfigLoader")
@mock.patch("tools.build.GcpEnvironmentChecker")
@mock.patch("tools.build.DataformWorkspaceBuilder.build")
def test_main_enable_apis_forwards_to_build_inputs_checker(
    mock_build: mock.MagicMock,
    mock_checker: mock.MagicMock,
    mock_loader: mock.MagicMock,
    tmp_path: pathlib.Path,
    mock_config_content: dict[str, Any],
) -> None:
    mock_config_content["deployment"] = _DATAFORM_DEPLOYMENT
    cfg_file = tmp_path / "config.yaml"
    _write_yaml(cfg_file, mock_config_content)
    ws = WorkspaceResolver.resolve(
        GlobalConfig.model_validate(mock_config_content),
        config_dir=tmp_path,
    )
    mock_build.return_value = True
    mock_loader.load_and_resolve.return_value = (ws, [])
    mock_checker.return_value.validate_build_inputs.return_value = True

    main(
        [
            "--config",
            str(cfg_file),
            "--output-dir",
            str(tmp_path / "dist"),
            "--enable-apis",
        ]
    )

    mock_build.assert_called_once()
    mock_checker.assert_called_once_with(ws.global_config, enable_apis=True)
    mock_checker.return_value.validate_build_inputs.assert_called_once_with()


@mock.patch("tools.build.ConfigLoader")
@mock.patch("tools.build.GcpEnvironmentChecker")
@mock.patch("tools.build.DataformWorkspaceBuilder.build")
def test_main_create_datasets_emits_deprecation_warning(
    mock_build: mock.MagicMock,
    mock_checker: mock.MagicMock,
    mock_loader: mock.MagicMock,
    tmp_path: pathlib.Path,
    mock_config_content: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg_file = tmp_path / "config.yaml"
    _write_yaml(cfg_file, mock_config_content)
    ws = WorkspaceResolver.resolve(
        GlobalConfig.model_validate(mock_config_content),
        config_dir=tmp_path,
    )
    mock_build.return_value = True
    mock_loader.load_and_resolve.return_value = (ws, [])
    mock_checker.return_value.validate_build_inputs.return_value = True

    with pytest.warns(DeprecationWarning, match="--create-datasets"):
        main(
            [
                "--config",
                str(cfg_file),
                "--output-dir",
                str(tmp_path / "dist"),
                "--create-datasets",
            ]
        )

    assert "--create-datasets" in capsys.readouterr().out
    mock_build.assert_called_once()
    mock_checker.assert_called_once_with(ws.global_config, enable_apis=False)
    mock_checker.return_value.validate_build_inputs.assert_called_once_with()


@mock.patch("tools.build.ConfigLoader")
@mock.patch("tools.build.GcpEnvironmentChecker")
@mock.patch("tools.build.DataformWorkspaceBuilder.build")
def test_main_failure(
    mock_build: mock.MagicMock,
    mock_checker: mock.MagicMock,
    mock_loader: mock.MagicMock,
    tmp_path: pathlib.Path,
    mock_config_content: dict[str, Any],
) -> None:
    cfg_file = tmp_path / "config.yaml"
    _write_yaml(cfg_file, mock_config_content)
    ws = WorkspaceResolver.resolve(
        GlobalConfig.model_validate(mock_config_content),
        config_dir=tmp_path,
    )
    mock_build.return_value = False
    mock_loader.load_and_resolve.return_value = (ws, [])
    mock_checker.return_value.validate_build_inputs.return_value = True

    with pytest.raises(SystemExit) as excinfo:
        main(["--config", str(cfg_file), "--output-dir", str(tmp_path / "dist")])
    assert excinfo.value.code == 1


@mock.patch("tools.build.ConfigLoader")
@mock.patch("tools.build.GcpEnvironmentChecker")
@mock.patch("tools.build.DataformWorkspaceBuilder.build")
def test_main_env_check_failure(
    mock_build: mock.MagicMock,
    mock_checker: mock.MagicMock,
    mock_loader: mock.MagicMock,
    tmp_path: pathlib.Path,
    mock_config_content: dict[str, Any],
) -> None:
    cfg_file = tmp_path / "config.yaml"
    _write_yaml(cfg_file, mock_config_content)
    ws = WorkspaceResolver.resolve(
        GlobalConfig.model_validate(mock_config_content),
        config_dir=tmp_path,
    )
    mock_loader.load_and_resolve.return_value = (ws, [])
    mock_checker.return_value.validate_build_inputs.side_effect = CortexGcpError("GCP check failed")

    with pytest.raises(SystemExit) as excinfo:
        main(["--config", str(cfg_file), "--output-dir", str(tmp_path / "dist")])
    assert excinfo.value.code == 1
    mock_build.assert_not_called()


@mock.patch("tools.build.telemetry_logger.EventLogger.wait_for_telemetry")
@mock.patch("tools.build.TelemetryConsentManager.setup")
@mock.patch("tools.build.ConfigLoader")
@mock.patch("tools.build.GcpEnvironmentChecker")
@mock.patch("tools.build.DataformWorkspaceBuilder.build")
def test_main_short_config_disable_telemetry_and_flushes_on_failure(
    mock_build: mock.MagicMock,
    mock_checker: mock.MagicMock,
    mock_loader: mock.MagicMock,
    mock_consent: mock.MagicMock,
    mock_wait_telemetry: mock.MagicMock,
    tmp_path: pathlib.Path,
    mock_config_content: dict[str, Any],
) -> None:
    """Verifies `-c`, `--disable-telemetry`, and guaranteed `wait_for_telemetry()` flush."""
    cfg_file = tmp_path / "config.yaml"
    _write_yaml(cfg_file, mock_config_content)
    ws = WorkspaceResolver.resolve(
        GlobalConfig.model_validate(mock_config_content),
        config_dir=tmp_path,
    )
    mock_build.return_value = False
    mock_loader.load_and_resolve.return_value = (ws, [])
    mock_checker.return_value.validate_build_inputs.return_value = True

    with pytest.raises(SystemExit) as excinfo:
        main(
            [
                "-c",
                str(cfg_file),
                "--output-dir",
                str(tmp_path / "dist"),
                "--disable-telemetry",
            ]
        )

    assert excinfo.value.code == 1
    mock_consent.assert_called_once_with(True)
    mock_loader.load_and_resolve.assert_called_once_with(cfg_file)
    mock_wait_telemetry.assert_called_once()


@mock.patch("tools.build.ConfigLoader")
@mock.patch("tools.build.GcpEnvironmentChecker")
def test_main_rejects_config_dir_as_output_dir(
    mock_checker: mock.MagicMock,
    mock_loader: mock.MagicMock,
    tmp_path: pathlib.Path,
    mock_config_content: dict[str, Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verifies `DataformWorkspaceBuilder` refuses to `rmtree` `config_dir` / `workspace_root`."""
    cfg_file = tmp_path / "config.yaml"
    _write_yaml(cfg_file, mock_config_content)
    ws = WorkspaceResolver.resolve(
        GlobalConfig.model_validate(mock_config_content),
        config_dir=tmp_path,
    )
    mock_loader.load_and_resolve.return_value = (ws, [])
    mock_checker.return_value.validate_build_inputs.return_value = True

    with pytest.raises(SystemExit) as excinfo:
        main(["-c", str(cfg_file), "--output-dir", str(tmp_path), "--disable-telemetry"])

    assert excinfo.value.code == 1
    assert "Refusing to clean unsafe build output directory" in capsys.readouterr().out
    assert cfg_file.exists()


def test_process_module_filtering(tmp_path: pathlib.Path) -> None:
    """Verifies Pass 2 required_tables filtering narrows foundation tables to consumer demand."""
    ns_root = tmp_path / "custom_ns"
    _write_custom_ns_foundation_builders(ns_root)
    _write_yaml(
        ns_root / "sap" / "foundations" / "sap" / "manifest.yaml",
        {"category": "foundation", "builder": "sap_foundation"},
    )
    _write_yaml(
        ns_root / "sap" / "foundations" / "sap" / "table_settings.default.yaml",
        {
            "common": [
                {"source": {"tableName": "req_table"}, "target": {"tableName": "req_table_tgt"}},
                {
                    "source": {"tableName": "unreq_table"},
                    "target": {"tableName": "unreq_table_tgt"},
                },
            ]
        },
    )
    _write_yaml(
        ns_root / "sap" / "products" / "consumer" / "manifest.yaml",
        {
            "category": "source_aligned_product",
            "builder": "sap_product",
            "dependencies": {
                "sapModule": {
                    "modulePath": "custom_ns.sap.foundations.sap",
                    "supportedVersions": ["ecc", "s4"],
                    "tables": {"common": ["req_table_tgt"]},
                }
            },
        },
    )
    _write_yaml(
        ns_root / "sap" / "products" / "consumer" / "table_settings.default.yaml",
        {"common": {"consumer_view": {"enabled": True}}},
    )

    cat = ModuleCatalog.from_workspace_namespaces([("custom_ns", ns_root)])
    cfg = GlobalConfig.model_validate(
        {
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
                            "moduleId": "test_foundation",
                            "modulePath": "custom_ns.sap.foundations.sap",
                            "dataSourceId": "raw_ds",
                            "dataTargetId": "fnd_ds",
                            "moduleSettings": {"sapVersion": "s4", "mandt": "100"},
                        }
                    ],
                    "product": [
                        {
                            "moduleId": "test_product",
                            "modulePath": "custom_ns.sap.products.consumer",
                            "dependencyBindings": {"sapModule": "test_foundation"},
                            "dataTargetId": "prod_ds",
                        }
                    ],
                },
            }
        }
    )
    ws = WorkspaceResolver.resolve(cfg, config_dir=tmp_path, module_catalog=cat)
    assert len(ws.foundations) == 1
    assert ws.foundations[0].required_tables == frozenset({"req_table_tgt"})


def test_generate_centralized_sources_path_traversal_project(tmp_path: pathlib.Path) -> None:
    """Verifies that path traversal attempts in project IDs are blocked."""
    ws = _resolve_empty_workspace(tmp_path)
    builder = DataformWorkspaceBuilder(workspace=ws, output_dir=tmp_path)
    sources = {Source(project="../../../pwned", dataset="sap_cdc", table="mara")}

    with pytest.raises(CortexBuildError, match="Invalid project ID"):
        builder._generate_centralized_sources(sources)


def test_generate_centralized_sources_path_traversal_dataset(tmp_path: pathlib.Path) -> None:
    """Verifies that path traversal attempts in dataset IDs are blocked."""
    ws = _resolve_empty_workspace(tmp_path)
    builder = DataformWorkspaceBuilder(workspace=ws, output_dir=tmp_path)
    sources = {Source(project="valid-project", dataset="../../../pwned", table="mara")}

    with pytest.raises(CortexBuildError, match="Invalid dataset ID"):
        builder._generate_centralized_sources(sources)


def test_generate_centralized_sources_valid(tmp_path: pathlib.Path) -> None:
    """Verifies that valid project/dataset IDs work correctly."""
    ws = _resolve_empty_workspace(tmp_path)
    builder = DataformWorkspaceBuilder(workspace=ws, output_dir=tmp_path)
    sources = {Source(project="valid-project", dataset="valid_dataset", table="mara")}

    builder._generate_centralized_sources(sources)

    expected_file = tmp_path / "definitions" / "sources" / "valid-project_valid_dataset_sources.js"
    assert expected_file.exists()


def test_generate_centralized_sources_injection_escaped(tmp_path: pathlib.Path) -> None:
    """Verifies that quotes and injection payloads in table names are properly JSON-escaped."""
    ws = _resolve_empty_workspace(tmp_path)
    builder = DataformWorkspaceBuilder(workspace=ws, output_dir=tmp_path)
    malicious_table = (
        'mara"}); console.log("PWNED"); declare({ database: "sap", schema: "raw", name: "mara'
    )
    sources = {Source(project="valid-project", dataset="valid_dataset", table=malicious_table)}

    builder._generate_centralized_sources(sources)

    expected_file = tmp_path / "definitions" / "sources" / "valid-project_valid_dataset_sources.js"
    assert expected_file.exists()
    content = expected_file.read_text(encoding="utf-8")
    assert json.dumps(malicious_table) in content
    assert 'name: "mara"}); console.log("PWNED");' not in content


def test_build_with_assertions_success(tmp_path: pathlib.Path) -> None:
    ws = _resolve_empty_workspace(tmp_path)
    assertions_file = tmp_path / "assertions.sqlx"
    assertions_file.write_text("config { type: 'assertion' }\nSELECT 1", encoding="utf-8")

    output_dir = tmp_path / "output"
    builder = DataformWorkspaceBuilder(
        workspace=ws,
        output_dir=output_dir,
        assertions_path=assertions_file,
    )

    _, prep_ok = builder._prepare_workspace_and_stage_includes()
    assert prep_ok is True
    expected_dest = output_dir / "definitions" / "assertions" / "assertions.sqlx"
    assert expected_dest.exists()
    assert expected_dest.read_text(encoding="utf-8") == assertions_file.read_text(encoding="utf-8")


@mock.patch("common.services.dataform_workspace_builder.logger.error")
def test_build_with_assertions_directory_failure(
    mock_log_error: mock.MagicMock,
    tmp_path: pathlib.Path,
) -> None:
    ws = _resolve_empty_workspace(tmp_path)
    assertions_dir = tmp_path / "assertions"
    assertions_dir.mkdir()

    builder = DataformWorkspaceBuilder(
        workspace=ws,
        output_dir=tmp_path / "output",
        assertions_path=assertions_dir,
    )

    _, prep_ok = builder._prepare_workspace_and_stage_includes()
    assert prep_ok is False
    mock_log_error.assert_called_once_with("Assertions path must be a file, not a directory.")


@mock.patch("common.services.dataform_workspace_builder.logger.error")
@mock.patch("common.services.dataform_workspace_builder.logger.exception")
def test_process_module_cortex_error_clean_logging(
    mock_log_exception: mock.MagicMock,
    mock_log_error: mock.MagicMock,
    tmp_path: pathlib.Path,
    mock_config_content: dict[str, Any],
) -> None:
    ws = WorkspaceResolver.resolve(
        GlobalConfig.model_validate(mock_config_content),
        config_dir=tmp_path,
    )
    builder = DataformWorkspaceBuilder(
        workspace=ws,
        output_dir=tmp_path / "output",
        write_credentials=False,
    )

    with mock.patch.object(
        ResolvedFoundationModule,
        "execute_build",
        side_effect=CortexConfigError("Invalid config YAML", hint="Fix YAML syntax"),
    ):
        result = builder.build()

    assert result is False
    assert mock_log_error.call_count >= 1
    mock_log_exception.assert_not_called()


def test_execute_all_modules_build_order(tmp_path: pathlib.Path) -> None:
    """Verify WorkspaceResolver stage waves execute catalog -> foundation -> product."""
    ns_root = tmp_path / "custom_ns"
    _write_custom_ns_foundation_builders(ns_root)
    _write_yaml(
        ns_root / "sap" / "foundations" / "sap" / "manifest.yaml",
        {"category": "foundation", "builder": "sap_foundation"},
    )
    _write_yaml(
        ns_root / "sap" / "foundations" / "sap" / "table_settings.default.yaml",
        {"common": [{"source": {"tableName": "kna1"}}]},
    )
    _write_yaml(
        ns_root / "sap" / "products" / "cust" / "manifest.yaml",
        {
            "category": "source_aligned_product",
            "builder": "sap_product",
            "dependencies": {
                "sapModule": {
                    "modulePath": "custom_ns.sap.foundations.sap",
                    "supportedVersions": ["ecc", "s4"],
                    "tables": {"common": ["kna1"]},
                }
            },
        },
    )
    _write_yaml(
        ns_root / "sap" / "products" / "cust" / "table_settings.default.yaml",
        {"common": {"customers_md": {"enabled": True}}},
    )

    cat = ModuleCatalog.from_workspace_namespaces([("custom_ns", ns_root)])
    cfg = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "datasets": [
                    {"id": "s", "projectId": "p", "datasetId": "raw"},
                    {"id": "t", "projectId": "p", "datasetId": "fnd"},
                    {"id": "p_ds", "projectId": "p", "datasetId": "prod"},
                ],
                "modules": {
                    "catalogs": [
                        {
                            "id": "cat_mod",
                            "type": "lakehouse_delta_share",
                            "enabled": True,
                            "connectionSettings": {
                                "catalogId": "cat_phys",
                                "projectId": "p",
                                "location": "US",
                                "shares": [],
                            },
                        }
                    ],
                    "foundation": [
                        {
                            "moduleId": "fnd_mod",
                            "modulePath": "custom_ns.sap.foundations.sap",
                            "dataSourceId": "s",
                            "dataTargetId": "t",
                            "moduleSettings": {"sapVersion": "s4", "mandt": "100"},
                        }
                    ],
                    "product": [
                        {
                            "moduleId": "prod_mod",
                            "modulePath": "custom_ns.sap.products.cust",
                            "dependencyBindings": {"sapModule": "fnd_mod"},
                            "dataTargetId": "p_ds",
                        }
                    ],
                },
            }
        }
    )
    ws = WorkspaceResolver.resolve(cfg, config_dir=tmp_path, module_catalog=cat)
    assert [s.name for s in ws.build_stages] == ["catalogs", "foundations", "products_wave_1"]

    execution_order: list[str] = []

    def _record_node(node_id: str):
        def _side_effect(_ctx: BuildContext) -> None:
            execution_order.append(node_id)

        return _side_effect

    builder = DataformWorkspaceBuilder(
        workspace=ws,
        output_dir=tmp_path / "output",
        write_credentials=False,
    )
    with (
        mock.patch(
            "common.schemas.workspace_schema.ResolvedCatalog.execute_build",
            side_effect=_record_node("cat_mod"),
        ),
        mock.patch(
            "common.schemas.workspace_schema.ResolvedFoundationModule.execute_build",
            side_effect=_record_node("fnd_mod"),
        ),
        mock.patch(
            "common.schemas.workspace_schema.ResolvedProductModule.execute_build",
            side_effect=_record_node("prod_mod"),
        ),
    ):
        assert builder.build() is True

    assert execution_order == ["cat_mod", "fnd_mod", "prod_mod"]


@mock.patch("common.clients.lakehouse.BigLakeDeltaSharingClient")
def test_generate_config_js_content_catalog_dependency(
    mock_client_cls: mock.MagicMock,
    tmp_path: pathlib.Path,
) -> None:
    """Verifies product builds resolve Lakehouse Delta Share catalog dependencies and vars."""
    mock_client = mock.MagicMock()
    mock_client_cls.return_value = mock_client

    def list_schemas_mock(project: str, catalog: str, share: str):
        del project, catalog
        if share == "customer_v1":
            return [{"name": "customer"}]
        if share == "salesorder_v1":
            return [{"name": "salesorder"}]
        return []

    mock_client.list_schemas.side_effect = list_schemas_mock
    mock_client.list_tables.return_value = [{"name": "table_1"}]

    ns_root = tmp_path / "cortex_samples"
    _write_yaml(
        ns_root / "sap_bdc" / "products" / "sales_performance" / "manifest.yaml",
        {
            "category": "consumption_product",
            "builder": "flat_product",
            "dependencies": {
                "sapBdcCustomer": {"modulePath": "sap_bdc.customer"},
                "sapBdcSalesOrder": {"modulePath": "sap_bdc.salesorder"},
            },
        },
    )
    _write_yaml(
        ns_root / "sap_bdc" / "products" / "sales_performance" / "table_settings.default.yaml",
        {"sales_perf": {"enabled": True}},
    )

    cat = ModuleCatalog.from_workspace_namespaces([("cortex_samples", ns_root)])
    config_dict = {
        "data": {
            "bigQueryLocation": "US",
            "datasets": [
                {"id": "target_bdc", "projectId": "target_proj", "datasetId": "target_dataset"}
            ],
            "modules": {
                "catalogs": [
                    {
                        "id": "sap_catalog_bdc_test",
                        "type": "lakehouse_delta_share",
                        "enabled": True,
                        "bindsNamespaces": ["sap_bdc"],
                        "connectionSettings": {
                            "catalogId": "sap_bdc_catalog",
                            "projectId": "catalog_proj",
                            "location": "europe-west3",
                            "shares": [
                                {"shareId": "customer_v1"},
                                {"shareId": "salesorder_v1"},
                            ],
                        },
                    }
                ],
                "foundation": [],
                "product": [
                    {
                        "enabled": True,
                        "modulePath": "cortex_samples.sap_bdc.products.sales_performance",
                        "moduleId": "sap_bdc_sales_performance",
                        "dependencyBindings": {
                            "sapBdcCustomer": "sap_catalog_bdc_test.customer",
                            "sapBdcSalesOrder": "sap_catalog_bdc_test.salesorder",
                        },
                        "dataTargetId": "target_bdc",
                    }
                ],
            },
        }
    }

    ws = WorkspaceResolver.resolve(
        GlobalConfig.model_validate(config_dict),
        config_dir=tmp_path,
        module_catalog=cat,
    )
    cat_svc = CatalogService(ws.catalogs)
    ctx = BuildContext(
        output_dir=tmp_path / "output",
        workspace=ws,
        staged_includes={},
        catalog_service=cat_svc,
    )
    ws.products[0].execute_build(ctx)

    prod_entries = ctx.config_entries[ConfigModuleCategory.PRODUCT.value]
    assert "sap_bdc_sales_performance" in prod_entries
    sources = prod_entries["sap_bdc_sales_performance"]["sources"]
    assert sources["sapBdcCustomer"]["datasetId"].value == "sap_bdc_catalog.customer_v1.customer"
    assert sources["sapBdcCustomer"]["projectId"].value == "catalog_proj"
    assert (
        sources["sapBdcSalesOrder"]["datasetId"].value == "sap_bdc_catalog.salesorder_v1.salesorder"
    )
    assert sources["sapBdcSalesOrder"]["projectId"].value == "catalog_proj"

    assert sources["sapBdcCustomer"]["datasetId"].fallbacks == [
        "cortex_catalogs_sap_catalog_bdc_test_sapBdcCustomer_datasetId",
        "cortex_catalogs_sap_catalog_bdc_test_datasetId",
    ]
    assert sources["sapBdcSalesOrder"]["datasetId"].fallbacks == [
        "cortex_catalogs_sap_catalog_bdc_test_sapBdcSalesOrder_datasetId",
        "cortex_catalogs_sap_catalog_bdc_test_datasetId",
    ]

    collected_vars: dict[str, Any] = {}
    dict_to_js_with_vars(dict(ctx.config_entries), [], collected_vars)
    assert (
        collected_vars["cortex_catalogs_sap_catalog_bdc_test_sapBdcCustomer_datasetId"]
        == "sap_bdc_catalog.customer_v1.customer"
    )
    assert (
        collected_vars["cortex_catalogs_sap_catalog_bdc_test_sapBdcSalesOrder_datasetId"]
        == "sap_bdc_catalog.salesorder_v1.salesorder"
    )


def test_generate_config_js_content_analytics_hub_catalog_dependency(
    tmp_path: pathlib.Path,
) -> None:
    """Verifies product config entries and centralized sources work for Analytics Hub."""
    ns_root = tmp_path / "custom_ns"
    _write_yaml(
        ns_root / "external" / "products" / "dnb_enrichment" / "manifest.yaml",
        {
            "category": "source_aligned_product",
            "builder": "flat_product",
            "dependencies": {
                "dnbAuth": {
                    "modulePath": "cortex.external.dnb",
                    "tables": ["company_profile"],
                },
                "dnbContact": {
                    "modulePath": "cortex.external.dnb",
                    "tables": ["contact_authority"],
                },
            },
        },
    )
    _write_yaml(
        ns_root / "external" / "products" / "dnb_enrichment" / "table_settings.default.yaml",
        {"enriched": {"enabled": True, "materializationType": "TABLE"}},
    )

    cat = ModuleCatalog.from_workspace_namespaces([("custom_ns", ns_root)])
    config_dict = {
        "data": {
            "bigQueryLocation": "US",
            "datasets": [
                {"id": "target_ds", "projectId": "target_proj", "datasetId": "target_dataset"}
            ],
            "modules": {
                "catalogs": [
                    {
                        "id": "ah_dnb_catalog",
                        "type": "analytics_hub",
                        "enabled": True,
                        "bindsNamespaces": ["cortex.external.dnb"],
                        "connectionSettings": {
                            "projectId": "dnb_proj",
                            "datasetId": "dnb_linked_dataset",
                        },
                        "inlineTableSettings": {
                            "tables": ["company_profile", "contact_authority"],
                        },
                    }
                ],
                "foundation": [],
                "product": [
                    {
                        "enabled": True,
                        "modulePath": "custom_ns.external.products.dnb_enrichment",
                        "moduleId": "dnb_enrichment",
                        "dependencyBindings": {
                            "dnbAuth": "ah_dnb_catalog",
                            "dnbContact": "ah_dnb_catalog.contact_authority",
                        },
                        "dataTargetId": "target_ds",
                    }
                ],
            },
        },
    }

    ws = WorkspaceResolver.resolve(
        GlobalConfig.model_validate(config_dict),
        config_dir=tmp_path,
        module_catalog=cat,
    )
    output_dir = tmp_path / "output"
    builder = DataformWorkspaceBuilder(
        workspace=ws,
        output_dir=output_dir,
        write_credentials=False,
    )
    assert builder.build() is True

    config_js = (output_dir / "includes" / "config.js").read_text(encoding="utf-8")
    assert "dnbAuth" in config_js
    assert "dnbContact" in config_js

    sources_file = output_dir / "definitions" / "sources" / "dnb_proj_dnb_linked_dataset_sources.js"
    assert sources_file.exists()
    sources_text = sources_file.read_text(encoding="utf-8")
    assert "dnb_proj" in sources_text
    assert "dnb_linked_dataset" in sources_text
    assert "company_profile" in sources_text
    assert "contact_authority" in sources_text


def test_module_catalog_resolves_nested_module_paths_cleanly(tmp_path: pathlib.Path) -> None:
    """Verify ModuleCatalog produces clean dot-separated module_path keys across directories."""
    ns_root = tmp_path / "win_ns"
    _write_yaml(
        ns_root / "sap" / "foundations" / "sap" / "manifest.yaml",
        {"category": "foundation", "builder": "sap_foundation"},
    )
    (ns_root / "sap" / "foundations" / "sap" / "builder.py").write_text("", encoding="utf-8")
    cat = ModuleCatalog.from_workspace_namespaces([("win_ns", ns_root)])
    entry = cat.get_blueprint("win_ns.sap.foundations.sap")
    assert entry is not None
    assert entry.local_builder_module == "win_ns.sap.foundations.sap.builder"
    assert "\\" not in (entry.local_builder_module or "")


@mock.patch(
    "common.services.dataform_workspace_builder.google.auth.default",
    return_value=(mock.MagicMock(), "test-proj"),
)
def test_analytics_hub_build_e2e(
    mock_google_auth: mock.MagicMock,
    tmp_path: pathlib.Path,
) -> None:
    """End-to-end test verifying full DataformWorkspaceBuilder.build() with Analytics Hub."""
    del mock_google_auth
    config_dict = {
        "data": {
            "bigQueryLocation": "US",
            "datasets": [
                {"id": "target_ds", "projectId": "target_proj", "datasetId": "target_dataset"}
            ],
            "modules": {
                "catalogs": [
                    {
                        "id": "ah_dnb_catalog",
                        "type": "analytics_hub",
                        "enabled": True,
                        "bindsNamespaces": ["cortex.external.dnb"],
                        "connectionSettings": {
                            "projectId": "dnb_proj",
                            "datasetId": "dnb_linked_dataset",
                        },
                        "inlineTableSettings": {
                            "tables": ["company_profile", "contact_authority"],
                        },
                    }
                ],
                "foundation": [],
                "product": [],
            },
        },
    }

    ws, errors = ConfigLoader.load_and_resolve_dict(config_dict, config_dir=tmp_path)
    assert ws is not None, f"Unexpected errors: {errors}"
    output_dir = tmp_path / "output"
    builder = DataformWorkspaceBuilder(workspace=ws, output_dir=output_dir)

    assert builder.build() is True

    sources_file = output_dir / "definitions" / "sources" / "dnb_proj_dnb_linked_dataset_sources.js"
    assert sources_file.exists()
    content = sources_file.read_text(encoding="utf-8")
    assert 'database: "dnb_proj"' in content
    assert 'schema: "dnb_linked_dataset"' in content
    assert 'name: "company_profile"' in content
    assert 'name: "contact_authority"' in content

    assert (output_dir / "build_info.yaml").exists()
    assert (output_dir / "includes" / "config.js").exists()
    config_js = (output_dir / "includes" / "config.js").read_text(encoding="utf-8")
    assert "module.exports.blockingAssertions = [" in config_js


def test_prepare_workspace_source_includes_isolation(tmp_path: pathlib.Path) -> None:
    """Verifies global includes are copied and source-specific includes are isolated."""
    # 1. Without SAP/SFDC enabled, neither sap_cdc.js nor sfdc_cdc.js is staged
    config_without_sap = {
        "data": {
            "bigQueryLocation": "US",
            "datasets": [
                {"id": "target_ds", "projectId": "target_proj", "datasetId": "target_dataset"}
            ],
            "modules": {
                "catalogs": [
                    {
                        "id": "ah_dnb_catalog",
                        "type": "analytics_hub",
                        "enabled": True,
                        "bindsNamespaces": ["cortex.external.dnb"],
                        "connectionSettings": {
                            "projectId": "dnb_proj",
                            "datasetId": "dnb_linked_dataset",
                        },
                        "inlineTableSettings": {
                            "tables": ["company_profile"],
                        },
                    }
                ],
                "foundation": [],
                "product": [],
            },
        },
    }
    ws_no_sap = WorkspaceResolver.resolve(
        GlobalConfig.model_validate(config_without_sap),
        config_dir=tmp_path,
    )
    output_dir_no_sap = tmp_path / "output_no_sap"
    DataformWorkspaceBuilder(
        workspace=ws_no_sap, output_dir=output_dir_no_sap
    )._prepare_workspace_and_stage_includes()

    assert (output_dir_no_sap / "includes" / "date.js").exists()
    assert (output_dir_no_sap / "includes" / "sql_helper.js").exists()
    assert not (output_dir_no_sap / "includes" / "sap_cdc.js").exists()
    assert not (output_dir_no_sap / "includes" / "currency.js").exists()
    assert not (output_dir_no_sap / "includes" / "sfdc_cdc.js").exists()

    # 2. With SAP in `cortex` enabled, all `cortex/includes/*.js` helpers are staged cleanly
    config_with_sap = {
        "data": {
            "bigQueryLocation": "US",
            "datasets": [
                {"id": "sap_raw", "projectId": "p", "datasetId": "d"},
                {"id": "sap_foundation", "projectId": "p", "datasetId": "d2"},
            ],
            "modules": {
                "foundation": [
                    {
                        "moduleId": "erp",
                        "modulePath": "cortex.sap.foundations.sap",
                        "dataSourceId": "sap_raw",
                        "dataTargetId": "sap_foundation",
                        "moduleSettings": {"sapVersion": "ecc", "mandt": "100"},
                        "enabled": True,
                    }
                ],
                "product": [],
            },
        },
    }
    ws_sap = WorkspaceResolver.resolve(
        GlobalConfig.model_validate(config_with_sap),
        config_dir=tmp_path,
    )
    output_dir_sap = tmp_path / "output_sap"
    DataformWorkspaceBuilder(
        workspace=ws_sap, output_dir=output_dir_sap
    )._prepare_workspace_and_stage_includes()

    assert (output_dir_sap / "includes" / "date.js").exists()
    assert (output_dir_sap / "includes" / "sql_helper.js").exists()
    assert (output_dir_sap / "includes" / "sap_cdc.js").exists()
    assert (output_dir_sap / "includes" / "currency.js").exists()
    assert (output_dir_sap / "includes" / "po_helper.js").exists()
    assert (output_dir_sap / "includes" / "language.js").exists()
    assert (output_dir_sap / "includes" / "sfdc_cdc.js").exists()

    # 3. With SFDC in `cortex` enabled, all `cortex/includes/*.js` helpers are staged cleanly
    config_with_sfdc = {
        "data": {
            "bigQueryLocation": "US",
            "datasets": [
                {"id": "sfdc_raw", "projectId": "p", "datasetId": "d"},
                {"id": "sfdc_foundation", "projectId": "p", "datasetId": "d2"},
            ],
            "modules": {
                "foundation": [
                    {
                        "moduleId": "sfdc_core",
                        "modulePath": "cortex.sfdc.foundations.sfdc",
                        "dataSourceId": "sfdc_raw",
                        "dataTargetId": "sfdc_foundation",
                        "enabled": True,
                    }
                ],
                "product": [],
            },
        },
    }
    ws_sfdc = WorkspaceResolver.resolve(
        GlobalConfig.model_validate(config_with_sfdc),
        config_dir=tmp_path,
    )
    output_dir_sfdc = tmp_path / "output_sfdc"
    DataformWorkspaceBuilder(
        workspace=ws_sfdc, output_dir=output_dir_sfdc
    )._prepare_workspace_and_stage_includes()

    assert (output_dir_sfdc / "includes" / "date.js").exists()
    assert (output_dir_sfdc / "includes" / "sql_helper.js").exists()
    assert (output_dir_sfdc / "includes" / "sfdc_cdc.js").exists()
    assert (output_dir_sfdc / "includes" / "sap_cdc.js").exists()
    assert (output_dir_sfdc / "includes" / "currency.js").exists()
    assert (output_dir_sfdc / "includes" / "po_helper.js").exists()
    assert (output_dir_sfdc / "includes" / "language.js").exists()


def test_custom_namespace_includes_and_cortex_source_fallback(tmp_path: pathlib.Path) -> None:
    """Verifies custom namespace includes are merged and builder includes fall back cleanly."""
    import warnings

    custom_ns_dir = tmp_path / "custom_modules" / "custom_ns"
    custom_includes = custom_ns_dir / "includes"
    custom_includes.mkdir(parents=True)
    (custom_includes / "custom_helper.js").write_text("module.exports = {};", encoding="utf-8")

    mod_dir = custom_ns_dir / "sap" / "products" / "my_sales_model"
    _write_yaml(
        mod_dir / "manifest.yaml",
        {
            "category": "consumption_product",
            "builder": "sap_product",
        },
    )
    _write_yaml(mod_dir / "table_settings.default.yaml", {"common": {"sales": {"enabled": True}}})

    # 1. Pure standalone custom_ns (no active cortex module): zero cortex/includes leakage
    config_standalone = {
        "data": {
            "bigQueryLocation": "US",
            "datasets": [
                {"id": "sap_foundation", "projectId": "p", "datasetId": "d"},
            ],
            "namespaces": [
                {"name": "custom_ns", "path": str(custom_ns_dir)},
            ],
            "modules": {
                "foundation": [],
                "product": [
                    {
                        "moduleId": "custom_sap_report",
                        "modulePath": "custom_ns.sap.products.my_sales_model",
                        "dependencyBindings": {},
                        "dataTargetId": "sap_foundation",
                        "enabled": True,
                    }
                ],
            },
        },
    }
    with warnings.catch_warnings():
        warnings.simplefilter("error", DeprecationWarning)
        ws_standalone = WorkspaceResolver.resolve(
            GlobalConfig.model_validate(config_standalone, context={"config_dir": tmp_path}),
            config_dir=tmp_path,
        )
        output_standalone = tmp_path / "output_standalone"
        DataformWorkspaceBuilder(
            workspace=ws_standalone, output_dir=output_standalone
        )._prepare_workspace_and_stage_includes()

    assert (output_standalone / "includes" / "date.js").exists()
    assert (output_standalone / "includes" / "custom_helper.js").exists()
    assert not (output_standalone / "includes" / "sap_cdc.js").exists()
    assert not (output_standalone / "includes" / "currency.js").exists()
    assert not (output_standalone / "includes" / "sfdc_cdc.js").exists()

    # 2. With cortex foundation active, cortex/includes merges at rank 0 with custom_ns at rank 1
    config_with_custom = {
        "data": {
            "bigQueryLocation": "US",
            "datasets": [
                {"id": "sap_raw", "projectId": "p", "datasetId": "r"},
                {"id": "sap_foundation", "projectId": "p", "datasetId": "d"},
            ],
            "namespaces": [
                {"name": "cortex"},
                {"name": "custom_ns", "path": str(custom_ns_dir)},
            ],
            "modules": {
                "foundation": [
                    {
                        "moduleId": "erp",
                        "modulePath": "cortex.sap.foundations.sap",
                        "dataSourceId": "sap_raw",
                        "dataTargetId": "sap_foundation",
                        "moduleSettings": {"sapVersion": "ecc", "mandt": "100"},
                        "enabled": True,
                    }
                ],
                "product": [
                    {
                        "moduleId": "custom_sap_report",
                        "modulePath": "custom_ns.sap.products.my_sales_model",
                        "dependencyBindings": {},
                        "dataTargetId": "sap_foundation",
                        "enabled": True,
                    }
                ],
            },
        },
    }
    with warnings.catch_warnings():
        warnings.simplefilter("error", DeprecationWarning)
        ws = WorkspaceResolver.resolve(
            GlobalConfig.model_validate(config_with_custom, context={"config_dir": tmp_path}),
            config_dir=tmp_path,
        )
        output_dir = tmp_path / "output_custom"
        DataformWorkspaceBuilder(
            workspace=ws, output_dir=output_dir
        )._prepare_workspace_and_stage_includes()

    assert (output_dir / "includes" / "custom_helper.js").exists()
    assert (output_dir / "includes" / "sap_cdc.js").exists()
    assert (output_dir / "includes" / "currency.js").exists()
    assert (output_dir / "includes" / "sfdc_cdc.js").exists()


def test_custom_namespace_source_includes_override_cortex_baseline(
    tmp_path: pathlib.Path,
) -> None:
    """Verifies canonical `<namespace>/includes` overrides active `cortex/includes` with 0
    warnings, and legacy nested `<namespace>/sap/includes` emits a 8.0 DeprecationWarning in 7.x.
    """
    import warnings

    custom_ns_dir = tmp_path / "custom_modules" / "custom_ns"
    custom_root_includes = custom_ns_dir / "includes"
    custom_root_includes.mkdir(parents=True)
    custom_override_content = (
        "// Custom overridden sap_cdc macro\nmodule.exports = { custom: true };"
    )
    (custom_root_includes / "sap_cdc.js").write_text(custom_override_content, encoding="utf-8")

    mod_dir = custom_ns_dir / "sap" / "products" / "my_sales_model"
    _write_yaml(
        mod_dir / "manifest.yaml",
        {
            "category": "consumption_product",
            "builder": "sap_product",
        },
    )
    _write_yaml(mod_dir / "table_settings.default.yaml", {"common": {"sales": {"enabled": True}}})

    config_with_custom = {
        "data": {
            "bigQueryLocation": "US",
            "datasets": [
                {"id": "sap_raw", "projectId": "p", "datasetId": "r"},
                {"id": "sap_foundation", "projectId": "p", "datasetId": "d"},
            ],
            "namespaces": [
                {"name": "cortex"},
                {"name": "custom_ns", "path": str(custom_ns_dir)},
            ],
            "modules": {
                "foundation": [
                    {
                        "moduleId": "erp",
                        "modulePath": "cortex.sap.foundations.sap",
                        "dataSourceId": "sap_raw",
                        "dataTargetId": "sap_foundation",
                        "moduleSettings": {"sapVersion": "ecc", "mandt": "100"},
                        "enabled": True,
                    }
                ],
                "product": [
                    {
                        "moduleId": "custom_sap_report",
                        "modulePath": "custom_ns.sap.products.my_sales_model",
                        "dependencyBindings": {},
                        "dataTargetId": "sap_foundation",
                        "enabled": True,
                    }
                ],
            },
        },
    }
    with warnings.catch_warnings():
        warnings.simplefilter("error", DeprecationWarning)
        ws = WorkspaceResolver.resolve(
            GlobalConfig.model_validate(config_with_custom, context={"config_dir": tmp_path}),
            config_dir=tmp_path,
        )
        output_dir = tmp_path / "output_custom"
        staged_map, prep_ok = DataformWorkspaceBuilder(
            workspace=ws, output_dir=output_dir
        )._prepare_workspace_and_stage_includes()

    assert prep_ok is True
    assert (output_dir / "includes" / "sap_cdc.js").read_text(
        encoding="utf-8"
    ) == custom_override_content
    assert staged_map["sap_cdc.js"][0] == "custom_ns"
    assert (output_dir / "includes" / "currency.js").exists()

    # Legacy 7.x nested `<ns>/sap/includes` emits DeprecationWarning (removal in 8.0) and stages
    legacy_ns_dir = tmp_path / "legacy_modules" / "legacy_ns"
    legacy_sap_inc = legacy_ns_dir / "sap" / "includes"
    legacy_sap_inc.mkdir(parents=True)
    legacy_override = "// Legacy nested sap/includes override\nmodule.exports = { legacy: true };"
    (legacy_sap_inc / "sap_cdc.js").write_text(legacy_override, encoding="utf-8")
    legacy_mod_dir = legacy_ns_dir / "sap" / "products" / "legacy_sales"
    _write_yaml(
        legacy_mod_dir / "manifest.yaml",
        {"category": "consumption_product", "builder": "sap_product"},
    )
    _write_yaml(
        legacy_mod_dir / "table_settings.default.yaml", {"common": {"sales": {"enabled": True}}}
    )
    legacy_cfg = {
        "data": {
            "bigQueryLocation": "US",
            "datasets": [{"id": "sap_foundation", "projectId": "p", "datasetId": "d"}],
            "namespaces": [{"name": "legacy_ns", "path": str(legacy_ns_dir)}],
            "modules": {
                "foundation": [],
                "product": [
                    {
                        "moduleId": "legacy_sap_report",
                        "modulePath": "legacy_ns.sap.products.legacy_sales",
                        "dependencyBindings": {},
                        "dataTargetId": "sap_foundation",
                        "enabled": True,
                    }
                ],
            },
        }
    }
    ws_legacy = WorkspaceResolver.resolve(
        GlobalConfig.model_validate(legacy_cfg, context={"config_dir": tmp_path}),
        config_dir=tmp_path,
    )
    out_legacy = tmp_path / "output_legacy"
    with warnings.catch_warnings(record=True) as rec_legacy:
        warnings.simplefilter("always", DeprecationWarning)
        staged_leg, ok_leg = DataformWorkspaceBuilder(
            workspace=ws_legacy, output_dir=out_legacy
        )._prepare_workspace_and_stage_includes()
    assert ok_leg is True
    assert len(rec_legacy) == 1
    assert "8.0" in str(rec_legacy[0].message)
    assert str(legacy_ns_dir.resolve() / "includes") in str(rec_legacy[0].message)
    assert (out_legacy / "includes" / "sap_cdc.js").read_text(encoding="utf-8") == legacy_override
    assert staged_leg["sap_cdc.js"][0] == "legacy_ns"


def test_setup_workflow_default_assertion_dataset(
    tmp_path: pathlib.Path,
    mock_config_content: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
) -> None:
    ws = WorkspaceResolver.resolve(
        GlobalConfig.model_validate(mock_config_content),
        config_dir=tmp_path,
    )
    output_dir = tmp_path / "output_df"
    output_dir.mkdir(parents=True)

    builder = DataformWorkspaceBuilder(
        workspace=ws,
        output_dir=output_dir,
        write_credentials=False,
    )
    with caplog.at_level(logging.WARNING):
        builder._write_workflow_and_credentials(collected_vars={"custom_var": "val"})

    dest_settings = output_dir / "workflow_settings.yaml"
    assert dest_settings.exists()
    settings = yaml.safe_load(dest_settings.read_text(encoding="utf-8"))

    assert settings["defaultLocation"] == "US"
    assert settings["defaultAssertionDataset"] == "dataform_assertions"
    assert settings["vars"]["custom_var"] == "val"
    assert any(
        "defaultAssertionDataset" in rec.message and "dataform_assertions" in rec.message
        for rec in caplog.records
    )


def test_setup_workflow_explicit_default_assertion_dataset_does_not_warn(
    tmp_path: pathlib.Path,
    mock_config_content: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
) -> None:
    mock_config_content["data"]["defaultAssertionDataset"] = "dataform_assertions"
    ws = WorkspaceResolver.resolve(
        GlobalConfig.model_validate(mock_config_content),
        config_dir=tmp_path,
    )
    output_dir = tmp_path / "output_explicit_default_ds"
    output_dir.mkdir(parents=True)

    builder = DataformWorkspaceBuilder(
        workspace=ws,
        output_dir=output_dir,
        write_credentials=False,
    )
    with caplog.at_level(logging.WARNING):
        builder._write_workflow_and_credentials(collected_vars={})

    assert not any("defaultAssertionDataset" in rec.message for rec in caplog.records)


def test_setup_workflow_disabled_assertions_skips_fallback_warning(
    tmp_path: pathlib.Path,
    mock_config_content: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
) -> None:
    mock_config_content["data"]["assertionsEnabled"] = False
    ws = WorkspaceResolver.resolve(
        GlobalConfig.model_validate(mock_config_content),
        config_dir=tmp_path,
    )
    output_dir = tmp_path / "output_disabled_assertions"
    output_dir.mkdir(parents=True)

    builder = DataformWorkspaceBuilder(
        workspace=ws,
        output_dir=output_dir,
        write_credentials=False,
    )
    with caplog.at_level(logging.WARNING):
        builder._write_workflow_and_credentials(collected_vars={})

    assert not any("defaultAssertionDataset" in rec.message for rec in caplog.records)


def test_setup_workflow_custom_assertions_file_still_warns_on_fallback(
    tmp_path: pathlib.Path,
    mock_config_content: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
) -> None:
    mock_config_content["data"]["assertionsEnabled"] = False
    ws = WorkspaceResolver.resolve(
        GlobalConfig.model_validate(mock_config_content),
        config_dir=tmp_path,
    )
    output_dir = tmp_path / "output_custom_sqlx_assertions"
    output_dir.mkdir(parents=True)
    custom_sqlx = tmp_path / "assertions.sqlx"
    custom_sqlx.write_text('config { type: "assertion" } SELECT 1 WHERE FALSE', encoding="utf-8")

    builder = DataformWorkspaceBuilder(
        workspace=ws,
        output_dir=output_dir,
        assertions_path=custom_sqlx,
        write_credentials=False,
    )
    with caplog.at_level(logging.WARNING):
        builder._write_workflow_and_credentials(collected_vars={})

    assert any("defaultAssertionDataset" in rec.message for rec in caplog.records)


def test_setup_workflow_custom_assertion_dataset_from_data_config(
    tmp_path: pathlib.Path,
    mock_config_content: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
) -> None:
    mock_config_content["data"]["defaultAssertionDataset"] = "custom_assertions"
    ws = WorkspaceResolver.resolve(
        GlobalConfig.model_validate(mock_config_content),
        config_dir=tmp_path,
    )
    output_dir = tmp_path / "output_custom_ds"
    output_dir.mkdir(parents=True)

    builder = DataformWorkspaceBuilder(
        workspace=ws,
        output_dir=output_dir,
        write_credentials=False,
    )
    with caplog.at_level(logging.WARNING):
        builder._write_workflow_and_credentials(collected_vars={})

    dest_settings = output_dir / "workflow_settings.yaml"
    assert dest_settings.exists()
    settings = yaml.safe_load(dest_settings.read_text(encoding="utf-8"))
    assert settings["defaultAssertionDataset"] == "custom_assertions"
    assert not any("defaultAssertionDataset" in rec.message for rec in caplog.records)


def test_dataform_target_settings_rejects_assertion_dataset(
    mock_config_content: dict[str, Any],
) -> None:
    mock_config_content["deployment"] = {
        "targets": [
            {
                "type": "dataform",
                "enabled": True,
                "targetSettings": {
                    "repositoryProjectId": "test-proj",
                    "repositoryRegion": "us-central1",
                    "repositoryName": "repo",
                    "workspaceName": "ws",
                    "defaultAssertionDataset": "target_specific_assertions",
                },
            }
        ]
    }
    with pytest.raises(ValueError, match="defaultAssertionDataset"):
        GlobalConfig.model_validate(mock_config_content)


def test_generate_config_js_content_resolves_omitted_dependency_tables_across_settings_formats(
    tmp_path: pathlib.Path,
) -> None:
    """Verifies FlatProductBuilder resolves omitted manifest dependency tables from list-rooted
    upstream default settings (e.g. SFDC foundation).
    """
    ns_root = tmp_path / "custom_ns"
    _write_custom_ns_foundation_builders(ns_root)
    _write_yaml(
        ns_root / "sfdc" / "foundations" / "sfdc" / "manifest.yaml",
        {"category": "foundation", "builder": "sfdc_foundation"},
    )
    _write_yaml(
        ns_root / "sfdc" / "foundations" / "sfdc" / "table_settings.default.yaml",
        [
            {"source": {"tableName": "Account"}, "target": {"tableName": "accounts"}},
            {"source": {"tableName": "Opportunity"}, "target": {"tableName": "opportunities"}},
        ],
    )
    _write_yaml(
        ns_root / "sfdc" / "products" / "test_product" / "manifest.yaml",
        {
            "category": "source_aligned_product",
            "builder": "flat_product",
            "dependencies": {
                "sfdc_foundation": {"modulePath": "custom_ns.sfdc.foundations.sfdc"},
            },
        },
    )
    _write_yaml(
        ns_root / "sfdc" / "products" / "test_product" / "table_settings.default.yaml",
        {"opps_summary": {"enabled": True, "materializationType": "TABLE"}},
    )

    cat = ModuleCatalog.from_workspace_namespaces([("custom_ns", ns_root)])
    cfg = GlobalConfig.model_validate(
        {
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
                            "moduleId": "sfdc_fnd",
                            "modulePath": "custom_ns.sfdc.foundations.sfdc",
                            "dataSourceId": "raw_ds",
                            "dataTargetId": "fnd_ds",
                        }
                    ],
                    "product": [
                        {
                            "moduleId": "test_product",
                            "modulePath": "custom_ns.sfdc.products.test_product",
                            "dependencyBindings": {"sfdc_foundation": "sfdc_fnd"},
                            "dataTargetId": "prod_ds",
                        }
                    ],
                },
            }
        }
    )
    ws = WorkspaceResolver.resolve(cfg, config_dir=tmp_path, module_catalog=cat)
    ctx = BuildContext(
        output_dir=tmp_path / "output",
        workspace=ws,
        staged_includes={},
    )
    ws.products[0].execute_build(ctx)

    prod_entries = ctx.config_entries[ConfigModuleCategory.PRODUCT.value]
    tables = [v.value for v in prod_entries["test_product"]["sources"]["sfdc_foundation"]["tables"]]
    assert tables == ["accounts", "opportunities"]


def test_generate_config_js_content_skips_inactive_version_scoped_dependencies(
    tmp_path: pathlib.Path,
) -> None:
    """Verifies product config entries omit inactive version-scoped dependencies."""
    ns_root = tmp_path / "custom_ns"
    _write_custom_ns_foundation_builders(ns_root)
    _write_yaml(
        ns_root / "sap" / "foundations" / "sap" / "manifest.yaml",
        {"category": "foundation", "builder": "sap_foundation"},
    )
    _write_yaml(
        ns_root / "sap" / "foundations" / "sap" / "table_settings.default.yaml",
        {
            "common": [{"source": {"tableName": "ska1"}}],
            "s4": [{"source": {"tableName": "acdoca"}}],
        },
    )
    _write_yaml(
        ns_root / "sap" / "products" / "general_ledger_accounts" / "manifest.yaml",
        {
            "category": "source_aligned_product",
            "builder": "sap_product",
            "dependencies": {
                "sapModule": {
                    "modulePath": "custom_ns.sap.foundations.sap",
                    "supportedVersions": ["ecc", "s4"],
                    "tables": {"common": ["ska1"]},
                }
            },
        },
    )
    _write_yaml(
        ns_root / "sap" / "products" / "general_ledger_accounts" / "table_settings.default.yaml",
        {"common": {"general_ledger_accounts": {"enabled": True}}},
    )
    _write_yaml(
        ns_root / "sap" / "products" / "universal_journal" / "manifest.yaml",
        {
            "category": "source_aligned_product",
            "builder": "sap_product",
            "dependencies": {
                "sapModule": {
                    "modulePath": "custom_ns.sap.foundations.sap",
                    "supportedVersions": ["s4"],
                    "tables": {"s4": ["acdoca"]},
                }
            },
        },
    )
    _write_yaml(
        ns_root / "sap" / "products" / "universal_journal" / "table_settings.default.yaml",
        {"s4": {"universal_journal_entry_line_items": {"enabled": True}}},
    )
    _write_yaml(
        ns_root / "sap" / "products" / "financial_statements" / "manifest.yaml",
        {
            "category": "consumption_product",
            "builder": "sap_product",
            "dependencies": {
                "sapGeneralLedgerAccounts": {
                    "modulePath": "custom_ns.sap.products.general_ledger_accounts",
                    "tables": ["general_ledger_accounts"],
                },
                "sapUniversalJournal": {
                    "supportedVersions": ["s4"],
                    "modulePath": "custom_ns.sap.products.universal_journal",
                    "tables": ["universal_journal_entry_line_items"],
                },
                "sapGeneralLedgerItems": {
                    "supportedVersions": ["ecc"],
                    "modulePath": "custom_ns.sap.products.general_ledger_items",
                    "tables": ["general_ledger_line_items"],
                },
            },
        },
    )
    _write_yaml(
        ns_root / "sap" / "products" / "financial_statements" / "table_settings.default.yaml",
        {"s4": {"financial_statements": {"enabled": True}}},
    )
    fin_def = (
        ns_root
        / "sap"
        / "products"
        / "financial_statements"
        / "definitions"
        / "s4"
        / "financial_statements.js"
    )
    fin_def.parent.mkdir(parents=True, exist_ok=True)
    fin_def.write_text("// s4 def\n", encoding="utf-8")

    cat = ModuleCatalog.from_workspace_namespaces([("custom_ns", ns_root)])
    config_dict = {
        "data": {
            "bigQueryLocation": "US",
            "datasets": [
                {"id": "raw_ds", "projectId": "raw-proj", "datasetId": "raw_sap"},
                {"id": "fnd_ds", "projectId": "tgt-proj", "datasetId": "fnd_sap"},
                {"id": "prod_ds", "projectId": "tgt-proj", "datasetId": "prod_sap"},
            ],
            "modules": {
                "foundation": [
                    {
                        "moduleId": "sap_fnd_s4",
                        "modulePath": "custom_ns.sap.foundations.sap",
                        "dataSourceId": "raw_ds",
                        "dataTargetId": "fnd_ds",
                        "moduleSettings": {"sapVersion": "s4", "mandt": "100"},
                    }
                ],
                "product": [
                    {
                        "moduleId": "sap_gl_accounts",
                        "modulePath": "custom_ns.sap.products.general_ledger_accounts",
                        "dataTargetId": "prod_ds",
                        "dependencyBindings": {"sapModule": "sap_fnd_s4"},
                    },
                    {
                        "moduleId": "sap_universal_journal",
                        "modulePath": "custom_ns.sap.products.universal_journal",
                        "dataTargetId": "prod_ds",
                        "dependencyBindings": {"sapModule": "sap_fnd_s4"},
                    },
                    {
                        "moduleId": "sap_financial_statements",
                        "modulePath": "custom_ns.sap.products.financial_statements",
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

    ws = WorkspaceResolver.resolve(
        GlobalConfig.model_validate(config_dict),
        config_dir=tmp_path,
        module_catalog=cat,
    )
    ctx = BuildContext(
        output_dir=tmp_path / "output",
        workspace=ws,
        staged_includes={},
    )
    fin_mod = next(p for p in ws.products if p.module_id == "sap_financial_statements")
    fin_mod.execute_build(ctx)

    prod_entries = ctx.config_entries[ConfigModuleCategory.PRODUCT.value]
    fin_sources = prod_entries["sap_financial_statements"]["sources"]
    assert set(fin_sources.keys()) == {"sapGeneralLedgerAccounts", "sapUniversalJournal"}
    assert "sapGeneralLedgerItems" not in fin_sources


def test_generate_config_js_content_populates_catalog_tables_when_manifest_omits_list(
    tmp_path: pathlib.Path,
) -> None:
    """Bound catalog sources receive discovered catalog tables when manifest omits explicit list."""
    ns_root = tmp_path / "custom_ns"
    _write_yaml(
        ns_root / "sap_bdc" / "products" / "sales_performance" / "manifest.yaml",
        {
            "category": "consumption_product",
            "builder": "flat_product",
            "dependencies": {
                "bdcSales": {"modulePath": "bdc_cat.sales"},
            },
        },
    )
    _write_yaml(
        ns_root / "sap_bdc" / "products" / "sales_performance" / "table_settings.default.yaml",
        {"sales_perf": {"enabled": True}},
    )

    cat = ModuleCatalog.from_workspace_namespaces([("custom_ns", ns_root)])
    config_dict = {
        "data": {
            "bigQueryLocation": "US",
            "datasets": [
                {"id": "prod_ds", "projectId": "tgt-proj", "datasetId": "prod_sales"},
            ],
            "modules": {
                "catalogs": [
                    {
                        "id": "bdc_cat",
                        "type": "lakehouse_delta_share",
                        "enabled": True,
                        "connectionSettings": {
                            "catalogId": "phys_bdc",
                            "projectId": "cat-proj",
                            "location": "US",
                        },
                    }
                ],
                "product": [
                    {
                        "moduleId": "sales_perf",
                        "modulePath": "custom_ns.sap_bdc.products.sales_performance",
                        "dataTargetId": "prod_ds",
                        "dependencyBindings": {"bdcSales": "bdc_cat.share1.sales"},
                    }
                ],
            },
        }
    }

    ws = WorkspaceResolver.resolve(
        GlobalConfig.model_validate(config_dict),
        config_dir=tmp_path,
        module_catalog=cat,
    )
    mock_cat_svc = mock.MagicMock(spec=CatalogService)
    resolved_mock = mock.MagicMock()
    resolved_mock.project_id = "cat-proj"
    resolved_mock.physical_dataset_id = "phys_bdc.share1.sales"
    mock_cat_svc.resolve_catalog_schema.return_value = resolved_mock
    mock_cat_svc.get_tables_for_module.return_value = {"SalesOrder", "CustomerDim"}

    ctx = BuildContext(
        output_dir=tmp_path / "output",
        workspace=ws,
        staged_includes={},
        catalog_service=mock_cat_svc,
    )
    ws.products[0].execute_build(ctx)

    prod_entries = ctx.config_entries[ConfigModuleCategory.PRODUCT.value]
    cat_tables = [v.value for v in prod_entries["sales_perf"]["sources"]["bdcSales"]["tables"]]
    assert cat_tables == ["customerdim", "salesorder"]


def test_standalone_custom_ns_rejects_cortex_sap_foundation_and_builds_kernel_product_builders(
    tmp_path: pathlib.Path,
) -> None:
    """Standalone non-`cortex` namespace fails at resolution on `builder: sap_foundation`, while
    `builder: sap_product`, `builder: flat_product`, and deprecated `builder: sap_bdc_product`
    resolve and build cleanly.
    """
    ns_root = tmp_path / "custom_ns"
    _write_yaml(
        ns_root / "sap" / "foundations" / "sap" / "manifest.yaml",
        {"category": "foundation", "builder": "sap_foundation"},
    )

    sap_prod_dir = ns_root / "sap" / "products" / "orders"
    (sap_prod_dir / "definitions" / "s4").mkdir(parents=True)
    _write_yaml(
        sap_prod_dir / "manifest.yaml",
        {
            "category": "source_aligned_product",
            "builder": "sap_product",
            "dependencies": {
                "sapModule": {
                    "modulePath": "cortex.sap.foundations.sap",
                    "supportedVersions": ["s4"],
                    "tables": {"s4": ["vbak"]},
                }
            },
        },
    )
    _write_yaml(
        sap_prod_dir / "table_settings.default.yaml",
        {"s4": {"orders": {"materializationType": "view"}}},
    )
    (sap_prod_dir / "definitions" / "s4" / "orders.js").write_text(
        "publish('orders').query(ctx => 'SELECT 1 AS id');\n",
        encoding="utf-8",
    )

    flat_prod_dir = ns_root / "analytics" / "products" / "flat_kpi"
    (flat_prod_dir / "definitions").mkdir(parents=True)
    _write_yaml(
        flat_prod_dir / "manifest.yaml",
        {"category": "consumption_product", "builder": "flat_product"},
    )
    _write_yaml(
        flat_prod_dir / "table_settings.default.yaml",
        {"flat_kpi": {"materializationType": "view"}},
    )
    (flat_prod_dir / "definitions" / "flat_kpi.js").write_text(
        "publish('flat_kpi').query(ctx => 'SELECT 1 AS kpi');\n",
        encoding="utf-8",
    )

    bdc_prod_dir = ns_root / "analytics" / "products" / "legacy_bdc"
    (bdc_prod_dir / "definitions").mkdir(parents=True)
    _write_yaml(
        bdc_prod_dir / "manifest.yaml",
        {"category": "consumption_product", "builder": "sap_bdc_product"},
    )
    _write_yaml(
        bdc_prod_dir / "table_settings.default.yaml",
        {"legacy_bdc": {"materializationType": "view"}},
    )
    (bdc_prod_dir / "definitions" / "legacy_bdc.js").write_text(
        "publish('legacy_bdc').query(ctx => 'SELECT 1 AS bdc');\n",
        encoding="utf-8",
    )

    # 1. `custom_ns` with `builder: sap_foundation` fails at resolution via ConfigLoader
    bad_cfg_path = tmp_path / "bad_config.yaml"
    _write_yaml(
        bad_cfg_path,
        {
            "buildEnvironment": {"buildProjectId": "p-build"},
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [{"name": "custom_ns", "path": str(ns_root)}],
                "datasets": [
                    {"id": "raw_ds", "projectId": "p", "datasetId": "raw"},
                    {"id": "cdc_ds", "projectId": "p", "datasetId": "cdc"},
                ],
                "modules": {
                    "foundations": [
                        {
                            "moduleId": "bad_fnd",
                            "modulePath": "custom_ns.sap.foundations.sap",
                            "dataSourceId": "raw_ds",
                            "dataTargetId": "cdc_ds",
                        }
                    ]
                },
            },
        },
    )
    bad_ws, bad_errors = ConfigLoader.load_and_resolve(bad_cfg_path)
    assert bad_ws is None or bad_ws.resolution_errors
    assert any("sap_foundation" in err for err in bad_errors), bad_errors

    # 2. `sap_product`, `flat_product`, and `sap_bdc_product` resolve & build cleanly
    good_cfg_path = tmp_path / "good_config.yaml"
    _write_yaml(
        good_cfg_path,
        {
            "buildEnvironment": {"buildProjectId": "p-build"},
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [{"name": "custom_ns", "path": str(ns_root)}],
                "datasets": [{"id": "tgt_ds", "projectId": "p", "datasetId": "tgt"}],
                "modules": {
                    "catalogs": [
                        {
                            "id": "sap_cdc_hub",
                            "type": "analytics_hub",
                            "connectionSettings": {
                                "projectId": "p-hub",
                                "datasetId": "sap_cdc",
                            },
                            "bindsNamespaces": ["cortex.sap.foundations.sap"],
                            "variants": {"sap": "s4"},
                            "inlineTableSettings": {"tables": ["vbak"]},
                        }
                    ],
                    "products": [
                        {
                            "moduleId": "p_orders",
                            "modulePath": "custom_ns.sap.products.orders",
                            "dataTargetId": "tgt_ds",
                            "dependencyBindings": {"sapModule": "sap_cdc_hub"},
                        },
                        {
                            "moduleId": "p_flat",
                            "modulePath": "custom_ns.analytics.products.flat_kpi",
                            "dataTargetId": "tgt_ds",
                        },
                        {
                            "moduleId": "p_bdc",
                            "modulePath": "custom_ns.analytics.products.legacy_bdc",
                            "dataTargetId": "tgt_ds",
                        },
                    ],
                },
            },
        },
    )
    with pytest.warns(DeprecationWarning, match="flat_product"):
        good_ws, good_errors = ConfigLoader.load_and_resolve(good_cfg_path)
    assert good_errors == [], good_errors
    assert good_ws is not None

    out_dir = tmp_path / "dist_custom_ns"
    assert (
        DataformWorkspaceBuilder(
            workspace=good_ws,
            output_dir=out_dir,
            write_credentials=False,
        ).build()
        is True
    )
    emitted_js = {p.name for p in (out_dir / "definitions").rglob("*.js")}
    assert {"orders.js", "flat_kpi.js", "legacy_bdc.js"} <= emitted_js

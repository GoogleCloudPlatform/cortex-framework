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

"""Tests for tools/deploy.py."""

import pathlib
from typing import Any
from unittest import mock

import pytest

from common.errors import CortexGcpError
from tests.external.tools._fixtures import (
    DATAFORM_DEPLOYMENT,
    GIT_DEPLOYMENT,
    make_global_config,
)
from tools.deploy import main


def test_main_missing_config(tmp_path: pathlib.Path) -> None:
    config_file = tmp_path / "nonexistent.yaml"
    with pytest.raises(SystemExit) as exc:
        main(["--config", str(config_file), "--disable-telemetry"])
    assert exc.value.code == 1


def test_main_rejects_removed_reconcile_security_flag() -> None:
    with pytest.raises(SystemExit) as exc:
        main(["--reconcile-security", "--disable-telemetry"])
    assert exc.value.code == 2


@pytest.mark.parametrize("deployment", [GIT_DEPLOYMENT, None])
@pytest.mark.parametrize("extra_args", [[], ["--enable-apis"], ["--create-datasets"]])
@mock.patch("common.deployers.git.deployer.GitDeployer.deploy", return_value=True)
@mock.patch("common.deployers.dataform.deployer.warn_partition_drift")
@mock.patch("common.services.gcp_environment_checker.BigQueryManager")
@mock.patch("common.services.gcp_environment_checker.ServiceUsageClient")
@mock.patch("tools.deploy.ConfigLoader")
def test_main_without_cloud_targets_skips_gcp_preflight(
    mock_loader_cls: mock.MagicMock,
    mock_su_cls: mock.MagicMock,
    mock_bq_cls: mock.MagicMock,
    mock_drift: mock.MagicMock,
    mock_git_deploy: mock.MagicMock,
    tmp_path: pathlib.Path,
    deployment: dict[str, Any] | None,
    extra_args: list[str],
) -> None:
    config_file = tmp_path / "config.yaml"
    config_file.touch()
    mock_workspace = mock.MagicMock()
    mock_workspace.global_config = make_global_config(deployment)
    mock_loader_cls.load_and_resolve.return_value = (mock_workspace, [])

    main(["--config", str(config_file), "--disable-telemetry", *extra_args])

    mock_su_cls.return_value.is_api_enabled.assert_not_called()
    mock_bq_cls.return_value.get_dataset.assert_not_called()
    mock_drift.assert_not_called()
    if deployment is not None:
        mock_git_deploy.assert_called_once()


@pytest.mark.parametrize("flag", ["--create-datasets", "--enable-apis"])
@mock.patch("common.deployers.git.deployer.GitDeployer.deploy", return_value=True)
@mock.patch("tools.deploy.ConfigLoader")
def test_main_git_only_logs_one_warning_when_provisioning_flag_ignored(
    mock_loader_cls: mock.MagicMock,
    mock_git_deploy: mock.MagicMock,
    tmp_path: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
    flag: str,
) -> None:
    config_file = tmp_path / "config.yaml"
    config_file.touch()
    mock_workspace = mock.MagicMock()
    mock_workspace.global_config = make_global_config(GIT_DEPLOYMENT)
    mock_loader_cls.load_and_resolve.return_value = (mock_workspace, [])

    main(["--config", str(config_file), "--disable-telemetry", flag])

    warning_lines = [line for line in capsys.readouterr().out.splitlines() if "WARNING" in line]
    assert len(warning_lines) == 1
    assert flag in warning_lines[0]
    assert "no effect" in warning_lines[0]
    mock_git_deploy.assert_called_once()


@mock.patch("common.deployers.dataform.deployer.DataformDeployer.deploy", return_value=True)
@mock.patch("common.deployers.dataform.deployer.warn_partition_drift")
@mock.patch("common.services.gcp_environment_checker.BigQueryManager")
@mock.patch("common.services.gcp_environment_checker.ServiceUsageClient")
@mock.patch("tools.deploy.ConfigLoader")
def test_main_dataform_target_checks_targets_only(
    mock_loader_cls: mock.MagicMock,
    mock_su_cls: mock.MagicMock,
    mock_bq_cls: mock.MagicMock,
    mock_drift: mock.MagicMock,
    mock_df_deploy: mock.MagicMock,
    tmp_path: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config_file = tmp_path / "config.yaml"
    config_file.touch()
    mock_workspace = mock.MagicMock()
    mock_workspace.global_config = make_global_config(DATAFORM_DEPLOYMENT)
    mock_loader_cls.load_and_resolve.return_value = (mock_workspace, [])

    mock_su_cls.return_value.is_api_enabled.return_value = True
    mock_bq_cls.return_value.get_dataset.return_value = mock.Mock(location="US")
    mock_bq_cls.return_value.is_dataset_in_location.return_value = True

    main(
        [
            "--config",
            str(config_file),
            "--disable-telemetry",
            "--enable-apis",
            "--create-datasets",
        ]
    )

    api_calls = {
        (c.args[0], c.args[1]) for c in mock_su_cls.return_value.is_api_enabled.call_args_list
    }
    assert api_calls == {
        ("proj-tgt", "bigquery.googleapis.com"),
        ("proj-df", "dataform.googleapis.com"),
    }
    ds_calls = {(c.args[0], c.args[1]) for c in mock_bq_cls.return_value.get_dataset.call_args_list}
    assert ds_calls == {("proj-tgt", "ds_tgt"), ("proj-tgt", "dataform_assertions")}
    mock_drift.assert_called_once()
    mock_df_deploy.assert_called_once()
    warning_lines = [line for line in capsys.readouterr().out.splitlines() if "WARNING" in line]
    assert warning_lines == []


@mock.patch("common.deployers.dataform.deployer.DataformDeployer.deploy")
@mock.patch("tools.deploy.GcpEnvironmentChecker")
@mock.patch("tools.deploy.ConfigLoader")
def test_main_env_check_failure_stops_before_deploy(
    mock_loader_cls: mock.MagicMock,
    mock_checker_cls: mock.MagicMock,
    mock_df_deploy: mock.MagicMock,
    tmp_path: pathlib.Path,
) -> None:
    config_file = tmp_path / "config.yaml"
    config_file.touch()
    mock_workspace = mock.MagicMock()
    mock_workspace.global_config = make_global_config(DATAFORM_DEPLOYMENT)
    mock_loader_cls.load_and_resolve.return_value = (mock_workspace, [])
    mock_checker_cls.return_value.validate_deployment_targets.side_effect = CortexGcpError(
        "Target check failed"
    )

    with pytest.raises(SystemExit) as exc:
        main(["--config", str(config_file), "--disable-telemetry"])

    assert exc.value.code == 1
    mock_df_deploy.assert_not_called()


@mock.patch("common.deployers.dataform.deployer.DataformDeployer.deploy", return_value=True)
@mock.patch("common.deployers.dataform.deployer.GcpEnvironmentChecker")
@mock.patch("common.deployers.dataform.deployer.warn_partition_drift")
@mock.patch("common.services.gcp_environment_checker.BigQueryManager")
@mock.patch("common.services.gcp_environment_checker.ServiceUsageClient")
@mock.patch("builtins.input")
@mock.patch("tools.deploy.ConfigLoader")
def test_main_provisioning_flags_reach_the_dataform_target_checks(
    mock_loader_cls: mock.MagicMock,
    mock_input: mock.MagicMock,
    mock_su_cls: mock.MagicMock,
    mock_bq_cls: mock.MagicMock,
    mock_drift: mock.MagicMock,
    mock_deployer_checker_cls: mock.MagicMock,
    mock_df_deploy: mock.MagicMock,
    tmp_path: pathlib.Path,
) -> None:
    config_file = tmp_path / "config.yaml"
    config_file.touch()
    mock_workspace = mock.MagicMock()
    mock_workspace.global_config = make_global_config(DATAFORM_DEPLOYMENT)
    mock_loader_cls.load_and_resolve.return_value = (mock_workspace, [])

    mock_su = mock_su_cls.return_value
    mock_su.is_api_enabled.return_value = False
    mock_su.enable_api.return_value = True
    mock_bq = mock_bq_cls.return_value
    created: set[tuple[str, str]] = set()

    def get_dataset(proj: str, ds: str) -> object | None:
        return mock.Mock(location="US") if (proj, ds) in created else None

    def create_dataset(proj: str, ds: str, location: str) -> bool:
        created.add((proj, ds))
        return True

    mock_bq.get_dataset.side_effect = get_dataset
    mock_bq.create_dataset.side_effect = create_dataset
    mock_bq.is_dataset_in_location.return_value = True

    main(
        [
            "--config",
            str(config_file),
            "--disable-telemetry",
            "--enable-apis",
            "--create-datasets",
        ]
    )

    # Nothing prompts: the Dataform deployer ran its checks on the CLI's checker, which
    # carries the flags, instead of building its own.
    mock_input.assert_not_called()
    mock_deployer_checker_cls.assert_not_called()
    assert {c.args for c in mock_su.enable_api.call_args_list} == {
        ("proj-tgt", "bigquery.googleapis.com"),
        ("proj-df", "dataform.googleapis.com"),
    }
    assert created == {("proj-tgt", "ds_tgt"), ("proj-tgt", "dataform_assertions")}
    mock_df_deploy.assert_called_once()


@pytest.mark.parametrize(("extra_args", "auto_approve"), [([], False), (["--yes"], True)])
@mock.patch("common.deployers.factories.GitDeployer")
@mock.patch("tools.deploy.ConfigLoader")
def test_main_yes_flag_reaches_the_git_deployer(
    mock_loader_cls: mock.MagicMock,
    mock_git_cls: mock.MagicMock,
    tmp_path: pathlib.Path,
    extra_args: list[str],
    auto_approve: bool,
) -> None:
    config_file = tmp_path / "config.yaml"
    config_file.touch()
    mock_workspace = mock.MagicMock()
    mock_workspace.global_config = make_global_config(GIT_DEPLOYMENT)
    mock_loader_cls.load_and_resolve.return_value = (mock_workspace, [])
    mock_git_cls.return_value.deploy.return_value = True

    main(["--config", str(config_file), "--disable-telemetry", *extra_args])

    mock_git_cls.assert_called_once_with(auto_approve=auto_approve)
    mock_git_cls.return_value.deploy.assert_called_once()


@mock.patch("tools.deploy.telemetry_logger.EventLogger.wait_for_telemetry")
@mock.patch("tools.deploy.DeploymentOrchestrator")
@mock.patch("tools.deploy.ConfigLoader")
def test_main_short_config_and_flushes_telemetry_on_failure(
    mock_loader_cls: mock.MagicMock,
    mock_orchestrator_cls: mock.MagicMock,
    mock_wait_telemetry: mock.MagicMock,
    tmp_path: pathlib.Path,
) -> None:
    """Verifies `-c` shorthand and guaranteed `wait_for_telemetry()` flush when deployment fails."""
    config_file = tmp_path / "config.yaml"
    config_file.touch()
    mock_workspace = mock.MagicMock()
    mock_workspace.global_config = make_global_config(GIT_DEPLOYMENT)
    mock_loader_cls.load_and_resolve.return_value = (mock_workspace, [])
    mock_orchestrator_cls.return_value.execute_deployments.return_value = False

    with pytest.raises(SystemExit) as exc:
        main(["-c", str(config_file), "--disable-telemetry"])

    assert exc.value.code == 1
    mock_loader_cls.load_and_resolve.assert_called_once_with(config_file)
    mock_wait_telemetry.assert_called_once()


@mock.patch("common.deployers.git.deployer.GitDeployer.deploy", return_value=True)
@mock.patch("tools.deploy.ConfigLoader")
def test_main_assertions_flag_emits_deprecation_warning(
    mock_loader_cls: mock.MagicMock,
    mock_git_deploy: mock.MagicMock,
    tmp_path: pathlib.Path,
) -> None:
    """Verifies deprecated `--assertions` on `cortex-deploy` emits `DeprecationWarning`."""
    config_file = tmp_path / "config.yaml"
    config_file.touch()
    assertions_file = tmp_path / "assertions.sqlx"
    assertions_file.touch()
    mock_workspace = mock.MagicMock()
    mock_workspace.global_config = make_global_config(GIT_DEPLOYMENT)
    mock_loader_cls.load_and_resolve.return_value = (mock_workspace, [])

    with pytest.warns(DeprecationWarning, match="--assertions"):
        main(
            [
                "-c",
                str(config_file),
                "--assertions",
                str(assertions_file),
                "--disable-telemetry",
            ]
        )

    mock_git_deploy.assert_called_once()

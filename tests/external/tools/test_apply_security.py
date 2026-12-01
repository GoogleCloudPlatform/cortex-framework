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

"""Tests for tools/apply_security.py."""

from __future__ import annotations

import pathlib
from unittest import mock

import pytest
from google.api_core import exceptions as api_exceptions
from google.cloud import bigquery

from common.errors import CortexGcpError
from common.schemas.config_schema import GlobalConfig
from common.schemas.enums import MaterializationType
from common.schemas.table_settings_schema import ProductTableItem
from tests.external.tools._fixtures import DATAFORM_DEPLOYMENT, make_global_config
from tools.apply_security import main

TAG_PII = "projects/sec-proj/locations/us/taxonomies/100/policyTags/200"


def _make_governed_config(*, enabled: bool = True) -> GlobalConfig:
    base = make_global_config(DATAFORM_DEPLOYMENT).model_dump(by_alias=True)
    base["data"]["security"] = {
        "enabled": enabled,
        "policyTags": {"pii_email": TAG_PII},
    }
    return GlobalConfig.model_validate(base)


@mock.patch("tools.apply_security.EventLogger.wait_for_telemetry")
def test_main_missing_config_exits_and_flushes_telemetry(
    mock_wait_telemetry: mock.MagicMock,
    tmp_path: pathlib.Path,
) -> None:
    config_file = tmp_path / "nonexistent.yaml"
    with pytest.raises(SystemExit) as exc:
        main(["--config", str(config_file), "--disable-telemetry"])
    assert exc.value.code == 1
    mock_wait_telemetry.assert_called_once()


@mock.patch("tools.apply_security.ConfigLoader")
def test_main_rejects_dry_run_combined_with_enable_apis(
    mock_loader_cls: mock.MagicMock,
    tmp_path: pathlib.Path,
) -> None:
    config_file = tmp_path / "config.yaml"
    config_file.touch()
    with pytest.raises(SystemExit) as exc:
        main(["-c", str(config_file), "--dry-run", "--enable-apis", "--disable-telemetry"])
    assert exc.value.code == 1
    mock_loader_cls.load_and_resolve.assert_not_called()


@mock.patch("tools.apply_security.ConfigLoader")
def test_main_validation_errors_exit_1(
    mock_loader_cls: mock.MagicMock,
    tmp_path: pathlib.Path,
) -> None:
    config_file = tmp_path / "config.yaml"
    config_file.touch()
    mock_loader_cls.load_and_resolve.return_value = (None, ["invalid policyTag"])
    with pytest.raises(SystemExit) as exc:
        main(["-c", str(config_file), "--disable-telemetry"])
    assert exc.value.code == 1


@mock.patch("tools.apply_security.SecuritySchemaReconciler")
@mock.patch("tools.apply_security.GcpEnvironmentChecker")
@mock.patch("tools.apply_security.ConfigLoader")
def test_main_noops_without_gcp_calls_when_security_absent(
    mock_loader_cls: mock.MagicMock,
    mock_checker_cls: mock.MagicMock,
    mock_reconciler_cls: mock.MagicMock,
    tmp_path: pathlib.Path,
) -> None:
    config_file = tmp_path / "config.yaml"
    config_file.touch()
    mock_workspace = mock.MagicMock()
    mock_workspace.global_config = make_global_config(DATAFORM_DEPLOYMENT)
    mock_loader_cls.load_and_resolve.return_value = (mock_workspace, [])

    main(["-c", str(config_file), "--disable-telemetry"])

    mock_checker_cls.assert_not_called()
    mock_reconciler_cls.assert_not_called()


@mock.patch("tools.apply_security.SecuritySchemaReconciler")
@mock.patch("tools.apply_security.GcpEnvironmentChecker")
@mock.patch("tools.apply_security.ConfigLoader")
def test_main_preflight_failure_stops_before_reconciler(
    mock_loader_cls: mock.MagicMock,
    mock_checker_cls: mock.MagicMock,
    mock_reconciler_cls: mock.MagicMock,
    tmp_path: pathlib.Path,
) -> None:
    config_file = tmp_path / "config.yaml"
    config_file.touch()
    mock_workspace = mock.MagicMock()
    mock_workspace.global_config = _make_governed_config(enabled=True)
    mock_loader_cls.load_and_resolve.return_value = (mock_workspace, [])
    mock_checker_cls.return_value.validate_security.side_effect = CortexGcpError(
        "Policy Tag does not exist"
    )

    with pytest.raises(SystemExit) as exc:
        main(["--config", str(config_file), "--disable-telemetry"])

    assert exc.value.code == 1
    mock_checker_cls.return_value.validate_apis.assert_not_called()
    mock_checker_cls.return_value.validate_security.assert_called_once_with(
        include_target_bigquery_apis=True
    )
    mock_reconciler_cls.assert_not_called()


@pytest.mark.parametrize(
    ("extra_flags", "expected_dry_run", "expected_enable_apis"),
    [
        (["--enable-apis"], False, True),
        (["--dry-run"], True, False),
    ],
)
@mock.patch("tools.apply_security.EventLogger.wait_for_telemetry")
@mock.patch("tools.apply_security.SecuritySchemaReconciler")
@mock.patch("tools.apply_security.GcpEnvironmentChecker")
@mock.patch("tools.apply_security.ConfigLoader")
def test_main_validates_preflight_and_runs_reconciler(
    mock_loader_cls: mock.MagicMock,
    mock_checker_cls: mock.MagicMock,
    mock_reconciler_cls: mock.MagicMock,
    mock_wait_telemetry: mock.MagicMock,
    tmp_path: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
    extra_flags: list[str],
    expected_dry_run: bool,
    expected_enable_apis: bool,
) -> None:
    config_file = tmp_path / "config.yaml"
    config_file.touch()
    mock_workspace = mock.MagicMock()
    mock_workspace.global_config = _make_governed_config(enabled=True)
    mock_loader_cls.load_and_resolve.return_value = (mock_workspace, [])
    mock_reconciler_cls.return_value.reconcile_workspace_policy_tags.return_value = 3

    main(["-c", str(config_file), "--disable-telemetry", *extra_flags])

    mock_checker_cls.assert_called_once_with(
        mock_workspace.global_config,
        enable_apis=expected_enable_apis,
        workspace=mock_workspace,
        dry_run=expected_dry_run,
    )
    checker = mock_checker_cls.return_value
    checker.validate_apis.assert_not_called()
    checker.validate_security.assert_called_once_with(include_target_bigquery_apis=True)
    mock_reconciler_cls.assert_called_once_with(bq_manager=checker.bq_manager)
    mock_reconciler_cls.return_value.reconcile_workspace_policy_tags.assert_called_once_with(
        mock_workspace,
        dry_run=expected_dry_run,
    )
    mock_wait_telemetry.assert_called_once()
    output = capsys.readouterr().out
    if expected_dry_run:
        assert "[DRY-RUN]" in output and "3 table(s) would be updated" in output
    else:
        assert "3 table(s) updated" in output


@mock.patch("tools.apply_security.SecuritySchemaReconciler")
@mock.patch("tools.apply_security.GcpEnvironmentChecker")
@mock.patch("tools.apply_security.ConfigLoader")
def test_main_runs_teardown_when_global_security_disabled(
    mock_loader_cls: mock.MagicMock,
    mock_checker_cls: mock.MagicMock,
    mock_reconciler_cls: mock.MagicMock,
    tmp_path: pathlib.Path,
) -> None:
    config_file = tmp_path / "config.yaml"
    config_file.touch()
    mock_workspace = mock.MagicMock()
    mock_workspace.global_config = _make_governed_config(enabled=False)
    mock_loader_cls.load_and_resolve.return_value = (mock_workspace, [])
    mock_reconciler_cls.return_value.reconcile_workspace_policy_tags.return_value = 2

    main(["--config", str(config_file), "--disable-telemetry"])

    checker = mock_checker_cls.return_value
    checker.validate_apis.assert_not_called()
    checker.validate_security.assert_called_once_with(include_target_bigquery_apis=True)
    mock_reconciler_cls.return_value.reconcile_workspace_policy_tags.assert_called_once_with(
        mock_workspace,
        dry_run=False,
    )


@pytest.mark.parametrize(
    ("api_error", "expected_msg_part", "expected_hint_part"),
    [
        (
            api_exceptions.BadRequest(
                "Policy tag belongs to a different organization than the target table."
            ),
            "Failed to update column policy tags on 'p.d.orders'",
            "Hint: Verify that every configured Policy Tag belongs to the same Google Cloud "
            "organization and BigQuery location",
        ),
        (
            api_exceptions.RetryError(
                "Deadline exceeded during tables.patch",
                cause=api_exceptions.ServiceUnavailable("503"),
            ),
            "BigQuery API error while updating column policy tags on 'p.d.orders'",
            "Hint: Verify BigQuery API availability, network connectivity, and permissions",
        ),
    ],
)
@mock.patch("tools.apply_security.GcpEnvironmentChecker")
@mock.patch("tools.apply_security.ConfigLoader")
def test_main_reconciler_gcp_error_logs_clean_hint_without_traceback(
    mock_loader_cls: mock.MagicMock,
    mock_checker_cls: mock.MagicMock,
    tmp_path: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
    api_error: Exception,
    expected_msg_part: str,
    expected_hint_part: str,
) -> None:
    config_file = tmp_path / "config.yaml"
    config_file.touch()

    base = make_global_config(DATAFORM_DEPLOYMENT).model_dump(by_alias=True)
    base["data"]["datasets"] = [{"id": "ds_tgt", "projectId": "p", "datasetId": "d"}]
    base["data"]["modules"] = {
        "products": [
            {
                "moduleId": "mod_orders",
                "modulePath": "cortex.generic.products.orders",
                "dataTargetId": "ds_tgt",
            }
        ]
    }
    base["data"]["security"] = {
        "enabled": True,
        "policyTags": {"pii_email": TAG_PII},
        "domainRules": [
            {
                "name": "cls_rule",
                "moduleIds": ["mod_orders"],
                "columnTags": [{"matchExact": ["buyer_email"], "policyTag": "pii_email"}],
            }
        ],
    }
    governed_cfg = GlobalConfig.model_validate(base)

    p_node = mock.MagicMock()
    p_node.enabled = True
    p_node.module_id = "mod_orders"
    p_node.module_path = "cortex.generic.products.orders"
    p_node.config = governed_cfg.data.modules.products[0]
    p_node.target_dataset = governed_cfg.data.datasets[0]
    p_node.effective_table_settings = {
        "orders": ProductTableItem(materializationType=MaterializationType.TABLE),
    }

    mock_workspace = mock.MagicMock()
    mock_workspace.global_config = governed_cfg
    mock_workspace.catalogs = ()
    mock_workspace.foundations = ()
    mock_workspace.products = (p_node,)
    mock_loader_cls.load_and_resolve.return_value = (mock_workspace, [])

    live_table = bigquery.Table("p.d.orders")
    live_table.schema = [bigquery.SchemaField("buyer_email", "STRING")]
    mock_bq_client = mock.MagicMock()
    mock_bq_client.get_table.return_value = live_table
    mock_bq_client.update_table.side_effect = api_error
    mock_checker_cls.return_value.bq_manager.get_client.return_value = mock_bq_client

    with pytest.raises(SystemExit) as exc:
        main(["--config", str(config_file), "--disable-telemetry"])

    assert exc.value.code == 1
    captured = capsys.readouterr()
    combined_output = captured.out + captured.err
    assert expected_msg_part in combined_output
    assert expected_hint_part in combined_output
    assert "Traceback" not in combined_output
    assert "Unexpected error" not in combined_output

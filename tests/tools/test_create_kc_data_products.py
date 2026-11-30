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

"""Unit tests for the `cortex-create-kc-data-products` (`cortex-kc-sync`) CLI tool."""

from __future__ import annotations

import pathlib
from unittest.mock import MagicMock, patch

import pytest

from common.errors import CortexDeployError
from tools import create_kc_data_products


def test_create_kc_data_products_main_short_config_and_enable_apis(
    tmp_path: pathlib.Path,
) -> None:
    """Verifies `-c` shorthand, `--enable-apis`, and `--disable-telemetry` wire into syncer."""
    config_path = tmp_path / "config.yaml"
    config_path.touch()

    mock_workspace = MagicMock()
    mock_syncer_instance = MagicMock()
    mock_syncer_cm = MagicMock()
    mock_syncer_cm.__enter__.return_value = mock_syncer_instance

    with (
        patch("tools.create_kc_data_products.TelemetryConsentManager.setup") as mock_consent,
        patch(
            "tools.create_kc_data_products.ConfigLoader.load_and_resolve",
            return_value=(mock_workspace, []),
        ) as mock_load,
        patch(
            "tools.create_kc_data_products.data_products_sync.DataProductsSyncer",
            return_value=mock_syncer_cm,
        ) as mock_syncer_cls,
        patch("tools.create_kc_data_products.EventLogger.wait_for_telemetry") as mock_wait,
    ):
        create_kc_data_products.main(
            [
                "-c",
                str(config_path),
                "--kc-project-id",
                "kc-proj",
                "--owner-email",
                "owner@example.com",
                "--enable-apis",
                "--disable-telemetry",
            ]
        )

        mock_consent.assert_called_once_with(True)
        mock_load.assert_called_once_with(config_path)
        mock_syncer_cls.assert_called_once_with(
            kc_project_id="kc-proj",
            workspace=mock_workspace,
            owner_email="owner@example.com",
            enable_apis=True,
            dry_run=False,
        )
        mock_syncer_instance.sync_data_products.assert_called_once()
        mock_wait.assert_called_once()


def test_create_kc_data_products_main_dry_run(tmp_path: pathlib.Path) -> None:
    """Verifies `--dry-run` forwards `dry_run=True` to `DataProductsSyncer`."""
    config_path = tmp_path / "config.yaml"
    config_path.touch()

    mock_workspace = MagicMock()
    mock_syncer_instance = MagicMock()
    mock_syncer_cm = MagicMock()
    mock_syncer_cm.__enter__.return_value = mock_syncer_instance

    with (
        patch("tools.create_kc_data_products.TelemetryConsentManager.setup"),
        patch(
            "tools.create_kc_data_products.ConfigLoader.load_and_resolve",
            return_value=(mock_workspace, []),
        ),
        patch(
            "tools.create_kc_data_products.data_products_sync.DataProductsSyncer",
            return_value=mock_syncer_cm,
        ) as mock_syncer_cls,
        patch("tools.create_kc_data_products.EventLogger.wait_for_telemetry") as mock_wait,
    ):
        create_kc_data_products.main(
            [
                "--config",
                str(config_path),
                "--owner-email",
                "owner@example.com",
                "--dry-run",
                "--disable-telemetry",
            ]
        )

        mock_syncer_cls.assert_called_once_with(
            kc_project_id=None,
            workspace=mock_workspace,
            owner_email="owner@example.com",
            enable_apis=False,
            dry_run=True,
        )
        mock_syncer_instance.sync_data_products.assert_called_once()
        mock_wait.assert_called_once()


def test_create_kc_data_products_main_exits_on_conflicting_dry_run_and_enable_apis(
    tmp_path: pathlib.Path,
) -> None:
    """Verifies combining `--dry-run` and `--enable-apis` exits with status code 1."""
    config_path = tmp_path / "config.yaml"
    config_path.touch()

    with (
        patch("tools.create_kc_data_products.TelemetryConsentManager.setup"),
        patch("tools.create_kc_data_products.EventLogger.wait_for_telemetry") as mock_wait,
        pytest.raises(SystemExit) as exc_info,
    ):
        create_kc_data_products.main(
            [
                "--config",
                str(config_path),
                "--owner-email",
                "owner@example.com",
                "--dry-run",
                "--enable-apis",
                "--disable-telemetry",
            ]
        )

    assert exc_info.value.code == 1
    mock_wait.assert_called_once()


def test_create_kc_data_products_deprecated_data_modules_root_directory_warns(
    tmp_path: pathlib.Path,
) -> None:
    """Verifies deprecated `--data-modules-root-directory` emits standardized DeprecationWarning."""
    config_path = tmp_path / "config.yaml"
    config_path.touch()

    mock_workspace = MagicMock()
    mock_syncer_instance = MagicMock()
    mock_syncer_cm = MagicMock()
    mock_syncer_cm.__enter__.return_value = mock_syncer_instance

    with (
        patch("tools.create_kc_data_products.TelemetryConsentManager.setup"),
        patch(
            "tools.create_kc_data_products.ConfigLoader.load_and_resolve",
            return_value=(mock_workspace, []),
        ),
        patch(
            "tools.create_kc_data_products.data_products_sync.DataProductsSyncer",
            return_value=mock_syncer_cm,
        ),
        patch("tools.create_kc_data_products.EventLogger.wait_for_telemetry"),
        pytest.warns(DeprecationWarning, match="--data-modules-root-directory"),
    ):
        create_kc_data_products.main(
            [
                "--config",
                str(config_path),
                "--owner-email",
                "owner@example.com",
                "--data-modules-root-directory",
                str(tmp_path),
                "--disable-telemetry",
            ]
        )


def test_create_kc_data_products_handles_cortex_deploy_error_without_traceback(
    tmp_path: pathlib.Path,
) -> None:
    """Verifies `CortexDeployError` logs via `logger.error` (not `logger.exception`) and exits 1."""
    config_path = tmp_path / "config.yaml"
    config_path.touch()

    mock_workspace = MagicMock()
    mock_syncer_instance = MagicMock()
    mock_syncer_instance.sync_data_products.side_effect = CortexDeployError(
        "Failed to sync 1 data product(s)"
    )
    mock_syncer_cm = MagicMock()
    mock_syncer_cm.__enter__.return_value = mock_syncer_instance

    with (
        patch("tools.create_kc_data_products.TelemetryConsentManager.setup"),
        patch(
            "tools.create_kc_data_products.ConfigLoader.load_and_resolve",
            return_value=(mock_workspace, []),
        ),
        patch(
            "tools.create_kc_data_products.data_products_sync.DataProductsSyncer",
            return_value=mock_syncer_cm,
        ),
        patch("tools.create_kc_data_products.logger") as mock_logger,
        patch("tools.create_kc_data_products.EventLogger.wait_for_telemetry") as mock_wait,
        pytest.raises(SystemExit) as exc_info,
    ):
        create_kc_data_products.main(
            [
                "--config",
                str(config_path),
                "--owner-email",
                "owner@example.com",
                "--disable-telemetry",
            ]
        )

    assert exc_info.value.code == 1
    mock_logger.error.assert_called_once()
    mock_logger.exception.assert_not_called()
    mock_wait.assert_called_once()


@pytest.mark.parametrize(
    "cli_args",
    [
        ["--owner-email", "   "],
        ["--owner-email", "owner@example.com", "--kc-project-id", "   "],
    ],
)
def test_create_kc_data_products_rejects_blank_owner_or_project_without_traceback(
    tmp_path: pathlib.Path,
    cli_args: list[str],
) -> None:
    """Verifies blank `--owner-email` / `--kc-project-id` exits cleanly via `CortexConfigError`."""
    config_path = tmp_path / "config.yaml"
    config_path.touch()

    mock_workspace = MagicMock(
        spec=create_kc_data_products.data_products_sync.workspace_schema.ResolvedWorkspace
    )

    with (
        patch("tools.create_kc_data_products.TelemetryConsentManager.setup"),
        patch(
            "tools.create_kc_data_products.ConfigLoader.load_and_resolve",
            return_value=(mock_workspace, []),
        ),
        patch("tools.create_kc_data_products.logger") as mock_logger,
        patch("tools.create_kc_data_products.EventLogger.wait_for_telemetry") as mock_wait,
        pytest.raises(SystemExit) as exc_info,
    ):
        create_kc_data_products.main(
            ["--config", str(config_path), "--disable-telemetry", *cli_args]
        )

    assert exc_info.value.code == 1
    mock_logger.error.assert_called_once()
    mock_logger.exception.assert_not_called()
    mock_wait.assert_called_once()

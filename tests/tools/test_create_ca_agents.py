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

"""Unit tests for the `cortex-create-ca-agents` CLI tool."""

import pathlib
from unittest.mock import MagicMock, patch

import pytest

from tools import create_ca_agents


def test_create_ca_agents_main_success(tmp_path: pathlib.Path) -> None:
    """Verifies `main` resolves workspace, runs `ConversationalAgentManager`, and flushes."""
    config_path = tmp_path / "config.yaml"
    config_path.touch()

    mock_workspace = MagicMock()
    mock_manager_instance = MagicMock()
    mock_manager_cm = MagicMock()
    mock_manager_cm.__enter__.return_value = mock_manager_instance

    with (
        patch("tools.create_ca_agents.TelemetryConsentManager.setup") as mock_consent,
        patch(
            "tools.create_ca_agents.ConfigLoader.load_and_resolve",
            return_value=(mock_workspace, []),
        ) as mock_load,
        patch(
            "tools.create_ca_agents.manager.ConversationalAgentManager",
            return_value=mock_manager_cm,
        ) as mock_manager_cls,
        patch("tools.create_ca_agents.EventLogger.wait_for_telemetry") as mock_wait_telemetry,
    ):
        create_ca_agents.main(
            ["--config", str(config_path), "--enable-apis", "--disable-telemetry"]
        )

        mock_consent.assert_called_once_with(True)
        mock_load.assert_called_once_with(config_path)
        mock_manager_cls.assert_called_once_with(
            workspace=mock_workspace,
            enable_apis=True,
            dry_run=False,
        )
        mock_manager_instance.sync_agents.assert_called_once()
        mock_wait_telemetry.assert_called_once()


def test_create_ca_agents_main_dry_run(tmp_path: pathlib.Path) -> None:
    """Verifies that `--dry-run` passes `dry_run=True` to `ConversationalAgentManager`."""
    config_path = tmp_path / "config.yaml"
    config_path.touch()

    mock_workspace = MagicMock()
    mock_manager_instance = MagicMock()
    mock_manager_cm = MagicMock()
    mock_manager_cm.__enter__.return_value = mock_manager_instance

    with (
        patch("tools.create_ca_agents.TelemetryConsentManager.setup"),
        patch(
            "tools.create_ca_agents.ConfigLoader.load_and_resolve",
            return_value=(mock_workspace, []),
        ),
        patch(
            "tools.create_ca_agents.manager.ConversationalAgentManager",
            return_value=mock_manager_cm,
        ) as mock_manager_cls,
        patch("tools.create_ca_agents.EventLogger.wait_for_telemetry"),
    ):
        create_ca_agents.main(["-c", str(config_path), "--dry-run", "--disable-telemetry"])

        mock_manager_cls.assert_called_once_with(
            workspace=mock_workspace,
            enable_apis=False,
            dry_run=True,
        )
        mock_manager_instance.sync_agents.assert_called_once()


def test_create_ca_agents_main_exits_on_conflicting_dry_run_and_enable_apis(
    tmp_path: pathlib.Path,
) -> None:
    """Verifies that combining `--dry-run` and `--enable-apis` exits with code 1."""
    config_path = tmp_path / "config.yaml"
    config_path.touch()

    with (
        patch("tools.create_ca_agents.TelemetryConsentManager.setup"),
        patch("tools.create_ca_agents.EventLogger.wait_for_telemetry") as mock_wait,
        pytest.raises(SystemExit) as exc_info,
    ):
        create_ca_agents.main(
            [
                "--config",
                str(config_path),
                "--dry-run",
                "--enable-apis",
                "--disable-telemetry",
            ]
        )

    assert exc_info.value.code == 1
    mock_wait.assert_called_once()


def test_create_ca_agents_main_exits_when_config_file_missing(tmp_path: pathlib.Path) -> None:
    """Verifies that a missing `--config` file exits with code 1."""
    missing_config = tmp_path / "does_not_exist.yaml"

    with (
        patch("tools.create_ca_agents.TelemetryConsentManager.setup"),
        patch("tools.create_ca_agents.EventLogger.wait_for_telemetry") as mock_wait,
        pytest.raises(SystemExit) as exc_info,
    ):
        create_ca_agents.main(["--config", str(missing_config), "--disable-telemetry"])

    assert exc_info.value.code == 1
    mock_wait.assert_called_once()


def test_create_ca_agents_main_exits_when_config_validation_fails(tmp_path: pathlib.Path) -> None:
    """Verifies that configuration validation errors exit with code 1."""
    config_path = tmp_path / "config.yaml"
    config_path.touch()

    with (
        patch("tools.create_ca_agents.TelemetryConsentManager.setup"),
        patch(
            "tools.create_ca_agents.ConfigLoader.load_and_resolve",
            return_value=(None, ["Missing required field 'data'"]),
        ),
        patch("tools.create_ca_agents.EventLogger.wait_for_telemetry") as mock_wait,
        pytest.raises(SystemExit) as exc_info,
    ):
        create_ca_agents.main(["--config", str(config_path), "--disable-telemetry"])

    assert exc_info.value.code == 1
    mock_wait.assert_called_once()


def test_create_ca_agents_main_exits_on_unexpected_exception(tmp_path: pathlib.Path) -> None:
    """Verifies that unexpected runtime exceptions are logged and exit with code 1."""
    config_path = tmp_path / "config.yaml"
    config_path.touch()

    with (
        patch("tools.create_ca_agents.TelemetryConsentManager.setup"),
        patch(
            "tools.create_ca_agents.ConfigLoader.load_and_resolve",
            side_effect=RuntimeError("Unexpected crash"),
        ),
        patch("tools.create_ca_agents.EventLogger.wait_for_telemetry") as mock_wait,
        pytest.raises(SystemExit) as exc_info,
    ):
        create_ca_agents.main(["--config", str(config_path), "--disable-telemetry"])

    assert exc_info.value.code == 1
    mock_wait.assert_called_once()

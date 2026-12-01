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

"""Unit tests for the `cortex-register-gemini-agents` CLI tool."""

import pathlib
from unittest.mock import MagicMock, patch

import pytest

from common.errors import CortexDeployError
from tools import register_gemini_agents


def test_register_gemini_agents_main_success_and_create_app_flag(tmp_path: pathlib.Path) -> None:
    """Verifies `main` registers agents by default and creates App only with `--create-app`."""
    config_path = tmp_path / "config.yaml"
    config_path.touch()

    mock_workspace = MagicMock()
    mock_manager_instance = MagicMock()
    mock_manager_cm = MagicMock()
    mock_manager_cm.__enter__.return_value = mock_manager_instance

    with (
        patch("tools.register_gemini_agents.TelemetryConsentManager.setup") as mock_consent,
        patch(
            "tools.register_gemini_agents.ConfigLoader.load_and_resolve",
            return_value=(mock_workspace, []),
        ) as mock_load,
        patch(
            "tools.register_gemini_agents.manager.GeminiManager",
            return_value=mock_manager_cm,
        ) as mock_manager_cls,
        patch("tools.register_gemini_agents.EventLogger.wait_for_telemetry") as mock_wait_telemetry,
    ):
        # Default: registers agents only (create_app=False)
        register_gemini_agents.main(
            ["--config", str(config_path), "--enable-apis", "--disable-telemetry"]
        )
        mock_consent.assert_called_once_with(True)
        mock_load.assert_called_once_with(config_path)
        mock_manager_cls.assert_called_once_with(
            workspace=mock_workspace,
            enable_apis=True,
            dry_run=False,
        )
        mock_manager_instance.register_agents.assert_called_once_with(
            create_app=False,
        )
        mock_wait_telemetry.assert_called_once()

        # On-demand App creation: --create-app passes create_app=True
        mock_manager_instance.register_agents.reset_mock()
        mock_manager_cls.reset_mock()
        register_gemini_agents.main(
            ["-c", str(config_path), "--create-app", "--dry-run", "--disable-telemetry"]
        )
        mock_manager_cls.assert_called_once_with(
            workspace=mock_workspace,
            enable_apis=False,
            dry_run=True,
        )
        mock_manager_instance.register_agents.assert_called_once_with(
            create_app=True,
        )


def test_register_gemini_agents_main_exits_on_conflicting_dry_run_and_enable_apis(
    tmp_path: pathlib.Path,
) -> None:
    """Verifies that combining `--dry-run` and `--enable-apis` exits with code 1."""
    config_path = tmp_path / "config.yaml"
    config_path.touch()

    with (
        patch("tools.register_gemini_agents.TelemetryConsentManager.setup"),
        patch("tools.register_gemini_agents.EventLogger.wait_for_telemetry"),
        pytest.raises(SystemExit) as exc_info,
    ):
        register_gemini_agents.main(
            [
                "--config",
                str(config_path),
                "--dry-run",
                "--enable-apis",
                "--disable-telemetry",
            ]
        )
    assert exc_info.value.code == 1


def test_register_gemini_agents_main_exits_on_errors(
    tmp_path: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verifies that missing config, validation errors, and runtime errors exit with code 1."""
    missing_config = tmp_path / "does_not_exist.yaml"
    with (
        patch("tools.register_gemini_agents.TelemetryConsentManager.setup"),
        patch("tools.register_gemini_agents.EventLogger.wait_for_telemetry") as mock_wait_1,
        pytest.raises(SystemExit) as exc_info,
    ):
        register_gemini_agents.main(["--config", str(missing_config), "--disable-telemetry"])
    assert exc_info.value.code == 1
    assert "Config file not found" in capsys.readouterr().out
    mock_wait_1.assert_called_once()

    config_path = tmp_path / "config.yaml"
    config_path.touch()
    with (
        patch("tools.register_gemini_agents.TelemetryConsentManager.setup"),
        patch(
            "tools.register_gemini_agents.ConfigLoader.load_and_resolve",
            return_value=(None, ["Invalid gemini configuration"]),
        ),
        patch("tools.register_gemini_agents.EventLogger.wait_for_telemetry") as mock_wait_2,
        pytest.raises(SystemExit) as exc_info_val,
    ):
        register_gemini_agents.main(["--config", str(config_path), "--disable-telemetry"])
    assert exc_info_val.value.code == 1
    assert "Invalid gemini configuration" in capsys.readouterr().out
    mock_wait_2.assert_called_once()

    mock_global_config = MagicMock()
    mock_manager_cm = MagicMock()
    mock_manager_instance = MagicMock()
    mock_manager_cm.__enter__.return_value = mock_manager_instance

    # CortexError during register_agents -> exits with code 1
    mock_manager_instance.register_agents.side_effect = CortexDeployError("Deploy failed")
    with (
        patch("tools.register_gemini_agents.TelemetryConsentManager.setup"),
        patch(
            "tools.register_gemini_agents.ConfigLoader.load_and_resolve",
            return_value=(mock_global_config, []),
        ),
        patch(
            "tools.register_gemini_agents.manager.GeminiManager",
            return_value=mock_manager_cm,
        ),
        patch("tools.register_gemini_agents.EventLogger.wait_for_telemetry") as mock_wait_3,
        pytest.raises(SystemExit) as exc_info_deploy,
    ):
        register_gemini_agents.main(["--config", str(config_path), "--disable-telemetry"])
    assert exc_info_deploy.value.code == 1
    assert "Deploy failed" in capsys.readouterr().out
    mock_wait_3.assert_called_once()

    # Unexpected Exception during register_agents -> exits with code 1
    mock_manager_instance.register_agents.side_effect = RuntimeError("Unexpected crash")
    with (
        patch("tools.register_gemini_agents.TelemetryConsentManager.setup"),
        patch(
            "tools.register_gemini_agents.ConfigLoader.load_and_resolve",
            return_value=(mock_global_config, []),
        ),
        patch(
            "tools.register_gemini_agents.manager.GeminiManager",
            return_value=mock_manager_cm,
        ),
        patch("tools.register_gemini_agents.EventLogger.wait_for_telemetry") as mock_wait_4,
        pytest.raises(SystemExit) as exc_info_unexpected,
    ):
        register_gemini_agents.main(["--config", str(config_path), "--disable-telemetry"])
    assert exc_info_unexpected.value.code == 1
    assert "Unexpected error while running cortex-register-gemini-agents" in capsys.readouterr().out
    mock_wait_4.assert_called_once()

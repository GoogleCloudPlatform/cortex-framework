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

"""Unit tests for the `cortex-config` CLI tool."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from tools import config


def test_config_telemetry_enable() -> None:
    """Verifies `cortex-config telemetry enable` persists `enable=True`."""
    with patch("tools.config.TelemetryConsentManager.update_consent_file") as mock_update:
        config.main(["telemetry", "enable"])
        mock_update.assert_called_once_with(enable=True)


def test_config_telemetry_disable() -> None:
    """Verifies `cortex-config telemetry disable` persists `enable=False`."""
    with patch("tools.config.TelemetryConsentManager.update_consent_file") as mock_update:
        config.main(["telemetry", "disable"])
        mock_update.assert_called_once_with(enable=False)


@pytest.mark.parametrize(
    ("is_disabled", "expected_status"),
    [(False, "ENABLED"), (True, "DISABLED")],
)
def test_config_telemetry_status(
    capsys: pytest.CaptureFixture[str],
    is_disabled: bool,
    expected_status: str,
) -> None:
    """Verifies `cortex-config telemetry status` reports global telemetry status."""
    with patch(
        "tools.config.TelemetryConsentManager.is_telemetry_disabled",
        return_value=is_disabled,
    ):
        config.main(["telemetry", "status"])

    assert expected_status in capsys.readouterr().out


def test_config_missing_subcommand_exits() -> None:
    """Verifies running `cortex-config` without a subcommand exits with code 2."""
    with pytest.raises(SystemExit) as exc_info:
        config.main([])

    assert exc_info.value.code == 2

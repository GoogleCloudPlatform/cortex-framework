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

"""Unit tests for common.utils.version."""

import importlib.metadata
from unittest.mock import patch

from common.utils.version import (
    CORTEX_FRAMEWORK_VERSION_LABEL_KEY,
    CORTEX_VERSION,
    CORTEX_VERSION_LABEL,
    get_cortex_version,
    get_cortex_version_label,
)


def test_version_constants_populated():
    assert CORTEX_FRAMEWORK_VERSION_LABEL_KEY == "cortex-framework-version"
    assert get_cortex_version() == CORTEX_VERSION
    assert get_cortex_version_label() == CORTEX_VERSION_LABEL
    assert "." not in CORTEX_VERSION_LABEL


def test_get_cortex_version_label_formats_versions():
    with patch("common.utils.version.get_cortex_version", return_value="7.0.0"):
        assert get_cortex_version_label() == "7-0-0"

    with patch("common.utils.version.get_cortex_version", return_value="7.1.0.dev1"):
        assert get_cortex_version_label() == "7-1-0-dev1"

    with patch("common.utils.version.get_cortex_version", return_value="7.0.0-RC"):
        assert get_cortex_version_label() == "7-0-0-rc"

    with patch("common.utils.version.get_cortex_version", return_value="..."):
        assert get_cortex_version_label() == "unknown"


def test_get_cortex_version_falls_back_to_metadata_and_default():
    with (
        patch("pathlib.Path.is_file", return_value=True),
        patch("builtins.open", side_effect=OSError("read error")),
        patch("common.utils.version.importlib.metadata.version", return_value="7.2.0"),
    ):
        assert get_cortex_version() == "7.2.0"

    with (
        patch("pathlib.Path.is_file", return_value=False),
        patch(
            "common.utils.version.importlib.metadata.version",
            side_effect=importlib.metadata.PackageNotFoundError,
        ),
    ):
        assert get_cortex_version() == "7.0.0"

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

"""Unit tests for common.utils.file_utils."""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest
import yaml

from common.errors import CortexConfigError
from common.utils import file_utils


def test_safe_loader_falls_back_when_csafeloader_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reloading file_utils without yaml.CSafeLoader falls back to yaml.SafeLoader."""
    monkeypatch.delattr(yaml, "CSafeLoader", raising=False)
    try:
        reloaded = importlib.reload(file_utils)
        assert reloaded.SafeLoader is yaml.SafeLoader
    finally:
        monkeypatch.undo()
        importlib.reload(file_utils)


def test_load_yaml_reads_mapping(tmp_path: Path) -> None:
    yaml_file = tmp_path / "sample.yaml"
    yaml_file.write_text("key: value\nnested:\n  count: 2\n", encoding="utf-8")
    assert file_utils.load_yaml(yaml_file) == {"key": "value", "nested": {"count": 2}}


def test_load_yaml_returns_empty_dict_for_empty_file(tmp_path: Path) -> None:
    yaml_file = tmp_path / "empty.yaml"
    yaml_file.write_text("", encoding="utf-8")
    assert file_utils.load_yaml(yaml_file) == {}


def test_load_yaml_raises_config_error_for_missing_file(tmp_path: Path) -> None:
    missing_file = tmp_path / "does_not_exist.yaml"
    with pytest.raises(CortexConfigError, match="File not found"):
        file_utils.load_yaml(missing_file)

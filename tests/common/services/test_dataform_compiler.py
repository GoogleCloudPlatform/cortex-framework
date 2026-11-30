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

"""Unit tests for DataformCompiler service and compilation graph parsing."""

import json
import pathlib
from unittest.mock import MagicMock, patch

import pytest

from common.errors import CortexBuildError
from common.services.dataform_compiler import (
    DataformCompilationGraph,
    DataformCompiler,
    DataformTableAction,
)


@pytest.fixture
def sample_dataform_manifest() -> dict:
    """Sample JSON manifest as produced by 'dataform compile --json'."""
    return {
        "projectConfig": {
            "warehouse": "bigquery",
            "defaultSchema": "cortex7_data_products",
            "defaultDatabase": "test-project",
        },
        "tables": [
            {
                "name": "addresses",
                "target": {
                    "database": "test-project",
                    "schema": "cortex7_data_products",
                    "name": "addresses",
                },
                "type": "table",
                "query": (
                    "SELECT kna1.kunnr AS customer_id, adrc.name1 AS customer_name "
                    "FROM `test-project.cortex7_sap_data_foundation.kna1` AS kna1"
                ),
                "fileName": "definitions/sap/data_product/addresses/addresses.sqlx",
                "dependencyTargets": [
                    {
                        "database": "test-project",
                        "schema": "cortex7_sap_data_foundation",
                        "name": "kna1",
                    }
                ],
                "actionDescriptor": {
                    "description": "SAP customer addresses data product mart",
                    "columns": [
                        {
                            "path": ["customer_id"],
                            "description": "Customer account number",
                        },
                        {
                            "path": ["customer_name"],
                            "description": "Primary customer name",
                        },
                    ],
                },
                "tags": ["sap", "product", "addresses"],
            }
        ],
        "operations": [],
        "assertions": [],
        "declarations": [
            {
                "target": {
                    "database": "test-project",
                    "schema": "cortex_sap_raw",
                    "name": "kna1",
                }
            },
            {
                "target": {
                    "database": "test-project",
                    "schema": "cortex_sap_raw",
                    "name": "adrc",
                }
            },
        ],
    }


def test_find_compiler_command_dataform_installed(tmp_path: pathlib.Path):
    """Verify dataform binary is preferred when available."""
    with patch("shutil.which", return_value="/usr/local/bin/dataform"):
        cmd = DataformCompiler.find_compiler_command(tmp_path)
        assert cmd == [
            "dataform",
            "compile",
            str(tmp_path.resolve()),
            "--json",
            "--timeout=5m",
        ]


def test_find_compiler_command_npx_fallback(tmp_path: pathlib.Path):
    """Verify npx fallback is used when dataform binary is not installed."""

    def mock_which(cmd_name: str):
        if cmd_name == "dataform":
            return None
        if cmd_name == "npx":
            return "/usr/local/bin/npx"
        return None

    with patch("shutil.which", side_effect=mock_which):
        cmd = DataformCompiler.find_compiler_command(tmp_path)
        assert cmd == [
            "npx",
            "-y",
            "@dataform/cli@latest",
            "compile",
            str(tmp_path.resolve()),
            "--json",
            "--timeout=5m",
        ]


def test_find_compiler_command_not_installed_raises(tmp_path: pathlib.Path):
    """Verify CortexBuildError is raised with hint when no compiler is found."""
    with patch("shutil.which", return_value=None):
        with pytest.raises(CortexBuildError) as exc_info:
            DataformCompiler.find_compiler_command(tmp_path)
        assert "Dataform CLI is not installed" in str(exc_info.value)
        assert "npm install -g @dataform/cli" in str(exc_info.value.hint)


@patch("subprocess.run")
def test_compile_success(
    mock_subproc, tmp_path: pathlib.Path, sample_dataform_manifest: dict, capsys
):
    """Verify successful compilation parses the JSON graph without printing to stdout."""
    mock_res = MagicMock()
    mock_res.returncode = 0
    mock_res.stdout = json.dumps(sample_dataform_manifest)
    mock_res.stderr = ""
    mock_subproc.return_value = mock_res

    with patch("shutil.which", return_value="/bin/dataform"):
        graph = DataformCompiler.compile(tmp_path)

    assert capsys.readouterr().out == ""
    assert isinstance(graph, DataformCompilationGraph)
    assert len(graph.tables) == 1

    action: DataformTableAction = graph.tables[0]
    assert action.name == "addresses"
    assert action.target.schema_name == "cortex7_data_products"
    assert action.action_descriptor.description == "SAP customer addresses data product mart"
    assert len(action.action_descriptor.columns) == 2
    assert action.action_descriptor.columns[0].column_name == "customer_id"
    assert action.action_descriptor.columns[0].description == "Customer account number"
    assert len(action.dependency_targets) == 1
    assert action.dependency_targets[0].name == "kna1"


@patch("subprocess.run")
def test_compile_failure_raises_cortex_error(mock_subproc, tmp_path: pathlib.Path):
    """Verify compilation failure extracts error output and raises CortexBuildError."""
    mock_res = MagicMock()
    mock_res.returncode = 1
    mock_res.stdout = ""
    mock_res.stderr = "SyntaxError: Unexpected token in definitions/addresses.sqlx:4:12"
    mock_subproc.return_value = mock_res

    with (
        patch("shutil.which", return_value="/bin/dataform"),
        pytest.raises(CortexBuildError) as exc_info,
    ):
        DataformCompiler.compile(tmp_path)

    assert "Dataform compilation failed" in str(exc_info.value)
    assert "Unexpected token in definitions/addresses.sqlx" in str(exc_info.value)


def test_column_descriptor_joins_nested_path():
    """Verify DataformColumnDescriptor.column_name preserves full dotted nested path."""
    from common.services.dataform_compiler import DataformColumnDescriptor

    top_col = DataformColumnDescriptor(path=["order_id"], description="Order ID")
    nested_col = DataformColumnDescriptor(
        path=["shipping_address", "postal_code"],
        description="Postal code",
    )
    empty_col = DataformColumnDescriptor(path=[])

    assert top_col.column_name == "order_id"
    assert nested_col.column_name == "shipping_address.postal_code"
    assert empty_col.column_name == ""

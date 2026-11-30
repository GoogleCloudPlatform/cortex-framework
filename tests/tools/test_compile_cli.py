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

"""Unit tests for cortex-compile CLI tool."""

import json
import pathlib
from unittest.mock import MagicMock, patch

import pytest

from common.schemas.config_schema import GlobalConfig
from common.services.dataform_compiler import (
    DataformActionDescriptor,
    DataformColumnDescriptor,
    DataformCompilationGraph,
    DataformTableAction,
    DataformTarget,
)
from tools.compile import main


@pytest.fixture
def mock_compilation_graph() -> DataformCompilationGraph:
    """Provides a sample mock DataformCompilationGraph."""
    return DataformCompilationGraph(
        projectConfig={"warehouse": "bigquery"},
        tables=[
            DataformTableAction(
                name="kna1",
                target=DataformTarget(
                    database="test-proj", schema="cortex7_sap_data_foundation", name="kna1"
                ),
                type="table",
                query="SELECT * FROM `test-proj.cortex_sap_raw.kna1`",
                fileName="definitions/sap/data_foundation/kna1.sqlx",
                dependencyTargets=[],
                actionDescriptor=DataformActionDescriptor(
                    description="SAP Customer Base",
                    columns=[
                        DataformColumnDescriptor(path=["kunnr"], description="Customer Number"),
                    ],
                ),
                tags=["sap", "foundation"],
            ),
            DataformTableAction(
                name="addresses",
                target=DataformTarget(
                    database="test-proj", schema="cortex7_data_products", name="addresses"
                ),
                type="table",
                query="SELECT * FROM `test-proj.cortex7_sap_data_foundation.kna1`",
                fileName="definitions/sap/data_product/addresses/addresses.sqlx",
                dependencyTargets=[
                    DataformTarget(
                        database="test-proj", schema="cortex7_sap_data_foundation", name="kna1"
                    ),
                ],
                actionDescriptor=DataformActionDescriptor(
                    description="SAP Addresses Mart",
                    columns=[
                        DataformColumnDescriptor(path=["customer_id"], description="Customer ID"),
                    ],
                ),
                tags=["sap", "product"],
            ),
        ],
        operations=[],
        assertions=[],
        declarations=[],
    )


@patch("tools.compile.DataformCompiler.compile")
@patch("tools.compile.DataformWorkspaceBuilder")
@patch("tools.compile.ConfigLoader.load_and_resolve")
def test_compile_cli_ephemeral_flow(
    mock_load_cfg,
    mock_builder_cls,
    mock_compile,
    tmp_path: pathlib.Path,
    mock_compilation_graph: DataformCompilationGraph,
    capsys,
):
    """Verify standard compilation build-and-compile workflow."""
    mock_cfg = MagicMock(spec=GlobalConfig)
    mock_load_cfg.return_value = (mock_cfg, [])

    mock_builder = MagicMock()
    mock_builder.build.return_value = True
    mock_builder_cls.return_value = mock_builder

    mock_compile.return_value = mock_compilation_graph

    cfg_file = tmp_path / "config" / "config.yaml"
    cfg_file.parent.mkdir(parents=True, exist_ok=True)
    cfg_file.write_text("{}", encoding="utf-8")

    ret = main(["-c", str(cfg_file), "-w", str(tmp_path)])
    assert ret == 0

    mock_builder.build.assert_called_once()
    mock_compile.assert_called_once()

    captured = capsys.readouterr().out
    assert "kna1" in captured
    assert "addresses" in captured
    assert "Compiled 2 model(s)" in captured


@patch("tools.compile.DataformCompiler.compile")
@patch("tools.compile.DataformWorkspaceBuilder")
@patch("tools.compile.ConfigLoader.load_and_resolve")
def test_compile_cli_named_module_filter(
    mock_load_cfg,
    mock_builder_cls,
    mock_compile,
    tmp_path: pathlib.Path,
    mock_compilation_graph: DataformCompilationGraph,
    capsys,
):
    """Verify -m and --module-id filter compilation models correctly."""
    mock_cfg = MagicMock(spec=GlobalConfig)
    mock_load_cfg.return_value = (mock_cfg, [])

    mock_builder = MagicMock()
    mock_builder.build.return_value = True
    mock_builder_cls.return_value = mock_builder

    mock_compile.return_value = mock_compilation_graph

    cfg_file = tmp_path / "config" / "config.yaml"
    cfg_file.parent.mkdir(parents=True, exist_ok=True)
    cfg_file.write_text("{}", encoding="utf-8")

    # Test with -m
    ret = main(["-m", "kna1", "-c", str(cfg_file), "-w", str(tmp_path)])
    assert ret == 0
    captured = capsys.readouterr().out
    assert "kna1" in captured
    assert "addresses" not in captured

    # Test with --module-id
    ret = main(["--module-id", "kna1", "-c", str(cfg_file), "-w", str(tmp_path)])
    assert ret == 0
    captured = capsys.readouterr().out
    assert "kna1" in captured
    assert "addresses" not in captured


@patch("tools.compile.DataformCompiler.compile")
def test_compile_cli_dist_dir_flow(
    mock_compile,
    tmp_path: pathlib.Path,
    mock_compilation_graph: DataformCompilationGraph,
    capsys,
):
    """Verify --dist-dir compiles directly without running DataformBuilder."""
    mock_compile.return_value = mock_compilation_graph
    dist_dir = tmp_path / "dist"
    dist_dir.mkdir()

    ret = main(["--dist-dir", str(dist_dir), "-w", str(tmp_path)])
    assert ret == 0

    mock_compile.assert_called_once_with(dist_dir)
    captured = capsys.readouterr().out
    assert "kna1" in captured
    assert "addresses" in captured


@patch("tools.compile.DataformCompiler.compile")
@patch("tools.compile.DataformWorkspaceBuilder")
@patch("tools.compile.ConfigLoader.load_and_resolve")
def test_compile_cli_json_output(
    mock_load_cfg,
    mock_builder_cls,
    mock_compile,
    tmp_path: pathlib.Path,
    mock_compilation_graph: DataformCompilationGraph,
    capsys,
):
    """Verify --json outputs valid JSON compilation graph to stdout."""
    mock_cfg = MagicMock(spec=GlobalConfig)
    mock_load_cfg.return_value = (mock_cfg, [])
    mock_builder = MagicMock()
    mock_builder.build.return_value = True
    mock_builder_cls.return_value = mock_builder
    mock_compile.return_value = mock_compilation_graph

    cfg_file = tmp_path / "config" / "config.yaml"
    cfg_file.parent.mkdir(parents=True, exist_ok=True)
    cfg_file.write_text("{}", encoding="utf-8")

    ret = main(["--json", "-c", str(cfg_file), "-w", str(tmp_path)])
    assert ret == 0

    captured = capsys.readouterr()
    data = json.loads(captured.out)
    assert "tables" in data
    assert len(data["tables"]) == 2
    assert "Tools log are also stored" in captured.err


def test_compile_cli_missing_config(tmp_path: pathlib.Path):
    """Verify error when config file does not exist."""
    missing_cfg = tmp_path / "nonexistent.yaml"
    ret = main(["-c", str(missing_cfg), "-w", str(tmp_path)])
    assert ret == 1


@patch("tools.compile.DataformWorkspaceBuilder")
@patch("tools.compile.ConfigLoader.load_and_resolve")
def test_compile_cli_builder_failure(mock_load_cfg, mock_builder_cls, tmp_path: pathlib.Path):
    """Verify error when DataformBuilder.build() fails."""
    mock_cfg = MagicMock(spec=GlobalConfig)
    mock_load_cfg.return_value = (mock_cfg, [])
    mock_builder = MagicMock()
    mock_builder.build.return_value = False
    mock_builder_cls.return_value = mock_builder

    cfg_file = tmp_path / "config" / "config.yaml"
    cfg_file.parent.mkdir(parents=True, exist_ok=True)
    cfg_file.write_text("{}", encoding="utf-8")

    ret = main(["-c", str(cfg_file), "-w", str(tmp_path)])
    assert ret == 1


@patch("tools.compile.DataformCompiler.compile")
@patch("tools.compile.DataformWorkspaceBuilder")
@patch("tools.compile.ConfigLoader.load_and_resolve")
def test_compile_cli_workspace_root_resolves_default_config_and_clean_json_keep_temp(
    mock_load_cfg: MagicMock,
    mock_builder_cls: MagicMock,
    mock_compile: MagicMock,
    tmp_path: pathlib.Path,
    mock_compilation_graph: DataformCompilationGraph,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verifies `-w` resolves `<workspace_root>/config/config.yaml` and `--json -k` JSON."""
    other_cwd = tmp_path / "unrelated_cwd"
    other_cwd.mkdir()
    monkeypatch.chdir(other_cwd)

    ws_root = tmp_path / "target_workspace"
    cfg_file = ws_root / "config" / "config.yaml"
    cfg_file.parent.mkdir(parents=True, exist_ok=True)
    cfg_file.write_text("{}", encoding="utf-8")

    mock_cfg = MagicMock(spec=GlobalConfig)
    mock_load_cfg.return_value = (mock_cfg, [])
    mock_builder = MagicMock()
    mock_builder.build.return_value = True
    mock_builder_cls.return_value = mock_builder
    mock_compile.return_value = mock_compilation_graph

    ret = main(["--json", "--keep-temp", "-w", str(ws_root)])
    assert ret == 0
    mock_load_cfg.assert_called_once_with(cfg_file, workspace_root=ws_root)

    captured = capsys.readouterr()
    data = json.loads(captured.out)
    assert len(data["tables"]) == 2
    assert "Temporary Dataform workspace preserved at:" in captured.err
    assert "Tools log are also stored" in captured.err


def test_compile_cli_json_error_exits_write_only_to_stderr(
    tmp_path: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verify `--json` leaves stdout empty and routes error output/logs to stderr on failure."""
    missing_cfg = tmp_path / "nonexistent.yaml"
    ret = main(["--json", "-c", str(missing_cfg), "-w", str(tmp_path)])
    assert ret == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Config file not found" in captured.err
    assert "❌" in captured.err

    # Also verify unexpected non-CortexError exceptions keep stdout empty under --json.
    cfg_file = tmp_path / "config" / "config.yaml"
    cfg_file.parent.mkdir(parents=True, exist_ok=True)
    cfg_file.write_text("{}", encoding="utf-8")
    with patch(
        "tools.compile.ConfigLoader.load_and_resolve",
        side_effect=RuntimeError("boom"),
    ):
        ret_unexpected = main(["--json", "-c", str(cfg_file), "-w", str(tmp_path)])
    assert ret_unexpected == 1

    captured_unexpected = capsys.readouterr()
    assert captured_unexpected.out == ""
    assert "An unexpected error occurred: boom" in captured_unexpected.err


def test_compile_cli_json_dist_dir_with_real_compiler_has_clean_stdout(
    tmp_path: pathlib.Path,
    mock_compilation_graph: DataformCompilationGraph,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verify real `DataformCompiler.compile` emits strictly valid JSON on stdout under `--json`."""
    dist_dir = tmp_path / "dist"
    dist_dir.mkdir()

    mock_res = MagicMock()
    mock_res.returncode = 0
    mock_res.stdout = mock_compilation_graph.model_dump_json(by_alias=True)
    mock_res.stderr = ""

    with (
        patch("shutil.which", return_value="/usr/local/bin/dataform"),
        patch("subprocess.run", return_value=mock_res),
    ):
        ret = main(["--json", "--dist-dir", str(dist_dir), "-w", str(tmp_path)])

    assert ret == 0
    captured = capsys.readouterr()
    data = json.loads(captured.out)
    assert len(data["tables"]) == 2
    assert "Compiling Dataform project" in captured.err

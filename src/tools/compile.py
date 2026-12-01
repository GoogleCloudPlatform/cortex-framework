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

"""CLI tool for compiling Cortex Framework Dataform projects and inspecting SQL models."""

from __future__ import annotations

import argparse
import logging
import pathlib
import sys
from collections.abc import Sequence

from common.errors import CortexBuildError, CortexConfigError, CortexError
from common.services.config_loader import ConfigLoader
from common.services.dataform_compiler import (
    DataformCompilationGraph,
    DataformCompiler,
    DataformTableAction,
)
from common.services.dataform_workspace_builder import DataformWorkspaceBuilder
from common.services.ephemeral_workspace import EphemeralDistWorkspace
from common.utils.logging import setup_logging

logger = logging.getLogger(__name__)


def _format_action_summary(action: DataformTableAction) -> str:
    """Formats a single Dataform table action as a concise summary line."""
    display_name = action.display_name
    target_str = (
        f"{action.target.schema_name}.{action.target.name}"
        if action.target.schema_name and action.target.name
        else display_name
    )
    cols_cnt = len(action.action_descriptor.columns)
    cols_desc = f"{cols_cnt} cols" if cols_cnt > 0 else "-"
    deps_cnt = len(action.dependency_targets)
    deps_desc = f"{deps_cnt} deps" if deps_cnt > 0 else "-"
    return (
        f"{display_name:<30} | {target_str:<35} | {action.type:<10} | "
        f"{cols_desc:<10} | {deps_desc:<8}"
    )


def _print_compilation_summary(
    graph: DataformCompilationGraph, module_filter: str | None = None
) -> None:
    """Prints a formatted console summary of compiled tables and views."""
    actions = graph.get_all_actions()
    if module_filter:
        clean_filter = module_filter.lower().strip()
        actions = [
            a
            for a in actions
            if clean_filter in a.file_name.lower() or clean_filter in a.name.lower()
        ]

    total_tables = len([a for a in actions if a.type == "table"])
    total_views = len([a for a in actions if a.type == "view"])
    total_incremental = len([a for a in actions if a.type == "incremental"])
    total_ops = len(graph.operations)
    total_assertions = len(graph.assertions)
    total_declarations = len(graph.declarations)

    header = f"{'MODEL NAME':<30} | {'TARGET':<35} | {'TYPE':<10} | {'COLUMNS':<10} | {'DEPS':<8}"
    print("=" * 105)
    print(header)
    print("=" * 105)

    for action in actions:
        print(_format_action_summary(action))

    print("=" * 105)
    print(
        f"🎉 Compiled {len(actions)} model(s) "
        f"({total_tables} tables, {total_views} views, {total_incremental} inc) | "
        f"{total_ops} ops | {total_assertions} assertions | {total_declarations} declarations"
    )


def _run_compile(
    config_file: pathlib.Path | None = None,
    dist_dir: pathlib.Path | None = None,
    module_filter: str | None = None,
    workspace_root: pathlib.Path | None = None,
    keep_temp: bool = False,
    output_json: bool = False,
) -> int:
    """Executes the build-and-compile or compile-only workflow.

    Args:
        config_file: Optional path to configuration file (defaults to
            ``<workspace_root>/config/config.yaml``).
        dist_dir: Optional existing dist directory. If ``None``, builds to an ephemeral workspace.
        module_filter: Optional module ID or model name filter.
        workspace_root: Root directory of workspace.
        keep_temp: If ``True``, preserves the temporary build directory on disk.
        output_json: If ``True``, outputs raw JSON manifest to stdout.

    Returns:
        ``0`` when compilation completes successfully.

    Raises:
        CortexConfigError: If ``config_file`` is missing or fails validation.
        CortexBuildError: If workspace generation or Dataform compilation fails.
    """
    root = workspace_root or pathlib.Path.cwd()

    if dist_dir:
        target_dist = dist_dir if dist_dir.is_absolute() else root / dist_dir
        graph = DataformCompiler.compile(target_dist)
    else:
        resolved_config = (
            (config_file if config_file.is_absolute() else root / config_file)
            if config_file is not None
            else root / "config" / "config.yaml"
        )
        if not resolved_config.exists():
            raise CortexConfigError(
                f"Config file not found at {resolved_config}",
                hint="Please check that the file path is correct and that the file exists.",
            )

        workspace, validation_errors = ConfigLoader.load_and_resolve(
            resolved_config,
            workspace_root=root,
        )
        if workspace is None:
            errors_str = "\n".join(f"  - {err}" for err in validation_errors)
            raise CortexConfigError(
                f"Configuration validation failed with the following errors:\n{errors_str}",
                hint="Correct the issues in config.yaml according to the validation rules.",
            )

        if not output_json:
            print(f"📦 Loaded configuration from '{resolved_config.name}'")

        with EphemeralDistWorkspace(workspace_root=root, keep_temp=keep_temp) as temp_dist:
            if not output_json:
                print("🔨 Generating Dataform SQLX definitions into ephemeral workspace...")
            logger.info("Building Dataform project to ephemeral workspace at %s...", temp_dist)
            builder = DataformWorkspaceBuilder(workspace=workspace, output_dir=temp_dist)
            if not builder.build():
                raise CortexBuildError("Failed to generate Dataform workspace.")

            graph = DataformCompiler.compile(temp_dist)
            if keep_temp:
                print(
                    f"📁 Temporary Dataform workspace preserved at: {temp_dist}",
                    file=sys.stderr if output_json else sys.stdout,
                )

    if output_json:
        print(graph.model_dump_json(indent=2, by_alias=True))
    else:
        _print_compilation_summary(graph, module_filter=module_filter)

    return 0


def main(args: Sequence[str] | None = None) -> int:
    """Main CLI entry point for ``cortex-compile``.

    Args:
        args: Optional command-line argument sequence (defaults to ``sys.argv[1:]``).

    Returns:
        ``0`` on success, ``1`` on configuration or compilation error.
    """
    parser = argparse.ArgumentParser(
        description="Compile Cortex Framework Dataform project and inspect SQL compilation graph",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "pos_module_id",
        nargs="?",
        default=None,
        help="Optional positional module ID or model name to filter compilation output (e.g. erp)",
    )
    parser.add_argument(
        "-m",
        "--module-id",
        "--module",
        dest="module_id",
        default=None,
        help="Optional module ID or model name to filter compilation output (e.g. erp)",
    )
    parser.add_argument(
        "--config",
        "-c",
        dest="config_file",
        type=pathlib.Path,
        default=None,
        help="Path to global config.yaml (default: config/config.yaml)",
    )
    parser.add_argument(
        "--dist-dir",
        "-d",
        dest="dist_dir",
        type=pathlib.Path,
        default=None,
        help="Path to an existing Dataform dist directory to compile directly without rebuilding",
    )
    parser.add_argument(
        "--workspace-root",
        "-w",
        type=pathlib.Path,
        default=pathlib.Path.cwd(),
        help="Workspace root directory (default: current working directory)",
    )
    parser.add_argument(
        "--keep-temp",
        "-k",
        action="store_true",
        help="Preserve the temporary generated Dataform workspace on disk for inspection",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="output_json",
        help="Output the full Dataform JSON compilation graph to stdout",
    )

    parsed_args = parser.parse_args(args)
    status_stream = sys.stderr if parsed_args.output_json else sys.stdout
    setup_logging(stream=status_stream)
    module_filter = parsed_args.module_id or parsed_args.pos_module_id

    try:
        return _run_compile(
            config_file=parsed_args.config_file,
            dist_dir=parsed_args.dist_dir,
            module_filter=module_filter,
            workspace_root=parsed_args.workspace_root,
            keep_temp=parsed_args.keep_temp,
            output_json=parsed_args.output_json,
        )
    except CortexError as e:
        logger.error(str(e))
        print(f"❌ {e}", file=status_stream)
        return 1
    except Exception as e:
        # Top-level CLI boundary: log unexpected unhandled exceptions with traceback and return 1.
        logger.exception("An unexpected error occurred during compilation: %s", e)
        print(f"❌ An unexpected error occurred: {e}", file=status_stream)
        return 1


if __name__ == "__main__":
    sys.exit(main())

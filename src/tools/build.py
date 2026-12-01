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

"""CLI entry point for building a Cortex Framework Dataform workspace."""

from __future__ import annotations

import argparse
import logging
import pathlib
import sys
from collections.abc import Sequence

from common.errors import CortexBuildError, CortexConfigError, CortexError
from common.services.config_loader import ConfigLoader
from common.services.dataform_workspace_builder import DataformWorkspaceBuilder
from common.services.gcp_environment_checker import GcpEnvironmentChecker
from common.services.telemetry import telemetry_logger
from common.services.telemetry.consent_manager import TelemetryConsentManager
from common.utils.deprecation import warn_deprecated
from common.utils.logging import setup_logging

_logger = logging.getLogger(__name__)


def main(args: Sequence[str] | None = None) -> None:
    """Parses CLI flags, resolves ``ResolvedWorkspace``, validates GCP env, and builds ``dist/``.

    Args:
        args: Optional command-line argument sequence (defaults to ``sys.argv[1:]``).

    Raises:
        SystemExit: Exits with status code 1 if configuration validation, GCP preflight checks,
            or workspace compilation fails.
    """
    setup_logging()
    parser = argparse.ArgumentParser(description="Build Cortex Framework Dataform package")
    parser.add_argument(
        "-c",
        "--config",
        type=pathlib.Path,
        default=pathlib.Path.cwd() / "config" / "config.yaml",
        help="Path to global config.yaml",
    )
    parser.add_argument(
        "--output-dir",
        type=pathlib.Path,
        default=pathlib.Path.cwd() / "dist",
        help="Path to the build output directory",
    )
    parser.add_argument(
        "--enable-apis",
        action="store_true",
        help="Enable required APIs without prompting",
    )
    parser.add_argument(
        "--disable-telemetry",
        action="store_true",
        default=False,
        help="Disable telemetry event logging",
    )
    parser.add_argument(
        "--create-datasets",
        action="store_true",
        default=False,
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--assertions",
        type=pathlib.Path,
        help="Path to a Dataform assertions file (assertions.sqlx)",
    )
    parsed_args = parser.parse_args(args)

    if parsed_args.create_datasets:
        dep_msg = (
            "CLI flag '--create-datasets' on cortex-build is deprecated and has no effect; "
            "pass '--create-datasets' to cortex-deploy instead."
        )
        _logger.warning(dep_msg)
        warn_deprecated(dep_msg, removal_version="8.0")

    try:
        TelemetryConsentManager.setup(parsed_args.disable_telemetry)

        config_file: pathlib.Path = parsed_args.config
        if not config_file.exists():
            raise CortexConfigError(
                f"Config file not found at {config_file}",
                hint="Please check that the file path is correct and that the file exists.",
            )

        workspace, validation_errors = ConfigLoader.load_and_resolve(config_file)
        if workspace is None:
            errors_str = "\n".join(f"  - {err}" for err in validation_errors)
            raise CortexConfigError(
                f"Configuration validation failed with the following errors:\n{errors_str}",
                hint="Correct the issues in config.yaml according to the validation rules.",
            )

        checker = GcpEnvironmentChecker(
            workspace.global_config,
            enable_apis=parsed_args.enable_apis,
        )
        checker.validate_build_inputs()

        output_dir: pathlib.Path = parsed_args.output_dir
        if not output_dir.is_absolute():
            output_dir = pathlib.Path.cwd() / output_dir

        builder = DataformWorkspaceBuilder(
            workspace=workspace,
            output_dir=output_dir,
            assertions_path=parsed_args.assertions,
        )
        if not builder.build():
            raise CortexBuildError(
                "Build completed with errors in one or more modules.",
                hint=(
                    "Check the log files or console output above to identify which "
                    "builder module failed and check its settings."
                ),
            )

    except CortexError as exc:
        _logger.error(str(exc))
        sys.exit(1)
    except Exception:
        # Top-level CLI boundary: log unexpected unhandled exceptions with traceback and exit 1.
        _logger.exception("An unexpected error occurred:")
        sys.exit(1)
    finally:
        telemetry_logger.EventLogger.wait_for_telemetry()


if __name__ == "__main__":
    main()

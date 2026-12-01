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

"""Combines build and deploy using ``DataformWorkspaceBuilder`` and ``DeploymentOrchestrator``."""

from __future__ import annotations

import argparse
import logging
import pathlib
import sys
from collections.abc import Sequence

from common.deployers.factories import build_deployer_factories
from common.errors import (
    CortexBuildError,
    CortexConfigError,
    CortexDeployError,
    CortexError,
)
from common.services.config_loader import ConfigLoader
from common.services.dataform_workspace_builder import DataformWorkspaceBuilder
from common.services.deployment_orchestrator import DeploymentOrchestrator
from common.services.gcp_environment_checker import GcpEnvironmentChecker
from common.services.telemetry.consent_manager import TelemetryConsentManager
from common.services.telemetry.telemetry_logger import EventLogger
from common.utils.logging import setup_logging

logger = logging.getLogger(__name__)


def main(args: Sequence[str] | None = None) -> None:
    """Parses CLI flags, resolves ``ResolvedWorkspace``, builds ``dist/``, and deploys.

    Args:
        args: Optional command-line argument sequence (defaults to ``sys.argv[1:]``).

    Raises:
        SystemExit: Exits with status code 1 if configuration validation, preflight checks,
            Dataform compilation, or target deployment fails.
    """
    setup_logging()
    parser = argparse.ArgumentParser(description="Build and Deploy Cortex Data Foundation")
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
        help="Enable missing APIs without prompting",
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
        help="Create missing datasets without prompting",
    )
    parser.add_argument(
        "--assertions",
        type=pathlib.Path,
        help="Path to a Dataform assertions file (assertions.sqlx)",
    )
    parser.add_argument(
        "-y",
        "--yes",
        dest="auto_approve",
        action="store_true",
        default=False,
        help="Automatically approve interactive prompts (e.g., file deletion confirmations)",
    )
    parsed_args = parser.parse_args(args)

    try:
        config_file: pathlib.Path = parsed_args.config
        TelemetryConsentManager.setup(parsed_args.disable_telemetry)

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

        # One checker serves the build-input checks here and the target checks of the Dataform
        # deployer, so an API that passed here is not checked again.
        checker = GcpEnvironmentChecker(
            workspace.global_config,
            enable_apis=parsed_args.enable_apis,
            create_datasets=parsed_args.create_datasets,
            workspace=workspace,
        )
        checker.validate_build_inputs()

        output_dir: pathlib.Path = parsed_args.output_dir
        if not output_dir.is_absolute():
            output_dir = pathlib.Path.cwd() / output_dir

        orchestrator = DeploymentOrchestrator(
            workspace=workspace,
            output_dir=output_dir,
            deployer_factories=build_deployer_factories(
                env_checker=checker,
                auto_approve=parsed_args.auto_approve,
            ),
        )
        orchestrator.preflight_deployments()
        # A provisioning flag applies only to the checks it governs; warn when none of them ran.
        # The build-input checks above always check APIs, so only --create-datasets can go unused.
        for flag, is_set, was_applicable in (
            ("--enable-apis", parsed_args.enable_apis, checker.apis_checked),
            ("--create-datasets", parsed_args.create_datasets, checker.creatable_datasets_checked),
        ):
            if is_set and not was_applicable:
                logger.warning(
                    "CLI flag '%s' had no effect because no enabled deployment target uses it.",
                    flag,
                )

        logger.info("Running Dataform build...")
        builder = DataformWorkspaceBuilder(
            workspace=workspace,
            output_dir=output_dir,
            assertions_path=parsed_args.assertions,
        )
        if not builder.build():
            raise CortexBuildError(
                "Dataform build failed.",
                hint=(
                    "Check the log files or console output above to identify which "
                    "builder module failed and check its settings."
                ),
            )

        logger.info("Running deployment...")

        if not orchestrator.execute_deployments():
            raise CortexDeployError(
                "Deployment failed.",
                hint=(
                    "Verify target deployment logs or console output above to identify "
                    "details about the target errors."
                ),
            )

        logger.info("All workflow steps completed successfully.")
    except CortexError as exc:
        logger.error(str(exc))
        sys.exit(1)
    except Exception:
        # Top-level CLI boundary: log unexpected unhandled exceptions with traceback and exit 1.
        logger.exception("An unexpected error occurred:")
        sys.exit(1)
    finally:
        EventLogger.wait_for_telemetry()


if __name__ == "__main__":
    main()

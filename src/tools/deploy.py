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

"""CLI entry point for deploying Cortex Framework workspaces to configured targets."""

from __future__ import annotations

import argparse
import logging
import pathlib
import sys
from collections.abc import Sequence

from common.deployers.factories import build_deployer_factories
from common.errors import CortexConfigError, CortexDeployError, CortexError
from common.services.config_loader import ConfigLoader
from common.services.deployment_orchestrator import DeploymentOrchestrator
from common.services.gcp_environment_checker import GcpEnvironmentChecker
from common.services.telemetry import telemetry_logger
from common.services.telemetry.consent_manager import TelemetryConsentManager
from common.utils.deprecation import warn_deprecated
from common.utils.logging import setup_logging

logger = logging.getLogger(__name__)


def main(args: Sequence[str] | None = None) -> None:
    """Parses CLI flags, resolves ``ResolvedWorkspace``, runs preflight, and deploys.

    Args:
        args: Optional command-line argument sequence (defaults to ``sys.argv[1:]``).

    Raises:
        SystemExit: Exits with status code 1 if configuration validation, preflight checks,
            or target deployment fails.
    """
    setup_logging()
    parser = argparse.ArgumentParser(description="Deploying Cortex Data Foundation")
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
        help="Create missing datasets without prompting",
    )
    parser.add_argument(
        "-y",
        "--yes",
        action="store_true",
        default=False,
        help="Automatically approve interactive prompts (branch creation, obsolete deletions)",
    )
    parser.add_argument(
        "--assertions",
        type=pathlib.Path,
        default=None,
        help=argparse.SUPPRESS,
    )
    parsed_args = parser.parse_args(args)

    if parsed_args.assertions is not None:
        dep_msg = (
            "CLI flag '--assertions' on cortex-deploy is deprecated and has no effect; "
            "pass '--assertions' to cortex-build instead."
        )
        logger.warning(dep_msg)
        warn_deprecated(dep_msg, removal_version="8.0")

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

        output_dir: pathlib.Path = parsed_args.output_dir
        if not output_dir.is_absolute():
            output_dir = pathlib.Path.cwd() / output_dir

        # The checker carries the provisioning flags; the Dataform deployer runs the target
        # checks on it.
        checker = GcpEnvironmentChecker(
            workspace.global_config,
            enable_apis=parsed_args.enable_apis,
            create_datasets=parsed_args.create_datasets,
            workspace=workspace,
        )
        orchestrator = DeploymentOrchestrator(
            workspace=workspace,
            output_dir=output_dir,
            deployer_factories=build_deployer_factories(
                env_checker=checker,
                auto_approve=parsed_args.yes,
            ),
        )
        orchestrator.preflight_deployments()
        # A provisioning flag applies only to the checks it governs; warn when none of them ran.
        for flag, is_set, was_applicable in (
            ("--enable-apis", parsed_args.enable_apis, checker.apis_checked),
            ("--create-datasets", parsed_args.create_datasets, checker.creatable_datasets_checked),
        ):
            if is_set and not was_applicable:
                logger.warning(
                    "CLI flag '%s' had no effect because no enabled deployment target uses it.",
                    flag,
                )

        if not orchestrator.execute_deployments():
            raise CortexDeployError(
                "Deployment completed with errors.",
                hint=(
                    "Verify target deployment logs or console output above to identify "
                    "details about the target errors."
                ),
            )

        logger.info("Deployment completed successfully.")
    except CortexError as exc:
        logger.error(str(exc))
        sys.exit(1)
    except Exception:
        # Top-level CLI boundary: log unexpected unhandled exceptions with traceback and exit 1.
        logger.exception("An unexpected error occurred:")
        sys.exit(1)
    finally:
        telemetry_logger.EventLogger.wait_for_telemetry()


if __name__ == "__main__":
    main()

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

"""CLI entry point for applying BigQuery column policy tags and Row Access Policy reconciliation."""

from __future__ import annotations

import argparse
import logging
import pathlib
import sys
from collections.abc import Sequence

from common.builders.security_resolver import get_global_security
from common.errors import CortexConfigError, CortexError
from common.services.config_loader import ConfigLoader
from common.services.gcp_environment_checker import GcpEnvironmentChecker
from common.services.security_reconciler import SecuritySchemaReconciler
from common.services.telemetry.consent_manager import TelemetryConsentManager
from common.services.telemetry.telemetry_logger import EventLogger
from common.utils import logging as cortex_logging

logger = logging.getLogger(__name__)


def main(args: Sequence[str] | None = None) -> None:
    """Entry point for the ``cortex-apply-security`` CLI command.

    Validates target BigQuery and Data Catalog APIs plus Policy Tag existence/location, then
    reconciles ``TableFieldSchema.policyTags`` and stale or disabled Cortex Row Access Policies
    on materialized BigQuery tables after Dataform workflow execution.

    Args:
        args: Optional command-line argument sequence (defaults to ``sys.argv[1:]``).

    Raises:
        SystemExit: Exits with status code 1 if configuration validation, GCP preflight checks,
            or BigQuery security reconciliation fails.
    """
    cortex_logging.setup_logging()
    parser = argparse.ArgumentParser(
        description=(
            "Apply BigQuery column Policy Tags and reconcile Cortex Row Access Policies "
            "on materialized tables."
        )
    )
    parser.add_argument(
        "-c",
        "--config",
        type=pathlib.Path,
        default=pathlib.Path.cwd() / "config" / "config.yaml",
        help="Path to global config.yaml.",
    )
    parser.add_argument(
        "--enable-apis",
        action="store_true",
        default=False,
        help="Automatically enable missing required GCP APIs without prompting.",
    )
    parser.add_argument(
        "--disable-telemetry",
        action="store_true",
        default=False,
        help="Disable telemetry event logging.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=False,
        help=(
            "Run preflight checks and preview planned BigQuery column Policy Tag and Row Access "
            "Policy updates without mutating GCP resources."
        ),
    )

    provided_arguments = parser.parse_args(args)
    config_file: pathlib.Path = provided_arguments.config

    try:
        TelemetryConsentManager.setup(provided_arguments.disable_telemetry)
        GcpEnvironmentChecker.validate_dry_run_options(
            dry_run=provided_arguments.dry_run,
            enable_apis=provided_arguments.enable_apis,
        )
        if not config_file.exists():
            raise CortexConfigError(
                f"Config file not found at {config_file}",
                hint="Please check that the file path is correct and that the file exists.",
            )
        logger.info("Loading configuration from %s...", config_file)
        workspace, validation_errors = ConfigLoader.load_and_resolve(config_file)
        if workspace is None:
            errors_str = "\n".join(f"  - {err}" for err in validation_errors)
            raise CortexConfigError(
                f"Configuration validation failed with the following errors:\n{errors_str}",
                hint="Correct the issues in config.yaml according to the validation rules.",
            )

        if get_global_security(workspace.global_config) is None:
            logger.info(
                "No Row- or Column-Level Security configuration found in workspace; "
                "nothing to apply."
            )
            return

        checker = GcpEnvironmentChecker(
            workspace.global_config,
            enable_apis=provided_arguments.enable_apis,
            workspace=workspace,
            dry_run=provided_arguments.dry_run,
        )
        checker.validate_security(include_target_bigquery_apis=True)

        reconciler = SecuritySchemaReconciler(bq_manager=checker.bq_manager)
        updated = reconciler.reconcile_workspace_policy_tags(
            workspace,
            dry_run=provided_arguments.dry_run,
        )
        if provided_arguments.dry_run:
            logger.info(
                "[DRY-RUN] Security reconciliation check completed (%d table(s) would be updated).",
                updated,
            )
        else:
            logger.info(
                "Security reconciliation completed successfully (%d table(s) updated).",
                updated,
            )
    except CortexError as exc:
        logger.error(str(exc))
        sys.exit(1)
    except Exception:
        logger.exception("Unexpected error while running cortex-apply-security.")
        sys.exit(1)
    finally:
        EventLogger.wait_for_telemetry()


if __name__ == "__main__":
    main()

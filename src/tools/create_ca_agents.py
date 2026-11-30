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

"""CLI tool for provisioning and updating BigQuery Conversational Analytics Data Agents."""

from __future__ import annotations

import argparse
import logging
import pathlib
import sys
from collections.abc import Sequence

from common.errors import CortexConfigError, CortexError
from common.services.config_loader import ConfigLoader
from common.services.conversational_analytics import manager
from common.services.gcp_environment_checker import GcpEnvironmentChecker
from common.services.telemetry.consent_manager import TelemetryConsentManager
from common.services.telemetry.telemetry_logger import EventLogger
from common.utils import logging as cortex_logging

logger = logging.getLogger(__name__)


def main(args: Sequence[str] | None = None) -> None:
    """Entry point for the `cortex-create-ca-agents` CLI command.

    Args:
        args: Optional command-line argument sequence (defaults to `sys.argv[1:]`).

    Raises:
        SystemExit: Exits with status code 1 if configuration validation, pre-flight checks,
            or agent synchronization fails.
    """
    cortex_logging.setup_logging()
    parser = argparse.ArgumentParser(
        description=(
            "Provision and synchronize BigQuery Conversational Analytics Data Agents "
            "from Cortex Data Products."
        )
    )
    parser.add_argument(
        "-c",
        "--config",
        type=pathlib.Path,
        default=pathlib.Path.cwd() / "config" / "config.yaml",
        help="Path to global config.yaml used in the deployment step.",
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
            "Run pre-flight checks, build agent payloads, and verify sync status "
            "without creating or updating Data Agents in GCP."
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
        logger.info("Loading deployment configuration from %s...", config_file)
        workspace, validation_errors = ConfigLoader.load_and_resolve(config_file)
        if workspace is None:
            errors_str = "\n".join(f"  - {err}" for err in validation_errors)
            raise CortexConfigError(
                f"Configuration validation failed with the following errors:\n{errors_str}",
                hint="Correct the issues in config.yaml according to the validation rules.",
            )

        with manager.ConversationalAgentManager(
            workspace=workspace,
            enable_apis=provided_arguments.enable_apis,
            dry_run=provided_arguments.dry_run,
        ) as agent_manager:
            agent_manager.sync_agents()
    except CortexError as e:
        logger.error(str(e))
        sys.exit(1)
    except Exception:
        logger.exception("Unexpected error while running cortex-create-ca-agents.")
        sys.exit(1)
    finally:
        EventLogger.wait_for_telemetry()


if __name__ == "__main__":
    main()

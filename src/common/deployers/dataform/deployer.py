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

"""Dataform deployer module for Cortex."""

import logging
import pathlib
from collections.abc import Sequence

from common.clients.dataform import DataformClient
from common.deployers.base import Deployer
from common.errors import CortexDeployError
from common.schemas import config_schema
from common.schemas.workspace_schema import ResolvedWorkspace
from common.services.gcp_environment_checker import GcpEnvironmentChecker
from common.services.partition_drift import warn_partition_drift
from common.services.telemetry import constants, telemetry_logger

from .services.provisioner import DataformWorkspaceProvisioner
from .services.reconciler import DataformWorkspaceReconciler

logger = logging.getLogger(__name__)


class DataformDeployer(Deployer):
    """Encapsulates Dataform deployment."""

    def __init__(
        self,
        client: DataformClient | None = None,
        *,
        env_checker: GcpEnvironmentChecker | None = None,
    ) -> None:
        """Initializes the deployer.

        Args:
            client: Optional injected Dataform client.
            env_checker: Optional checker for the GCP target checks. It carries the provisioning
                flags, and checks it has already passed are not repeated. Without it, the
                deployer builds a checker that prompts before it enables APIs or creates
                datasets.
        """
        self.client = client or DataformClient()
        self.provisioner = DataformWorkspaceProvisioner(self.client)
        self.reconciler = DataformWorkspaceReconciler(self.client)
        self._env_checker = env_checker

    def preflight(
        self,
        workspace: ResolvedWorkspace,
        targets: Sequence[config_schema.DeploymentTargetConfig],
    ) -> None:
        """Validates the Dataform API of every target and the BigQuery side they share.

        Raises:
            CortexDeployError: If a target is not a Dataform deployment target.
        """
        if not targets:
            return
        dataform_apis: dict[str, set[str]] = {}
        for target in targets:
            if not isinstance(target, config_schema.DataformDeploymentTargetConfig):
                raise CortexDeployError(
                    "DataformDeployer requires a DataformDeploymentTargetConfig."
                )
            repo_project = target.target_settings.repository_project_id
            dataform_apis[repo_project] = {"dataform.googleapis.com"}

        checker = self._env_checker or GcpEnvironmentChecker(
            workspace.global_config,
            workspace=workspace,
        )
        checker.validate_deployment_targets(additional_apis=dataform_apis)
        warn_partition_drift(workspace)

    @classmethod
    def create_telemetry_logger(
        cls,
        workspace: ResolvedWorkspace,
        target: config_schema.DeploymentTargetConfig,
    ) -> telemetry_logger.EventLogger | None:
        """Creates an EventLogger for a Dataform repository deployment target."""
        del workspace
        if not isinstance(target, config_schema.DataformDeploymentTargetConfig):
            return None
        return telemetry_logger.EventLogger.for_dataform_repository(
            project_id=target.target_settings.repository_project_id,
            location=target.target_settings.repository_region,
            repository_id=target.target_settings.repository_name,
            component=constants.TelemetryComponent.PLATFORM,
            type=constants.TelemetryPlatformTool.DEPLOYER,
            variant=target.type.value,
        )

    def deploy(
        self,
        global_config: config_schema.GlobalConfig,
        target_config: config_schema.DeploymentTargetConfig,
        output_dir: pathlib.Path,
    ) -> bool:
        """Deploys to Dataform."""

        if not isinstance(target_config, config_schema.DataformDeploymentTargetConfig):
            logger.error("DataformDeployer requires a DataformDeploymentTargetConfig.")
            return False

        if not output_dir.exists():
            logger.error(
                "Build output directory %s not found. Run build.py first.",
                output_dir,
            )
            return False

        if not self.provisioner.provision_workspace(settings=target_config.target_settings):
            return False

        logger.info(
            "Reconciling files to workspace '%s'...", target_config.target_settings.workspace_name
        )
        result = self.reconciler.reconcile_workspace(
            output_dir=output_dir, settings=target_config.target_settings
        )

        if result:
            project_id = target_config.target_settings.repository_project_id
            location = target_config.target_settings.repository_region
            repository_id = target_config.target_settings.repository_name
            workspace_name = target_config.target_settings.workspace_name
            dataform_url = (
                f"https://console.cloud.google.com/bigquery/dataform/locations/"
                f"{location}/repositories/{repository_id}/workspaces/{workspace_name}?project={project_id}"
            )
            logger.info("Dataform Workspace URL: %s", dataform_url)

        return result

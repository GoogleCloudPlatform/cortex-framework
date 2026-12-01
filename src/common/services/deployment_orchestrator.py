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

"""Orchestrates Dataform and Git deployments for a Cortex Framework workspace."""

from __future__ import annotations

import logging
import pathlib
from collections.abc import Callable, Mapping, Sequence
from typing import Final

from common.deployers.actions import PostDeploymentAction
from common.deployers.base import Deployer
from common.deployers.dataform.deployer import DataformDeployer
from common.deployers.git.deployer import GitDeployer
from common.errors import CortexDeployError, CortexError
from common.schemas.config_schema import (
    DeploymentTargetConfig,
    GlobalConfig,
)
from common.schemas.enums import DeploymentTargetType
from common.schemas.workspace_schema import ResolvedWorkspace
from common.services.security_reconciler import has_workspace_security_candidates

logger = logging.getLogger(__name__)


_DEPLOYER_CLASSES: Final[dict[str, type[Deployer]]] = {
    DeploymentTargetType.DATAFORM.value: DataformDeployer,
    DeploymentTargetType.GIT.value: GitDeployer,
}


class DeploymentOrchestrator:
    """Orchestrates deployments across closed ``{"dataform", "git"}`` target backends."""

    def __init__(
        self,
        workspace: ResolvedWorkspace,
        output_dir: pathlib.Path,
        deployer_factories: Mapping[str, Callable[[], Deployer]] | None = None,
        post_actions: Sequence[PostDeploymentAction] | None = None,
    ) -> None:
        """Initializes the orchestrator.

        Args:
            workspace: The resolved workspace to deploy.
            output_dir: The path where compiled artifacts are stored.
            deployer_factories: Optional mapping of target type to a callable that builds the
                deployer for it, with the dependencies and options the caller chose. A target
                type without an entry gets the built-in deployer with its defaults. A deployer
                is built only when an enabled target needs it.
            post_actions: Optional actions to run after each successful deployment.
        """
        self.workspace: ResolvedWorkspace = workspace
        self.global_config: GlobalConfig = workspace.global_config
        self.output_dir = output_dir
        self.post_actions = list(post_actions) if post_actions else []
        self._deployer_factories: dict[str, Callable[[], Deployer]] = {
            **_DEPLOYER_CLASSES,
            **(deployer_factories or {}),
        }
        # One deployer per target type: a deployer serves all the targets of its type.
        self._deployers: dict[str, Deployer] = {}

    def _get_deployer(self, target_type: str) -> Deployer:
        """Returns the deployer for ``target_type``, building it on first use.

        Raises:
            CortexDeployError: If no deployer is available for ``target_type``.
        """
        if target_type in self._deployers:
            return self._deployers[target_type]

        factory = self._deployer_factories.get(target_type)
        if factory is None:
            supported = ", ".join(sorted(self._deployer_factories))
            raise CortexDeployError(
                f"Unsupported deployment target type '{target_type}'.",
                hint=f"Supported deployment target types are: {supported}.",
            )

        deployer = factory()
        self._deployers[target_type] = deployer
        return deployer

    def _enabled_targets(self) -> list[DeploymentTargetConfig]:
        """Returns the deployment targets that are enabled in the configuration."""
        deployment_config = self.global_config.deployment
        if not deployment_config:
            return []
        return [target for target in deployment_config.targets if target.enabled]

    def preflight_deployments(self) -> None:
        """Runs target-side preflight checks, once per deployer, for the enabled targets."""
        targets_by_type: dict[str, list[DeploymentTargetConfig]] = {}
        for target in self._enabled_targets():
            targets_by_type.setdefault(target.type.value, []).append(target)
        if not targets_by_type:
            logger.info("No deployment targets found; skipping target preflight checks.")
            return

        for target_type, targets in targets_by_type.items():
            self._get_deployer(target_type).preflight(self.workspace, targets)

    def execute_deployments(self) -> bool:
        """Executes all enabled deployments defined in the configuration."""
        targets = self._enabled_targets()
        if not targets:
            logger.info("No deployment targets found.")
            return True

        all_successful = True

        for target in targets:
            target_type = target.type.value
            if not target_type:
                logger.warning("Deployment target missing 'type' attribute. Skipping.")
                all_successful = False
                continue

            enabled_modules_types: list[str] = [f.module_path for f in self.workspace.foundations]
            enabled_modules_types += [p.module_path for p in self.workspace.products]

            logger.info("Executing plugin deployer for target type: %s", target_type)
            try:
                deployer = self._get_deployer(target_type)
                telemetry_logger_instance = deployer.create_telemetry_logger(self.workspace, target)

                result = deployer.deploy(self.global_config, target, self.output_dir)
                if not result:
                    raise CortexDeployError(
                        f"Deployer plugin '{target_type}' reported a failure status.",
                        hint=(
                            "Check the target settings in config.yaml and verify that "
                            "the target environment has enough permissions."
                        ),
                    )

                if telemetry_logger_instance:
                    telemetry_logger_instance.log_batch_deployed_status(
                        optional_extensions=enabled_modules_types
                    )

                for action in self.post_actions:
                    logger.info("Executing post-deployment action: %s", action.__class__.__name__)
                    if not action.execute(self.global_config, target, self.output_dir):
                        raise CortexDeployError(
                            f"Post-deployment action failed for target '{target_type}'.",
                            hint=(
                                "Check the logs for post-deployment action details and "
                                "check your target resources."
                            ),
                        )

                    if telemetry_logger_instance:
                        telemetry_logger_instance.log_batch_post_deploy_success_status(
                            optional_extensions=enabled_modules_types
                        )

            except CortexError:
                raise
            except Exception as exc:
                raise CortexDeployError(
                    f"Deployer logic for '{target_type}' failed unexpectedly: {exc}",
                    hint=(
                        "Check the traceback in logs or contact the Cortex Framework team for help."
                    ),
                ) from exc

        if all_successful and has_workspace_security_candidates(self.workspace):
            logger.warning(
                "Workspace declares Row/Column-Level Security: column policyTags on newly "
                "materialized governed tables and newly added columns remain unattached until "
                "'cortex-apply-security --config <config.yaml>' runs after Dataform workflow "
                "execution (and stale Row Access Policies are reconciled at that step)."
            )

        return all_successful

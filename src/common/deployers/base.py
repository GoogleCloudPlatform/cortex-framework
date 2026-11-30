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

"""Base deployer interface for Cortex Framework deployers."""

from __future__ import annotations

import abc
import pathlib
from collections.abc import Sequence

from common.schemas.config_schema import DeploymentTargetConfig, GlobalConfig
from common.schemas.workspace_schema import ResolvedWorkspace
from common.services.telemetry import telemetry_logger


class Deployer(abc.ABC):
    """Abstract base class for all deployers (Interface only)."""

    def preflight(
        self,
        workspace: ResolvedWorkspace,
        targets: Sequence[DeploymentTargetConfig],
    ) -> None:
        """Optional target-side preflight validation executed before build/deploy.

        Called once per run with all the enabled targets this deployer serves.
        """
        del workspace, targets

    @classmethod
    def create_telemetry_logger(
        cls,
        workspace: ResolvedWorkspace,
        target: DeploymentTargetConfig,
    ) -> telemetry_logger.EventLogger | None:
        """Creates an EventLogger instance appropriate for the given deployment target."""
        del workspace, target
        return None

    @abc.abstractmethod
    def deploy(
        self,
        global_config: GlobalConfig,
        target: DeploymentTargetConfig,
        output_dir: pathlib.Path,
    ) -> bool:
        """Executes deployment using configuration context.

        Args:
            global_config: The global configuration.
            target: The deployment target configuration.
            output_dir: The path where compiled artifacts are stored.

        Returns:
            True if successful, False otherwise.
        """
        pass

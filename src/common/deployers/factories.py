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

"""Builds the deployer factories for a run from each deployer's own dependencies and options."""

from __future__ import annotations

from collections.abc import Callable
from typing import assert_never

from common.deployers.base import Deployer
from common.deployers.dataform.deployer import DataformDeployer
from common.deployers.git.deployer import GitDeployer
from common.schemas.enums import DeploymentTargetType
from common.services.gcp_environment_checker import GcpEnvironmentChecker


def build_deployer_factories(
    *,
    env_checker: GcpEnvironmentChecker,
    auto_approve: bool,
) -> dict[str, Callable[[], Deployer]]:
    """Returns a deployer factory for every deployment target type.

    Each argument goes only to the deployer that uses it. Every ``DeploymentTargetType`` is
    matched explicitly, so mypy rejects a new target type until it is wired here. It cannot
    silently get a deployer with default options.

    Args:
        env_checker: The checker on which the Dataform deployer runs its GCP target checks. It
            carries the provisioning flags.
        auto_approve: Whether the Git deployer approves its interactive prompts automatically.

    Returns:
        A mapping of target type to a callable that builds the deployer for it.
    """
    factories: dict[str, Callable[[], Deployer]] = {}
    for target_type in DeploymentTargetType:
        match target_type:
            case DeploymentTargetType.DATAFORM:
                factories[target_type.value] = lambda: DataformDeployer(env_checker=env_checker)
            case DeploymentTargetType.GIT:
                factories[target_type.value] = lambda: GitDeployer(auto_approve=auto_approve)
            case _:
                assert_never(target_type)
    return factories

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

"""Tests for common/deployers/factories.py."""

from unittest import mock

from common.deployers.factories import build_deployer_factories
from common.schemas.enums import DeploymentTargetType
from common.services.gcp_environment_checker import GcpEnvironmentChecker


def test_build_deployer_factories_covers_every_target_type() -> None:
    checker = mock.MagicMock(spec=GcpEnvironmentChecker)

    factories = build_deployer_factories(env_checker=checker, auto_approve=False)

    assert set(factories) == {target_type.value for target_type in DeploymentTargetType}


@mock.patch("common.deployers.factories.GitDeployer")
@mock.patch("common.deployers.factories.DataformDeployer")
def test_build_deployer_factories_builds_each_deployer_on_demand_with_its_own_options(
    mock_dataform_cls: mock.MagicMock,
    mock_git_cls: mock.MagicMock,
) -> None:
    checker = mock.MagicMock(spec=GcpEnvironmentChecker)

    factories = build_deployer_factories(env_checker=checker, auto_approve=True)

    # Nothing is built until a factory is called.
    mock_dataform_cls.assert_not_called()
    mock_git_cls.assert_not_called()

    assert factories["dataform"]() is mock_dataform_cls.return_value
    assert factories["git"]() is mock_git_cls.return_value
    mock_dataform_cls.assert_called_once_with(env_checker=checker)
    mock_git_cls.assert_called_once_with(auto_approve=True)

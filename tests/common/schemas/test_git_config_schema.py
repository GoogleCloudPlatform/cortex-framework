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

import pytest
from pydantic import ValidationError

from common.schemas.config_schema import (
    DeploymentConfig,
    GitAuthConfig,
    GitDeploymentTargetConfig,
    GitTargetSettings,
)
from common.schemas.enums import DeploymentTargetType


def test_git_auth_config_defaults():
    """Verify GitAuthConfig defaults."""
    auth = GitAuthConfig.model_validate({})
    assert auth.credentials_env_var is None
    assert auth.credentials_path is None
    assert auth.strict_host_key_checking is True
    assert auth.allow_system_auth is True
    assert auth.ssh_known_hosts_path is None


def test_git_auth_config_with_env_var():
    """Verify GitAuthConfig with credentialsEnvVar."""
    auth = GitAuthConfig.model_validate({"credentialsEnvVar": "MY_DEPLOY_KEY"})
    assert auth.credentials_env_var == "MY_DEPLOY_KEY"
    assert auth.credentials_path is None


def test_git_auth_config_with_path():
    """Verify GitAuthConfig with credentialsPath."""
    auth = GitAuthConfig.model_validate({"credentialsPath": "~/.ssh/id_rsa"})
    assert auth.credentials_path == "~/.ssh/id_rsa"
    assert auth.credentials_env_var is None


def test_git_auth_config_mutually_exclusive_rejected():
    """Verify that specifying both credentialsEnvVar and credentialsPath raises ValidationError."""
    with pytest.raises(
        ValidationError,
        match="Cannot specify both 'credentialsEnvVar' and 'credentialsPath'",
    ):
        GitAuthConfig.model_validate(
            {
                "credentialsEnvVar": "MY_DEPLOY_KEY",
                "credentialsPath": "~/.ssh/id_rsa",
            }
        )


def test_git_target_settings_defaults():
    """Verify GitTargetSettings defaults."""
    settings = GitTargetSettings.model_validate(
        {
            "repositoryUrl": "git@github.com:org/repo.git",
        }
    )
    assert settings.repository_url == "git@github.com:org/repo.git"
    assert settings.branch == "main"
    assert settings.target_dir == ""
    assert settings.commit_message == "Deploy Cortex Framework artifacts {timestamp}"
    assert settings.author_name is None
    assert settings.author_email is None
    assert settings.ignore_patterns == []
    assert settings.push is True
    assert settings.skip_preflight_checks is False
    assert settings.auth.allow_system_auth is True


@pytest.mark.parametrize(
    "valid_email",
    [
        "deployer@company.com",
        "12345+cortex-bot@users.noreply.github.com",
        "  ci-bot@internal-host  ",
    ],
)
def test_git_target_settings_valid_author_email(valid_email: str):
    settings = GitTargetSettings.model_validate(
        {
            "repositoryUrl": "git@github.com:org/repo.git",
            "authorEmail": valid_email,
            "authorName": "  CI Release Bot  ",
        }
    )
    assert settings.author_email == valid_email.strip()
    assert settings.author_name == "CI Release Bot"


def test_git_target_settings_blank_author_fields_normalize_to_none():
    settings = GitTargetSettings.model_validate(
        {
            "repositoryUrl": "git@github.com:org/repo.git",
            "authorEmail": "   ",
            "authorName": "   ",
        }
    )
    assert settings.author_email is None
    assert settings.author_name is None


@pytest.mark.parametrize(
    "invalid_email",
    [
        "not-an-email",
        "user@host with spaces",
        "<user@company.com>",
        "-flag@company.com",
        "user@a@b.com",
        "user@company.com\nInjected",
    ],
)
def test_git_target_settings_invalid_author_email_rejected(invalid_email: str):
    with pytest.raises(ValidationError, match="Invalid authorEmail"):
        GitTargetSettings.model_validate(
            {
                "repositoryUrl": "git@github.com:org/repo.git",
                "authorEmail": invalid_email,
            }
        )


@pytest.mark.parametrize("invalid_name", ["Bad <Name>", "Line1\nLine2", "Null\x00Name"])
def test_git_target_settings_invalid_author_name_rejected(invalid_name: str):
    with pytest.raises(ValidationError, match="authorName must not contain"):
        GitTargetSettings.model_validate(
            {
                "repositoryUrl": "git@github.com:org/repo.git",
                "authorName": invalid_name,
            }
        )


def test_git_target_settings_forbidden_extra_fields():
    """Verify that dropped/extra fields like forcePush or cleanTargetDir are forbidden."""
    with pytest.raises(ValidationError):
        GitTargetSettings.model_validate(
            {
                "repositoryUrl": "git@github.com:org/repo.git",
                "cleanTargetDir": True,
            }
        )

    with pytest.raises(ValidationError):
        GitTargetSettings.model_validate(
            {
                "repositoryUrl": "git@github.com:org/repo.git",
                "forcePush": True,
            }
        )


def test_deployment_config_parses_git_target():
    """Verify DeploymentConfig parses git target correctly via discriminated union."""
    raw = {
        "targets": [
            {
                "type": "git",
                "enabled": True,
                "targetSettings": {
                    "repositoryUrl": "https://github.com/my-org/my-repo.git",
                    "branch": "release/v7",
                    "targetDir": "pipelines/sap",
                    "ignorePatterns": [".git*", "README.md"],
                    "commitMessage": "Deploy v7.1",
                    "authorName": "Release Bot",
                    "authorEmail": "release-bot@my-org.com",
                    "push": False,
                    "auth": {
                        "credentialsEnvVar": "GIT_TOKEN",
                    },
                },
            }
        ]
    }
    config = DeploymentConfig.model_validate(raw)
    assert len(config.targets) == 1
    target = config.targets[0]
    assert isinstance(target, GitDeploymentTargetConfig)
    assert target.type == DeploymentTargetType.GIT
    assert target.enabled is True
    assert target.target_settings.repository_url == "https://github.com/my-org/my-repo.git"
    assert target.target_settings.branch == "release/v7"
    assert target.target_settings.target_dir == "pipelines/sap"
    assert target.target_settings.ignore_patterns == [".git*", "README.md"]
    assert target.target_settings.commit_message == "Deploy v7.1"
    assert target.target_settings.author_name == "Release Bot"
    assert target.target_settings.author_email == "release-bot@my-org.com"
    assert target.target_settings.push is False
    assert target.target_settings.auth.credentials_env_var == "GIT_TOKEN"

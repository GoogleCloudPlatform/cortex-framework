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

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from common.deployers.git.services.client import GitClient
from common.deployers.git.services.validator import GitPreflightValidator
from common.errors import CortexGitValidationError
from common.schemas.config_schema import GitAuthConfig, GitTargetSettings


def test_validator_config_syntax_valid(tmp_path: Path):
    settings = GitTargetSettings(
        repositoryUrl="git@github.com:org/repo.git",
        branch="release/v7",
        targetDir="dataform/sap",
    )
    validator = GitPreflightValidator(settings=settings, output_dir=tmp_path)
    parsed_url = validator.validate_config_syntax()
    assert parsed_url.host == "github.com"
    assert parsed_url.repo_name == "repo"


@pytest.mark.parametrize(
    "invalid_branch",
    [
        "feature..branch",
        "feature branch",
        "branch~1",
        "branch^2",
        "branch:bad",
        "branch?bad",
        "branch*bad",
        "branch[0]",
        "/leading_slash",
        "trailing_slash/",
        "-leading-dash",
        "bad.lock",
    ],
)
def test_validator_config_syntax_invalid_branch(tmp_path: Path, invalid_branch: str):
    settings = GitTargetSettings(
        repositoryUrl="git@github.com:org/repo.git",
        branch="main",
    )
    # Bypass pydantic validation directly to test validator check
    settings.branch = invalid_branch
    validator = GitPreflightValidator(settings=settings, output_dir=tmp_path)
    with pytest.raises(CortexGitValidationError, match="violates Git reference naming rules"):
        validator.validate_config_syntax()


def test_validator_config_syntax_target_dir_traversal(tmp_path: Path):
    settings = GitTargetSettings(
        repositoryUrl="git@github.com:org/repo.git",
        targetDir="../forbidden",
    )
    validator = GitPreflightValidator(settings=settings, output_dir=tmp_path)
    with pytest.raises(CortexGitValidationError, match="path traversal"):
        validator.validate_config_syntax()


def test_validator_config_syntax_target_dir_dot_git(tmp_path: Path):
    settings = GitTargetSettings(
        repositoryUrl="git@github.com:org/repo.git",
        targetDir=".git/hooks",
    )
    validator = GitPreflightValidator(settings=settings, output_dir=tmp_path)
    with pytest.raises(CortexGitValidationError, match="cannot target the '.git' directory"):
        validator.validate_config_syntax()


def test_validator_host_tooling_missing_git_binary(tmp_path: Path):
    mock_client = MagicMock(spec=GitClient)
    mock_client.is_git_installed.return_value = False
    settings = GitTargetSettings(repositoryUrl="git@github.com:org/repo.git")
    validator = GitPreflightValidator(settings=settings, output_dir=tmp_path, client=mock_client)
    parsed = validator.validate_config_syntax()

    with pytest.raises(CortexGitValidationError, match="Git executable is not installed"):
        validator.validate_host_tooling(parsed)


def test_validator_host_tooling_old_git_version(tmp_path: Path):
    mock_client = MagicMock(spec=GitClient)
    mock_client.is_git_installed.return_value = True
    mock_client.get_git_version.return_value = (2, 20, 0)
    settings = GitTargetSettings(repositoryUrl="git@github.com:org/repo.git")
    validator = GitPreflightValidator(settings=settings, output_dir=tmp_path, client=mock_client)
    parsed = validator.validate_config_syntax()

    with pytest.raises(CortexGitValidationError, match="older than minimum required"):
        validator.validate_host_tooling(parsed)


def test_validator_payload_integrity_missing_output_dir(tmp_path: Path):
    non_existent = tmp_path / "non_existent_dist"
    settings = GitTargetSettings(repositoryUrl="git@github.com:org/repo.git")
    validator = GitPreflightValidator(settings=settings, output_dir=non_existent)

    with pytest.raises(CortexGitValidationError, match="does not exist"):
        validator.validate_payload_integrity()


def test_validator_payload_integrity_missing_dataform_artifacts(tmp_path: Path):
    dist_dir = tmp_path / "dist"
    dist_dir.mkdir()
    # Empty directory without dataform assets
    settings = GitTargetSettings(repositoryUrl="git@github.com:org/repo.git")
    validator = GitPreflightValidator(settings=settings, output_dir=dist_dir)

    with pytest.raises(CortexGitValidationError, match="does not contain Dataform artifacts"):
        validator.validate_payload_integrity()


def test_validator_payload_integrity_valid(tmp_path: Path):
    dist_dir = tmp_path / "dist"
    dist_dir.mkdir()
    (dist_dir / "workflow_settings.yaml").write_text("defaultProject: p1")

    settings = GitTargetSettings(repositoryUrl="git@github.com:org/repo.git")
    validator = GitPreflightValidator(settings=settings, output_dir=dist_dir)
    validator.validate_payload_integrity()


def test_validator_remote_probe_branch_creation_confirmation(tmp_path: Path):
    dist_dir = tmp_path / "dist"
    dist_dir.mkdir()
    (dist_dir / "dataform.json").write_text("{}")

    mock_client = MagicMock(spec=GitClient)
    # Remote has main, but we are targeting feature/new
    mock_client.ls_remote.return_value = ["abc1234 refs/heads/main"]

    settings = GitTargetSettings(
        repositoryUrl="git@github.com:org/repo.git",
        branch="feature/new",
        auth=GitAuthConfig(strictHostKeyChecking=False),
    )

    # When user rejects creation
    validator_rejected = GitPreflightValidator(
        settings=settings,
        output_dir=dist_dir,
        client=mock_client,
        confirm_callback=lambda prompt: False,
    )
    parsed = validator_rejected.validate_config_syntax()
    with pytest.raises(
        CortexGitValidationError, match="branch 'feature/new' does not exist on remote"
    ):
        validator_rejected.validate_remote_probe(parsed)

    # When auto-approved
    validator_approved = GitPreflightValidator(
        settings=settings,
        output_dir=dist_dir,
        client=mock_client,
        auto_approve=True,
    )
    # Should not raise
    validator_approved.validate_remote_probe(parsed)


def test_validator_remote_probe_prefix_branch_does_not_match(tmp_path: Path):
    dist_dir = tmp_path / "dist"
    dist_dir.mkdir()
    (dist_dir / "dataform.json").write_text("{}")

    mock_client = MagicMock(spec=GitClient)
    # Remote only has main-dev, NOT main
    mock_client.ls_remote.return_value = ["abc1234\trefs/heads/main-dev"]

    settings = GitTargetSettings(
        repositoryUrl="git@github.com:org/repo.git",
        branch="main",
        auth=GitAuthConfig(strictHostKeyChecking=False),
    )
    validator = GitPreflightValidator(
        settings=settings,
        output_dir=dist_dir,
        client=mock_client,
        confirm_callback=lambda prompt: False,
    )
    parsed = validator.validate_config_syntax()
    with pytest.raises(CortexGitValidationError, match="branch 'main' does not exist on remote"):
        validator.validate_remote_probe(parsed)


def test_validator_host_tooling_empty_credentials_file(tmp_path: Path):
    empty_creds = tmp_path / "empty_creds.txt"
    empty_creds.write_text("   \n")
    mock_client = MagicMock(spec=GitClient)
    mock_client.is_git_installed.return_value = True
    mock_client.get_git_version.return_value = (2, 39, 0)
    settings = GitTargetSettings(
        repositoryUrl="https://github.com/org/repo.git",
        auth=GitAuthConfig(credentialsPath=str(empty_creds)),
    )
    validator = GitPreflightValidator(settings=settings, output_dir=tmp_path, client=mock_client)
    parsed = validator.validate_config_syntax()

    with pytest.raises(CortexGitValidationError, match="Credentials file is empty"):
        validator.validate_host_tooling(parsed)


def _isolate_validator_git_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, gitconfig_content: str = ""
) -> None:
    fake_home = tmp_path / "fake_home"
    fake_home.mkdir(exist_ok=True)
    global_gitconfig = fake_home / ".gitconfig"
    global_gitconfig.write_text(gitconfig_content)
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(fake_home / ".config"))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(global_gitconfig))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for var in (
        "GIT_AUTHOR_EMAIL",
        "GIT_COMMITTER_EMAIL",
        "GIT_CONFIG_PARAMETERS",
        "GIT_CONFIG_COUNT",
    ):
        monkeypatch.delenv(var, raising=False)


def test_validator_config_syntax_rejects_padded_branch_and_whitespace_target_dir(tmp_path: Path):
    settings = GitTargetSettings(repositoryUrl="git@github.com:org/repo.git", branch=" main ")
    validator = GitPreflightValidator(settings=settings, output_dir=tmp_path)
    with pytest.raises(CortexGitValidationError, match="violates Git reference naming rules"):
        validator.validate_config_syntax()

    ws_target_settings = GitTargetSettings(
        repositoryUrl="git@github.com:org/repo.git",
        targetDir="   ",
    )
    ws_validator = GitPreflightValidator(settings=ws_target_settings, output_dir=tmp_path)
    with pytest.raises(CortexGitValidationError, match="cannot consist only of whitespace"):
        ws_validator.validate_config_syntax()


def test_validator_host_tooling_non_utf8_credentials_file(tmp_path: Path):
    binary_creds = tmp_path / "binary_creds.bin"
    binary_creds.write_bytes(b"\x80\x81\x82\xff")
    mock_client = MagicMock(spec=GitClient)
    mock_client.is_git_installed.return_value = True
    mock_client.get_git_version.return_value = (2, 39, 0)
    settings = GitTargetSettings(
        repositoryUrl="https://github.com/org/repo.git",
        auth=GitAuthConfig(credentialsPath=str(binary_creds)),
    )
    validator = GitPreflightValidator(settings=settings, output_dir=tmp_path, client=mock_client)
    with pytest.raises(CortexGitValidationError, match="Failed to read credentials file"):
        validator.validate_host_tooling(validator.validate_config_syntax())


def test_validator_host_tooling_missing_author_email_fails_fast(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _isolate_validator_git_env(monkeypatch, tmp_path, "")

    settings = GitTargetSettings(repositoryUrl="https://github.com/org/repo.git")
    validator = GitPreflightValidator(settings=settings, output_dir=tmp_path)
    parsed = validator.validate_config_syntax()

    with pytest.raises(
        CortexGitValidationError, match="Git commit author email is not configured"
    ) as exc_info:
        validator.validate_host_tooling(parsed)
    assert exc_info.value.hint is not None
    assert "targetSettings.authorEmail" in exc_info.value.hint


def test_validator_host_tooling_ignores_cwd_repo_local_email(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _isolate_validator_git_env(monkeypatch, tmp_path, "")
    unrelated_repo = tmp_path / "unrelated_cwd_repo"
    unrelated_repo.mkdir()
    client = GitClient()
    client.init(unrelated_repo, initial_branch="main")
    client._run(["config", "--local", "user.email", "cwd-only@example.com"], cwd=unrelated_repo)
    monkeypatch.chdir(unrelated_repo)

    settings = GitTargetSettings(repositoryUrl="https://github.com/org/repo.git")
    validator = GitPreflightValidator(settings=settings, output_dir=tmp_path, client=client)

    with pytest.raises(CortexGitValidationError, match="Git commit author email is not configured"):
        validator.validate_host_tooling(validator.validate_config_syntax())


def test_validator_host_tooling_accepts_config_author_email(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _isolate_validator_git_env(monkeypatch, tmp_path, "")

    settings = GitTargetSettings(
        repositoryUrl="https://github.com/org/repo.git",
        authorEmail="ci-bot@company.com",
    )
    validator = GitPreflightValidator(settings=settings, output_dir=tmp_path)
    validator.validate_host_tooling(validator.validate_config_syntax())


def test_validator_host_tooling_accepts_env_author_emails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _isolate_validator_git_env(monkeypatch, tmp_path, "")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "dev@company.com")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "dev@company.com")

    settings = GitTargetSettings(repositoryUrl="https://github.com/org/repo.git")
    validator = GitPreflightValidator(settings=settings, output_dir=tmp_path)
    validator.validate_host_tooling(validator.validate_config_syntax())


def test_validator_host_tooling_defers_when_include_if_present(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _isolate_validator_git_env(
        monkeypatch,
        tmp_path,
        '[includeIf "hasconfig:remote.*.url:https://github.com/**"]\n'
        "\tpath = /tmp/work.gitconfig\n",
    )

    settings = GitTargetSettings(repositoryUrl="https://github.com/org/repo.git")
    validator = GitPreflightValidator(settings=settings, output_dir=tmp_path)
    validator.validate_host_tooling(validator.validate_config_syntax())


def test_validator_host_tooling_defers_when_onbranch_include_if_present(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _isolate_validator_git_env(
        monkeypatch,
        tmp_path,
        '[includeIf "onbranch:main"]\n\tpath = /tmp/work.gitconfig\n',
    )

    settings = GitTargetSettings(repositoryUrl="https://github.com/org/repo.git")
    validator = GitPreflightValidator(settings=settings, output_dir=tmp_path)
    validator.validate_host_tooling(validator.validate_config_syntax())


@pytest.mark.parametrize(
    "include_if_header",
    [
        '[includeIf "gitdir:~/work/"]',
        '[includeIf "gitdir/i:~/work/"]',
    ],
)
def test_validator_host_tooling_fails_fast_on_gitdir_only_include_if(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, include_if_header: str
):
    _isolate_validator_git_env(
        monkeypatch,
        tmp_path,
        f"{include_if_header}\n\tpath = /tmp/work.gitconfig\n",
    )

    settings = GitTargetSettings(repositoryUrl="https://github.com/org/repo.git")
    validator = GitPreflightValidator(settings=settings, output_dir=tmp_path)

    with pytest.raises(CortexGitValidationError, match="Git commit author email is not configured"):
        validator.validate_host_tooling(validator.validate_config_syntax())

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

from pytest_mock import MockerFixture

from common.deployers.git.deployer import GitDeployer
from common.deployers.git.services.client import GitClient
from common.schemas.config_schema import (
    DataConfig,
    DataFoundationModuleConfig,
    DatasetConfig,
    DeploymentConfig,
    GitAuthConfig,
    GitDeploymentTargetConfig,
    GitTargetSettings,
    GlobalConfig,
    ModulesConfig,
)
from common.schemas.enums import DeploymentTargetType
from common.schemas.workspace_schema import ResolvedWorkspace
from common.services.deployment_orchestrator import DeploymentOrchestrator
from common.services.telemetry import constants
from common.services.workspace_resolver import WorkspaceResolver


def test_git_deployer_resolved_by_orchestrator(tmp_path: Path) -> None:
    """Verify that DeploymentOrchestrator resolves 'git' target type to GitDeployer."""
    mock_workspace = MagicMock(spec=ResolvedWorkspace)
    mock_workspace.global_config = MagicMock(spec=GlobalConfig)
    orchestrator = DeploymentOrchestrator(mock_workspace, tmp_path)
    deployer = orchestrator._get_deployer("git")
    assert isinstance(deployer, GitDeployer)


def test_git_deployer_rejects_non_git_target(tmp_path: Path) -> None:
    deployer = GitDeployer()
    mock_global_config = MagicMock(spec=GlobalConfig)
    mock_target = MagicMock()  # Not GitDeploymentTargetConfig

    assert deployer.deploy(mock_global_config, mock_target, tmp_path) is False


def test_git_deployer_local_bare_repo_lifecycle(tmp_path: Path) -> None:
    """End-to-end unit test: deploys to a local bare Git repo, verifies commits and files."""
    client = GitClient()

    # 1. Setup local bare Git remote
    remote_dir = tmp_path / "remote.git"
    remote_dir.mkdir()
    client._run(["init", "--bare", str(remote_dir)])

    # 2. Setup dist/ with Dataform package
    dist_dir = tmp_path / "dist"
    dist_dir.mkdir()
    (dist_dir / "workflow_settings.yaml").write_text("defaultProject: p1\n")
    (dist_dir / "definitions").mkdir()
    (dist_dir / "definitions" / "customers.sqlx").write_text(
        "config { type: 'table' }\nSELECT 1 AS id;\n"
    )

    # 3. Setup GlobalConfig and GitDeploymentTargetConfig
    target_settings = GitTargetSettings(
        repositoryUrl=str(remote_dir),
        branch="main",
        targetDir="cortex_models",
        commitMessage="Deploy Cortex test package {timestamp}",
        authorName="Cortex CI Bot",
        authorEmail="cortex-ci@example.com",
        push=True,
        auth=GitAuthConfig(strictHostKeyChecking=False),
    )
    target_config = GitDeploymentTargetConfig(
        type=DeploymentTargetType.GIT,
        enabled=True,
        targetSettings=target_settings,
    )

    data_config = DataConfig(
        bigQueryLocation="US",
        modules=ModulesConfig(foundation=[], product=[]),
    )
    global_config = GlobalConfig(
        deployment=DeploymentConfig(targets=[target_config]),
        data=data_config,
    )

    deployer = GitDeployer(auto_approve=True)

    # 4. First Deployment
    success = deployer.deploy(
        global_config=global_config,
        target_config=target_config,
        output_dir=dist_dir,
    )
    assert success is True

    # 5. Verify contents and commit metadata in remote branch
    clone_verify_dir = tmp_path / "verify"
    client.clone(str(remote_dir), clone_verify_dir, branch="main")

    assert (clone_verify_dir / "cortex_models" / "workflow_settings.yaml").exists()
    assert (clone_verify_dir / "cortex_models" / "definitions" / "customers.sqlx").exists()
    commit_sha_1 = client.rev_parse(clone_verify_dir, "HEAD")
    assert len(commit_sha_1) == 40
    log_ident = client._run(
        ["log", "-1", "--format=%an <%ae>%n%cn <%ce>"], cwd=clone_verify_dir
    ).stdout.strip()
    assert log_ident.splitlines() == [
        "Cortex CI Bot <cortex-ci@example.com>",
        "Cortex CI Bot <cortex-ci@example.com>",
    ]

    # 6. Second Deployment (Idempotent No-Op)
    success_noop = deployer.deploy(
        global_config=global_config,
        target_config=target_config,
        output_dir=dist_dir,
    )
    assert success_noop is True

    # Verify no new commits were pushed
    client._run(["pull"], cwd=clone_verify_dir)
    commit_sha_2 = client.rev_parse(clone_verify_dir, "HEAD")
    assert commit_sha_2 == commit_sha_1


def test_git_deployer_dry_run_push_false(tmp_path: Path) -> None:
    """Verifies that setting push=False does not mutate the remote branch."""
    client = GitClient()

    # 1. Setup local bare Git remote with an initial commit
    remote_dir = tmp_path / "remote.git"
    remote_dir.mkdir()
    client._run(["init", "--bare", "-b", "main", str(remote_dir)])

    # Setup seed repo to push initial commit
    seed_dir = tmp_path / "seed"
    seed_dir.mkdir()
    client.init(seed_dir, initial_branch="main")
    (seed_dir / "README.md").write_text("initial")
    client.add(seed_dir)
    client.commit(seed_dir, message="seed", author_email="seed@example.com")
    client.push(seed_dir, remote=str(remote_dir), branch="main")
    initial_sha = client.ls_remote(str(remote_dir), heads_only=True)[0].split()[0]

    # 2. Setup dist/
    dist_dir = tmp_path / "dist"
    dist_dir.mkdir()
    (dist_dir / "workflow_settings.yaml").write_text("defaultProject: p1\n")

    # 3. Target with push: False
    target_settings = GitTargetSettings(
        repositoryUrl=str(remote_dir),
        branch="main",
        authorEmail="dry-run@example.com",
        push=False,  # Dry run
        auth=GitAuthConfig(strictHostKeyChecking=False),
    )
    target_config = GitDeploymentTargetConfig(
        type=DeploymentTargetType.GIT,
        enabled=True,
        targetSettings=target_settings,
    )
    data_config = DataConfig(
        bigQueryLocation="US",
        modules=ModulesConfig(foundation=[], product=[]),
    )
    global_config = GlobalConfig(
        deployment=DeploymentConfig(targets=[target_config]),
        data=data_config,
    )

    deployer = GitDeployer(auto_approve=True)
    success = deployer.deploy(
        global_config=global_config,
        target_config=target_config,
        output_dir=dist_dir,
    )
    assert success is True

    # Verify remote branch remains unchanged
    current_remote_sha = client.ls_remote(str(remote_dir), heads_only=True)[0].split()[0]
    assert current_remote_sha == initial_sha


def test_git_deployer_orchestrator_telemetry_uses_bq_datasets(
    tmp_path: Path, mocker: MockerFixture
) -> None:
    """Verifies telemetry uses the first foundation module's source dataset."""
    mock_for_bq = mocker.patch(
        "common.services.telemetry.telemetry_logger.EventLogger.for_bq_datasets"
    )
    mock_for_dataform = mocker.patch(
        "common.services.telemetry.telemetry_logger.EventLogger.for_dataform_repository"
    )
    mock_event_logger = MagicMock()
    mock_for_bq.return_value = mock_event_logger

    target_config = GitDeploymentTargetConfig(
        type=DeploymentTargetType.GIT,
        enabled=True,
        targetSettings=GitTargetSettings(
            repositoryUrl="https://git.example.com/org/repo.git",
            branch="main",
        ),
    )
    data_config = DataConfig(
        bigQueryLocation="US",
        datasets=[
            DatasetConfig(id="other_target", projectId="other-project", datasetId="other_dataset"),
            DatasetConfig(id="sfdc_raw", projectId="source-project", datasetId="sfdc_raw_dataset"),
        ],
        modules=ModulesConfig(
            foundation=[
                DataFoundationModuleConfig(
                    moduleId="sfdc",
                    modulePath="cortex.sfdc.foundations.sfdc",
                    dataSourceId="sfdc_raw",
                    dataTargetId="other_target",
                )
            ],
            product=[],
        ),
    )
    global_config = GlobalConfig(
        deployment=DeploymentConfig(targets=[target_config]),
        data=data_config,
    )

    # The built-in Git deployer supplies the telemetry logger; only its deploy step is stubbed.
    mocker.patch.object(GitDeployer, "deploy", return_value=True)

    orchestrator = DeploymentOrchestrator(
        workspace=WorkspaceResolver.resolve(global_config),
        output_dir=tmp_path,
    )

    assert orchestrator.execute_deployments() is True
    mock_for_dataform.assert_not_called()
    mock_for_bq.assert_called_once_with(
        project_id="source-project",
        location="US",
        target_bq_dataset="sfdc_raw_dataset",
        component=constants.TelemetryComponent.PLATFORM,
        type=constants.TelemetryPlatformTool.DEPLOYER,
        variant="git",
    )
    mock_event_logger.log_batch_deployed_status.assert_called_once_with(
        optional_extensions=["cortex.sfdc.foundations.sfdc"]
    )


def test_git_deployer_non_existent_local_path_initializes_bare_repo(tmp_path: Path) -> None:
    """Verifies deploying to a non-existent local path initializes a bare repo and pushes."""
    client = GitClient()
    non_existent_remote = tmp_path / "new_bare_repo.git"
    assert not non_existent_remote.exists()

    dist_dir = tmp_path / "dist"
    dist_dir.mkdir()
    (dist_dir / "workflow_settings.yaml").write_text("defaultProject: p1\n")
    (dist_dir / "definitions").mkdir()
    (dist_dir / "definitions" / "orders.sqlx").write_text("SELECT 1 AS order_id;\n")

    target_settings = GitTargetSettings(
        repositoryUrl=str(non_existent_remote),
        branch="main",
        authorEmail="deployer@example.com",
        push=True,
        auth=GitAuthConfig(strictHostKeyChecking=False),
    )
    target_config = GitDeploymentTargetConfig(
        type=DeploymentTargetType.GIT,
        enabled=True,
        targetSettings=target_settings,
    )
    global_config = GlobalConfig(
        deployment=DeploymentConfig(targets=[target_config]),
        data=DataConfig(
            bigQueryLocation="US",
            modules=ModulesConfig(foundation=[], product=[]),
        ),
    )

    deployer = GitDeployer(auto_approve=True)
    assert deployer.deploy(global_config, target_config, dist_dir) is True
    assert non_existent_remote.exists()

    verify_dir = tmp_path / "verify_new_local"
    client.clone(str(non_existent_remote), verify_dir, branch="main")
    assert (verify_dir / "workflow_settings.yaml").exists()
    assert (verify_dir / "definitions" / "orders.sqlx").exists()


def test_git_deployer_fails_fast_when_author_email_missing(
    tmp_path: Path, monkeypatch: object
) -> None:
    """Verifies GitDeployer fails in preflight when no author email is configured anywhere."""
    import pytest

    from common.errors import CortexGitValidationError

    mp: pytest.MonkeyPatch = monkeypatch  # type: ignore[assignment]
    empty_home = tmp_path / "empty_home"
    empty_home.mkdir()
    empty_gitconfig = empty_home / ".gitconfig"
    empty_gitconfig.write_text("")
    mp.setenv("HOME", str(empty_home))
    mp.setenv("XDG_CONFIG_HOME", str(empty_home / ".config"))
    mp.setenv("GIT_CONFIG_GLOBAL", str(empty_gitconfig))
    mp.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for var in (
        "GIT_AUTHOR_EMAIL",
        "GIT_COMMITTER_EMAIL",
        "GIT_CONFIG_PARAMETERS",
        "GIT_CONFIG_COUNT",
    ):
        mp.delenv(var, raising=False)

    remote_dir = tmp_path / "remote.git"
    dist_dir = tmp_path / "dist"
    dist_dir.mkdir()
    (dist_dir / "workflow_settings.yaml").write_text("defaultProject: p1\n")

    target_settings = GitTargetSettings(
        repositoryUrl=str(remote_dir),
        branch="main",
        auth=GitAuthConfig(strictHostKeyChecking=False),
    )
    target_config = GitDeploymentTargetConfig(
        type=DeploymentTargetType.GIT,
        enabled=True,
        targetSettings=target_settings,
    )
    global_config = GlobalConfig(
        deployment=DeploymentConfig(targets=[target_config]),
        data=DataConfig(
            bigQueryLocation="US",
            modules=ModulesConfig(foundation=[], product=[]),
        ),
    )

    deployer = GitDeployer(auto_approve=True)
    with pytest.raises(CortexGitValidationError, match="Git commit author email is not configured"):
        deployer.deploy(global_config, target_config, dist_dir)
    assert not remote_dir.exists()


def test_git_deployer_skip_preflight_checks_propagates_ls_remote_error(tmp_path: Path) -> None:
    """Verifies ls-remote errors propagate in _prepare_repository when skipPreflightChecks=True."""
    import pytest

    from common.errors import CortexGitRemoteError

    dist_dir = tmp_path / "dist"
    dist_dir.mkdir()
    (dist_dir / "workflow_settings.yaml").write_text("defaultProject: p1\n")

    mock_client = MagicMock(spec=GitClient)
    mock_client.is_git_installed.return_value = True
    mock_client.get_git_version.return_value = (2, 40, 0)
    mock_client.ls_remote.side_effect = CortexGitRemoteError("Remote repository not found")

    target_settings = GitTargetSettings(
        repositoryUrl="https://github.com/org/nonexistent.git",
        branch="main",
        skipPreflightChecks=True,
    )
    target_config = GitDeploymentTargetConfig(
        type=DeploymentTargetType.GIT,
        enabled=True,
        targetSettings=target_settings,
    )
    global_config = GlobalConfig(
        deployment=DeploymentConfig(targets=[target_config]),
        data=DataConfig(
            bigQueryLocation="US",
            modules=ModulesConfig(foundation=[], product=[]),
        ),
    )

    deployer = GitDeployer(client=mock_client, auto_approve=True)
    with pytest.raises(CortexGitRemoteError, match="Remote repository not found"):
        deployer.deploy(global_config, target_config, dist_dir)
    mock_client.clone.assert_not_called()


def _isolate_deployer_git_env(monkeypatch: object, tmp_path: Path, gitconfig_content: str) -> None:
    import pytest

    mp: pytest.MonkeyPatch = monkeypatch  # type: ignore[assignment]
    isolated_home = tmp_path / "isolated_home"
    isolated_home.mkdir(exist_ok=True)
    global_gitconfig = isolated_home / ".gitconfig"
    global_gitconfig.write_text(gitconfig_content)
    mp.setenv("HOME", str(isolated_home))
    mp.setenv("XDG_CONFIG_HOME", str(isolated_home / ".config"))
    mp.setenv("GIT_CONFIG_GLOBAL", str(global_gitconfig))
    mp.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for var in (
        "GIT_AUTHOR_NAME",
        "GIT_AUTHOR_EMAIL",
        "GIT_COMMITTER_NAME",
        "GIT_COMMITTER_EMAIL",
        "EMAIL",
        "GIT_CONFIG_PARAMETERS",
        "GIT_CONFIG_COUNT",
    ):
        mp.delenv(var, raising=False)


def test_git_deployer_non_matching_include_if_fails_post_clone_before_reconciliation(
    tmp_path: Path, monkeypatch: object
) -> None:
    """Deferred includeIf without a matching email must fail post-clone before reconciliation."""
    import pytest

    from common.errors import CortexGitValidationError

    work_cfg = tmp_path / "work.gitconfig"
    work_cfg.write_text("[user]\n\temail = work@enterprise.example\n")
    _isolate_deployer_git_env(
        monkeypatch,
        tmp_path,
        '[includeIf "hasconfig:remote.*.url:https://github.enterprise.com/**"]\n'
        f"\tpath = {work_cfg}\n",
    )

    client = GitClient()
    remote_dir = tmp_path / "existing_remote.git"
    client.init(remote_dir, initial_branch="main", bare=True)

    dist_dir = tmp_path / "dist"
    dist_dir.mkdir()
    (dist_dir / "workflow_settings.yaml").write_text("defaultProject: p1\n")

    target_settings = GitTargetSettings(
        repositoryUrl=str(remote_dir),
        branch="main",
        auth=GitAuthConfig(strictHostKeyChecking=False),
    )
    target_config = GitDeploymentTargetConfig(
        type=DeploymentTargetType.GIT,
        enabled=True,
        targetSettings=target_settings,
    )
    global_config = GlobalConfig(
        deployment=DeploymentConfig(targets=[target_config]),
        data=DataConfig(
            bigQueryLocation="US",
            modules=ModulesConfig(foundation=[], product=[]),
        ),
    )

    mock_reconciler = MagicMock()
    deployer = GitDeployer(reconciler=mock_reconciler, auto_approve=True)
    with pytest.raises(CortexGitValidationError, match="Git commit author email is not configured"):
        deployer.deploy(global_config, target_config, dist_dir)
    mock_reconciler.plan_reconciliation.assert_not_called()
    mock_reconciler.reconcile.assert_not_called()


def test_git_deployer_non_matching_include_if_does_not_orphan_new_local_bare_repo(
    tmp_path: Path, monkeypatch: object
) -> None:
    """Deferred includeIf that fails validation must not leave an orphaned bare repo on disk."""
    import pytest

    from common.errors import CortexGitValidationError

    work_cfg = tmp_path / "work.gitconfig"
    work_cfg.write_text("[user]\n\temail = work@enterprise.example\n")
    _isolate_deployer_git_env(
        monkeypatch,
        tmp_path,
        '[includeIf "hasconfig:remote.*.url:https://github.enterprise.com/**"]\n'
        f"\tpath = {work_cfg}\n",
    )

    non_existent_remote = tmp_path / "nested" / "orphaned_repo.git"
    assert not non_existent_remote.parent.exists()

    dist_dir = tmp_path / "dist"
    dist_dir.mkdir()
    (dist_dir / "workflow_settings.yaml").write_text("defaultProject: p1\n")

    target_settings = GitTargetSettings(
        repositoryUrl=str(non_existent_remote),
        branch="main",
        auth=GitAuthConfig(strictHostKeyChecking=False),
    )
    target_config = GitDeploymentTargetConfig(
        type=DeploymentTargetType.GIT,
        enabled=True,
        targetSettings=target_settings,
    )
    global_config = GlobalConfig(
        deployment=DeploymentConfig(targets=[target_config]),
        data=DataConfig(
            bigQueryLocation="US",
            modules=ModulesConfig(foundation=[], product=[]),
        ),
    )

    deployer = GitDeployer(auto_approve=True)
    with pytest.raises(CortexGitValidationError, match="Git commit author email is not configured"):
        deployer.deploy(global_config, target_config, dist_dir)
    assert not non_existent_remote.exists()
    assert not non_existent_remote.parent.exists()


def test_git_deployer_matching_include_if_initializes_new_local_bare_repo(
    tmp_path: Path, monkeypatch: object
) -> None:
    """Matching includeIf for a new local FILE target initializes and commits with its email."""
    work_cfg = tmp_path / "work.gitconfig"
    work_cfg.write_text("[user]\n\tname = Work Dev\n\temail = work@enterprise.example\n")
    _isolate_deployer_git_env(
        monkeypatch,
        tmp_path,
        f'[includeIf "hasconfig:remote.*.url:**/enterprise_local/**"]\n\tpath = {work_cfg}\n',
    )

    new_remote = tmp_path / "enterprise_local" / "new_repo.git"
    dist_dir = tmp_path / "dist"
    dist_dir.mkdir()
    (dist_dir / "workflow_settings.yaml").write_text("defaultProject: p1\n")

    target_settings = GitTargetSettings(
        repositoryUrl=str(new_remote),
        branch="main",
        push=True,
        auth=GitAuthConfig(strictHostKeyChecking=False),
    )
    target_config = GitDeploymentTargetConfig(
        type=DeploymentTargetType.GIT,
        enabled=True,
        targetSettings=target_settings,
    )
    global_config = GlobalConfig(
        deployment=DeploymentConfig(targets=[target_config]),
        data=DataConfig(
            bigQueryLocation="US",
            modules=ModulesConfig(foundation=[], product=[]),
        ),
    )

    deployer = GitDeployer(auto_approve=True)
    assert deployer.deploy(global_config, target_config, dist_dir) is True
    assert new_remote.exists()

    client = GitClient()
    verify_dir = tmp_path / "verify_include_if"
    client.clone(str(new_remote), verify_dir, branch="main")
    ident = client._run(
        ["log", "-1", "--format=%an <%ae>%n%cn <%ce>"], cwd=verify_dir
    ).stdout.strip()
    assert ident.splitlines() == [
        "Work Dev <work@enterprise.example>",
        "Work Dev <work@enterprise.example>",
    ]

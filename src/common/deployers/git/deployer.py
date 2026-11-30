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

"""Git deployer implementation for Cortex Framework."""

import datetime
import logging
import pathlib
import tempfile
from collections.abc import Mapping

from common.deployers.base import Deployer
from common.deployers.git.services.auth import GitAuthManager
from common.deployers.git.services.client import GitClient
from common.deployers.git.services.reconciler import GitWorkspaceReconciler, ReconcileResult
from common.deployers.git.services.validator import GitPreflightValidator
from common.deployers.git.utils.url_parser import GitProtocol, ParsedGitUrl
from common.errors import CortexGitDeployError, CortexGitValidationError
from common.schemas import config_schema
from common.schemas.workspace_schema import ResolvedWorkspace
from common.services.telemetry import constants, telemetry_logger

logger = logging.getLogger(__name__)


class GitDeployer(Deployer):
    """Encapsulates deployment to any Git repository over standard wire protocols."""

    def __init__(
        self,
        client: GitClient | None = None,
        auth_manager: GitAuthManager | None = None,
        reconciler: GitWorkspaceReconciler | None = None,
        auto_approve: bool = False,
    ) -> None:
        self.client = client or GitClient()
        self._auth_manager = auth_manager
        self.reconciler = reconciler or GitWorkspaceReconciler()
        self.auto_approve = auto_approve

    @classmethod
    def create_telemetry_logger(
        cls,
        workspace: ResolvedWorkspace,
        target: config_schema.DeploymentTargetConfig,
    ) -> telemetry_logger.EventLogger | None:
        """Creates an EventLogger for a Git deployment target."""
        if not isinstance(target, config_schema.GitDeploymentTargetConfig):
            return None
        primary_dataset = cls._resolve_telemetry_dataset(workspace)
        if primary_dataset is None:
            return None
        return telemetry_logger.EventLogger.for_bq_datasets(
            project_id=primary_dataset.project_id,
            location=workspace.global_config.data.big_query_location,
            target_bq_dataset=primary_dataset.dataset_id,
            component=constants.TelemetryComponent.PLATFORM,
            type=constants.TelemetryPlatformTool.DEPLOYER,
            variant=target.type.value,
        )

    @staticmethod
    def _resolve_telemetry_dataset(
        workspace: ResolvedWorkspace,
    ) -> config_schema.DatasetConfig | None:
        """Resolves the primary BigQuery dataset for Git deployment telemetry."""
        selected_foundation = (
            workspace.foundations[0]
            if workspace.foundations
            else (workspace.all_foundations[0] if workspace.all_foundations else None)
        )
        if selected_foundation is not None:
            return selected_foundation.source_dataset or selected_foundation.target_dataset
        if workspace.datasets:
            return next(iter(workspace.datasets.values()))
        return None

    def deploy(
        self,
        global_config: config_schema.GlobalConfig,
        target_config: config_schema.DeploymentTargetConfig,
        output_dir: pathlib.Path,
    ) -> bool:
        """Executes the Git deployment workflow.

        Args:
            global_config: Global framework configuration.
            target_config: Git deployment target configuration.
            output_dir: Path where compiled Dataform artifacts are stored.

        Returns:
            True if deployment succeeded or resulted in an idempotent no-op,
            False if the target config is not a Git target or destructive changes were declined.

        Raises:
            CortexGitValidationError: If pre-flight validation fails.
            CortexGitAuthError: If Git authentication fails.
            CortexGitRemoteError: If remote repository communication or push fails.
            CortexGitSyncError: If workspace file synchronization fails.
            CortexGitDeployError: If a local Git operation fails.
        """
        if not isinstance(target_config, config_schema.GitDeploymentTargetConfig):
            logger.error("GitDeployer requires a GitDeploymentTargetConfig.")
            return False

        settings = target_config.target_settings
        auth_manager = self._auth_manager or GitAuthManager(settings.auth)
        validator = GitPreflightValidator(
            settings=settings,
            output_dir=output_dir,
            client=self.client,
            auth_manager=auth_manager,
            auto_approve=self.auto_approve,
        )
        parsed_url = validator.validate_all()

        with (
            tempfile.TemporaryDirectory(prefix="cortex_git_staging_") as temp_dir,
            auth_manager.prepare_auth_context(parsed_url) as auth_env,
        ):
            staging_repo = pathlib.Path(temp_dir) / "repo"
            if (
                parsed_url.protocol == GitProtocol.FILE
                and not pathlib.Path(parsed_url.path).exists()
                and not self.client.has_author_email(author_email=settings.author_email)
            ):
                self._probe_local_repo_author_email(
                    probe_repo=pathlib.Path(temp_dir) / "email_probe",
                    parsed_url=parsed_url,
                    branch=settings.branch,
                    author_email=settings.author_email,
                )

            self._prepare_repository(
                parsed_url=parsed_url,
                staging_repo=staging_repo,
                branch=settings.branch,
                auth_env=auth_env,
            )
            # Verify repo-scoped commit email (e.g. after includeIf resolution) before
            # prompting for destructive changes or reconciling files.
            self.client.require_author_email(
                author_email=settings.author_email,
                repo_path=staging_repo,
                error_cls=CortexGitValidationError,
            )

            reconcile_result = self._reconcile_workspace(
                output_dir=output_dir,
                staging_repo=staging_repo,
                settings=settings,
                validator=validator,
            )
            if reconcile_result is None:
                return False
            if not self._has_pending_changes(staging_repo, reconcile_result):
                return True

            self._commit_and_push(
                staging_repo=staging_repo,
                settings=settings,
                parsed_url=parsed_url,
                auth_env=auth_env,
            )

        return True

    def _probe_local_repo_author_email(
        self,
        probe_repo: pathlib.Path,
        parsed_url: ParsedGitUrl,
        branch: str,
        author_email: str | None,
    ) -> None:
        """Probes repo-scoped commit email resolution before initializing a local bare target.

        Avoids creating an orphaned bare repository on disk when preflight deferred email
        validation (e.g., due to `includeIf` rules or `skipPreflightChecks: true`) and no
        matching `user.email` resolves for the target repository URL or branch.
        """
        probe_repo.mkdir(parents=True, exist_ok=True)
        self.client.init(probe_repo, initial_branch=branch)
        remote_url = (
            parsed_url.raw_url
            if parsed_url.raw_url.startswith("file://")
            else str(pathlib.Path(parsed_url.path).resolve())
        )
        self.client.set_config("remote.origin.url", remote_url, repo_path=probe_repo)
        self.client.require_author_email(
            author_email=author_email,
            repo_path=probe_repo,
            error_cls=CortexGitValidationError,
        )

    def _reconcile_workspace(
        self,
        output_dir: pathlib.Path,
        staging_repo: pathlib.Path,
        settings: config_schema.GitTargetSettings,
        validator: GitPreflightValidator,
    ) -> ReconcileResult | None:
        """Plans, confirms destructive changes, and reconciles build artifacts into staging_repo.

        Returns:
            The completed `ReconcileResult`, or `None` if destructive changes were declined.
        """
        reconcile_plan = self.reconciler.plan_reconciliation(
            dist_dir=output_dir,
            working_tree=staging_repo,
            target_dir=settings.target_dir,
            ignore_patterns=settings.ignore_patterns,
        )
        if (
            reconcile_plan.deleted or reconcile_plan.modified
        ) and not validator.confirm_destructive_changes(
            obsolete_files=reconcile_plan.deleted,
            modified_files=reconcile_plan.modified,
        ):
            logger.info(
                "Destructive changes to existing repository content were declined. "
                "Aborting deployment."
            )
            return None

        return self.reconciler.reconcile(
            dist_dir=output_dir,
            working_tree=staging_repo,
            target_dir=settings.target_dir,
            ignore_patterns=settings.ignore_patterns,
            plan=reconcile_plan,
        )

    def _has_pending_changes(
        self,
        staging_repo: pathlib.Path,
        reconcile_result: ReconcileResult,
    ) -> bool:
        """Returns True if staging_repo has changes to commit, or logs an idempotent no-op."""
        status_lines = self.client.status_porcelain(staging_repo)
        if status_lines or reconcile_result.has_changes:
            return True

        try:
            head_sha = self.client.rev_parse(staging_repo, "HEAD")
        except CortexGitDeployError:
            head_sha = "N/A"
        logger.info(
            "Git deployer: repository is already in sync with build payload "
            "(idempotent no-op). Current HEAD: %s",
            head_sha,
        )
        return False

    def _commit_and_push(
        self,
        staging_repo: pathlib.Path,
        settings: config_schema.GitTargetSettings,
        parsed_url: ParsedGitUrl,
        auth_env: Mapping[str, str],
    ) -> None:
        """Stages reconciled changes, creates the deployment commit, and optionally pushes."""
        self.client.add(staging_repo)
        commit_message = self._render_commit_message(template=settings.commit_message)
        commit_sha = self.client.commit(
            staging_repo,
            message=commit_message,
            author_name=settings.author_name,
            author_email=settings.author_email,
        )
        logger.info("Git deployer: commit created successfully: %s", commit_sha)

        if settings.push:
            logger.info(
                "Pushing branch '%s' to remote %s...",
                settings.branch,
                parsed_url.redacted_url,
            )
            self.client.push(
                staging_repo,
                remote="origin",
                branch=settings.branch,
                set_upstream=True,
                env=auth_env,
            )
            logger.info(
                "Git deployment successful: commit %s pushed to branch '%s' (%s)",
                commit_sha,
                settings.branch,
                parsed_url.redacted_url,
            )
        else:
            logger.info(
                "Git deployment dry-run complete (push: false). Commit: %s",
                commit_sha,
            )

    def _prepare_repository(
        self,
        parsed_url: ParsedGitUrl,
        staging_repo: pathlib.Path,
        branch: str,
        auth_env: Mapping[str, str],
    ) -> None:
        """Clones an existing repository or initializes a new repository.

        Args:
            parsed_url: Parsed and validated target Git URL.
            staging_repo: Local temporary directory path to clone or initialize into.
            branch: Target Git branch name.
            auth_env: Environment dictionary containing Git authentication settings.

        Raises:
            CortexGitAuthError: If remote authentication fails.
            CortexGitRemoteError: If remote probing or cloning fails.
            CortexGitDeployError: If local repository initialization or checkout fails.
        """
        # Handle local non-existent repository initialization
        if parsed_url.protocol == GitProtocol.FILE and not pathlib.Path(parsed_url.path).exists():
            target_file_path = pathlib.Path(parsed_url.path)
            target_file_path.mkdir(parents=True, exist_ok=True)
            self.client.init(target_file_path, initial_branch=branch, bare=True)
            self.client.clone(
                url=parsed_url.raw_url,
                target_path=staging_repo,
                env=auth_env,
            )
            self.client.checkout(staging_repo, branch=branch, create=True)
            return

        # Query remote heads to see if branch exists
        refs = self.client.ls_remote(parsed_url.raw_url, heads_only=True, env=auth_env)

        branch_ref = f"refs/heads/{branch}"
        remote_refs = {line.split()[1] for line in refs if len(line.split()) >= 2}
        branch_exists = branch_ref in remote_refs

        if branch_exists:
            # Clone specific branch with depth 1
            self.client.clone(
                url=parsed_url.raw_url,
                target_path=staging_repo,
                branch=branch,
                depth=1,
                env=auth_env,
            )
        else:
            # Remote has heads without this branch, or is empty; clone then create branch
            self.client.clone(
                url=parsed_url.raw_url,
                target_path=staging_repo,
                depth=1 if refs else None,
                env=auth_env,
            )
            self.client.checkout(staging_repo, branch=branch, create=True)

    @staticmethod
    def _render_commit_message(template: str) -> str:
        """Interpolates the `{timestamp}` placeholder into the commit message template.

        Args:
            template: Commit message template string.

        Returns:
            Formatted commit message string.
        """
        now_iso = datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%d %H:%M:%S UTC")
        return template.replace("{timestamp}", now_iso)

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

import base64
import functools
import logging
import random
import time
from collections.abc import Mapping

from google.api_core import exceptions
from google.api_core.exceptions import (
    Aborted,
    BadGateway,
    DeadlineExceeded,
    GatewayTimeout,
    InternalServerError,
    ResourceExhausted,
    ServiceUnavailable,
    TooManyRequests,
)
from google.cloud import dataform_v1beta1
from google.protobuf import field_mask_pb2

from common.utils.rate_limiter import TokenRateLimiter

logger = logging.getLogger(__name__)

# Default per-RPC deadline (seconds) so stalled calls raise DeadlineExceeded and trigger retry
DEFAULT_RPC_TIMEOUT_SECONDS: float = 60.0

# Standard transient / retryable Google Cloud API exceptions
DEFAULT_RETRYABLE_EXCEPTIONS = (
    ResourceExhausted,
    TooManyRequests,
    ServiceUnavailable,
    DeadlineExceeded,
    BadGateway,
    GatewayTimeout,
    InternalServerError,
    Aborted,
    ConnectionError,
    TimeoutError,
)

_NO_FALLBACK = object()


def retry_with_backoff(
    max_retries: int = 5,
    initial_delay: float = 1.5,
    backoff_factor: float = 2.0,
    retryable_exceptions: tuple[type[Exception], ...] = DEFAULT_RETRYABLE_EXCEPTIONS,
    fallback: object = _NO_FALLBACK,
):
    """Decorator for retrying transient API errors with exponential backoff and jitter."""

    def decorator(func):
        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            delay = initial_delay
            for attempt in range(1, max_retries + 1):
                try:
                    return func(*args, **kwargs)
                except retryable_exceptions as e:
                    if attempt == max_retries:
                        logger.error(
                            "Exceeded max retries (%d) during %s: %s",
                            max_retries,
                            func.__name__,
                            e,
                        )
                        if fallback is not _NO_FALLBACK:
                            return fallback
                        raise
                    jitter = random.uniform(0.1, 0.5)
                    sleep_time = delay + jitter
                    logger.warning(
                        "Transient error (%s) encountered during %s "
                        "(attempt %d/%d). Retrying in %.2fs...",
                        type(e).__name__,
                        func.__name__,
                        attempt,
                        max_retries,
                        sleep_time,
                    )
                    time.sleep(sleep_time)
                    delay *= backoff_factor

        return wrapper

    return decorator


class DataformClient:
    """Encapsulates Dataform client interactions."""

    def __init__(
        self,
        client: dataform_v1beta1.DataformClient | None = None,
        rate_limiter: TokenRateLimiter | None = None,
        timeout: float = DEFAULT_RPC_TIMEOUT_SECONDS,
    ):
        self.client = client or dataform_v1beta1.DataformClient()
        self.rate_limiter = rate_limiter or TokenRateLimiter(rate=4.5, capacity=5.0)
        self._timeout = timeout

    @property
    def timeout(self) -> float:
        """Returns the default per-RPC timeout in seconds."""
        return self._timeout

    def get_repository(self, name: str) -> dataform_v1beta1.Repository | None:
        """Gets a repository."""
        try:
            return self.client.get_repository(name=name, timeout=self._timeout)
        except exceptions.NotFound:
            return None
        except Exception as e:
            logger.error("Failed to get repository %s: %s", name, e)
            raise

    def has_repository(self, *, project: str, region: str, repo: str) -> bool:
        """Checks if a repository exists."""
        name = self.client.repository_path(project, region, repo)
        logger.info("Checking if Dataform Repository %r exists...", name)
        if self.get_repository(name):
            logger.info("Repository %r already exists.", name)
            return True
        logger.info("Repository %r does not exist.", name)
        return False

    def get_workspace(self, name: str) -> dataform_v1beta1.Workspace | None:
        """Gets a workspace."""
        try:
            return self.client.get_workspace(name=name, timeout=self._timeout)
        except exceptions.NotFound:
            return None
        except Exception as e:
            logger.error("Failed to get workspace %s: %s", name, e)
            raise

    def has_workspace(self, *, project: str, region: str, repo: str, workspace: str) -> bool:
        """Checks if a workspace exists."""
        name = self.client.workspace_path(project, region, repo, workspace)
        logger.info("Checking if Dataform Workspace %r exists...", name)
        if self.get_workspace(name):
            logger.info("Workspace %r already exists.", name)
            return True
        logger.info("Workspace %r does not exist.", name)
        return False

    def create_repository(
        self, *, project: str, region: str, repo: str, service_account: str | None = None
    ) -> bool:
        """Creates a repository."""
        logger.info("Creating Dataform Repository '%s'...", repo)
        parent = f"projects/{project}/locations/{region}"

        if service_account:
            repository = dataform_v1beta1.Repository(name=repo, service_account=service_account)
        else:
            repository = dataform_v1beta1.Repository(name=repo)

        request = dataform_v1beta1.CreateRepositoryRequest(
            parent=parent,
            repository_id=repo,
            repository=repository,
        )
        try:
            self.client.create_repository(request=request, timeout=self._timeout)
            logger.info("Repository '%s' created successfully.", repo)
            return True
        except Exception as e:
            logger.error("Failed to create repository '%s': %s", repo, e)
            return False

    def create_workspace(self, *, project: str, region: str, repo: str, workspace: str) -> bool:
        """Creates a workspace."""
        logger.info("Creating Dataform Workspace '%s'...", workspace)
        request = dataform_v1beta1.CreateWorkspaceRequest(
            parent=self.client.repository_path(project, region, repo),
            workspace_id=workspace,
        )
        try:
            self.client.create_workspace(request=request, timeout=self._timeout)
            logger.info("Workspace '%s' created successfully.", workspace)
            return True
        except exceptions.AlreadyExists:
            logger.info("Workspace '%s' already exists.", workspace)
            return False
        except Exception as e:
            logger.error("Failed to create workspace '%s': %s", workspace, e)
            return False

    @retry_with_backoff(fallback=False)
    def write_file(
        self,
        *,
        project: str,
        region: str,
        repo: str,
        workspace: str,
        rel_path: str,
        b64_content: str,
    ) -> bool:
        """Writes a file to the workspace."""
        self.rate_limiter.acquire(1.0)
        logger.info("  -> Writing file: %s", rel_path)
        request = dataform_v1beta1.WriteFileRequest(
            workspace=self.client.workspace_path(project, region, repo, workspace),
            path=rel_path,
            contents=base64.b64decode(b64_content),
        )
        try:
            self.client.write_file(request=request, timeout=self._timeout)
            return True
        except DEFAULT_RETRYABLE_EXCEPTIONS:
            raise
        except Exception as e:
            logger.error("Failed to write file '%s': %s", rel_path, e)
            return False

    @retry_with_backoff(fallback=False)
    def delete_file(
        self, *, project: str, region: str, repo: str, workspace: str, filepath: str
    ) -> bool:
        """Deletes a file from the workspace."""
        self.rate_limiter.acquire(1.0)
        logger.debug("  -> Deleting file: %s", filepath)
        request = dataform_v1beta1.RemoveFileRequest(
            workspace=self.client.workspace_path(project, region, repo, workspace), path=filepath
        )
        try:
            self.client.remove_file(request=request, timeout=self._timeout)
            return True
        except DEFAULT_RETRYABLE_EXCEPTIONS:
            raise
        except Exception as e:
            logger.error("Failed to delete file '%s': %s", filepath, e)
            return False

    @retry_with_backoff(fallback=False)
    def delete_directory(
        self, *, project: str, region: str, repo: str, workspace: str, dirpath: str
    ) -> bool:
        """Deletes a directory from the workspace."""
        self.rate_limiter.acquire(1.0)
        logger.debug("  -> Deleting directory: %s", dirpath)
        request = dataform_v1beta1.RemoveDirectoryRequest(
            workspace=self.client.workspace_path(project, region, repo, workspace), path=dirpath
        )
        try:
            self.client.remove_directory(request=request, timeout=self._timeout)
            return True
        except DEFAULT_RETRYABLE_EXCEPTIONS:
            raise
        except Exception as e:
            logger.error("Failed to delete directory '%s': %s", dirpath, e)
            return False

    @retry_with_backoff(fallback=None)
    def read_file(
        self, *, project: str, region: str, repo: str, workspace: str, rel_path: str
    ) -> bytes | None:
        """Reads a file from the workspace."""
        self.rate_limiter.acquire(1.0)
        try:
            request = dataform_v1beta1.ReadFileRequest(
                workspace=self.client.workspace_path(project, region, repo, workspace),
                path=rel_path,
            )
            response = self.client.read_file(request=request, timeout=self._timeout)
            return response.file_contents
        except exceptions.NotFound:
            return None
        except DEFAULT_RETRYABLE_EXCEPTIONS:
            raise
        except Exception as e:
            logger.error("Failed to read file '%s': %s", rel_path, e)
            return None

    @retry_with_backoff()
    def query_directory_contents(
        self, *, project: str, region: str, repo: str, workspace: str, current_path: str
    ) -> list[dataform_v1beta1.DirectoryEntry]:
        """Queries directory contents."""
        self.rate_limiter.acquire(1.0)
        workspace_path = self.client.workspace_path(project, region, repo, workspace)
        entries = []
        page_token = None
        try:
            while True:
                request = dataform_v1beta1.QueryDirectoryContentsRequest(
                    workspace=workspace_path,
                    path=current_path,
                    page_token=page_token,
                )
                response = self.client.query_directory_contents(
                    request=request, timeout=self._timeout
                )
                entries.extend(response.directory_entries)
                page_token = response.next_page_token
                if not page_token:
                    break
            return entries
        except exceptions.NotFound:
            logger.warning(f"Directory not found, skipping: {current_path}")
            return []
        except DEFAULT_RETRYABLE_EXCEPTIONS:
            raise
        except Exception as e:
            logger.error("Failed to query directory contents for '%s': %s", current_path, e)
            raise

    def commit_workspace(
        self,
        *,
        project: str,
        region: str,
        repo: str,
        workspace: str,
        commit_message: str,
    ) -> bool:
        """Commits changes in the specified workspace."""
        logger.info("Committing changes in workspace '%s'", workspace)
        workspace_name = self.client.workspace_path(project, region, repo, workspace)
        try:
            request = dataform_v1beta1.CommitWorkspaceChangesRequest(
                name=workspace_name,
                author=dataform_v1beta1.CommitAuthor(
                    name="Cortex Demo Deployer",
                    email_address="cortex@demo.com",
                ),
                commit_message=commit_message,
            )
            self.client.commit_workspace_changes(request=request, timeout=self._timeout)
            logger.info("Changes committed successfully in workspace '%s'", workspace)
            return True
        except Exception as e:
            logger.error("Failed to commit changes in workspace '%s': %s", workspace, e)
            return False

    def push_workspace(
        self,
        *,
        project: str,
        region: str,
        repo: str,
        workspace: str,
        remote_branch: str = "main",
    ) -> bool:
        """Pushes changes from the workspace to the remote repository."""
        logger.info(
            "Pushing changes from workspace '%s' to remote branch '%s'", workspace, remote_branch
        )
        workspace_name = self.client.workspace_path(project, region, repo, workspace)
        try:
            request = dataform_v1beta1.PushGitCommitsRequest(
                name=workspace_name,
                remote_branch=remote_branch,
            )
            self.client.push_git_commits(request=request, timeout=self._timeout)
            logger.info(
                "Successfully pushed changes from workspace '%s' to remote branch '%s'",
                workspace,
                remote_branch,
            )
            return True
        except Exception as e:
            logger.error(
                "Failed to push changes from workspace '%s' to remote branch '%s': %s",
                workspace,
                remote_branch,
                e,
            )
            return False

    def modify_release_config(
        self,
        *,
        project: str,
        region: str,
        repo: str,
        release_config_id: str,
        git_commitish: str,
        cron_schedule: str | None = None,
        time_zone: str | None = None,
    ) -> bool:
        """Modifies a release configuration (creates if not exists, updates otherwise)."""
        logger.info("Modifying release configuration '%s'", release_config_id)
        parent = self.client.repository_path(project, region, repo)
        release_config = dataform_v1beta1.ReleaseConfig(
            git_commitish=git_commitish,
        )
        paths = ["git_commitish"]
        if cron_schedule:
            release_config.cron_schedule = cron_schedule
            paths.append("cron_schedule")
        if time_zone:
            release_config.time_zone = time_zone
            paths.append("time_zone")

        request = dataform_v1beta1.CreateReleaseConfigRequest(
            parent=parent,
            release_config=release_config,
            release_config_id=release_config_id,
        )
        try:
            self.client.create_release_config(request=request, timeout=self._timeout)
            logger.info("Release configuration '%s' created successfully", release_config_id)
            return True
        except exceptions.AlreadyExists:
            logger.info("Release configuration '%s' already exists, updating...", release_config_id)
            release_config.name = self.client.release_config_path(
                project, region, repo, release_config_id
            )
            update_request = dataform_v1beta1.UpdateReleaseConfigRequest(
                release_config=release_config,
                update_mask=field_mask_pb2.FieldMask(paths=paths),
            )
            try:
                self.client.update_release_config(request=update_request, timeout=self._timeout)
                logger.info("Release configuration '%s' updated successfully", release_config_id)
                return True
            except Exception as e:
                logger.error(
                    "Failed to update release configuration '%s': %s", release_config_id, e
                )
            return False
        except Exception as e:
            logger.error("Failed to create release configuration '%s': %s", release_config_id, e)
            return False

    def create_compilation_result(
        self,
        *,
        project: str | None = None,
        region: str | None = None,
        repo: str | None = None,
        parent: str | None = None,
        release_config_id: str | None = None,
        workspace: str | None = None,
        git_commitish: str | None = None,
        compilation_variables: Mapping[str, str] | None = None,
        fully_refresh_incremental_tables_enabled: bool = False,
    ) -> dataform_v1beta1.CompilationResult | None:
        """Creates a new compilation result for a release config, workspace, or Git commitish.

        When ``fully_refresh_incremental_tables_enabled`` is ``True``, injects
        ``cortex_full_refresh="true"`` into ``code_compilation_config.vars`` (unless already
        explicitly set in ``compilation_variables``) so RLS/CLS-governed incremental models
        compiled as Dataform ``operations`` execute a zero-fail-open full reload.
        """
        if not parent:
            if not (project and region and repo):
                logger.error("Either parent or (project, region, repo) must be provided")
                return None
            parent = self.client.repository_path(project, region, repo)

        release_config_name: str | None = None
        if release_config_id:
            logger.info(
                "Creating compilation result for release config '%s' in parent '%s'",
                release_config_id,
                parent,
            )
            if release_config_id.startswith("projects/"):
                release_config_name = release_config_id
            elif project and region and repo:
                release_config_name = str(
                    self.client.release_config_path(project, region, repo, release_config_id)
                )
            else:
                release_config_name = f"{parent}/releaseConfigs/{release_config_id}"
            compilation_result = dataform_v1beta1.CompilationResult(
                release_config=release_config_name
            )
        elif workspace:
            logger.info(
                "Creating compilation result for workspace '%s' in parent '%s'",
                workspace,
                parent,
            )
            if workspace.startswith("projects/"):
                workspace_name = workspace
            elif project and region and repo:
                workspace_name = str(self.client.workspace_path(project, region, repo, workspace))
            else:
                workspace_name = f"{parent}/workspaces/{workspace}"
            compilation_result = dataform_v1beta1.CompilationResult(workspace=workspace_name)
        elif git_commitish:
            logger.info(
                "Creating compilation result for git commitish '%s' in parent '%s'",
                git_commitish,
                parent,
            )
            compilation_result = dataform_v1beta1.CompilationResult(git_commitish=git_commitish)
        else:
            logger.error("One of release_config_id, workspace, or git_commitish must be provided")
            return None

        effective_vars: dict[str, str] = {
            str(k): str(v) for k, v in (compilation_variables or {}).items()
        }
        if fully_refresh_incremental_tables_enabled:
            effective_vars.setdefault("cortex_full_refresh", "true")
        if effective_vars:
            if release_config_name:
                try:
                    release_obj = self.client.get_release_config(
                        request=dataform_v1beta1.GetReleaseConfigRequest(name=release_config_name),
                        timeout=self._timeout,
                    )
                except Exception as exc:
                    logger.error(
                        "Failed to inspect release config '%s' for compilation overrides: %s",
                        release_config_name,
                        exc,
                    )
                    return None
                rel_git = getattr(release_obj, "git_commitish", None)
                if not isinstance(rel_git, str) or not rel_git.strip():
                    logger.error(
                        "Release config '%s' has no git_commitish for compilation overrides.",
                        release_config_name,
                    )
                    return None
                merged_cfg = self._merge_code_compilation_config(
                    getattr(release_obj, "code_compilation_config", None),
                    effective_vars,
                )
                compilation_result.git_commitish = rel_git.strip()
                compilation_result.code_compilation_config = merged_cfg
            else:
                compilation_result.code_compilation_config = dataform_v1beta1.CodeCompilationConfig(
                    vars=effective_vars
                )

        request = dataform_v1beta1.CreateCompilationResultRequest(
            parent=parent,
            compilation_result=compilation_result,
        )
        try:
            result = self.client.create_compilation_result(request=request, timeout=self._timeout)
            logger.info("Compilation result '%s' created successfully", result.name)
            return result
        except Exception as e:
            target_desc = release_config_id or workspace or git_commitish
            logger.error(
                "Failed to create compilation result for '%s': %s",
                target_desc,
                e,
            )
            return None

    def get_workflow_config(self, name: str) -> dataform_v1beta1.WorkflowConfig | None:
        """Gets a workflow configuration."""
        try:
            return self.client.get_workflow_config(name=name, timeout=self._timeout)
        except exceptions.NotFound:
            return None
        except Exception as e:
            logger.error("Failed to get workflow configuration %s: %s", name, e)
            raise

    def delete_workflow_config(self, name: str) -> bool:
        """Deletes a workflow configuration."""
        try:
            self.client.delete_workflow_config(name=name, timeout=self._timeout)
            return True
        except exceptions.NotFound:
            return True
        except Exception as e:
            logger.error("Failed to delete workflow configuration %s: %s", name, e)
            return False

    def modify_workflow_config(
        self,
        *,
        project: str,
        region: str,
        repo: str,
        workflow_config_id: str,
        release_config_name: str,
        cron_schedule: str,
        time_zone: str,
        tags: list[str],
        service_account: str | None = None,
    ) -> bool:
        """Modifies a workflow configuration (creates if not exists, updates otherwise)."""
        logger.info("Modifying workflow configuration '%s'", workflow_config_id)
        parent = self.client.repository_path(project, region, repo)

        sa_to_use = service_account

        release_config_resource_name = (
            f"projects/{project}/locations/{region}/repositories/{repo}"
            f"/releaseConfigs/{release_config_name}"
        )

        inv_config = dataform_v1beta1.InvocationConfig(included_tags=tags)
        if sa_to_use:
            inv_config.service_account = sa_to_use

        workflow_config_obj = dataform_v1beta1.WorkflowConfig(
            release_config=release_config_resource_name,
            cron_schedule=cron_schedule,
            time_zone=time_zone,
            invocation_config=inv_config,
        )

        request = dataform_v1beta1.CreateWorkflowConfigRequest(
            parent=parent,
            workflow_config=workflow_config_obj,
            workflow_config_id=workflow_config_id,
        )

        workflow_config_name = self.client.workflow_config_path(
            project, region, repo, workflow_config_id
        )
        existing_config = self.get_workflow_config(workflow_config_name)

        if existing_config:
            logger.info(
                "Workflow configuration '%s' already exists, checking if update is needed...",
                workflow_config_id,
            )
            workflow_config_obj.name = workflow_config_name

            tags_match = False
            service_account_match = False

            existing_inv_config = existing_config.invocation_config
            existing_tags = set(existing_inv_config.included_tags)
            tags_match = existing_tags == set(tags)
            service_account_match = existing_inv_config.service_account == (sa_to_use or "")

            if tags_match and service_account_match:
                logger.info("Invocation config matches. Updating general fields.")
                update_request = dataform_v1beta1.UpdateWorkflowConfigRequest(
                    workflow_config=workflow_config_obj,
                    update_mask=field_mask_pb2.FieldMask(
                        paths=[
                            "release_config",
                            "cron_schedule",
                            "time_zone",
                        ]
                    ),
                )
                try:
                    self.client.update_workflow_config(
                        request=update_request, timeout=self._timeout
                    )
                    logger.info(
                        "Workflow configuration '%s' updated successfully", workflow_config_id
                    )
                    return True
                except Exception as e:
                    logger.error(
                        "Failed to update workflow configuration '%s': %s", workflow_config_id, e
                    )
                    return False
            else:
                logger.info(
                    "Invocation config differs (Tags match: %s, SA match: %s). Recreating...",
                    tags_match,
                    service_account_match,
                )
                if self.delete_workflow_config(workflow_config_name):
                    try:
                        self.client.create_workflow_config(request=request, timeout=self._timeout)
                        logger.info(
                            "Workflow configuration '%s' recreated successfully", workflow_config_id
                        )
                        return True
                    except Exception as e:
                        logger.error(
                            "Failed to recreate workflow configuration '%s': %s",
                            workflow_config_id,
                            e,
                        )
                        return False
                else:
                    logger.error(
                        "Failed to delete workflow config '%s' for recreation", workflow_config_id
                    )
                    return False
        else:
            logger.info("Creating new workflow configuration '%s'", workflow_config_id)
            try:
                self.client.create_workflow_config(request=request, timeout=self._timeout)
                logger.info("Workflow configuration '%s' created successfully", workflow_config_id)
                return True
            except Exception as e:
                logger.error(
                    "Failed to create workflow configuration '%s': %s", workflow_config_id, e
                )
                return False

    _CODE_COMPILATION_STR_FIELDS = (
        "default_database",
        "default_schema",
        "default_location",
        "assertion_schema",
        "database_suffix",
        "schema_suffix",
        "table_prefix",
        "builtin_assertion_name_prefix",
    )

    @classmethod
    def _copy_notebook_runtime_options(
        cls,
        nb_opts: object,
    ) -> dataform_v1beta1.NotebookRuntimeOptions | None:
        """Copies ``NotebookRuntimeOptions`` when at least one runtime field is configured."""
        if nb_opts is None:
            return None
        gcs_bucket = getattr(nb_opts, "gcs_output_bucket", "")
        colab_tpl = getattr(nb_opts, "ai_platform_notebook_runtime_template", "")
        has_gcs = isinstance(gcs_bucket, str) and bool(gcs_bucket)
        has_colab = isinstance(colab_tpl, str) and bool(colab_tpl)
        if not (has_gcs or has_colab):
            return None
        copied = dataform_v1beta1.NotebookRuntimeOptions()
        if has_gcs:
            copied.gcs_output_bucket = gcs_bucket
        if has_colab:
            copied.ai_platform_notebook_runtime_template = colab_tpl
        return copied

    @classmethod
    def _merge_code_compilation_config(
        cls,
        existing_cfg: object,
        extra_vars: Mapping[str, str],
    ) -> dataform_v1beta1.CodeCompilationConfig:
        """Copies ``CodeCompilationConfig`` scalar/notebook fields and merges ``extra_vars``."""
        raw_vars = getattr(existing_cfg, "vars", None)
        merged_vars: dict[str, str] = (
            {str(k): str(v) for k, v in raw_vars.items()} if isinstance(raw_vars, Mapping) else {}
        )
        merged_vars.update({str(k): str(v) for k, v in extra_vars.items()})
        new_cfg = dataform_v1beta1.CodeCompilationConfig(vars=merged_vars)
        for str_field in cls._CODE_COMPILATION_STR_FIELDS:
            val = getattr(existing_cfg, str_field, None)
            if isinstance(val, str) and val:
                setattr(new_cfg, str_field, val)
        copied_nb = cls._copy_notebook_runtime_options(
            getattr(existing_cfg, "default_notebook_runtime_options", None)
        )
        if copied_nb is not None:
            new_cfg.default_notebook_runtime_options = copied_nb
        return new_cfg

    @classmethod
    def _merge_full_refresh_code_compilation_config(
        cls,
        existing_cfg: object,
    ) -> dataform_v1beta1.CodeCompilationConfig:
        """Copies ``CodeCompilationConfig`` fields and forces ``cortex_full_refresh='true'``."""
        return cls._merge_code_compilation_config(existing_cfg, {"cortex_full_refresh": "true"})

    def _recompile_with_cortex_full_refresh(
        self,
        *,
        parent: str,
        compilation_result_name: str,
        fallback_release_config: object = None,
    ) -> str | None:
        """Returns a CompilationResult resource name compiled with ``cortex_full_refresh=true``."""
        try:
            existing_cr = self.client.get_compilation_result(
                request=dataform_v1beta1.GetCompilationResultRequest(name=compilation_result_name),
                timeout=self._timeout,
            )
        except Exception as exc:
            logger.error(
                "Failed to inspect compilation result '%s' for full refresh: %s",
                compilation_result_name,
                exc,
            )
            return None

        existing_cfg = getattr(existing_cr, "code_compilation_config", None)
        raw_vars = getattr(existing_cfg, "vars", None)
        existing_flag = (
            str(raw_vars.get("cortex_full_refresh", "")).strip().lower()
            if isinstance(raw_vars, Mapping)
            else ""
        )
        if existing_flag in ("true", "1", "all", "*"):
            return compilation_result_name

        ws_src = getattr(existing_cr, "workspace", None)
        rel_src = getattr(existing_cr, "release_config", None)
        git_src = getattr(existing_cr, "git_commitish", None)
        resolved_sha = getattr(existing_cr, "resolved_git_commit_sha", None)

        base_cfg = existing_cfg
        rel_git: str | None = None
        release_obj: object = None
        if isinstance(rel_src, str) and rel_src:
            if (
                fallback_release_config is not None
                and getattr(fallback_release_config, "name", None) == rel_src
            ):
                release_obj = fallback_release_config
            else:
                try:
                    release_obj = self.client.get_release_config(
                        request=dataform_v1beta1.GetReleaseConfigRequest(name=rel_src),
                        timeout=self._timeout,
                    )
                except Exception as exc:
                    logger.error(
                        "Failed to inspect release config '%s' for full refresh: %s",
                        rel_src,
                        exc,
                    )
                    return None
        elif fallback_release_config is not None:
            release_obj = fallback_release_config

        if release_obj is not None:
            raw_rel_git = getattr(release_obj, "git_commitish", None)
            if isinstance(raw_rel_git, str) and raw_rel_git.strip():
                rel_git = raw_rel_git.strip()
            rel_cfg = getattr(release_obj, "code_compilation_config", None)
            if rel_cfg is not None:
                merged_vars: dict[str, str] = {}
                existing_vars = getattr(existing_cfg, "vars", None)
                if isinstance(existing_vars, Mapping):
                    for k, v in existing_vars.items():
                        merged_vars[str(k)] = str(v)
                base_cfg = self._merge_code_compilation_config(rel_cfg, merged_vars)
                if existing_cfg is not None:
                    for field_name in self._CODE_COMPILATION_STR_FIELDS:
                        val = getattr(existing_cfg, field_name, "")
                        if isinstance(val, str) and val:
                            setattr(base_cfg, field_name, val)
                    copied_nb = self._copy_notebook_runtime_options(
                        getattr(existing_cfg, "default_notebook_runtime_options", None)
                    )
                    if copied_nb is not None:
                        base_cfg.default_notebook_runtime_options = copied_nb

        new_cfg = self._merge_full_refresh_code_compilation_config(base_cfg)

        refreshed_cr = dataform_v1beta1.CompilationResult(code_compilation_config=new_cfg)
        if isinstance(ws_src, str) and ws_src:
            refreshed_cr.workspace = ws_src
        elif isinstance(resolved_sha, str) and resolved_sha.strip():
            refreshed_cr.git_commitish = resolved_sha.strip()
        elif rel_git:
            refreshed_cr.git_commitish = rel_git
        elif isinstance(git_src, str) and git_src.strip():
            refreshed_cr.git_commitish = git_src.strip()
        else:
            logger.error(
                "Compilation result '%s' has no workspace or git_commitish "
                "source to recompile with cortex_full_refresh='true'.",
                compilation_result_name,
            )
            return None

        try:
            created = self.client.create_compilation_result(
                request=dataform_v1beta1.CreateCompilationResultRequest(
                    parent=parent,
                    compilation_result=refreshed_cr,
                ),
                timeout=self._timeout,
            )
            logger.info(
                "Created full-refresh compilation result '%s' (cortex_full_refresh='true')",
                created.name,
            )
            return str(created.name)
        except Exception as exc:
            logger.error(
                "Failed to recompile '%s' with cortex_full_refresh='true': %s",
                compilation_result_name,
                exc,
            )
            return None

    def create_workflow_invocation(
        self,
        *,
        project: str | None = None,
        region: str | None = None,
        repo: str | None = None,
        parent: str | None = None,
        workflow_config_id: str | None = None,
        compilation_result_name: str | None = None,
        included_tags: list[str] | None = None,
        service_account: str | None = None,
        fully_refresh_incremental_tables_enabled: bool = False,
    ) -> dataform_v1beta1.WorkflowInvocation | None:
        """Creates a new workflow invocation.

        When ``fully_refresh_incremental_tables_enabled`` is ``True``, sets
        ``invocation_config.fully_refresh_incremental_tables_enabled = True`` for native Dataform
        ``incremental`` tables AND ensures the invoked ``CompilationResult`` is compiled with
        ``vars={"cortex_full_refresh": "true"}`` so RLS/CLS-governed incremental models compiled as
        Dataform ``operations`` also execute a zero-fail-open full reload. (When invoking via the
        Dataform CLI directly, pass ``--full-refresh --vars=cortex_full_refresh=true``.)
        """
        if not parent:
            if not (project and region and repo):
                logger.error("Either parent or (project, region, repo) must be provided")
                return None
            parent = self.client.repository_path(project, region, repo)

        workflow_invocation = dataform_v1beta1.WorkflowInvocation()
        invocation_config = dataform_v1beta1.InvocationConfig()

        if workflow_config_id:
            logger.info(
                "Creating workflow invocation for workflow config '%s'",
                workflow_config_id,
            )
            if project and region and repo:
                workflow_config_name = str(
                    self.client.workflow_config_path(project, region, repo, workflow_config_id)
                )
            else:
                workflow_config_name = f"{parent}/workflowConfigs/{workflow_config_id}"

            if fully_refresh_incremental_tables_enabled:
                try:
                    existing_wc = self.get_workflow_config(workflow_config_name)
                except Exception as exc:
                    logger.error(
                        "Failed to inspect workflow config '%s' for full refresh: %s",
                        workflow_config_name,
                        exc,
                    )
                    return None
                rel_cfg = getattr(existing_wc, "release_config", None) if existing_wc else None
                if not isinstance(rel_cfg, str) or not rel_cfg:
                    logger.error(
                        "Cannot run full refresh for workflow config '%s': "
                        "release_config not found.",
                        workflow_config_id,
                    )
                    return None
                release_config_name = (
                    rel_cfg
                    if rel_cfg.startswith("projects/")
                    else f"{parent}/releaseConfigs/{rel_cfg}"
                )
                try:
                    release_obj = self.client.get_release_config(
                        request=dataform_v1beta1.GetReleaseConfigRequest(name=release_config_name),
                        timeout=self._timeout,
                    )
                except Exception as exc:
                    logger.error(
                        "Failed to inspect release config '%s' for workflow full refresh: %s",
                        release_config_name,
                        exc,
                    )
                    return None
                rel_cr_name = getattr(release_obj, "release_compilation_result", None)
                if isinstance(rel_cr_name, str) and rel_cr_name.strip():
                    recompiled_name = self._recompile_with_cortex_full_refresh(
                        parent=parent,
                        compilation_result_name=rel_cr_name.strip(),
                        fallback_release_config=release_obj,
                    )
                    if recompiled_name is None:
                        return None
                    workflow_invocation.compilation_result = recompiled_name
                else:
                    rel_git = getattr(release_obj, "git_commitish", None)
                    if not isinstance(rel_git, str) or not rel_git.strip():
                        logger.error(
                            "Release config '%s' has no git_commitish for workflow full refresh.",
                            release_config_name,
                        )
                        return None
                    merged_cfg = self._merge_full_refresh_code_compilation_config(
                        getattr(release_obj, "code_compilation_config", None)
                    )
                    try:
                        created_cr = self.client.create_compilation_result(
                            request=dataform_v1beta1.CreateCompilationResultRequest(
                                parent=parent,
                                compilation_result=dataform_v1beta1.CompilationResult(
                                    git_commitish=rel_git.strip(),
                                    code_compilation_config=merged_cfg,
                                ),
                            ),
                            timeout=self._timeout,
                        )
                    except Exception as exc:
                        logger.error(
                            "Failed to create full-refresh compilation for release '%s': %s",
                            release_config_name,
                            exc,
                        )
                        return None
                    workflow_invocation.compilation_result = str(created_cr.name)
                wc_inv = getattr(existing_wc, "invocation_config", None)
                if wc_inv is not None:
                    if included_tags is None and wc_inv.included_tags:
                        invocation_config.included_tags = list(wc_inv.included_tags)
                    if wc_inv.included_targets:
                        invocation_config.included_targets = list(wc_inv.included_targets)
                    if wc_inv.transitive_dependencies_included:
                        invocation_config.transitive_dependencies_included = True
                    if wc_inv.transitive_dependents_included:
                        invocation_config.transitive_dependents_included = True
                    if not service_account and wc_inv.service_account:
                        invocation_config.service_account = wc_inv.service_account
                    wc_qp = getattr(wc_inv, "query_priority", None)
                    if isinstance(wc_qp, int) and wc_qp:
                        invocation_config.query_priority = (
                            dataform_v1beta1.InvocationConfig.QueryPriority(wc_qp)
                        )
            else:
                workflow_invocation.workflow_config = workflow_config_name
        elif compilation_result_name:
            logger.info(
                "Creating on-demand workflow invocation for compilation result '%s'",
                compilation_result_name,
            )
            target_cr_name: str | None = compilation_result_name
            if fully_refresh_incremental_tables_enabled:
                target_cr_name = self._recompile_with_cortex_full_refresh(
                    parent=parent,
                    compilation_result_name=compilation_result_name,
                )
            if target_cr_name is None:
                return None
            workflow_invocation.compilation_result = target_cr_name
        else:
            logger.error("Either workflow_config_id or compilation_result_name must be provided")
            return None

        if included_tags is not None:
            invocation_config.included_tags = included_tags
        if service_account:
            invocation_config.service_account = service_account
        if fully_refresh_incremental_tables_enabled:
            invocation_config.fully_refresh_incremental_tables_enabled = True

        workflow_invocation.invocation_config = invocation_config

        request = dataform_v1beta1.CreateWorkflowInvocationRequest(
            parent=parent,
            workflow_invocation=workflow_invocation,
        )

        try:
            result = self.client.create_workflow_invocation(request=request, timeout=self._timeout)
            logger.info("Workflow invocation '%s' created successfully", result.name)
            return result
        except Exception as e:
            logger.error("Failed to create workflow invocation: %s", e)
            return None

    def get_workflow_invocation(self, name: str) -> dataform_v1beta1.WorkflowInvocation | None:
        """Fetches the current status of a Dataform workflow invocation."""
        try:
            return self.client.get_workflow_invocation(name=name, timeout=self._timeout)
        except exceptions.NotFound:
            return None
        except Exception as e:
            logger.error("Failed to get workflow invocation '%s': %s", name, e)
            raise

    def wait_for_workflow_invocation(
        self,
        name: str,
        *,
        poll_interval_seconds: float = 10.0,
        timeout_seconds: float = 1800.0,
    ) -> bool:
        """Polls a Dataform workflow invocation until it reaches a terminal state."""
        state_enum = dataform_v1beta1.WorkflowInvocation.State
        deadline = time.monotonic() + timeout_seconds
        while time.monotonic() < deadline:
            inv = self.get_workflow_invocation(name)
            if inv is None:
                logger.error("Workflow invocation '%s' was not found while polling.", name)
                return False
            if inv.state == state_enum.SUCCEEDED:
                logger.info("Workflow invocation '%s' succeeded.", name)
                return True
            if inv.state in (state_enum.FAILED, state_enum.CANCELLED, state_enum.CANCELING):
                logger.error(
                    "Workflow invocation '%s' terminated with state %s.",
                    name,
                    inv.state.name,
                )
                return False
            time.sleep(poll_interval_seconds)
        logger.error(
            "Timed out after %.0fs waiting for workflow invocation '%s'.",
            timeout_seconds,
            name,
        )
        return False

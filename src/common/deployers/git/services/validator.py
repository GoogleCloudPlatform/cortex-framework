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

"""Pre-deployment validation engine for Git deployments."""

import logging
import os
import pathlib
import re
from collections.abc import Callable, Sequence
from typing import Final

from common.deployers.git.services.auth import GitAuthManager
from common.deployers.git.services.client import GitClient
from common.deployers.git.utils.url_parser import GitProtocol, GitUrlParser, ParsedGitUrl
from common.errors import CortexError, CortexGitValidationError
from common.schemas.config_schema import GitTargetSettings

logger = logging.getLogger(__name__)

# Branch name regex based on git check-ref-format rules (also rejects leading '-')
INVALID_BRANCH_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"(\.\.|[\000-\037\177\s~^:?*\[\\]|@{|^/|/$|^-|\.lock$)"
)


class GitPreflightValidator:
    """Performs comprehensive, non-destructive pre-flight verification."""

    def __init__(
        self,
        settings: GitTargetSettings,
        output_dir: pathlib.Path,
        client: GitClient | None = None,
        auth_manager: GitAuthManager | None = None,
        auto_approve: bool = False,
        confirm_callback: Callable[[str], bool] | None = None,
    ) -> None:
        self.settings = settings
        self.output_dir = output_dir
        self.client = client or GitClient()
        self.auth_manager = auth_manager or GitAuthManager(settings.auth)
        self.auto_approve = auto_approve
        self.confirm_callback = confirm_callback or self._default_confirm

    def _default_confirm(self, prompt_message: str) -> bool:
        """Prompts for interactive user confirmation or checks auto_approve."""
        if self.auto_approve:
            logger.info("Auto-approved: %s", prompt_message)
            return True
        try:
            response = input(f"{prompt_message} (y/N): ").strip().lower()
            return response in ("y", "yes")
        except (EOFError, OSError):
            logger.warning("Non-interactive terminal without auto-approve; defaulting to No.")
            return False

    def validate_all(self) -> ParsedGitUrl:
        """Runs the complete pre-flight validation suite.

        Returns:
            The parsed and validated Git URL.

        Raises:
            CortexGitValidationError: If any verification check fails.
            CortexGitAuthError: If authentication context preparation fails during remote probing.
        """
        logger.info("Starting Git pre-flight validation...")

        parsed_url = self.validate_config_syntax()
        self.validate_host_tooling(parsed_url)
        self.validate_payload_integrity()

        if not self.settings.skip_preflight_checks:
            self.validate_remote_probe(parsed_url)

        logger.info("Git pre-flight validation completed successfully.")
        return parsed_url

    def validate_config_syntax(self) -> ParsedGitUrl:
        """Validates URL format, branch ref syntax, and directory path safety.

        Returns:
            The parsed and validated Git URL metadata.

        Raises:
            CortexGitValidationError: If the URL, branch name, or target directory is invalid.
        """
        # Validate repository URL
        try:
            parsed_url = GitUrlParser.parse(self.settings.repository_url)
        except ValueError as e:
            raise CortexGitValidationError(
                f"Invalid Git repository URL: {self.settings.repository_url}",
                hint=str(e),
            ) from e

        # Validate branch ref syntax without stripping so leading/trailing whitespace is caught
        raw_branch = self.settings.branch
        if not raw_branch.strip():
            raise CortexGitValidationError(
                "Target branch cannot be empty.",
                hint="Specify a valid Git branch name (e.g., 'main' or 'release/v7').",
            )
        if INVALID_BRANCH_PATTERN.search(raw_branch):
            raise CortexGitValidationError(
                f"Target branch '{raw_branch}' violates Git reference naming rules.",
                hint=(
                    "Branch names must not contain spaces, '..', '~', '^', ':', '?', '*', '[', "
                    "start with '-', start/end with '/', or end with '.lock'."
                ),
            )

        # Validate target_dir
        target_dir = self.settings.target_dir
        if target_dir:
            if not target_dir.strip():
                raise CortexGitValidationError(
                    "Target directory cannot consist only of whitespace.",
                    hint="Use '' for repository root or specify a valid relative path.",
                )
            normalized = pathlib.PurePosixPath(target_dir)
            if normalized.is_absolute():
                raise CortexGitValidationError(
                    f"Target directory '{target_dir}' must be relative to repository root.",
                    hint="Remove leading slashes from targetDir in config.yaml.",
                )
            if ".." in normalized.parts:
                raise CortexGitValidationError(
                    f"Target directory '{target_dir}' contains illegal path traversal ('..').",
                    hint="Specify a subdirectory relative to repo root without '..' segments.",
                )
            if any(part == ".git" for part in normalized.parts):
                raise CortexGitValidationError(
                    f"Target directory '{target_dir}' cannot target the '.git' directory.",
                    hint="Choose an application or data pipeline directory.",
                )

        return parsed_url

    def validate_host_tooling(self, parsed_url: ParsedGitUrl | None = None) -> None:
        """Checks Git binary presence, minimum version, credentials, and commit email.

        Args:
            parsed_url: Unused optional parsed Git URL (retained for call-site compatibility).

        Raises:
            CortexGitValidationError: If Git is missing, outdated, credentials are unreadable,
                or no commit author email is configured.
        """
        _ = parsed_url
        self._validate_git_binary()
        self._validate_credentials()
        self._validate_commit_author_email()

    def _validate_git_binary(self) -> None:
        """Verifies that Git is installed and meets the minimum supported version (2.28+)."""
        if not self.client.is_git_installed():
            raise CortexGitValidationError(
                "Git executable is not installed or not found in system PATH.",
                hint="Install Git (e.g., 'apt install git') and add it to PATH.",
            )

        version = self.client.get_git_version()
        if version:
            major, minor, _ = version
            if (major, minor) < (2, 28):
                raise CortexGitValidationError(
                    f"Git version ({major}.{minor}) is older than minimum required (2.28+).",
                    hint="Please upgrade Git to version 2.28 or later.",
                )

    def _validate_credentials(self) -> None:
        """Verifies configured credential file readability or environment variable presence."""
        auth = self.settings.auth
        if auth.credentials_path:
            path = pathlib.Path(auth.credentials_path).expanduser().resolve()
            if not path.exists():
                raise CortexGitValidationError(
                    f"Credentials file does not exist: {path}",
                    hint="Verify the path specified in auth.credentialsPath.",
                )
            if not os.access(path, os.R_OK):
                raise CortexGitValidationError(
                    f"Credentials file is not readable: {path}",
                    hint="Check read permissions for the credentials file.",
                )
            try:
                content = path.read_text(encoding="utf-8").strip()
            except (OSError, UnicodeDecodeError) as e:
                raise CortexGitValidationError(
                    f"Failed to read credentials file {path}: {e}",
                    hint="Check file permissions and ensure the file is valid UTF-8 text.",
                ) from e
            if not content:
                raise CortexGitValidationError(
                    f"Credentials file is empty: {path}",
                    hint=(
                        "Ensure the file specified in 'auth.credentialsPath' "
                        "contains a valid credential."
                    ),
                )
        elif auth.credentials_env_var:
            env_var = auth.credentials_env_var
            credential_value = os.environ.get(env_var)
            if not credential_value or not credential_value.strip():
                raise CortexGitValidationError(
                    f"Configured credentials environment variable '{env_var}' is not set or empty.",
                    hint=f"Export the variable before running: export {env_var}=<credential>",
                )

    def _validate_commit_author_email(self) -> None:
        """Verifies that a commit author email is configured before cloning.

        Conditional `includeIf` rules are deferred until the staging repository is cloned so
        remote-URL-scoped rules (e.g., `hasconfig:remote.*.url`) can resolve accurately.
        """
        self.client.require_author_email(
            author_email=self.settings.author_email,
            allow_include_if=True,
            error_cls=CortexGitValidationError,
        )

    def validate_payload_integrity(self) -> None:
        """Verifies build output exists and contains valid Dataform project descriptors.

        Raises:
            CortexGitValidationError: If output_dir is missing or lacks Dataform artifacts.
        """
        if not self.output_dir.exists():
            raise CortexGitValidationError(
                f"Build output directory does not exist: {self.output_dir}",
                hint="Run 'cortex-build' before deploying to generate compiled artifacts.",
            )
        if not self.output_dir.is_dir():
            raise CortexGitValidationError(
                f"Build output path is not a directory: {self.output_dir}",
                hint="Ensure output_dir points to a valid build directory.",
            )

        # Check for valid Dataform project descriptors
        has_workflow_settings = (self.output_dir / "workflow_settings.yaml").exists()
        has_dataform_json = (self.output_dir / "dataform.json").exists()
        has_definitions = (self.output_dir / "definitions").is_dir()

        if not (has_workflow_settings or has_dataform_json or has_definitions):
            raise CortexGitValidationError(
                f"Build output directory '{self.output_dir}' does not contain Dataform artifacts.",
                hint=(
                    "Expected 'workflow_settings.yaml', 'dataform.json', or 'definitions/' folder. "
                    "Run 'cortex-build' to generate valid project artifacts."
                ),
            )

    def validate_remote_probe(self, parsed_url: ParsedGitUrl) -> None:
        """Performs non-destructive remote probe and dynamic branch confirmation.

        Args:
            parsed_url: Parsed target Git URL.

        Raises:
            CortexGitValidationError: If remote probing fails or branch creation is declined.
            CortexGitAuthError: If authentication context preparation fails.
        """
        # For local file repositories that do not exist yet, probe check can be skipped
        if parsed_url.protocol == GitProtocol.FILE:
            local_path = pathlib.Path(parsed_url.path)
            if not local_path.exists():
                logger.info(
                    "Local target repository '%s' does not exist yet. It will be initialized.",
                    local_path,
                )
                return

        with self.auth_manager.prepare_auth_context(parsed_url) as auth_env:
            try:
                refs = self.client.ls_remote(parsed_url.raw_url, heads_only=True, env=auth_env)
            except (CortexError, OSError, RuntimeError) as e:
                cause_message = e.message if isinstance(e, CortexError) else str(e)
                cause_hint = (
                    e.hint
                    if isinstance(e, CortexError) and e.hint
                    else (
                        "Verify repository URL, network reachability, "
                        "and authentication credentials."
                    )
                )
                raise CortexGitValidationError(
                    f"Remote repository probe failed for '{parsed_url.redacted_url}':\n"
                    f"{cause_message}",
                    hint=cause_hint,
                ) from e

        # Check if target branch exists on remote
        branch_ref = f"refs/heads/{self.settings.branch}"
        remote_refs = {line.split()[1] for line in refs if len(line.split()) >= 2}
        branch_exists = branch_ref in remote_refs

        if not branch_exists and refs:
            # Remote has heads, but not this specific branch
            prompt = (
                f"Target branch '{self.settings.branch}' does not exist on remote "
                f"'{parsed_url.redacted_url}'. Create and push new branch?"
            )
            confirmed = self.confirm_callback(prompt)
            if not confirmed:
                raise CortexGitValidationError(
                    f"Deployment aborted: branch '{self.settings.branch}' does not exist on remote "
                    "and new branch creation was not confirmed.",
                    hint="Provide an existing branch in targetSettings.branch or approve creation.",
                )

    def confirm_destructive_changes(
        self,
        obsolete_files: Sequence[str],
        modified_files: Sequence[str] | None = None,
    ) -> bool:
        """Logs a warning and prompts for confirmation before deleting or overwriting repo files.

        Args:
            obsolete_files: Sequence of existing file paths scheduled for deletion.
            modified_files: Sequence of existing file paths scheduled to be overwritten.

        Returns:
            True if changes were confirmed, False otherwise.
        """
        modified = modified_files or []
        if not obsolete_files and not modified:
            return True

        summary_parts: list[str] = []
        if obsolete_files:
            deleted_count = len(obsolete_files)
            deleted_sample = ", ".join(obsolete_files[:5])
            if deleted_count > 5:
                deleted_sample += f", ... ({deleted_count - 5} more)"
            summary_parts.append(
                f"{deleted_count} obsolete file(s) to be deleted: [{deleted_sample}]"
            )
            logger.warning(
                "Existing repository content will be DELETED (%d file(s)): %s",
                deleted_count,
                ", ".join(obsolete_files),
            )

        if modified:
            modified_count = len(modified)
            modified_sample = ", ".join(modified[:5])
            if modified_count > 5:
                modified_sample += f", ... ({modified_count - 5} more)"
            summary_parts.append(f"{modified_count} file(s) to be overwritten: [{modified_sample}]")
            logger.warning(
                "Existing repository content will be OVERWRITTEN (%d file(s)): %s",
                modified_count,
                ", ".join(modified),
            )

        logger.warning(
            "Tip: Use 'targetSettings.ignorePatterns' or 'targetSettings.targetDir' in "
            "config.yaml to preserve existing repository files."
        )

        prompt = (
            "Existing content in target directory will be modified "
            f"({'; '.join(summary_parts)}). Proceed?"
        )
        return self.confirm_callback(prompt)

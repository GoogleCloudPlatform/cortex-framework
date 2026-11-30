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

"""Git CLI subprocess client."""

import logging
import os
import pathlib
import re
import shlex
import shutil
import subprocess
import tempfile
from collections.abc import Mapping, Sequence
from typing import Final, Literal, NoReturn

from common.deployers.git.utils.url_parser import GitUrlParser
from common.errors import (
    CortexError,
    CortexGitAuthError,
    CortexGitDeployError,
    CortexGitRemoteError,
)

logger = logging.getLogger(__name__)

_REMOTE_COMMANDS: Final[frozenset[str]] = frozenset({"ls-remote", "clone", "push", "fetch", "pull"})
_HTTP_AUTH_STATUS_RE: Final[re.Pattern[str]] = re.compile(r"returned error:\s*(?:401|403)\b")
_PORCELAIN_NON_FAST_FORWARD_REASONS: Final[tuple[str, ...]] = (
    "(non-fast-forward)",
    "(fetch first)",
)


def _is_remote_auth_error(error_message: str) -> bool:
    """Returns True if Git remote output indicates an authentication/authorization failure.

    Note: The Git CLI exits with code 128 for both authentication errors and missing/unreachable
    remotes, so HTTP 401/403 status codes and SSH/Git auth signatures are inspected to separate
    `CortexGitAuthError` from `CortexGitRemoteError`.
    """
    lowered = error_message.lower()
    if _HTTP_AUTH_STATUS_RE.search(lowered):
        return True
    # Preserve original broad "permission denied" check for remote SSH/Git servers, while
    # avoiding false auth classification on local clone filesystem errors.
    local_fs_error = any(
        marker in lowered
        for marker in (
            "could not create work tree dir",
            "could not create leading directories of",
        )
    )
    if "permission denied" in lowered and not local_fs_error:
        return True
    return any(
        marker in lowered
        for marker in (
            "permission denied (publickey",
            "authentication failed",
            "could not read from remote",
            "terminal prompts disabled",
            "permission to ",
        )
    )


def _is_remote_repo_error(error_message: str) -> bool:
    """Returns True if Git remote output indicates a remote repository or connectivity error."""
    lowered = error_message.lower()
    return any(
        marker in lowered
        for marker in (
            "repository not found",
            "does not appear to be a git repository",
            "unable to access",
            "could not resolve host",
            "not found",
            "does not exist",
        )
    )


def _parse_porcelain_push_rejections(stdout: str) -> Sequence[str]:
    """Parses rejected ref status summaries from `git push --porcelain` stdout.

    Each porcelain status line is tab-delimited: `<flag>\\t<from>:<to>\\t<summary>`.
    Lines with flag `!` indicate rejected refs with exact, unlocalized status tokens
    (e.g., `[rejected] (fetch first)` or `[remote rejected] (pre-receive hook declined)`).
    """
    rejections: list[str] = []
    for line in stdout.splitlines():
        if line.startswith("!\t"):
            parts = line.split("\t", 2)
            if len(parts) == 3:
                rejections.append(parts[2].strip())
    return tuple(rejections)


def _classify_push_rejection(
    result: subprocess.CompletedProcess[str],
    error_message: str,
) -> Literal["non_fast_forward", "rejected"] | None:
    """Classifies a failed `git push --porcelain` invocation as divergence or server rejection.

    Prefers structured porcelain ref status lines from stdout, falling back to exit-code-1
    stderr matching only when porcelain status lines are absent.

    Args:
        result: Completed subprocess result from a failed `git push --porcelain` invocation.
        error_message: Redacted combined stderr/stdout output for fallback inspection.

    Returns:
        `'non_fast_forward'` for diverged-branch rejections, `'rejected'` for other ref
        rejections (such as rulesets or hooks), or `None` if the failure is not a push rejection.
    """
    rejections = _parse_porcelain_push_rejections(result.stdout)
    if rejections:
        if any(summary.endswith(_PORCELAIN_NON_FAST_FORWARD_REASONS) for summary in rejections):
            return "non_fast_forward"
        return "rejected"

    if result.returncode != 1:
        return None

    lowered = error_message.lower()
    if any(
        marker in lowered
        for marker in (
            "non-fast-forward",
            "fetch first",
            "remote contains work",
            "tip of your current branch is behind",
        )
    ):
        return "non_fast_forward"
    if any(
        marker in lowered
        for marker in ("[remote rejected]", "[rejected]", "failed to push some refs")
    ):
        return "rejected"
    return None


class GitClient:
    """Wrapper around the Git executable using direct subprocess vector calls (shell=False)."""

    DEFAULT_AUTHOR_NAME: Final[str] = "Cortex Deployer"

    def __init__(self, binary_path: str = "git") -> None:
        self.binary_path = binary_path

    @staticmethod
    def has_env_author_email(env: Mapping[str, str] | None = None) -> bool:
        """Returns True when both GIT_AUTHOR_EMAIL and GIT_COMMITTER_EMAIL are non-empty.

        Args:
            env: Optional environment mapping to inspect (defaults to `os.environ`).

        Returns:
            True if both author and committer email environment variables are set and non-blank.
        """
        source = os.environ if env is None else env
        return bool(
            source.get("GIT_AUTHOR_EMAIL", "").strip()
            and source.get("GIT_COMMITTER_EMAIL", "").strip()
        )

    def is_git_installed(self) -> bool:
        """Checks if the configured Git binary is available on PATH or as an executable path.

        Returns:
            True if the configured Git binary is executable and found, False otherwise.
        """
        return shutil.which(self.binary_path) is not None

    def get_git_version(self) -> tuple[int, int, int] | None:
        """Extracts and parses the installed Git version.

        Returns:
            A (major, minor, patch) version tuple (e.g. (2, 39, 2)), or None if unavailable.
        """
        try:
            result = self._run(["--version"], check=True, is_remote=False)
            match = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", result.stdout)
            if match:
                major = int(match.group(1))
                minor = int(match.group(2))
                patch = int(match.group(3)) if match.group(3) else 0
                return (major, minor, patch)
        except (CortexError, OSError, ValueError) as e:
            logger.debug("Unable to parse Git version: %s", e)
        return None

    def _run_non_repo_config(self, args: Sequence[str]) -> subprocess.CompletedProcess[str]:
        """Runs a `git config` query isolated from any CWD `.git/config` repository."""
        with tempfile.TemporaryDirectory(prefix="cortex_git_cfg_") as temp_dir:
            temp_path = pathlib.Path(temp_dir).resolve()
            env = os.environ.copy()
            env.pop("GIT_DIR", None)
            env.pop("GIT_WORK_TREE", None)
            env["GIT_CEILING_DIRECTORIES"] = str(temp_path.parent)
            return self._run(args, cwd=temp_path, env=env, check=False, is_remote=False)

    def get_config(self, key: str, repo_path: pathlib.Path | None = None) -> str | None:
        """Returns the effective Git configuration value for `key`, or None if unset.

        When `repo_path` is None, queries global/system/environment Git configuration without
        reading any unrelated `.git/config` in the process's current working directory.

        Args:
            key: Git configuration key (e.g., `'user.email'`).
            repo_path: Optional repository working tree path for repo-scoped config lookup.

        Returns:
            Trimmed configuration string if set and non-empty, otherwise None.

        Raises:
            CortexGitDeployError: If the Git binary cannot be executed, times out, or
                encounters an invalid Git configuration file.
        """
        args = ["config", "--get", key]
        result = (
            self._run_non_repo_config(args)
            if repo_path is None
            else self._run(args, cwd=repo_path, check=False, is_remote=False)
        )
        # Git exits with code 1 when the requested config key is unset.
        if result.returncode == 1:
            return None
        if result.returncode != 0:
            self._raise_command_error(
                self._redacted_command_for_logs(args), result, [], is_remote=False
            )
        value = result.stdout.strip()
        return value or None

    def set_config(self, key: str, value: str, repo_path: pathlib.Path) -> None:
        """Sets a local repository Git configuration value.

        Args:
            key: Git configuration key (e.g., `'remote.origin.url'`).
            value: Configuration value to store.
            repo_path: Path to the local Git working tree.

        Raises:
            CortexGitDeployError: If updating Git configuration fails.
        """
        self._run(["config", "--", key, value], cwd=repo_path, check=True, is_remote=False)

    def has_include_if_config(self) -> bool:
        """Returns True if staging-applicable `includeIf` entries exist in global/system config.

        Only checks conditions that can match an ephemeral staging clone (`hasconfig:remote.*`
        and `onbranch:*`). Workstation-scoped `gitdir:` / `gitdir/i:` rules cannot match temporary
        staging directories, so configs containing only `gitdir:` rules fail fast in preflight.

        Returns:
            True if one or more staging-applicable `includeIf` entries exist, False otherwise.

        Raises:
            CortexGitDeployError: If the Git binary cannot be executed, times out, or
                encounters an invalid Git configuration file.
        """
        args = ["config", "--get-regexp", r"^includeif\.(hasconfig:remote\.|onbranch:)"]
        result = self._run_non_repo_config(args)
        if result.returncode == 1:
            return False
        if result.returncode != 0:
            self._raise_command_error(
                self._redacted_command_for_logs(args), result, [], is_remote=False
            )
        return bool(result.stdout.strip())

    def has_author_email(
        self,
        author_email: str | None = None,
        repo_path: pathlib.Path | None = None,
        *,
        allow_include_if: bool = False,
    ) -> bool:
        """Returns True when a commit author email can be resolved without a default fallback.

        Evaluates in-memory sources (explicit `author_email` and `GIT_*_EMAIL` env vars)
        before shelling out to `git config`.

        Args:
            author_email: Optional explicit email from target configuration.
            repo_path: Optional repository working tree path for repo-scoped `git config`.
            allow_include_if: If True (pre-clone preflight), treat global `includeIf` rules
                as potentially supplying a repo-scoped email until clone completes.

        Returns:
            True if a commit email is configured (or deferred via `includeIf`).

        Raises:
            CortexGitDeployError: If the Git binary cannot be executed or times out.
        """
        if (author_email and author_email.strip()) or self.has_env_author_email():
            return True
        if self.get_config("user.email", repo_path=repo_path):
            return True
        return allow_include_if and self.has_include_if_config()

    def require_author_email(
        self,
        author_email: str | None = None,
        repo_path: pathlib.Path | None = None,
        *,
        allow_include_if: bool = False,
        error_cls: type[CortexGitDeployError] = CortexGitDeployError,
    ) -> None:
        """Validates that a commit author email is configured, raising `error_cls` if missing.

        Args:
            author_email: Optional explicit email from target configuration.
            repo_path: Optional repository working tree path for repo-scoped `git config`.
            allow_include_if: If True (pre-clone preflight), defer when global `includeIf`
                rules exist until the staging repository is cloned.
            error_cls: Exception subclass to raise when no email is configured.

        Raises:
            CortexGitDeployError: An instance of `error_cls` if no commit author email is
                configured, or `CortexGitDeployError` if querying Git configuration fails.
        """
        if not self.has_author_email(
            author_email=author_email,
            repo_path=repo_path,
            allow_include_if=allow_include_if,
        ):
            raise error_cls(
                "Git commit author email is not configured.",
                hint=(
                    "Set 'targetSettings.authorEmail' in config.yaml, configure "
                    "'git config --global user.email <you@company.com>', or export "
                    "GIT_AUTHOR_EMAIL and GIT_COMMITTER_EMAIL."
                ),
            )

    @staticmethod
    def _extract_env_secrets(env: Mapping[str, str] | None) -> list[str]:
        """Extracts known secret environment variable values for output/log redaction."""
        if env and "CORTEX_GIT_TOKEN" in env:
            return [env["CORTEX_GIT_TOKEN"]]
        return []

    def _redacted_command_for_logs(
        self, args: Sequence[str], env_secrets: Sequence[str] = ()
    ) -> str:
        """Formats a shell-quoted, credential-redacted Git command string for logs and errors."""
        return shlex.join(
            GitUrlParser.redact(arg, env_secrets) for arg in (self.binary_path, *args)
        )

    @staticmethod
    def _format_command_detail(
        command_for_logs: str,
        result: subprocess.CompletedProcess[str],
        env_secrets: Sequence[str],
    ) -> tuple[str, str]:
        """Redacts command output and returns `(error_message, full_detail)`."""
        stderr_redacted = GitUrlParser.redact(result.stderr, env_secrets).strip()
        stdout_redacted = GitUrlParser.redact(result.stdout, env_secrets).strip()
        combined_output = "\n".join(filter(None, [stderr_redacted, stdout_redacted]))
        error_message = combined_output or f"Command failed with exit code {result.returncode}"
        full_detail = (
            f"[command: `{command_for_logs}`, exit code: {result.returncode}]\n{error_message}"
        )
        return error_message, full_detail

    def _raise_command_error(
        self,
        command_for_logs: str,
        result: subprocess.CompletedProcess[str],
        env_secrets: Sequence[str],
        *,
        is_remote: bool,
    ) -> NoReturn:
        """Logs a failed Git command and raises the appropriate typed Cortex Git exception."""
        error_message, full_detail = self._format_command_detail(
            command_for_logs, result, env_secrets
        )
        logger.error(
            "Git command failed (exit code %d): %s\n%s",
            result.returncode,
            command_for_logs,
            error_message,
        )

        if is_remote:
            if _is_remote_auth_error(error_message):
                raise CortexGitAuthError(
                    f"Git authentication failed: {full_detail}",
                    hint="Verify your SSH key, HTTPS token, or remote repository permissions.",
                )
            if _is_remote_repo_error(error_message):
                raise CortexGitRemoteError(
                    f"Remote repository error: {full_detail}",
                    hint="Check repository URL, DNS resolution, and remote availability.",
                )

        raise CortexGitDeployError(
            f"Git command failed: {full_detail}",
            hint=f"Review Git command output: {command_for_logs}",
        )

    def _run(
        self,
        args: Sequence[str],
        cwd: pathlib.Path | None = None,
        env: Mapping[str, str] | None = None,
        timeout: int = 120,
        check: bool = True,
        *,
        is_remote: bool | None = None,
    ) -> subprocess.CompletedProcess[str]:
        """Executes a Git command with credential masking and error translation.

        Args:
            args: Command arguments for Git (e.g. ['clone', '...']).
            cwd: Working directory for execution.
            env: Process environment variables.
            timeout: Subprocess timeout in seconds.
            check: Whether to check exit code and raise on error.
            is_remote: Whether this command talks to a remote repository (inferred from
                `args[0]` when omitted).

        Returns:
            subprocess.CompletedProcess containing stdout and stderr.

        Raises:
            CortexGitAuthError: If Git authentication fails.
            CortexGitRemoteError: If a remote operation fails or times out.
            CortexGitDeployError: If the Git binary cannot be executed or a local command fails.
        """
        remote_op = (
            is_remote if is_remote is not None else bool(args and args[0] in _REMOTE_COMMANDS)
        )
        command = [self.binary_path, *args]
        env_secrets = self._extract_env_secrets(env)

        # Force unlocalized Git diagnostics while preserving UTF-8 LC_CTYPE.
        # Under POSIX/gettext, LC_ALL and LANGUAGE override LC_MESSAGES, so clear them first.
        run_env = dict(os.environ if env is None else env)
        lc_all = run_env.pop("LC_ALL", None)
        if lc_all and not run_env.get("LC_CTYPE"):
            run_env["LC_CTYPE"] = lc_all
        run_env.pop("LANGUAGE", None)
        run_env["LC_MESSAGES"] = "C"

        command_for_logs = self._redacted_command_for_logs(args, env_secrets)
        logger.debug("Executing Git command: %s (cwd=%s)", command_for_logs, cwd)

        try:
            result = subprocess.run(
                command,
                cwd=cwd,
                env=run_env,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as e:
            if remote_op:
                raise CortexGitRemoteError(
                    f"Git command timed out after {timeout} seconds: {command_for_logs}",
                    hint=(
                        "Check your network connection, remote repository URL, "
                        "and firewall settings."
                    ),
                ) from e
            raise CortexGitDeployError(
                f"Git command timed out after {timeout} seconds: {command_for_logs}",
                hint=(
                    "Check for hung local Git hooks or interactive commit signing prompts "
                    "(e.g., GPG/SSH pinentry)."
                ),
            ) from e
        except OSError as e:
            raise CortexGitDeployError(
                f"Failed to execute Git binary '{self.binary_path}': {e}",
                hint="Verify that Git is installed and available in PATH.",
            ) from e

        if check and result.returncode != 0:
            self._raise_command_error(command_for_logs, result, env_secrets, is_remote=remote_op)

        return result

    def ls_remote(
        self,
        url: str,
        heads_only: bool = True,
        env: Mapping[str, str] | None = None,
        timeout: int = 30,
    ) -> list[str]:
        """Runs `git ls-remote` to probe remote refs and verify connectivity.

        Args:
            url: Remote Git repository URL.
            heads_only: If True, only list branch heads (`--heads`).
            env: Optional environment dictionary for credentials.
            timeout: Command timeout in seconds.

        Returns:
            List of raw reference lines returned by the remote server.

        Raises:
            CortexGitAuthError: If authentication with the remote fails.
            CortexGitRemoteError: If the remote is unreachable or invalid.
            CortexGitDeployError: If the Git binary cannot be executed or fails unexpectedly.
        """
        args = ["ls-remote"]
        if heads_only:
            args.append("--heads")
        args.extend(["--", url])
        result = self._run(args, env=env, timeout=timeout, check=True, is_remote=True)
        return [line.strip() for line in result.stdout.splitlines() if line.strip()]

    def clone(
        self,
        url: str,
        target_path: pathlib.Path,
        branch: str | None = None,
        depth: int | None = 1,
        env: Mapping[str, str] | None = None,
        timeout: int = 180,
    ) -> None:
        """Clones a remote repository into target_path.

        Args:
            url: Remote or local Git repository URL.
            target_path: Destination directory path for the clone.
            branch: Specific branch name to checkout on clone.
            depth: Shallow clone commit depth (None for full history).
            env: Optional environment dictionary for credentials.
            timeout: Command timeout in seconds.

        Raises:
            CortexGitAuthError: If authentication with the remote fails.
            CortexGitRemoteError: If cloning from the remote fails.
            CortexGitDeployError: If the Git binary cannot be executed or fails unexpectedly.
        """
        args = ["clone"]
        if depth and depth > 0:
            args.extend(["--depth", str(depth)])
        if branch:
            args.extend(["--branch", branch])
        args.extend(["--", url, str(target_path)])
        self._run(args, env=env, timeout=timeout, check=True, is_remote=True)

    def init(
        self,
        repo_path: pathlib.Path,
        initial_branch: str = "main",
        bare: bool = False,
    ) -> None:
        """Initializes a new Git repository with initial_branch.

        Args:
            repo_path: Directory path to initialize.
            initial_branch: Name of the initial branch to create.
            bare: Whether to initialize a bare repository (`--bare`).

        Raises:
            CortexGitDeployError: If repository initialization fails.
        """
        args = ["init"]
        if bare:
            args.append("--bare")
        args.extend(["-b", initial_branch, str(repo_path)])
        self._run(args, check=True, is_remote=False)

    def checkout(self, repo_path: pathlib.Path, branch: str, create: bool = False) -> None:
        """Checks out a branch, creating it if requested.

        Args:
            repo_path: Path to the local Git working tree.
            branch: Branch name to check out.
            create: Whether to create a new branch (`-b`).

        Raises:
            CortexGitDeployError: If checking out the branch fails.
        """
        args = ["checkout"]
        if create:
            args.append("-b")
        args.append(branch)
        self._run(args, cwd=repo_path, check=True, is_remote=False)

    def add(self, repo_path: pathlib.Path, path_specs: Sequence[str] | None = None) -> None:
        """Stages files in the repository.

        Args:
            repo_path: Path to the local Git working tree.
            path_specs: Optional sequence of specific file paths or globs to stage.

        Raises:
            CortexGitDeployError: If staging files fails.
        """
        args = ["add", "-A"]
        if path_specs:
            args.extend(["--", *path_specs])
        self._run(args, cwd=repo_path, check=True, is_remote=False)

    def status_porcelain(self, repo_path: pathlib.Path) -> list[str]:
        """Returns a list of porcelain status lines for the repository.

        Args:
            repo_path: Path to the local Git working tree.

        Returns:
            List of non-empty `git status --porcelain` lines.

        Raises:
            CortexGitDeployError: If querying repository status fails.
        """
        result = self._run(["status", "--porcelain"], cwd=repo_path, check=True, is_remote=False)
        # Preserve leading whitespace so the 2-character XY porcelain status prefix remains intact.
        return [line for line in result.stdout.splitlines() if line.strip()]

    def commit(
        self,
        repo_path: pathlib.Path,
        message: str,
        author_name: str | None = None,
        author_email: str | None = None,
    ) -> str:
        """Commits staged changes and returns the resulting full 40-character commit SHA hash.

        Respects existing Git identity configuration (`user.name` and `user.email`) and
        `GIT_AUTHOR_*` / `GIT_COMMITTER_*` environment variables unless explicit overrides
        are passed. A commit email is mandatory and never falls back to a hardcoded default.

        Args:
            repo_path: Path to the local Git working tree.
            message: Commit message text.
            author_name: Optional explicit Git author and committer display name override.
            author_email: Optional explicit Git author and committer email address override.

        Returns:
            The 40-character hexadecimal commit SHA.

        Raises:
            CortexGitDeployError: If no commit author email is configured or creating the
                commit fails.
        """
        resolved_name = (author_name or "").strip() or None
        resolved_email = (author_email or "").strip() or None

        self.require_author_email(author_email=resolved_email, repo_path=repo_path)

        args: list[str] = []
        # Explicit overrides set both `-c user.*` (for hooks / `user.useConfigOnly`) and
        # `GIT_AUTHOR_*` / `GIT_COMMITTER_*` env vars (so ambient CI env vars cannot shadow them).
        # The fallback `DEFAULT_AUTHOR_NAME` uses only `-c` so non-blank user env vars still win.
        if resolved_name:
            args.extend(["-c", f"user.name={resolved_name}"])
        elif not self.get_config("user.name", repo_path=repo_path):
            args.extend(["-c", f"user.name={self.DEFAULT_AUTHOR_NAME}"])

        if resolved_email:
            args.extend(["-c", f"user.email={resolved_email}"])

        commit_env = self._build_commit_env(resolved_name, resolved_email)
        args.extend(["commit", "-m", message])
        self._run(args, cwd=repo_path, env=commit_env, check=True, is_remote=False)
        return self.rev_parse(repo_path, "HEAD")

    @staticmethod
    def _build_commit_env(
        resolved_name: str | None,
        resolved_email: str | None,
    ) -> Mapping[str, str] | None:
        """Builds commit subprocess environment overrides and removes blank Git identity env vars.

        Git gives `GIT_AUTHOR_*` and `GIT_COMMITTER_*` higher precedence than `-c` and
        `git config`. Removing blank env vars prevents CI placeholders like `GIT_AUTHOR_NAME=""`
        or `GIT_AUTHOR_EMAIL=""` from causing empty-ident failures or `<>` emails.

        Args:
            resolved_name: Trimmed explicit author/committer name override, or None.
            resolved_email: Trimmed explicit author/committer email override, or None.

        Returns:
            A copied environment mapping when overrides or blank identity env vars need adjustment,
            otherwise None so `os.environ` is inherited unchanged.
        """
        blank_keys: list[str] = []
        if not resolved_name:
            blank_keys.extend(
                key
                for key in ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME")
                if key in os.environ and not os.environ[key].strip()
            )
        if not resolved_email:
            blank_keys.extend(
                key
                for key in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL")
                if key in os.environ and not os.environ[key].strip()
            )

        if not resolved_name and not resolved_email and not blank_keys:
            return None

        commit_env = os.environ.copy()
        for key in blank_keys:
            commit_env.pop(key, None)
        if resolved_name:
            commit_env["GIT_AUTHOR_NAME"] = resolved_name
            commit_env["GIT_COMMITTER_NAME"] = resolved_name
        if resolved_email:
            commit_env["GIT_AUTHOR_EMAIL"] = resolved_email
            commit_env["GIT_COMMITTER_EMAIL"] = resolved_email
        return commit_env

    def rev_parse(self, repo_path: pathlib.Path, ref: str = "HEAD") -> str:
        """Returns the full 40-character SHA hash of a reference.

        Args:
            repo_path: Path to the local Git working tree.
            ref: Git reference (e.g., 'HEAD') to resolve.

        Returns:
            Resolved 40-character SHA hash string.

        Raises:
            CortexGitDeployError: If resolving the reference fails.
        """
        result = self._run(["rev-parse", ref], cwd=repo_path, check=True, is_remote=False)
        return result.stdout.strip()

    def push(
        self,
        repo_path: pathlib.Path,
        remote: str = "origin",
        branch: str = "main",
        set_upstream: bool = True,
        env: Mapping[str, str] | None = None,
        timeout: int = 180,
    ) -> None:
        """Pushes the branch to remote (standard fast-forward only, force push forbidden).

        Uses `git push --porcelain` so ref-level rejection statuses (non-fast-forward vs.
        server-side ruleset/hook rejections) are parsed from Git's structured tab-delimited
        output rather than guessed from free-form stderr text.

        Args:
            repo_path: Path to the local Git working tree.
            remote: Name of the configured Git remote.
            branch: Target branch name to push.
            set_upstream: If True, pass `-u` to track the upstream branch.
            env: Optional environment dictionary for credentials.
            timeout: Command timeout in seconds.

        Raises:
            CortexGitAuthError: If authentication with the remote fails.
            CortexGitRemoteError: If pushing to the remote is rejected or fails.
            CortexGitDeployError: If the Git binary cannot be executed or fails unexpectedly.
        """
        args = ["push", "--porcelain"]
        if set_upstream:
            args.append("-u")
        args.extend(["--", remote, branch])

        result = self._run(
            args,
            cwd=repo_path,
            env=env,
            timeout=timeout,
            check=False,
            is_remote=True,
        )
        if result.returncode == 0:
            return

        env_secrets = self._extract_env_secrets(env)
        command_for_logs = self._redacted_command_for_logs(args, env_secrets)
        self._raise_push_error(command_for_logs, result, env_secrets)

    def _raise_push_error(
        self,
        command_for_logs: str,
        result: subprocess.CompletedProcess[str],
        env_secrets: Sequence[str],
    ) -> NoReturn:
        """Logs and translates a failed `git push --porcelain` invocation into a Cortex error."""
        error_message, full_detail = self._format_command_detail(
            command_for_logs, result, env_secrets
        )
        rejection_kind = _classify_push_rejection(result, error_message)
        if rejection_kind is None:
            self._raise_command_error(command_for_logs, result, env_secrets, is_remote=True)

        logger.error(
            "Git command failed (exit code %d): %s\n%s",
            result.returncode,
            command_for_logs,
            error_message,
        )
        if rejection_kind == "non_fast_forward":
            raise CortexGitRemoteError(
                f"Remote branch push rejected (non-fast-forward): {full_detail}",
                hint=(
                    "The remote branch has diverged. "
                    "Fetch and reconcile remote changes before deploying."
                ),
            )
        raise CortexGitRemoteError(
            f"Remote branch push rejected: {full_detail}",
            hint=(
                "Review the remote server message above. Common causes include branch "
                "protection rules, repository rulesets (such as required verified "
                "signatures or pull requests), or server-side hooks."
            ),
        )

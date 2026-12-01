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

"""Git authentication management subsystem."""

import contextlib
import os
import pathlib
import shlex
import stat
import tempfile
from collections.abc import Iterator

from common.deployers.git.utils.url_parser import GitProtocol, ParsedGitUrl
from common.errors import CortexGitAuthError
from common.schemas.config_schema import GitAuthConfig


class GitAuthManager:
    """Manages Git credentials, SSH keys, and authentication contexts."""

    def __init__(self, auth_config: GitAuthConfig):
        self.auth_config = auth_config

    @contextlib.contextmanager
    def prepare_auth_context(self, parsed_url: ParsedGitUrl) -> Iterator[dict[str, str]]:
        """Prepares the subprocess environment and ephemeral credentials for Git execution.

        Args:
            parsed_url: Parsed target Git URL used to select protocol authentication.

        Yields:
            A dictionary of environment variables to supply to `subprocess.run(..., env=env)`.

        Raises:
            CortexGitAuthError: If credential resolution or setup fails.
        """
        env = os.environ.copy()
        # Prevent Git from prompting interactively on terminal if auth fails
        env["GIT_TERMINAL_PROMPT"] = "0"

        temp_files: list[str] = []

        try:
            if parsed_url.protocol == GitProtocol.SSH:
                self._setup_ssh_auth(env, temp_files)
            elif parsed_url.protocol in (GitProtocol.HTTPS, GitProtocol.HTTP):
                self._setup_https_auth(env, temp_files)
            elif parsed_url.protocol == GitProtocol.FILE:
                # Local filesystem target does not require network credentials
                pass

            yield env
        finally:
            # Clean up all ephemeral credential files
            for temp_file in temp_files:
                try:
                    if os.path.exists(temp_file):
                        os.unlink(temp_file)
                except OSError:
                    pass

    def _setup_ssh_auth(self, env: dict[str, str], temp_files: list[str]) -> None:
        """Configures SSH environment for Git subprocesses.

        Args:
            env: Mutable environment dictionary to populate with `GIT_SSH_COMMAND`.
            temp_files: Mutable list tracking temporary credential files for cleanup.

        Raises:
            CortexGitAuthError: If SSH credentials or known_hosts files are missing or invalid.
        """
        ssh_opts: list[str] = ["-o", "BatchMode=yes"]

        # Host key checking configuration
        if not self.auth_config.strict_host_key_checking:
            ssh_opts.extend(
                [
                    "-o",
                    "StrictHostKeyChecking=no",
                    "-o",
                    "UserKnownHostsFile=/dev/null",
                ]
            )
        elif self.auth_config.ssh_known_hosts_path:
            known_hosts = pathlib.Path(self.auth_config.ssh_known_hosts_path).expanduser().resolve()
            if not known_hosts.exists():
                raise CortexGitAuthError(
                    f"Configured known_hosts file does not exist: {known_hosts}",
                    hint="Ensure the sshKnownHostsPath points to a valid known_hosts file.",
                )
            ssh_opts.extend(["-o", f"UserKnownHostsFile={known_hosts}"])

        key_path: str | None = None

        if self.auth_config.credentials_path:
            resolved_path = pathlib.Path(self.auth_config.credentials_path).expanduser().resolve()
            if not resolved_path.exists():
                raise CortexGitAuthError(
                    f"Configured SSH key file does not exist: {resolved_path}",
                    hint="Check the 'auth.credentialsPath' setting in config.yaml.",
                )
            try:
                key_content_check = resolved_path.read_text(encoding="utf-8").strip()
            except OSError as e:
                raise CortexGitAuthError(
                    f"Failed to read SSH key file {resolved_path}: {e}",
                    hint="Verify file permissions and accessibility.",
                ) from e
            if not key_content_check:
                raise CortexGitAuthError(
                    f"Configured SSH key file is empty: {resolved_path}",
                    hint=(
                        "Ensure the file specified in 'auth.credentialsPath' "
                        "contains a valid SSH private key."
                    ),
                )
            key_path = str(resolved_path)

        elif self.auth_config.credentials_env_var:
            env_var_name = self.auth_config.credentials_env_var
            raw_key = os.environ.get(env_var_name)
            if not raw_key or not raw_key.strip():
                raise CortexGitAuthError(
                    f"SSH credentials environment variable '{env_var_name}' is not set or empty.",
                    hint=f"Export '{env_var_name}' in your shell or CI environment.",
                )

            # Write private key to ephemeral 0600 temp file
            with tempfile.NamedTemporaryFile(mode="w", delete=False, prefix="cortex_ssh_") as f:
                key_content = raw_key.strip() + "\n"
                f.write(key_content)
                temp_key_path = f.name

            # Ensure file is owner-only read/write (0600)
            os.chmod(temp_key_path, stat.S_IRUSR | stat.S_IWUSR)
            temp_files.append(temp_key_path)
            key_path = temp_key_path

        elif not self.auth_config.allow_system_auth:
            raise CortexGitAuthError(
                "No SSH credentials provided and allowSystemAuth is disabled.",
                hint=(
                    "Specify auth.credentialsEnvVar, auth.credentialsPath, "
                    "or set allowSystemAuth to true."
                ),
            )

        if key_path:
            ssh_opts.extend(["-F", "/dev/null", "-i", key_path, "-o", "IdentitiesOnly=yes"])

        # Set GIT_SSH_COMMAND using shlex.join so paths with spaces are safely quoted
        env["GIT_SSH_COMMAND"] = shlex.join(["ssh", *ssh_opts])

    def _setup_https_auth(
        self,
        env: dict[str, str],
        temp_files: list[str],
    ) -> None:
        """Configures HTTPS/HTTP authentication using Git ASKPASS mechanism.

        Args:
            env: Mutable environment dictionary to populate with ASKPASS variables.
            temp_files: Mutable list tracking temporary helper scripts for cleanup.

        Raises:
            CortexGitAuthError: If HTTPS credentials are missing or unreadable.
        """
        token: str | None = None

        if self.auth_config.credentials_path:
            resolved_path = pathlib.Path(self.auth_config.credentials_path).expanduser().resolve()
            if not resolved_path.exists():
                raise CortexGitAuthError(
                    f"Configured credentials file does not exist: {resolved_path}",
                    hint="Check the 'auth.credentialsPath' setting in config.yaml.",
                )
            try:
                token = resolved_path.read_text(encoding="utf-8").strip()
            except OSError as e:
                raise CortexGitAuthError(
                    f"Failed to read credentials file {resolved_path}: {e}",
                    hint="Verify file permissions and accessibility.",
                ) from e
            if not token:
                raise CortexGitAuthError(
                    f"Configured credentials file is empty: {resolved_path}",
                    hint=(
                        "Ensure the file specified in 'auth.credentialsPath' "
                        "contains a valid credential."
                    ),
                )

        elif self.auth_config.credentials_env_var:
            env_var_name = self.auth_config.credentials_env_var
            raw_token = os.environ.get(env_var_name)
            if not raw_token or not raw_token.strip():
                raise CortexGitAuthError(
                    f"HTTPS credentials environment variable '{env_var_name}' is not set or empty.",
                    hint=f"Export '{env_var_name}' in your shell or CI environment.",
                )
            token = raw_token.strip()

        elif not self.auth_config.allow_system_auth:
            raise CortexGitAuthError(
                "No HTTPS credentials provided and allowSystemAuth is disabled.",
                hint=(
                    "Specify auth.credentialsEnvVar, auth.credentialsPath, "
                    "or set allowSystemAuth to true."
                ),
            )

        if token:
            if ":" in token:
                username, password = token.split(":", 1)
            else:
                # "x-access-token" is the standard OAuth2/PAT pseudo-username expected by
                # modern Git HTTP servers (GitHub, GitLab, Cloud Source Repositories, etc.).
                username = "x-access-token"
                password = token

            # Create an ephemeral ASKPASS script that inspects Git's prompt ($1)
            # and prints either username or token without exposing them in process arguments
            with tempfile.NamedTemporaryFile(mode="w", delete=False, prefix="cortex_askpass_") as f:
                f.write("#!/bin/sh\n")
                f.write('case "$1" in\n')
                f.write('  *Username*) echo "$CORTEX_GIT_USERNAME" ;;\n')
                f.write('  *) echo "$CORTEX_GIT_TOKEN" ;;\n')
                f.write("esac\n")
                askpass_path = f.name

            # Set execution permissions (0700)
            os.chmod(askpass_path, stat.S_IRUSR | stat.S_IWUSR | stat.S_IXUSR)
            temp_files.append(askpass_path)

            env["GIT_ASKPASS"] = askpass_path
            env["CORTEX_GIT_USERNAME"] = username
            env["CORTEX_GIT_TOKEN"] = password
            # Git also uses GIT_CONFIG_PARAMETERS for non-interactive user override
            env["GIT_CONFIG_COUNT"] = "1"
            env["GIT_CONFIG_KEY_0"] = "credential.helper"
            env["GIT_CONFIG_VALUE_0"] = ""  # Clear helper to force ASKPASS

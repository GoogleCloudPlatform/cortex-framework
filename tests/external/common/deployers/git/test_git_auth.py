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

import os
import stat

import pytest

from common.deployers.git.services.auth import GitAuthManager
from common.deployers.git.utils.url_parser import GitUrlParser
from common.errors import CortexGitAuthError
from common.schemas.config_schema import GitAuthConfig


def test_ssh_auth_with_env_var(monkeypatch):
    dummy_key = "-----BEGIN RSA PRIVATE KEY-----\nMIIE...\n-----END RSA PRIVATE KEY-----"
    monkeypatch.setenv("MY_SSH_KEY", dummy_key)
    auth_config = GitAuthConfig(credentialsEnvVar="MY_SSH_KEY", strictHostKeyChecking=False)
    manager = GitAuthManager(auth_config)
    parsed_url = GitUrlParser.parse("git@github.com:org/repo.git")

    key_file_path = None
    with manager.prepare_auth_context(parsed_url) as env:
        assert "GIT_SSH_COMMAND" in env
        assert "StrictHostKeyChecking=no" in env["GIT_SSH_COMMAND"]
        assert "-i " in env["GIT_SSH_COMMAND"]

        # Extract path to key file
        parts = env["GIT_SSH_COMMAND"].split()
        i_idx = parts.index("-i")
        key_file_path = parts[i_idx + 1]
        assert os.path.exists(key_file_path)

        # Check file permissions are 0600
        file_stat = os.stat(key_file_path)
        permissions = stat.S_IMODE(file_stat.st_mode)
        assert permissions == 0o600

    # Verify temp key file was cleaned up
    assert not os.path.exists(key_file_path)


def test_ssh_auth_with_path(tmp_path):
    key_file = tmp_path / "id_deploy"
    key_file.write_text("fake_ssh_key")
    auth_config = GitAuthConfig(credentialsPath=str(key_file))
    manager = GitAuthManager(auth_config)
    parsed_url = GitUrlParser.parse("git@github.com:org/repo.git")

    with manager.prepare_auth_context(parsed_url) as env:
        assert str(key_file) in env["GIT_SSH_COMMAND"]
        assert "-o IdentitiesOnly=yes" in env["GIT_SSH_COMMAND"]


def test_ssh_auth_quotes_paths_with_spaces(tmp_path):
    import shlex

    dir_with_spaces = tmp_path / "my ssh keys"
    dir_with_spaces.mkdir()
    key_file = dir_with_spaces / "id deploy key"
    key_file.write_text("fake_ssh_key")
    known_hosts = dir_with_spaces / "known hosts"
    known_hosts.write_text("github.com ssh-ed25519 AAAA...")

    auth_config = GitAuthConfig(
        credentialsPath=str(key_file),
        sshKnownHostsPath=str(known_hosts),
    )
    manager = GitAuthManager(auth_config)
    parsed_url = GitUrlParser.parse("git@github.com:org/repo.git")

    with manager.prepare_auth_context(parsed_url) as env:
        tokens = shlex.split(env["GIT_SSH_COMMAND"])
        assert tokens[0] == "ssh"
        i_idx = tokens.index("-i")
        assert tokens[i_idx + 1] == str(key_file)
        assert f"UserKnownHostsFile={known_hosts}" in tokens


def test_ssh_auth_missing_env_var_raises(monkeypatch):
    monkeypatch.delenv("MISSING_KEY", raising=False)
    auth_config = GitAuthConfig(credentialsEnvVar="MISSING_KEY")
    manager = GitAuthManager(auth_config)
    parsed_url = GitUrlParser.parse("git@github.com:org/repo.git")

    with (
        pytest.raises(CortexGitAuthError, match="is not set or empty"),
        manager.prepare_auth_context(parsed_url),
    ):
        pass


def test_ssh_auth_missing_path_raises(tmp_path):
    non_existent = tmp_path / "does_not_exist"
    auth_config = GitAuthConfig(credentialsPath=str(non_existent))
    manager = GitAuthManager(auth_config)
    parsed_url = GitUrlParser.parse("git@github.com:org/repo.git")

    with (
        pytest.raises(CortexGitAuthError, match="SSH key file does not exist"),
        manager.prepare_auth_context(parsed_url),
    ):
        pass


def test_https_auth_with_env_var(monkeypatch):
    monkeypatch.setenv("MY_PAT", "ghp_secrettoken123")
    auth_config = GitAuthConfig(credentialsEnvVar="MY_PAT")
    manager = GitAuthManager(auth_config)
    parsed_url = GitUrlParser.parse("https://github.com/org/repo.git")

    askpass_path = None
    with manager.prepare_auth_context(parsed_url) as env:
        assert env["CORTEX_GIT_TOKEN"] == "ghp_secrettoken123"
        assert "GIT_ASKPASS" in env
        askpass_path = env["GIT_ASKPASS"]
        assert os.path.exists(askpass_path)

    # Verify askpass script was cleaned up
    assert not os.path.exists(askpass_path)


def test_https_auth_with_path(tmp_path):
    token_file = tmp_path / "token.txt"
    token_file.write_text("token_from_file_xyz")
    auth_config = GitAuthConfig(credentialsPath=str(token_file))
    manager = GitAuthManager(auth_config)
    parsed_url = GitUrlParser.parse("https://github.com/org/repo.git")

    with manager.prepare_auth_context(parsed_url) as env:
        assert env["CORTEX_GIT_TOKEN"] == "token_from_file_xyz"


def test_file_protocol_no_auth():
    auth_config = GitAuthConfig()
    manager = GitAuthManager(auth_config)
    parsed_url = GitUrlParser.parse("/path/to/bare.git")

    with manager.prepare_auth_context(parsed_url) as env:
        assert env["GIT_TERMINAL_PROMPT"] == "0"


def test_https_auth_empty_credentials_file_raises(tmp_path):
    empty_file = tmp_path / "empty_token.txt"
    empty_file.write_text("   \n")
    auth_config = GitAuthConfig(credentialsPath=str(empty_file), allowSystemAuth=False)
    manager = GitAuthManager(auth_config)
    parsed_url = GitUrlParser.parse("https://github.com/org/repo.git")

    with (
        pytest.raises(CortexGitAuthError, match="Configured credentials file is empty"),
        manager.prepare_auth_context(parsed_url),
    ):
        pass


def test_ssh_auth_empty_credentials_file_raises(tmp_path):
    empty_key = tmp_path / "empty_id_ed25519"
    empty_key.write_text("  \n")
    auth_config = GitAuthConfig(credentialsPath=str(empty_key), allowSystemAuth=False)
    manager = GitAuthManager(auth_config)
    parsed_url = GitUrlParser.parse("git@github.com:org/repo.git")

    with (
        pytest.raises(CortexGitAuthError, match="Configured SSH key file is empty"),
        manager.prepare_auth_context(parsed_url),
    ):
        pass

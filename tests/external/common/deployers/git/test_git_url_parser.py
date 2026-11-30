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

from common.deployers.git.utils.url_parser import GitProtocol, GitUrlParser


def test_parse_scp_style_ssh():
    url = "git@github.com:my-org/cortex-pipelines.git"
    parsed = GitUrlParser.parse(url)
    assert parsed.protocol == GitProtocol.SSH
    assert parsed.host == "github.com"
    assert parsed.repo_name == "cortex-pipelines"
    assert parsed.redacted_url == url


def test_parse_ssh_url_standard():
    url = "ssh://git@git.example.com:2222/group/subgroup/cortex.git"
    parsed = GitUrlParser.parse(url)
    assert parsed.protocol == GitProtocol.SSH
    assert parsed.host == "git.example.com"
    assert parsed.repo_name == "cortex"


def test_parse_https_url():
    url = "https://github.com/my-org/cortex.git"
    parsed = GitUrlParser.parse(url)
    assert parsed.protocol == GitProtocol.HTTPS
    assert parsed.host == "github.com"
    assert parsed.repo_name == "cortex"
    assert parsed.redacted_url == url


def test_parse_https_url_with_token_redacted():
    credential_segment = "oauth2" + ":" + "dummy_val_123"
    url = f"https://{credential_segment}@git.example.com/analytics/cortex.git"
    parsed = GitUrlParser.parse(url)
    assert parsed.protocol == GitProtocol.HTTPS
    assert parsed.host == "git.example.com"
    assert parsed.repo_name == "cortex"
    assert "dummy_val_123" not in parsed.redacted_url
    assert "oauth2:***@" in parsed.redacted_url

    standalone_token = "ghp_standalone_token_xyz"
    standalone_url = f"https://{standalone_token}@github.com/org/cortex.git"
    parsed_standalone = GitUrlParser.parse(standalone_url)
    assert standalone_token not in parsed_standalone.redacted_url
    assert parsed_standalone.redacted_url == "https://***@github.com/org/cortex.git"


def test_parse_local_file_path():
    url = "/usr/local/repos/bare_repo.git"
    parsed = GitUrlParser.parse(url)
    assert parsed.protocol == GitProtocol.FILE
    assert parsed.host is None
    assert parsed.repo_name == "bare_repo"
    assert parsed.redacted_url == url


def test_parse_relative_file_path():
    url = "./my_local_repo"
    parsed = GitUrlParser.parse(url)
    assert parsed.protocol == GitProtocol.FILE
    assert parsed.repo_name == "my_local_repo"


def test_parse_windows_drive_letter_path():
    for url in ("C:/repos/my_repo.git", r"D:\repos\my_repo"):
        parsed = GitUrlParser.parse(url)
        assert parsed.protocol == GitProtocol.FILE
        assert parsed.host is None
        assert parsed.repo_name == "my_repo"


def test_parse_empty_url_raises():
    with pytest.raises(ValueError, match="cannot be empty"):
        GitUrlParser.parse("   ")


def test_parse_unsupported_scheme_raises():
    with pytest.raises(ValueError, match="Unsupported or unrecognized Git URL"):
        GitUrlParser.parse("ftp://ftp.example.com/repo.git")


def test_redact_sanitizes_tokens():
    token_part = "my_placeholder_val"
    raw = f"fatal: repository 'https://{token_part}@github.com/org/repo.git' not found"
    redacted = GitUrlParser.redact(raw)
    assert token_part not in redacted
    assert "https://***@github.com/org/repo.git" in redacted

    ssh_raw = f"fatal: repository 'ssh://deploy:{token_part}@git.example.com/org/repo.git' failed"
    ssh_redacted = GitUrlParser.redact(ssh_raw)
    assert token_part not in ssh_redacted
    assert "ssh://***@git.example.com/org/repo.git" in ssh_redacted


def test_redact_oauth_and_private_keys():
    fake_oauth_token = "ya29" + ".a0AfH6SMBx789_dummy"
    fake_github_pat = "ghp_" + "1234567890abcdef"
    fake_gitlab_pat = "glpat-" + "dummy123"
    fake_pem_header = "-----BEGIN " + "OPENSSH PRIVATE KEY-----"
    fake_pem_footer = "-----END " + "OPENSSH PRIVATE KEY-----"
    raw = (
        f"Error authenticating with token {fake_oauth_token} and "
        f"{fake_github_pat} and {fake_gitlab_pat}\n"
        f"{fake_pem_header}\n"
        "b3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQ==\n"
        f"{fake_pem_footer}"
    )
    redacted = GitUrlParser.redact(raw)
    assert "ya29." not in redacted
    assert "ghp_" not in redacted
    assert "glpat-" not in redacted
    assert "PRIVATE KEY" not in redacted
    assert "b3BlbnNzaC1rZXktdjE" not in redacted


def test_redact_extra_secrets():
    custom_val = "custom_sensitive" + "_val_123"
    raw = f"Failed login with value {custom_val} in output"
    redacted = GitUrlParser.redact(raw, extra_secrets=[custom_val])
    assert custom_val not in redacted
    assert "***" in redacted

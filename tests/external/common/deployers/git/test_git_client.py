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

import logging
import stat
import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from common.deployers.git.services.client import GitClient
from common.errors import CortexGitAuthError, CortexGitDeployError, CortexGitRemoteError


def test_is_git_installed():
    client = GitClient()
    assert client.is_git_installed() is True


def test_get_git_version():
    client = GitClient()
    version = client.get_git_version()
    assert version is not None
    major, minor, _ = version
    assert major >= 2


def test_run_masks_credentials_in_logs_and_errors(caplog: pytest.LogCaptureFixture):
    client = GitClient()
    dummy_cred = "dummy_cred_123"
    token_secret = "ghp_super_secret_token_999"
    test_url = f"https://{dummy_cred}@github.com/repo.git"
    mock_res = MagicMock(
        returncode=128,
        stderr=f"fatal: {test_url} not found (token={token_secret})",
        stdout="",
    )
    with (
        caplog.at_level(logging.DEBUG, logger="common.deployers.git.services.client"),
        patch("subprocess.run", return_value=mock_res),
    ):
        with pytest.raises(CortexGitRemoteError) as exc_info:
            client._run(["clone", test_url], env={"CORTEX_GIT_TOKEN": token_secret})
        assert dummy_cred not in str(exc_info.value)
        assert token_secret not in str(exc_info.value)
        assert "https://***@github.com/repo.git" in str(exc_info.value)
        assert dummy_cred not in caplog.text
        assert token_secret not in caplog.text


@pytest.mark.parametrize(
    "stderr",
    [
        "fatal: Authentication failed for 'https://github.com/repo.git'",
        "fatal: could not read Username for 'https://github.com': terminal prompts disabled",
        "error: The requested URL returned error: 401 while accessing https://github.com/repo.git",
        (
            "remote: Write access to repository not granted.\n"
            "fatal: unable to access 'https://github.com/org/repo.git/': "
            "The requested URL returned error: 403"
        ),
        "git@github.com: Permission denied (publickey).",
        "git@github.com: Permission denied (keyboard-interactive).",
        "remote: Permission to org/repo.git denied to deploy-bot.",
    ],
)
def test_run_auth_error_translation(stderr: str):
    client = GitClient()
    mock_res = MagicMock(returncode=128, stderr=stderr, stdout="")
    with patch("subprocess.run", return_value=mock_res), pytest.raises(CortexGitAuthError):
        client._run(["push", "origin", "main"])


@pytest.mark.parametrize(
    "stderr",
    [
        "fatal: could not create work tree dir '/readonly/repo': Permission denied",
        "fatal: could not create leading directories of '/readonly/parent/repo': Permission denied",
    ],
)
def test_run_local_fs_permission_denied_during_clone_not_misclassified_as_auth_error(stderr: str):
    client = GitClient()
    mock_res = MagicMock(
        returncode=128,
        stderr=stderr,
        stdout="",
    )
    with patch("subprocess.run", return_value=mock_res):
        with pytest.raises(CortexGitDeployError) as exc_info:
            client._run(["clone", "--", "https://github.com/org/repo.git", "/readonly/repo"])
        assert not isinstance(exc_info.value, CortexGitAuthError)
        assert not isinstance(exc_info.value, CortexGitRemoteError)


def test_run_local_command_auth_text_does_not_raise_auth_error():
    client = GitClient()
    mock_res = MagicMock(
        returncode=1,
        stderr="error: gpg failed to sign the data: authentication failed",
        stdout="",
    )
    with patch("subprocess.run", return_value=mock_res):
        with pytest.raises(CortexGitDeployError) as exc_info:
            client._run(["commit", "-m", "test"])
        assert not isinstance(exc_info.value, CortexGitAuthError)


def test_push_porcelain_fetch_first_raises_non_fast_forward(tmp_path: Path):
    client = GitClient()
    mock_res = MagicMock(
        returncode=1,
        stdout=("To origin\n!\trefs/heads/main:refs/heads/main\t[rejected] (fetch first)\nDone\n"),
        stderr=(
            "error: failed to push some refs to 'origin'\n"
            "hint: Updates were rejected because the remote contains work"
        ),
    )
    with (
        patch("subprocess.run", return_value=mock_res),
        pytest.raises(CortexGitRemoteError, match="non-fast-forward") as exc_info,
    ):
        client.push(tmp_path, remote="origin", branch="main")
    assert exc_info.value.hint is not None
    assert "diverged" in exc_info.value.hint


def test_push_porcelain_non_fast_forward_raises_diverged(tmp_path: Path):
    client = GitClient()
    mock_res = MagicMock(
        returncode=1,
        stdout=(
            "To github.com:org/repo.git\n"
            "!\trefs/heads/main:refs/heads/main\t[rejected] (non-fast-forward)\n"
            "Done\n"
        ),
        stderr="error: failed to push some refs to 'github.com:org/repo.git'",
    )
    with (
        patch("subprocess.run", return_value=mock_res),
        pytest.raises(CortexGitRemoteError, match="non-fast-forward") as exc_info,
    ):
        client.push(tmp_path, remote="origin", branch="main")
    assert exc_info.value.hint is not None
    assert "diverged" in exc_info.value.hint


def test_push_porcelain_gh013_ruleset_rejection_not_labeled_non_fast_forward(tmp_path: Path):
    client = GitClient()
    mock_res = MagicMock(
        returncode=1,
        stdout=(
            "To github.enterprise.com:org/repo.git\n"
            "!\trefs/heads/main:refs/heads/main\t"
            "[remote rejected] (push declined due to repository rule violations)\n"
            "Done\n"
        ),
        stderr=(
            "remote: error: GH013: Repository rule violations found for refs/heads/main.\n"
            "remote: - Commits must have verified signatures.\n"
            "error: failed to push some refs to 'github.enterprise.com:org/repo.git'"
        ),
    )
    with (
        patch("subprocess.run", return_value=mock_res),
        pytest.raises(CortexGitRemoteError) as exc_info,
    ):
        client.push(tmp_path, remote="origin", branch="main")

    err = exc_info.value
    assert err.message.startswith("Remote branch push rejected:")
    assert "non-fast-forward" not in err.message.lower()
    assert "GH013" in err.message
    assert "Commits must have verified signatures" in err.message
    assert err.hint is not None
    assert "diverged" not in err.hint.lower()
    assert "rulesets" in err.hint.lower()


def test_push_porcelain_hook_rejection_with_not_found_not_misclassified_as_missing_repo(
    tmp_path: Path,
):
    client = GitClient()
    mock_res = MagicMock(
        returncode=1,
        stdout=(
            "To git.example.com:org/repo.git\n"
            "!\trefs/heads/main:refs/heads/main\t[remote rejected] (pre-receive hook declined)\n"
            "Done\n"
        ),
        stderr=(
            "remote: Author email not found in corporate directory.\n"
            "error: failed to push some refs to 'git.example.com:org/repo.git'"
        ),
    )
    with (
        patch("subprocess.run", return_value=mock_res),
        pytest.raises(CortexGitRemoteError) as exc_info,
    ):
        client.push(tmp_path, remote="origin", branch="main")

    err = exc_info.value
    assert err.message.startswith("Remote branch push rejected:")
    assert "non-fast-forward" not in err.message.lower()
    assert "Remote repository error" not in err.message


def test_push_with_rejected_in_repo_url_not_misclassified_as_push_rejection(tmp_path: Path):
    client = GitClient()
    mock_res = MagicMock(
        returncode=128,
        stderr="fatal: repository 'https://github.com/org/rejected.git/' not found",
        stdout="",
    )
    with (
        patch("subprocess.run", return_value=mock_res),
        pytest.raises(CortexGitRemoteError) as exc_info,
    ):
        client.push(tmp_path, remote="origin", branch="main")

    assert exc_info.value.message.startswith("Remote repository error:")


def test_push_real_git_distinguishes_non_fast_forward_and_remote_hook_rejection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """End-to-end verification of `git push --porcelain` against real local Git repos."""
    _isolate_git_identity_env(monkeypatch, tmp_path)
    client = GitClient()

    bare = tmp_path / "remote.git"
    w1 = tmp_path / "w1"
    w2 = tmp_path / "w2"
    client.init(bare, initial_branch="main", bare=True)

    # Seed initial commit from w1
    client.clone(str(bare), w1, depth=None)
    client.checkout(w1, "main", create=True)
    (w1 / "a.txt").write_text("v1")
    client.add(w1)
    client.commit(w1, message="c1", author_email="dev@example.com")
    client.push(w1, remote="origin", branch="main")

    # Clone w2, advance w1, then attempt diverged push from w2 -> true non-fast-forward
    client.clone(str(bare), w2, branch="main", depth=None)
    (w1 / "a.txt").write_text("v2")
    client.add(w1)
    client.commit(w1, message="c2", author_email="dev@example.com")
    client.push(w1, remote="origin", branch="main")

    (w2 / "b.txt").write_text("diverged")
    client.add(w2)
    client.commit(w2, message="c3", author_email="dev@example.com")
    with pytest.raises(CortexGitRemoteError, match="non-fast-forward") as nff_exc:
        client.push(w2, remote="origin", branch="main")
    assert nff_exc.value.hint is not None
    assert "diverged" in nff_exc.value.hint

    # Install a pre-receive hook simulating GH013 ruleset rejection on a fast-forward push
    hook = bare / "hooks" / "pre-receive"
    hook.write_text(
        '#!/bin/sh\necho "error: GH013: Commits must have verified signatures." >&2\nexit 1\n'
    )
    hook.chmod(hook.stat().st_mode | stat.S_IXUSR)

    (w1 / "a.txt").write_text("v3")
    client.add(w1)
    client.commit(w1, message="c4", author_email="dev@example.com")
    with pytest.raises(CortexGitRemoteError) as hook_exc:
        client.push(w1, remote="origin", branch="main")
    assert hook_exc.value.message.startswith("Remote branch push rejected:")
    assert "non-fast-forward" not in hook_exc.value.message.lower()
    assert "GH013" in hook_exc.value.message
    assert hook_exc.value.hint is not None
    assert "diverged" not in hook_exc.value.hint.lower()


def test_run_clone_with_rejected_in_url_not_classified_as_push_rejection():
    client = GitClient()
    mock_res = MagicMock(
        returncode=128,
        stderr="fatal: repository 'https://github.com/org/rejected.git/' not found",
        stdout="",
    )
    with (
        patch("subprocess.run", return_value=mock_res),
        pytest.raises(CortexGitRemoteError) as exc_info,
    ):
        client._run(["clone", "--", "https://github.com/org/rejected.git", "/tmp/repo"])

    assert exc_info.value.message.startswith("Remote repository error:")


def test_run_remote_timeout_raises_git_remote_error():
    client = GitClient()
    with (
        patch(
            "subprocess.run",
            side_effect=subprocess.TimeoutExpired(cmd=["git", "fetch"], timeout=5),
        ),
        pytest.raises(CortexGitRemoteError, match="timed out after 5 seconds"),
    ):
        client._run(["fetch"], timeout=5)


def test_run_local_timeout_raises_git_deploy_error():
    client = GitClient()
    with patch(
        "subprocess.run",
        side_effect=subprocess.TimeoutExpired(cmd=["git", "commit"], timeout=5),
    ):
        with pytest.raises(CortexGitDeployError, match="timed out after 5 seconds") as exc_info:
            client._run(["commit", "-m", "signed"], timeout=5)
        assert not isinstance(exc_info.value, CortexGitRemoteError)
        assert exc_info.value.hint is not None
        assert "signing" in exc_info.value.hint.lower()


def test_run_local_command_does_not_raise_remote_error():
    client = GitClient()
    mock_res = MagicMock(
        returncode=128,
        stderr="fatal: Needed a single revision (HEAD does not exist)",
        stdout="",
    )
    with patch("subprocess.run", return_value=mock_res):
        with pytest.raises(CortexGitDeployError) as exc_info:
            client._run(["rev-parse", "HEAD"])
        assert not isinstance(exc_info.value, CortexGitRemoteError)


def test_wrapper_methods_insert_end_of_options_separator(tmp_path: Path):
    client = GitClient()
    mock_res = MagicMock(returncode=0, stdout="", stderr="")
    with patch("subprocess.run", return_value=mock_res) as mock_run:
        client.ls_remote("https://example.com/repo.git")
        assert mock_run.call_args.args[0] == [
            "git",
            "ls-remote",
            "--heads",
            "--",
            "https://example.com/repo.git",
        ]

        client.clone("https://example.com/repo.git", tmp_path / "dest", branch="main", depth=1)
        assert mock_run.call_args.args[0] == [
            "git",
            "clone",
            "--depth",
            "1",
            "--branch",
            "main",
            "--",
            "https://example.com/repo.git",
            str(tmp_path / "dest"),
        ]

        client.add(tmp_path, path_specs=["-weird-file.txt"])
        assert mock_run.call_args.args[0] == ["git", "add", "-A", "--", "-weird-file.txt"]

        client.push(tmp_path, remote="origin", branch="main", set_upstream=True)
        assert mock_run.call_args.args[0] == [
            "git",
            "push",
            "--porcelain",
            "-u",
            "--",
            "origin",
            "main",
        ]


def _isolate_git_identity_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, gitconfig_content: str = ""
) -> Path:
    """Isolates Git identity resolution from host config and environment variables."""
    fake_home = tmp_path / "fake_home"
    fake_home.mkdir(exist_ok=True)
    global_gitconfig = fake_home / ".gitconfig"
    global_gitconfig.write_text(gitconfig_content)

    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(fake_home / ".config"))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(global_gitconfig))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for var in (
        "GIT_AUTHOR_NAME",
        "GIT_AUTHOR_EMAIL",
        "GIT_COMMITTER_NAME",
        "GIT_COMMITTER_EMAIL",
        "EMAIL",
        "GIT_CONFIG_PARAMETERS",
        "GIT_CONFIG_COUNT",
    ):
        monkeypatch.delenv(var, raising=False)
    return global_gitconfig


def _read_head_identities(repo_path: Path) -> tuple[str, str]:
    """Returns (author_ident, committer_ident) for HEAD in 'Name <email>' format."""
    res = subprocess.run(
        ["git", "log", "-1", "--format=%an <%ae>%n%cn <%ce>"],
        cwd=repo_path,
        capture_output=True,
        text=True,
        check=True,
    )
    author, committer = res.stdout.strip().splitlines()
    return author, committer


def test_local_git_lifecycle_and_commit_sha(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Verifies init, add, commit, rev_parse, and status_porcelain on local Git repo."""
    _isolate_git_identity_env(monkeypatch, tmp_path)
    client = GitClient()
    repo_path = tmp_path / "test_repo"
    repo_path.mkdir()

    client.init(repo_path, initial_branch="main")

    # Initially empty
    assert client.status_porcelain(repo_path) == []

    # Create a test file
    test_file = repo_path / "hello.txt"
    test_file.write_text("Hello Git Deployer")

    status = client.status_porcelain(repo_path)
    assert len(status) == 1
    assert "?? hello.txt" in status[0]

    client.add(repo_path)
    sha = client.commit(repo_path, message="Initial commit", author_email="dev@example.com")

    # Verify sha is a 40-character hex string
    assert len(sha) == 40
    assert all(c in "0123456789abcdefABCDEF" for c in sha)

    # rev_parse should return the identical SHA
    assert client.rev_parse(repo_path, "HEAD") == sha

    # Status should now be clean
    assert client.status_porcelain(repo_path) == []


def test_commit_fails_when_author_email_unset_everywhere(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _isolate_git_identity_env(monkeypatch, tmp_path, "")

    client = GitClient()
    repo_path = tmp_path / "repo"
    repo_path.mkdir()
    client.init(repo_path, initial_branch="main")
    (repo_path / "file.txt").write_text("content")
    client.add(repo_path)

    with pytest.raises(
        CortexGitDeployError, match="Git commit author email is not configured"
    ) as exc_info:
        client.commit(repo_path, message="Headless CI commit")
    assert exc_info.value.hint is not None
    assert "targetSettings.authorEmail" in exc_info.value.hint


def test_commit_fails_when_only_author_email_env_is_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _isolate_git_identity_env(monkeypatch, tmp_path, "")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "author-only@enterprise.example")

    client = GitClient()
    repo_path = tmp_path / "repo"
    repo_path.mkdir()
    client.init(repo_path, initial_branch="main")
    (repo_path / "file.txt").write_text("content")
    client.add(repo_path)

    with pytest.raises(CortexGitDeployError, match="Git commit author email is not configured"):
        client.commit(repo_path, message="Incomplete env email")


def test_commit_respects_env_author_and_committer_emails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _isolate_git_identity_env(monkeypatch, tmp_path, "")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "dev@enterprise.example")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "dev@enterprise.example")

    client = GitClient()
    repo_path = tmp_path / "repo"
    repo_path.mkdir()
    client.init(repo_path, initial_branch="main")
    (repo_path / "file.txt").write_text("content")
    client.add(repo_path)

    client.commit(repo_path, message="Env identity commit")

    author, committer = _read_head_identities(repo_path)
    expected = f"{GitClient.DEFAULT_AUTHOR_NAME} <dev@enterprise.example>"
    assert author == expected
    assert committer == expected


def test_commit_respects_configured_git_identity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _isolate_git_identity_env(
        monkeypatch,
        tmp_path,
        "[user]\n\tname = Enterprise Dev\n\temail = dev@enterprise.example\n",
    )

    client = GitClient()
    repo_path = tmp_path / "repo"
    repo_path.mkdir()
    client.init(repo_path, initial_branch="main")
    (repo_path / "file.txt").write_text("content")
    client.add(repo_path)

    client.commit(repo_path, message="Signed enterprise commit")

    author, committer = _read_head_identities(repo_path)
    assert author == "Enterprise Dev <dev@enterprise.example>"
    assert committer == "Enterprise Dev <dev@enterprise.example>"


def test_commit_fills_default_name_when_only_email_configured(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _isolate_git_identity_env(monkeypatch, tmp_path, "[user]\n\temail = dev@enterprise.example\n")

    client = GitClient()
    repo_path = tmp_path / "repo"
    repo_path.mkdir()
    client.init(repo_path, initial_branch="main")
    (repo_path / "file.txt").write_text("content")
    client.add(repo_path)

    client.commit(repo_path, message="Partial identity config")

    author, committer = _read_head_identities(repo_path)
    expected = f"{GitClient.DEFAULT_AUTHOR_NAME} <dev@enterprise.example>"
    assert author == expected
    assert committer == expected


def test_commit_explicit_author_overrides_git_config_and_env_vars(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _isolate_git_identity_env(
        monkeypatch,
        tmp_path,
        "[user]\n\tname = Enterprise Dev\n\temail = dev@enterprise.example\n",
    )
    monkeypatch.setenv("GIT_AUTHOR_NAME", "Env Name")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "Env Name")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "env@enterprise.example")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "env@enterprise.example")

    client = GitClient()
    repo_path = tmp_path / "repo"
    repo_path.mkdir()
    client.init(repo_path, initial_branch="main")
    (repo_path / "file.txt").write_text("content")
    client.add(repo_path)

    client.commit(
        repo_path,
        message="Explicit override",
        author_name="  Release Bot  ",
        author_email="  bot@enterprise.example  ",
    )

    author, committer = _read_head_identities(repo_path)
    assert author == "Release Bot <bot@enterprise.example>"
    assert committer == "Release Bot <bot@enterprise.example>"


def test_commit_whitespace_only_override_falls_back_to_git_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _isolate_git_identity_env(
        monkeypatch,
        tmp_path,
        "[user]\n\tname = Enterprise Dev\n\temail = dev@enterprise.example\n",
    )

    client = GitClient()
    repo_path = tmp_path / "repo"
    repo_path.mkdir()
    client.init(repo_path, initial_branch="main")
    (repo_path / "file.txt").write_text("content")
    client.add(repo_path)

    client.commit(
        repo_path,
        message="Blank explicit override",
        author_name="   ",
        author_email="   ",
    )

    author, committer = _read_head_identities(repo_path)
    assert author == "Enterprise Dev <dev@enterprise.example>"
    assert committer == "Enterprise Dev <dev@enterprise.example>"


def test_run_clears_lc_all_and_language_while_preserving_lc_ctype(
    monkeypatch: pytest.MonkeyPatch,
):
    client = GitClient()
    mock_res = MagicMock(returncode=0, stdout="", stderr="")

    monkeypatch.setenv("LC_ALL", "de_DE.UTF-8")
    monkeypatch.setenv("LANGUAGE", "de:en")
    monkeypatch.delenv("LC_CTYPE", raising=False)
    with patch("subprocess.run", return_value=mock_res) as mock_run:
        client._run(["status"], is_remote=False)
    passed_env = mock_run.call_args.kwargs["env"]
    assert "LC_ALL" not in passed_env
    assert "LANGUAGE" not in passed_env
    assert passed_env["LC_MESSAGES"] == "C"
    assert passed_env["LC_CTYPE"] == "de_DE.UTF-8"

    # Existing LC_CTYPE must not be overwritten by LC_ALL
    monkeypatch.setenv("LC_CTYPE", "C.UTF-8")
    with patch("subprocess.run", return_value=mock_res) as mock_run:
        client._run(["status"], is_remote=False)
    passed_env = mock_run.call_args.kwargs["env"]
    assert "LC_ALL" not in passed_env
    assert "LANGUAGE" not in passed_env
    assert passed_env["LC_MESSAGES"] == "C"
    assert passed_env["LC_CTYPE"] == "C.UTF-8"


def test_get_config_raises_on_malformed_gitconfig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _isolate_git_identity_env(monkeypatch, tmp_path, "[user\n\tbroken syntax\n")
    client = GitClient()
    with pytest.raises(CortexGitDeployError, match="bad config"):
        client.get_config("user.email")


def test_commit_strips_blank_name_env_vars_so_default_name_applies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _isolate_git_identity_env(monkeypatch, tmp_path, "[user]\n\temail = dev@enterprise.example\n")
    monkeypatch.setenv("GIT_AUTHOR_NAME", "")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "   ")

    client = GitClient()
    repo_path = tmp_path / "repo"
    repo_path.mkdir()
    client.init(repo_path, initial_branch="main")
    (repo_path / "file.txt").write_text("content")
    client.add(repo_path)

    client.commit(repo_path, message="Commit with blank name env vars")

    author, committer = _read_head_identities(repo_path)
    expected = f"{GitClient.DEFAULT_AUTHOR_NAME} <dev@enterprise.example>"
    assert author == expected
    assert committer == expected


def test_commit_strips_blank_email_env_vars_so_git_config_applies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _isolate_git_identity_env(
        monkeypatch,
        tmp_path,
        "[user]\n\tname = Enterprise Dev\n\temail = dev@enterprise.example\n",
    )
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "   ")

    client = GitClient()
    repo_path = tmp_path / "repo"
    repo_path.mkdir()
    client.init(repo_path, initial_branch="main")
    (repo_path / "file.txt").write_text("content")
    client.add(repo_path)

    client.commit(repo_path, message="Commit with blank email env vars")

    author, committer = _read_head_identities(repo_path)
    assert author == "Enterprise Dev <dev@enterprise.example>"
    assert committer == "Enterprise Dev <dev@enterprise.example>"

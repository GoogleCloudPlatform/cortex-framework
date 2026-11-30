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

"""Unit tests for DataformProvider."""

import base64
from unittest.mock import MagicMock, call, create_autospec, patch

import pytest
from google.api_core import exceptions
from google.cloud import dataform_v1beta1

from common.clients.dataform import DEFAULT_RPC_TIMEOUT_SECONDS, DataformClient


@pytest.fixture
def mock_client():
    """Fixture to provide a mocked DataformClient."""
    return create_autospec(dataform_v1beta1.DataformClient, instance=True)


@pytest.fixture
def provider(mock_client):
    """Fixture to provide a DataformProvider instance with a mocked client."""
    return DataformClient(client=mock_client)


# Test Data
PROJECT = "test-project"
REGION = "us-central1"
REPO = "test-repo"
WORKSPACE = "test-workspace"
REPO_NAME = f"projects/{PROJECT}/locations/{REGION}/repositories/{REPO}"
WORKSPACE_NAME = f"{REPO_NAME}/workspaces/{WORKSPACE}"


@pytest.mark.parametrize(
    "mock_return, expected_result, side_effect",
    [
        (
            dataform_v1beta1.Repository(name=REPO_NAME),
            dataform_v1beta1.Repository(name=REPO_NAME),
            None,
        ),
        (None, None, exceptions.NotFound("Not found")),
    ],
    ids=["found", "not_found"],
)
def test_get_repository(provider, mock_client, mock_return, expected_result, side_effect):
    if side_effect:
        mock_client.get_repository.side_effect = side_effect
    else:
        mock_client.get_repository.return_value = mock_return

    result = provider.get_repository(REPO_NAME)
    assert result == expected_result
    mock_client.get_repository.assert_called_once_with(
        name=REPO_NAME, timeout=DEFAULT_RPC_TIMEOUT_SECONDS
    )


@pytest.mark.parametrize(
    "get_repo_return, expected",
    [
        (MagicMock(spec=dataform_v1beta1.Repository), True),
        (None, False),
    ],
    ids=["exists", "not_exists"],
)
def test_has_repository(provider, mock_client, get_repo_return, expected):
    mock_client.repository_path.return_value = REPO_NAME
    with patch.object(provider, "get_repository", return_value=get_repo_return) as mock_get_repo:
        assert provider.has_repository(project=PROJECT, region=REGION, repo=REPO) is expected
        mock_client.repository_path.assert_called_once_with(PROJECT, REGION, REPO)
        mock_get_repo.assert_called_once_with(REPO_NAME)


@pytest.mark.parametrize(
    "side_effect, expected",
    [
        (None, True),
        (Exception("Failed"), False),
    ],
    ids=["success", "fail"],
)
def test_create_repository(provider, mock_client, side_effect, expected):
    if side_effect:
        mock_client.create_repository.side_effect = side_effect
    assert (
        provider.create_repository(
            project=PROJECT, region=REGION, repo=REPO, service_account="sa@test.com"
        )
        is expected
    )
    mock_client.create_repository.assert_called_once()


@pytest.mark.parametrize(
    "mock_return, expected_result, side_effect",
    [
        (
            dataform_v1beta1.Workspace(name=WORKSPACE_NAME),
            dataform_v1beta1.Workspace(name=WORKSPACE_NAME),
            None,
        ),
        (None, None, exceptions.NotFound("Not found")),
    ],
    ids=["found", "not_found"],
)
def test_get_workspace(provider, mock_client, mock_return, expected_result, side_effect):
    if side_effect:
        mock_client.get_workspace.side_effect = side_effect
    else:
        mock_client.get_workspace.return_value = mock_return

    result = provider.get_workspace(WORKSPACE_NAME)
    assert result == expected_result
    mock_client.get_workspace.assert_called_once_with(
        name=WORKSPACE_NAME, timeout=DEFAULT_RPC_TIMEOUT_SECONDS
    )


@pytest.mark.parametrize(
    "get_ws_return, expected",
    [
        (MagicMock(spec=dataform_v1beta1.Workspace), True),
        (None, False),
    ],
    ids=["exists", "not_exists"],
)
def test_has_workspace(provider, mock_client, get_ws_return, expected):
    mock_client.workspace_path.return_value = WORKSPACE_NAME
    with patch.object(provider, "get_workspace", return_value=get_ws_return) as mock_get_ws:
        assert (
            provider.has_workspace(project=PROJECT, region=REGION, repo=REPO, workspace=WORKSPACE)
            is expected
        )
        mock_client.workspace_path.assert_called_once_with(PROJECT, REGION, REPO, WORKSPACE)
        mock_get_ws.assert_called_once_with(WORKSPACE_NAME)


@pytest.mark.parametrize(
    "side_effect, expected",
    [
        (None, True),
        (exceptions.AlreadyExists("Exists"), False),
        (Exception("Failed"), False),
    ],
    ids=["success", "already_exists", "fail"],
)
def test_create_workspace(provider, mock_client, side_effect, expected):
    mock_client.repository_path.return_value = REPO_NAME
    if side_effect:
        mock_client.create_workspace.side_effect = side_effect

    assert (
        provider.create_workspace(project=PROJECT, region=REGION, repo=REPO, workspace=WORKSPACE)
        is expected
    )

    if expected is True:  # Only check request on success
        expected_request = dataform_v1beta1.CreateWorkspaceRequest(
            parent=REPO_NAME,
            workspace_id=WORKSPACE,
        )
        mock_client.create_workspace.assert_called_once_with(
            request=expected_request, timeout=DEFAULT_RPC_TIMEOUT_SECONDS
        )
    else:
        mock_client.create_workspace.assert_called_once()


@pytest.mark.parametrize(
    "side_effect, expected",
    [
        (None, True),
        (Exception("Failed"), False),
    ],
    ids=["success", "fail"],
)
def test_write_file(provider, mock_client, side_effect, expected):
    mock_client.workspace_path.return_value = WORKSPACE_NAME
    b64_content = base64.b64encode(b"test content").decode("utf-8")
    if side_effect:
        mock_client.write_file.side_effect = side_effect

    assert (
        provider.write_file(
            project=PROJECT,
            region=REGION,
            repo=REPO,
            workspace=WORKSPACE,
            rel_path="file.sqlx",
            b64_content=b64_content,
        )
        is expected
    )

    if expected is True:
        expected_request = dataform_v1beta1.WriteFileRequest(
            workspace=WORKSPACE_NAME,
            path="file.sqlx",
            contents=b"test content",
        )
        mock_client.write_file.assert_called_once_with(
            request=expected_request, timeout=DEFAULT_RPC_TIMEOUT_SECONDS
        )
    else:
        mock_client.write_file.assert_called_once()


@pytest.mark.parametrize(
    "side_effect, expected",
    [
        (None, True),
        (Exception("Failed"), False),
    ],
    ids=["success", "fail"],
)
def test_delete_file(provider, mock_client, side_effect, expected):
    mock_client.workspace_path.return_value = WORKSPACE_NAME
    if side_effect:
        mock_client.remove_file.side_effect = side_effect

    assert (
        provider.delete_file(
            project=PROJECT, region=REGION, repo=REPO, workspace=WORKSPACE, filepath="file.sqlx"
        )
        is expected
    )

    if expected is True:
        expected_request = dataform_v1beta1.RemoveFileRequest(
            workspace=WORKSPACE_NAME,
            path="file.sqlx",
        )
        mock_client.remove_file.assert_called_once_with(
            request=expected_request, timeout=DEFAULT_RPC_TIMEOUT_SECONDS
        )
    else:
        mock_client.remove_file.assert_called_once()


@pytest.mark.parametrize(
    "side_effect, expected",
    [
        (None, True),
        (Exception("Failed"), False),
    ],
    ids=["success", "fail"],
)
def test_delete_directory(provider, mock_client, side_effect, expected):
    mock_client.workspace_path.return_value = WORKSPACE_NAME
    if side_effect:
        mock_client.remove_directory.side_effect = side_effect

    assert (
        provider.delete_directory(
            project=PROJECT, region=REGION, repo=REPO, workspace=WORKSPACE, dirpath="models"
        )
        is expected
    )

    if expected is True:
        expected_request = dataform_v1beta1.RemoveDirectoryRequest(
            workspace=WORKSPACE_NAME,
            path="models",
        )
        mock_client.remove_directory.assert_called_once_with(
            request=expected_request, timeout=DEFAULT_RPC_TIMEOUT_SECONDS
        )
    else:
        mock_client.remove_directory.assert_called_once()


@pytest.mark.parametrize(
    "mock_return, expected_result, side_effect",
    [
        (MagicMock(file_contents=b"file content"), b"file content", None),
        (None, None, exceptions.NotFound("Not found")),
        (None, None, Exception("Failed")),
    ],
    ids=["success", "not_found", "fail"],
)
def test_read_file(provider, mock_client, mock_return, expected_result, side_effect):
    mock_client.workspace_path.return_value = WORKSPACE_NAME
    if side_effect:
        mock_client.read_file.side_effect = side_effect
    else:
        mock_client.read_file.return_value = mock_return

    assert (
        provider.read_file(
            project=PROJECT, region=REGION, repo=REPO, workspace=WORKSPACE, rel_path="file.sqlx"
        )
        == expected_result
    )

    if side_effect is None:
        expected_request = dataform_v1beta1.ReadFileRequest(
            workspace=WORKSPACE_NAME,
            path="file.sqlx",
        )
        mock_client.read_file.assert_called_once_with(
            request=expected_request, timeout=DEFAULT_RPC_TIMEOUT_SECONDS
        )
    else:
        mock_client.read_file.assert_called_once()


def test_query_directory_contents_success(provider, mock_client):
    mock_client.workspace_path.return_value = WORKSPACE_NAME
    entry1 = dataform_v1beta1.DirectoryEntry(file="file1.sqlx")
    entry2 = dataform_v1beta1.DirectoryEntry(directory="subdir")
    mock_response = MagicMock()
    mock_response.directory_entries = [entry1, entry2]
    mock_response.next_page_token = ""
    mock_client.query_directory_contents.return_value = mock_response

    result = provider.query_directory_contents(
        project=PROJECT, region=REGION, repo=REPO, workspace=WORKSPACE, current_path=""
    )
    assert result == [entry1, entry2]
    expected_request = dataform_v1beta1.QueryDirectoryContentsRequest(
        workspace=WORKSPACE_NAME,
        path="",
        page_token=None,
    )
    mock_client.query_directory_contents.assert_called_once_with(
        request=expected_request, timeout=DEFAULT_RPC_TIMEOUT_SECONDS
    )


def test_query_directory_contents_pagination(provider, mock_client):
    mock_client.workspace_path.return_value = WORKSPACE_NAME
    entry1 = dataform_v1beta1.DirectoryEntry(file="file1.sqlx")
    entry2 = dataform_v1beta1.DirectoryEntry(file="file2.sqlx")

    mock_response1 = MagicMock()
    mock_response1.directory_entries = [entry1]
    mock_response1.next_page_token = "next_token"

    mock_response2 = MagicMock()
    mock_response2.directory_entries = [entry2]
    mock_response2.next_page_token = ""

    mock_client.query_directory_contents.side_effect = [mock_response1, mock_response2]

    result = provider.query_directory_contents(
        project=PROJECT, region=REGION, repo=REPO, workspace=WORKSPACE, current_path="docs"
    )
    assert result == [entry1, entry2]
    assert mock_client.query_directory_contents.call_count == 2

    expected_request1 = dataform_v1beta1.QueryDirectoryContentsRequest(
        workspace=WORKSPACE_NAME,
        path="docs",
        page_token=None,
    )
    expected_request2 = dataform_v1beta1.QueryDirectoryContentsRequest(
        workspace=WORKSPACE_NAME,
        path="docs",
        page_token="next_token",
    )
    mock_client.query_directory_contents.assert_has_calls(
        [
            call(request=expected_request1, timeout=DEFAULT_RPC_TIMEOUT_SECONDS),
            call(request=expected_request2, timeout=DEFAULT_RPC_TIMEOUT_SECONDS),
        ]
    )


@pytest.mark.parametrize(
    "side_effect, expected_result, raises",
    [
        (exceptions.NotFound("Not found"), [], False),
        (Exception("Failed"), None, True),
    ],
    ids=["not_found", "fail"],
)
def test_query_directory_contents_errors(
    provider, mock_client, side_effect, expected_result, raises
):
    mock_client.workspace_path.return_value = WORKSPACE_NAME
    mock_client.query_directory_contents.side_effect = side_effect

    if raises:
        with pytest.raises(Exception, match="Failed"):
            provider.query_directory_contents(
                project=PROJECT, region=REGION, repo=REPO, workspace=WORKSPACE, current_path=""
            )
    else:
        assert (
            provider.query_directory_contents(
                project=PROJECT, region=REGION, repo=REPO, workspace=WORKSPACE, current_path=""
            )
            == expected_result
        )

    mock_client.query_directory_contents.assert_called_once()


def test_modify_release_config_success(provider, mock_client):
    mock_client.repository_path.return_value = REPO_NAME
    assert (
        provider.modify_release_config(
            project=PROJECT,
            region=REGION,
            repo=REPO,
            release_config_id="test-release",
            git_commitish="main",
        )
        is True
    )
    mock_client.create_release_config.assert_called_once()


def test_modify_release_config_already_exists_updates(provider, mock_client):
    mock_client.repository_path.return_value = REPO_NAME
    mock_client.release_config_path.return_value = f"{REPO_NAME}/releaseConfigs/test-release"
    mock_client.create_release_config.side_effect = exceptions.AlreadyExists("Already exists")

    assert (
        provider.modify_release_config(
            project=PROJECT,
            region=REGION,
            repo=REPO,
            release_config_id="test-release",
            git_commitish="main",
        )
        is True
    )

    mock_client.create_release_config.assert_called_once()
    mock_client.update_release_config.assert_called_once()


def test_modify_release_config_with_schedule_success(provider, mock_client):
    mock_client.repository_path.return_value = REPO_NAME
    assert (
        provider.modify_release_config(
            project=PROJECT,
            region=REGION,
            repo=REPO,
            release_config_id="test-release",
            git_commitish="main",
            cron_schedule="0 2 * * *",
            time_zone="PST",
        )
        is True
    )
    mock_client.create_release_config.assert_called_once()
    call_args = mock_client.create_release_config.call_args
    kwargs = call_args.kwargs
    request = kwargs["request"]
    assert request.release_config.cron_schedule == "0 2 * * *"
    assert request.release_config.time_zone == "PST"


def test_modify_release_config_with_schedule_already_exists_updates(provider, mock_client):
    mock_client.repository_path.return_value = REPO_NAME
    mock_client.release_config_path.return_value = f"{REPO_NAME}/releaseConfigs/test-release"
    mock_client.create_release_config.side_effect = exceptions.AlreadyExists("Already exists")

    assert (
        provider.modify_release_config(
            project=PROJECT,
            region=REGION,
            repo=REPO,
            release_config_id="test-release",
            git_commitish="main",
            cron_schedule="0 2 * * *",
            time_zone="PST",
        )
        is True
    )

    mock_client.create_release_config.assert_called_once()
    mock_client.update_release_config.assert_called_once()

    call_args = mock_client.update_release_config.call_args
    kwargs = call_args.kwargs
    request = kwargs["request"]
    assert request.release_config.cron_schedule == "0 2 * * *"
    assert request.release_config.time_zone == "PST"
    assert set(request.update_mask.paths) == {"git_commitish", "cron_schedule", "time_zone"}


def test_modify_workflow_config_success(provider, mock_client, mocker):
    mock_client.repository_path.return_value = REPO_NAME
    # Simulate config does not exist
    mock_client.get_workflow_config.side_effect = exceptions.NotFound("Not found")

    assert (
        provider.modify_workflow_config(
            project=PROJECT,
            region=REGION,
            repo=REPO,
            workflow_config_id="test-workflow",
            release_config_name="test-release",
            cron_schedule="0 0 * * *",
            time_zone="UTC",
            tags=["daily"],
            service_account="service-1234567890@gcp-sa-dataform.iam.gserviceaccount.com",
        )
        is True
    )
    mock_client.create_workflow_config.assert_called_once()


def test_modify_workflow_config_existing_matches_updates(provider, mock_client, mocker):
    mock_client.repository_path.return_value = REPO_NAME
    mock_client.workflow_config_path.return_value = f"{REPO_NAME}/workflowConfigs/test-workflow"

    # Mock existing config with matching invocation_config
    existing_config = dataform_v1beta1.WorkflowConfig(
        invocation_config=dataform_v1beta1.InvocationConfig(
            included_tags=["daily"],
            service_account="service-1234567890@gcp-sa-dataform.iam.gserviceaccount.com",
        )
    )
    mock_client.get_workflow_config.return_value = existing_config

    assert (
        provider.modify_workflow_config(
            project=PROJECT,
            region=REGION,
            repo=REPO,
            workflow_config_id="test-workflow",
            release_config_name="test-release",
            cron_schedule="0 0 * * *",
            time_zone="UTC",
            tags=["daily"],
            service_account="service-1234567890@gcp-sa-dataform.iam.gserviceaccount.com",
        )
        is True
    )

    # Verify create NOT called
    mock_client.create_workflow_config.assert_not_called()
    # Verify update called
    mock_client.update_workflow_config.assert_called_once()

    # Verify update_mask excludes invocation_config
    call_args = mock_client.update_workflow_config.call_args
    request = call_args.kwargs["request"]
    assert "invocation_config" not in request.update_mask.paths


def test_modify_workflow_config_existing_differs_recreates(provider, mock_client, mocker):
    mock_client.repository_path.return_value = REPO_NAME
    workflow_path = f"{REPO_NAME}/workflowConfigs/test-workflow"
    mock_client.workflow_config_path.return_value = workflow_path

    # Mock existing config with DIFFERENT tags
    existing_config = dataform_v1beta1.WorkflowConfig(
        invocation_config=dataform_v1beta1.InvocationConfig(
            included_tags=["hourly"],  # Differs from "daily"
            service_account="service-1234567890@gcp-sa-dataform.iam.gserviceaccount.com",
        )
    )
    mock_client.get_workflow_config.return_value = existing_config

    assert (
        provider.modify_workflow_config(
            project=PROJECT,
            region=REGION,
            repo=REPO,
            workflow_config_id="test-workflow",
            release_config_name="test-release",
            cron_schedule="0 0 * * *",
            time_zone="UTC",
            tags=["daily"],
        )
        is True
    )

    # Verify delete called
    mock_client.delete_workflow_config.assert_called_once_with(
        name=workflow_path, timeout=DEFAULT_RPC_TIMEOUT_SECONDS
    )
    # Verify create called after delete
    mock_client.create_workflow_config.assert_called_once()
    # Verify update NOT called
    mock_client.update_workflow_config.assert_not_called()


def test_create_workflow_invocation_success(provider, mock_client):
    mock_client.repository_path.return_value = REPO_NAME
    mock_client.workflow_config_path.return_value = (
        "projects/p1/locations/r1/repositories/repo1/workflowConfigs/config1"
    )
    mock_invocation = MagicMock()
    mock_invocation.name = "invocation_name"
    mock_client.create_workflow_invocation.return_value = mock_invocation

    result = provider.create_workflow_invocation(
        project=PROJECT,
        region=REGION,
        repo=REPO,
        workflow_config_id="config_id",
    )
    assert result is not None
    assert result.name == "invocation_name"
    mock_client.create_workflow_invocation.assert_called_once()


def test_create_workflow_invocation_with_sa(provider, mock_client):
    mock_client.repository_path.return_value = REPO_NAME
    mock_client.workflow_config_path.return_value = (
        "projects/p1/locations/r1/repositories/repo1/workflowConfigs/config1"
    )
    mock_invocation = MagicMock()
    mock_invocation.name = "invocation_name"
    mock_client.create_workflow_invocation.return_value = mock_invocation

    result = provider.create_workflow_invocation(
        project=PROJECT,
        region=REGION,
        repo=REPO,
        workflow_config_id="config_id",
        service_account="test-sa@example.com",
    )
    assert result is not None

    mock_client.create_workflow_invocation.assert_called_once()
    args, kwargs = mock_client.create_workflow_invocation.call_args
    request = kwargs.get("request") or args[0]
    assert request.workflow_invocation.invocation_config.service_account == "test-sa@example.com"


def test_retry_with_backoff_decorator_success_after_retries():
    """Verifies that retry_with_backoff retries transient exceptions and returns result."""
    from common.clients.dataform import retry_with_backoff

    attempts = 0

    @retry_with_backoff(max_retries=3, initial_delay=0.01, backoff_factor=1.0)
    def flaky_function():
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise exceptions.ResourceExhausted("Rate limited")
        return "success"

    result = flaky_function()
    assert result == "success"
    assert attempts == 3


def test_retry_with_backoff_decorator_exhausts_max_retries():
    """Verifies that retry_with_backoff raises after exceeding max_retries."""
    from common.clients.dataform import retry_with_backoff

    attempts = 0

    @retry_with_backoff(max_retries=3, initial_delay=0.01, backoff_factor=1.0)
    def always_failing_function():
        nonlocal attempts
        attempts += 1
        raise exceptions.ServiceUnavailable("Backend down")

    with pytest.raises(exceptions.ServiceUnavailable, match="Backend down"):
        always_failing_function()

    assert attempts == 3


def test_retry_with_backoff_non_retryable_exception():
    """Verifies that non-retryable exceptions are raised immediately without retry."""
    from common.clients.dataform import retry_with_backoff

    attempts = 0

    @retry_with_backoff(max_retries=3, initial_delay=0.01)
    def bad_arg_function():
        nonlocal attempts
        attempts += 1
        raise exceptions.InvalidArgument("Bad argument")

    with pytest.raises(exceptions.InvalidArgument, match="Bad argument"):
        bad_arg_function()

    assert attempts == 1


def test_write_file_rate_limited(mock_client):
    """Verifies write_file acquires a token from the rate limiter."""
    mock_client.workspace_path.return_value = WORKSPACE_NAME
    mock_rate_limiter = MagicMock()
    client = DataformClient(client=mock_client, rate_limiter=mock_rate_limiter)

    b64_content = base64.b64encode(b"test content").decode("utf-8")
    client.write_file(
        project=PROJECT,
        region=REGION,
        repo=REPO,
        workspace=WORKSPACE,
        rel_path="file.sqlx",
        b64_content=b64_content,
    )

    mock_rate_limiter.acquire.assert_called_once_with(1.0)
    mock_client.write_file.assert_called_once()


def test_read_file_rate_limited(mock_client):
    """Verifies read_file acquires a token from the rate limiter."""
    mock_client.workspace_path.return_value = WORKSPACE_NAME
    mock_rate_limiter = MagicMock()
    client = DataformClient(client=mock_client, rate_limiter=mock_rate_limiter)

    client.read_file(
        project=PROJECT,
        region=REGION,
        repo=REPO,
        workspace=WORKSPACE,
        rel_path="file.sqlx",
    )

    mock_rate_limiter.acquire.assert_called_once_with(1.0)
    mock_client.read_file.assert_called_once()


def test_write_file_retry_on_429(mock_client):
    """Verifies write_file retries and succeeds when hitting temporary 429 ResourceExhausted."""
    mock_client.workspace_path.return_value = WORKSPACE_NAME
    mock_rate_limiter = MagicMock()
    client = DataformClient(client=mock_client, rate_limiter=mock_rate_limiter)

    # First call fails with 429, second call succeeds
    mock_client.write_file.side_effect = [
        exceptions.ResourceExhausted("Rate limited"),
        MagicMock(),
    ]

    with patch("time.sleep", return_value=None):
        b64_content = base64.b64encode(b"test content").decode("utf-8")
        success = client.write_file(
            project=PROJECT,
            region=REGION,
            repo=REPO,
            workspace=WORKSPACE,
            rel_path="file.sqlx",
            b64_content=b64_content,
        )

    assert success is True
    assert mock_client.write_file.call_count == 2


def test_retry_with_backoff_fallback_when_retries_exhausted():
    """Verifies that fallback is returned when retries are exhausted."""
    from common.clients.dataform import retry_with_backoff

    attempts = 0

    @retry_with_backoff(
        max_retries=3, initial_delay=0.01, backoff_factor=1.0, fallback="fallback_value"
    )
    def always_failing_with_fallback():
        nonlocal attempts
        attempts += 1
        raise exceptions.ServiceUnavailable("Service Down")

    with patch("time.sleep", return_value=None):
        result = always_failing_with_fallback()

    assert result == "fallback_value"
    assert attempts == 3


@pytest.mark.parametrize(
    "transient_exc",
    [
        exceptions.BadGateway("502 Bad Gateway"),
        exceptions.GatewayTimeout("504 Gateway Timeout"),
    ],
    ids=["bad_gateway", "gateway_timeout"],
)
def test_retry_with_backoff_proxy_transient_exceptions(transient_exc):
    """Verifies that BadGateway (502) and GatewayTimeout (504) are retried."""
    from common.clients.dataform import retry_with_backoff

    attempts = 0

    @retry_with_backoff(max_retries=3, initial_delay=0.01, backoff_factor=1.0)
    def flaky_proxy_call():
        nonlocal attempts
        attempts += 1
        if attempts < 2:
            raise transient_exc
        return "recovered"

    with patch("time.sleep", return_value=None):
        result = flaky_proxy_call()

    assert result == "recovered"
    assert attempts == 2


def test_write_file_exhausts_retries_returns_false(mock_client):
    """Verifies write_file returns False when retries are exhausted."""
    mock_client.workspace_path.return_value = WORKSPACE_NAME
    mock_rate_limiter = MagicMock()
    client = DataformClient(client=mock_client, rate_limiter=mock_rate_limiter)

    mock_client.write_file.side_effect = exceptions.ResourceExhausted("Rate limited")

    with patch("time.sleep", return_value=None):
        b64_content = base64.b64encode(b"test content").decode("utf-8")
        success = client.write_file(
            project=PROJECT,
            region=REGION,
            repo=REPO,
            workspace=WORKSPACE,
            rel_path="file.sqlx",
            b64_content=b64_content,
        )

    assert success is False
    assert mock_client.write_file.call_count == 5


def test_read_file_exhausts_retries_returns_none(mock_client):
    """Verifies read_file returns None when retries are exhausted."""
    mock_client.workspace_path.return_value = WORKSPACE_NAME
    mock_rate_limiter = MagicMock()
    client = DataformClient(client=mock_client, rate_limiter=mock_rate_limiter)

    mock_client.read_file.side_effect = exceptions.BadGateway("Bad Gateway")

    with patch("time.sleep", return_value=None):
        result = client.read_file(
            project=PROJECT,
            region=REGION,
            repo=REPO,
            workspace=WORKSPACE,
            rel_path="file.sqlx",
        )

    assert result is None
    assert mock_client.read_file.call_count == 5


def test_delete_file_exhausts_retries_returns_false(mock_client):
    """Verifies delete_file returns False when retries are exhausted."""
    mock_client.workspace_path.return_value = WORKSPACE_NAME
    mock_rate_limiter = MagicMock()
    client = DataformClient(client=mock_client, rate_limiter=mock_rate_limiter)

    mock_client.remove_file.side_effect = exceptions.GatewayTimeout("Gateway Timeout")

    with patch("time.sleep", return_value=None):
        success = client.delete_file(
            project=PROJECT,
            region=REGION,
            repo=REPO,
            workspace=WORKSPACE,
            filepath="file.sqlx",
        )

    assert success is False
    assert mock_client.remove_file.call_count == 5


def test_delete_directory_exhausts_retries_returns_false(mock_client):
    """Verifies delete_directory returns False when retries are exhausted."""
    mock_client.workspace_path.return_value = WORKSPACE_NAME
    mock_rate_limiter = MagicMock()
    client = DataformClient(client=mock_client, rate_limiter=mock_rate_limiter)

    mock_client.remove_directory.side_effect = exceptions.ServiceUnavailable("Service Unavailable")

    with patch("time.sleep", return_value=None):
        success = client.delete_directory(
            project=PROJECT,
            region=REGION,
            repo=REPO,
            workspace=WORKSPACE,
            dirpath="models",
        )

    assert success is False
    assert mock_client.remove_directory.call_count == 5


def test_create_compilation_result_with_release_config(provider, mock_client):
    mock_client.repository_path.return_value = REPO_NAME
    mock_client.release_config_path.return_value = f"{REPO_NAME}/releaseConfigs/rel1"
    mock_res = MagicMock(spec=dataform_v1beta1.CompilationResult)
    mock_res.name = "compilation_res_1"
    mock_client.create_compilation_result.return_value = mock_res

    res = provider.create_compilation_result(
        project=PROJECT,
        region=REGION,
        repo=REPO,
        release_config_id="rel1",
    )

    assert res == mock_res
    mock_client.create_compilation_result.assert_called_once()
    req = mock_client.create_compilation_result.call_args[1]["request"]
    assert req.parent == REPO_NAME
    assert req.compilation_result.release_config == f"{REPO_NAME}/releaseConfigs/rel1"


def test_create_compilation_result_with_workspace_id(provider, mock_client):
    mock_client.repository_path.return_value = REPO_NAME
    mock_client.workspace_path.return_value = WORKSPACE_NAME
    mock_res = MagicMock(spec=dataform_v1beta1.CompilationResult)
    mock_res.name = "compilation_res_1"
    mock_client.create_compilation_result.return_value = mock_res

    res = provider.create_compilation_result(
        project=PROJECT,
        region=REGION,
        repo=REPO,
        workspace=WORKSPACE,
    )

    assert res == mock_res
    mock_client.create_compilation_result.assert_called_once()
    req = mock_client.create_compilation_result.call_args[1]["request"]
    assert req.parent == REPO_NAME
    assert req.compilation_result.workspace == WORKSPACE_NAME


def test_create_compilation_result_with_parent_and_workspace_path(provider, mock_client):
    mock_res = MagicMock(spec=dataform_v1beta1.CompilationResult)
    mock_res.name = "compilation_res_1"
    mock_client.create_compilation_result.return_value = mock_res

    res = provider.create_compilation_result(
        parent=REPO_NAME,
        workspace=WORKSPACE_NAME,
    )

    assert res == mock_res
    mock_client.create_compilation_result.assert_called_once()
    req = mock_client.create_compilation_result.call_args[1]["request"]
    assert req.parent == REPO_NAME
    assert req.compilation_result.workspace == WORKSPACE_NAME


def test_create_compilation_result_missing_target_returns_none(provider, mock_client):
    res = provider.create_compilation_result(parent=REPO_NAME)
    assert res is None
    mock_client.create_compilation_result.assert_not_called()


def test_create_compilation_result_error_returns_none(provider, mock_client):
    mock_client.create_compilation_result.side_effect = Exception("API error")

    res = provider.create_compilation_result(
        parent=REPO_NAME,
        workspace=WORKSPACE_NAME,
    )

    assert res is None


def test_create_workflow_invocation_with_parent(provider, mock_client):
    mock_inv = MagicMock(spec=dataform_v1beta1.WorkflowInvocation)
    mock_inv.name = "invocation_1"
    mock_client.create_workflow_invocation.return_value = mock_inv

    res = provider.create_workflow_invocation(
        parent=REPO_NAME,
        compilation_result_name="compilation_res_1",
        service_account="sa@example.com",
    )

    assert res == mock_inv
    mock_client.create_workflow_invocation.assert_called_once()
    req = mock_client.create_workflow_invocation.call_args[1]["request"]
    assert req.parent == REPO_NAME
    assert req.workflow_invocation.compilation_result == "compilation_res_1"
    assert req.workflow_invocation.invocation_config.service_account == "sa@example.com"


def test_custom_rpc_timeout_forwarded_to_client_methods(mock_client):
    """Verifies custom timeout passed to DataformClient is forwarded to underlying RPCs."""
    custom_timeout = 15.0
    client = DataformClient(client=mock_client, timeout=custom_timeout)
    mock_client.workspace_path.return_value = WORKSPACE_NAME

    client.commit_workspace(
        project=PROJECT,
        region=REGION,
        repo=REPO,
        workspace=WORKSPACE,
        commit_message="test commit",
    )
    assert mock_client.commit_workspace_changes.call_args.kwargs["timeout"] == custom_timeout

    client.push_workspace(
        project=PROJECT,
        region=REGION,
        repo=REPO,
        workspace=WORKSPACE,
    )
    assert mock_client.push_git_commits.call_args.kwargs["timeout"] == custom_timeout


def test_write_file_deadline_exceeded_exhausts_retries_deterministically(mock_client):
    """Verifies DeadlineExceeded triggers retry_with_backoff and returns False after max_retries."""
    mock_client.workspace_path.return_value = WORKSPACE_NAME
    mock_rate_limiter = MagicMock()
    client = DataformClient(client=mock_client, rate_limiter=mock_rate_limiter)

    mock_client.write_file.side_effect = exceptions.DeadlineExceeded("RPC timed out after 60s")

    with patch("time.sleep", return_value=None):
        b64_content = base64.b64encode(b"test content").decode("utf-8")
        success = client.write_file(
            project=PROJECT,
            region=REGION,
            repo=REPO,
            workspace=WORKSPACE,
            rel_path="file.sqlx",
            b64_content=b64_content,
        )

    assert success is False
    assert mock_client.write_file.call_count == 5


def test_create_compilation_result_sets_cortex_full_refresh_var(provider, mock_client):
    """Verifies compilation_variables and fully_refresh_incremental_tables_enabled inject vars."""
    mock_res = MagicMock(spec=dataform_v1beta1.CompilationResult)
    mock_res.name = f"{REPO_NAME}/compilationResults/cr_full"
    mock_client.create_compilation_result.return_value = mock_res

    res = provider.create_compilation_result(
        parent=REPO_NAME,
        workspace=WORKSPACE_NAME,
        compilation_variables={"env": "prod"},
        fully_refresh_incremental_tables_enabled=True,
    )
    assert res == mock_res
    req = mock_client.create_compilation_result.call_args.kwargs["request"]
    assert dict(req.compilation_result.code_compilation_config.vars) == {
        "env": "prod",
        "cortex_full_refresh": "true",
    }

    # Explicit table-scoped cortex_full_refresh selector in compilation_variables is preserved
    mock_client.create_compilation_result.reset_mock()
    provider.create_compilation_result(
        parent=REPO_NAME,
        git_commitish="main",
        compilation_variables={"cortex_full_refresh": "orders"},
        fully_refresh_incremental_tables_enabled=True,
    )
    req_scoped = mock_client.create_compilation_result.call_args.kwargs["request"]
    assert req_scoped.compilation_result.git_commitish == "main"
    assert dict(req_scoped.compilation_result.code_compilation_config.vars) == {
        "cortex_full_refresh": "orders",
    }

    # Direct release_config_id compilation with overrides switches source to git_commitish
    # (clearing release_config) and preserves default_notebook_runtime_options
    mock_client.create_compilation_result.reset_mock()
    mock_client.get_release_config.return_value = dataform_v1beta1.ReleaseConfig(
        name=f"{REPO_NAME}/releaseConfigs/prod_rel",
        git_commitish="release/7.1",
        code_compilation_config=dataform_v1beta1.CodeCompilationConfig(
            table_prefix="pfx_",
            vars={"sap_client": "100"},
            default_notebook_runtime_options=dataform_v1beta1.NotebookRuntimeOptions(
                gcs_output_bucket="gs://nb-bucket",
                ai_platform_notebook_runtime_template="projects/p/locations/r/notebookRuntimeTemplates/t1",
            ),
        ),
    )
    provider.create_compilation_result(
        parent=REPO_NAME,
        release_config_id="prod_rel",
        fully_refresh_incremental_tables_enabled=True,
    )
    req_rel = mock_client.create_compilation_result.call_args.kwargs["request"]
    assert req_rel.compilation_result.release_config == ""
    assert req_rel.compilation_result.git_commitish == "release/7.1"
    assert req_rel.compilation_result.code_compilation_config.table_prefix == "pfx_"
    assert (
        req_rel.compilation_result.code_compilation_config.default_notebook_runtime_options.gcs_output_bucket
        == "gs://nb-bucket"
    )
    assert (
        req_rel.compilation_result.code_compilation_config.default_notebook_runtime_options.ai_platform_notebook_runtime_template
        == "projects/p/locations/r/notebookRuntimeTemplates/t1"
    )
    assert dict(req_rel.compilation_result.code_compilation_config.vars) == {
        "sap_client": "100",
        "cortex_full_refresh": "true",
    }

    # Fails closed when ReleaseConfig has empty git_commitish
    mock_client.create_compilation_result.reset_mock()
    mock_client.get_release_config.return_value = dataform_v1beta1.ReleaseConfig(
        name=f"{REPO_NAME}/releaseConfigs/prod_rel",
        git_commitish="",
    )
    assert (
        provider.create_compilation_result(
            parent=REPO_NAME,
            release_config_id="prod_rel",
            fully_refresh_incremental_tables_enabled=True,
        )
        is None
    )
    mock_client.create_compilation_result.assert_not_called()


def test_create_workflow_invocation_full_refresh_recompiles_with_cortex_full_refresh(
    provider, mock_client
):
    """Ensures full-refresh workflow invocations recompile with cortex_full_refresh='true'."""
    orig_cr_name = f"{REPO_NAME}/compilationResults/cr_inc"
    refreshed_cr_name = f"{REPO_NAME}/compilationResults/cr_full"

    existing_cr = dataform_v1beta1.CompilationResult(
        name=orig_cr_name,
        workspace=WORKSPACE_NAME,
        code_compilation_config=dataform_v1beta1.CodeCompilationConfig(
            default_schema="analytics",
            vars={"custom_var": "42"},
        ),
    )
    mock_client.get_compilation_result.return_value = existing_cr

    recompiled_cr = MagicMock(spec=dataform_v1beta1.CompilationResult)
    recompiled_cr.name = refreshed_cr_name
    mock_client.create_compilation_result.return_value = recompiled_cr

    mock_inv = MagicMock(spec=dataform_v1beta1.WorkflowInvocation)
    mock_inv.name = f"{REPO_NAME}/workflowInvocations/inv_full"
    mock_client.create_workflow_invocation.return_value = mock_inv

    res = provider.create_workflow_invocation(
        parent=REPO_NAME,
        compilation_result_name=orig_cr_name,
        included_tags=["daily"],
        service_account="runner@example.com",
        fully_refresh_incremental_tables_enabled=True,
    )
    assert res == mock_inv

    comp_req = mock_client.create_compilation_result.call_args.kwargs["request"]
    assert comp_req.compilation_result.workspace == WORKSPACE_NAME
    assert comp_req.compilation_result.code_compilation_config.default_schema == "analytics"
    assert dict(comp_req.compilation_result.code_compilation_config.vars) == {
        "custom_var": "42",
        "cortex_full_refresh": "true",
    }

    inv_req = mock_client.create_workflow_invocation.call_args.kwargs["request"]
    assert inv_req.workflow_invocation.compilation_result == refreshed_cr_name
    assert inv_req.workflow_invocation.invocation_config.fully_refresh_incremental_tables_enabled
    assert list(inv_req.workflow_invocation.invocation_config.included_tags) == ["daily"]
    assert inv_req.workflow_invocation.invocation_config.service_account == "runner@example.com"

    # When compilation_result already carries cortex_full_refresh='true', skip extra compilation
    mock_client.create_compilation_result.reset_mock()
    mock_client.create_workflow_invocation.reset_mock()
    already_full_cr = dataform_v1beta1.CompilationResult(
        name=refreshed_cr_name,
        workspace=WORKSPACE_NAME,
        code_compilation_config=dataform_v1beta1.CodeCompilationConfig(
            vars={"cortex_full_refresh": "true"}
        ),
    )
    mock_client.get_compilation_result.return_value = already_full_cr

    res_reused = provider.create_workflow_invocation(
        parent=REPO_NAME,
        compilation_result_name=refreshed_cr_name,
        fully_refresh_incremental_tables_enabled=True,
    )
    assert res_reused == mock_inv
    mock_client.create_compilation_result.assert_not_called()
    inv_reused_req = mock_client.create_workflow_invocation.call_args.kwargs["request"]
    assert inv_reused_req.workflow_invocation.compilation_result == refreshed_cr_name
    inv_reused_cfg = inv_reused_req.workflow_invocation.invocation_config
    assert inv_reused_cfg.fully_refresh_incremental_tables_enabled

    # Table-scoped cortex_full_refresh selector (e.g. 'orders') must recompile to 'true'
    mock_client.create_compilation_result.reset_mock()
    mock_client.create_workflow_invocation.reset_mock()
    table_scoped_cr = dataform_v1beta1.CompilationResult(
        name=f"{REPO_NAME}/compilationResults/cr_orders_only",
        workspace=WORKSPACE_NAME,
        code_compilation_config=dataform_v1beta1.CodeCompilationConfig(
            vars={"cortex_full_refresh": "orders", "env": "stage"}
        ),
    )
    mock_client.get_compilation_result.return_value = table_scoped_cr
    res_upgraded = provider.create_workflow_invocation(
        parent=REPO_NAME,
        compilation_result_name=table_scoped_cr.name,
        fully_refresh_incremental_tables_enabled=True,
    )
    assert res_upgraded == mock_inv
    upgraded_comp_req = mock_client.create_compilation_result.call_args.kwargs["request"]
    assert dict(upgraded_comp_req.compilation_result.code_compilation_config.vars) == {
        "cortex_full_refresh": "true",
        "env": "stage",
    }

    # Release-sourced CompilationResult pins resolved_git_commit_sha & merges ReleaseConfig settings
    mock_client.create_compilation_result.reset_mock()
    mock_client.create_workflow_invocation.reset_mock()
    rel_name = f"{REPO_NAME}/releaseConfigs/prod_rel"
    mock_client.get_release_config.return_value = dataform_v1beta1.ReleaseConfig(
        name=rel_name,
        git_commitish="main",
        code_compilation_config=dataform_v1beta1.CodeCompilationConfig(
            default_schema="sap_prod",
            schema_suffix="prod",
            vars={"sap_client": "800"},
        ),
    )
    rel_sourced_cr = dataform_v1beta1.CompilationResult(
        name=f"{REPO_NAME}/compilationResults/cr_rel_inc",
        release_config=rel_name,
        resolved_git_commit_sha="deadbeef1234",
        code_compilation_config=dataform_v1beta1.CodeCompilationConfig(
            vars={"override_var": "1"},
        ),
    )
    mock_client.get_compilation_result.return_value = rel_sourced_cr
    res_rel_recomp = provider.create_workflow_invocation(
        parent=REPO_NAME,
        compilation_result_name=rel_sourced_cr.name,
        fully_refresh_incremental_tables_enabled=True,
    )
    assert res_rel_recomp == mock_inv
    rel_recomp_req = mock_client.create_compilation_result.call_args.kwargs["request"]
    assert rel_recomp_req.compilation_result.git_commitish == "deadbeef1234"
    assert rel_recomp_req.compilation_result.code_compilation_config.default_schema == "sap_prod"
    assert rel_recomp_req.compilation_result.code_compilation_config.schema_suffix == "prod"
    assert dict(rel_recomp_req.compilation_result.code_compilation_config.vars) == {
        "sap_client": "800",
        "override_var": "1",
        "cortex_full_refresh": "true",
    }


def test_create_workflow_invocation_full_refresh_from_workflow_config_and_fail_closed(
    provider, mock_client
):
    """Compiles from workflow_config.release_config on full refresh and fails closed on errors."""
    mock_client.repository_path.return_value = REPO_NAME
    wc_name = f"{REPO_NAME}/workflowConfigs/daily_wf"
    rel_name = f"{REPO_NAME}/releaseConfigs/prod_rel"
    mock_client.workflow_config_path.return_value = wc_name
    mock_client.get_workflow_config.return_value = dataform_v1beta1.WorkflowConfig(
        name=wc_name,
        release_config=rel_name,
        invocation_config=dataform_v1beta1.InvocationConfig(
            included_tags=["daily"],
            service_account="wf-sa@example.com",
            transitive_dependencies_included=True,
            query_priority=dataform_v1beta1.InvocationConfig.QueryPriority.BATCH,
        ),
    )
    mock_client.get_release_config.return_value = dataform_v1beta1.ReleaseConfig(
        name=rel_name,
        git_commitish="main",
        code_compilation_config=dataform_v1beta1.CodeCompilationConfig(
            default_schema="sap_prod",
            schema_suffix="prod",
            vars={"sap_client": "800"},
        ),
    )
    recompiled_cr = MagicMock(spec=dataform_v1beta1.CompilationResult)
    recompiled_cr.name = f"{REPO_NAME}/compilationResults/cr_wf_full"
    mock_client.create_compilation_result.return_value = recompiled_cr
    mock_inv = MagicMock(spec=dataform_v1beta1.WorkflowInvocation)
    mock_inv.name = f"{REPO_NAME}/workflowInvocations/inv_wf_full"
    mock_client.create_workflow_invocation.return_value = mock_inv

    res = provider.create_workflow_invocation(
        project=PROJECT,
        region=REGION,
        repo=REPO,
        workflow_config_id="daily_wf",
        fully_refresh_incremental_tables_enabled=True,
    )
    assert res == mock_inv
    comp_req = mock_client.create_compilation_result.call_args.kwargs["request"]
    assert comp_req.compilation_result.release_config == ""
    assert comp_req.compilation_result.git_commitish == "main"
    assert comp_req.compilation_result.code_compilation_config.default_schema == "sap_prod"
    assert comp_req.compilation_result.code_compilation_config.schema_suffix == "prod"
    assert dict(comp_req.compilation_result.code_compilation_config.vars) == {
        "sap_client": "800",
        "cortex_full_refresh": "true",
    }
    inv_req = mock_client.create_workflow_invocation.call_args.kwargs["request"]
    assert inv_req.workflow_invocation.compilation_result == recompiled_cr.name
    assert inv_req.workflow_invocation.workflow_config == ""
    assert list(inv_req.workflow_invocation.invocation_config.included_tags) == ["daily"]
    assert inv_req.workflow_invocation.invocation_config.service_account == "wf-sa@example.com"
    assert inv_req.workflow_invocation.invocation_config.transitive_dependencies_included is True
    assert (
        inv_req.workflow_invocation.invocation_config.query_priority
        == dataform_v1beta1.InvocationConfig.QueryPriority.BATCH
    )
    assert inv_req.workflow_invocation.invocation_config.fully_refresh_incremental_tables_enabled

    # Routes through release_compilation_result when populated to pin resolved_git_commit_sha
    mock_client.create_compilation_result.reset_mock()
    mock_client.create_workflow_invocation.reset_mock()
    mock_client.get_release_config.reset_mock()
    mock_client.get_release_config.return_value = dataform_v1beta1.ReleaseConfig(
        name=rel_name,
        git_commitish="main",
        release_compilation_result=f"{REPO_NAME}/compilationResults/cr_scheduled_rel",
        code_compilation_config=dataform_v1beta1.CodeCompilationConfig(
            default_schema="sap_prod",
            vars={"sap_client": "800"},
            default_notebook_runtime_options=dataform_v1beta1.NotebookRuntimeOptions(
                gcs_output_bucket="gs://rel-nb",
            ),
        ),
    )
    mock_client.get_compilation_result.return_value = dataform_v1beta1.CompilationResult(
        name=f"{REPO_NAME}/compilationResults/cr_scheduled_rel",
        release_config=rel_name,
        resolved_git_commit_sha="pinnedsha999",
    )
    res_pinned = provider.create_workflow_invocation(
        project=PROJECT,
        region=REGION,
        repo=REPO,
        workflow_config_id="daily_wf",
        fully_refresh_incremental_tables_enabled=True,
    )
    assert res_pinned == mock_inv
    assert mock_client.get_release_config.call_count == 1
    pinned_comp_req = mock_client.create_compilation_result.call_args.kwargs["request"]
    assert pinned_comp_req.compilation_result.release_config == ""
    assert pinned_comp_req.compilation_result.git_commitish == "pinnedsha999"
    assert (
        pinned_comp_req.compilation_result.code_compilation_config.default_notebook_runtime_options.gcs_output_bucket
        == "gs://rel-nb"
    )
    assert dict(pinned_comp_req.compilation_result.code_compilation_config.vars) == {
        "sap_client": "800",
        "cortex_full_refresh": "true",
    }

    # Falls back to ReleaseConfig.git_commitish when resolved_git_commit_sha is empty,
    # and fails closed when both are empty
    mock_client.create_compilation_result.reset_mock()
    mock_client.get_compilation_result.return_value = dataform_v1beta1.CompilationResult(
        name=f"{REPO_NAME}/compilationResults/cr_scheduled_rel",
        release_config=rel_name,
        resolved_git_commit_sha="",
    )
    assert (
        provider.create_workflow_invocation(
            parent=REPO_NAME,
            compilation_result_name=f"{REPO_NAME}/compilationResults/cr_scheduled_rel",
            fully_refresh_incremental_tables_enabled=True,
        )
        == mock_inv
    )
    rel_git_req = mock_client.create_compilation_result.call_args.kwargs["request"]
    assert rel_git_req.compilation_result.release_config == ""
    assert rel_git_req.compilation_result.git_commitish == "main"

    mock_client.create_compilation_result.reset_mock()
    mock_client.get_release_config.return_value = dataform_v1beta1.ReleaseConfig(
        name=rel_name,
        git_commitish="",
    )
    assert (
        provider.create_workflow_invocation(
            parent=REPO_NAME,
            compilation_result_name=f"{REPO_NAME}/compilationResults/cr_scheduled_rel",
            fully_refresh_incremental_tables_enabled=True,
        )
        is None
    )
    assert (
        provider.create_workflow_invocation(
            project=PROJECT,
            region=REGION,
            repo=REPO,
            workflow_config_id="daily_wf",
            fully_refresh_incremental_tables_enabled=True,
        )
        is None
    )
    mock_client.create_compilation_result.assert_not_called()

    # Fails closed on get_workflow_config, get_release_config, or get_compilation_result errors
    mock_client.create_workflow_invocation.reset_mock()
    mock_client.get_release_config.side_effect = RuntimeError("release lookup error")
    assert (
        provider.create_workflow_invocation(
            project=PROJECT,
            region=REGION,
            repo=REPO,
            workflow_config_id="daily_wf",
            fully_refresh_incremental_tables_enabled=True,
        )
        is None
    )
    mock_client.get_workflow_config.side_effect = RuntimeError("wf lookup error")
    assert (
        provider.create_workflow_invocation(
            project=PROJECT,
            region=REGION,
            repo=REPO,
            workflow_config_id="daily_wf",
            fully_refresh_incremental_tables_enabled=True,
        )
        is None
    )
    mock_client.get_compilation_result.side_effect = RuntimeError("lookup error")
    failed = provider.create_workflow_invocation(
        parent=REPO_NAME,
        compilation_result_name=f"{REPO_NAME}/compilationResults/cr_broken",
        fully_refresh_incremental_tables_enabled=True,
    )
    assert failed is None
    mock_client.create_workflow_invocation.assert_not_called()

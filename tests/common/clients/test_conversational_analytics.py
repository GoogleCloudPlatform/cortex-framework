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

"""Unit tests for ConversationalAnalyticsClient."""

from unittest.mock import MagicMock, patch

import pytest
from google.api_core import exceptions as api_exceptions
from google.cloud import geminidataanalytics as gda

from common.clients.conversational_analytics import ConversationalAnalyticsClient
from common.clients.model import exception as client_exceptions
from common.utils.version import CORTEX_VERSION_LABEL


def test_is_managed_data_agent() -> None:
    mock_gda = MagicMock()
    client = ConversationalAnalyticsClient(project_id="my-proj", location="US", gda_client=mock_gda)

    with pytest.raises(client_exceptions.IllegalArgumentError):
        client.is_managed_data_agent(None)  # type: ignore[arg-type]

    managed = gda.DataAgent(
        name="projects/my-proj/locations/us/dataAgents/a1",
        labels=ConversationalAnalyticsClient.get_managed_labels(),
    )
    assert client.is_managed_data_agent(managed) is True

    unmanaged = gda.DataAgent(
        name="projects/my-proj/locations/us/dataAgents/a1",
        labels={"custom": "label"},
    )
    assert client.is_managed_data_agent(unmanaged) is False


def test_get_data_agent_success_and_not_found() -> None:
    mock_gda = MagicMock()
    client = ConversationalAnalyticsClient(project_id="my-proj", location="US", gda_client=mock_gda)

    expected = gda.DataAgent(name="projects/my-proj/locations/us/dataAgents/my-agent")
    mock_gda.get_data_agent.return_value = expected

    result = client.get_data_agent("my-agent")
    assert result == expected
    assert (
        mock_gda.get_data_agent.call_args.kwargs["timeout"]
        == ConversationalAnalyticsClient.DEFAULT_RPC_TIMEOUT_SECONDS
    )

    mock_gda.get_data_agent.side_effect = api_exceptions.NotFound("Not found")
    with pytest.raises(client_exceptions.NotFoundError):
        client.get_data_agent("missing-agent")


def test_create_and_update_data_agent() -> None:
    mock_gda = MagicMock()
    client = ConversationalAnalyticsClient(project_id="my-proj", location="US", gda_client=mock_gda)

    desired = gda.DataAgent(
        name="projects/my-proj/locations/us/dataAgents/my-agent",
        display_name="My Agent",
        description="Test agent",
        data_analytics_agent=gda.DataAnalyticsAgent(
            published_context=gda.Context(system_instruction="test"),
        ),
    )
    lro_mock = MagicMock()
    lro_mock.result.return_value = desired
    mock_gda.create_data_agent.return_value = lro_mock
    mock_gda.update_data_agent.return_value = lro_mock

    created = client.create_data_agent("my-agent", desired)
    assert created == desired
    assert dict(desired.labels) == {"cortex-framework-version": CORTEX_VERSION_LABEL}
    assert (
        mock_gda.create_data_agent.call_args.kwargs["timeout"]
        == ConversationalAnalyticsClient.DEFAULT_RPC_TIMEOUT_SECONDS
    )

    updated = client.update_data_agent(desired)
    assert updated == desired
    assert (
        mock_gda.update_data_agent.call_args.kwargs["timeout"]
        == ConversationalAnalyticsClient.DEFAULT_RPC_TIMEOUT_SECONDS
    )
    update_req = mock_gda.update_data_agent.call_args.kwargs["request"]
    assert "data_analytics_agent.published_context" in update_req.update_mask.paths
    assert "data_analytics_agent.staging_context" not in update_req.update_mask.paths

    # Verify staging-only update mask omits published_context
    staging_only = gda.DataAgent(
        name="projects/my-proj/locations/us/dataAgents/my-agent",
        display_name="My Agent",
        description="Test agent",
        data_analytics_agent=gda.DataAnalyticsAgent(
            staging_context=gda.Context(system_instruction="draft"),
        ),
    )
    client.update_data_agent(staging_only)
    staging_update_req = mock_gda.update_data_agent.call_args.kwargs["request"]
    assert "data_analytics_agent.staging_context" in staging_update_req.update_mask.paths
    assert "data_analytics_agent.published_context" not in staging_update_req.update_mask.paths


def test_client_init_validation_and_context_manager() -> None:
    with pytest.raises(ValueError, match="project_id is required"):
        ConversationalAnalyticsClient(project_id="", location="us")

    assert (
        ConversationalAnalyticsClient.resolve_api_endpoint("")
        == "geminidataanalytics.googleapis.com"
    )
    assert (
        ConversationalAnalyticsClient.resolve_api_endpoint("global")
        == "geminidataanalytics.googleapis.com"
    )
    assert (
        ConversationalAnalyticsClient.resolve_api_endpoint("US")
        == "geminidataanalytics.us.rep.googleapis.com"
    )
    assert (
        ConversationalAnalyticsClient.resolve_api_endpoint("eu")
        == "geminidataanalytics.eu.rep.googleapis.com"
    )
    assert (
        ConversationalAnalyticsClient.resolve_api_endpoint("us-east4")
        == "geminidataanalytics-us-east4.googleapis.com"
    )
    assert (
        ConversationalAnalyticsClient.resolve_api_endpoint("europe-west2")
        == "geminidataanalytics-europe-west2.googleapis.com"
    )
    assert (
        ConversationalAnalyticsClient.resolve_api_endpoint("us-central1")
        == "geminidataanalytics-us-central1.googleapis.com"
    )

    with patch(
        "common.clients.conversational_analytics.gda.DataAgentServiceClient"
    ) as mock_gda_cls:
        mock_instance = MagicMock()
        mock_gda_cls.return_value = mock_instance
        with ConversationalAnalyticsClient(project_id="my-proj", location="") as client:
            assert client.client is mock_instance
            assert (
                client.build_agent_name("a1") == "projects/my-proj/locations/global/dataAgents/a1"
            )
            opts = mock_gda_cls.call_args.kwargs["client_options"]
            assert opts.api_endpoint == "geminidataanalytics.googleapis.com"
        mock_instance.transport.close.assert_called_once()

        with ConversationalAnalyticsClient(project_id="my-proj", location="us-east4") as client:
            assert (
                client.build_agent_name("a1") == "projects/my-proj/locations/us-east4/dataAgents/a1"
            )
            opts = mock_gda_cls.call_args.kwargs["client_options"]
            assert opts.api_endpoint == "geminidataanalytics-us-east4.googleapis.com"


def test_validate_location_success_and_error_translation() -> None:
    for multi_region in ("us", "eu"):
        mock_mr_gda = MagicMock()
        mr_client = ConversationalAnalyticsClient(
            project_id="my-proj", location=multi_region, gda_client=mock_mr_gda
        )
        mr_client.validate_location()
        mock_mr_gda.get_location.assert_called_once_with(
            request={"name": f"projects/my-proj/locations/{multi_region}"},
            timeout=ConversationalAnalyticsClient.DEFAULT_RPC_TIMEOUT_SECONDS,
        )

    mock_gda = MagicMock()
    client = ConversationalAnalyticsClient(
        project_id="my-proj", location="us-central1", gda_client=mock_gda
    )

    client.validate_location()
    mock_gda.get_location.assert_called_once_with(
        request={"name": "projects/my-proj/locations/us-central1"},
        timeout=ConversationalAnalyticsClient.DEFAULT_RPC_TIMEOUT_SECONDS,
    )

    mock_gda.get_location.side_effect = api_exceptions.MethodNotImplemented(
        "Received http2 header with status: 404"
    )
    with pytest.raises(
        client_exceptions.IllegalArgumentError,
        match="Location 'us-central1' .* is not a supported or available",
    ):
        client.validate_location()

    mock_gda.get_location.side_effect = api_exceptions.NotFound("Location not found")
    with pytest.raises(client_exceptions.IllegalArgumentError):
        client.validate_location()

    mock_gda.get_location.side_effect = api_exceptions.InvalidArgument("Invalid location")
    with pytest.raises(client_exceptions.IllegalArgumentError):
        client.validate_location()

    mock_gda.get_location.side_effect = api_exceptions.ServiceUnavailable("transient 503")
    with pytest.raises(
        client_exceptions.FailedOperationError,
        match="geminidataanalytics-us-central1.googleapis.com.*transient 503",
    ):
        client.validate_location()

    mock_gda.get_location.side_effect = api_exceptions.PermissionDenied("denied")
    with pytest.raises(
        client_exceptions.FailedOperationError,
        match="geminidataanalytics-us-central1.googleapis.com.*denied",
    ):
        client.validate_location()


def test_client_error_translation() -> None:
    mock_gda = MagicMock()
    client = ConversationalAnalyticsClient(project_id="my-proj", location="US", gda_client=mock_gda)
    agent1 = gda.DataAgent(name="projects/my-proj/locations/us/dataAgents/a1")

    mock_gda.get_data_agent.side_effect = api_exceptions.PermissionDenied("denied")
    with pytest.raises(client_exceptions.FailedOperationError):
        client.get_data_agent("a1")

    mock_gda.get_data_agent.side_effect = api_exceptions.ResourceExhausted("quota")
    with pytest.raises(client_exceptions.ResourceQuotaExceededError):
        client.get_data_agent("a1")

    mock_gda.create_data_agent.side_effect = api_exceptions.AlreadyExists("exists")
    with pytest.raises(client_exceptions.AlreadyExistsError):
        client.create_data_agent("a1", agent1)

    mock_gda.create_data_agent.side_effect = api_exceptions.ResourceExhausted("quota")
    with pytest.raises(client_exceptions.ResourceQuotaExceededError):
        client.create_data_agent("a1", agent1)

    mock_gda.create_data_agent.side_effect = api_exceptions.PermissionDenied("denied")
    with pytest.raises(client_exceptions.FailedOperationError):
        client.create_data_agent("a1", agent1)

    empty_lro = MagicMock()
    empty_lro.result.return_value = None
    mock_gda.create_data_agent.side_effect = None
    mock_gda.create_data_agent.return_value = empty_lro
    with pytest.raises(client_exceptions.FailedOperationError):
        client.create_data_agent("a1", agent1)

    mock_gda.update_data_agent.side_effect = api_exceptions.PermissionDenied("denied")
    with pytest.raises(client_exceptions.FailedOperationError):
        client.update_data_agent(agent1)

    mock_gda.update_data_agent.side_effect = api_exceptions.ResourceExhausted("quota")
    with pytest.raises(client_exceptions.ResourceQuotaExceededError):
        client.update_data_agent(agent1)

    mock_gda.update_data_agent.side_effect = None
    mock_gda.update_data_agent.return_value = empty_lro
    with pytest.raises(client_exceptions.FailedOperationError):
        client.update_data_agent(agent1)

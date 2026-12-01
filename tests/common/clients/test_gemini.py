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

"""Unit tests for GeminiClient."""

import json
from unittest.mock import MagicMock

import pytest
from google.api_core import exceptions as api_exceptions
from google.cloud import discoveryengine_v1beta as de
from google.cloud import geminidataanalytics as gda
from requests import exceptions as requests_exceptions

from common.clients.gemini import GeminiClient
from common.clients.model import exception as client_exceptions
from common.schemas.gemini_schema import (
    GeminiAgentConfig,
    GeminiAppConfig,
)


def test_endpoint_and_resource_name_formatting() -> None:
    with pytest.raises(ValueError, match="project_id is required"):
        GeminiClient(project_id="", location="us")

    assert GeminiClient.resolve_api_endpoint("") == "discoveryengine.googleapis.com"
    assert GeminiClient.resolve_api_endpoint("global") == "discoveryengine.googleapis.com"
    assert GeminiClient.resolve_api_endpoint("US") == "us-discoveryengine.googleapis.com"
    assert GeminiClient.resolve_api_endpoint("eu") == "eu-discoveryengine.googleapis.com"

    client = GeminiClient(
        project_id="my-proj",
        location="US",
        engine_client=MagicMock(),
        session=MagicMock(),
    )
    assert client.project_id == "my-proj"
    assert client.location == "us"
    assert (
        client.build_collection_parent()
        == "projects/my-proj/locations/us/collections/default_collection"
    )
    assert (
        client.build_engine_name("my-app")
        == "projects/my-proj/locations/us/collections/default_collection/engines/my-app"
    )
    assert (
        client.build_registered_agent_name("my-app", "my-agent")
        == "projects/my-proj/locations/us/collections/default_collection/engines/my-app/"
        "assistants/default_assistant/agents/my-agent"
    )


def test_validate_location_support() -> None:
    mock_de = MagicMock()
    client = GeminiClient(
        project_id="my-proj",
        location="us-east4",
        engine_client=mock_de,
        session=MagicMock(),
    )

    pager_mock = MagicMock()
    pager_mock.pages = iter([[]])
    mock_de.list_engines.return_value = pager_mock
    client.validate_location_support()
    mock_de.list_engines.assert_called_once()

    mock_de.list_engines.side_effect = api_exceptions.InvalidArgument("Unsupported location")
    with pytest.raises(client_exceptions.IllegalArgumentError, match="not supported"):
        client.validate_location_support()

    mock_de.list_engines.side_effect = api_exceptions.ServiceUnavailable("Transient 503")
    with pytest.raises(client_exceptions.FailedOperationError, match="Transient 503"):
        client.validate_location_support()

    mock_de.list_engines.side_effect = api_exceptions.ResourceExhausted("Quota")
    with pytest.raises(client_exceptions.ResourceQuotaExceededError):
        client.validate_location_support()


def test_engine_crud_and_compatibility() -> None:
    mock_de = MagicMock()
    mock_session = MagicMock()
    client = GeminiClient(
        project_id="my-proj",
        location="us",
        engine_client=mock_de,
        session=mock_session,
    )

    app_cfg = GeminiAppConfig.model_validate(
        {
            "appId": "my-app",
            "displayName": "My Gemini App",
            "companyName": "Acme Corp",
        }
    )
    desired = client.build_desired_engine(app_cfg)
    assert desired.display_name == "My Gemini App"
    assert desired.solution_type == de.SolutionType.SOLUTION_TYPE_SEARCH
    assert desired.app_type == de.Engine.AppType.APP_TYPE_INTRANET
    assert (
        desired.search_engine_config.required_subscription_tier
        == de.SubscriptionTier.SUBSCRIPTION_TIER_SEARCH_AND_ASSISTANT
    )
    assert client.is_compatible_engine(desired) is True

    rec_engine = de.Engine(
        name=desired.name,
        solution_type=de.SolutionType.SOLUTION_TYPE_RECOMMENDATION,
    )
    assert client.is_compatible_engine(rec_engine) is False
    assert client.is_compatible_engine(de.Engine(name=desired.name)) is False

    with pytest.raises(client_exceptions.IllegalArgumentError):
        client.is_compatible_engine(None)  # type: ignore[arg-type]

    # get_engine
    mock_de.get_engine.return_value = desired
    assert client.get_engine("my-app") == desired

    mock_de.get_engine.side_effect = api_exceptions.NotFound("Not found")
    with pytest.raises(client_exceptions.NotFoundError):
        client.get_engine("missing-app")

    # create_engine (via discoveryengine_v1beta.EngineServiceClient.create_engine LRO)
    create_lro = MagicMock()
    create_lro.result.return_value = desired
    mock_de.create_engine.return_value = create_lro
    created = client.create_engine("my-app", desired)
    assert created == desired
    create_req = mock_de.create_engine.call_args.kwargs["request"]
    assert create_req.engine_id == "my-app"
    assert create_req.engine.app_type == de.Engine.AppType.APP_TYPE_INTRANET
    assert (
        create_req.engine.search_engine_config.required_subscription_tier
        == de.SubscriptionTier.SUBSCRIPTION_TIER_SEARCH_AND_ASSISTANT
    )

    # update_engine
    mock_de.update_engine.return_value = desired
    updated = client.update_engine(desired)
    assert updated == desired

    # delete_engine
    lro_mock = MagicMock()
    lro_mock.result.return_value = None
    mock_de.delete_engine.return_value = lro_mock
    client.delete_engine("my-app")
    mock_de.delete_engine.assert_called_once()


def test_build_desired_agent_payload_and_get_card() -> None:
    mock_session = MagicMock()
    client = GeminiClient(
        project_id="my-proj",
        location="us",
        engine_client=MagicMock(),
        session=mock_session,
    )
    ca_agent = gda.DataAgent(
        name="projects/my-proj/locations/us/dataAgents/ca-sales-agent",
        display_name="CA Sales Agent",
        description="Sales analytics agent",
        data_analytics_agent=gda.DataAnalyticsAgent(
            published_context=gda.Context(
                system_instruction="Prompt",
                example_queries=[
                    gda.ExampleQuery(
                        natural_language_question="Top 10 customers by revenue?",
                        sql_query="SELECT 1",
                    )
                ],
            )
        ),
    )

    # 1. Canonical card returned from `/v1beta/a2a/{ca_name}/v1/card`
    canonical_card_resp = MagicMock(status_code=200)
    canonical_card_resp.json.return_value = {
        "name": "CA Sales Agent",
        "description": "Original desc",
        "url": (
            "https://geminidataanalytics.us.rep.googleapis.com/v1beta/a2a/"
            "projects/my-proj/locations/us/dataAgents/ca-sales-agent"
        ),
        "protocolVersion": "0.3.0",
        "capabilities": {"streaming": False, "extensions": [{"uri": "ext-1"}]},
    }
    mock_session.get.return_value = canonical_card_resp

    gemini_agent = GeminiAgentConfig.model_validate(
        {
            "agentId": "ca-sales-agent",
            "displayName": "Gemini Sales Copilot",
        }
    )
    payload = client.build_desired_agent_payload(
        gemini_agent=gemini_agent,
        ca_data_agent=ca_agent,
    )
    assert payload["displayName"] == "Gemini Sales Copilot"
    assert payload["starterPrompts"] == [{"text": "Top 10 customers by revenue?"}]
    assert payload["sharingConfig"] == {"scope": "ALL_USERS"}
    assert "agentInvocationSpec" not in payload
    assert payload["authorizationConfig"]["agentAuthorization"].startswith(
        "projects/my-proj/locations/us/authorizations/geminidataanalytics_"
    )
    assert (
        payload["authorizationConfig"]["agentAuthorization"]
        == client.build_default_ca_authorization_name()
    )
    card = json.loads(payload["a2aAgentDefinition"]["jsonAgentCard"])
    assert card["name"] == "Gemini Sales Copilot"
    assert card["description"] == "Sales analytics agent"
    assert card["capabilities"]["extensions"] == [{"uri": "ext-1"}]
    assert (
        card["url"] == "https://geminidataanalytics.us.rep.googleapis.com/v1beta/a2a/"
        "projects/my-proj/locations/us/dataAgents/ca-sales-agent"
    )


def test_registered_agent_rest_methods_and_card_url_matching() -> None:
    mock_session = MagicMock()
    client = GeminiClient(
        project_id="my-proj",
        location="us",
        engine_client=MagicMock(),
        session=mock_session,
    )

    # get_registered_agent (direct hit)
    resp_ok = MagicMock(status_code=200, content=b'{"name": "n1", "displayName": "Agent 1"}')
    resp_ok.json.return_value = {"name": "n1", "displayName": "Agent 1"}
    mock_session.get.return_value = resp_ok
    assert client.get_registered_agent("my-app", "agent-1") == {
        "name": "n1",
        "displayName": "Agent 1",
    }

    # get_registered_agent (404 on direct GET, skips non-matching item, matches via jsonAgentCard)
    resp_404 = MagicMock(status_code=404, content=b"{}", text="Not Found")
    resp_list = MagicMock(status_code=200, content=b"{}")
    resp_list.json.return_value = {
        "agents": [
            {
                "name": "projects/my-proj/locations/us/collections/default_collection/"
                "engines/my-app/assistants/default_assistant/agents/111111",
                "displayName": "Shared Name Collision",
            },
            {
                "name": (
                    "projects/my-proj/locations/us/collections/default_collection/"
                    "engines/my-app/assistants/default_assistant/agents/987654321"
                ),
                "displayName": "Old Display Name",
                "a2aAgentDefinition": {
                    "jsonAgentCard": json.dumps(
                        {
                            "url": (
                                "https://geminidataanalytics.us.rep.googleapis.com/v1beta/a2a/"
                                "projects/my-proj/locations/us/dataAgents/agent-1"
                            )
                        }
                    )
                },
            },
        ],
        "nextPageToken": "page-2",
    }
    resp_list_p2 = MagicMock(status_code=200, content=b"{}")
    resp_list_p2.json.return_value = {
        "agents": [
            {
                "name": (
                    "projects/my-proj/locations/us/collections/default_collection/"
                    "engines/my-app/assistants/default_assistant/agents/222222"
                ),
                "displayName": "Page 2 Agent",
                "a2aAgentDefinition": {
                    "jsonAgentCard": json.dumps(
                        {
                            "url": (
                                "https://geminidataanalytics.us.rep.googleapis.com/v1beta/a2a/"
                                "projects/my-proj/locations/us/dataAgents/agent-page-2"
                            )
                        }
                    )
                },
            }
        ]
    }
    mock_session.get.side_effect = [resp_404, resp_list, resp_list_p2]
    found = client.get_registered_agent("my-app", "agent-1")
    assert found["name"].endswith("/agents/987654321")

    # Pagination finds agent on page 2, and does NOT match an unrelated agent by displayName
    mock_session.get.side_effect = [resp_404, resp_list, resp_list_p2]
    found_p2 = client.get_registered_agent("my-app", "agent-page-2")
    assert found_p2["name"].endswith("/agents/222222")

    mock_session.get.side_effect = [resp_404, resp_list, resp_list_p2]
    with pytest.raises(client_exceptions.NotFoundError):
        client.get_registered_agent("my-app", "nonexistent-agent")

    # create, update (including clearing starterPrompts & numeric existing_name), delete agent
    mock_session.get.side_effect = None
    mock_session.post.return_value = resp_ok
    mock_session.patch.return_value = resp_ok
    mock_session.delete.return_value = MagicMock(status_code=200, content=b"")

    full_payload = {
        "displayName": "Agent 1",
        "description": "Desc 1",
        "authorizationConfig": {"agentAuthorization": client.build_default_ca_authorization_name()},
        "sharingConfig": {"scope": "ALL_USERS"},
    }
    assert client.create_registered_agent("my-app", "agent-1", full_payload) == {
        "name": "n1",
        "displayName": "Agent 1",
    }
    assert "params" not in mock_session.post.call_args.kwargs
    assert mock_session.post.call_args.kwargs["json"]["sharingConfig"] == {"scope": "ALL_USERS"}

    numeric_name = (
        "projects/my-proj/locations/us/collections/default_collection/"
        "engines/my-app/assistants/default_assistant/agents/987654321"
    )
    # Backfills authorizationConfig when missing on existing_agent
    assert client.update_registered_agent(
        "my-app",
        "agent-1",
        full_payload,
        existing_name=numeric_name,
        existing_agent={"name": numeric_name},
    ) == {
        "name": "n1",
        "displayName": "Agent 1",
    }
    assert mock_session.patch.call_args.args[0].endswith("/agents/987654321")
    patch_kwargs = mock_session.patch.call_args.kwargs
    assert "sharingConfig" not in patch_kwargs["json"]
    assert patch_kwargs["json"]["starterPrompts"] == []
    assert patch_kwargs["params"]["updateMask"] == (
        "authorizationConfig,description,displayName,starterPrompts"
    )

    # Preserves Console-configured authorizationConfig when already present
    client.update_registered_agent(
        "my-app",
        "agent-1",
        full_payload,
        existing_name=numeric_name,
        existing_agent={
            "name": numeric_name,
            "authorizationConfig": {
                "agentAuthorization": "projects/my-proj/locations/us/authorizations/custom-oauth"
            },
        },
    )
    preserved_kwargs = mock_session.patch.call_args.kwargs
    assert "authorizationConfig" not in preserved_kwargs["json"]
    assert preserved_kwargs["params"]["updateMask"] == "description,displayName,starterPrompts"

    client.delete_registered_agent("my-app", "agent-1")

    # delete_registered_agent resolves server-assigned numeric ID when direct DELETE returns 404
    mock_session.delete.reset_mock()
    mock_session.delete.side_effect = [
        resp_404,
        MagicMock(status_code=200, content=b""),
    ]
    mock_session.get.side_effect = [resp_list, resp_list_p2]
    client.delete_registered_agent("my-app", "agent-1")
    assert mock_session.delete.call_count == 2
    assert mock_session.delete.call_args_list[1].args[0].endswith("/agents/987654321")
    mock_session.get.side_effect = None

    # RequestException & GoogleAuthError are translated into FailedOperationError
    mock_session.delete.side_effect = requests_exceptions.ConnectionError("Connection reset")
    with pytest.raises(client_exceptions.FailedOperationError, match="Connection reset"):
        client.delete_registered_agent("my-app", "agent-1")

    from google.auth import exceptions as auth_exceptions

    mock_session.delete.side_effect = auth_exceptions.GoogleAuthError("Token expired")
    with pytest.raises(client_exceptions.FailedOperationError, match="Token expired"):
        client.delete_registered_agent("my-app", "agent-1")


def test_lazy_clients_context_manager_lro_polling_and_error_branches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mock_de_cls = MagicMock()
    mock_de_instance = MagicMock()
    mock_de_cls.return_value = mock_de_instance
    mock_auth_default = MagicMock(return_value=(MagicMock(), "proj"))
    mock_session_cls = MagicMock()
    mock_session_instance = MagicMock()
    mock_session_cls.return_value = mock_session_instance

    monkeypatch.setattr("common.clients.gemini.de.EngineServiceClient", mock_de_cls)
    monkeypatch.setattr("common.clients.gemini.google.auth.default", mock_auth_default)
    monkeypatch.setattr(
        "common.clients.gemini.AuthorizedSession",
        mock_session_cls,
    )
    monkeypatch.setattr("common.clients.gemini.time.sleep", lambda _s: None)

    # Reject invalid location characters (preventing URL/authority injection)
    with pytest.raises(ValueError, match="Invalid location"):
        GeminiClient(project_id="my-proj", location="attacker.example.com/pwn#")
    with pytest.raises(ValueError, match="Invalid location"):
        GeminiClient.resolve_api_endpoint("us_central1")

    with GeminiClient(project_id="my-proj", location="eu") as client:
        assert client.engine_client is mock_de_instance
        assert client.session is mock_session_instance
        mock_session_instance.mount.assert_called_once()
        mounted_adapter = mock_session_instance.mount.call_args.args[1]
        assert mounted_adapter.max_retries.allowed_methods == frozenset({"GET", "PATCH", "DELETE"})
        # Calling close() multiple times is idempotent
        client.close()

    mock_de_instance.transport.close.assert_called_once()
    mock_session_instance.close.assert_called_once()

    # Re-create fresh client with injected mocks for remaining RPC/REST checks
    client = GeminiClient(
        project_id="my-proj",
        location="eu",
        engine_client=mock_de_instance,
        session=mock_session_instance,
    )

    # validate_location_support NotFound and MethodNotImplemented branches
    mock_de_instance.list_engines.side_effect = api_exceptions.NotFound("Unknown location")
    with pytest.raises(client_exceptions.IllegalArgumentError):
        client.validate_location_support()
    mock_de_instance.list_engines.side_effect = api_exceptions.MethodNotImplemented("Unsupported")
    with pytest.raises(client_exceptions.IllegalArgumentError):
        client.validate_location_support()

    # get_engine quota and generic API errors
    mock_de_instance.get_engine.side_effect = api_exceptions.ResourceExhausted("Quota")
    with pytest.raises(client_exceptions.ResourceQuotaExceededError):
        client.get_engine("my-app")

    mock_de_instance.get_engine.side_effect = api_exceptions.InternalServerError("500")
    with pytest.raises(client_exceptions.FailedOperationError):
        client.get_engine("my-app")

    # create_engine AlreadyExists, ResourceExhausted, license hint, and empty result branches
    desired = client.build_desired_engine(
        GeminiAppConfig.model_validate({"appId": "my-app", "displayName": "My App"})
    )
    mock_de_instance.create_engine.side_effect = api_exceptions.AlreadyExists("Exists")
    with pytest.raises(client_exceptions.AlreadyExistsError):
        client.create_engine("my-app", desired)

    mock_de_instance.create_engine.side_effect = api_exceptions.ResourceExhausted("Quota")
    with pytest.raises(client_exceptions.ResourceQuotaExceededError):
        client.create_engine("my-app", desired)

    for license_err in (
        "active Gemini Enterprise license is not available in region",
        "active Gemini license is not available in region",
        "Active Gemini license is not available in region",
    ):
        mock_de_instance.create_engine.side_effect = api_exceptions.InvalidArgument(license_err)
        with pytest.raises(
            client_exceptions.FailedOperationError,
            match=(
                r"Hint: Ensure an active license for the Gemini Application "
                r"\(Discovery Engine\).*gemini\.app\.location: global"
            ),
        ):
            client.create_engine("my-app", desired)

    mock_de_instance.create_engine.side_effect = None
    empty_lro = MagicMock()
    empty_lro.result.return_value = None
    mock_de_instance.create_engine.return_value = empty_lro
    with pytest.raises(client_exceptions.FailedOperationError):
        client.create_engine("my-app", desired)

    # delete_registered_agent LRO polling (pending -> done, timeout, and LRO error)
    lro_pending = MagicMock(status_code=200, content=b"{}")
    lro_pending.json.return_value = {
        "name": "projects/my-proj/locations/eu/operations/delete-agent-123",
        "metadata": {"@type": "type.googleapis.com/google.cloud.discoveryengine.v1alpha.Metadata"},
    }
    lro_done = MagicMock(status_code=200, content=b"{}")
    lro_done.json.return_value = {
        "name": "projects/my-proj/locations/eu/operations/delete-agent-123",
        "done": True,
    }
    mock_session_instance.delete.return_value = lro_pending
    mock_session_instance.get.side_effect = [lro_pending, lro_done]
    client.delete_registered_agent("my-app", "agent-1", existing_name="engines/my-app/agents/1")
    assert mock_session_instance.get.call_count == 2
    mock_session_instance.get.side_effect = None

    # delete_registered_agent LRO timeout
    monotonic_vals = iter([0.0, 400.0])
    monkeypatch.setattr("common.clients.gemini.time.monotonic", lambda: next(monotonic_vals))
    with pytest.raises(client_exceptions.FailedOperationError, match="Timed out waiting"):
        client.delete_registered_agent("my-app", "agent-1", existing_name="engines/my-app/agents/1")

    # delete_registered_agent operation error payload
    err_resp = MagicMock(status_code=200, content=b"{}")
    err_resp.json.return_value = {"done": True, "error": {"message": "Deletion failed"}}
    mock_session_instance.delete.return_value = err_resp
    with pytest.raises(client_exceptions.FailedOperationError, match="Deletion failed"):
        client.delete_registered_agent("my-app", "agent-1", existing_name="engines/my-app/agents/1")

    # update_engine update_mask paths (without vs with companyName), quota, API error, empty return
    mock_de_instance.update_engine.return_value = desired
    client.update_engine(desired)
    req_no_company = mock_de_instance.update_engine.call_args.kwargs["request"]
    assert list(req_no_company.update_mask.paths) == ["display_name"]

    desired_with_company = client.build_desired_engine(
        GeminiAppConfig.model_validate(
            {"appId": "my-app", "displayName": "My App", "companyName": "Acme"}
        )
    )
    client.update_engine(desired_with_company)
    req_with_company = mock_de_instance.update_engine.call_args.kwargs["request"]
    assert list(req_with_company.update_mask.paths) == [
        "display_name",
        "common_config.company_name",
    ]

    mock_de_instance.update_engine.side_effect = api_exceptions.ResourceExhausted("Quota")
    with pytest.raises(client_exceptions.ResourceQuotaExceededError):
        client.update_engine(desired)

    mock_de_instance.update_engine.side_effect = api_exceptions.InternalServerError("500")
    with pytest.raises(client_exceptions.FailedOperationError):
        client.update_engine(desired)

    mock_de_instance.update_engine.side_effect = None
    mock_de_instance.update_engine.return_value = None
    with pytest.raises(client_exceptions.FailedOperationError):
        client.update_engine(desired)

    # delete_engine NotFound, empty-LRO quirk, TimeoutError, and generic API error
    mock_de_instance.delete_engine.side_effect = api_exceptions.NotFound("Missing")
    with pytest.raises(client_exceptions.NotFoundError):
        client.delete_engine("my-app")

    mock_de_instance.delete_engine.side_effect = None
    empty_del_lro = MagicMock()
    empty_del_lro.operation.done = True
    empty_del_lro.operation.HasField.return_value = False
    empty_del_lro.result.side_effect = api_exceptions.GoogleAPICallError(
        "Operation neither response nor error set."
    )
    mock_de_instance.delete_engine.return_value = empty_del_lro
    client.delete_engine("my-app")
    empty_del_lro.operation.HasField.assert_called_once_with("error")

    mock_de_instance.delete_engine.side_effect = TimeoutError("Timed out")
    with pytest.raises(client_exceptions.FailedOperationError):
        client.delete_engine("my-app")

    mock_de_instance.delete_engine.side_effect = api_exceptions.InternalServerError("500")
    with pytest.raises(client_exceptions.FailedOperationError):
        client.delete_engine("my-app")


def test_a2a_card_fail_fast_and_rest_response_errors() -> None:
    mock_session = MagicMock()
    client = GeminiClient(
        project_id="my-proj",
        location="us",
        engine_client=MagicMock(),
        session=mock_session,
    )

    # Fail fast when ca_name is empty, returns 404/non-200, lacks required keys, or returns bad JSON
    ca_agent_unnamed = gda.DataAgent(name="")
    gemini_agent = GeminiAgentConfig.model_validate({"agentId": "test-agent"})
    with pytest.raises(client_exceptions.FailedOperationError, match="DataAgent 'name' is empty"):
        client.build_desired_agent_payload(
            gemini_agent=gemini_agent, ca_data_agent=ca_agent_unnamed
        )

    ca_agent_named = gda.DataAgent(name="projects/my-proj/locations/us-east4/dataAgents/a1")
    mock_session.get.side_effect = requests_exceptions.RequestException("Offline")
    with pytest.raises(client_exceptions.FailedOperationError, match="Failed to fetch"):
        client.build_desired_agent_payload(gemini_agent=gemini_agent, ca_data_agent=ca_agent_named)

    mock_session.get.side_effect = None
    mock_session.get.return_value = MagicMock(status_code=429, text="Rate limit")
    with pytest.raises(client_exceptions.ResourceQuotaExceededError, match="Quota exceeded"):
        client.build_desired_agent_payload(gemini_agent=gemini_agent, ca_data_agent=ca_agent_named)

    mock_session.get.return_value = MagicMock(status_code=503, text="Service unavailable")
    with pytest.raises(client_exceptions.FailedOperationError, match="HTTP 503"):
        client.build_desired_agent_payload(gemini_agent=gemini_agent, ca_data_agent=ca_agent_named)

    mock_session.get.return_value = MagicMock(status_code=404, text="Not found")
    with pytest.raises(client_exceptions.FailedOperationError, match="HTTP 404"):
        client.build_desired_agent_payload(gemini_agent=gemini_agent, ca_data_agent=ca_agent_named)

    incomplete_card_resp = MagicMock(status_code=200)
    incomplete_card_resp.json.return_value = {"name": "Missing url and capabilities"}
    mock_session.get.return_value = incomplete_card_resp
    with pytest.raises(client_exceptions.FailedOperationError, match="missing required fields"):
        client.build_desired_agent_payload(gemini_agent=gemini_agent, ca_data_agent=ca_agent_named)

    invalid_json_card_resp = MagicMock(status_code=200)
    invalid_json_card_resp.json.side_effect = ValueError("Malformed JSON")
    mock_session.get.return_value = invalid_json_card_resp
    with pytest.raises(client_exceptions.FailedOperationError, match="Invalid JSON"):
        client.build_desired_agent_payload(gemini_agent=gemini_agent, ca_data_agent=ca_agent_named)

    # _handle_rest_response 409, 429, >=400 (with license hint), and invalid JSON
    with pytest.raises(client_exceptions.AlreadyExistsError):
        client._handle_rest_response(MagicMock(status_code=409), "resource")

    with pytest.raises(client_exceptions.ResourceQuotaExceededError):
        client._handle_rest_response(MagicMock(status_code=429), "resource")

    for license_err in (
        "active Gemini Enterprise license is not available in region",
        "active Gemini license is not available in region",
        "Active Gemini license is not available in region",
        f"{'x' * 600} Active Gemini Enterprise license is not available in region",
    ):
        with pytest.raises(
            client_exceptions.FailedOperationError,
            match=(
                r"Hint: Ensure an active license for the Gemini Application "
                r"\(Discovery Engine\).*gemini\.app\.location: global"
            ),
        ):
            client._handle_rest_response(
                MagicMock(
                    status_code=400,
                    text=license_err,
                ),
                "resource",
            )

    bad_json_resp = MagicMock(status_code=200, content=b"not-json")
    bad_json_resp.json.side_effect = ValueError("No JSON")
    with pytest.raises(client_exceptions.FailedOperationError, match="Invalid JSON"):
        client._handle_rest_response(bad_json_resp, "resource")

    # matches_ca_agent_card_url edge cases & get_registered_agent NotFound
    assert client.matches_ca_agent_card_url({}, "a1") is False
    assert (
        client.matches_ca_agent_card_url({"a2aAgentDefinition": {"jsonAgentCard": ""}}, "a1")
        is False
    )
    assert (
        client.matches_ca_agent_card_url({"a2aAgentDefinition": {"jsonAgentCard": "{bad"}}, "a1")
        is False
    )
    assert (
        client.matches_ca_agent_card_url({"a2aAgentDefinition": {"jsonAgentCard": "[]"}}, "a1")
        is False
    )
    assert (
        client.matches_ca_agent_card_url(
            {
                "a2aAgentDefinition": {
                    "jsonAgentCard": '{"url": "https://x/v1beta/a2a/projects/other-proj/locations/us/dataAgents/a1"}'
                }
            },
            "a1",
            project_id="my-proj",
        )
        is False
    )
    assert (
        client.matches_ca_agent_card_url(
            {
                "a2aAgentDefinition": {
                    "jsonAgentCard": '{"url": "https://x/v1beta/a2a/projects/my-proj/locations/eu/dataAgents/a1"}'
                }
            },
            "a1",
            project_id="my-proj",
            ca_location="us",
        )
        is False
    )
    assert (
        client.matches_ca_agent_card_url(
            {
                "a2aAgentDefinition": {
                    "jsonAgentCard": '{"url": "https://x/v1beta/a2a/projects/my-proj/locations/us/dataAgents/a1"}'
                }
            },
            "a1",
            project_id="my-proj",
            ca_location="us",
        )
        is True
    )
    assert client.extract_ca_location(None) is None
    assert client.extract_ca_location(gda.DataAgent(name="invalid/name")) is None

    # _find_registered_agent_via_list fallback to /agents/{agent_id} when no card matches
    resp_404 = MagicMock(status_code=404, content=b"{}", text="Not Found")
    resp_list_fallback = MagicMock(status_code=200, content=b"{}")
    resp_list_fallback.json.return_value = {
        "agents": [
            {
                "name": "projects/my-proj/locations/us/collections/default_collection/"
                "engines/my-app/assistants/default_assistant/agents/custom-id",
                "displayName": "Custom Agent",
            }
        ]
    }
    mock_session.get.side_effect = [resp_404, resp_list_fallback]
    fallback_found = client.get_registered_agent("my-app", "custom-id")
    assert fallback_found["name"].endswith("/agents/custom-id")

    mock_session.get.side_effect = [resp_404, resp_404]
    with pytest.raises(client_exceptions.NotFoundError):
        client.get_registered_agent("my-app", "missing-agent")

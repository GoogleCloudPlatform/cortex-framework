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

"""Unit tests for GeminiManager."""

from unittest.mock import MagicMock, patch

import pytest
from google.cloud import discoveryengine_v1beta as de
from google.cloud import geminidataanalytics as gda

from common.clients.gemini import GeminiClient
from common.clients.model import exception as client_exceptions
from common.errors import CortexConfigError, CortexDeployError
from common.schemas import config_schema, workspace_schema
from common.services.gemini.manager import GeminiManager
from common.services.telemetry.constants import TelemetryPlatformTool
from common.services.workspace_resolver import WorkspaceResolver


def _make_helper_client() -> GeminiClient:
    mock_session = MagicMock()

    def _mock_get(url: str, **_kwargs: object) -> MagicMock:
        agent_url = url[: -len("/v1/card")] if url.endswith("/v1/card") else url
        resp = MagicMock(status_code=200)
        resp.json.return_value = {
            "url": agent_url,
            "capabilities": {"streaming": True},
        }
        return resp

    mock_session.get.side_effect = _mock_get
    return GeminiClient(
        project_id="test-proj",
        location="us",
        engine_client=MagicMock(),
        session=mock_session,
    )


def _make_global_config(enabled: bool = True) -> config_schema.GlobalConfig:
    return config_schema.GlobalConfig.model_validate(
        {
            "buildEnvironment": {"buildProjectId": "test-proj"},
            "data": {
                "bigQueryLocation": "US",
                "datasets": [{"id": "d1", "projectId": "target-proj", "datasetId": "ds1"}],
                "modules": {
                    "products": [
                        {
                            "moduleId": "prod-1",
                            "modulePath": "cortex.sap.products.customers",
                            "dataTargetId": "d1",
                        }
                    ]
                },
            },
            "conversationalAnalytics": {
                "enabled": True,
                "agents": [
                    {
                        "agentId": "ca-agent-1",
                        "displayName": "CA Agent 1",
                        "inlineAgentSettings": {
                            "description": "Agent 1 desc",
                            "dataProducts": [{"id": "prod-1"}],
                        },
                    },
                    {
                        "agentId": "ca-agent-2",
                        "displayName": "CA Agent 2",
                        "inlineAgentSettings": {
                            "description": "Agent 2 desc",
                            "dataProducts": [{"id": "prod-1"}],
                        },
                    },
                ],
            },
            "gemini": {
                "enabled": enabled,
                "app": {
                    "appId": "my-gemini-app",
                    "displayName": "My Gemini App",
                    "companyName": "Acme Corp",
                },
                "agents": [
                    {
                        "agentId": "ca-agent-1",
                        "displayName": "Gemini Agent 1",
                    },
                    {
                        "agentId": "ca-agent-2",
                    },
                ],
            },
        }
    )


def _make_workspace(enabled: bool = True) -> workspace_schema.ResolvedWorkspace:
    return WorkspaceResolver.resolve(_make_global_config(enabled=enabled))


def _make_live_ca_agents() -> dict[str, gda.DataAgent]:
    return {
        "ca-agent-1": gda.DataAgent(
            name="projects/test-proj/locations/us/dataAgents/ca-agent-1",
            display_name="CA Agent 1",
            description="Agent 1 desc",
            data_analytics_agent=gda.DataAnalyticsAgent(
                published_context=gda.Context(system_instruction="Prompt 1")
            ),
        ),
        "ca-agent-2": gda.DataAgent(
            name="projects/test-proj/locations/us/dataAgents/ca-agent-2",
            display_name="CA Agent 2",
            description="Agent 2 desc",
            data_analytics_agent=gda.DataAnalyticsAgent(
                published_context=gda.Context(system_instruction="Prompt 2")
            ),
        ),
    }


def test_manager_register_agents_disabled_is_noop() -> None:
    ws = _make_workspace(enabled=False)
    mock_validator = MagicMock()
    with GeminiManager(workspace=ws, validator=mock_validator) as mgr:
        mgr.register_agents()
    mock_validator.validate_all.assert_not_called()


def test_manager_register_agents_create_update_no_change_and_dry_run() -> None:
    ws = _make_workspace(enabled=True)
    cfg = ws.global_config
    real_helper_client = _make_helper_client()
    mock_gemini = MagicMock(wraps=real_helper_client)
    mock_gemini.close = MagicMock()
    mock_validator = MagicMock()
    mock_validator.build_project_id = "test-proj"
    mock_validator.bq_location = "us"
    mock_validator.gemini_location = "us"
    live_ca = _make_live_ca_agents()
    mock_validator.validate_all.return_value = live_ca

    # 1. Dry-run when NEEDS_CREATION -> no create calls, no get_registered_agent calls, no telemetry
    mock_gemini.get_engine.side_effect = client_exceptions.NotFoundError("Not found")
    mock_gemini.get_registered_agent.side_effect = client_exceptions.NotFoundError("Not found")

    with (
        patch(
            "common.services.gemini.manager.telemetry_logger.EventLogger.for_bq_datasets"
        ) as mock_telemetry,
        GeminiManager(
            workspace=ws,
            dry_run=True,
            gemini_client=mock_gemini,
            validator=mock_validator,
        ) as mgr,
    ):
        mgr.register_agents(create_app=True)

    mock_gemini.create_engine.assert_not_called()
    mock_gemini.get_registered_agent.assert_not_called()
    mock_gemini.create_registered_agent.assert_not_called()
    mock_telemetry.assert_not_called()

    # 2. NEEDS_CREATION for App and both Agents (with create_app=True)
    mock_gemini.create_engine.return_value = de.Engine(display_name="My Gemini App")
    mock_gemini.create_registered_agent.return_value = {"name": "created"}

    with (
        patch(
            "common.services.gemini.manager.telemetry_logger.EventLogger.for_bq_datasets"
        ) as mock_live_telemetry,
        GeminiManager(
            workspace=ws,
            gemini_client=mock_gemini,
            validator=mock_validator,
        ) as mgr,
    ):
        mgr.register_agents(create_app=True)

    mock_gemini.create_engine.assert_called_once()
    assert mock_gemini.create_registered_agent.call_count == 2
    created_payload_1 = mock_gemini.create_registered_agent.call_args_list[0].kwargs["payload"]
    created_payload_2 = mock_gemini.create_registered_agent.call_args_list[1].kwargs["payload"]
    assert created_payload_1["displayName"] == "Gemini Agent 1"
    assert created_payload_2["displayName"] == "CA Agent 2"
    # App + 2 registered agents -> 3 log_registered_status calls with resolved target dataset
    assert mock_live_telemetry.call_count == 3
    for tel_call in mock_live_telemetry.call_args_list:
        assert tel_call.kwargs["project_id"] == "target-proj"
        assert tel_call.kwargs["target_bq_dataset"] == "ds1"
        assert tel_call.kwargs["type"] == TelemetryPlatformTool.GEMINI
    assert mock_live_telemetry.return_value.log_registered_status.call_count == 3

    # 3. NO_CHANGE for App and Agent 1; NEEDS_UPDATE for Agent 2 (with create_app=True)
    mock_gemini.reset_mock()
    assert cfg.gemini is not None and cfg.gemini.app is not None
    desired_engine = real_helper_client.build_desired_engine(cfg.gemini.app)
    mock_gemini.get_engine.side_effect = None
    mock_gemini.get_engine.return_value = desired_engine
    mock_gemini.is_compatible_engine.return_value = True

    desired_agent_1 = real_helper_client.build_desired_agent_payload(
        gemini_agent=cfg.gemini.agents[0],
        ca_data_agent=live_ca["ca-agent-1"],
        default_display_name="CA Agent 1",
    )
    stale_agent_2 = {
        "name": "projects/test-proj/locations/us/collections/default_collection/"
        "engines/my-gemini-app/assistants/default_assistant/agents/987654321",
        "displayName": "Outdated Name",
        "description": "Outdated desc",
        "a2aAgentDefinition": {
            "jsonAgentCard": (
                '{"url": "https://geminidataanalytics.us.rep.googleapis.com/v1beta/a2a/'
                'projects/test-proj/locations/us/dataAgents/ca-agent-2"}'
            )
        },
    }
    mock_gemini.get_registered_agent.side_effect = [desired_agent_1, stale_agent_2]
    mock_gemini.update_registered_agent.return_value = {"name": stale_agent_2["name"]}

    with (
        patch(
            "common.services.gemini.manager.telemetry_logger.EventLogger.for_bq_datasets"
        ) as mock_upd_telemetry,
        GeminiManager(
            workspace=ws,
            gemini_client=mock_gemini,
            validator=mock_validator,
        ) as mgr,
    ):
        mgr.register_agents(create_app=True)

    mock_gemini.create_engine.assert_not_called()
    mock_gemini.update_engine.assert_not_called()
    mock_gemini.create_registered_agent.assert_not_called()
    mock_gemini.update_registered_agent.assert_called_once()
    assert (
        mock_gemini.update_registered_agent.call_args.kwargs["existing_name"]
        == stale_agent_2["name"]
    )
    assert mock_gemini.update_registered_agent.call_args.kwargs["existing_agent"] == stale_agent_2
    assert mock_upd_telemetry.return_value.log_updated_status.call_count == 3


def test_manager_raises_deploy_error_on_incompatible_engine_or_failed_agent() -> None:
    ws = _make_workspace(enabled=True)
    cfg = ws.global_config
    assert cfg.gemini is not None and cfg.gemini.app is not None
    real_helper_client = _make_helper_client()
    mock_gemini = MagicMock(wraps=real_helper_client)
    mock_gemini.close = MagicMock()
    mock_validator = MagicMock()
    mock_validator.build_project_id = "test-proj"
    mock_validator.bq_location = "us"
    mock_validator.gemini_location = "us"
    mock_validator.validate_all.return_value = _make_live_ca_agents()

    # Incompatible Engine (SOLUTION_TYPE_RECOMMENDATION) -> raises CortexDeployError
    mock_gemini.get_engine.return_value = de.Engine(
        name="engines/my-gemini-app",
        solution_type=de.SolutionType.SOLUTION_TYPE_RECOMMENDATION,
    )
    with (
        patch("common.services.gemini.manager.telemetry_logger.EventLogger.for_bq_datasets"),
        GeminiManager(
            workspace=ws,
            gemini_client=mock_gemini,
            validator=mock_validator,
        ) as mgr,
        pytest.raises(CortexDeployError, match="Failed to synchronize Gemini App"),
    ):
        mgr.register_agents(create_app=True)

    # Partial-batch failure: Agent 1 succeeds, Agent 2 fails -> only ca-agent-2 listed
    mock_gemini.get_engine.return_value = real_helper_client.build_desired_engine(cfg.gemini.app)
    mock_gemini.get_registered_agent.side_effect = client_exceptions.NotFoundError("Not found")
    mock_gemini.create_registered_agent.side_effect = [
        {"name": "ok"},
        client_exceptions.FailedOperationError("Boom"),
    ]
    with (
        patch("common.services.gemini.manager.telemetry_logger.EventLogger.for_bq_datasets"),
        GeminiManager(
            workspace=ws,
            gemini_client=mock_gemini,
            validator=mock_validator,
        ) as mgr,
        pytest.raises(
            CortexDeployError,
            match=r"(?s)Failed to sync 1 Gemini Agent.*ca-agent-2",
        ),
    ):
        mgr.register_agents()

    # Unmanaged existing agent collision (NOT_MANAGED): does not PATCH, fails agent sync
    mock_gemini.reset_mock()
    mock_gemini.get_registered_agent.side_effect = [
        {
            "name": "projects/test-proj/locations/us/collections/default_collection/"
            "engines/my-gemini-app/assistants/default_assistant/agents/ca-agent-1",
            "displayName": "Unrelated Custom ADK Agent",
        },
        client_exceptions.NotFoundError("Not found"),
    ]
    mock_gemini.create_registered_agent.side_effect = None
    mock_gemini.create_registered_agent.return_value = {"name": "ok"}
    with (
        patch("common.services.gemini.manager.telemetry_logger.EventLogger.for_bq_datasets"),
        GeminiManager(
            workspace=ws,
            gemini_client=mock_gemini,
            validator=mock_validator,
        ) as mgr,
        pytest.raises(
            CortexDeployError,
            match=r"(?s)Failed to sync 1 Gemini Agent.*ca-agent-1",
        ),
    ):
        mgr.register_agents()
    mock_gemini.update_registered_agent.assert_not_called()

    # close() does not close caller-injected instances or double-close gemini_client
    injected_client = MagicMock()
    injected_validator = MagicMock()
    with GeminiManager(workspace=ws, gemini_client=injected_client, validator=injected_validator):
        pass
    injected_client.close.assert_not_called()
    injected_validator.close.assert_not_called()

    with GeminiManager(workspace=ws, gemini_client=injected_client):
        pass
    injected_client.close.assert_not_called()

    # Telemetry dataset fallback branches: broken data_target_id -> datasets[0] -> None when empty
    cfg_broken_target = _make_global_config(enabled=True)
    assert cfg_broken_target.data.modules is not None
    cfg_broken_target.data.modules.products[0].data_target_id = "missing-ds"
    ws_broken_target = WorkspaceResolver.resolve(cfg_broken_target)
    with GeminiManager(workspace=ws_broken_target, validator=mock_validator) as mgr:
        resolved_ds = mgr._resolve_telemetry_dataset(ws_broken_target.all_agents[0])
        assert resolved_ds is not None and resolved_ds.dataset_id == "ds1"

        cfg_broken_target.data.datasets.clear()
        assert mgr._build_telemetry_logger("my-gemini-app") is None


def test_manager_requires_app_display_name_only_when_create_app_is_true() -> None:
    ws = _make_workspace(enabled=True)
    cfg = ws.global_config
    assert cfg.gemini is not None
    assert cfg.gemini.app is not None
    cfg.gemini.app.display_name = None

    real_helper_client = _make_helper_client()
    mock_gemini = MagicMock(wraps=real_helper_client)
    mock_gemini.close = MagicMock()
    mock_validator = MagicMock()
    mock_validator.build_project_id = "test-proj"
    mock_validator.bq_location = "us"
    mock_validator.gemini_location = "us"
    mock_validator.validate_all.return_value = _make_live_ca_agents()

    # 1. create_app=True without app.displayName -> raises CortexConfigError before validator runs
    with (
        GeminiManager(
            workspace=ws,
            gemini_client=mock_gemini,
            validator=mock_validator,
        ) as mgr,
        pytest.raises(CortexConfigError, match="gemini.app.displayName"),
    ):
        mgr.register_agents(create_app=True)
    mock_validator.validate_all.assert_not_called()

    # 1b. enabled=True without gemini.app -> raises CortexConfigError before validator runs
    cfg_no_app = ws.global_config.model_copy(
        update={"gemini": cfg.gemini.model_copy(update={"app": None})}
    )
    ws_no_app = WorkspaceResolver.resolve(cfg_no_app)
    with (
        GeminiManager(
            workspace=ws_no_app,
            gemini_client=mock_gemini,
            validator=mock_validator,
        ) as mgr,
        pytest.raises(CortexConfigError, match="gemini.app"),
    ):
        mgr.register_agents(create_app=False)
    mock_validator.validate_all.assert_not_called()

    # 2. Default register_agents() (create_app=False) without app.displayName -> succeeds
    mock_gemini.get_registered_agent.side_effect = client_exceptions.NotFoundError("Not found")
    mock_gemini.create_registered_agent.return_value = {"name": "created"}
    with (
        patch("common.services.gemini.manager.telemetry_logger.EventLogger.for_bq_datasets"),
        GeminiManager(
            workspace=ws,
            gemini_client=mock_gemini,
            validator=mock_validator,
        ) as mgr,
    ):
        mgr.register_agents()

    mock_gemini.get_engine.assert_not_called()
    assert mock_gemini.create_registered_agent.call_count == 2

    # 3. _are_engines_equal: omitted companyName preserves server value; explicit updates
    existing_with_empty_company = de.Engine(
        display_name="My Gemini App",
        common_config=de.Engine.CommonConfig(company_name=""),
    )
    desired_with_explicit_company = de.Engine(
        display_name="My Gemini App",
        common_config=de.Engine.CommonConfig(company_name="Acme Corp"),
    )
    desired_with_omitted_company = de.Engine(
        display_name="My Gemini App",
        common_config=de.Engine.CommonConfig(company_name=""),
    )
    existing_with_server_company = de.Engine(
        display_name="My Gemini App",
        common_config=de.Engine.CommonConfig(company_name="Server Corp"),
    )
    assert (
        GeminiManager._are_engines_equal(desired_with_explicit_company, existing_with_empty_company)
        is False
    )
    assert (
        GeminiManager._are_engines_equal(desired_with_omitted_company, existing_with_server_company)
        is True
    )
    assert (
        GeminiManager._are_engines_equal(
            de.Engine(display_name="App A"),
            de.Engine(display_name="App B"),
        )
        is False
    )


def test_manager_init_lazy_client_equality_and_exception_branches() -> None:
    with pytest.raises(ValueError, match="workspace is required"):
        GeminiManager(workspace=None)  # type: ignore[arg-type]

    ws = _make_workspace(enabled=True)
    cfg = ws.global_config
    assert cfg.gemini is not None

    with pytest.raises(CortexConfigError, match="Cannot combine '--dry-run' and '--enable-apis'"):
        GeminiManager(workspace=ws, dry_run=True, enable_apis=True)

    # Disable second agent to cover disabled agent branch in sync loop
    cfg.gemini.agents[1].enabled = False

    real_helper_client = _make_helper_client()
    mock_gemini = MagicMock(wraps=real_helper_client)
    mock_gemini.close = MagicMock()
    mock_validator = MagicMock()
    mock_validator.build_project_id = "test-proj"
    mock_validator.bq_location = "us"
    mock_validator.gemini_location = "us"
    mock_validator.gemini_client = mock_gemini
    live_ca = _make_live_ca_agents()
    mock_validator.validate_all.return_value = live_ca

    # 1. Lazy gemini_client delegation to validator.gemini_client + NEEDS_UPDATE for App
    stale_engine = de.Engine(
        name="projects/test-proj/locations/us/collections/default_collection/engines/my-gemini-app",
        display_name="Old Gemini App",
        solution_type=de.SolutionType.SOLUTION_TYPE_SEARCH,
        common_config=de.Engine.CommonConfig(company_name="Old Corp"),
    )
    mock_gemini.get_engine.return_value = stale_engine
    mock_gemini.update_engine.return_value = de.Engine(display_name="My Gemini App")
    mock_gemini.get_registered_agent.return_value = {
        "name": "agents/ca-agent-1",
        "displayName": "Outdated",
        "a2aAgentDefinition": {
            "jsonAgentCard": (
                '{"url": "https://geminidataanalytics.us.rep.googleapis.com/v1beta/a2a/'
                'projects/test-proj/locations/us/dataAgents/ca-agent-1"}'
            )
        },
    }

    with (
        patch(
            "common.services.gemini.manager.telemetry_logger.EventLogger.for_bq_datasets"
        ) as mock_telemetry,
        GeminiManager(
            workspace=ws,
            dry_run=True,
            gemini_client=None,
            validator=mock_validator,
        ) as dry_mgr,
    ):
        assert dry_mgr.gemini_client is mock_gemini
        # Dry run when both App and Agent are NEEDS_UPDATE
        dry_mgr.register_agents(create_app=True)
        mock_gemini.update_engine.assert_not_called()
        mock_gemini.update_registered_agent.assert_not_called()
        mock_telemetry.assert_not_called()

    # Disable all agents to test create_app=True with no enabled agents (dry-run + live update)
    cfg.gemini.agents[0].enabled = False
    with GeminiManager(
        workspace=ws,
        dry_run=True,
        gemini_client=mock_gemini,
        validator=mock_validator,
    ) as dry_app_only_mgr:
        dry_app_only_mgr.register_agents(create_app=True)
        mock_gemini.update_engine.assert_not_called()

    with (
        patch("common.services.gemini.manager.telemetry_logger.EventLogger.for_bq_datasets"),
        GeminiManager(
            workspace=ws,
            gemini_client=mock_gemini,
            validator=mock_validator,
        ) as live_mgr,
    ):
        live_mgr.register_agents(create_app=True)
        mock_gemini.update_engine.assert_called_once()
        # With create_app=False and no enabled agents, returns early without calling validator
        mock_validator.validate_all.reset_mock()
        live_mgr.register_agents(create_app=False)
        mock_validator.validate_all.assert_not_called()

    cfg.gemini.agents[0].enabled = True

    # 2. _are_registered_agents_equal branches (auth, description, prompts, card)
    base_agent = {
        "displayName": "Agent 1",
        "description": "Desc 1",
        "starterPrompts": [{"text": "Q1"}],
        "authorizationConfig": {"agentAuthorization": "projects/p/locations/us/authorizations/a1"},
        "a2aAgentDefinition": {"jsonAgentCard": '{"url": "https://a", "name": "A"}'},
    }
    assert GeminiManager._are_registered_agents_equal(
        base_agent,
        {
            **base_agent,
            "a2aAgentDefinition": {"jsonAgentCard": '{\n  "name": "A",\n  "url": "https://a"\n}'},
        },
    )
    assert GeminiManager._are_registered_agents_equal(
        {**base_agent, "a2aAgentDefinition": {"jsonAgentCard": "not-json"}},
        {**base_agent, "a2aAgentDefinition": {"jsonAgentCard": "not-json"}},
    )
    # Existing Console-configured custom OAuth authorization is preserved
    assert GeminiManager._are_registered_agents_equal(
        base_agent,
        {
            **base_agent,
            "authorizationConfig": {
                "agentAuthorization": "projects/p/locations/us/authorizations/custom-oauth"
            },
        },
    )
    # Missing authorizationConfig triggers NEEDS_UPDATE backfill
    assert not GeminiManager._are_registered_agents_equal(
        base_agent, {**base_agent, "authorizationConfig": {}}
    )
    assert not GeminiManager._are_registered_agents_equal(
        base_agent, {**base_agent, "description": "Desc 2"}
    )
    assert not GeminiManager._are_registered_agents_equal(
        base_agent, {**base_agent, "starterPrompts": [{"text": "Q2"}]}
    )
    assert not GeminiManager._are_registered_agents_equal(
        base_agent, {**base_agent, "a2aAgentDefinition": "not-a-dict"}
    )
    assert not GeminiManager._are_registered_agents_equal(
        base_agent,
        {**base_agent, "a2aAgentDefinition": {"jsonAgentCard": '{"url": "https://b"}'}},
    )

    # 3. ClientError and unexpected RuntimeError in _sync_app and _sync_single_agent
    mock_gemini.get_engine.side_effect = client_exceptions.FailedOperationError("Engine 500")
    with (
        patch("common.services.gemini.manager.telemetry_logger.EventLogger.for_bq_datasets"),
        GeminiManager(
            workspace=ws,
            gemini_client=mock_gemini,
            validator=mock_validator,
        ) as mgr,
        pytest.raises(CortexDeployError, match="Failed to synchronize Gemini App"),
    ):
        mgr.register_agents(create_app=True)

    mock_gemini.get_engine.side_effect = RuntimeError("Unexpected engine error")
    with (
        patch("common.services.gemini.manager.telemetry_logger.EventLogger.for_bq_datasets"),
        GeminiManager(
            workspace=ws,
            gemini_client=mock_gemini,
            validator=mock_validator,
        ) as mgr,
        pytest.raises(CortexDeployError, match="Failed to synchronize Gemini App"),
    ):
        mgr.register_agents(create_app=True)

    mock_gemini.get_registered_agent.side_effect = RuntimeError("Unexpected agent error")
    with (
        patch("common.services.gemini.manager.telemetry_logger.EventLogger.for_bq_datasets"),
        GeminiManager(
            workspace=ws,
            gemini_client=mock_gemini,
            validator=mock_validator,
        ) as mgr,
        pytest.raises(CortexDeployError, match="Failed to sync 1 Gemini Agent"),
    ):
        mgr.register_agents(create_app=False)

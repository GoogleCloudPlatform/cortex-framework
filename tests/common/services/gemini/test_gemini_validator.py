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

"""Unit tests for GeminiPreFlightValidator and GcpEnvironmentChecker API checks."""

from unittest.mock import MagicMock

import pytest
from google.cloud import geminidataanalytics as gda

from common.clients.model import exception as client_exceptions
from common.errors import CortexGcpError
from common.schemas import config_schema, workspace_schema
from common.services.gcp_environment_checker import GcpEnvironmentChecker
from common.services.gemini.validator import GeminiPreFlightValidator
from common.services.workspace_resolver import WorkspaceResolver


def _build_global_config(
    *,
    build_project_id: str | None = "test-proj",
    bq_location: str = "US",
    ca_location: str | None = None,
    gemini_location: str | None = None,
) -> config_schema.GlobalConfig:
    return config_schema.GlobalConfig.model_validate(
        {
            "buildEnvironment": {"buildProjectId": build_project_id},
            "data": {
                "bigQueryLocation": bq_location,
                "datasets": [
                    {"id": "d1", "projectId": "test-proj", "datasetId": "ds1"},
                    {"id": "d2", "projectId": "raw-erp-proj", "datasetId": "raw_ds"},
                ],
                "modules": {},
            },
            "conversationalAnalytics": {
                "enabled": True,
                "location": ca_location,
                "agents": [
                    {
                        "agentId": "ca-agent-1",
                        "displayName": "CA Agent 1",
                        "inlineAgentSettings": {
                            "description": "Desc",
                            "dataProducts": [{"id": "prod-1"}],
                        },
                    }
                ],
            },
            "gemini": {
                "enabled": True,
                "app": {
                    "appId": "my-gemini-app",
                    "displayName": "My Gemini App",
                    "location": gemini_location,
                },
                "agents": [
                    {
                        "agentId": "ca-agent-1",
                    }
                ],
            },
        }
    )


def _build_workspace(
    *,
    build_project_id: str | None = "test-proj",
    bq_location: str = "US",
    ca_location: str | None = None,
    gemini_location: str | None = None,
) -> workspace_schema.ResolvedWorkspace:
    return WorkspaceResolver.resolve(
        _build_global_config(
            build_project_id=build_project_id,
            bq_location=bq_location,
            ca_location=ca_location,
            gemini_location=gemini_location,
        )
    )


def test_validate_all_checks_only_gemini_apis_on_build_project() -> None:
    """The validator checks only its own APIs on buildProjectId, skipping dataset projects."""
    ws = _build_workspace()
    default_apis = GcpEnvironmentChecker(config=ws.global_config)._get_required_apis()
    assert "discoveryengine.googleapis.com" not in default_apis.get("test-proj", set())
    assert "raw-erp-proj" in default_apis

    su_client = MagicMock()
    su_client.is_api_enabled.return_value = True
    validator = GeminiPreFlightValidator(
        workspace=ws,
        gemini_client=MagicMock(),
        ca_client=MagicMock(),
        env_checker=GcpEnvironmentChecker(config=ws.global_config, service_usage_client=su_client),
    )
    validator.validate_all(enabled_agents=[])

    checked = {(c.args[0], c.args[1]) for c in su_client.is_api_enabled.call_args_list}
    assert checked == {
        ("test-proj", "discoveryengine.googleapis.com"),
        ("test-proj", "geminidataanalytics.googleapis.com"),
    }


def test_validator_validate_all_success() -> None:
    ws = _build_workspace()
    mock_gemini = MagicMock()
    mock_ca = MagicMock()
    mock_env = MagicMock()

    published_agent = gda.DataAgent(
        name="projects/test-proj/locations/us/dataAgents/ca-agent-1",
        display_name="CA Agent 1",
        data_analytics_agent=gda.DataAnalyticsAgent(
            published_context=gda.Context(system_instruction="Test")
        ),
    )
    mock_ca.get_data_agent.return_value = published_agent

    validator = GeminiPreFlightValidator(
        workspace=ws,
        gemini_client=mock_gemini,
        ca_client=mock_ca,
        env_checker=mock_env,
    )
    live_agents = validator.validate_all()
    assert live_agents == {"ca-agent-1": published_agent}
    mock_env.ensure_apis_enabled.assert_called_once_with(
        {"test-proj": {"discoveryengine.googleapis.com", "geminidataanalytics.googleapis.com"}}
    )
    mock_gemini.validate_location_support.assert_called_once()
    mock_ca.get_data_agent.assert_called_once_with("ca-agent-1")


def test_validator_location_support_inferred_vs_explicit_errors() -> None:
    mock_gemini = MagicMock()
    mock_gemini.validate_location_support.side_effect = client_exceptions.IllegalArgumentError(
        "Unsupported region"
    )

    # 1. Inferred from data.bigQueryLocation
    ws_inferred = _build_workspace(bq_location="us-east4", gemini_location=None)
    validator_inferred = GeminiPreFlightValidator(
        workspace=ws_inferred,
        gemini_client=mock_gemini,
        ca_client=MagicMock(),
        env_checker=MagicMock(),
    )
    with pytest.raises(CortexGcpError, match="inferred from 'data.bigQueryLocation: us-east4'"):
        validator_inferred.validate_location_support()

    # 2. Explicitly configured in gemini.app.location
    ws_explicit = _build_workspace(bq_location="US", gemini_location="asia-northeast1")
    validator_explicit = GeminiPreFlightValidator(
        workspace=ws_explicit,
        gemini_client=mock_gemini,
        ca_client=MagicMock(),
        env_checker=MagicMock(),
    )
    with pytest.raises(CortexGcpError, match="configured in 'gemini.app.location'"):
        validator_explicit.validate_location_support()


def test_validator_missing_ca_agent_or_missing_published_context() -> None:
    ws = _build_workspace()
    mock_gemini = MagicMock()
    mock_ca = MagicMock()
    validator = GeminiPreFlightValidator(
        workspace=ws,
        gemini_client=mock_gemini,
        ca_client=mock_ca,
        env_checker=MagicMock(),
    )

    # Not found in GCP
    mock_ca.get_data_agent.side_effect = client_exceptions.NotFoundError("Not found")
    with pytest.raises(CortexGcpError, match="was not found in project 'test-proj'"):
        validator.validate_all()

    # Exists in GCP, but only staging_context is populated (no published_context)
    mock_ca.get_data_agent.side_effect = None
    mock_ca.get_data_agent.return_value = gda.DataAgent(
        name="projects/test-proj/locations/us/dataAgents/ca-agent-1",
        data_analytics_agent=gda.DataAnalyticsAgent(
            staging_context=gda.Context(system_instruction="Draft")
        ),
    )
    with pytest.raises(CortexGcpError, match="does not have a published context in GCP"):
        validator.validate_all()


def test_validator_ca_location_resolution() -> None:
    ws_default = _build_workspace(bq_location="EU", ca_location=None)
    validator_default = GeminiPreFlightValidator(
        workspace=ws_default,
        gemini_client=MagicMock(),
        ca_client=MagicMock(),
        env_checker=MagicMock(),
    )
    assert validator_default.ca_location == "eu"

    ws_override = _build_workspace(bq_location="EU", ca_location="global")
    validator_override = GeminiPreFlightValidator(
        workspace=ws_override,
        gemini_client=MagicMock(),
        ca_client=MagicMock(),
        env_checker=MagicMock(),
    )
    assert validator_override.ca_location == "global"


def test_validator_missing_build_project_lazy_clients_and_client_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from common.errors import CortexConfigError

    ws_no_proj = _build_workspace(build_project_id=None)
    validator_no_proj = GeminiPreFlightValidator(
        workspace=ws_no_proj,
        gemini_client=MagicMock(),
        ca_client=MagicMock(),
        env_checker=MagicMock(),
    )
    with pytest.raises(CortexConfigError, match="buildEnvironment.buildProjectId"):
        _ = validator_no_proj.build_project_id

    # Default GcpEnvironmentChecker wiring & dry_run + enable_apis conflict
    ws = _build_workspace()
    cfg = ws.global_config
    with pytest.raises(CortexConfigError, match="Cannot combine '--dry-run' and '--enable-apis'"):
        GeminiPreFlightValidator(workspace=ws, dry_run=True, enable_apis=True)
    with pytest.raises(CortexConfigError, match="Cannot combine '--dry-run' and '--enable-apis'"):
        GeminiPreFlightValidator(
            workspace=ws,
            dry_run=True,
            enable_apis=True,
            env_checker=MagicMock(),
        )

    default_validator = GeminiPreFlightValidator(workspace=ws, dry_run=True)
    assert isinstance(default_validator._env_checker, GcpEnvironmentChecker)
    assert default_validator._env_checker.dry_run is True

    # Lazy client initialization and context manager close()
    mock_gemini_cls = MagicMock()
    mock_ca_cls = MagicMock()
    monkeypatch.setattr(
        "common.services.gemini.validator.GeminiClient",
        mock_gemini_cls,
    )
    monkeypatch.setattr(
        "common.services.gemini.validator.ConversationalAnalyticsClient",
        mock_ca_cls,
    )
    with GeminiPreFlightValidator(workspace=ws, env_checker=MagicMock()) as validator_lazy:
        _ = validator_lazy.gemini_client
        _ = validator_lazy.ca_client
    mock_gemini_cls.return_value.close.assert_called_once()
    mock_ca_cls.return_value.close.assert_called_once()

    # ClientError on location support and CA agent lookup
    mock_gemini = MagicMock()
    mock_gemini.validate_location_support.side_effect = client_exceptions.FailedOperationError(
        "500"
    )
    mock_ca = MagicMock()
    mock_ca.get_data_agent.side_effect = client_exceptions.FailedOperationError("503")
    validator_err = GeminiPreFlightValidator(
        workspace=ws,
        gemini_client=mock_gemini,
        ca_client=mock_ca,
        env_checker=MagicMock(),
    )
    with pytest.raises(CortexGcpError, match="Failed to verify Gemini location"):
        validator_err.validate_location_support()

    with pytest.raises(CortexGcpError, match="Failed to verify Conversational Analytics DataAgent"):
        validator_err.validate_conversational_analytics_agents(cfg.gemini.agents)  # type: ignore[union-attr]

    # Empty enabled_agents returns empty dict without calling ca_client
    mock_ca.reset_mock()
    assert validator_err.validate_conversational_analytics_agents([]) == {}
    mock_ca.get_data_agent.assert_not_called()

    # Duplicate agent entries only query get_data_agent once, and gemini_location falls back
    mock_ca.side_effect = None
    mock_ca.get_data_agent.side_effect = None
    mock_ca.get_data_agent.return_value = gda.DataAgent(
        name="projects/test-proj/locations/us/dataAgents/ca-agent-1",
        data_analytics_agent=gda.DataAnalyticsAgent(
            published_context=gda.Context(system_instruction="Test")
        ),
    )
    agent_entry = cfg.gemini.agents[0]  # type: ignore[union-attr]
    deduped = validator_err.validate_conversational_analytics_agents([agent_entry, agent_entry])
    assert list(deduped.keys()) == ["ca-agent-1"]
    mock_ca.get_data_agent.assert_called_once_with("ca-agent-1")

    ws_without_gemini = WorkspaceResolver.resolve(cfg.model_copy(update={"gemini": None}))
    validator_no_gemini = GeminiPreFlightValidator(
        workspace=ws_without_gemini,
        gemini_client=mock_gemini,
        ca_client=mock_ca,
        env_checker=MagicMock(),
    )
    assert validator_no_gemini.gemini_location == "us"


def test_validator_existing_app_checks_when_create_app_is_false() -> None:
    ws = _build_workspace()
    mock_gemini = MagicMock()
    mock_ca = MagicMock()
    mock_ca.get_data_agent.return_value = gda.DataAgent(
        name="projects/test-proj/locations/us/dataAgents/ca-agent-1",
        data_analytics_agent=gda.DataAnalyticsAgent(
            published_context=gda.Context(system_instruction="Test")
        ),
    )
    validator = GeminiPreFlightValidator(
        workspace=ws,
        gemini_client=mock_gemini,
        ca_client=mock_ca,
        env_checker=MagicMock(),
    )

    # 1. Existing compatible App -> succeeds
    mock_gemini.get_engine.return_value = MagicMock()
    mock_gemini.is_compatible_engine.return_value = True
    validator.validate_all(create_app=False)
    mock_gemini.get_engine.assert_called_once_with(app_id="my-gemini-app")

    # 2. Missing App when create_app=False -> raises CortexGcpError with '--create-app' hint
    mock_gemini.get_engine.side_effect = client_exceptions.NotFoundError("Missing")
    with pytest.raises(CortexGcpError, match="--create-app"):
        validator.validate_all(create_app=False)

    # 3. ClientError during get_engine -> raises CortexGcpError
    mock_gemini.get_engine.side_effect = client_exceptions.FailedOperationError("503")
    with pytest.raises(CortexGcpError, match="Failed to verify Gemini App"):
        validator.validate_existing_app("my-gemini-app")

    # 4. Incompatible Engine solution type -> raises CortexGcpError
    mock_gemini.get_engine.side_effect = None
    mock_gemini.is_compatible_engine.return_value = False
    with pytest.raises(CortexGcpError, match="incompatible solution type"):
        validator.validate_existing_app("my-gemini-app")

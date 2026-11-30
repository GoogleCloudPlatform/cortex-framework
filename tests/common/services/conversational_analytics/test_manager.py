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

"""Unit tests for ConversationalAgentManager and CLI tool."""

import copy
import dataclasses
from unittest.mock import MagicMock, patch

import pytest
from google.cloud import geminidataanalytics as gda

from common.clients.conversational_analytics import ConversationalAnalyticsClient
from common.clients.model import exception as client_exceptions
from common.errors import CortexConfigError, CortexDeployError
from common.schemas.enums import AgentContextVersion, AgentSyncAction
from common.services.conversational_analytics.context_builder import AgentContextBuilder
from common.services.conversational_analytics.manager import ConversationalAgentManager
from tests.common.services.conversational_analytics.test_context_builder import (
    load_sample_workspace,
)


def test_manager_creates_agent_when_not_found() -> None:
    workspace, _ = load_sample_workspace()
    mock_client = MagicMock(spec=ConversationalAnalyticsClient)
    mock_client.get_data_agent.side_effect = client_exceptions.NotFoundError("Not found")
    mock_client.create_data_agent.return_value = gda.DataAgent(display_name="SAP Customer Copilot")

    mock_validator = MagicMock()
    mock_validator.validate_all.return_value = True

    agent_manager = ConversationalAgentManager(
        workspace=workspace,
        client=mock_client,
        validator=mock_validator,
    )
    agent_manager.sync_agents()

    mock_validator.validate_all.assert_called_once()
    mock_client.create_data_agent.assert_called_once()
    mock_client.update_data_agent.assert_not_called()


def test_manager_skips_when_no_change() -> None:
    workspace, _ = load_sample_workspace()
    builder = AgentContextBuilder(workspace=workspace)
    desired = builder.build_data_agent(workspace.agents[0])

    mock_client = MagicMock(spec=ConversationalAnalyticsClient)
    mock_client.get_data_agent.return_value = desired
    mock_client.is_managed_data_agent.return_value = True

    mock_validator = MagicMock()
    mock_validator.validate_all.return_value = True

    agent_manager = ConversationalAgentManager(
        workspace=workspace,
        client=mock_client,
        context_builder=builder,
        validator=mock_validator,
    )
    action, _ = agent_manager._resolve_agent_sync_action("sap-customer-agent", desired, mock_client)
    assert action == AgentSyncAction.NO_CHANGE

    agent_manager.sync_agents()
    mock_client.create_data_agent.assert_not_called()
    mock_client.update_data_agent.assert_not_called()


def test_manager_updates_when_managed_agent_drifts() -> None:
    workspace, _ = load_sample_workspace()
    builder = AgentContextBuilder(workspace=workspace)
    desired = builder.build_data_agent(workspace.agents[0])

    existing = copy.deepcopy(desired)
    existing.description = "Old outdated description"

    mock_client = MagicMock(spec=ConversationalAnalyticsClient)
    mock_client.get_data_agent.return_value = existing
    mock_client.is_managed_data_agent.return_value = True
    mock_client.update_data_agent.return_value = desired

    mock_validator = MagicMock()
    mock_validator.validate_all.return_value = True

    agent_manager = ConversationalAgentManager(
        workspace=workspace,
        client=mock_client,
        context_builder=builder,
        validator=mock_validator,
    )
    action, _ = agent_manager._resolve_agent_sync_action("sap-customer-agent", desired, mock_client)
    assert action == AgentSyncAction.NEEDS_UPDATE

    agent_manager.sync_agents()
    mock_client.update_data_agent.assert_called_once_with(data_agent=desired)

    # Also verify label drift triggers NEEDS_UPDATE
    existing_label_drift = copy.deepcopy(desired)
    existing_label_drift.labels["environment"] = "old-env"
    mock_client.get_data_agent.return_value = existing_label_drift
    assert (
        agent_manager._resolve_agent_sync_action("sap-customer-agent", desired, mock_client)[0]
        == AgentSyncAction.NEEDS_UPDATE
    )


def test_manager_preserves_existing_user_labels_on_sync_and_update() -> None:
    workspace, _ = load_sample_workspace()
    builder = AgentContextBuilder(workspace=workspace)
    desired = builder.build_data_agent(workspace.agents[0])

    existing_with_user_label = copy.deepcopy(desired)
    existing_with_user_label.labels["user-team"] = "finops"

    mock_client = MagicMock(spec=ConversationalAnalyticsClient)
    mock_client.get_data_agent.return_value = existing_with_user_label
    mock_client.is_managed_data_agent.return_value = True

    mock_validator = MagicMock()
    mock_validator.validate_all.return_value = True

    agent_manager = ConversationalAgentManager(
        workspace=workspace,
        client=mock_client,
        context_builder=builder,
        validator=mock_validator,
    )
    # Non-managed user labels do not trigger drift
    assert (
        agent_manager._resolve_agent_sync_action("sap-customer-agent", desired, mock_client)[0]
        == AgentSyncAction.NO_CHANGE
    )

    # When another field drifts, update_data_agent preserves existing user labels
    drifted = copy.deepcopy(existing_with_user_label)
    drifted.description = "Stale description"
    mock_client.get_data_agent.return_value = drifted
    mock_client.update_data_agent.return_value = desired

    agent_manager.sync_agents()
    mock_client.update_data_agent.assert_called_once()
    updated_payload = mock_client.update_data_agent.call_args.kwargs["data_agent"]
    assert updated_payload.labels["user-team"] == "finops"
    assert updated_payload.labels["domain"] == "sap"
    assert updated_payload.labels["environment"] == "test"


def test_manager_skips_unmanaged_agent() -> None:
    workspace, _ = load_sample_workspace()
    builder = AgentContextBuilder(workspace=workspace)
    desired = builder.build_data_agent(workspace.agents[0])

    mock_client = MagicMock(spec=ConversationalAnalyticsClient)
    mock_client.get_data_agent.return_value = desired
    mock_client.is_managed_data_agent.return_value = False

    mock_validator = MagicMock()
    mock_validator.validate_all.return_value = True

    agent_manager = ConversationalAgentManager(
        workspace=workspace,
        client=mock_client,
        context_builder=builder,
        validator=mock_validator,
    )
    action, _ = agent_manager._resolve_agent_sync_action("sap-customer-agent", desired, mock_client)
    assert action == AgentSyncAction.NOT_MANAGED

    agent_manager.sync_agents()
    mock_client.create_data_agent.assert_not_called()
    mock_client.update_data_agent.assert_not_called()


def test_manager_raises_deploy_error_on_client_failure() -> None:
    workspace, _ = load_sample_workspace()
    mock_client = MagicMock(spec=ConversationalAnalyticsClient)
    mock_client.get_data_agent.side_effect = client_exceptions.FailedOperationError("API error")

    mock_validator = MagicMock()
    mock_validator.validate_all.return_value = True

    agent_manager = ConversationalAgentManager(
        workspace=workspace,
        client=mock_client,
        validator=mock_validator,
    )
    with pytest.raises(CortexDeployError, match="Failed to sync 1"):
        agent_manager.sync_agents()


def test_manager_early_return_when_disabled_or_no_enabled_agents() -> None:
    workspace, _ = load_sample_workspace()
    mock_client = MagicMock(spec=ConversationalAnalyticsClient)
    mock_validator = MagicMock()
    assert workspace.global_config.conversational_analytics is not None

    # Case 1: All agents disabled
    no_agents_ws = dataclasses.replace(workspace, agents=())
    with ConversationalAgentManager(
        workspace=no_agents_ws,
        client=mock_client,
        validator=mock_validator,
    ) as mgr:
        mgr.sync_agents()
    mock_validator.validate_all.assert_not_called()
    mock_client.close.assert_called_once()

    # Case 2: Conversational Analytics disabled
    workspace.global_config.conversational_analytics.enabled = False
    mgr.sync_agents()
    mock_validator.validate_all.assert_not_called()


def test_are_contexts_equal_detects_field_differences() -> None:
    workspace, _ = load_sample_workspace()
    builder = AgentContextBuilder(workspace=workspace)
    base_agent = builder.build_data_agent(workspace.agents[0])
    base_ctx = base_agent.data_analytics_agent.published_context

    for mutator in [
        lambda c: setattr(c, "system_instruction", "different"),
        lambda c: c.datasource_references.bq.table_references.pop(),
        lambda c: c.schema_relationships.pop(),
        lambda c: c.example_queries.pop(),
        lambda c: c.glossary_terms.pop(),
        lambda c: setattr(c.options.analysis.python, "enabled", False),
        lambda c: setattr(c.options.datasource, "big_query_max_billed_bytes", 999),
    ]:
        cloned = copy.deepcopy(base_ctx)
        mutator(cloned)
        assert ConversationalAgentManager._are_contexts_equal(base_ctx, cloned) is False


def test_manager_init_validation_and_staging_equality(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(ValueError, match="workspace is required"):
        ConversationalAgentManager(workspace=None)  # type: ignore[arg-type]

    workspace, _ = load_sample_workspace()
    with pytest.raises(CortexConfigError, match="Cannot combine '--dry-run' and '--enable-apis'"):
        ConversationalAgentManager(
            workspace=workspace,
            enable_apis=True,
            dry_run=True,
        )

    builder = AgentContextBuilder(workspace=workspace)

    # Staging context comparison
    workspace.agents[0].config.context_version = AgentContextVersion.STAGING
    staging_agent = builder.build_data_agent(workspace.agents[0])
    assert ConversationalAgentManager._are_agents_equal(staging_agent, staging_agent) is True

    # Lazy client creation, sharing with default validator, and unexpected exception handling
    created_clients: list[MagicMock] = []

    def _make_client(**kwargs: object) -> MagicMock:
        c = MagicMock(spec=ConversationalAnalyticsClient)
        c.get_data_agent.side_effect = RuntimeError("Unexpected runtime bug")
        created_clients.append(c)
        return c

    monkeypatch.setattr(
        "common.services.conversational_analytics.manager.ConversationalAnalyticsClient",
        _make_client,
    )
    mgr = ConversationalAgentManager(workspace=workspace)
    monkeypatch.setattr(
        mgr._validator,
        "validate_all",
        lambda enabled_agents=None: True,
    )
    with pytest.raises(CortexDeployError, match="Failed to sync 1"):
        mgr.sync_agents()
    assert len(created_clients) == 1
    assert mgr._validator.ca_client is created_clients[0]
    mgr.close()
    created_clients[0].close.assert_called_once()


def test_manager_dry_run_skips_create_and_update() -> None:
    workspace, _ = load_sample_workspace()
    builder = AgentContextBuilder(workspace=workspace)
    desired = builder.build_data_agent(workspace.agents[0])

    mock_client = MagicMock(spec=ConversationalAnalyticsClient)
    mock_validator = MagicMock()
    mock_validator.validate_all.return_value = True

    with patch(
        "common.services.conversational_analytics.manager.telemetry_logger.EventLogger.for_bq_datasets"
    ) as mock_telemetry:
        # 1. NEEDS_CREATION via dry_run=True parameter
        mock_client.get_data_agent.side_effect = client_exceptions.NotFoundError("Not found")
        agent_manager = ConversationalAgentManager(
            workspace=workspace,
            dry_run=True,
            client=mock_client,
            context_builder=builder,
            validator=mock_validator,
        )
        agent_manager.sync_agents()
        mock_validator.validate_all.assert_called_once()
        mock_client.get_data_agent.assert_called_once_with(agent_id="sap-customer-agent")
        mock_client.create_data_agent.assert_not_called()
        mock_client.update_data_agent.assert_not_called()
        mock_telemetry.assert_not_called()

        # 2. NEEDS_UPDATE in dry-run mode
        mock_validator.reset_mock()
        mock_client.reset_mock()
        existing = copy.deepcopy(desired)
        existing.description = "Outdated description"
        mock_client.get_data_agent.side_effect = None
        mock_client.get_data_agent.return_value = existing
        mock_client.is_managed_data_agent.return_value = True

        agent_manager.sync_agents()
        mock_validator.validate_all.assert_called_once()
        mock_client.get_data_agent.assert_called_once_with(agent_id="sap-customer-agent")
        mock_client.create_data_agent.assert_not_called()
        mock_client.update_data_agent.assert_not_called()
        mock_telemetry.assert_not_called()

        # 3. NO_CHANGE in dry-run mode
        mock_validator.reset_mock()
        mock_client.reset_mock()
        mock_client.get_data_agent.return_value = desired
        mock_client.is_managed_data_agent.return_value = True
        agent_manager.sync_agents()
        mock_validator.validate_all.assert_called_once()
        mock_client.create_data_agent.assert_not_called()
        mock_client.update_data_agent.assert_not_called()
        mock_telemetry.assert_not_called()

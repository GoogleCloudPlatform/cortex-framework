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

"""Unit tests for AgentPreFlightValidator and GcpEnvironmentChecker API checks."""

from unittest.mock import MagicMock, patch

import pytest
from google.api_core import exceptions as api_exceptions

from common.clients.model import exception as client_exceptions
from common.errors import CortexConfigError, CortexGcpError
from common.schemas.agent_settings_schema import (
    MAX_CONVERSATIONAL_ANALYTICS_BILLED_BYTES,
    QueryParameterConfig,
)
from common.services.conversational_analytics.validator import (
    AgentPreFlightValidator,
    build_dry_run_query_parameters,
)
from common.services.gcp_environment_checker import GcpEnvironmentChecker
from tests.common.services.conversational_analytics.test_context_builder import (
    load_sample_workspace,
)

_EXPECTED_APIS = {
    "build-proj": {
        "geminidataanalytics.googleapis.com",
        "cloudaicompanion.googleapis.com",
        "bigquery.googleapis.com",
    }
}


def test_validator_checks_only_conversational_analytics_apis_on_build_project() -> None:
    """The validator checks only its own APIs on buildProjectId, not unrelated dataset projects."""
    workspace, _ = load_sample_workspace()

    default_checker = GcpEnvironmentChecker(config=workspace.global_config)
    assert "build-proj" not in default_checker._get_required_apis()

    su_client = MagicMock()
    su_client.is_api_enabled.return_value = True
    mock_bq_manager = MagicMock()
    mock_bq_manager.get_dataset.return_value = MagicMock()
    mock_bq_manager.validate_tables_existence.return_value = []
    dry_run_job = MagicMock(total_bytes_processed=1024)
    mock_bq_manager.get_client.return_value.query.return_value = dry_run_job

    validator = AgentPreFlightValidator(
        workspace=workspace,
        bq_manager=mock_bq_manager,
        env_checker=GcpEnvironmentChecker(
            config=workspace.global_config,
            service_usage_client=su_client,
        ),
        ca_client=MagicMock(),
    )
    assert validator.validate_all() is True

    checked = {(c.args[0], c.args[1]) for c in su_client.is_api_enabled.call_args_list}
    assert checked == {("build-proj", api) for api in _EXPECTED_APIS["build-proj"]}


def test_validator_passes_when_all_dependencies_and_dry_run_succeed() -> None:
    workspace, _ = load_sample_workspace()
    mock_bq_manager = MagicMock()
    mock_bq_manager.get_dataset.return_value = MagicMock()
    mock_bq_manager.validate_tables_existence.return_value = []

    mock_bq_client = MagicMock()
    dry_run_job = MagicMock()
    dry_run_job.total_bytes_processed = 1024
    mock_bq_client.query.return_value = dry_run_job
    mock_bq_manager.get_client.return_value = mock_bq_client

    mock_env_checker = MagicMock()
    mock_env_checker.ensure_apis_enabled.return_value = True
    mock_ca_client = MagicMock()

    validator = AgentPreFlightValidator(
        workspace=workspace,
        bq_manager=mock_bq_manager,
        env_checker=mock_env_checker,
        ca_client=mock_ca_client,
    )
    assert validator.validate_all() is True
    mock_env_checker.ensure_apis_enabled.assert_called_once_with(_EXPECTED_APIS)
    mock_ca_client.validate_location.assert_called_once()
    mock_bq_manager.validate_tables_existence.assert_called_once_with(
        project_id="data-proj",
        dataset_id="sap_prod",
        table_ids=("addresses", "customers"),
    )
    mock_bq_client.query.assert_called_once()


def test_validator_fails_fast_on_unsupported_or_unavailable_location() -> None:
    workspace, _ = load_sample_workspace()
    global_config = workspace.global_config
    global_config.data.big_query_location = "us-central1"

    mock_ca_client = MagicMock()
    mock_ca_client.validate_location.side_effect = client_exceptions.IllegalArgumentError(
        "Location 'us-central1' is not supported"
    )
    validator = AgentPreFlightValidator(
        workspace=workspace,
        bq_manager=MagicMock(),
        env_checker=MagicMock(),
        ca_client=mock_ca_client,
    )
    with pytest.raises(
        CortexGcpError,
        match="Conversational Analytics location 'us-central1' is not supported or available",
    ):
        validator.validate_all()

    mock_ca_client.validate_location.side_effect = client_exceptions.FailedOperationError(
        "Permission denied"
    )
    with pytest.raises(
        CortexGcpError,
        match="Failed to validate Conversational Analytics location 'us-central1'",
    ):
        validator.validate_all()

    # Verify default client creation and cleanup for both single-region and multi-region ('eu')
    with patch(
        "common.services.conversational_analytics.validator.ConversationalAnalyticsClient"
    ) as mock_ca_cls:
        owned_client = MagicMock()
        mock_ca_cls.return_value = owned_client
        validator_owned = AgentPreFlightValidator(
            workspace=workspace,
            bq_manager=MagicMock(),
            env_checker=MagicMock(),
        )
        validator_owned.validate_location()
        mock_ca_cls.assert_called_once_with(project_id="build-proj", location="us-central1")
        owned_client.validate_location.assert_called_once()
        owned_client.close.assert_called_once()

        mock_ca_cls.reset_mock()
        owned_client.reset_mock()
        assert global_config.conversational_analytics is not None
        global_config.conversational_analytics.location = "eu"
        validator_owned.validate_location()
        mock_ca_cls.assert_called_once_with(project_id="build-proj", location="eu")
        owned_client.validate_location.assert_called_once()
        owned_client.close.assert_called_once()

        # Verify ca_client property reuses the shared client without closing it in validate_location
        shared_client = MagicMock()
        validator_owned.ca_client = shared_client
        assert validator_owned.ca_client is shared_client
        validator_owned.validate_location()
        shared_client.validate_location.assert_called_once()
        shared_client.close.assert_not_called()

    with pytest.raises(CortexConfigError, match="Cannot combine '--dry-run' and '--enable-apis'"):
        AgentPreFlightValidator(
            workspace=workspace,
            enable_apis=True,
            dry_run=True,
        )

    # Verify dry_run=True puts GcpEnvironmentChecker into non-interactive check-only mode
    validator_dry_run = AgentPreFlightValidator(
        workspace=workspace,
        dry_run=True,
        bq_manager=MagicMock(),
    )
    assert validator_dry_run._env_checker.dry_run is True
    mock_su = MagicMock()
    mock_su.is_api_enabled.return_value = False
    validator_dry_run._env_checker._service_usage_client = mock_su
    with (
        patch("builtins.input") as mock_input,
        pytest.raises(CortexGcpError, match="are required but not enabled"),
    ):
        validator_dry_run._env_checker.validate_apis()
    mock_input.assert_not_called()
    mock_su.enable_api.assert_not_called()


def test_validator_fails_fast_on_missing_dataset() -> None:
    workspace, _ = load_sample_workspace()
    mock_bq_manager = MagicMock()
    mock_bq_manager.get_dataset.return_value = None
    mock_env_checker = MagicMock()

    validator = AgentPreFlightValidator(
        workspace=workspace,
        bq_manager=mock_bq_manager,
        env_checker=mock_env_checker,
        ca_client=MagicMock(),
    )
    with pytest.raises(
        CortexGcpError, match="Required BigQuery dataset 'data-proj.sap_prod' does not exist"
    ):
        validator.validate_all()


def test_validator_fails_fast_on_missing_tables() -> None:
    workspace, _ = load_sample_workspace()
    mock_bq_manager = MagicMock()
    mock_bq_manager.get_dataset.return_value = MagicMock()
    mock_bq_manager.validate_tables_existence.return_value = ["customers"]
    mock_env_checker = MagicMock()

    validator = AgentPreFlightValidator(
        workspace=workspace,
        bq_manager=mock_bq_manager,
        env_checker=mock_env_checker,
        ca_client=MagicMock(),
    )
    with pytest.raises(CortexGcpError, match="Required BigQuery tables/views are missing"):
        validator.validate_all()

    # ClientError during validate_tables_existence also raises CortexGcpError
    mock_bq_manager.validate_tables_existence.side_effect = client_exceptions.FailedOperationError(
        "BQ error"
    )
    with pytest.raises(CortexGcpError, match="Failed to verify tables in BigQuery dataset"):
        validator.validate_all()


def test_validator_fails_fast_on_empty_resolved_product_tables() -> None:
    workspace, _ = load_sample_workspace()
    mock_context_builder = MagicMock()
    mock_context_builder.location = "us"
    mock_context_builder.resolve_product_tables.return_value = []

    validator = AgentPreFlightValidator(
        workspace=workspace,
        bq_manager=MagicMock(),
        env_checker=MagicMock(),
        context_builder=mock_context_builder,
        ca_client=MagicMock(),
    )
    with pytest.raises(CortexConfigError, match="no enabled tables were resolved"):
        validator.validate_all()


def test_validator_fails_fast_when_dry_run_exceeds_500gb_limit() -> None:
    workspace, _ = load_sample_workspace()
    mock_bq_manager = MagicMock()
    mock_bq_manager.get_dataset.return_value = MagicMock()
    mock_bq_manager.validate_tables_existence.return_value = []

    mock_bq_client = MagicMock()
    dry_run_job = MagicMock()
    dry_run_job.total_bytes_processed = MAX_CONVERSATIONAL_ANALYTICS_BILLED_BYTES + 1
    mock_bq_client.query.return_value = dry_run_job
    mock_bq_manager.get_client.return_value = mock_bq_client
    mock_env_checker = MagicMock()

    validator = AgentPreFlightValidator(
        workspace=workspace,
        bq_manager=mock_bq_manager,
        env_checker=mock_env_checker,
        ca_client=MagicMock(),
    )
    with pytest.raises(CortexGcpError, match="exceeding the configured limit"):
        validator.validate_all()


def test_build_dry_run_query_parameters_and_dry_run_api_errors() -> None:
    params = build_dry_run_query_parameters(
        [
            QueryParameterConfig(name="p_str", data_type="STRING"),
            QueryParameterConfig(name="p_int", data_type="INT64"),
            QueryParameterConfig(name="p_date", data_type="DATE"),
        ]
    )
    assert len(params) == 3
    assert params[0].name == "p_str"
    assert params[1].value == 1

    workspace, _ = load_sample_workspace()
    mock_bq_manager = MagicMock()
    mock_bq_manager.get_dataset.return_value = MagicMock()
    mock_bq_manager.validate_tables_existence.return_value = []
    mock_bq_client = MagicMock()
    mock_bq_client.query.side_effect = api_exceptions.BadRequest("Syntax error in SQL")
    mock_bq_manager.get_client.return_value = mock_bq_client

    validator = AgentPreFlightValidator(
        workspace=workspace,
        bq_manager=mock_bq_manager,
        env_checker=MagicMock(),
        ca_client=MagicMock(),
    )
    with pytest.raises(CortexGcpError, match="BigQuery dry-run validation failed"):
        validator.validate_all()


def test_validator_reports_a_rejected_dataset_lookup_as_gcp_error() -> None:
    """A dataset lookup that BigQuery rejects fails with a CortexGcpError naming the dataset."""
    workspace, _ = load_sample_workspace()
    mock_bq_manager = MagicMock()
    mock_bq_manager.get_dataset.side_effect = api_exceptions.Forbidden(
        "BigQuery API has not been used in project data-proj before or it is disabled."
    )
    validator = AgentPreFlightValidator(
        workspace=workspace,
        bq_manager=mock_bq_manager,
        env_checker=MagicMock(),
        ca_client=MagicMock(),
    )

    with pytest.raises(CortexGcpError, match=r"Failed to verify BigQuery dataset 'data-proj\."):
        validator.validate_all()

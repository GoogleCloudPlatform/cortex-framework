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

"""Read-only pre-flight validator for Conversational Analytics Data Agents."""

import logging
import types
from collections.abc import Mapping, Sequence
from typing import Any, Final

from google.api_core import exceptions as api_exceptions
from google.cloud import bigquery as gcp_bigquery

from common.clients.bq import bigquery
from common.clients.conversational_analytics import ConversationalAnalyticsClient
from common.clients.model import exception as client_exceptions
from common.errors import CortexConfigError, CortexGcpError
from common.schemas import workspace_schema
from common.schemas.agent_settings_schema import (
    MAX_CONVERSATIONAL_ANALYTICS_BILLED_BYTES,
    QueryParameterConfig,
)
from common.services.conversational_analytics.context_builder import AgentContextBuilder
from common.services.gcp_environment_checker import GcpEnvironmentChecker

logger = logging.getLogger(__name__)

_REQUIRED_APIS: Final[frozenset[str]] = frozenset(
    {
        "geminidataanalytics.googleapis.com",
        "cloudaicompanion.googleapis.com",
        "bigquery.googleapis.com",
    }
)

_DUMMY_PARAMETER_VALUES: Final[Mapping[str, Any]] = types.MappingProxyType(
    {
        "STRING": "sample",
        "INT64": 1,
        "FLOAT64": 1.0,
        "NUMERIC": 1,
        "BIGNUMERIC": 1,
        "BOOL": True,
        "DATE": "2025-01-01",
        "DATETIME": "2025-01-01 00:00:00",
        "TIME": "00:00:00",
        "TIMESTAMP": "2025-01-01T00:00:00Z",
        "BYTES": b"sample",
        "GEOGRAPHY": "POINT(0 0)",
        "JSON": "{}",
    }
)


def build_dry_run_query_parameters(
    parameters: Sequence[QueryParameterConfig],
) -> list[gcp_bigquery.ScalarQueryParameter]:
    """Builds BigQuery ScalarQueryParameters with dummy values for dry-run validation.

    Args:
        parameters: Sequence of QueryParameterConfig definitions from a golden query.

    Returns:
        List of BigQuery ScalarQueryParameter instances populated with type-appropriate defaults.
    """
    result: list[gcp_bigquery.ScalarQueryParameter] = []
    for param in parameters:
        dtype = param.data_type.upper()
        dummy_val = _DUMMY_PARAMETER_VALUES.get(dtype, "sample")
        result.append(gcp_bigquery.ScalarQueryParameter(param.name, dtype, dummy_val))
    return result


class AgentPreFlightValidator:
    """Executes read-only pre-flight checks before provisioning or updating Data Agents.

    Verifies:
    1. The GCP APIs in `_REQUIRED_APIS` are enabled in the build project.
    2. The target Conversational Analytics location exists and is available in the API.
    3. All referenced BigQuery datasets and tables/views exist in BigQuery.
    4. All `goldenQueries` pass a zero-cost BigQuery Dry-Run (`dry_run=True`) and stay within
       the agent's configured `options.maxBilledBytes` limit (capped at the 500 GB API limit).
    """

    def __init__(
        self,
        workspace: workspace_schema.ResolvedWorkspace,
        enable_apis: bool = False,
        dry_run: bool = False,
        bq_manager: bigquery.BigQueryManager | None = None,
        context_builder: AgentContextBuilder | None = None,
        env_checker: GcpEnvironmentChecker | None = None,
        ca_client: ConversationalAnalyticsClient | None = None,
    ) -> None:
        """Initializes the AgentPreFlightValidator.

        Args:
            workspace: Offline-resolved workspace semantic IR.
            enable_apis: Whether to auto-enable missing GCP APIs.
            dry_run: Whether to run in strictly check-only, non-interactive dry-run mode.
            bq_manager: Optional injected BigQueryManager.
            context_builder: Optional injected AgentContextBuilder.
            env_checker: Optional injected GcpEnvironmentChecker.
            ca_client: Optional injected ConversationalAnalyticsClient.
        """
        GcpEnvironmentChecker.validate_dry_run_options(
            dry_run=dry_run,
            enable_apis=enable_apis,
        )
        self._workspace = workspace
        self._global_config = workspace.global_config
        self._bq_manager = bq_manager or bigquery.BigQueryManager()
        self._context_builder = context_builder or AgentContextBuilder(workspace=workspace)
        self._env_checker = env_checker or GcpEnvironmentChecker(
            config=self._global_config,
            enable_apis=enable_apis,
            bq_manager=self._bq_manager,
            dry_run=dry_run,
        )
        self.ca_client: ConversationalAnalyticsClient | None = ca_client

    def validate_all(
        self,
        enabled_agents: Sequence[workspace_schema.ResolvedAgent] | None = None,
    ) -> bool:
        """Runs all read-only pre-flight checks for enabled Conversational Analytics agents."""
        if enabled_agents is None:
            ca_config = self._global_config.conversational_analytics
            enabled_agents = self._workspace.agents if (ca_config and ca_config.enabled) else ()

        build_project_id = self._context_builder.build_project_id

        logger.info(
            "Validating required GCP APIs in project '%s' (%s)...",
            build_project_id,
            ", ".join(sorted(_REQUIRED_APIS)),
        )
        self._env_checker.ensure_apis_enabled({build_project_id: _REQUIRED_APIS})

        self.validate_location()

        logger.info(
            "Pre-check validation: Verifying required Data Products and BigQuery "
            "datasets/tables exist..."
        )
        self.validate_datasets_and_tables(enabled_agents)

        logger.info("Executing zero-cost BigQuery Dry-Run validation on golden queries...")
        self.validate_golden_queries(enabled_agents)

        return True

    def validate_location(self) -> None:
        """Verifies that the target Conversational Analytics location is available in GCP.

        Raises:
            CortexGcpError: If the target location is unsupported, unavailable, or fails
                validation against the Gemini Data Analytics API.
        """
        build_project_id = self._context_builder.build_project_id
        location = self._context_builder.location
        endpoint = ConversationalAnalyticsClient.resolve_api_endpoint(location)
        logger.info(
            "Validating Conversational Analytics location '%s' (endpoint '%s')...",
            location,
            endpoint,
        )
        owns_client = self.ca_client is None
        client = self.ca_client or ConversationalAnalyticsClient(
            project_id=build_project_id,
            location=location,
        )
        try:
            client.validate_location()
        except client_exceptions.IllegalArgumentError as e:
            raise CortexGcpError(
                f"Conversational Analytics location '{location}' is not supported or available "
                f"at endpoint '{endpoint}': {e}",
                hint=(
                    "Set 'conversationalAnalytics -> location' in config.yaml to a supported "
                    "Conversational Analytics location (for example: 'global', 'us', 'eu', "
                    "'us-east4', or 'europe-west2')."
                ),
            ) from e
        except client_exceptions.ClientError as e:
            raise CortexGcpError(
                f"Failed to validate Conversational Analytics location '{location}' in project "
                f"'{build_project_id}': {e}",
                hint=(
                    "Verify that 'geminidataanalytics.googleapis.com' is enabled and that "
                    "'conversationalAnalytics -> location' (or 'data -> bigQueryLocation') is "
                    "valid."
                ),
            ) from e
        finally:
            if owns_client:
                client.close()

    def validate_datasets_and_tables(
        self,
        enabled_agents: Sequence[workspace_schema.ResolvedAgent],
    ) -> None:
        """Verifies that all datasets and tables/views referenced by enabled agents exist in BQ."""
        required_tables_by_dataset: dict[tuple[str, str], set[str]] = {}

        for agent in enabled_agents:
            settings = agent.settings

            for dp_ref in settings.data_products:
                target_ds = self._context_builder.resolve_product_dataset(dp_ref.id)
                tables = self._context_builder.resolve_product_tables(dp_ref)
                if not tables:
                    raise CortexConfigError(
                        f"Agent '{agent.agent_id}' references data product '{dp_ref.id}', "
                        "but no enabled tables were resolved for it."
                    )
                ds_key = (target_ds.project_id, target_ds.dataset_id)
                required_tables_by_dataset.setdefault(ds_key, set()).update(tables)

            for rel in settings.schema_relationships:
                for endpoint in (rel.left_table, rel.right_table):
                    ep_ds = self._context_builder.resolve_product_dataset(endpoint.data_product)
                    ds_key = (ep_ds.project_id, ep_ds.dataset_id)
                    required_tables_by_dataset.setdefault(ds_key, set()).add(endpoint.table)

        for (project_id, dataset_id), tables_set in sorted(required_tables_by_dataset.items()):
            try:
                dataset = self._bq_manager.get_dataset(project_id, dataset_id)
            except api_exceptions.GoogleAPICallError as e:
                raise CortexGcpError(
                    f"Failed to verify BigQuery dataset '{project_id}.{dataset_id}': {e}",
                    hint=(
                        f"Verify that the BigQuery API is enabled on project '{project_id}' "
                        "and that your credentials can access it."
                    ),
                ) from e
            if not dataset:
                raise CortexGcpError(
                    f"Required BigQuery dataset '{project_id}.{dataset_id}' does not exist.",
                    hint=(
                        "Deploy the required Cortex Data Products before running "
                        "'cortex-create-ca-agents'."
                    ),
                )

            try:
                missing_tables = self._bq_manager.validate_tables_existence(
                    project_id=project_id,
                    dataset_id=dataset_id,
                    table_ids=tuple(sorted(tables_set)),
                )
            except client_exceptions.ClientError as e:
                raise CortexGcpError(
                    f"Failed to verify tables in BigQuery dataset '{project_id}.{dataset_id}': {e}"
                ) from e

            if missing_tables:
                missing_str = ", ".join(missing_tables)
                raise CortexGcpError(
                    f"Required BigQuery tables/views are missing in dataset "
                    f"'{project_id}.{dataset_id}': [{missing_str}].",
                    hint=(
                        "Ensure all dependent Cortex Data Products have been built and deployed "
                        "before running 'cortex-create-ca-agents'."
                    ),
                )

            logger.info(
                "  - Verified dataset '%s.%s' (%d tables exist)",
                project_id,
                dataset_id,
                len(tables_set),
            )

    def validate_golden_queries(
        self,
        enabled_agents: Sequence[workspace_schema.ResolvedAgent],
    ) -> None:
        """Executes a zero-cost BigQuery Dry-Run (`dry_run=True`) for all golden queries."""
        build_project_id = self._context_builder.build_project_id
        # BigQuery dry-run jobs must execute in the BigQuery dataset location
        # (data.bigQueryLocation) rather than the Conversational Analytics agent location.
        location = self._global_config.data.big_query_location.strip()
        bq_client: gcp_bigquery.Client | None = None

        for agent in enabled_agents:
            settings = agent.settings
            if not settings.golden_queries:
                continue

            if bq_client is None:
                bq_client = self._bq_manager.get_client(build_project_id)

            for gq in settings.golden_queries:
                rewritten_sql = self._context_builder.rewrite_golden_query_sql(
                    gq.resolved_sql or "",
                    agent.agent_id,
                    data_products=settings.data_products,
                )
                query_params = build_dry_run_query_parameters(gq.parameters)
                job_config = gcp_bigquery.QueryJobConfig(
                    dry_run=True,
                    use_query_cache=False,
                    query_parameters=query_params,
                )

                try:
                    dry_run_job = bq_client.query(
                        rewritten_sql,
                        location=location,
                        job_config=job_config,
                    )
                except (
                    api_exceptions.GoogleAPICallError,
                    client_exceptions.ClientError,
                    ValueError,
                ) as e:
                    raise CortexGcpError(
                        f"BigQuery dry-run validation failed for golden query "
                        f"'{gq.question}' in agent '{agent.agent_id}': {e}",
                        hint=(
                            "Verify table names, column names, and parameter bindings in the "
                            "golden query against the deployed BigQuery views."
                        ),
                    ) from e

                bytes_processed = getattr(dry_run_job, "total_bytes_processed", 0) or 0
                effective_limit = min(
                    settings.options.max_billed_bytes or MAX_CONVERSATIONAL_ANALYTICS_BILLED_BYTES,
                    MAX_CONVERSATIONAL_ANALYTICS_BILLED_BYTES,
                )
                if bytes_processed > effective_limit:
                    raise CortexGcpError(
                        f"Golden query '{gq.question}' in agent '{agent.agent_id}' estimates "
                        f"{bytes_processed} bytes processed, exceeding the configured limit of "
                        f"{effective_limit} bytes.",
                        hint=(
                            "Add partition pruning filters or narrow the selected columns in "
                            "the golden query, or increase 'options.maxBilledBytes' in "
                            "agentSettings."
                        ),
                    )

            logger.info(
                "  - Validated %d golden queries for '%s' (0 bytes scanned)",
                len(settings.golden_queries),
                agent.agent_id,
            )

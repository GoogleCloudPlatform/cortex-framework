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

"""Orchestration manager for BigQuery Conversational Analytics Data Agents."""

import logging
import types

from google.cloud import geminidataanalytics as gda

from common.clients.bq import bigquery
from common.clients.conversational_analytics import ConversationalAnalyticsClient
from common.clients.model import exception as common_client_exception
from common.errors import CortexConfigError, CortexDeployError
from common.schemas import workspace_schema
from common.schemas.enums import AgentSyncAction, AgentSyncStatus
from common.services.conversational_analytics.context_builder import AgentContextBuilder
from common.services.conversational_analytics.validator import AgentPreFlightValidator
from common.services.gcp_environment_checker import GcpEnvironmentChecker
from common.services.telemetry import constants, telemetry_logger
from common.utils import labels as label_utils

logger = logging.getLogger(__name__)


class ConversationalAgentManager:
    """Orchestrates pre-flight validation and Create/Update/Skip sync of Data Agents."""

    def __init__(
        self,
        *,
        workspace: workspace_schema.ResolvedWorkspace,
        enable_apis: bool = False,
        dry_run: bool = False,
        client: ConversationalAnalyticsClient | None = None,
        bq_manager: bigquery.BigQueryManager | None = None,
        context_builder: AgentContextBuilder | None = None,
        validator: AgentPreFlightValidator | None = None,
    ) -> None:
        """Initializes the ConversationalAgentManager.

        Args:
            workspace: Offline-resolved workspace semantic IR.
            enable_apis: Whether to auto-enable missing GCP APIs during pre-flight checks.
            dry_run: Whether to run pre-flight checks and status checks without mutating GCP.
            client: Optional injected ConversationalAnalyticsClient (for testing).
            bq_manager: Optional injected BigQueryManager (for testing).
            context_builder: Optional injected AgentContextBuilder.
            validator: Optional injected AgentPreFlightValidator.
        """
        if not workspace or not isinstance(workspace, workspace_schema.ResolvedWorkspace):
            raise ValueError("workspace is required")
        GcpEnvironmentChecker.validate_dry_run_options(
            dry_run=dry_run,
            enable_apis=enable_apis,
        )

        self._workspace = workspace
        self._global_config = workspace.global_config
        self._dry_run = bool(dry_run)
        self._context_builder = context_builder or AgentContextBuilder(workspace=workspace)
        self._client = client
        self._owns_validator = validator is None
        self._validator = validator or AgentPreFlightValidator(
            workspace=workspace,
            enable_apis=enable_apis,
            dry_run=self._dry_run,
            bq_manager=bq_manager,
            context_builder=self._context_builder,
            ca_client=client,
        )

    @property
    def client(self) -> ConversationalAnalyticsClient:
        """Returns the lazily initialized `ConversationalAnalyticsClient` instance."""
        if self._client is None:
            self._client = ConversationalAnalyticsClient(
                project_id=self._context_builder.build_project_id,
                location=self._context_builder.location,
            )
        return self._client

    def close(self) -> None:
        """Closes the underlying ConversationalAnalyticsClient if initialized."""
        if self._client is not None:
            self._client.close()

    def __enter__(self) -> "ConversationalAgentManager":
        """Enters the runtime context related to this manager."""
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: types.TracebackType | None,
    ) -> None:
        """Exits the runtime context and closes the underlying client."""
        self.close()

    @staticmethod
    def _get_table_references(ctx: gda.Context) -> list[gda.BigQueryTableReference]:
        """Extracts the list of BigQueryTableReferences from a Context message."""
        ds_refs = getattr(ctx, "datasource_references", None)
        bq_refs = getattr(ds_refs, "bq", None) if ds_refs else None
        return list(bq_refs.table_references) if bq_refs else []

    @staticmethod
    def _get_python_enabled(ctx: gda.Context) -> bool:
        """Extracts the Python analysis enabled flag from a Context message."""
        options = getattr(ctx, "options", None)
        analysis = getattr(options, "analysis", None) if options else None
        python_opts = getattr(analysis, "python", None) if analysis else None
        return bool(python_opts.enabled) if python_opts else False

    @staticmethod
    def _get_max_billed_bytes(ctx: gda.Context) -> int:
        """Extracts normalized big_query_max_billed_bytes (0 when unset) from a Context message."""
        options = getattr(ctx, "options", None)
        datasource = getattr(options, "datasource", None) if options else None
        raw_bytes = getattr(datasource, "big_query_max_billed_bytes", 0) if datasource else 0
        return int(raw_bytes or 0)

    @classmethod
    def _are_contexts_equal(cls, desired_ctx: gda.Context, existing_ctx: gda.Context) -> bool:
        """Compares Cortex-managed fields between two Conversational Analytics Context objects.

        Args:
            desired_ctx: Desired Context protobuf message built from local config.
            existing_ctx: Existing Context protobuf message fetched from GCP.

        Returns:
            True if all Cortex-managed Context fields match, False otherwise.
        """
        if desired_ctx.system_instruction != existing_ctx.system_instruction:
            return False

        if cls._get_table_references(desired_ctx) != cls._get_table_references(existing_ctx):
            return False

        if list(desired_ctx.schema_relationships) != list(existing_ctx.schema_relationships):
            return False

        if list(desired_ctx.example_queries) != list(existing_ctx.example_queries):
            return False

        if list(desired_ctx.glossary_terms) != list(existing_ctx.glossary_terms):
            return False

        if cls._get_python_enabled(desired_ctx) != cls._get_python_enabled(existing_ctx):
            return False

        return cls._get_max_billed_bytes(desired_ctx) == cls._get_max_billed_bytes(existing_ctx)

    @classmethod
    def _are_agents_equal(cls, desired: gda.DataAgent, existing: gda.DataAgent) -> bool:
        """Compares Cortex-managed fields between the desired and existing DataAgent resources.

        Args:
            desired: Desired DataAgent protobuf message built from local config.
            existing: Existing DataAgent protobuf message fetched from GCP.

        Returns:
            True if all Cortex-managed DataAgent fields match, False otherwise.
        """
        if desired.display_name != existing.display_name:
            return False
        if desired.description != existing.description:
            return False
        expected_labels = label_utils.merge_with_existing_labels(
            existing_labels=dict(existing.labels or {}),
            managed_labels=dict(desired.labels or {}),
            include_framework_created=False,
        )
        if dict(existing.labels or {}) != expected_labels:
            return False

        desired_da = desired.data_analytics_agent
        existing_da = existing.data_analytics_agent

        # Use the proto-plus `in` operator to check protobuf submessage presence without
        # materializing an empty truthy `Context` submessage on attribute access.
        if "staging_context" in desired_da:
            if "staging_context" not in existing_da:
                return False
            if not cls._are_contexts_equal(desired_da.staging_context, existing_da.staging_context):
                return False

        if "published_context" in desired_da:
            if "published_context" not in existing_da:
                return False
            if not cls._are_contexts_equal(
                desired_da.published_context, existing_da.published_context
            ):
                return False

        return True

    def _resolve_agent_sync_action(
        self,
        agent_id: str,
        desired_agent: gda.DataAgent,
        client: ConversationalAnalyticsClient,
    ) -> tuple[AgentSyncAction, gda.DataAgent | None]:
        """Fetches remote DataAgent once and returns ``(AgentSyncAction, existing_agent)``."""
        try:
            existing_agent = client.get_data_agent(agent_id=agent_id)
        except common_client_exception.NotFoundError:
            return AgentSyncAction.NEEDS_CREATION, None

        if not client.is_managed_data_agent(existing_agent):
            return AgentSyncAction.NOT_MANAGED, existing_agent

        if self._are_agents_equal(desired_agent, existing_agent):
            return AgentSyncAction.NO_CHANGE, existing_agent

        return AgentSyncAction.NEEDS_UPDATE, existing_agent

    def _build_telemetry_logger(
        self,
        agent: workspace_schema.ResolvedAgent,
    ) -> telemetry_logger.EventLogger | None:
        """Builds a telemetry EventLogger for an agent, or None in dry-run mode."""
        if self._dry_run:
            return None

        settings = agent.settings
        target_project_id = self._context_builder.build_project_id
        target_dataset_id = ""
        if settings.data_products:
            first_ds = self._context_builder.resolve_product_dataset(settings.data_products[0].id)
            target_project_id = first_ds.project_id
            target_dataset_id = first_ds.dataset_id

        return telemetry_logger.EventLogger.for_bq_datasets(
            project_id=target_project_id,
            location=self._context_builder.location,
            target_bq_dataset=target_dataset_id,
            component=constants.TelemetryComponent.PLATFORM,
            type=constants.TelemetryPlatformTool.CONVERSATIONAL_AGENT,
            variant=agent.agent_id,
        )

    def sync_agents(self) -> None:
        """Validates pre-flight dependencies and synchronizes all enabled Data Agents."""
        ca_config = self._global_config.conversational_analytics
        if not ca_config or not ca_config.enabled:
            logger.info("Conversational Analytics is not enabled in config.yaml. Nothing to sync.")
            return

        enabled_agents = list(self._workspace.agents)
        if not enabled_agents:
            logger.info("No enabled Conversational Analytics agents found in config.yaml.")
            return

        # Share the manager's lazily initialized client with the default validator so
        # pre-flight location validation and agent sync reuse the same gRPC channel.
        if self._owns_validator and self._validator.ca_client is None:
            self._validator.ca_client = self.client

        # Step 1: Execute read-only pre-flight checks (APIs, BQ datasets/tables, dry-run queries)
        self._validator.validate_all(enabled_agents)

        build_project_id = self._context_builder.build_project_id
        location = self._context_builder.location

        if self._dry_run:
            logger.info(
                "[DRY RUN] Checking Conversational Analytics Data Agents sync status in project "
                "'%s' (location '%s'):",
                build_project_id,
                location,
            )
        else:
            logger.info(
                "Syncing Conversational Analytics Data Agents in project '%s' (location '%s'):",
                build_project_id,
                location,
            )

        failed_agents: list[str] = []
        for agent in enabled_agents:
            telemetry_instance = self._build_telemetry_logger(agent)
            status = self._sync_single_agent(agent, telemetry_instance)
            if status == AgentSyncStatus.ERROR:
                failed_agents.append(agent.agent_id)

        if failed_agents:
            formatted = "\n".join(f"  - {aid}" for aid in failed_agents)
            raise CortexDeployError(
                f"Failed to sync {len(failed_agents)} Conversational Analytics Data Agent(s):\n"
                f"{formatted}"
            )

        if self._dry_run:
            logger.info(
                "[DRY RUN] Agent synchronization dry-run completed successfully. "
                "No changes were made."
            )
        else:
            logger.info("Agent synchronization completed successfully.")

    def _sync_single_agent(
        self,
        agent: workspace_schema.ResolvedAgent,
        telemetry_instance: telemetry_logger.EventLogger | None,
    ) -> AgentSyncStatus:
        """Synchronizes a single DataAgent resource."""
        agent_id = agent.agent_id
        try:
            desired_agent = self._context_builder.build_data_agent(agent)
            client = self.client
            action, existing_agent = self._resolve_agent_sync_action(
                agent_id, desired_agent, client
            )

            if action == AgentSyncAction.NOT_MANAGED:
                logger.warning(
                    "  - %s: %s -> Data agent already exists, "
                    "but it is not managed by Cortex. Skipping sync.",
                    agent_id,
                    action.value,
                )
                return AgentSyncStatus.PRECONDITION_NOT_MET

            if action == AgentSyncAction.NEEDS_CREATION:
                if self._dry_run:
                    logger.info(
                        "  - %s: %s -> [DRY RUN] Would create Data Agent (%s)",
                        agent_id,
                        action.value,
                        desired_agent.display_name,
                    )
                    return AgentSyncStatus.SUCCESS
                created = client.create_data_agent(
                    agent_id=agent_id,
                    data_agent=desired_agent,
                )
                if telemetry_instance:
                    telemetry_instance.log_registered_status()
                logger.info(
                    "  - %s: %s -> Created Data Agent (%s)",
                    agent_id,
                    action.value,
                    created.display_name or desired_agent.display_name,
                )
                return AgentSyncStatus.SUCCESS

            if action == AgentSyncAction.NEEDS_UPDATE:
                if self._dry_run:
                    logger.info(
                        "  - %s: %s -> [DRY RUN] Would update Data Agent in place (%s)",
                        agent_id,
                        action.value,
                        desired_agent.display_name,
                    )
                    return AgentSyncStatus.SUCCESS
                merged_labels = label_utils.merge_with_existing_labels(
                    existing_labels=dict(existing_agent.labels or {}) if existing_agent else {},
                    managed_labels=dict(desired_agent.labels or {}),
                    include_framework_created=False,
                )
                desired_agent.labels.clear()
                desired_agent.labels.update(merged_labels)
                updated = client.update_data_agent(data_agent=desired_agent)
                if telemetry_instance:
                    telemetry_instance.log_updated_status()
                logger.info(
                    "  - %s: %s -> Updated Data Agent in place (%s)",
                    agent_id,
                    action.value,
                    updated.display_name or desired_agent.display_name,
                )
                return AgentSyncStatus.SUCCESS

            if telemetry_instance:
                telemetry_instance.log_updated_status()
            logger.info(
                "  - %s: %s -> Data agent is up to date.",
                agent_id,
                action.value,
            )
            return AgentSyncStatus.SUCCESS
        except (common_client_exception.ClientError, CortexConfigError) as e:
            logger.error("Failed to sync Data Agent '%s': %s", agent_id, e)
            return AgentSyncStatus.ERROR
        except Exception:
            # Isolate unexpected per-agent errors so remaining agents in the batch still sync
            # before `sync_agents` raises a consolidated `CortexDeployError`.
            logger.exception("Unexpected error while syncing Data Agent '%s'.", agent_id)
            return AgentSyncStatus.ERROR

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

"""Orchestration manager for Gemini synchronization."""

import json
import logging
import types
from collections.abc import Mapping
from typing import Any

from google.cloud import discoveryengine_v1beta as de
from google.cloud import geminidataanalytics as gda

from common.clients.conversational_analytics import ConversationalAnalyticsClient
from common.clients.gemini import GeminiClient
from common.clients.model import exception as common_client_exception
from common.errors import CortexConfigError, CortexDeployError
from common.schemas import config_schema, workspace_schema
from common.schemas.enums import AgentSyncAction, AgentSyncStatus
from common.schemas.gemini_schema import (
    GeminiAgentConfig,
    GeminiAppConfig,
)
from common.services.gcp_environment_checker import GcpEnvironmentChecker
from common.services.gemini.validator import GeminiPreFlightValidator
from common.services.telemetry import constants, telemetry_logger

logger = logging.getLogger(__name__)


class GeminiManager:
    """Orchestrates pre-flight validation and Create/Update/Skip sync of Gemini Apps and Agents."""

    def __init__(
        self,
        *,
        workspace: workspace_schema.ResolvedWorkspace,
        enable_apis: bool = False,
        dry_run: bool = False,
        gemini_client: GeminiClient | None = None,
        ca_client: ConversationalAnalyticsClient | None = None,
        validator: GeminiPreFlightValidator | None = None,
    ) -> None:
        """Initializes the GeminiManager.

        Args:
            workspace: Offline-resolved workspace semantic IR.
            enable_apis: Whether to auto-enable missing GCP APIs during pre-flight checks.
            dry_run: Whether to run pre-flight checks in non-interactive dry-run mode.
            gemini_client: Optional injected `GeminiClient` (for testing).
            ca_client: Optional injected `ConversationalAnalyticsClient` (for testing).
            validator: Optional injected `GeminiPreFlightValidator` (for testing).

        Raises:
            ValueError: If `workspace` is not provided.
            CortexConfigError: If both `dry_run` and `enable_apis` are enabled.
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
        self._gemini_client = gemini_client
        self._owns_validator = validator is None
        self._validator = validator or GeminiPreFlightValidator(
            workspace=workspace,
            enable_apis=enable_apis,
            dry_run=self._dry_run,
            gemini_client=gemini_client,
            ca_client=ca_client,
        )

    @property
    def gemini_client(self) -> GeminiClient:
        """Returns the injected `GeminiClient` or delegates to `self._validator`."""
        return self._gemini_client or self._validator.gemini_client

    def close(self) -> None:
        """Closes underlying clients owned by this manager."""
        if self._owns_validator:
            self._validator.close()

    def __enter__(self) -> "GeminiManager":
        """Enters the runtime context related to this manager."""
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: types.TracebackType | None,
    ) -> None:
        """Exits the runtime context and closes underlying clients."""
        self.close()

    @classmethod
    def _are_engines_equal(cls, desired: de.Engine, existing: de.Engine) -> bool:
        """Compares mutable Cortex-managed fields between desired and existing `Engine` objects.

        Args:
            desired: Desired `Engine` protobuf message built from local config.
            existing: Existing `Engine` protobuf message fetched from GCP.

        Returns:
            True if all mutable Cortex-managed fields match, False otherwise.
        """
        if desired.display_name != existing.display_name:
            return False

        desired_company = GeminiClient.get_company_name(desired)
        existing_company = GeminiClient.get_company_name(existing)
        # When `companyName` is omitted in config (`desired_company == ""`), avoid overwriting an
        # existing server-side value. When `companyName` is explicitly configured, require equality.
        return not (desired_company and desired_company != existing_company)

    @classmethod
    def _are_registered_agents_equal(
        cls,
        desired: Mapping[str, Any],
        existing: Mapping[str, Any],
    ) -> bool:
        """Compares Cortex-managed fields between desired and existing registered Agent dicts.

        Args:
            desired: Desired registered Agent REST payload built from config and live CA agent.
            existing: Existing registered Agent dictionary fetched from Discovery Engine.

        Returns:
            True if all Cortex-managed fields match, False otherwise.
        """
        if desired.get("displayName") != existing.get("displayName"):
            return False
        if desired.get("description") != existing.get("description"):
            return False
        if (desired.get("starterPrompts") or []) != (existing.get("starterPrompts") or []):
            return False
        if "authorizationConfig" in desired and not GeminiClient.has_agent_authorization(existing):
            return False

        desired_a2a = desired.get("a2aAgentDefinition")
        existing_a2a = existing.get("a2aAgentDefinition")
        if not isinstance(desired_a2a, Mapping) or not isinstance(existing_a2a, Mapping):
            return False
        desired_card = desired_a2a.get("jsonAgentCard")
        existing_card = existing_a2a.get("jsonAgentCard")
        if isinstance(desired_card, str) and isinstance(existing_card, str):
            try:
                return bool(json.loads(desired_card) == json.loads(existing_card))
            except (ValueError, TypeError):
                pass
        return bool(desired_card == existing_card)

    def _check_engine_sync_status(
        self,
        app_id: str,
        desired_engine: de.Engine,
        client: GeminiClient,
    ) -> AgentSyncAction:
        """Determines whether the Gemini App (`Engine`) needs creation or update.

        Args:
            app_id: The Discovery Engine `engine_id`.
            desired_engine: Desired `Engine` protobuf message.
            client: Initialized `GeminiClient`.

        Returns:
            The resolved `AgentSyncAction` for the Engine.
        """
        try:
            existing_engine = client.get_engine(app_id=app_id)
        except common_client_exception.NotFoundError:
            return AgentSyncAction.NEEDS_CREATION

        if not client.is_compatible_engine(existing_engine):
            return AgentSyncAction.NOT_MANAGED

        if self._are_engines_equal(desired_engine, existing_engine):
            return AgentSyncAction.NO_CHANGE

        return AgentSyncAction.NEEDS_UPDATE

    def _check_registered_agent_sync_status(
        self,
        app_id: str,
        agent_id: str,
        desired_payload: Mapping[str, Any],
        client: GeminiClient,
        ca_location: str | None = None,
    ) -> tuple[AgentSyncAction, dict[str, Any] | None]:
        """Determines whether a registered Agent needs creation, update, or no change.

        Args:
            app_id: The Discovery Engine `engine_id`.
            agent_id: The registered Agent identifier.
            desired_payload: Desired registered Agent REST payload.
            client: Initialized `GeminiClient`.
            ca_location: Optional Conversational Analytics location to match in the card URL.

        Returns:
            Tuple of `(AgentSyncAction, existing_agent_dict)`.
        """
        try:
            existing_agent = client.get_registered_agent(
                app_id=app_id,
                agent_id=agent_id,
                ca_location=ca_location,
            )
        except common_client_exception.NotFoundError:
            return AgentSyncAction.NEEDS_CREATION, None

        if not client.matches_ca_agent_card_url(
            existing_agent,
            agent_id,
            project_id=self._validator.build_project_id,
            ca_location=ca_location,
        ):
            return AgentSyncAction.NOT_MANAGED, existing_agent

        if self._are_registered_agents_equal(desired_payload, existing_agent):
            return AgentSyncAction.NO_CHANGE, existing_agent

        return AgentSyncAction.NEEDS_UPDATE, existing_agent

    def _resolve_telemetry_dataset(
        self,
        resolved_agent: workspace_schema.ResolvedAgent | None = None,
    ) -> config_schema.DatasetConfig | None:
        """Resolves the primary `DatasetConfig` for Gemini telemetry.

        Checks the referenced Conversational Analytics agent's first Data Product target dataset,
        falling back to the first enabled product module's target dataset in `workspace`, and
        then to the first configured dataset in `data.datasets`.

        Args:
            resolved_agent: Optional `ResolvedAgent` associated with a registered agent.

        Returns:
            Resolved `DatasetConfig`, or `None` when no dataset is available.
        """
        if resolved_agent and resolved_agent.settings.data_products:
            first_dp_id = resolved_agent.settings.data_products[0].id
            try:
                prod = self._workspace.resolve_product_reference(
                    first_dp_id,
                    require_enabled=False,
                )
                if prod.target_dataset.project_id and prod.target_dataset.dataset_id:
                    return prod.target_dataset
            except CortexConfigError:
                pass

        for candidate_prod in (*self._workspace.products, *self._workspace.all_products):
            if (
                candidate_prod.target_dataset.project_id
                and candidate_prod.target_dataset.dataset_id
            ):
                return candidate_prod.target_dataset

        modules = self._global_config.data.modules
        if modules and modules.products:
            selected_product = next((m for m in modules.products if m.enabled), modules.products[0])
            try:
                return self._workspace.get_dataset(selected_product.data_target_id)
            except CortexConfigError:
                pass

        if self._global_config.data.datasets:
            return self._global_config.data.datasets[0]
        return None

    def _build_telemetry_logger(
        self,
        variant: str,
        resolved_agent: workspace_schema.ResolvedAgent | None = None,
    ) -> telemetry_logger.EventLogger | None:
        """Builds a telemetry `EventLogger` for a Gemini operation, or None."""
        if self._dry_run:
            return None

        dataset = self._resolve_telemetry_dataset(resolved_agent)
        if dataset is None:
            return None

        return telemetry_logger.EventLogger.for_bq_datasets(
            project_id=dataset.project_id,
            location=self._validator.bq_location,
            target_bq_dataset=dataset.dataset_id,
            component=constants.TelemetryComponent.PLATFORM,
            type=constants.TelemetryPlatformTool.GEMINI,
            variant=variant,
        )

    def register_agents(
        self,
        *,
        create_app: bool = False,
    ) -> None:
        """Validates pre-flight dependencies and registers Gemini Agents.

        By default (`create_app=False`), only registers or updates `gemini.agents`
        against the configured `gemini.app.appId`. When `create_app=True` is passed,
        creates or updates the Gemini App (`Engine`) on demand before registering
        agents.

        Args:
            create_app: Whether to create or update the Gemini App (`Engine`) on
                demand before registering agents. Defaults to `False` so existing Apps are not
                mutated unless `--create-app` is explicitly set.

        Raises:
            CortexConfigError: If required configuration is invalid or missing.
            CortexGcpError: If pre-flight API, location, existing App, or CA DataAgent checks fail.
            CortexDeployError: If the App or one or more Agents fail to synchronize.
        """
        gemini_config = self._global_config.gemini
        if not gemini_config or not gemini_config.enabled:
            logger.info("Gemini is not enabled in config.yaml. Nothing to register.")
            return

        app_config = gemini_config.app
        if app_config is None:
            raise CortexConfigError(
                "Field 'gemini.app' is required when Gemini is enabled.",
                hint="Configure 'gemini -> app -> appId' in 'config.yaml'.",
            )

        if create_app and not app_config.display_name:
            raise CortexConfigError(
                f"Field 'gemini.app.displayName' is required when creating or updating "
                f"Gemini App '{app_config.app_id}'.",
                hint=(
                    "Set 'gemini -> app -> displayName' in 'config.yaml', or omit "
                    "'--create-app' to only register agents into an existing App."
                ),
            )

        enabled_agents = [a for a in gemini_config.agents if a.enabled]
        if not enabled_agents and not create_app:
            logger.info("No enabled Gemini agents found in config.yaml.")
            return

        # Step 1: Execute read-only pre-flight checks (APIs, location, existing App, CA agents)
        live_ca_agents = self._validator.validate_all(
            enabled_agents,
            create_app=create_app,
        )

        build_project_id = self._validator.build_project_id
        gemini_location = self._validator.gemini_location

        app_needs_creation = False
        if create_app:
            if self._dry_run:
                logger.info(
                    "[DRY RUN] Checking Gemini App status in project '%s' (location '%s'):",
                    build_project_id,
                    gemini_location,
                )
            else:
                logger.info(
                    "Syncing Gemini App in project '%s' (location '%s'):",
                    build_project_id,
                    gemini_location,
                )
            app_telemetry = self._build_telemetry_logger(app_config.app_id)
            app_status, app_action = self._sync_app(app_config, app_telemetry)
            if app_status != AgentSyncStatus.SUCCESS:
                raise CortexDeployError(f"Failed to synchronize Gemini App '{app_config.app_id}'.")
            app_needs_creation = self._dry_run and app_action == AgentSyncAction.NEEDS_CREATION

        if not enabled_agents:
            if self._dry_run:
                logger.info(
                    "[DRY RUN] Gemini dry-run completed successfully. No changes were made."
                )
            else:
                logger.info("Gemini synchronization completed successfully.")
            return

        if self._dry_run:
            logger.info(
                "[DRY RUN] Checking Gemini Agents registration status in project "
                "'%s' (location '%s'):",
                build_project_id,
                gemini_location,
            )
        else:
            logger.info(
                "Registering Gemini Agents in project '%s' (location '%s'):",
                build_project_id,
                gemini_location,
            )
        resolved_agents_by_id = {a.agent_id: a for a in self._workspace.all_agents}
        ca_config = self._global_config.conversational_analytics
        ca_configs_by_id = {a.agent_id: a for a in ca_config.agents} if ca_config else {}

        failed_agents: list[str] = []
        for gemini_agent in enabled_agents:
            ca_ref = gemini_agent.agent_id
            ca_data_agent = live_ca_agents[ca_ref]
            resolved_agent = resolved_agents_by_id.get(ca_ref)
            ca_agent_cfg = ca_configs_by_id.get(ca_ref)
            default_display_name = (
                resolved_agent.effective_display_name
                if resolved_agent is not None
                else (ca_agent_cfg.effective_display_name if ca_agent_cfg else "")
            )
            agent_telemetry = self._build_telemetry_logger(gemini_agent.agent_id, resolved_agent)
            status = self._sync_single_agent(
                app_id=app_config.app_id,
                gemini_agent=gemini_agent,
                ca_data_agent=ca_data_agent,
                default_display_name=default_display_name,
                telemetry_instance=agent_telemetry,
                app_needs_creation=app_needs_creation,
            )
            if status != AgentSyncStatus.SUCCESS:
                failed_agents.append(gemini_agent.agent_id)

        if failed_agents:
            formatted = "\n".join(f"  - {aid}" for aid in failed_agents)
            raise CortexDeployError(
                f"Failed to sync {len(failed_agents)} Gemini Agent(s):\n{formatted}"
            )

        if self._dry_run:
            logger.info(
                "[DRY RUN] Gemini agent registration dry-run completed successfully. "
                "No changes were made."
            )
        else:
            logger.info("Gemini agent registration completed successfully.")

    def _sync_app(
        self,
        app_config: GeminiAppConfig,
        telemetry_instance: telemetry_logger.EventLogger | None,
    ) -> tuple[AgentSyncStatus, AgentSyncAction | None]:
        """Synchronizes the Gemini App (`Engine`) on demand.

        Args:
            app_config: Validated `GeminiAppConfig` entry from `config.yaml`.
            telemetry_instance: Optional telemetry `EventLogger` for the App.

        Returns:
            Tuple of `(AgentSyncStatus, AgentSyncAction | None)` for the App.
        """
        app_id = app_config.app_id
        try:
            client = self.gemini_client
            desired_engine = client.build_desired_engine(app_config)
            action = self._check_engine_sync_status(app_id, desired_engine, client)

            if action == AgentSyncAction.NOT_MANAGED:
                logger.warning(
                    "  - %s: %s -> Engine already exists with an incompatible solution type. "
                    "Cannot attach Gemini agents.",
                    app_id,
                    action.value,
                )
                return AgentSyncStatus.PRECONDITION_NOT_MET, action

            if action == AgentSyncAction.NEEDS_CREATION:
                if self._dry_run:
                    logger.info(
                        "  - %s: %s -> [DRY RUN] Would create Gemini App (%s)",
                        app_id,
                        action.value,
                        desired_engine.display_name,
                    )
                    return AgentSyncStatus.SUCCESS, action
                created = client.create_engine(app_id=app_id, engine=desired_engine)
                if telemetry_instance:
                    telemetry_instance.log_registered_status()
                logger.info(
                    "  - %s: %s -> Created Gemini App (%s)",
                    app_id,
                    action.value,
                    created.display_name or desired_engine.display_name,
                )
                return AgentSyncStatus.SUCCESS, action

            if action == AgentSyncAction.NEEDS_UPDATE:
                if self._dry_run:
                    logger.info(
                        "  - %s: %s -> [DRY RUN] Would update Gemini App in place (%s)",
                        app_id,
                        action.value,
                        desired_engine.display_name,
                    )
                    return AgentSyncStatus.SUCCESS, action
                updated = client.update_engine(engine=desired_engine)
                if telemetry_instance:
                    telemetry_instance.log_updated_status()
                logger.info(
                    "  - %s: %s -> Updated Gemini App in place (%s)",
                    app_id,
                    action.value,
                    updated.display_name or desired_engine.display_name,
                )
                return AgentSyncStatus.SUCCESS, action

            if telemetry_instance:
                telemetry_instance.log_updated_status()
            logger.info(
                "  - %s: %s -> Gemini App is up to date.",
                app_id,
                action.value,
            )
            return AgentSyncStatus.SUCCESS, action
        except (common_client_exception.ClientError, CortexConfigError) as e:
            logger.error("Failed to sync Gemini App '%s': %s", app_id, e)
            return AgentSyncStatus.ERROR, None
        except Exception:
            logger.exception("Unexpected error while syncing Gemini App '%s'.", app_id)
            return AgentSyncStatus.ERROR, None

    def _sync_single_agent(
        self,
        *,
        app_id: str,
        gemini_agent: GeminiAgentConfig,
        ca_data_agent: gda.DataAgent,
        default_display_name: str,
        telemetry_instance: telemetry_logger.EventLogger | None,
        app_needs_creation: bool = False,
    ) -> AgentSyncStatus:
        """Synchronizes a single registered Agent in Gemini.

        Args:
            app_id: The parent Discovery Engine `engine_id`.
            gemini_agent: Validated `GeminiAgentConfig` entry from `config.yaml`.
            ca_data_agent: Verified live Conversational Analytics `DataAgent` protobuf message.
            default_display_name: Fallback display name from `conversationalAnalytics.agents`.
            telemetry_instance: Optional telemetry `EventLogger` for the Agent.
            app_needs_creation: True when the parent App was resolved as `NEEDS_CREATION` in
                dry-run mode and does not yet exist in GCP.

        Returns:
            The resulting `AgentSyncStatus` for the Agent.
        """
        agent_id = gemini_agent.agent_id
        try:
            client = self.gemini_client
            desired_payload = client.build_desired_agent_payload(
                gemini_agent=gemini_agent,
                ca_data_agent=ca_data_agent,
                default_display_name=default_display_name,
            )
            ca_location = client.extract_ca_location(ca_data_agent)
            if app_needs_creation:
                action, existing_agent = AgentSyncAction.NEEDS_CREATION, None
            else:
                action, existing_agent = self._check_registered_agent_sync_status(
                    app_id=app_id,
                    agent_id=agent_id,
                    desired_payload=desired_payload,
                    client=client,
                    ca_location=ca_location,
                )

            if action == AgentSyncAction.NOT_MANAGED:
                logger.warning(
                    "  - %s: %s -> Agent already exists in App '%s' but does not target "
                    "Conversational Analytics DataAgent '%s'. Cannot overwrite an unmanaged agent.",
                    agent_id,
                    action.value,
                    app_id,
                    agent_id,
                )
                return AgentSyncStatus.PRECONDITION_NOT_MET

            if action == AgentSyncAction.NEEDS_CREATION:
                if self._dry_run:
                    logger.info(
                        "  - %s: %s -> [DRY RUN] Would register Agent (%s)",
                        agent_id,
                        action.value,
                        desired_payload.get("displayName", agent_id),
                    )
                    return AgentSyncStatus.SUCCESS
                client.create_registered_agent(
                    app_id=app_id,
                    agent_id=agent_id,
                    payload=desired_payload,
                )
                if telemetry_instance:
                    telemetry_instance.log_registered_status()
                logger.info(
                    "  - %s: %s -> Registered Agent (%s)",
                    agent_id,
                    action.value,
                    desired_payload.get("displayName", agent_id),
                )
                return AgentSyncStatus.SUCCESS

            if action == AgentSyncAction.NEEDS_UPDATE:
                if self._dry_run:
                    logger.info(
                        "  - %s: %s -> [DRY RUN] Would update Agent in place (%s)",
                        agent_id,
                        action.value,
                        desired_payload.get("displayName", agent_id),
                    )
                    return AgentSyncStatus.SUCCESS
                existing_name = (
                    str(existing_agent.get("name", "")) or None if existing_agent else None
                )
                client.update_registered_agent(
                    app_id=app_id,
                    agent_id=agent_id,
                    payload=desired_payload,
                    existing_name=existing_name,
                    existing_agent=existing_agent,
                )
                if telemetry_instance:
                    telemetry_instance.log_updated_status()
                logger.info(
                    "  - %s: %s -> Updated Agent in place (%s)",
                    agent_id,
                    action.value,
                    desired_payload.get("displayName", agent_id),
                )
                return AgentSyncStatus.SUCCESS

            if telemetry_instance:
                telemetry_instance.log_updated_status()
            logger.info(
                "  - %s: %s -> Registered Agent is up to date.",
                agent_id,
                action.value,
            )
            return AgentSyncStatus.SUCCESS
        except (common_client_exception.ClientError, CortexConfigError) as e:
            logger.error("Failed to sync Gemini Agent '%s': %s", agent_id, e)
            return AgentSyncStatus.ERROR
        except Exception:
            logger.exception(
                "Unexpected error while syncing Gemini Agent '%s'.",
                agent_id,
            )
            return AgentSyncStatus.ERROR

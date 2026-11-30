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

"""Read-only pre-flight validator for Gemini synchronization."""

import logging
import types
from collections.abc import Sequence
from typing import Final

from google.cloud import geminidataanalytics as gda

from common.clients.conversational_analytics import ConversationalAnalyticsClient
from common.clients.gemini import GeminiClient
from common.clients.model import exception as client_exceptions
from common.errors import CortexConfigError, CortexGcpError
from common.schemas import workspace_schema
from common.schemas.gemini_schema import GeminiAgentConfig
from common.services.gcp_environment_checker import GcpEnvironmentChecker

logger = logging.getLogger(__name__)

_REQUIRED_APIS: Final[frozenset[str]] = frozenset(
    {
        "discoveryengine.googleapis.com",
        "geminidataanalytics.googleapis.com",
    }
)


class GeminiPreFlightValidator:
    """Executes read-only pre-flight checks before provisioning or updating Gemini Apps and Agents.

    Verifies:
    1. The GCP APIs in `_REQUIRED_APIS` are enabled in `buildEnvironment.buildProjectId`.
    2. The resolved Gemini location (`gemini.app.location` or `data.bigQueryLocation.lower()`)
       is dynamically supported by the Discovery Engine API.
    3. When `create_app=False`, the target Gemini App (`appId`) exists and uses a
       compatible Discovery Engine solution type.
    4. All referenced Conversational Analytics `DataAgent`s already exist in GCP with
       `published_context` populated.
    """

    def __init__(
        self,
        workspace: workspace_schema.ResolvedWorkspace,
        enable_apis: bool = False,
        dry_run: bool = False,
        gemini_client: GeminiClient | None = None,
        ca_client: ConversationalAnalyticsClient | None = None,
        env_checker: GcpEnvironmentChecker | None = None,
    ) -> None:
        """Initializes the GeminiPreFlightValidator.

        Args:
            workspace: Offline-resolved workspace semantic IR.
            enable_apis: Whether to auto-enable missing GCP APIs.
            dry_run: Whether to run in strictly check-only, non-interactive dry-run mode.
            gemini_client: Optional injected `GeminiClient`.
            ca_client: Optional injected `ConversationalAnalyticsClient`.
            env_checker: Optional injected `GcpEnvironmentChecker`.

        Raises:
            CortexConfigError: If both `dry_run` and `enable_apis` are enabled.
        """
        GcpEnvironmentChecker.validate_dry_run_options(
            dry_run=dry_run,
            enable_apis=enable_apis,
        )
        self._workspace = workspace
        self._global_config = workspace.global_config
        self._gemini_client = gemini_client
        self._ca_client = ca_client
        self._owns_gemini_client = gemini_client is None
        self._owns_ca_client = ca_client is None
        self._env_checker = env_checker or GcpEnvironmentChecker(
            config=self._global_config,
            enable_apis=enable_apis,
            dry_run=dry_run,
        )

    @property
    def build_project_id(self) -> str:
        """Returns the validated `buildEnvironment.buildProjectId`.

        Raises:
            CortexConfigError: If `buildEnvironment.buildProjectId` is not set.
        """
        project_id = self._global_config.build_environment.build_project_id
        if not project_id:
            raise CortexConfigError(
                "Field 'buildEnvironment.buildProjectId' is required when Gemini is enabled.",
                hint="Set 'buildEnvironment -> buildProjectId' in 'config.yaml'.",
            )
        return project_id

    @property
    def bq_location(self) -> str:
        """Returns the normalized lowercase `data.bigQueryLocation`."""
        return self._global_config.data.big_query_location.strip().lower()

    @property
    def ca_location(self) -> str:
        """Returns the normalized lowercase Conversational Analytics DataAgent location.

        Uses `conversationalAnalytics.location` when explicitly configured, falling back
        to `data.bigQueryLocation`.
        """
        ca_config = self._global_config.conversational_analytics
        if ca_config and ca_config.location:
            return ca_config.location
        return self.bq_location

    @property
    def gemini_location(self) -> str:
        """Returns the resolved Discovery Engine location for the Gemini App."""
        gemini_config = self._global_config.gemini
        if not gemini_config or gemini_config.app is None:
            return self.bq_location
        return gemini_config.app.resolve_location(self._global_config.data.big_query_location)

    @property
    def gemini_client(self) -> GeminiClient:
        """Returns or lazily initializes the `GeminiClient`."""
        if self._gemini_client is None:
            self._gemini_client = GeminiClient(
                project_id=self.build_project_id,
                location=self.gemini_location,
            )
        return self._gemini_client

    @property
    def ca_client(self) -> ConversationalAnalyticsClient:
        """Returns or lazily initializes the read-only `ConversationalAnalyticsClient`."""
        if self._ca_client is None:
            self._ca_client = ConversationalAnalyticsClient(
                project_id=self.build_project_id,
                location=self.ca_location,
            )
        return self._ca_client

    def close(self) -> None:
        """Closes any lazily initialized clients owned by this validator."""
        if self._owns_gemini_client and self._gemini_client is not None:
            self._gemini_client.close()
        if self._owns_ca_client and self._ca_client is not None:
            self._ca_client.close()

    def __enter__(self) -> "GeminiPreFlightValidator":
        """Enters the runtime context related to this validator."""
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: types.TracebackType | None,
    ) -> None:
        """Exits the runtime context and closes owned clients."""
        self.close()

    def validate_all(
        self,
        enabled_agents: Sequence[GeminiAgentConfig] | None = None,
        *,
        create_app: bool = True,
    ) -> dict[str, gda.DataAgent]:
        """Runs all read-only pre-flight checks for Gemini synchronization.

        Args:
            enabled_agents: Optional pre-filtered sequence of enabled
                `GeminiAgentConfig` entries.
            create_app: Whether `--create-app` is enabled. When `False`, verifies that the
                target Gemini App (`appId`) already exists and is compatible.

        Returns:
            Dictionary mapping each verified Conversational Analytics `agent_id` to its live
            `gda.DataAgent` protobuf message.

        Raises:
            CortexConfigError: If required configuration is missing.
            CortexGcpError: If APIs, location support, existing App, or CA DataAgents fail.
        """
        gemini_config = self._global_config.gemini
        if enabled_agents is None:
            enabled_agents = (
                [a for a in gemini_config.agents if a.enabled]
                if gemini_config and gemini_config.enabled
                else []
            )

        build_project_id = self.build_project_id
        logger.info(
            "Validating required GCP APIs in project '%s' (%s)...",
            build_project_id,
            ", ".join(sorted(_REQUIRED_APIS)),
        )
        self._env_checker.ensure_apis_enabled({build_project_id: _REQUIRED_APIS})

        logger.info("Pre-check validation:")
        self.validate_location_support()
        if not create_app and gemini_config is not None and gemini_config.app is not None:
            self.validate_existing_app(gemini_config.app.app_id)
        return self.validate_conversational_analytics_agents(enabled_agents)

    def validate_existing_app(self, app_id: str) -> None:
        """Verifies via read-only GET that an existing Gemini App exists in GCP.

        Args:
            app_id: The Discovery Engine `engine_id` to check.

        Raises:
            CortexGcpError: If the App does not exist or has an incompatible solution type.
        """
        gemini_client = self.gemini_client
        try:
            existing_engine = gemini_client.get_engine(app_id=app_id)
        except client_exceptions.NotFoundError as e:
            raise CortexGcpError(
                f"Gemini App '{app_id}' was not found in project "
                f"'{self.build_project_id}' (location '{self.gemini_location}').",
                hint=(
                    "Pass '--create-app' to create the Gemini App on demand, or "
                    "verify 'gemini -> app -> appId' and 'location' in 'config.yaml'."
                ),
            ) from e
        except client_exceptions.ClientError as e:
            raise CortexGcpError(
                f"Failed to verify Gemini App '{app_id}' in project "
                f"'{self.build_project_id}' (location '{self.gemini_location}'): {e}"
            ) from e

        if not gemini_client.is_compatible_engine(existing_engine):
            raise CortexGcpError(
                f"Gemini App '{app_id}' in project '{self.build_project_id}' "
                f"(location '{self.gemini_location}') has an incompatible solution type and cannot "
                "accept Gemini agents.",
                hint="Configure a Gemini App ID under 'gemini -> app -> appId'.",
            )

        logger.info(
            "  - Verified Gemini App '%s' exists in GCP (location '%s')",
            app_id,
            self.gemini_location,
        )

    def validate_location_support(self) -> None:
        """Dynamically validates that the resolved location is supported by Discovery Engine.

        Raises:
            CortexGcpError: If Discovery Engine rejects the resolved location.
        """
        gemini_config = self._global_config.gemini
        resolved_location = self.gemini_location
        explicit_location = (
            gemini_config.app.location if gemini_config and gemini_config.app else None
        )
        gemini_client = self.gemini_client

        try:
            gemini_client.validate_location_support()
        except client_exceptions.IllegalArgumentError as e:
            if explicit_location:
                raise CortexGcpError(
                    f"Gemini location '{resolved_location}' (configured in "
                    f"'gemini.app.location') is not supported by the Discovery "
                    f"Engine API: {e}",
                    hint=(
                        "Update 'gemini -> app -> location' in 'config.yaml' to a "
                        "location supported by Gemini (such as 'global', 'us', or 'eu')."
                    ),
                ) from e
            raw_bq_loc = self._global_config.data.big_query_location
            raise CortexGcpError(
                f"Gemini location '{resolved_location}' (inferred from "
                f"'data.bigQueryLocation: {raw_bq_loc}') is not supported by the Discovery "
                f"Engine API: {e}",
                hint=(
                    "Set an explicit Discovery Engine location (such as 'global', 'us', or 'eu') "
                    "under 'gemini -> app -> location' in 'config.yaml'."
                ),
            ) from e
        except client_exceptions.ClientError as e:
            raise CortexGcpError(
                f"Failed to verify Gemini location '{resolved_location}' in project "
                f"'{self.build_project_id}': {e}"
            ) from e

        logger.info(
            "  - Verified Gemini location '%s' is supported by discoveryengine.googleapis.com",
            resolved_location,
        )

    def validate_conversational_analytics_agents(
        self,
        enabled_agents: Sequence[GeminiAgentConfig],
    ) -> dict[str, gda.DataAgent]:
        """Verifies via read-only GET that all referenced Conversational Analytics agents exist.

        Args:
            enabled_agents: Sequence of enabled `GeminiAgentConfig` entries to check.

        Returns:
            Mapping of `ca_agent_id` to live `gda.DataAgent` protobuf messages.

        Raises:
            CortexGcpError: If any referenced CA `DataAgent` does not exist or lacks a
                `published_context`.
        """
        live_ca_agents: dict[str, gda.DataAgent] = {}
        if not enabled_agents:
            return live_ca_agents

        ca_client = self.ca_client
        for gemini_agent in enabled_agents:
            agent_id = gemini_agent.agent_id
            if agent_id in live_ca_agents:
                continue

            try:
                live_agent = ca_client.get_data_agent(agent_id)
            except client_exceptions.NotFoundError as e:
                raise CortexGcpError(
                    f"Referenced Conversational Analytics DataAgent '{agent_id}' was not found "
                    f"in project '{self.build_project_id}' (location '{self.ca_location}').",
                    hint=(
                        "Run 'uv run cortex-create-ca-agents --config config/config.yaml' first "
                        "to provision Conversational Analytics Data Agents before running "
                        "'cortex-register-gemini-agents'."
                    ),
                ) from e
            except client_exceptions.ClientError as e:
                raise CortexGcpError(
                    f"Failed to verify Conversational Analytics DataAgent '{agent_id}': {e}"
                ) from e

            da_sub = getattr(live_agent, "data_analytics_agent", None)
            if da_sub is None or "published_context" not in da_sub:
                raise CortexGcpError(
                    f"Referenced Conversational Analytics DataAgent '{agent_id}' does not have "
                    "a published context in GCP.",
                    hint=(
                        "Ensure 'contextVersion: published' is configured for agent "
                        f"'{agent_id}' and re-run 'uv run cortex-create-ca-agents'."
                    ),
                )

            live_ca_agents[agent_id] = live_agent

        logger.info(
            "  - Verified Conversational Analytics Data Agents exist in GCP: %s",
            list(live_ca_agents.keys()),
        )
        return live_ca_agents

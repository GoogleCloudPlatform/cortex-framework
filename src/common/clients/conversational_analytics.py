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

"""Client wrapper for Google Cloud BigQuery Conversational Analytics (Gemini Data Analytics)."""

import logging
import types
from typing import Final

from google.api_core import client_options, retry
from google.api_core import exceptions as api_exceptions
from google.api_core.future import polling as future_polling
from google.cloud import geminidataanalytics as gda
from google.protobuf import field_mask_pb2

from common.clients.model import exception as exceptions
from common.utils.version import CORTEX_FRAMEWORK_VERSION_LABEL_KEY, CORTEX_VERSION_LABEL

logger = logging.getLogger(__name__)


class ConversationalAnalyticsClient:
    """Manages CRUD operations for BigQuery Conversational Analytics Data Agents."""

    CORTEX_FRAMEWORK_VERSION_LABEL: Final[str] = CORTEX_FRAMEWORK_VERSION_LABEL_KEY
    CORTEX_FRAMEWORK_VERSION: Final[str] = CORTEX_VERSION_LABEL
    DEFAULT_RPC_TIMEOUT_SECONDS: Final[float] = 60.0

    _COMMON_UPDATE_MASK_PATHS: Final[tuple[str, ...]] = (
        "display_name",
        "description",
        "labels",
    )

    _write_retry = retry.Retry(
        predicate=retry.if_exception_type(
            api_exceptions.ResourceExhausted,
            api_exceptions.ServiceUnavailable,
            api_exceptions.DeadlineExceeded,
        ),
        initial=3.0,
        maximum=60.0,
        multiplier=2.0,
        deadline=300.0,
    )

    _lro_polling = retry.Retry(
        predicate=future_polling.POLLING_PREDICATE,
        initial=5.0,
        maximum=60.0,
        multiplier=1.5,
        timeout=900.0,
    )

    def __init__(
        self,
        project_id: str,
        location: str = "global",
        gda_client: gda.DataAgentServiceClient | None = None,
    ) -> None:
        """Initializes the ConversationalAnalyticsClient.

        Args:
            project_id: GCP project ID hosting the DataAgents.
            location: BigQuery / DataAgent location (e.g., 'US', 'EU', 'us-east4', 'global').
            gda_client: Optional pre-configured DataAgentServiceClient (for testing).
        """
        if not project_id:
            raise ValueError("project_id is required.")
        self._project_id = project_id
        self._location = (location or "").strip().lower() or "global"
        if gda_client is not None:
            self._client = gda_client
        else:
            opts = client_options.ClientOptions(
                api_endpoint=self.resolve_api_endpoint(self._location)
            )
            self._client = gda.DataAgentServiceClient(client_options=opts)

    @property
    def client(self) -> gda.DataAgentServiceClient:
        """Returns the underlying DataAgentServiceClient instance."""
        return self._client

    @staticmethod
    def resolve_api_endpoint(location: str | None) -> str:
        """Resolves the Conversational Analytics API endpoint for the given location.

        Follows the official Google Cloud SDK endpoint pattern:
        - Global ('global' or empty): 'geminidataanalytics.googleapis.com'
        - Single region (contains '-', e.g., 'us-east4', 'europe-west2'):
          'geminidataanalytics-{location}.googleapis.com'
        - Multi-region (no '-', e.g., 'us', 'eu'):
          'geminidataanalytics.{location}.rep.googleapis.com'

        See:
        https://docs.cloud.google.com/gemini/data-agents/conversational-analytics-api/data-residency#enforce-with-regional-endpoints

        Args:
            location: Location string (e.g., 'global', 'us', 'eu', 'us-east4').

        Returns:
            The global, multi-regional (.rep), or regional API endpoint hostname.
        """
        normalized = (location or "").strip().lower()
        if not normalized or normalized == "global":
            return "geminidataanalytics.googleapis.com"
        if "-" in normalized:
            return f"geminidataanalytics-{normalized}.googleapis.com"
        return f"geminidataanalytics.{normalized}.rep.googleapis.com"

    @classmethod
    def get_managed_labels(cls) -> dict[str, str]:
        """Returns the standard Cortex Framework management label for DataAgents.

        Returns:
            Dictionary mapping the Cortex version label key to the current version label.
        """
        return {
            cls.CORTEX_FRAMEWORK_VERSION_LABEL: cls.CORTEX_FRAMEWORK_VERSION,
        }

    def _ensure_managed_labels(self, data_agent: gda.DataAgent) -> None:
        """Merges the Cortex management version label onto the DataAgent in place."""
        merged_labels = dict(getattr(data_agent, "labels", None) or {})
        merged_labels.update(self.get_managed_labels())
        data_agent.labels = merged_labels

    def close(self) -> None:
        """Closes the underlying gRPC/REST transport."""
        transport = getattr(self._client, "transport", None)
        if transport and hasattr(transport, "close"):
            transport.close()

    def __enter__(self) -> "ConversationalAnalyticsClient":
        """Enters the runtime context related to this client."""
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: types.TracebackType | None,
    ) -> None:
        """Exits the runtime context and closes the underlying transport."""
        self.close()

    def _build_parent(self) -> str:
        """Builds the parent resource path `projects/{project}/locations/{location}`."""
        return f"projects/{self._project_id}/locations/{self._location}"

    @staticmethod
    def format_agent_name(project_id: str, location: str, agent_id: str) -> str:
        """Formats a fully-qualified DataAgent resource name.

        Args:
            project_id: GCP project ID hosting the DataAgent.
            location: Normalized lowercase DataAgent location.
            agent_id: The DataAgent resource identifier.

        Returns:
            Formatted DataAgent resource name string.
        """
        return f"projects/{project_id}/locations/{location}/dataAgents/{agent_id}"

    def build_agent_name(self, agent_id: str) -> str:
        """Builds the fully-qualified DataAgent resource name for this client's project/location.

        Args:
            agent_id: The DataAgent resource identifier.

        Returns:
            Formatted DataAgent resource name string.
        """
        return self.format_agent_name(self._project_id, self._location, agent_id)

    def validate_location(self) -> None:
        """Validates that the configured location and regional endpoint are supported by the API.

        Calls `get_location` for `projects/{project}/locations/{location}` against the resolved
        API endpoint. Unsupported or non-existent regional endpoints (e.g., `us-central1`)
        fail at the Google Front End or location lookup layer.

        Raises:
            IllegalArgumentError: If the location or regional API endpoint is not supported.
            FailedOperationError: For other GoogleAPICallError failures.
        """
        parent = self._build_parent()
        endpoint = self.resolve_api_endpoint(self._location)
        try:
            self._client.get_location(
                request={"name": parent},
                timeout=self.DEFAULT_RPC_TIMEOUT_SECONDS,
            )
        except (
            api_exceptions.MethodNotImplemented,
            api_exceptions.NotFound,
            api_exceptions.InvalidArgument,
        ) as e:
            raise exceptions.IllegalArgumentError(
                f"Location '{self._location}' (endpoint '{endpoint}') is not a supported or "
                f"available Conversational Analytics location in project '{self._project_id}'."
            ) from e
        except api_exceptions.GoogleAPICallError as e:
            logger.exception(
                "Failed to validate Conversational Analytics location '%s' (endpoint '%s').",
                parent,
                endpoint,
            )
            raise exceptions.FailedOperationError(
                f"Failed to validate Conversational Analytics location '{parent}' "
                f"(endpoint '{endpoint}'): {e}"
            ) from e

    def is_managed_data_agent(self, data_agent: gda.DataAgent) -> bool:
        """Checks whether a DataAgent is managed by Cortex Framework.

        Args:
            data_agent: The DataAgent protobuf resource to inspect.

        Returns:
            True if the DataAgent carries the Cortex management version label, False otherwise.

        Raises:
            IllegalArgumentError: If `data_agent` is None.
        """
        if data_agent is None:
            raise exceptions.IllegalArgumentError("data_agent cannot be None")
        labels = getattr(data_agent, "labels", None) or {}
        return bool(labels.get(self.CORTEX_FRAMEWORK_VERSION_LABEL))

    def get_data_agent(self, agent_id: str) -> gda.DataAgent:
        """Retrieves a DataAgent by ID.

        Args:
            agent_id: The DataAgent resource ID.

        Returns:
            The DataAgent resource.

        Raises:
            NotFoundError: If the DataAgent does not exist.
            ResourceQuotaExceededError: If API quota is exceeded.
            FailedOperationError: For other GoogleAPICallError failures.
        """
        name = self.build_agent_name(agent_id)
        try:
            request = gda.GetDataAgentRequest(name=name)
            return self._client.get_data_agent(
                request=request,
                timeout=self.DEFAULT_RPC_TIMEOUT_SECONDS,
            )
        except api_exceptions.NotFound as e:
            raise exceptions.NotFoundError(
                f"Could not find DataAgent '{agent_id}' at '{name}'."
            ) from e
        except api_exceptions.ResourceExhausted as e:
            logger.exception("Conversational Analytics quota exceeded while getting DataAgent.")
            raise exceptions.ResourceQuotaExceededError(
                "Conversational Analytics quota exceeded while getting DataAgent."
            ) from e
        except api_exceptions.GoogleAPICallError as e:
            logger.exception("Failed to get DataAgent '%s'.", name)
            raise exceptions.FailedOperationError(f"Failed to get DataAgent '{name}'.") from e

    def create_data_agent(
        self,
        agent_id: str,
        data_agent: gda.DataAgent,
    ) -> gda.DataAgent:
        """Creates a new Cortex-managed DataAgent.

        Args:
            agent_id: The unique DataAgent ID (`data_agent_id`).
            data_agent: The desired DataAgent protobuf message.

        Returns:
            The created DataAgent resource.

        Raises:
            AlreadyExistsError: If a DataAgent with `agent_id` already exists.
            ResourceQuotaExceededError: If API quota is exceeded.
            FailedOperationError: If creation fails or returns an empty response.
        """
        parent = self._build_parent()
        self._ensure_managed_labels(data_agent)

        request = gda.CreateDataAgentRequest(
            parent=parent,
            data_agent_id=agent_id,
            data_agent=data_agent,
        )
        try:
            operation = self._client.create_data_agent(
                request=request,
                retry=self._write_retry,
                timeout=self.DEFAULT_RPC_TIMEOUT_SECONDS,
            )
            created: gda.DataAgent | None = operation.result(
                retry=self._write_retry,
                polling=self._lro_polling,
            )
        except api_exceptions.AlreadyExists as e:
            logger.exception("DataAgent '%s' already exists in '%s'.", agent_id, parent)
            raise exceptions.AlreadyExistsError(
                f"DataAgent '{agent_id}' already exists in '{parent}'."
            ) from e
        except api_exceptions.ResourceExhausted as e:
            logger.exception("Conversational Analytics quota exceeded during DataAgent creation.")
            raise exceptions.ResourceQuotaExceededError(
                "Conversational Analytics quota exceeded during DataAgent creation."
            ) from e
        except api_exceptions.GoogleAPICallError as e:
            logger.exception("Failed to create DataAgent '%s' in '%s'.", agent_id, parent)
            raise exceptions.FailedOperationError(
                f"Failed to create DataAgent '{agent_id}' in '{parent}'."
            ) from e

        if not created:
            raise exceptions.FailedOperationError(
                f"Failed to create DataAgent '{agent_id}' in '{parent}'."
            )
        return created

    def update_data_agent(self, data_agent: gda.DataAgent) -> gda.DataAgent:
        """Updates an existing Cortex-managed DataAgent in place.

        Args:
            data_agent: The desired DataAgent protobuf message (with `name` populated).

        Returns:
            The updated DataAgent resource.

        Raises:
            ResourceQuotaExceededError: If API quota is exceeded.
            FailedOperationError: If update fails or returns an empty response.
        """
        self._ensure_managed_labels(data_agent)

        # Use the proto-plus `in` operator to check protobuf submessage presence without
        # materializing a default truthy `Context` message, and include only the active
        # context path in `update_mask` so updates do not overwrite the other context.
        context_mask_path = (
            "data_analytics_agent.staging_context"
            if "staging_context" in data_agent.data_analytics_agent
            else "data_analytics_agent.published_context"
        )
        update_mask = field_mask_pb2.FieldMask(
            paths=[*self._COMMON_UPDATE_MASK_PATHS, context_mask_path]
        )
        request = gda.UpdateDataAgentRequest(
            data_agent=data_agent,
            update_mask=update_mask,
        )
        try:
            operation = self._client.update_data_agent(
                request=request,
                retry=self._write_retry,
                timeout=self.DEFAULT_RPC_TIMEOUT_SECONDS,
            )
            updated: gda.DataAgent | None = operation.result(
                retry=self._write_retry,
                polling=self._lro_polling,
            )
        except api_exceptions.ResourceExhausted as e:
            logger.exception("Conversational Analytics quota exceeded during DataAgent update.")
            raise exceptions.ResourceQuotaExceededError(
                "Conversational Analytics quota exceeded during DataAgent update."
            ) from e
        except api_exceptions.GoogleAPICallError as e:
            logger.exception("Failed to update DataAgent '%s'.", data_agent.name)
            raise exceptions.FailedOperationError(
                f"Failed to update DataAgent '{data_agent.name}'."
            ) from e

        if not updated:
            raise exceptions.FailedOperationError(
                f"Failed to update DataAgent '{data_agent.name}'."
            )
        return updated

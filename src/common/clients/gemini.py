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

"""Client wrapper for Gemini (Google Cloud Discovery Engine)."""

import json
import logging
import time
import types
import uuid
from collections.abc import Mapping
from typing import Any, Final

import google.auth
import requests
from google.api_core import client_options, retry
from google.api_core import exceptions as api_exceptions
from google.api_core.future import polling as future_polling
from google.auth import exceptions as auth_exceptions
from google.auth.transport.requests import AuthorizedSession
from google.cloud import discoveryengine_v1beta as de
from google.cloud import geminidataanalytics as gda
from google.protobuf import field_mask_pb2
from requests import adapters as requests_adapters
from requests import exceptions as requests_exceptions

from common.clients.conversational_analytics import ConversationalAnalyticsClient
from common.clients.model import exception as exceptions
from common.schemas.agent_settings_schema import GCP_LOCATION_RE
from common.schemas.gemini_schema import (
    GeminiAgentConfig,
    GeminiAppConfig,
)

logger = logging.getLogger(__name__)

_CLOUD_PLATFORM_SCOPE: Final[str] = "https://www.googleapis.com/auth/cloud-platform"
_HTTP_TIMEOUT_SECONDS: Final[int] = 60
_REST_LRO_INITIAL_DELAY_SECONDS: Final[float] = 2.0
_REST_LRO_MAX_DELAY_SECONDS: Final[float] = 30.0
_REST_LRO_TIMEOUT_SECONDS: Final[float] = 300.0
# Match both legacy ("Gemini Enterprise") and current ("Gemini") Discovery Engine error messages.
_LICENSE_ERROR_SUBSTRINGS: Final[tuple[str, ...]] = (
    "active gemini enterprise license is not available",
    "active gemini license is not available",
)
_LICENSE_ERROR_HINT: Final[str] = (
    " (Hint: Ensure an active license for the Gemini Application (Discovery Engine) is "
    "provisioned in this location, or set 'gemini.app.location: global' in config.yaml "
    "if your license is allocated in 'global'.)"
)


def _license_error_hint(error_text: str) -> str:
    """Returns a remediation hint if `error_text` indicates a missing Discovery Engine license."""
    lowered = error_text.lower()
    if any(phrase in lowered for phrase in _LICENSE_ERROR_SUBSTRINGS):
        return _LICENSE_ERROR_HINT
    return ""


class GeminiClient:
    """Manages CRUD operations for Gemini Apps (Engines) and Registered Agents."""

    DEFAULT_RPC_TIMEOUT_SECONDS: Final[float] = 60.0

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
        engine_client: de.EngineServiceClient | None = None,
        session: AuthorizedSession | None = None,
    ) -> None:
        """Initializes the GeminiClient.

        Args:
            project_id: GCP project ID (`buildEnvironment.buildProjectId`).
            location: Resolved Discovery Engine location (e.g., `'global'`, `'us'`, `'eu'`).
            engine_client: Optional pre-configured `EngineServiceClient` (for testing).
            session: Optional pre-configured `AuthorizedSession` for REST calls (for testing).

        Raises:
            ValueError: If `project_id` is empty or `location` contains invalid characters.
        """
        if not project_id or not project_id.strip():
            raise ValueError("project_id is required.")
        self._project_id = project_id.strip()
        self._location = self._normalize_location(location)
        self._engine_client = engine_client
        self._session = session

    @staticmethod
    def _normalize_location(location: str | None) -> str:
        """Normalizes and validates a GCP location identifier (defaulting to `'global'`)."""
        normalized = (location or "global").strip().lower()
        if not GCP_LOCATION_RE.match(normalized):
            raise ValueError(
                f"Invalid location '{location}'. Must contain only letters, digits, and hyphens."
            )
        return normalized

    @property
    def project_id(self) -> str:
        """Returns the target GCP project ID."""
        return self._project_id

    @property
    def location(self) -> str:
        """Returns the normalized Discovery Engine location."""
        return self._location

    @property
    def engine_client(self) -> de.EngineServiceClient:
        """Returns or lazily initializes the Discovery Engine `EngineServiceClient`."""
        if self._engine_client is None:
            opts = client_options.ClientOptions(
                api_endpoint=self.resolve_api_endpoint(self._location)
            )
            self._engine_client = de.EngineServiceClient(client_options=opts)
        return self._engine_client

    @property
    def session(self) -> AuthorizedSession:
        """Returns or lazily initializes the `AuthorizedSession` for REST endpoints."""
        if self._session is None:
            credentials, _ = google.auth.default(scopes=[_CLOUD_PLATFORM_SCOPE])
            auth_session = AuthorizedSession(credentials)
            http_retry = requests_adapters.Retry(
                total=3,
                backoff_factor=1.0,
                status_forcelist=(429, 500, 502, 503, 504),
                allowed_methods=frozenset({"GET", "PATCH", "DELETE"}),
                raise_on_status=False,
            )
            adapter = requests_adapters.HTTPAdapter(max_retries=http_retry)
            auth_session.mount("https://", adapter)
            self._session = auth_session
        return self._session

    @classmethod
    def resolve_api_endpoint(cls, location: str | None) -> str:
        """Resolves the Discovery Engine API endpoint for the given location.

        Args:
            location: Location string (e.g., `'global'`, `'us'`, `'eu'`).

        Returns:
            `'discoveryengine.googleapis.com'` for `'global'` (or empty), or
            `'{location}-discoveryengine.googleapis.com'` for regional/multi-regional locations.

        Raises:
            ValueError: If `location` contains invalid characters.
        """
        normalized = cls._normalize_location(location)
        if normalized == "global":
            return "discoveryengine.googleapis.com"
        return f"{normalized}-discoveryengine.googleapis.com"

    @staticmethod
    def get_company_name(engine: de.Engine) -> str:
        """Extracts `common_config.company_name` from an `Engine` protobuf message.

        Args:
            engine: Discovery Engine `Engine` protobuf message.

        Returns:
            Configured `company_name` string, or `""` when unset.
        """
        common_cfg = getattr(engine, "common_config", None)
        return str(getattr(common_cfg, "company_name", "") or "")

    def close(self) -> None:
        """Closes the underlying gRPC and HTTP transports idempotently."""
        if self._engine_client is not None:
            transport = getattr(self._engine_client, "transport", None)
            if transport and hasattr(transport, "close"):
                transport.close()
            self._engine_client = None
        if self._session is not None:
            self._session.close()
            self._session = None

    def __enter__(self) -> "GeminiClient":
        """Enters the runtime context related to this client."""
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: types.TracebackType | None,
    ) -> None:
        """Exits the runtime context and closes underlying transports."""
        self.close()

    def build_collection_parent(self) -> str:
        """Builds the default collection parent path for this client's project and location.

        Returns:
            Formatted `default_collection` resource path.
        """
        return (
            f"projects/{self._project_id}/locations/{self._location}/collections/default_collection"
        )

    def build_engine_name(self, app_id: str) -> str:
        """Builds the Engine resource name for this client's project and location.

        Args:
            app_id: The Discovery Engine `engine_id`.

        Returns:
            Formatted `Engine` resource path.
        """
        return f"{self.build_collection_parent()}/engines/{app_id}"

    def build_assistant_name(self, app_id: str) -> str:
        """Builds the default_assistant resource name for this client's project and location.

        Args:
            app_id: The Discovery Engine `engine_id`.

        Returns:
            Formatted `default_assistant` resource path.
        """
        return f"{self.build_engine_name(app_id)}/assistants/default_assistant"

    def build_registered_agent_name(self, app_id: str, agent_id: str) -> str:
        """Builds a registered Agent resource name for this client's project and location.

        Args:
            app_id: The Discovery Engine `engine_id`.
            agent_id: The registered Agent resource ID.

        Returns:
            Formatted registered `Agent` resource path.
        """
        return f"{self.build_assistant_name(app_id)}/agents/{agent_id}"

    def validate_location_support(self) -> None:
        """Probes the Discovery Engine API to verify dynamic location support.

        Executes a read-only `list_engines(page_size=1)` request against the resolved
        location endpoint (`discoveryengine.googleapis.com` or
        `{location}-discoveryengine.googleapis.com`).

        Raises:
            IllegalArgumentError: If the location or endpoint is rejected by Discovery Engine.
            ResourceQuotaExceededError: If API quota is exceeded.
            FailedOperationError: For other unexpected API errors.
        """
        parent = self.build_collection_parent()
        request = de.ListEnginesRequest(parent=parent, page_size=1)
        try:
            pager = self.engine_client.list_engines(
                request=request,
                timeout=self.DEFAULT_RPC_TIMEOUT_SECONDS,
            )
            next(iter(pager.pages), None)
        except (
            api_exceptions.InvalidArgument,
            api_exceptions.NotFound,
            api_exceptions.MethodNotImplemented,
        ) as e:
            endpoint = self.resolve_api_endpoint(self._location)
            raise exceptions.IllegalArgumentError(
                f"Location '{self._location}' (endpoint '{endpoint}') is not supported by "
                f"the Gemini (Discovery Engine) API: {e}"
            ) from e
        except api_exceptions.ResourceExhausted as e:
            raise exceptions.ResourceQuotaExceededError(
                "Gemini quota exceeded while validating location support."
            ) from e
        except api_exceptions.GoogleAPICallError as e:
            raise exceptions.FailedOperationError(
                f"Failed to validate Gemini location '{self._location}': {e}"
            ) from e

    @staticmethod
    def _construct_engine(name: str, display_name: str, company_name: str) -> de.Engine:
        """Constructs a standard Gemini `Engine` protobuf message."""
        return de.Engine(
            name=name,
            display_name=display_name,
            solution_type=de.SolutionType.SOLUTION_TYPE_SEARCH,
            industry_vertical=de.IndustryVertical.GENERIC,
            app_type=de.Engine.AppType.APP_TYPE_INTRANET,
            common_config=de.Engine.CommonConfig(company_name=company_name),
            search_engine_config=de.Engine.SearchEngineConfig(
                search_tier=de.SearchTier.SEARCH_TIER_ENTERPRISE,
                # Required to provision a Gemini (Search + Assistant) app rather than
                # a standalone Vertex AI Search engine (which expects an attached `dataStore`
                # and fails to load in the Cloud Console `/overview` UI when none is linked).
                required_subscription_tier=(
                    de.SubscriptionTier.SUBSCRIPTION_TIER_SEARCH_AND_ASSISTANT
                ),
                search_add_ons=[de.SearchAddOn.SEARCH_ADD_ON_LLM],
            ),
        )

    def build_desired_engine(self, app_config: GeminiAppConfig) -> de.Engine:
        """Builds the desired Discovery Engine `Engine` message from `app_config`.

        Args:
            app_config: Validated `GeminiAppConfig` model.

        Returns:
            Configured `discoveryengine_v1beta.Engine` message for Gemini.
        """
        return self._construct_engine(
            name=self.build_engine_name(app_config.app_id),
            display_name=app_config.display_name or app_config.app_id,
            company_name=app_config.company_name or "",
        )

    @staticmethod
    def is_compatible_engine(engine: de.Engine) -> bool:
        """Checks if an existing Discovery Engine `Engine` is compatible with Gemini.

        Args:
            engine: The `Engine` protobuf message fetched from GCP.

        Returns:
            True if the Engine uses `SOLUTION_TYPE_SEARCH` or `SOLUTION_TYPE_GENERATIVE_CHAT`,
            False if its `solution_type` is unset or belongs to an incompatible solution type
            (e.g., Recommendation or legacy Dialogflow Chat).

        Raises:
            IllegalArgumentError: If `engine` is None.
        """
        if engine is None:
            raise exceptions.IllegalArgumentError("engine cannot be None")
        sol_type = getattr(engine, "solution_type", de.SolutionType.SOLUTION_TYPE_UNSPECIFIED)
        return sol_type in (
            de.SolutionType.SOLUTION_TYPE_SEARCH,
            de.SolutionType.SOLUTION_TYPE_GENERATIVE_CHAT,
        )

    def get_engine(self, app_id: str) -> de.Engine:
        """Retrieves a Gemini App (`Engine`) by `app_id`.

        Args:
            app_id: The Discovery Engine `engine_id`.

        Returns:
            The `discoveryengine_v1beta.Engine` resource.

        Raises:
            NotFoundError: If the Engine does not exist.
            ResourceQuotaExceededError: If API quota is exceeded.
            FailedOperationError: For other GoogleAPICallError failures.
        """
        name = self.build_engine_name(app_id)
        try:
            request = de.GetEngineRequest(name=name)
            return self.engine_client.get_engine(
                request=request,
                timeout=self.DEFAULT_RPC_TIMEOUT_SECONDS,
            )
        except api_exceptions.NotFound as e:
            raise exceptions.NotFoundError(
                f"Could not find Gemini App '{app_id}' at '{name}'."
            ) from e
        except api_exceptions.ResourceExhausted as e:
            logger.exception("Gemini quota exceeded while getting App '%s'.", name)
            raise exceptions.ResourceQuotaExceededError(
                "Gemini quota exceeded while getting App."
            ) from e
        except api_exceptions.GoogleAPICallError as e:
            logger.exception("Failed to get Gemini App '%s'.", name)
            raise exceptions.FailedOperationError(f"Failed to get Gemini App '{name}'.") from e

    def _poll_rest_operation(
        self,
        op_data: Mapping[str, Any],
        resource_desc: str,
    ) -> dict[str, Any]:
        """Polls a Discovery Engine REST LRO until `done` is True or `"error"` is returned."""
        op_name = str(op_data.get("name", "") or "").lstrip("/")
        is_lro = (
            "/operations/" in f"/{op_name}"
            or "done" in op_data
            or "metadata" in op_data
            or "error" in op_data
            or "response" in op_data
        )
        if not op_name or not is_lro or op_data.get("done") is True or "error" in op_data:
            return dict(op_data)

        url = self._build_rest_url(op_name)
        deadline = time.monotonic() + _REST_LRO_TIMEOUT_SECONDS
        delay = _REST_LRO_INITIAL_DELAY_SECONDS
        current: dict[str, Any] = dict(op_data)

        while current.get("done") is not True and "error" not in current:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise exceptions.FailedOperationError(
                    f"Timed out waiting for {resource_desc} operation '{op_name}' to complete."
                )
            time.sleep(min(delay, remaining))
            delay = min(delay * 1.5, _REST_LRO_MAX_DELAY_SECONDS)
            poll_resp = self._execute_rest_request(
                "get",
                url,
                resource_desc=f"operation '{op_name}' for {resource_desc}",
            )
            current = self._handle_rest_response(
                poll_resp,
                resource_desc=f"operation '{op_name}' for {resource_desc}",
            )

        return current

    def create_engine(
        self,
        app_id: str,
        engine: de.Engine,
    ) -> de.Engine:
        """Creates a new Gemini App (`Engine`) with `APP_TYPE_INTRANET`.

        Uses `discoveryengine_v1beta.EngineServiceClient.create_engine` so `app_type` and
        `required_subscription_tier` are preserved natively via gRPC LRO polling.

        Args:
            app_id: The unique Discovery Engine `engine_id`.
            engine: Desired `discoveryengine_v1beta.Engine` protobuf message.

        Returns:
            The created `discoveryengine_v1beta.Engine` resource.

        Raises:
            AlreadyExistsError: If an Engine with `app_id` already exists.
            ResourceQuotaExceededError: If API quota is exceeded.
            FailedOperationError: If creation fails, times out, or returns an LRO error.
        """
        parent = self.build_collection_parent()
        request = de.CreateEngineRequest(
            parent=parent,
            engine=engine,
            engine_id=app_id,
        )
        try:
            operation = self.engine_client.create_engine(
                request=request,
                retry=self._write_retry,
                timeout=self.DEFAULT_RPC_TIMEOUT_SECONDS,
            )
            created = operation.result(
                retry=self._write_retry,
                polling=self._lro_polling,
            )
        except api_exceptions.AlreadyExists as e:
            raise exceptions.AlreadyExistsError(
                f"Gemini App '{app_id}' already exists in '{parent}'."
            ) from e
        except api_exceptions.ResourceExhausted as e:
            logger.exception("Gemini quota exceeded during App creation.")
            raise exceptions.ResourceQuotaExceededError(
                "Gemini quota exceeded during App creation."
            ) from e
        except (
            api_exceptions.GoogleAPICallError,
            api_exceptions.RetryError,
            TimeoutError,
        ) as e:
            logger.exception("Failed to create Gemini App '%s' in '%s'.", app_id, parent)
            hint = _license_error_hint(str(e))
            raise exceptions.FailedOperationError(
                f"Failed to create Gemini App '{app_id}' in '{parent}': {e}{hint}"
            ) from e

        if not created:
            raise exceptions.FailedOperationError(
                f"Failed to create Gemini App '{app_id}' in '{parent}'."
            )
        return created

    def update_engine(self, engine: de.Engine) -> de.Engine:
        """Updates mutable fields of an existing Gemini App (`Engine`) in place.

        Args:
            engine: Desired `discoveryengine_v1beta.Engine` protobuf message with `name` populated.

        Returns:
            The updated `discoveryengine_v1beta.Engine` resource.

        Raises:
            ResourceQuotaExceededError: If API quota is exceeded.
            FailedOperationError: If update fails or returns an empty response.
        """
        company = self.get_company_name(engine)
        paths = ["display_name"]
        if company:
            paths.append("common_config.company_name")
        update_mask = field_mask_pb2.FieldMask(paths=paths)
        request = de.UpdateEngineRequest(
            engine=engine,
            update_mask=update_mask,
        )
        try:
            updated = self.engine_client.update_engine(
                request=request,
                retry=self._write_retry,
                timeout=self.DEFAULT_RPC_TIMEOUT_SECONDS,
            )
        except api_exceptions.ResourceExhausted as e:
            logger.exception("Gemini quota exceeded during App update.")
            raise exceptions.ResourceQuotaExceededError(
                "Gemini quota exceeded during App update."
            ) from e
        except api_exceptions.GoogleAPICallError as e:
            logger.exception("Failed to update Gemini App '%s'.", engine.name)
            raise exceptions.FailedOperationError(
                f"Failed to update Gemini App '{engine.name}'."
            ) from e

        if not updated:
            raise exceptions.FailedOperationError(f"Failed to update Gemini App '{engine.name}'.")
        return updated

    def delete_engine(self, app_id: str) -> None:
        """Deletes a Gemini App (`Engine`) by `app_id`.

        Args:
            app_id: The Discovery Engine `engine_id` to delete.

        Raises:
            NotFoundError: If the Engine does not exist.
            FailedOperationError: If deletion fails.
        """
        name = self.build_engine_name(app_id)
        request = de.DeleteEngineRequest(name=name)
        operation = None
        try:
            operation = self.engine_client.delete_engine(
                request=request,
                retry=self._write_retry,
                timeout=self.DEFAULT_RPC_TIMEOUT_SECONDS,
            )
            operation.result(
                retry=self._write_retry,
                polling=self._lro_polling,
            )
        except api_exceptions.NotFound as e:
            raise exceptions.NotFoundError(
                f"Could not find Gemini App '{app_id}' at '{name}'."
            ) from e
        except (
            api_exceptions.GoogleAPICallError,
            api_exceptions.RetryError,
            TimeoutError,
        ) as e:
            # `DeleteEngine` returns a `google.protobuf.Empty` LRO response; some versions of
            # `google-api-core` raise `GoogleAPICallError("... neither response nor error set.")`
            # when unwrapping a completed empty LRO even though deletion succeeded.
            raw_op = getattr(operation, "operation", None)
            if (
                raw_op is not None
                and getattr(raw_op, "done", False)
                and not raw_op.HasField("error")
            ):
                return
            logger.exception("Failed to delete Gemini App '%s'.", name)
            raise exceptions.FailedOperationError(f"Failed to delete Gemini App '{name}'.") from e

    @staticmethod
    def _extract_starter_prompts(ca_data_agent: gda.DataAgent) -> list[dict[str, str]]:
        """Extracts starter prompts from a `DataAgent.published_context`."""
        starter_prompts: list[dict[str, str]] = []
        da_sub = getattr(ca_data_agent, "data_analytics_agent", None)
        if da_sub is not None and "published_context" in da_sub:
            for eq in getattr(da_sub.published_context, "example_queries", []) or []:
                nlq = getattr(eq, "natural_language_question", "")
                if nlq:
                    starter_prompts.append({"text": nlq})
        return starter_prompts

    @staticmethod
    def extract_ca_location(ca_data_agent: gda.DataAgent | None) -> str | None:
        """Extracts the location segment from `ca_data_agent.name`, or `None` if absent."""
        ca_name = str(getattr(ca_data_agent, "name", "") or "")
        ca_parts = ca_name.split("/")
        if "locations" in ca_parts:
            idx = ca_parts.index("locations") + 1
            if idx < len(ca_parts) and ca_parts[idx]:
                return ca_parts[idx]
        return None

    @classmethod
    def _resolve_ca_a2a_endpoint_and_name(cls, ca_data_agent: gda.DataAgent) -> tuple[str, str]:
        """Resolves the Conversational Analytics regional API endpoint and resource name."""
        ca_name = str(getattr(ca_data_agent, "name", "") or "")
        ca_location = cls.extract_ca_location(ca_data_agent) or "global"
        ca_endpoint = ConversationalAnalyticsClient.resolve_api_endpoint(ca_location)
        return ca_endpoint, ca_name

    def _fetch_card_from_ca_a2a(
        self,
        ca_endpoint: str,
        ca_name: str,
    ) -> dict[str, Any]:
        """Fetches the canonical `A2aV1AgentCard` from `/v1beta/a2a/{ca_name}/v1/card`."""
        if not ca_name:
            raise exceptions.FailedOperationError(
                "Cannot fetch Conversational Analytics A2A card: DataAgent 'name' is empty."
            )
        url = f"https://{ca_endpoint}/v1beta/a2a/{ca_name}/v1/card"
        try:
            resp = self.session.get(url, timeout=_HTTP_TIMEOUT_SECONDS)
        except (
            requests_exceptions.RequestException,
            auth_exceptions.GoogleAuthError,
            api_exceptions.GoogleAPICallError,
        ) as e:
            raise exceptions.FailedOperationError(
                f"Failed to fetch Conversational Analytics A2A card from '{url}': {e}"
            ) from e

        status_code = getattr(resp, "status_code", None)
        if status_code == 429:
            raise exceptions.ResourceQuotaExceededError(
                f"Quota exceeded fetching Conversational Analytics A2A card from '{url}': "
                f"{getattr(resp, 'text', '')}"
            )
        if status_code != 200:
            raise exceptions.FailedOperationError(
                f"Failed to fetch Conversational Analytics A2A card from '{url}' "
                f"(HTTP {status_code}): {getattr(resp, 'text', '')}"
            )

        try:
            data = resp.json()
        except (ValueError, TypeError) as e:
            raise exceptions.FailedOperationError(
                f"Invalid JSON in Conversational Analytics A2A card response from '{url}': {e}"
            ) from e

        if not isinstance(data, Mapping) or "url" not in data or "capabilities" not in data:
            raise exceptions.FailedOperationError(
                f"Conversational Analytics A2A card response from '{url}' is missing required "
                "fields ('url', 'capabilities')."
            )
        return dict(data)

    def _resolve_a2a_agent_card(
        self,
        ca_data_agent: gda.DataAgent,
        display_name: str,
        description: str,
    ) -> dict[str, Any]:
        """Retrieves the canonical `A2aV1AgentCard` from Conversational Analytics `/v1/card`.

        Fails fast with `ResourceQuotaExceededError` on HTTP 429 and `FailedOperationError` on
        transport, HTTP status, or JSON schema errors, and applies the effective Gemini
        `name` and `description` overrides.
        """
        ca_endpoint, ca_name = self._resolve_ca_a2a_endpoint_and_name(ca_data_agent)
        card_dict = self._fetch_card_from_ca_a2a(
            ca_endpoint=ca_endpoint,
            ca_name=ca_name,
        )
        card_dict["name"] = display_name
        card_dict["description"] = description
        return card_dict

    def build_default_ca_authorization_name(self) -> str:
        """Builds the Google-managed Conversational Analytics OAuth authorization resource name.

        Discovery Engine recognizes the `geminidataanalytics_<uuid>` authorization ID prefix as
        Google-managed first-party OAuth credentials for BigQuery Conversational Analytics
        (`https://www.googleapis.com/auth/geminidataanalytics` and
        `https://www.googleapis.com/auth/bigquery`) without requiring a manual OAuth client ID or
        `Authorization` resource creation. Using a deterministic UUIDv5 seeded with
        `(project_id, location)` keeps the authorization ID stable across repeated runs and allows
        all Cortex-managed CA agents in the same project and location to share a single per-user
        OAuth consent grant.

        Returns:
            Formatted Discovery Engine `Authorization` resource path.
        """
        scope_key = f"projects/{self._project_id}/locations/{self._location}"
        auth_uuid = uuid.uuid5(uuid.NAMESPACE_URL, scope_key)
        return f"{scope_key}/authorizations/geminidataanalytics_{auth_uuid}"

    @staticmethod
    def has_agent_authorization(agent: Mapping[str, Any]) -> bool:
        """Checks whether `agent` has a non-empty `authorizationConfig.agentAuthorization`.

        Args:
            agent: Registered `Agent` REST payload dictionary.

        Returns:
            True if `authorizationConfig.agentAuthorization` is a non-empty string, else False.
        """
        auth_cfg = agent.get("authorizationConfig")
        return isinstance(auth_cfg, Mapping) and bool(
            str(auth_cfg.get("agentAuthorization", "") or "").strip()
        )

    def build_desired_agent_payload(
        self,
        gemini_agent: GeminiAgentConfig,
        ca_data_agent: gda.DataAgent,
        default_display_name: str = "",
    ) -> dict[str, Any]:
        """Builds the REST JSON payload for registering or updating an Agent in Gemini.

        Args:
            gemini_agent: Validated `GeminiAgentConfig` entry from `config.yaml`.
            ca_data_agent: Live `DataAgent` resource fetched from Conversational Analytics.
            default_display_name: Fallback display name from `conversationalAnalytics.agents`.

        Returns:
            Dictionary payload matching the Discovery Engine `Agent` REST resource schema.
        """
        display_name = (
            gemini_agent.display_name
            or default_display_name
            or getattr(ca_data_agent, "display_name", "")
            or gemini_agent.agent_id
        )
        description = (
            getattr(ca_data_agent, "description", "")
            or f"Cortex Conversational Analytics Agent ({gemini_agent.agent_id})"
        )
        starter_prompts = self._extract_starter_prompts(ca_data_agent)
        agent_card = self._resolve_a2a_agent_card(
            ca_data_agent=ca_data_agent,
            display_name=display_name,
            description=description,
        )

        payload: dict[str, Any] = {
            "displayName": display_name,
            "description": description,
            # Default Google-managed OAuth credentials for BigQuery Conversational Analytics A2A
            # endpoints (prevents HTTP 401 UNAUTHENTICATED on invocation while enforcing end-user
            # BigQuery IAM / Row-Level Security / Column-Level Security).
            "authorizationConfig": {
                "agentAuthorization": self.build_default_ca_authorization_name(),
            },
            "a2aAgentDefinition": {
                "jsonAgentCard": json.dumps(agent_card, sort_keys=True),
            },
            "sharingConfig": {"scope": "ALL_USERS"},
        }
        if starter_prompts:
            payload["starterPrompts"] = starter_prompts
        return payload

    def _build_rest_url(self, resource_path: str, api_version: str = "v1alpha") -> str:
        """Builds the Discovery Engine HTTPS REST URL for a resource path."""
        endpoint = self.resolve_api_endpoint(self._location)
        return f"https://{endpoint}/{api_version}/{resource_path.lstrip('/')}"

    def _execute_rest_request(
        self,
        method: str,
        url: str,
        *,
        resource_desc: str,
        **kwargs: Any,
    ) -> requests.Response:
        """Executes an authenticated REST HTTP request and translates transport/auth errors."""
        try:
            req_fn = getattr(self.session, method)
            response: requests.Response = req_fn(url, timeout=_HTTP_TIMEOUT_SECONDS, **kwargs)
            return response
        except (requests_exceptions.RequestException, auth_exceptions.GoogleAuthError) as e:
            logger.exception("HTTP %s request failed for %s.", method.upper(), resource_desc)
            raise exceptions.FailedOperationError(f"Failed to access {resource_desc}: {e}") from e

    @staticmethod
    def _handle_rest_response(
        response: requests.Response,
        resource_desc: str,
        not_found_msg: str | None = None,
    ) -> dict[str, Any]:
        """Validates an HTTP response from `AuthorizedSession` and parses JSON."""
        status_code = getattr(response, "status_code", 200)
        if status_code == 404:
            raise exceptions.NotFoundError(not_found_msg or f"Could not find {resource_desc}.")
        if status_code == 409:
            raise exceptions.AlreadyExistsError(f"{resource_desc} already exists.")
        if status_code == 429:
            raise exceptions.ResourceQuotaExceededError(
                f"Quota exceeded while accessing {resource_desc}."
            )
        if status_code >= 400:
            raw_text = getattr(response, "text", "") or ""
            body_preview = raw_text[:500]
            hint = _license_error_hint(raw_text)
            raise exceptions.FailedOperationError(
                f"HTTP {status_code} error for {resource_desc}: {body_preview}{hint}"
            )
        if not getattr(response, "content", b""):
            return {}
        try:
            data = response.json()
        except ValueError as e:
            raise exceptions.FailedOperationError(
                f"Invalid JSON response while accessing {resource_desc}: {e}"
            ) from e
        return data if isinstance(data, dict) else {}

    def list_registered_agents(self, app_id: str) -> list[dict[str, Any]]:
        """Lists all registered Agents under `assistants/default_assistant` for an App.

        Handles `nextPageToken` pagination across all pages returned by Discovery Engine.

        Args:
            app_id: The Discovery Engine `engine_id`.

        Returns:
            List of registered Agent dictionaries.

        Raises:
            NotFoundError: If the parent App or default assistant does not exist.
            ResourceQuotaExceededError: If API quota is exceeded.
            FailedOperationError: For other HTTP errors.
        """
        assistant_name = self.build_assistant_name(app_id)
        url = self._build_rest_url(f"{assistant_name}/agents")
        resource_desc = f"agents in Gemini App '{app_id}'"

        all_agents: list[dict[str, Any]] = []
        next_page_token = ""

        while True:
            req_kwargs: dict[str, Any] = {}
            if next_page_token:
                req_kwargs["params"] = {"pageToken": next_page_token}
            response = self._execute_rest_request(
                "get", url, resource_desc=resource_desc, **req_kwargs
            )
            data = self._handle_rest_response(
                response,
                resource_desc=resource_desc,
            )
            page_agents = data.get("agents", [])
            if isinstance(page_agents, list):
                all_agents.extend(page_agents)

            token = str(data.get("nextPageToken", "") or "")
            if not token or token == next_page_token:
                break
            next_page_token = token

        return all_agents

    @staticmethod
    def matches_ca_agent_card_url(
        agent: Mapping[str, Any],
        agent_id: str,
        project_id: str | None = None,
        ca_location: str | None = None,
    ) -> bool:
        """Checks whether a Gemini Agent's `jsonAgentCard` URL targets `agent_id`.

        Args:
            agent: Registered `Agent` REST payload dictionary.
            agent_id: Expected Conversational Analytics `DataAgent` identifier.
            project_id: Optional GCP project ID to verify in the `/projects/{project_id}/`
                resource path segment of `card["url"]`.
            ca_location: Optional Conversational Analytics location to verify in the
                `/locations/{ca_location}/` resource path segment of `card["url"]`.

        Returns:
            True if `a2aAgentDefinition.jsonAgentCard` parses as JSON and its `url` matches
            the expected `/projects/{project_id}/locations/{ca_location}/dataAgents/{agent_id}`
            path, else False.
        """
        a2a_def = agent.get("a2aAgentDefinition")
        if not isinstance(a2a_def, Mapping):
            return False
        raw_card = a2a_def.get("jsonAgentCard")
        if not isinstance(raw_card, str) or not raw_card.strip():
            return False
        try:
            card_obj = json.loads(raw_card)
        except ValueError:
            return False
        if not isinstance(card_obj, Mapping):
            return False
        card_url = str(card_obj.get("url", "")).rstrip("/")
        if project_id and f"/projects/{project_id}/" not in card_url:
            return False
        normalized_loc = (ca_location or "").strip().lower()
        if normalized_loc and f"/locations/{normalized_loc}/" not in card_url:
            return False
        return card_url.endswith(f"/dataAgents/{agent_id}")

    def _find_registered_agent_via_list(
        self,
        app_id: str,
        agent_id: str,
        ca_location: str | None = None,
    ) -> dict[str, Any]:
        """Scans `list_registered_agents(app_id)` to resolve an Agent by card URL or ID suffix.

        Prioritizes canonical `matches_ca_agent_card_url` matches across all listed agents before
        falling back to a resource name ending with `/agents/{agent_id}`.

        Raises:
            NotFoundError: If no matching registered Agent is found in `app_id`.
            ResourceQuotaExceededError: If API quota is exceeded.
            FailedOperationError: For other HTTP errors.
        """
        agent_name = self.build_registered_agent_name(app_id, agent_id)
        id_fallback: dict[str, Any] | None = None
        try:
            for item in self.list_registered_agents(app_id):
                if self.matches_ca_agent_card_url(
                    item,
                    agent_id,
                    project_id=self._project_id,
                    ca_location=ca_location,
                ):
                    return item
                if id_fallback is None and str(item.get("name", "")).endswith(
                    f"/agents/{agent_id}"
                ):
                    id_fallback = item
        except exceptions.NotFoundError:
            pass

        if id_fallback is not None:
            return id_fallback

        raise exceptions.NotFoundError(
            f"Could not find Gemini Agent '{agent_id}' at '{agent_name}'."
        )

    def get_registered_agent(
        self,
        app_id: str,
        agent_id: str,
        ca_location: str | None = None,
    ) -> dict[str, Any]:
        """Retrieves a registered Agent in a Gemini App.

        Matches existing agents by checking `agents.list` and matching the canonical
        Conversational Analytics Data Agent resource path (`.../dataAgents/{agent_id}`)
        inside `a2aAgentDefinition.jsonAgentCard.url` (or resource name suffix
        `.../agents/{agent_id}`), leaving unrelated agents on shared Apps untouched.

        Args:
            app_id: The Discovery Engine `engine_id`.
            agent_id: Configured `agentId` for the Gemini agent.
            ca_location: Optional Conversational Analytics location to match in the card URL.

        Returns:
            Dictionary representation of the registered Agent resource.

        Raises:
            NotFoundError: If the registered Agent is not found.
            ResourceQuotaExceededError: If API quota is exceeded.
            FailedOperationError: For other HTTP errors.
        """
        agent_name = self.build_registered_agent_name(app_id, agent_id)
        url = self._build_rest_url(agent_name)
        resource_desc = f"Gemini Agent '{agent_id}'"
        response = self._execute_rest_request("get", url, resource_desc=resource_desc)
        if getattr(response, "status_code", 200) != 404:
            return self._handle_rest_response(
                response,
                resource_desc=resource_desc,
                not_found_msg=f"Could not find Gemini Agent '{agent_id}' at '{agent_name}'.",
            )

        return self._find_registered_agent_via_list(
            app_id=app_id,
            agent_id=agent_id,
            ca_location=ca_location,
        )

    def create_registered_agent(
        self,
        app_id: str,
        agent_id: str,
        payload: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Registers a new Agent under `assistants/default_assistant/agents`.

        Args:
            app_id: The Discovery Engine `engine_id`.
            agent_id: Desired `agentId` for logging and error descriptions.
            payload: Agent resource JSON mapping.

        Returns:
            Created Agent dictionary returned by the API.

        Raises:
            AlreadyExistsError: If an Agent with the given ID already exists.
            NotFoundError: If the parent App does not exist.
            ResourceQuotaExceededError: If API quota is exceeded.
            FailedOperationError: For other HTTP errors.
        """
        assistant_name = self.build_assistant_name(app_id)
        url = self._build_rest_url(f"{assistant_name}/agents")
        resource_desc = f"Gemini Agent '{agent_id}' in App '{app_id}'"
        response = self._execute_rest_request(
            "post",
            url,
            resource_desc=resource_desc,
            json=dict(payload),
        )
        return self._handle_rest_response(
            response,
            resource_desc=resource_desc,
        )

    def update_registered_agent(
        self,
        app_id: str,
        agent_id: str,
        payload: Mapping[str, Any],
        existing_name: str | None = None,
        existing_agent: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Updates an existing registered Agent in place via HTTP PATCH.

        Omits `sharingConfig` from `updateMask` to preserve admin-configured Console sharing,
        preserves any existing non-empty `authorizationConfig` configured in the Console (while
        backfilling default OAuth configuration if missing), and explicitly includes
        `starterPrompts` (defaulting to `[]`) so removed upstream golden queries clear stale
        starter prompts on the server.

        Args:
            app_id: The Discovery Engine `engine_id`.
            agent_id: Configured `agentId` of the registered Agent.
            payload: Desired Agent resource JSON mapping.
            existing_name: Optional full resource name from a prior `get_registered_agent` call.
            existing_agent: Optional existing Agent dictionary from `get_registered_agent` used to
                preserve existing Console-configured authorization settings.

        Returns:
            Updated Agent dictionary returned by the API.

        Raises:
            NotFoundError: If the target Agent does not exist.
            ResourceQuotaExceededError: If API quota is exceeded.
            FailedOperationError: For other HTTP errors.
        """
        target_name = existing_name or self.build_registered_agent_name(app_id, agent_id)
        url = self._build_rest_url(target_name)
        excluded_fields = {"sharingConfig"}
        if existing_agent is not None and self.has_agent_authorization(existing_agent):
            excluded_fields.add("authorizationConfig")
        patch_payload = {k: v for k, v in payload.items() if k not in excluded_fields}
        patch_payload.setdefault("starterPrompts", [])
        update_mask = ",".join(sorted(patch_payload.keys()))
        resource_desc = f"Gemini Agent '{agent_id}' in App '{app_id}'"
        response = self._execute_rest_request(
            "patch",
            url,
            resource_desc=resource_desc,
            params={"updateMask": update_mask},
            json=patch_payload,
        )
        return self._handle_rest_response(
            response,
            resource_desc=resource_desc,
        )

    def delete_registered_agent(
        self,
        app_id: str,
        agent_id: str,
        existing_name: str | None = None,
    ) -> None:
        """Deletes a registered Agent from a Gemini App and polls its LRO to completion.

        If `existing_name` is omitted and Discovery Engine assigned a server-generated
        numeric ID (`.../agents/{numeric_id}`), falls back to `_find_registered_agent_via_list`
        to resolve the canonical resource name before deleting.

        Args:
            app_id: The Discovery Engine `engine_id`.
            agent_id: Configured `agentId` of the registered Agent.
            existing_name: Optional full resource name from a prior `get_registered_agent` call.

        Raises:
            NotFoundError: If the target Agent does not exist.
            ResourceQuotaExceededError: If API quota is exceeded.
            FailedOperationError: If deletion fails, times out, or returns an LRO error.
        """
        target_name = existing_name or self.build_registered_agent_name(app_id, agent_id)
        url = self._build_rest_url(target_name)
        resource_desc = f"Gemini Agent '{agent_id}' in App '{app_id}'"
        response = self._execute_rest_request("delete", url, resource_desc=resource_desc)
        if existing_name is None and getattr(response, "status_code", 200) == 404:
            existing = self._find_registered_agent_via_list(app_id=app_id, agent_id=agent_id)
            resolved_name = str(existing.get("name", ""))
            if resolved_name and resolved_name != target_name:
                target_name = resolved_name
                response = self._execute_rest_request(
                    "delete",
                    self._build_rest_url(target_name),
                    resource_desc=resource_desc,
                )
        op_data = self._handle_rest_response(
            response,
            resource_desc=resource_desc,
            not_found_msg=f"Could not find Gemini Agent '{agent_id}' at '{target_name}'.",
        )
        op_data = self._poll_rest_operation(op_data, resource_desc=resource_desc)
        if "error" in op_data:
            raise exceptions.FailedOperationError(
                f"Failed to delete {resource_desc}: {op_data['error']}"
            )

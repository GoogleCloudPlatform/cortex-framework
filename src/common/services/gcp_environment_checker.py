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

import dataclasses
import enum
import logging
import sys
from collections.abc import Callable, Collection, Mapping, Sequence
from typing import Any

from google.api_core.exceptions import Forbidden, GoogleAPICallError
from google.auth.exceptions import GoogleAuthError

from common.builders.security_resolver import (
    domain_rule_matches_module,
    get_global_security,
    resolve_policy_tag_uri,
)
from common.clients import analytics_hub
from common.clients.analytics_hub import AnalyticsHubClient, SubscriptionInfo
from common.clients.bigquery_reservation import BigQueryReservationClient
from common.clients.bq.bigquery import BigQueryManager
from common.clients.datacatalog import DataCatalogClient, parse_policy_tag_uri
from common.clients.resource_manager import ResourceManagerClient
from common.clients.service_usage import ServiceUsageClient
from common.errors import CortexConfigError, CortexGcpError
from common.schemas.config_schema import GlobalConfig
from common.schemas.enums import MaterializationType
from common.schemas.table_settings_schema import (
    extract_foundation_table_items,
    iter_enabled_product_table_items,
)
from common.schemas.workspace_schema import ResolvedWorkspace

logger = logging.getLogger(__name__)

# BigQuery Dataset linkedDatasetMetadata.linkState values
# (https://cloud.google.com/bigquery/docs/reference/rest/v2/datasets#LinkState).
# LINK_STATE_UNSPECIFIED is documented as "Default to the LINKED state".
LINK_STATE_UNLINKED = "UNLINKED"
LINK_STATES_QUERYABLE = frozenset({"LINKED", "LINK_STATE_UNSPECIFIED"})

# BigQuery Dataset.type value for Analytics Hub linked datasets.
DATASET_TYPE_LINKED = "LINKED"


@dataclasses.dataclass
class _SecurityPreflightPlan:
    """Aggregated security items requiring GCP preflight checks."""

    enabled: bool = False
    policy_tag_uris: set[str] = dataclasses.field(default_factory=set)
    cls_target_projects: set[str] = dataclasses.field(default_factory=set)


class PreflightScope(enum.Flag):
    """Scopes for GCP environment preflight validation."""

    BUILD_INPUTS = enum.auto()
    DEPLOYMENT_TARGETS = enum.auto()
    ALL = BUILD_INPUTS | DEPLOYMENT_TARGETS


class GcpEnvironmentChecker:
    """Service for checking and validating GCP project environment and required APIs."""

    def __init__(
        self,
        config: GlobalConfig,
        enable_apis: bool = False,
        create_datasets: bool = False,
        bq_manager: BigQueryManager | None = None,
        service_usage_client: ServiceUsageClient | None = None,
        resource_manager_client: ResourceManagerClient | None = None,
        bq_reservation_client: BigQueryReservationClient | None = None,
        analytics_hub_client: AnalyticsHubClient | None = None,
        datacatalog_client: DataCatalogClient | None = None,
        workspace: ResolvedWorkspace | None = None,
        dry_run: bool = False,
    ) -> None:
        """Initializes the environment checker.

        Args:
            config: The global configuration instance.
            enable_apis: Whether to automatically enable missing APIs without prompting.
            create_datasets: Whether to automatically create missing datasets without prompting.
            bq_manager: Optional injected BigQueryManager client.
            service_usage_client: Optional injected ServiceUsageClient.
            resource_manager_client: Optional injected ResourceManagerClient.
            bq_reservation_client: Optional injected BigQueryReservationClient.
            analytics_hub_client: Optional injected AnalyticsHubClient.
            datacatalog_client: Optional injected DataCatalogClient.
            workspace: Optional resolved workspace used to inspect module-level security.
            dry_run: Whether to run in strictly check-only, non-interactive dry-run mode.

        Raises:
            CortexConfigError: If both `dry_run` and `enable_apis` are enabled.
        """
        self.validate_dry_run_options(dry_run=dry_run, enable_apis=enable_apis)
        self.config = config
        self.workspace = workspace
        self.enable_apis = enable_apis
        self.create_datasets = create_datasets
        self.dry_run = bool(dry_run)
        self._service_usage_client = service_usage_client
        self._bq_manager = bq_manager
        self._resource_manager_client = resource_manager_client
        self._bq_reservation_client = bq_reservation_client
        self._analytics_hub_client = analytics_hub_client
        self._datacatalog_client = datacatalog_client
        self._security_preflight_plan: _SecurityPreflightPlan | None = None
        self._deployment_targets_validated: bool = False
        self._validated_apis: set[tuple[str, str]] = set()
        # Whether the checks that ``enable_apis`` and ``create_datasets`` apply to have run.
        self._apis_checked: bool = False
        self._creatable_datasets_checked: bool = False

    @staticmethod
    def validate_dry_run_options(*, dry_run: bool, enable_apis: bool) -> None:
        """Validates that `--dry-run` and `--enable-apis` are not combined.

        Args:
            dry_run: Whether dry-run mode is enabled.
            enable_apis: Whether auto-enabling missing APIs is enabled.

        Raises:
            CortexConfigError: If both `dry_run` and `enable_apis` are True.
        """
        if dry_run and enable_apis:
            raise CortexConfigError(
                "Cannot combine '--dry-run' and '--enable-apis' because dry-run mode must not "
                "mutate GCP project APIs.",
                hint="Remove '--enable-apis' when running with '--dry-run'.",
            )

    @property
    def service_usage_client(self) -> ServiceUsageClient:
        """Gets the ServiceUsageClient instance.

        Returns:
            The active ServiceUsageClient instance.
        """
        if self._service_usage_client is None:
            self._service_usage_client = ServiceUsageClient()
        return self._service_usage_client

    @property
    def bq_manager(self) -> BigQueryManager:
        """Gets the BigQueryManager instance.

        Returns:
            The active BigQueryManager instance.
        """
        if self._bq_manager is None:
            self._bq_manager = BigQueryManager()
        return self._bq_manager

    @property
    def resource_manager_client(self) -> ResourceManagerClient:
        """Gets the ResourceManagerClient instance.

        Returns:
            The active ResourceManagerClient instance.
        """
        if self._resource_manager_client is None:
            self._resource_manager_client = ResourceManagerClient()
        return self._resource_manager_client

    @property
    def bq_reservation_client(self) -> BigQueryReservationClient:
        """Gets the BigQueryReservationClient instance.

        Returns:
            The active BigQueryReservationClient instance.
        """
        if self._bq_reservation_client is None:
            self._bq_reservation_client = BigQueryReservationClient()
        return self._bq_reservation_client

    @property
    def analytics_hub_client(self) -> AnalyticsHubClient:
        """Gets the AnalyticsHubClient instance.

        Returns:
            The active AnalyticsHubClient instance.
        """
        if self._analytics_hub_client is None:
            self._analytics_hub_client = AnalyticsHubClient()
        return self._analytics_hub_client

    @property
    def datacatalog_client(self) -> DataCatalogClient:
        """Lazily initializes and returns the DataCatalogClient instance.

        Returns:
            The active DataCatalogClient instance.
        """
        if self._datacatalog_client is None:
            self._datacatalog_client = DataCatalogClient()
        return self._datacatalog_client

    @property
    def apis_checked(self) -> bool:
        """Whether an API check has run on this checker; ``enable_apis`` applies to it."""
        return self._apis_checked

    @property
    def creatable_datasets_checked(self) -> bool:
        """Whether a check of datasets that are created when missing has run on this checker.

        ``create_datasets`` applies to it. Target datasets and the caller's provisionable
        datasets are created when missing; source datasets are not.
        """
        return self._creatable_datasets_checked

    def validate_build_inputs(self) -> bool:
        """Validates GCP inputs required to build the Dataform workspace.

        Returns:
            True if all build-input validation checks pass.
        """
        logger.info("Starting GCP build-input validations...")
        logger.info("Step 1: Validating required build-input APIs...")
        self.validate_apis(scope=PreflightScope.BUILD_INPUTS)
        logger.info("Step 2: Validating source datasets...")
        self.validate_datasets(scope=PreflightScope.BUILD_INPUTS)
        logger.info("Step 3: Validating source dataset locations...")
        self.validate_dataset_location(scope=PreflightScope.BUILD_INPUTS)
        logger.info("Step 4: Validating Analytics Hub linked datasets...")
        self.validate_analytics_hub_datasets()
        logger.info("GCP build-input validations passed.")
        return True

    def validate_deployment_targets(
        self,
        additional_apis: Mapping[str, Collection[str]] | None = None,
    ) -> bool:
        """Validates GCP deployment targets (APIs, target datasets, locations, capacity, security).

        Args:
            additional_apis: Optional mapping of project IDs to APIs that the caller needs on
                top of the ones required by the deployment targets.

        Returns:
            True if all deployment-target validation checks pass.
        """
        if self._deployment_targets_validated:
            # The targets passed before; only the caller's own APIs can still be unchecked.
            if additional_apis:
                self.ensure_apis_enabled(additional_apis)
            return True
        logger.info("Starting GCP deployment-target validations...")
        logger.info("Step 1: Validating required deployment-target APIs...")
        self.validate_apis(scope=PreflightScope.DEPLOYMENT_TARGETS, additional_apis=additional_apis)
        logger.info("Step 2: Validating target datasets...")
        self.validate_datasets(scope=PreflightScope.DEPLOYMENT_TARGETS)
        logger.info("Step 3: Validating target dataset locations...")
        self.validate_dataset_location(scope=PreflightScope.DEPLOYMENT_TARGETS)
        logger.info("Step 4: Validating catalog capacity reservations...")
        self.validate_catalog_capacity()
        logger.info("Step 5: Validating Row/Column security preflight (Policy Tags)...")
        self.validate_security()
        self._deployment_targets_validated = True
        logger.info("GCP deployment-target validations passed.")
        return True

    def validate_all(
        self,
        additional_apis: Mapping[str, Collection[str]] | None = None,
        provisionable_datasets: Collection[tuple[str, str]] = (),
    ) -> bool:
        """Runs all GCP environment validations sequentially.

        Args:
            additional_apis: Optional mapping of project IDs to APIs that the caller needs on
                top of the ones required by the data configuration.
            provisionable_datasets: Optional (project_id, dataset_id) tuples of datasets that
                the caller populates itself; see ``validate_datasets()``.

        Returns:
            True if all validation checks pass.
        """
        logger.info("Starting GCP Environment validations...")
        logger.info("Step 1: Validating required APIs...")
        self.validate_apis(additional_apis=additional_apis)
        logger.info("Step 2: Validating datasets...")
        self.validate_datasets(provisionable_datasets=provisionable_datasets)
        logger.info("Step 3: Validating dataset locations...")
        self.validate_dataset_location()
        logger.info("Step 4: Validating Analytics Hub linked datasets...")
        self.validate_analytics_hub_datasets()
        logger.info("Step 5: Validating catalog capacity reservations...")
        self.validate_catalog_capacity()
        logger.info("Step 6: Validating Row/Column security preflight (Policy Tags)...")
        self.validate_security()
        self._deployment_targets_validated = True
        logger.info("All GCP Environment validations passed.")
        return True

    @staticmethod
    def _is_interactive_stdin() -> bool:
        """Returns True when ``sys.stdin`` is attached to an interactive TTY."""
        stdin = sys.stdin
        if stdin is None:
            return False
        isatty = getattr(stdin, "isatty", None)
        if not callable(isatty):
            return False
        try:
            return bool(isatty())
        except (OSError, ValueError):
            return False

    def _prompt_and_act(
        self,
        missing_items: Sequence[Any],
        flag: bool,
        prompt_msg: str,
        action_fn: Callable[[Sequence[Any]], bool],
    ) -> bool:
        """Consolidates the check -> prompt -> act flow.

        Args:
            missing_items: The sequence of missing items to resolve.
            flag: Automatic resolution flag (if True, acts without prompting).
            prompt_msg: The prompt string to display to the user if flag is False.
            action_fn: The callback function to execute on missing_items.

        Returns:
            True if resolved or no missing items, False if stopped or resolution failed.
        """
        if not missing_items:
            return True

        if self.dry_run:
            return False

        if flag:
            return action_fn(missing_items)

        if not self._is_interactive_stdin():
            logger.warning("Non-interactive stdin detected; skipping confirmation prompt.")
            return False

        try:
            response = input(prompt_msg)
        except EOFError:
            return False
        if response.lower() in ["y", "yes"]:
            return action_fn(missing_items)
        else:
            return False

    def _get_required_apis(
        self,
        scope: PreflightScope = PreflightScope.ALL,
    ) -> dict[str, set[str]]:
        """Gathers required GCP APIs per project from configuration for ``scope``.

        Args:
            scope: Bitmask controlling whether build-input and/or deployment-target APIs
                are collected.

        Returns:
            A mapping of project ID strings to sets of required API service names.
        """
        required_apis: dict[str, set[str]] = {}
        include_inputs = PreflightScope.BUILD_INPUTS in scope
        include_targets = PreflightScope.DEPLOYMENT_TARGETS in scope

        # BigQuery APIs split by source (inputs) vs target (deployment targets) projects.
        if include_inputs and include_targets:
            for ds in self.config.data.datasets:
                required_apis.setdefault(ds.project_id, set()).add("bigquery.googleapis.com")
        else:
            if include_inputs:
                for proj, _ in self._get_source_datasets():
                    required_apis.setdefault(proj, set()).add("bigquery.googleapis.com")

            if include_targets:
                for proj, _ in self._get_target_datasets():
                    required_apis.setdefault(proj, set()).add("bigquery.googleapis.com")

        # External Catalog APIs
        for catalog in getattr(self.config.data.modules, "catalogs", []):
            if catalog.enabled:
                proj = catalog.connection_settings.project_id
                cat_type = getattr(catalog, "type", "lakehouse_delta_share")
                if cat_type == "analytics_hub":
                    if include_inputs:
                        required_apis.setdefault(proj, set()).add("analyticshub.googleapis.com")
                        required_apis.setdefault(proj, set()).add("bigquery.googleapis.com")
                else:
                    if include_inputs:
                        required_apis.setdefault(proj, set()).add("biglake.googleapis.com")
                    if include_targets:
                        required_apis.setdefault(proj, set()).add("bigquery.googleapis.com")
                        required_apis.setdefault(proj, set()).add(
                            "bigqueryreservation.googleapis.com"
                        )
                        required_apis.setdefault(proj, set()).add(
                            "cloudresourcemanager.googleapis.com"
                        )

        if include_targets:
            plan = self._collect_security_preflight_plan()
            for proj, apis in self._get_security_required_apis(plan).items():
                required_apis.setdefault(proj, set()).update(apis)

        return required_apis

    def validate_apis(
        self,
        scope: PreflightScope = PreflightScope.ALL,
        additional_apis: Mapping[str, Collection[str]] | None = None,
    ) -> bool:
        """Validates the APIs the configuration requires for ``scope``, plus the caller's own.

        Args:
            scope: Bitmask controlling which configuration-derived APIs are checked.
            additional_apis: Optional mapping of project IDs to APIs that the caller needs on
                top of those. They are checked in the same pass, so the user is prompted once
                per project.

        Returns:
            True if all required APIs are enabled.

        Raises:
            CortexGcpError: If required APIs cannot be checked or enabled.
        """
        required_apis = self._get_required_apis(scope=scope)
        for project_id, apis in (additional_apis or {}).items():
            required_apis.setdefault(project_id, set()).update(apis)
        return self.ensure_apis_enabled(required_apis)

    def ensure_apis_enabled(self, apis_by_project: Mapping[str, Collection[str]]) -> bool:
        """Checks that the given APIs are enabled, offering to enable the missing ones.

        Each API is checked once per project for the lifetime of this checker, and the user is
        prompted once per project.

        Args:
            apis_by_project: Mapping of project IDs to the APIs required on them.

        Returns:
            True if all the APIs are enabled.

        Raises:
            CortexGcpError: If an API cannot be checked or enabled.
        """
        self._apis_checked = True
        logger.info("Validating required APIs...")
        for project_id, apis in apis_by_project.items():
            unchecked = [
                api for api in sorted(set(apis)) if (project_id, api) not in self._validated_apis
            ]
            if not unchecked:
                continue
            missing = []
            for api in unchecked:
                try:
                    if not self.service_usage_client.is_api_enabled(project_id, api):
                        missing.append(api)
                    else:
                        self._validated_apis.add((project_id, api))
                except Forbidden as e:
                    # Covers gRPC PermissionDenied (subclass of Forbidden) and HTTP 403 Forbidden.
                    # Least-privilege principals without serviceusage.services.get can still run
                    # downstream service RPCs authoritatively unless --enable-apis or --dry-run
                    # explicitly requests strict API verification/enablement.
                    if not self.enable_apis and not self.dry_run:
                        logger.warning(
                            "Unable to verify API '%s' on project '%s' due to insufficient "
                            "Service Usage permissions (serviceusage.services.get); continuing "
                            "and deferring to downstream service RPCs: %s",
                            api,
                            project_id,
                            e,
                        )
                        continue
                    raise CortexGcpError(
                        f"Unable to check API '{api}' on project '{project_id}' due to error: {e}",
                        hint=(
                            "Verify your Google Cloud credentials and that project "
                            f"'{project_id}' exists and grants 'serviceusage.services.get'."
                        ),
                    ) from e
                except (GoogleAPICallError, GoogleAuthError) as e:
                    raise CortexGcpError(
                        f"Unable to check API '{api}' on project '{project_id}' due to error: {e}",
                        hint=(
                            "Verify your Google Cloud credentials and that project "
                            f"'{project_id}' exists and is accessible."
                        ),
                    ) from e

            if missing:
                logger.warning("Missing APIs on project %s: %s", project_id, missing)

                def action(m, pid=project_id):
                    logger.info("Enabling missing APIs on project %s...", pid)
                    return all(self.service_usage_client.enable_api(pid, api) for api in m)

                if not self._prompt_and_act(
                    missing,
                    self.enable_apis,
                    f"APIs {missing} are missing on project {project_id}. Enable them? [Y/n]: ",
                    action,
                ):
                    apis_str = ", ".join(missing)
                    raise CortexGcpError(
                        f"APIs [{apis_str}] are required but not enabled on project '{project_id}'",
                        hint=(
                            f"Enable the required APIs using: gcloud services enable {apis_str} "
                            f"--project={project_id}"
                        ),
                    )
                for api in missing:
                    self._validated_apis.add((project_id, api))

        return True

    def _get_target_datasets(self) -> set[tuple[str, str]]:
        """Collects all target dataset tuples (project_id, dataset_id) from config.

        Includes ``data.defaultAssertionDataset`` per target project only when
        ``data.assertionsEnabled`` is True.

        Returns:
            A set of (project_id, dataset_id) tuples.
        """
        target_datasets = set()
        target_projects = set()
        foundation_mods = getattr(self.config.data.modules, "foundation", [])
        product_mods = getattr(self.config.data.modules, "product", [])
        for mod in [*foundation_mods, *product_mods]:
            tgt_id = getattr(mod, "data_target_id", None)
            if mod.enabled and not getattr(mod, "external", False) and tgt_id:
                target = self.config.get_dataset(tgt_id)
                target_datasets.add((target.project_id, target.dataset_id))
                target_projects.add(target.project_id)

        if target_projects and self.config.data.assertions_enabled:
            assertion_ds = self.config.data.default_assertion_dataset
            for proj in target_projects:
                target_datasets.add((proj, assertion_ds))

        return target_datasets

    def _get_source_datasets(self) -> set[tuple[str, str]]:
        """Collects all source dataset tuples (project_id, dataset_id) from config.

        Returns:
            A set of (project_id, dataset_id) tuples.
        """
        source_datasets: set[tuple[str, str]] = set()
        foundation_mods = getattr(self.config.data.modules, "foundation", [])
        product_mods = getattr(self.config.data.modules, "product", [])
        for mod in [*foundation_mods, *product_mods]:
            ds_id = getattr(mod, "data_source_id", None)
            if mod.enabled and ds_id:
                source = self.config.get_dataset(ds_id)
                source_datasets.add((source.project_id, source.dataset_id))
        return source_datasets

    def validate_datasets(
        self,
        scope: PreflightScope = PreflightScope.ALL,
        provisionable_datasets: Collection[tuple[str, str]] = (),
    ) -> bool:
        """Validates that datasets in ``scope`` exist.

        Source datasets must exist. Target datasets and ``provisionable_datasets`` are created
        when missing, after one prompt unless ``self.create_datasets`` is True.

        Args:
            scope: Bitmask controlling whether source and/or target datasets are checked.
            provisionable_datasets: Optional (project_id, dataset_id) tuples of build inputs
                that the caller populates itself. They are created when missing instead of
                being required to exist. They are ignored unless ``scope`` covers build inputs.

        Returns:
            True if all checked datasets exist or are created.

        Raises:
            CortexGcpError: If required datasets are missing or creation fails.
        """
        include_inputs = PreflightScope.BUILD_INPUTS in scope
        include_targets = PreflightScope.DEPLOYMENT_TARGETS in scope

        if include_targets or (include_inputs and provisionable_datasets):
            self._creatable_datasets_checked = True

        logger.info("Validating datasets...")
        default_location = self.config.data.big_query_location
        # Datasets that are created when missing, in one pass and with one prompt.
        creatable_datasets: set[tuple[str, str]] = set()

        if include_inputs:
            provisionable = set(provisionable_datasets)
            creatable_datasets |= provisionable
            source_datasets = self._get_source_datasets() - provisionable
            missing_sources = []
            for proj, ds in source_datasets:
                if not self.bq_manager.get_dataset(proj, ds):
                    missing_sources.append((proj, ds))

            if missing_sources:
                formatted_sources = ", ".join([f"'{proj}.{ds}'" for proj, ds in missing_sources])
                raise CortexGcpError(
                    f"Source datasets are missing: {formatted_sources}",
                    hint=(
                        "Verify that the source datasets exist in BigQuery and the dataset "
                        "names are spelled correctly in config.yaml."
                    ),
                )

        if include_targets:
            creatable_datasets |= self._get_target_datasets()

        missing_datasets = []
        for proj, ds in creatable_datasets:
            if not self.bq_manager.get_dataset(proj, ds):
                missing_datasets.append((proj, ds))

        if not missing_datasets:
            logger.info("All required datasets exist.")
            return True

        logger.info("The following datasets are missing:\n%s", missing_datasets)

        def action(m):
            logger.info("Creating missing datasets...")
            all_success = True
            for proj, ds in m:
                if not self.bq_manager.create_dataset(proj, ds, location=default_location):
                    all_success = False
            return all_success

        formatted_targets = "\n".join([f"- {ds} ({proj})" for proj, ds in missing_datasets])
        prompt_msg = (
            f"The following datasets are missing:\n{formatted_targets}\nCreate them? [Y/n]: "
        )
        if not self._prompt_and_act(missing_datasets, self.create_datasets, prompt_msg, action):
            targets_str = ", ".join([f"'{proj}.{ds}'" for proj, ds in missing_datasets])
            raise CortexGcpError(
                f"Target datasets are missing and could not be created: {targets_str}",
                hint=("Run with '--create-datasets' or create the datasets manually in BigQuery."),
            )

        return True

    def _enabled_analytics_hub_catalogs(self) -> list[Any]:
        """Returns enabled catalogs of type 'analytics_hub'."""
        return [
            c
            for c in getattr(self.config.data.modules, "catalogs", []) or []
            if c.enabled and getattr(c, "type", None) == "analytics_hub"
        ]

    def validate_analytics_hub_datasets(self) -> bool:
        """Validates the BigQuery datasets bound to enabled Analytics Hub catalogs.

        For every enabled 'analytics_hub' catalog:
          1. The dataset must exist (error).
          2. Linked datasets: BigQuery linkState 'UNLINKED' is an error; the
             Analytics Hub subscription state is checked best-effort (warnings only).
          3. Non-linked datasets (e.g. copies) produce a warning.
          4. The dataset (primary or replica) must be in config.data.big_query_location.
             On mismatch: warning if the listing offers that region or the listing
             regions are unknown; error if the listing is known not to offer it.

        Returns:
            True if no blocking issue was found.

        Raises:
            CortexGcpError: If a dataset is missing, UNLINKED, or in a region the
                listing does not offer.
        """
        expected_location = self.config.data.big_query_location
        for catalog in self._enabled_analytics_hub_catalogs():
            conn = catalog.connection_settings
            proj, ds = conn.project_id, conn.dataset_id
            dataset = self.bq_manager.get_dataset(proj, ds)
            if not dataset:
                raise CortexGcpError(
                    f"Analytics Hub linked dataset '{proj}.{ds}' does not exist.",
                    hint=(
                        f"Ensure the dataset '{ds}' has been subscribed to or linked in "
                        f"project '{proj}' via Google Cloud Analytics Hub before deploying."
                    ),
                )

            props = dataset.to_api_repr()
            actual_location = getattr(dataset, "location", None)
            configured_location = getattr(conn, "location", None)
            if (
                configured_location
                and actual_location
                and configured_location.lower() != actual_location.lower()
            ):
                logger.warning(
                    "Analytics Hub catalog '%s': connectionSettings.location '%s' differs "
                    "from the actual location '%s' of dataset '%s.%s'; using '%s'.",
                    catalog.id,
                    configured_location,
                    actual_location,
                    proj,
                    ds,
                    actual_location,
                )

            is_linked = props.get("type") == DATASET_TYPE_LINKED or "linkedDatasetMetadata" in props
            subscription: SubscriptionInfo | None = None
            if not is_linked:
                logger.warning(
                    "Analytics Hub catalog '%s' points at '%s.%s', which is not a linked "
                    "dataset; link and subscription checks are skipped and the data will "
                    "not refresh from the provider.",
                    catalog.id,
                    proj,
                    ds,
                )
            else:
                self._check_link_state(proj, ds, props)
                if actual_location:
                    subscription = self._check_subscription_state(proj, ds, actual_location)

            self._check_analytics_hub_location(
                catalog,
                proj,
                ds,
                actual_location,
                expected_location,
                is_linked,
                subscription,
                props,
            )
        return True

    def _check_link_state(self, proj: str, ds: str, props: dict[str, Any]) -> None:
        """Fails on BigQuery linkState 'UNLINKED'; warns on unrecognized values."""
        link_state = (props.get("linkedDatasetMetadata") or {}).get("linkState")
        if link_state == LINK_STATE_UNLINKED:
            raise CortexGcpError(
                f"Analytics Hub linked dataset '{proj}.{ds}' is UNLINKED; its data can no "
                "longer be queried.",
                hint=(
                    "The publisher or owner removed the link. Re-subscribe to the listing in "
                    "BigQuery sharing (Analytics Hub) or contact the data provider."
                ),
            )
        if link_state and link_state not in LINK_STATES_QUERYABLE:
            logger.warning(
                "Unrecognized linkState '%s' for Analytics Hub linked dataset '%s.%s'; continuing.",
                link_state,
                proj,
                ds,
            )

    def _check_subscription_state(
        self, proj: str, ds: str, location: str
    ) -> SubscriptionInfo | None:
        """Best-effort Analytics Hub subscription-state check. Never raises.

        Returns:
            The matching subscription, or None if not found or not readable.
        """
        try:
            sub = self.analytics_hub_client.find_subscription_for_dataset(proj, location, ds)
        except (GoogleAPICallError, GoogleAuthError) as e:
            logger.warning(
                "Could not read Analytics Hub subscriptions for '%s.%s' (skipping "
                "subscription-state check): %s",
                proj,
                ds,
                e,
            )
            return None

        if sub is None:
            logger.info(
                "No Analytics Hub subscription found for linked dataset '%s.%s' "
                "(legacy link or subscription in another project).",
                proj,
                ds,
            )
        elif sub.state == analytics_hub.SUBSCRIPTION_STATE_ACTIVE:
            logger.debug("Analytics Hub subscription %s is active.", sub.name)
        elif sub.state == analytics_hub.SUBSCRIPTION_STATE_STALE:
            logger.warning(
                "Analytics Hub subscription %s for '%s.%s' is STALE: the provider added or "
                "removed shared datasets. Refresh the subscription in BigQuery sharing.",
                sub.name,
                proj,
                ds,
            )
        elif sub.state == analytics_hub.SUBSCRIPTION_STATE_INACTIVE:
            logger.warning(
                "Analytics Hub subscription %s for '%s.%s' is INACTIVE (cancelled or "
                "revoked) although BigQuery still reports the dataset as linked. Queries "
                "may start failing.",
                sub.name,
                proj,
                ds,
            )
        else:
            logger.warning(
                "Analytics Hub subscription %s for '%s.%s' has unexpected state '%s'.",
                sub.name,
                proj,
                ds,
                sub.state,
            )
        return sub

    def _check_analytics_hub_location(
        self,
        catalog: Any,
        proj: str,
        ds: str,
        actual_location: str | None,
        expected_location: str,
        is_linked: bool,
        subscription: SubscriptionInfo | None,
        props: dict[str, Any],
    ) -> None:
        """Checks the dataset region against config.data.big_query_location.

        Non-linked datasets (e.g. copies) are under the user's control and only get a
        warning on mismatch; the listing is not consulted for them.

        Raises:
            CortexGcpError: If a linked dataset's region differs and its listing is
                known not to be available in the expected region.
        """
        if self.bq_manager.is_dataset_in_location(proj, ds, expected_location):
            return

        mismatch = (
            f"Analytics Hub dataset '{proj}.{ds}' is in '{actual_location}' but "
            f"bigQueryLocation is '{expected_location}'"
        )

        if not is_linked:
            logger.warning(
                "%s. The dataset is not a linked dataset: move or copy its tables into a "
                "dataset in '%s' and point connectionSettings.datasetId at it.",
                mismatch,
                expected_location,
            )
            return

        listing = self.analytics_hub_client.discover_listing_for_dataset(
            subscription=subscription,
            explicit_listing_id=getattr(catalog.connection_settings, "listing_id", None),
            dataset_description=props.get("description"),
        )

        if listing is None or not listing.available_locations:
            logger.warning(
                "%s, and the regions offered by its listing could not be determined. "
                "Queries from '%s' will fail until the data is available there: create a "
                "linked-dataset replica in '%s' if the listing offers it, or copy the "
                "tables into a dataset in '%s'.",
                mismatch,
                expected_location,
                expected_location,
                expected_location,
            )
        elif expected_location.lower() in listing.available_locations:
            logger.warning(
                "%s. Listing '%s' is available in '%s': add a linked-dataset replica "
                "there (requires bigquery.datasets.update on the linked dataset).",
                mismatch,
                listing.name,
                expected_location,
            )
        else:
            raise CortexGcpError(
                f"{mismatch}, and listing '{listing.name}' is only available in "
                f"{sorted(listing.available_locations)}.",
                hint=(
                    "Ask the data provider to offer the listing in your region, or copy the "
                    "tables into a dataset in your region (the data will no longer refresh "
                    "from the provider) and point connectionSettings.datasetId at it."
                ),
            )

    def validate_dataset_location(self, scope: PreflightScope = PreflightScope.ALL) -> bool:
        """Validates that datasets in ``scope`` match ``config.data.big_query_location``.

        Args:
            scope: Bitmask controlling whether source and/or target dataset locations
                are checked.

        Returns:
            True if all checked dataset locations match config.data.big_query_location.

        Raises:
            CortexGcpError: If any dataset location mismatches or source dataset is missing.
        """
        include_inputs = PreflightScope.BUILD_INPUTS in scope
        include_targets = PreflightScope.DEPLOYMENT_TARGETS in scope

        logger.info("Validating dataset locations...")
        expected_location = self.config.data.big_query_location

        mismatches = []

        if include_inputs:
            # Validate source datasets (must exist and be in the expected location or replica)
            source_datasets = self._get_source_datasets()
            for project_id, dataset_id in source_datasets:
                if not self.bq_manager.is_dataset_in_location(
                    project_id, dataset_id, expected_location
                ):
                    dataset = self.bq_manager.get_dataset(project_id, dataset_id)
                    if dataset:
                        actual_location = getattr(dataset, "location", None)
                        mismatches.append(
                            f"Source dataset '{project_id}.{dataset_id}' is in location "
                            f"'{actual_location}', expected '{expected_location}'"
                        )
                    else:
                        mismatches.append(
                            f"Source dataset '{project_id}.{dataset_id}' does not exist"
                        )

        if include_targets:
            # Validate target datasets (if they exist, must be in the expected location or replica)
            target_datasets = self._get_target_datasets()
            for project_id, dataset_id in target_datasets:
                dataset = self.bq_manager.get_dataset(project_id, dataset_id)
                if dataset and not self.bq_manager.is_dataset_in_location(
                    project_id, dataset_id, expected_location
                ):
                    actual_location = getattr(dataset, "location", None)
                    mismatches.append(
                        f"Target dataset '{project_id}.{dataset_id}' is in location "
                        f"'{actual_location}', expected '{expected_location}'"
                    )

        if mismatches:
            mismatches_str = "\n".join(f"  - {m}" for m in mismatches)
            raise CortexGcpError(
                f"Dataset validations failed:\n{mismatches_str}",
                hint=(
                    "Verify your Google Cloud setup. Ensure datasets are located in the "
                    f"region '{expected_location}' or adjust your config.yaml location to match."
                ),
            )

        return True

    def validate_catalog_capacity(self) -> bool:
        """Validates that all enabled catalog projects have BigQuery Enterprise Plus capacity.

        Returns:
            True if all catalog projects (or ancestry) have an ENTERPRISE_PLUS query reservation.

        Raises:
            CortexGcpError: If any project cannot be checked or lacks required capacity reservation.
        """
        enabled_catalogs = [
            c
            for c in self.config.data.modules.catalogs
            if c.enabled and getattr(c, "type", "lakehouse_delta_share") != "analytics_hub"
        ]
        if not enabled_catalogs:
            return True

        logger.info("Validating BigQuery Enterprise Plus capacity for external catalogs...")
        for catalog in enabled_catalogs:
            project_id = catalog.connection_settings.project_id
            location = catalog.connection_settings.location

            try:
                ancestry_candidates = self.resource_manager_client.get_project_ancestry(project_id)
            except (GoogleAPICallError, GoogleAuthError) as e:
                raise CortexGcpError(
                    f"Unable to access catalog project '{project_id}' via Resource Manager: {e}",
                    hint=(
                        "Verify your Google Cloud credentials and that project "
                        f"'{project_id}' exists and is accessible."
                    ),
                ) from e

            has_cap = self.bq_reservation_client.has_enterprise_plus_query_assignment(
                project_id=project_id,
                location=location,
                assignee_candidates=ancestry_candidates,
            )
            if not has_cap:
                raise CortexGcpError(
                    f"Project '{project_id}' (or its hierarchy) lacks an ENTERPRISE_PLUS "
                    f"reservation query assignment in location '{location}'.",
                    hint=(
                        "BigLake Delta Sharing queries require BigQuery Enterprise Plus edition. "
                        f"Navigate to BigQuery -> Capacity Management in location '{location}' "
                        f"and create a QUERY assignment for project '{project_id}', folder, or "
                        "organization."
                    ),
                )

        logger.info("All enabled catalogs verified for Enterprise Plus query capacity.")
        return True

    def _collect_product_items_security(
        self,
        *,
        plan: _SecurityPreflightPlan,
        module_id: str,
        items: Sequence[tuple[str, Any]],
        table_materializations: Any,
        tgt_proj: str | None,
    ) -> bool:
        """Records active Tier 3 security for non-VIEW product tables; returns non-VIEW flag."""
        has_materialized_table = False
        for pub_name, p_item in items:
            t_sec = p_item.security
            resolved_mt = table_materializations.get(pub_name) if table_materializations else None
            is_view = (
                resolved_mt == MaterializationType.VIEW.value
                or p_item.materialization_type == MaterializationType.VIEW
            )
            if is_view:
                continue
            has_materialized_table = True
            if t_sec is not None and t_sec.enabled:
                self._collect_tier3_item_security(
                    plan=plan,
                    module_id=module_id,
                    t_sec=t_sec,
                    table_name=pub_name,
                    tgt_proj=tgt_proj,
                )
        return has_materialized_table

    def _collect_security_preflight_plan(self) -> _SecurityPreflightPlan:
        """Collects all policy tag URIs and target projects for security preflight.

        Returns:
            A populated `_SecurityPreflightPlan`.
        """
        if self._security_preflight_plan is not None:
            return self._security_preflight_plan

        security = get_global_security(self.config)
        if security is None or not security.enabled:
            self._security_preflight_plan = _SecurityPreflightPlan(enabled=False)
            return self._security_preflight_plan

        if self.workspace is None:
            raise CortexConfigError(
                "Row- and Column-Level Security preflight requires a resolved workspace, "
                "but 'workspace' was not provided to GcpEnvironmentChecker.",
                hint="Resolve the configuration via WorkspaceResolver.resolve(...) first.",
            )

        plan = _SecurityPreflightPlan(enabled=True)
        active_module_targets: list[tuple[str, str, str | None]] = []

        for f_node in self.workspace.foundations:
            if not f_node.enabled or f_node.external:
                continue
            tgt_proj = f_node.target_dataset.project_id if f_node.target_dataset else None
            has_targets = f_node.required_tables is None or bool(f_node.required_tables)
            if f_node.table_settings is not None:
                active_ver = f_node.active_variant
                f_items = [
                    f_item
                    for f_item in extract_foundation_table_items(
                        f_node.table_settings, version=active_ver
                    )
                    if getattr(f_item, "enabled", True) is not False
                ]
                has_targets = has_targets or any(
                    getattr(f_item, "deploy_always", False) for f_item in f_items
                )
                for f_item in f_items:
                    t_sec = f_item.target.security if getattr(f_item, "target", None) else None
                    if t_sec is None or not t_sec.enabled:
                        continue
                    table_name = getattr(
                        f_item, "resolved_target_table_name", f_node.module_id
                    ).lower()
                    if (
                        f_node.required_tables is not None
                        and table_name not in f_node.required_tables
                        and not getattr(f_item, "deploy_always", False)
                    ):
                        continue
                    self._collect_tier3_item_security(
                        plan=plan,
                        module_id=f_node.module_id,
                        t_sec=t_sec,
                        table_name=table_name,
                        tgt_proj=tgt_proj,
                    )
            if has_targets:
                active_module_targets.append((f_node.module_id, f_node.module_path, tgt_proj))

        for p_node in self.workspace.products:
            if not p_node.enabled:
                continue
            tgt_proj = p_node.target_dataset.project_id if p_node.target_dataset else None
            if p_node.effective_table_settings is not None:
                p_items = [
                    (p_item.table_name or stem, p_item)
                    for stem, p_item in p_node.effective_table_settings.items()
                    if p_item.enabled
                ]
            else:
                p_items = list(
                    iter_enabled_product_table_items(
                        p_node.table_settings, version=p_node.active_variant
                    )
                )
            has_mat = self._collect_product_items_security(
                plan=plan,
                module_id=p_node.module_id,
                items=p_items,
                table_materializations=p_node.table_materializations,
                tgt_proj=tgt_proj,
            )
            if p_node.table_materializations:
                has_mat = has_mat or any(
                    mt != MaterializationType.VIEW.value
                    for mt in p_node.table_materializations.values()
                )
            elif not p_items:
                has_mat = True
            if has_mat:
                active_module_targets.append((p_node.module_id, p_node.module_path, tgt_proj))

        for mod_id, mod_path, tgt_proj in active_module_targets:
            for d_rule in security.domain_rules:
                if not d_rule.enabled or not domain_rule_matches_module(
                    d_rule, module_id=mod_id, module_path=mod_path
                ):
                    continue
                for tag_idx, tag_rule in enumerate(d_rule.column_tags):
                    if not tag_rule.enabled:
                        continue
                    uri = resolve_policy_tag_uri(
                        tag_rule.policy_tag,
                        security,
                        context=f"domainRules['{d_rule.name}'].columnTags[{tag_idx}]",
                    )
                    plan.policy_tag_uris.add(uri)
                    if tgt_proj is not None:
                        plan.cls_target_projects.add(tgt_proj)

        self._security_preflight_plan = plan
        return plan

    def _collect_tier3_item_security(
        self,
        *,
        plan: _SecurityPreflightPlan,
        module_id: str,
        t_sec: Any,
        table_name: str,
        tgt_proj: str | None,
    ) -> None:
        """Records Tier 3 Policy Tag URIs from a table security block."""
        security = self.config.data.security
        assert security is not None

        for col_name, override in t_sec.column_tags.items():
            if override.policy_tag is not None:
                if tgt_proj is not None:
                    plan.cls_target_projects.add(tgt_proj)
                uri = resolve_policy_tag_uri(
                    override.policy_tag,
                    security,
                    context=(
                        f"security.columnTags['{col_name}'] on table '{table_name}' "
                        f"(module '{module_id}')"
                    ),
                )
                plan.policy_tag_uris.add(uri)

    @staticmethod
    def _get_security_required_apis(plan: _SecurityPreflightPlan) -> dict[str, set[str]]:
        """Returns required Data Catalog APIs per project for ``plan``."""
        required_apis: dict[str, set[str]] = {}
        if plan.enabled and (plan.policy_tag_uris or plan.cls_target_projects):
            for uri in plan.policy_tag_uris:
                tag_proj = parse_policy_tag_uri(uri).project
                required_apis.setdefault(tag_proj, set()).add("datacatalog.googleapis.com")
            for cls_proj in plan.cls_target_projects:
                required_apis.setdefault(cls_proj, set()).add("datacatalog.googleapis.com")
        return required_apis

    def validate_security(self, *, include_target_bigquery_apis: bool = False) -> bool:
        """Validates Policy Tags (existence, location, and taxonomy access-control enforcement).

        Args:
            include_target_bigquery_apis: When ``True``, includes ``bigquery.googleapis.com`` on
                all foundation and product target datasets in the same single-pass API check
                (used by standalone ``cortex-apply-security`` without checking external catalog
                projects).
        """
        plan = self._collect_security_preflight_plan()
        required_apis: dict[str, set[str]] = {}
        if include_target_bigquery_apis:
            for proj, _ in self._get_target_datasets():
                required_apis.setdefault(proj, set()).add("bigquery.googleapis.com")
        for proj, apis in self._get_security_required_apis(plan).items():
            required_apis.setdefault(proj, set()).update(apis)
        if required_apis:
            self.ensure_apis_enabled(required_apis)
        if not plan.enabled:
            return True

        expected_location = self.config.data.big_query_location
        checked_taxonomies: set[str] = set()

        for uri in sorted(plan.policy_tag_uris):
            try:
                tag_info = self.datacatalog_client.get_policy_tag(uri)
            except (GoogleAPICallError, GoogleAuthError) as exc:
                raise CortexGcpError(
                    f"Unable to verify Data Catalog Policy Tag '{uri}': {exc}",
                    hint=(
                        "Ensure 'datacatalog.googleapis.com' is enabled and the caller holds "
                        "'datacatalog.taxonomies.get' on the taxonomy."
                    ),
                ) from exc

            if tag_info is None:
                raise CortexGcpError(
                    f"Data Catalog Policy Tag '{uri}' does not exist.",
                    hint=(
                        "Create the taxonomy and policy tag in Data Catalog / BigQuery Policy "
                        "Tags or update the Policy Tag URI in config.yaml."
                    ),
                )

            if tag_info.location.lower() != expected_location.lower():
                raise CortexGcpError(
                    f"Policy Tag '{uri}' is in location '{tag_info.location}', which does not "
                    f"match data.bigQueryLocation '{expected_location}'.",
                    hint=(
                        "BigQuery requires Policy Tag taxonomies to reside in the exact same "
                        f"location ('{expected_location}') as the governed BigQuery datasets."
                    ),
                )

            taxonomy_name = tag_info.taxonomy_name
            if taxonomy_name not in checked_taxonomies:
                try:
                    tax_info = self.datacatalog_client.get_taxonomy(taxonomy_name)
                except (GoogleAPICallError, GoogleAuthError) as exc:
                    raise CortexGcpError(
                        f"Unable to verify Data Catalog Taxonomy '{taxonomy_name}' for Policy "
                        f"Tag '{uri}': {exc}",
                        hint=(
                            "Ensure 'datacatalog.googleapis.com' is enabled and the caller holds "
                            "'datacatalog.taxonomies.get' on the taxonomy."
                        ),
                    ) from exc

                if tax_info is None:
                    raise CortexGcpError(
                        f"Data Catalog Taxonomy '{taxonomy_name}' for Policy Tag '{uri}' "
                        "does not exist.",
                        hint="Verify the taxonomy resource URI in config.yaml.",
                    )

                if not tax_info.fine_grained_access_enabled:
                    raise CortexGcpError(
                        f"Data Catalog Taxonomy '{taxonomy_name}' (referenced by Policy Tag "
                        f"'{uri}') does not have FINE_GRAINED_ACCESS_CONTROL enabled.",
                        hint=(
                            "Enable 'Enforce access control' on the taxonomy in BigQuery Policy "
                            "Tags (activatedPolicyTypes: [FINE_GRAINED_ACCESS_CONTROL]) so "
                            "BigQuery enforces column-level access control and masking."
                        ),
                    )
                checked_taxonomies.add(taxonomy_name)

        return True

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

"""Synchronization service for Cortex Data Products in Google Cloud Knowledge Catalog."""

from __future__ import annotations

import logging
import threading
import types
from typing import Final

import common.services.dataplex.model as service_model
from common.clients.bq import bigquery
from common.clients.dataplex import data_product as dp_client
from common.clients.dataplex import model as dp_client_model
from common.clients.model import exception as common_client_exception
from common.errors import CortexConfigError, CortexDeployError
from common.schemas import workspace_schema
from common.services.dataplex import config_extractor
from common.services.gcp_environment_checker import GcpEnvironmentChecker
from common.services.telemetry import constants, telemetry_logger
from common.utils import id_utils
from common.utils import labels as label_utils

logger = logging.getLogger(__name__)


class DataProductsSyncer:
    """Orchestrates pre-flight API checks and Create/Update/Skip sync in Knowledge Catalog."""

    def __init__(
        self,
        *,
        kc_project_id: str | None = None,
        workspace: workspace_schema.ResolvedWorkspace,
        owner_email: str,
        enable_apis: bool = False,
        dry_run: bool = False,
        env_checker: GcpEnvironmentChecker | None = None,
    ) -> None:
        """Initializes the DataProductsSyncer.

        Args:
            kc_project_id: The Knowledge Catalog project ID. If omitted, the project ID is
                inferred from each deployed data product's target BigQuery dataset.
            workspace: The ``ResolvedWorkspace`` semantic IR.
            owner_email: The email address of the owner of the data products.
            enable_apis: Whether to auto-enable missing GCP APIs without prompting.
            dry_run: Whether to run read-only pre-flight and status diff checks without mutating
                Knowledge Catalog resources or emitting telemetry.
            env_checker: Optional injected ``GcpEnvironmentChecker`` (primarily for testing).

        Raises:
            ValueError: If ``workspace`` is empty or invalid.
            CortexConfigError: If ``owner_email`` or ``kc_project_id`` is blank, or if both
                ``dry_run`` and ``enable_apis`` are enabled.
        """
        if not workspace or not isinstance(workspace, workspace_schema.ResolvedWorkspace):
            raise ValueError("Resolved workspace is required")
        normalized_owner_email = owner_email.strip() if isinstance(owner_email, str) else ""
        if not normalized_owner_email:
            raise CortexConfigError(
                "Invalid '--owner-email': owner email is required and cannot be empty.",
                hint="Pass a non-empty email address via '--owner-email <EMAIL>'.",
            )

        normalized_kc_project_id: str | None = None
        if kc_project_id is not None:
            normalized_kc_project_id = kc_project_id.strip()
            if not normalized_kc_project_id:
                raise CortexConfigError(
                    "Invalid '--kc-project-id': project ID cannot be empty or whitespace.",
                    hint=(
                        "Omit '--kc-project-id' to infer the project from target datasets, "
                        "or pass a valid Google Cloud project ID."
                    ),
                )

        GcpEnvironmentChecker.validate_dry_run_options(
            dry_run=dry_run,
            enable_apis=enable_apis,
        )

        self._dp_client_cache_lock: Final[threading.Lock] = threading.Lock()
        self._workspace: Final[workspace_schema.ResolvedWorkspace] = workspace
        self._owner_email: Final[str] = normalized_owner_email
        self._kc_project_id: Final[str | None] = normalized_kc_project_id
        self._enable_apis: Final[bool] = bool(enable_apis)
        self._dry_run: Final[bool] = bool(dry_run)
        self._env_checker: GcpEnvironmentChecker | None = env_checker
        self._bigquery_client: Final[bigquery.BigQueryManager] = bigquery.BigQueryManager()
        self._dataplex_clients_cache: Final[dict[str, dp_client.DataProductClient]] = {}
        self._extractor: Final[config_extractor.DataProductHandler] = (
            config_extractor.DataProductHandler(
                workspace=workspace,
                bigquery_client=self._bigquery_client,
            )
        )

    def close(self) -> None:
        """Closes all cached Dataplex clients."""
        with self._dp_client_cache_lock:
            for client in self._dataplex_clients_cache.values():
                client.close()
            self._dataplex_clients_cache.clear()

    def __enter__(self) -> DataProductsSyncer:
        """Enters the runtime context managed by this syncer."""
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: types.TracebackType | None,
    ) -> None:
        """Exits the runtime context and closes cached Dataplex clients."""
        self.close()

    def _validate_required_apis(self) -> None:
        """Validates that BigQuery and Dataplex APIs are enabled for all synced product projects."""
        sync_modules = [
            module for module in self._workspace.products if module.enabled and module.sync_to_kc
        ]
        if not sync_modules:
            return

        required_apis: dict[str, set[str]] = {}
        for module in sync_modules:
            bq_project_id = module.target_dataset.project_id
            dataplex_project_id = self._kc_project_id or bq_project_id
            required_apis.setdefault(bq_project_id, set()).add("bigquery.googleapis.com")
            required_apis.setdefault(dataplex_project_id, set()).add("dataplex.googleapis.com")

        checker = self._env_checker
        if checker is None:
            checker = GcpEnvironmentChecker(
                config=self._workspace.global_config,
                enable_apis=self._enable_apis,
                bq_manager=self._bigquery_client,
                dry_run=self._dry_run,
            )
            self._env_checker = checker

        checker.ensure_apis_enabled(required_apis)

    def sync_data_products(self) -> None:
        """Syncs enabled data products to Knowledge Catalog (or previews actions in dry-run mode).

        Raises:
            CortexGcpError: If required Google Cloud APIs are missing and not enabled.
            CortexDeployError: If one or more data products fail to synchronize.
        """
        self._validate_required_apis()

        logger.info("Reading the data products configurations...")
        deployed_data_products: list[service_model.data_product.DeploymentInfo] = (
            self._extractor.extract_deployed_data_products()
        )
        failed_syncs: list[str] = list(self._extractor.extraction_failures)

        if not deployed_data_products and not failed_syncs:
            logger.info(
                "No data products are either found or enabled for sync to the Knowledge Catalog."
            )
            return

        if deployed_data_products:
            formatted_ids = "\n".join(
                f"- {data_product.id}" for data_product in deployed_data_products
            )
            if self._dry_run:
                logger.info(
                    "[DRY RUN] Checking Knowledge Catalog data products sync status:\n\n%s",
                    formatted_ids,
                )
            else:
                logger.info(
                    "Syncing data products:\n\n%s",
                    formatted_ids,
                )

        for deployed_data_product in deployed_data_products:
            telemetry_logger_instance: telemetry_logger.EventLogger | None = (
                None
                if self._dry_run
                else telemetry_logger.EventLogger.for_bq_datasets(
                    project_id=self._kc_project_id or deployed_data_product.project_id,
                    location=deployed_data_product.location,
                    target_bq_dataset=deployed_data_product.bigquery_dataset_id,
                    component=constants.TelemetryComponent.PLATFORM,
                    type=constants.TelemetryPlatformTool.KNOWLEDGE_CATALOG,
                    # Distinguish telemetry events across individual data products.
                    variant=deployed_data_product.id,
                )
            )
            result = self._sync_data_product(deployed_data_product, telemetry_logger_instance)
            if (
                result == service_model.status.DataplexSyncStatus.ERROR
                and deployed_data_product.id not in failed_syncs
            ):
                failed_syncs.append(deployed_data_product.id)

        if failed_syncs:
            formatted_ids = "\n".join(f"- {data_product_id}" for data_product_id in failed_syncs)
            raise CortexDeployError(
                f"Failed to sync {len(failed_syncs)} data product(s)\n\n{formatted_ids}",
                hint=(
                    "Review the error logs above for each failed data product and verify "
                    "Dataplex permissions and BigQuery table availability."
                ),
            )

        if self._dry_run:
            logger.info(
                "[DRY RUN] Knowledge Catalog synchronization dry-run completed successfully. "
                "No changes were made."
            )

    def _sync_data_product(
        self,
        deployed_data_product: service_model.data_product.DeploymentInfo,
        telemetry_logger_instance: telemetry_logger.EventLogger | None,
    ) -> service_model.status.DataplexSyncStatus:
        """Syncs a single data product to the Knowledge Catalog.

        Exceptions are caught and logged per product so remaining products in the batch still
        execute before ``sync_data_products`` raises a consolidated ``CortexDeployError``.

        Args:
            deployed_data_product: The deployed data product to sync.
            telemetry_logger_instance: Optional telemetry logger (``None`` during ``--dry-run``).

        Returns:
            The synchronization status for the data product.
        """
        try:
            data_product_client: dp_client.DataProductClient = (
                self._get_dataplex_data_product_client(deployed_data_product)
            )

            sync_action: service_model.status.DataplexSyncAction = (
                self._check_data_product_sync_status(
                    deployed_data_product=deployed_data_product,
                    data_product_client=data_product_client,
                )
            )

            if sync_action == service_model.status.DataplexSyncAction.NOT_MANAGED:
                logger.warning(
                    "Data product %s already exists, but it is not managed. Skipping sync.",
                    deployed_data_product.id,
                )
                return service_model.status.DataplexSyncStatus.PRECONDITION_NOT_MET
            if sync_action == service_model.status.DataplexSyncAction.NEEDS_UPDATE:
                if self._dry_run:
                    logger.info(
                        "[DRY RUN] Would update data product %s in Knowledge Catalog.",
                        deployed_data_product.id,
                    )
                    return service_model.status.DataplexSyncStatus.SUCCESS

                logger.info(
                    "Data product %s needs to be updated.",
                    deployed_data_product.id,
                )
                updated_data_product: dp_client_model.DataProduct = self._update_data_product(
                    data_product_client=data_product_client,
                    deployed_data_product=deployed_data_product,
                )
                if telemetry_logger_instance:
                    telemetry_logger_instance.log_updated_status()
                logger.info(
                    "Successfully updated data product %s with id %s.",
                    updated_data_product.data_product_info.display_name,
                    updated_data_product.data_product_info.id,
                )
                return service_model.status.DataplexSyncStatus.SUCCESS
            if sync_action == service_model.status.DataplexSyncAction.NEEDS_CREATION:
                if self._dry_run:
                    logger.info(
                        "[DRY RUN] Would create data product %s in Knowledge Catalog.",
                        deployed_data_product.id,
                    )
                    return service_model.status.DataplexSyncStatus.SUCCESS

                logger.info(
                    "Data product %s needs to be created.",
                    deployed_data_product.id,
                )
                created_data_product: dp_client_model.DataProduct = self._create_new_data_product(
                    data_product_client=data_product_client,
                    deployed_data_product=deployed_data_product,
                )
                if telemetry_logger_instance:
                    telemetry_logger_instance.log_registered_status()
                logger.info(
                    "Successfully created data product %s with id %s.",
                    created_data_product.data_product_info.display_name,
                    created_data_product.data_product_info.id,
                )
                return service_model.status.DataplexSyncStatus.SUCCESS
            if sync_action == service_model.status.DataplexSyncAction.NO_CHANGE:
                if telemetry_logger_instance:
                    telemetry_logger_instance.log_updated_status()
                logger.info(
                    "Data product %s is up to date.",
                    deployed_data_product.id,
                )
                return service_model.status.DataplexSyncStatus.SUCCESS

            if sync_action == service_model.status.DataplexSyncAction.ERROR:
                return service_model.status.DataplexSyncStatus.ERROR

            logger.error(
                "An error occurred while syncing data product %s.",
                deployed_data_product.id,
            )
            return service_model.status.DataplexSyncStatus.ERROR
        except common_client_exception.ClientError as e:
            logger.error(
                "An error occurred while syncing data product %s: %s",
                deployed_data_product.id,
                e,
            )
            return service_model.status.DataplexSyncStatus.ERROR
        except Exception:
            # Isolate unexpected per-product errors so remaining products in the batch still sync
            # before sync_data_products raises a consolidated CortexDeployError.
            logger.exception(
                "An unexpected error occurred while syncing data product %s.",
                deployed_data_product.id,
            )
            return service_model.status.DataplexSyncStatus.ERROR

    def _create_new_data_product(
        self,
        *,
        data_product_client: dp_client.DataProductClient,
        deployed_data_product: service_model.data_product.DeploymentInfo,
    ) -> dp_client_model.DataProduct:
        """Creates a new data product in the Knowledge Catalog.

        Args:
            data_product_client: The DataProductClient instance.
            deployed_data_product: The deployed data product to create.

        Returns:
            The created data product.
        """

        created_data_product: dp_client_model.DataProduct = data_product_client.create_data_product(
            data_product_info=self._build_data_product_info(deployed_data_product),
            bigquery_asset_links=self._build_bigquery_asset_links(deployed_data_product),
        )

        return created_data_product

    def _update_data_product(
        self,
        *,
        data_product_client: dp_client.DataProductClient,
        deployed_data_product: service_model.data_product.DeploymentInfo,
    ) -> dp_client_model.DataProduct:
        """Updates an existing data product in the Knowledge Catalog.

        Args:
            data_product_client: The DataProductClient instance.
            deployed_data_product: The deployed data product to update.

        Returns:
            The updated data product.
        """

        updated_data_product: dp_client_model.DataProduct = data_product_client.update_data_product(
            data_product_info=self._build_data_product_info(deployed_data_product),
            bigquery_asset_links=self._build_bigquery_asset_links(deployed_data_product),
        )

        return updated_data_product

    def _check_data_product_sync_status(
        self,
        deployed_data_product: service_model.data_product.DeploymentInfo,
        data_product_client: dp_client.DataProductClient,
    ) -> service_model.status.DataplexSyncAction:
        """Check the sync status of a data product.

        Args:
            deployed_data_product: The deployed data product.
            data_product_client: The DataProductClient instance.

        Returns:
            The sync action of the data product.
        """

        data_product_info: dp_client_model.DataProductInfo = self._build_data_product_info(
            deployed_data_product
        )

        # Check if there is an existing data product with a need to update
        try:
            existing_data_product: dp_client_model.DataProduct = (
                data_product_client.get_data_product(
                    location=deployed_data_product.location,
                    data_product_id=data_product_info.id,
                )
            )

            # If the existing data product is not managed by this tool, skip the sync.
            if not data_product_client.is_managed_data_product(existing_data_product):
                return service_model.status.DataplexSyncAction.NOT_MANAGED

            # Check if there is a need to update the existing data product
            existing_data_product_linked_resources: set[str] = {
                asset.linked_resource for asset in existing_data_product.data_assets
            }

            data_product_linked_resources: set[str] = {
                dp_client_model.DataAssetInfo.build_bigquery_linked_resource_name(
                    project_id=deployed_data_product.project_id,
                    dataset_id=deployed_data_product.bigquery_dataset_id,
                    table_id=table_id,
                )
                for table_id in deployed_data_product.bigquery_table_ids
            }

            if existing_data_product_linked_resources and not data_product_linked_resources:
                logger.error(
                    "Refusing to update data product %s: zero BigQuery tables matched in %s.%s, "
                    "while %d existing Knowledge Catalog asset(s) are linked. Verify BigQuery "
                    "table deployment and labels before re-syncing. If this product's tables "
                    "were intentionally removed, disable Knowledge Catalog sync (syncToKc: false "
                    "or enabled: false) or remove the stale assets/product in Knowledge Catalog.",
                    deployed_data_product.id,
                    deployed_data_product.project_id,
                    deployed_data_product.bigquery_dataset_id,
                    len(existing_data_product_linked_resources),
                )
                return service_model.status.DataplexSyncAction.ERROR

            existing_labels = dict(existing_data_product.data_product_info.labels or {})
            expected_labels = label_utils.merge_with_existing_labels(
                existing_labels=existing_labels,
                managed_labels=data_product_info.labels,
            )
            labels_match = existing_labels == expected_labels

            has_duplicate_assets = len(existing_data_product.data_assets) != len(
                existing_data_product_linked_resources
            )

            if (
                data_product_info == existing_data_product.data_product_info
                and existing_data_product_linked_resources == data_product_linked_resources
                and not has_duplicate_assets
                and labels_match
            ):
                return service_model.status.DataplexSyncAction.NO_CHANGE

            return service_model.status.DataplexSyncAction.NEEDS_UPDATE

        except common_client_exception.NotFoundError:
            return service_model.status.DataplexSyncAction.NEEDS_CREATION

    def _build_data_product_info(
        self,
        deployed_data_product: service_model.data_product.DeploymentInfo,
    ) -> dp_client_model.DataProductInfo:
        """Build DataProductInfo from DeployedDataProduct.

        Args:
            deployed_data_product: The deployed data product.

        Returns:
            The DataProductInfo.
        """

        project_id = self._kc_project_id or deployed_data_product.project_id

        return dp_client_model.DataProductInfo(
            id=id_utils.normalize_id(deployed_data_product.id),
            project_id=project_id,
            location=deployed_data_product.location,
            display_name=deployed_data_product.manifest_info.display_name or "",
            description=deployed_data_product.manifest_info.description or "",
            owner_emails=(self._owner_email,),
            documentation=deployed_data_product.manifest_info.documentation or "",
            labels=dict(deployed_data_product.labels or {}),
        )

    def _build_bigquery_asset_links(
        self, deployed_data_product: service_model.data_product.DeploymentInfo
    ) -> dp_client_model.BigQueryAssetLinks:
        """Build BigQueryAssetLinks from DeployedDataProduct.

        Args:
            deployed_data_product: The deployed data product.

        Returns:
            The BigQueryAssetLinks.
        """

        table_infos: list[dp_client_model.BigQueryTableInfo] = [
            dp_client_model.BigQueryTableInfo(
                dataset_id=deployed_data_product.bigquery_dataset_id, table_id=tid
            )
            for tid in deployed_data_product.bigquery_table_ids
        ]

        return dp_client_model.BigQueryAssetLinks(
            bigquery_project_id=deployed_data_product.project_id,
            table_infos=tuple(table_infos),
        )

    def _get_dataplex_data_product_client(
        self,
        deployed_data_product: service_model.data_product.DeploymentInfo,
    ) -> dp_client.DataProductClient:
        """Get DataProductClient for a data product based on the data product project id.

        Args:
            deployed_data_product: The deployed data product.

        Returns:
            The DataProductClient for the data product project.
        """
        project_id = self._kc_project_id or deployed_data_product.project_id
        with self._dp_client_cache_lock:
            if project_id not in self._dataplex_clients_cache:
                self._dataplex_clients_cache[project_id] = dp_client.DataProductClient(
                    project_id=project_id
                )

        return self._dataplex_clients_cache[project_id]

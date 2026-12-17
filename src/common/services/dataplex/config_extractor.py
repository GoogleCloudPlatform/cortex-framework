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

import logging
from typing import Final

import common.services.dataplex.model as service_model
from common.clients.bq import bigquery
from common.clients.model import exception as common_client_exception
from common.schemas import enums, manifest_schema, workspace_schema
from common.services.dataplex import bq_table_extractor
from common.utils import labels as label_utils

logger = logging.getLogger(__name__)


class DataProductHandler:
    """Extracts deployed data product configuration from a ``ResolvedWorkspace``."""

    def __init__(
        self,
        workspace: workspace_schema.ResolvedWorkspace,
        bigquery_client: bigquery.BigQueryManager,
    ):
        """Initializes the DataProductHandler.

        Args:
            workspace: The resolved workspace semantic IR.
            bigquery_client: The BigQuery client manager.
        """
        if not workspace or not isinstance(workspace, workspace_schema.ResolvedWorkspace):
            raise ValueError("Invalid or empty resolved workspace.")
        if not bigquery_client or not isinstance(bigquery_client, bigquery.BigQueryManager):
            raise ValueError("Invalid or empty bigquery client.")

        self._workspace: Final[workspace_schema.ResolvedWorkspace] = workspace
        self._data_product_table_resolver: Final[bq_table_extractor.DataProductTableResolver] = (
            bq_table_extractor.DataProductTableResolver(bigquery_client=bigquery_client)
        )
        self._extraction_failures: list[str] = []

    @property
    def extraction_failures(self) -> tuple[str, ...]:
        """Module IDs whose table extraction failed during the last extraction run."""
        return tuple(self._extraction_failures)

    def extract_deployed_data_products(self) -> list[service_model.data_product.DeploymentInfo]:
        """Extracts deployed data products from the resolved workspace.

        Per-module ``ClientError`` failures during BigQuery table discovery are isolated so
        healthy data products continue to be extracted, and failing module IDs are recorded in
        :attr:`extraction_failures`.

        Returns:
            List of unique deployed data products sorted alphabetically by their data product id.
        """
        self._extraction_failures = []
        location: Final[str] = self._workspace.global_config.data.big_query_location.lower()
        deployed_data_products: set[service_model.data_product.DeploymentInfo] = set()
        failed_module_ids: set[str] = set()

        for module in self._workspace.products:
            logger.debug("Processing module: %s", module.module_id)
            if not (module.enabled and module.sync_to_kc):
                logger.debug(
                    "Skipping module: %s as it's either not enabled %s or not enabled for sync %s.",
                    module.module_id,
                    module.enabled,
                    module.sync_to_kc,
                )
                continue

            try:
                deployed_data_products.add(
                    self._extract_data_product_config(
                        location=location,
                        module=module,
                    )
                )
            except common_client_exception.ClientError as e:
                logger.error(
                    "Failed to extract deployed tables for data product %s (%s.%s): %s",
                    module.module_id,
                    module.target_dataset.project_id,
                    module.target_dataset.dataset_id,
                    e,
                )
                failed_module_ids.add(module.module_id)

        self._extraction_failures = sorted(failed_module_ids)
        return sorted(list(deployed_data_products), key=lambda x: x.id)

    def _extract_data_product_config(
        self,
        *,
        location: str,
        module: workspace_schema.ResolvedProductModule,
    ) -> service_model.data_product.DeploymentInfo:
        """Extracts deployment information for a single resolved Data Product module."""
        project_id: str = module.target_dataset.project_id
        dataset_id: str = module.target_dataset.dataset_id
        manifest_config = module.manifest

        manifest_info = service_model.data_product.ManifestInfo(
            category=manifest_config.category or "",
            display_name=manifest_config.display_name or "",
            description=manifest_config.description or "",
            documentation=manifest_config.documentation or "",
        )

        labels = self._extract_labels(manifest_config=manifest_config)

        data_products_table_ids = self._data_product_table_resolver.resolve_data_product_tables(
            project_id=project_id,
            dataset_id=dataset_id,
            data_product_type_fqn=module.module_path,
            module_id=module.module_id,
        )
        return service_model.data_product.DeploymentInfo(
            id=module.module_id,
            project_id=project_id,
            location=location,
            bigquery_dataset_id=dataset_id,
            bigquery_table_ids=tuple(data_products_table_ids),
            manifest_info=manifest_info,
            labels=labels,
        )

    def _extract_labels(
        self,
        *,
        manifest_config: manifest_schema.ManifestConfig,
    ) -> dict[str, str]:
        """Builds Knowledge Catalog labels aligned with BigQuery label naming conventions."""
        labels: dict[str, str] = {}

        # 1. Static label: module_category (source_aligned_product, consumption_product)
        cat_str = str(manifest_config.category)
        if cat_str in (
            enums.ModuleCategory.FOUNDATIONAL_PRODUCT,
            enums.ModuleCategory.COMPOSITE_PRODUCT,
        ):
            labels[label_utils.LABEL_MODULE_CATEGORY] = cat_str

        # 2. Explicit static labels declared in manifest.yaml
        if manifest_config.labels:
            for k, v in manifest_config.labels.items():
                if isinstance(v, (list, tuple)):
                    # Deduplicate, sort alphabetically, and join multi-value items with '-'
                    unique_tokens = sorted({str(item) for item in v if item})
                    joined_v = "-".join(unique_tokens)[:63].rstrip("_-")
                    if joined_v:
                        labels[k] = joined_v
                elif isinstance(v, str) and v:
                    labels[k] = v[:63].rstrip("_-")

        return labels

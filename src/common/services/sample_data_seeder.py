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

"""Region-specific public GCS parquet sample data loader for BigQuery."""

from __future__ import annotations

import concurrent.futures
import dataclasses
import logging
from collections.abc import Iterable, Sequence
from typing import Any

from common.clients import storage
from common.clients.bq import bigquery
from common.errors import CortexGcpError

logger = logging.getLogger(__name__)


@dataclasses.dataclass(frozen=True)
class SeedTarget:
    """Immutable target coordinate for loading public GCS sample data into BigQuery."""

    gcs_subpath: str
    project_id: str
    dataset_id: str
    label: str


class SampleDataSeeder:
    """Provides sample data seeding from region-specific public GCS parquet files."""

    _PUBLIC_BUCKET = "cortex-framework-public"
    _PUBLIC_PREFIX = "demo-sample-data/rel710"

    def __init__(self, bq_location: str | None, targets: Sequence[SeedTarget]) -> None:
        """Initializes the SampleDataSeeder."""
        self.bq_location = bq_location
        self.targets: tuple[SeedTarget, ...] = tuple(targets)
        self.bq_client = bigquery.BigQueryManager()
        self.storage_client: storage.StorageManager | None = None

    def _get_public_bucket_name(self, location: str) -> str:
        """Constructs the standardized region-specific public bucket name."""
        clean_location = location.strip().lower()
        return f"{self._PUBLIC_BUCKET}-{clean_location}"

    def _extract_table_names(self, blobs: Iterable[Any], prefix: str) -> list[str]:
        """Extracts sorted unique table names from a list of GCS blobs."""
        table_names = set()
        normalized_prefix = f"{prefix.strip('/')}/"
        prefix_len = len(normalized_prefix)
        for blob in blobs:
            if not blob.name.startswith(normalized_prefix):
                continue
            relative_name = blob.name[prefix_len:]
            if "/" in relative_name:
                table_name = relative_name.split("/")[0]
                if table_name:
                    table_names.add(table_name)
        return sorted(table_names)

    def seed_sample_data(self) -> bool:
        """Seeds sample data directly from the region-specific public bucket to BigQuery."""
        if not self.bq_location or not self.bq_location.strip():
            raise CortexGcpError(
                "BigQuery location is not configured.",
                hint="Specify --bigquery_location in demo arguments or config.",
            )

        public_bucket = self._get_public_bucket_name(self.bq_location)
        storage_client = self.storage_client or storage.StorageManager()

        all_successful = True
        loaded_datasets: set[tuple[str, str]] = set()

        for target in self.targets:
            clean_subpath = target.gcs_subpath.strip("/")
            dest_project = target.project_id
            dest_dataset = target.dataset_id
            if not clean_subpath or not dest_project or not dest_dataset:
                logger.error("Destination project, dataset, or GCS subpath not fully configured.")
                all_successful = False
                continue

            dataset_key = (dest_project, dest_dataset)
            if dataset_key in loaded_datasets:
                logger.info(
                    "Sample data for target dataset %s.%s already loaded; skipping redundant load.",
                    dest_project,
                    dest_dataset,
                )
                continue

            source_prefix = f"{self._PUBLIC_PREFIX}/{clean_subpath}"
            try:
                blobs = list(storage_client.list_blobs(public_bucket, prefix=f"{source_prefix}/"))
                tables_to_load = self._extract_table_names(blobs, prefix=source_prefix)
            except Exception as list_err:
                logger.error(
                    "Failed to dynamically list tables in public bucket %s: %s",
                    public_bucket,
                    list_err,
                )
                raise CortexGcpError(
                    f"Failed to access sample data in bucket '{public_bucket}' under prefix "
                    f"'{source_prefix}': {list_err}",
                    hint="Ensure public read access (roles/storage.objectViewer) is enabled.",
                ) from list_err

            if not tables_to_load:
                raise CortexGcpError(
                    f"No sample data found in bucket '{public_bucket}' under prefix "
                    f"'{source_prefix}'.",
                    hint=(
                        "Verify that public sample data files have been published to "
                        f"'gs://{public_bucket}/{source_prefix}'."
                    ),
                )

            logger.info(
                "Loading %d dynamically discovered %s tables from %s into BigQuery...",
                len(tables_to_load),
                target.label,
                public_bucket,
            )

            def _load_single_table(
                table: str,
                bucket: str = public_bucket,
                prefix: str = source_prefix,
                proj: str = dest_project,
                dataset: str = dest_dataset,
            ) -> bool:
                gcs_uris = [f"gs://{bucket}/{prefix}/{table}/*.parquet"]
                logger.info("Loading table %s...", table)
                return self.bq_client.load_table_from_parquet(
                    project_id=proj,
                    dataset_id=dataset,
                    table_id=table,
                    gcs_uris=gcs_uris,
                    write_disposition="WRITE_TRUNCATE",
                )

            with concurrent.futures.ThreadPoolExecutor(max_workers=10) as executor:
                results = list(executor.map(_load_single_table, tables_to_load))

            if not all(results):
                logger.error("One or more BigQuery table loads failed.")
                all_successful = False
            else:
                loaded_datasets.add(dataset_key)

        return all_successful


__all__ = ("SampleDataSeeder", "SeedTarget")

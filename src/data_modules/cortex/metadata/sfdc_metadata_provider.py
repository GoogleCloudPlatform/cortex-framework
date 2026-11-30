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

"""Provides metadata retrieval functionality for Salesforce BigQuery source tables."""

import concurrent.futures
import logging
import threading
from typing import Any

from google.api_core import exceptions as google_exceptions
from google.api_core import retry
from google.cloud import bigquery

from common.sdk import CortexConfigError, MetadataProvider

logger = logging.getLogger(__name__)

WATERMARK_PRIORITY: tuple[str, ...] = (
    "SystemModstamp",
    "LastModifiedDate",
    "CreatedDate",
)


def find_watermark_column(columns: list[str]) -> str | None:
    """Finds the highest priority watermark timestamp column in a column list.

    Priority: SystemModstamp -> LastModifiedDate -> CreatedDate.
    Matches case-insensitively, returning the exact column name casing from
    columns.

    Args:
        columns: List of column names in the table.

    Returns:
        Matching column name with original casing, or None if no match found.
    """
    col_map = {col.lower(): col for col in columns}
    for wm in WATERMARK_PRIORITY:
        wm_lower = wm.lower()
        if wm_lower in col_map:
            return col_map[wm_lower]
    return None


def _column_type(field: bigquery.SchemaField) -> str:
    """Returns the column's BigQuery type, naming a repeated field as an ``ARRAY``.

    The BigQuery API reports a repeated field under its element type with mode
    ``REPEATED``. Without the ``ARRAY<...>`` wrapper the column would pass for a scalar of
    that type in the partition and cluster checks.
    """
    field_type = str(field.field_type).upper()
    if str(field.mode).upper() == "REPEATED":
        return f"ARRAY<{field_type}>"
    return field_type


class SfdcMetadataProvider(MetadataProvider):
    """Provider for retrieving table schemas and primary keys for Salesforce."""

    _bigquery_read_retry = retry.Retry(
        predicate=retry.if_exception_type(
            google_exceptions.ResourceExhausted,
            google_exceptions.ServiceUnavailable,
            google_exceptions.DeadlineExceeded,
        ),
        initial=1.0,
        maximum=30.0,
        multiplier=2.0,
        deadline=60.0,
    )

    def __init__(
        self,
        project_id: str,
        dataset_id: str,
        tables: list[str] | set[str] | None = None,
        client: bigquery.Client | None = None,
        bq_manager: Any = None,
    ):
        """Initializes the Salesforce DTS metadata provider.

        Args:
            project_id: Target GCP project ID containing the raw replicated tables.
            dataset_id: Target BigQuery dataset ID containing the raw tables.
            tables: Optional list or set of physical table names to pre-fetch.
            client: Optional BigQuery client instance for querying metadata.
            bq_manager: Optional BigQueryManager instance for central client management.
        """
        from common.clients.bq.bigquery import BigQueryManager

        self.project_id = project_id
        self.dataset_id = dataset_id
        self.tables = list(tables) if tables else None
        self._bq_manager = bq_manager or BigQueryManager(
            clients={project_id: client} if client else None
        )
        self._client = client
        self._lock = threading.Lock()

        self.table_columns: dict[str, list[str]] = {}
        self.table_column_types: dict[str, dict[str, str]] = {}
        self.table_watermarks: dict[str, str | None] = {}
        self.missing_tables: set[str] = set()

    @property
    def client(self) -> bigquery.Client:
        """Returns the BigQuery client, obtaining it centrally from BigQueryManager."""
        if self._client is None:
            self._client = self._bq_manager.get_client(self.project_id)
        return self._client

    def fetch(self) -> None:
        """Fetches schema and columns from BigQuery for configured tables."""
        logger.info(
            "Fetching Salesforce metadata from %s.%s via BigQuery REST API...",
            self.project_id,
            self.dataset_id,
        )
        target_tables = self.tables
        if target_tables is None:
            try:
                dataset_ref = f"{self.project_id}.{self.dataset_id}"
                table_items = self.client.list_tables(dataset_ref, retry=self._bigquery_read_retry)
                target_tables = [item.table_id for item in table_items]
            except google_exceptions.GoogleAPIError as e:
                logger.warning(
                    "Failed to list tables in %s.%s: %s",
                    self.project_id,
                    self.dataset_id,
                    e,
                )
                return

        if not target_tables:
            return

        # Eagerly initialize client before spawning worker threads
        _ = self.client
        max_workers = min(len(target_tables), 10)
        if max_workers > 1:
            with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
                list(executor.map(self._fetch_table_schema, target_tables))
        else:
            for table in target_tables:
                self._fetch_table_schema(table)

        logger.info(
            "Fetched schemas for %d Salesforce tables from BigQuery REST API.",
            len(self.table_columns),
        )

    def _fetch_table_schema(self, table: str) -> None:
        """Fetches schema for a single table if not already loaded."""
        t_upper = table.upper()
        with self._lock:
            if t_upper in self.table_columns:
                return

        table_ref = f"{self.project_id}.{self.dataset_id}.{table}"
        try:
            bq_table = self.client.get_table(table_ref, retry=self._bigquery_read_retry)
            cols = [field.name for field in bq_table.schema]
            types = {field.name: _column_type(field) for field in bq_table.schema}
            with self._lock:
                self.table_columns[t_upper] = cols
                self.table_column_types[t_upper] = types
        except google_exceptions.NotFound:
            logger.warning(
                "Table '%s' not found in BigQuery dataset %s.%s.",
                table,
                self.project_id,
                self.dataset_id,
            )
            with self._lock:
                self.missing_tables.add(t_upper)
                self.table_columns[t_upper] = []
                self.table_column_types[t_upper] = {}
        except google_exceptions.GoogleAPIError as e:
            logger.warning(
                "Failed to fetch schema for table '%s' from BigQuery: %s",
                table,
                e,
            )
            with self._lock:
                self.table_columns[t_upper] = []
                self.table_column_types[t_upper] = {}

    def get_watermark_column(self, table: str) -> str | None:
        """Returns the discovered watermark column for a table, or None.

        Priority: SystemModstamp -> LastModifiedDate -> CreatedDate.

        Args:
            table: Physical table name.

        Returns:
            Discovered watermark column name with original casing, or None.
        """
        t_upper = table.upper()
        if t_upper not in self.table_columns and self._client is not None:
            self._fetch_table_schema(table)

        if t_upper in self.missing_tables:
            return None

        with self._lock:
            if t_upper in self.table_watermarks:
                return self.table_watermarks[t_upper]

            columns = self.table_columns.get(t_upper, [])
            wm = find_watermark_column(columns)
            self.table_watermarks[t_upper] = wm
            return wm

    def get_schema_and_keys(
        self,
        project_id: str,
        dataset_id: str,
        table: str,
        is_cdc: bool = True,
        keys_override: list[str] | None = None,
        **kwargs: Any,
    ) -> tuple[list[str], list[str], dict[str, str]]:
        """Retrieves column names, primary keys, and column types for an SFDC table.

        Resolution rules:
        1. If keys_override is provided (or 'keys' in kwargs), use it.
        2. Else if 'Id' (case-insensitive) is in the table columns, default to ['Id'].
        3. Else if is_cdc is True, raise CortexConfigError.
        4. If is_cdc is False and no key found, returns empty keys list.

        Args:
            project_id: Target GCP project ID.
            dataset_id: Target BigQuery dataset ID.
            table: Physical table name.
            is_cdc: Whether CDC mode is enabled.
            keys_override: Optional explicit list of primary key columns.
            **kwargs: Source-specific options (supports 'keys' alias).

        Returns:
            Tuple of (columns, primary_keys, column_types).

        Raises:
            CortexConfigError: If CDC is enabled and no primary key could be resolved.
        """
        t_upper = table.upper()
        if t_upper not in self.table_columns and self._client is not None:
            self._fetch_table_schema(table)

        if t_upper in self.missing_tables:
            raise CortexConfigError(
                f"Source table '{table}' does not exist in BigQuery dataset"
                f" '{project_id}.{dataset_id}'.",
                hint=(
                    f"Verify that table '{table}' exists in dataset"
                    f" '{project_id}.{dataset_id}', or verify the source table name"
                    " in table settings."
                ),
            )

        columns = list(self.table_columns.get(t_upper, []))
        column_types = dict(self.table_column_types.get(t_upper, {}))

        override = keys_override if keys_override is not None else kwargs.get("keys")
        if override:
            pks = list(override)
        else:
            id_col = next((c for c in columns if c.lower() == "id"), None)
            pks = [id_col] if id_col else []
            if id_col:
                logger.info(
                    "Table '%s': defaulting primary key to ['%s']. "
                    "To specify custom keys, configure 'keys: [...]' in table settings.",
                    table,
                    id_col,
                )

        if not pks and is_cdc:
            raise CortexConfigError(
                f"Table '{table}' has no primary keys and CDC is enabled in"
                f" '{project_id}.{dataset_id}'.",
                hint=(
                    "Salesforce CDC tables require a primary key (typically 'Id'). If"
                    " this object uses a different key, specify 'keys: [...]' in table"
                    " settings. If this is a static reference table without CDC, set"
                    " 'isCdc: false'."
                ),
            )

        # Pre-cache watermark
        self.get_watermark_column(table)

        return columns, pks, column_types

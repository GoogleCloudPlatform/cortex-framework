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

"""BigQuery metadata extractor inspecting datasets, tables, and runtime configurations."""

import datetime
import logging
from collections.abc import Generator, Sequence
from typing import Any, TypedDict

from google.api_core.exceptions import GoogleAPICallError
from google.auth.exceptions import GoogleAuthError
from google.cloud import bigquery

from common.clients.analytics_hub import AnalyticsHubClient, ListingInfo
from common.schemas.metadata_schema import (
    ColumnMetadata,
    ExternalTableInfo,
    LinkedDatasetInfo,
    SnapshotCloneInfo,
    TableMetadata,
    TableProperties,
)

logger = logging.getLogger(__name__)


class ListingMetadataFields(TypedDict):
    """LinkedDatasetInfo keyword arguments derived from an Analytics Hub listing."""

    listing_id: str
    display_name: str | None
    data_provider: str | None
    publisher: str | None
    primary_contact: str | None
    documentation_url: str | None
    categories: list[str]


def listing_metadata_fields(listing: ListingInfo) -> ListingMetadataFields:
    """Maps Analytics Hub listing metadata onto LinkedDatasetInfo field names.

    The listing description is intentionally not mapped: listings can embed large
    markdown/base64 content, and the Listing resource has no short 'summary' field.

    Args:
        listing: The listing to map.

    Returns:
        LinkedDatasetInfo keyword arguments derived from the listing.
    """
    doc = listing.documentation
    return ListingMetadataFields(
        listing_id=listing.name,
        display_name=listing.display_name,
        data_provider=listing.data_provider,
        publisher=listing.publisher,
        primary_contact=listing.primary_contact,
        documentation_url=doc if doc and doc.startswith("http") else None,
        categories=list(listing.categories),
    )


class BigQueryMetadataExtractor:
    """Extracts schema definitions, partitions, clustering, types, and metadata from BigQuery."""

    def __init__(
        self,
        module_id: str,
        project_id: str,
        dataset_id: str,
        client: bigquery.Client | None = None,
        location: str | None = None,
        catalog_id: str | None = None,
        share_id: str | None = None,
        analytics_hub_client: AnalyticsHubClient | None = None,
        prefetched_listing: ListingInfo | None = None,
        analytics_hub_lookup: bool = True,
    ):
        """Initializes the BigQuery metadata extractor.

        Args:
            module_id: Identifier of the module in Cortex.
            project_id: GCP project ID where the dataset resides.
            dataset_id: BigQuery dataset ID containing the tables.
            client: Optional pre-configured BigQuery client instance.
            location: Optional regional location of the BigQuery dataset.
            catalog_id: Optional Cortex lakehouse catalog ID context.
            share_id: Optional Delta Sharing share ID context.
            analytics_hub_client: Optional AnalyticsHubClient used to enrich linked
                datasets with listing metadata. Created lazily if not provided.
            prefetched_listing: Optional already-resolved Analytics Hub listing.
            analytics_hub_lookup: Whether this extractor may call Analytics Hub to
                discover the listing. Set False when the caller already did discovery.
        """
        self.module_id = module_id.lower().strip()
        self.project_id = project_id.strip()
        self.dataset_id = dataset_id.strip()
        self.location = location
        self._client = client
        self.catalog_id = catalog_id
        self.share_id = share_id
        self._analytics_hub_client = analytics_hub_client
        self._cached_dataset: bigquery.Dataset | None = None
        self._cached_ah_listing: ListingInfo | None = prefetched_listing
        self._ah_listing_attempted: bool = (
            prefetched_listing is not None or not analytics_hub_lookup
        )

    @property
    def client(self) -> bigquery.Client:
        """Lazy-loaded or injected BigQuery client instance."""
        if self._client is None:
            try:
                import google.auth
                from google.auth.transport.requests import AuthorizedSession
                from requests.adapters import HTTPAdapter

                credentials, _ = google.auth.default()
                session = AuthorizedSession(credentials)
                adapter = HTTPAdapter(pool_connections=64, pool_maxsize=64)
                session.mount("https://", adapter)
                session.mount("http://", adapter)
                self._client = bigquery.Client(
                    project=self.project_id,
                    location=self.location,
                    _http=session,
                )
            except Exception:
                self._client = bigquery.Client(project=self.project_id, location=self.location)
        return self._client

    def _get_dataset(self) -> bigquery.Dataset | None:
        """Retrieves and caches the BigQuery Dataset object."""
        if self._cached_dataset is None:
            try:
                self._cached_dataset = self.client.get_dataset(
                    f"{self.project_id}.{self.dataset_id}"
                )
            except Exception as e:
                logger.warning(
                    "Could not retrieve dataset '%s.%s': %s", self.project_id, self.dataset_id, e
                )
        return self._cached_dataset

    @property
    def analytics_hub_client(self) -> AnalyticsHubClient:
        """Lazy-loaded or injected AnalyticsHubClient instance."""
        if self._analytics_hub_client is None:
            self._analytics_hub_client = AnalyticsHubClient()
        return self._analytics_hub_client

    def _discover_listing(
        self, location: str | None, description: str | None
    ) -> ListingInfo | None:
        """Best-effort discovery of the Analytics Hub listing behind this dataset.

        Uses the subscription's listing when the subscription can be found, then
        falls back to a listing reference in the dataset description. Never raises.
        """
        subscription = None
        if location:
            try:
                subscription = self.analytics_hub_client.find_subscription_for_dataset(
                    self.project_id, location, self.dataset_id
                )
            except (GoogleAPICallError, GoogleAuthError) as e:
                logger.debug("Could not look up Analytics Hub subscription: %s", e)
        # discover_listing_for_dataset handles listing API errors itself (returns None).
        return self.analytics_hub_client.discover_listing_for_dataset(
            subscription=subscription, dataset_description=description
        )

    def extract_table(self, table_name: str) -> TableMetadata:
        """Extracts schema, columns, partitioning, clustering, and properties for a BigQuery table.

        Args:
            table_name: The table ID to extract.

        Returns:
            Populated and validated TableMetadata instance.
        """
        clean_table = table_name.lower().strip()
        table_ref = f"{self.project_id}.{self.dataset_id}.{clean_table}"
        bq_table = self.client.get_table(table_ref)

        # 1. Dataset-level inspection (Linked Dataset, Analytics Hub, External Catalogs)
        linked_info: LinkedDatasetInfo | None = None
        ds = self._get_dataset()
        props = ds.to_api_repr() if ds is not None else None
        if isinstance(props, dict):
            linked_meta = props.get("linkedDatasetMetadata")
            ext_meta = props.get("externalDatasetReference")

            if isinstance(linked_meta, dict) or props.get("type") == "LINKED":
                source_uri = None
                src_ds = (props.get("linkedDatasetSource") or {}).get("sourceDataset") or {}
                src_proj = src_ds.get("projectId")
                src_dataset = src_ds.get("datasetId")
                if src_proj and src_dataset:
                    source_uri = f"{src_proj}.{src_dataset}"

                # LINK_STATE_UNSPECIFIED / missing is documented to mean LINKED.
                link_state = (linked_meta or {}).get("linkState")
                linked_info = LinkedDatasetInfo(
                    is_linked=True,
                    link_type="analytics_hub",
                    source_uri=source_uri,
                    link_status=link_state or "LINKED",
                    catalog_id=self.catalog_id,
                )
                if not self._ah_listing_attempted:
                    self._ah_listing_attempted = True
                    self._cached_ah_listing = self._discover_listing(
                        location=getattr(ds, "location", None),
                        description=props.get("description"),
                    )

                if self._cached_ah_listing:
                    for field, value in listing_metadata_fields(self._cached_ah_listing).items():
                        setattr(linked_info, field, value)
            elif isinstance(ext_meta, dict):
                linked_info = LinkedDatasetInfo(
                    is_linked=True,
                    link_type="external_metastore",
                    external_source=ext_meta.get("externalSource"),
                    connection_id=ext_meta.get("connection"),
                )

        if not linked_info and (self.catalog_id or self.share_id):
            linked_info = LinkedDatasetInfo(
                is_linked=True,
                link_type="lakehouse_delta_share",
                catalog_id=self.catalog_id,
                share_id=self.share_id,
            )

        # 2. Table-level inspection (Table Type, External Table, BigLake, Snapshots)
        raw_type = getattr(bq_table, "table_type", "TABLE")
        table_type_str = str(raw_type if isinstance(raw_type, str) else "TABLE").upper()
        ext_info: ExternalTableInfo | None = None

        ext_config = getattr(bq_table, "external_data_configuration", None)
        biglake_conf = getattr(bq_table, "biglake_configuration", None)

        if ext_config or table_type_str == "EXTERNAL":
            src_format = getattr(ext_config, "source_format", None)
            if not isinstance(src_format, str):
                src_format = None

            raw_uris = getattr(ext_config, "source_uris", None)
            src_uris = (
                [str(u) for u in raw_uris] if isinstance(raw_uris, (list, tuple, set)) else []
            )

            conn_id = getattr(ext_config, "connection_id", None)
            if not isinstance(conn_id, str):
                conn_id = None

            autodetect = bool(getattr(ext_config, "autodetect", False))
            is_bl = bool(biglake_conf or conn_id)

            tbl_fmt = getattr(biglake_conf, "table_format", None) if biglake_conf else None
            if not isinstance(tbl_fmt, str):
                tbl_fmt = None

            ext_info = ExternalTableInfo(
                source_format=src_format,
                source_uris=src_uris,
                connection_id=conn_id,
                is_biglake=is_bl,
                table_format=tbl_fmt,
                autodetect=autodetect,
            )

        snap_info: SnapshotCloneInfo | None = None
        snap_def = getattr(bq_table, "snapshot_definition", None)
        clone_def = getattr(bq_table, "clone_definition", None)
        if snap_def and hasattr(snap_def, "base_table_reference"):
            base_ref = getattr(snap_def, "base_table_reference", None)
            base_proj = (
                getattr(base_ref, "project", getattr(base_ref, "project_id", ""))
                if base_ref
                else ""
            )
            base_tbl_str = (
                f"{base_proj}.{base_ref.dataset_id}.{base_ref.table_id}" if base_ref else None
            )
            snap_time = getattr(snap_def, "snapshot_time", None)
            snap_info = SnapshotCloneInfo(
                base_table=base_tbl_str, snapshot_time=str(snap_time) if snap_time else None
            )
        elif clone_def and hasattr(clone_def, "base_table_reference"):
            base_ref = getattr(clone_def, "base_table_reference", None)
            base_proj = (
                getattr(base_ref, "project", getattr(base_ref, "project_id", ""))
                if base_ref
                else ""
            )
            base_tbl_str = (
                f"{base_proj}.{base_ref.dataset_id}.{base_ref.table_id}" if base_ref else None
            )
            clone_time = getattr(clone_def, "clone_time", None)
            snap_info = SnapshotCloneInfo(
                base_table=base_tbl_str, snapshot_time=str(clone_time) if clone_time else None
            )

        # 3. Partitioning
        partition_col: str | None = None
        partition_type: str | None = None
        date_grain: str | None = None

        time_part = getattr(bq_table, "time_partitioning", None)
        range_part = getattr(bq_table, "range_partitioning", None)

        if time_part:
            partition_col = getattr(time_part, "field", None) or "_PARTITIONDATE"
            part_type_str = str(getattr(time_part, "type_", "DAY")).upper()
            if "DAY" in part_type_str or "DATE" in part_type_str:
                partition_type = "DATE"
                date_grain = "DAY"
            elif "HOUR" in part_type_str:
                partition_type = "TIME"
                date_grain = "HOUR"
            elif "MONTH" in part_type_str:
                partition_type = "TIME"
                date_grain = "MONTH"
            elif "YEAR" in part_type_str:
                partition_type = "TIME"
                date_grain = "YEAR"
            else:
                partition_type = "TIME"
        elif range_part:
            partition_col = getattr(range_part, "field", None)
            partition_type = "INTEGER"

        # 4. Clustering
        cluster_columns: list[str] = []
        raw_clusters = getattr(bq_table, "clustering_fields", None)
        if raw_clusters and isinstance(raw_clusters, (list, tuple)):
            cluster_columns = [str(c) for c in raw_clusters]

        # 5. Primary Keys & Unique Keys
        primary_keys: list[str] = []
        unique_keys: list[str] = []
        constraints = getattr(bq_table, "table_constraints", None)
        if constraints:
            if hasattr(constraints, "primary_key") and constraints.primary_key:
                cols = getattr(constraints.primary_key, "columns", None)
                if cols and isinstance(cols, (list, tuple)):
                    primary_keys = [str(c) for c in cols]
            if hasattr(constraints, "unique_keys") and constraints.unique_keys:
                for uk in constraints.unique_keys:
                    cols = getattr(uk, "columns", None)
                    if cols and isinstance(cols, (list, tuple)):
                        unique_keys.extend([str(c) for c in cols])

        # 6. Schema Columns (Use native field_type directly, preserve source casing & nested fields)
        schema_fields = getattr(bq_table, "schema", []) or []
        columns = [
            schema_field_to_column_metadata(
                field,
                primary_keys=primary_keys,
                unique_keys=unique_keys,
                partition_col=partition_col,
                date_grain=date_grain,
            )
            for field in schema_fields
        ]

        raw_rows = getattr(bq_table, "num_rows", None)
        num_rows = int(raw_rows) if isinstance(raw_rows, int) else None

        raw_bytes = getattr(bq_table, "num_bytes", None)
        num_bytes = int(raw_bytes) if isinstance(raw_bytes, int) else None

        raw_view = getattr(bq_table, "view_query", None)
        view_query = str(raw_view) if isinstance(raw_view, str) else None

        raw_desc = getattr(bq_table, "description", None)
        table_desc = str(raw_desc) if isinstance(raw_desc, str) else None

        raw_labels = getattr(bq_table, "labels", None)
        labels = dict(raw_labels) if isinstance(raw_labels, dict) else {}

        table_props = TableProperties(
            table_type=table_type_str,
            primary_keys=primary_keys,
            unique_keys=unique_keys,
            partition_column=partition_col,
            partition_type=partition_type,
            cluster_columns=cluster_columns,
            estimated_row_count=num_rows,
            size_bytes=num_bytes,
            view_query=view_query,
            external_table=ext_info,
            linked_dataset=linked_info,
            snapshot_clone=snap_info,
        )

        return TableMetadata(
            module_id=self.module_id,
            project_id=str(getattr(bq_table, "project", self.project_id)),
            dataset_id=str(getattr(bq_table, "dataset_id", self.dataset_id)),
            table_name=clean_table,
            source_type="bigquery",
            description=table_desc,
            labels=labels,
            last_synced_at=datetime.datetime.now(datetime.UTC).isoformat(),
            sync_method="bigquery_table_get",
            table_properties=table_props,
            columns=columns,
        )

    def extract_all_tables(self) -> Generator[TableMetadata]:
        """Discovers and yields metadata for all tables in the dataset as they are extracted.

        Yields:
            TableMetadata instances.
        """
        dataset_ref = f"{self.project_id}.{self.dataset_id}"
        table_items = list(self.client.list_tables(dataset_ref))

        for item in table_items:
            try:
                yield self.extract_table(item.table_id)
            except Exception as e:
                logger.warning("Skipping table '%s' due to extraction error: %s", item.table_id, e)


def schema_field_to_column_metadata(
    field: Any,
    *,
    primary_keys: Sequence[str] = (),
    unique_keys: Sequence[str] = (),
    partition_col: str | None = None,
    date_grain: str | None = None,
) -> ColumnMetadata:
    """Converts a BigQuery ``SchemaField`` into a recursive ``ColumnMetadata`` model."""
    col_name = str(field.name)
    pk_lowers = {pk.lower() for pk in primary_keys}
    uk_lowers = {uk.lower() for uk in unique_keys}
    is_pk = (col_name in primary_keys) or (col_name.lower() in pk_lowers)
    is_uk = (col_name in unique_keys) or (col_name.lower() in uk_lowers)

    col_grain: str | None = None
    if partition_col and (col_name == partition_col or col_name.lower() == partition_col.lower()):
        col_grain = date_grain

    raw_prec = getattr(field, "precision", None)
    precision = raw_prec if isinstance(raw_prec, int) else None
    raw_scale = getattr(field, "scale", None)
    scale = raw_scale if isinstance(raw_scale, int) else None
    raw_len = getattr(field, "max_length", None)
    length = raw_len if isinstance(raw_len, int) else None
    raw_desc = getattr(field, "description", None)
    description = str(raw_desc) if isinstance(raw_desc, str) else None

    subfields = getattr(field, "fields", None) or ()
    nested_fields = [schema_field_to_column_metadata(sub) for sub in subfields]

    return ColumnMetadata(
        name=col_name,
        data_type=str(getattr(field, "field_type", "STRING")).upper(),
        mode=str(getattr(field, "mode", "NULLABLE") or "NULLABLE").upper(),
        nullable=(getattr(field, "mode", "NULLABLE") != "REQUIRED"),
        length=length,
        precision=precision,
        scale=scale,
        is_primary_key=is_pk,
        is_unique_key=is_uk,
        description=description,
        date_grain=col_grain,
        fields=nested_fields,
    )

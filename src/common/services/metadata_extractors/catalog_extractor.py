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

"""Metadata extraction service for BigLake Delta Sharing catalogs and direct BigQuery datasets."""

import concurrent.futures
import datetime
import logging
from typing import Any

from google.api_core.exceptions import GoogleAPICallError, NotFound
from google.auth.exceptions import GoogleAuthError

from common.clients.analytics_hub import AnalyticsHubClient, ListingInfo
from common.clients.bq.bigquery import BigQueryManager
from common.schemas.metadata_schema import (
    ColumnMetadata,
    ExternalTableInfo,
    LinkedDatasetInfo,
    TableMetadata,
    TableOrigin,
    TableProperties,
)
from common.schemas.workspace_schema import ResolvedWorkspace
from common.services.catalog_service import CatalogService
from common.services.metadata_extractors.bigquery_extractor import (
    BigQueryMetadataExtractor,
    listing_metadata_fields,
)
from common.services.metadata_extractors.sap_ddic_extractor import (
    SapDdicContext,
    SapDdicReport,
    build_ddic_only_metadata,
    enrich_raw_metadata_with_ddic,
)
from common.services.metadata_manager import MetadataManager
from common.utils.id_utils import sanitize_bq_identifier

logger = logging.getLogger(__name__)


def _discover_analytics_hub_listing(
    catalog: Any,
    ah_client: AnalyticsHubClient | None = None,
    bq_manager: BigQueryManager | None = None,
) -> ListingInfo | None:
    """Resolves the Analytics Hub listing behind an analytics_hub catalog's dataset.

    Precedence: subscription.listing > connectionSettings.listingId > listing
    reference in the dataset description. Best-effort; never raises.

    Args:
        catalog: The analytics_hub catalog configuration.
        ah_client: Optional AnalyticsHubClient (created if not provided).
        bq_manager: Optional BigQueryManager (created if not provided).

    Returns:
        The listing, or None if it could not be discovered.
    """
    conn = getattr(catalog, "connection_settings", None)
    proj_id = getattr(conn, "project_id", None)
    ds_id = getattr(conn, "dataset_id", None)
    explicit_listing = getattr(conn, "listing_id", None)
    ah_client = ah_client or AnalyticsHubClient()

    dataset = None
    if proj_id and ds_id:
        try:
            dataset = (bq_manager or BigQueryManager()).get_dataset(proj_id, ds_id)
        except Exception as e:  # BigQueryManager re-raises arbitrary client errors.
            logger.debug("Could not retrieve dataset for Analytics Hub discovery: %s", e)

    subscription = None
    location = getattr(dataset, "location", None) if dataset else None
    if proj_id and ds_id and location:
        try:
            subscription = ah_client.find_subscription_for_dataset(proj_id, location, ds_id)
        except (GoogleAPICallError, GoogleAuthError) as e:
            logger.debug("Could not look up Analytics Hub subscription: %s", e)

    return ah_client.discover_listing_for_dataset(
        subscription=subscription,
        explicit_listing_id=explicit_listing,
        dataset_description=getattr(dataset, "description", None) if dataset else None,
    )


def extract_catalog_metadata(
    target_info: dict[str, Any],
    manager: MetadataManager,
    workspace: ResolvedWorkspace,
    table_filter: str | None = None,
    schema_filters: set[str] | None = None,
    max_workers: int = 16,
    catalog_service: CatalogService | None = None,
) -> int:
    """Extracts and caches metadata for tables declared in BigLake Delta Sharing catalogs."""
    catalog_id = target_info.get("catalog_id") or target_info.get("module_id")
    catalogs = [c for c in workspace.all_catalogs if c.id.lower() == str(catalog_id).lower()]
    if not catalogs:
        logger.warning("Catalog '%s' not found in configuration.", catalog_id)
        return 0

    cat_svc = catalog_service or CatalogService(catalogs=catalogs)
    logger.info("Discovering external BigLake Delta Sharing tables for catalog '%s'...", catalog_id)
    try:
        tables = list(cat_svc.get_records_for_catalog(catalogs[0].id))
    except Exception as e:
        logger.error("Failed to discover tables for catalog '%s': %s", catalog_id, e)
        return 0

    cat_obj = catalogs[0].config
    cat_type = getattr(cat_obj, "type", "lakehouse_delta_share")

    if schema_filters:
        normalized_pair_filters: set[str] = set()
        normalized_single_filters: set[str] = set()
        for raw_flt in schema_filters:
            flt = raw_flt.strip()
            if not flt:
                continue
            if "." in flt:
                share_part, schema_part = flt.split(".", 1)
                normalized_pair_filters.add(f"{share_part.lower()}.{schema_part.lower()}")
                normalized_pair_filters.add(
                    f"{sanitize_bq_identifier(share_part).lower()}."
                    f"{sanitize_bq_identifier(schema_part).lower()}"
                )
            else:
                normalized_single_filters.add(flt.lower())
                normalized_single_filters.add(sanitize_bq_identifier(flt).lower())

        def _matches_schema_filters(t: Any) -> bool:
            pair_raw = f"{t.share_name.lower()}.{t.schema_name.lower()}"
            pair_sanitized = (
                f"{sanitize_bq_identifier(t.share_name).lower()}."
                f"{sanitize_bq_identifier(t.schema_name).lower()}"
            )
            if pair_raw in normalized_pair_filters or pair_sanitized in normalized_pair_filters:
                return True
            if (
                t.schema_name.lower() in normalized_single_filters
                or sanitize_bq_identifier(t.schema_name).lower() in normalized_single_filters
            ):
                return True
            return cat_type == "analytics_hub" and (
                t.table_name.lower() in normalized_single_filters
                or sanitize_bq_identifier(t.table_name).lower() in normalized_single_filters
            )

        tables = [t for t in tables if _matches_schema_filters(t)]

    if table_filter:
        tf_raw = table_filter.strip().lower()
        tf_sanitized = sanitize_bq_identifier(tf_raw).lower()
        tables = [t for t in tables if t.table_name.lower() in (tf_raw, tf_sanitized)]

    if not tables:
        logger.warning("No matching tables found in catalog '%s'.", catalog_id)
        return 0

    now_iso = datetime.datetime.now(datetime.UTC).isoformat()
    saved_count = 0

    ah_listing: ListingInfo | None = None
    if cat_type == "analytics_hub":
        ah_listing = _discover_analytics_hub_listing(cat_obj)
        if ah_listing:
            logger.info(
                "Discovered Analytics Hub Listing '%s' (%s)",
                ah_listing.display_name or ah_listing.name,
                ah_listing.name,
            )

    def _fetch_and_cache_catalog_table(t: Any) -> tuple[Any, int]:
        tbl_meta = None
        tbl_desc = None
        columns: list[ColumnMetadata] = []

        if cat_type == "analytics_hub":
            dataset_3part = t.schema_name
            bq_extractor = BigQueryMetadataExtractor(
                module_id=str(catalog_id),
                project_id=t.catalog_project,
                dataset_id=t.schema_name,
                catalog_id=str(catalog_id),
                prefetched_listing=ah_listing,
                analytics_hub_lookup=False,
            )
            source_type = "analytics_hub"
            ext_table_info = ExternalTableInfo(source_format="BIGQUERY", is_biglake=False)

            listing_id = ah_listing.name if ah_listing else None
            disp_name = ah_listing.display_name if ah_listing else None
            data_prov_name = ah_listing.data_provider if ah_listing else None
            clean_cats = list(ah_listing.categories) if ah_listing else []

            desc = (
                ah_listing.description if ah_listing else None
            ) or f"Analytics Hub linked dataset table from '{t.schema_name}'."

            if ah_listing:
                linked_info = LinkedDatasetInfo(
                    is_linked=True,
                    link_type="analytics_hub",
                    catalog_id=str(catalog_id),
                    **listing_metadata_fields(ah_listing),
                )
            else:
                linked_info = LinkedDatasetInfo(
                    is_linked=True, link_type="analytics_hub", catalog_id=str(catalog_id)
                )
            origin_share_id = None
            origin_schema_name = None
        else:
            dataset_3part = f"{t.physical_catalog_id}.{t.share_name}.{t.schema_name}"
            bq_extractor = BigQueryMetadataExtractor(
                module_id=str(catalog_id),
                project_id=t.catalog_project,
                dataset_id=dataset_3part,
                catalog_id=str(catalog_id),
                share_id=t.share_name,
            )
            source_type = "biglake_delta_sharing"
            desc = f"BigLake Delta Sharing external table from share '{t.share_name}'."
            ext_table_info = ExternalTableInfo(source_format="DELTA_LAKE", is_biglake=True)
            linked_info = LinkedDatasetInfo(
                is_linked=True,
                link_type="lakehouse_delta_share",
                catalog_id=t.physical_catalog_id,
                share_id=t.share_name,
            )
            clean_cats = []
            data_prov_name = None
            disp_name = None
            listing_id = None
            origin_share_id = t.share_name
            origin_schema_name = t.schema_name

        try:
            tbl_meta = bq_extractor.extract_table(t.table_name)
            columns = tbl_meta.columns
            tbl_desc = tbl_meta.description or tbl_meta.table_properties.description
        except Exception as e:
            logger.debug(
                "Could not extract physical columns from BigQuery for '%s.%s': %s",
                dataset_3part,
                t.table_name,
                e,
            )

        final_desc = tbl_desc or desc

        props = (
            tbl_meta.table_properties
            if tbl_meta
            else TableProperties(
                table_type="EXTERNAL" if cat_type == "lakehouse_delta_share" else "TABLE"
            )
        )
        props.description = final_desc
        props.external_table = ext_table_info
        extracted_link = props.linked_dataset if tbl_meta else None
        if (
            cat_type == "analytics_hub"
            and extracted_link is not None
            and extracted_link.link_type == "analytics_hub"
        ):
            # The extractor already applied catalog_id and the prefetched listing, and
            # additionally carries BigQuery's source_uri / link_status; keep it. The
            # locally built linked_info is only a fallback (extraction failed or the
            # dataset is not a BigQuery linked dataset).
            linked_info = extracted_link
        props.linked_dataset = linked_info
        if cat_type == "lakehouse_delta_share":
            props.table_type = "EXTERNAL"
        elif not props.table_type:
            props.table_type = "TABLE"

        # Enrich tags
        tags_set = set(props.tags)
        if cat_type == "analytics_hub":
            tags_set.add("analytics_hub")
            for c in clean_cats:
                tags_set.add(c)
        props.tags = sorted(list(tags_set))

        # Enrich labels
        labels = dict(tbl_meta.labels) if (tbl_meta and tbl_meta.labels) else {}
        if cat_type == "analytics_hub":
            labels["catalog_type"] = "analytics_hub"
            if data_prov_name:
                labels["data_provider"] = data_prov_name.lower().replace(" ", "_")
            if clean_cats:
                labels["listing_category"] = clean_cats[0]
            if disp_name:
                labels["listing_name"] = disp_name.lower().replace(" ", "_")

        meta = TableMetadata(
            category="catalogs",
            entry_type="catalog_table",
            module_id=str(catalog_id),
            project_id=t.catalog_project,
            dataset_id=t.schema_name,
            table_name=t.table_name,
            source_type=source_type,
            last_synced_at=now_iso,
            sync_method="biglake_api_discovery"
            if cat_type == "lakehouse_delta_share"
            else "analytics_hub_whitelisted",
            labels=labels,
            origin=TableOrigin(
                category="catalogs",
                entry_type="catalog_table",
                catalog_id=t.internal_catalog_id,
                share_id=origin_share_id,
                schema_name=origin_schema_name,
                project_id=t.catalog_project,
                dataset_id=t.schema_name,
                listing_id=listing_id,
            ),
            table_properties=props,
            columns=columns,
        )
        manager.save_table_metadata(meta)
        return (t, len(columns))

    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = [executor.submit(_fetch_and_cache_catalog_table, t) for t in tables]
        for _idx, fut in enumerate(concurrent.futures.as_completed(futures), start=1):
            try:
                t, col_cnt = fut.result()
                saved_count += 1
                cols_count_str = f" ({col_cnt} cols)" if col_cnt else ""
                logger.debug(
                    "Cached external catalog table: %s.%s.%s%s",
                    catalog_id,
                    t.schema_name,
                    t.table_name,
                    cols_count_str,
                )
            except Exception as e:
                logger.warning("Failed to extract catalog table: %s", e)

    return saved_count


def extract_direct_bigquery_metadata(
    target_info: dict[str, Any],
    manager: MetadataManager,
    table_filter: str | None = None,
    discover_only: bool = False,
    ddic_context: SapDdicContext | None = None,
    ddic_report: SapDdicReport | None = None,
) -> int:
    """Extracts schemas directly from BigQuery for Catalog modules or Raw Datasets.

    With ``ddic_context`` (an SAP raw source) the raw tables are enriched with SAP DDIC metadata.
    A requested table that is in DDIC but not in BigQuery is cached as a ``DDIC_ONLY`` entry.
    """
    report = ddic_report if ddic_report is not None else SapDdicReport()
    category = target_info.get("category", "raw")
    identifier = (
        target_info.get("catalog_id")
        or target_info.get("data_source_id")
        or target_info.get("module_id", "")
    )
    project_id = target_info["project_id"]
    dataset_id = target_info["dataset_id"]
    shares = target_info.get("shares", [])
    share_id = shares[0] if shares else None

    extractor = BigQueryMetadataExtractor(
        module_id=identifier,
        project_id=project_id,
        dataset_id=dataset_id,
        catalog_id=identifier if category == "catalogs" else None,
        share_id=share_id,
    )

    if discover_only:
        if table_filter:
            try:
                table_ref = f"{project_id}.{dataset_id}.{table_filter}"
                bq_table = extractor.client.get_table(table_ref)
                cols_cnt = len(getattr(bq_table, "schema", []) or [])
                rows_cnt = getattr(bq_table, "num_rows", "-") or "-"
                print(
                    f"\nDiscovered BigQuery Table: {table_ref} "
                    f"(Columns: {cols_cnt}, Rows: {rows_cnt})"
                )
                print(f"{'Column Name':<35} {'Type':<15} {'Mode':<10}")
                print("-" * 65)
                for f in getattr(bq_table, "schema", []):
                    print(f"{f.name:<35} {f.field_type:<15} {f.mode:<10}")
                return 1
            except Exception as e:
                logger.error("Could not discover BigQuery table '%s': %s", table_filter, e)
                return 0

        dataset_ref = f"{project_id}.{dataset_id}"
        try:
            table_items = list(extractor.client.list_tables(dataset_ref))
            if not table_items:
                print(f"⚠️ No tables discovered in dataset '{dataset_ref}' for '{identifier}'.")
                return 0
            print(f"🔍 Discovered {len(table_items)} table(s) in BigQuery for '{identifier}':")
            for item in table_items:
                print(f"  - {item.table_id} ({item.table_type})")
            return 0
        except Exception as e:
            logger.error("Failed to discover tables in '%s': %s", dataset_ref, e)
            print(f"❌ Failed to discover tables in '{dataset_ref}': {e}")
            return 1

    if table_filter:
        logger.info(
            "Extracting schema for table '%s' from BigQuery (%s.%s)...",
            table_filter,
            project_id,
            dataset_id,
        )
        try:
            meta = extractor.extract_table(table_filter)
        except NotFound:
            if category != "raw" or ddic_context is None:
                raise
            return _cache_ddic_only_table(
                ddic_context, identifier, project_id, dataset_id, table_filter, manager, report
            )
        meta.category = category
        meta.entry_type = "catalog_table" if category == "catalogs" else "raw_table"
        if category == "raw":
            meta.data_source_id = identifier
        else:
            meta.module_id = identifier
        meta.origin = TableOrigin(
            category=category,
            entry_type="catalog_table" if category == "catalogs" else "raw_table",
            catalog_id=identifier if category == "catalogs" else None,
            share_id=share_id if category == "catalogs" else None,
            data_source_id=identifier if category == "raw" else None,
            project_id=project_id,
            dataset_id=dataset_id,
        )
        if category == "raw" and ddic_context is not None:
            enrich_raw_metadata_with_ddic(ddic_context, [meta], report)
        manager.save_table_metadata(meta)
        return 1

    logger.info(
        "Extracting all tables from BigQuery dataset '%s.%s' (category: %s)...",
        project_id,
        dataset_id,
        category,
    )
    meta_list = list(extractor.extract_all_tables())
    for m in meta_list:
        m.category = category
        m.entry_type = "catalog_table" if category == "catalogs" else "raw_table"
        if category == "raw":
            m.data_source_id = identifier
        else:
            m.module_id = identifier
        m.origin = TableOrigin(
            category=category,
            entry_type="catalog_table" if category == "catalogs" else "raw_table",
            catalog_id=identifier if category == "catalogs" else None,
            share_id=share_id if category == "catalogs" else None,
            data_source_id=identifier if category == "raw" else None,
            project_id=project_id,
            dataset_id=dataset_id,
        )
    if category == "raw" and ddic_context is not None:
        enrich_raw_metadata_with_ddic(ddic_context, meta_list, report)
    for m in meta_list:
        manager.save_table_metadata(m)
    return len(meta_list)


def _cache_ddic_only_table(
    ddic_context: SapDdicContext,
    identifier: str,
    project_id: str,
    dataset_id: str,
    table_name: str,
    manager: MetadataManager,
    report: SapDdicReport,
) -> int:
    """Caches a raw SAP table that exists in DDIC but is not replicated to BigQuery yet."""
    extractor = ddic_context.extractor()
    sap_name = ddic_context.sap_name(table_name)
    result = extractor.fetch([sap_name])
    report.record(result, extractor.location_label)
    ddic = result.tables.get(sap_name)
    if ddic is None:
        raise NotFound(
            f"Table {project_id}.{dataset_id}.{table_name} was not found in BigQuery or SAP DDIC."
        )
    meta = build_ddic_only_metadata(
        ddic,
        data_source_id=identifier,
        project_id=project_id,
        dataset_id=dataset_id,
        table_name=table_name,
        missing_ddic_tables=result.missing_ddic_tables,
        synced_at=result.synced_at,
    )
    manager.save_table_metadata(meta)
    report.ddic_only.append((extractor.location_label, sap_name))
    report.enriched += 1
    return 1

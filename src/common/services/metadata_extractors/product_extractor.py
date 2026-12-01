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

"""Metadata extraction and BigQuery Inlined CTE dry-run enrichment for Data Product models."""

import concurrent.futures
import datetime
import logging
import re
from collections.abc import Mapping, Sequence
from typing import Any

from common.schemas.annotation_schema import FieldAnnotation
from common.schemas.enums import MaterializationType
from common.schemas.metadata_schema import (
    ColumnMetadata,
    DependencyReference,
    TableMetadata,
    TableOrigin,
    TableProperties,
)
from common.schemas.table_settings_schema import (
    ProductTableItem,
    iter_enabled_product_table_items,
)
from common.schemas.workspace_schema import (
    ResolvedCatalogBinding,
    ResolvedFoundationModule,
    ResolvedProductModule,
    ResolvedWorkspace,
)
from common.services.dataform_compiler import (
    DataformColumnDescriptor,
    DataformCompilationGraph,
    DataformTableAction,
)
from common.services.metadata_extractors.bigquery_extractor import (
    BigQueryMetadataExtractor,
    schema_field_to_column_metadata,
)
from common.services.metadata_extractors.catalog_extractor import extract_catalog_metadata
from common.services.metadata_extractors.foundation_extractor import (
    _matches_module_action,
    collect_annotation_field_descriptions,
    extract_foundation_metadata,
)
from common.services.metadata_extractors.sap_ddic_extractor import SapDdicReport
from common.services.metadata_manager import MetadataManager, collect_foundation_queries
from common.services.sql_rewriter import (
    build_inlined_product_query,
    format_sql,
    strip_sql_comments,
)
from common.utils import labels as labels_util

logger = logging.getLogger(__name__)

_ROUTINE_DDL_RE = re.compile(
    r"^\s*;*\s*CREATE\s+(?:OR\s+REPLACE\s+)?(?:TEMP(?:ORARY)?\s+)?"
    r"(?:TABLE\s+FUNCTION|FUNCTION|PROCEDURE)\b",
    re.IGNORECASE,
)
_PROCEDURE_DDL_RE = re.compile(
    r"^\s*;*\s*CREATE\s+(?:OR\s+REPLACE\s+)?PROCEDURE\b",
    re.IGNORECASE,
)


def _is_routine_ddl(query: str | None) -> bool:
    """Returns True when ``query`` is a standalone routine DDL without a trailing SELECT."""
    if not query:
        return False
    cleaned = strip_sql_comments(query).strip()
    if not _ROUTINE_DDL_RE.match(cleaned):
        return False
    if ";" not in cleaned or _PROCEDURE_DDL_RE.match(cleaned):
        return True
    try:
        import sqlglot
        from sqlglot import exp

        stmts = [
            s
            for s in sqlglot.parse(
                cleaned,
                read="bigquery",
                error_level=sqlglot.ErrorLevel.IGNORE,
            )
            if s is not None
        ]
        if len(stmts) >= 2 and isinstance(stmts[-1], exp.Query):
            return False
    except Exception:  # noqa: BLE001
        if re.search(r";\s*(?:WITH|SELECT)\b", cleaned, re.IGNORECASE):
            return False
    return True


def _build_columns_from_action_descriptors(
    descriptors: Sequence[DataformColumnDescriptor],
    annot_col_descs: Mapping[str, str],
    uk_set: set[str],
) -> list[ColumnMetadata]:
    """Reconstructs nested ColumnMetadata hierarchy from Dataform action descriptors.

    Dataform compiles nested STRUCT / ARRAY<STRUCT<...>> columns into flattened
    column descriptors whose ``path`` is a list of field segments (for example
    ``["case_comments", "case_id"]``). This helper turns multi-segment paths
    back into recursive ``ColumnMetadata.fields`` trees with ``data_type="RECORD"``
    on parents and ``"STRING"`` on leaves.

    Args:
        descriptors: Compiled Dataform column descriptors.
        annot_col_descs: Mapping of lowercase dotted column path to description.
        uk_set: Lowercase unique key column names.

    Returns:
        Top-level ``ColumnMetadata`` list preserving declaration order.
    """
    top_cols: list[ColumnMetadata] = []
    path_map: dict[tuple[str, ...], ColumnMetadata] = {}

    for desc in descriptors:
        if not desc.path:
            continue
        parent: ColumnMetadata | None = None
        for idx, segment in enumerate(desc.path):
            prefix_lower = tuple(part.lower() for part in desc.path[: idx + 1])
            dotted_lower = ".".join(prefix_lower)
            is_leaf_descriptor = idx == len(desc.path) - 1
            col_desc = annot_col_descs.get(dotted_lower) or (
                desc.description if is_leaf_descriptor else None
            )

            existing = path_map.get(prefix_lower)
            if existing is None:
                node = ColumnMetadata(
                    name=segment,
                    data_type="STRING",
                    description=col_desc or None,
                    is_primary_key=False,
                    is_unique_key=(dotted_lower in uk_set),
                )
                path_map[prefix_lower] = node
                if parent is None:
                    top_cols.append(node)
                else:
                    parent.data_type = "RECORD"
                    parent.fields.append(node)
                existing = node
            elif is_leaf_descriptor and existing.description is None and col_desc:
                existing.description = col_desc

            parent = existing

    return top_cols


def _apply_column_descriptions_and_keys(
    cols: list[ColumnMetadata],
    desc_map: Mapping[str, str],
    pk_set: set[str],
    uk_set: set[str],
    prefix: str = "",
) -> None:
    """Recursively populates column descriptions and top-level PK/UK flags."""
    pk_lowers = {k.lower() for k in pk_set}
    uk_lowers = {k.lower() for k in uk_set}
    for col in cols:
        full_key = f"{prefix}.{col.name}".lower() if prefix else col.name.lower()
        if full_key in desc_map:
            col.description = desc_map[full_key]
        elif not prefix and col.name.lower() in desc_map:
            col.description = desc_map[col.name.lower()]
        if not prefix:
            col.is_primary_key = col.name in pk_set or col.name.lower() in pk_lowers
            col.is_unique_key = col.name in uk_set or col.name.lower() in uk_lowers
        if col.fields:
            _apply_column_descriptions_and_keys(
                col.fields, desc_map, pk_set, uk_set, prefix=full_key
            )


def _dry_run_query_schema_with_error(
    client: Any,
    query: str | None,
) -> tuple[list[ColumnMetadata] | None, str | None]:
    """Executes a BigQuery dry-run and returns ``(columns, error_message)``."""
    if not client or not query or _is_routine_ddl(query):
        return None, None
    try:
        from google.cloud.bigquery import QueryJobConfig

        job_config = QueryJobConfig(dry_run=True)
        job = client.query(query, job_config=job_config)
        columns = [schema_field_to_column_metadata(field) for field in job.schema]
        return columns, None
    except Exception as e:
        logger.debug("BigQuery dry-run schema resolution failed: %s", e)
        return None, _summarize_dry_run_error(e)


def _summarize_dry_run_error(error: Exception) -> str:
    """Returns a single-line, human-readable summary of a BigQuery dry-run error."""
    api_errors = getattr(error, "errors", None)
    if isinstance(api_errors, list) and api_errors and isinstance(api_errors[0], dict):
        api_message = api_errors[0].get("message")
        if api_message:
            return str(api_message).strip().splitlines()[0]
    message = getattr(error, "message", None) or str(error)
    first_line = str(message).strip().splitlines()[0] if str(message).strip() else ""
    return first_line or type(error).__name__


def _resolve_raw_source_from_config(
    dep_schema: str,
    dep_proj: str,
    workspace: ResolvedWorkspace,
) -> str | None:
    """Attributes a raw BigQuery dataset reference to a configured ``data_source_id`` if known."""
    if not dep_schema:
        return None
    for f_mod in workspace.all_foundations:
        if f_mod.external:
            continue
        s_ds = f_mod.source_dataset.dataset_id.lower()
        s_proj = (f_mod.source_dataset.project_id or "").lower()
        if s_ds == dep_schema and (not dep_proj or not s_proj or dep_proj == s_proj):
            return f_mod.config.data_source_id
    for ds_id, ds_cfg in workspace.datasets.items():
        d_proj = (ds_cfg.project_id or "").lower()
        if ds_cfg.dataset_id.lower() == dep_schema and (
            not dep_proj or not d_proj or dep_proj == d_proj
        ):
            return ds_id
    return None


def _resolve_dependency_reference(
    dep_target_name: str,
    dep_schema_name: str,
    workspace: ResolvedWorkspace,
    *,
    dep_project_id: str = "",
) -> tuple[DependencyReference, str]:
    """Resolves a compiled Dataform dependency target into a canonical ``DependencyReference``."""
    dep_tbl = dep_target_name.lower().strip()
    dep_schema = dep_schema_name.lower().strip() if dep_schema_name else ""
    dep_proj = dep_project_id.lower().strip() if dep_project_id else ""

    # 1. Catalogs (Lakehouse Delta Sharing & Analytics Hub)
    for c in workspace.all_catalogs:
        clean_c_id = c.id.lower()
        conn = c.config.connection_settings
        cat_id_raw = getattr(conn, "catalog_id", None)
        ah_ds_raw = getattr(conn, "dataset_id", None)
        ah_proj_raw = getattr(conn, "project_id", None)
        if (
            (dep_schema and dep_schema == clean_c_id)
            or (dep_schema and dep_schema.startswith(f"{clean_c_id}."))
            or (cat_id_raw and dep_schema.startswith(f"{cat_id_raw.lower()}."))
            or (
                ah_ds_raw
                and dep_schema == ah_ds_raw.lower()
                and (not dep_proj or not ah_proj_raw or dep_proj == ah_proj_raw.lower())
            )
        ):
            return (
                DependencyReference(
                    category="catalogs",
                    module_id=c.id,
                    table_name=dep_tbl,
                ),
                "catalogs",
            )

    # 2. Upstream Data Products (disambiguated by target dataset + enabled/published tables)
    if dep_schema:
        ds_products = [
            p
            for p in workspace.all_products
            if p.target_dataset.dataset_id.lower() == dep_schema
            and (
                not dep_proj
                or not p.target_dataset.project_id
                or dep_proj == p.target_dataset.project_id.lower()
            )
        ]
        table_matched_products = [
            p
            for p in ds_products
            if dep_tbl in p.get_enabled_tables()
            or any(
                k.lower() == dep_tbl or v.lower() == dep_tbl for k, v in p.published_to_stem.items()
            )
        ]
        chosen_prod = (
            table_matched_products[0]
            if table_matched_products
            else (ds_products[0] if len(ds_products) == 1 else None)
        )
        if chosen_prod is not None:
            return (
                DependencyReference(
                    category="products",
                    module_id=chosen_prod.module_id,
                    table_name=dep_tbl,
                ),
                "products",
            )
    for p in workspace.all_products:
        if dep_schema == p.module_id.lower():
            return (
                DependencyReference(
                    category="products",
                    module_id=p.module_id,
                    table_name=dep_tbl,
                ),
                "products",
            )

    # 3. Foundations (external: true safe via published_dataset)
    if dep_schema:
        ds_foundations: list[ResolvedFoundationModule] = []
        for f in workspace.all_foundations:
            pub_ds = f.source_dataset if f.external else f.target_dataset
            if pub_ds is None:
                continue
            if pub_ds.dataset_id.lower() == dep_schema and (
                not dep_proj or not pub_ds.project_id or dep_proj == pub_ds.project_id.lower()
            ):
                ds_foundations.append(f)
        table_matched_foundations = [f for f in ds_foundations if dep_tbl in f.get_enabled_tables()]
        chosen_f = (
            table_matched_foundations[0]
            if table_matched_foundations
            else (ds_foundations[0] if len(ds_foundations) == 1 else None)
        )
        if chosen_f is not None:
            return (
                DependencyReference(
                    category="foundations",
                    module_id=chosen_f.module_id,
                    table_name=dep_tbl,
                ),
                "foundations",
            )
    for f in workspace.all_foundations:
        if dep_schema == f.module_id.lower():
            return (
                DependencyReference(
                    category="foundations",
                    module_id=f.module_id,
                    table_name=dep_tbl,
                ),
                "foundations",
            )

    return (
        DependencyReference(
            category="raw",
            data_source_id=_resolve_raw_source_from_config(dep_schema, dep_proj, workspace),
            table_name=dep_tbl,
        ),
        "raw",
    )


def _upstream_dataset_names(workspace: ResolvedWorkspace) -> set[str]:
    """Collects physical dataset IDs of configured foundations and products for SQL fallback."""
    names: set[str] = set()
    for f in workspace.all_foundations:
        pub = f.source_dataset if f.external else f.target_dataset
        if pub and pub.dataset_id:
            names.add(pub.dataset_id)
    for p in workspace.all_products:
        if p.target_dataset.dataset_id:
            names.add(p.target_dataset.dataset_id)
    return names


def enrich_product_models_with_upstream_schemas(
    module_id: str,
    actions: list[DataformTableAction],
    manager: MetadataManager,
    workspace: ResolvedWorkspace,
    bq_client: Any = None,
    upstream_foundation_queries: dict[Any, str] | None = None,
    foundation_dataset_names: set[str] | None = None,
    dry_run_failures: list[tuple[str, str, str]] | None = None,
    resolved_module: ResolvedProductModule | None = None,
) -> None:
    """Enriches product model columns with physical types from BigQuery Inlined CTE dry-run."""
    raw_cfg = workspace.global_config
    if upstream_foundation_queries is None:
        allowed_ids = {f.module_id for f in workspace.all_foundations} | {
            p.module_id for p in workspace.all_products if p.module_id != module_id
        }
        upstream_foundation_queries = (
            collect_foundation_queries(manager, module_ids=allowed_ids, include_products=True)
            if allowed_ids
            else {}
        )

    if foundation_dataset_names is None:
        foundation_dataset_names = _upstream_dataset_names(workspace)

    # If bq_client is not provided, try to obtain client from configured datasets
    if bq_client is None:
        try:
            prod_proj = raw_cfg.build_environment.build_project_id
            if prod_proj:
                loc = getattr(raw_cfg.data, "big_query_location", None) or getattr(
                    raw_cfg.build_environment, "location", None
                )
                bq_extractor = BigQueryMetadataExtractor(
                    module_id=module_id,
                    project_id=prod_proj,
                    dataset_id=next(iter(sorted(foundation_dataset_names)), "default"),
                    location=loc,
                )
                bq_client = bq_extractor.client
        except Exception as e:
            logger.debug("Could not initialize BigQuery client for dry-run: %s", e)

    def _dry_run_action(act: DataformTableAction) -> None:
        tbl_name = act.target.name or act.display_name
        p_meta = manager.get_table_metadata(module_id, tbl_name, category="products")
        if not p_meta and act.display_name:
            p_meta = manager.get_table_metadata(module_id, act.display_name, category="products")
        if not p_meta:
            return

        if _is_routine_ddl(p_meta.compiled_query) or _is_routine_ddl(act.query):
            return

        if p_meta.compiled_query and not bq_client and dry_run_failures is not None:
            dry_run_failures.append((module_id, tbl_name, "BigQuery client unavailable"))

        if bq_client and p_meta.compiled_query:
            self_key = (
                (p_meta.project_id or "").lower(),
                (p_meta.dataset_id or "").lower(),
                p_meta.table_name.lower(),
            )
            filtered_upstream = {
                k: v for k, v in upstream_foundation_queries.items() if k != self_key
            }
            inlined_query = build_inlined_product_query(
                p_meta.compiled_query,
                filtered_upstream,
                foundation_dataset_names,
            )
            dry_run_cols, dry_run_error = _dry_run_query_schema_with_error(bq_client, inlined_query)
            if dry_run_error and dry_run_failures is not None:
                dry_run_failures.append((module_id, tbl_name, dry_run_error))
            if dry_run_cols:
                annot = (
                    resolved_module.load_table_annotation(p_meta.table_name)
                    if resolved_module is not None
                    else None
                )
                desc_map = (
                    collect_annotation_field_descriptions(annot.fields)
                    if annot and annot.fields
                    else {}
                )
                for c in act.action_descriptor.columns:
                    if c.description and c.column_name.lower() not in desc_map:
                        desc_map[c.column_name.lower()] = c.description
                pk_set = set(p_meta.table_properties.primary_keys)
                uk_set = set(p_meta.table_properties.unique_keys)
                _apply_column_descriptions_and_keys(dry_run_cols, desc_map, pk_set, uk_set)
                p_meta.columns = dry_run_cols
                manager.save_table_metadata(p_meta)
                return

        # Fallback if dry-run not available: expand columns if empty
        if not p_meta.columns:
            for dep in p_meta.table_properties.dependencies:
                if dep.category not in ("foundations", "products") or not dep.module_id:
                    continue
                u_table = manager.get_table_metadata(
                    dep.module_id, dep.table_name.lower(), category=dep.category
                )
                if u_table:
                    p_meta.columns = [c.model_copy() for c in u_table.columns]
                    manager.save_table_metadata(p_meta)
                    break

    if len(actions) <= 1:
        for act in actions:
            _dry_run_action(act)
    else:
        with concurrent.futures.ThreadPoolExecutor(
            max_workers=min(16, max(2, len(actions)))
        ) as executor:
            list(executor.map(_dry_run_action, actions))


def _dump_mod_settings(raw_mod_settings: Any) -> dict[str, Any]:
    if not raw_mod_settings:
        return {}
    if hasattr(raw_mod_settings, "model_dump"):
        return dict(raw_mod_settings.model_dump(mode="json", exclude_none=True, by_alias=True))
    if isinstance(raw_mod_settings, Mapping):
        return dict(raw_mod_settings)
    return {}


def _build_foundation_target_info(
    f_mod: ResolvedFoundationModule,
    workspace: ResolvedWorkspace,
) -> dict[str, Any]:
    default_project = workspace.global_config.build_environment.build_project_id
    pub_ds = f_mod.source_dataset if f_mod.external else f_mod.target_dataset
    return {
        "category": "foundations",
        "module_id": f_mod.module_id,
        "module_path": f_mod.module_path,
        "definitions_dir": f_mod.definitions_dir,
        "resolved_module": f_mod,
        "data_source_id": f_mod.config.data_source_id,
        "module_settings": _dump_mod_settings(f_mod.module_settings),
        "raw_project_id": f_mod.source_dataset.project_id or default_project,
        "raw_dataset_id": f_mod.source_dataset.dataset_id,
        "target_project_id": (pub_ds.project_id if pub_ds else None) or default_project,
        "target_dataset_id": pub_ds.dataset_id if pub_ds else "",
    }


def _build_product_target_info(
    p_mod: ResolvedProductModule,
    workspace: ResolvedWorkspace,
) -> dict[str, Any]:
    default_project = workspace.global_config.build_environment.build_project_id
    return {
        "category": "products",
        "module_id": p_mod.module_id,
        "module_path": p_mod.module_path,
        "definitions_dir": p_mod.definitions_dir,
        "resolved_module": p_mod,
        "data_source_id": p_mod.config.data_source_id,
        "module_settings": _dump_mod_settings(p_mod.module_settings),
        "target_project_id": p_mod.target_dataset.project_id or default_project,
        "target_dataset_id": p_mod.target_dataset.dataset_id,
    }


def _collect_transitive_upstreams(
    root_prod: ResolvedProductModule,
) -> tuple[
    dict[str, set[str] | None],
    list[ResolvedFoundationModule],
    list[ResolvedProductModule],
]:
    """Collects transitive upstream catalogs, foundations, and products in topological order."""
    catalog_schemas: dict[str, set[str] | None] = {}
    foundations: list[ResolvedFoundationModule] = []
    seen_foundations: set[str] = set()
    products: list[ResolvedProductModule] = []
    seen_products: set[str] = set()
    visiting_products: set[str] = set()

    def _walk(prod: ResolvedProductModule) -> None:
        visiting_products.add(prod.module_id)
        for upstream in prod.resolved_dependencies.values():
            if isinstance(upstream, ResolvedCatalogBinding):
                cat_id = upstream.catalog.id
                schema_part = upstream.schema_name
                if not schema_part:
                    catalog_schemas[cat_id] = None
                elif cat_id not in catalog_schemas:
                    catalog_schemas[cat_id] = {schema_part}
                else:
                    existing = catalog_schemas[cat_id]
                    if existing is not None:
                        existing.add(schema_part)
            elif isinstance(upstream, ResolvedFoundationModule):
                if upstream.module_id not in seen_foundations:
                    seen_foundations.add(upstream.module_id)
                    foundations.append(upstream)
            elif isinstance(upstream, ResolvedProductModule):
                if (
                    upstream.module_id not in seen_products
                    and upstream.module_id not in visiting_products
                ):
                    _walk(upstream)
                    seen_products.add(upstream.module_id)
                    products.append(upstream)
        visiting_products.discard(prod.module_id)

    _walk(root_prod)
    return catalog_schemas, foundations, products


def extract_product_metadata(
    target_info: dict[str, Any],
    graph: DataformCompilationGraph,
    manager: MetadataManager,
    workspace: ResolvedWorkspace,
    table_filter: str | None = None,
    skip_upstream_extraction: bool = False,
    max_workers: int = 16,
    bq_client: Any = None,
    upstream_foundation_queries: dict[Any, str] | None = None,
    foundation_dataset_names: set[str] | None = None,
    dry_run_failures: list[tuple[str, str, str]] | None = None,
    ddic_report: SapDdicReport | None = None,
    use_ddic: bool = True,
) -> dict[str, int]:
    """Extracts product analytical models, column documentation, and upstream dependencies."""
    module_id = target_info["module_id"]
    resolved_module: ResolvedProductModule | None = target_info.get("resolved_module") or next(
        (p for p in workspace.all_products if p.module_id.lower() == module_id.lower()),
        None,
    )

    target_project = target_info.get("target_project_id", "")
    target_dataset = target_info.get("target_dataset_id", "")
    definitions_dir = (
        resolved_module.definitions_dir
        if resolved_module is not None
        else target_info.get("definitions_dir")
    )
    module_path_slug = target_info.get("module_path", "").replace(".", "/")
    actions = [
        a
        for a in graph.get_all_actions()
        if _matches_module_action(
            a,
            definitions_dir=definitions_dir,
            module_id=module_id,
            module_path_slug=module_path_slug,
            category_segment="products",
            target_project=target_project,
            target_dataset=target_dataset,
        )
    ]

    if table_filter:
        clean_tbl = table_filter.lower().strip()
        actions = [
            a
            for a in actions
            if a.display_name.lower() == clean_tbl or a.target.name.lower() == clean_tbl
        ]

    now_iso = datetime.datetime.now(datetime.UTC).isoformat()
    referenced_foundation_names: set[str] = set()

    for act in actions:
        tbl_name = act.display_name
        deps: list[DependencyReference] = []
        for dep in act.dependency_targets:
            if dep.name:
                dep_ref, dep_cat = _resolve_dependency_reference(
                    dep_target_name=dep.name,
                    dep_schema_name=dep.schema_name or "",
                    workspace=workspace,
                    dep_project_id=dep.database or "",
                )
                if dep_cat == "foundations":
                    referenced_foundation_names.add(dep.name.lower())
                deps.append(dep_ref)

        unique_keys = list(act.unique_key) if act.unique_key else []
        if not unique_keys and act.type.lower() == "operation" and act.query:
            merge_on_m = re.search(
                r"\bMERGE\s+(?:INTO\s+)?[`\w.\-%]+\s+(?:AS\s+)?T\s+USING\b.*?\bON\s+(.*?)\bWHEN\b",
                act.query,
                flags=re.IGNORECASE | re.DOTALL,
            )
            if merge_on_m:
                for key_col in re.findall(
                    r"\bT\.`([^`]+)`\s*=\s*S\.`\1`",
                    merge_on_m.group(1),
                    flags=re.IGNORECASE,
                ):
                    if key_col.lower() not in {k.lower() for k in unique_keys}:
                        unique_keys.append(key_col)
        uk_set = {k.lower() for k in unique_keys}

        cluster_cols: list[str] = []
        partition_col: str | None = None
        partition_type: str | None = None
        labels: dict[str, str] = {}
        if isinstance(act.bigquery, dict):
            if "clusterBy" in act.bigquery:
                cluster_cols = list(act.bigquery["clusterBy"] or [])
            if "labels" in act.bigquery and isinstance(act.bigquery["labels"], dict):
                labels = {str(k): str(v) for k, v in act.bigquery["labels"].items()}

        matched_item: ProductTableItem | None = None
        if resolved_module is not None:
            eff_settings = getattr(resolved_module, "effective_table_settings", None)
            items_iter = (
                [(str(k), v) for k, v in eff_settings.items() if getattr(v, "enabled", True)]
                if isinstance(eff_settings, Mapping) and eff_settings
                else list(
                    iter_enabled_product_table_items(
                        resolved_module.table_settings,
                        version=resolved_module.active_variant,
                    )
                )
            )
            tbl_lower = tbl_name.lower()
            for stem_key, item in items_iter:
                pub_name = str(getattr(item, "table_name", None) or stem_key)
                if tbl_lower in {stem_key.lower(), pub_name.lower()}:
                    matched_item = item
                    break

        if matched_item is not None:
            if not cluster_cols and matched_item.cluster_details:
                cluster_cols = list(matched_item.cluster_details.columns or [])
            if matched_item.partition_details:
                partition_col = matched_item.partition_details.column
                raw_ptype = (
                    matched_item.partition_details.data_type
                    or matched_item.partition_details.partition_type
                )
                partition_type = (
                    str(raw_ptype.value if hasattr(raw_ptype, "value") else raw_ptype)
                    if raw_ptype is not None
                    else None
                )
            if not labels:
                merged_labels: dict[str, str] = {}
                if isinstance(matched_item.bigquery, dict):
                    raw_bq_lbls = matched_item.bigquery.get("labels")
                    if isinstance(raw_bq_lbls, dict):
                        merged_labels.update({str(k): str(v) for k, v in raw_bq_lbls.items()})
                if matched_item.big_query_labels:
                    merged_labels.update(
                        {lbl.key: lbl.value for lbl in matched_item.big_query_labels}
                    )
                manifest = getattr(resolved_module, "manifest", None)
                raw_cat = (
                    manifest.category.value
                    if manifest is not None
                    and getattr(manifest, "category", None)
                    and hasattr(manifest.category, "value")
                    else None
                )
                mod_path = getattr(resolved_module, "module_path", "") or ""
                merged_labels.update(
                    labels_util.get_module_labels(
                        module_id=module_id,
                        namespaced_type=mod_path or None,
                        module_category=raw_cat if isinstance(raw_cat, str) else None,
                        module_type=mod_path.rsplit(".", 1)[-1] if mod_path else None,
                    )
                )
                if merged_labels:
                    labels = labels_util.sanitize_labels(merged_labels)

        annot = (
            resolved_module.load_table_annotation(tbl_name) if resolved_module is not None else None
        )
        annot_col_descs = (
            collect_annotation_field_descriptions(annot.fields) if annot and annot.fields else {}
        )

        if act.action_descriptor.columns:
            cols = _build_columns_from_action_descriptors(
                act.action_descriptor.columns, annot_col_descs, uk_set
            )
        elif annot and annot.fields:

            def _annot_to_columns(
                fields_list: list[FieldAnnotation],
                unique_key_set: set[str],
                is_top: bool = True,
            ) -> list[ColumnMetadata]:
                out_cols: list[ColumnMetadata] = []
                for f_item in fields_list:
                    sub_cols = (
                        _annot_to_columns(list(f_item.fields), unique_key_set, is_top=False)
                        if f_item.fields
                        else []
                    )
                    out_cols.append(
                        ColumnMetadata(
                            name=f_item.name,
                            data_type="RECORD" if sub_cols else "STRING",
                            description=f_item.description or None,
                            is_primary_key=False,
                            is_unique_key=bool(is_top and f_item.name.lower() in unique_key_set),
                            fields=sub_cols,
                        )
                    )
                return out_cols

            cols = _annot_to_columns(list(annot.fields), uk_set)
        else:
            cols = []

        if act.type.lower() == "operation" and (act.has_output or matched_item is not None):
            if matched_item is not None:
                mt_val = matched_item.materialization_type
                resolved_table_type = (
                    mt_val.value if isinstance(mt_val, MaterializationType) else str(mt_val)
                ).upper()
            else:
                resolved_table_type = "TABLE"
        else:
            resolved_table_type = act.type.upper() if act.type else "INCREMENTAL"

        target_ds_desc = (
            f"{target_project}.{target_dataset}"
            if target_project and target_dataset
            else target_dataset
        )
        canonical_table_desc = (
            (annot.description if annot and annot.description else None)
            or act.action_descriptor.description
            or None
        )
        meta = TableMetadata(
            category="products",
            entry_type="module_table",
            module_id=module_id,
            project_id=target_project or None,
            dataset_id=target_dataset or None,
            table_name=tbl_name,
            source_type="dataform_compiled_sql",
            labels=labels,
            last_synced_at=now_iso,
            sync_method="dataform_compile",
            origin=TableOrigin(
                category="products",
                module_path=target_info.get("module_path") or None,
                module_id=module_id,
                source_file=act.file_name,
                target_dataset=target_ds_desc,
                module_settings=target_info.get("module_settings", {}),
            ),
            compiled_query=format_sql(act.query),
            table_properties=TableProperties(
                table_type=resolved_table_type,
                primary_keys=[],
                unique_keys=unique_keys,
                partition_column=partition_col,
                partition_type=partition_type,
                cluster_columns=cluster_cols,
                description=canonical_table_desc,
                tags=act.tags,
                dependencies=deps,
            ),
            columns=cols,
        )
        manager.save_table_metadata(meta)
        logger.debug("Cached product mart %s.%s (%d cols)", module_id, tbl_name, len(cols))

    category_counts: dict[str, int] = {"products": len(actions)}

    if not skip_upstream_extraction and resolved_module is not None:
        cat_schemas, up_foundations, up_products = _collect_transitive_upstreams(resolved_module)
        for cat_id, schemas in cat_schemas.items():
            cat_target = {"category": "catalogs", "catalog_id": cat_id, "module_id": cat_id}
            c_saved = extract_catalog_metadata(
                target_info=cat_target,
                manager=manager,
                workspace=workspace,
                schema_filters=schemas,
                max_workers=max_workers,
            )
            if c_saved > 0:
                category_counts["catalogs"] = category_counts.get("catalogs", 0) + c_saved

        for f_mod in up_foundations:
            if f_mod.external:
                continue
            f_filter = (
                referenced_foundation_names
                if not up_products and referenced_foundation_names
                else None
            )
            f_counts = extract_foundation_metadata(
                target_info=_build_foundation_target_info(f_mod, workspace),
                graph=graph,
                manager=manager,
                workspace=workspace,
                table_filter=f_filter,
                max_workers=max_workers,
                ddic_report=ddic_report,
                use_ddic=use_ddic,
            )
            for k, v in f_counts.items():
                if v > 0:
                    category_counts[k] = category_counts.get(k, 0) + v

        for up_prod in up_products:
            up_queries = collect_foundation_queries(manager, include_products=True)
            up_counts = extract_product_metadata(
                target_info=_build_product_target_info(up_prod, workspace),
                graph=graph,
                manager=manager,
                workspace=workspace,
                skip_upstream_extraction=True,
                max_workers=max_workers,
                bq_client=bq_client,
                upstream_foundation_queries=up_queries,
                foundation_dataset_names=foundation_dataset_names,
                dry_run_failures=dry_run_failures,
                ddic_report=ddic_report,
                use_ddic=use_ddic,
            )
            for k, v in up_counts.items():
                if v > 0:
                    category_counts[k] = category_counts.get(k, 0) + v

    enrich_product_models_with_upstream_schemas(
        module_id=module_id,
        actions=actions,
        manager=manager,
        workspace=workspace,
        bq_client=bq_client,
        upstream_foundation_queries=upstream_foundation_queries,
        foundation_dataset_names=foundation_dataset_names,
        dry_run_failures=dry_run_failures,
        resolved_module=resolved_module,
    )

    return category_counts

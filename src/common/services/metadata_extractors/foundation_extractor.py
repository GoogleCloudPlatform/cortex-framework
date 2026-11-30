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

"""Metadata extraction and schema enrichment service for foundation data models."""

import concurrent.futures
import datetime
import logging
import re
from collections.abc import Mapping, Sequence
from typing import Any

from common.schemas.annotation_schema import FieldAnnotation
from common.schemas.metadata_schema import (
    ColumnMetadata,
    DependencyReference,
    TableMetadata,
    TableOrigin,
    TableProperties,
)
from common.schemas.workspace_schema import ResolvedFoundationModule, ResolvedWorkspace
from common.services.dataform_compiler import DataformCompilationGraph, DataformTableAction
from common.services.metadata_extractors.bigquery_extractor import BigQueryMetadataExtractor
from common.services.metadata_extractors.sap_ddic_extractor import (
    DdicFetchResult,
    SapDdicReport,
    apply_ddic_to_metadata,
    resolve_sap_ddic_context,
)
from common.services.metadata_manager import MetadataManager
from common.services.sql_rewriter import (
    extract_executable_query,
    format_sql,
    strip_sql_comments,
)

logger = logging.getLogger(__name__)


def _normalize_rel_path(path_str: str) -> str:
    """Normalizes a relative file path for deterministic prefix matching."""
    return path_str.strip().replace("\\", "/").lstrip("./")


def collect_annotation_field_descriptions(
    fields: Sequence[FieldAnnotation],
    prefix: str = "",
) -> dict[str, str]:
    """Flattens recursive ``FieldAnnotation`` trees into a lowercase dotted-path description map."""
    out: dict[str, str] = {}
    for field in fields:
        full_name = f"{prefix}.{field.name}" if prefix else field.name
        key = full_name.lower()
        if field.description and key not in out:
            out[key] = field.description
        if field.fields:
            out.update(collect_annotation_field_descriptions(field.fields, prefix=full_name))
    return out


def _matches_module_action(
    action: DataformTableAction,
    *,
    definitions_dir: str | None,
    module_id: str,
    module_path_slug: str,
    category_segment: str,
    target_project: str,
    target_dataset: str,
) -> bool:
    """Matches a compiled Dataform action to a module via definitions_dir prefix + target coords."""
    a_file = _normalize_rel_path(action.file_name).lower()
    if definitions_dir:
        norm_prefix = _normalize_rel_path(definitions_dir).lower().rstrip("/")
        path_ok = a_file == norm_prefix or a_file.startswith(f"{norm_prefix}/")
    elif module_id:
        mid = module_id.lower()
        path_ok = (
            f"/{mid}/" in a_file
            or f"{category_segment}/{mid}" in a_file
            or bool(module_path_slug and module_path_slug.lower() in a_file)
            or (not module_path_slug and category_segment in a_file)
        )
    else:
        path_ok = True

    if not path_ok:
        return False

    if (
        target_dataset
        and action.target.schema_name
        and action.target.schema_name.lower() != target_dataset.lower()
    ):
        return False
    return not (
        target_project
        and action.target.database
        and action.target.database.lower() != target_project.lower()
    )


def _enrich_from_resolved_foundation(
    meta: TableMetadata,
    resolved_module: ResolvedFoundationModule,
) -> None:
    """Enriches ``TableMetadata`` from typed ``ResolvedFoundationModule.table_settings``."""
    tbl_lower = meta.table_name.lower()
    for item in resolved_module.table_settings.get_table_items(
        version=resolved_module.active_variant
    ):
        if tbl_lower not in item.match_names:
            continue
        if item.cluster_details and item.cluster_details.columns:
            meta.table_properties.cluster_columns = list(item.cluster_details.columns)
        if item.partition_details:
            meta.table_properties.partition_column = item.partition_details.column
            # The column's stated type says more than the 'time' strategy it implies.
            ptype = item.partition_details.data_type or item.partition_details.partition_type
            meta.table_properties.partition_type = str(
                ptype.value if hasattr(ptype, "value") else ptype
            )
        for lbl in item.labels:
            meta.labels[lbl.key] = lbl.value
        break

    for domain, vals in resolved_module.domain_variants.items():
        if len(vals) == 1:
            version_key = f"{domain}_version"
            if version_key not in meta.labels:
                meta.labels[version_key] = next(iter(vals))


def _extract_metadata_from_compiled_query(
    query: str | None,
) -> tuple[str | None, dict[str, str], list[str], list[str]]:
    """Extracts table/column descriptions, unique keys, and projected columns from compiled SQL.

    Handles both declarative BigQuery models and procedural multi-statement operations scripts:
      - Table descriptions: Extracted from ALTER TABLE SET OPTIONS(description=...)
      - Column descriptions: Extracted from ALTER COLUMN col SET OPTIONS(description=...)
      - Deduplication partition keys: Extracted from PARTITION BY or AST window specifications
      - Column projections: Extracted from AST Select expressions via extract_executable_query

    Args:
        query: Raw compiled SQL query or multi-statement action script.

    Returns:
        Tuple of (table_description, dict_of_column_descriptions, list_of_keys, projected_columns).
    """
    if not query:
        return None, {}, [], []

    clean_query = strip_sql_comments(query)

    table_desc = None
    table_m = re.search(
        r'ALTER TABLE\s+`?[^`\n]+`?\s+SET\s+OPTIONS\s*\(\s*description=(?:"""|\'|")'
        r'(.*?)(?:"""|\'|")\s*\)',
        clean_query,
        re.DOTALL | re.IGNORECASE,
    )
    if table_m:
        table_desc = table_m.group(1).strip()

    col_descs: dict[str, str] = {}
    for col_m in re.finditer(
        r'ALTER COLUMN\s+`?([^` \n]+)`?\s+SET\s+OPTIONS\s*\(\s*description=(?:"""|\'|")'
        r'(.*?)(?:"""|\'|")\s*\)',
        clean_query,
        re.DOTALL | re.IGNORECASE,
    ):
        col_name = col_m.group(1).lower()
        col_desc = col_m.group(2).strip()
        if col_desc:
            col_descs[col_name] = col_desc

    keys: list[str] = []
    # 1. Prefer explicit MERGE ... ON T.`key` = S.`key` predicates (SAP/SFDC CDC and
    #    governed incremental operation scripts).
    merge_on_m = re.search(
        r"\bMERGE\s+(?:INTO\s+)?[`\w.\-%]+\s+(?:AS\s+)?T\s+USING\b.*?\bON\s+(.*?)\bWHEN\b",
        clean_query,
        re.IGNORECASE | re.DOTALL,
    )
    if merge_on_m:
        for key_token in re.findall(
            r"\bT\.`([^`]+)`\s*=\s*S\.`\1`",
            merge_on_m.group(1),
            flags=re.IGNORECASE,
        ):
            if key_token.lower() not in [k.lower() for k in keys]:
                keys.append(key_token)

    # 2. Fall back to window deduplication keys: OVER (PARTITION BY `key1`, `key2` ...)
    if not keys:
        part_m = re.search(
            r"\bOVER\s*\(\s*PARTITION BY\s+([^\n\r;]+?)(?:\s+ORDER BY|\s*\))",
            clean_query,
            re.IGNORECASE | re.DOTALL,
        )
        if part_m:
            raw_keys_str = part_m.group(1)
            for key_token in re.findall(r"`([^`]+)`", raw_keys_str):
                if key_token.lower() not in [k.lower() for k in keys]:
                    keys.append(key_token)

    projected_cols: list[str] = []
    try:
        import sqlglot
        from sqlglot import exp

        exec_query = extract_executable_query(clean_query)
        if exec_query:
            parsed_stmt = sqlglot.parse_one(exec_query, read="bigquery")
            if parsed_stmt and hasattr(parsed_stmt, "expressions"):
                for sel_expr in parsed_stmt.expressions:
                    alias = getattr(sel_expr, "alias_or_name", None)
                    if (
                        alias
                        and alias != "*"
                        and alias.lower() not in [c.lower() for c in projected_cols]
                    ):
                        projected_cols.append(alias)

                # Discover deduplication partition keys via AST if not matched by regex
                if not keys:
                    for win in parsed_stmt.find_all(exp.Window):
                        spec = win.args.get("spec")
                        if spec and hasattr(spec, "args"):
                            for part in spec.args.get("partition_by", []):
                                k_name = getattr(part, "name", None)
                                if k_name and k_name.lower() not in [k.lower() for k in keys]:
                                    keys.append(k_name)
    except Exception as e:
        logger.debug("sqlglot projection extraction skipped: %s", e)

    # Fallback to regex if AST parser encountered non-standard DDL commands
    if not projected_cols:
        create_as_m = re.search(
            r"\bAS\s+SELECT\s+(.*?)\s+FROM\s+",
            clean_query,
            re.IGNORECASE | re.DOTALL,
        )
        if not create_as_m:
            create_as_m = re.search(
                r"\bSELECT\s+(.*?)\s+FROM\s+",
                clean_query,
                re.IGNORECASE | re.DOTALL,
            )
        if create_as_m:
            raw_cols_str = create_as_m.group(1).strip()
            if raw_cols_str != "*":
                pattern = re.compile(
                    r"(?:AS\s+`?([a-zA-Z0-9_]+)`?|`([a-zA-Z0-9_]+)`)\s*(?:,|$)", re.IGNORECASE
                )
                for m in pattern.finditer(raw_cols_str):
                    c = m.group(1) or m.group(2)
                    if c and c.lower() not in [p.lower() for p in projected_cols]:
                        projected_cols.append(c)

    return table_desc, col_descs, keys, projected_cols


def enrich_foundation_with_raw_schema(
    f_meta: TableMetadata,
    raw_meta: TableMetadata,
    annotation_col_descriptions: Mapping[str, str] | None = None,
) -> None:
    """Enriches a foundation model with physical column data types from raw schema."""
    if not f_meta or not raw_meta:
        return

    sql_desc, sql_col_descs, sql_keys, proj_cols = _extract_metadata_from_compiled_query(
        f_meta.compiled_query
    )

    if sql_desc and not f_meta.table_properties.description:
        f_meta.table_properties.description = sql_desc

    foundation_descs: dict[str, str] = {}
    if annotation_col_descriptions:
        for col_k, col_v in annotation_col_descriptions.items():
            if col_v:
                foundation_descs[col_k.lower()] = col_v
    for col in f_meta.columns:
        if col.description and col.name.lower() not in foundation_descs:
            foundation_descs[col.name.lower()] = col.description
    for col_k, col_v in sql_col_descs.items():
        if col_k not in foundation_descs:
            foundation_descs[col_k] = col_v

    raw_keys = raw_meta.table_properties.primary_keys or raw_meta.table_properties.unique_keys
    if raw_meta.table_properties.primary_keys:
        f_meta.table_properties.primary_keys = list(raw_meta.table_properties.primary_keys)
    final_keys = list(dict.fromkeys(f_meta.table_properties.unique_keys or sql_keys or raw_keys))
    if final_keys:
        f_meta.table_properties.unique_keys = final_keys

    pk_set = {k.lower() for k in (raw_meta.table_properties.primary_keys or final_keys)}
    uk_set = {k.lower() for k in final_keys}
    raw_cols_by_name = {c.name.lower(): c for c in raw_meta.columns}

    if not f_meta.columns or all(c.data_type == "STRING" for c in f_meta.columns):
        merged_cols: list[ColumnMetadata] = []
        if proj_cols:
            for proj_col in proj_cols:
                raw_match = raw_cols_by_name.get(proj_col.lower())
                if raw_match:
                    enriched = raw_match.model_copy()
                    enriched.is_primary_key = raw_match.name.lower() in pk_set
                    enriched.is_unique_key = raw_match.name.lower() in uk_set
                    enriched.description = (
                        foundation_descs.get(raw_match.name.lower()) or raw_match.description
                    )
                    merged_cols.append(enriched)
                else:
                    merged_cols.append(
                        ColumnMetadata(
                            name=proj_col,
                            data_type="STRING",
                            description=foundation_descs.get(proj_col.lower()),
                            is_primary_key=proj_col.lower() in pk_set,
                            is_unique_key=proj_col.lower() in uk_set,
                        )
                    )
        else:
            for raw_col in raw_meta.columns:
                enriched = raw_col.model_copy()
                enriched.is_primary_key = raw_col.name.lower() in pk_set
                enriched.is_unique_key = raw_col.name.lower() in uk_set
                enriched.description = (
                    foundation_descs.get(raw_col.name.lower()) or raw_col.description
                )
                merged_cols.append(enriched)
        f_meta.columns = merged_cols
        return

    merged_cols = []
    for f_col in f_meta.columns:
        matched_raw = raw_cols_by_name.get(f_col.name.lower())
        if matched_raw:
            enriched = matched_raw.model_copy()
            enriched.is_primary_key = f_col.name.lower() in pk_set
            enriched.is_unique_key = f_col.name.lower() in uk_set
            enriched.description = (
                foundation_descs.get(f_col.name.lower())
                or f_col.description
                or matched_raw.description
            )
            merged_cols.append(enriched)
        else:
            merged_cols.append(f_col)

    f_meta.columns = merged_cols


def extract_foundation_metadata(
    target_info: dict[str, Any],
    graph: DataformCompilationGraph,
    manager: MetadataManager,
    workspace: ResolvedWorkspace,
    table_filter: str | set[str] | None = None,
    max_workers: int = 16,
    ddic_report: SapDdicReport | None = None,
    use_ddic: bool = True,
) -> dict[str, int]:
    """Extracts foundation compiled models and discovers referenced raw source tables.

    Raw tables of an SAP foundation are enriched with SAP DDIC metadata (keys, field texts,
    ``sap`` blocks) read from the same raw dataset, unless ``use_ddic`` is False. DDIC problems
    are collected in ``ddic_report``.
    """
    module_id = target_info["module_id"]
    resolved_module: ResolvedFoundationModule | None = target_info.get("resolved_module") or next(
        (f for f in workspace.all_foundations if f.module_id.lower() == module_id.lower()),
        None,
    )
    data_source_id = target_info.get("data_source_id", "")
    raw_project = target_info.get("raw_project_id", "")
    raw_dataset = target_info.get("raw_dataset_id", "")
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
            category_segment="foundations",
            target_project=target_project,
            target_dataset=target_dataset,
        )
    ]

    if table_filter:
        filter_set = (
            {table_filter.lower().strip()}
            if isinstance(table_filter, str)
            else {t.lower().strip() for t in table_filter if t}
        )
        actions = [
            a
            for a in actions
            if a.display_name.lower() in filter_set or a.target.name.lower() in filter_set
        ]

    now_iso = datetime.datetime.now(datetime.UTC).isoformat()

    referenced_raw_names: set[str] = set()
    raw_to_foundation_names: dict[str, list[str]] = {}
    annot_col_descs_by_table: dict[str, dict[str, str]] = {}

    for act in actions:
        tbl_name = act.display_name
        raw_to_foundation_names.setdefault(tbl_name.lower(), []).append(tbl_name)
        deps: list[DependencyReference] = []
        for dep in act.dependency_targets:
            if dep.name:
                deps.append(
                    DependencyReference(
                        category="raw",
                        data_source_id=data_source_id,
                        table_name=dep.name.lower(),
                    )
                )
                referenced_raw_names.add(dep.name.lower())
                raw_to_foundation_names.setdefault(dep.name.lower(), []).append(tbl_name)

        if not deps and data_source_id:
            referenced_raw_names.add(tbl_name.lower())
            deps.append(
                DependencyReference(
                    category="raw",
                    data_source_id=data_source_id,
                    table_name=tbl_name.lower(),
                )
            )

        annot = (
            resolved_module.load_table_annotation(tbl_name) if resolved_module is not None else None
        )
        annot_col_descs = (
            collect_annotation_field_descriptions(annot.fields) if annot and annot.fields else {}
        )
        annot_col_descs_by_table[tbl_name.lower()] = annot_col_descs

        # Extract table/column descriptions and keys from raw compiled action query
        sql_desc, sql_col_descs, sql_keys, _ = _extract_metadata_from_compiled_query(act.query)

        cols = [
            ColumnMetadata(
                name=c.column_name,
                data_type="STRING",
                description=(
                    annot_col_descs.get(c.column_name.lower())
                    or c.description
                    or sql_col_descs.get(c.column_name.lower())
                    or None
                ),
            )
            for c in act.action_descriptor.columns
        ]
        # Preserve calculated columns or custom columns defined via ALTER COLUMN in the SQL script
        for col_name, col_desc in sql_col_descs.items():
            if not any(c.name.lower() == col_name for c in cols):
                cols.append(
                    ColumnMetadata(
                        name=col_name,
                        data_type="STRING",
                        description=annot_col_descs.get(col_name) or col_desc,
                    )
                )

        target_ds_desc = (
            f"{target_project}.{target_dataset}"
            if target_project and target_dataset
            else target_dataset
        )
        canonical_table_desc = (
            (annot.description if annot and annot.description else None)
            or act.action_descriptor.description
            or sql_desc
            or None
        )
        meta = TableMetadata(
            category="foundations",
            entry_type="module_table",
            module_id=module_id,
            project_id=target_project or None,
            dataset_id=target_dataset or None,
            table_name=tbl_name,
            source_type="dataform_compiled_sql",
            last_synced_at=now_iso,
            sync_method="dataform_compile",
            origin=TableOrigin(
                category="foundations",
                module_path=target_info.get("module_path") or None,
                module_id=module_id,
                source_file=act.file_name,
                target_dataset=target_ds_desc,
                module_settings=target_info.get("module_settings", {}),
            ),
            compiled_query=format_sql(act.query),
            table_properties=TableProperties(
                table_type=act.type.upper() if act.type else "TABLE",
                description=canonical_table_desc,
                tags=act.tags,
                dependencies=deps,
                unique_keys=list(act.unique_key) if act.unique_key else sql_keys,
            ),
            columns=cols,
        )

        if isinstance(act.bigquery, dict):
            if "clusterBy" in act.bigquery and act.bigquery["clusterBy"]:
                meta.table_properties.cluster_columns = list(act.bigquery["clusterBy"])
            if "labels" in act.bigquery and isinstance(act.bigquery["labels"], dict):
                for k, v in act.bigquery["labels"].items():
                    meta.labels[str(k)] = str(v)

        if resolved_module is not None:
            _enrich_from_resolved_foundation(meta, resolved_module)

        if not meta.columns and deps:
            primary_dep = deps[0]
            cached_raw = manager.get_table_metadata(
                primary_dep.data_source_id or "", primary_dep.table_name, category="raw"
            )
            if cached_raw:
                enrich_foundation_with_raw_schema(
                    meta,
                    cached_raw,
                    annotation_col_descriptions=annot_col_descs,
                )

        manager.save_table_metadata(meta)
        logger.debug(
            "Cached foundation model %s.%s (%d cols)", module_id, tbl_name, len(meta.columns)
        )

    # 2. Extract Determined Raw Source Tables from BigQuery concurrently
    if raw_project and raw_dataset and referenced_raw_names:
        raw_list = sorted(referenced_raw_names)
        logger.info(
            "Querying BigQuery (%s.%s) for %d raw table(s)...",
            raw_project,
            raw_dataset,
            len(raw_list),
        )
        raw_extractor = BigQueryMetadataExtractor(
            module_id=data_source_id or module_id,
            project_id=raw_project,
            dataset_id=raw_dataset,
        )

        ddic_ctx = resolve_sap_ddic_context(workspace, data_source_id) if use_ddic else None
        ddic_result: DdicFetchResult | None = None
        if ddic_ctx is not None:
            ddic_extractor = ddic_ctx.extractor()
            try:
                ddic_result = ddic_extractor.fetch(ddic_ctx.sap_name(t) for t in raw_list)
                if ddic_report is not None:
                    ddic_report.record(ddic_result, ddic_extractor.location_label)
            except Exception as e:
                logger.warning("SAP DDIC lookup failed in %s: %s", ddic_extractor.location_label, e)

        def _fetch_single_raw(raw_tbl: str) -> tuple[str, int]:
            raw_meta = raw_extractor.extract_table(raw_tbl)
            raw_meta.category = "raw"
            raw_meta.entry_type = "raw_table"
            raw_meta.data_source_id = data_source_id or module_id
            raw_meta.origin = TableOrigin(
                category="raw",
                entry_type="raw_table",
                data_source_id=data_source_id or module_id,
                project_id=raw_project,
                dataset_id=raw_dataset,
            )
            if ddic_ctx is not None and ddic_result is not None:
                ddic = ddic_result.tables.get(ddic_ctx.sap_name(raw_tbl))
                if ddic is not None:
                    apply_ddic_to_metadata(
                        raw_meta,
                        ddic,
                        ddic_result.missing_ddic_tables,
                        synced_at=ddic_result.synced_at,
                    )
                    if ddic_report is not None:
                        ddic_report.enriched += 1
            manager.save_table_metadata(raw_meta)

            matching_f_names = raw_to_foundation_names.get(raw_tbl.lower(), [raw_tbl])
            for f_name in matching_f_names:
                f_meta = manager.get_table_metadata(module_id, f_name, category="foundations")
                if f_meta:
                    enrich_foundation_with_raw_schema(
                        f_meta,
                        raw_meta,
                        annotation_col_descriptions=annot_col_descs_by_table.get(f_name.lower()),
                    )
                    manager.save_table_metadata(f_meta)

            return (raw_tbl, len(raw_meta.columns))

        saved_raw_count = 0
        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
            futures = [executor.submit(_fetch_single_raw, tbl) for tbl in raw_list]
            for fut in concurrent.futures.as_completed(futures):
                try:
                    tbl_name, cols_cnt = fut.result()
                    saved_raw_count += 1
                    logger.debug(
                        "Cached raw table %s.%s (%d cols)", data_source_id, tbl_name, cols_cnt
                    )
                except Exception as e:
                    logger.warning("Could not extract physical schema for raw table: %s", e)

        return {"foundations": len(actions), "raw": saved_raw_count}

    return {"foundations": len(actions)}

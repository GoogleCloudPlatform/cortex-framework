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

"""Service for extracting, analyzing, and formatting table and column data lineage."""

from __future__ import annotations

import dataclasses
import logging
from typing import Any

from sqlglot import exp
from sqlglot.lineage import lineage

from common.schemas.metadata_schema import TableMetadata
from common.services.metadata_manager import (
    FoundationQueryKey,
    MetadataManager,
    collect_foundation_queries,
)
from common.services.sql_rewriter import build_inlined_product_query

logger = logging.getLogger(__name__)

# Category used when a source table cannot be attributed to a configured module.
UNKNOWN_CATEGORY = "unknown"

# Nested mapping consumed by sqlglot: {project: {dataset: {table: {column: type}}}}.
LineageSchema = dict[str, dict[str, dict[str, dict[str, str]]]]


@dataclasses.dataclass
class ColumnLineageSource:
    """Represents a source column contributing to a derived column."""

    category: str
    module_id: str
    table_name: str
    column_name: str
    data_type: str | None = None
    expression: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "category": self.category,
            "moduleId": self.module_id,
            "tableName": self.table_name,
            "columnName": self.column_name,
            "dataType": self.data_type,
            "expression": self.expression,
        }


@dataclasses.dataclass
class ColumnLineageResult:
    """Represents full column-level lineage including AST transformation expressions."""

    target_category: str
    target_module_id: str
    target_table_name: str
    target_column_name: str
    target_data_type: str | None
    expression: str | None
    direct_sources: list[ColumnLineageSource]
    root_sources: list[ColumnLineageSource]
    transformation_type: str = "DIRECT"
    transformation_badge: str = "➡️"
    transformation_label: str = "Direct Passthrough"
    # Column lineage of each traceable direct source (foundation/product hops), so the full
    # chain product -> foundation -> raw can be rendered hop by hop.
    upstream: list[ColumnLineageResult] = dataclasses.field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "target": {
                "category": self.target_category,
                "moduleId": self.target_module_id,
                "tableName": self.target_table_name,
                "columnName": self.target_column_name,
                "dataType": self.target_data_type,
            },
            "expression": self.expression,
            "transformation": {
                "type": self.transformation_type,
                "badge": self.transformation_badge,
                "label": self.transformation_label,
            },
            "directSources": [s.to_dict() for s in self.direct_sources],
            "rootSources": [s.to_dict() for s in self.root_sources],
            "upstream": [u.to_dict() for u in self.upstream],
        }


@dataclasses.dataclass
class TableLineageNode:
    """Represents a node in the table dependency graph."""

    category: str
    module_id: str
    table_name: str
    table_type: str | None = None
    target_dataset: str | None = None
    storage_info: str | None = None
    upstream: list[TableLineageNode] = dataclasses.field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "category": self.category,
            "moduleId": self.module_id,
            "tableName": self.table_name,
            "tableType": self.table_type,
            "targetDataset": self.target_dataset,
            "storageInfo": self.storage_info,
            "upstream": [u.to_dict() for u in self.upstream],
        }


@dataclasses.dataclass
class TableLineageResult:
    """Represents full table-level lineage (upstream DAG and downstream consumers)."""

    target: TableLineageNode
    downstream_consumers: list[dict[str, str]]

    def to_dict(self) -> dict[str, Any]:
        return {
            "target": self.target.to_dict(),
            "downstreamConsumers": self.downstream_consumers,
        }


class LineageService:
    """Analyzes and resolves table and column data lineage across cached metadata."""

    def __init__(self, manager: MetadataManager):
        self.manager = manager
        self._foundation_queries_cache: dict[FoundationQueryKey, str] | None = None
        self._schema_cache: LineageSchema | None = None

    def _get_all_foundation_queries(self) -> dict[FoundationQueryKey, str]:
        """Loads and caches all compiled foundation and product queries keyed by 3-tuple."""
        if self._foundation_queries_cache is None:
            self._foundation_queries_cache = collect_foundation_queries(
                self.manager,
                include_products=True,
            )
        return self._foundation_queries_cache

    def _get_lineage_schema(self) -> LineageSchema:
        """Builds a sqlglot schema from every cached table (raw, foundations, products, catalogs).

        Column lineage must be resolved against the cached table schemas: compiled Cortex SQL
        uses ``SELECT *`` (e.g. the foundation CDC queries), which sqlglot can only expand when
        it knows each table's columns. Tables without a resolved project/dataset are skipped.
        """
        if self._schema_cache is not None:
            return self._schema_cache
        schema: LineageSchema = {}
        type_ok: dict[str, bool] = {}
        for entry in self.manager.list_cached_tables():
            meta = self.manager.get_table_metadata(
                entry["identifier"], entry["table_name"], category=entry["category"]
            )
            if not meta or not meta.project_id or not meta.dataset_id or not meta.columns:
                continue
            columns: dict[str, str] = {}
            for col in meta.columns:
                if not col.name or "." in col.name:
                    continue  # nested STRUCT sub-fields are not top-level columns
                data_type = col.data_type or "STRING"
                if data_type not in type_ok:
                    try:
                        exp.DataType.build(data_type, dialect="bigquery")
                        type_ok[data_type] = True
                    except Exception:
                        type_ok[data_type] = False
                columns[col.name] = data_type if type_ok[data_type] else "STRING"
            schema.setdefault(meta.project_id, {}).setdefault(meta.dataset_id, {})[
                meta.table_name
            ] = columns
        self._schema_cache = schema
        return schema

    def _column_lineage(self, column: str, sql: str) -> Any:
        """Runs sqlglot lineage with the cached schema, falling back to schema-less parsing."""
        schema = self._get_lineage_schema()
        if schema:
            try:
                return lineage(column, sql, schema=schema, dialect="bigquery")
            except Exception as e:
                logger.debug("Schema-aware lineage failed, retrying without schema: %s", e)
        return lineage(column, sql, dialect="bigquery")

    def _upstream_foundation_deps(
        self,
        target_meta: TableMetadata,
        _visited: set[tuple[str, str, str]] | None = None,
    ) -> list[Any]:
        """Returns transitive upstream raw/catalog dependencies across foundation and product hops.

        These carry the raw ``data_source_id`` of each foundation, so root columns found after
        transitive inlining map to the right raw source instead of a guessed default.
        """
        visited = _visited if _visited is not None else set()
        deps: list[Any] = []
        for dep in target_meta.table_properties.dependencies:
            if dep.category not in ("foundations", "products"):
                continue
            key = (dep.category, (dep.module_id or "").lower(), dep.table_name.lower())
            if key in visited:
                continue
            visited.add(key)
            up_meta = self.manager.get_table_metadata(
                dep.module_id or "", dep.table_name, category=dep.category
            )
            if up_meta:
                if dep.category == "products":
                    deps.extend(self._upstream_foundation_deps(up_meta, visited))
                deps.extend(up_meta.table_properties.dependencies)
        return deps

    @staticmethod
    def _resolve_source(table: str, deps: list[Any]) -> tuple[str, str]:
        """Maps a source table token to ``(category, module_or_source_id)`` via dependencies.

        Returns ``("unknown", "")`` when no declared dependency matches; module ids are never
        guessed.
        """
        tbl = table.lower()
        for dep in deps:
            if dep.table_name.lower() == tbl:
                return dep.category, dep.module_id or dep.data_source_id or ""
        logger.debug("Could not attribute source table '%s' to a configured module.", table)
        return UNKNOWN_CATEGORY, ""

    def get_table_lineage(
        self,
        module_id: str,
        table_name: str,
        category: str | None = None,
    ) -> TableLineageResult | None:
        """Constructs the upstream table dependency tree and downstream consumers."""
        target_meta = self.manager.get_table_metadata(module_id, table_name, category=category)
        if not target_meta:
            return None

        # 1. Build Upstream Tree recursively
        def _build_node(meta: TableMetadata) -> TableLineageNode:
            storage = (
                meta.table_properties.external_table.table_format
                if meta.table_properties.external_table
                and meta.table_properties.external_table.table_format
                else (
                    "Delta Sharing"
                    if meta.table_properties.linked_dataset
                    and meta.table_properties.linked_dataset.catalog_id
                    else "BigQuery"
                )
            )
            ds = meta.dataset_id
            node = TableLineageNode(
                category=meta.category,
                module_id=meta.module_id or meta.data_source_id or "",
                table_name=meta.table_name,
                table_type=meta.table_properties.table_type,
                target_dataset=ds,
                storage_info=storage,
                upstream=[],
            )
            for dep in meta.table_properties.dependencies:
                dep_cat = dep.category
                dep_mod = dep.module_id or dep.data_source_id or ""
                dep_tbl = dep.table_name
                up_meta = self.manager.get_table_metadata(dep_mod, dep_tbl, category=dep_cat)
                if up_meta:
                    node.upstream.append(_build_node(up_meta))
                else:
                    node.upstream.append(
                        TableLineageNode(
                            category=dep_cat,
                            module_id=dep_mod,
                            table_name=dep_tbl,
                            table_type="UNKNOWN",
                        )
                    )
            return node

        root_node = _build_node(target_meta)

        # 2. Find Downstream Consumers across cached tables
        consumers: list[dict[str, str]] = []
        clean_tbl = target_meta.table_name.lower()
        clean_mod = (target_meta.module_id or target_meta.data_source_id or "").lower()

        all_tables = self.manager.list_cached_tables()
        for t in all_tables:
            # Skip self
            if (
                t["table_name"].lower() == clean_tbl
                and t["identifier"].lower() == clean_mod
                and t["category"] == target_meta.category
            ):
                continue
            meta = self.manager.get_table_metadata(
                t["identifier"], t["table_name"], category=t["category"]
            )
            if not meta:
                continue
            for dep in meta.table_properties.dependencies:
                dep_mod = (dep.module_id or dep.data_source_id or "").lower()
                if dep.table_name.lower() == clean_tbl and (not dep_mod or dep_mod == clean_mod):
                    consumers.append(
                        {
                            "category": meta.category,
                            "moduleId": meta.module_id or meta.data_source_id or "",
                            "tableName": meta.table_name,
                            "tableType": meta.table_properties.table_type or "TABLE",
                        }
                    )
                    break

        return TableLineageResult(target=root_node, downstream_consumers=consumers)

    def get_module_lineage(
        self,
        module_id: str,
        category: str | None = None,
    ) -> list[TableLineageResult]:
        """Constructs table lineage results for all tables belonging to a module."""
        cached_tables = self.manager.list_cached_tables(identifier=module_id, category=category)
        results: list[TableLineageResult] = []
        for t in cached_tables:
            res = self.get_table_lineage(
                module_id=t["identifier"],
                table_name=t["table_name"],
                category=t["category"],
            )
            if res:
                results.append(res)
        return results

    def get_column_lineage(
        self,
        module_id: str,
        table_name: str,
        column_name: str,
        category: str | None = None,
        _visited: frozenset[tuple[str, str, str, str]] = frozenset(),
    ) -> ColumnLineageResult | None:
        """Extracts field-level transformation expressions and root source columns.

        Direct sources that are themselves modelled tables (foundations, products) are traced
        recursively into ``upstream``, giving the full hop-by-hop chain down to raw.
        """
        target_meta = self.manager.get_table_metadata(module_id, table_name, category=category)
        if not target_meta:
            return None
        node_key = (
            target_meta.category,
            (target_meta.module_id or target_meta.data_source_id or "").lower(),
            target_meta.table_name.lower(),
            column_name.lower().strip(),
        )
        visited = _visited | {node_key}

        clean_col = column_name.lower().strip()
        target_col = target_meta.get_column(clean_col)
        target_data_type = target_col.data_type if target_col else None

        # If it is a raw or catalog table, it is a root origin
        if target_meta.category in ("raw", "catalogs") or not target_meta.compiled_query:
            return ColumnLineageResult(
                target_category=target_meta.category,
                target_module_id=target_meta.module_id or target_meta.data_source_id or "",
                target_table_name=target_meta.table_name,
                target_column_name=column_name,
                target_data_type=target_data_type,
                expression=None,
                direct_sources=[],
                root_sources=[
                    ColumnLineageSource(
                        category=target_meta.category,
                        module_id=target_meta.module_id or target_meta.data_source_id or "",
                        table_name=target_meta.table_name,
                        column_name=column_name,
                        data_type=target_data_type,
                    )
                ],
            )

        # 1. Prepare query for AST analysis
        query_to_parse = target_meta.compiled_query
        foundation_queries = self._get_all_foundation_queries()

        # If it's a product, inline upstream foundation/product queries for end-to-end lineage
        inlined_query = None
        if target_meta.category == "products":
            self_key: FoundationQueryKey = (
                (target_meta.project_id or "").lower(),
                (target_meta.dataset_id or "").lower(),
                target_meta.table_name.lower(),
            )
            upstream_queries = {k: v for k, v in foundation_queries.items() if k != self_key}
            inlined_query = build_inlined_product_query(query_to_parse, upstream_queries)

        expression_str: str | None = None
        direct_sources: list[ColumnLineageSource] = []
        root_sources: list[ColumnLineageSource] = []

        # 2. Run AST column lineage using sqlglot
        try:
            # 2a. Direct query lineage
            direct_node = self._column_lineage(clean_col, query_to_parse)
            if direct_node.expression:
                expression_str = str(direct_node.expression)

            seen_direct = set()
            for subnode in direct_node.walk():
                if subnode != direct_node and subnode.name:
                    src_tbl = subnode.source_name or ""
                    src_col = subnode.name
                    if "." in src_col:
                        parts = src_col.split(".", 1)
                        src_tbl = parts[0]
                        src_col = parts[1]
                    # Prefer the physical table over its SQL alias (e.g. "opp" -> "opportunity")
                    if isinstance(subnode.source, exp.Table) and subnode.source.name:
                        src_tbl = subnode.source.name
                    key = (src_tbl.lower(), src_col.lower())
                    if key not in seen_direct:
                        seen_direct.add(key)
                        # Resolve category & module of source table from declared deps
                        cat, mod = self._resolve_source(
                            src_tbl, target_meta.table_properties.dependencies
                        )
                        clean_tbl = src_tbl.replace('"', "").replace("`", "")
                        clean_src_col = src_col.replace('"', "").replace("`", "")
                        src_meta = (
                            self.manager.get_table_metadata(mod, clean_tbl, category=cat)
                            if cat != UNKNOWN_CATEGORY and mod
                            else None
                        )
                        src_column = src_meta.get_column(clean_src_col) if src_meta else None
                        direct_sources.append(
                            ColumnLineageSource(
                                category=cat,
                                module_id=mod,
                                table_name=clean_tbl,
                                column_name=clean_src_col,
                                data_type=src_column.data_type if src_column else None,
                                expression=str(subnode.expression) if subnode.expression else None,
                            )
                        )

            # 2b. End-to-end Root lineage (using inlined query if product)
            ast_to_walk = direct_node
            if inlined_query:
                try:
                    inlined_node = self._column_lineage(clean_col, inlined_query)
                    if inlined_node.expression:
                        expression_str = str(inlined_node.expression)
                    ast_to_walk = inlined_node
                except Exception as e:
                    logger.debug("Inlined lineage parse failed, using direct node: %s", e)

            # After inlining, leaf columns live inside the foundation CTEs, i.e. they are raw
            # tables. Check the foundations' own (raw) dependencies first, because raw and
            # foundation tables usually share a name (e.g. kna1 -> kna1).
            root_deps = list(target_meta.table_properties.dependencies)
            if inlined_query:
                root_deps = self._upstream_foundation_deps(target_meta) + root_deps

            seen_roots = set()
            for subnode in ast_to_walk.walk():
                # Leaf nodes that represent source tables/columns
                if not subnode.downstream and subnode.name and subnode != ast_to_walk:
                    name_token = subnode.name.replace('"', "").replace("`", "")
                    src_table_token = (subnode.source_name or "").replace('"', "").replace("`", "")
                    if "." in name_token:
                        t_part, c_part = name_token.rsplit(".", 1)
                        if not src_table_token:
                            src_table_token = t_part
                        name_token = c_part

                    # Prefer the physical table over its SQL alias (e.g. "k" -> "kna1")
                    if isinstance(subnode.source, exp.Table) and subnode.source.name:
                        src_table_token = subnode.source.name

                    if not src_table_token:
                        continue

                    # Clean table token (strip dataset/project qualifiers)
                    if "." in src_table_token:
                        src_table_token = src_table_token.split(".")[-1]

                    key = (src_table_token.lower(), name_token.lower())
                    if key not in seen_roots:
                        seen_roots.add(key)
                        cat, mod = self._resolve_source(src_table_token, root_deps)
                        # Look up physical data type from cache
                        source_meta = (
                            self.manager.get_table_metadata(mod, src_table_token, category=cat)
                            if cat != UNKNOWN_CATEGORY
                            else None
                        )
                        source_type = None
                        if source_meta:
                            scol = source_meta.get_column(name_token)
                            if scol:
                                source_type = scol.data_type

                        root_sources.append(
                            ColumnLineageSource(
                                category=cat,
                                module_id=mod,
                                table_name=src_table_token,
                                column_name=name_token,
                                data_type=source_type,
                                expression=str(subnode.expression) if subnode.expression else None,
                            )
                        )
        except Exception as e:
            logger.debug("SQLGlot column lineage resolution failed: %s", e)

        # Fallback if AST resolution produced no root sources
        if not root_sources and direct_sources:
            root_sources = list(direct_sources)

        ttype, tbadge, tlabel = self.classify_transformation(expression_str, root_sources)

        upstream: list[ColumnLineageResult] = []
        for src in direct_sources:
            if src.category not in ("foundations", "products") or not src.module_id:
                continue
            hop_key = (
                src.category,
                src.module_id.lower(),
                src.table_name.lower(),
                src.column_name.lower(),
            )
            if hop_key in visited or len(visited) > 25:
                continue
            hop = self.get_column_lineage(
                src.module_id,
                src.table_name,
                src.column_name,
                category=src.category,
                _visited=visited,
            )
            if hop is not None:
                src.data_type = src.data_type or hop.target_data_type
                upstream.append(hop)

        return ColumnLineageResult(
            target_category=target_meta.category,
            target_module_id=target_meta.module_id or target_meta.data_source_id or "",
            target_table_name=target_meta.table_name,
            target_column_name=column_name,
            target_data_type=target_data_type,
            expression=expression_str,
            direct_sources=direct_sources,
            root_sources=root_sources,
            transformation_type=ttype,
            transformation_badge=tbadge,
            transformation_label=tlabel,
            upstream=upstream,
        )

    @staticmethod
    def classify_transformation(
        expression: str | None,
        root_sources: list[ColumnLineageSource] | None = None,
    ) -> tuple[str, str, str]:
        """Classifies a SQL transformation into an operation category with icon and label."""
        if not expression:
            return ("DIRECT", "➡️", "Direct Passthrough")

        expr_clean = expression.strip()
        if " AS " in expr_clean:
            expr_clean = expr_clean.rsplit(" AS ", 1)[0].strip()
        elif " as " in expr_clean:
            expr_clean = expr_clean.rsplit(" as ", 1)[0].strip()

        expr_upper = expr_clean.upper()

        # 1. Currency / Unit Scaling (SAP specific and general scaling)
        if any(
            k in expr_upper
            for k in (
                "CURRFIX",
                "TCURX",
                "CURRENCY_DECIMAL",
                "EXCHANGE_RATE",
                "UKURS",
                "KURST",
                "CONV_FACTOR",
            )
        ):
            return ("CURRENCY_SCALING", "💱", "Currency Scaling")

        # 2. Hashing / Masking / Encryption (PII/Security)
        if any(
            k in expr_upper
            for k in (
                "FARM_FINGERPRINT(",
                "SHA256(",
                "SHA512(",
                "MD5(",
                "SHA1(",
                "TO_HEX(",
                "BASE64_ENCODE(",
            )
        ):
            return ("HASH_MASK", "🔒", "Hash / Masking")

        # 3. Window Functions
        if (
            " OVER (" in expr_upper
            or " OVER(" in expr_upper
            or any(
                k in expr_upper
                for k in ("ROW_NUMBER()", "DENSE_RANK()", "RANK()", "LAG(", "LEAD()")
            )
        ):
            return ("WINDOW_FUNCTION", "🪟", "Window Function")

        # 4. Aggregations
        if any(
            expr_upper.startswith(k) or f" {k}" in expr_upper or f"({k}" in expr_upper
            for k in ("SUM(", "AVG(", "COUNT(", "MIN(", "MAX(", "ARRAY_AGG(", "STRING_AGG(")
        ):
            return ("AGGREGATION", "📈", "Aggregation")

        # 5. Type Conversions
        if any(
            expr_upper.startswith(k) or f" {k}" in expr_upper
            for k in (
                "CAST(",
                "SAFE_CAST(",
                "PARSE_DATE(",
                "FORMAT_DATE(",
                "PARSE_TIMESTAMP(",
                "TIMESTAMP(",
                "DATE(",
            )
        ):
            return ("TYPE_CAST", "🔄", "Type Cast")

        # 6. Conditionals & Branching
        if any(
            k in expr_upper
            for k in ("CASE WHEN", "CASE\nWHEN", "IF(", "IFNULL(", "COALESCE(", "NULLIF(")
        ):
            return ("CONDITIONAL", "🔀", "Conditional Logic")

        # 7. String Manipulation
        if any(
            k in expr_upper
            for k in (
                "CONCAT(",
                "SUBSTR(",
                "SUBSTRING(",
                "TRIM(",
                "LTRIM(",
                "RTRIM(",
                "REPLACE(",
                "REGEXP_REPLACE(",
                "SPLIT(",
                "LOWER(",
                "UPPER(",
            )
        ):
            return ("STRING_MANIPULATION", "✂️", "String Function")

        # 8. Mathematical Calculation
        if any(char in expr_clean for char in "+*/-") or any(
            k in expr_upper for k in ("ROUND(", "POWER(", "SQRT(", "ABS(", "CEIL(", "FLOOR(")
        ):
            return ("CALCULATION", "➗", "Calculation")

        # 9. Multi-source / Fallback
        if root_sources and len(root_sources) > 1:
            return ("COMBINED", "⚙️", "Transformation")

        return ("DIRECT", "➡️", "Direct Passthrough")

    # -------------------------------------------------------------------------
    # Formatters
    # -------------------------------------------------------------------------

    @staticmethod
    def format_table_lineage_tree(result: TableLineageResult) -> str:
        """Renders table lineage as a visual ASCII/Unicode hierarchy tree."""
        lines: list[str] = []
        root = result.target

        cat_icons = {
            "products": "📊 [PRODUCT]",
            "foundations": "🔷 [FOUNDATION]",
            "catalogs": "🌐 [CATALOG]",
            "raw": "📦 [RAW]",
        }

        def _cat_icon(cat: str) -> str:
            return cat_icons.get(cat, f"[{cat.upper()}]")

        lines.append(f"### 🧬 Table Lineage: `{root.module_id}.{root.table_name}`\n")
        tgt_ds = root.target_dataset or "-"
        lines.append(
            f"**Target:** {_cat_icon(root.category)} `{root.module_id}.{root.table_name}` "
            f"(Dataset: `{tgt_ds}`)\n"
        )
        lines.append("```text")
        lines.append(f"{_cat_icon(root.category)} {root.module_id}.{root.table_name}")

        def _print_tree(node: TableLineageNode, prefix: str = "", is_last: bool = True):
            for i, child in enumerate(node.upstream):
                child_is_last = i == len(node.upstream) - 1
                branch = "└── " if child_is_last else "├── "
                next_prefix = prefix + ("    " if child_is_last else "│   ")
                ds_info = f" [{child.storage_info}]" if child.storage_info else ""
                icon = _cat_icon(child.category)
                lines.append(
                    f"{prefix}{branch}{icon} {child.module_id}.{child.table_name}{ds_info}"
                )
                _print_tree(child, next_prefix, child_is_last)

        _print_tree(root)
        lines.append("```")

        if result.downstream_consumers:
            lines.append("\n**📈 Downstream Consumers (Impact Analysis):**\n")
            lines.append("| Category | Module | Consumer Table | Type |")
            lines.append("|---|---|---|---|")
            for c in result.downstream_consumers:
                lines.append(
                    f"| `{c['category']}` | `{c['moduleId']}` | `{c['tableName']}` | "
                    f"`{c['tableType']}` |"
                )
        else:
            lines.append("\n*No downstream consumers discovered in workspace.*")

        return "\n".join(lines)

    @staticmethod
    def format_column_lineage_tree(result: ColumnLineageResult) -> str:
        """Renders column lineage as an annotated transformation tree."""
        lines: list[str] = [
            f"### 🧬 Column Lineage: `{result.target_module_id}.{result.target_table_name}."
            f"{result.target_column_name}`\n"
        ]
        target_type_str = f" (`{result.target_data_type}`)" if result.target_data_type else ""
        lines.append(
            f"**Target Field:** `{result.target_column_name}`{target_type_str} in "
            f"`{result.target_module_id}.{result.target_table_name}` ({result.target_category})"
        )

        if result.expression:
            if result.transformation_type != "DIRECT":
                lines.append(
                    f"\n**📐 Transformation:** {result.transformation_badge} "
                    f"**{result.transformation_label}**\n```sql\n{result.expression}\n```"
                )
            else:
                lines.append(
                    f"\n**📐 Transformation Expression:**\n```sql\n{result.expression}\n```"
                )

        lines.append("\n**🌱 Root Source Physical Fields:**\n")
        lines.append(
            "| Root Category | Source Module / Dataset | Source Table | "
            "Source Field | Physical Type |"
        )
        lines.append("|---|---|---|---|---|")
        for s in result.root_sources:
            dtype = s.data_type or "UNKNOWN"
            lines.append(
                f"| `{s.category}` | `{s.module_id}` | `{s.table_name}` | `{s.column_name}` | "
                f"`{dtype}` |"
            )

        if result.direct_sources and result.direct_sources != result.root_sources:
            lines.append("\n**🔗 Intermediate Model Inputs:**")
            for ds in result.direct_sources:
                lines.append(f"* `{ds.module_id}.{ds.table_name}.{ds.column_name}` ({ds.category})")

        return "\n".join(lines)

    MERMAID_CLASS_DEFS: list[str] = [
        "    classDef products fill:#E8F0FE,stroke:#1A73E8,stroke-width:2px,color:#174EA6;",
        "    classDef foundations fill:#E6F4EA,stroke:#137333,stroke-width:2px,color:#0D652D;",
        "    classDef raw fill:#FEF7E0,stroke:#B06000,stroke-width:2px,color:#8A4600;",
        "    classDef catalogs fill:#F3E8FD,stroke:#8430CE,stroke-width:2px,color:#5B1F9E;",
        (
            "    classDef transform fill:#FFF8E1,stroke:#F57F17,stroke-width:1.5px,"
            "stroke-dasharray: 4 4,color:#8A4600;"
        ),
    ]

    @classmethod
    def format_table_mermaid(cls, result: TableLineageResult) -> str:
        """Generates a Mermaid diagram for table lineage with category colors."""
        lines = ["```mermaid", "graph LR", *cls.MERMAID_CLASS_DEFS]
        seen_edges = set()

        def _walk_mermaid(node: TableLineageNode):
            node_id = f"{node.category}_{node.module_id}_{node.table_name}".replace(
                "-", "_"
            ).replace(".", "_")
            node_label = f'"{node.module_id}.{node.table_name}<br/>({node.category.capitalize()})"'
            lines.append(f"    {node_id}[{node_label}]:::{node.category}")

            for up in node.upstream:
                up_id = f"{up.category}_{up.module_id}_{up.table_name}".replace("-", "_").replace(
                    ".", "_"
                )
                up_label = f'"{up.module_id}.{up.table_name}<br/>({up.category.capitalize()})"'
                lines.append(f"    {up_id}[{up_label}]:::{up.category}")
                edge = (up_id, node_id)
                if edge not in seen_edges:
                    seen_edges.add(edge)
                    lines.append(f"    {up_id} --> {node_id}")
                _walk_mermaid(up)

        _walk_mermaid(result.target)

        # Add downstream consumers if present
        raw_tgt_id = (
            f"{result.target.category}_{result.target.module_id}_{result.target.table_name}"
        )
        target_id = raw_tgt_id.replace("-", "_").replace(".", "_")
        for c in result.downstream_consumers:
            c_id = f"{c['category']}_{c['moduleId']}_{c['tableName']}".replace("-", "_").replace(
                ".", "_"
            )
            c_label = f'"{c["moduleId"]}.{c["tableName"]}<br/>({c["category"].capitalize()})"'
            lines.append(f"    {c_id}[{c_label}]:::{c['category']}")
            lines.append(f"    {target_id} -.-> {c_id}")

        lines.append("```")
        return "\n".join(lines)

    @classmethod
    def format_multi_table_mermaid(cls, results: list[TableLineageResult]) -> str:
        """Generates a unified Mermaid flowchart combining multiple tables in a module."""
        lines = ["```mermaid", "graph LR", *cls.MERMAID_CLASS_DEFS]
        seen_nodes: set[str] = set()
        seen_edges: set[tuple[str, str]] = set()

        def _walk_mermaid(node: TableLineageNode):
            node_id = f"{node.category}_{node.module_id}_{node.table_name}".replace(
                "-", "_"
            ).replace(".", "_")
            if node_id not in seen_nodes:
                seen_nodes.add(node_id)
                node_label = (
                    f'"{node.module_id}.{node.table_name}<br/>({node.category.capitalize()})"'
                )
                lines.append(f"    {node_id}[{node_label}]:::{node.category}")

            for up in node.upstream:
                up_id = f"{up.category}_{up.module_id}_{up.table_name}".replace("-", "_").replace(
                    ".", "_"
                )
                if up_id not in seen_nodes:
                    seen_nodes.add(up_id)
                    up_label = f'"{up.module_id}.{up.table_name}<br/>({up.category.capitalize()})"'
                    lines.append(f"    {up_id}[{up_label}]:::{up.category}")
                edge = (up_id, node_id)
                if edge not in seen_edges:
                    seen_edges.add(edge)
                    lines.append(f"    {up_id} --> {node_id}")
                _walk_mermaid(up)

        for res in results:
            _walk_mermaid(res.target)
            target_id = (
                f"{res.target.category}_{res.target.module_id}_{res.target.table_name}".replace(
                    "-", "_"
                ).replace(".", "_")
            )
            for c in res.downstream_consumers:
                c_id = f"{c['category']}_{c['moduleId']}_{c['tableName']}".replace(
                    "-", "_"
                ).replace(".", "_")
                if c_id not in seen_nodes:
                    seen_nodes.add(c_id)
                    c_label = (
                        f'"{c["moduleId"]}.{c["tableName"]}<br/>({c["category"].capitalize()})"'
                    )
                    lines.append(f"    {c_id}[{c_label}]:::{c['category']}")
                edge = (target_id, c_id)
                if edge not in seen_edges:
                    seen_edges.add(edge)
                    lines.append(f"    {target_id} -.-> {c_id}")

        lines.append("```")
        return "\n".join(lines)

    @classmethod
    def format_multi_table_tree(cls, results: list[TableLineageResult]) -> str:
        """Renders multiple table lineage results sequentially as hierarchy trees."""
        parts = [cls.format_table_lineage_tree(res) for res in results]
        return "\n\n---\n\n".join(parts)

    @classmethod
    def format_column_mermaid(cls, result: ColumnLineageResult) -> str:
        """Generates a Mermaid diagram for column-level lineage."""
        return cls.format_multi_column_mermaid([result])

    @staticmethod
    def _clean_diagram_expression(expr: str | None, max_len: int = 65) -> str:
        """Formats and truncates a SQL expression for concise diagram display."""
        if not expr:
            return ""
        clean = expr.strip()
        if " AS " in clean:
            clean = clean.rsplit(" AS ", 1)[0].strip()
        elif " as " in clean:
            clean = clean.rsplit(" as ", 1)[0].strip()
        clean = clean.replace('"', "'").replace("\n", " ")
        if len(clean) > max_len:
            clean = clean[: max_len - 3] + "..."
        return clean

    @staticmethod
    def _column_node_id(category: str, module_id: str, table: str, column: str) -> str:
        raw = f"{category}_{module_id}_{table}_{column}"
        return "col_" + "".join(ch if ch.isalnum() or ch == "_" else "_" for ch in raw)

    @classmethod
    def format_multi_column_mermaid(cls, results: list[ColumnLineageResult]) -> str:
        """Generates a Mermaid flowchart of the full column chain (raw -> foundation -> product).

        Each hop is drawn from the hop's own direct sources, so intermediate foundation and
        product columns are shown; transformation nodes are added where a hop is not a plain
        passthrough.
        """
        lines = ["```mermaid", "graph LR", *cls.MERMAID_CLASS_DEFS]
        seen_nodes: set[str] = set()
        seen_edges: set[tuple[str, str]] = set()

        def add_node(node_id: str, label: str, css: str) -> None:
            if node_id not in seen_nodes:
                seen_nodes.add(node_id)
                lines.append(f'    {node_id}["{label}"]:::{css}')

        def add_edge(src: str, dst: str) -> None:
            if (src, dst) not in seen_edges:
                seen_edges.add((src, dst))
                lines.append(f"    {src} --> {dst}")

        def walk(res: ColumnLineageResult) -> str:
            target_id = cls._column_node_id(
                res.target_category,
                res.target_module_id,
                res.target_table_name,
                res.target_column_name,
            )
            add_node(
                target_id,
                f"{res.target_module_id}.{res.target_table_name}.{res.target_column_name}"
                f"<br/>({res.target_data_type or 'Field'})",
                res.target_category,
            )

            hops = {
                (
                    u.target_category,
                    u.target_module_id.lower(),
                    u.target_table_name.lower(),
                    u.target_column_name.lower(),
                ): u
                for u in res.upstream
            }
            sources: list[str] = []
            known_direct = [d for d in res.direct_sources if d.category != UNKNOWN_CATEGORY]
            for src in known_direct or res.root_sources:
                hop = hops.get(
                    (
                        src.category,
                        src.module_id.lower(),
                        src.table_name.lower(),
                        src.column_name.lower(),
                    )
                )
                if hop is not None:
                    sources.append(walk(hop))
                    continue
                src_id = cls._column_node_id(
                    src.category, src.module_id, src.table_name, src.column_name
                )
                add_node(
                    src_id,
                    f"{src.module_id}.{src.table_name}.{src.column_name}"
                    f"<br/>({src.data_type or 'Source'})",
                    src.category if src.category != UNKNOWN_CATEGORY else "raw",
                )
                sources.append(src_id)
            sources = list(dict.fromkeys(sources))
            if not sources:
                return target_id

            display_expr = cls._clean_diagram_expression(res.expression)
            is_complex = len(sources) > 1 or any(char in display_expr for char in "(*+-/")
            if display_expr and (is_complex or res.transformation_type != "DIRECT"):
                tf_id = target_id.replace("col_", "tf_", 1)
                add_node(
                    tf_id,
                    f"{res.transformation_badge} <b>{res.transformation_label}</b>"
                    f"<br/><i>{display_expr}</i>",
                    "transform",
                )
                for src_id in sources:
                    add_edge(src_id, tf_id)
                add_edge(tf_id, target_id)
            else:
                for src_id in sources:
                    add_edge(src_id, target_id)
            return target_id

        for res in results:
            walk(res)
        lines.append("```")
        return "\n".join(lines)

    @classmethod
    def format_multi_column_tree(cls, results: list[ColumnLineageResult]) -> str:
        """Renders multiple column lineage results sequentially as trees."""
        parts = [cls.format_column_lineage_tree(res) for res in results]
        return "\n\n---\n\n".join(parts)

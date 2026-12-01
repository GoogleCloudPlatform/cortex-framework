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

"""Entity-relationship diagrams derived from cached metadata (``cortex-metadata erd``).

Everything is derived from the local metadata cache; nothing is guessed from naming conventions:

* **Entities**: the tables referenced by a data product's compiled SQL, resolved to cached
  ``(category, module, table)`` entries by dataset + table name (falling back to the declared
  dependencies).
* **Attributes**: key columns (``uniqueKeys``, else ``primaryKeys``) and the columns used in joins,
  typed from the cache.
* **Relationships**: the ``JOIN ... ON`` / ``USING`` / implicit ``WHERE a.x = b.y`` predicates
  in the SQL. Columns coming from CTEs, sub-queries and UNION branches are traced back to base
  tables with sqlglot scopes.
* **Cardinality**: the join columns plus constant filters are compared with the joined table's
  key. A partially covered key means one row can match many rows (fan-out).
* **Grain**: each product key column is mapped back to its source column. Fan-out joins whose
  missing key columns are not part of the product grain are reported as warnings.

For foundation, raw and catalog tables (whose compiled SQL has no business joins), relationships
are the joins *observed* in the cached data products that read those tables, plus the foreign
keys *declared* in the SAP DDIC (``tableProperties.sap.foreignKeys`` of the raw table; foundation
tables use the entry of their raw dependency). In product diagrams, a join that matches a
declared foreign key gets it as evidence.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import re
from typing import Any, cast

import sqlglot
from sqlglot import exp
from sqlglot.optimizer.scope import Scope, traverse_scope

from common.schemas.metadata_schema import SapForeignKey, SapTableInfo, TableMetadata
from common.services.metadata_manager import MetadataManager

logger = logging.getLogger(__name__)

EntityKey = str  # "<category>/<module_or_source_id>/<table>"

# Mermaid cardinality markers (left side / right side of the relationship line).
_LEFT_MARK = {"one": "|o", "many": "}o"}
_RIGHT_MARK = {
    ("one", False): "||",
    ("one", True): "o|",
    ("many", False): "|{",
    ("many", True): "o{",
}


@dataclasses.dataclass
class ErdEntity:
    """A table in the diagram."""

    key: EntityKey
    category: str
    module_id: str
    table_name: str
    keys: list[str] = dataclasses.field(default_factory=list)
    columns: dict[str, str] = dataclasses.field(default_factory=dict)
    join_columns: set[str] = dataclasses.field(default_factory=set)
    key_sources: dict[str, str] = dataclasses.field(default_factory=dict)
    resolved: bool = False
    is_target: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "category": self.category,
            "moduleId": self.module_id,
            "tableName": self.table_name,
            "resolved": self.resolved,
            "isTarget": self.is_target,
            "keys": self.keys,
            "joinColumns": sorted(self.join_columns),
            "keySources": self.key_sources,
            "columns": [{"name": n, "dataType": t} for n, t in self.columns.items()],
        }


@dataclasses.dataclass
class ErdRelationship:
    """A join (or grain) relationship between two entities."""

    left: EntityKey
    right: EntityKey
    kind: str  # "join" | "declared" (SAP DDIC foreign key) | "grain"
    join_type: str = "INNER"
    pairs: list[tuple[str, str]] = dataclasses.field(default_factory=list)
    right_filters: list[str] = dataclasses.field(default_factory=list)
    other_predicates: list[str] = dataclasses.field(default_factory=list)
    left_cardinality: str = "many"  # one | many
    right_cardinality: str = "many"  # one | many
    right_optional: bool = False
    right_key_coverage: tuple[int, int] = (0, 0)
    missing_right_keys: list[str] = dataclasses.field(default_factory=list)
    grain_columns: list[str] = dataclasses.field(default_factory=list)
    evidence: list[str] = dataclasses.field(default_factory=list)

    def signature(self) -> tuple[Any, ...]:
        return (self.kind, self.left, self.right, tuple(sorted(self.pairs)))

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "left": self.left,
            "right": self.right,
            "joinType": self.join_type,
            "pairs": [{"left": a, "right": b} for a, b in self.pairs],
            "rightFilters": self.right_filters,
            "otherPredicates": self.other_predicates,
            "leftCardinality": self.left_cardinality,
            "rightCardinality": self.right_cardinality,
            "rightOptional": self.right_optional,
            "rightKeyCoverage": list(self.right_key_coverage),
            "missingRightKeys": self.missing_right_keys,
            "grainColumns": self.grain_columns,
            "evidence": self.evidence,
        }


@dataclasses.dataclass
class ErdResult:
    """Entities, relationships and findings for one ERD request."""

    title: str
    entities: dict[EntityKey, ErdEntity] = dataclasses.field(default_factory=dict)
    relationships: list[ErdRelationship] = dataclasses.field(default_factory=list)
    warnings: list[str] = dataclasses.field(default_factory=list)
    notes: list[str] = dataclasses.field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "entities": [e.to_dict() for e in self.entities.values()],
            "relationships": [r.to_dict() for r in self.relationships],
            "warnings": self.warnings,
            "notes": self.notes,
        }


def _table_keys(meta: TableMetadata) -> list[str]:
    props = meta.table_properties
    keys = props.unique_keys or props.primary_keys
    if not keys:
        keys = [c.name for c in meta.columns if c.is_unique_key or c.is_primary_key]
    return [k.lower() for k in keys]


def _unwrap_column(node: exp.Expr | None) -> exp.Column | None:
    """Returns the column inside simple wrappers such as ``COALESCE(col, '')`` or ``CAST(col)``."""
    while node is not None:
        if isinstance(node, exp.Column):
            return node
        if isinstance(node, (exp.Alias, exp.Paren)):
            node = node.this
            continue
        if isinstance(node, (exp.Coalesce, exp.Cast, exp.TryCast, exp.Trim, exp.Upper, exp.Lower)):
            node = node.this
            continue
        return None
    return None


def _is_constant(node: exp.Expr) -> bool:
    return node.find(exp.Column) is None


def _flatten_and(node: exp.Expr | None) -> list[exp.Expr]:
    if node is None:
        return []
    if isinstance(node, exp.Paren):
        return _flatten_and(node.this)
    if isinstance(node, exp.And):
        return _flatten_and(node.left) + _flatten_and(node.right)
    return [node]


class ErdService:
    """Builds ER diagrams from the metadata cache."""

    def __init__(self, manager: MetadataManager):
        self.manager = manager
        self._meta_index: dict[tuple[str, str, str], TableMetadata] | None = None
        self._dataset_index: dict[tuple[str, str, str], list[TableMetadata]] | None = None
        self._key_index: dict[EntityKey, TableMetadata] = {}

    # ------------------------------------------------------------------ cache indexes

    def _load_indexes(self) -> None:
        if self._meta_index is not None:
            return
        self._meta_index, self._dataset_index = {}, {}
        for entry in self.manager.list_cached_tables():
            meta = self.manager.get_table_metadata(
                entry["identifier"], entry["table_name"], category=entry["category"]
            )
            if not meta:
                continue
            ident = (meta.module_id or meta.data_source_id or entry["identifier"]).lower()
            self._meta_index[(meta.category, ident, meta.table_name.lower())] = meta
            self._key_index[self._entity_key(meta)] = meta
            if meta.dataset_id:
                self._dataset_index.setdefault(
                    (
                        (meta.project_id or "").lower(),
                        meta.dataset_id.lower(),
                        meta.table_name.lower(),
                    ),
                    [],
                ).append(meta)

    @staticmethod
    def _entity_key(meta: TableMetadata) -> EntityKey:
        ident = meta.module_id or meta.data_source_id or ""
        return f"{meta.category}/{ident}/{meta.table_name}".lower()

    def _entity_from_meta(self, meta: TableMetadata) -> ErdEntity:
        return ErdEntity(
            key=self._entity_key(meta),
            category=meta.category,
            module_id=meta.module_id or meta.data_source_id or "",
            table_name=meta.table_name.lower(),
            keys=_table_keys(meta),
            columns={c.name.lower(): c.data_type for c in meta.columns},
            resolved=True,
        )

    def _resolve_table(
        self, table: exp.Table, target: TableMetadata, result: ErdResult
    ) -> ErdEntity:
        """Maps a physical table reference to a cached entity (project+dataset first, then deps)."""
        self._load_indexes()
        assert self._dataset_index is not None and self._meta_index is not None
        name = table.name.lower()
        dataset = (table.db or "").lower()
        project = (table.catalog or "").lower()
        meta: TableMetadata | None = None
        candidates: list[TableMetadata] = []
        if dataset:
            if project:
                candidates = list(self._dataset_index.get((project, dataset, name), []))
                if not candidates:
                    candidates = list(self._dataset_index.get(("", dataset, name), []))
            else:
                candidates = [
                    m
                    for (_, ds, tbl), ms in self._dataset_index.items()
                    if ds == dataset and tbl == name
                    for m in ms
                ]
        if len(candidates) >= 1:
            meta = candidates[0]
        else:
            for dep in target.table_properties.dependencies:
                if dep.table_name.lower() != name:
                    continue
                ident = (dep.module_id or dep.data_source_id or "").lower()
                meta = self._meta_index.get((dep.category, ident, name))
                if meta is None:
                    key = f"{dep.category}/{ident}/{name}"
                    if key not in result.entities:
                        result.warnings.append(
                            f"{key}: declared dependency is not in the metadata cache (keys "
                            f"unknown). Run `cortex-metadata fetch {ident} {name}`."
                        )
                    return result.entities.setdefault(
                        key, ErdEntity(key, dep.category, ident, name)
                    )
                break
        if meta is None:
            qualified = ".".join(p for p in (table.catalog, table.db, table.name) if p)
            key = f"unknown//{name}"
            if key not in result.entities:
                result.warnings.append(
                    f"{qualified}: referenced in SQL but not found in the cache or the declared "
                    "dependencies."
                )
            return result.entities.setdefault(key, ErdEntity(key, "unknown", "", name))
        entity = self._entity_from_meta(meta)
        return result.entities.setdefault(entity.key, entity)

    # ------------------------------------------------------------------ column resolution

    def _resolve_column(
        self,
        scope: Scope,
        source_alias: str | None,
        column: str,
        target: TableMetadata,
        result: ErdResult,
        depth: int = 0,
    ) -> list[tuple[ErdEntity, str]]:
        """Traces ``source_alias.column`` in ``scope`` back to base-table columns."""
        if depth > 20:
            return []
        column = column.lower()
        # selected_sources = the FROM/JOIN sources of this SELECT (scope.sources also contains
        # every CTE name that is merely visible).
        selected = {alias: src for alias, (_, src) in scope.selected_sources.items()}
        if source_alias is None:
            if len(selected) != 1:
                return []
            source_alias = next(iter(selected))
        source = (
            selected.get(source_alias)
            or selected.get(source_alias.lower())
            or scope.sources.get(source_alias)
        )
        if source is None:
            return []
        if isinstance(source, exp.Table):
            return [(self._resolve_table(source, target, result), column)]
        if not isinstance(source, Scope):
            return []
        branches = source.union_scopes or [source]
        resolved: list[tuple[ErdEntity, str]] = []
        for branch in branches:
            select = branch.expression
            if not isinstance(select, exp.Select):
                continue
            match = None
            has_star = False
            for proj in select.selects:
                if isinstance(proj, exp.Star) or (
                    isinstance(proj, exp.Column) and isinstance(proj.this, exp.Star)
                ):
                    has_star = True
                    continue
                if proj.alias_or_name.lower() == column:
                    match = proj
                    break
            if match is not None:
                col = _unwrap_column(match)
                if col is not None:
                    resolved += self._resolve_column(
                        branch, col.table or None, col.name, target, result, depth + 1
                    )
            elif has_star and len(branch.selected_sources) == 1:
                resolved += self._resolve_column(branch, None, column, target, result, depth + 1)
        return resolved

    # ------------------------------------------------------------------ SQL analysis

    def _analyze_product(self, target: TableMetadata, result: ErdResult) -> None:
        """Adds the entities, joins and grain edges of one product table to ``result``."""
        product = self._entity_from_meta(target)
        product.is_target = True
        product = result.entities.setdefault(product.key, product)
        product.is_target = True
        if not target.compiled_query:
            result.warnings.append(f"{product.key}: no compiled SQL in the cache.")
            return
        try:
            tree = sqlglot.parse_one(target.compiled_query, read="bigquery")
            scopes = traverse_scope(tree)
        except Exception as e:  # pragma: no cover - defensive, depends on SQL shape
            result.warnings.append(f"{product.key}: could not parse compiled SQL ({e}).")
            return

        evidence = f"{target.module_id}.{target.table_name}"
        for scope in scopes:
            if isinstance(scope.expression, exp.Select):
                self._collect_joins(scope, target, result, evidence)

        root = scopes[-1] if scopes else None
        if root is not None:
            self._collect_grain(root, product, target, result)

    def _collect_joins(
        self, scope: Scope, target: TableMetadata, result: ErdResult, evidence: str
    ) -> None:
        select = cast(exp.Select, scope.expression)
        from_ = select.args.get("from_") or select.args.get("from")  # sqlglot >= 26 uses from_
        driver_alias = from_.this.alias_or_name.lower() if from_ is not None else None

        implicit: list[str] = []
        for join in select.args.get("joins") or []:
            right_alias = join.this.alias_or_name.lower()
            on = join.args.get("on")
            using = join.args.get("using")
            if on is None and not using:
                implicit.append(right_alias)  # comma / CROSS join: pairs come from WHERE
                continue
            join_type = " ".join(p for p in (join.side, join.kind) if p).upper() or "INNER"
            if using:
                conds: list[Any] = [
                    ("using", driver_alias, right_alias, ident.name.lower()) for ident in using
                ]
            else:
                conds = _flatten_and(on)
            self._add_join(scope, right_alias, join_type, conds, target, result, evidence)

        if implicit:
            where = select.args.get("where")
            for right_alias in implicit:
                conds = [
                    c
                    for c in _flatten_and(where.this if where else None)
                    if isinstance(c, exp.EQ)
                    and any(
                        (col.table or "").lower() == right_alias for col in c.find_all(exp.Column)
                    )
                ]
                if conds:
                    self._add_join(scope, right_alias, "INNER", conds, target, result, evidence)

    def _add_join(
        self,
        scope: Scope,
        right_alias: str,
        join_type: str,
        conds: list[Any],
        target: TableMetadata,
        result: ErdResult,
        evidence: str,
    ) -> None:
        by_left: dict[EntityKey, list[tuple[str, str]]] = {}
        right_entity: ErdEntity | None = None
        filters: list[str] = []
        other: list[str] = []

        def _right(col: str) -> list[tuple[ErdEntity, str]]:
            return self._resolve_column(scope, right_alias, col, target, result)

        for cond in conds:
            if isinstance(cond, tuple):  # USING column
                _, left_alias, _, col = cond
                lefts = self._resolve_column(scope, left_alias, col, target, result)
                rights = _right(col)
            elif isinstance(cond, exp.EQ):
                lc, rc = _unwrap_column(cond.left), _unwrap_column(cond.right)
                if lc is not None and rc is not None:
                    if (lc.table or "").lower() == right_alias:
                        lc, rc = rc, lc
                    if (rc.table or "").lower() != right_alias:
                        other.append(cond.sql(dialect="bigquery"))
                        continue
                    lefts = self._resolve_column(scope, lc.table or None, lc.name, target, result)
                    rights = _right(rc.name)
                else:
                    col = lc or rc
                    const_side = cond.right if lc is not None else cond.left
                    if (
                        col is not None
                        and (col.table or "").lower() == right_alias
                        and _is_constant(const_side)
                    ):
                        for ent, rcol in _right(col.name):
                            right_entity = right_entity or ent
                            filters.append(rcol)
                    else:
                        other.append(cond.sql(dialect="bigquery"))
                    continue
            else:
                other.append(cond.sql(dialect="bigquery"))
                continue
            if not lefts or not rights:
                other.append(cond if isinstance(cond, str) else str(cond))
                continue
            right_entity = right_entity or rights[0][0]
            for lent, lcol in lefts:
                if lent.key == right_entity.key:
                    continue
                for _, rcol in rights:
                    by_left.setdefault(lent.key, []).append((lcol, rcol))

        if right_entity is None:
            return
        optional = join_type.startswith("LEFT") or join_type.startswith("FULL")
        for left_key, pairs in by_left.items():
            left_entity = result.entities[left_key]
            rel = ErdRelationship(
                left=left_key,
                right=right_entity.key,
                kind="join",
                join_type=join_type,
                pairs=list(dict.fromkeys(pairs)),
                right_filters=sorted(set(filters)),
                other_predicates=other,
                right_optional=optional,
                evidence=[evidence],
            )
            left_entity.join_columns |= {a for a, _ in rel.pairs}
            right_entity.join_columns |= {b for _, b in rel.pairs}
            self._set_cardinality(rel, left_entity, right_entity, result)
            self._merge_relationship(rel, result)

    @staticmethod
    def _set_cardinality(
        rel: ErdRelationship, left: ErdEntity, right: ErdEntity, result: ErdResult
    ) -> None:
        right_covered = {b for _, b in rel.pairs} | set(rel.right_filters)
        left_covered = {a for a, _ in rel.pairs}
        if right.keys:
            hit = [k for k in right.keys if k in right_covered]
            rel.right_key_coverage = (len(hit), len(right.keys))
            rel.missing_right_keys = [k for k in right.keys if k not in right_covered]
            rel.right_cardinality = "one" if not rel.missing_right_keys else "many"
        elif right.resolved:
            result.notes.append(f"{right.key}: no uniqueKeys/primaryKeys in the cache.")
        rel.left_cardinality = "one" if left.keys and set(left.keys) <= left_covered else "many"

    @staticmethod
    def _merge_relationship(rel: ErdRelationship, result: ErdResult) -> None:
        for existing in result.relationships:
            if existing.signature() == rel.signature():
                existing.evidence = sorted(set(existing.evidence) | set(rel.evidence))
                return
        result.relationships.append(rel)

    def _collect_grain(
        self, root: Scope, product: ErdEntity, target: TableMetadata, result: ErdResult
    ) -> None:
        select = root.expression
        if not isinstance(select, exp.Select):
            branches = [
                s for s in (root.union_scopes or []) if isinstance(s.expression, exp.Select)
            ]
            if not branches:
                return
            root, select = branches[0], cast(exp.Select, branches[0].expression)
        projections = {p.alias_or_name.lower(): p for p in select.selects}
        contributors: dict[EntityKey, list[tuple[str, str]]] = {}
        for key in product.keys:
            proj = projections.get(key)
            col = _unwrap_column(proj) if proj is not None else None
            sources = (
                self._resolve_column(root, col.table or None, col.name, target, result)
                if col is not None
                else []
            )
            if not sources:
                product.key_sources[key] = "derived"
                result.notes.append(
                    f"{product.key}: key column '{key}' is derived (not a plain source column)."
                )
                continue
            ent, src_col = sources[0]
            product.key_sources[key] = f"{ent.table_name}.{src_col}"
            contributors.setdefault(ent.key, []).append((key, src_col))

        grain_source_cols = {
            (ent_key, src) for ent_key, cols in contributors.items() for _, src in cols
        }
        for ent_key, cols in contributors.items():
            ent = result.entities[ent_key]
            covers_key = bool(ent.keys) and set(ent.keys) <= {src for _, src in cols}
            one_to_one = covers_key and len(contributors) == 1
            self._merge_relationship(
                ErdRelationship(
                    left=ent_key,
                    right=product.key,
                    kind="grain",
                    join_type="GRAIN",
                    left_cardinality="one",
                    right_cardinality="one" if one_to_one else "many",
                    grain_columns=[k for k, _ in cols],
                    evidence=[f"{target.module_id}.{target.table_name}"],
                ),
                result,
            )

        # Fan-out check: a join that matches many rows must be absorbed by the product grain.
        for rel in result.relationships:
            if rel.kind != "join" or rel.right_cardinality != "many" or not rel.missing_right_keys:
                continue
            if f"{target.module_id}.{target.table_name}" not in rel.evidence:
                continue
            missing = [k for k in rel.missing_right_keys if (rel.right, k) not in grain_source_cols]
            right = result.entities[rel.right]
            left = result.entities[rel.left]
            covered, total = rel.right_key_coverage
            if missing:
                result.warnings.append(
                    f"Possible fan-out: {left.table_name} -> {right.table_name} ({rel.join_type}) "
                    f"covers {covered}/{total} key columns of {right.table_name}; "
                    f"{', '.join(missing)} not in the join and not in the grain of "
                    f"{product.table_name}. Check the uniqueKeys / row counts."
                )
            else:
                result.notes.append(
                    f"{left.table_name} -> {right.table_name} can return several rows per "
                    f"{left.table_name} row; the product grain includes the missing key columns "
                    f"({', '.join(rel.missing_right_keys)})."
                )

    # ------------------------------------------------------------------ declared SAP foreign keys

    def _sap_info(self, meta: TableMetadata) -> SapTableInfo | None:
        """SAP DDIC block of a table; foundation tables use the one of their raw dependency."""
        if meta.table_properties.sap is not None:
            return meta.table_properties.sap
        assert self._meta_index is not None
        raws = [d for d in meta.table_properties.dependencies if d.category == "raw"]
        if len(raws) != 1:
            return None
        ident = (raws[0].data_source_id or raws[0].module_id or "").lower()
        raw = self._meta_index.get(("raw", ident, raws[0].table_name.lower()))
        return raw.table_properties.sap if raw is not None else None

    def _sap_tables(self, category: str, ident: str) -> dict[str, TableMetadata]:
        """SAP table name -> cached table of one module / data source."""
        assert self._meta_index is not None
        tables: dict[str, TableMetadata] = {}
        for (cat, idt, name), meta in self._meta_index.items():
            if cat != category or idt != ident:
                continue
            sap = self._sap_info(meta)
            tables.setdefault((sap.sap_table_name if sap else name).upper(), meta)
        return tables

    @staticmethod
    def _match_column(entity: ErdEntity, field: str, column: str | None = None) -> str | None:
        candidates = [column.lower()] if column else []
        lower = field.strip().lower()
        candidates += [lower, lower.replace("/", "_"), lower.replace("/", "_").lstrip("_")]
        return next((c for c in candidates if c in entity.columns), None)

    def _declared_relationship(
        self,
        fk: SapForeignKey,
        sap_table: str,
        left: ErdEntity,
        right: ErdEntity,
        result: ErdResult,
    ) -> ErdRelationship | None:
        """Relationship for one DDIC foreign key (None when no field pair maps to columns)."""
        pairs: list[tuple[str, str]] = []
        filters: list[str] = []
        for item in fk.fields:
            rcol = self._match_column(right, item.check_field) if item.check_field else None
            if rcol is None:
                continue
            if item.constant is not None or item.system_field:
                filters.append(rcol)
            elif item.field and not item.generic and not item.from_table:
                lcol = self._match_column(left, item.field, item.column)
                if lcol is not None:
                    pairs.append((lcol, rcol))
        if not pairs:
            if not fk.fields:
                result.notes.append(
                    f"{left.table_name}.{(fk.column or fk.field).lower()} -> {right.table_name}: "
                    "declared SAP foreign key without field assignments (no DD05S rows)."
                )
            return None
        rel = ErdRelationship(
            left=left.key,
            right=right.key,
            kind="declared",
            join_type="DDIC FK",
            pairs=list(dict.fromkeys(pairs)),
            right_filters=sorted(set(filters)),
            evidence=[f"SAP DDIC FK {sap_table}-{fk.field} -> {fk.check_table}"],
        )
        self._set_cardinality(rel, left, right, result)
        return rel

    def _declared_between(
        self, left_meta: TableMetadata, right_meta: TableMetadata, result: ErdResult
    ) -> list[ErdRelationship]:
        """Declared foreign keys from ``left_meta`` to ``right_meta``."""
        sap = self._sap_info(left_meta)
        right_sap = self._sap_info(right_meta)
        if sap is None or not sap.foreign_keys:
            return []
        right_name = (right_sap.sap_table_name if right_sap else right_meta.table_name).upper()
        left = result.entities.get(self._entity_key(left_meta)) or self._entity_from_meta(left_meta)
        right = result.entities.get(self._entity_key(right_meta)) or self._entity_from_meta(
            right_meta
        )
        rels = []
        for fk in sap.foreign_keys:
            if fk.check_table.upper() != right_name:
                continue
            rel = self._declared_relationship(fk, sap.sap_table_name, left, right, result)
            if rel is not None:
                rels.append(rel)
        return rels

    @staticmethod
    def _matching_join(rel: ErdRelationship, result: ErdResult) -> ErdRelationship | None:
        """An observed join between the same tables that uses all declared field pairs."""
        declared = set(rel.pairs)
        for existing in result.relationships:
            if existing.kind != "join":
                continue
            if (existing.left, existing.right) == (rel.left, rel.right):
                pairs = set(existing.pairs)
            elif (existing.left, existing.right) == (rel.right, rel.left):
                pairs = {(b, a) for a, b in existing.pairs}
            else:
                continue
            if declared <= pairs | {(a, b) for a, b in declared if b in existing.right_filters}:
                return existing
        return None

    def _add_declared(self, rel: ErdRelationship, result: ErdResult) -> None:
        """Adds a declared foreign key, or records it as evidence on the matching join."""
        existing = self._matching_join(rel, result)
        if existing is not None:
            existing.evidence = sorted(set(existing.evidence) | set(rel.evidence))
            return
        left, right = result.entities[rel.left], result.entities[rel.right]
        left.join_columns |= {a for a, _ in rel.pairs}
        right.join_columns |= {b for _, b in rel.pairs}
        self._merge_relationship(rel, result)

    def _add_declared_foreign_keys(
        self, result: ErdResult, wanted: set[EntityKey], neighbourhood: bool
    ) -> None:
        """Declared SAP foreign keys among ``wanted``; with one table, to and from neighbours."""
        for key in sorted(wanted):
            meta = self._key_index.get(key)
            if meta is None:
                continue
            ident = (meta.module_id or meta.data_source_id or "").lower()
            siblings = self._sap_tables(meta.category, ident)
            sap = self._sap_info(meta)
            others: list[tuple[TableMetadata, TableMetadata]] = []
            for fk in (sap.foreign_keys or []) if sap else []:
                target = siblings.get(fk.check_table.upper())
                if target is not None and target is not meta:
                    others.append((meta, target))
            if neighbourhood:
                others += [(m, meta) for m in siblings.values() if m is not meta]
            seen: set[tuple[EntityKey, EntityKey]] = set()
            for left_meta, right_meta in others:
                pair = (self._entity_key(left_meta), self._entity_key(right_meta))
                if pair in seen:
                    continue
                seen.add(pair)
                ends = {self._entity_key(left_meta), self._entity_key(right_meta)}
                if not (ends <= wanted or neighbourhood):
                    continue
                for end_meta in (left_meta, right_meta):
                    ent = self._entity_from_meta(end_meta)
                    result.entities.setdefault(ent.key, ent)
                for rel in self._declared_between(left_meta, right_meta, result):
                    self._add_declared(rel, result)
        # Drop neighbours that ended up without any relationship.
        used = {k for r in result.relationships for k in (r.left, r.right)} | wanted
        result.entities = {k: e for k, e in result.entities.items() if k in used}

    def _annotate_declared(self, result: ErdResult) -> None:
        """Marks product joins that match a declared SAP foreign key (evidence only)."""
        self._load_indexes()
        for rel in list(result.relationships):
            if rel.kind != "join":
                continue
            left_meta, right_meta = self._key_index.get(rel.left), self._key_index.get(rel.right)
            if left_meta is None or right_meta is None:
                continue
            for declared in self._declared_between(
                left_meta, right_meta, result
            ) + self._declared_between(right_meta, left_meta, result):
                if self._matching_join(declared, result) is rel:
                    rel.evidence = sorted(set(rel.evidence) | set(declared.evidence))

    # ------------------------------------------------------------------ public API

    def get_table_erd(
        self, module_id: str, table_name: str, category: str | None = None
    ) -> ErdResult | None:
        """ERD for one table (products: from its SQL; other categories: observed joins)."""
        meta = self.manager.get_table_metadata(module_id, table_name, category=category)
        if not meta:
            return None
        if meta.category == "products":
            result = ErdResult(title=f"{meta.module_id}.{meta.table_name}")
            self._analyze_product(meta, result)
            self._annotate_declared(result)
            self._dedupe_messages(result)
            return result
        return self.get_observed_erd(module_id, [table_name], category=meta.category)

    def get_module_erd(self, module_id: str, category: str | None = None) -> ErdResult | None:
        """ERD for all cached tables of a module."""
        tables = self.manager.list_cached_tables(identifier=module_id, category=category)
        if not tables:
            return None
        if all(t["category"] == "products" for t in tables):
            result = ErdResult(title=module_id)
            for t in tables:
                meta = self.manager.get_table_metadata(
                    t["identifier"], t["table_name"], category=t["category"]
                )
                if meta:
                    self._analyze_product(meta, result)
            self._annotate_declared(result)
            self._dedupe_messages(result)
            return result
        return self.get_observed_erd(
            module_id, [t["table_name"] for t in tables], category=tables[0]["category"]
        )

    def get_observed_erd(
        self, module_id: str, table_names: list[str], category: str | None = None
    ) -> ErdResult:
        """ERD among foundation/raw/catalog tables from the joins used in cached products.

        With a single table, the diagram shows that table and every table it is joined to.
        """
        self._load_indexes()
        assert self._meta_index is not None
        wanted: set[EntityKey] = set()
        result = ErdResult(title=f"{module_id}: {', '.join(table_names)}")
        for name in table_names:
            meta = self.manager.get_table_metadata(module_id, name, category=category)
            if meta is None:
                result.warnings.append(f"{module_id}.{name}: not in the metadata cache.")
                continue
            entity = self._entity_from_meta(meta)
            entity.is_target = True
            result.entities[entity.key] = entity
            wanted.add(entity.key)

        scratch = ErdResult(title="scratch")
        for meta in self._meta_index.values():
            if meta.category == "products" and meta.compiled_query:
                self._analyze_product(meta, scratch)

        neighbourhood = len(wanted) == 1
        for rel in scratch.relationships:
            if rel.kind != "join":
                continue
            ends = {rel.left, rel.right}
            if ends <= wanted or (neighbourhood and ends & wanted):
                for key in ends:
                    ent = scratch.entities[key]
                    kept = result.entities.setdefault(key, ent)
                    kept.join_columns |= ent.join_columns
                self._merge_relationship(rel, result)
        self._add_declared_foreign_keys(result, wanted, neighbourhood)
        if not result.relationships:
            result.notes.append(
                "No joins between these tables were found in the cached data products or the "
                "SAP DDIC foreign keys. Fetch the products that use them "
                "(`cortex-metadata fetch <product_module>`)."
            )
        self._dedupe_messages(result)
        return result

    @staticmethod
    def _dedupe_messages(result: ErdResult) -> None:
        result.warnings = list(dict.fromkeys(result.warnings))
        result.notes = list(dict.fromkeys(result.notes))

    # ------------------------------------------------------------------ formatters

    @staticmethod
    def _mermaid_names(result: ErdResult) -> dict[EntityKey, str]:
        counts: dict[str, int] = {}
        for ent in result.entities.values():
            counts[ent.table_name] = counts.get(ent.table_name, 0) + 1
        names = {}
        for key, ent in result.entities.items():
            base = ent.table_name
            if counts[base] > 1:
                base = f"{ent.module_id or ent.category}__{base}"
            names[key] = re.sub(r"[^A-Za-z0-9_]", "_", base).upper()
        return names

    @staticmethod
    def _mermaid_type(data_type: str | None) -> str:
        return re.sub(r"[^A-Za-z0-9_]", "_", (data_type or "ANY").split("<")[0].split("(")[0])

    @classmethod
    def format_mermaid(cls, result: ErdResult, all_columns: bool = False) -> str:
        names = cls._mermaid_names(result)
        lines = ["erDiagram"]
        for key, ent in result.entities.items():
            cols = list(ent.columns) if all_columns else []
            ordered = list(dict.fromkeys(ent.keys + sorted(ent.join_columns) + cols))
            lines.append(f"  {names[key]} {{")
            if not ordered:
                lines.append('    STRING unknown "keys unknown (not cached)"')
            for col in ordered:
                marks = []
                if col in ent.keys:
                    marks.append("PK")
                if col in ent.join_columns and col not in ent.keys:
                    marks.append("FK")
                comment = ""
                if col in ent.key_sources:
                    comment = f' "from {ent.key_sources[col]}"'
                mark = f" {','.join(marks)}" if marks else ""
                lines.append(f"    {cls._mermaid_type(ent.columns.get(col))} {col}{mark}{comment}")
            lines.append("  }")
        for rel in result.relationships:
            left, right = names[rel.left], names[rel.right]
            if rel.kind == "grain":
                marker = "||--||" if rel.right_cardinality == "one" else "||--o{"
                label = f"grain: {', '.join(rel.grain_columns)}"
            else:
                line = ".." if rel.kind == "declared" else "--"
                marker = (
                    f"{_LEFT_MARK[rel.left_cardinality]}{line}"
                    f"{_RIGHT_MARK[(rel.right_cardinality, rel.right_optional)]}"
                )
                label = f"{rel.join_type}: " + " AND ".join(f"{a}={b}" for a, b in rel.pairs)
                if rel.right_filters:
                    label += f" (+filter {', '.join(rel.right_filters)})"
            label = label.replace('"', "'")
            lines.append(f'  {left} {marker} {right} : "{label}"')
        for warning in result.warnings:
            lines.append(f"%% WARNING: {warning}")
        return "\n".join(lines)

    @classmethod
    def format_markdown(cls, result: ErdResult, all_columns: bool = False) -> str:
        names = cls._mermaid_names(result)
        out = [f"### ER Diagram: `{result.title}`", "", "```mermaid"]
        out.append(
            "\n".join(
                line
                for line in cls.format_mermaid(result, all_columns).splitlines()
                if not line.startswith("%%")
            )
        )
        out += ["```", ""]
        joins = [r for r in result.relationships if r.kind in ("join", "declared")]
        if joins:
            out += [
                "| From | To | Join | Condition | Cardinality | Key coverage | Evidence |",
                "|:---|:---|:---|:---|:---|:---|:---|",
            ]
            for r in joins:
                cond = " AND ".join(f"`{a}` = `{b}`" for a, b in r.pairs)
                if r.right_filters:
                    cond += f" (+ filter {', '.join(f'`{f}`' for f in r.right_filters)})"
                optional = "0.." if r.right_optional else ""
                card = f"{r.left_cardinality} : {optional}{r.right_cardinality}"
                covered, total = r.right_key_coverage
                coverage = f"{covered}/{total}" if total else "keys unknown"
                out.append(
                    f"| `{names[r.left]}` | `{names[r.right]}` | {r.join_type} | {cond} | {card} "
                    f"| {coverage} | {', '.join(r.evidence)} |"
                )
            out.append("")
        grains = [r for r in result.relationships if r.kind == "grain"]
        if grains:
            out.append("**Grain (product key → source):**")
            for r in grains:
                ent = result.entities[r.right]
                srcs = ", ".join(
                    f"`{k}` ← `{ent.key_sources.get(k, '?')}`" for k in r.grain_columns
                )
                out.append(f"- `{names[r.right]}`: {srcs}")
            out.append("")
        for title, items in (("Warnings", result.warnings), ("Notes", result.notes)):
            if items:
                out.append(f"**{title}:**")
                out += [f"- {i}" for i in items]
                out.append("")
        return "\n".join(out).rstrip() + "\n"

    @classmethod
    def format_dot(cls, result: ErdResult, all_columns: bool = False) -> str:
        """Graphviz DOT with one HTML-table node per entity (keys, join columns, types)."""

        def esc(text: str) -> str:
            return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

        names = cls._mermaid_names(result)
        lines = [
            "digraph erd {",
            "  graph [rankdir=LR];",
            '  node [shape=plaintext fontname="Helvetica"];',
            '  edge [fontname="Helvetica" fontsize=10];',
        ]
        for key, ent in result.entities.items():
            cols = list(ent.columns) if all_columns else []
            ordered = list(dict.fromkeys(ent.keys + sorted(ent.join_columns) + cols))
            header = f"{esc(ent.table_name)}<br/><font point-size='9'>{esc(ent.category)}"
            header += f" / {esc(ent.module_id)}</font>" if ent.module_id else "</font>"
            rows = [
                f'<tr><td bgcolor="{"#dbeafe" if ent.is_target else "#e5e7eb"}" colspan="2">'
                f"<b>{header}</b></td></tr>"
            ]
            for col in ordered:
                mark = "PK " if col in ent.keys else ("FK " if col in ent.join_columns else "")
                rows.append(
                    f'<tr><td align="left">{mark}{esc(col)}</td>'
                    f'<td align="left">{esc(ent.columns.get(col, "?"))}</td></tr>'
                )
            table = "".join(rows)
            lines.append(
                f'  {names[key]} [label=<<table border="0" cellborder="1" cellspacing="0">'
                f"{table}</table>>];"
            )
        for rel in result.relationships:
            if rel.kind == "grain":
                label = "grain: " + ", ".join(rel.grain_columns)
                style = "dashed"
            else:
                label = f"{rel.join_type}: " + " AND ".join(f"{a}={b}" for a, b in rel.pairs)
                style = "dotted" if rel.kind == "declared" else "solid"
            card = f"{rel.left_cardinality}:{'0..' if rel.right_optional else ''}"
            card += rel.right_cardinality
            lines.append(
                f'  {names[rel.left]} -> {names[rel.right]} [label="{esc(label)}\\n{card}" '
                f"style={style}];"
            )
        lines.append("}")
        return "\n".join(lines)

    @staticmethod
    def format_json(result: ErdResult) -> str:
        return json.dumps(result.to_dict(), indent=2)

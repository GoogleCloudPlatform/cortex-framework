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

import datetime
import json
import logging
import os
import pathlib
from dataclasses import dataclass, field
from typing import Any

import yaml

from common.schemas.metadata_schema import ColumnMetadata, TableMetadata

logger = logging.getLogger(__name__)

VALID_CATEGORIES = ("raw", "foundations", "products", "catalogs")
CompiledQueryKey = tuple[str, str, str]
FoundationQueryKey = CompiledQueryKey


@dataclass
class ColumnSearchMatch:
    """Represents a matched column within a search result."""

    name: str
    data_type: str
    mode: str = "NULLABLE"
    is_primary_key: bool = False
    is_unique_key: bool = False
    description: str | None = None
    matched_in: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Serializes column search match to a dictionary with camelCase keys."""
        d: dict[str, Any] = {
            "name": self.name,
            "dataType": self.data_type,
            "mode": self.mode,
            "isPrimaryKey": self.is_primary_key,
            "isUniqueKey": self.is_unique_key,
        }
        if self.description:
            d["description"] = self.description
        if self.matched_in:
            d["matchedIn"] = self.matched_in
        return d


@dataclass
class TableSearchMatch:
    """Represents a matched table within a search result."""

    category: str
    module_id: str
    table_name: str
    table_type: str
    description: str | None = None
    matched_in: list[str] = field(default_factory=list)
    matching_columns: list[ColumnSearchMatch] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Serializes table search match to a dictionary with camelCase keys."""
        d: dict[str, Any] = {
            "category": self.category,
            "moduleId": self.module_id,
            "tableName": self.table_name,
            "tableType": self.table_type,
        }
        if self.description:
            d["tableDescription"] = self.description
        if self.matched_in:
            d["matchedIn"] = self.matched_in
        if self.matching_columns:
            d["matchingColumns"] = [col.to_dict() for col in self.matching_columns]
        return d


def _collect_matching_columns(
    cols: list[ColumnMetadata],
    clean_q: str,
    col_matches: list[ColumnSearchMatch],
    prefix: str = "",
) -> None:
    """Recursively matches columns and nested RECORD subfields against ``clean_q``."""
    for col in cols:
        qualified_name = f"{prefix}.{col.name}" if prefix else col.name
        col_matched_in: list[str] = []
        if clean_q in col.name.lower() or (prefix and clean_q in qualified_name.lower()):
            col_matched_in.append("name")
        if col.description and clean_q in col.description.lower():
            col_matched_in.append("description")
        if col.data_type and clean_q == col.data_type.lower():
            col_matched_in.append("data_type")
        if col.sap is not None:
            if col.sap.data_element and clean_q == col.sap.data_element.lower():
                col_matched_in.append("sap_data_element")
            if col.sap.domain and clean_q == col.sap.domain.lower():
                col_matched_in.append("sap_domain")

        if col_matched_in:
            col_matches.append(
                ColumnSearchMatch(
                    name=qualified_name,
                    data_type=col.data_type,
                    mode=col.mode,
                    is_primary_key=col.is_primary_key,
                    is_unique_key=col.is_unique_key,
                    description=col.description,
                    matched_in=col_matched_in,
                )
            )
        if col.fields:
            _collect_matching_columns(col.fields, clean_q, col_matches, prefix=qualified_name)


class MetadataManager:
    """Manages schema metadata in local categorized caches under .cortex/cache/."""

    def __init__(
        self,
        workspace_root: pathlib.Path | str | None = None,
        cache_dir: pathlib.Path | str | None = None,
        config_path: pathlib.Path | str | None = None,
    ):
        """Initializes the metadata manager.

        Args:
            workspace_root: Root directory of the repository or workspace.
            cache_dir: Optional custom cache directory (default: <workspace_root>/.cortex/cache).
            config_path: Optional path to config file to record origin.
        """
        self.workspace_root = (
            pathlib.Path(workspace_root) if workspace_root is not None else pathlib.Path.cwd()
        )
        self.cache_dir = (
            pathlib.Path(cache_dir)
            if cache_dir is not None
            else self.workspace_root / ".cortex" / "cache"
        )
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.config_path = pathlib.Path(config_path) if config_path is not None else None

    def log_sync_event(
        self,
        action: str,
        scope: str,
        config_path: str | None = None,
        module_id: str | None = None,
        table_name: str | None = None,
        category: str | None = None,
        total_tables_count: int = 0,
        categories_count: dict[str, int] | None = None,
    ) -> None:
        """Appends a sync/clear event to the JSONL history log in .cortex/cache/.sync_log.jsonl.

        Args:
            action: Action type ('fetch', 'clear', 'init').
            scope: Scope of operation ('full', 'module', 'table', 'category').
            config_path: Absolute path to the configuration file used.
            module_id: Target module ID if scoped.
            table_name: Specific table name if scoped.
            category: Metadata category if scoped.
            total_tables_count: Total number of tables affected.
            categories_count: Breakdown of table counts by category
                (e.g. {'catalogs': 89, 'foundations': 171, ...}).
        """
        log_file = self.cache_dir / ".sync_log.jsonl"
        now_iso = datetime.datetime.now(datetime.UTC).isoformat()
        tables_payload: dict[str, Any] = {"total": total_tables_count}
        if categories_count:
            tables_payload["categories"] = categories_count

        entry: dict[str, Any] = {
            "timestamp": now_iso,
            "action": action,
            "scope": scope,
            "module_id": module_id,
            "table_name": table_name,
            "category": category,
            "config_path": str(pathlib.Path(config_path).resolve()) if config_path else None,
            "tables_count": tables_payload,
        }
        entry_clean = {k: v for k, v in entry.items() if v is not None}
        with open(log_file, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry_clean) + "\n")

    def get_config_origin(self) -> str | None:
        """Reads the most recently used config path from the sync log."""
        log_file = self.cache_dir / ".sync_log.jsonl"
        if not log_file.exists():
            return None
        try:
            lines = [
                line.strip()
                for line in log_file.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            for line in reversed(lines):
                data = json.loads(line)
                if data.get("config_path"):
                    return data["config_path"]
        except Exception:
            pass
        return None

    def _resolve_table_path(self, category: str, identifier: str, table_name: str) -> pathlib.Path:
        """Resolves the standard filesystem path for a cached table schema YAML file.

        Path layout: `<cache_dir>/<category>/<identifier>/<table_name>.yaml`

        Args:
            category: Cache category ('raw', 'foundations', 'products', 'catalogs').
            identifier: Module ID or dataSourceId.
            table_name: Table name (case-insensitive).

        Returns:
            Resolved pathlib.Path to the `<table_name>.yaml` file.
        """
        clean_cat = category.lower().strip() if category else "foundations"
        clean_id = identifier.lower().strip()
        clean_tbl = table_name.lower().strip()
        return self.cache_dir / clean_cat / clean_id / f"{clean_tbl}.yaml"

    def save_table_metadata(self, metadata: TableMetadata) -> pathlib.Path:
        """Saves a TableMetadata model to the local cache directory as YAML.

        Args:
            metadata: TableMetadata instance to persist.

        Returns:
            Path to the newly created or updated YAML file.
        """
        category = metadata.category or "foundations"
        identifier = metadata.identifier
        file_path = self._resolve_table_path(category, identifier, metadata.table_name)
        file_path.parent.mkdir(parents=True, exist_ok=True)
        content = metadata.to_yaml()
        temp_path = file_path.with_suffix(f".tmp_{os.getpid()}_{id(metadata)}")
        temp_path.write_text(content, encoding="utf-8")
        temp_path.replace(file_path)
        logger.debug(
            "Saved metadata cache [%s] for '%s.%s' to %s",
            category,
            identifier,
            metadata.table_name,
            file_path,
        )
        return file_path

    def get_table_metadata(
        self, identifier: str, table_name: str, category: str | None = None
    ) -> TableMetadata | None:
        """Retrieves table metadata from the local cache.

        Args:
            identifier: Identifier of the module or dataSourceId.
            table_name: Table name to retrieve (case-insensitive).
            category: Optional specific category ('raw', 'foundations', 'products', 'catalogs').

        Returns:
            TableMetadata instance if found, None otherwise.
        """
        if category:
            file_path = self._resolve_table_path(category, identifier, table_name)
            if file_path.is_file():
                try:
                    raw_dict = yaml.safe_load(file_path.read_text(encoding="utf-8")) or {}
                    return TableMetadata.model_validate(raw_dict)
                except Exception as e:
                    logger.warning("Failed to load metadata cache from %s: %s", file_path, e)
            return None

        # Search across all categories
        for cat in VALID_CATEGORIES:
            file_path = self._resolve_table_path(cat, identifier, table_name)
            if file_path.is_file():
                try:
                    raw_dict = yaml.safe_load(file_path.read_text(encoding="utf-8")) or {}
                    return TableMetadata.model_validate(raw_dict)
                except Exception as e:
                    logger.warning("Failed to load metadata cache from %s: %s", file_path, e)
        return None

    def list_cached_tables(
        self,
        category: str | None = None,
        identifier: str | None = None,
        table_name: str | None = None,
    ) -> list[dict[str, Any]]:
        """Lists all cached table metadata files.

        Args:
            category: Optional filter for category ('raw', 'foundations', 'products', 'catalogs').
            identifier: Optional filter for a specific module ID or dataSourceId.
            table_name: Optional filter for a specific table name.

        Returns:
            List of dictionaries containing table metadata summary attributes.
        """
        if not self.cache_dir.is_dir():
            return []

        results: list[dict[str, Any]] = []
        clean_target_cat = category.lower().strip() if category else None
        clean_target_id = identifier.lower().strip() if identifier else None
        clean_target_tbl = table_name.lower().strip() if table_name else None

        search_categories = (
            [clean_target_cat]
            if clean_target_cat and clean_target_cat in VALID_CATEGORIES
            else list(VALID_CATEGORIES)
        )

        for cat in search_categories:
            cat_dir = self.cache_dir / cat
            if not cat_dir.is_dir():
                continue

            for id_dir in sorted(cat_dir.iterdir(), key=lambda d: d.name):
                if not id_dir.is_dir():
                    continue
                cur_id = id_dir.name
                if clean_target_id and cur_id != clean_target_id:
                    continue

                for yaml_file in sorted(id_dir.glob("*.yaml")):
                    if clean_target_tbl and yaml_file.stem.lower() != clean_target_tbl:
                        continue
                    try:
                        raw_dict = yaml.safe_load(yaml_file.read_text(encoding="utf-8")) or {}
                        meta = TableMetadata.model_validate(raw_dict)
                        ext = meta.table_properties.external_table
                        lnk = meta.table_properties.linked_dataset
                        if meta.category in ("foundations", "products"):
                            source_engine = "Dataform SQL"
                        elif ext and ext.source_format:
                            if ext.source_format.upper() == "DELTA_LAKE":
                                source_engine = "Delta Sharing"
                            else:
                                source_engine = f"External ({ext.source_format})"
                        elif lnk and lnk.is_linked:
                            source_engine = f"Linked ({lnk.link_type})"
                        elif meta.source_type == "dataform_compiled_sql":
                            source_engine = "Dataform SQL"
                        else:
                            source_engine = "BigQuery"

                        results.append(
                            {
                                "category": meta.category,
                                "entry_type": meta.entry_type,
                                "identifier": meta.identifier,
                                "module_id": meta.module_id,
                                "data_source_id": meta.data_source_id,
                                "table_name": meta.table_name,
                                "project_id": meta.project_id,
                                "dataset_id": meta.dataset_id,
                                "column_count": len(meta.columns),
                                "table_type": meta.table_properties.table_type,
                                "source_engine": source_engine,
                                "storage_info": source_engine,
                                "last_synced_at": meta.last_synced_at,
                                "file_path": str(yaml_file),
                            }
                        )
                    except Exception as e:
                        logger.warning("Skipping invalid metadata file %s: %s", yaml_file, e)

        return results

    def clear_cache(
        self,
        category: str | None = None,
        identifier: str | None = None,
        table_name: str | None = None,
    ) -> int:
        """Clears cached metadata files matching the given filters.

        Args:
            category: Optional category filter.
            identifier: Optional identifier filter.
            table_name: Optional specific table name filter.

        Returns:
            Number of deleted YAML cache files.
        """
        if not self.cache_dir.is_dir():
            return 0

        cached_items = self.list_cached_tables(
            category=category, identifier=identifier, table_name=table_name
        )
        deleted_count = 0
        categories_count: dict[str, int] = {}
        for item in cached_items:
            fpath = pathlib.Path(item["file_path"])
            if fpath.exists():
                fpath.unlink()
                deleted_count += 1
                cat = item.get("category", "unknown")
                categories_count[cat] = categories_count.get(cat, 0) + 1

        # Clean up empty subdirectories
        for cat in VALID_CATEGORIES:
            cat_dir = self.cache_dir / cat
            if cat_dir.is_dir():
                for id_dir in list(cat_dir.iterdir()):
                    if id_dir.is_dir() and not any(id_dir.iterdir()):
                        id_dir.rmdir()
                if not any(cat_dir.iterdir()):
                    cat_dir.rmdir()

        # If clearing entire cache without category/identifier/table filters,
        # remove legacy origin marker file if any
        if category is None and identifier is None and table_name is None:
            legacy_marker = self.cache_dir / ".config_origin"
            if legacy_marker.exists():
                legacy_marker.unlink()

        self.log_sync_event(
            action="clear",
            scope="full"
            if not category and not identifier and not table_name
            else ("table" if table_name else ("module" if identifier else "category")),
            category=category,
            module_id=identifier,
            table_name=table_name,
            total_tables_count=deleted_count,
            categories_count=categories_count or None,
        )

        logger.debug("Cleared %d cached metadata files.", deleted_count)
        return deleted_count

    def search_metadata(
        self,
        query: str,
        category: str | None = None,
        identifier: str | None = None,
        table_name: str | None = None,
        columns_only: bool = False,
        tables_only: bool = False,
        limit: int = 50,
    ) -> list[TableSearchMatch]:
        """Performs a fast two-tier search across cached schemas for a query term.

        Args:
            query: Search query string (case-insensitive substring).
            category: Optional category filter ('raw', 'foundations', 'products', 'catalogs').
            identifier: Optional module ID or data source ID filter.
            table_name: Optional table name substring filter.
            columns_only: When True, searches column names and descriptions only.
            tables_only: When True, searches table names, descriptions, tags, and labels only.
            limit: Maximum number of table matches to return.

        Returns:
            List of TableSearchMatch objects with matching columns highlighted.
        """
        clean_q = query.strip().lower()
        if not clean_q:
            return []

        if not self.cache_dir.is_dir():
            return []

        categories = [category.lower().strip()] if category else list(VALID_CATEGORIES)
        candidate_files: list[pathlib.Path] = []
        clean_tbl_filter = table_name.lower().strip() if table_name else None

        # Tier 1: Fast raw text substring scan (< 5ms)
        for cat in categories:
            cat_dir = self.cache_dir / cat
            if not cat_dir.is_dir():
                continue

            id_dirs = (
                [cat_dir / identifier.lower().strip()] if identifier else list(cat_dir.iterdir())
            )

            for id_dir in id_dirs:
                if not id_dir.is_dir():
                    continue
                for fpath in id_dir.glob("*.yaml"):
                    if not fpath.is_file() or fpath.name.startswith("."):
                        continue
                    if clean_tbl_filter and clean_tbl_filter not in fpath.stem.lower():
                        continue
                    try:
                        raw_text = fpath.read_text(encoding="utf-8")
                        raw_lower = raw_text.lower()
                        q_parts = (
                            [part for part in clean_q.split(".") if part]
                            if "." in clean_q and not tables_only
                            else []
                        )
                        if clean_q in raw_lower or (
                            q_parts and all(part in raw_lower for part in q_parts)
                        ):
                            candidate_files.append(fpath)
                    except Exception:
                        continue

        # Tier 2: Targeted field-level match & column highlighting
        results: list[TableSearchMatch] = []
        for fpath in candidate_files:
            if len(results) >= limit:
                break
            try:
                raw_dict = yaml.safe_load(fpath.read_text(encoding="utf-8")) or {}
                meta = TableMetadata.model_validate(raw_dict)
            except Exception:
                continue

            table_matched_in: list[str] = []
            col_matches: list[ColumnSearchMatch] = []

            # Table-level matching
            if not columns_only:
                if clean_q in meta.table_name.lower():
                    table_matched_in.append("table_name")
                if meta.description and clean_q in meta.description.lower():
                    table_matched_in.append("table_description")
                if (
                    meta.table_properties.description
                    and clean_q in meta.table_properties.description.lower()
                    and "table_description" not in table_matched_in
                ):
                    table_matched_in.append("table_description")
                if meta.table_properties.tags and any(
                    clean_q in t.lower() for t in meta.table_properties.tags
                ):
                    table_matched_in.append("tags")
                if meta.labels and any(
                    clean_q in str(k).lower() or clean_q in str(v).lower()
                    for k, v in meta.labels.items()
                ):
                    table_matched_in.append("labels")

            # Column-level matching
            if not tables_only:
                _collect_matching_columns(meta.columns, clean_q, col_matches)

            # If table or any column matched, add to results
            if table_matched_in or col_matches:
                results.append(
                    TableSearchMatch(
                        category=meta.category,
                        module_id=meta.identifier,
                        table_name=meta.table_name,
                        table_type=meta.table_properties.table_type,
                        description=meta.description or meta.table_properties.description,
                        matched_in=table_matched_in,
                        matching_columns=col_matches,
                    )
                )

        return results

    def collect_foundation_queries(
        self,
        module_ids: set[str] | None = None,
        *,
        include_products: bool = False,
    ) -> dict[FoundationQueryKey, str]:
        """Collects compiled SQL queries from cached foundation (and optionally product) tables.

        Keys are 3-tuples ``(project_id_lower, dataset_id_lower, table_name_lower)`` so identically
        named tables across distinct projects or datasets never overwrite each other.
        """
        queries: dict[FoundationQueryKey, str] = {}
        categories = ("foundations", "products") if include_products else ("foundations",)
        for cat in categories:
            for entry in self.list_cached_tables(category=cat):
                if module_ids is not None and entry["identifier"] not in module_ids:
                    continue
                meta = self.get_table_metadata(
                    entry["identifier"], entry["table_name"], category=cat
                )
                if meta and meta.compiled_query:
                    key: FoundationQueryKey = (
                        (meta.project_id or "").lower(),
                        (meta.dataset_id or "").lower(),
                        meta.table_name.lower(),
                    )
                    queries[key] = meta.compiled_query
        return queries


def collect_foundation_queries(
    manager: MetadataManager,
    module_ids: set[str] | None = None,
    *,
    include_products: bool = False,
) -> dict[FoundationQueryKey, str]:
    """Module-level convenience wrapper around ``MetadataManager.collect_foundation_queries``."""
    return manager.collect_foundation_queries(
        module_ids=module_ids,
        include_products=include_products,
    )

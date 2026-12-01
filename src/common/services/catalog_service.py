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

"""Lazy, memoized online service for resolving BigLake Delta Sharing and Analytics Hub catalogs."""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any, NamedTuple

from common.errors import CortexConfigError

if TYPE_CHECKING:
    from common.clients.lakehouse import BigLakeDeltaSharingClient
from common.schemas.config_schema import (
    AnalyticsHubCatalogConfig,
    BaseCatalogConfig,
    LakehouseCatalogConfig,
)
from common.schemas.protocols import TableSettingsProtocol
from common.schemas.workspace_schema import ResolvedCatalog
from common.utils.id_utils import sanitize_bq_identifier

logger = logging.getLogger(__name__)


class CatalogTableMetadata(NamedTuple):
    """Normalized metadata for a physical table discovered in an external catalog."""

    catalog_project: str
    internal_catalog_id: str
    physical_catalog_id: str
    share_name: str
    schema_name: str
    table_name: str


class ResolvedCatalogSchema(NamedTuple):
    """Resolved physical and logical coordinates for a catalog schema."""

    project_id: str
    internal_catalog_id: str
    physical_catalog_id: str
    share_id: str
    schema_name: str
    catalog_type: str = "lakehouse_delta_share"

    @property
    def physical_dataset_id(self) -> str:
        """Returns the physical dataset ID for Dataform and BigQuery."""
        if self.catalog_type == "analytics_hub":
            return self.schema_name
        return f"{self.physical_catalog_id}.{self.share_id}.{self.schema_name}"


class CatalogService:
    """Single-instance lazy memoized resolver for Lakehouse & Analytics Hub catalogs."""

    def __init__(
        self,
        catalogs: Sequence[ResolvedCatalog | BaseCatalogConfig],
        *,
        lakehouse_client: BigLakeDeltaSharingClient | None = None,
        bq_client: Any = None,
    ) -> None:
        normalized: list[ResolvedCatalog | BaseCatalogConfig] = []
        for entry in catalogs:
            if getattr(entry, "enabled", True):
                normalized.append(entry)
        self._entries = normalized
        self._lakehouse_client = lakehouse_client
        self._bq_client = bq_client

        self._metadata_cache: list[CatalogTableMetadata] | None = None
        self._by_catalog_id: dict[str, list[CatalogTableMetadata]] | None = None
        self._virtual_module_map: dict[str, set[str]] | None = None
        self._catalog_schema_shares: (
            dict[tuple[str, str], dict[str, ResolvedCatalogSchema]] | None
        ) = None
        self._resolved_map_by_3part: dict[tuple[str, str, str], ResolvedCatalogSchema] | None = None
        self._analytics_hub_schemas: dict[str, ResolvedCatalogSchema] | None = None

    @property
    def lakehouse_client(self) -> BigLakeDeltaSharingClient:
        """Lazily initializes the BigLake Delta Sharing REST client."""
        if self._lakehouse_client is None:
            from common.clients.lakehouse import BigLakeDeltaSharingClient

            self._lakehouse_client = BigLakeDeltaSharingClient()
        return self._lakehouse_client

    def _list_analytics_hub_tables(self, project_id: str, dataset_id: str) -> Sequence[Any]:
        """Lists tables in an Analytics Hub dataset via BigQueryManager or injected client."""
        from common.clients.bq.bigquery import BigQueryManager

        dataset_ref = f"{project_id}.{dataset_id}"
        if self._bq_client is None:
            return list(BigQueryManager().get_client(project_id).list_tables(dataset_ref))
        if isinstance(self._bq_client, BigQueryManager):
            return list(self._bq_client.get_client(project_id).list_tables(dataset_ref))
        return list(self._bq_client.list_tables(dataset_ref))

    @staticmethod
    def _unwrap_config(entry: ResolvedCatalog | BaseCatalogConfig) -> BaseCatalogConfig:
        if isinstance(entry, ResolvedCatalog):
            return entry.config
        return entry

    @staticmethod
    def _get_whitelisted_tables(entry: ResolvedCatalog | BaseCatalogConfig) -> set[str] | None:
        """Returns lowercase whitelisted table names when catalog table settings are configured."""
        cfg = entry.config if isinstance(entry, ResolvedCatalog) else entry
        ts: TableSettingsProtocol | None = None
        variants_map: Mapping[str, str] = {}

        if isinstance(entry, ResolvedCatalog) and entry.table_settings is not None:
            ts = entry.table_settings
            variants_map = entry.variants
        elif (
            isinstance(cfg, (LakehouseCatalogConfig, AnalyticsHubCatalogConfig))
            and cfg.inline_table_settings is not None
        ):
            ts = cfg.inline_table_settings
            variants_map = cfg.variants or {}

        if ts is None:
            return None

        is_analytics_hub = (
            isinstance(cfg, AnalyticsHubCatalogConfig)
            or getattr(cfg, "type", None) == "analytics_hub"
        )
        lowercase = not is_analytics_hub

        if variants_map:
            raw_enabled: set[str] = set()
            for v in variants_map.values():
                raw_enabled |= ts.get_enabled_tables(version=v, lowercase=lowercase)
        else:
            raw_enabled = ts.get_enabled_tables(version=None, lowercase=lowercase)

        if is_analytics_hub:
            return set(raw_enabled)
        return {w.lower() for w in raw_enabled} | {
            sanitize_bq_identifier(w).lower() for w in raw_enabled
        }

    def fetch_all_metadata(self, *, force_refresh: bool = False) -> Sequence[CatalogTableMetadata]:
        """Fetches and memoizes normalized metadata across all enabled catalogs at most once."""
        if self._metadata_cache is not None and not force_refresh:
            return self._metadata_cache

        records: list[CatalogTableMetadata] = []
        by_catalog: dict[str, list[CatalogTableMetadata]] = {}
        vmap: dict[str, set[str]] = {}
        schema_shares: dict[tuple[str, str], dict[str, ResolvedCatalogSchema]] = {}
        resolved_schemas_by_3part: dict[tuple[str, str, str], ResolvedCatalogSchema] = {}
        analytics_hub_schemas: dict[str, ResolvedCatalogSchema] = {}

        for entry in self._entries:
            catalog = self._unwrap_config(entry)
            internal_id = str(catalog.id)
            cat_type = str(getattr(catalog, "type", "lakehouse_delta_share"))
            by_catalog.setdefault(internal_id, [])

            if isinstance(catalog, AnalyticsHubCatalogConfig) or cat_type == "analytics_hub":
                logger.info(
                    "Resolving metadata for Analytics Hub catalog '%s'",
                    internal_id,
                )
                ah_conn = catalog.connection_settings
                project_id = ah_conn.project_id
                dataset_id = ah_conn.dataset_id

                whitelisted = self._get_whitelisted_tables(entry)
                if whitelisted is not None:
                    enabled_tables = sorted(
                        whitelisted,
                        key=lambda name: (name.lower(), name),
                    )
                else:
                    raw_tbls = self._list_analytics_hub_tables(project_id, dataset_id)
                    enabled_tables = sorted(
                        {str(t.table_id) for t in raw_tbls if getattr(t, "table_id", None)},
                        key=lambda name: (name.lower(), name),
                    )

                resolved = ResolvedCatalogSchema(
                    project_id=project_id,
                    internal_catalog_id=internal_id,
                    physical_catalog_id=project_id,
                    share_id=dataset_id,
                    schema_name=dataset_id,
                    catalog_type="analytics_hub",
                )

                vmap.setdefault(internal_id, set()).update({t.lower() for t in enabled_tables})
                analytics_hub_schemas[internal_id] = resolved
                ds_key = f"{internal_id}.{sanitize_bq_identifier(dataset_id.lower())}"
                analytics_hub_schemas[ds_key] = resolved
                analytics_hub_schemas[f"{internal_id}.{dataset_id.lower()}"] = resolved

                for table_name in enabled_tables:
                    tbl_clean = table_name.lower()
                    rec = CatalogTableMetadata(
                        catalog_project=project_id,
                        internal_catalog_id=internal_id,
                        physical_catalog_id=project_id,
                        share_name=dataset_id,
                        schema_name=dataset_id,
                        table_name=table_name,
                    )
                    records.append(rec)
                    by_catalog[internal_id].append(rec)

                    mod_2part = f"{internal_id}.{tbl_clean}"
                    vmap.setdefault(mod_2part, set()).add(tbl_clean)
                    analytics_hub_schemas[mod_2part] = resolved
                    sanitized_tbl = sanitize_bq_identifier(tbl_clean).lower()
                    if sanitized_tbl != tbl_clean:
                        sanitized_2part = f"{internal_id}.{sanitized_tbl}"
                        vmap.setdefault(sanitized_2part, set()).add(tbl_clean)
                        analytics_hub_schemas[sanitized_2part] = resolved
                continue

            if not isinstance(catalog, LakehouseCatalogConfig):
                continue

            lh_conn = catalog.connection_settings
            project_id = lh_conn.project_id
            physical_catalog_id = lh_conn.catalog_id
            whitelisted = self._get_whitelisted_tables(entry)

            logger.info("Discovering external tables for catalog '%s'", internal_id)
            for share_cfg in lh_conn.shares:
                raw_share_id = share_cfg.share_id
                sanitized_share_id = share_cfg.sanitized_share_id
                schemas = self.lakehouse_client.list_schemas(
                    project=project_id,
                    catalog=physical_catalog_id,
                    share=raw_share_id,
                )
                for schema_item in schemas:
                    raw_schema_name = str(schema_item.get("name", ""))
                    if "/" in raw_schema_name:
                        raw_schema_name = raw_schema_name.split("/")[-1]
                    if not raw_schema_name:
                        continue
                    sanitized_schema_name = sanitize_bq_identifier(raw_schema_name.lower())

                    resolved = ResolvedCatalogSchema(
                        project_id=project_id,
                        internal_catalog_id=internal_id,
                        physical_catalog_id=physical_catalog_id,
                        share_id=sanitized_share_id,
                        schema_name=sanitized_schema_name,
                        catalog_type="lakehouse_delta_share",
                    )

                    schema_shares.setdefault((internal_id, sanitized_schema_name), {})[
                        sanitized_share_id
                    ] = resolved

                    key_3part = (internal_id, sanitized_share_id, sanitized_schema_name)
                    if key_3part in resolved_schemas_by_3part:
                        raise CortexConfigError(
                            f"Identifier collision detected in catalog '{internal_id}'. "
                            f"Multiple schemas mapped to the same sanitized identifier: "
                            f"'{sanitized_share_id}.{sanitized_schema_name}'."
                        )
                    resolved_schemas_by_3part[key_3part] = resolved

                    mod_3part = f"{internal_id}.{sanitized_share_id}.{sanitized_schema_name}"
                    vmap.setdefault(mod_3part, set())

                    tables = self.lakehouse_client.list_tables(
                        project=project_id,
                        catalog=physical_catalog_id,
                        share=raw_share_id,
                        schema_id=raw_schema_name,
                    )
                    for table_item in tables:
                        table_name = str(table_item.get("name", ""))
                        if "/" in table_name:
                            table_name = table_name.split("/")[-1]
                        if not table_name:
                            continue
                        raw_table_lower = table_name.lower()
                        table_name_lower = sanitize_bq_identifier(raw_table_lower)
                        if (
                            whitelisted is not None
                            and table_name_lower not in whitelisted
                            and raw_table_lower not in whitelisted
                        ):
                            continue

                        rec = CatalogTableMetadata(
                            catalog_project=project_id,
                            internal_catalog_id=internal_id,
                            physical_catalog_id=physical_catalog_id,
                            share_name=sanitized_share_id,
                            schema_name=sanitized_schema_name,
                            table_name=table_name_lower,
                        )
                        records.append(rec)
                        by_catalog[internal_id].append(rec)
                        vmap[mod_3part].add(table_name_lower)

        self._metadata_cache = records
        self._by_catalog_id = by_catalog
        self._virtual_module_map = vmap
        self._catalog_schema_shares = schema_shares
        self._resolved_map_by_3part = resolved_schemas_by_3part
        self._analytics_hub_schemas = analytics_hub_schemas
        return self._metadata_cache

    def get_records_for_catalog(self, catalog_id: str) -> Sequence[CatalogTableMetadata]:
        """Returns memoized ``CatalogTableMetadata`` records belonging to ``catalog_id``."""
        self.fetch_all_metadata()
        assert self._by_catalog_id is not None
        return list(self._by_catalog_id.get(catalog_id, ()))

    def has_schema(self, dep_binding: str) -> bool:
        """Returns True if ``dep_binding`` resolves to a known catalog schema."""
        return self.resolve_catalog_schema(dep_binding) is not None

    def resolve_catalog_schema(self, dep_binding: str) -> ResolvedCatalogSchema | None:
        """Resolves a 1-part, 2-part, or 3-part catalog dependency binding."""
        self.fetch_all_metadata()
        assert self._catalog_schema_shares is not None
        assert self._resolved_map_by_3part is not None
        assert self._analytics_hub_schemas is not None

        parts = dep_binding.split(".")
        if len(parts) == 1:
            return self._analytics_hub_schemas.get(parts[0])
        if len(parts) == 2:
            internal_id = parts[0]
            sub_name = sanitize_bq_identifier(parts[1].lower())
            key_2part = f"{internal_id}.{sub_name}"
            if key_2part in self._analytics_hub_schemas:
                return self._analytics_hub_schemas[key_2part]
            raw_2part = f"{internal_id}.{parts[1].lower()}"
            if raw_2part in self._analytics_hub_schemas:
                return self._analytics_hub_schemas[raw_2part]
            if internal_id in self._analytics_hub_schemas:
                return None

            shares_dict = self._catalog_schema_shares.get((internal_id, sub_name), {})
            if not shares_dict:
                return None
            if len(shares_dict) > 1:
                shares_list = sorted(shares_dict.keys())
                sample_share = shares_list[0]
                raise CortexConfigError(
                    f"Schema '{sub_name}' in catalog '{internal_id}' is ambiguous as"
                    f" it exists in multiple shares: {shares_list}.",
                    hint=(
                        "Please use the 3-part syntax"
                        " '<internalCatalogId>.<shareId>.<schemaName>'"
                        f" (e.g., '{internal_id}.{sample_share}.{sub_name}') in"
                        " dependencyBindings to disambiguate."
                    ),
                )
            return next(iter(shares_dict.values()))
        if len(parts) == 3:
            internal_id = parts[0]
            share_id = sanitize_bq_identifier(parts[1])
            schema_name = sanitize_bq_identifier(parts[2].lower())
            exact = self._resolved_map_by_3part.get((internal_id, share_id, schema_name))
            if exact is not None:
                return exact
            share_lower = share_id.lower()
            matches = [
                res
                for (cid, sid, sname), res in self._resolved_map_by_3part.items()
                if cid == internal_id and sid.lower() == share_lower and sname == schema_name
            ]
            if len(matches) > 1:
                shares_list = sorted(m.share_id for m in matches)
                raise CortexConfigError(
                    f"Share '{parts[1]}' in catalog '{internal_id}' is ambiguous across "
                    f"case-insensitive shares: {shares_list}."
                )
            return matches[0] if matches else None
        return None

    def get_tables_for_module(self, dep_binding: str) -> set[str]:
        """Returns physical lowercase table names available for ``dep_binding``."""
        self.fetch_all_metadata()
        assert self._virtual_module_map is not None
        dep_binding = dep_binding.strip()
        if dep_binding in self._virtual_module_map:
            return set(self._virtual_module_map[dep_binding])
        if dep_binding.count(".") == 1:
            cat_id, tbl_part = dep_binding.split(".", 1)
            tbl_lower = tbl_part.strip().lower()
            raw_2part = f"{cat_id}.{tbl_lower}"
            if raw_2part in self._virtual_module_map:
                return set(self._virtual_module_map[raw_2part])
            sanitized_2part = f"{cat_id}.{sanitize_bq_identifier(tbl_lower).lower()}"
            if sanitized_2part in self._virtual_module_map:
                return set(self._virtual_module_map[sanitized_2part])

        resolved = self.resolve_catalog_schema(dep_binding)
        if resolved is not None:
            if resolved.catalog_type == "analytics_hub":
                return set(self._virtual_module_map.get(resolved.internal_catalog_id, set()))
            mod_3part = f"{resolved.internal_catalog_id}.{resolved.share_id}.{resolved.schema_name}"
            return set(self._virtual_module_map.get(mod_3part, set()))
        return set()

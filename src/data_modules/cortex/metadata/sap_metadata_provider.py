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

"""Provides metadata retrieval functionality for SAP BigQuery source tables."""

import logging
from collections.abc import Iterable, Mapping
from typing import Any

from google.api_core import exceptions as google_exceptions
from google.cloud import bigquery

from common.sdk import CortexBuildError, MetadataProvider

logger = logging.getLogger(__name__)

# DD03L primary key (TABNAME, FIELDNAME, AS4LOCAL, AS4VERS, POSITION).
_DD03L_KEY_COLUMNS = ("tabname", "fieldname", "as4local", "as4vers", "position")
# DD03L table names tried when INFORMATION_SCHEMA does not reveal the physical name.
_DD03L_TABLE_NAMES = ("dd03l", "DD03L")
# Version with empty/NULL normalized to the current version '0000'.
_AS4VERS_NORMALIZED = "IFNULL(NULLIF(TRIM(as4vers), ''), '0000')"


def build_dd03l_key_query(
    table_ref: str,
    available_columns: Iterable[str],
    bq_table_name: str,
    bq_field_name: str,
    table_filter: str | None = None,
) -> str:
    """Builds the query that reads key fields from the current, active state of DD03L.

    A replicated DD03L can be append-only (SLT/CDC): every insert, update and delete of a
    DD03L row lands as a new record. Activating a table in SAP deletes and re-inserts its
    DD03L rows, and SLT delete records carry a blank ``KEYFLAG``. Reading every row with
    ``KEYFLAG = 'X'`` therefore returns duplicate keys, keys of removed fields and keys of
    inactive versions. This query only reads the latest record per DD03L key, drops deleted
    records and inactive versions, and returns each key field once in table position order.

    Every replication column is optional and only used when present, so a full-load
    (non-CDC) DD03L snapshot without ``recordstamp``/``operation_flag``/``is_deleted`` works.

    Args:
        table_ref: Fully qualified DD03L table reference (``project.dataset.table``).
        available_columns: Physical column names of the DD03L table (any case).
        bq_table_name: SQL expression mapping ``tabname`` to the BigQuery table name.
        bq_field_name: SQL expression mapping ``fieldname`` to the BigQuery column name.
        table_filter: Optional SQL condition restricting the tables (applied before dedup).

    Returns:
        GoogleSQL returning ``tabname`` and ``fieldname`` rows.
    """
    columns = {column.lower() for column in available_columns}

    inner_where = ["NOT STARTS_WITH(fieldname, '.')"]
    if "as4local" in columns:
        inner_where.append("as4local = 'A'")
    if "as4vers" in columns:
        # Some replications leave the version empty instead of '0000'.
        inner_where.append(f"{_AS4VERS_NORMALIZED} = '0000'")
    if table_filter:
        inner_where.append(table_filter)

    inner_select = [f"{bq_table_name} AS bq_tabname", f"{bq_field_name} AS bq_fieldname", "keyflag"]
    inner_select += [
        c for c in ("position", "operation_flag", "is_deleted", "datatype", "leng") if c in columns
    ]

    qualify = ""
    if "recordstamp" in columns:
        # The version is normalized like in the filter above, so records with an empty and a
        # '0000' version of the same DD03L row land in one partition.
        partition = [
            _AS4VERS_NORMALIZED if c == "as4vers" else c
            for c in _DD03L_KEY_COLUMNS
            if c in ("tabname", "fieldname") or c in columns
        ]
        order = ["recordstamp DESC"]
        # Active wins on equal timestamps: a reactivation can emit a delete and an insert of
        # the same DD03L row with one timestamp, and the row exists afterwards.
        if "operation_flag" in columns:
            order.append("IF(IFNULL(operation_flag, '') = 'D', 0, 1) DESC")
        if "is_deleted" in columns:
            order.append("IF(IFNULL(is_deleted, FALSE), 0, 1) DESC")
        if "operation_flag" in columns:
            # Deterministic order among the remaining active records of one timestamp
            # (otherwise ROW_NUMBER() depends on the scan order): update > insert > load.
            order.append(
                "CASE IFNULL(operation_flag, '') WHEN 'U' THEN 3 WHEN 'I' THEN 2 WHEN 'L' THEN 1"
                " ELSE 0 END DESC"
            )
        qualify = (
            f"\n  QUALIFY ROW_NUMBER() OVER (PARTITION BY {', '.join(partition)}"
            f" ORDER BY {', '.join(order)}) = 1"
        )

    # Key and delete filters must run after the dedup: SLT delete records have a blank
    # KEYFLAG, so filtering them earlier would keep the outdated key record.
    outer_where = ["(keyflag = 'X' OR keyflag = 'TRUE')"]
    if "operation_flag" in columns:
        outer_where.append("IFNULL(operation_flag, '') != 'D'")
    if "is_deleted" in columns:
        outer_where.append("NOT IFNULL(is_deleted, FALSE)")

    if "position" in columns:
        outer_select = ["bq_tabname AS tabname", "bq_fieldname AS fieldname"]
        if "datatype" in columns:
            outer_select.append("MAX(datatype) AS datatype")
        if "leng" in columns:
            outer_select.append("MAX(SAFE_CAST(leng AS INT64)) AS leng")
        select = f"SELECT {', '.join(outer_select)}"
        tail = "GROUP BY 1, 2\nORDER BY 1, MIN(SAFE_CAST(position AS INT64)), 2"
    else:
        outer_select = ["bq_tabname AS tabname", "bq_fieldname AS fieldname"]
        if "datatype" in columns:
            outer_select.append("datatype")
        if "leng" in columns:
            outer_select.append("SAFE_CAST(leng AS INT64) AS leng")
        select = f"SELECT DISTINCT {', '.join(outer_select)}"
        tail = "ORDER BY 1, 2"

    return (
        f"{select}\n"
        f"FROM (\n"
        f"  SELECT {', '.join(inner_select)}\n"
        f"  FROM `{table_ref}`\n"
        f"  WHERE {' AND '.join(inner_where)}{qualify}\n"
        f")\n"
        f"WHERE {' AND '.join(outer_where)}\n"
        f"{tail}"
    )


class BigQueryMetadataProvider(MetadataProvider):
    """Provider for retrieving table schemas and primary keys from BigQuery."""

    def __init__(
        self,
        project_id: str,
        dataset_id: str,
        tables: list[str] | dict[str, str] | list[tuple[str, str]] | None = None,
        client: bigquery.Client | None = None,
    ):
        if client:
            self.client = client
        else:
            self.client = bigquery.Client()
        self.project_id = project_id
        self.dataset_id = dataset_id

        self.physical_tables: list[str] = []
        self.sap_tables: list[str] = []
        self.physical_to_sap: dict[str, str] = {}

        if tables:
            if isinstance(tables, dict):
                for phys, sap in tables.items():
                    p_upper = phys.upper()
                    s_upper = (sap or phys).upper()
                    self.physical_tables.append(p_upper)
                    self.sap_tables.append(s_upper)
                    self.physical_to_sap[p_upper] = s_upper
            elif isinstance(tables, list):
                for item in tables:
                    if isinstance(item, (tuple, list)) and len(item) == 2:
                        phys, sap = item
                        p_upper = phys.upper()
                        s_upper = (sap or phys).upper()
                        self.physical_tables.append(p_upper)
                        self.sap_tables.append(s_upper)
                        self.physical_to_sap[p_upper] = s_upper
                    elif isinstance(item, str):
                        t_upper = item.upper()
                        self.physical_tables.append(t_upper)
                        self.sap_tables.append(t_upper)
                        self.physical_to_sap[t_upper] = t_upper

        self.table_columns: dict[str, list[str]] = {}
        self.table_column_types: dict[str, dict[str, str]] = {}
        self.table_pks: dict[str, list[str]] = {}
        self.table_pk_ddic_meta: dict[str, dict[str, tuple[str, int | None]]] = {}
        # Physical DD03L columns (lower case) of the DD03L table used for the key lookup.
        self.dd03l_columns: set[str] = set()
        # Probed DD03L columns per exact physical table name (BigQuery names are
        # case-sensitive, so 'dd03l' and 'DD03L' can both exist with different schemas).
        self._dd03l_columns_by_table: dict[str, set[str]] = {}

    def fetch(self):
        """Fetches schema and primary keys from BigQuery concurrently."""
        logger.info("Fetching metadata from %s.%s...", self.project_id, self.dataset_id)

        # Custom tables and fields in SAP have the prefix "/NAMESPACE/",
        # which are renamed to "NAMESPACE_" (or other character, per SLT settings)
        # when replicated to BigQuery, but retain their original naming in DD03L
        # table. So we need to mirror the replacement logic in the query to
        # get records for such tables.
        #
        # For example, "/OPT/Z_TABLE" is replicated to "OPT_Z_TABLE" in BigQuery.
        replace_char = "_"
        sap_naming_replace_logic = (
            "REPLACE("
            '  IF(SUBSTR({FIELD}, 1, 1) = "/", SUBSTR({FIELD}, 2), {FIELD}),'
            '  "/",'
            f'  "{replace_char}"'
            ")"
        )
        bq_field_name = sap_naming_replace_logic.format(FIELD="fieldname")
        bq_table_name = sap_naming_replace_logic.format(FIELD="tabname")

        # 1. Fetch Columns and Types
        table_filter = ""
        table_filter_dd03l = ""
        # DD03L columns are probed in the same INFORMATION_SCHEMA query, so the key query
        # only references replication columns that exist (no extra BigQuery query).
        include_dd03l_columns = bool(self.physical_tables) and "DD03L" not in self.physical_tables
        if self.physical_tables:
            formatted_tables = ", ".join([f"'{t}'" for t in self.physical_tables])
            table_filter = f" WHERE UPPER(table_name) IN ({formatted_tables})"
            if include_dd03l_columns:
                table_filter += " OR UPPER(table_name) = 'DD03L'"

        if self.sap_tables:
            formatted_sap_tables = ", ".join([f"'{t}'" for t in self.sap_tables])
            table_filter_dd03l = f"UPPER({bq_table_name}) IN ({formatted_sap_tables})"

        schema_query = f"""
            SELECT table_name, column_name, data_type
            FROM `{self.project_id}.{self.dataset_id}.INFORMATION_SCHEMA.COLUMNS`
            {table_filter}
        """

        # 2. Fetch Keys from DD03L (built after the schema probe).
        def dd03l_key_query(table: str, columns: set[str]) -> str:
            return build_dd03l_key_query(
                f"{self.project_id}.{self.dataset_id}.{table}",
                columns,
                bq_table_name,
                bq_field_name,
                table_filter_dd03l,
            )

        schema_fetched = False

        def fetch_schema():
            nonlocal schema_fetched
            try:
                results = self.client.query(schema_query).result()
                for row in results:
                    t = row["table_name"].upper()
                    c = row["column_name"].lower()
                    d_type = row["data_type"].upper()
                    if t == "DD03L":
                        self._dd03l_columns_by_table.setdefault(row["table_name"], set()).add(c)
                        if include_dd03l_columns:
                            continue
                    if t not in self.table_columns:
                        self.table_columns[t] = []
                        self.table_column_types[t] = {}
                    if c not in self.table_columns[t]:
                        self.table_columns[t].append(c)
                    self.table_column_types[t][c] = d_type
                logger.info(
                    "Fetched %s schema columns across %d tables from INFORMATION_SCHEMA.",
                    getattr(results, "total_rows", "unknown number of"),
                    len(self.table_columns),
                )
                schema_fetched = True
            except google_exceptions.GoogleAPIError as e:
                logger.warning("Failed to fetch schema from Information Schema: %s", e)

        def probe_dd03l_table_schemas() -> None:
            """Reads the DD03L columns from the table metadata when INFORMATION_SCHEMA failed."""
            for name in _DD03L_TABLE_NAMES:
                try:
                    schema = self.client.get_table(
                        f"{self.project_id}.{self.dataset_id}.{name}"
                    ).schema
                except google_exceptions.NotFound:
                    continue
                except google_exceptions.GoogleAPIError as e:
                    logger.warning("Failed to read the schema of %s: %s", name, e)
                    continue
                self._dd03l_columns_by_table[name] = {field.name.lower() for field in schema}
            if not self._dd03l_columns_by_table:
                logger.warning(
                    "Could not determine the DD03L columns in %s.%s. Primary keys are read "
                    "without the active-version, latest-record and delete filters.",
                    self.project_id,
                    self.dataset_id,
                )

        def dd03l_candidates() -> list[str]:
            """Returns DD03L table names to query: the probed physical name first."""

            def preference(name: str) -> tuple[int, str]:
                # Lowercase 'dd03l' first (as before), then 'DD03L', then other casings.
                if name in _DD03L_TABLE_NAMES:
                    return _DD03L_TABLE_NAMES.index(name), name
                return len(_DD03L_TABLE_NAMES), name

            selected = sorted(self._dd03l_columns_by_table, key=preference)[:1]
            return selected + [n for n in _DD03L_TABLE_NAMES if n not in selected]

        def fetch_pks():
            if not schema_fetched:
                probe_dd03l_table_schemas()
            results: list[Any] | None = None
            for table in dd03l_candidates():
                columns = self._dd03l_columns_by_table.get(table, set())
                try:
                    results = list(self.client.query(dd03l_key_query(table, columns)).result())
                except google_exceptions.NotFound:
                    logger.info("DD03L table '%s' not found. Trying the next candidate...", table)
                    continue
                self.dd03l_columns = columns
                logger.info(
                    "Fetched %d primary key records from DD03L table '%s'.", len(results), table
                )
                break
            if results is None:
                raise CortexBuildError(
                    f"Neither lowercase 'dd03l' nor uppercase 'DD03L' tables "
                    f"were found in dataset '{self.project_id}.{self.dataset_id}'.",
                    hint=(
                        "Ensure the SAP replication process has successfully copied "
                        "the DD03L metadata table to your source dataset."
                    ),
                )

            for row in results:
                t = row["tabname"].upper()
                c = row["fieldname"].lower()
                if t not in self.table_pks:
                    self.table_pks[t] = []
                if c not in self.table_pks[t]:
                    self.table_pks[t].append(c)

                raw_dtype = _row_get(row, "datatype")
                dtype = str(raw_dtype).strip().upper() if raw_dtype is not None else ""
                if dtype:
                    raw_leng = _row_get(row, "leng")
                    length: int | None = None
                    if raw_leng is not None and not isinstance(raw_leng, bool):
                        try:
                            parsed_leng = int(str(raw_leng).strip())
                        except (TypeError, ValueError):
                            parsed_leng = 0
                        if parsed_leng > 0:
                            length = parsed_leng
                    table_meta = self.table_pk_ddic_meta.setdefault(t, {})
                    if c not in table_meta:
                        table_meta[c] = (dtype, length)
                    elif table_meta[c][1] is None and length is not None:
                        table_meta[c] = (table_meta[c][0], length)
            logger.info(
                "Loaded primary key definitions for %d tables from DD03L.",
                len(self.table_pks),
            )

        fetch_schema()
        fetch_pks()

    def get_schema_and_keys(
        self,
        project_id: str,
        dataset_id: str,
        table: str,
        is_cdc: bool = True,
        sap_table: str | None = None,
        keys_override: list[str] | None = None,
        **kwargs: Any,
    ) -> tuple[list[str], list[str], dict[str, str]]:
        """Returns ``(columns, primary_keys, column_types)`` for an SAP table.

        Keys configured on the table's source (``keys_override``) take precedence over the
        key fields recorded in DD03L. A CDC table without any key is an error; a non-CDC
        table may have none.
        """
        t = table.upper()
        sap_t = sap_table.upper() if sap_table else self.physical_to_sap.get(t, t)

        columns = self.table_columns.get(t, [])
        column_types = self.table_column_types.get(t, {})
        # Column and DD03L key names are held in lower case; configured keys follow suit.
        pks = (
            [key.lower() for key in keys_override]
            if keys_override
            else self.table_pks.get(sap_t, [])
        )

        if not columns:
            columns = ["mandt", "recordstamp", "operation_flag"]
            column_types = {
                "mandt": "STRING",
                "recordstamp": "TIMESTAMP",
                "operation_flag": "STRING",
            }

        if not pks and is_cdc:
            raise CortexBuildError(
                f"Could not determine primary keys for table '{sap_t}' in "
                f"'{project_id}.{dataset_id}'.",
                hint=(
                    "Ensure DD03L is populated correctly and the table has key fields defined, "
                    "or configure 'keys: [...]' on the table's source in table settings. The "
                    "builder requires primary keys to generate incremental merge scripts."
                ),
            )

        return columns, pks, column_types

    def get_key_field_metadata(
        self,
        table: str,
        sap_table: str | None = None,
        **kwargs: Any,
    ) -> dict[str, dict[str, Any]] | None:
        """Returns DD03L ``datatype`` and optional ``length`` per primary key for ``table``.

        Returns ``None`` when ``DD03L.datatype`` was not available in the probed DD03L schema.
        """
        del kwargs
        t = table.upper()
        sap_t = sap_table.upper() if sap_table else self.physical_to_sap.get(t, t)
        if "datatype" not in self.dd03l_columns and sap_t not in self.table_pk_ddic_meta:
            return None
        meta = self.table_pk_ddic_meta.get(sap_t, {})
        return {
            col: {"datatype": dtype, **({"length": length} if length is not None else {})}
            for col, (dtype, length) in meta.items()
        }


def _row_get(row: Any, key: str) -> Any:
    """Safely extracts ``key`` from dict, ``bigquery.Row``, or ``sqlite3.Row``."""
    if isinstance(row, Mapping):
        return row.get(key)
    try:
        return row[key]
    except (KeyError, IndexError, TypeError):
        return None

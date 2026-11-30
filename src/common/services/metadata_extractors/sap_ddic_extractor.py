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

"""SAP Data Dictionary (DDIC) metadata source for raw SAP tables.

Reads the replicated SAP DDIC tables from the SAP raw dataset (the ``data.datasets`` entry that
the SAP foundation module uses as ``dataSourceId``) and merges keys, field texts and SAP
attributes into cached raw :class:`TableMetadata` entries.

DDIC tables used (looked up case-insensitively in the raw dataset):

============  ========  ===============================================================
Table         Needed    Provides / lost when missing
============  ========  ===============================================================
``DD03L``     required  Fields, key flags, position, ABAP type, length, decimals, data
                        element, domain, check table, reference table/field. Without it
                        no DDIC metadata is added at all.
``DD04T``     optional  Data element texts (field descriptions and labels).
``DD03T``     optional  Field texts for fields without a data element.
``DD01L``     optional  Domain conversion exits.
``DD07L``     optional  Domain fixed values.
``DD07T``     optional  Domain fixed value texts.
``DD02L``     optional  Table class and delivery class.
``DD02T``     optional  Table descriptions.
``DD08L``     optional  Foreign keys: check table, cardinality, foreign key type.
``DD05S``     optional  Foreign key field assignments (the join condition). Needs DD08L.
                        Without it only the check table of each foreign key is known.
============  ========  ===============================================================

Only active (``as4local = 'A'``) entries of the current version (``as4vers = '0000'`` or empty)
are read.
Replicated CDC tables are reduced to the latest record per DDIC key (``recordstamp``) and
deleted records (``is_deleted`` / ``operation_flag = 'D'``) are dropped.

Texts: English (``E``) when a non-empty English text exists, otherwise the first language (by
language key) that has a text. The language used is stored as ``textLanguage``.
"""

from __future__ import annotations

import dataclasses
import datetime
import logging
import re
from collections.abc import Iterable, Sequence
from typing import Any

from google.cloud import bigquery

from common.schemas.metadata_schema import (
    ColumnMetadata,
    SapDomainValue,
    SapFieldInfo,
    SapFieldLabels,
    SapForeignKey,
    SapForeignKeyField,
    SapTableInfo,
    TableMetadata,
    TableOrigin,
    TableProperties,
)
from common.schemas.protocols import FoundationTableSettingsProtocol
from common.schemas.workspace_schema import ResolvedFoundationModule, ResolvedWorkspace

logger = logging.getLogger(__name__)

REQUIRED_DDIC_TABLES: tuple[str, ...] = ("dd03l",)
OPTIONAL_DDIC_TABLES: dict[str, str] = {
    "dd04t": "field descriptions and labels",
    "dd03t": "texts for fields without a data element",
    "dd01l": "conversion exits",
    "dd07l": "domain values",
    "dd07t": "domain value texts",
    "dd02l": "table class and delivery class",
    "dd02t": "table descriptions",
    "dd08l": "foreign keys",
    "dd05s": "foreign key field assignments (join conditions)",
}
ALL_DDIC_TABLES: tuple[str, ...] = REQUIRED_DDIC_TABLES + tuple(OPTIONAL_DDIC_TABLES)

# DDIC key columns per table, used to keep the latest CDC record per key.
_DDIC_KEYS: dict[str, tuple[str, ...]] = {
    "dd03l": ("tabname", "fieldname", "as4local", "as4vers", "position"),
    "dd04t": ("rollname", "ddlanguage", "as4local", "as4vers"),
    "dd03t": ("tabname", "ddlanguage", "as4local", "fieldname"),
    "dd01l": ("domname", "as4local", "as4vers"),
    "dd07l": ("domname", "as4local", "valpos", "as4vers"),
    "dd07t": ("domname", "ddlanguage", "as4local", "valpos", "as4vers"),
    "dd02l": ("tabname", "as4local", "as4vers"),
    "dd02t": ("tabname", "ddlanguage", "as4local", "as4vers"),
    "dd08l": ("tabname", "fieldname", "as4local", "as4vers"),
    "dd05s": ("tabname", "fieldname", "as4local", "as4vers", "primpos"),
}

MAX_DOMAIN_VALUES = 200
DEFAULT_LANGUAGE = "E"

_PROJECT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$")
_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9_]+$")

# Expected BigQuery types for DDIC-only entries (tables not replicated yet).
_ABAP_TO_BQ: dict[str, str] = {
    "DATS": "DATE",
    "TIMS": "TIME",
    "DEC": "NUMERIC",
    "CURR": "NUMERIC",
    "QUAN": "NUMERIC",
    "INT1": "INT64",
    "INT2": "INT64",
    "INT4": "INT64",
    "INT8": "INT64",
    "FLTP": "FLOAT64",
}


class _PendingRows:
    """A started BigQuery job (or nothing) whose rows are read on demand."""

    def __init__(self, job: Any | None):
        self._job = job

    def rows(self) -> list[Any]:
        return list(self._job.result()) if self._job is not None else []


@dataclasses.dataclass
class DdicProbe:
    """DDIC tables found in the raw dataset: lower-case name -> (physical name, columns)."""

    tables: dict[str, str] = dataclasses.field(default_factory=dict)
    columns: dict[str, set[str]] = dataclasses.field(default_factory=dict)

    def has(self, key: str) -> bool:
        return key in self.tables

    @property
    def missing_required(self) -> list[str]:
        return [t.upper() for t in REQUIRED_DDIC_TABLES if t not in self.tables]

    @property
    def missing_optional(self) -> list[str]:
        return [t.upper() for t in OPTIONAL_DDIC_TABLES if t not in self.tables]


@dataclasses.dataclass
class DdicField:
    """One DD03L field with its resolved texts and domain attributes."""

    name: str
    position: int | None = None
    is_key: bool = False
    abap_type: str | None = None
    length: int | None = None
    decimals: int | None = None
    data_element: str | None = None
    domain: str | None = None
    check_table: str | None = None
    ref_table: str | None = None
    ref_field: str | None = None
    conversion_exit: str | None = None
    description: str | None = None
    text_source: str | None = None
    text_language: str | None = None
    labels: SapFieldLabels | None = None
    domain_values: list[SapDomainValue] = dataclasses.field(default_factory=list)
    domain_values_truncated: bool = False

    def to_sap_info(self) -> SapFieldInfo:
        return SapFieldInfo(
            position=self.position,
            abap_type=self.abap_type,
            length=self.length,
            decimals=self.decimals,
            data_element=self.data_element,
            domain=self.domain,
            check_table=self.check_table,
            ref_table=self.ref_table,
            ref_field=self.ref_field,
            conversion_exit=self.conversion_exit,
            text_source=self.text_source,
            text_language=self.text_language,
            labels=self.labels,
            domain_values=self.domain_values or None,
            domain_values_truncated=True if self.domain_values_truncated else None,
        )


@dataclasses.dataclass
class DdicTable:
    """DDIC definition of one SAP table."""

    sap_table_name: str
    fields: list[DdicField] = dataclasses.field(default_factory=list)
    table_class: str | None = None
    delivery_class: str | None = None
    description: str | None = None
    text_language: str | None = None
    foreign_keys: list[SapForeignKey] = dataclasses.field(default_factory=list)

    @property
    def key_fields(self) -> list[DdicField]:
        return [f for f in self.fields if f.is_key]


@dataclasses.dataclass
class DdicFetchResult:
    """Result of a DDIC lookup for a set of SAP tables."""

    tables: dict[str, DdicTable] = dataclasses.field(default_factory=dict)
    missing_ddic_tables: list[str] = dataclasses.field(default_factory=list)
    not_found: list[str] = dataclasses.field(default_factory=list)
    synced_at: str | None = None

    @property
    def available(self) -> bool:
        """False when the required DDIC tables are missing (no DDIC metadata at all)."""
        return not any(t.upper() in self.missing_ddic_tables for t in REQUIRED_DDIC_TABLES)


def describe_missing_ddic_tables(missing: Sequence[str], location: str) -> list[str]:
    """Returns the [ERROR]/[WARN] lines for missing DDIC tables (empty when nothing is missing)."""
    lines: list[str] = []
    missing_set = {m.lower() for m in missing}
    required = [t.upper() for t in REQUIRED_DDIC_TABLES if t in missing_set]
    optional = [t for t in OPTIONAL_DDIC_TABLES if t in missing_set]
    if required:
        lines.append(
            f"[ERROR] SAP DDIC table(s) {', '.join(required)} not found in {location}; "
            "no SAP keys or field descriptions will be added."
        )
    if optional:
        effects = "; ".join(OPTIONAL_DDIC_TABLES[t] for t in optional)
        lines.append(
            f"[WARN] SAP DDIC table(s) {', '.join(t.upper() for t in optional)} not found in "
            f"{location}; missing: {effects}."
        )
    return lines


def _clean(value: Any) -> str | None:
    """Trims SAP string values; empty strings become None."""
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _to_int(value: Any) -> int | None:
    """Parses SAP NUMC/INT values (e.g. '000010') into int."""
    text = _clean(value)
    if text is None:
        return None
    try:
        return int(text)
    except ValueError:
        return None


def normalize_field_name(name: str) -> list[str]:
    """Candidate lookup keys for matching a DDIC field name with a BigQuery column name.

    Namespaced SAP fields (``/BIC/ZFOO``) cannot be BigQuery column names as-is, so the
    ``/`` separators are also tried as ``_`` with and without the leading separator.
    """
    lower = name.strip().lower()
    candidates = [lower]
    if "/" in lower:
        underscored = lower.replace("/", "_")
        candidates.extend([underscored, underscored.lstrip("_")])
    return list(dict.fromkeys(candidates))


class SapDdicExtractor:
    """Reads SAP DDIC definitions from the replicated DD* tables in the SAP raw dataset."""

    def __init__(
        self,
        project_id: str,
        dataset_id: str,
        client: bigquery.Client | None = None,
        location: str | None = None,
    ):
        project_id = project_id.strip()
        dataset_id = dataset_id.strip()
        if not _PROJECT_RE.match(project_id):
            raise ValueError(f"Invalid BigQuery project ID: {project_id!r}")
        if not _IDENTIFIER_RE.match(dataset_id):
            raise ValueError(f"Invalid BigQuery dataset ID: {dataset_id!r}")
        self.project_id = project_id
        self.dataset_id = dataset_id
        self.location = location
        self._client = client
        self._probe: DdicProbe | None = None

    @property
    def location_label(self) -> str:
        return f"{self.project_id}.{self.dataset_id}"

    @property
    def client(self) -> bigquery.Client:
        if self._client is None:
            self._client = bigquery.Client(project=self.project_id, location=self.location)
        return self._client

    # ------------------------------------------------------------------ probe
    def probe(self) -> DdicProbe:
        """Finds the DDIC tables (and their columns) present in the raw dataset."""
        if self._probe is not None:
            return self._probe
        sql = (
            "SELECT table_name, LOWER(column_name) AS column_name "
            f"FROM `{self.project_id}.{self.dataset_id}.INFORMATION_SCHEMA.COLUMNS` "
            "WHERE LOWER(table_name) IN UNNEST(@names)"
        )
        rows = self._run(sql, [bigquery.ArrayQueryParameter("names", "STRING", ALL_DDIC_TABLES)])
        probe = DdicProbe()
        for row in rows:
            physical = str(row.get("table_name"))
            key = physical.lower()
            if key not in ALL_DDIC_TABLES or not _IDENTIFIER_RE.match(physical):
                continue
            # Prefer the lower-case physical table if both casings exist.
            if key not in probe.tables or physical == key:
                probe.tables[key] = physical
            probe.columns.setdefault(key, set()).add(str(row.get("column_name")))
        self._probe = probe
        return probe

    # ------------------------------------------------------------------ query helpers
    def _submit(self, sql: str, params: list[Any]) -> _PendingRows:
        """Starts a parameterized query job; rows are read later so jobs run in parallel."""
        job_config = bigquery.QueryJobConfig(query_parameters=params)
        return _PendingRows(self.client.query(sql, job_config=job_config))

    def _run(self, sql: str, params: list[Any]) -> list[Any]:
        return self._submit(sql, params).rows()

    def _select(
        self,
        key: str,
        columns: Sequence[str],
        filter_column: str,
        values: Iterable[str],
        text_partition: Sequence[str] | None = None,
        text_column: str | None = None,
    ) -> _PendingRows:
        """Selects active, current, non-deleted rows of one DDIC table for the given keys.

        With ``text_partition`` only one row per partition is kept: a row with a non-empty
        ``text_column`` in English if there is one, otherwise the first language by key.
        """
        probe = self.probe()
        value_list = sorted({v for v in values if v})
        if not probe.has(key) or not value_list:
            return _PendingRows(None)
        available = probe.columns.get(key, set())
        select_cols = [c for c in columns if c in available]
        if filter_column not in available or not select_cols:
            return _PendingRows(None)

        inner_where = [f"{filter_column} IN UNNEST(@vals)"]
        if "as4local" in available:
            inner_where.append("as4local = 'A'")
        if "as4vers" in available:
            # Some replications leave the version empty instead of '0000'.
            inner_where.append("IFNULL(NULLIF(TRIM(as4vers), ''), '0000') = '0000'")
        inner = (
            f"SELECT * FROM `{self.project_id}.{self.dataset_id}.{probe.tables[key]}` "
            f"WHERE {' AND '.join(inner_where)}"
        )
        if "recordstamp" in available:
            keys = [k for k in _DDIC_KEYS[key] if k in available]
            inner += (
                f" QUALIFY ROW_NUMBER() OVER (PARTITION BY {', '.join(keys)} "
                "ORDER BY recordstamp DESC) = 1"
            )

        outer_where = ["TRUE"]
        if "is_deleted" in available:
            outer_where.append("NOT IFNULL(is_deleted, FALSE)")
        if "operation_flag" in available:
            outer_where.append("IFNULL(operation_flag, '') != 'D'")
        sql = f"SELECT {', '.join(select_cols)} FROM ({inner}) WHERE {' AND '.join(outer_where)}"

        if text_partition and "ddlanguage" in available:
            order = []
            if text_column and text_column in available:
                order.append(f"IF(TRIM(IFNULL({text_column}, '')) = '', 1, 0)")
            order.extend([f"IF(ddlanguage = '{DEFAULT_LANGUAGE}', 0, 1)", "ddlanguage"])
            sql += (
                f" QUALIFY ROW_NUMBER() OVER (PARTITION BY {', '.join(text_partition)} "
                f"ORDER BY {', '.join(order)}) = 1"
            )
        return self._submit(sql, [bigquery.ArrayQueryParameter("vals", "STRING", value_list)])

    # ------------------------------------------------------------------ fetch
    def fetch(
        self, sap_table_names: Iterable[str], include_structural: bool = False
    ) -> DdicFetchResult:
        """Reads the DDIC definition for the given SAP tables (canonical names, any case)."""
        requested = sorted({n.strip().upper() for n in sap_table_names if n and n.strip()})
        probe = self.probe()
        result = DdicFetchResult(
            missing_ddic_tables=probe.missing_required + probe.missing_optional,
            synced_at=datetime.datetime.now(datetime.UTC).isoformat(),
        )
        if not requested or not result.available:
            result.not_found = requested if not result.available else []
            return result

        # Wave 1: everything keyed by table name.
        dd03l = self._select(
            "dd03l",
            (
                "tabname",
                "fieldname",
                "position",
                "keyflag",
                "rollname",
                "checktable",
                "reftable",
                "reffield",
                "datatype",
                "leng",
                "decimals",
                "domname",
            ),
            "tabname",
            requested,
        )
        dd03t = self._select(
            "dd03t",
            ("tabname", "fieldname", "ddlanguage", "ddtext"),
            "tabname",
            requested,
            text_partition=("tabname", "fieldname"),
            text_column="ddtext",
        )
        dd02l = self._select("dd02l", ("tabname", "tabclass", "contflag"), "tabname", requested)
        dd02t = self._select(
            "dd02t",
            ("tabname", "ddlanguage", "ddtext"),
            "tabname",
            requested,
            text_partition=("tabname",),
            text_column="ddtext",
        )

        dd08l = self._select(
            "dd08l",
            ("tabname", "fieldname", "checktable", "frkart", "cardleft", "card"),
            "tabname",
            requested,
        )
        dd05s = self._select(
            "dd05s",
            (
                "tabname",
                "fieldname",
                "primpos",
                "fortable",
                "forkey",
                "checktable",
                "checkfield",
            ),
            "tabname",
            requested,
        )

        dd03l_rows, dd03t_rows = dd03l.rows(), dd03t.rows()
        dd02l_rows, dd02t_rows = dd02l.rows(), dd02t.rows()
        dd08l_rows = dd08l.rows()
        dd05s_rows = dd05s.rows() if dd08l_rows else []

        tables: dict[str, DdicTable] = {}
        for row in sorted(
            dd03l_rows,
            key=lambda r: (_clean(r.get("tabname")) or "", _to_int(r.get("position")) or 0),
        ):
            tab = _clean(row.get("tabname"))
            fieldname = _clean(row.get("fieldname"))
            if not tab or not fieldname:
                continue
            if fieldname.startswith(".") and not include_structural:
                continue
            table = tables.setdefault(tab, DdicTable(sap_table_name=tab))
            table.fields.append(
                DdicField(
                    name=fieldname,
                    position=_to_int(row.get("position")),
                    is_key=_clean(row.get("keyflag")) == "X",
                    abap_type=_clean(row.get("datatype")),
                    length=_to_int(row.get("leng")),
                    decimals=_to_int(row.get("decimals")),
                    data_element=_clean(row.get("rollname")),
                    domain=_clean(row.get("domname")),
                    check_table=_clean(row.get("checktable")),
                    ref_table=_clean(row.get("reftable")),
                    ref_field=_clean(row.get("reffield")),
                )
            )

        # Wave 2: everything keyed by data element or domain.
        rollnames = {f.data_element for t in tables.values() for f in t.fields if f.data_element}
        domnames = {f.domain for t in tables.values() for f in t.fields if f.domain}
        dd04t = self._select(
            "dd04t",
            ("rollname", "ddlanguage", "ddtext", "reptext", "scrtext_s", "scrtext_m", "scrtext_l"),
            "rollname",
            rollnames,
            text_partition=("rollname",),
            text_column="ddtext",
        )
        dd01l = self._select("dd01l", ("domname", "convexit"), "domname", domnames)
        dd07l = self._select(
            "dd07l", ("domname", "valpos", "domvalue_l", "domvalue_h"), "domname", domnames
        )
        dd07t = self._select(
            "dd07t",
            ("domname", "valpos", "ddlanguage", "ddtext"),
            "domname",
            domnames,
            text_partition=("domname", "valpos"),
            text_column="ddtext",
        )
        # DD05S.PRIMPOS is the position of the check table key field. Replications without
        # DD05S.CHECKFIELD need the check tables' key fields to name it.
        needs_check_keys = dd05s_rows and not any(_clean(r.get("checkfield")) for r in dd05s_rows)
        check_tables = {_clean(r.get("checktable")) for r in dd08l_rows} - set(tables) - {None}
        check_dd03l = (
            self._select(
                "dd03l",
                ("tabname", "fieldname", "position", "keyflag"),
                "tabname",
                check_tables,  # type: ignore[arg-type]
            )
            if needs_check_keys
            else _PendingRows(None)
        )

        self._merge(
            tables,
            dd03t_rows,
            dd04t.rows(),
            dd01l.rows(),
            dd07l.rows(),
            dd07t.rows(),
            dd02l_rows,
            dd02t_rows,
        )
        check_keys = {tab: [f.name for f in t.key_fields] for tab, t in tables.items()}
        for row in sorted(
            check_dd03l.rows(),
            key=lambda r: (_clean(r.get("tabname")) or "", _to_int(r.get("position")) or 0),
        ):
            fieldname = _clean(row.get("fieldname"))
            if _clean(row.get("keyflag")) == "X" and fieldname and not fieldname.startswith("."):
                check_keys.setdefault(_clean(row.get("tabname")) or "", []).append(fieldname)
        self._merge_foreign_keys(tables, dd08l_rows, dd05s_rows, check_keys)
        result.tables = tables
        result.not_found = [t for t in requested if t not in tables]
        return result

    @staticmethod
    def _merge(
        tables: dict[str, DdicTable],
        dd03t: list[Any],
        dd04t: list[Any],
        dd01l: list[Any],
        dd07l: list[Any],
        dd07t: list[Any],
        dd02l: list[Any],
        dd02t: list[Any],
    ) -> None:
        """Resolves texts, conversion exits, domain values and table attributes in place."""
        field_texts = {
            (_clean(r.get("tabname")), _clean(r.get("fieldname"))): (
                _clean(r.get("ddtext")),
                _clean(r.get("ddlanguage")),
            )
            for r in dd03t
        }
        element_texts = {_clean(r.get("rollname")): r for r in dd04t}
        conv_exits = {_clean(r.get("domname")): _clean(r.get("convexit")) for r in dd01l}
        value_texts = {
            (_clean(r.get("domname")), _clean(r.get("valpos"))): (
                _clean(r.get("ddtext")),
                _clean(r.get("ddlanguage")),
            )
            for r in dd07t
        }
        domain_values: dict[str, list[SapDomainValue]] = {}
        for r in sorted(
            dd07l, key=lambda r: (_clean(r.get("domname")) or "", _to_int(r.get("valpos")) or 0)
        ):
            dom = _clean(r.get("domname"))
            low = _clean(r.get("domvalue_l"))
            if not dom or low is None:
                continue
            text, lang = value_texts.get((dom, _clean(r.get("valpos"))), (None, None))
            domain_values.setdefault(dom, []).append(
                SapDomainValue(
                    value=low,
                    high=_clean(r.get("domvalue_h")),
                    text=text,
                    text_language=lang if text else None,
                )
            )
        table_attrs = {_clean(r.get("tabname")): r for r in dd02l}
        table_texts = {
            _clean(r.get("tabname")): (_clean(r.get("ddtext")), _clean(r.get("ddlanguage")))
            for r in dd02t
        }

        for tab, table in tables.items():
            attrs = table_attrs.get(tab)
            if attrs is not None:
                table.table_class = _clean(attrs.get("tabclass"))
                table.delivery_class = _clean(attrs.get("contflag"))
            text, lang = table_texts.get(tab, (None, None))
            if text:
                table.description, table.text_language = text, lang

            for field in table.fields:
                elem = element_texts.get(field.data_element) if field.data_element else None
                elem_text = _clean(elem.get("ddtext")) if elem is not None else None
                own_text, own_lang = field_texts.get((tab, field.name), (None, None))
                elem_lang = _clean(elem.get("ddlanguage")) if elem is not None else None
                # English beats the text table: DD04T(E) > DD03T(E) > DD04T(other) > DD03T(other).
                candidates = [
                    (elem_text, elem_lang, "DD04T"),
                    (own_text, own_lang, "DD03T"),
                ]
                candidates = [c for c in candidates if c[0]]
                candidates.sort(key=lambda c: 0 if c[1] == DEFAULT_LANGUAGE else 1)
                if candidates:
                    field.description, field.text_language, field.text_source = candidates[0]
                if elem is not None:
                    labels = SapFieldLabels(
                        short=_clean(elem.get("scrtext_s")),
                        medium=_clean(elem.get("scrtext_m")),
                        long=_clean(elem.get("scrtext_l")),
                        heading=_clean(elem.get("reptext")),
                    )
                    if any((labels.short, labels.medium, labels.long, labels.heading)):
                        field.labels = labels
                if field.domain:
                    field.conversion_exit = conv_exits.get(field.domain)
                    values = domain_values.get(field.domain, [])
                    field.domain_values = values[:MAX_DOMAIN_VALUES]
                    field.domain_values_truncated = len(values) > MAX_DOMAIN_VALUES

    @staticmethod
    def _merge_foreign_keys(
        tables: dict[str, DdicTable],
        dd08l: list[Any],
        dd05s: list[Any],
        check_keys: dict[str, list[str]],
    ) -> None:
        """Builds the declared foreign keys (DD08L header + DD05S field assignments)."""
        assignments: dict[tuple[str | None, str | None], list[Any]] = {}
        for r in dd05s:
            assignments.setdefault(
                (_clean(r.get("tabname")), _clean(r.get("fieldname"))), []
            ).append(r)
        for r in sorted(
            dd08l, key=lambda r: (_clean(r.get("tabname")) or "", _clean(r.get("fieldname")) or "")
        ):
            tab, fieldname = _clean(r.get("tabname")), _clean(r.get("fieldname"))
            check_table = _clean(r.get("checktable"))
            table = tables.get(tab or "")
            if table is None or not fieldname or not check_table or check_table == "*":
                continue
            card_left, card = _clean(r.get("cardleft")), _clean(r.get("card"))
            fk = SapForeignKey(
                field=fieldname,
                check_table=check_table,
                cardinality=f"{card_left}:{card}" if card_left and card else None,
                fk_type=_clean(r.get("frkart")),
            )
            keys = check_keys.get(check_table, [])
            rows = sorted(
                assignments.get((tab, fieldname), []), key=lambda a: _to_int(a.get("primpos")) or 0
            )
            for a in rows:
                pos = _to_int(a.get("primpos"))
                check_field = _clean(a.get("checkfield"))
                if check_field is None and pos and 0 < pos <= len(keys):
                    check_field = keys[pos - 1]
                fk.fields.append(_foreign_key_field(pos, check_field, tab or "", a))
            table.foreign_keys.append(fk)


def _foreign_key_field(
    position: int | None, check_field: str | None, table: str, row: Any
) -> SapForeignKeyField:
    """Interprets DD05S FORTABLE/FORKEY.

    * ``FORTABLE = 'A'`` (quoted) or a quoted ``FORKEY``: constant.
    * ``FORTABLE = SYST`` / ``SY``: runtime system field (e.g. ``SY-LANGU``, ``SY-MANDT``).
    * ``FORTABLE = *`` or no ``FORKEY``: generic key (not checked).
    * otherwise: a field of this table (or of ``FORTABLE`` when it is another table).
    """
    fortable, forkey = _clean(row.get("fortable")), _clean(row.get("forkey"))
    item = SapForeignKeyField(position=position, check_field=check_field)
    if forkey and len(forkey) >= 2 and forkey[0] == forkey[-1] == "'":
        item.constant = forkey[1:-1]
    elif fortable and fortable.startswith("'"):
        item.constant = (forkey or fortable).strip("'")
    elif fortable in ("SYST", "SY") and forkey:
        item.system_field = f"SY-{forkey}"
    elif fortable == "*" or not forkey:
        item.generic = True
    else:
        item.field = forkey
        if fortable and fortable != table:
            item.from_table = fortable
    return item


def apply_ddic_to_metadata(
    meta: TableMetadata,
    ddic: DdicTable,
    missing_ddic_tables: Sequence[str] = (),
    synced_at: str | None = None,
) -> int:
    """Merges a DDIC table definition into a cached raw table entry.

    BigQuery stays the source of truth for the physical schema. DDIC only fills keys and
    descriptions that BigQuery does not have, and adds the ``sap`` blocks.

    Returns:
        Number of BigQuery columns matched with a DDIC field.
    """
    by_name: dict[str, DdicField] = {}
    for ddic_field in ddic.fields:
        for candidate in normalize_field_name(ddic_field.name):
            by_name.setdefault(candidate, ddic_field)

    matched = 0
    column_for_field: dict[str, str] = {}
    for col in meta.columns:
        field = next((by_name[c] for c in normalize_field_name(col.name) if c in by_name), None)
        if field is None:
            continue
        matched += 1
        column_for_field[field.name] = col.name
        if field.is_key:
            col.is_primary_key = True
        if not col.description and field.description:
            col.description = field.description
        col.sap = field.to_sap_info()

    props = meta.table_properties
    if not props.primary_keys:
        props.primary_keys = [
            column_for_field[f.name] for f in ddic.key_fields if f.name in column_for_field
        ]
    if ddic.description and not meta.description and not props.description:
        meta.description = ddic.description
    foreign_keys = [fk.model_copy(deep=True) for fk in ddic.foreign_keys]
    for fk in foreign_keys:
        fk.column = column_for_field.get(fk.field)
        for item in fk.fields:
            if item.field and not item.from_table:
                item.column = column_for_field.get(item.field)
    props.sap = SapTableInfo(
        sap_table_name=ddic.sap_table_name,
        table_class=ddic.table_class,
        delivery_class=ddic.delivery_class,
        text_language=ddic.text_language,
        ddic_synced_at=synced_at or datetime.datetime.now(datetime.UTC).isoformat(),
        missing_ddic_tables=sorted(m.upper() for m in missing_ddic_tables) or None,
        foreign_keys=foreign_keys or None,
    )
    if "sap_ddic" not in (meta.sync_method or ""):
        meta.sync_method = f"{meta.sync_method}+sap_ddic" if meta.sync_method else "sap_ddic"
    return matched


def build_ddic_only_metadata(
    ddic: DdicTable,
    data_source_id: str,
    project_id: str,
    dataset_id: str,
    table_name: str | None = None,
    missing_ddic_tables: Sequence[str] = (),
    synced_at: str | None = None,
) -> TableMetadata:
    """Builds a raw cache entry for an SAP table that exists in DDIC but not in BigQuery.

    The entry is flagged with ``sourceType: sap_ddic`` and ``tableType: DDIC_ONLY``. Column
    types are the types a replicated table is expected to have; they are not physical types.
    """
    now = synced_at or datetime.datetime.now(datetime.UTC).isoformat()
    columns = [
        ColumnMetadata(
            name=f.name.lower(),
            data_type=_ABAP_TO_BQ.get((f.abap_type or "").upper(), "STRING"),
            is_primary_key=f.is_key,
            description=f.description,
        )
        for f in ddic.fields
    ]
    meta = TableMetadata(
        category="raw",
        entry_type="raw_table",
        module_id=data_source_id,
        data_source_id=data_source_id,
        project_id=project_id,
        dataset_id=dataset_id,
        table_name=(table_name or ddic.sap_table_name).lower(),
        source_type="sap_ddic",
        last_synced_at=now,
        sync_method="sap_ddic",
        origin=TableOrigin(
            category="raw",
            entry_type="raw_table",
            data_source_id=data_source_id,
            project_id=project_id,
            dataset_id=dataset_id,
        ),
        table_properties=TableProperties(table_type="DDIC_ONLY"),
        columns=columns,
    )
    apply_ddic_to_metadata(meta, ddic, missing_ddic_tables=missing_ddic_tables, synced_at=now)
    meta.sync_method = "sap_ddic"
    return meta


# ---------------------------------------------------------------------------------------------
# Fetch integration helpers
# ---------------------------------------------------------------------------------------------


@dataclasses.dataclass
class SapDdicContext:
    """Where to read DDIC for one SAP raw data source, and the raw -> SAP table name mapping."""

    data_source_id: str
    project_id: str
    dataset_id: str
    location: str | None = None
    sap_table_names: dict[str, str] = dataclasses.field(default_factory=dict)

    def sap_name(self, raw_table_name: str) -> str:
        """Canonical SAP table name for a raw table (``sapTableName`` or the upper-cased name)."""
        clean = raw_table_name.strip().lower()
        return self.sap_table_names.get(clean, clean).upper()

    def extractor(self, client: bigquery.Client | None = None) -> SapDdicExtractor:
        return SapDdicExtractor(
            self.project_id, self.dataset_id, client=client, location=self.location
        )


def _sap_table_name_map(
    module_or_settings: FoundationTableSettingsProtocol | ResolvedFoundationModule | None,
) -> dict[str, str]:
    """Maps raw table names to ``sapTableName`` from a resolved SAP foundation or settings model."""
    settings = (
        module_or_settings.table_settings
        if isinstance(module_or_settings, ResolvedFoundationModule)
        else module_or_settings
    )
    if not isinstance(settings, FoundationTableSettingsProtocol):
        return {}
    mapping: dict[str, str] = {}
    for item in settings.get_table_items():
        source = item.source
        table_name = getattr(source, "table_name", None)
        sap_name = getattr(source, "sap_table_name", None)
        if table_name and sap_name:
            mapping[str(table_name).lower()] = str(sap_name).upper()
    return mapping


def resolve_sap_ddic_context(
    global_config: ResolvedWorkspace | None, data_source_id: str | None
) -> SapDdicContext | None:
    """Returns the DDIC context when ``data_source_id`` is the raw source of an SAP foundation.

    DDIC is always read from the SAP raw dataset itself. Returns None for non-SAP sources.
    """
    if not global_config or not data_source_id:
        return None
    clean_id = data_source_id.strip().lower()

    candidates = global_config.get_foundations_for_data_source(clean_id, enabled_only=False)
    sap_resolved = [
        f for f in candidates if getattr(f.builder_cls, "variant_domain", None) == "sap"
    ]
    if not sap_resolved:
        return None
    src_ds = sap_resolved[0].source_dataset
    if not src_ds.project_id or not src_ds.dataset_id:
        return None
    names: dict[str, str] = {}
    for mod in sap_resolved:
        names.update(_sap_table_name_map(mod))
    return SapDdicContext(
        data_source_id=clean_id,
        project_id=src_ds.project_id,
        dataset_id=src_ds.dataset_id,
        location=getattr(global_config.global_config.data, "big_query_location", None),
        sap_table_names=names,
    )


@dataclasses.dataclass
class SapDdicReport:
    """Collects DDIC problems during a fetch so they are printed once at the end."""

    missing: dict[str, list[str]] = dataclasses.field(default_factory=dict)
    not_found: list[tuple[str, str]] = dataclasses.field(default_factory=list)
    ddic_only: list[tuple[str, str]] = dataclasses.field(default_factory=list)
    enriched: int = 0

    def record(self, result: DdicFetchResult, location: str) -> None:
        if result.missing_ddic_tables:
            self.missing[location] = list(result.missing_ddic_tables)
        if result.available:
            for name in result.not_found:
                if (location, name) not in self.not_found:
                    self.not_found.append((location, name))

    @property
    def required_missing(self) -> bool:
        return any(
            t.upper() in missing for missing in self.missing.values() for t in REQUIRED_DDIC_TABLES
        )

    def lines(self) -> list[str]:
        out: list[str] = []
        for location, missing in sorted(self.missing.items()):
            out.extend(describe_missing_ddic_tables(missing, location))
        for location, name in sorted(self.not_found):
            out.append(
                f"[WARN] No SAP DDIC entries for {name} in {location} "
                "(check the SAP table name / sapTableName)."
            )
        for location, name in sorted(self.ddic_only):
            out.append(
                f"[WARN] {name} is not replicated to BigQuery ({location}); cached from DDIC only "
                "(tableType: DDIC_ONLY)."
            )
        return out


def enrich_raw_metadata_with_ddic(
    context: SapDdicContext,
    metas: Sequence[TableMetadata],
    report: SapDdicReport,
    client: bigquery.Client | None = None,
) -> DdicFetchResult | None:
    """Fetches DDIC for the given raw table entries (one lookup) and merges it in place."""
    if not metas:
        return None
    extractor = context.extractor(client)
    try:
        result = extractor.fetch(context.sap_name(m.table_name) for m in metas)
    except Exception as e:
        logger.warning("SAP DDIC lookup failed in %s: %s", extractor.location_label, e)
        return None
    report.record(result, extractor.location_label)
    for meta in metas:
        ddic = result.tables.get(context.sap_name(meta.table_name))
        if ddic is not None:
            apply_ddic_to_metadata(
                meta, ddic, result.missing_ddic_tables, synced_at=result.synced_at
            )
            report.enriched += 1
    return result

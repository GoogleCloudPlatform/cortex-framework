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

"""Unit tests for the SAP DDIC metadata source."""

import re
from typing import Any
from unittest.mock import MagicMock

import pytest
import yaml

from common.schemas.metadata_schema import ColumnMetadata, TableMetadata, TableProperties
from common.services.metadata_extractors.sap_ddic_extractor import (
    MAX_DOMAIN_VALUES,
    DdicField,
    DdicTable,
    SapDdicExtractor,
    apply_ddic_to_metadata,
    build_ddic_only_metadata,
    describe_missing_ddic_tables,
    normalize_field_name,
)

CDC_COLS = ["operation_flag", "is_deleted", "recordstamp"]
COLUMNS: dict[str, list[str]] = {
    "dd03l": [
        "tabname", "fieldname", "as4local", "as4vers", "position", "keyflag", "rollname",
        "checktable", "reftable", "reffield", "datatype", "leng", "decimals", "domname",
    ],
    "dd04t": ["rollname", "ddlanguage", "as4local", "as4vers", "ddtext", "reptext",
              "scrtext_s", "scrtext_m", "scrtext_l"],
    "dd03t": ["tabname", "ddlanguage", "as4local", "fieldname", "ddtext"],
    "dd01l": ["domname", "as4local", "as4vers", "convexit"],
    "dd07l": ["domname", "as4local", "valpos", "as4vers", "domvalue_l", "domvalue_h"],
    "dd07t": ["domname", "ddlanguage", "as4local", "valpos", "as4vers", "ddtext"],
    "dd02l": ["tabname", "as4local", "as4vers", "tabclass", "contflag"],
    "dd02t": ["tabname", "ddlanguage", "as4local", "as4vers", "ddtext"],
    "dd08l": ["tabname", "fieldname", "as4local", "as4vers", "checktable", "frkart", "cardleft",
              "card"],
    # Like the sandbox replication: no checktable/checkfield columns.
    "dd05s": ["tabname", "fieldname", "primpos", "as4local", "as4vers", "fortable", "forkey"],
}  # fmt: skip

DD03L_ROWS = [
    {"tabname": "ZCUST", "fieldname": "KUNNR", "position": "0002", "keyflag": "X",
     "rollname": "KUNNR", "checktable": "KNA1", "datatype": "CHAR", "leng": "000010",
     "decimals": "000000", "domname": "KUNNR"},
    {"tabname": "ZCUST", "fieldname": "MANDT", "position": "0001", "keyflag": "X",
     "rollname": "MANDT", "checktable": "T000", "datatype": "CLNT", "leng": "000003",
     "decimals": "000000", "domname": "MANDT"},
    {"tabname": "ZCUST", "fieldname": ".INCLUDE", "position": "0003", "keyflag": "",
     "rollname": "", "datatype": "STRU", "leng": "000000", "decimals": "000000"},
    {"tabname": "ZCUST", "fieldname": "ZZNOTE", "position": "0004", "keyflag": " ",
     "rollname": "", "datatype": "CHAR", "leng": "000040", "decimals": "000000",
     "domname": ""},
    {"tabname": "ZCUST", "fieldname": "STATUS", "position": "0005", "keyflag": "",
     "rollname": "ZSTATUS", "datatype": "CHAR", "leng": "000001", "decimals": "000000",
     "domname": "ZSTATUS"},
]  # fmt: skip


class FakeBigQuery:
    """Routes queries by table name and records SQL and parameters."""

    def __init__(self, present: dict[str, list[str]], rows: dict[str, list[dict[str, Any]]]):
        self.present = present
        self.rows = rows
        self.calls: list[tuple[str, dict[str, list[str]]]] = []
        self.client = MagicMock()
        self.client.query.side_effect = self._query

    def _query(self, sql: str, job_config: Any = None) -> MagicMock:
        params = {p.name: list(p.values) for p in (job_config.query_parameters or [])}
        self.calls.append((sql, params))
        job = MagicMock()
        if "INFORMATION_SCHEMA.COLUMNS" in sql:
            job.result.return_value = [
                {"table_name": table, "column_name": col}
                for table, cols in self.present.items()
                for col in cols
            ]
        else:
            table = next(t for t in self.present if f".{t}`" in sql)
            job.result.return_value = self.rows.get(table.lower(), [])
        return job

    def data_calls(self) -> list[tuple[str, dict[str, list[str]]]]:
        return [c for c in self.calls if "INFORMATION_SCHEMA" not in c[0]]


def _present(tables: list[str], cdc: bool = True) -> dict[str, list[str]]:
    return {t: COLUMNS[t.lower()] + (CDC_COLS if cdc else []) for t in tables}


def _rows() -> dict[str, list[dict[str, Any]]]:
    return {
        "dd03l": DD03L_ROWS,
        "dd04t": [
            {"rollname": "KUNNR", "ddlanguage": "E", "ddtext": "Customer Number",
             "scrtext_s": "Customer", "scrtext_m": "Customer", "scrtext_l": "Customer",
             "reptext": "Customer"},
            {"rollname": "MANDT", "ddlanguage": "E", "ddtext": "Client"},
            {"rollname": "ZSTATUS", "ddlanguage": "D", "ddtext": "Status"},
        ],
        "dd03t": [{"tabname": "ZCUST", "fieldname": "ZZNOTE", "ddlanguage": "E",
                   "ddtext": "Free text note"}],
        "dd01l": [{"domname": "KUNNR", "convexit": "ALPHA"}],
        "dd07l": [
            {"domname": "ZSTATUS", "valpos": "0002", "domvalue_l": "B"},
            {"domname": "ZSTATUS", "valpos": "0001", "domvalue_l": "A"},
        ],
        "dd07t": [{"domname": "ZSTATUS", "valpos": "0001", "ddlanguage": "E", "ddtext": "Open"}],
        "dd02l": [{"tabname": "ZCUST", "tabclass": "TRANSP", "contflag": "A"}],
        "dd02t": [{"tabname": "ZCUST", "ddlanguage": "E", "ddtext": "Customer extension"}],
    }  # fmt: skip


ALL = [
    "dd03l", "dd04t", "dd03t", "dd01l", "dd07l", "dd07t", "dd02l", "dd02t", "dd08l", "dd05s",
]  # fmt: skip


def _extractor(fake: FakeBigQuery) -> SapDdicExtractor:
    return SapDdicExtractor("proj-1", "sap_raw_ds", client=fake.client)


def test_fetch_builds_fields_texts_and_domain_values() -> None:
    fake = FakeBigQuery(_present(ALL), _rows())
    result = _extractor(fake).fetch(["zcust", "ZMISSING"])

    assert result.available
    assert result.missing_ddic_tables == []
    assert result.not_found == ["ZMISSING"]
    table = result.tables["ZCUST"]
    assert [f.name for f in table.fields] == ["MANDT", "KUNNR", "ZZNOTE", "STATUS"]
    assert [f.name for f in table.key_fields] == ["MANDT", "KUNNR"]
    assert (table.description, table.text_language) == ("Customer extension", "E")
    assert (table.table_class, table.delivery_class) == ("TRANSP", "A")

    kunnr, zznote, status = table.fields[1], table.fields[2], table.fields[3]
    assert (kunnr.length, kunnr.decimals, kunnr.check_table) == (10, 0, "KNA1")
    assert (kunnr.description, kunnr.text_source, kunnr.text_language) == (
        "Customer Number",
        "DD04T",
        "E",
    )
    assert kunnr.conversion_exit == "ALPHA"
    assert kunnr.labels is not None and kunnr.labels.long == "Customer"
    assert (zznote.description, zznote.text_source) == ("Free text note", "DD03T")
    assert (status.description, status.text_language) == ("Status", "D")
    assert [(v.value, v.text) for v in status.domain_values] == [("A", "Open"), ("B", None)]


def test_queries_are_parameterized_and_cdc_aware() -> None:
    fake = FakeBigQuery(_present(ALL), _rows())
    _extractor(fake).fetch(["ZCUST"])

    calls = fake.data_calls()
    assert len(calls) == 10  # 8 + DD08L/DD05S (no FK rows -> no check table key query)
    for sql, params in calls:
        assert "ZCUST" not in sql
        assert list(params) == ["vals"]
        assert "IN UNNEST(@vals)" in sql
        assert "as4local = 'A'" in sql
        assert "ORDER BY recordstamp DESC" in sql
        assert "NOT IFNULL(is_deleted, FALSE)" in sql
        assert "operation_flag" in sql
    dd03l_sql, dd03l_params = next(c for c in calls if ".dd03l`" in c[0])
    assert dd03l_params == {"vals": ["ZCUST"]}
    # Latest CDC record is chosen before deleted records are dropped.
    assert dd03l_sql.index("recordstamp DESC") < dd03l_sql.index("is_deleted")
    dd04t_sql, dd04t_params = next(c for c in calls if ".dd04t`" in c[0])
    assert dd04t_params == {"vals": ["KUNNR", "MANDT", "ZSTATUS"]}
    assert "IF(ddlanguage = 'E', 0, 1), ddlanguage" in dd04t_sql


def test_non_cdc_tables_have_no_dedupe_clause() -> None:
    fake = FakeBigQuery(_present(ALL, cdc=False), _rows())
    _extractor(fake).fetch(["ZCUST"])
    for sql, _ in fake.data_calls():
        assert "recordstamp" not in sql
        assert "is_deleted" not in sql


def test_upper_case_physical_tables_are_found() -> None:
    fake = FakeBigQuery(_present([t.upper() for t in ALL]), _rows())
    result = _extractor(fake).fetch(["ZCUST"])
    assert "ZCUST" in result.tables
    assert any(".DD03L`" in sql for sql, _ in fake.data_calls())


def test_missing_required_table_gives_error_and_no_queries() -> None:
    fake = FakeBigQuery(_present(["dd04t"]), _rows())
    extractor = _extractor(fake)
    result = extractor.fetch(["ZCUST"])

    assert not result.available
    assert result.not_found == ["ZCUST"]
    assert fake.data_calls() == []
    lines = describe_missing_ddic_tables(result.missing_ddic_tables, extractor.location_label)
    assert lines[0].startswith("[ERROR] SAP DDIC table(s) DD03L not found in proj-1.sap_raw_ds")
    assert lines[1].startswith("[WARN]")


def test_missing_optional_tables_degrade_with_warning() -> None:
    fake = FakeBigQuery(_present(["dd03l", "dd04t"]), _rows())
    result = _extractor(fake).fetch(["ZCUST"])

    assert result.available
    assert sorted(result.missing_ddic_tables) == [
        "DD01L",
        "DD02L",
        "DD02T",
        "DD03T",
        "DD05S",
        "DD07L",
        "DD07T",
        "DD08L",
    ]
    table = result.tables["ZCUST"]
    assert table.description is None and table.fields[2].description is None
    lines = describe_missing_ddic_tables(result.missing_ddic_tables, "p.d")
    assert len(lines) == 1 and lines[0].startswith("[WARN]")
    assert "table descriptions" in lines[0] and "domain values" in lines[0]
    assert describe_missing_ddic_tables([], "p.d") == []


def test_english_beats_text_table_order() -> None:
    table = DdicTable(
        sap_table_name="ZT",
        fields=[DdicField(name="F1", data_element="DE1"), DdicField(name="F2", data_element="DE2")],
    )
    SapDdicExtractor._merge(
        {"ZT": table},
        dd03t=[
            {"tabname": "ZT", "fieldname": "F1", "ddlanguage": "E", "ddtext": "Own English"},
            {"tabname": "ZT", "fieldname": "F2", "ddlanguage": "D", "ddtext": "Eigener Text"},
        ],
        dd04t=[
            {"rollname": "DE1", "ddlanguage": "D", "ddtext": "Datenelement"},
            {"rollname": "DE2", "ddlanguage": "D", "ddtext": "Datenelement 2"},
        ],
        dd01l=[],
        dd07l=[],
        dd07t=[],
        dd02l=[],
        dd02t=[],
    )
    f1, f2 = table.fields
    assert (f1.description, f1.text_source, f1.text_language) == ("Own English", "DD03T", "E")
    assert (f2.description, f2.text_source, f2.text_language) == ("Datenelement 2", "DD04T", "D")


def test_domain_values_are_capped() -> None:
    table = DdicTable(sap_table_name="ZT", fields=[DdicField(name="F", domain="BIG")])
    rows = [{"domname": "BIG", "valpos": f"{i:04d}", "domvalue_l": str(i)} for i in range(250)]
    SapDdicExtractor._merge({"ZT": table}, [], [], [], rows, [], [], [])
    field = table.fields[0]
    assert len(field.domain_values) == MAX_DOMAIN_VALUES
    assert field.domain_values_truncated
    assert field.to_sap_info().domain_values_truncated is True


def _raw_meta(primary_keys: list[str] | None = None) -> TableMetadata:
    return TableMetadata(
        category="raw",
        entry_type="raw_table",
        module_id="sap_raw",
        data_source_id="sap_raw",
        table_name="zcust",
        sync_method="bigquery_table_get",
        table_properties=TableProperties(primary_keys=primary_keys or []),
        columns=[
            ColumnMetadata(name="mandt", data_type="STRING"),
            ColumnMetadata(name="kunnr", data_type="STRING", description="From BigQuery"),
            ColumnMetadata(name="zznote", data_type="STRING"),
            ColumnMetadata(name="_bic_zfoo", data_type="NUMERIC"),
            ColumnMetadata(name="recordstamp", data_type="TIMESTAMP"),
        ],
    )


def _ddic_table() -> DdicTable:
    return DdicTable(
        sap_table_name="ZCUST",
        description="Customer extension",
        text_language="E",
        table_class="TRANSP",
        fields=[
            DdicField(name="MANDT", position=1, is_key=True, description="Client"),
            DdicField(name="KUNNR", position=2, is_key=True, description="Customer Number"),
            DdicField(name="ZZNOTE", position=3, description="Note", text_source="DD03T"),
            DdicField(name="/BIC/ZFOO", position=4, abap_type="DEC", length=15, decimals=2),
        ],
    )


def test_apply_fills_keys_descriptions_and_sap_blocks() -> None:
    meta = _raw_meta()
    matched = apply_ddic_to_metadata(meta, _ddic_table(), ["DD02L"], synced_at="2026-01-01")

    assert matched == 4
    assert meta.table_properties.primary_keys == ["mandt", "kunnr"]
    cols = {c.name: c for c in meta.columns}
    assert cols["mandt"].is_primary_key and cols["kunnr"].is_primary_key
    assert cols["kunnr"].description == "From BigQuery"
    assert cols["zznote"].description == "Note"
    assert cols["_bic_zfoo"].data_type == "NUMERIC"
    assert cols["_bic_zfoo"].sap is not None and cols["_bic_zfoo"].sap.decimals == 2
    assert cols["recordstamp"].sap is None
    assert meta.description == "Customer extension"
    sap = meta.table_properties.sap
    assert sap is not None
    assert (sap.sap_table_name, sap.table_class, sap.missing_ddic_tables) == (
        "ZCUST",
        "TRANSP",
        ["DD02L"],
    )
    assert meta.sync_method == "bigquery_table_get+sap_ddic"
    apply_ddic_to_metadata(meta, _ddic_table())
    assert meta.sync_method == "bigquery_table_get+sap_ddic"


def test_apply_keeps_bigquery_primary_keys() -> None:
    meta = _raw_meta(primary_keys=["kunnr"])
    apply_ddic_to_metadata(meta, _ddic_table())
    assert meta.table_properties.primary_keys == ["kunnr"]


def test_normalize_field_name_handles_namespaces() -> None:
    assert normalize_field_name("KUNNR") == ["kunnr"]
    assert normalize_field_name("/BIC/ZFOO") == ["/bic/zfoo", "_bic_zfoo", "bic_zfoo"]


def test_build_ddic_only_metadata() -> None:
    ddic = _ddic_table()
    meta = build_ddic_only_metadata(ddic, "sap_raw", "proj-1", "sap_raw_ds", synced_at="t")
    assert meta.source_type == "sap_ddic"
    assert meta.sync_method == "sap_ddic"
    assert meta.table_properties.table_type == "DDIC_ONLY"
    assert meta.table_name == "zcust"
    assert meta.table_properties.primary_keys == ["mandt", "kunnr"]
    types = {c.name: c.data_type for c in meta.columns}
    assert types["/bic/zfoo"] == "NUMERIC" and types["mandt"] == "STRING"


def test_sap_blocks_round_trip_and_old_cache_loads() -> None:
    meta = _raw_meta()
    apply_ddic_to_metadata(meta, _ddic_table(), synced_at="2026-01-01")
    dumped = yaml.safe_load(meta.to_yaml())
    col = dumped["columns"][2]
    assert col["sap"] == {"position": 3, "textSource": "DD03T"}
    assert "domainValues" not in yaml.safe_dump(dumped)
    assert dumped["tableProperties"]["sap"]["sapTableName"] == "ZCUST"
    sap_info = TableMetadata.model_validate(dumped).columns[2].sap
    assert sap_info is not None and sap_info.text_source == "DD03T"

    old = yaml.safe_load(_raw_meta().to_yaml())
    assert TableMetadata.model_validate(old).table_properties.sap is None


@pytest.mark.parametrize(
    ("project", "dataset"),
    [("proj`; DROP", "ds"), ("proj", "ds.x"), ("proj", "ds`"), ("", "ds")],
)
def test_invalid_identifiers_are_rejected(project: str, dataset: str) -> None:
    with pytest.raises(ValueError):
        SapDdicExtractor(project, dataset, client=MagicMock())


# ---------------------------------------------------------------------------------------------
# Fetch integration
# ---------------------------------------------------------------------------------------------


def _global_config(module_type: str = "sap") -> Any:
    from common.schemas.config_schema import GlobalConfig
    from common.schemas.workspace_schema import ResolvedWorkspace
    from common.services.workspace_resolver import WorkspaceResolver

    if module_type == "sap":
        module: dict[str, Any] = {
            "moduleId": "erp",
            "modulePath": "cortex.sap.foundations.sap",
            "dataSourceId": "sap_raw",
            "dataTargetId": "sap_foundation",
            "moduleSettings": {"sapVersion": "s4", "mandt": "100"},
            "inlineTableSettings": {
                "common": [{"source": {"tableName": "raw_zcust", "sapTableName": "zcust"}}]
            },
        }
    else:
        module = {
            "moduleId": "sfdc_fnd",
            "modulePath": "cortex.sfdc.foundations.sfdc",
            "dataSourceId": "sap_raw",
            "dataTargetId": "sap_foundation",
        }
    cfg = GlobalConfig.model_validate(
        {
            "buildEnvironment": {"buildProjectId": "proj-1"},
            "data": {
                "bigQueryLocation": "US",
                "datasets": [
                    {"id": "sap_raw", "projectId": "proj-1", "datasetId": "sap_raw_ds"},
                    {"id": "sap_foundation", "projectId": "proj-1", "datasetId": "sap_fnd"},
                ],
                "modules": {"foundation": [module]},
            },
        }
    )
    resolved: ResolvedWorkspace = WorkspaceResolver.resolve(cfg)
    return resolved


def test_resolve_context_only_for_sap_sources() -> None:
    from common.services.metadata_extractors.sap_ddic_extractor import resolve_sap_ddic_context

    ctx = resolve_sap_ddic_context(_global_config(), "SAP_RAW")
    assert ctx is not None
    assert (ctx.project_id, ctx.dataset_id, ctx.location) == ("proj-1", "sap_raw_ds", "US")
    assert ctx.sap_name("raw_zcust") == "ZCUST"
    assert ctx.sap_name("kna1") == "KNA1"
    assert resolve_sap_ddic_context(_global_config(), "sap_foundation") is None
    assert resolve_sap_ddic_context(_global_config("generic"), "sap_raw") is None
    assert resolve_sap_ddic_context(None, "sap_raw") is None


def test_report_lines_and_required_missing() -> None:
    from common.services.metadata_extractors.sap_ddic_extractor import (
        DdicFetchResult,
        SapDdicReport,
    )

    report = SapDdicReport()
    report.record(DdicFetchResult(missing_ddic_tables=["DD02T"], not_found=["ZX"]), "p.d")
    report.record(DdicFetchResult(not_found=["ZX"]), "p.d")
    report.ddic_only.append(("p.d", "ZNEW"))
    assert not report.required_missing
    lines = report.lines()
    assert lines[0].startswith("[WARN] SAP DDIC table(s) DD02T")
    assert lines[1] == (
        "[WARN] No SAP DDIC entries for ZX in p.d (check the SAP table name / sapTableName)."
    )
    assert lines[2].startswith("[WARN] ZNEW is not replicated to BigQuery")

    missing = SapDdicReport()
    missing.record(DdicFetchResult(missing_ddic_tables=["DD03L"], not_found=["ZX"]), "p.d")
    assert missing.required_missing
    assert missing.not_found == []  # no DDIC at all is reported once, not per table


def _context_with_fake(fake: FakeBigQuery) -> Any:
    from common.services.metadata_extractors.sap_ddic_extractor import SapDdicContext

    ctx = SapDdicContext("sap_raw", "proj-1", "sap_raw_ds", sap_table_names={"raw_zcust": "ZCUST"})
    ctx.extractor = lambda client=None: SapDdicExtractor("proj-1", "sap_raw_ds", client=fake.client)  # type: ignore[method-assign]
    return ctx


def test_enrich_raw_metadata_uses_sap_table_name() -> None:
    from common.services.metadata_extractors.sap_ddic_extractor import (
        SapDdicReport,
        enrich_raw_metadata_with_ddic,
    )

    fake = FakeBigQuery(_present(ALL), _rows())
    meta = _raw_meta()
    meta.table_name = "raw_zcust"
    other = _raw_meta()
    other.table_name = "znothere"
    report = SapDdicReport()
    enrich_raw_metadata_with_ddic(_context_with_fake(fake), [meta, other], report)

    assert report.enriched == 1
    assert report.not_found == [("proj-1.sap_raw_ds", "ZNOTHERE")]
    assert meta.table_properties.primary_keys == ["mandt", "kunnr"]
    assert other.table_properties.sap is None
    dd03l_params = next(p for sql, p in fake.data_calls() if ".dd03l`" in sql)
    assert dd03l_params == {"vals": ["ZCUST", "ZNOTHERE"]}


def _direct_target() -> dict[str, Any]:
    return {
        "category": "raw",
        "data_source_id": "sap_raw",
        "project_id": "proj-1",
        "dataset_id": "sap_raw_ds",
    }


def test_direct_raw_fetch_enriches_table(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from common.services.metadata_extractors import catalog_extractor
    from common.services.metadata_extractors.sap_ddic_extractor import SapDdicReport
    from common.services.metadata_manager import MetadataManager

    bq = MagicMock()
    raw = _raw_meta()
    raw.table_name = "raw_zcust"
    bq.return_value.extract_table.return_value = raw
    monkeypatch.setattr(catalog_extractor, "BigQueryMetadataExtractor", bq)
    manager = MetadataManager(workspace_root=tmp_path)
    report = SapDdicReport()
    fake = FakeBigQuery(_present(ALL), _rows())

    saved = catalog_extractor.extract_direct_bigquery_metadata(
        target_info=_direct_target(),
        manager=manager,
        table_filter="raw_zcust",
        ddic_context=_context_with_fake(fake),
        ddic_report=report,
    )

    assert saved == 1
    cached = manager.get_table_metadata("sap_raw", "raw_zcust", category="raw")
    assert cached is not None and cached.table_properties.sap is not None
    assert cached.table_properties.sap.sap_table_name == "ZCUST"
    assert cached.get_column("kunnr").is_primary_key  # type: ignore[union-attr]


def test_direct_raw_fetch_caches_ddic_only_table(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from google.api_core.exceptions import NotFound

    from common.services.metadata_extractors import catalog_extractor
    from common.services.metadata_extractors.sap_ddic_extractor import SapDdicReport
    from common.services.metadata_manager import MetadataManager

    bq = MagicMock()
    bq.return_value.extract_table.side_effect = NotFound("missing")
    monkeypatch.setattr(catalog_extractor, "BigQueryMetadataExtractor", bq)
    manager = MetadataManager(workspace_root=tmp_path)
    report = SapDdicReport()
    fake = FakeBigQuery(_present(ALL), _rows())
    ctx = _context_with_fake(fake)

    saved = catalog_extractor.extract_direct_bigquery_metadata(
        target_info=_direct_target(),
        manager=manager,
        table_filter="zcust",
        ddic_context=ctx,
        ddic_report=report,
    )
    assert saved == 1
    cached = manager.get_table_metadata("sap_raw", "zcust", category="raw")
    assert cached is not None
    assert cached.table_properties.table_type == "DDIC_ONLY"
    assert report.ddic_only == [("proj-1.sap_raw_ds", "ZCUST")]

    with pytest.raises(NotFound):
        catalog_extractor.extract_direct_bigquery_metadata(
            target_info=_direct_target(),
            manager=manager,
            table_filter="znothere",
            ddic_context=ctx,
            ddic_report=report,
        )


def test_foundation_keeps_raw_ddic_description() -> None:
    from common.services.metadata_extractors.foundation_extractor import (
        enrich_foundation_with_raw_schema,
    )

    raw = _raw_meta()
    apply_ddic_to_metadata(raw, _ddic_table())
    foundation = TableMetadata(
        table_name="zcust",
        module_id="erp",
        columns=[
            ColumnMetadata(name="mandt", data_type="STRING"),
            ColumnMetadata(name="zznote", data_type="STRING", description="Foundation note"),
        ],
    )
    enrich_foundation_with_raw_schema(foundation, raw)
    cols = {c.name: c for c in foundation.columns}
    assert cols["mandt"].description == "Client"
    assert cols["zznote"].description == "Foundation note"
    assert cols["mandt"].sap is not None


def test_markdown_renders_sap_section() -> None:
    meta = _raw_meta()
    ddic = _ddic_table()
    ddic.fields[1].domain = "KUNNR"
    ddic.fields[1].domain_values = []
    ddic.fields[2].domain = "ZNOTE"
    from common.schemas.metadata_schema import SapDomainValue

    ddic.fields[2].domain_values = [SapDomainValue(value="A", text="Open | active")]
    apply_ddic_to_metadata(meta, ddic)
    md = meta.to_markdown()
    assert "#### SAP Data Dictionary (DDIC)" in md
    assert "**SAP Table:** `ZCUST` | **Table Class:** `TRANSP`" in md
    assert "| `_bic_zfoo` | - | - | DEC(15,2) |" in md
    assert "- `zznote` (ZNOTE): `A` Open \\| active" in md
    assert "#### SAP Data Dictionary" not in TableMetadata(table_name="t").to_markdown()


def test_search_matches_sap_data_element(tmp_path: Any) -> None:
    from common.services.metadata_manager import MetadataManager

    manager = MetadataManager(workspace_root=tmp_path)
    meta = _raw_meta()
    ddic = _ddic_table()
    ddic.fields[1].data_element = "KUNNR_DE"
    apply_ddic_to_metadata(meta, ddic)
    manager.save_table_metadata(meta)
    results = manager.search_metadata("kunnr_de")
    assert results and results[0].matching_columns[0].matched_in == ["sap_data_element"]


# ------------------------------------------------------------------ foreign keys (DD08L/DD05S)


class FilteringBigQuery(FakeBigQuery):
    """Like FakeBigQuery, but applies the ``<col> IN UNNEST(@vals)`` filter."""

    def _query(self, sql: str, job_config: Any = None) -> MagicMock:
        job = super()._query(sql, job_config)
        match = re.search(r"WHERE (\w+) IN UNNEST\(@vals\)", sql)
        if match:
            vals = set(self.calls[-1][1]["vals"])
            job.result.return_value = [
                r for r in job.result.return_value if r.get(match.group(1)) in vals
            ]
        return job


def _fk_rows() -> dict[str, list[dict[str, Any]]]:
    rows = _rows()
    rows["dd03l"] = DD03L_ROWS + [
        {"tabname": "KNA1", "fieldname": "MANDT", "position": "0001", "keyflag": "X"},
        {"tabname": "KNA1", "fieldname": "KUNNR", "position": "0002", "keyflag": "X"},
        {"tabname": "KNA1", "fieldname": "NAME1", "position": "0003", "keyflag": ""},
        {"tabname": "ZSTAT", "fieldname": "MANDT", "position": "0001", "keyflag": "X"},
        {"tabname": "ZSTAT", "fieldname": "SPRAS", "position": "0002", "keyflag": "X"},
        {"tabname": "ZSTAT", "fieldname": "STAT", "position": "0003", "keyflag": "X"},
        {"tabname": "ZSTAT", "fieldname": "TYP", "position": "0004", "keyflag": "X"},
    ]
    rows["dd08l"] = [
        {
            "tabname": "ZCUST",
            "fieldname": "KUNNR",
            "checktable": "KNA1",
            "cardleft": "C",
            "card": "CN",
        },
        {"tabname": "ZCUST", "fieldname": "STATUS", "checktable": "ZSTAT", "frkart": "TEXT"},
    ]
    rows["dd05s"] = [
        {"tabname": "ZCUST", "fieldname": "KUNNR", "primpos": "0002", "fortable": "ZCUST",
         "forkey": "KUNNR"},
        {"tabname": "ZCUST", "fieldname": "KUNNR", "primpos": "0001", "fortable": "ZCUST",
         "forkey": "MANDT"},
        {"tabname": "ZCUST", "fieldname": "STATUS", "primpos": "0001", "fortable": "ZCUST",
         "forkey": "MANDT"},
        {"tabname": "ZCUST", "fieldname": "STATUS", "primpos": "0002", "fortable": "SYST",
         "forkey": "LANGU"},
        {"tabname": "ZCUST", "fieldname": "STATUS", "primpos": "0003", "fortable": "ZCUST",
         "forkey": "STATUS"},
        {"tabname": "ZCUST", "fieldname": "STATUS", "primpos": "0004", "fortable": "*",
         "forkey": ""},
    ]  # fmt: skip
    return rows


def test_foreign_keys_resolve_check_fields_from_primpos() -> None:
    fake = FilteringBigQuery(_present(ALL), _fk_rows())
    result = _extractor(fake).fetch(["ZCUST"])

    assert set(result.tables) == {"ZCUST"}
    kunnr, status = result.tables["ZCUST"].foreign_keys
    assert (kunnr.field, kunnr.check_table, kunnr.cardinality) == ("KUNNR", "KNA1", "C:CN")
    assert [(f.check_field, f.field) for f in kunnr.fields] == [
        ("MANDT", "MANDT"),
        ("KUNNR", "KUNNR"),
    ]
    assert (status.check_table, status.fk_type) == ("ZSTAT", "TEXT")
    assert [
        (f.check_field, f.field, f.constant, f.system_field, f.generic) for f in status.fields
    ] == [
        ("MANDT", "MANDT", None, None, None),
        ("SPRAS", None, None, "SY-LANGU", None),
        ("STAT", "STATUS", None, None, None),
        ("TYP", None, None, None, True),
    ]
    # The check tables' keys are read with one extra parameterized DD03L query.
    check_query = [p for sql, p in fake.data_calls() if "keyflag" in sql and "rollname" not in sql]
    assert check_query == [{"vals": ["KNA1", "ZSTAT"]}]


def test_foreign_keys_map_to_bigquery_columns() -> None:
    fake = FilteringBigQuery(_present(ALL), _fk_rows())
    ddic = _extractor(fake).fetch(["ZCUST"]).tables["ZCUST"]
    meta = TableMetadata(
        category="raw",
        table_name="zcust",
        columns=[ColumnMetadata(name=n, data_type="STRING") for n in ("mandt", "kunnr", "status")],
    )
    apply_ddic_to_metadata(meta, ddic)

    sap_table = meta.table_properties.sap
    assert sap_table is not None and sap_table.foreign_keys is not None
    fks = sap_table.foreign_keys
    assert [(fk.column, fk.check_table) for fk in fks] == [("kunnr", "KNA1"), ("status", "ZSTAT")]
    assert [f.column for f in fks[0].fields] == ["mandt", "kunnr"]
    dumped = yaml.safe_load(meta.to_yaml())
    assert dumped["tableProperties"]["sap"]["foreignKeys"][0]["checkTable"] == "KNA1"
    md = meta.to_markdown()
    assert "#### Foreign Keys (DDIC)" in md
    assert "`ZSTAT.SPRAS = SY-LANGU`" in md and "`ZSTAT.TYP (generic)`" in md


def test_foreign_keys_without_dd05s_keep_the_check_table() -> None:
    present = _present([t for t in ALL if t != "dd05s"])
    result = _extractor(FilteringBigQuery(present, _fk_rows())).fetch(["ZCUST"])

    assert "DD05S" in result.missing_ddic_tables
    fks = result.tables["ZCUST"].foreign_keys
    assert [(fk.check_table, fk.fields) for fk in fks] == [("KNA1", []), ("ZSTAT", [])]
    (line,) = describe_missing_ddic_tables(result.missing_ddic_tables, "p.d")
    assert "foreign key field assignments (join conditions)" in line


@pytest.mark.parametrize(
    ("fortable", "forkey", "expected"),
    [
        ("'A'", None, {"constant": "A"}),
        ("*", "'X'", {"constant": "X"}),
        ("SY", "MANDT", {"system_field": "SY-MANDT"}),
        ("*", None, {"generic": True}),
        ("ZCUST", "KUNNR", {"field": "KUNNR"}),
        ("T001W", "LAND1", {"field": "LAND1", "from_table": "T001W"}),
    ],
)
def test_dd05s_assignment_kinds(fortable: str, forkey: str | None, expected: dict) -> None:
    from common.services.metadata_extractors.sap_ddic_extractor import _foreign_key_field

    item = _foreign_key_field(1, "CHK", "ZCUST", {"fortable": fortable, "forkey": forkey})
    got = item.model_dump(exclude_none=True, exclude={"position", "check_field"})
    assert got == expected


def test_product_fetch_preserves_sap_ddic_on_upstream_raw_and_foundation(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from common.schemas.config_schema import GlobalConfig
    from common.services.dataform_compiler import (
        DataformActionDescriptor,
        DataformCompilationGraph,
        DataformTableAction,
        DataformTarget,
    )
    from common.services.metadata_extractors import foundation_extractor
    from common.services.metadata_extractors.product_extractor import extract_product_metadata
    from common.services.metadata_extractors.sap_ddic_extractor import SapDdicReport
    from common.services.metadata_manager import MetadataManager
    from common.services.workspace_resolver import WorkspaceResolver

    bq = MagicMock()
    raw = _raw_meta()
    raw.table_name = "raw_zcust"
    bq.return_value.extract_table.return_value = raw
    monkeypatch.setattr(foundation_extractor, "BigQueryMetadataExtractor", bq)
    fake = FilteringBigQuery(_present(ALL), _fk_rows())
    monkeypatch.setattr(
        foundation_extractor,
        "resolve_sap_ddic_context",
        lambda _cfg, _src: _context_with_fake(fake),
    )

    workspace = WorkspaceResolver.resolve(
        GlobalConfig.model_validate(
            {
                "buildEnvironment": {"buildProjectId": "proj-1"},
                "data": {
                    "bigQueryLocation": "US",
                    "datasets": [
                        {"id": "sap_raw", "projectId": "proj-1", "datasetId": "sap_raw_ds"},
                        {"id": "sap_foundation", "projectId": "proj-1", "datasetId": "sap_fnd"},
                        {"id": "sap_prod", "projectId": "proj-1", "datasetId": "sap_prod"},
                    ],
                    "modules": {
                        "foundations": [
                            {
                                "moduleId": "erp",
                                "modulePath": "cortex.sap.foundations.sap",
                                "dataSourceId": "sap_raw",
                                "dataTargetId": "sap_foundation",
                                "moduleSettings": {"sapVersion": "s4", "mandt": "100"},
                                "inlineTableSettings": {
                                    "common": [
                                        {
                                            "source": {
                                                "tableName": "raw_zcust",
                                                "sapTableName": "zcust",
                                            }
                                        }
                                    ]
                                },
                            }
                        ],
                        "products": [
                            {
                                "moduleId": "cust_product",
                                "modulePath": "cortex.sap.products.customers",
                                "dataTargetId": "sap_prod",
                                "dependencyBindings": {"sapModule": "erp"},
                            }
                        ],
                    },
                },
            }
        )
    )

    graph = DataformCompilationGraph(
        tables=[
            DataformTableAction(
                name="zcust",
                target=DataformTarget(schema="sap_fnd", name="zcust"),
                type="operations",
                query="SELECT mandt, kunnr, zznote FROM `proj-1.sap_raw_ds.raw_zcust`",
                file_name="definitions/cortex/sap/foundations/erp/zcust.sqlx",
                dependency_targets=[DataformTarget(schema="sap_raw_ds", name="raw_zcust")],
                action_descriptor=DataformActionDescriptor(),
            ),
            DataformTableAction(
                name="cust_mart",
                target=DataformTarget(schema="sap_prod", name="cust_mart"),
                type="table",
                query="SELECT mandt, kunnr, zznote FROM `proj-1.sap_fnd.zcust`",
                file_name="definitions/cortex/sap/products/cust_product/cust_mart.sqlx",
                dependency_targets=[DataformTarget(schema="sap_fnd", name="zcust")],
                action_descriptor=DataformActionDescriptor(),
            ),
        ]
    )

    manager = MetadataManager(workspace_root=tmp_path)
    report = SapDdicReport()
    counts = extract_product_metadata(
        target_info={
            "category": "products",
            "module_id": "cust_product",
            "definitions_dir": "definitions/cortex/sap/products/cust_product",
            "module_path": "cortex.sap.products.customers",
            "target_project_id": "proj-1",
            "target_dataset_id": "sap_prod",
        },
        graph=graph,
        manager=manager,
        workspace=workspace,
        skip_upstream_extraction=False,
        ddic_report=report,
    )

    assert counts == {"products": 1, "foundations": 1, "raw": 1}
    assert report.enriched == 1

    cached_raw = manager.get_table_metadata("sap_raw", "raw_zcust", category="raw")
    assert cached_raw is not None
    assert cached_raw.table_properties.primary_keys == ["mandt", "kunnr"]
    assert cached_raw.table_properties.sap is not None
    assert cached_raw.table_properties.sap.sap_table_name == "ZCUST"
    assert cached_raw.table_properties.sap.foreign_keys is not None

    cached_fnd = manager.get_table_metadata("erp", "zcust", category="foundations")
    assert cached_fnd is not None
    assert cached_fnd.table_properties.primary_keys == ["mandt", "kunnr"]
    mandt_col = cached_fnd.get_column("mandt")
    assert mandt_col is not None and mandt_col.description == "Client"
    assert mandt_col.sap is not None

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

"""Unit tests for ErdService and the `cortex-metadata erd` command (offline, cache only)."""

from __future__ import annotations

import json
import pathlib

import pytest

from common.schemas.metadata_schema import (
    ColumnMetadata,
    DependencyReference,
    SapForeignKey,
    SapForeignKeyField,
    SapTableInfo,
    TableMetadata,
    TableProperties,
)
from common.services.erd_service import ErdService
from common.services.metadata_manager import MetadataManager
from tools.metadata import main

PROJECT = "p"
FND = "my_fnd"
PRD = "my_prd"


def _cols(*names: str) -> list[ColumnMetadata]:
    return [
        ColumnMetadata(name=n, data_type="DATE" if n.startswith("date") else "STRING")
        for n in names
    ]


def _foundation(table: str, keys: list[str], cols: list[str]) -> TableMetadata:
    return TableMetadata(
        category="foundations",
        module_id="fnd",
        project_id=PROJECT,
        dataset_id=FND,
        table_name=table,
        compiled_query=f"SELECT * FROM `{PROJECT}.raw.{table}`",
        table_properties=TableProperties(primary_keys=keys),
        columns=_cols(*cols),
    )


def _product(
    table: str, sql: str, keys: list[str], cols: list[str], deps: list[str]
) -> TableMetadata:
    return TableMetadata(
        category="products",
        module_id="prd",
        project_id=PROJECT,
        dataset_id=PRD,
        table_name=table,
        source_type="dataform_compiled_sql",
        compiled_query=sql,
        table_properties=TableProperties(
            unique_keys=keys,
            dependencies=[
                DependencyReference(category="foundations", module_id="fnd", table_name=d)
                for d in deps
            ],
        ),
        columns=_cols(*cols),
    )


@pytest.fixture
def manager(tmp_path: pathlib.Path) -> MetadataManager:
    mgr = MetadataManager(workspace_root=tmp_path)
    mgr.save_table_metadata(
        _foundation("kna1", ["mandt", "kunnr"], ["mandt", "kunnr", "adrnr", "land1"])
    )
    mgr.save_table_metadata(
        _foundation(
            "adrc",
            ["client", "addrnumber", "date_from", "nation"],
            ["client", "addrnumber", "date_from", "nation", "city1"],
        )
    )
    mgr.save_table_metadata(_foundation("t005", ["mandt", "land1"], ["mandt", "land1", "landx"]))
    return mgr


def _save(manager: MetadataManager, meta: TableMetadata) -> ErdService:
    manager.save_table_metadata(meta)
    return ErdService(manager)


def _joins(result):
    return [r for r in result.relationships if r.kind == "join"]


def test_partial_key_left_join_covered_by_grain(manager: MetadataManager):
    sql = (
        "SELECT k.mandt AS client, k.kunnr AS customer, a.date_from AS valid_from, a.city1 AS city "
        f"FROM `{PROJECT}.{FND}.kna1` AS k LEFT JOIN `{PROJECT}.{FND}.adrc` AS a "
        "ON k.adrnr = a.addrnumber AND k.mandt = a.client AND a.nation = ''"
    )
    svc = _save(
        manager,
        _product(
            "customers",
            sql,
            ["client", "customer", "valid_from"],
            ["client", "customer", "valid_from", "city"],
            ["kna1", "adrc"],
        ),
    )
    res = svc.get_table_erd("prd", "customers")
    assert res is not None

    (join,) = _joins(res)
    assert (join.left, join.right) == ("foundations/fnd/kna1", "foundations/fnd/adrc")
    assert join.pairs == [("adrnr", "addrnumber"), ("mandt", "client")]
    assert join.right_filters == ["nation"]
    assert join.right_key_coverage == (3, 4)
    assert join.missing_right_keys == ["date_from"]
    assert (join.right_cardinality, join.right_optional) == ("many", True)
    assert res.warnings == []  # date_from is part of the product grain
    assert any("grain includes the missing key columns (date_from)" in n for n in res.notes)
    assert res.entities["products/prd/customers"].key_sources == {
        "client": "kna1.mandt",
        "customer": "kna1.kunnr",
        "valid_from": "adrc.date_from",
    }
    mermaid = ErdService.format_mermaid(res)
    assert mermaid.startswith("erDiagram")
    assert (
        'KNA1 }o--o{ ADRC : "LEFT: adrnr=addrnumber AND mandt=client (+filter nation)"' in mermaid
    )
    assert "KNA1 ||--o{ CUSTOMERS" in mermaid


def test_fan_out_not_in_grain_is_a_warning(manager: MetadataManager):
    sql = (
        "SELECT k.mandt AS client, k.kunnr AS customer, a.city1 AS city "
        f"FROM `{PROJECT}.{FND}.kna1` AS k JOIN `{PROJECT}.{FND}.adrc` AS a "
        "ON k.adrnr = a.addrnumber AND k.mandt = a.client"
    )
    svc = _save(
        manager,
        _product(
            "customers",
            sql,
            ["client", "customer"],
            ["client", "customer", "city"],
            ["kna1", "adrc"],
        ),
    )
    res = svc.get_table_erd("prd", "customers")
    assert res is not None
    (join,) = _joins(res)
    assert (join.right_cardinality, join.right_optional) == ("many", False)
    assert len(res.warnings) == 1
    assert "Possible fan-out: kna1 -> adrc" in res.warnings[0]
    assert "date_from, nation" in res.warnings[0]
    # kna1 alone defines the grain -> one-to-one grain edge
    (grain,) = [r for r in res.relationships if r.kind == "grain"]
    assert grain.right_cardinality == "one"


def test_full_key_join_is_one_and_using_clause(manager: MetadataManager):
    sql = (
        "SELECT k.mandt, k.kunnr, t.landx "
        f"FROM `{PROJECT}.{FND}.kna1` AS k JOIN `{PROJECT}.{FND}.t005` AS t USING (mandt, land1)"
    )
    svc = _save(
        manager,
        _product(
            "cust_country", sql, ["mandt", "kunnr"], ["mandt", "kunnr", "landx"], ["kna1", "t005"]
        ),
    )
    res = svc.get_table_erd("prd", "cust_country")
    assert res is not None
    (join,) = _joins(res)
    assert join.pairs == [("mandt", "mandt"), ("land1", "land1")]
    assert (join.right_cardinality, join.right_optional) == ("one", False)
    assert res.warnings == []
    assert "KNA1 }o--|| T005" in ErdService.format_mermaid(res)


def test_cte_union_and_implicit_join_are_traced_to_base_tables(manager: MetadataManager):
    sql = (
        f"WITH cust AS (SELECT mandt AS client, kunnr, land1 FROM `{PROJECT}.{FND}.kna1`), "
        f"ctry AS (SELECT mandt, land1, landx FROM `{PROJECT}.{FND}.t005` "
        f"UNION ALL SELECT mandt, land1, landx FROM `{PROJECT}.{FND}.t005`) "
        "SELECT c.client, c.kunnr, x.landx FROM cust AS c, ctry AS x "
        "WHERE c.client = x.mandt AND c.land1 = x.land1"
    )
    svc = _save(
        manager,
        _product(
            "cte_prod", sql, ["client", "kunnr"], ["client", "kunnr", "landx"], ["kna1", "t005"]
        ),
    )
    res = svc.get_table_erd("prd", "cte_prod")
    assert res is not None
    (join,) = _joins(res)
    assert (join.left, join.right) == ("foundations/fnd/kna1", "foundations/fnd/t005")
    assert join.pairs == [("mandt", "mandt"), ("land1", "land1")]
    assert join.right_cardinality == "one"
    assert res.entities["products/prd/cte_prod"].key_sources == {
        "client": "kna1.mandt",
        "kunnr": "kna1.kunnr",
    }


def test_uncached_dependency_is_reported(manager: MetadataManager):
    sql = (
        "SELECT k.mandt, k.kunnr FROM "
        f"`{PROJECT}.{FND}.kna1` AS k LEFT JOIN `{PROJECT}.{FND}.knvv` AS v ON k.kunnr = v.kunnr"
    )
    svc = _save(
        manager, _product("p2", sql, ["mandt", "kunnr"], ["mandt", "kunnr"], ["kna1", "knvv"])
    )
    res = svc.get_table_erd("prd", "p2")
    assert res is not None
    assert any(
        "foundations/fnd/knvv: declared dependency is not in the metadata cache" in w
        for w in res.warnings
    )
    (join,) = _joins(res)
    assert join.right_key_coverage == (0, 0)  # keys unknown -> many
    assert join.right_cardinality == "many"


def test_observed_erd_for_foundation_tables(manager: MetadataManager):
    sql = (
        "SELECT k.mandt, k.kunnr FROM "
        f"`{PROJECT}.{FND}.kna1` AS k JOIN `{PROJECT}.{FND}.t005` AS t "
        "ON k.mandt = t.mandt AND k.land1 = t.land1"
    )
    svc = _save(
        manager, _product("p3", sql, ["mandt", "kunnr"], ["mandt", "kunnr"], ["kna1", "t005"])
    )
    res = svc.get_observed_erd("fnd", ["kna1", "t005"], category="foundations")
    (join,) = _joins(res)
    assert join.evidence == ["prd.p3"]
    assert "products/prd/p3" not in res.entities
    # Single table -> neighbourhood
    res_one = svc.get_observed_erd("fnd", ["t005"], category="foundations")
    assert set(res_one.entities) == {"foundations/fnd/t005", "foundations/fnd/kna1"}


def test_cli_erd_formats_and_output_file(manager: MetadataManager, tmp_path, capsys):
    sql = (
        "SELECT k.mandt, k.kunnr, t.landx FROM "
        f"`{PROJECT}.{FND}.kna1` AS k JOIN `{PROJECT}.{FND}.t005` AS t USING (mandt, land1)"
    )
    manager.save_table_metadata(
        _product("cc", sql, ["mandt", "kunnr"], ["mandt", "kunnr", "landx"], ["kna1", "t005"])
    )
    root = ["-w", str(tmp_path)]

    assert main(["erd", "prd", "cc", "--no-auto-fetch", *root]) == 0
    assert "\nerDiagram\n" in "\n" + capsys.readouterr().out

    assert main(["erd", "prd", "cc", "-f", "json", "--no-auto-fetch", *root]) == 0
    out = capsys.readouterr().out
    payload = json.loads(out[out.index("{") :])
    assert {r["kind"] for r in payload["relationships"]} == {"join", "grain"}

    out_file = tmp_path / "docs" / "erd.md"
    assert (
        main(["erd", "prd", "cc", "-f", "markdown", "-o", str(out_file), "--no-auto-fetch", *root])
        == 0
    )
    text = out_file.read_text()
    assert "```mermaid" in text and "| From | To | Join |" in text

    assert main(["erd", "prd", "cc", "-f", "dot", "--no-auto-fetch", *root]) == 0
    dot = capsys.readouterr().out
    assert "digraph erd {" in dot and "KNA1 -> T005" in dot and "KNA1 -> CC" in dot

    assert main(["erd", "prd", "missing", "--no-auto-fetch", *root]) == 1


# ------------------------------------------------------------------ declared SAP foreign keys


def _raw_with_fks(table: str, sap_name: str, fks: list[SapForeignKey]) -> TableMetadata:
    return TableMetadata(
        category="raw",
        data_source_id="sap_raw",
        project_id=PROJECT,
        dataset_id="raw",
        table_name=table,
        table_properties=TableProperties(
            sap=SapTableInfo(sap_table_name=sap_name, foreign_keys=fks or None)
        ),
        columns=_cols("mandt", "kunnr"),
    )


def _fnd_on_raw(table: str, keys: list[str], cols: list[str]) -> TableMetadata:
    meta = _foundation(table, keys, cols)
    meta.table_properties.dependencies = [
        DependencyReference(category="raw", data_source_id="sap_raw", table_name=table)
    ]
    return meta


def _kunnr_fk(with_fields: bool = True) -> SapForeignKey:
    fields = [
        SapForeignKeyField(position=1, check_field="MANDT", field="MANDT", column="mandt"),
        SapForeignKeyField(position=2, check_field="KUNNR", field="KUNNR", column="kunnr"),
    ]
    return SapForeignKey(
        field="KUNNR", column="kunnr", check_table="KNA1", fields=fields if with_fields else []
    )


@pytest.fixture
def sap_manager(tmp_path: pathlib.Path) -> MetadataManager:
    mgr = MetadataManager(workspace_root=tmp_path)
    mgr.save_table_metadata(_raw_with_fks("vbak", "VBAK", [_kunnr_fk()]))
    mgr.save_table_metadata(_raw_with_fks("kna1", "KNA1", []))
    mgr.save_table_metadata(
        _fnd_on_raw("vbak", ["mandt", "vbeln"], ["mandt", "vbeln", "kunnr", "netwr"])
    )
    mgr.save_table_metadata(_fnd_on_raw("kna1", ["mandt", "kunnr"], ["mandt", "kunnr", "name1"]))
    return mgr


def test_declared_foreign_keys_in_foundation_erd(sap_manager: MetadataManager):
    svc = ErdService(sap_manager)
    res = svc.get_observed_erd("fnd", ["vbak", "kna1"], category="foundations")

    (rel,) = res.relationships
    assert (rel.kind, rel.join_type) == ("declared", "DDIC FK")
    assert (rel.left, rel.right) == ("foundations/fnd/vbak", "foundations/fnd/kna1")
    assert rel.pairs == [("mandt", "mandt"), ("kunnr", "kunnr")]
    assert (rel.left_cardinality, rel.right_cardinality) == ("many", "one")
    assert rel.evidence == ["SAP DDIC FK VBAK-KUNNR -> KNA1"]
    assert not any("No joins" in n for n in res.notes)
    assert 'VBAK }o..|| KNA1 : "DDIC FK: mandt=mandt AND kunnr=kunnr"' in ErdService.format_mermaid(
        res
    )
    assert "| DDIC FK |" in ErdService.format_markdown(res)
    assert "style=dotted" in ErdService.format_dot(res)

    # One table -> neighbourhood includes tables pointing to it.
    res_one = ErdService(sap_manager).get_observed_erd("fnd", ["kna1"], category="foundations")
    assert set(res_one.entities) == {"foundations/fnd/kna1", "foundations/fnd/vbak"}


def test_product_join_matching_a_declared_foreign_key_gets_evidence(
    sap_manager: MetadataManager,
):
    sql = (
        "SELECT v.mandt, v.vbeln, k.name1 "
        f"FROM `{PROJECT}.{FND}.vbak` AS v LEFT JOIN `{PROJECT}.{FND}.kna1` AS k "
        "ON v.mandt = k.mandt AND v.kunnr = k.kunnr"
    )
    svc = _save(
        sap_manager,
        _product("orders", sql, ["mandt", "vbeln"], ["mandt", "vbeln", "name1"], ["vbak", "kna1"]),
    )
    res = svc.get_table_erd("prd", "orders")
    assert res is not None
    (join,) = _joins(res)
    assert join.evidence == ["SAP DDIC FK VBAK-KUNNR -> KNA1", "prd.orders"]
    assert not [r for r in res.relationships if r.kind == "declared"]

    # In the foundation ERD the observed join absorbs the declared FK (no duplicate edge).
    res_fnd = ErdService(sap_manager).get_observed_erd(
        "fnd", ["vbak", "kna1"], category="foundations"
    )
    (rel,) = res_fnd.relationships
    assert rel.kind == "join" and "SAP DDIC FK VBAK-KUNNR -> KNA1" in rel.evidence


def test_declared_foreign_key_without_dd05s_is_a_note(tmp_path: pathlib.Path):
    mgr = MetadataManager(workspace_root=tmp_path)
    mgr.save_table_metadata(_raw_with_fks("vbak", "VBAK", [_kunnr_fk(with_fields=False)]))
    mgr.save_table_metadata(_raw_with_fks("kna1", "KNA1", []))
    res = ErdService(mgr).get_observed_erd("sap_raw", ["vbak", "kna1"], category="raw")
    assert res.relationships == []
    assert any("without field assignments (no DD05S rows)" in n for n in res.notes)

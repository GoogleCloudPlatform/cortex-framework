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

"""Unit tests for LineageService."""

from __future__ import annotations

import pathlib

import pytest

from common.schemas.metadata_schema import (
    ColumnMetadata,
    DependencyReference,
    TableMetadata,
    TableProperties,
)
from common.services.lineage_service import LineageService
from common.services.metadata_manager import MetadataManager


@pytest.fixture
def mock_metadata_manager(tmp_path: pathlib.Path) -> MetadataManager:
    """Creates a MetadataManager populated with sample foundation and product metadata."""
    manager = MetadataManager(workspace_root=tmp_path)

    # 1. Raw table: sap_raw.bseg
    raw_bseg = TableMetadata(
        category="raw",
        module_id="sap_raw",
        data_source_id="sap_raw",
        project_id="test-proj",
        dataset_id="sap_raw",
        table_name="bseg",
        source_type="bigquery",
        columns=[
            ColumnMetadata(name="mandt", data_type="STRING", is_primary_key=True),
            ColumnMetadata(name="bukrs", data_type="STRING", is_primary_key=True),
            ColumnMetadata(name="dmbtr", data_type="NUMERIC"),
        ],
    )
    manager.save_table_metadata(raw_bseg)

    # 2. Raw table: sap_raw.tcurx
    raw_tcurx = TableMetadata(
        category="raw",
        module_id="sap_raw",
        data_source_id="sap_raw",
        project_id="test-proj",
        dataset_id="sap_raw",
        table_name="tcurx",
        source_type="bigquery",
        columns=[
            ColumnMetadata(name="currkey", data_type="STRING", is_primary_key=True),
            ColumnMetadata(name="currdec", data_type="INTEGER"),
        ],
    )
    manager.save_table_metadata(raw_tcurx)

    # 3. Foundation: erp.bseg
    f_bseg = TableMetadata(
        category="foundations",
        module_id="erp",
        project_id="test-proj",
        dataset_id="cortex_foundations",
        table_name="bseg",
        compiled_query=(
            "CREATE OR REPLACE TABLE `cortex_foundations.bseg` AS "
            "SELECT mandt, bukrs, dmbtr FROM `test-proj.sap_raw.bseg`"
        ),
        table_properties=TableProperties(
            dependencies=[
                DependencyReference(
                    category="raw",
                    data_source_id="sap_raw",
                    table_name="bseg",
                )
            ]
        ),
        columns=[
            ColumnMetadata(name="mandt", data_type="STRING", is_primary_key=True),
            ColumnMetadata(name="bukrs", data_type="STRING", is_primary_key=True),
            ColumnMetadata(name="dmbtr", data_type="NUMERIC"),
        ],
    )
    manager.save_table_metadata(f_bseg)

    # 4. Product: sap_accounting.accounting_item
    p_item = TableMetadata(
        category="products",
        module_id="sap_accounting",
        project_id="test-proj",
        dataset_id="cortex_products",
        table_name="accounting_item",
        source_type="dataform_compiled_sql",
        compiled_query=(
            "SELECT bseg.bukrs AS company_code, "
            "COALESCE(bseg.dmbtr * 1.0, bseg.dmbtr) AS local_amount "
            "FROM `test-proj.cortex_foundations.bseg` AS bseg"
        ),
        table_properties=TableProperties(
            dependencies=[
                DependencyReference(
                    category="foundations",
                    module_id="erp",
                    table_name="bseg",
                )
            ]
        ),
        columns=[
            ColumnMetadata(name="company_code", data_type="STRING", is_primary_key=True),
            ColumnMetadata(name="local_amount", data_type="NUMERIC"),
        ],
    )
    manager.save_table_metadata(p_item)

    return manager


def test_table_lineage_product(mock_metadata_manager: MetadataManager):
    service = LineageService(manager=mock_metadata_manager)
    res = service.get_table_lineage("sap_accounting", "accounting_item")
    assert res is not None
    assert res.target.table_name == "accounting_item"
    assert len(res.target.upstream) == 1

    f_node = res.target.upstream[0]
    assert f_node.table_name == "bseg"
    assert f_node.category == "foundations"
    assert len(f_node.upstream) == 1

    raw_node = f_node.upstream[0]
    assert raw_node.table_name == "bseg"
    assert raw_node.category == "raw"


def test_table_lineage_downstream_consumers(mock_metadata_manager: MetadataManager):
    service = LineageService(manager=mock_metadata_manager)
    res = service.get_table_lineage("erp", "bseg")
    assert res is not None
    assert len(res.downstream_consumers) == 1
    assert res.downstream_consumers[0]["tableName"] == "accounting_item"
    assert res.downstream_consumers[0]["moduleId"] == "sap_accounting"


def test_column_lineage_aliased(mock_metadata_manager: MetadataManager):
    service = LineageService(manager=mock_metadata_manager)
    res = service.get_column_lineage("sap_accounting", "accounting_item", "company_code")
    assert res is not None
    assert res.target_column_name == "company_code"
    assert len(res.root_sources) >= 1
    root = res.root_sources[0]
    assert root.table_name.lower() == "bseg"
    assert root.column_name.lower() == "bukrs"


def test_column_lineage_expression(mock_metadata_manager: MetadataManager):
    service = LineageService(manager=mock_metadata_manager)
    res = service.get_column_lineage("sap_accounting", "accounting_item", "local_amount")
    assert res is not None
    assert res.target_column_name == "local_amount"
    assert res.expression is not None
    assert "COALESCE" in res.expression


def test_formatters(mock_metadata_manager: MetadataManager):
    service = LineageService(manager=mock_metadata_manager)
    tbl_res = service.get_table_lineage("sap_accounting", "accounting_item")
    assert tbl_res is not None

    tree_str = service.format_table_lineage_tree(tbl_res)
    assert "accounting_item" in tree_str
    assert "erp.bseg" in tree_str

    mermaid_str = service.format_table_mermaid(tbl_res)
    assert "graph LR" in mermaid_str
    assert "accounting_item" in mermaid_str

    col_res = service.get_column_lineage("sap_accounting", "accounting_item", "company_code")
    assert col_res is not None

    col_tree = service.format_column_lineage_tree(col_res)
    assert "company_code" in col_tree

    col_mermaid = service.format_column_mermaid(col_res)
    assert "graph LR" in col_mermaid


@pytest.mark.parametrize(
    "sql_expr, expected_type, expected_badge",
    [
        ("COALESCE(bseg.dmbtr * tcurx.currdec, bseg.dmbtr)", "CURRENCY_SCALING", "💱"),
        ("SUM(bseg.dmbtr)", "AGGREGATION", "📈"),
        ("ROW_NUMBER() OVER (PARTITION BY mandt ORDER BY cpudt)", "WINDOW_FUNCTION", "🪟"),
        ("CASE WHEN blart = 'DZ' THEN 'Payment' ELSE 'Other' END", "CONDITIONAL", "🔀"),
        ("FARM_FINGERPRINT(CONCAT(mandt, bukrs, belnr))", "HASH_MASK", "🔒"),
        ("SAFE_CAST(gjahr AS INT64)", "TYPE_CAST", "🔄"),
        ("CONCAT(bukrs, '-', belnr)", "STRING_MANIPULATION", "✂️"),
        ("dmbtr * 1.25", "CALCULATION", "➗"),
        ("bseg.bukrs", "DIRECT", "➡️"),
    ],
)
def test_classify_transformation_types(sql_expr: str, expected_type: str, expected_badge: str):
    """Verifies that SQL expressions are accurately classified into standard categories."""
    tf_type, badge, label = LineageService.classify_transformation(sql_expr, [])
    assert tf_type == expected_type
    assert badge == expected_badge
    assert label is not None


def test_column_lineage_expands_select_star_from_cached_schema(tmp_path: pathlib.Path):
    """Foundation CDC SQL is `SELECT *`; roots must still reach raw via the cached schemas."""
    manager = MetadataManager(workspace_root=tmp_path)
    cols = [
        ColumnMetadata(name="mandt", data_type="STRING"),
        ColumnMetadata(name="kunnr", data_type="STRING"),
        ColumnMetadata(name="ort01", data_type="STRING"),
        ColumnMetadata(name="recordstamp", data_type="TIMESTAMP"),
    ]
    manager.save_table_metadata(
        TableMetadata(
            category="raw",
            module_id="crm_raw",
            data_source_id="crm_raw",
            project_id="p",
            dataset_id="my_raw",
            table_name="kna1",
            source_type="bigquery",
            columns=cols,
        )
    )
    manager.save_table_metadata(
        TableMetadata(
            category="foundations",
            module_id="my_erp",
            project_id="p",
            dataset_id="my_fnd",
            table_name="kna1",
            compiled_query=(
                "SELECT * FROM (SELECT *, ROW_NUMBER() OVER (PARTITION BY kunnr, mandt "
                "ORDER BY recordstamp DESC) AS rn FROM `p.my_raw.kna1` WHERE recordstamp >= "
                "(SELECT IFNULL(MAX(recordstamp), TIMESTAMP('1940-12-25')) FROM `p.my_fnd.kna1`)"
                ") WHERE rn = 1"
            ),
            table_properties=TableProperties(
                dependencies=[
                    DependencyReference(category="raw", data_source_id="crm_raw", table_name="kna1")
                ]
            ),
            columns=cols,
        )
    )
    manager.save_table_metadata(
        TableMetadata(
            category="products",
            module_id="customers",
            project_id="p",
            dataset_id="my_products",
            table_name="customers",
            source_type="dataform_compiled_sql",
            compiled_query="SELECT k.ort01 AS city FROM `p.my_fnd.kna1` AS k",
            table_properties=TableProperties(
                dependencies=[
                    DependencyReference(
                        category="foundations", module_id="my_erp", table_name="kna1"
                    )
                ]
            ),
            columns=[ColumnMetadata(name="city", data_type="STRING")],
        )
    )

    res = LineageService(manager=manager).get_column_lineage("customers", "customers", "city")

    assert res is not None
    assert [(s.category, s.module_id, s.table_name, s.column_name) for s in res.direct_sources] == [
        ("foundations", "my_erp", "kna1", "ort01")
    ]
    assert [
        (s.category, s.module_id, s.table_name, s.column_name, s.data_type)
        for s in res.root_sources
    ] == [("raw", "crm_raw", "kna1", "ort01", "STRING")]


def test_column_lineage_chain_and_mermaid_show_every_hop(tmp_path: pathlib.Path):
    """Mermaid must draw raw -> foundation -> product, not jump from raw to product."""
    manager = MetadataManager(workspace_root=tmp_path)
    cols = [ColumnMetadata(name="mandt", data_type="STRING")]
    manager.save_table_metadata(
        TableMetadata(
            category="raw",
            module_id="crm_raw",
            data_source_id="crm_raw",
            project_id="p",
            dataset_id="my_raw",
            table_name="kna1",
            source_type="bigquery",
            columns=cols,
        )
    )
    manager.save_table_metadata(
        TableMetadata(
            category="foundations",
            module_id="my_erp",
            project_id="p",
            dataset_id="my_fnd",
            table_name="kna1",
            compiled_query="SELECT * FROM `p.my_raw.kna1`",
            table_properties=TableProperties(
                dependencies=[
                    DependencyReference(category="raw", data_source_id="crm_raw", table_name="kna1")
                ]
            ),
            columns=cols,
        )
    )
    manager.save_table_metadata(
        TableMetadata(
            category="products",
            module_id="customers",
            project_id="p",
            dataset_id="my_prd",
            table_name="customers",
            source_type="dataform_compiled_sql",
            compiled_query="SELECT k.mandt AS client FROM `p.my_fnd.kna1` AS k",
            table_properties=TableProperties(
                dependencies=[
                    DependencyReference(
                        category="foundations", module_id="my_erp", table_name="kna1"
                    )
                ]
            ),
            columns=[ColumnMetadata(name="client", data_type="STRING")],
        )
    )
    service = LineageService(manager=manager)
    res = service.get_column_lineage("customers", "customers", "client")

    assert res is not None
    (hop,) = res.upstream
    assert (hop.target_category, hop.target_module_id, hop.target_column_name) == (
        "foundations",
        "my_erp",
        "mandt",
    )
    assert [(s.category, s.module_id, s.data_type) for s in hop.direct_sources] == [
        ("raw", "crm_raw", "STRING")
    ]
    mermaid = service.format_multi_column_mermaid([res])
    assert "col_raw_crm_raw_kna1_mandt --> col_foundations_my_erp_kna1_mandt" in mermaid
    assert (
        "col_foundations_my_erp_kna1_mandt --> col_products_customers_customers_client" in mermaid
    )
    assert "col_raw_crm_raw_kna1_mandt --> col_products" not in mermaid

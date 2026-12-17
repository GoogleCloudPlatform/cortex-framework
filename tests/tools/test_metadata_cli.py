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

"""Unit tests for cortex-metadata CLI tool (tools.metadata)."""

import json
import pathlib
from unittest.mock import MagicMock, patch

import pytest

from common.schemas.config_schema import GlobalConfig
from common.schemas.metadata_schema import (
    ColumnMetadata,
    DependencyReference,
    TableMetadata,
    TableProperties,
)
from common.services.dataform_compiler import (
    DataformActionDescriptor,
    DataformColumnDescriptor,
    DataformCompilationGraph,
    DataformTableAction,
    DataformTarget,
)
from common.services.metadata_manager import MetadataManager
from common.services.workspace_resolver import ResolvedWorkspace, WorkspaceResolver
from tools.metadata import main, resolve_target_config


def _get_col(table_meta: TableMetadata, col_name: str) -> ColumnMetadata:
    """Helper to extract a non-null ColumnMetadata from TableMetadata in tests."""
    col = table_meta.get_column(col_name)
    assert col is not None, f"Column '{col_name}' not found in table '{table_meta.table_name}'"
    return col


@pytest.fixture(autouse=True)
def _no_live_ddic_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    """Foundation fetches in these tests must not query SAP DDIC tables in BigQuery."""
    monkeypatch.setattr(
        "common.services.metadata_extractors.foundation_extractor.resolve_sap_ddic_context",
        lambda *args, **kwargs: None,
    )


@pytest.fixture
def sample_workspace() -> ResolvedWorkspace:
    """Fixture providing a ResolvedWorkspace backed by real built-in blueprints."""
    global_config = GlobalConfig.model_validate(
        {
            "buildEnvironment": {"buildProjectId": "test-build-project"},
            "data": {
                "bigQueryLocation": "US",
                "datasets": [
                    {
                        "id": "sap_raw",
                        "projectId": "test-raw-proj",
                        "datasetId": "CORTEX_SAP_RAW",
                    },
                    {
                        "id": "sap_foundation",
                        "projectId": "test-tgt-proj",
                        "datasetId": "CORTEX_SAP_FOUNDATION",
                    },
                    {
                        "id": "sap_products",
                        "projectId": "test-tgt-proj",
                        "datasetId": "CORTEX_SAP_PRODUCTS",
                    },
                ],
                "modules": {
                    "catalogs": [
                        {
                            "id": "sap_bdc_catalog",
                            "type": "lakehouse_delta_share",
                            "bindsNamespaces": ["sap_bdc"],
                            "connectionSettings": {
                                "catalogId": "sap_bdc_catalog",
                                "projectId": "test-lakehouse-proj",
                                "location": "europe-west3",
                                "shares": [{"shareId": "share_contract_1"}],
                            },
                        }
                    ],
                    "foundations": [
                        {
                            "moduleId": "erp",
                            "modulePath": "cortex.sap.foundations.sap",
                            "dataSourceId": "sap_raw",
                            "dataTargetId": "sap_foundation",
                            "moduleSettings": {"sapVersion": "ecc", "mandt": "100"},
                        }
                    ],
                    "products": [
                        {
                            "moduleId": "sap_plants",
                            "modulePath": "cortex.sap.products.plants_and_storage",
                            "dataTargetId": "sap_products",
                            "dependencyBindings": {"sapModule": "erp"},
                        },
                        {
                            "moduleId": "sap_bdc_supplier_spend_analysis",
                            "modulePath": (
                                "cortex_samples.sap_bdc.products.supplier_spend_analysis"
                            ),
                            "dataTargetId": "sap_foundation",
                            "dependencyBindings": {
                                "sapBdcSupplier": "sap_bdc_catalog.supplier",
                                "sapBdcProcurementConfigurationData": (
                                    "sap_bdc_catalog.procurementconfigurationdata"
                                ),
                                "sapBdcPurchasingOrganization": (
                                    "sap_bdc_catalog.purchasingorganization"
                                ),
                                "sapBdcPurchaseOrder": "sap_bdc_catalog.purchaseorder",
                            },
                        },
                    ],
                },
            },
        }
    )
    return WorkspaceResolver.resolve(global_config)


def test_resolve_target_config_foundation(sample_workspace: ResolvedWorkspace):
    """Verify resolver finds foundation module coordinates."""
    res = resolve_target_config(workspace=sample_workspace, target_id="erp")
    assert res["category"] == "foundations"
    assert res["module_id"] == "erp"
    assert res["data_source_id"] == "sap_raw"
    assert res["raw_project_id"] == "test-raw-proj"
    assert res["raw_dataset_id"] == "CORTEX_SAP_RAW"


def test_resolve_target_config_catalog(sample_workspace: ResolvedWorkspace):
    """Verify resolver finds lakehouse catalog connection settings."""
    res = resolve_target_config(workspace=sample_workspace, target_id="sap_bdc_catalog")
    assert res["category"] == "catalogs"
    assert res["module_id"] == "sap_bdc_catalog"
    assert res["project_id"] == "test-lakehouse-proj"
    assert res["shares"] == ["share_contract_1"]


def test_resolve_target_config_raw_dataset(sample_workspace: ResolvedWorkspace):
    """Verify resolver handles direct dataset ID lookup as raw category."""
    res = resolve_target_config(workspace=sample_workspace, target_id="sap_raw")
    assert res["category"] == "raw"
    assert res["data_source_id"] == "sap_raw"
    assert res["project_id"] == "test-raw-proj"
    assert res["dataset_id"] == "CORTEX_SAP_RAW"


def test_cli_show_and_list_flow(tmp_path: pathlib.Path, capsys):
    """Verify CLI list and show subcommands display cached tables."""
    manager = MetadataManager(workspace_root=tmp_path)
    sample_meta = TableMetadata(
        category="foundations",
        module_id="erp",
        project_id="test-raw-proj",
        dataset_id="CORTEX_SAP_RAW",
        table_name="kna1",
        description="Customer Master",
        table_properties=TableProperties(primary_keys=["mandt", "kunnr"]),
        columns=[
            ColumnMetadata(name="mandt", data_type="STRING", is_primary_key=True),
            ColumnMetadata(name="kunnr", data_type="STRING", is_primary_key=True),
        ],
    )
    manager.save_table_metadata(sample_meta)

    # 1. List
    ret = main(["list", "-w", str(tmp_path)])
    assert ret == 0
    captured_list = capsys.readouterr().out
    assert "FOUNDATIONS" in captured_list
    assert "erp" in captured_list
    assert "kna1" in captured_list

    # 2. Show (default YAML)
    ret_show = main(["show", "erp", "kna1", "-w", str(tmp_path)])
    assert ret_show == 0
    captured_show = capsys.readouterr().out
    assert "tableName: kna1" in captured_show
    assert "category: foundations" in captured_show

    # 2b. Show with module_id only (single table auto-resolution, default YAML)
    ret_show_single = main(["show", "erp", "-w", str(tmp_path)])
    assert ret_show_single == 0
    captured_show_single = capsys.readouterr().out
    assert "tableName: kna1" in captured_show_single

    # 2c. Show with markdown format (-f summary or -f md)
    ret_show_md = main(["show", "erp", "kna1", "-f", "summary", "-w", str(tmp_path)])
    assert ret_show_md == 0
    captured_show_md = capsys.readouterr().out
    assert "### 📊 Table: `kna1` (Foundations: `erp`)" in captured_show_md

    # 2d. Show uncached table (hints fetch command)
    ret_missing = main(["show", "erp", "nonexistent", "-w", str(tmp_path)])
    assert ret_missing == 1
    captured_missing = capsys.readouterr().out
    assert "uv run cortex-metadata fetch -m erp -t nonexistent" in captured_missing

    # 3. Show (JSON)
    ret_json = main(["show", "erp", "kna1", "-f", "json", "-w", str(tmp_path)])
    assert ret_json == 0
    captured_json = capsys.readouterr().out
    json_start = captured_json.find("{")
    json_end = captured_json.rfind("}") + 1
    parsed = json.loads(captured_json[json_start:json_end])
    assert parsed["tableName"] == "kna1"

    # 4. Clear
    ret_clear = main(["clear", "erp", "-w", str(tmp_path)])
    assert ret_clear == 0
    assert manager.get_table_metadata("erp", "kna1") is None


def test_cli_search_flow(tmp_path: pathlib.Path, capsys):
    """Verify CLI search subcommand finds tables and columns in various formats."""
    manager = MetadataManager(workspace_root=tmp_path)
    sample_meta = TableMetadata(
        category="foundations",
        module_id="erp",
        project_id="test-raw-proj",
        dataset_id="CORTEX_SAP_RAW",
        table_name="kna1",
        description="General Data in Customer Master",
        table_properties=TableProperties(primary_keys=["mandt", "kunnr"]),
        columns=[
            ColumnMetadata(name="mandt", data_type="STRING", is_primary_key=True),
            ColumnMetadata(
                name="kunnr", data_type="STRING", is_primary_key=True, description="Customer Number"
            ),
        ],
    )
    manager.save_table_metadata(sample_meta)

    # 1. Search default YAML
    ret_yaml = main(["search", "kunnr", "-w", str(tmp_path)])
    assert ret_yaml == 0
    captured_yaml = capsys.readouterr().out
    assert "tableName: kna1" in captured_yaml
    assert "Customer Number" in captured_yaml

    # 2. Search Markdown / Summary
    ret_md = main(["search", "customer", "-f", "summary", "-w", str(tmp_path)])
    assert ret_md == 0
    captured_md = capsys.readouterr().out
    assert "### 🔍 Metadata Search Results" in captured_md
    assert "erp.kna1" in captured_md

    # 3. Search JSON
    ret_json = main(["search", "kunnr", "-f", "json", "-w", str(tmp_path)])
    assert ret_json == 0
    captured_json = capsys.readouterr().out
    json_start = captured_json.find("{")
    json_end = captured_json.rfind("}") + 1
    parsed = json.loads(captured_json[json_start:json_end])
    assert parsed["query"] == "kunnr"
    assert parsed["totalMatches"] == 1
    assert parsed["matches"][0]["tableName"] == "kna1"

    # 4. Search with module filter
    ret_mod = main(["search", "kunnr", "-m", "erp", "-w", str(tmp_path)])
    assert ret_mod == 0
    assert "tableName: kna1" in capsys.readouterr().out

    # 5. Search with columns only
    ret_cols = main(["search", "kunnr", "--columns-only", "-w", str(tmp_path)])
    assert ret_cols == 0
    assert "tableName: kna1" in capsys.readouterr().out

    # 6. Search no matches
    ret_none = main(["search", "nonexistent_query", "-w", str(tmp_path)])
    assert ret_none == 0
    captured_none = capsys.readouterr().out
    assert "No matches found" in captured_none


@patch("tools.metadata.compile_and_extract_manifest")
@patch("common.services.metadata_extractors.foundation_extractor.BigQueryMetadataExtractor")
@patch("tools.metadata.load_resolved_workspace")
def test_cli_fetch_foundation_flow(
    mock_load_ws,
    mock_extractor_cls,
    mock_compile,
    tmp_path: pathlib.Path,
    sample_workspace: ResolvedWorkspace,
):
    """Verify CLI fetch foundation compiles models and queries BigQuery for raw tables."""
    mock_load_ws.return_value = sample_workspace

    mock_graph = DataformCompilationGraph(
        tables=[
            DataformTableAction(
                name="kna1",
                target=DataformTarget(schema="CORTEX_SAP_FOUNDATION", name="kna1"),
                type="table",
                query="SELECT * FROM kna1",
                file_name="definitions/cortex/sap/foundations/erp/kna1.sqlx",
                dependency_targets=[DataformTarget(name="kna1")],
                action_descriptor=DataformActionDescriptor(
                    description="Customer Master",
                    columns=[DataformColumnDescriptor(path=["kunnr"], description="Customer")],
                ),
            )
        ]
    )
    mock_compile.return_value = mock_graph

    mock_extractor = MagicMock()
    mock_raw_meta = TableMetadata(
        category="raw",
        entry_type="raw_table",
        data_source_id="sap_raw",
        project_id="test-raw-proj",
        dataset_id="CORTEX_SAP_RAW",
        table_name="kna1",
        columns=[ColumnMetadata(name="mandt", data_type="STRING", is_primary_key=True)],
    )
    mock_extractor.extract_table.return_value = mock_raw_meta
    mock_extractor_cls.return_value = mock_extractor

    cfg_dummy = tmp_path / "config" / "config.yaml"
    cfg_dummy.parent.mkdir(parents=True, exist_ok=True)
    cfg_dummy.write_text("{}", encoding="utf-8")

    ret = main(["fetch", "erp", "-c", str(cfg_dummy), "-w", str(tmp_path)])
    assert ret == 0

    manager = MetadataManager(workspace_root=tmp_path)
    foundation_kna1 = manager.get_table_metadata("erp", "kna1", category="foundations")
    assert foundation_kna1 is not None
    assert foundation_kna1.compiled_query is not None
    assert (
        "SELECT" in foundation_kna1.compiled_query and "FROM kna1" in foundation_kna1.compiled_query
    )

    raw_kna1 = manager.get_table_metadata("sap_raw", "kna1", category="raw")
    assert raw_kna1 is not None
    assert raw_kna1.category == "raw"
    assert raw_kna1.entry_type == "raw_table"


@patch("common.services.metadata_extractors.catalog_extractor.CatalogService")
@patch("tools.metadata.load_resolved_workspace")
def test_cli_fetch_catalog_flow(
    mock_load_ws,
    mock_provider_cls,
    tmp_path: pathlib.Path,
    sample_workspace: ResolvedWorkspace,
):
    """Verify CLI fetch catalog queries CatalogService and saves to catalogs category."""
    from common.services.catalog_service import CatalogTableMetadata

    mock_load_ws.return_value = sample_workspace
    mock_provider = MagicMock()
    mock_t1 = CatalogTableMetadata(
        catalog_project="test-lakehouse-proj",
        internal_catalog_id="sap_bdc_catalog",
        physical_catalog_id="sap_bdc_catalog",
        share_name="share1",
        schema_name="supplier",
        table_name="purchasecontract",
    )
    mock_provider.get_records_for_catalog.return_value = [mock_t1]
    mock_provider_cls.return_value = mock_provider

    cfg_dummy = tmp_path / "config" / "config.yaml"
    cfg_dummy.parent.mkdir(parents=True, exist_ok=True)
    cfg_dummy.write_text("{}", encoding="utf-8")

    ret = main(["fetch", "sap_bdc_catalog", "-c", str(cfg_dummy), "-w", str(tmp_path)])
    assert ret == 0

    manager = MetadataManager(workspace_root=tmp_path)
    cat_tbl = manager.get_table_metadata("sap_bdc_catalog", "purchasecontract", category="catalogs")
    assert cat_tbl is not None
    assert cat_tbl.category == "catalogs"
    assert cat_tbl.origin.share_id == "share1"


@patch("common.services.metadata_extractors.catalog_extractor.BigQueryMetadataExtractor")
@patch("tools.metadata.load_resolved_workspace")
def test_cli_fetch_discover_only(
    mock_load_ws,
    mock_extractor_cls,
    tmp_path: pathlib.Path,
    sample_workspace: ResolvedWorkspace,
    capsys,
):
    """Verify CLI fetch with --discover-only lists tables without caching to disk."""
    mock_load_ws.return_value = sample_workspace
    mock_extractor = MagicMock()
    mock_item1 = MagicMock()
    mock_item1.table_id = "kna1"
    mock_item1.table_type = "TABLE"
    mock_item2 = MagicMock()
    mock_item2.table_id = "lfa1"
    mock_item2.table_type = "TABLE"
    mock_extractor.client.list_tables.return_value = [mock_item1, mock_item2]
    mock_extractor_cls.return_value = mock_extractor

    cfg_dummy = tmp_path / "config" / "config.yaml"
    cfg_dummy.parent.mkdir(parents=True, exist_ok=True)
    cfg_dummy.write_text("{}", encoding="utf-8")

    ret = main(["fetch", "sap_raw", "--discover-only", "-c", str(cfg_dummy), "-w", str(tmp_path)])
    assert ret == 0

    captured = capsys.readouterr().out
    assert "Discovered 2 table(s)" in captured
    assert "kna1" in captured
    assert "lfa1" in captured

    # Verify no files were cached to disk
    manager = MetadataManager(workspace_root=tmp_path)
    assert len(manager.list_cached_tables()) == 0


@patch("tools.metadata.compile_and_extract_manifest")
@patch("common.services.metadata_extractors.catalog_extractor.CatalogService")
@patch("tools.metadata.load_resolved_workspace")
def test_cli_fetch_product_with_catalog_dependencies(
    mock_load_ws,
    mock_provider_cls,
    mock_compile,
    tmp_path: pathlib.Path,
    sample_workspace: ResolvedWorkspace,
):
    """Verify product fetch categorizes catalog dependencies correctly."""
    from common.services.catalog_service import CatalogTableMetadata
    from common.services.dataform_compiler import (
        DataformActionDescriptor,
        DataformCompilationGraph,
        DataformTableAction,
        DataformTarget,
    )

    mock_load_ws.return_value = sample_workspace

    mock_act = DataformTableAction(
        target=DataformTarget(name="supplier_spend_analysis", schema_name="CORTEX_SAP_FOUNDATION"),
        file_name="definitions/cortex_samples/sap_bdc/products/sap_bdc_supplier_spend_analysis/supplier_spend_analysis.js",
        query="SELECT * FROM supplier",
        type="view",
        action_descriptor=DataformActionDescriptor(description="Spend view"),
        dependency_targets=[
            DataformTarget(
                name="purchaseorderitem",
                schema_name="sap_bdc_catalog.purchaseorder_v1_demodata.purchaseorder",
            )
        ],
    )
    mock_graph = DataformCompilationGraph(
        tables=[mock_act],
        declarations=[],
    )
    mock_compile.return_value = mock_graph

    mock_provider = MagicMock()
    mock_t1 = CatalogTableMetadata(
        catalog_project="test-lakehouse-proj",
        internal_catalog_id="sap_bdc_catalog",
        physical_catalog_id="sap_bdc_catalog",
        share_name="share1",
        schema_name="purchaseorder",
        table_name="purchaseorderitem",
    )
    mock_provider.get_records_for_catalog.return_value = [mock_t1]
    mock_provider_cls.return_value = mock_provider

    cfg_dummy = tmp_path / "config" / "config.yaml"
    cfg_dummy.parent.mkdir(parents=True, exist_ok=True)
    cfg_dummy.write_text("{}", encoding="utf-8")

    ret = main(
        ["fetch", "sap_bdc_supplier_spend_analysis", "-c", str(cfg_dummy), "-w", str(tmp_path)]
    )
    assert ret == 0

    manager = MetadataManager(workspace_root=tmp_path)
    prod_meta = manager.get_table_metadata(
        "sap_bdc_supplier_spend_analysis", "supplier_spend_analysis", category="products"
    )
    assert prod_meta is not None
    assert len(prod_meta.table_properties.dependencies) == 1
    dep = prod_meta.table_properties.dependencies[0]
    assert dep.category == "catalogs"
    assert dep.module_id == "sap_bdc_catalog"
    assert dep.table_name == "purchaseorderitem"


@patch("tools.metadata.extract_catalog_metadata")
@patch("tools.metadata.compile_and_extract_manifest")
@patch("tools.metadata.load_resolved_workspace")
def test_cli_fetch_all_workspace_modules(
    mock_load_ws,
    mock_compile,
    mock_extract_catalog,
    tmp_path: pathlib.Path,
    sample_workspace: ResolvedWorkspace,
):
    """Verify CLI fetch with no module_id iterates over all catalogs, foundations, and products."""
    import json

    mock_load_ws.return_value = sample_workspace
    mock_compile.return_value = DataformCompilationGraph(tables=[], declarations=[])
    mock_extract_catalog.return_value = 5

    cfg_dummy = tmp_path / "config" / "config.yaml"
    cfg_dummy.parent.mkdir(parents=True, exist_ok=True)
    cfg_dummy.write_text("{}", encoding="utf-8")

    # Run fetch without module_id
    ret = main(["fetch", "-c", str(cfg_dummy), "-w", str(tmp_path)])
    assert ret == 0

    # Run fetch with explicit 'all'
    ret_all = main(["fetch", "all", "-c", str(cfg_dummy), "-w", str(tmp_path)])
    assert ret_all == 0

    assert mock_extract_catalog.called
    assert mock_compile.call_count == 2

    # Verify JSONL log has full scope fetch entries
    manager = MetadataManager(workspace_root=tmp_path)
    log_file = manager.cache_dir / ".sync_log.jsonl"
    assert log_file.exists()
    lines = [
        json.loads(line)
        for line in log_file.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    fetch_entries = [e for e in lines if e.get("action") == "fetch"]
    assert len(fetch_entries) == 2
    assert fetch_entries[0]["scope"] == "full"
    assert fetch_entries[1]["scope"] == "full"


@patch("tools.metadata.compile_and_extract_manifest")
@patch("common.services.metadata_extractors.foundation_extractor.BigQueryMetadataExtractor")
@patch("tools.metadata.load_resolved_workspace")
def test_cli_fetch_foundation_enriches_columns_from_raw(
    mock_load_ws,
    mock_extractor_cls,
    mock_compile,
    tmp_path: pathlib.Path,
    sample_workspace: ResolvedWorkspace,
):
    """Verify foundation metadata combines curated descriptions with raw physical data types."""
    mock_load_ws.return_value = sample_workspace

    mock_graph = DataformCompilationGraph(
        tables=[
            DataformTableAction(
                name="kna1",
                target=DataformTarget(schema="CORTEX_SAP_FOUNDATION", name="kna1"),
                type="operations",
                query="BEGIN MERGE ... END;",
                file_name="definitions/cortex/sap/foundations/erp/kna1.sqlx",
                dependency_targets=[DataformTarget(name="kna1")],
                action_descriptor=DataformActionDescriptor(
                    description="General Data in Customer Master",
                    columns=[
                        DataformColumnDescriptor(path=["kunnr"], description="Customer"),
                        DataformColumnDescriptor(path=["mandt"], description="Client (Mandant)"),
                    ],
                ),
            )
        ]
    )
    mock_compile.return_value = mock_graph

    mock_extractor = MagicMock()
    mock_raw_meta = TableMetadata(
        category="raw",
        entry_type="raw_table",
        data_source_id="sap_raw",
        project_id="test-raw-proj",
        dataset_id="CORTEX_SAP_RAW",
        table_name="kna1",
        table_properties=TableProperties(
            table_type="TABLE",
            primary_keys=["mandt", "kunnr"],
        ),
        columns=[
            ColumnMetadata(name="mandt", data_type="STRING", is_primary_key=True),
            ColumnMetadata(name="kunnr", data_type="STRING", is_primary_key=True),
            ColumnMetadata(name="land1", data_type="STRING", is_primary_key=False),
        ],
    )
    mock_extractor.extract_table.return_value = mock_raw_meta
    mock_extractor_cls.return_value = mock_extractor

    cfg_dummy = tmp_path / "config" / "config.yaml"
    cfg_dummy.parent.mkdir(parents=True, exist_ok=True)
    cfg_dummy.write_text("{}", encoding="utf-8")

    ret = main(["fetch", "erp", "-c", str(cfg_dummy), "-w", str(tmp_path)])
    assert ret == 0

    manager = MetadataManager(workspace_root=tmp_path)
    foundation_meta = manager.get_table_metadata("erp", "kna1", category="foundations")
    assert foundation_meta is not None
    assert foundation_meta.table_properties.description == "General Data in Customer Master"
    assert foundation_meta.table_properties.primary_keys == ["mandt", "kunnr"]

    # Verify column enrichment: curated descriptions preserved and physical types attached
    kunnr_col = foundation_meta.get_column("kunnr")
    assert kunnr_col is not None
    assert kunnr_col.description == "Customer"
    assert kunnr_col.is_primary_key is True

    mandt_col = foundation_meta.get_column("mandt")
    assert mandt_col is not None
    assert mandt_col.description == "Client (Mandant)"
    assert mandt_col.is_primary_key is True


def test_extract_metadata_from_compiled_query_strips_comments_and_extracts_projection():
    """Verify SQL comment stripping and column projection extraction in compiled queries."""
    from common.services.metadata_extractors.foundation_extractor import (
        _extract_metadata_from_compiled_query,
    )
    from common.services.sql_rewriter import strip_sql_comments as _strip_sql_comments

    raw_sql = """
    -- This is a comment: ALTER TABLE `tgt` SET OPTIONS (description=\"\"\"Ignore This\"\"\");
    /* Multi-line comment
       ALTER COLUMN `fake` SET OPTIONS (description=\"\"\"Fake Col\"\"\");
    */
    CREATE OR REPLACE TABLE `my_proj.my_ds.kna1`
    PARTITION BY `mandt`, `kunnr`
    AS
    SELECT
      `mandt`,
      `kunnr`,
      `land1`,
      CURRENT_TIMESTAMP() AS `ingest_ts`
    FROM `my_raw.kna1`
    QUALIFY ROW_NUMBER() OVER (PARTITION BY `mandt`, `kunnr`) = 1;

    ALTER TABLE `my_proj.my_ds.kna1` SET OPTIONS (description=\"\"\"Customer Master\"\"\");
    ALTER COLUMN `kunnr` SET OPTIONS (description=\"\"\"Customer Number\"\"\");
    """

    cleaned = _strip_sql_comments(raw_sql)
    assert "Ignore This" not in cleaned
    assert "Fake Col" not in cleaned

    tbl_desc, col_descs, keys, projected = _extract_metadata_from_compiled_query(raw_sql)
    assert tbl_desc == "Customer Master"
    assert col_descs == {"kunnr": "Customer Number"}
    assert keys == ["mandt", "kunnr"]
    assert projected == ["mandt", "kunnr", "land1", "ingest_ts"]


def test_extract_metadata_preserves_composite_keys_with_coalesce_partition_by():
    """Verify AST-based MERGE/window key extraction handles COALESCE(...) cleanly."""
    from common.services.metadata_extractors.foundation_extractor import (
        _extract_metadata_from_compiled_query,
    )

    non_cdc_sql = """
    CREATE OR REPLACE TABLE `my_proj.my_ds.dd03l`
    AS
    SELECT
      COALESCE(`tabname`, '') AS `tabname`,
      COALESCE(`fieldname`, '') AS `fieldname`,
      `position`
    FROM `my_raw.dd03l`
    WHERE TRUE
    QUALIFY ROW_NUMBER() OVER (
        PARTITION BY COALESCE(`tabname`, ''), COALESCE(`fieldname`, ''), `position`
    ) = 1;
    """
    _, _, non_cdc_keys, non_cdc_cols = _extract_metadata_from_compiled_query(non_cdc_sql)
    assert non_cdc_keys == ["tabname", "fieldname", "position"]
    assert non_cdc_cols == ["tabname", "fieldname", "position"]

    force_refresh_sql = """
    BEGIN
      INSERT INTO `my_proj.my_ds.fdsb` (`mandt`, `bukrs`, `avdat`, `recordstamp`, `operation_flag`)
      SELECT
        COALESCE(`mandt`, '') AS `mandt`,
        COALESCE(`bukrs`, '') AS `bukrs`,
        `avdat`,
        `recordstamp`,
        `operation_flag`
      FROM `my_raw.fdsb`
      WHERE TRUE
      QUALIFY ROW_NUMBER() OVER (
          PARTITION BY COALESCE(`mandt`, ''), COALESCE(`bukrs`, ''), `avdat`
          ORDER BY `recordstamp` DESC, IF(`operation_flag` = 'D', 'ZZ', `operation_flag`) DESC
      ) = 1
      AND IFNULL(`operation_flag`, 'I') != 'D';
    END;
    """
    _, _, refresh_keys, _ = _extract_metadata_from_compiled_query(force_refresh_sql)
    assert refresh_keys == ["mandt", "bukrs", "avdat"]

    from common.services.metadata_extractors.foundation_extractor import (
        _extract_metadata_from_compiled_query,
    )
    from common.services.sql_rewriter import extract_merge_on_keys_ast, strip_sql_comments

    # Fixture 1: Compiled sap_initial_value CDC script with guard containing '--vars=' and CASE
    # WHEN inside update_partition_filter. Verify extract_merge_on_keys_ast parses MERGE directly
    # (without falling back to window PARTITION BY) after quote-aware comment stripping.
    sap_initial_cdc_sql = """
IF EXISTS (
  SELECT 1 FROM `my_proj.my_ds.INFORMATION_SCHEMA.TABLES` WHERE table_name = 'vbpa'
) AND NOT EXISTS (
  SELECT 1 FROM `my_proj.my_ds.INFORMATION_SCHEMA.TABLE_OPTIONS`
  WHERE table_name = 'vbpa' AND option_name = 'labels'
    AND REGEXP_CONTAINS(option_value, r'cortex_null_pk_handling.*sap_initial_value')
) THEN
  RAISE USING MESSAGE = 'Missing label. Run with --vars="cortex_full_refresh=true" before MERGE.';
END IF;
BEGIN
  -- SCENARIO B: INCREMENTAL MERGE
  MERGE `my_proj.my_ds.vbpa` T
  USING (
     SELECT * FROM `my_raw.vbpa`
  ) S
  ON T.`mandt` = S.`mandt` AND T.`posnr` = S.`posnr`
    AND (T.`avdat` = S.`avdat` OR (T.`avdat` IS NULL AND S.`avdat` IS NULL))
    AND CASE WHEN `avdat` IS NULL THEN DATE('1900-01-01') ELSE `avdat` END >= DATE('2020-01-01')
  WHEN MATCHED AND S.`operation_flag` = 'D' THEN DELETE
  WHEN MATCHED AND S.`operation_flag` IN ('I','U','L') THEN UPDATE SET `kunnr` = S.`kunnr`
  WHEN NOT MATCHED AND IFNULL(S.`operation_flag`, 'I') != 'D' THEN
    INSERT (`mandt`, `posnr`, `avdat`, `kunnr`)
    VALUES (S.`mandt`, S.`posnr`, S.`avdat`, S.`kunnr`);
EXCEPTION WHEN ERROR THEN
  RAISE USING MESSAGE = @@error.message;
END;
"""
    cleaned_guard = strip_sql_comments(sap_initial_cdc_sql)
    assert '--vars="cortex_full_refresh=true"' in cleaned_guard
    assert extract_merge_on_keys_ast(cleaned_guard) == ["mandt", "posnr", "avdat"]
    _, _, cdc_keys, _ = _extract_metadata_from_compiled_query(sap_initial_cdc_sql)
    assert cdc_keys == ["mandt", "posnr", "avdat"]

    # Fixture 2: Preserve-mode CDC script with null-safe predicates and no window fallback.
    preserve_cdc_sql = """
BEGIN
  MERGE `my_proj.my_ds.vbpa` T
  USING `my_raw.vbpa` S
  ON (T.`mandt` = S.`mandt` OR (T.`mandt` IS NULL AND S.`mandt` IS NULL))
    AND (T.`posnr` = S.`posnr` OR (T.`posnr` IS NULL AND S.`posnr` IS NULL))
    AND (T.`avdat` = S.`avdat` OR (T.`avdat` IS NULL AND S.`avdat` IS NULL))
  WHEN MATCHED AND S.`operation_flag` = 'D' THEN DELETE;
END;
"""
    assert extract_merge_on_keys_ast(strip_sql_comments(preserve_cdc_sql)) == [
        "mandt",
        "posnr",
        "avdat",
    ]
    _, _, preserve_keys, _ = _extract_metadata_from_compiled_query(preserve_cdc_sql)
    assert preserve_keys == ["mandt", "posnr", "avdat"]

    # Fixture 3: Governed RLS cold-start (WHERE FALSE + INSERT INTO ... (cols) SELECT ...).
    rls_cold_start_sql = """
BEGIN
  CREATE TABLE `my_proj.my_ds.vbpa`
  AS SELECT `mandt`, `posnr`, `avdat`, `kunnr` FROM `my_raw.vbpa` WHERE FALSE;
  INSERT INTO `my_proj.my_ds.vbpa` (`mandt`, `posnr`, `avdat`, `kunnr`)
  SELECT COALESCE(`mandt`, '') AS `mandt`, COALESCE(`posnr`, '000000') AS `posnr`, `avdat`, `kunnr`
  FROM `my_raw.vbpa`
  WHERE TRUE
  QUALIFY ROW_NUMBER() OVER (
    PARTITION BY COALESCE(`mandt`, ''), COALESCE(`posnr`, '000000'), `avdat`
  ) = 1;
END;
"""
    _, _, rls_keys, rls_cols = _extract_metadata_from_compiled_query(rls_cold_start_sql)
    assert rls_keys == ["mandt", "posnr", "avdat"]
    assert rls_cols == ["mandt", "posnr", "avdat", "kunnr"]

    # Verify AST fallback handles double-quoted literals containing 'ORDER BY' inside OVER(...).
    _, _, ast_keys, _ = _extract_metadata_from_compiled_query(
        """
        SELECT COALESCE(`a`, "ORDER BY )"), `b`
        FROM `my_raw.vbpa`
        WHERE TRUE
        QUALIFY ROW_NUMBER() OVER (
            PARTITION BY COALESCE(`a`, "ORDER BY )"), `b`
            ORDER BY `recordstamp` DESC
        ) = 1
        """
    )
    assert ast_keys == ["a", "b"]


def test_enrich_foundation_with_dynamic_columns_and_expressions():
    """Verify _enrich_foundation_with_raw_schema synthesizes dynamically calculated columns."""
    from common.schemas.metadata_schema import ColumnMetadata, TableMetadata, TableProperties
    from common.services.metadata_extractors.foundation_extractor import (
        enrich_foundation_with_raw_schema as _enrich_foundation_with_raw_schema,
    )

    raw_meta = TableMetadata(
        category="raw",
        entry_type="raw_table",
        data_source_id="sap_raw",
        project_id="test-proj",
        dataset_id="sap_raw",
        table_name="kna1",
        table_properties=TableProperties(table_type="TABLE", primary_keys=[]),
        columns=[
            ColumnMetadata(name="mandt", data_type="STRING"),
            ColumnMetadata(name="kunnr", data_type="STRING"),
            ColumnMetadata(name="amount", data_type="NUMERIC"),
            ColumnMetadata(name="internal_secret", data_type="STRING"),
        ],
    )

    custom_sql = """
    CREATE OR REPLACE TABLE `cortex_foundations.custom_customer`
    PARTITION BY `mandt`, `kunnr`
    AS
    SELECT
      `mandt`,
      `kunnr`,
      `amount`,
      FARM_FINGERPRINT(CONCAT(`mandt`, `kunnr`)) AS `surrogate_key`,
      IF(`amount` > 1000, 'HIGH_VALUE', 'STANDARD') AS `tier_flag`,
      CURRENT_TIMESTAMP() AS `recordstamp`
    FROM `sap_raw.kna1`
    QUALIFY ROW_NUMBER() OVER (PARTITION BY `mandt`, `kunnr`) = 1;

    ALTER TABLE `cortex_foundations.custom_customer`
    SET OPTIONS (description=\"\"\"Customer Tier Foundation\"\"\");
    ALTER COLUMN `surrogate_key` SET OPTIONS (description=\"\"\"Surrogate Key Hash\"\"\");
    ALTER COLUMN `tier_flag` SET OPTIONS (description=\"\"\"Account Tier Classification\"\"\");
    """

    f_meta = TableMetadata(
        category="foundations",
        entry_type="module_table",
        module_id="erp",
        project_id="test-proj",
        dataset_id="cortex_foundations",
        table_name="custom_customer",
        compiled_query=custom_sql,
        table_properties=TableProperties(table_type="OPERATIONS"),
        columns=[],
    )

    _enrich_foundation_with_raw_schema(f_meta, raw_meta)

    # 1. Verify table properties & keys
    assert f_meta.table_properties.description == "Customer Tier Foundation"
    assert f_meta.table_properties.unique_keys == ["mandt", "kunnr"]

    # 2. Verify raw column attributes inherited
    mandt_col = f_meta.get_column("mandt")
    assert mandt_col is not None
    assert mandt_col.data_type == "STRING"

    amount_col = f_meta.get_column("amount")
    assert amount_col is not None
    assert amount_col.data_type == "NUMERIC"

    # 3. Verify dynamically calculated columns synthesized with descriptions
    surrogate_col = f_meta.get_column("surrogate_key")
    assert surrogate_col is not None
    assert surrogate_col.description == "Surrogate Key Hash"

    tier_col = f_meta.get_column("tier_flag")
    assert tier_col is not None
    assert tier_col.description == "Account Tier Classification"

    rec_col = f_meta.get_column("recordstamp")
    assert rec_col is not None

    # 4. Verify unprojected raw column was dropped
    assert f_meta.get_column("internal_secret") is None
    assert len(f_meta.columns) == 6


@patch("tools.metadata.compile_and_extract_manifest")
@patch("common.services.metadata_extractors.foundation_extractor.BigQueryMetadataExtractor")
@patch("tools.metadata.load_resolved_workspace")
def test_cli_fetch_foundation_handles_calculated_columns_in_custom_sql(
    mock_load_ws,
    mock_extractor_cls,
    mock_compile,
    tmp_path: pathlib.Path,
    sample_workspace: ResolvedWorkspace,
):
    """Verify foundation extraction captures dynamically calculated columns in custom SQL."""
    mock_load_ws.return_value = sample_workspace

    custom_sql = """
    CREATE OR REPLACE TABLE `cortex_foundations.custom_tbl`
    AS SELECT `mandt`, `kunnr`, CURRENT_TIMESTAMP() AS `ingest_ts`
    FROM `sap_raw.kna1`;
    ALTER TABLE `cortex_foundations.custom_tbl` SET OPTIONS (description=\"\"\"Custom Table\"\"\");
    ALTER COLUMN `ingest_ts` SET OPTIONS (description=\"\"\"Ingestion Timestamp\"\"\");
    """

    mock_graph = DataformCompilationGraph(
        tables=[
            DataformTableAction(
                name="custom_tbl",
                target=DataformTarget(schema="CORTEX_SAP_FOUNDATION", name="custom_tbl"),
                type="operations",
                query=custom_sql,
                file_name="definitions/cortex/sap/foundations/erp/custom_tbl.sqlx",
                dependency_targets=[DataformTarget(name="kna1")],
                action_descriptor=DataformActionDescriptor(
                    description="Custom Table",
                    columns=[],
                ),
            )
        ]
    )
    mock_compile.return_value = mock_graph

    mock_extractor = MagicMock()
    mock_raw_meta = TableMetadata(
        category="raw",
        entry_type="raw_table",
        data_source_id="sap_raw",
        project_id="test-raw-proj",
        dataset_id="CORTEX_SAP_RAW",
        table_name="kna1",
        table_properties=TableProperties(table_type="TABLE", primary_keys=[]),
        columns=[
            ColumnMetadata(name="mandt", data_type="STRING"),
            ColumnMetadata(name="kunnr", data_type="STRING"),
            ColumnMetadata(name="land1", data_type="STRING"),
        ],
    )
    mock_extractor.extract_table.return_value = mock_raw_meta
    mock_extractor_cls.return_value = mock_extractor

    cfg_dummy = tmp_path / "config" / "config.yaml"
    cfg_dummy.parent.mkdir(parents=True, exist_ok=True)
    cfg_dummy.write_text("{}", encoding="utf-8")

    ret = main(["fetch", "erp", "-c", str(cfg_dummy), "-w", str(tmp_path)])
    assert ret == 0

    manager = MetadataManager(workspace_root=tmp_path)
    foundation_meta = manager.get_table_metadata("erp", "custom_tbl", category="foundations")
    assert foundation_meta is not None

    # Verify calculated column is present even though not in raw
    ingest_col = foundation_meta.get_column("ingest_ts")
    assert ingest_col is not None
    assert ingest_col.description == "Ingestion Timestamp"
    assert ingest_col.data_type == "STRING"

    # Verify projected columns (mandt, kunnr, ingest_ts) are included;
    # land1 (not projected) is excluded
    assert len(foundation_meta.columns) == 3
    assert foundation_meta.get_column("mandt") is not None
    assert foundation_meta.get_column("kunnr") is not None
    assert foundation_meta.get_column("land1") is None


def test_extract_executable_query():
    """Verify _extract_executable_query extracts SELECT from declarative and procedural SQL."""
    from common.services.sql_rewriter import extract_executable_query as _extract_executable_query

    # 1. Declarative SQL
    decl_sql = "SELECT a, b FROM table"
    assert _extract_executable_query(decl_sql) == "SELECT a, b FROM table"

    # 2. Procedural SQL with CREATE TABLE AS SELECT and ALTER TABLE
    proc_sql = """
    /* Header Comment */
    CREATE OR REPLACE TABLE `proj.ds.tbl` (
      col_a STRING
    )
    AS SELECT
      kna1.mandt,
      kna1.kunnr
    FROM `proj.raw.kna1` AS kna1;

    ALTER TABLE `proj.ds.tbl` SET OPTIONS(description="Table Description");
    """
    extracted = _extract_executable_query(proc_sql)
    assert extracted is not None
    assert extracted.startswith("SELECT")
    assert "kna1.mandt" in extracted
    assert "ALTER TABLE" not in extracted


def test_build_inlined_product_query():
    """Verify _build_inlined_product_query creates inlined CTEs for referenced foundations."""
    from common.services.sql_rewriter import (
        build_inlined_product_query as _build_inlined_product_query,
    )

    prod_sql = """
    WITH date_dimension AS (
      SELECT dt AS date FROM unnest([CURRENT_DATE()]) AS dt
    )
    SELECT
      kna1.mandt AS client_mandt,
      kna1.kunnr AS customer_number,
      adrc.name1 AS customer_name
    FROM `cortex_foundations.kna1` AS kna1
    LEFT JOIN `cortex_foundations.adrc` AS adrc
      ON kna1.adrnr = adrc.addrnumber
    """

    foundation_sqls = {
        "kna1": "SELECT mandt, kunnr, adrnr FROM `raw.kna1`",
        "adrc": "SELECT addrnumber, name1 FROM `raw.adrc`",
        "unrelated_table": "SELECT x FROM `raw.x`",
    }
    dataset_names = {"cortex_foundations"}

    inlined = _build_inlined_product_query(prod_sql, foundation_sqls, dataset_names)

    # Verify CTEs were created for kna1 and adrc, but not unrelated_table
    assert "kna1 AS (" in inlined
    assert "adrc AS (" in inlined
    assert "unrelated_table AS (" not in inlined
    # Verify dataset qualifiers were stripped in FROM/JOIN clauses
    assert "`cortex_foundations.kna1`" not in inlined
    assert "`cortex_foundations.adrc`" not in inlined
    assert "kna1` AS kna1" in inlined or "kna1 AS kna1" in inlined
    assert "adrc` AS adrc" in inlined or "adrc AS adrc" in inlined
    # Verify native date_dimension CTE was preserved
    assert "date_dimension AS (" in inlined


def test_dry_run_query_schema(mocker):
    """Verify _dry_run_query_schema_with_error converts nested STRUCT schema fields."""
    from collections import namedtuple

    from common.services.metadata_extractors.product_extractor import (
        _dry_run_query_schema_with_error,
    )

    Field = namedtuple("Field", ["name", "field_type", "mode", "fields"], defaults=((),))
    mock_schema = [
        Field("client_mandt", "STRING", "REQUIRED"),
        Field("total_amount", "NUMERIC", "NULLABLE"),
        Field("posting_date", "DATE", "NULLABLE"),
        Field("loaded_at", "TIMESTAMP", "NULLABLE"),
        Field("line_count", "INT64", "NULLABLE"),
        Field("is_active", "BOOLEAN", "NULLABLE"),
        Field(
            "shipping_address",
            "RECORD",
            "NULLABLE",
            (Field("city", "STRING", "NULLABLE"), Field("country", "STRING", "REQUIRED")),
        ),
    ]

    mock_job = mocker.MagicMock()
    mock_job.schema = mock_schema

    mock_client = mocker.MagicMock()
    mock_client.query.return_value = mock_job

    cols, err = _dry_run_query_schema_with_error(mock_client, "SELECT 1")
    assert err is None
    assert cols is not None
    assert len(cols) == 7
    assert cols[0].name == "client_mandt"
    assert cols[0].data_type == "STRING"
    assert not cols[0].nullable  # REQUIRED mode

    assert cols[1].name == "total_amount"
    assert cols[1].data_type == "NUMERIC"
    assert cols[1].nullable

    assert cols[2].name == "posting_date"
    assert cols[2].data_type == "DATE"

    assert cols[6].name == "shipping_address"
    assert len(cols[6].fields) == 2
    assert cols[6].fields[0].name == "city"
    assert cols[6].fields[1].name == "country"
    assert not cols[6].fields[1].nullable

    assert cols[3].name == "loaded_at"
    assert cols[3].data_type == "TIMESTAMP"

    assert cols[4].name == "line_count"
    assert cols[4].data_type == "INT64"

    assert cols[5].name == "is_active"
    assert cols[5].data_type == "BOOLEAN"


def test_enrich_product_models_with_dry_run_schema(tmp_path: pathlib.Path, mocker):
    """Verify _enrich_product_models_with_upstream_schemas uses inlined dry-run schemas."""
    from collections import namedtuple

    from common.schemas.config_schema import GlobalConfig
    from common.schemas.metadata_schema import (
        ColumnMetadata,
        TableMetadata,
        TableProperties,
    )
    from common.services.dataform_compiler import (
        DataformActionDescriptor,
        DataformColumnDescriptor,
        DataformTableAction,
        DataformTarget,
    )
    from common.services.metadata_extractors.product_extractor import (
        enrich_product_models_with_upstream_schemas as _enrich_product_models_with_upstream_schemas,
    )
    from common.services.metadata_manager import MetadataManager

    manager = MetadataManager(workspace_root=tmp_path)

    # 1. Save upstream foundation table with compiled query
    kna1_meta = TableMetadata(
        category="foundations",
        entry_type="module_table",
        module_id="erp",
        project_id="test-proj",
        dataset_id="cortex_foundations",
        table_name="kna1",
        compiled_query="SELECT mandt, erdat, netwr, recordstamp FROM `raw.kna1`",
        table_properties=TableProperties(table_type="OPERATIONS"),
        columns=[
            ColumnMetadata(name="mandt", data_type="STRING"),
            ColumnMetadata(name="erdat", data_type="DATE"),
            ColumnMetadata(name="netwr", data_type="NUMERIC"),
            ColumnMetadata(name="recordstamp", data_type="TIMESTAMP"),
        ],
    )
    manager.save_table_metadata(kna1_meta)

    # 2. Save product metadata
    prod_sql = """
    SELECT
      kna1.mandt AS client_mandt,
      kna1.erdat AS date_created_erdat,
      COALESCE(kna1.netwr * 1.0, kna1.netwr) AS total_amount,
      GREATEST(kna1.recordstamp, TIMESTAMP('1900-01-01')) AS source_last_updated_at,
      CURRENT_TIMESTAMP() AS bq_loaded_at
    FROM `cortex_foundations.kna1` AS kna1
    """
    prod_meta = TableMetadata(
        category="products",
        entry_type="module_table",
        module_id="sap_customers",
        project_id="test-proj",
        dataset_id="cortex_products",
        table_name="customers",
        compiled_query=prod_sql,
        table_properties=TableProperties(table_type="INCREMENTAL", unique_keys=["client_mandt"]),
        columns=[
            ColumnMetadata(name="client_mandt", data_type="STRING", description="Client"),
            ColumnMetadata(
                name="date_created_erdat", data_type="STRING", description="Date Created"
            ),
            ColumnMetadata(name="total_amount", data_type="STRING", description="Total Amount"),
            ColumnMetadata(
                name="source_last_updated_at",
                data_type="STRING",
                description="Last Updated",
            ),
            ColumnMetadata(name="bq_loaded_at", data_type="STRING", description="Loaded At"),
        ],
    )
    manager.save_table_metadata(prod_meta)

    action = DataformTableAction(
        name="customers",
        target=DataformTarget(schema="cortex_products", name="customers"),
        type="incremental",
        query=prod_sql,
        file_name="definitions/customers.js",
        action_descriptor=DataformActionDescriptor(
            columns=[
                DataformColumnDescriptor(path=["client_mandt"], description="Client"),
                DataformColumnDescriptor(path=["date_created_erdat"], description="Date Created"),
                DataformColumnDescriptor(path=["total_amount"], description="Total Amount"),
                DataformColumnDescriptor(
                    path=["source_last_updated_at"], description="Last Updated"
                ),
                DataformColumnDescriptor(path=["bq_loaded_at"], description="Loaded At"),
            ]
        ),
    )

    Field = namedtuple("Field", ["name", "field_type", "mode"])
    mock_schema = [
        Field("client_mandt", "STRING", "REQUIRED"),
        Field("date_created_erdat", "DATE", "NULLABLE"),
        Field("total_amount", "NUMERIC", "NULLABLE"),
        Field("source_last_updated_at", "TIMESTAMP", "NULLABLE"),
        Field("bq_loaded_at", "TIMESTAMP", "NULLABLE"),
    ]
    mock_job = mocker.MagicMock()
    mock_job.schema = mock_schema
    mock_client = mocker.MagicMock()
    mock_client.query.return_value = mock_job

    workspace = WorkspaceResolver.resolve(
        GlobalConfig.model_validate(
            {
                "buildEnvironment": {"buildProjectId": "test-proj"},
                "data": {
                    "bigQueryLocation": "US",
                    "datasets": [
                        {
                            "id": "sap_raw",
                            "projectId": "test-proj",
                            "datasetId": "raw",
                        },
                        {
                            "id": "cortex_foundations",
                            "projectId": "test-proj",
                            "datasetId": "cortex_foundations",
                        },
                    ],
                    "modules": {
                        "foundations": [
                            {
                                "moduleId": "erp",
                                "modulePath": "cortex.sap.foundations.sap",
                                "dataSourceId": "sap_raw",
                                "dataTargetId": "cortex_foundations",
                                "moduleSettings": {"sapVersion": "s4", "mandt": "100"},
                            }
                        ]
                    },
                },
            }
        )
    )

    _enrich_product_models_with_upstream_schemas(
        module_id="sap_customers",
        actions=[action],
        manager=manager,
        workspace=workspace,
        bq_client=mock_client,
    )

    enriched = manager.get_table_metadata("sap_customers", "customers", category="products")
    assert enriched is not None
    assert _get_col(enriched, "client_mandt").data_type == "STRING"
    assert _get_col(enriched, "client_mandt").description == "Client"
    assert _get_col(enriched, "client_mandt").is_unique_key is True

    assert _get_col(enriched, "date_created_erdat").data_type == "DATE"
    assert _get_col(enriched, "date_created_erdat").description == "Date Created"

    assert _get_col(enriched, "total_amount").data_type == "NUMERIC"
    assert _get_col(enriched, "total_amount").description == "Total Amount"

    assert _get_col(enriched, "source_last_updated_at").data_type == "TIMESTAMP"
    assert _get_col(enriched, "bq_loaded_at").data_type == "TIMESTAMP"


def test_e2e_type_inheritance_raw_to_foundation_to_product(tmp_path: pathlib.Path, mocker):
    """Verify physical types (DATE, NUMERIC, TIME, TIMESTAMP) flow from Raw -> Foundation -> DP."""
    from collections import namedtuple

    from common.schemas.config_schema import GlobalConfig
    from common.schemas.metadata_schema import ColumnMetadata, TableMetadata, TableProperties
    from common.services.dataform_compiler import (
        DataformActionDescriptor,
        DataformColumnDescriptor,
        DataformTableAction,
        DataformTarget,
    )
    from common.services.metadata_extractors.foundation_extractor import (
        enrich_foundation_with_raw_schema as _enrich_foundation_with_raw_schema,
    )
    from common.services.metadata_extractors.product_extractor import (
        enrich_product_models_with_upstream_schemas as _enrich_product_models_with_upstream_schemas,
    )
    from common.services.metadata_manager import MetadataManager

    manager = MetadataManager(workspace_root=tmp_path)

    # 1. Raw BKPF with real physical BigQuery types
    raw_bkpf = TableMetadata(
        category="raw",
        entry_type="raw_table",
        data_source_id="sap_raw",
        project_id="test-proj",
        dataset_id="sap_raw",
        table_name="bkpf",
        table_properties=TableProperties(
            table_type="TABLE", primary_keys=["mandt", "bukrs", "belnr", "gjahr"]
        ),
        columns=[
            ColumnMetadata(name="mandt", data_type="STRING"),
            ColumnMetadata(name="bukrs", data_type="STRING"),
            ColumnMetadata(name="belnr", data_type="STRING"),
            ColumnMetadata(name="gjahr", data_type="STRING"),
            ColumnMetadata(name="bldat", data_type="DATE"),
            ColumnMetadata(name="budat", data_type="DATE"),
            ColumnMetadata(name="cpudt", data_type="DATE"),
            ColumnMetadata(name="cputm", data_type="TIME"),
            ColumnMetadata(name="kursf", data_type="NUMERIC"),
            ColumnMetadata(name="recordstamp", data_type="TIMESTAMP"),
        ],
    )
    manager.save_table_metadata(raw_bkpf)

    # 2. Foundation BKPF inherits from Raw
    f_bkpf = TableMetadata(
        category="foundations",
        entry_type="module_table",
        module_id="erp",
        project_id="test-proj",
        dataset_id="cortex_foundations",
        table_name="bkpf",
        compiled_query=(
            "SELECT mandt, bukrs, belnr, gjahr, bldat, budat, cpudt, cputm, kursf, recordstamp "
            "FROM `raw.bkpf`"
        ),
        table_properties=TableProperties(table_type="OPERATIONS"),
        columns=[],
    )
    _enrich_foundation_with_raw_schema(f_bkpf, raw_bkpf)
    manager.save_table_metadata(f_bkpf)

    # Assert Foundation inherited types
    assert _get_col(f_bkpf, "bldat").data_type == "DATE"
    assert _get_col(f_bkpf, "budat").data_type == "DATE"
    assert _get_col(f_bkpf, "cpudt").data_type == "DATE"
    assert _get_col(f_bkpf, "cputm").data_type == "TIME"
    assert _get_col(f_bkpf, "kursf").data_type == "NUMERIC"

    # 3. Product accounting_documents_header
    prod_sql = """
    SELECT
      bkpf.mandt AS client_mandt,
      bkpf.bldat AS document_date_bldat,
      bkpf.budat AS posting_date_budat,
      bkpf.cputm AS time_of_entry_cputm,
      bkpf.kursf AS exchange_rate_kursf
    FROM `cortex_foundations.bkpf` AS bkpf
    """
    prod_meta = TableMetadata(
        category="products",
        entry_type="module_table",
        module_id="sap_accounting_documents",
        project_id="test-proj",
        dataset_id="cortex_products",
        table_name="accounting_documents_header",
        compiled_query=prod_sql,
        table_properties=TableProperties(table_type="INCREMENTAL"),
        columns=[
            ColumnMetadata(name="client_mandt", data_type="STRING"),
            ColumnMetadata(
                name="document_date_bldat", data_type="STRING", description="Document Date"
            ),
            ColumnMetadata(
                name="posting_date_budat", data_type="STRING", description="Posting Date"
            ),
            ColumnMetadata(
                name="time_of_entry_cputm", data_type="STRING", description="Time of Entry"
            ),
            ColumnMetadata(
                name="exchange_rate_kursf", data_type="STRING", description="Exchange Rate"
            ),
        ],
    )
    manager.save_table_metadata(prod_meta)

    action = DataformTableAction(
        name="accounting_documents_header",
        target=DataformTarget(schema="cortex_products", name="accounting_documents_header"),
        type="incremental",
        query=prod_sql,
        file_name="definitions/accounting_documents_header.js",
        action_descriptor=DataformActionDescriptor(
            columns=[
                DataformColumnDescriptor(path=["client_mandt"], description="Client"),
                DataformColumnDescriptor(path=["document_date_bldat"], description="Document Date"),
                DataformColumnDescriptor(path=["posting_date_budat"], description="Posting Date"),
                DataformColumnDescriptor(path=["time_of_entry_cputm"], description="Time of Entry"),
                DataformColumnDescriptor(path=["exchange_rate_kursf"], description="Exchange Rate"),
            ]
        ),
    )

    Field = namedtuple("Field", ["name", "field_type", "mode"])
    mock_schema = [
        Field("client_mandt", "STRING", "REQUIRED"),
        Field("document_date_bldat", "DATE", "NULLABLE"),
        Field("posting_date_budat", "DATE", "NULLABLE"),
        Field("time_of_entry_cputm", "TIME", "NULLABLE"),
        Field("exchange_rate_kursf", "NUMERIC", "NULLABLE"),
    ]
    mock_job = mocker.MagicMock()
    mock_job.schema = mock_schema
    mock_client = mocker.MagicMock()
    mock_client.query.return_value = mock_job

    workspace = WorkspaceResolver.resolve(
        GlobalConfig.model_validate(
            {
                "buildEnvironment": {"buildProjectId": "test-proj"},
                "data": {
                    "bigQueryLocation": "US",
                    "datasets": [
                        {
                            "id": "sap_raw",
                            "projectId": "test-proj",
                            "datasetId": "raw",
                        },
                        {
                            "id": "cortex_foundations",
                            "projectId": "test-proj",
                            "datasetId": "cortex_foundations",
                        },
                    ],
                    "modules": {
                        "foundations": [
                            {
                                "moduleId": "erp",
                                "modulePath": "cortex.sap.foundations.sap",
                                "dataSourceId": "sap_raw",
                                "dataTargetId": "cortex_foundations",
                                "moduleSettings": {"sapVersion": "s4", "mandt": "100"},
                            }
                        ]
                    },
                },
            }
        )
    )

    _enrich_product_models_with_upstream_schemas(
        module_id="sap_accounting_documents",
        actions=[action],
        manager=manager,
        workspace=workspace,
        bq_client=mock_client,
    )

    enriched_p = manager.get_table_metadata(
        "sap_accounting_documents", "accounting_documents_header", category="products"
    )
    assert enriched_p is not None
    assert _get_col(enriched_p, "client_mandt").data_type == "STRING"
    assert _get_col(enriched_p, "document_date_bldat").data_type == "DATE"
    assert _get_col(enriched_p, "document_date_bldat").description == "Document Date"
    assert _get_col(enriched_p, "posting_date_budat").data_type == "DATE"
    assert _get_col(enriched_p, "time_of_entry_cputm").data_type == "TIME"
    assert _get_col(enriched_p, "exchange_rate_kursf").data_type == "NUMERIC"


def test_cli_lineage_table_and_column(tmp_path: pathlib.Path, capsys: pytest.CaptureFixture):
    manager = MetadataManager(workspace_root=tmp_path)
    f_meta = TableMetadata(
        category="foundations",
        module_id="erp",
        project_id="test-proj",
        dataset_id="cortex_foundations",
        table_name="bseg",
        source_type="dataform_compiled_sql",
        columns=[ColumnMetadata(name="bukrs", data_type="STRING")],
    )
    manager.save_table_metadata(f_meta)

    p_meta = TableMetadata(
        category="products",
        module_id="sap_accounting",
        project_id="test-proj",
        dataset_id="cortex_products",
        table_name="accounting_item",
        source_type="dataform_compiled_sql",
        compiled_query="SELECT bukrs AS company_code FROM `test-proj.cortex_foundations.bseg`",
        table_properties=TableProperties(
            dependencies=[
                DependencyReference(category="foundations", module_id="erp", table_name="bseg")
            ]
        ),
        columns=[ColumnMetadata(name="company_code", data_type="STRING")],
    )
    manager.save_table_metadata(p_meta)

    # 1. Test table lineage
    exit_code = main(
        ["lineage", "sap_accounting", "accounting_item", "--workspace-root", str(tmp_path)]
    )
    assert exit_code == 0
    out = capsys.readouterr().out
    assert "Table Lineage: `sap_accounting.accounting_item`" in out
    assert "erp.bseg" in out

    # 2. Test column lineage
    exit_code = main(
        [
            "lineage",
            "sap_accounting",
            "accounting_item",
            "--column",
            "company_code",
            "--workspace-root",
            str(tmp_path),
        ]
    )
    assert exit_code == 0
    out = capsys.readouterr().out
    assert "Column Lineage: `sap_accounting.accounting_item.company_code`" in out
    assert "bseg" in out

    # 3. Test multi-column lineage with mermaid format
    exit_code = main(
        [
            "lineage",
            "sap_accounting",
            "accounting_item",
            "--columns",
            "company_code",
            "--format",
            "mermaid",
            "--workspace-root",
            str(tmp_path),
        ]
    )
    assert exit_code == 0
    out = capsys.readouterr().out
    assert "graph LR" in out
    assert "col_products_sap_accounting_accounting_item_company_code" in out
    target_node = "col_products_sap_accounting_accounting_item_company_code"
    assert f"col_foundations_erp_bseg_bukrs --> {target_node}" in out

    # 4. Test module-level lineage when table_name is omitted
    exit_code = main(
        [
            "lineage",
            "sap_accounting",
            "--format",
            "mermaid",
            "--workspace-root",
            str(tmp_path),
        ]
    )
    assert exit_code == 0
    out = capsys.readouterr().out
    assert "graph LR" in out
    assert "sap_accounting" in out


def test_cli_named_options_across_subcommands(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture
):
    """Verify named options (-m/--module-id, -t/--table, -cat/--category) across subcommands."""
    manager = MetadataManager(workspace_root=tmp_path)
    f_meta = TableMetadata(
        category="foundations",
        module_id="erp",
        project_id="test-proj",
        dataset_id="cortex_foundations",
        table_name="kna1",
        source_type="dataform_compiled_sql",
        columns=[
            ColumnMetadata(name="mandt", data_type="STRING", is_primary_key=True),
            ColumnMetadata(
                name="kunnr", data_type="STRING", is_primary_key=True, description="Customer number"
            ),
            ColumnMetadata(name="name1", data_type="STRING", description="Customer name"),
        ],
    )
    manager.save_table_metadata(f_meta)

    # 1. list with -m / --module-id / -t / --table / -cat
    assert main(["list", "-m", "erp", "-w", str(tmp_path)]) == 0
    assert "kna1" in capsys.readouterr().out

    assert main(["list", "--module-id", "erp", "-w", str(tmp_path)]) == 0
    assert "kna1" in capsys.readouterr().out

    assert main(["list", "-t", "kna1", "-w", str(tmp_path)]) == 0
    assert "kna1" in capsys.readouterr().out

    assert main(["list", "--table", "kna1", "-w", str(tmp_path)]) == 0
    assert "kna1" in capsys.readouterr().out

    assert main(["list", "-cat", "foundations", "-w", str(tmp_path)]) == 0
    assert "kna1" in capsys.readouterr().out

    # 2. show with -m and -t
    assert main(["show", "-m", "erp", "-t", "kna1", "-w", str(tmp_path)]) == 0
    assert "kna1" in capsys.readouterr().out

    assert main(["show", "--module-id", "erp", "--table", "kna1", "-w", str(tmp_path)]) == 0
    assert "kna1" in capsys.readouterr().out

    # show with only -t (auto-resolves module)
    assert main(["show", "-t", "kna1", "-w", str(tmp_path)]) == 0
    assert "kna1" in capsys.readouterr().out

    # show with single positional table (auto-resolves module)
    assert main(["show", "kna1", "-w", str(tmp_path)]) == 0
    assert "kna1" in capsys.readouterr().out

    # 3. lineage with -m and -t
    assert main(["lineage", "-m", "erp", "-t", "kna1", "-w", str(tmp_path)]) == 0
    assert "kna1" in capsys.readouterr().out

    assert main(["lineage", "--module-id", "erp", "--table", "kna1", "-w", str(tmp_path)]) == 0
    assert "kna1" in capsys.readouterr().out

    assert main(["lineage", "-t", "kna1", "-w", str(tmp_path)]) == 0
    assert "kna1" in capsys.readouterr().out

    assert main(["lineage", "kna1", "-w", str(tmp_path)]) == 0
    assert "kna1" in capsys.readouterr().out

    # 4. search with -m and -t
    assert main(["search", "Customer", "-m", "erp", "-w", str(tmp_path)]) == 0
    assert "kna1" in capsys.readouterr().out

    assert (
        main(["search", "Customer", "--module-id", "erp", "-t", "kna1", "-w", str(tmp_path)]) == 0
    )
    assert "kna1" in capsys.readouterr().out

    # 5. clear with -m and -t
    assert main(["clear", "-m", "erp", "-t", "kna1", "-w", str(tmp_path)]) == 0
    assert not (tmp_path / ".cortex" / "cache" / "foundations" / "erp" / "kna1.yaml").exists()


def test_cli_show_auto_fetch_flow(tmp_path: pathlib.Path, capsys, monkeypatch):
    """Verify that 'show' auto-fetches missing tables by default and respects --no-auto-fetch."""
    manager = MetadataManager(workspace_root=tmp_path)

    # 1. When table is missing and --no-auto-fetch is passed -> fail immediately without fetching
    ret_no_fetch = main(["show", "erp", "vbak", "--no-auto-fetch", "-w", str(tmp_path)])
    assert ret_no_fetch == 1
    captured_no_fetch = capsys.readouterr().out
    assert "Table 'vbak' is not in local cache for 'erp'" in captured_no_fetch
    assert "uv run cortex-metadata fetch -m erp -t vbak" in captured_no_fetch
    assert "Attempting to fetch" not in captured_no_fetch

    # 2. When table is missing and auto_fetch is default (True), mock _attempt_auto_fetch to succeed
    sample_meta = TableMetadata(
        category="foundations",
        module_id="erp",
        project_id="test-raw-proj",
        dataset_id="CORTEX_SAP_RAW",
        table_name="vbak",
        description="Sales Document Header",
        table_properties=TableProperties(primary_keys=["mandt", "vbeln"]),
        columns=[
            ColumnMetadata(name="mandt", data_type="STRING", is_primary_key=True),
            ColumnMetadata(name="vbeln", data_type="STRING", is_primary_key=True),
        ],
    )

    def mock_fetch_success(*args, **kwargs):
        manager.save_table_metadata(sample_meta)
        return True

    monkeypatch.setattr("tools.metadata._attempt_auto_fetch", mock_fetch_success)

    ret_auto_success = main(["show", "erp", "vbak", "-w", str(tmp_path)])
    assert ret_auto_success == 0
    captured_success = capsys.readouterr().out
    assert "Attempting to fetch metadata from source" in captured_success
    assert "Successfully fetched metadata for 'erp.vbak' from source" in captured_success
    assert "tableName: vbak" in captured_success
    assert "description: Sales Document Header" in captured_success

    # 3. When table is missing and auto_fetch fails
    def mock_fetch_failure(*args, **kwargs):
        return False

    monkeypatch.setattr("tools.metadata._attempt_auto_fetch", mock_fetch_failure)

    ret_auto_fail = main(["show", "erp", "missing_table", "-w", str(tmp_path)])
    assert ret_auto_fail == 1
    captured_fail = capsys.readouterr().out
    assert (
        "Failed to fetch metadata for table 'missing_table' in module 'erp' from source"
        in captured_fail
    )
    assert "uv run cortex-metadata fetch -m erp -t missing_table" in captured_fail


@pytest.mark.parametrize(
    "argv",
    [
        ["--config", "config/dev.yaml", "list"],
        ["list", "--config", "config/dev.yaml"],
        ["-c", "config/dev.yaml", "list"],
    ],
)
def test_main_honours_config_before_or_after_subcommand(tmp_path: pathlib.Path, argv: list[str]):
    """--config must work on either side of the subcommand (the active config is any YAML)."""
    with (
        patch("tools.metadata.MetadataManager") as mock_manager_cls,
        patch("tools.metadata.handle_list", return_value=0),
    ):
        assert main([*argv, "--workspace-root", str(tmp_path)]) == 0
    assert mock_manager_cls.call_args.kwargs["config_path"] == tmp_path / "config" / "dev.yaml"


def test_main_defaults_to_config_yaml(tmp_path: pathlib.Path):
    with (
        patch("tools.metadata.MetadataManager") as mock_manager_cls,
        patch("tools.metadata.handle_list", return_value=0),
    ):
        assert main(["list", "--workspace-root", str(tmp_path)]) == 0
    assert mock_manager_cls.call_args.kwargs["config_path"] == tmp_path / "config" / "config.yaml"


def test_dry_run_query_schema_with_error_reports_bigquery_error(mocker):
    """Verify a rejected dry run returns the first line of the BigQuery error."""
    from common.services.metadata_extractors.product_extractor import (
        _dry_run_query_schema_with_error,
    )

    mock_client = mocker.MagicMock()
    mock_client.query.side_effect = Exception(
        "400 Unrecognized name: foo at [3:5]\n\nLocation: US\nJob ID: abc"
    )

    cols, error = _dry_run_query_schema_with_error(mock_client, "SELECT foo")
    assert cols is None
    assert error == "400 Unrecognized name: foo at [3:5]"
    # google-api-core errors carry the clean BigQuery message in `errors`.
    api_error = Exception("POST https://bigquery.googleapis.com/...: Unrecognized name: foo")
    api_error.errors = [{"message": "Unrecognized name: foo at [1:8]", "reason": "invalidQuery"}]
    mock_client.query.side_effect = api_error
    assert _dry_run_query_schema_with_error(mock_client, "SELECT foo") == (
        None,
        "Unrecognized name: foo at [1:8]",
    )
    # Nothing to run is not a failure.
    assert _dry_run_query_schema_with_error(mock_client, None) == (None, None)


def _save_minimal_product(manager: MetadataManager) -> DataformTableAction:
    """Saves a minimal product model with a compiled query and returns its action."""
    manager.save_table_metadata(
        TableMetadata(
            category="products",
            entry_type="module_table",
            module_id="sales_orders",
            project_id="test-proj",
            dataset_id="cortex_products",
            table_name="orders",
            compiled_query="SELECT missing_col FROM `cortex_products.other_product`",
            table_properties=TableProperties(table_type="VIEW"),
        )
    )
    return DataformTableAction(
        name="orders",
        target=DataformTarget(schema="cortex_products", name="orders"),
        type="view",
        query="SELECT missing_col FROM `cortex_products.other_product`",
        file_name="definitions/sales_orders/orders.sqlx",
        action_descriptor=DataformActionDescriptor(),
    )


def test_enrich_product_models_collects_dry_run_failures(
    tmp_path: pathlib.Path,
    mocker,
    sample_workspace: ResolvedWorkspace,
):
    """Verify rejected product dry runs are collected instead of silently skipped."""
    from common.services.metadata_extractors.product_extractor import (
        enrich_product_models_with_upstream_schemas,
    )

    manager = MetadataManager(workspace_root=tmp_path)
    action = _save_minimal_product(manager)
    mock_client = mocker.MagicMock()
    mock_client.query.side_effect = Exception("404 Not found: Table other_product")

    failures: list[tuple[str, str, str]] = []
    enrich_product_models_with_upstream_schemas(
        module_id="sales_orders",
        actions=[action],
        manager=manager,
        workspace=sample_workspace,
        bq_client=mock_client,
        upstream_foundation_queries={},
        foundation_dataset_names=set(),
        dry_run_failures=failures,
    )

    assert failures == [("sales_orders", "orders", "404 Not found: Table other_product")]


def test_enrich_product_models_records_missing_bigquery_client(
    tmp_path: pathlib.Path,
):
    """Verify a skipped dry run (no BigQuery client) is reported as a failure."""
    from common.services.metadata_extractors.product_extractor import (
        enrich_product_models_with_upstream_schemas,
    )

    manager = MetadataManager(workspace_root=tmp_path)
    action = _save_minimal_product(manager)
    empty_workspace = WorkspaceResolver.resolve(
        GlobalConfig.model_validate({"data": {"bigQueryLocation": "US", "modules": {}}})
    )

    failures: list[tuple[str, str, str]] = []
    enrich_product_models_with_upstream_schemas(
        module_id="sales_orders",
        actions=[action],
        manager=manager,
        workspace=empty_workspace,
        bq_client=None,
        upstream_foundation_queries={},
        foundation_dataset_names=set(),
        dry_run_failures=failures,
    )

    assert failures == [("sales_orders", "orders", "BigQuery client unavailable")]


@pytest.mark.parametrize(
    ("extra_args", "expected_ret"),
    [([], 0), (["--strict"], 1)],
)
@patch("tools.metadata.extract_product_metadata")
@patch("tools.metadata.compile_and_extract_manifest")
@patch("tools.metadata.load_resolved_workspace")
def test_cli_fetch_product_reports_dry_run_failures(
    mock_load_ws,
    mock_compile,
    mock_extract_product,
    extra_args,
    expected_ret,
    tmp_path: pathlib.Path,
    sample_workspace: ResolvedWorkspace,
    capsys,
):
    """Verify fetch always prints dry-run failures and only fails with --strict."""
    mock_load_ws.return_value = sample_workspace
    mock_compile.return_value = DataformCompilationGraph(tables=[], declarations=[])

    def _fake_extract(**kwargs):
        kwargs["dry_run_failures"].append(
            ("sap_bdc_supplier_spend_analysis", "supplier_spend_analysis", "400 Syntax error")
        )
        return {"products": 1}

    mock_extract_product.side_effect = _fake_extract

    cfg_dummy = tmp_path / "config" / "config.yaml"
    cfg_dummy.parent.mkdir(parents=True, exist_ok=True)
    cfg_dummy.write_text("{}", encoding="utf-8")

    ret = main(
        [
            "fetch",
            "--module-id",
            "sap_bdc_supplier_spend_analysis",
            "-c",
            str(cfg_dummy),
            "-w",
            str(tmp_path),
            *extra_args,
        ]
    )
    out = capsys.readouterr().out
    assert ret == expected_ret
    assert (
        "[WARN] BigQuery dry run failed for "
        "sap_bdc_supplier_spend_analysis.supplier_spend_analysis: 400 Syntax error"
    ) in out
    assert ("[ERROR]" in out) == (expected_ret == 1)


@patch("tools.metadata.extract_product_metadata")
@patch("tools.metadata.compile_and_extract_manifest")
@patch("tools.metadata.load_resolved_workspace")
def test_cli_fetch_product_strict_fails_when_no_models_found(
    mock_load_ws,
    mock_compile,
    mock_extract_product,
    tmp_path: pathlib.Path,
    sample_workspace: ResolvedWorkspace,
    capsys,
):
    """Verify --strict fails a targeted product fetch that matched no compiled models."""
    mock_load_ws.return_value = sample_workspace
    mock_compile.return_value = DataformCompilationGraph(tables=[], declarations=[])
    mock_extract_product.return_value = {"products": 0}

    cfg_dummy = tmp_path / "config" / "config.yaml"
    cfg_dummy.parent.mkdir(parents=True, exist_ok=True)
    cfg_dummy.write_text("{}", encoding="utf-8")

    base = ["fetch", "--module-id", "sap_bdc_supplier_spend_analysis"]
    common_args = ["-c", str(cfg_dummy), "-w", str(tmp_path)]
    assert main([*base, *common_args]) == 0
    assert main([*base, *common_args, "--strict"]) == 1
    assert "[ERROR] No product models were found" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("extra_args", "missing", "expected_ret"),
    [
        ([], ["DD03L"], 0),
        (["--strict"], ["DD03L"], 1),
        (["--strict"], ["DD02T"], 0),
    ],
)
@patch("tools.metadata.extract_direct_bigquery_metadata")
@patch("tools.metadata.load_resolved_workspace")
def test_cli_fetch_sap_raw_table_reports_ddic_problems(
    mock_load_ws,
    mock_extract_direct,
    extra_args,
    missing,
    expected_ret,
    tmp_path: pathlib.Path,
    sample_workspace: ResolvedWorkspace,
    capsys,
):
    """Verify DDIC problems are printed and only fail a targeted raw fetch with --strict."""
    from common.services.metadata_extractors.sap_ddic_extractor import DdicFetchResult

    mock_load_ws.return_value = sample_workspace

    def _fake_extract(**kwargs):
        ctx = kwargs["ddic_context"]
        assert ctx is not None and ctx.dataset_id == "CORTEX_SAP_RAW"
        kwargs["ddic_report"].record(
            DdicFetchResult(missing_ddic_tables=missing), "test-raw-proj.CORTEX_SAP_RAW"
        )
        return 1

    mock_extract_direct.side_effect = _fake_extract
    cfg_dummy = tmp_path / "config" / "config.yaml"
    cfg_dummy.parent.mkdir(parents=True, exist_ok=True)
    cfg_dummy.write_text("{}", encoding="utf-8")

    ret = main(
        ["fetch", "--module-id", "sap_raw", "--table", "kna1", "-c", str(cfg_dummy)]
        + ["-w", str(tmp_path), *extra_args]
    )
    out = capsys.readouterr().out
    assert ret == expected_ret
    assert f"SAP DDIC table(s) {missing[0]} not found in test-raw-proj.CORTEX_SAP_RAW" in out
    assert ("SAP DDIC metadata is missing for 'kna1' (--strict)" in out) == (expected_ret == 1)


@patch("tools.metadata.extract_direct_bigquery_metadata", return_value=1)
@patch("tools.metadata.load_resolved_workspace")
def test_cli_fetch_no_ddic_skips_enrichment(
    mock_load_ws,
    mock_extract_direct,
    tmp_path: pathlib.Path,
    sample_workspace: ResolvedWorkspace,
):
    """Verify --no-ddic passes no DDIC context to the raw extraction."""
    mock_load_ws.return_value = sample_workspace
    cfg_dummy = tmp_path / "config" / "config.yaml"
    cfg_dummy.parent.mkdir(parents=True, exist_ok=True)
    cfg_dummy.write_text("{}", encoding="utf-8")

    args = ["fetch", "--module-id", "sap_raw", "--table", "kna1", "-c", str(cfg_dummy)]
    assert main([*args, "-w", str(tmp_path), "--no-ddic", "--strict"]) == 0
    assert mock_extract_direct.call_args.kwargs["ddic_context"] is None

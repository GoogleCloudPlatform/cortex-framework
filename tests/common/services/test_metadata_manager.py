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

"""Unit tests for MetadataManager cache storage service."""

import pathlib

import pytest

from common.schemas.metadata_schema import (
    ColumnMetadata,
    ExternalTableInfo,
    LinkedDatasetInfo,
    TableMetadata,
    TableProperties,
)
from common.services.metadata_manager import MetadataManager


@pytest.fixture
def sample_foundation_metadata() -> TableMetadata:
    """Fixture providing a sample foundation TableMetadata."""
    return TableMetadata(
        category="foundations",
        entry_type="module_table",
        module_id="erp",
        project_id="test-proj",
        dataset_id="raw_sap",
        table_name="kna1",
        description="Customer Master",
        table_properties=TableProperties(
            primary_keys=["mandt", "kunnr"],
            partition_column="erdat",
            partition_type="DATE",
        ),
        columns=[
            ColumnMetadata(name="mandt", data_type="STRING", is_primary_key=True),
            ColumnMetadata(name="kunnr", data_type="STRING", is_primary_key=True),
            ColumnMetadata(name="name1", data_type="STRING"),
        ],
    )


@pytest.fixture
def sample_catalog_metadata() -> TableMetadata:
    """Fixture providing a sample Delta Lake / BigLake catalog TableMetadata."""
    return TableMetadata(
        category="catalogs",
        entry_type="module_table",
        module_id="sap_bdc_catalog",
        project_id="test-cortex-project",
        dataset_id="catalog_ds",
        table_name="purchasecontract",
        table_properties=TableProperties(
            table_type="EXTERNAL",
            external_table=ExternalTableInfo(
                source_format="DELTA_LAKE",
                is_biglake=True,
                table_format="DELTA",
            ),
            linked_dataset=LinkedDatasetInfo(
                is_linked=True,
                link_type="lakehouse_delta_share",
                catalog_id="sap_bdc_catalog",
                share_id="share_1",
            ),
        ),
        columns=[
            ColumnMetadata(name="ebeln", data_type="STRING", is_primary_key=True),
        ],
    )


@pytest.fixture
def sample_raw_metadata() -> TableMetadata:
    """Fixture providing a sample raw source TableMetadata."""
    return TableMetadata(
        category="raw",
        entry_type="raw_table",
        data_source_id="sap_raw",
        project_id="test-proj",
        dataset_id="cortex_sap_raw",
        table_name="kna1",
        description="Raw SAP KNA1 table",
        columns=[
            ColumnMetadata(name="mandt", data_type="STRING", is_primary_key=True),
            ColumnMetadata(name="kunnr", data_type="STRING", is_primary_key=True),
        ],
    )


def test_save_and_get_table_metadata(
    tmp_path: pathlib.Path, sample_foundation_metadata: TableMetadata
):
    """Verify MetadataManager saves to and retrieves from .cortex/cache/<env>/<category>/<id>/."""
    manager = MetadataManager(workspace_root=tmp_path)

    saved_path = manager.save_table_metadata(sample_foundation_metadata)
    expected_path = tmp_path / ".cortex" / "cache" / "foundations" / "erp" / "kna1.yaml"
    assert saved_path == expected_path
    assert saved_path.is_file()

    # Retrieve by identifier and table name
    retrieved = manager.get_table_metadata(identifier="erp", table_name="kna1")
    assert retrieved is not None
    assert retrieved.module_id == "erp"
    assert retrieved.table_name == "kna1"
    assert retrieved.category == "foundations"
    assert len(retrieved.columns) == 3


def test_save_and_get_raw_metadata(tmp_path: pathlib.Path, sample_raw_metadata: TableMetadata):
    """Verify MetadataManager saves raw table under raw/<dataSourceId>/<table_name>.yaml."""
    manager = MetadataManager(workspace_root=tmp_path)

    saved_path = manager.save_table_metadata(sample_raw_metadata)
    expected_path = tmp_path / ".cortex" / "cache" / "raw" / "sap_raw" / "kna1.yaml"
    assert saved_path == expected_path

    retrieved = manager.get_table_metadata(identifier="sap_raw", table_name="kna1", category="raw")
    assert retrieved is not None
    assert retrieved.data_source_id == "sap_raw"
    assert retrieved.category == "raw"
    assert retrieved.entry_type == "raw_table"


def test_get_nonexistent_table(tmp_path: pathlib.Path):
    """Verify get_table_metadata returns None for missing cache files."""
    manager = MetadataManager(workspace_root=tmp_path)
    assert manager.get_table_metadata(identifier="erp", table_name="nonexistent") is None


def test_list_cached_tables(
    tmp_path: pathlib.Path,
    sample_foundation_metadata: TableMetadata,
    sample_catalog_metadata: TableMetadata,
    sample_raw_metadata: TableMetadata,
):
    """Verify list_cached_tables categorizes and filters correctly."""
    manager = MetadataManager(workspace_root=tmp_path)
    manager.save_table_metadata(sample_foundation_metadata)
    manager.save_table_metadata(sample_catalog_metadata)
    manager.save_table_metadata(sample_raw_metadata)

    # List all
    all_cached = manager.list_cached_tables()
    assert len(all_cached) == 3

    # Filter by category
    raw_cached = manager.list_cached_tables(category="raw")
    assert len(raw_cached) == 1
    assert raw_cached[0]["identifier"] == "sap_raw"
    assert raw_cached[0]["table_name"] == "kna1"

    foundations_cached = manager.list_cached_tables(category="foundations")
    assert len(foundations_cached) == 1
    assert foundations_cached[0]["identifier"] == "erp"

    catalogs_cached = manager.list_cached_tables(category="catalogs")
    assert len(catalogs_cached) == 1
    assert catalogs_cached[0]["identifier"] == "sap_bdc_catalog"


def test_clear_cache(
    tmp_path: pathlib.Path,
    sample_foundation_metadata: TableMetadata,
    sample_catalog_metadata: TableMetadata,
    sample_raw_metadata: TableMetadata,
):
    """Verify clear_cache deletes files by category, identifier, or globally."""
    manager = MetadataManager(workspace_root=tmp_path)
    manager.save_table_metadata(sample_foundation_metadata)
    manager.save_table_metadata(sample_catalog_metadata)
    manager.save_table_metadata(sample_raw_metadata)

    # Clear all
    deleted_all = manager.clear_cache()
    assert deleted_all == 3
    assert len(manager.list_cached_tables()) == 0


def test_sync_log_jsonl_tracking(tmp_path: pathlib.Path):
    """Verify MetadataManager records and retrieves .sync_log.jsonl events."""
    import json

    cfg_file = tmp_path / "custom" / "my_custom_config.yaml"
    cfg_file.parent.mkdir(parents=True, exist_ok=True)
    cfg_file.write_text("{}", encoding="utf-8")

    manager = MetadataManager(workspace_root=tmp_path)
    assert manager.get_config_origin() is None

    # Log a scoped fetch event
    manager.log_sync_event(
        action="fetch",
        scope="table",
        module_id="sap_bdc_catalog",
        table_name="supplier",
        category="catalogs",
        config_path=str(cfg_file.resolve()),
        total_tables_count=1,
        categories_count={"catalogs": 1},
    )

    origin_path = manager.get_config_origin()
    assert origin_path == str(cfg_file.resolve())

    log_file = manager.cache_dir / ".sync_log.jsonl"
    assert log_file.exists()
    lines = [
        json.loads(line)
        for line in log_file.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(lines) == 1
    assert lines[0]["action"] == "fetch"
    assert lines[0]["scope"] == "table"
    assert lines[0]["module_id"] == "sap_bdc_catalog"
    assert lines[0]["table_name"] == "supplier"
    assert lines[0]["tables_count"]["total"] == 1
    assert lines[0]["tables_count"]["categories"] == {"catalogs": 1}

    # Verify clear logs a clear event
    manager.clear_cache()
    lines_after_clear = [
        json.loads(line)
        for line in log_file.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(lines_after_clear) == 2
    assert lines_after_clear[1]["action"] == "clear"
    assert lines_after_clear[1]["scope"] == "full"


def test_search_metadata(
    tmp_path: pathlib.Path,
    sample_foundation_metadata: TableMetadata,
    sample_catalog_metadata: TableMetadata,
    sample_raw_metadata: TableMetadata,
):
    """Verify search_metadata performs fast two-tier searches and highlights matching columns."""
    manager = MetadataManager(workspace_root=tmp_path)
    manager.save_table_metadata(sample_foundation_metadata)
    manager.save_table_metadata(sample_catalog_metadata)
    manager.save_table_metadata(sample_raw_metadata)

    # 1. Search column name "kunnr"
    res_kunnr = manager.search_metadata("kunnr")
    assert len(res_kunnr) == 2  # erp.kna1 and sap_raw.kna1
    table_names = {r.table_name for r in res_kunnr}
    assert table_names == {"kna1"}
    for r in res_kunnr:
        assert len(r.matching_columns) >= 1
        assert any(c.name == "kunnr" for c in r.matching_columns)

    # 2. Search table description "Customer"
    res_desc = manager.search_metadata("customer")
    assert len(res_desc) >= 1

    # 3. Search with category filter
    res_cat = manager.search_metadata("kunnr", category="raw")
    assert len(res_cat) == 1
    assert res_cat[0].category == "raw"
    assert res_cat[0].module_id == "sap_raw"

    # 4. Search with columns_only
    res_col_only = manager.search_metadata("name1", columns_only=True)
    assert len(res_col_only) == 1
    assert res_col_only[0].table_name == "kna1"
    assert len(res_col_only[0].matching_columns) == 1
    assert res_col_only[0].matching_columns[0].name == "name1"

    # 5. Search with tables_only
    res_tbl_only = manager.search_metadata("purchasecontract", tables_only=True)
    assert len(res_tbl_only) == 1
    assert res_tbl_only[0].table_name == "purchasecontract"
    assert len(res_tbl_only[0].matching_columns) == 0

    # 6. Empty search query
    assert manager.search_metadata("") == []
    assert manager.search_metadata("nonexistent_term_xyz") == []


def test_search_metadata_nested_record_subfields(tmp_path: pathlib.Path) -> None:
    """Verify search_metadata matches 1-level and 2-level nested RECORD subfields."""
    manager = MetadataManager(workspace_root=tmp_path)
    product_meta = TableMetadata(
        category="products",
        entry_type="module_table",
        module_id="case_management",
        project_id="example-proj",
        dataset_id="sfdc_reporting",
        table_name="case_management",
        description="Case management analytics mart",
        columns=[
            ColumnMetadata(
                name="case_id",
                data_type="STRING",
                is_unique_key=True,
                description="Unique case identifier",
            ),
            ColumnMetadata(
                name="case_comments",
                data_type="RECORD",
                description="Associated case comments",
                fields=[
                    ColumnMetadata(
                        name="comment_body",
                        data_type="STRING",
                        description="Full text of the customer comment",
                    ),
                    ColumnMetadata(
                        name="author_meta",
                        data_type="RECORD",
                        description="Comment author metadata",
                        fields=[
                            ColumnMetadata(
                                name="contact_email",
                                data_type="STRING",
                                description="Encrypted author mailbox",
                            ),
                        ],
                    ),
                ],
            ),
        ],
    )
    manager.save_table_metadata(product_meta)

    bare_leaf_1 = manager.search_metadata("comment_body", columns_only=True)
    assert len(bare_leaf_1) == 1
    assert [c.name for c in bare_leaf_1[0].matching_columns] == ["case_comments.comment_body"]
    assert bare_leaf_1[0].matching_columns[0].matched_in == ["name"]

    bare_leaf_2 = manager.search_metadata("contact_email", columns_only=True)
    assert len(bare_leaf_2) == 1
    assert [c.name for c in bare_leaf_2[0].matching_columns] == [
        "case_comments.author_meta.contact_email"
    ]
    assert bare_leaf_2[0].matching_columns[0].matched_in == ["name"]

    dotted_1 = manager.search_metadata("case_comments.comment_body", columns_only=True)
    assert len(dotted_1) == 1
    assert [c.name for c in dotted_1[0].matching_columns] == ["case_comments.comment_body"]

    dotted_2 = manager.search_metadata("author_meta.contact_email", columns_only=True)
    assert len(dotted_2) == 1
    assert [c.name for c in dotted_2[0].matching_columns] == [
        "case_comments.author_meta.contact_email"
    ]

    full_dotted_2 = manager.search_metadata(
        "case_comments.author_meta.contact_email", columns_only=True
    )
    assert len(full_dotted_2) == 1
    assert [c.name for c in full_dotted_2[0].matching_columns] == [
        "case_comments.author_meta.contact_email"
    ]

    desc_match = manager.search_metadata("Encrypted author mailbox", columns_only=True)
    assert len(desc_match) == 1
    assert [c.name for c in desc_match[0].matching_columns] == [
        "case_comments.author_meta.contact_email"
    ]
    assert desc_match[0].matching_columns[0].matched_in == ["description"]

    assert manager.search_metadata("case_id.comment_body", columns_only=True) == []

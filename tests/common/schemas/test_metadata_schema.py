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

import yaml

from common.schemas.metadata_schema import (
    ColumnMetadata,
    ExternalTableInfo,
    LinkedDatasetInfo,
    TableMetadata,
    TableProperties,
)


def test_column_metadata_basic():
    """Verify ColumnMetadata handles native data types without type mapping."""
    col = ColumnMetadata(
        name="customer_id",
        data_type="INT64",
        mode="REQUIRED",
        nullable=False,
        is_primary_key=True,
        description="Unique customer identifier",
    )
    assert col.name == "customer_id"
    assert col.data_type == "INT64"
    assert not col.nullable
    assert col.is_primary_key
    assert col.description == "Unique customer identifier"


def test_table_metadata_yaml_roundtrip():
    """Verify TableMetadata serializes to and deserializes from YAML cleanly."""
    meta = TableMetadata(
        module_id="erp",
        project_id="test-proj",
        dataset_id="raw_sap",
        table_name="kna1",
        description="Customer Master table",
        table_properties=TableProperties(
            table_type="TABLE",
            primary_keys=["mandt", "kunnr"],
            partition_column="erdat",
            partition_type="DATE",
            cluster_columns=["land1", "ort01"],
            estimated_row_count=100000,
        ),
        columns=[
            ColumnMetadata(
                name="mandt",
                data_type="STRING",
                mode="REQUIRED",
                is_primary_key=True,
                description="Client ID",
            ),
            ColumnMetadata(
                name="kunnr",
                data_type="STRING",
                mode="REQUIRED",
                is_primary_key=True,
                description="Customer Number",
            ),
            ColumnMetadata(
                name="name1",
                data_type="STRING",
                mode="NULLABLE",
                description="Name",
            ),
        ],
    )

    yaml_str = meta.to_yaml()
    assert "moduleId: erp" in yaml_str
    assert "tableName: kna1" in yaml_str
    assert "primaryKeys:" in yaml_str
    assert "externalTable" not in yaml_str  # Cleanly excluded for standard table

    # Roundtrip from YAML
    loaded = TableMetadata.model_validate(yaml.safe_load(yaml_str))
    assert loaded.module_id == "erp"
    assert loaded.project_id == "test-proj"
    assert loaded.dataset_id == "raw_sap"
    assert loaded.table_name == "kna1"
    assert loaded.table_properties.primary_keys == ["mandt", "kunnr"]
    assert len(loaded.columns) == 3
    assert loaded.get_column("MANDT") is not None
    assert loaded.get_column("mandt").is_primary_key


def test_table_metadata_json_roundtrip():
    """Verify TableMetadata serializes to and deserializes from JSON."""
    meta = TableMetadata(
        module_id="erp",
        project_id="test-proj",
        dataset_id="raw_sap",
        table_name="kna1",
        table_properties=TableProperties(primary_keys=["kunnr"]),
        columns=[ColumnMetadata(name="kunnr", data_type="STRING", is_primary_key=True)],
    )

    json_str = meta.to_json()
    loaded = TableMetadata.model_validate_json(json_str)
    assert loaded.module_id == "erp"
    assert loaded.table_name == "kna1"
    assert loaded.table_properties.primary_keys == ["kunnr"]


def test_table_metadata_external_and_delta_sharing():
    """Verify metadata model captures Delta Lake, BigLake, and Lakehouse Delta Sharing."""
    meta = TableMetadata(
        module_id="sap_bdc_catalog",
        project_id="test-project-id",
        dataset_id="sap_bdc_catalog_share_he4_400",
        table_name="purchasecontract",
        source_type="bigquery",
        table_properties=TableProperties(
            table_type="EXTERNAL",
            primary_keys=["mandt", "ebeln"],
            partition_column="aedat",
            partition_type="DATE",
            external_table=ExternalTableInfo(
                source_format="DELTA_LAKE",
                source_uris=["gs://sap-bdc-lakehouse/delta/purchasecontract/"],
                connection_id="projects/test-project-id/locations/europe-west3/connections/bdc-conn",
                is_biglake=True,
                table_format="DELTA",
            ),
            linked_dataset=LinkedDatasetInfo(
                is_linked=True,
                link_type="lakehouse_delta_share",
                catalog_id="sap_bdc_catalog",
                share_id="test-share-id",
            ),
        ),
        columns=[
            ColumnMetadata(name="mandt", data_type="STRING", is_primary_key=True),
            ColumnMetadata(name="ebeln", data_type="STRING", is_primary_key=True),
        ],
    )

    yaml_str = meta.to_yaml()
    assert "sourceFormat: DELTA_LAKE" in yaml_str
    assert "isBiglake: true" in yaml_str
    assert "linkType: lakehouse_delta_share" in yaml_str
    assert "catalogId: sap_bdc_catalog" in yaml_str

    loaded = TableMetadata.model_validate(yaml.safe_load(yaml_str))
    assert loaded.table_properties.table_type == "EXTERNAL"
    assert loaded.table_properties.external_table is not None
    assert loaded.table_properties.external_table.source_format == "DELTA_LAKE"
    assert loaded.table_properties.external_table.is_biglake is True
    assert loaded.table_properties.linked_dataset is not None
    assert loaded.table_properties.linked_dataset.catalog_id == "sap_bdc_catalog"


def test_table_metadata_analytics_hub_linked():
    """Verify metadata model captures Analytics Hub linked dataset details."""
    meta = TableMetadata(
        module_id="marketing",
        project_id="analytics-prod",
        dataset_id="google_trends_linked",
        table_name="top_terms",
        table_properties=TableProperties(
            table_type="TABLE",
            linked_dataset=LinkedDatasetInfo(
                is_linked=True,
                link_type="analytics_hub",
                source_uri="projects/12345/locations/us/dataExchanges/public_data/listings/google_trends",
                link_status="LINKED",
            ),
        ),
        columns=[
            ColumnMetadata(name="term", data_type="STRING"),
            ColumnMetadata(name="rank", data_type="INT64"),
        ],
    )

    yaml_str = meta.to_yaml()
    assert "linkType: analytics_hub" in yaml_str
    assert "linkStatus: LINKED" in yaml_str

    loaded = TableMetadata.model_validate(yaml.safe_load(yaml_str))
    assert loaded.table_properties.linked_dataset.is_linked is True
    assert loaded.table_properties.linked_dataset.link_type == "analytics_hub"


def test_to_markdown():
    """Verify to_markdown produces informative markdown table."""
    meta = TableMetadata(
        module_id="erp",
        project_id="test-proj",
        dataset_id="raw_sap",
        table_name="kna1",
        description="Customer Master",
        table_properties=TableProperties(
            primary_keys=["mandt", "kunnr"],
            partition_column="erdat",
            partition_type="DATE",
            cluster_columns=["land1"],
            estimated_row_count=50000,
        ),
        columns=[
            ColumnMetadata(
                name="mandt", data_type="STRING", is_primary_key=True, description="Client"
            ),
            ColumnMetadata(
                name="kunnr", data_type="STRING", is_primary_key=True, description="Customer"
            ),
            ColumnMetadata(name="land1", data_type="STRING", description="Country"),
        ],
    )

    md = meta.to_markdown()
    assert "### 📊 Table: `kna1` (Foundations: `erp`)" in md
    assert "**Primary Key(s):** `mandt`, `kunnr`" in md
    assert "**Partitioning:** `DATE(erdat)`" in md
    assert "**Clustering:** `land1`" in md
    assert "| Column | Type | Mode | Primary Key | Description |" in md
    assert "| `mandt` | `STRING` | NULLABLE | 🔑 Yes | Client |" in md


def test_table_metadata_with_hyphenated_identifiers():
    """Verify TableMetadata accepts module and table IDs with hyphens and dots."""
    meta = TableMetadata(
        module_id="sap-bdc-catalog",
        project_id="test-project-id",
        dataset_id="sap-bdc-dataset.v1",
        table_name="purchase-contract",
        columns=[
            ColumnMetadata(name="mandt-id", data_type="STRING", is_primary_key=True),
        ],
    )
    assert meta.module_id == "sap-bdc-catalog"
    assert meta.dataset_id == "sap-bdc-dataset.v1"
    assert meta.table_name == "purchase-contract"
    assert meta.columns[0].name == "mandt-id"


def test_table_metadata_with_origin_and_dependencies():
    """Verify TableMetadata supports origin tracking and typed upstream dependencies."""
    from common.schemas.metadata_schema import DependencyReference, TableOrigin

    meta = TableMetadata(
        category="products",
        entry_type="module_table",
        module_id="sap_addresses",
        table_name="addresses",
        origin=TableOrigin(
            category="products",
            module_id="sap_addresses",
            source_file="definitions/sap/addresses.sqlx",
            target_dataset="test-proj.cortex_products",
        ),
        table_properties=TableProperties(
            dependencies=[
                DependencyReference(category="foundations", module_id="erp", table_name="kna1"),
                DependencyReference(category="foundations", module_id="erp", table_name="adrc"),
            ]
        ),
        compiled_query="SELECT * FROM `test-proj.cortex_foundations.kna1`",
        columns=[ColumnMetadata(name="customer_id", data_type="STRING")],
    )

    yaml_str = meta.to_yaml()
    assert "category: products" in yaml_str
    assert "moduleType" not in yaml_str
    assert "dependencies:" in yaml_str

    loaded = TableMetadata.model_validate(yaml.safe_load(yaml_str))
    assert loaded.category == "products"
    assert loaded.origin is not None
    assert loaded.origin.source_file == "definitions/sap/addresses.sqlx"
    assert len(loaded.table_properties.dependencies) == 2
    assert loaded.table_properties.dependencies[0].table_name == "kna1"


def test_raw_table_metadata():
    """Verify TableMetadata works for raw non-module source datasets."""
    from common.schemas.metadata_schema import TableOrigin

    meta = TableMetadata(
        category="raw",
        entry_type="raw_table",
        data_source_id="sap_raw",
        project_id="test-proj",
        dataset_id="cortex_sap_raw",
        table_name="kna1",
        origin=TableOrigin(
            category="raw",
            entry_type="raw_table",
            data_source_id="sap_raw",
            project_id="test-proj",
            dataset_id="cortex_sap_raw",
        ),
        columns=[ColumnMetadata(name="mandt", data_type="STRING", is_primary_key=True)],
    )

    assert meta.identifier == "sap_raw"
    assert meta.category == "raw"
    assert meta.entry_type == "raw_table"

    yaml_str = meta.to_yaml()
    assert "dataSourceId: sap_raw" in yaml_str
    assert "entryType: raw_table" in yaml_str


def test_table_metadata_multiline_yaml_block_scalar():
    """Verify TableMetadata formats multiline compiled queries as YAML block scalars (|-)."""
    meta = TableMetadata(
        module_id="sap_accounting",
        project_id="test-proj",
        dataset_id="cortex_products",
        table_name="accounting_item",
        compiled_query="SELECT\n  mandt,\n  bukrs\nFROM `raw.bseg`\nWHERE mandt = '100'",
        columns=[ColumnMetadata(name="mandt", data_type="STRING")],
    )

    yaml_str = meta.to_yaml()
    assert "compiledQuery: |-" in yaml_str
    assert "  SELECT" in yaml_str
    assert "  WHERE mandt = '100'" in yaml_str
    assert "\\n" not in yaml_str

    # Verify round-trip preserves clean string
    loaded = TableMetadata.model_validate(yaml.safe_load(yaml_str))
    assert loaded.compiled_query == meta.compiled_query


def test_table_metadata_ignores_legacy_module_type_cache_keys():
    """Verify legacy 7.0 .cortex/cache JSON containing moduleType deserializes cleanly."""
    legacy_payload = {
        "category": "foundations",
        "entryType": "module_table",
        "moduleId": "erp",
        "moduleType": "sap",
        "projectId": "test-proj",
        "datasetId": "cortex_sap",
        "tableName": "mara",
        "origin": {
            "category": "foundations",
            "entryType": "module_table",
            "moduleId": "erp",
            "moduleType": "sap",
            "sourceFile": "definitions/sap/mara.js",
        },
        "columns": [{"name": "mandt", "dataType": "STRING"}],
    }
    loaded = TableMetadata.model_validate(legacy_payload)
    assert loaded.module_id == "erp"
    assert loaded.origin is not None
    assert loaded.origin.module_id == "erp"
    assert not hasattr(loaded, "module_type")
    assert not hasattr(loaded.origin, "module_type")
    dumped = loaded.model_dump(by_alias=True, exclude_none=True)
    assert "moduleType" not in dumped
    assert "moduleType" not in dumped["origin"]

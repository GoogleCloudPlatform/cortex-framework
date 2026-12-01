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

"""Unit tests for BigQueryMetadataExtractor."""

from unittest.mock import MagicMock

import pytest
from google.api_core import exceptions
from google.cloud import bigquery

from common.clients.analytics_hub import ListingInfo, SubscriptionInfo
from common.services.metadata_extractors.bigquery_extractor import BigQueryMetadataExtractor


@pytest.fixture
def mock_bq_client() -> MagicMock:
    """Fixture providing a mock BigQuery client."""
    client = MagicMock(spec=bigquery.Client)
    client.project = "test-cortex-project"
    return client


@pytest.fixture
def mock_bq_native_table() -> MagicMock:
    """Fixture providing a standard BigQuery table."""
    table = MagicMock(spec=bigquery.Table)
    table.table_id = "kna1"
    table.dataset_id = "raw_sap"
    table.project = "test-cortex-project"
    table.table_type = "TABLE"
    table.description = "Customer Master Table"
    table.num_rows = 50000
    table.num_bytes = 1048576

    time_part = MagicMock(spec=bigquery.TimePartitioning)
    time_part.field = "erdat"
    time_part.type_ = "DAY"
    table.time_partitioning = time_part
    table.range_partitioning = None
    table.clustering_fields = ["land1", "ort01"]

    # Table constraints / primary keys
    constraints = MagicMock()
    pk = MagicMock()
    pk.columns = ["mandt", "kunnr"]
    constraints.primary_key = pk
    table.table_constraints = constraints

    # Fields
    table.schema = [
        bigquery.SchemaField(
            "mandt", "STRING", mode="REQUIRED", description="Client ID", max_length=3
        ),
        bigquery.SchemaField(
            "kunnr", "STRING", mode="REQUIRED", description="Customer Number", max_length=10
        ),
        bigquery.SchemaField("name1", "STRING", mode="NULLABLE", description="Name", max_length=35),
        bigquery.SchemaField("erdat", "DATE", mode="NULLABLE", description="Creation Date"),
        bigquery.SchemaField("balance", "NUMERIC", mode="NULLABLE", precision=18, scale=2),
    ]
    table._properties = {
        "tableReference": {
            "projectId": "test-cortex-project",
            "datasetId": "raw_sap",
            "tableId": "kna1",
        },
        "type": "TABLE",
    }
    table.biglake_configuration = None
    table.external_data_configuration = None
    table.snapshot_definition = None
    table.clone_definition = None
    return table


@pytest.fixture
def mock_bq_external_delta_table() -> MagicMock:
    """Fixture providing an external Delta Lake table with BigLake configuration."""
    table = MagicMock(spec=bigquery.Table)
    table.table_id = "purchasecontract"
    table.dataset_id = "catalog_ds"
    table.project = "test-cortex-project"
    table.table_type = "EXTERNAL"
    table.description = "Purchase Contract Delta Share"
    table.num_rows = None
    table.num_bytes = None
    table.time_partitioning = None
    table.range_partitioning = None
    table.clustering_fields = None
    table.table_constraints = None

    ext_config = MagicMock()
    ext_config.source_format = "DELTA_LAKE"
    ext_config.source_uris = ["gs://sap-bdc-lakehouse/delta/purchasecontract/"]
    ext_config.connection_id = "projects/test-cortex-project/locations/us/connections/bdc_conn"
    ext_config.autodetect = True
    table.external_data_configuration = ext_config

    biglake_conf = MagicMock()
    biglake_conf.table_format = "DELTA"
    table.biglake_configuration = biglake_conf

    table.schema = [
        bigquery.SchemaField("mandt", "STRING", mode="REQUIRED"),
        bigquery.SchemaField("ebeln", "STRING", mode="REQUIRED"),
    ]
    table._properties = {
        "tableReference": {
            "projectId": "test-cortex-project",
            "datasetId": "catalog_ds",
            "tableId": "purchasecontract",
        },
        "type": "EXTERNAL",
    }
    table.snapshot_definition = None
    table.clone_definition = None
    return table


def test_extract_native_table(mock_bq_client: MagicMock, mock_bq_native_table: MagicMock):
    """Verify extracting a standard BigQuery table without type mapping."""
    mock_dataset = MagicMock(spec=bigquery.Dataset)
    mock_dataset.to_api_repr.return_value = {
        "datasetReference": {"projectId": "test-cortex-project", "datasetId": "raw_sap"},
        "type": "DEFAULT",
    }
    mock_bq_client.get_dataset.return_value = mock_dataset
    mock_bq_client.get_table.return_value = mock_bq_native_table
    mock_ah_client = MagicMock()

    extractor = BigQueryMetadataExtractor(
        module_id="erp",
        project_id="test-cortex-project",
        dataset_id="raw_sap",
        client=mock_bq_client,
        analytics_hub_client=mock_ah_client,
    )

    metadata = extractor.extract_table("kna1")

    assert metadata.table_properties.linked_dataset is None
    mock_ah_client.find_subscription_for_dataset.assert_not_called()
    assert metadata.module_id == "erp"
    assert metadata.table_name == "kna1"
    assert metadata.table_properties.table_type == "TABLE"
    assert metadata.table_properties.primary_keys == ["mandt", "kunnr"]
    assert metadata.table_properties.partition_column == "erdat"
    assert metadata.table_properties.partition_type == "DATE"
    assert metadata.table_properties.cluster_columns == ["land1", "ort01"]
    assert metadata.table_properties.estimated_row_count == 50000

    assert len(metadata.columns) == 5
    mandt_col = metadata.get_column("mandt")
    assert mandt_col is not None
    assert mandt_col.data_type == "STRING"
    assert mandt_col.is_primary_key
    assert mandt_col.length == 3

    balance_col = metadata.get_column("balance")
    assert balance_col is not None
    assert balance_col.data_type == "NUMERIC"
    assert balance_col.precision == 18
    assert balance_col.scale == 2


def test_extract_external_delta_table(
    mock_bq_client: MagicMock, mock_bq_external_delta_table: MagicMock
):
    """Verify extracting external Delta Lake table with Lakehouse context."""
    mock_dataset = MagicMock(spec=bigquery.Dataset)
    mock_dataset.to_api_repr.return_value = {}
    mock_bq_client.get_dataset.return_value = mock_dataset
    mock_bq_client.get_table.return_value = mock_bq_external_delta_table

    extractor = BigQueryMetadataExtractor(
        module_id="sap_bdc_catalog",
        project_id="test-cortex-project",
        dataset_id="catalog_ds",
        catalog_id="sap_bdc_catalog",
        share_id="purchasecontract_v1",
        client=mock_bq_client,
    )

    metadata = extractor.extract_table("purchasecontract")

    assert metadata.table_properties.table_type == "EXTERNAL"
    assert metadata.table_properties.external_table is not None
    assert metadata.table_properties.external_table.source_format == "DELTA_LAKE"
    assert metadata.table_properties.external_table.is_biglake is True
    assert metadata.table_properties.linked_dataset is not None
    assert metadata.table_properties.linked_dataset.catalog_id == "sap_bdc_catalog"
    assert metadata.table_properties.linked_dataset.share_id == "purchasecontract_v1"


_LISTING = ListingInfo(
    name="projects/123/locations/us-east4/dataExchanges/ex/listings/list1",
    display_name="Sample Listing",
    description="very long markdown " * 100,
    documentation="https://example.com/docs",
    primary_contact="data@example.com",
    data_provider="Provider Inc",
    publisher="Publisher Inc",
    categories=("commerce", "logistics"),
    state="ACTIVE",
    source_dataset="projects/123/datasets/src",
    available_locations=("us-east4",),
)


def _linked_dataset(link_state: str | None = "LINKED") -> MagicMock:
    """Builds a mock Dataset whose API representation matches a real linked dataset."""
    repr_: dict = {
        "datasetReference": {"projectId": "test-cortex-project", "datasetId": "raw_sap"},
        "type": "LINKED",
        "linkedDatasetSource": {"sourceDataset": {"projectId": "123", "datasetId": "src"}},
    }
    if link_state is not None:
        repr_["linkedDatasetMetadata"] = {"linkState": link_state}
    ds = MagicMock(spec=bigquery.Dataset)
    ds.location = "us-east4"
    ds.to_api_repr.return_value = repr_
    return ds


def test_extract_analytics_hub_linked_dataset(
    mock_bq_client: MagicMock, mock_bq_native_table: MagicMock
):
    """Linked dataset is detected from linkedDatasetMetadata and enriched via its subscription."""
    mock_bq_client.get_dataset.return_value = _linked_dataset()
    mock_bq_client.get_table.return_value = mock_bq_native_table
    subscription = SubscriptionInfo(
        name="projects/test-cortex-project/locations/us-east4/subscriptions/s1",
        state="STATE_ACTIVE",
        listing=_LISTING.name,
        linked_datasets=("projects/999/datasets/raw_sap",),
    )
    mock_ah_client = MagicMock()
    mock_ah_client.find_subscription_for_dataset.return_value = subscription
    mock_ah_client.discover_listing_for_dataset.return_value = _LISTING

    extractor = BigQueryMetadataExtractor(
        module_id="analytics_mod",
        project_id="test-cortex-project",
        dataset_id="raw_sap",
        client=mock_bq_client,
        analytics_hub_client=mock_ah_client,
    )

    metadata = extractor.extract_table("kna1")
    linked = metadata.table_properties.linked_dataset
    assert linked is not None
    assert linked.is_linked is True
    assert linked.link_type == "analytics_hub"
    assert linked.source_uri == "123.src"
    assert linked.link_status == "LINKED"
    assert linked.listing_id == _LISTING.name
    assert linked.display_name == "Sample Listing"
    assert linked.data_provider == "Provider Inc"
    assert linked.documentation_url == "https://example.com/docs"
    assert linked.categories == ["commerce", "logistics"]
    mock_ah_client.find_subscription_for_dataset.assert_called_once_with(
        "test-cortex-project", "us-east4", "raw_sap"
    )
    mock_ah_client.discover_listing_for_dataset.assert_called_once_with(
        subscription=subscription, dataset_description=None
    )

    # Listing discovery is cached per extractor instance.
    extractor.extract_table("kna1")
    mock_ah_client.find_subscription_for_dataset.assert_called_once()


def test_extract_analytics_hub_prefetched_listing_skips_lookup(
    mock_bq_client: MagicMock, mock_bq_native_table: MagicMock
):
    """A prefetched listing is used directly without calling Analytics Hub."""
    mock_bq_client.get_dataset.return_value = _linked_dataset()
    mock_bq_client.get_table.return_value = mock_bq_native_table
    mock_ah_client = MagicMock()

    extractor = BigQueryMetadataExtractor(
        module_id="analytics_mod",
        project_id="test-cortex-project",
        dataset_id="raw_sap",
        client=mock_bq_client,
        analytics_hub_client=mock_ah_client,
        prefetched_listing=_LISTING,
        analytics_hub_lookup=False,
    )

    linked = extractor.extract_table("kna1").table_properties.linked_dataset
    assert linked is not None
    assert linked.display_name == "Sample Listing"
    mock_ah_client.find_subscription_for_dataset.assert_not_called()
    mock_ah_client.discover_listing_for_dataset.assert_not_called()


def test_extract_analytics_hub_lookup_disabled_without_listing(
    mock_bq_client: MagicMock, mock_bq_native_table: MagicMock
):
    """With lookup disabled and no prefetched listing, only BigQuery link info is reported."""
    mock_bq_client.get_dataset.return_value = _linked_dataset(link_state=None)
    mock_bq_client.get_table.return_value = mock_bq_native_table
    mock_ah_client = MagicMock()

    extractor = BigQueryMetadataExtractor(
        module_id="analytics_mod",
        project_id="test-cortex-project",
        dataset_id="raw_sap",
        client=mock_bq_client,
        analytics_hub_client=mock_ah_client,
        analytics_hub_lookup=False,
    )

    linked = extractor.extract_table("kna1").table_properties.linked_dataset
    assert linked is not None
    # Missing linkState defaults to LINKED per the BigQuery API contract.
    assert linked.link_status == "LINKED"
    assert linked.listing_id is None
    mock_ah_client.find_subscription_for_dataset.assert_not_called()


def test_extract_analytics_hub_unlinked_state_is_reported(
    mock_bq_client: MagicMock, mock_bq_native_table: MagicMock
):
    """An UNLINKED dataset is still reported as a linked dataset with its real state."""
    mock_bq_client.get_dataset.return_value = _linked_dataset(link_state="UNLINKED")
    mock_bq_client.get_table.return_value = mock_bq_native_table

    extractor = BigQueryMetadataExtractor(
        module_id="analytics_mod",
        project_id="test-cortex-project",
        dataset_id="raw_sap",
        client=mock_bq_client,
        analytics_hub_lookup=False,
    )

    linked = extractor.extract_table("kna1").table_properties.linked_dataset
    assert linked is not None
    assert linked.link_status == "UNLINKED"


def test_extract_analytics_hub_subscription_error_falls_back(
    mock_bq_client: MagicMock, mock_bq_native_table: MagicMock
):
    """Subscription API errors do not break extraction; discovery falls back to description."""
    mock_bq_client.get_dataset.return_value = _linked_dataset()
    mock_bq_client.get_table.return_value = mock_bq_native_table
    mock_ah_client = MagicMock()
    mock_ah_client.find_subscription_for_dataset.side_effect = exceptions.PermissionDenied("no")
    mock_ah_client.discover_listing_for_dataset.return_value = None

    extractor = BigQueryMetadataExtractor(
        module_id="analytics_mod",
        project_id="test-cortex-project",
        dataset_id="raw_sap",
        client=mock_bq_client,
        analytics_hub_client=mock_ah_client,
    )

    linked = extractor.extract_table("kna1").table_properties.linked_dataset
    assert linked is not None
    assert linked.link_status == "LINKED"
    assert linked.listing_id is None
    mock_ah_client.discover_listing_for_dataset.assert_called_once_with(
        subscription=None, dataset_description=None
    )


def test_extract_all_tables(mock_bq_client: MagicMock, mock_bq_native_table: MagicMock):
    """Verify extract_all_tables lists and extracts all tables in dataset."""
    mock_dataset = MagicMock(spec=bigquery.Dataset)
    mock_dataset.to_api_repr.return_value = {}
    mock_bq_client.get_dataset.return_value = mock_dataset

    t1_item = MagicMock()
    t1_item.table_id = "kna1"
    t2_item = MagicMock()
    t2_item.table_id = "lfa1"

    mock_bq_client.list_tables.return_value = [t1_item, t2_item]
    mock_bq_client.get_table.return_value = mock_bq_native_table

    extractor = BigQueryMetadataExtractor(
        module_id="erp",
        project_id="test-cortex-project",
        dataset_id="raw_sap",
        client=mock_bq_client,
    )

    results = list(extractor.extract_all_tables())
    assert len(results) == 2


def test_schema_field_to_column_metadata_populates_nested_fields():
    """Verify RECORD/STRUCT subfields are recursively mapped onto ColumnMetadata.fields."""
    from google.cloud import bigquery

    from common.services.metadata_extractors.bigquery_extractor import (
        schema_field_to_column_metadata,
    )

    nested_schema = bigquery.SchemaField(
        "shipping_address",
        "RECORD",
        mode="NULLABLE",
        description="Shipping address struct",
        fields=[
            bigquery.SchemaField("city", "STRING", mode="NULLABLE", description="City name"),
            bigquery.SchemaField(
                "geo",
                "RECORD",
                mode="REPEATED",
                fields=[bigquery.SchemaField("lat", "FLOAT64", mode="REQUIRED")],
            ),
        ],
    )

    col_meta = schema_field_to_column_metadata(nested_schema)
    assert col_meta.name == "shipping_address"
    assert col_meta.data_type == "RECORD"
    assert len(col_meta.fields) == 2
    assert col_meta.fields[0].name == "city"
    assert col_meta.fields[0].description == "City name"
    assert col_meta.fields[1].name == "geo"
    assert col_meta.fields[1].mode == "REPEATED"
    assert len(col_meta.fields[1].fields) == 1
    assert col_meta.fields[1].fields[0].name == "lat"
    assert col_meta.fields[1].fields[0].mode == "REQUIRED"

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

"""Unit tests for SfdcMetadataProvider."""

from unittest import mock

import pytest
from cortex.metadata.sfdc_metadata_provider import (
    SfdcMetadataProvider,
    find_watermark_column,
)
from google.api_core import exceptions as google_exceptions
from google.cloud import bigquery

from common.errors import CortexConfigError
from common.metadata.base import MetadataProvider


def test_is_metadata_provider_instance():
    """Verifies SfdcMetadataProvider implements the base MetadataProvider interface."""
    provider = SfdcMetadataProvider("test_project", "test_dataset")
    assert isinstance(provider, MetadataProvider)


def test_find_watermark_column_priority():
    """Verifies watermark discovery priority: SystemModstamp -> LastModifiedDate -> CreatedDate."""
    # All three present -> picks SystemModstamp
    cols = ["Id", "SystemModstamp", "LastModifiedDate", "CreatedDate"]
    assert find_watermark_column(cols) == "SystemModstamp"

    # SystemModstamp missing -> picks LastModifiedDate
    cols = ["Id", "LastModifiedDate", "CreatedDate"]
    assert find_watermark_column(cols) == "LastModifiedDate"

    # SystemModstamp and LastModifiedDate missing -> picks CreatedDate
    cols = ["Id", "CreatedDate", "Name"]
    assert find_watermark_column(cols) == "CreatedDate"

    # Case-insensitivity test: returns the exact casing found in columns
    cols = ["id", "systemmodstamp", "createddate"]
    assert find_watermark_column(cols) == "systemmodstamp"

    cols = ["id", "LASTMODIFIEDDATE", "CREATEDDATE"]
    assert find_watermark_column(cols) == "LASTMODIFIEDDATE"

    # None present
    cols = ["Id", "Name", "Description"]
    assert find_watermark_column(cols) is None


def test_fetch_populates_columns_and_types():
    """Verifies fetch() retrieves schemas via BQ REST API and populates internal structures."""
    mock_client = mock.MagicMock(spec=bigquery.Client)

    account_table = mock.MagicMock(spec=bigquery.Table)
    account_table.schema = [
        bigquery.SchemaField("Id", "STRING"),
        bigquery.SchemaField("Name", "STRING"),
        bigquery.SchemaField("SystemModstamp", "TIMESTAMP"),
    ]

    contact_table = mock.MagicMock(spec=bigquery.Table)
    contact_table.schema = [
        bigquery.SchemaField("Id", "STRING"),
        bigquery.SchemaField("AccountId", "STRING"),
    ]

    def mock_get_table(table_ref, **kwargs):
        if "Account" in table_ref:
            return account_table
        elif "Contact" in table_ref:
            return contact_table
        raise google_exceptions.NotFound("Table not found")

    mock_client.get_table.side_effect = mock_get_table

    provider = SfdcMetadataProvider(
        "test_project",
        "test_dataset",
        tables=["Account", "Contact"],
        client=mock_client,
    )

    provider.fetch()

    assert mock_client.get_table.call_count == 2

    # Query Account
    cols, pks, types = provider.get_schema_and_keys("test_project", "test_dataset", "Account")
    assert cols == ["Id", "Name", "SystemModstamp"]
    assert pks == ["Id"]
    assert types == {
        "Id": "STRING",
        "Name": "STRING",
        "SystemModstamp": "TIMESTAMP",
    }
    assert provider.get_watermark_column("Account") == "SystemModstamp"

    # Query Contact
    cols, pks, types = provider.get_schema_and_keys("test_project", "test_dataset", "Contact")
    assert cols == ["Id", "AccountId"]
    assert pks == ["Id"]


def test_a_repeated_field_is_reported_as_an_array():
    """The API reports a repeated field under its element type; the column is an ARRAY."""
    mock_client = mock.MagicMock(spec=bigquery.Client)
    case_table = mock.MagicMock(spec=bigquery.Table)
    case_table.schema = [
        bigquery.SchemaField("Id", "STRING"),
        bigquery.SchemaField("Tags", "STRING", mode="REPEATED"),
        bigquery.SchemaField("Owner", "RECORD", mode="NULLABLE"),
        bigquery.SchemaField("History", "RECORD", mode="REPEATED"),
    ]
    mock_client.get_table.return_value = case_table

    provider = SfdcMetadataProvider(
        "test_project", "test_dataset", tables=["Case"], client=mock_client
    )
    provider.fetch()

    _, _, types = provider.get_schema_and_keys("test_project", "test_dataset", "Case")
    assert types == {
        "Id": "STRING",
        "Tags": "ARRAY<STRING>",
        "Owner": "RECORD",
        "History": "ARRAY<RECORD>",
    }


def test_fetch_all_tables_when_tables_none():
    """Verifies fetch() lists tables from dataset when tables is None."""
    mock_client = mock.MagicMock(spec=bigquery.Client)
    mock_item = mock.MagicMock()
    mock_item.table_id = "Opportunity"
    mock_client.list_tables.return_value = [mock_item]

    opp_table = mock.MagicMock(spec=bigquery.Table)
    opp_table.schema = [
        bigquery.SchemaField("Id", "STRING"),
        bigquery.SchemaField("Amount", "NUMERIC"),
    ]
    mock_client.get_table.return_value = opp_table

    provider = SfdcMetadataProvider("test_project", "test_dataset", client=mock_client)
    provider.fetch()

    mock_client.list_tables.assert_called_once()
    assert "OPPORTUNITY" in provider.table_columns
    assert provider.table_columns["OPPORTUNITY"] == ["Id", "Amount"]


def test_case_a_default_id_found(caplog):
    """Case A: Default 'Id' found -> PK is ['Id'] and info message is logged."""
    provider = SfdcMetadataProvider("test_project", "test_dataset")
    provider.table_columns["OPPORTUNITY"] = [
        "Id",
        "AccountId",
        "Amount",
        "SystemModstamp",
    ]
    provider.table_column_types["OPPORTUNITY"] = {
        "Id": "STRING",
        "AccountId": "STRING",
        "Amount": "NUMERIC",
        "SystemModstamp": "TIMESTAMP",
    }

    with caplog.at_level("INFO"):
        cols, pks, types = provider.get_schema_and_keys(
            "test_project", "test_dataset", "Opportunity", is_cdc=True
        )

    assert cols == ["Id", "AccountId", "Amount", "SystemModstamp"]
    assert pks == ["Id"]
    assert provider.get_watermark_column("Opportunity") == "SystemModstamp"
    assert "defaulting primary key to ['Id']" in caplog.text


def test_case_b_explicit_keys_override_respected():
    """Case B: Explicit keys override is respected over default 'Id'."""
    provider = SfdcMetadataProvider("test_project", "test_dataset")
    provider.table_columns["CUSTOM_OBJ"] = [
        "Id",
        "OrgId",
        "RecordNum",
        "SystemModstamp",
    ]
    provider.table_column_types["CUSTOM_OBJ"] = {
        "Id": "STRING",
        "OrgId": "STRING",
        "RecordNum": "STRING",
        "SystemModstamp": "TIMESTAMP",
    }

    cols, pks, types = provider.get_schema_and_keys(
        "test_project",
        "test_dataset",
        "CUSTOM_OBJ",
        is_cdc=True,
        keys_override=["OrgId", "RecordNum"],
    )

    assert pks == ["OrgId", "RecordNum"]


def test_case_b_kwargs_keys_override_respected():
    """Case B variant: 'keys' passed in kwargs is respected."""
    provider = SfdcMetadataProvider("test_project", "test_dataset")
    provider.table_columns["CUSTOM_OBJ"] = ["OrgId", "RecordNum", "SystemModstamp"]

    cols, pks, types = provider.get_schema_and_keys(
        "test_project",
        "test_dataset",
        "CUSTOM_OBJ",
        is_cdc=True,
        keys=["OrgId", "RecordNum"],
    )

    assert pks == ["OrgId", "RecordNum"]


def test_case_c_missing_id_with_cdc_raises_error():
    """Case C: Table missing 'Id' with is_cdc=True -> raises CortexConfigError."""
    provider = SfdcMetadataProvider("test_project", "test_dataset")
    provider.table_columns["ORPHAN_OBJ"] = ["Name", "Value", "SystemModstamp"]

    with pytest.raises(CortexConfigError) as exc_info:
        provider.get_schema_and_keys("test_project", "test_dataset", "ORPHAN_OBJ", is_cdc=True)

    assert "no primary keys and CDC is enabled" in str(exc_info.value)
    assert exc_info.value.hint is not None
    assert "keys: [...]" in exc_info.value.hint


def test_case_d_missing_id_without_cdc_succeeds():
    """Case D: Table missing 'Id' with is_cdc=False -> succeeds with empty PKs."""
    provider = SfdcMetadataProvider("test_project", "test_dataset")
    provider.table_columns["LOOKUP_TABLE"] = ["Code", "Description"]
    provider.table_column_types["LOOKUP_TABLE"] = {
        "Code": "STRING",
        "Description": "STRING",
    }

    cols, pks, types = provider.get_schema_and_keys(
        "test_project", "test_dataset", "LOOKUP_TABLE", is_cdc=False
    )

    assert cols == ["Code", "Description"]
    assert pks == []
    assert types == {"Code": "STRING", "Description": "STRING"}


def test_case_e_watermark_priority_fallbacks():
    """Case E: Watermark priority fallbacks (SystemModstamp vs LastModifiedDate)."""
    provider = SfdcMetadataProvider("test_project", "test_dataset")

    # Table 1: has SystemModstamp and LastModifiedDate -> chooses SystemModstamp
    provider.table_columns["T1"] = ["Id", "SystemModstamp", "LastModifiedDate"]
    assert provider.get_watermark_column("T1") == "SystemModstamp"

    # Table 2: has LastModifiedDate and CreatedDate -> chooses LastModifiedDate
    provider.table_columns["T2"] = ["Id", "LastModifiedDate", "CreatedDate"]
    assert provider.get_watermark_column("T2") == "LastModifiedDate"

    # Table 3: has CreatedDate only -> chooses CreatedDate
    provider.table_columns["T3"] = ["Id", "CreatedDate"]
    assert provider.get_watermark_column("T3") == "CreatedDate"

    # Table 4: has no timestamp columns -> returns None
    provider.table_columns["T4"] = ["Id", "Code"]
    assert provider.get_watermark_column("T4") is None


def test_get_schema_and_keys_and_watermark_column():
    """Verifies get_schema_and_keys and get_watermark_column return complete table metadata."""
    provider = SfdcMetadataProvider("test_project", "test_dataset")
    provider.table_columns["CASE"] = ["Id", "CaseNumber", "SystemModstamp"]
    provider.table_column_types["CASE"] = {
        "Id": "STRING",
        "CaseNumber": "STRING",
        "SystemModstamp": "TIMESTAMP",
    }

    cols, pks, col_types = provider.get_schema_and_keys(
        "test_project", "test_dataset", "Case", is_cdc=True
    )
    wm = provider.get_watermark_column("Case")

    assert cols == ["Id", "CaseNumber", "SystemModstamp"]
    assert pks == ["Id"]
    assert col_types == {
        "Id": "STRING",
        "CaseNumber": "STRING",
        "SystemModstamp": "TIMESTAMP",
    }
    assert wm == "SystemModstamp"


def test_on_demand_fetch_single_table():
    """Verifies on-demand fetch when table was not prefetched."""
    mock_client = mock.MagicMock(spec=bigquery.Client)
    lead_table = mock.MagicMock(spec=bigquery.Table)
    lead_table.schema = [
        bigquery.SchemaField("Id", "STRING"),
        bigquery.SchemaField("CreatedDate", "TIMESTAMP"),
    ]
    mock_client.get_table.return_value = lead_table

    provider = SfdcMetadataProvider("test_project", "test_dataset", client=mock_client)

    cols, pks, types = provider.get_schema_and_keys(
        "test_project", "test_dataset", "Lead", is_cdc=True
    )

    assert cols == ["Id", "CreatedDate"]
    assert pks == ["Id"]
    assert types == {"Id": "STRING", "CreatedDate": "TIMESTAMP"}
    assert provider.get_watermark_column("Lead") == "CreatedDate"
    assert mock_client.get_table.call_count == 1


def test_fetch_handles_google_api_error():
    """Verifies fetch() handles GoogleAPIError gracefully by logging a warning."""
    mock_client = mock.MagicMock(spec=bigquery.Client)
    mock_client.get_table.side_effect = google_exceptions.GoogleAPIError("API Error")

    provider = SfdcMetadataProvider(
        "test_project", "test_dataset", tables=["Account"], client=mock_client
    )

    # Should not raise, populates empty cache
    provider.fetch()
    assert provider.table_columns["ACCOUNT"] == []


def test_fetch_handles_not_found_error():
    """Verifies fetch() handles NotFound error gracefully by logging a warning."""
    mock_client = mock.MagicMock(spec=bigquery.Client)
    mock_client.get_table.side_effect = google_exceptions.NotFound("Table not found")

    provider = SfdcMetadataProvider(
        "test_project", "test_dataset", tables=["MissingTable"], client=mock_client
    )

    provider.fetch()
    assert provider.table_columns["MISSINGTABLE"] == []
    assert "MISSINGTABLE" in provider.missing_tables


def test_get_schema_and_keys_raises_descriptive_error_for_missing_table():
    """Verifies get_schema_and_keys raises descriptive CortexConfigError when table is missing."""
    mock_client = mock.MagicMock(spec=bigquery.Client)
    mock_client.get_table.side_effect = google_exceptions.NotFound("Table not found")

    provider = SfdcMetadataProvider(
        "test_project", "test_dataset", tables=["MissingTable"], client=mock_client
    )
    provider.fetch()

    with pytest.raises(CortexConfigError) as exc_info:
        provider.get_schema_and_keys("test_project", "test_dataset", "MissingTable")

    assert "does not exist in BigQuery dataset" in str(exc_info.value)
    assert "MissingTable" in str(exc_info.value)
    assert provider.get_watermark_column("MissingTable") is None


def test_client_lazy_initialization_via_bq_manager():
    """Verifies client property delegates to BigQueryManager centrally."""
    provider = SfdcMetadataProvider("test_project", "test_dataset")
    with mock.patch("common.clients.bq.bigquery.bigquery.Client") as mock_bq:
        client1 = provider.client
        client2 = provider.client
        assert client1 is client2
        assert mock_bq.call_count == 1

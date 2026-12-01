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

"""Unit tests for SeedTarget and SampleDataSeeder."""

from __future__ import annotations

import dataclasses
from unittest.mock import MagicMock, patch

import pytest

from common.errors import CortexGcpError
from common.services.sample_data_seeder import SampleDataSeeder, SeedTarget

SAMPLE_DATA_SUBFOLDER = "rel710"
SAMPLE_DATA_PREFIX = f"demo-sample-data/{SAMPLE_DATA_SUBFOLDER}"


@pytest.fixture(autouse=True)
def mock_gcp_clients():
    with patch("common.services.sample_data_seeder.bigquery.BigQueryManager"):
        yield


def test_seed_target_is_frozen_value_object() -> None:
    target = SeedTarget(
        gcs_subpath="sap/ecc",
        project_id="target-proj",
        dataset_id="sap_raw_ds",
        label="SAP",
    )
    assert dataclasses.is_dataclass(target)
    with pytest.raises(dataclasses.FrozenInstanceError):
        target.dataset_id = "mutated"  # type: ignore[misc]


def test_get_public_bucket_name() -> None:
    seeder = SampleDataSeeder("US", [])
    assert seeder._get_public_bucket_name("US") == "cortex-framework-public-us"
    assert seeder._get_public_bucket_name("us-central1") == "cortex-framework-public-us-central1"
    assert seeder._get_public_bucket_name("EU") == "cortex-framework-public-eu"


def test_seed_sample_data_missing_location_raises_error() -> None:
    seeder = SampleDataSeeder(
        None,
        [SeedTarget("sfdc", "target-proj", "sfdc_raw_ds", "SFDC")],
    )
    with pytest.raises(CortexGcpError, match="BigQuery location is not configured"):
        seeder.seed_sample_data()


@patch("common.services.sample_data_seeder.storage.StorageManager")
@patch("common.services.sample_data_seeder.bigquery.BigQueryManager")
def test_seed_sample_data_empty_targets_succeeds_without_gcp_calls(
    mock_bq_manager_class,
    mock_storage_manager_class,
) -> None:
    mock_storage_client = MagicMock()
    mock_storage_manager_class.return_value = mock_storage_client
    mock_bq_client = MagicMock()
    mock_bq_manager_class.return_value = mock_bq_client

    seeder = SampleDataSeeder("US", [])
    seeder.storage_client = mock_storage_client
    seeder.bq_client = mock_bq_client

    assert seeder.seed_sample_data() is True
    mock_storage_client.list_blobs.assert_not_called()
    mock_bq_client.load_table_from_parquet.assert_not_called()


@patch("common.services.sample_data_seeder.storage.StorageManager")
@patch("common.services.sample_data_seeder.bigquery.BigQueryManager")
def test_seed_sample_data_success(
    mock_bq_manager_class,
    mock_storage_manager_class,
) -> None:
    mock_storage_client = MagicMock()
    mock_storage_manager_class.return_value = mock_storage_client

    mock_blob1 = MagicMock()
    mock_blob1.name = f"{SAMPLE_DATA_PREFIX}/sap/ecc/kna1/00000000.parquet"
    mock_blob2 = MagicMock()
    mock_blob2.name = f"{SAMPLE_DATA_PREFIX}/sap/ecc/lfa1/00000000.parquet"

    def list_blobs_side_effect(bucket_name, prefix=None):
        del bucket_name
        if prefix == f"{SAMPLE_DATA_PREFIX}/sap/ecc/":
            return [mock_blob1, mock_blob2]
        return []

    mock_storage_client.list_blobs.side_effect = list_blobs_side_effect

    mock_bq_client = MagicMock()
    mock_bq_manager_class.return_value = mock_bq_client
    mock_bq_client.load_table_from_parquet.return_value = True

    seeder = SampleDataSeeder(
        "US",
        [
            SeedTarget(
                gcs_subpath="sap/ecc",
                project_id="target-proj",
                dataset_id="sap_raw_ds",
                label="SAP",
            )
        ],
    )
    seeder.storage_client = mock_storage_client
    seeder.bq_client = mock_bq_client

    result = seeder.seed_sample_data()

    assert result is True
    mock_storage_client.list_blobs.assert_called_once_with(
        "cortex-framework-public-us", prefix=f"{SAMPLE_DATA_PREFIX}/sap/ecc/"
    )
    assert mock_bq_client.load_table_from_parquet.call_count == 2
    mock_bq_client.load_table_from_parquet.assert_any_call(
        project_id="target-proj",
        dataset_id="sap_raw_ds",
        table_id="kna1",
        gcs_uris=[f"gs://cortex-framework-public-us/{SAMPLE_DATA_PREFIX}/sap/ecc/kna1/*.parquet"],
        write_disposition="WRITE_TRUNCATE",
    )


@patch("common.services.sample_data_seeder.storage.StorageManager")
@patch("common.services.sample_data_seeder.bigquery.BigQueryManager")
def test_seed_sample_data_multiple_distinct_targets_success(
    mock_bq_manager_class,
    mock_storage_manager_class,
) -> None:
    mock_storage_client = MagicMock()
    mock_storage_manager_class.return_value = mock_storage_client

    mock_blob1 = MagicMock()
    mock_blob1.name = f"{SAMPLE_DATA_PREFIX}/sfdc/CurrencyType/000000000000.parquet"
    mock_blob2 = MagicMock()
    mock_blob2.name = f"{SAMPLE_DATA_PREFIX}/sfdc/User/000000000000.parquet"
    mock_storage_client.list_blobs.return_value = [mock_blob1, mock_blob2]

    mock_bq_client = MagicMock()
    mock_bq_manager_class.return_value = mock_bq_client
    mock_bq_client.load_table_from_parquet.return_value = True

    seeder = SampleDataSeeder(
        "US",
        [
            SeedTarget("sfdc", "target-proj", "sfdc_raw_ds", "SFDC"),
            SeedTarget("/sfdc/", "target-proj", "sfdc_raw_ds_2", "SFDC"),
        ],
    )
    seeder.storage_client = mock_storage_client
    seeder.bq_client = mock_bq_client

    result = seeder.seed_sample_data()

    assert result is True
    assert mock_storage_client.list_blobs.call_count == 2
    assert mock_bq_client.load_table_from_parquet.call_count == 4
    loaded_datasets = {
        call.kwargs["dataset_id"] for call in mock_bq_client.load_table_from_parquet.call_args_list
    }
    assert loaded_datasets == {"sfdc_raw_ds", "sfdc_raw_ds_2"}
    mock_bq_client.load_table_from_parquet.assert_any_call(
        project_id="target-proj",
        dataset_id="sfdc_raw_ds",
        table_id="CurrencyType",
        gcs_uris=[
            f"gs://cortex-framework-public-us/{SAMPLE_DATA_PREFIX}/sfdc/CurrencyType/*.parquet"
        ],
        write_disposition="WRITE_TRUNCATE",
    )
    mock_bq_client.load_table_from_parquet.assert_any_call(
        project_id="target-proj",
        dataset_id="sfdc_raw_ds_2",
        table_id="CurrencyType",
        gcs_uris=[
            f"gs://cortex-framework-public-us/{SAMPLE_DATA_PREFIX}/sfdc/CurrencyType/*.parquet"
        ],
        write_disposition="WRITE_TRUNCATE",
    )


@patch("common.services.sample_data_seeder.storage.StorageManager")
@patch("common.services.sample_data_seeder.bigquery.BigQueryManager")
def test_seed_sample_data_idempotent_duplicate_dataset(
    mock_bq_manager_class,
    mock_storage_manager_class,
) -> None:
    mock_storage_client = MagicMock()
    mock_storage_manager_class.return_value = mock_storage_client

    mock_blob1 = MagicMock()
    mock_blob1.name = f"{SAMPLE_DATA_PREFIX}/sap/ecc/kna1/00000000.parquet"
    mock_storage_client.list_blobs.return_value = [mock_blob1]

    mock_bq_client = MagicMock()
    mock_bq_manager_class.return_value = mock_bq_client
    mock_bq_client.load_table_from_parquet.return_value = True

    seeder = SampleDataSeeder(
        "US",
        [
            SeedTarget("sap/ecc", "target-proj", "sap_raw_ds", "SAP"),
            SeedTarget("sap/ecc", "target-proj", "sap_raw_ds", "SAP"),
        ],
    )
    seeder.storage_client = mock_storage_client
    seeder.bq_client = mock_bq_client

    result = seeder.seed_sample_data()

    assert result is True
    assert mock_bq_client.load_table_from_parquet.call_count == 1


@patch("common.services.sample_data_seeder.storage.StorageManager")
def test_seed_sample_data_incomplete_target_returns_false(
    mock_storage_manager_class,
) -> None:
    mock_storage_client = MagicMock()
    mock_storage_manager_class.return_value = mock_storage_client

    seeder = SampleDataSeeder(
        "US",
        [SeedTarget("sap/ecc", "", "sap_raw_ds", "SAP")],
    )
    seeder.storage_client = mock_storage_client
    assert seeder.seed_sample_data() is False
    mock_storage_client.list_blobs.assert_not_called()


@patch("common.services.sample_data_seeder.storage.StorageManager")
def test_seed_sample_data_missing_bucket_raises_error(
    mock_storage_manager_class,
) -> None:
    mock_storage_client = MagicMock()
    mock_storage_manager_class.return_value = mock_storage_client
    mock_storage_client.list_blobs.side_effect = Exception("Bucket not found")

    seeder = SampleDataSeeder(
        "US",
        [SeedTarget("sap/ecc", "target-proj", "sap_raw_ds", "SAP")],
    )
    seeder.storage_client = mock_storage_client

    with pytest.raises(CortexGcpError) as exc_info:
        seeder.seed_sample_data()

    assert "Failed to access sample data in bucket 'cortex-framework-public-us'" in str(
        exc_info.value
    )


@patch("common.services.sample_data_seeder.storage.StorageManager")
def test_seed_sample_data_no_content_raises_error(
    mock_storage_manager_class,
) -> None:
    mock_storage_client = MagicMock()
    mock_storage_manager_class.return_value = mock_storage_client
    mock_storage_client.list_blobs.return_value = []

    seeder = SampleDataSeeder(
        "US",
        [SeedTarget("sap/ecc", "target-proj", "sap_raw_ds", "SAP")],
    )
    seeder.storage_client = mock_storage_client

    with pytest.raises(CortexGcpError) as exc_info:
        seeder.seed_sample_data()

    assert "No sample data found in bucket 'cortex-framework-public-us'" in str(exc_info.value)


@patch("common.services.sample_data_seeder.storage.StorageManager")
@patch("common.services.sample_data_seeder.bigquery.BigQueryManager")
def test_seed_sample_data_failure_bq_load(
    mock_bq_manager_class,
    mock_storage_manager_class,
) -> None:
    mock_storage_client = MagicMock()
    mock_storage_manager_class.return_value = mock_storage_client

    mock_blob = MagicMock()
    mock_blob.name = f"{SAMPLE_DATA_PREFIX}/sap/ecc/kna1/00000000.parquet"
    mock_storage_client.list_blobs.return_value = [mock_blob]

    mock_bq_client = MagicMock()
    mock_bq_manager_class.return_value = mock_bq_client
    mock_bq_client.load_table_from_parquet.return_value = False

    seeder = SampleDataSeeder(
        "US",
        [SeedTarget("sap/ecc", "target-proj", "sap_raw_ds", "SAP")],
    )
    seeder.storage_client = mock_storage_client
    seeder.bq_client = mock_bq_client

    result = seeder.seed_sample_data()

    assert result is False
    mock_bq_client.load_table_from_parquet.assert_called_once()


def test_extract_table_names() -> None:
    seeder = SampleDataSeeder("US", [])

    blob1 = MagicMock()
    blob1.name = f"{SAMPLE_DATA_PREFIX}/sap/s4/kna1/00000.parquet"
    blob2 = MagicMock()
    blob2.name = f"{SAMPLE_DATA_PREFIX}/sap/s4/lfa1/00000.parquet"
    blob3 = MagicMock()
    blob3.name = f"{SAMPLE_DATA_PREFIX}/sap/s4/kna1/00001.parquet"
    blob4 = MagicMock()
    blob4.name = f"{SAMPLE_DATA_PREFIX}/sap/s4/somefile.parquet"

    blobs = [blob1, blob2, blob3, blob4]

    result = seeder._extract_table_names(blobs, prefix=f"{SAMPLE_DATA_PREFIX}/sap/s4")

    assert result == ["kna1", "lfa1"]


def test_storage_manager_list_blobs_delegates_to_gcs_client() -> None:
    from common.clients.storage import StorageManager

    raw_gcs_client = MagicMock()
    raw_gcs_client.list_blobs.return_value = ["blob_a"]

    manager = StorageManager(client=raw_gcs_client)
    res = manager.list_blobs("my-bucket", prefix=f"{SAMPLE_DATA_PREFIX}/sap/")

    assert res == ["blob_a"]
    raw_gcs_client.list_blobs.assert_called_once_with(
        "my-bucket",
        prefix=f"{SAMPLE_DATA_PREFIX}/sap/",
    )


def test_sample_data_seeder_enforces_trailing_slash_prefix_and_ignores_sibling_sap_cdc() -> None:
    from common.clients.storage import StorageManager

    raw_gcs_client = MagicMock()

    sap_blob = MagicMock()
    sap_blob.name = f"{SAMPLE_DATA_PREFIX}/sap/kna1/00000.parquet"
    sibling_cdc_blob = MagicMock()
    sibling_cdc_blob.name = f"{SAMPLE_DATA_PREFIX}/sap_cdc/vbak/00000.parquet"
    other_blob = MagicMock()
    other_blob.name = f"{SAMPLE_DATA_PREFIX}/sfdc/Account/00000.parquet"

    raw_gcs_client.list_blobs.return_value = [sap_blob, sibling_cdc_blob, other_blob]
    storage_mgr = StorageManager(client=raw_gcs_client)

    mock_bq_client = MagicMock()
    mock_bq_client.load_table_from_parquet.return_value = True

    seeder = SampleDataSeeder(
        "US",
        [SeedTarget(gcs_subpath="sap", project_id="p", dataset_id="sap_raw", label="SAP")],
    )
    seeder.storage_client = storage_mgr
    seeder.bq_client = mock_bq_client

    assert seeder.seed_sample_data() is True
    raw_gcs_client.list_blobs.assert_called_once_with(
        "cortex-framework-public-us",
        prefix=f"{SAMPLE_DATA_PREFIX}/sap/",
    )
    mock_bq_client.load_table_from_parquet.assert_called_once_with(
        project_id="p",
        dataset_id="sap_raw",
        table_id="kna1",
        gcs_uris=[f"gs://cortex-framework-public-us/{SAMPLE_DATA_PREFIX}/sap/kna1/*.parquet"],
        write_disposition="WRITE_TRUNCATE",
    )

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

from unittest.mock import MagicMock, patch

import pytest
from google.api_core.exceptions import NotFound
from google.cloud import bigquery

from common.clients.bq.bigquery import BigQueryManager
from common.clients.bq.model import TableInfo


def test_get_dataset_exists():
    mock_client = MagicMock(spec=bigquery.Client)
    mock_dataset = MagicMock(spec=bigquery.Dataset)
    mock_client.get_dataset.return_value = mock_dataset

    bq_client = BigQueryManager(clients={"proj1": mock_client})
    result = bq_client.get_dataset(project_id="proj1", dataset_id="ds1")
    assert result == mock_dataset
    mock_client.get_dataset.assert_called_once_with("proj1.ds1")


def test_get_dataset_not_found():
    mock_client = MagicMock(spec=bigquery.Client)
    mock_client.get_dataset.side_effect = NotFound("Dataset not found")

    bq_client = BigQueryManager(clients={"proj1": mock_client})
    result = bq_client.get_dataset(project_id="proj1", dataset_id="ds1")
    assert result is None
    mock_client.get_dataset.assert_called_once_with("proj1.ds1")


def test_get_dataset_exception():
    mock_client = MagicMock(spec=bigquery.Client)
    mock_client.get_dataset.side_effect = Exception("Generic error")

    bq_client = BigQueryManager(clients={"proj1": mock_client})
    with pytest.raises(Exception) as excinfo:
        bq_client.get_dataset(project_id="proj1", dataset_id="ds1")
    assert "Generic error" in str(excinfo.value)


# -- Tests for list_dataset_tables --


def test_list_dataset_tables_success():
    mock_client = MagicMock(spec=bigquery.Client)

    mock_item1 = MagicMock()
    mock_item1.table_id = "table_1"
    mock_item1.labels = {"key1": "val1"}

    mock_item2 = MagicMock()
    mock_item2.table_id = "table_2"
    mock_item2.labels = {"key2": "val2"}

    mock_client.list_tables.return_value = [mock_item1, mock_item2]

    bq_client = BigQueryManager(clients={"proj1": mock_client})
    result = bq_client.list_dataset_tables(project_id="proj1", dataset_id="ds1")

    assert len(result) == 2
    assert result[0] == TableInfo(id="table_1", dataset_id="ds1", labels={"key1": "val1"})
    assert result[1] == TableInfo(id="table_2", dataset_id="ds1", labels={"key2": "val2"})

    mock_client.list_tables.assert_called_once_with(
        "proj1.ds1", retry=bq_client._bigquery_read_retry
    )


def test_list_dataset_tables_list_error():
    mock_client = MagicMock(spec=bigquery.Client)
    mock_client.list_tables.side_effect = Exception("API error")

    bq_client = BigQueryManager(clients={"proj1": mock_client})
    from common.clients.model import exception as exceptions

    with pytest.raises(exceptions.FailedOperationError) as excinfo:
        bq_client.list_dataset_tables(project_id="proj1", dataset_id="ds1")
    assert "Failed to list bigquery tables in proj1.ds1" in str(excinfo.value)


def test_list_dataset_tables_missing_labels():
    mock_client = MagicMock(spec=bigquery.Client)

    mock_item1 = MagicMock()
    mock_item1.table_id = "table_1"
    mock_item1.labels = {"key1": "val1"}

    mock_item2 = MagicMock()
    mock_item2.table_id = "table_2"
    mock_item2.labels = None

    mock_client.list_tables.return_value = [mock_item1, mock_item2]

    bq_client = BigQueryManager(clients={"proj1": mock_client})
    result = bq_client.list_dataset_tables(project_id="proj1", dataset_id="ds1")

    assert len(result) == 2
    assert result[0] == TableInfo(id="table_1", dataset_id="ds1", labels={"key1": "val1"})
    assert result[1] == TableInfo(id="table_2", dataset_id="ds1", labels={})


def test_get_client_creates_and_caches_client():
    """Verifies get_client lazily creates and caches client by project ID."""
    with patch("common.clients.bq.bigquery.bigquery.Client") as mock_bq:
        bq_manager = BigQueryManager()
        client1 = bq_manager.get_client("proj-a")
        client2 = bq_manager.get_client("proj-a")
        assert client1 is client2
        assert mock_bq.call_count == 1
        # Backward compatibility alias
        assert bq_manager._get_client("proj-a") is client1

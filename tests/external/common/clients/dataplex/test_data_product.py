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

import concurrent.futures
import logging
import threading
import time
from unittest.mock import MagicMock, patch

import pytest
from google.api_core import exceptions as google_exceptions
from google.api_core.future import polling as future_polling
from google.cloud import dataplex_v1 as dataplex

from common.clients.dataplex.data_product import DataProductClient
from common.clients.dataplex.model import (
    BigQueryAssetLinks,
    BigQueryTableInfo,
    DataAssetInfo,
    DataProduct,
    DataProductInfo,
)
from common.clients.model.exception import (
    AlreadyExistsError,
    FailedOperationError,
    FailedPreconditionError,
    IllegalArgumentError,
    NotFoundError,
    ResourceQuotaExceededError,
)


@pytest.fixture
def mock_dataplex_client():
    return MagicMock(spec=dataplex.DataProductServiceClient)


def test_init_with_client(mock_dataplex_client):
    client = DataProductClient(project_id="test-proj", dataplex_client=mock_dataplex_client)
    assert client._project_id == "test-proj"
    assert client._client == mock_dataplex_client


def test_init_default_client():
    with patch(
        "common.clients.dataplex.data_product.dataplex.DataProductServiceClient"
    ) as mock_class:
        mock_instance = MagicMock()
        mock_class.return_value = mock_instance

        client = DataProductClient(project_id="test-proj")
        assert client._project_id == "test-proj"
        assert client._client == mock_instance
        mock_class.assert_called_once()


def test_get_data_product(mock_dataplex_client):
    # Mock get_data_product response
    mock_product = MagicMock()
    mock_product.name = "projects/test-proj/locations/us-central1/dataProducts/dp1"
    mock_product.display_name = "Data Product 1"
    mock_product.owner_emails = ["owner1@test.com"]
    mock_product.description = "Description 1"
    mock_product.labels = {"key": "val"}
    mock_dataplex_client.get_data_product.return_value = mock_product

    # Mock list_data_assets response
    mock_asset1 = MagicMock()
    mock_asset1.name = "projects/test-proj/locations/us-central1/dataProducts/dp1/dataAssets/asset1"
    mock_asset1.resource = "projects/linked-proj/datasets/linked-ds1"

    mock_asset2 = MagicMock()
    mock_asset2.name = "projects/test-proj/locations/us-central1/dataProducts/dp1/dataAssets/asset2"
    mock_asset2.resource = "projects/linked-proj/datasets/linked-ds2"

    mock_dataplex_client.list_data_assets.return_value = [mock_asset1, mock_asset2]

    client = DataProductClient(project_id="test-proj", dataplex_client=mock_dataplex_client)
    result = client.get_data_product(location="us-central1", data_product_id="dp1")

    # Check get_data_product request
    mock_dataplex_client.get_data_product.assert_called_once()
    call_args_product = mock_dataplex_client.get_data_product.call_args[1]["request"]
    assert isinstance(call_args_product, dataplex.GetDataProductRequest)
    assert call_args_product.name == "projects/test-proj/locations/us-central1/dataProducts/dp1"

    # Check list_data_assets request
    mock_dataplex_client.list_data_assets.assert_called_once()
    call_args_assets = mock_dataplex_client.list_data_assets.call_args[1]["request"]
    assert isinstance(call_args_assets, dataplex.ListDataAssetsRequest)
    assert call_args_assets.parent == "projects/test-proj/locations/us-central1/dataProducts/dp1"

    # Check output DataProduct structure
    expected_product_info = DataProductInfo(
        id="dp1",
        project_id="test-proj",
        location="us-central1",
        display_name="Data Product 1",
        owner_emails=("owner1@test.com",),
        description="Description 1",
        labels={"key": "val"},
    )
    expected_data_assets = [
        DataAssetInfo(
            id="asset1",
            resource_name="projects/test-proj/locations/us-central1/dataProducts/dp1/dataAssets/asset1",
            linked_resource="projects/linked-proj/datasets/linked-ds1",
        ),
        DataAssetInfo(
            id="asset2",
            resource_name="projects/test-proj/locations/us-central1/dataProducts/dp1/dataAssets/asset2",
            linked_resource="projects/linked-proj/datasets/linked-ds2",
        ),
    ]

    assert result.data_product_info == expected_product_info
    assert list(result.data_assets) == expected_data_assets


def test_get_data_product_not_found(mock_dataplex_client):
    mock_dataplex_client.get_data_product.side_effect = google_exceptions.NotFound("Not found")

    client = DataProductClient(project_id="test-proj", dataplex_client=mock_dataplex_client)
    with pytest.raises(NotFoundError):
        client.get_data_product(location="us-central1", data_product_id="dp1")


def test_get_data_product_list_assets_quota_exceeded(mock_dataplex_client):
    mock_product = MagicMock()
    mock_product.name = "projects/test-proj/locations/us-central1/dataProducts/dp1"
    mock_product.display_name = "Data Product 1"
    mock_product.owner_emails = ["owner1@test.com"]
    mock_product.description = "Description 1"
    mock_product.labels = {"key": "val"}
    mock_dataplex_client.get_data_product.return_value = mock_product

    mock_dataplex_client.list_data_assets.side_effect = google_exceptions.ResourceExhausted(
        "Quota exceeded"
    )

    client = DataProductClient(project_id="test-proj", dataplex_client=mock_dataplex_client)
    with pytest.raises(ResourceQuotaExceededError) as exc_info:
        client.get_data_product(location="us-central1", data_product_id="dp1")
    assert "listing data assets" in str(exc_info.value)


def test_get_data_product_list_assets_failed_operation(mock_dataplex_client):
    mock_product = MagicMock()
    mock_product.name = "projects/test-proj/locations/us-central1/dataProducts/dp1"
    mock_dataplex_client.get_data_product.return_value = mock_product

    mock_dataplex_client.list_data_assets.side_effect = google_exceptions.GoogleAPICallError(
        "Internal error"
    )

    client = DataProductClient(project_id="test-proj", dataplex_client=mock_dataplex_client)
    with pytest.raises(FailedOperationError) as exc_info:
        client.get_data_product(location="us-central1", data_product_id="dp1")
    assert "list data assets for data product" in str(exc_info.value)


def test_create_data_product_success(mock_dataplex_client):
    # Mock Create operation LRO
    mock_operation = MagicMock()
    mock_created_product = MagicMock()
    mock_created_product.name = "projects/test-proj/locations/us-central1/dataProducts/dp1"
    mock_created_product.display_name = "Data Product 1"
    mock_created_product.owner_emails = ["owner1@test.com"]
    mock_created_product.description = "Description 1"
    mock_created_product.labels = {
        "cortex_framework_created": "true",
    }
    mock_operation.result.return_value = mock_created_product
    mock_dataplex_client.create_data_product.return_value = mock_operation

    client = DataProductClient(project_id="test-proj", dataplex_client=mock_dataplex_client)

    input_info = DataProductInfo(
        id="dp1",
        project_id="test-proj",
        location="us-central1",
        display_name="Data Product 1",
        owner_emails=("owner1@test.com",),
        description="Description 1",
    )

    result = client.create_data_product(data_product_info=input_info)

    # Check create_data_product request
    mock_dataplex_client.create_data_product.assert_called_once()
    call_args = mock_dataplex_client.create_data_product.call_args[1]["request"]
    assert isinstance(call_args, dataplex.CreateDataProductRequest)
    assert call_args.parent == "projects/test-proj/locations/us-central1"
    assert call_args.data_product_id == "dp1"
    assert call_args.data_product.display_name == "Data Product 1"
    assert call_args.data_product.description == "Description 1"
    assert call_args.data_product.owner_emails == ["owner1@test.com"]
    assert call_args.data_product.labels == {
        "cortex_framework_created": "true",
    }

    # Check returned result
    expected_info = DataProductInfo(
        id="dp1",
        project_id="test-proj",
        location="us-central1",
        display_name="Data Product 1",
        owner_emails=("owner1@test.com",),
        description="Description 1",
        labels={
            "cortex-framework-created": "true",
        },
    )
    assert result.data_product_info == expected_info
    assert list(result.data_assets) == []


def test_create_data_product_already_exists(mock_dataplex_client):
    mock_dataplex_client.create_data_product.side_effect = google_exceptions.AlreadyExists(
        "Already exists"
    )

    client = DataProductClient(project_id="test-proj", dataplex_client=mock_dataplex_client)

    input_info = DataProductInfo(
        id="dp1",
        project_id="test-proj",
        location="us-central1",
        display_name="Data Product 1",
        owner_emails=("owner1@test.com",),
        description="Description 1",
    )

    with pytest.raises(AlreadyExistsError):
        client.create_data_product(data_product_info=input_info)


def test_create_data_product_with_linked_assets_default_project(mock_dataplex_client):
    # Mock Create operation LRO for data product
    mock_product_operation = MagicMock()
    mock_created_product = MagicMock()
    mock_created_product.name = "projects/test-proj/locations/us-central1/dataProducts/dp1"
    mock_created_product.display_name = "Data Product 1"
    mock_created_product.owner_emails = ["owner1@test.com"]
    mock_created_product.description = "Description 1"
    mock_created_product.labels = {
        "cortex_framework_created": "true",
    }
    mock_product_operation.result.return_value = mock_created_product
    mock_dataplex_client.create_data_product.return_value = mock_product_operation

    # Mock Create operation LRO for data assets using side effect
    def create_data_asset_side_effect(request, **kwargs):
        mock_op = MagicMock()
        mock_asset = MagicMock()
        # The ID will be the last element of the resource URI
        asset_id = request.data_asset.resource.split("/")[-1]
        mock_asset.name = f"{request.parent}/dataAssets/{asset_id}"
        mock_asset.resource = request.data_asset.resource
        mock_op.result.return_value = mock_asset
        return mock_op

    mock_dataplex_client.create_data_asset.side_effect = create_data_asset_side_effect

    client = DataProductClient(project_id="test-proj", dataplex_client=mock_dataplex_client)

    input_info = DataProductInfo(
        id="dp1",
        project_id="test-proj",
        location="us-central1",
        display_name="Data Product 1",
        owner_emails=("owner1@test.com",),
        description="Description 1",
    )

    asset_links = BigQueryAssetLinks(
        dataset_ids=("ds1",),
        table_infos=(BigQueryTableInfo(dataset_id="ds2", table_id="t2"),),
    )

    result = client.create_data_product(
        data_product_info=input_info,
        bigquery_asset_links=asset_links,
    )

    # Check create_data_product request
    mock_dataplex_client.create_data_product.assert_called_once()

    # Check create_data_asset requests
    assert mock_dataplex_client.create_data_asset.call_count == 2
    calls = mock_dataplex_client.create_data_asset.call_args_list

    # Extract request arguments
    requested_assets = [call[1]["request"].data_asset.resource for call in calls]
    expected_resources = {
        "//bigquery.googleapis.com/projects/test-proj/datasets/ds1",
        "//bigquery.googleapis.com/projects/test-proj/datasets/ds2/tables/t2",
    }
    assert set(requested_assets) == expected_resources

    # Check returned result
    expected_info = DataProductInfo(
        id="dp1",
        project_id="test-proj",
        location="us-central1",
        display_name="Data Product 1",
        owner_emails=("owner1@test.com",),
        description="Description 1",
        labels={
            "cortex-framework-created": "true",
        },
    )
    assert result.data_product_info == expected_info

    expected_assets = [
        DataAssetInfo(
            id="ds1",
            resource_name="projects/test-proj/locations/us-central1/dataProducts/dp1/dataAssets/ds1",
            linked_resource="//bigquery.googleapis.com/projects/test-proj/datasets/ds1",
        ),
        DataAssetInfo(
            id="t2",
            resource_name="projects/test-proj/locations/us-central1/dataProducts/dp1/dataAssets/t2",
            linked_resource="//bigquery.googleapis.com/projects/test-proj/datasets/ds2/tables/t2",
        ),
    ]
    assert len(result.data_assets) == 2
    assert set(result.data_assets) == set(expected_assets)


def test_create_data_product_with_linked_assets_custom_project(mock_dataplex_client):
    # Mock Create operation LRO for data product
    mock_product_operation = MagicMock()
    mock_created_product = MagicMock()
    mock_created_product.name = "projects/test-proj/locations/us-central1/dataProducts/dp1"
    mock_created_product.display_name = "Data Product 1"
    mock_created_product.owner_emails = ["owner1@test.com"]
    mock_created_product.description = "Description 1"
    mock_created_product.labels = {
        "cortex_framework_created": "true",
    }
    mock_product_operation.result.return_value = mock_created_product
    mock_dataplex_client.create_data_product.return_value = mock_product_operation

    # Mock Create operation LRO for data assets using side effect
    def create_data_asset_side_effect(request, **kwargs):
        mock_op = MagicMock()
        mock_asset = MagicMock()
        asset_id = request.data_asset.resource.split("/")[-1]
        mock_asset.name = f"{request.parent}/dataAssets/{asset_id}"
        mock_asset.resource = request.data_asset.resource
        mock_op.result.return_value = mock_asset
        return mock_op

    mock_dataplex_client.create_data_asset.side_effect = create_data_asset_side_effect

    client = DataProductClient(project_id="test-proj", dataplex_client=mock_dataplex_client)

    input_info = DataProductInfo(
        id="dp1",
        project_id="test-proj",
        location="us-central1",
        display_name="Data Product 1",
        owner_emails=("owner1@test.com",),
        description="Description 1",
    )

    asset_links = BigQueryAssetLinks(
        dataset_ids=("ds1",),
        table_infos=(BigQueryTableInfo(dataset_id="ds2", table_id="t2"),),
        bigquery_project_id="custom-bq-proj",
    )

    result = client.create_data_product(
        data_product_info=input_info,
        bigquery_asset_links=asset_links,
    )

    # Check create_data_product request
    mock_dataplex_client.create_data_product.assert_called_once()

    # Check create_data_asset requests
    assert mock_dataplex_client.create_data_asset.call_count == 2
    calls = mock_dataplex_client.create_data_asset.call_args_list

    # Extract request arguments
    requested_assets = [call[1]["request"].data_asset.resource for call in calls]
    expected_resources = {
        "//bigquery.googleapis.com/projects/custom-bq-proj/datasets/ds1",
        "//bigquery.googleapis.com/projects/custom-bq-proj/datasets/ds2/tables/t2",
    }
    assert set(requested_assets) == expected_resources

    # Check returned result
    expected_info = DataProductInfo(
        id="dp1",
        project_id="test-proj",
        location="us-central1",
        display_name="Data Product 1",
        owner_emails=("owner1@test.com",),
        description="Description 1",
        labels={
            "cortex-framework-created": "true",
        },
    )
    assert result.data_product_info == expected_info

    expected_assets = [
        DataAssetInfo(
            id="ds1",
            resource_name="projects/test-proj/locations/us-central1/dataProducts/dp1/dataAssets/ds1",
            linked_resource="//bigquery.googleapis.com/projects/custom-bq-proj/datasets/ds1",
        ),
        DataAssetInfo(
            id="t2",
            resource_name="projects/test-proj/locations/us-central1/dataProducts/dp1/dataAssets/t2",
            linked_resource="//bigquery.googleapis.com/projects/custom-bq-proj/datasets/ds2/tables/t2",
        ),
    ]
    assert len(result.data_assets) == 2
    assert set(result.data_assets) == set(expected_assets)


def test_is_managed_data_product_true(mock_dataplex_client):
    info = DataProductInfo(
        id="dp1",
        project_id="proj",
        location="loc",
        display_name="DP1",
        owner_emails=(),
        labels={"cortex_framework_created": "true"},
    )
    dp = DataProduct(data_product_info=info)
    client = DataProductClient(project_id="proj", dataplex_client=mock_dataplex_client)
    assert client.is_managed_data_product(dp) is True


def test_is_managed_data_product_false_missing_created_label(mock_dataplex_client):
    info = DataProductInfo(
        id="dp1",
        project_id="proj",
        location="loc",
        display_name="DP1",
        owner_emails=(),
        labels={},
    )
    dp = DataProduct(data_product_info=info)
    client = DataProductClient(project_id="proj", dataplex_client=mock_dataplex_client)
    assert client.is_managed_data_product(dp) is False


def test_is_managed_data_product_false_when_created_label_not_true(mock_dataplex_client):
    info = DataProductInfo(
        id="dp1",
        project_id="proj",
        location="loc",
        display_name="DP1",
        owner_emails=(),
        labels={"cortex_framework_created": "false"},
    )
    dp = DataProduct(data_product_info=info)
    client = DataProductClient(project_id="proj", dataplex_client=mock_dataplex_client)
    assert client.is_managed_data_product(dp) is False


def test_is_managed_data_product_no_info_raises(mock_dataplex_client):
    dp = DataProduct(data_product_info=None)
    client = DataProductClient(project_id="proj", dataplex_client=mock_dataplex_client)
    with pytest.raises(IllegalArgumentError):
        client.is_managed_data_product(dp)


def test_update_data_product_success(mock_dataplex_client):
    client = DataProductClient(project_id="test-proj", dataplex_client=mock_dataplex_client)

    # 1. Existing data product returned by get_data_product
    existing_info = DataProductInfo(
        id="dp1",
        project_id="test-proj",
        location="us-central1",
        display_name="Data Product 1",
        owner_emails=("owner1@test.com",),
        labels={"cortex_framework_created": "true"},
    )
    existing_assets = (
        DataAssetInfo(
            id="ds1",
            resource_name="projects/test-proj/locations/us-central1/dataProducts/dp1/dataAssets/ds1",
            linked_resource="//bigquery.googleapis.com/projects/test-proj/datasets/ds1",
        ),
        DataAssetInfo(
            id="t2",
            resource_name="projects/test-proj/locations/us-central1/dataProducts/dp1/dataAssets/t2",
            linked_resource="//bigquery.googleapis.com/projects/test-proj/datasets/ds2/tables/t2",
        ),
    )
    existing_dp = DataProduct(data_product_info=existing_info, data_assets=existing_assets)

    # Mock get_data_product on the client
    client.get_data_product = MagicMock(return_value=existing_dp)

    # 2. Mock Dataplex client response for update_data_product
    mock_op_product = MagicMock()
    mock_updated_product = MagicMock()
    mock_updated_product.name = "projects/test-proj/locations/us-central1/dataProducts/dp1"
    mock_updated_product.display_name = "Data Product 1 Updated"
    mock_updated_product.owner_emails = ["owner1@test.com"]
    mock_updated_product.description = "Description 1 Updated"
    mock_updated_product.labels = {
        "cortex_framework_created": "true",
    }
    mock_op_product.result.return_value = mock_updated_product
    mock_dataplex_client.update_data_product.return_value = mock_op_product

    # Mock Dataplex client response for create_data_asset
    mock_op_create = MagicMock()
    mock_created_asset = MagicMock()
    mock_created_asset.name = (
        "projects/test-proj/locations/us-central1/dataProducts/dp1/dataAssets/t3"
    )
    mock_created_asset.resource = (
        "//bigquery.googleapis.com/projects/test-proj/datasets/ds3/tables/t3"
    )
    mock_op_create.result.return_value = mock_created_asset
    mock_dataplex_client.create_data_asset.return_value = mock_op_create

    # Mock Dataplex client response for delete_data_asset
    mock_op_delete = MagicMock()
    mock_dataplex_client.delete_data_asset.return_value = mock_op_delete

    # Input to update
    input_info = DataProductInfo(
        id="dp1",
        project_id="test-proj",
        location="us-central1",
        display_name="Data Product 1 Updated",
        owner_emails=("owner1@test.com",),
        description="Description 1 Updated",
    )

    asset_links = BigQueryAssetLinks(
        dataset_ids=("ds1",),  # existing dataset, will be kept
        table_infos=(BigQueryTableInfo(dataset_id="ds3", table_id="t3"),),
        # new table, will be created
    )

    # Execute
    result = client.update_data_product(
        data_product_info=input_info,
        bigquery_asset_links=asset_links,
    )

    # Assertions
    client.get_data_product.assert_called_once_with("us-central1", "dp1")

    # Check update_data_product request
    mock_dataplex_client.update_data_product.assert_called_once()
    call_args_update = mock_dataplex_client.update_data_product.call_args[1]["request"]
    assert isinstance(call_args_update, dataplex.UpdateDataProductRequest)
    assert (
        call_args_update.data_product.name
        == "projects/test-proj/locations/us-central1/dataProducts/dp1"
    )
    assert call_args_update.data_product.display_name == "Data Product 1 Updated"
    assert call_args_update.data_product.description == "Description 1 Updated"
    expected_mask_paths = {"display_name", "description", "owner_emails", "labels"}
    assert set(call_args_update.update_mask.paths) == expected_mask_paths
    assert len(call_args_update.update_mask.paths) == len(expected_mask_paths)
    assert call_args_update.update_mask.IsValidForDescriptor(dataplex.DataProduct.pb().DESCRIPTOR)
    assert list(call_args_update.data_product.owner_emails) == ["owner1@test.com"]
    assert dict(call_args_update.data_product.labels) == {
        "cortex_framework_created": "true",
    }

    # Check delete_data_asset request (should delete t2 since it is not in asset_links)
    mock_dataplex_client.delete_data_asset.assert_called_once()
    call_args_delete = mock_dataplex_client.delete_data_asset.call_args[1]["request"]
    assert isinstance(call_args_delete, dataplex.DeleteDataAssetRequest)
    assert (
        call_args_delete.name
        == "projects/test-proj/locations/us-central1/dataProducts/dp1/dataAssets/t2"
    )

    # Check create_data_asset request (should create t3)
    mock_dataplex_client.create_data_asset.assert_called_once()
    call_args_create = mock_dataplex_client.create_data_asset.call_args[1]["request"]
    assert isinstance(call_args_create, dataplex.CreateDataAssetRequest)
    assert call_args_create.parent == "projects/test-proj/locations/us-central1/dataProducts/dp1"
    assert (
        call_args_create.data_asset.resource
        == "//bigquery.googleapis.com/projects/test-proj/datasets/ds3/tables/t3"
    )

    # Check final returned product
    expected_info = DataProductInfo(
        id="dp1",
        project_id="test-proj",
        location="us-central1",
        display_name="Data Product 1 Updated",
        owner_emails=("owner1@test.com",),
        description="Description 1 Updated",
        labels={
            "cortex_framework_created": "true",
        },
    )
    expected_assets = [
        # Kept asset
        DataAssetInfo(
            id="ds1",
            resource_name="projects/test-proj/locations/us-central1/dataProducts/dp1/dataAssets/ds1",
            linked_resource="//bigquery.googleapis.com/projects/test-proj/datasets/ds1",
        ),
        # Newly created asset
        DataAssetInfo(
            id="t3",
            resource_name="projects/test-proj/locations/us-central1/dataProducts/dp1/dataAssets/t3",
            linked_resource="//bigquery.googleapis.com/projects/test-proj/datasets/ds3/tables/t3",
        ),
    ]

    assert result.data_product_info == expected_info
    assert len(result.data_assets) == 2
    assert set(result.data_assets) == set(expected_assets)


def test_update_data_product_preserves_custom_labels(mock_dataplex_client):
    """Verify update_data_product preserves customer-added labels while manifest keys win."""
    client = DataProductClient(project_id="test-proj", dataplex_client=mock_dataplex_client)

    existing_info = DataProductInfo(
        id="dp1",
        project_id="test-proj",
        location="us-central1",
        display_name="Data Product 1",
        owner_emails=("owner1@test.com",),
        labels={
            "cortex-framework-created": "true",
            "cortex_framework_version": "7-0-0",
            "line_of_business": "user-modified-lob",
            "cost_center": "cc-42",
            "data_steward": "alice",
        },
    )
    existing_dp = DataProduct(data_product_info=existing_info, data_assets=())
    client.get_data_product = MagicMock(return_value=existing_dp)

    mock_op_product = MagicMock()
    mock_updated_product = MagicMock()
    mock_updated_product.name = "projects/test-proj/locations/us-central1/dataProducts/dp1"
    mock_updated_product.display_name = "Data Product 1"
    mock_updated_product.owner_emails = ["owner1@test.com"]
    mock_updated_product.description = "Description 1"
    mock_updated_product.labels = {
        "cortex_framework_created": "true",
        "module_category": "source_aligned_product",
        "line_of_business": "supply_chain",
        "cost_center": "cc-42",
        "data_steward": "alice",
    }
    mock_op_product.result.return_value = mock_updated_product
    mock_dataplex_client.update_data_product.return_value = mock_op_product

    input_info = DataProductInfo(
        id="dp1",
        project_id="test-proj",
        location="us-central1",
        display_name="Data Product 1",
        owner_emails=("owner1@test.com",),
        description="Description 1",
        labels={
            "module_category": "source_aligned_product",
            "line_of_business": "supply_chain",
        },
    )

    client.update_data_product(data_product_info=input_info)

    mock_dataplex_client.update_data_product.assert_called_once()
    call_args_update = mock_dataplex_client.update_data_product.call_args[1]["request"]
    assert dict(call_args_update.data_product.labels) == {
        "cortex_framework_created": "true",
        "module_category": "source_aligned_product",
        "line_of_business": "supply_chain",
        "cost_center": "cc-42",
        "data_steward": "alice",
    }


def test_update_data_product_not_managed_raises(mock_dataplex_client):
    client = DataProductClient(project_id="test-proj", dataplex_client=mock_dataplex_client)

    # Existing data product is NOT managed (labels missing)
    existing_info = DataProductInfo(
        id="dp1",
        project_id="test-proj",
        location="us-central1",
        display_name="Data Product 1",
        owner_emails=("owner1@test.com",),
        labels={},
    )
    existing_dp = DataProduct(data_product_info=existing_info)
    client.get_data_product = MagicMock(return_value=existing_dp)

    input_info = DataProductInfo(
        id="dp1",
        project_id="test-proj",
        location="us-central1",
        display_name="Data Product 1 Updated",
        owner_emails=("owner1@test.com",),
    )

    with pytest.raises(FailedPreconditionError):
        client.update_data_product(data_product_info=input_info)


def test_is_managed_data_product_ignores_stale_version_label(mock_dataplex_client):
    """Products synced by earlier releases stay managed regardless of a leftover version label."""
    info = DataProductInfo(
        id="dp1",
        project_id="proj",
        location="loc",
        display_name="DP1",
        owner_emails=(),
        labels={"cortex_framework_created": "true", "cortex_framework_version": "6-0-0"},
    )
    dp = DataProduct(data_product_info=info)
    client = DataProductClient(project_id="proj", dataplex_client=mock_dataplex_client)
    assert client.is_managed_data_product(dp) is True


def test_create_and_update_data_product_merges_framework_labels(mock_dataplex_client):
    """Verify manifest labels are merged with framework created and version labels."""
    client = DataProductClient(project_id="test-proj", dataplex_client=mock_dataplex_client)

    mock_op = MagicMock()
    mock_created = MagicMock()
    mock_created.name = "projects/test-proj/locations/us/dataProducts/sap-accounting"
    mock_created.display_name = "SAP Accounting"
    mock_created.owner_emails = ["owner@test.com"]
    mock_created.description = "Desc"
    mock_created.labels = {
        "module_category": "source_aligned_product",
        "line_of_business": "finance",
        "sap_module": "sap_fi",
        "cortex_framework_created": "true",
    }
    mock_op.result.return_value = mock_created
    mock_dataplex_client.create_data_product.return_value = mock_op

    input_info = DataProductInfo(
        id="sap-accounting",
        project_id="test-proj",
        location="us",
        display_name="SAP Accounting",
        owner_emails=("owner@test.com",),
        description="Desc",
        labels={
            "module_category": "source_aligned_product",
            "line_of_business": "finance",
            "sap_module": "sap_fi",
            "env": "prod",
        },
    )

    client.create_data_product(data_product_info=input_info)
    req = mock_dataplex_client.create_data_product.call_args[1]["request"]
    assert dict(req.data_product.labels) == {
        "module_category": "source_aligned_product",
        "line_of_business": "finance",
        "sap_module": "sap_fi",
        "env": "prod",
        "cortex_framework_created": "true",
    }


def test_is_managed_data_product_true_with_legacy_hyphen_labels(mock_dataplex_client):
    """Verify legacy hyphenated label keys are recognized for backward compatibility."""
    info = DataProductInfo(
        id="dp1",
        project_id="proj",
        location="loc",
        display_name="DP1",
        owner_emails=(),
        labels={"cortex-framework-created": "true"},
    )
    dp = DataProduct(data_product_info=info)
    client = DataProductClient(project_id="proj", dataplex_client=mock_dataplex_client)
    assert client.is_managed_data_product(dp) is True


def test_update_data_product_clears_description_and_omits_customer_managed_fields_from_mask(
    mock_dataplex_client,
):
    """Verify update_mask scopes updates to managed fields and clears empty description."""
    client = DataProductClient(project_id="test-proj", dataplex_client=mock_dataplex_client)

    existing_info = DataProductInfo(
        id="dp1",
        project_id="test-proj",
        location="us-central1",
        display_name="Data Product 1",
        owner_emails=("owner1@test.com",),
        description="Old description",
        labels={"cortex_framework_created": "true"},
    )
    existing_dp = DataProduct(data_product_info=existing_info, data_assets=())
    client.get_data_product = MagicMock(return_value=existing_dp)

    mock_op_product = MagicMock()
    mock_updated_product = MagicMock()
    mock_updated_product.name = "projects/test-proj/locations/us-central1/dataProducts/dp1"
    mock_updated_product.display_name = "Data Product 1"
    mock_updated_product.owner_emails = ["owner1@test.com"]
    mock_updated_product.description = ""
    mock_updated_product.labels = {"cortex_framework_created": "true"}
    mock_op_product.result.return_value = mock_updated_product
    mock_dataplex_client.update_data_product.return_value = mock_op_product

    input_info = DataProductInfo(
        id="dp1",
        project_id="test-proj",
        location="us-central1",
        display_name="Data Product 1",
        owner_emails=("owner1@test.com",),
        description=None,
    )

    result = client.update_data_product(data_product_info=input_info)

    mock_dataplex_client.update_data_product.assert_called_once()
    call_args_update = mock_dataplex_client.update_data_product.call_args[1]["request"]
    expected_mask_paths = {"display_name", "description", "owner_emails", "labels"}
    assert set(call_args_update.update_mask.paths) == expected_mask_paths
    assert len(call_args_update.update_mask.paths) == len(expected_mask_paths)
    assert call_args_update.update_mask.IsValidForDescriptor(dataplex.DataProduct.pb().DESCRIPTOR)
    assert {"icon", "access_groups", "access_approval_config"}.isdisjoint(
        call_args_update.update_mask.paths
    )
    assert call_args_update.data_product.description == ""
    assert result.data_product_info.description is None


def test_data_product_info_equality_and_hash_ignore_documentation():
    """Verify documentation is excluded from DataProductInfo equality and hashing."""
    doc_none = DataProductInfo(
        id="dp1",
        project_id="test-proj",
        location="us-central1",
        display_name="Data Product 1",
        owner_emails=("owner1@test.com",),
        description="Description 1",
        documentation=None,
    )
    doc_empty = DataProductInfo(
        id="dp1",
        project_id="test-proj",
        location="us-central1",
        display_name="Data Product 1",
        owner_emails=("owner1@test.com",),
        description="Description 1",
        documentation="",
    )
    doc_a = DataProductInfo(
        id="dp1",
        project_id="test-proj",
        location="us-central1",
        display_name="Data Product 1",
        owner_emails=("owner1@test.com",),
        description="Description 1",
        documentation="# Docs A",
    )
    doc_b = DataProductInfo(
        id="dp1",
        project_id="test-proj",
        location="us-central1",
        display_name="Data Product 1",
        owner_emails=("owner1@test.com",),
        description="Description 1",
        documentation="# Docs B",
    )

    assert doc_empty.documentation is None
    assert doc_none == doc_empty == doc_a == doc_b
    assert len({hash(doc_none), hash(doc_empty), hash(doc_a), hash(doc_b)}) == 1

    assert doc_a != DataProductInfo(
        id="dp1",
        project_id="test-proj",
        location="us-central1",
        display_name="Other",
        owner_emails=("owner1@test.com",),
        description="Description 1",
        documentation="# Docs A",
    )
    assert doc_a != DataProductInfo(
        id="dp1",
        project_id="test-proj",
        location="us-central1",
        display_name="Data Product 1",
        owner_emails=("owner1@test.com",),
        description="Other",
        documentation="# Docs A",
    )
    assert doc_a != DataProductInfo(
        id="dp1",
        project_id="test-proj",
        location="us-central1",
        display_name="Data Product 1",
        owner_emails=("owner2@test.com",),
        description="Description 1",
        documentation="# Docs A",
    )


def test_dataplex_lro_polling_uses_public_polling_predicate():
    """Verify LRO polling uses the public future_polling.POLLING_PREDICATE."""
    assert DataProductClient._dataplex_lro_polling._predicate is future_polling.POLLING_PREDICATE


def test_update_data_product_completes_all_creates_before_submitting_deletes(
    mock_dataplex_client,
):
    """Verify update_data_product creates all new assets before deleting any stale assets."""
    client = DataProductClient(project_id="test-proj", dataplex_client=mock_dataplex_client)

    existing_info = DataProductInfo(
        id="dp1",
        project_id="test-proj",
        location="us-central1",
        display_name="Data Product 1",
        owner_emails=("owner1@test.com",),
        labels={"cortex_framework_created": "true"},
    )
    existing_assets = (
        DataAssetInfo(
            id="old1",
            resource_name="projects/test-proj/locations/us-central1/dataProducts/dp1/dataAssets/old1",
            linked_resource="//bigquery.googleapis.com/projects/test-proj/datasets/ds/tables/old1",
        ),
        DataAssetInfo(
            id="old2",
            resource_name="projects/test-proj/locations/us-central1/dataProducts/dp1/dataAssets/old2",
            linked_resource="//bigquery.googleapis.com/projects/test-proj/datasets/ds/tables/old2",
        ),
    )
    client.get_data_product = MagicMock(
        return_value=DataProduct(data_product_info=existing_info, data_assets=existing_assets)
    )

    mock_op_product = MagicMock()
    mock_updated_product = MagicMock()
    mock_updated_product.name = "projects/test-proj/locations/us-central1/dataProducts/dp1"
    mock_updated_product.display_name = "Data Product 1"
    mock_updated_product.owner_emails = ["owner1@test.com"]
    mock_updated_product.description = ""
    mock_updated_product.labels = {"cortex_framework_created": "true"}
    mock_op_product.result.return_value = mock_updated_product
    mock_dataplex_client.update_data_product.return_value = mock_op_product

    events: list[tuple[str, str]] = []
    events_lock = threading.Lock()

    def _create_side_effect(request, **kwargs):
        del kwargs
        asset_id = request.data_asset.resource.split("/")[-1]
        with events_lock:
            events.append(("create_start", asset_id))
        time.sleep(0.03)
        mock_op = MagicMock()
        mock_asset = MagicMock()
        mock_asset.name = f"{request.parent}/dataAssets/{asset_id}"
        mock_asset.resource = request.data_asset.resource
        mock_op.result.return_value = mock_asset
        with events_lock:
            events.append(("create_end", asset_id))
        return mock_op

    def _delete_side_effect(request, **kwargs):
        del kwargs
        asset_id = request.name.split("/")[-1]
        with events_lock:
            events.append(("delete_start", asset_id))
        mock_op = MagicMock()
        mock_op.result.return_value = None
        return mock_op

    mock_dataplex_client.create_data_asset.side_effect = _create_side_effect
    mock_dataplex_client.delete_data_asset.side_effect = _delete_side_effect

    asset_links = BigQueryAssetLinks(
        table_infos=(
            BigQueryTableInfo(dataset_id="ds", table_id="new1"),
            BigQueryTableInfo(dataset_id="ds", table_id="new2"),
        ),
    )

    result = client.update_data_product(
        data_product_info=existing_info,
        bigquery_asset_links=asset_links,
    )

    create_end_indices = [i for i, (kind, _) in enumerate(events) if kind == "create_end"]
    delete_start_indices = [i for i, (kind, _) in enumerate(events) if kind == "delete_start"]
    assert len(create_end_indices) == 2
    assert len(delete_start_indices) == 2
    assert max(create_end_indices) < min(delete_start_indices)
    assert {asset.id for asset in result.data_assets} == {"new1", "new2"}


def test_update_data_product_aborts_before_deleting_assets_when_create_fails(
    mock_dataplex_client,
):
    """Verify a failed asset creation never triggers deletion of existing data assets."""
    client = DataProductClient(project_id="test-proj", dataplex_client=mock_dataplex_client)

    existing_info = DataProductInfo(
        id="dp1",
        project_id="test-proj",
        location="us-central1",
        display_name="Data Product 1",
        owner_emails=("owner1@test.com",),
        labels={"cortex_framework_created": "true"},
    )
    existing_assets = (
        DataAssetInfo(
            id="old1",
            resource_name="projects/test-proj/locations/us-central1/dataProducts/dp1/dataAssets/old1",
            linked_resource="//bigquery.googleapis.com/projects/test-proj/datasets/ds/tables/old1",
        ),
    )
    client.get_data_product = MagicMock(
        return_value=DataProduct(data_product_info=existing_info, data_assets=existing_assets)
    )

    mock_op_product = MagicMock()
    mock_updated_product = MagicMock()
    mock_updated_product.name = "projects/test-proj/locations/us-central1/dataProducts/dp1"
    mock_updated_product.display_name = "Data Product 1"
    mock_updated_product.owner_emails = ["owner1@test.com"]
    mock_updated_product.description = ""
    mock_updated_product.labels = {"cortex_framework_created": "true"}
    mock_op_product.result.return_value = mock_updated_product
    mock_dataplex_client.update_data_product.return_value = mock_op_product

    mock_dataplex_client.create_data_asset.side_effect = google_exceptions.GoogleAPICallError(
        "Create failed"
    )

    asset_links = BigQueryAssetLinks(
        table_infos=(BigQueryTableInfo(dataset_id="ds", table_id="new1"),),
    )

    with pytest.raises(FailedOperationError):
        client.update_data_product(
            data_product_info=existing_info,
            bigquery_asset_links=asset_links,
        )

    mock_dataplex_client.delete_data_asset.assert_not_called()


def test_create_data_asset_already_exists_returns_matching_asset_idempotently(
    mock_dataplex_client,
):
    """Verify AlreadyExists on asset creation recovers idempotently when resource matches."""
    client = DataProductClient(project_id="test-proj", dataplex_client=mock_dataplex_client)
    parent = "projects/test-proj/locations/us-central1/dataProducts/dp1"
    target_resource = "//bigquery.googleapis.com/projects/test-proj/datasets/ds/tables/t1"

    mock_dataplex_client.create_data_asset.side_effect = google_exceptions.AlreadyExists(
        "Asset already exists"
    )

    unrelated_asset = dataplex.DataAsset(
        name=f"{parent}/dataAssets/other",
        resource="//bigquery.googleapis.com/projects/test-proj/datasets/ds/tables/other",
    )
    matching_asset = dataplex.DataAsset(
        name=f"{parent}/dataAssets/t1-existing",
        resource=target_resource,
    )
    mock_dataplex_client.list_data_assets.return_value = [unrelated_asset, matching_asset]

    result = client._create_data_asset_blocking(
        parent=parent,
        data_asset=dataplex.DataAsset(resource=target_resource),
    )

    assert result == matching_asset
    mock_dataplex_client.list_data_assets.assert_called_once_with(
        request=dataplex.ListDataAssetsRequest(parent=parent)
    )


def test_create_data_asset_already_exists_raises_when_no_matching_asset_found(
    mock_dataplex_client,
):
    """Verify AlreadyExists still raises AlreadyExistsError if no matching resource exists."""
    client = DataProductClient(project_id="test-proj", dataplex_client=mock_dataplex_client)
    parent = "projects/test-proj/locations/us-central1/dataProducts/dp1"
    target_resource = "//bigquery.googleapis.com/projects/test-proj/datasets/ds/tables/t1"

    mock_dataplex_client.create_data_asset.side_effect = google_exceptions.AlreadyExists(
        "Asset already exists"
    )
    mock_dataplex_client.list_data_assets.return_value = [
        dataplex.DataAsset(
            name=f"{parent}/dataAssets/other",
            resource="//bigquery.googleapis.com/projects/test-proj/datasets/ds/tables/other",
        )
    ]

    with pytest.raises(AlreadyExistsError):
        client._create_data_asset_blocking(
            parent=parent,
            data_asset=dataplex.DataAsset(resource=target_resource),
        )


def test_create_data_asset_already_exists_maps_list_data_assets_api_errors(
    mock_dataplex_client,
):
    """Verify list_data_assets errors during AlreadyExists recovery map to ClientError."""
    client = DataProductClient(project_id="test-proj", dataplex_client=mock_dataplex_client)
    parent = "projects/test-proj/locations/us-central1/dataProducts/dp1"
    target_resource = "//bigquery.googleapis.com/projects/test-proj/datasets/ds/tables/t1"

    mock_dataplex_client.create_data_asset.side_effect = google_exceptions.AlreadyExists(
        "Asset already exists"
    )
    mock_dataplex_client.list_data_assets.side_effect = google_exceptions.ResourceExhausted(
        "Quota exceeded"
    )

    with pytest.raises(ResourceQuotaExceededError):
        client._create_data_asset_blocking(
            parent=parent,
            data_asset=dataplex.DataAsset(resource=target_resource),
        )

    mock_dataplex_client.list_data_assets.side_effect = google_exceptions.GoogleAPICallError(
        "Transient list error"
    )
    with pytest.raises(FailedOperationError):
        client._create_data_asset_blocking(
            parent=parent,
            data_asset=dataplex.DataAsset(resource=target_resource),
        )


@pytest.mark.parametrize(
    "empty_links",
    [
        pytest.param(None, id="none_links"),
        pytest.param(
            BigQueryAssetLinks(bigquery_project_id="test-proj", dataset_ids=(), table_infos=()),
            id="empty_bigquery_asset_links",
        ),
    ],
)
def test_update_data_product_handles_none_and_empty_asset_links_uniformly(
    mock_dataplex_client,
    empty_links,
):
    """Verify None and empty BigQueryAssetLinks follow the same asset reconciliation path."""
    client = DataProductClient(project_id="test-proj", dataplex_client=mock_dataplex_client)

    existing_info = DataProductInfo(
        id="dp1",
        project_id="test-proj",
        location="us-central1",
        display_name="Data Product 1",
        owner_emails=("owner1@test.com",),
        labels={"cortex_framework_created": "true"},
    )
    existing_assets = (
        DataAssetInfo(
            id="old1",
            resource_name="projects/test-proj/locations/us-central1/dataProducts/dp1/dataAssets/old1",
            linked_resource="//bigquery.googleapis.com/projects/test-proj/datasets/ds/tables/old1",
        ),
    )
    client.get_data_product = MagicMock(
        return_value=DataProduct(data_product_info=existing_info, data_assets=existing_assets)
    )

    mock_op_product = MagicMock()
    mock_updated_product = MagicMock()
    mock_updated_product.name = "projects/test-proj/locations/us-central1/dataProducts/dp1"
    mock_updated_product.display_name = "Data Product 1"
    mock_updated_product.owner_emails = ["owner1@test.com"]
    mock_updated_product.description = ""
    mock_updated_product.labels = {"cortex_framework_created": "true"}
    mock_op_product.result.return_value = mock_updated_product
    mock_dataplex_client.update_data_product.return_value = mock_op_product

    mock_op_delete = MagicMock()
    mock_op_delete.result.return_value = None
    mock_dataplex_client.delete_data_asset.return_value = mock_op_delete

    result = client.update_data_product(
        data_product_info=existing_info,
        bigquery_asset_links=empty_links,
    )

    mock_dataplex_client.create_data_asset.assert_not_called()
    mock_dataplex_client.delete_data_asset.assert_called_once()
    assert result.data_assets == ()


def test_create_data_product_drains_inflight_and_cancels_pending_futures_on_error(
    mock_dataplex_client,
):
    """Verify create_data_product drains in-flight siblings and cancels pending futures on error."""
    client = DataProductClient(project_id="test-proj", dataplex_client=mock_dataplex_client)

    mock_op_product = MagicMock()
    mock_created_product = MagicMock()
    mock_created_product.name = "projects/test-proj/locations/us-central1/dataProducts/dp1"
    mock_created_product.display_name = "Data Product 1"
    mock_created_product.owner_emails = ["owner1@test.com"]
    mock_created_product.description = ""
    mock_created_product.labels = {"cortex_framework_created": "true"}
    mock_op_product.result.return_value = mock_created_product
    mock_dataplex_client.create_data_product.return_value = mock_op_product

    inflight_started = threading.Event()
    inflight_finished = threading.Event()

    def _create_asset_side_effect(request, **kwargs):
        del kwargs
        table_id = request.data_asset.resource.split("/")[-1]
        if table_id == "t_slow":
            inflight_started.set()
            time.sleep(0.05)
            inflight_finished.set()
            mock_op = MagicMock()
            mock_asset = MagicMock()
            mock_asset.name = f"{request.parent}/dataAssets/{table_id}"
            mock_asset.resource = request.data_asset.resource
            mock_op.result.return_value = mock_asset
            return mock_op
        assert inflight_started.wait(timeout=2.0)
        raise google_exceptions.GoogleAPICallError("Simulated create failure")

    mock_dataplex_client.create_data_asset.side_effect = _create_asset_side_effect

    input_info = DataProductInfo(
        id="dp1",
        project_id="test-proj",
        location="us-central1",
        display_name="Data Product 1",
        owner_emails=("owner1@test.com",),
    )
    asset_links = BigQueryAssetLinks(
        table_infos=(
            BigQueryTableInfo(dataset_id="ds", table_id="t_slow"),
            BigQueryTableInfo(dataset_id="ds", table_id="t_fail"),
        ),
    )

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as bounded_executor:
        client._executor = bounded_executor
        with pytest.raises(FailedOperationError):
            client.create_data_product(
                data_product_info=input_info,
                bigquery_asset_links=asset_links,
            )
        # Assert inside the executor context so shutdown(wait=True) cannot mask missing drain.
        assert inflight_finished.is_set()

    # Pending (not-yet-started) sibling futures are cancelled on first error.
    failed_future: concurrent.futures.Future[dataplex.DataAsset] = concurrent.futures.Future()
    failed_future.set_exception(FailedOperationError("Simulated create failure"))
    pending_future: concurrent.futures.Future[dataplex.DataAsset] = concurrent.futures.Future()
    submitted = iter([failed_future, pending_future])

    mock_executor = MagicMock()
    mock_executor.submit.side_effect = lambda *args, **kwargs: next(submitted)
    client._executor = mock_executor

    with pytest.raises(FailedOperationError, match="Simulated create failure"):
        client.create_data_product(
            data_product_info=input_info,
            bigquery_asset_links=asset_links,
        )

    assert pending_future.cancelled()


def test_update_data_product_reconciles_duplicate_existing_assets_for_same_linked_resource(
    mock_dataplex_client,
):
    """Verify duplicate existing DataAssets for a resource keep one and delete extras."""
    client = DataProductClient(project_id="test-proj", dataplex_client=mock_dataplex_client)

    existing_info = DataProductInfo(
        id="dp1",
        project_id="test-proj",
        location="us-central1",
        display_name="Data Product 1",
        owner_emails=("owner1@test.com",),
        labels={"cortex_framework_created": "true"},
    )
    parent = "projects/test-proj/locations/us-central1/dataProducts/dp1"
    keep_resource = "//bigquery.googleapis.com/projects/test-proj/datasets/ds/tables/t_keep"
    drop_resource = "//bigquery.googleapis.com/projects/test-proj/datasets/ds/tables/t_drop"
    existing_assets = (
        DataAssetInfo(
            id="keep_1",
            resource_name=f"{parent}/dataAssets/keep_1",
            linked_resource=keep_resource,
        ),
        DataAssetInfo(
            id="keep_2",
            resource_name=f"{parent}/dataAssets/keep_2",
            linked_resource=keep_resource,
        ),
        DataAssetInfo(
            id="drop_1",
            resource_name=f"{parent}/dataAssets/drop_1",
            linked_resource=drop_resource,
        ),
        DataAssetInfo(
            id="drop_2",
            resource_name=f"{parent}/dataAssets/drop_2",
            linked_resource=drop_resource,
        ),
    )
    client.get_data_product = MagicMock(
        return_value=DataProduct(data_product_info=existing_info, data_assets=existing_assets)
    )

    mock_op_product = MagicMock()
    mock_updated_product = MagicMock()
    mock_updated_product.name = parent
    mock_updated_product.display_name = "Data Product 1"
    mock_updated_product.owner_emails = ["owner1@test.com"]
    mock_updated_product.description = ""
    mock_updated_product.labels = {"cortex_framework_created": "true"}
    mock_op_product.result.return_value = mock_updated_product
    mock_dataplex_client.update_data_product.return_value = mock_op_product

    deleted_names: list[str] = []
    deleted_lock = threading.Lock()

    def _delete_side_effect(request, **kwargs):
        del kwargs
        with deleted_lock:
            deleted_names.append(request.name)
        mock_op = MagicMock()
        mock_op.result.return_value = None
        return mock_op

    mock_dataplex_client.delete_data_asset.side_effect = _delete_side_effect

    result = client.update_data_product(
        data_product_info=existing_info,
        bigquery_asset_links=BigQueryAssetLinks(
            table_infos=(BigQueryTableInfo(dataset_id="ds", table_id="t_keep"),),
        ),
    )

    mock_dataplex_client.create_data_asset.assert_not_called()
    assert [asset.id for asset in result.data_assets] == ["keep_1"]
    assert set(deleted_names) == {
        f"{parent}/dataAssets/keep_2",
        f"{parent}/dataAssets/drop_1",
        f"{parent}/dataAssets/drop_2",
    }


def test_delete_data_asset_not_found_treated_as_idempotent_without_aborting_siblings(
    mock_dataplex_client,
    caplog,
):
    """Verify NotFound during data asset deletion is treated as idempotent success."""
    client = DataProductClient(project_id="test-proj", dataplex_client=mock_dataplex_client)

    existing_info = DataProductInfo(
        id="dp1",
        project_id="test-proj",
        location="us-central1",
        display_name="Data Product 1",
        owner_emails=("owner1@test.com",),
        labels={"cortex_framework_created": "true"},
    )
    parent = "projects/test-proj/locations/us-central1/dataProducts/dp1"
    existing_assets = (
        DataAssetInfo(
            id="old1",
            resource_name=f"{parent}/dataAssets/old1",
            linked_resource="//bigquery.googleapis.com/projects/test-proj/datasets/ds/tables/old1",
        ),
        DataAssetInfo(
            id="old2",
            resource_name=f"{parent}/dataAssets/old2",
            linked_resource="//bigquery.googleapis.com/projects/test-proj/datasets/ds/tables/old2",
        ),
    )
    client.get_data_product = MagicMock(
        return_value=DataProduct(data_product_info=existing_info, data_assets=existing_assets)
    )

    mock_op_product = MagicMock()
    mock_updated_product = MagicMock()
    mock_updated_product.name = parent
    mock_updated_product.display_name = "Data Product 1"
    mock_updated_product.owner_emails = ["owner1@test.com"]
    mock_updated_product.description = ""
    mock_updated_product.labels = {"cortex_framework_created": "true"}
    mock_op_product.result.return_value = mock_updated_product
    mock_dataplex_client.update_data_product.return_value = mock_op_product

    deleted_names: list[str] = []
    deleted_lock = threading.Lock()

    def _delete_side_effect(request, **kwargs):
        del kwargs
        with deleted_lock:
            deleted_names.append(request.name)
        if request.name.endswith("/old1"):
            raise google_exceptions.NotFound("Already deleted on earlier attempt")
        mock_op = MagicMock()
        mock_op.result.return_value = None
        return mock_op

    mock_dataplex_client.delete_data_asset.side_effect = _delete_side_effect

    with caplog.at_level(logging.INFO):
        result = client.update_data_product(
            data_product_info=existing_info,
            bigquery_asset_links=None,
        )

    assert result.data_assets == ()
    assert set(deleted_names) == {f"{parent}/dataAssets/old1", f"{parent}/dataAssets/old2"}
    assert "treating deletion as idempotent" in caplog.text

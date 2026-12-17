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

"""Unit tests for `DataProductsSyncer` and `cortex-create-kc-data-products`."""

import logging
import pathlib
from collections.abc import Iterator
from unittest.mock import MagicMock, patch

import pytest
from google.api_core.exceptions import PermissionDenied

import common.services.dataplex.model as service_model
from common.clients.bq.model import TableInfo
from common.clients.dataplex.model import (
    BigQueryAssetLinks,
    BigQueryTableInfo,
    DataAssetInfo,
    DataProduct,
    DataProductInfo,
)
from common.clients.model.exception import ClientError, FailedOperationError, NotFoundError
from common.errors import CortexConfigError, CortexDeployError, CortexGcpError
from common.schemas.workspace_schema import ResolvedWorkspace
from common.services.dataplex.data_products_sync import DataProductsSyncer
from common.services.gcp_environment_checker import GcpEnvironmentChecker
from common.utils import labels as label_utils
from tools import create_kc_data_products


def _make_synced_product_module(
    *,
    project_id: str = "proj",
    enabled: bool = True,
    sync_to_kc: bool = True,
) -> MagicMock:
    module = MagicMock()
    module.enabled = enabled
    module.sync_to_kc = sync_to_kc
    module.target_dataset.project_id = project_id
    return module


def _make_mock_workspace(
    *,
    products: tuple[MagicMock, ...] | None = None,
) -> MagicMock:
    workspace = MagicMock(spec=ResolvedWorkspace)
    workspace.products = (_make_synced_product_module(),) if products is None else products
    workspace.global_config = MagicMock()
    return workspace


@pytest.fixture
def mock_bigquery_manager() -> Iterator[MagicMock]:
    with patch(
        "common.services.dataplex.data_products_sync.bigquery.BigQueryManager"
    ) as mock_class:
        yield mock_class


@pytest.fixture
def mock_config_extractor() -> Iterator[MagicMock]:
    with patch(
        "common.services.dataplex.data_products_sync.config_extractor.DataProductHandler",
        autospec=True,
    ) as mock_class:
        mock_class.return_value.extraction_failures = ()
        yield mock_class


@pytest.fixture
def mock_data_product_client() -> Iterator[MagicMock]:
    with patch(
        "common.services.dataplex.data_products_sync.dp_client.DataProductClient"
    ) as mock_class:
        yield mock_class


def test_sync_creates_new_data_product_when_not_found(
    mock_bigquery_manager: MagicMock,
    mock_config_extractor: MagicMock,
    mock_data_product_client: MagicMock,
) -> None:
    extractor_instance = mock_config_extractor.return_value
    client_instance = mock_data_product_client.return_value

    mock_product = service_model.data_product.DeploymentInfo(
        id="sap_vendors",
        project_id="proj",
        location="loc",
        bigquery_dataset_id="ds",
        bigquery_table_ids=("t1",),
        manifest_info=service_model.data_product.ManifestInfo(
            category="sap",
            display_name="Vendors",
            description="Vendors description",
        ),
    )
    extractor_instance.extract_deployed_data_products.return_value = [mock_product]

    # Mock get_data_product to raise NotFoundError
    client_instance.get_data_product.side_effect = NotFoundError("Not found")

    syncer = DataProductsSyncer(
        kc_project_id="kc-proj",
        workspace=_make_mock_workspace(),
        owner_email="cortex-support@google.com",
        env_checker=MagicMock(),
    )
    syncer.sync_data_products()

    mock_data_product_client.assert_called_once_with(project_id="kc-proj")
    client_instance.get_data_product.assert_called_once_with(
        location="loc", data_product_id="sap-vendors"
    )

    # Assert create_data_product was called with correct data product info and assets
    expected_info = DataProductInfo(
        id="sap-vendors",
        project_id="kc-proj",
        location="loc",
        display_name="Vendors",
        description="Vendors description",
        owner_emails=("cortex-support@google.com",),
    )
    expected_assets = BigQueryAssetLinks(
        bigquery_project_id="proj",
        table_infos=(BigQueryTableInfo(dataset_id="ds", table_id="t1"),),
    )
    client_instance.create_data_product.assert_called_once_with(
        data_product_info=expected_info,
        bigquery_asset_links=expected_assets,
    )


def test_sync_skips_when_existing_is_not_managed(
    mock_bigquery_manager: MagicMock,
    mock_config_extractor: MagicMock,
    mock_data_product_client: MagicMock,
) -> None:
    extractor_instance = mock_config_extractor.return_value
    client_instance = mock_data_product_client.return_value

    mock_product = service_model.data_product.DeploymentInfo(
        id="sap_vendors",
        project_id="proj",
        location="loc",
        bigquery_dataset_id="ds",
        bigquery_table_ids=("t1",),
        manifest_info=service_model.data_product.ManifestInfo(
            category="sap",
            display_name="Vendors",
            description="Vendors description",
        ),
    )
    extractor_instance.extract_deployed_data_products.return_value = [mock_product]

    # Mock existing managed check
    existing_dp = MagicMock()
    client_instance.get_data_product.return_value = existing_dp
    client_instance.is_managed_data_product.return_value = False

    syncer = DataProductsSyncer(
        kc_project_id="kc-proj",
        workspace=_make_mock_workspace(),
        owner_email="cortex-support@google.com",
        env_checker=MagicMock(),
    )
    syncer.sync_data_products()

    client_instance.get_data_product.assert_called_once()
    client_instance.is_managed_data_product.assert_called_once_with(existing_dp)
    # Should skip, meaning create or update are NOT called
    client_instance.create_data_product.assert_not_called()
    client_instance.update_data_product.assert_not_called()


def test_sync_skips_when_no_update_needed(
    mock_bigquery_manager: MagicMock,
    mock_config_extractor: MagicMock,
    mock_data_product_client: MagicMock,
) -> None:
    extractor_instance = mock_config_extractor.return_value
    client_instance = mock_data_product_client.return_value

    mock_product = service_model.data_product.DeploymentInfo(
        id="sap_vendors",
        project_id="proj",
        location="loc",
        bigquery_dataset_id="ds",
        bigquery_table_ids=("t1",),
        manifest_info=service_model.data_product.ManifestInfo(
            category="sap",
            display_name="Vendors",
            description="Vendors description",
        ),
    )
    extractor_instance.extract_deployed_data_products.return_value = [mock_product]

    client_instance.is_managed_data_product.return_value = True

    # Setup existing to be identical to what is deployed
    existing_info = DataProductInfo(
        id="sap-vendors",
        project_id="kc-proj",
        location="loc",
        display_name="Vendors",
        description="Vendors description",
        owner_emails=("cortex-support@google.com",),
        labels=label_utils.with_framework_labels(),
    )
    existing_assets = (
        DataAssetInfo(
            id="t1",
            linked_resource="//bigquery.googleapis.com/projects/proj/datasets/ds/tables/t1",
        ),
    )
    existing_dp = DataProduct(data_product_info=existing_info, data_assets=existing_assets)
    client_instance.get_data_product.return_value = existing_dp

    syncer = DataProductsSyncer(
        kc_project_id="kc-proj",
        workspace=_make_mock_workspace(),
        owner_email="cortex-support@google.com",
        env_checker=MagicMock(),
    )
    syncer.sync_data_products()

    # Should not call update since identical
    client_instance.update_data_product.assert_not_called()


def test_sync_updates_when_config_or_assets_change(
    mock_bigquery_manager: MagicMock,
    mock_config_extractor: MagicMock,
    mock_data_product_client: MagicMock,
) -> None:
    extractor_instance = mock_config_extractor.return_value
    client_instance = mock_data_product_client.return_value

    mock_product = service_model.data_product.DeploymentInfo(
        id="sap_vendors",
        project_id="proj",
        location="loc",
        bigquery_dataset_id="ds",
        bigquery_table_ids=("t1",),
        manifest_info=service_model.data_product.ManifestInfo(
            category="sap",
            display_name="Vendors Updated",
            description="Vendors description",
        ),
    )
    extractor_instance.extract_deployed_data_products.return_value = [mock_product]

    client_instance.is_managed_data_product.return_value = True

    # Setup existing with different display_name
    existing_info = DataProductInfo(
        id="sap-vendors",
        project_id="kc-proj",
        location="loc",
        display_name="Vendors",
        description="Vendors description",
        owner_emails=("cortex-support@google.com",),
    )
    existing_assets = (
        DataAssetInfo(
            id="t1",
            linked_resource="//bigquery.googleapis.com/projects/proj/datasets/ds/tables/t1",
        ),
    )
    existing_dp = DataProduct(data_product_info=existing_info, data_assets=existing_assets)
    client_instance.get_data_product.return_value = existing_dp

    syncer = DataProductsSyncer(
        kc_project_id="kc-proj",
        workspace=_make_mock_workspace(),
        owner_email="cortex-support@google.com",
        env_checker=MagicMock(),
    )
    syncer.sync_data_products()

    expected_info = DataProductInfo(
        id="sap-vendors",
        project_id="kc-proj",
        location="loc",
        display_name="Vendors Updated",
        description="Vendors description",
        owner_emails=("cortex-support@google.com",),
    )
    expected_assets = BigQueryAssetLinks(
        bigquery_project_id="proj",
        table_infos=(BigQueryTableInfo(dataset_id="ds", table_id="t1"),),
    )

    client_instance.update_data_product.assert_called_once_with(
        data_product_info=expected_info,
        bigquery_asset_links=expected_assets,
    )


def test_create_kc_data_products_main(tmp_path: pathlib.Path) -> None:
    cfg_file = tmp_path / "config.yaml"
    cfg_file.touch()

    with (
        patch("tools.create_kc_data_products.TelemetryConsentManager.setup") as mock_consent,
        patch(
            "tools.create_kc_data_products.data_products_sync.DataProductsSyncer"
        ) as mock_syncer_class,
        patch("tools.create_kc_data_products.ConfigLoader") as mock_config_loader,
        patch("tools.create_kc_data_products.EventLogger.wait_for_telemetry") as mock_wait_tel,
    ):
        mock_workspace = MagicMock(spec=ResolvedWorkspace)
        mock_config_loader.load_and_resolve.return_value = (mock_workspace, [])

        mock_syncer = mock_syncer_class.return_value
        mock_syncer.__enter__.return_value = mock_syncer

        create_kc_data_products.main(
            [
                "--kc-project-id",
                "test-kc-project",
                "--config",
                str(cfg_file),
                "--owner-email",
                "cortex-support@google.com",
                "--disable-telemetry",
            ]
        )

        mock_consent.assert_called_once_with(True)
        mock_syncer_class.assert_called_once_with(
            kc_project_id="test-kc-project",
            workspace=mock_workspace,
            owner_email="cortex-support@google.com",
            enable_apis=False,
            dry_run=False,
        )
        mock_syncer_class.return_value.sync_data_products.assert_called_once()
        mock_wait_tel.assert_called_once()

        # Missing config file -> SystemExit(1)
        with pytest.raises(SystemExit) as exc_missing:
            create_kc_data_products.main(
                ["--config", str(tmp_path / "missing.yaml"), "--owner-email", "a@b.com"]
            )
        assert exc_missing.value.code == 1

        # Validation error -> SystemExit(1)
        mock_config_loader.load_and_resolve.return_value = (None, ["Invalid config"])
        with pytest.raises(SystemExit) as exc_val:
            create_kc_data_products.main(["--config", str(cfg_file), "--owner-email", "a@b.com"])
        assert exc_val.value.code == 1

        # Unexpected exception -> SystemExit(1)
        mock_config_loader.load_and_resolve.return_value = (mock_workspace, [])
        mock_syncer.sync_data_products.side_effect = RuntimeError("Unexpected")
        with pytest.raises(SystemExit) as exc_err:
            create_kc_data_products.main(["--config", str(cfg_file), "--owner-email", "a@b.com"])
        assert exc_err.value.code == 1


@pytest.mark.parametrize(
    "existing_labels",
    [
        pytest.param({"cortex_framework_created": "true"}, id="manifest_labels_added"),
        pytest.param(
            {
                "module_category": "source_aligned_product",
                "line_of_business": "finance",
                "sap_module": "sap_mm",
                "cortex_framework_created": "true",
                "cost_center": "cc-42",
            },
            id="manifest_label_value_overridden",
        ),
        pytest.param(
            {
                "module_category": "source_aligned_product",
                "line_of_business": "supply_chain",
                "sap_module": "sap_mm",
                "cortex_framework_created": "true",
                "cortex_framework_version": "7-0-0",
            },
            id="stale_version_label_removed",
        ),
    ],
)
def test_sync_updates_when_labels_change(
    mock_bigquery_manager: MagicMock,
    mock_config_extractor: MagicMock,
    mock_data_product_client: MagicMock,
    existing_labels: dict[str, str],
) -> None:
    """Verify sync triggers update when existing labels differ from the expected labels."""
    extractor_instance = mock_config_extractor.return_value
    client_instance = mock_data_product_client.return_value

    mock_product = service_model.data_product.DeploymentInfo(
        id="sap_vendors",
        project_id="proj",
        location="loc",
        bigquery_dataset_id="ds",
        bigquery_table_ids=("t1",),
        manifest_info=service_model.data_product.ManifestInfo(
            category="source_aligned_product",
            display_name="Vendors",
            description="Vendors description",
        ),
        labels={
            "module_category": "source_aligned_product",
            "line_of_business": "supply_chain",
            "sap_module": "sap_mm",
        },
    )
    extractor_instance.extract_deployed_data_products.return_value = [mock_product]
    client_instance.is_managed_data_product.return_value = True

    existing_info = DataProductInfo(
        id="sap-vendors",
        project_id="kc-proj",
        location="loc",
        display_name="Vendors",
        description="Vendors description",
        owner_emails=("cortex-support@google.com",),
        labels=existing_labels,
    )
    existing_assets = (
        DataAssetInfo(
            id="t1",
            linked_resource="//bigquery.googleapis.com/projects/proj/datasets/ds/tables/t1",
        ),
    )
    client_instance.get_data_product.return_value = DataProduct(
        data_product_info=existing_info, data_assets=existing_assets
    )

    syncer = DataProductsSyncer(
        kc_project_id="kc-proj",
        workspace=_make_mock_workspace(),
        owner_email="cortex-support@google.com",
        env_checker=MagicMock(),
    )
    syncer.sync_data_products()

    client_instance.update_data_product.assert_called_once()
    call_info = client_instance.update_data_product.call_args[1]["data_product_info"]
    assert call_info.labels == mock_product.labels


@pytest.mark.parametrize(
    "extra_customer_labels",
    [
        pytest.param({}, id="exact_match"),
        pytest.param(
            {"cost_center": "cc-42", "data_steward": "alice"},
            id="customer_added_labels_preserved",
        ),
    ],
)
def test_sync_no_change_when_labels_match_existing(
    mock_bigquery_manager: MagicMock,
    mock_config_extractor: MagicMock,
    mock_data_product_client: MagicMock,
    extra_customer_labels: dict[str, str],
) -> None:
    """Verify matching manifest labels (with or without extra customer labels) skip update."""
    extractor_instance = mock_config_extractor.return_value
    client_instance = mock_data_product_client.return_value

    mock_product = service_model.data_product.DeploymentInfo(
        id="sap_vendors",
        project_id="proj",
        location="loc",
        bigquery_dataset_id="ds",
        bigquery_table_ids=("t1",),
        manifest_info=service_model.data_product.ManifestInfo(
            category="source_aligned_product",
            display_name="Vendors",
            description="Vendors description",
        ),
        labels={
            "sap_module": "sap_mm",
            "line_of_business": "supply_chain",
        },
    )
    extractor_instance.extract_deployed_data_products.return_value = [mock_product]
    client_instance.is_managed_data_product.return_value = True

    existing_info = DataProductInfo(
        id="sap-vendors",
        project_id="kc-proj",
        location="loc",
        display_name="Vendors",
        description="Vendors description",
        owner_emails=("cortex-support@google.com",),
        labels={
            **extra_customer_labels,
            **label_utils.with_framework_labels(
                {
                    "sap_module": "sap_mm",
                    "line_of_business": "supply_chain",
                }
            ),
        },
    )
    existing_assets = (
        DataAssetInfo(
            id="t1",
            linked_resource="//bigquery.googleapis.com/projects/proj/datasets/ds/tables/t1",
        ),
    )
    client_instance.get_data_product.return_value = DataProduct(
        data_product_info=existing_info, data_assets=existing_assets
    )

    syncer = DataProductsSyncer(
        kc_project_id="kc-proj",
        workspace=_make_mock_workspace(),
        owner_email="cortex-support@google.com",
        env_checker=MagicMock(),
    )
    syncer.sync_data_products()

    client_instance.update_data_product.assert_not_called()


def test_sync_validates_required_apis_across_bq_and_kc_projects(
    mock_bigquery_manager: MagicMock,
    mock_config_extractor: MagicMock,
    mock_data_product_client: MagicMock,
) -> None:
    """Verifies pre-flight checks BigQuery API on target project and Dataplex API on KC project."""
    extractor_instance = mock_config_extractor.return_value
    extractor_instance.extract_deployed_data_products.return_value = []

    synced_mod = _make_synced_product_module(project_id="bq-target-proj", sync_to_kc=True)
    skipped_mod = _make_synced_product_module(project_id="ignored-proj", sync_to_kc=False)

    workspace = _make_mock_workspace(products=(synced_mod, skipped_mod))
    mock_checker = MagicMock()

    syncer = DataProductsSyncer(
        kc_project_id="central-kc-proj",
        workspace=workspace,
        owner_email="cortex-support@google.com",
        enable_apis=True,
        env_checker=mock_checker,
    )
    syncer.sync_data_products()

    mock_checker.ensure_apis_enabled.assert_called_once_with(
        {
            "bq-target-proj": {"bigquery.googleapis.com"},
            "central-kc-proj": {"dataplex.googleapis.com"},
        }
    )


def test_sync_dry_run_skips_create_update_and_telemetry(
    mock_bigquery_manager: MagicMock,
    mock_config_extractor: MagicMock,
    mock_data_product_client: MagicMock,
) -> None:
    """Verifies `dry_run=True` runs API pre-flight and inspects status without mutations."""
    extractor_instance = mock_config_extractor.return_value
    client_instance = mock_data_product_client.return_value

    product_create = service_model.data_product.DeploymentInfo(
        id="sap_vendors",
        project_id="proj",
        location="loc",
        bigquery_dataset_id="ds",
        bigquery_table_ids=("t1",),
        manifest_info=service_model.data_product.ManifestInfo(
            category="sap",
            display_name="Vendors",
            description="Vendors description",
        ),
    )
    product_update = service_model.data_product.DeploymentInfo(
        id="sap_customers",
        project_id="proj",
        location="loc",
        bigquery_dataset_id="ds",
        bigquery_table_ids=("t2",),
        manifest_info=service_model.data_product.ManifestInfo(
            category="sap",
            display_name="Customers Updated",
            description="Customers description",
        ),
    )
    extractor_instance.extract_deployed_data_products.return_value = [
        product_create,
        product_update,
    ]

    existing_customers = DataProduct(
        data_product_info=DataProductInfo(
            id="sap-customers",
            project_id="kc-proj",
            location="loc",
            display_name="Customers Old",
            description="Customers description",
            owner_emails=("cortex-support@google.com",),
        ),
        data_assets=(),
    )

    def _get_dp(location: str, data_product_id: str) -> DataProduct:
        del location
        if data_product_id == "sap-vendors":
            raise NotFoundError("Not found")
        return existing_customers

    client_instance.get_data_product.side_effect = _get_dp
    client_instance.is_managed_data_product.return_value = True

    workspace = _make_mock_workspace(products=(_make_synced_product_module(project_id="proj"),))

    with (
        patch("common.services.gcp_environment_checker.ServiceUsageClient") as mock_su_cls,
        patch(
            "common.services.dataplex.data_products_sync.telemetry_logger.EventLogger.for_bq_datasets"
        ) as mock_tel_factory,
    ):
        mock_su_cls.return_value.is_api_enabled.return_value = True
        syncer = DataProductsSyncer(
            kc_project_id="kc-proj",
            workspace=workspace,
            owner_email="cortex-support@google.com",
            dry_run=True,
        )
        syncer.sync_data_products()

    checked_apis = {
        (c.args[0], c.args[1]) for c in mock_su_cls.return_value.is_api_enabled.call_args_list
    }
    assert checked_apis == {
        ("proj", "bigquery.googleapis.com"),
        ("kc-proj", "dataplex.googleapis.com"),
    }
    mock_su_cls.return_value.enable_api.assert_not_called()
    assert client_instance.get_data_product.call_count == 2
    client_instance.create_data_product.assert_not_called()
    client_instance.update_data_product.assert_not_called()
    mock_tel_factory.assert_not_called()


def test_sync_dry_run_raises_cortex_gcp_error_on_missing_api_without_prompt_or_mutation(
    mock_bigquery_manager: MagicMock,
    mock_config_extractor: MagicMock,
    mock_data_product_client: MagicMock,
) -> None:
    """Verifies `dry_run=True` fails on missing APIs without prompting or mutating KC."""
    extractor_instance = mock_config_extractor.return_value
    workspace = _make_mock_workspace(products=(_make_synced_product_module(project_id="proj"),))

    with (
        patch("common.services.gcp_environment_checker.ServiceUsageClient") as mock_su_cls,
        patch.object(GcpEnvironmentChecker, "_is_interactive_stdin", return_value=True),
        patch("builtins.input") as mock_input,
    ):
        mock_su_cls.return_value.is_api_enabled.side_effect = lambda _proj, api: (
            api != "dataplex.googleapis.com"
        )
        syncer = DataProductsSyncer(
            kc_project_id="kc-proj",
            workspace=workspace,
            owner_email="cortex-support@google.com",
            dry_run=True,
        )
        with pytest.raises(CortexGcpError, match="dataplex.googleapis.com"):
            syncer.sync_data_products()

    mock_input.assert_not_called()
    mock_su_cls.return_value.enable_api.assert_not_called()
    extractor_instance.extract_deployed_data_products.assert_not_called()
    mock_data_product_client.assert_not_called()


def test_sync_degrades_permission_denied_on_api_check_and_proceeds_when_default_flags(
    mock_bigquery_manager: MagicMock,
    mock_config_extractor: MagicMock,
    mock_data_product_client: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Least-privilege principals lacking serviceusage.services.get warn and proceed to sync."""
    extractor_instance = mock_config_extractor.return_value
    client_instance = mock_data_product_client.return_value

    mock_product = service_model.data_product.DeploymentInfo(
        id="sap_vendors",
        project_id="proj",
        location="loc",
        bigquery_dataset_id="ds",
        bigquery_table_ids=("t1",),
        manifest_info=service_model.data_product.ManifestInfo(
            category="sap",
            display_name="Vendors",
            description="Vendors description",
        ),
    )
    extractor_instance.extract_deployed_data_products.return_value = [mock_product]
    client_instance.get_data_product.side_effect = NotFoundError("Not found")
    workspace = _make_mock_workspace(products=(_make_synced_product_module(project_id="proj"),))

    caplog.set_level(logging.WARNING)
    with patch("common.services.gcp_environment_checker.ServiceUsageClient") as mock_su_cls:
        mock_su_cls.return_value.is_api_enabled.side_effect = PermissionDenied(
            "Caller lacks serviceusage.services.get"
        )
        syncer = DataProductsSyncer(
            kc_project_id="kc-proj",
            workspace=workspace,
            owner_email="cortex-support@google.com",
        )
        syncer.sync_data_products()

    assert "serviceusage.services.get" in caplog.text
    client_instance.create_data_product.assert_called_once()


def test_sync_non_interactive_missing_api_raises_without_blocking_on_input(
    mock_bigquery_manager: MagicMock,
    mock_config_extractor: MagicMock,
    mock_data_product_client: MagicMock,
) -> None:
    """Missing API in a non-interactive session raises CortexGcpError without calling input()."""
    workspace = _make_mock_workspace(products=(_make_synced_product_module(project_id="proj"),))

    with (
        patch("common.services.gcp_environment_checker.ServiceUsageClient") as mock_su_cls,
        patch.object(GcpEnvironmentChecker, "_is_interactive_stdin", return_value=False),
        patch("builtins.input") as mock_input,
    ):
        mock_su_cls.return_value.is_api_enabled.return_value = False
        syncer = DataProductsSyncer(
            kc_project_id="kc-proj",
            workspace=workspace,
            owner_email="cortex-support@google.com",
        )
        with pytest.raises(CortexGcpError, match="are required but not enabled"):
            syncer.sync_data_products()

    mock_input.assert_not_called()
    mock_su_cls.return_value.enable_api.assert_not_called()
    mock_data_product_client.assert_not_called()


def test_sync_raises_cortex_deploy_error_when_product_fails(
    mock_bigquery_manager: MagicMock,
    mock_config_extractor: MagicMock,
    mock_data_product_client: MagicMock,
) -> None:
    """Verifies failed product sync raises `CortexDeployError` instead of `RuntimeError`."""
    extractor_instance = mock_config_extractor.return_value
    client_instance = mock_data_product_client.return_value

    mock_product = service_model.data_product.DeploymentInfo(
        id="sap_vendors",
        project_id="proj",
        location="loc",
        bigquery_dataset_id="ds",
        bigquery_table_ids=("t1",),
        manifest_info=service_model.data_product.ManifestInfo(
            category="sap",
            display_name="Vendors",
            description="Vendors description",
        ),
    )
    extractor_instance.extract_deployed_data_products.return_value = [mock_product]
    client_instance.get_data_product.side_effect = ClientError("Permission denied")

    syncer = DataProductsSyncer(
        kc_project_id="kc-proj",
        workspace=_make_mock_workspace(),
        owner_email="cortex-support@google.com",
        env_checker=MagicMock(),
    )
    with pytest.raises(CortexDeployError, match="Failed to sync 1 data product"):
        syncer.sync_data_products()


def test_sync_rejects_conflicting_dry_run_and_enable_apis(
    mock_bigquery_manager: MagicMock,
    mock_config_extractor: MagicMock,
) -> None:
    """Verifies `DataProductsSyncer` rejects combining `dry_run=True` and `enable_apis=True`."""
    with pytest.raises(CortexConfigError, match="--dry-run"):
        DataProductsSyncer(
            kc_project_id="kc-proj",
            workspace=_make_mock_workspace(),
            owner_email="cortex-support@google.com",
            dry_run=True,
            enable_apis=True,
        )


def test_sync_data_products_no_change_when_manifest_has_documentation(
    mock_bigquery_manager: MagicMock,
    mock_config_extractor: MagicMock,
    mock_data_product_client: MagicMock,
) -> None:
    """Verify manifest documentation does not trigger false updates when DP metadata matches."""
    extractor_instance = mock_config_extractor.return_value
    client_instance = mock_data_product_client.return_value

    mock_product = service_model.data_product.DeploymentInfo(
        id="sap_vendors",
        project_id="proj",
        location="loc",
        bigquery_dataset_id="ds",
        bigquery_table_ids=("t1",),
        manifest_info=service_model.data_product.ManifestInfo(
            category="sap",
            display_name="Vendors",
            description="Vendors description",
            documentation="# Sales Docs",
        ),
    )
    extractor_instance.extract_deployed_data_products.return_value = [mock_product]
    client_instance.is_managed_data_product.return_value = True

    existing_info = DataProductInfo(
        id="sap-vendors",
        project_id="kc-proj",
        location="loc",
        display_name="Vendors",
        description="Vendors description",
        owner_emails=("cortex-support@google.com",),
        labels=label_utils.with_framework_labels(),
        documentation=None,
    )
    existing_assets = (
        DataAssetInfo(
            id="t1",
            linked_resource="//bigquery.googleapis.com/projects/proj/datasets/ds/tables/t1",
        ),
    )
    existing_dp = DataProduct(data_product_info=existing_info, data_assets=existing_assets)
    client_instance.get_data_product.return_value = existing_dp

    syncer = DataProductsSyncer(
        kc_project_id="kc-proj",
        workspace=_make_mock_workspace(),
        owner_email="cortex-support@google.com",
        env_checker=MagicMock(),
    )

    assert (
        syncer._check_data_product_sync_status(
            deployed_data_product=mock_product,
            data_product_client=client_instance,
        )
        == service_model.status.DataplexSyncAction.NO_CHANGE
    )

    syncer.sync_data_products()
    client_instance.update_data_product.assert_not_called()


def _make_real_sync_workspace(
    product_specs: list[tuple[str, str, str, str]],
) -> MagicMock:
    """Builds a ResolvedWorkspace mock with realistic product modules for end-to-end sync tests."""
    modules: list[MagicMock] = []
    for mod_id, mod_path, project_id, dataset_id in product_specs:
        module = MagicMock()
        module.module_id = mod_id
        module.module_path = mod_path
        module.enabled = True
        module.sync_to_kc = True
        module.target_dataset.project_id = project_id
        module.target_dataset.dataset_id = dataset_id
        module.manifest.category = "source_aligned_product"
        module.manifest.display_name = mod_id
        module.manifest.description = f"Description for {mod_id}"
        module.manifest.documentation = ""
        module.manifest.labels = {}
        modules.append(module)

    workspace = MagicMock(spec=ResolvedWorkspace)
    workspace.products = tuple(modules)
    workspace.global_config = MagicMock()
    workspace.global_config.data.big_query_location = "US"
    return workspace


def test_sync_isolates_bq_extraction_failure_syncs_healthy_products_and_raises(
    mock_data_product_client: MagicMock,
) -> None:
    """A BigQuery ClientError on one product skips wiping it, syncs healthy ones, and raises."""
    client_instance = mock_data_product_client.return_value
    client_instance.get_data_product.side_effect = NotFoundError("Not found")

    healthy_labels = label_utils.get_module_labels(
        module_id="sap_healthy",
        namespaced_type="cortex.sap.products.sales_documents",
        module_type="sales_documents",
    )

    def _list_tables(*, project_id: str, dataset_id: str) -> list[TableInfo]:
        del project_id
        if dataset_id == "ds_broken":
            raise FailedOperationError("Transient BigQuery failure")
        return [TableInfo(id="sales_orders", dataset_id=dataset_id, labels=healthy_labels)]

    workspace = _make_real_sync_workspace(
        [
            ("sap_failing", "cortex.sap.products.vendors", "proj", "ds_broken"),
            ("sap_healthy", "cortex.sap.products.sales_documents", "proj", "ds_ok"),
        ]
    )

    with patch(
        "common.services.dataplex.data_products_sync.bigquery.BigQueryManager.list_dataset_tables",
        side_effect=_list_tables,
    ):
        syncer = DataProductsSyncer(
            kc_project_id="kc-proj",
            workspace=workspace,
            owner_email="cortex-support@google.com",
            env_checker=MagicMock(),
        )
        with pytest.raises(CortexDeployError, match="Failed to sync 1 data product") as exc_info:
            syncer.sync_data_products()

    assert "sap_failing" in str(exc_info.value)
    assert "sap_healthy" not in str(exc_info.value)
    # Healthy product was still created, and failing product was never touched or wiped.
    client_instance.get_data_product.assert_called_once_with(
        location="us", data_product_id="sap-healthy"
    )
    client_instance.create_data_product.assert_called_once()
    created_info = client_instance.create_data_product.call_args.kwargs["data_product_info"]
    assert created_info.id == "sap-healthy"
    client_instance.update_data_product.assert_not_called()


def test_sync_raises_cortex_deploy_error_when_all_products_fail_extraction(
    mock_data_product_client: MagicMock,
) -> None:
    """When every enabled product fails BigQuery extraction, sync fails closed with an error."""
    workspace = _make_real_sync_workspace(
        [("sap_only_product", "cortex.sap.products.vendors", "proj", "ds_broken")]
    )

    with patch(
        "common.services.dataplex.data_products_sync.bigquery.BigQueryManager.list_dataset_tables",
        side_effect=FailedOperationError("BigQuery unavailable"),
    ):
        syncer = DataProductsSyncer(
            kc_project_id="kc-proj",
            workspace=workspace,
            owner_email="cortex-support@google.com",
            env_checker=MagicMock(),
        )
        with pytest.raises(CortexDeployError, match="Failed to sync 1 data product") as exc_info:
            syncer.sync_data_products()

    assert "sap_only_product" in str(exc_info.value)
    mock_data_product_client.assert_not_called()


def test_sync_combines_extraction_and_sync_failures_in_consolidated_error(
    mock_bigquery_manager: MagicMock,
    mock_config_extractor: MagicMock,
    mock_data_product_client: MagicMock,
) -> None:
    """Extraction failures and KC sync failures are both reported in the final CortexDeployError."""
    del mock_bigquery_manager
    extractor_instance = mock_config_extractor.return_value
    client_instance = mock_data_product_client.return_value

    product_ok = service_model.data_product.DeploymentInfo(
        id="dp_ok",
        project_id="proj",
        location="loc",
        bigquery_dataset_id="ds",
        bigquery_table_ids=("t1",),
        manifest_info=service_model.data_product.ManifestInfo(
            category="source_aligned_product",
            display_name="OK",
            description="OK desc",
        ),
    )
    product_sync_err = service_model.data_product.DeploymentInfo(
        id="dp_sync_err",
        project_id="proj",
        location="loc",
        bigquery_dataset_id="ds",
        bigquery_table_ids=("t2",),
        manifest_info=service_model.data_product.ManifestInfo(
            category="source_aligned_product",
            display_name="Sync Err",
            description="Sync Err desc",
        ),
    )
    extractor_instance.extract_deployed_data_products.return_value = [product_ok, product_sync_err]
    extractor_instance.extraction_failures = ("dp_extract_err",)

    def _get_dp(location: str, data_product_id: str) -> DataProduct:
        del location
        if data_product_id == "dp-sync-err":
            raise ClientError("Dataplex error")
        raise NotFoundError("Not found")

    client_instance.get_data_product.side_effect = _get_dp

    syncer = DataProductsSyncer(
        kc_project_id="kc-proj",
        workspace=_make_mock_workspace(),
        owner_email="cortex-support@google.com",
        env_checker=MagicMock(),
    )
    with pytest.raises(CortexDeployError, match="Failed to sync 2 data product") as exc_info:
        syncer.sync_data_products()

    err_text = str(exc_info.value)
    assert "dp_extract_err" in err_text
    assert "dp_sync_err" in err_text
    assert "dp_ok" not in err_text
    client_instance.create_data_product.assert_called_once()


def test_sync_fails_closed_without_wiping_existing_assets_when_zero_tables_resolve(
    mock_bigquery_manager: MagicMock,
    mock_config_extractor: MagicMock,
    mock_data_product_client: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Zero resolved tables for an existing product with linked assets fails closed without wipe."""
    del mock_bigquery_manager
    extractor_instance = mock_config_extractor.return_value
    client_instance = mock_data_product_client.return_value

    product_zero_tables = service_model.data_product.DeploymentInfo(
        id="sap_vendors",
        project_id="proj",
        location="loc",
        bigquery_dataset_id="ds",
        bigquery_table_ids=(),
        manifest_info=service_model.data_product.ManifestInfo(
            category="source_aligned_product",
            display_name="Vendors",
            description="Vendors description",
        ),
    )
    product_healthy = service_model.data_product.DeploymentInfo(
        id="sap_customers",
        project_id="proj",
        location="loc",
        bigquery_dataset_id="ds",
        bigquery_table_ids=("customers_tbl",),
        manifest_info=service_model.data_product.ManifestInfo(
            category="source_aligned_product",
            display_name="Customers",
            description="Customers description",
        ),
    )
    extractor_instance.extract_deployed_data_products.return_value = [
        product_zero_tables,
        product_healthy,
    ]
    client_instance.is_managed_data_product.return_value = True

    existing_vendors = DataProduct(
        data_product_info=DataProductInfo(
            id="sap-vendors",
            project_id="kc-proj",
            location="loc",
            display_name="Vendors",
            description="Vendors description",
            owner_emails=("cortex-support@google.com",),
            labels=label_utils.with_framework_labels(),
        ),
        data_assets=(
            DataAssetInfo(
                id="vendors_md",
                resource_name="projects/kc-proj/locations/loc/dataProducts/sap-vendors/dataAssets/vendors_md",
                linked_resource="//bigquery.googleapis.com/projects/proj/datasets/ds/tables/vendors_md",
            ),
        ),
    )

    def _get_dp(location: str, data_product_id: str) -> DataProduct:
        del location
        if data_product_id == "sap-vendors":
            return existing_vendors
        raise NotFoundError("Not found")

    client_instance.get_data_product.side_effect = _get_dp

    caplog.set_level(logging.ERROR)
    syncer = DataProductsSyncer(
        kc_project_id="kc-proj",
        workspace=_make_mock_workspace(),
        owner_email="cortex-support@google.com",
        env_checker=MagicMock(),
    )
    with pytest.raises(CortexDeployError, match="Failed to sync 1 data product") as exc_info:
        syncer.sync_data_products()

    assert "sap_vendors" in str(exc_info.value)
    assert "sap_customers" not in str(exc_info.value)
    assert "zero BigQuery tables matched" in caplog.text
    assert "syncToKc: false" in caplog.text
    assert "enabled: false" in caplog.text
    client_instance.update_data_product.assert_not_called()
    client_instance.create_data_product.assert_called_once()
    created_info = client_instance.create_data_product.call_args.kwargs["data_product_info"]
    assert created_info.id == "sap-customers"


def test_sync_allows_creating_new_product_or_updating_empty_product_with_zero_tables(
    mock_bigquery_manager: MagicMock,
    mock_config_extractor: MagicMock,
    mock_data_product_client: MagicMock,
) -> None:
    """Zero tables still allows creating a new product or updating an already-empty product."""
    del mock_bigquery_manager
    extractor_instance = mock_config_extractor.return_value
    client_instance = mock_data_product_client.return_value

    product_new = service_model.data_product.DeploymentInfo(
        id="sap_new_empty",
        project_id="proj",
        location="loc",
        bigquery_dataset_id="ds",
        bigquery_table_ids=(),
        manifest_info=service_model.data_product.ManifestInfo(
            category="source_aligned_product",
            display_name="New Empty",
            description="New empty product",
        ),
    )
    product_existing_empty = service_model.data_product.DeploymentInfo(
        id="sap_existing_empty",
        project_id="proj",
        location="loc",
        bigquery_dataset_id="ds",
        bigquery_table_ids=(),
        manifest_info=service_model.data_product.ManifestInfo(
            category="source_aligned_product",
            display_name="Existing Empty Updated",
            description="Updated description",
        ),
    )
    extractor_instance.extract_deployed_data_products.return_value = [
        product_new,
        product_existing_empty,
    ]
    client_instance.is_managed_data_product.return_value = True

    existing_empty = DataProduct(
        data_product_info=DataProductInfo(
            id="sap-existing-empty",
            project_id="kc-proj",
            location="loc",
            display_name="Existing Empty",
            description="Old description",
            owner_emails=("cortex-support@google.com",),
            labels=label_utils.with_framework_labels(),
        ),
        data_assets=(),
    )

    def _get_dp(location: str, data_product_id: str) -> DataProduct:
        del location
        if data_product_id == "sap-existing-empty":
            return existing_empty
        raise NotFoundError("Not found")

    client_instance.get_data_product.side_effect = _get_dp

    syncer = DataProductsSyncer(
        kc_project_id="kc-proj",
        workspace=_make_mock_workspace(),
        owner_email="cortex-support@google.com",
        env_checker=MagicMock(),
    )
    syncer.sync_data_products()

    client_instance.create_data_product.assert_called_once()
    assert (
        client_instance.create_data_product.call_args.kwargs["data_product_info"].id
        == "sap-new-empty"
    )
    client_instance.update_data_product.assert_called_once()
    assert (
        client_instance.update_data_product.call_args.kwargs["data_product_info"].id
        == "sap-existing-empty"
    )


def test_sync_fails_closed_end_to_end_when_table_label_drift_resolves_zero_tables(
    mock_data_product_client: MagicMock,
) -> None:
    """Label drift causing zero resolved tables for an existing product fails closed end-to-end."""
    client_instance = mock_data_product_client.return_value
    client_instance.is_managed_data_product.return_value = True
    client_instance.get_data_product.return_value = DataProduct(
        data_product_info=DataProductInfo(
            id="sap-vendors",
            project_id="kc-proj",
            location="us",
            display_name="sap_vendors",
            description="Description for sap_vendors",
            owner_emails=("cortex-support@google.com",),
            labels=label_utils.with_framework_labels(),
        ),
        data_assets=(
            DataAssetInfo(
                id="vendors_md",
                resource_name="projects/kc-proj/locations/us/dataProducts/sap-vendors/dataAssets/vendors_md",
                linked_resource="//bigquery.googleapis.com/projects/proj/datasets/ds_vendors/tables/vendors_md",
            ),
        ),
    )

    drifted_labels = label_utils.get_module_labels(
        module_id="different_instance",
        namespaced_type="cortex.sap.products.vendors",
        module_type="vendors",
    )
    workspace = _make_real_sync_workspace(
        [("sap_vendors", "cortex.sap.products.vendors", "proj", "ds_vendors")]
    )

    with patch(
        "common.services.dataplex.data_products_sync.bigquery.BigQueryManager.list_dataset_tables",
        return_value=[TableInfo(id="vendors_md", dataset_id="ds_vendors", labels=drifted_labels)],
    ):
        syncer = DataProductsSyncer(
            kc_project_id="kc-proj",
            workspace=workspace,
            owner_email="cortex-support@google.com",
            env_checker=MagicMock(),
        )
        with pytest.raises(CortexDeployError, match="Failed to sync 1 data product") as exc_info:
            syncer.sync_data_products()

    assert "sap_vendors" in str(exc_info.value)
    client_instance.update_data_product.assert_not_called()


def test_sync_updates_product_when_duplicate_existing_assets_exist_for_same_resource(
    mock_bigquery_manager: MagicMock,
    mock_config_extractor: MagicMock,
    mock_data_product_client: MagicMock,
) -> None:
    """Duplicate KC DataAssets for one BigQuery table trigger NEEDS_UPDATE instead of NO_CHANGE."""
    del mock_bigquery_manager
    extractor_instance = mock_config_extractor.return_value
    client_instance = mock_data_product_client.return_value

    deployed_product = service_model.data_product.DeploymentInfo(
        id="sap_vendors",
        project_id="proj",
        location="us",
        bigquery_dataset_id="ds_vendors",
        bigquery_table_ids=("vendors_md",),
        manifest_info=service_model.data_product.ManifestInfo(
            category="source_aligned_product",
            display_name="Vendors",
            description="Vendors description",
        ),
    )
    extractor_instance.extract_deployed_data_products.return_value = [deployed_product]
    client_instance.is_managed_data_product.return_value = True

    linked_resource = (
        "//bigquery.googleapis.com/projects/proj/datasets/ds_vendors/tables/vendors_md"
    )
    parent = "projects/kc-proj/locations/us/dataProducts/sap-vendors"
    existing_product = DataProduct(
        data_product_info=DataProductInfo(
            id="sap-vendors",
            project_id="kc-proj",
            location="us",
            display_name="Vendors",
            description="Vendors description",
            owner_emails=("cortex-support@google.com",),
            labels=label_utils.with_framework_labels({"module_category": "source_aligned_product"}),
        ),
        data_assets=(
            DataAssetInfo(
                id="vendors_md_1",
                resource_name=f"{parent}/dataAssets/vendors_md_1",
                linked_resource=linked_resource,
            ),
            DataAssetInfo(
                id="vendors_md_2",
                resource_name=f"{parent}/dataAssets/vendors_md_2",
                linked_resource=linked_resource,
            ),
        ),
    )
    client_instance.get_data_product.return_value = existing_product

    syncer = DataProductsSyncer(
        kc_project_id="kc-proj",
        workspace=_make_mock_workspace(),
        owner_email="cortex-support@google.com",
        env_checker=MagicMock(),
    )
    syncer.sync_data_products()

    client_instance.update_data_product.assert_called_once()

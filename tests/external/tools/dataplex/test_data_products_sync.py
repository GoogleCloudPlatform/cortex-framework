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
from common.clients.dataplex.model import (
    BigQueryAssetLinks,
    BigQueryTableInfo,
    DataAssetInfo,
    DataProduct,
    DataProductInfo,
)
from common.clients.model.exception import ClientError, NotFoundError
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
        "common.services.dataplex.data_products_sync.config_extractor.DataProductHandler"
    ) as mock_class:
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

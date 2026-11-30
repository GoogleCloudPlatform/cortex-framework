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

import logging
from unittest.mock import Mock, call, patch

import pytest
from google.api_core.exceptions import GoogleAPICallError, PermissionDenied
from google.auth.exceptions import GoogleAuthError

from common.errors import CortexGcpError
from common.schemas.config_schema import DataProductModuleConfig, DatasetConfig, GlobalConfig
from common.services.gcp_environment_checker import GcpEnvironmentChecker, PreflightScope


@pytest.fixture
def mock_config():
    return GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "datasets": [
                    {"id": "src1", "projectId": "proj-src", "datasetId": "ds_src"},
                    {"id": "tgt1", "projectId": "proj-tgt", "datasetId": "ds_tgt"},
                ],
                "modules": {
                    "foundation": [
                        {
                            "moduleId": "sap_ecc",
                            "modulePath": "cortex.sap.foundations.sap",
                            "dataSourceId": "src1",
                            "dataTargetId": "tgt1",
                            "moduleSettings": {"sapVersion": "ecc", "mandt": "100"},
                        }
                    ],
                    "product": [],
                },
            },
            "deployment": {
                "targets": [
                    {
                        "enabled": True,
                        "type": "dataform",
                        "targetSettings": {
                            "repositoryProjectId": "proj-df",
                            "repositoryRegion": "us-central1",
                            "repositoryName": "repo",
                            "workspaceName": "ws",
                            "serviceAccount": "sa@proj-df.iam.gserviceaccount.com",
                        },
                    }
                ]
            },
        }
    )


def test_validate_all_success(mock_config):
    with (
        patch("common.services.gcp_environment_checker.ServiceUsageClient") as MockSU,
        patch("google.cloud.bigquery.Client") as MockBQClient,
    ):
        su_instance = MockSU.return_value
        su_instance.is_api_enabled.return_value = True

        mock_dataset = MockBQClient.return_value.get_dataset.return_value
        mock_dataset.location = "US"

        checker = GcpEnvironmentChecker(mock_config)
        assert checker.validate_all()


def test_validate_all_missing_api(mock_config):
    with (
        patch("common.services.gcp_environment_checker.ServiceUsageClient") as MockSU,
        patch("google.cloud.bigquery.Client"),
        patch.object(GcpEnvironmentChecker, "_is_interactive_stdin", return_value=True),
        patch("builtins.input", return_value="n") as mock_input,
    ):
        su_instance = MockSU.return_value
        su_instance.is_api_enabled.return_value = False

        checker = GcpEnvironmentChecker(mock_config)
        with pytest.raises(CortexGcpError):
            checker.validate_all()
        mock_input.assert_called_once()


def test_validate_apis_checks_correct_apis(mock_config):
    with patch("common.services.gcp_environment_checker.ServiceUsageClient") as MockSU:
        su_instance = MockSU.return_value
        su_instance.is_api_enabled.return_value = True

        checker = GcpEnvironmentChecker(mock_config)
        assert checker.validate_apis()

        expected_calls = [
            ("proj-src", "bigquery.googleapis.com"),
            ("proj-tgt", "bigquery.googleapis.com"),
        ]
        called_args = [
            (call.args[0], call.args[1]) for call in su_instance.is_api_enabled.call_args_list
        ]
        for call in expected_calls:
            assert call in called_args
        assert ("proj-df", "dataform.googleapis.com") not in called_args


@pytest.mark.parametrize(
    "scope",
    [
        PreflightScope.BUILD_INPUTS,
        PreflightScope.DEPLOYMENT_TARGETS,
        PreflightScope.ALL,
    ],
)
def test_get_required_apis_never_returns_dataform_api_for_any_scope(mock_config, scope):
    checker = GcpEnvironmentChecker(mock_config)
    apis_by_project = checker._get_required_apis(scope=scope)
    assert "proj-df" not in apis_by_project
    for apis in apis_by_project.values():
        assert "dataform.googleapis.com" not in apis


_STORAGE_ON_SOURCE = {"proj-src": {"storage.googleapis.com"}}


def test_validate_apis_checks_additional_apis_with_the_configured_ones(mock_config):
    with patch("common.services.gcp_environment_checker.ServiceUsageClient") as MockSU:
        su_instance = MockSU.return_value
        su_instance.is_api_enabled.return_value = True

        checker = GcpEnvironmentChecker(mock_config)
        assert checker.validate_apis(additional_apis=_STORAGE_ON_SOURCE)

        called_args = [
            (call.args[0], call.args[1]) for call in su_instance.is_api_enabled.call_args_list
        ]
        assert ("proj-src", "storage.googleapis.com") in called_args
        assert ("proj-src", "bigquery.googleapis.com") in called_args


def test_validate_apis_requires_no_storage_api_on_its_own(mock_config):
    with patch("common.services.gcp_environment_checker.ServiceUsageClient") as MockSU:
        su_instance = MockSU.return_value
        su_instance.is_api_enabled.return_value = True

        checker = GcpEnvironmentChecker(mock_config)
        assert checker.validate_apis()

        called_args = [
            (call.args[0], call.args[1]) for call in su_instance.is_api_enabled.call_args_list
        ]
        assert ("proj-src", "storage.googleapis.com") not in called_args


_SOURCE_DATASET = {("proj-src", "ds_src")}


def test_validate_all_forwards_additional_apis_and_provisionable_datasets(mock_config):
    checker = GcpEnvironmentChecker(mock_config)
    with (
        patch.object(checker, "validate_apis", return_value=True) as mock_apis,
        patch.object(checker, "validate_datasets", return_value=True) as mock_datasets,
        patch.object(checker, "validate_dataset_location", return_value=True),
        patch.object(checker, "validate_analytics_hub_datasets", return_value=True),
        patch.object(checker, "validate_catalog_capacity", return_value=True),
    ):
        assert checker.validate_all(
            additional_apis=_STORAGE_ON_SOURCE, provisionable_datasets=_SOURCE_DATASET
        )

    mock_apis.assert_called_once_with(additional_apis=_STORAGE_ON_SOURCE)
    mock_datasets.assert_called_once_with(provisionable_datasets=_SOURCE_DATASET)


def test_validate_apis_enables_additional_api_when_missing_and_enable_apis_true(mock_config):
    with patch("common.services.gcp_environment_checker.ServiceUsageClient") as MockSU:
        su_instance = MockSU.return_value

        def is_api_enabled_side_effect(proj, api):
            return api != "storage.googleapis.com"

        su_instance.is_api_enabled.side_effect = is_api_enabled_side_effect
        su_instance.enable_api.return_value = True

        checker = GcpEnvironmentChecker(mock_config, enable_apis=True)
        assert checker.validate_apis(additional_apis=_STORAGE_ON_SOURCE)

        su_instance.enable_api.assert_called_once_with("proj-src", "storage.googleapis.com")


def test_validate_apis_prompts_for_additional_api_and_succeeds_when_accepted(mock_config):
    with (
        patch("common.services.gcp_environment_checker.ServiceUsageClient") as MockSU,
        patch.object(GcpEnvironmentChecker, "_is_interactive_stdin", return_value=True),
        patch("builtins.input", return_value="y"),
    ):
        su_instance = MockSU.return_value

        def is_api_enabled_side_effect(proj, api):
            return api != "storage.googleapis.com"

        su_instance.is_api_enabled.side_effect = is_api_enabled_side_effect
        su_instance.enable_api.return_value = True

        checker = GcpEnvironmentChecker(mock_config, enable_apis=False)
        assert checker.validate_apis(additional_apis=_STORAGE_ON_SOURCE)

        su_instance.enable_api.assert_called_once_with("proj-src", "storage.googleapis.com")


def test_validate_apis_prompts_for_additional_api_and_fails_when_denied(mock_config):
    with (
        patch("common.services.gcp_environment_checker.ServiceUsageClient") as MockSU,
        patch.object(GcpEnvironmentChecker, "_is_interactive_stdin", return_value=True),
        patch("builtins.input", return_value="n") as mock_input,
    ):
        su_instance = MockSU.return_value

        def is_api_enabled_side_effect(proj, api):
            return api != "storage.googleapis.com"

        su_instance.is_api_enabled.side_effect = is_api_enabled_side_effect

        checker = GcpEnvironmentChecker(mock_config, enable_apis=False)
        with pytest.raises(CortexGcpError, match="are required but not enabled"):
            checker.validate_apis(additional_apis=_STORAGE_ON_SOURCE)

        mock_input.assert_called_once()
        su_instance.enable_api.assert_not_called()


def test_validate_datasets_creates_missing_provisionable_source(mock_config):
    with (
        patch("common.services.gcp_environment_checker.BigQueryManager") as MockBQC,
        patch.object(GcpEnvironmentChecker, "_is_interactive_stdin", return_value=True),
        patch("builtins.input", return_value="y"),
    ):
        bqc_instance = MockBQC.return_value
        bqc_instance.create_dataset.return_value = True

        def get_dataset_side_effect(proj, ds):
            if ds == "ds_src":
                return None
            return Mock()

        bqc_instance.get_dataset.side_effect = get_dataset_side_effect

        checker = GcpEnvironmentChecker(mock_config)
        assert checker.validate_datasets(provisionable_datasets=_SOURCE_DATASET)
        bqc_instance.create_dataset.assert_called_once_with("proj-src", "ds_src", location="US")


def test_validate_datasets_build_inputs_creates_provisionable_source_only(mock_config):
    mock_bq = Mock()
    mock_bq.get_dataset.return_value = None
    mock_bq.create_dataset.return_value = True
    checker = GcpEnvironmentChecker(mock_config, create_datasets=True, bq_manager=mock_bq)

    assert checker.validate_datasets(
        scope=PreflightScope.BUILD_INPUTS, provisionable_datasets=_SOURCE_DATASET
    )

    # Target datasets are neither looked up nor created by the build-input checks.
    mock_bq.get_dataset.assert_called_once_with("proj-src", "ds_src")
    mock_bq.create_dataset.assert_called_once_with("proj-src", "ds_src", location="US")


def test_validate_datasets_deployment_targets_ignores_provisionable_datasets(mock_config):
    mock_bq = Mock()
    mock_bq.get_dataset.return_value = None
    mock_bq.create_dataset.return_value = True
    checker = GcpEnvironmentChecker(mock_config, create_datasets=True, bq_manager=mock_bq)

    assert checker.validate_datasets(
        scope=PreflightScope.DEPLOYMENT_TARGETS, provisionable_datasets=_SOURCE_DATASET
    )

    # The source dataset is a build input: the target checks neither look it up nor create it.
    looked_up = {c.args for c in mock_bq.get_dataset.call_args_list}
    created = {c.args for c in mock_bq.create_dataset.call_args_list}
    assert looked_up == created == {("proj-tgt", "ds_tgt"), ("proj-tgt", "dataform_assertions")}


def test_validate_datasets_prompts_once_for_provisionable_and_target_datasets(
    mock_config, monkeypatch
):
    mock_bq = Mock()
    mock_bq.get_dataset.return_value = None
    mock_bq.create_dataset.return_value = True
    prompts = []

    def fake_input(prompt):
        prompts.append(prompt)
        return "y"

    monkeypatch.setattr(GcpEnvironmentChecker, "_is_interactive_stdin", staticmethod(lambda: True))
    monkeypatch.setattr("builtins.input", fake_input)
    checker = GcpEnvironmentChecker(mock_config, bq_manager=mock_bq)

    assert checker.validate_datasets(provisionable_datasets=_SOURCE_DATASET)

    assert len(prompts) == 1
    assert "ds_src (proj-src)" in prompts[0]
    assert "ds_tgt (proj-tgt)" in prompts[0]


def test_validate_datasets_requires_existing_source_by_default(mock_config):
    with patch("common.services.gcp_environment_checker.BigQueryManager") as MockBQC:
        bqc_instance = MockBQC.return_value

        def get_dataset_side_effect(proj, ds):
            if ds == "ds_src":
                return None
            return Mock()

        bqc_instance.get_dataset.side_effect = get_dataset_side_effect

        checker = GcpEnvironmentChecker(mock_config)
        with pytest.raises(CortexGcpError, match="Source datasets are missing"):
            checker.validate_datasets()


def test_validate_datasets_all_exist_success(mock_config):
    with patch("common.services.gcp_environment_checker.BigQueryManager") as MockBQC:
        bqc_instance = MockBQC.return_value
        bqc_instance.get_dataset.return_value = Mock()

        checker = GcpEnvironmentChecker(mock_config)
        assert checker.validate_datasets()


def test_validate_datasets_missing_target_created(mock_config):
    with patch("common.services.gcp_environment_checker.BigQueryManager") as MockBQC:
        bqc_instance = MockBQC.return_value

        def get_dataset_side_effect(proj, ds):
            if ds == "ds_tgt":
                return None
            return Mock()

        bqc_instance.get_dataset.side_effect = get_dataset_side_effect
        bqc_instance.create_dataset.return_value = True

        checker = GcpEnvironmentChecker(mock_config, create_datasets=True)
        assert checker.validate_datasets()
        bqc_instance.create_dataset.assert_called_once_with("proj-tgt", "ds_tgt", location="US")


def test_validate_datasets_missing_target_prompt_yes(mock_config):
    with (
        patch("common.services.gcp_environment_checker.BigQueryManager") as MockBQC,
        patch.object(GcpEnvironmentChecker, "_is_interactive_stdin", return_value=True),
        patch("builtins.input", return_value="y"),
    ):
        bqc_instance = MockBQC.return_value

        def get_dataset_side_effect(proj, ds):
            if ds == "ds_tgt":
                return None
            return Mock()

        bqc_instance.get_dataset.side_effect = get_dataset_side_effect
        bqc_instance.create_dataset.return_value = True

        checker = GcpEnvironmentChecker(mock_config, create_datasets=False)
        assert checker.validate_datasets()
        bqc_instance.create_dataset.assert_called_once_with("proj-tgt", "ds_tgt", location="US")


def test_validate_datasets_missing_target_prompt_no(mock_config):
    with (
        patch("common.services.gcp_environment_checker.BigQueryManager") as MockBQC,
        patch.object(GcpEnvironmentChecker, "_is_interactive_stdin", return_value=True),
        patch("builtins.input", return_value="n") as mock_input,
    ):
        bqc_instance = MockBQC.return_value

        def get_dataset_side_effect(proj, ds):
            if ds == "ds_tgt":
                return None
            return Mock()

        bqc_instance.get_dataset.side_effect = get_dataset_side_effect

        checker = GcpEnvironmentChecker(mock_config, create_datasets=False)
        with pytest.raises(
            CortexGcpError, match="Target datasets are missing and could not be created"
        ):
            checker.validate_datasets()
        mock_input.assert_called_once()
        bqc_instance.create_dataset.assert_not_called()


def test_validate_datasets_product_module_checked(mock_config):
    mock_config.data.datasets.append(
        DatasetConfig.model_validate(
            {"id": "tgt-prod", "projectId": "proj-tgt", "datasetId": "ds_prod"}
        )
    )
    mock_config.data.modules.product = [
        DataProductModuleConfig.model_validate(
            {
                "moduleId": "prod1",
                "modulePath": "cortex.sap.products.customers",
                "dataTargetId": "tgt-prod",
            }
        )
    ]
    with patch("common.services.gcp_environment_checker.BigQueryManager") as MockBQC:
        bqc_instance = MockBQC.return_value
        bqc_instance.get_dataset.return_value = Mock()

        checker = GcpEnvironmentChecker(mock_config)
        assert checker.validate_datasets()
        bqc_instance.get_dataset.assert_any_call("proj-tgt", "ds_prod")


def test_validate_dataset_location_success(mock_config):
    with patch("common.services.gcp_environment_checker.BigQueryManager") as MockBQC:
        bqc_instance = MockBQC.return_value
        mock_ds = Mock()
        mock_ds.location = "US"
        bqc_instance.get_dataset.return_value = mock_ds
        bqc_instance.is_dataset_in_location.return_value = True

        checker = GcpEnvironmentChecker(mock_config)
        assert checker.validate_dataset_location()


def test_validate_dataset_location_mismatch(mock_config):
    with patch("common.services.gcp_environment_checker.BigQueryManager") as MockBQC:
        bqc_instance = MockBQC.return_value
        mock_ds = Mock()
        mock_ds.location = "EU"  # Configured is "US"
        bqc_instance.get_dataset.return_value = mock_ds
        bqc_instance.is_dataset_in_location.return_value = False

        checker = GcpEnvironmentChecker(mock_config)
        with pytest.raises(CortexGcpError, match="Dataset validations failed"):
            checker.validate_dataset_location()


def test_validate_dataset_location_missing(mock_config):
    with patch("common.services.gcp_environment_checker.BigQueryManager") as MockBQC:
        bqc_instance = MockBQC.return_value
        bqc_instance.get_dataset.return_value = None
        bqc_instance.is_dataset_in_location.return_value = False

        checker = GcpEnvironmentChecker(mock_config)
        with pytest.raises(CortexGcpError, match="Dataset validations failed"):
            checker.validate_dataset_location()


def test_validate_dataset_location_target_success(mock_config):
    with patch("common.services.gcp_environment_checker.BigQueryManager") as MockBQC:
        bqc_instance = MockBQC.return_value

        mock_ds = Mock()
        mock_ds.location = "US"
        bqc_instance.get_dataset.return_value = mock_ds
        bqc_instance.is_dataset_in_location.return_value = True

        checker = GcpEnvironmentChecker(mock_config)
        assert checker.validate_dataset_location()


def test_validate_dataset_location_target_mismatch(mock_config):
    with patch("common.services.gcp_environment_checker.BigQueryManager") as MockBQC:
        bqc_instance = MockBQC.return_value

        def get_dataset_side_effect(proj, ds):
            if ds == "ds_tgt":
                mock_ds = Mock()
                mock_ds.location = "EU"
                return mock_ds
            elif ds == "ds_src":
                mock_ds = Mock()
                mock_ds.location = "US"
                return mock_ds
            return None

        def is_dataset_in_location_side_effect(proj, ds, loc):
            if ds == "ds_tgt":
                return False
            elif ds == "ds_src":
                return True
            return False

        bqc_instance.get_dataset.side_effect = get_dataset_side_effect
        bqc_instance.is_dataset_in_location.side_effect = is_dataset_in_location_side_effect

        checker = GcpEnvironmentChecker(mock_config)
        with pytest.raises(CortexGcpError, match="Dataset validations failed"):
            checker.validate_dataset_location()


def test_validate_dataset_location_target_missing(mock_config):
    with patch("common.services.gcp_environment_checker.BigQueryManager") as MockBQC:
        bqc_instance = MockBQC.return_value

        def get_dataset_side_effect(proj, ds):
            if ds == "ds_src":
                mock_ds = Mock()
                mock_ds.location = "US"
                return mock_ds
            return None

        def is_dataset_in_location_side_effect(proj, ds, loc):
            return ds == "ds_src"

        bqc_instance.get_dataset.side_effect = get_dataset_side_effect
        bqc_instance.is_dataset_in_location.side_effect = is_dataset_in_location_side_effect

        checker = GcpEnvironmentChecker(mock_config)
        assert checker.validate_dataset_location()


def test_validate_apis_handles_client_library_error(mock_config):
    with (
        patch("common.services.gcp_environment_checker.ServiceUsageClient") as MockSU,
        patch("builtins.input") as mock_input,
    ):
        su_instance = MockSU.return_value
        su_instance.is_api_enabled.side_effect = GoogleAuthError(
            "AuthMetadataPluginCallback raised exception!"
        )

        checker = GcpEnvironmentChecker(mock_config)
        with pytest.raises(CortexGcpError, match="Unable to check API"):
            checker.validate_apis()
        mock_input.assert_not_called()


def test_get_required_apis_with_catalogs(mock_config):
    mock_catalog = Mock(
        enabled=True, connection_settings=Mock(project_id="proj-cat", location="us")
    )
    with patch.object(mock_config.data.modules, "catalogs", [mock_catalog], create=True):
        checker = GcpEnvironmentChecker(mock_config)
        apis = checker._get_required_apis()
        assert "biglake.googleapis.com" in apis["proj-cat"]
        assert "bigquery.googleapis.com" in apis["proj-cat"]
        assert "bigqueryreservation.googleapis.com" in apis["proj-cat"]
        assert "cloudresourcemanager.googleapis.com" in apis["proj-cat"]


def test_validate_catalog_capacity_success(mock_config):
    mock_catalog = Mock(
        enabled=True, connection_settings=Mock(project_id="proj-cat", location="us")
    )
    with patch.object(mock_config.data.modules, "catalogs", [mock_catalog], create=True):
        mock_rm = Mock()
        mock_rm.get_project_ancestry.return_value = ["projects/proj-cat", "folders/111"]
        mock_res_client = Mock()
        mock_res_client.has_enterprise_plus_query_assignment.return_value = True

        checker = GcpEnvironmentChecker(
            mock_config, resource_manager_client=mock_rm, bq_reservation_client=mock_res_client
        )
        assert checker.validate_catalog_capacity() is True
        mock_rm.get_project_ancestry.assert_called_once_with("proj-cat")
        mock_res_client.has_enterprise_plus_query_assignment.assert_called_once_with(
            project_id="proj-cat",
            location="us",
            assignee_candidates=["projects/proj-cat", "folders/111"],
        )


def test_validate_catalog_capacity_missing_project(mock_config):
    mock_catalog = Mock(
        enabled=True, connection_settings=Mock(project_id="proj-cat", location="us")
    )
    with patch.object(mock_config.data.modules, "catalogs", [mock_catalog], create=True):
        mock_rm = Mock()
        mock_rm.get_project_ancestry.side_effect = GoogleAPICallError("Permission denied")

        checker = GcpEnvironmentChecker(mock_config, resource_manager_client=mock_rm)
        with pytest.raises(CortexGcpError, match="Unable to access catalog project 'proj-cat'"):
            checker.validate_catalog_capacity()


def test_validate_catalog_capacity_missing_reservation(mock_config):
    mock_catalog = Mock(
        enabled=True, connection_settings=Mock(project_id="proj-cat", location="us")
    )
    with patch.object(mock_config.data.modules, "catalogs", [mock_catalog], create=True):
        mock_rm = Mock()
        mock_rm.get_project_ancestry.return_value = ["projects/proj-cat"]
        mock_res_client = Mock()
        mock_res_client.has_enterprise_plus_query_assignment.return_value = False

        checker = GcpEnvironmentChecker(
            mock_config, resource_manager_client=mock_rm, bq_reservation_client=mock_res_client
        )
        with pytest.raises(
            CortexGcpError, match="lacks an ENTERPRISE_PLUS reservation query assignment"
        ):
            checker.validate_catalog_capacity()


def test_get_required_apis_with_analytics_hub_catalog(mock_config):
    mock_catalog = Mock(
        enabled=True,
        type="analytics_hub",
        connection_settings=Mock(project_id="proj-ah", location="us"),
    )
    with patch.object(mock_config.data.modules, "catalogs", [mock_catalog], create=True):
        checker = GcpEnvironmentChecker(mock_config)
        apis = checker._get_required_apis()
        assert "analyticshub.googleapis.com" in apis["proj-ah"]
        assert "bigquery.googleapis.com" in apis["proj-ah"]
        assert "biglake.googleapis.com" not in apis["proj-ah"]


def test_validate_catalog_capacity_skips_analytics_hub(mock_config):
    mock_catalog = Mock(
        enabled=True,
        type="analytics_hub",
        connection_settings=Mock(project_id="proj-ah", location="us"),
    )
    with patch.object(mock_config.data.modules, "catalogs", [mock_catalog], create=True):
        mock_rm = Mock()
        mock_res_client = Mock()
        checker = GcpEnvironmentChecker(
            mock_config, resource_manager_client=mock_rm, bq_reservation_client=mock_res_client
        )
        assert checker.validate_catalog_capacity() is True
        mock_rm.get_project_ancestry.assert_not_called()
        mock_res_client.has_enterprise_plus_query_assignment.assert_not_called()


# --- Analytics Hub linked dataset validation -----------------------------------------------

LISTING = "projects/123456789012/locations/us-east4/dataExchanges/ex/listings/list1"


def _ah_catalog(listing_id=None, location=None):
    return Mock(
        id="ah_cat",
        enabled=True,
        type="analytics_hub",
        connection_settings=Mock(
            project_id="proj-ah", dataset_id="ds-ah", listing_id=listing_id, location=location
        ),
    )


def _bq_dataset(props, location="US"):
    return Mock(location=location, to_api_repr=Mock(return_value=props))


LINKED_PROPS = {"type": "LINKED", "linkedDatasetMetadata": {"linkState": "LINKED"}}


def _checker(mock_config, catalog, dataset, *, in_location=True, sub=None, listing=None):
    mock_bq = Mock()
    mock_bq.get_dataset.return_value = dataset
    mock_bq.is_dataset_in_location.return_value = in_location
    mock_ah = Mock()
    if isinstance(sub, Exception):
        mock_ah.find_subscription_for_dataset.side_effect = sub
    else:
        mock_ah.find_subscription_for_dataset.return_value = sub
    mock_ah.discover_listing_for_dataset.return_value = listing
    patcher = patch.object(mock_config.data.modules, "catalogs", [catalog], create=True)
    patcher.start()
    checker = GcpEnvironmentChecker(mock_config, bq_manager=mock_bq, analytics_hub_client=mock_ah)
    return checker, mock_bq, mock_ah, patcher


@pytest.fixture
def ah_env(mock_config):
    """Factory building a checker with mocked BigQuery + Analytics Hub clients."""
    patchers = []

    def _make(**kwargs):
        catalog = kwargs.pop("catalog", _ah_catalog())
        dataset = kwargs.pop("dataset", _bq_dataset(LINKED_PROPS))
        checker, mock_bq, mock_ah, patcher = _checker(mock_config, catalog, dataset, **kwargs)
        patchers.append(patcher)
        return checker, mock_bq, mock_ah

    yield _make
    for p in patchers:
        p.stop()


def _sub(state):
    from common.clients.analytics_hub import SubscriptionInfo

    return SubscriptionInfo(
        name="projects/proj-ah/locations/us/subscriptions/s1",
        state=state,
        listing=LISTING,
        linked_datasets=("projects/123/datasets/ds-ah",),
    )


def _listing(locations):
    from common.clients.analytics_hub import ListingInfo

    return ListingInfo(name=LISTING, available_locations=tuple(locations))


@pytest.mark.parametrize(
    "props",
    [
        LINKED_PROPS,
        {"type": "LINKED", "linkedDatasetMetadata": {"linkState": "LINK_STATE_UNSPECIFIED"}},
        {"type": "LINKED", "linkedDatasetMetadata": {}},
        {"type": "LINKED"},
    ],
)
def test_analytics_hub_queryable_link_states_pass(ah_env, props):
    checker, mock_bq, _ = ah_env(dataset=_bq_dataset(props), sub=_sub("STATE_ACTIVE"))
    assert checker.validate_analytics_hub_datasets() is True
    mock_bq.get_dataset.assert_called_with("proj-ah", "ds-ah")


def test_analytics_hub_unlinked_fails(ah_env):
    checker, _, mock_ah = ah_env(
        dataset=_bq_dataset({"type": "LINKED", "linkedDatasetMetadata": {"linkState": "UNLINKED"}})
    )
    with pytest.raises(CortexGcpError, match="'proj-ah.ds-ah' is UNLINKED"):
        checker.validate_analytics_hub_datasets()
    mock_ah.find_subscription_for_dataset.assert_not_called()


def test_analytics_hub_unknown_link_state_warns(ah_env, caplog):
    checker, _, _ = ah_env(
        dataset=_bq_dataset({"type": "LINKED", "linkedDatasetMetadata": {"linkState": "NEW_X"}})
    )
    assert checker.validate_analytics_hub_datasets() is True
    assert "Unrecognized linkState 'NEW_X'" in caplog.text


def test_analytics_hub_missing_dataset_fails(ah_env):
    checker, _, _ = ah_env(dataset=None)
    with pytest.raises(
        CortexGcpError, match="Analytics Hub linked dataset 'proj-ah.ds-ah' does not exist"
    ):
        checker.validate_analytics_hub_datasets()


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        ("STATE_STALE", "is STALE"),
        ("STATE_INACTIVE", "is INACTIVE"),
        ("STATE_SOMETHING_NEW", "unexpected state 'STATE_SOMETHING_NEW'"),
    ],
)
def test_analytics_hub_subscription_state_warns_but_passes(ah_env, caplog, state, expected):
    checker, _, mock_ah = ah_env(sub=_sub(state))
    assert checker.validate_analytics_hub_datasets() is True
    mock_ah.find_subscription_for_dataset.assert_called_once_with("proj-ah", "US", "ds-ah")
    assert expected in caplog.text


def test_analytics_hub_subscription_lookup_error_warns(ah_env, caplog):
    checker, _, _ = ah_env(sub=GoogleAPICallError("denied"))
    assert checker.validate_analytics_hub_datasets() is True
    assert "skipping subscription-state check" in caplog.text


def test_analytics_hub_no_subscription_logs_info(ah_env, caplog):
    caplog.set_level("INFO")
    checker, _, _ = ah_env(sub=None)
    assert checker.validate_analytics_hub_datasets() is True
    assert "No Analytics Hub subscription found" in caplog.text


def test_analytics_hub_non_linked_dataset_warns_and_skips_link_checks(ah_env, caplog):
    checker, mock_bq, mock_ah = ah_env(dataset=_bq_dataset({"type": "DEFAULT"}))
    assert checker.validate_analytics_hub_datasets() is True
    assert "which is not a linked dataset" in caplog.text
    mock_ah.find_subscription_for_dataset.assert_not_called()
    mock_bq.is_dataset_in_location.assert_called_once_with("proj-ah", "ds-ah", "US")


def test_analytics_hub_non_linked_dataset_region_mismatch_warns_without_listing(ah_env, caplog):
    """Regression: a copied dataset must not hard-fail on the listing's region list."""
    checker, _, mock_ah = ah_env(
        catalog=_ah_catalog(listing_id=LISTING),
        dataset=_bq_dataset({"type": "DEFAULT"}, location="us-east4"),
        in_location=False,
        listing=_listing(["us"]),
    )
    assert checker.validate_analytics_hub_datasets() is True
    mock_ah.discover_listing_for_dataset.assert_not_called()
    assert "is in 'us-east4' but bigQueryLocation is 'US'" in caplog.text
    assert "not a linked dataset: move or copy its tables" in caplog.text


def test_analytics_hub_location_match_skips_listing_lookup(ah_env):
    checker, _, mock_ah = ah_env(sub=_sub("STATE_ACTIVE"), in_location=True)
    checker.validate_analytics_hub_datasets()
    mock_ah.discover_listing_for_dataset.assert_not_called()


def test_analytics_hub_location_mismatch_listing_offers_region_warns(ah_env, caplog):
    sub = _sub("STATE_ACTIVE")
    checker, _, mock_ah = ah_env(
        catalog=_ah_catalog(listing_id="projects/x/locations/us/dataExchanges/e/listings/l"),
        dataset=_bq_dataset(LINKED_PROPS, location="us-east4"),
        sub=sub,
        in_location=False,
        listing=_listing(["us-east4", "us"]),
    )
    assert checker.validate_analytics_hub_datasets() is True
    mock_ah.discover_listing_for_dataset.assert_called_once_with(
        subscription=sub,
        explicit_listing_id="projects/x/locations/us/dataExchanges/e/listings/l",
        dataset_description=None,
    )
    assert "add a linked-dataset replica" in caplog.text


def test_analytics_hub_location_mismatch_listing_not_offered_fails(ah_env):
    checker, _, _ = ah_env(
        dataset=_bq_dataset(LINKED_PROPS, location="us-east4"),
        sub=_sub("STATE_ACTIVE"),
        in_location=False,
        listing=_listing(["us-east4"]),
    )
    with pytest.raises(CortexGcpError, match=r"only available in \['us-east4'\]"):
        checker.validate_analytics_hub_datasets()


def test_analytics_hub_location_mismatch_unknown_regions_warns(ah_env, caplog):
    checker, _, _ = ah_env(
        dataset=_bq_dataset(LINKED_PROPS, location="us-east4"),
        sub=None,
        in_location=False,
        listing=None,
    )
    assert checker.validate_analytics_hub_datasets() is True
    assert "could not be determined" in caplog.text


def test_analytics_hub_configured_location_mismatch_warns(ah_env, caplog):
    checker, _, _ = ah_env(catalog=_ah_catalog(location="us-central1"), sub=_sub("STATE_ACTIVE"))
    assert checker.validate_analytics_hub_datasets() is True
    assert "connectionSettings.location 'us-central1' differs" in caplog.text


def test_validate_all_runs_analytics_hub_check_when_targets_exist(mock_config):
    """Regression: AH validation used to be skipped when no target dataset was missing."""
    checker = GcpEnvironmentChecker(mock_config)
    with (
        patch.object(checker, "validate_apis", return_value=True),
        patch.object(checker, "validate_datasets", return_value=True),
        patch.object(checker, "validate_dataset_location", return_value=True),
        patch.object(checker, "validate_catalog_capacity", return_value=True),
        patch.object(checker, "validate_analytics_hub_datasets", return_value=True) as mock_ah,
    ):
        assert checker.validate_all() is True
    mock_ah.assert_called_once()


def test_validate_datasets_does_not_run_analytics_hub_check(mock_config):
    mock_bq = Mock()
    mock_bq.get_dataset.return_value = Mock()
    checker = GcpEnvironmentChecker(mock_config, bq_manager=mock_bq)
    with patch.object(checker, "validate_analytics_hub_datasets") as mock_ah:
        assert checker.validate_datasets() is True
    mock_ah.assert_not_called()


def test_validate_datasets_build_inputs_skips_target_datasets():
    git_config = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "datasets": [
                    {"id": "src1", "projectId": "proj-src", "datasetId": "ds_src"},
                    {"id": "tgt1", "projectId": "proj-tgt", "datasetId": "ds_tgt"},
                ],
                "modules": {
                    "foundation": [
                        {
                            "moduleId": "sap_ecc",
                            "modulePath": "cortex.sap.foundations.sap",
                            "dataSourceId": "src1",
                            "dataTargetId": "tgt1",
                            "moduleSettings": {"sapVersion": "ecc", "mandt": "100"},
                        }
                    ],
                    "product": [],
                },
            },
            "deployment": {
                "targets": [
                    {
                        "enabled": True,
                        "type": "git",
                        "targetSettings": {
                            "repositoryUrl": "https://github.com/org/repo.git",
                        },
                    }
                ]
            },
        }
    )

    mock_bq = Mock()
    # Source dataset exists, target dataset does not exist
    mock_bq.get_dataset.side_effect = lambda proj, ds: Mock() if ds == "ds_src" else None

    checker_inputs = GcpEnvironmentChecker(git_config, create_datasets=False, bq_manager=mock_bq)
    assert checker_inputs.validate_datasets(scope=PreflightScope.BUILD_INPUTS) is True
    mock_bq.create_dataset.assert_not_called()

    # Target scope creates missing target datasets unconditionally when create_datasets=True
    mock_bq.create_dataset.return_value = True
    checker_targets = GcpEnvironmentChecker(git_config, create_datasets=True, bq_manager=mock_bq)
    assert checker_targets.validate_datasets(scope=PreflightScope.DEPLOYMENT_TARGETS) is True
    assert mock_bq.create_dataset.call_count == 2
    mock_bq.create_dataset.assert_has_calls(
        [
            call("proj-tgt", "ds_tgt", location="US"),
            call("proj-tgt", "dataform_assertions", location="US"),
        ],
        any_order=True,
    )


def test_get_target_datasets_includes_default_assertion_dataset(mock_config):
    checker = GcpEnvironmentChecker(mock_config)
    target_datasets = checker._get_target_datasets()

    # Must include both target data product dataset and the assertion dataset
    assert ("proj-tgt", "ds_tgt") in target_datasets
    assert ("proj-tgt", "dataform_assertions") in target_datasets


def test_get_target_datasets_custom_assertion_dataset_from_data_config(mock_config):
    mock_config.data.default_assertion_dataset = "quality_audit_ds"
    checker = GcpEnvironmentChecker(mock_config)
    target_datasets = checker._get_target_datasets()

    assert ("proj-tgt", "quality_audit_ds") in target_datasets
    assert ("proj-tgt", "dataform_assertions") not in target_datasets


def test_validate_datasets_creates_missing_assertion_dataset(mock_config):
    with patch("common.services.gcp_environment_checker.BigQueryManager") as MockBQC:
        bqc_instance = MockBQC.return_value

        def get_dataset_side_effect(proj, ds):
            if ds == "dataform_assertions":
                return None
            return Mock()

        bqc_instance.get_dataset.side_effect = get_dataset_side_effect
        bqc_instance.create_dataset.return_value = True

        checker = GcpEnvironmentChecker(mock_config, create_datasets=True)
        assert checker.validate_datasets()

        bqc_instance.create_dataset.assert_called_once_with(
            "proj-tgt", "dataform_assertions", location="US"
        )


def test_get_target_datasets_skips_assertion_dataset_when_assertions_disabled(mock_config):
    mock_config.data.assertions_enabled = False
    checker = GcpEnvironmentChecker(mock_config)
    target_datasets = checker._get_target_datasets()

    assert target_datasets == {("proj-tgt", "ds_tgt")}


def test_validate_datasets_skips_assertion_dataset_prompt_and_creation_when_assertions_disabled(
    mock_config,
):
    mock_config.data.assertions_enabled = False
    mock_bq = Mock()
    # Target data dataset exists; defaultAssertionDataset is missing.
    mock_bq.get_dataset.side_effect = lambda proj, ds: (
        None if ds == "dataform_assertions" else Mock()
    )

    with patch("builtins.input") as mock_input:
        checker = GcpEnvironmentChecker(mock_config, create_datasets=False, bq_manager=mock_bq)
        assert checker.validate_datasets(scope=PreflightScope.DEPLOYMENT_TARGETS) is True

    mock_input.assert_not_called()
    mock_bq.create_dataset.assert_not_called()
    looked_up = {(c.args[0], c.args[1]) for c in mock_bq.get_dataset.call_args_list}
    assert looked_up == {("proj-tgt", "ds_tgt")}


def test_validate_dataset_location_ignores_assertion_dataset_when_assertions_disabled(mock_config):
    mock_config.data.assertions_enabled = False
    mock_bq = Mock()
    mock_bq.get_dataset.return_value = Mock(location="US")
    # Even if dataform_assertions lived in EU, it must not be inspected when assertions are off.
    mock_bq.is_dataset_in_location.side_effect = lambda proj, ds, loc: ds != "dataform_assertions"

    checker = GcpEnvironmentChecker(mock_config, bq_manager=mock_bq)
    assert checker.validate_dataset_location(scope=PreflightScope.DEPLOYMENT_TARGETS) is True
    checked = {(c.args[0], c.args[1]) for c in mock_bq.is_dataset_in_location.call_args_list}
    assert checked == {("proj-tgt", "ds_tgt")}


def test_get_required_apis_respects_scopes(mock_config):
    lh_catalog = Mock(
        enabled=True,
        type="lakehouse_delta_share",
        connection_settings=Mock(project_id="proj-lh", location="us"),
    )
    ah_catalog = Mock(
        enabled=True,
        type="analytics_hub",
        connection_settings=Mock(project_id="proj-ah", location="us"),
    )
    with patch.object(mock_config.data.modules, "catalogs", [lh_catalog, ah_catalog], create=True):
        checker = GcpEnvironmentChecker(mock_config)

        input_apis = checker._get_required_apis(scope=PreflightScope.BUILD_INPUTS)
        assert input_apis == {
            "proj-src": {"bigquery.googleapis.com"},
            "proj-lh": {"biglake.googleapis.com"},
            "proj-ah": {"analyticshub.googleapis.com", "bigquery.googleapis.com"},
        }
        assert "proj-tgt" not in input_apis
        assert "proj-df" not in input_apis

        target_apis = checker._get_required_apis(scope=PreflightScope.DEPLOYMENT_TARGETS)
        assert target_apis == {
            "proj-tgt": {"bigquery.googleapis.com"},
            "proj-lh": {
                "bigquery.googleapis.com",
                "bigqueryreservation.googleapis.com",
                "cloudresourcemanager.googleapis.com",
            },
        }
        assert "proj-src" not in target_apis
        assert "proj-df" not in target_apis
        assert "proj-ah" not in target_apis


def test_validate_build_inputs_skips_all_target_checks(mock_config):
    mock_su = Mock()
    mock_su.is_api_enabled.return_value = True
    mock_bq = Mock()
    mock_ds = Mock()
    mock_ds.location = "US"
    mock_bq.get_dataset.return_value = mock_ds
    mock_bq.is_dataset_in_location.return_value = True
    mock_rm = Mock()
    mock_res = Mock()

    checker = GcpEnvironmentChecker(
        mock_config,
        bq_manager=mock_bq,
        service_usage_client=mock_su,
        resource_manager_client=mock_rm,
        bq_reservation_client=mock_res,
    )
    with (
        patch.object(checker, "validate_analytics_hub_datasets", return_value=True) as mock_ah,
        patch.object(checker, "validate_catalog_capacity") as mock_cap,
    ):
        assert checker.validate_build_inputs() is True

    mock_ah.assert_called_once()
    mock_cap.assert_not_called()
    api_projects = {c.args[0] for c in mock_su.is_api_enabled.call_args_list}
    assert api_projects == {"proj-src"}
    ds_calls = {(c.args[0], c.args[1]) for c in mock_bq.get_dataset.call_args_list}
    assert ds_calls == {("proj-src", "ds_src")}
    mock_bq.create_dataset.assert_not_called()


def test_validate_deployment_targets_skips_all_input_checks(mock_config):
    mock_su = Mock()
    mock_su.is_api_enabled.return_value = True
    mock_bq = Mock()
    mock_ds = Mock()
    mock_ds.location = "US"
    mock_bq.get_dataset.return_value = mock_ds
    mock_bq.is_dataset_in_location.return_value = True

    checker = GcpEnvironmentChecker(
        mock_config,
        bq_manager=mock_bq,
        service_usage_client=mock_su,
    )
    with (
        patch.object(checker, "validate_analytics_hub_datasets") as mock_ah,
        patch.object(checker, "validate_catalog_capacity", return_value=True) as mock_cap,
    ):
        assert checker.validate_deployment_targets() is True

    mock_ah.assert_not_called()
    mock_cap.assert_called_once()
    api_calls = {(c.args[0], c.args[1]) for c in mock_su.is_api_enabled.call_args_list}
    assert api_calls == {
        ("proj-tgt", "bigquery.googleapis.com"),
    }
    ds_calls = {(c.args[0], c.args[1]) for c in mock_bq.get_dataset.call_args_list}
    assert ds_calls == {("proj-tgt", "ds_tgt"), ("proj-tgt", "dataform_assertions")}


def test_validate_all_checks_bigquery_api_on_all_declared_datasets(mock_config):
    mock_config.data.datasets.append(
        DatasetConfig.model_validate(
            {"id": "unused_ds", "projectId": "proj-unused", "datasetId": "ds_unused"}
        )
    )
    mock_su = Mock()
    mock_su.is_api_enabled.return_value = True
    mock_bq = Mock()
    mock_bq.get_dataset.return_value = Mock(location="US")
    mock_bq.is_dataset_in_location.return_value = True

    checker = GcpEnvironmentChecker(
        mock_config,
        bq_manager=mock_bq,
        service_usage_client=mock_su,
    )
    assert checker.validate_all() is True

    api_calls = {(c.args[0], c.args[1]) for c in mock_su.is_api_enabled.call_args_list}
    assert api_calls == {
        ("proj-src", "bigquery.googleapis.com"),
        ("proj-tgt", "bigquery.googleapis.com"),
        ("proj-unused", "bigquery.googleapis.com"),
    }


def test_ensure_apis_enabled_is_idempotent_per_project_api(mock_config):
    mock_su = Mock()
    mock_su.is_api_enabled.return_value = True
    checker = GcpEnvironmentChecker(mock_config, service_usage_client=mock_su)

    assert checker.ensure_apis_enabled({"proj-df-1": {"dataform.googleapis.com"}}) is True
    assert checker.ensure_apis_enabled({"proj-df-1": {"dataform.googleapis.com"}}) is True
    assert checker.ensure_apis_enabled({"proj-df-2": {"dataform.googleapis.com"}}) is True

    assert mock_su.is_api_enabled.call_args_list == [
        call("proj-df-1", "dataform.googleapis.com"),
        call("proj-df-2", "dataform.googleapis.com"),
    ]


def test_validate_deployment_targets_prompts_once_per_project_for_additional_apis(
    mock_config, monkeypatch
):
    mock_su = Mock()
    mock_su.is_api_enabled.return_value = False
    mock_su.enable_api.return_value = True
    mock_bq = Mock()
    mock_bq.get_dataset.return_value = Mock(location="US")
    mock_bq.is_dataset_in_location.return_value = True
    prompts = []

    def fake_input(prompt):
        prompts.append(prompt)
        return "y"

    monkeypatch.setattr(GcpEnvironmentChecker, "_is_interactive_stdin", staticmethod(lambda: True))
    monkeypatch.setattr("builtins.input", fake_input)
    checker = GcpEnvironmentChecker(mock_config, bq_manager=mock_bq, service_usage_client=mock_su)

    # The caller's API is on a project that the deployment targets already need.
    assert checker.validate_deployment_targets(
        additional_apis={"proj-tgt": {"dataform.googleapis.com"}}
    )

    assert len(prompts) == 1
    assert "bigquery.googleapis.com" in prompts[0]
    assert "dataform.googleapis.com" in prompts[0]


def test_validate_deployment_targets_once_validated_checks_only_additional_apis(mock_config):
    mock_su = Mock()
    mock_su.is_api_enabled.return_value = True
    mock_bq = Mock()
    mock_bq.get_dataset.return_value = Mock(location="US")
    mock_bq.is_dataset_in_location.return_value = True
    checker = GcpEnvironmentChecker(mock_config, bq_manager=mock_bq, service_usage_client=mock_su)
    assert checker.validate_all() is True
    mock_su.reset_mock()
    mock_bq.reset_mock()

    assert checker.validate_deployment_targets(
        additional_apis={"proj-df": {"dataform.googleapis.com"}}
    )

    assert mock_su.is_api_enabled.call_args_list == [call("proj-df", "dataform.googleapis.com")]
    mock_bq.get_dataset.assert_not_called()


def test_ensure_apis_enabled_deduplicates_and_sorts_apis(mock_config, monkeypatch):
    mock_su = Mock()
    mock_su.is_api_enabled.return_value = False
    mock_su.enable_api.return_value = True
    prompts = []

    def fake_input(prompt):
        prompts.append(prompt)
        return "y"

    monkeypatch.setattr(GcpEnvironmentChecker, "_is_interactive_stdin", staticmethod(lambda: True))
    monkeypatch.setattr("builtins.input", fake_input)
    checker = GcpEnvironmentChecker(mock_config, service_usage_client=mock_su)

    assert checker.ensure_apis_enabled(
        {"proj-a": ["z.googleapis.com", "a.googleapis.com", "z.googleapis.com"]}
    )

    assert mock_su.is_api_enabled.call_args_list == [
        call("proj-a", "a.googleapis.com"),
        call("proj-a", "z.googleapis.com"),
    ]
    assert mock_su.enable_api.call_args_list == [
        call("proj-a", "a.googleapis.com"),
        call("proj-a", "z.googleapis.com"),
    ]
    assert prompts == [
        "APIs ['a.googleapis.com', 'z.googleapis.com'] are missing on project proj-a. "
        "Enable them? [Y/n]: "
    ]


def test_validate_datasets_deployment_targets_prompts_when_missing(mock_config, monkeypatch):
    mock_config.deployment = None
    mock_bq = Mock()
    mock_bq.get_dataset.side_effect = lambda proj, ds: Mock() if ds == "ds_src" else None
    prompts = []

    def fake_input(prompt):
        prompts.append(prompt)
        return "n"

    monkeypatch.setattr(GcpEnvironmentChecker, "_is_interactive_stdin", staticmethod(lambda: True))
    monkeypatch.setattr("builtins.input", fake_input)

    checker = GcpEnvironmentChecker(mock_config, create_datasets=False, bq_manager=mock_bq)
    with pytest.raises(CortexGcpError, match="Target datasets are missing"):
        checker.validate_datasets(scope=PreflightScope.DEPLOYMENT_TARGETS)
    assert len(prompts) == 1


def _checker_with_passing_clients(config):
    mock_su = Mock()
    mock_su.is_api_enabled.return_value = True
    mock_bq = Mock()
    mock_bq.get_dataset.return_value = Mock(location="US")
    mock_bq.is_dataset_in_location.return_value = True
    return GcpEnvironmentChecker(config, bq_manager=mock_bq, service_usage_client=mock_su)


def test_provisioning_checks_are_unmarked_until_they_run(mock_config):
    checker = GcpEnvironmentChecker(mock_config)

    assert checker.apis_checked is False
    assert checker.creatable_datasets_checked is False


def test_ensure_apis_enabled_marks_only_the_api_checks(mock_config):
    checker = _checker_with_passing_clients(mock_config)

    checker.ensure_apis_enabled({"proj-df": {"dataform.googleapis.com"}})

    assert checker.apis_checked is True
    assert checker.creatable_datasets_checked is False


def test_validate_build_inputs_leaves_the_creatable_dataset_checks_unmarked(mock_config):
    checker = _checker_with_passing_clients(mock_config)

    checker.validate_build_inputs()

    # Source datasets must exist; ``create_datasets`` does not apply to them.
    assert checker.apis_checked is True
    assert checker.creatable_datasets_checked is False


def test_validate_deployment_targets_marks_both_provisioning_checks(mock_config):
    checker = _checker_with_passing_clients(mock_config)

    checker.validate_deployment_targets()

    assert checker.apis_checked is True
    assert checker.creatable_datasets_checked is True


def test_validate_datasets_marks_provisionable_build_inputs_as_creatable(mock_config):
    checker = _checker_with_passing_clients(mock_config)

    checker.validate_datasets(
        scope=PreflightScope.BUILD_INPUTS,
        provisionable_datasets={("proj-src", "ds_src")},
    )

    assert checker.creatable_datasets_checked is True


def test_ensure_apis_enabled_degrades_permission_denied_when_readonly_and_not_dry_run(
    mock_config, caplog
):
    """PermissionDenied on read-only API checks logs a warning and continues by default."""
    mock_su = Mock()
    mock_su.is_api_enabled.side_effect = PermissionDenied("missing serviceusage.services.get")
    checker = GcpEnvironmentChecker(
        mock_config,
        enable_apis=False,
        dry_run=False,
        service_usage_client=mock_su,
    )

    caplog.set_level(logging.WARNING)
    assert checker.ensure_apis_enabled({"proj-kc": {"dataplex.googleapis.com"}}) is True
    assert "serviceusage.services.get" in caplog.text
    mock_su.enable_api.assert_not_called()


@pytest.mark.parametrize(
    ("enable_apis", "dry_run"),
    [
        pytest.param(True, False, id="enable_apis"),
        pytest.param(False, True, id="dry_run"),
    ],
)
def test_ensure_apis_enabled_raises_on_permission_denied_when_enable_apis_or_dry_run(
    mock_config, enable_apis, dry_run
):
    """PermissionDenied remains fatal when --enable-apis or --dry-run is explicitly requested."""
    mock_su = Mock()
    mock_su.is_api_enabled.side_effect = PermissionDenied("missing serviceusage.services.get")
    checker = GcpEnvironmentChecker(
        mock_config,
        enable_apis=enable_apis,
        dry_run=dry_run,
        service_usage_client=mock_su,
    )

    with pytest.raises(CortexGcpError, match="Unable to check API"):
        checker.ensure_apis_enabled({"proj-kc": {"dataplex.googleapis.com"}})


def test_prompt_and_act_skips_input_when_stdin_not_interactive(mock_config, caplog):
    """Non-TTY stdin skips input() and fails cleanly without blocking."""
    mock_su = Mock()
    mock_su.is_api_enabled.return_value = False
    checker = GcpEnvironmentChecker(mock_config, enable_apis=False, service_usage_client=mock_su)

    caplog.set_level(logging.WARNING)
    with (
        patch("sys.stdin") as mock_stdin,
        patch("builtins.input") as mock_input,
        pytest.raises(CortexGcpError, match="are required but not enabled"),
    ):
        mock_stdin.isatty.return_value = False
        checker.ensure_apis_enabled({"proj-kc": {"dataplex.googleapis.com"}})

    mock_input.assert_not_called()
    mock_su.enable_api.assert_not_called()
    assert "Non-interactive stdin detected" in caplog.text


def test_prompt_and_act_handles_eof_error_cleanly(mock_config):
    """EOFError on interactive stdin declines action and raises CortexGcpError cleanly."""
    mock_su = Mock()
    mock_su.is_api_enabled.return_value = False
    checker = GcpEnvironmentChecker(mock_config, enable_apis=False, service_usage_client=mock_su)

    with (
        patch.object(GcpEnvironmentChecker, "_is_interactive_stdin", return_value=True),
        patch("builtins.input", side_effect=EOFError) as mock_input,
        pytest.raises(CortexGcpError, match="are required but not enabled"),
    ):
        checker.ensure_apis_enabled({"proj-kc": {"dataplex.googleapis.com"}})

    mock_input.assert_called_once()
    mock_su.enable_api.assert_not_called()

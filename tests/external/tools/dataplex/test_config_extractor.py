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

"""Unit tests for DataProductHandler in common.services.dataplex.config_extractor."""

from __future__ import annotations

import pathlib
from types import MappingProxyType
from typing import Any
from unittest import mock
from unittest.mock import patch

import pytest
import yaml

import common.services.dataplex.model as service_model
from common.builders.generic_product_builder import GenericProductBuilder
from common.clients.bq.bigquery import BigQueryManager
from common.clients.model.exception import FailedOperationError
from common.schemas.config_schema import (
    DataProductModuleConfig,
    DatasetConfig,
    GlobalConfig,
)
from common.schemas.enums import ModuleCategory
from common.schemas.manifest_schema import ManifestConfig
from common.schemas.table_settings_schema import VersionedProductTableSettings
from common.schemas.workspace_schema import ResolvedProductModule, ResolvedWorkspace
from common.services.config_loader import ConfigLoader
from common.services.dataplex.config_extractor import DataProductHandler


def _make_resolved_workspace(
    tmp_path: pathlib.Path,
    products_spec: list[dict[str, Any]],
    *,
    location: str = "europe-west2",
) -> ResolvedWorkspace:
    global_cfg = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": location,
                "datasets": [
                    {
                        "id": "product_target",
                        "projectId": "cortex-test-proj",
                        "datasetId": "cortex_data_products",
                    }
                ],
                "modules": {"foundation": [], "product": []},
            }
        }
    )
    target_ds = DatasetConfig(
        id="product_target",
        projectId="cortex-test-proj",
        datasetId="cortex_data_products",
    )
    resolved_products: list[ResolvedProductModule] = []
    for spec in products_spec:
        mod_id = spec["moduleId"]
        mod_path = spec["modulePath"]
        manifest = ManifestConfig.model_validate(spec["manifest"])
        p_cfg = DataProductModuleConfig.model_validate(
            {
                "moduleId": mod_id,
                "modulePath": mod_path,
                "dataTargetId": "product_target",
                "syncToKc": spec.get("syncToKc", True),
            }
        )
        ts = VersionedProductTableSettings.model_validate(spec.get("tableSettings", {}))
        resolved_products.append(
            ResolvedProductModule(
                module_id=mod_id,
                module_path=mod_path,
                namespace=mod_path.split(".", 1)[0],
                enabled=spec.get("enabled", True),
                category=manifest.category,
                manifest=manifest,
                module_dir=tmp_path / mod_id,
                namespace_root=tmp_path,
                definitions_dir=f"definitions/{mod_id}",
                builder_cls=GenericProductBuilder,
                module_settings=None,
                table_settings=ts,
                table_settings_file=None,
                domain_variants=MappingProxyType({}),
                resolved_dependencies=MappingProxyType({}),
                required_tables=None,
                config=p_cfg,
                target_dataset=target_ds,
            )
        )
    products_tuple = tuple(resolved_products)
    enabled_tuple = tuple(p for p in products_tuple if p.enabled)
    return ResolvedWorkspace(
        global_config=global_cfg,
        config_dir=tmp_path,
        workspace_root=tmp_path,
        namespace_roots=MappingProxyType({}),
        datasets=MappingProxyType({"product_target": target_ds}),
        catalogs=(),
        all_catalogs=(),
        foundations=(),
        all_foundations=(),
        products=enabled_tuple,
        all_products=products_tuple,
        agents=(),
        all_agents=(),
        build_stages=(),
    )


@pytest.fixture
def mock_bigquery_client() -> mock.MagicMock:
    return mock.MagicMock(spec=BigQueryManager)


def test_config_extractor_success(
    tmp_path: pathlib.Path,
    mock_bigquery_client: mock.MagicMock,
) -> None:
    """Test successful extraction of deployed data products."""
    ws = _make_resolved_workspace(
        tmp_path,
        [
            {
                "moduleId": "sap_purchasing_organizations",
                "modulePath": "cortex.sap.products.purchasing_organizations",
                "manifest": {
                    "category": ModuleCategory.FOUNDATIONAL_PRODUCT.value,
                    "builder": "cortex.sap_product",
                },
            }
        ],
    )

    with patch(
        "common.services.dataplex.config_extractor.bq_table_extractor.DataProductTableResolver"
    ) as mock_resolver_cls:
        mock_resolver = mock_resolver_cls.return_value
        mock_resolver.resolve_data_product_tables.return_value = ["purchasing_organizations_md"]

        extractor = DataProductHandler(ws, mock_bigquery_client)
        products = extractor.extract_deployed_data_products()

        assert len(products) == 1
        product = products[0]
        assert isinstance(product, service_model.data_product.DeploymentInfo)
        assert product.id == "sap_purchasing_organizations"
        assert product.project_id == "cortex-test-proj"
        assert product.location == "europe-west2"
        assert product.bigquery_dataset_id == "cortex_data_products"
        assert product.bigquery_table_ids == ("purchasing_organizations_md",)
        assert product.labels == {
            "module_category": "source_aligned_product",
        }

        mock_resolver.resolve_data_product_tables.assert_called_once_with(
            project_id="cortex-test-proj",
            dataset_id="cortex_data_products",
            data_product_type_fqn="cortex.sap.products.purchasing_organizations",
            module_id="sap_purchasing_organizations",
        )


def test_config_extractor_static_and_bdc_labels(
    tmp_path: pathlib.Path,
    mock_bigquery_client: mock.MagicMock,
) -> None:
    """Test extraction of static manifest labels including deduplication and sorting."""
    ws = _make_resolved_workspace(
        tmp_path,
        [
            {
                "moduleId": "sap_purchasing_organizations",
                "modulePath": "cortex.sap.products.purchasing_organizations",
                "manifest": {
                    "category": "consumption_product",
                    "builder": "flat_product",
                    "labels": {
                        "line_of_business": ["supply_chain", "finance", "supply_chain"],
                        "sap_module": ["sap_wm_ewm", "sap_mm"],
                    },
                },
            }
        ],
    )

    with patch(
        "common.services.dataplex.config_extractor.bq_table_extractor.DataProductTableResolver"
    ) as mock_resolver_cls:
        mock_resolver_cls.return_value.resolve_data_product_tables.return_value = ["po_view"]
        extractor = DataProductHandler(ws, mock_bigquery_client)
        products = extractor.extract_deployed_data_products()
        assert len(products) == 1
        assert products[0].labels == {
            "module_category": "consumption_product",
            "line_of_business": "finance-supply_chain",
            "sap_module": "sap_mm-sap_wm_ewm",
        }


def test_config_extractor_hybrid_sfdc_and_sap_consumption_labels(
    tmp_path: pathlib.Path,
    mock_bigquery_client: mock.MagicMock,
) -> None:
    """Test salesforce_module, sap_module, and custom manifest labels."""
    ws = _make_resolved_workspace(
        tmp_path,
        [
            {
                "moduleId": "sap_purchasing_organizations",
                "modulePath": "cortex.sap.products.purchasing_organizations",
                "manifest": {
                    "category": "consumption_product",
                    "labels": {
                        "salesforce_module": "sales_cloud",
                        "sap_module": "sap_sd",
                        "line_of_business": "sales",
                        "cost_center": "global_sales",
                    },
                },
            }
        ],
    )

    with patch(
        "common.services.dataplex.config_extractor.bq_table_extractor.DataProductTableResolver"
    ) as mock_resolver_cls:
        mock_resolver_cls.return_value.resolve_data_product_tables.return_value = ["c360_view"]
        extractor = DataProductHandler(ws, mock_bigquery_client)
        products = extractor.extract_deployed_data_products()
        assert len(products) == 1
        assert products[0].labels == {
            "module_category": "consumption_product",
            "line_of_business": "sales",
            "sap_module": "sap_sd",
            "salesforce_module": "sales_cloud",
            "cost_center": "global_sales",
        }


def test_config_extractor_reads_explicit_manifest_labels_for_all_products(
    tmp_path: pathlib.Path,
    mock_bigquery_client: mock.MagicMock,
) -> None:
    """Test each data product reads its explicit labels directly from manifest.yaml."""
    ws = _make_resolved_workspace(
        tmp_path,
        [
            {
                "moduleId": "sap_sales_orders",
                "modulePath": "cortex.sap.products.sales_documents",
                "manifest": {
                    "category": "source_aligned_product",
                    "labels": {
                        "line_of_business": ["supply_chain", "sales"],
                        "sap_module": "sap_sd",
                    },
                },
            },
            {
                "moduleId": "sfdc_cases",
                "modulePath": "cortex.sfdc.products.cases",
                "manifest": {
                    "category": "source_aligned_product",
                    "labels": {
                        "line_of_business": "service",
                        "salesforce_module": "service_cloud",
                    },
                },
            },
            {
                "moduleId": "customer_360",
                "modulePath": "cortex.cross.products.customer_360",
                "manifest": {
                    "category": "consumption_product",
                    "labels": {
                        "line_of_business": ["sales", "service", "supply_chain"],
                        "sap_module": "sap_sd",
                        "salesforce_module": "service_cloud",
                    },
                },
            },
        ],
    )

    with patch(
        "common.services.dataplex.config_extractor.bq_table_extractor.DataProductTableResolver"
    ) as mock_resolver_cls:
        mock_resolver_cls.return_value.resolve_data_product_tables.return_value = ["c360_view"]
        extractor = DataProductHandler(ws, mock_bigquery_client)
        products = {p.id: p for p in extractor.extract_deployed_data_products()}
        assert products["sap_sales_orders"].labels == {
            "module_category": "source_aligned_product",
            "line_of_business": "sales-supply_chain",
            "sap_module": "sap_sd",
        }
        assert products["sfdc_cases"].labels == {
            "module_category": "source_aligned_product",
            "line_of_business": "service",
            "salesforce_module": "service_cloud",
        }
        assert products["customer_360"].labels == {
            "module_category": "consumption_product",
            "line_of_business": "sales-service-supply_chain",
            "sap_module": "sap_sd",
            "salesforce_module": "service_cloud",
        }


def test_config_extractor_missing_data_target_caught_at_resolution(
    tmp_path: pathlib.Path,
) -> None:
    """Test error is reported by ConfigLoader.load_and_resolve when dataTargetId is unknown."""
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        yaml.dump(
            {
                "data": {
                    "bigQueryLocation": "europe-west2",
                    "datasets": [
                        {
                            "id": "sap_raw",
                            "projectId": "cortex-test-proj",
                            "datasetId": "sap_raw_ecc",
                        },
                        {
                            "id": "sap_foundation",
                            "projectId": "cortex-test-proj",
                            "datasetId": "cortex_sap_foundation",
                        },
                    ],
                    "modules": {
                        "foundations": [
                            {
                                "moduleId": "erp",
                                "modulePath": "cortex.sap.foundations.sap",
                                "dataSourceId": "sap_raw",
                                "dataTargetId": "sap_foundation",
                                "moduleSettings": {"sapVersion": "ecc", "mandt": "100"},
                            }
                        ],
                        "products": [
                            {
                                "moduleId": "sap_purchasing_organizations",
                                "modulePath": "cortex.sap.products.purchasing_organizations",
                                "dependencyBindings": {"sapModule": "erp"},
                                "dataTargetId": "unknown_target",
                            }
                        ],
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    ws, errors = ConfigLoader.load_and_resolve(config_path)
    assert ws is None
    assert any("unknown_target" in err for err in errors)


def test_config_extractor_isolates_client_error_per_product(
    tmp_path: pathlib.Path,
    mock_bigquery_client: mock.MagicMock,
) -> None:
    """A BigQuery ClientError for one product is isolated and recorded in extraction_failures."""
    ws = _make_resolved_workspace(
        tmp_path,
        [
            {
                "moduleId": "sap_failing_product",
                "modulePath": "cortex.sap.products.purchasing_organizations",
                "manifest": {
                    "category": ModuleCategory.FOUNDATIONAL_PRODUCT.value,
                    "displayName": "Failing Product",
                },
            },
            {
                "moduleId": "sap_healthy_product",
                "modulePath": "cortex.sap.products.sales_documents",
                "manifest": {
                    "category": ModuleCategory.FOUNDATIONAL_PRODUCT.value,
                    "displayName": "Healthy Product",
                },
            },
        ],
    )

    def _resolve_tables(
        *,
        project_id: str,
        dataset_id: str,
        data_product_type_fqn: str,
        module_id: str | None = None,
    ) -> list[str]:
        del project_id, dataset_id, data_product_type_fqn
        if module_id == "sap_failing_product":
            raise FailedOperationError("BigQuery dataset unavailable")
        return ["sales_orders_tbl"]

    with patch(
        "common.services.dataplex.config_extractor.bq_table_extractor.DataProductTableResolver"
    ) as mock_resolver_cls:
        mock_resolver_cls.return_value.resolve_data_product_tables.side_effect = _resolve_tables
        extractor = DataProductHandler(ws, mock_bigquery_client)
        products = extractor.extract_deployed_data_products()

        assert [p.id for p in products] == ["sap_healthy_product"]
        assert products[0].bigquery_table_ids == ("sales_orders_tbl",)
        assert extractor.extraction_failures == ("sap_failing_product",)

        # Failures reset cleanly on a subsequent healthy extraction run.
        mock_resolver_cls.return_value.resolve_data_product_tables.side_effect = None
        mock_resolver_cls.return_value.resolve_data_product_tables.return_value = ["recovered_tbl"]
        recovered_products = extractor.extract_deployed_data_products()
        assert [p.id for p in recovered_products] == [
            "sap_failing_product",
            "sap_healthy_product",
        ]
        assert extractor.extraction_failures == ()

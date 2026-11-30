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

"""Unit tests for extract_catalog_metadata linked-dataset handling."""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from common.clients.analytics_hub import ListingInfo
from common.schemas.config_schema import GlobalConfig
from common.schemas.metadata_schema import LinkedDatasetInfo, TableMetadata, TableProperties
from common.services.catalog_service import CatalogTableMetadata
from common.services.metadata_extractors import catalog_extractor
from common.services.workspace_resolver import WorkspaceResolver

_MODULE = "common.services.metadata_extractors.catalog_extractor"
_LISTING = ListingInfo(
    name="projects/p/locations/us/dataExchanges/ex/listings/sap_listing",
    display_name="SAP Listing",
    data_provider="Provider",
    categories=("commerce",),
)


def _run(
    extracted_link: LinkedDatasetInfo | None,
    extract_raises: bool = False,
    extracted_description: str | None = None,
) -> TableMetadata:
    """Runs extract_catalog_metadata for one analytics_hub table and returns the saved metadata."""
    table = CatalogTableMetadata(
        catalog_project="consumer-project",
        internal_catalog_id="sap_ah_catalog",
        physical_catalog_id="consumer-project",
        share_name="linked_ds",
        schema_name="linked_ds",
        table_name="kna1",
    )
    workspace = WorkspaceResolver.resolve(
        GlobalConfig.model_validate(
            {
                "data": {
                    "bigQueryLocation": "US",
                    "modules": {
                        "catalogs": [
                            {
                                "id": "sap_ah_catalog",
                                "type": "analytics_hub",
                                "connectionSettings": {
                                    "projectId": "consumer-project",
                                    "datasetId": "linked_ds",
                                },
                                "inlineTableSettings": {"tables": ["kna1"]},
                            }
                        ]
                    },
                }
            }
        )
    )
    manager = MagicMock()

    extractor = MagicMock()
    if extract_raises:
        extractor.extract_table.side_effect = RuntimeError("boom")
    else:
        extractor.extract_table.return_value = TableMetadata(
            table_name="kna1",
            description=extracted_description,
            columns=[],
            labels={},
            table_properties=TableProperties(
                table_type="TABLE",
                description=None,
                linked_dataset=extracted_link,
            ),
        )

    with (
        patch(f"{_MODULE}.CatalogService") as cat_svc_cls,
        patch(f"{_MODULE}._discover_analytics_hub_listing", return_value=_LISTING),
        patch(f"{_MODULE}.BigQueryMetadataExtractor", return_value=extractor),
    ):
        cat_svc_cls.return_value.get_records_for_catalog.return_value = [table]
        saved = catalog_extractor.extract_catalog_metadata(
            {"catalog_id": "sap_ah_catalog"}, manager, workspace, max_workers=1
        )

    assert saved == 1
    return manager.save_table_metadata.call_args.args[0]


def test_extract_catalog_metadata_preserves_live_bq_table_description() -> None:
    """Preserves TableMetadata.description when table_properties.description is None."""
    saved_meta = _run(None, extracted_description="Live BQ table desc")
    assert saved_meta.table_properties.description == "Live BQ table desc"


def test_analytics_hub_keeps_bigquery_source_uri_and_link_status() -> None:
    """Regression: BigQuery-sourced source_uri/link_status must not be overwritten."""
    extracted = LinkedDatasetInfo(
        is_linked=True,
        link_type="analytics_hub",
        source_uri="publisher-project.shared_ds",
        link_status="LINKED",
        catalog_id="sap_ah_catalog",
        listing_id=_LISTING.name,
        display_name=_LISTING.display_name,
    )

    linked = _run(extracted).table_properties.linked_dataset

    assert linked is not None
    assert linked.source_uri == "publisher-project.shared_ds"
    assert linked.link_status == "LINKED"
    assert linked.catalog_id == "sap_ah_catalog"
    assert linked.listing_id == _LISTING.name


def test_analytics_hub_falls_back_when_extraction_fails() -> None:
    """Without BigQuery metadata, the listing-derived fallback is used."""
    linked = _run(None, extract_raises=True).table_properties.linked_dataset

    assert linked is not None
    assert linked.link_type == "analytics_hub"
    assert linked.catalog_id == "sap_ah_catalog"
    assert linked.listing_id == _LISTING.name
    assert linked.source_uri is None
    assert linked.link_status is None


@pytest.mark.parametrize(
    "extracted",
    [
        None,
        LinkedDatasetInfo(
            is_linked=True, link_type="lakehouse_delta_share", catalog_id="sap_ah_catalog"
        ),
    ],
)
def test_analytics_hub_overrides_non_linked_dataset_metadata(
    extracted: LinkedDatasetInfo | None,
) -> None:
    """A non-linked dataset (e.g. DEFAULT copy) must still be tagged as analytics_hub."""
    linked = _run(extracted).table_properties.linked_dataset

    assert linked is not None
    assert linked.link_type == "analytics_hub"
    assert linked.listing_id == _LISTING.name
    assert linked.source_uri is None


def test_3part_lakehouse_binding_extracts_matching_share_and_schema() -> None:
    """3-part Lakehouse binding through _collect_transitive_upstreams extracts matching table."""
    from types import MappingProxyType

    from common.schemas.workspace_schema import ResolvedCatalogBinding
    from common.services.metadata_extractors.product_extractor import _collect_transitive_upstreams

    workspace = WorkspaceResolver.resolve(
        GlobalConfig.model_validate(
            {
                "data": {
                    "bigQueryLocation": "US",
                    "modules": {
                        "catalogs": [
                            {
                                "id": "bdc_cat",
                                "type": "lakehouse_delta_share",
                                "connectionSettings": {
                                    "projectId": "cat-proj",
                                    "catalogId": "phys_bdc",
                                    "location": "US",
                                    "shares": [
                                        {"shareId": "Partner-Share"},
                                        {"shareId": "Other-Share"},
                                    ],
                                },
                            }
                        ]
                    },
                }
            }
        )
    )
    resolved_cat = workspace.all_catalogs[0]
    tables = [
        CatalogTableMetadata(
            catalog_project="cat-proj",
            internal_catalog_id="bdc_cat",
            physical_catalog_id="phys_bdc",
            share_name="partner_share",
            schema_name="sales_data_2026",
            table_name="cust_orders",
        ),
        CatalogTableMetadata(
            catalog_project="cat-proj",
            internal_catalog_id="bdc_cat",
            physical_catalog_id="phys_bdc",
            share_name="other_share",
            schema_name="sales_data_2026",
            table_name="other_orders",
        ),
    ]

    for binding_str in (
        "bdc_cat.partner_share.sales_data_2026",
        "bdc_cat.Partner-Share.Sales-Data$2026",
    ):
        root_prod = SimpleNamespace(
            module_id="prod_1",
            resolved_dependencies=MappingProxyType(
                {
                    "bdcDep": ResolvedCatalogBinding(
                        binding_str=binding_str,
                        catalog=resolved_cat,
                    )
                }
            ),
        )
        cat_schemas, _, _ = _collect_transitive_upstreams(root_prod)  # type: ignore[arg-type]
        assert cat_schemas["bdc_cat"] is not None

        manager = MagicMock()
        extractor = MagicMock()
        extractor.extract_table.return_value = SimpleNamespace(
            description=None,
            columns=[],
            labels={},
            table_properties=TableProperties(table_type="EXTERNAL"),
        )
        cat_svc = MagicMock()
        cat_svc.get_records_for_catalog.return_value = tables

        with patch(f"{_MODULE}.BigQueryMetadataExtractor", return_value=extractor):
            saved = catalog_extractor.extract_catalog_metadata(
                {"catalog_id": "bdc_cat"},
                manager,
                workspace,
                schema_filters=cat_schemas["bdc_cat"],
                max_workers=1,
                catalog_service=cat_svc,
            )

        assert saved == 1
        saved_meta: TableMetadata = manager.save_table_metadata.call_args.args[0]
        assert saved_meta.table_name == "cust_orders"
        assert saved_meta.origin.share_id == "partner_share"


def test_mixed_1part_and_3part_bindings_preserve_wildcard_none() -> None:
    """Mixed 1-part + 3-part bindings keep catalog_schemas[cat_id] is None in both orders."""
    from types import MappingProxyType

    from common.schemas.workspace_schema import ResolvedCatalogBinding
    from common.services.metadata_extractors.product_extractor import _collect_transitive_upstreams

    workspace = WorkspaceResolver.resolve(
        GlobalConfig.model_validate(
            {
                "data": {
                    "bigQueryLocation": "US",
                    "modules": {
                        "catalogs": [
                            {
                                "id": "bdc_cat",
                                "type": "lakehouse_delta_share",
                                "connectionSettings": {
                                    "projectId": "cat-proj",
                                    "catalogId": "phys_bdc",
                                    "location": "US",
                                    "shares": [{"shareId": "partner_share"}],
                                },
                            }
                        ]
                    },
                }
            }
        )
    )
    resolved_cat = workspace.all_catalogs[0]
    tables = [
        CatalogTableMetadata(
            catalog_project="cat-proj",
            internal_catalog_id="bdc_cat",
            physical_catalog_id="phys_bdc",
            share_name="partner_share",
            schema_name="sales_data_2026",
            table_name="cust_orders",
        ),
        CatalogTableMetadata(
            catalog_project="cat-proj",
            internal_catalog_id="bdc_cat",
            physical_catalog_id="phys_bdc",
            share_name="partner_share",
            schema_name="inventory_2026",
            table_name="stock_levels",
        ),
    ]

    for dep_pairs in (
        (("unscoped", "bdc_cat"), ("scoped", "bdc_cat.partner_share.sales_data_2026")),
        (("scoped", "bdc_cat.partner_share.sales_data_2026"), ("unscoped", "bdc_cat")),
    ):
        root_prod = SimpleNamespace(
            module_id="prod_mix",
            resolved_dependencies=MappingProxyType(
                {
                    k: ResolvedCatalogBinding(binding_str=v, catalog=resolved_cat)
                    for k, v in dep_pairs
                }
            ),
        )
        cat_schemas, _, _ = _collect_transitive_upstreams(root_prod)  # type: ignore[arg-type]
        assert "bdc_cat" in cat_schemas
        assert cat_schemas["bdc_cat"] is None

        manager = MagicMock()
        extractor = MagicMock()
        extractor.extract_table.return_value = SimpleNamespace(
            description=None,
            columns=[],
            labels={},
            table_properties=TableProperties(table_type="EXTERNAL"),
        )
        cat_svc = MagicMock()
        cat_svc.get_records_for_catalog.return_value = tables

        with patch(f"{_MODULE}.BigQueryMetadataExtractor", return_value=extractor):
            saved = catalog_extractor.extract_catalog_metadata(
                {"catalog_id": "bdc_cat"},
                manager,
                workspace,
                schema_filters=cat_schemas["bdc_cat"],
                max_workers=1,
                catalog_service=cat_svc,
            )
        assert saved == 2


def test_2part_analytics_hub_table_binding_matches_table_name() -> None:
    """2-part Analytics Hub binding (ah_cat.my_table) matches t.table_name.lower()."""
    from types import MappingProxyType

    from common.schemas.workspace_schema import ResolvedCatalogBinding
    from common.services.metadata_extractors.product_extractor import _collect_transitive_upstreams

    workspace = WorkspaceResolver.resolve(
        GlobalConfig.model_validate(
            {
                "data": {
                    "bigQueryLocation": "US",
                    "modules": {
                        "catalogs": [
                            {
                                "id": "ah_cat",
                                "type": "analytics_hub",
                                "connectionSettings": {
                                    "projectId": "consumer-proj",
                                    "datasetId": "linked_ds",
                                },
                                "inlineTableSettings": {
                                    "tables": ["my_table", "other_table"],
                                },
                            }
                        ]
                    },
                }
            }
        )
    )
    resolved_cat = workspace.all_catalogs[0]
    root_prod = SimpleNamespace(
        module_id="ah_prod",
        resolved_dependencies=MappingProxyType(
            {
                "ahDep": ResolvedCatalogBinding(
                    binding_str="ah_cat.my_table",
                    catalog=resolved_cat,
                )
            }
        ),
    )
    cat_schemas, _, _ = _collect_transitive_upstreams(root_prod)  # type: ignore[arg-type]
    assert cat_schemas["ah_cat"] == {"my_table"}

    tables = [
        CatalogTableMetadata(
            catalog_project="consumer-proj",
            internal_catalog_id="ah_cat",
            physical_catalog_id="consumer-proj",
            share_name="linked_ds",
            schema_name="linked_ds",
            table_name="my_table",
        ),
        CatalogTableMetadata(
            catalog_project="consumer-proj",
            internal_catalog_id="ah_cat",
            physical_catalog_id="consumer-proj",
            share_name="linked_ds",
            schema_name="linked_ds",
            table_name="other_table",
        ),
    ]
    manager = MagicMock()
    extractor = MagicMock()
    extractor.extract_table.return_value = SimpleNamespace(
        description=None,
        columns=[],
        labels={},
        table_properties=TableProperties(table_type="TABLE"),
    )
    cat_svc = MagicMock()
    cat_svc.get_records_for_catalog.return_value = tables

    with (
        patch(f"{_MODULE}._discover_analytics_hub_listing", return_value=_LISTING),
        patch(f"{_MODULE}.BigQueryMetadataExtractor", return_value=extractor),
    ):
        saved = catalog_extractor.extract_catalog_metadata(
            {"catalog_id": "ah_cat"},
            manager,
            workspace,
            schema_filters=cat_schemas["ah_cat"],
            max_workers=1,
            catalog_service=cat_svc,
        )

    assert saved == 1
    saved_meta: TableMetadata = manager.save_table_metadata.call_args.args[0]
    assert saved_meta.table_name == "my_table"

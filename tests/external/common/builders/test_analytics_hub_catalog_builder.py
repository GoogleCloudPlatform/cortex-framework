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

"""Unit tests for AnalyticsHubCatalogBuilder."""

import pathlib
from unittest.mock import MagicMock

from common.builders.analytics_hub_catalog_builder import AnalyticsHubCatalogBuilder
from common.builders.base import BuildContext, Source
from common.schemas.config_schema import AnalyticsHubCatalogConfig
from common.schemas.workspace_schema import ResolvedCatalog
from common.services.catalog_service import CatalogTableMetadata


def test_build_output_formatting(tmp_path: pathlib.Path) -> None:
    """Verify that Source objects are registered with dataset equal to datasetId."""
    catalog_config = AnalyticsHubCatalogConfig.model_validate(
        {
            "id": "ah_dnb",
            "type": "analytics_hub",
            "bindsNamespaces": ["cortex.external.dnb"],
            "connectionSettings": {
                "projectId": "dnb-proj",
                "datasetId": "dnb_dataset",
            },
            "inlineTableSettings": {
                "tables": ["company_profile", "contact_authority"],
            },
        }
    )

    builder = AnalyticsHubCatalogBuilder()
    mock_metadata = [
        CatalogTableMetadata(
            catalog_project="dnb-proj",
            internal_catalog_id="ah_dnb",
            physical_catalog_id="dnb-proj",
            share_name="dnb_dataset",
            schema_name="dnb_dataset",
            table_name="company_profile",
        ),
        CatalogTableMetadata(
            catalog_project="dnb-proj",
            internal_catalog_id="ah_dnb",
            physical_catalog_id="dnb-proj",
            share_name="dnb_dataset",
            schema_name="dnb_dataset",
            table_name="contact_authority",
        ),
    ]

    node = ResolvedCatalog(
        id="ah_dnb",
        catalog_type="analytics_hub",
        enabled=True,
        config=catalog_config,
        builder_cls=AnalyticsHubCatalogBuilder,
    )
    mock_service = MagicMock()
    mock_service.get_records_for_catalog.return_value = mock_metadata
    ctx = BuildContext(
        output_dir=tmp_path,
        workspace=MagicMock(),
        catalog_service=mock_service,
    )

    builder.build(node, ctx)

    assert len(ctx.sources) == 2
    assert (
        Source(
            project="dnb-proj",
            dataset="dnb_dataset",
            table="company_profile",
        )
        in ctx.sources
    )
    assert (
        Source(
            project="dnb-proj",
            dataset="dnb_dataset",
            table="contact_authority",
        )
        in ctx.sources
    )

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

"""Unit tests for LakehouseCatalogBuilder."""

import pathlib
from unittest.mock import MagicMock

from common.builders.base import BuildContext, Source
from common.builders.lakehouse_catalog_builder import LakehouseCatalogBuilder
from common.schemas.config_schema import LakehouseCatalogConfig
from common.schemas.workspace_schema import ResolvedCatalog
from common.services.catalog_service import CatalogTableMetadata


def test_build_output_formatting(tmp_path: pathlib.Path) -> None:
    """Verify that Source objects are added without trailing table names in dataset field."""
    catalog_config = LakehouseCatalogConfig.model_validate(
        {
            "id": "my_catalog",
            "type": "lakehouse_delta_share",
            "bindsNamespaces": ["sap_bdc"],
            "connectionSettings": {
                "catalogId": "my_catalog_phys",
                "projectId": "cat_proj",
                "location": "US",
                "shares": [{"shareId": "share_1"}],
            },
        }
    )

    builder = LakehouseCatalogBuilder()
    mock_metadata = [
        CatalogTableMetadata(
            catalog_project="cat_proj",
            internal_catalog_id="my_catalog",
            physical_catalog_id="my_catalog_phys",
            share_name="share_1",
            schema_name="schema_1",
            table_name="table_a",
        ),
        CatalogTableMetadata(
            catalog_project="cat_proj",
            internal_catalog_id="my_catalog",
            physical_catalog_id="my_catalog_phys",
            share_name="share_1",
            schema_name="schema_1",
            table_name="table_b",
        ),
    ]

    node = ResolvedCatalog(
        id="my_catalog",
        catalog_type="lakehouse_delta_share",
        enabled=True,
        config=catalog_config,
        builder_cls=LakehouseCatalogBuilder,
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
            project="cat_proj",
            dataset="my_catalog_phys.share_1.schema_1",
            table="table_a",
        )
        in ctx.sources
    )
    assert (
        Source(
            project="cat_proj",
            dataset="my_catalog_phys.share_1.schema_1",
            table="table_b",
        )
        in ctx.sources
    )

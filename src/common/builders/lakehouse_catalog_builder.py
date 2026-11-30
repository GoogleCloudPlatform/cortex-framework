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

"""Lakehouse Catalog builder module for generating external Dataform sources."""

from __future__ import annotations

from typing import Any, ClassVar

from common.builders.base import CatalogBuilder


class LakehouseCatalogBuilder(CatalogBuilder):
    """Builder plugin for generating Dataform source declarations from external BigLake catalogs."""

    plugin_id: ClassVar[str | None] = "lakehouse_delta_share"

    def format_source_schema(self, record: Any) -> str:
        """Returns the 3-part BigLake Delta Share schema path for a table record."""
        return f"{record.physical_catalog_id}.{record.share_name}.{record.schema_name}"

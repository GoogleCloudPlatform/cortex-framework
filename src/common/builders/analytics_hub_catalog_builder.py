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

"""Analytics Hub Catalog builder module for generating external Dataform sources."""

from __future__ import annotations

from typing import Any, ClassVar

from common.builders.base import CatalogBuilder


class AnalyticsHubCatalogBuilder(CatalogBuilder):
    """Builder plugin for generating Dataform source declarations from Analytics Hub."""

    plugin_id: ClassVar[str | None] = "analytics_hub"

    def format_source_schema(self, record: Any) -> str:
        """Returns the linked BigQuery dataset name for an Analytics Hub table record."""
        return str(record.schema_name)

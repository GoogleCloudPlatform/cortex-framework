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

"""Base interface for metadata providers."""

import abc
from typing import Any


class MetadataProvider(abc.ABC):
    """Base class for retrieving database schemas and keys."""

    @abc.abstractmethod
    def get_schema_and_keys(
        self,
        project_id: str,
        dataset_id: str,
        table: str,
        is_cdc: bool = True,
        **kwargs: Any,
    ) -> tuple[list[str], list[str], dict[str, str]]:
        """Retrieves column names, primary keys, and column descriptions or types for a table.

        Args:
            project_id: Target GCP project ID.
            dataset_id: Target BigQuery dataset ID.
            table: Physical or logical table name.
            is_cdc: Whether CDC mode is enabled.
            **kwargs: Source-specific options (e.g., sap_table or keys_override).

        Returns:
            Tuple of (columns, primary_keys, column_types_or_descriptions).
        """
        pass

    def get_key_field_metadata(
        self,
        table: str,
        **kwargs: Any,
    ) -> dict[str, dict[str, Any]] | None:
        """Returns optional source-system metadata per key column (e.g., native type/length).

        Returns ``None`` when the provider does not supply source-system key metadata.
        """
        return None

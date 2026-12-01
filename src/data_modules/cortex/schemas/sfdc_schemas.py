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

"""Salesforce domain table settings schemas."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, ClassVar

import pydantic
from pydantic_core import PydanticCustomError

from common.sdk import (
    BaseFoundationTableItem,
    BaseFoundationTarget,
    BaseSchemaModel,
    BigQueryLabel,
    ClusterDetails,
    FlatProductTableSettings,
    PartitionDetails,
    pascal_to_snake,
)

_RETIRED_SFDC_SOFT_DELETE_KEYS: frozenset[str] = frozenset({"remove_is_deleted", "removeIsDeleted"})


class SfdcProductTableSettings(FlatProductTableSettings):
    """Root configuration schema for Salesforce data products."""

    _product_label: ClassVar[str] = "SFDC"
    _forbidden_section_keys: ClassVar[frozenset[str]] = frozenset({"common", "ecc", "s4"})

    @pydantic.model_validator(mode="before")
    @classmethod
    def reject_remove_is_deleted(cls, data: Any) -> Any:
        """Rejects retired remove_is_deleted / removeIsDeleted settings on SFDC products."""
        if isinstance(data, dict):
            for table_name, entry in data.items():
                if not isinstance(entry, dict):
                    continue
                filters = entry.get("filters")
                has_retired_key = bool(_RETIRED_SFDC_SOFT_DELETE_KEYS & entry.keys()) or (
                    isinstance(filters, dict)
                    and bool(_RETIRED_SFDC_SOFT_DELETE_KEYS & filters.keys())
                )
                if has_retired_key:
                    raise PydanticCustomError(
                        "sfdc_remove_is_deleted_not_supported",
                        "SFDC product table settings no longer support 'remove_is_deleted' / "
                        "'removeIsDeleted' (found on table '{table_name}'); soft-delete state "
                        "is preserved in-place via 'is_deleted'.",
                        {"table_name": str(table_name)},
                    )
        return data


class SfdcFoundationSource(BaseSchemaModel):
    """Source configuration for Salesforce Data Foundation."""

    table_name: str
    sfdc_table_name: str | None = None
    keys: list[str] | None = None
    is_cdc: bool = True

    @pydantic.model_validator(mode="after")
    def normalize_sfdc_table_name(self) -> SfdcFoundationSource:
        if not self.sfdc_table_name:
            self.sfdc_table_name = self.table_name
        return self


class SfdcFoundationTarget(BaseFoundationTarget):
    """Target configuration for Salesforce Data Foundation."""


class SfdcFoundationTableConfig(BaseFoundationTableItem[SfdcFoundationTarget]):
    """Table item configuration for Salesforce Data Foundation."""

    source: SfdcFoundationSource
    target: SfdcFoundationTarget = pydantic.Field(default_factory=SfdcFoundationTarget)

    @pydantic.model_validator(mode="before")
    @classmethod
    def reject_remove_is_deleted(cls, data: Any) -> Any:
        """Rejects retired removeIsDeleted / remove_is_deleted settings on SFDC foundation."""
        if isinstance(data, dict) and (_RETIRED_SFDC_SOFT_DELETE_KEYS & data.keys()):
            raise PydanticCustomError(
                "sfdc_remove_is_deleted_not_supported",
                "SFDC foundation table settings no longer support 'removeIsDeleted' / "
                "'remove_is_deleted'; soft-delete state is preserved in-place via 'IsDeleted'.",
                {},
            )
        return data

    @pydantic.model_validator(mode="after")
    def normalize_target_table_name(self) -> SfdcFoundationTableConfig:
        if self.source and self.source.sfdc_table_name and not self.target.table_name:
            self.target.table_name = pascal_to_snake(self.source.sfdc_table_name)
        return self

    @property
    def partition_details(self) -> PartitionDetails | None:
        return self.target.partition_details if self.target else None

    @property
    def cluster_details(self) -> ClusterDetails | None:
        return self.target.cluster_details if self.target else None

    @property
    def labels(self) -> Sequence[BigQueryLabel]:
        return self.target.big_query_labels if self.target else ()

    @property
    def resolved_source_table_name(self) -> str:
        return self.source.table_name

    @property
    def resolved_target_table_name(self) -> str:
        sfdc_name = self.source.sfdc_table_name or self.source.table_name
        return (self.target.table_name or pascal_to_snake(sfdc_name)).lower()

    @property
    def match_names(self) -> frozenset[str]:
        names: set[str] = set()
        if self.target and self.target.table_name:
            names.add(self.target.table_name.lower())
        if self.source:
            if self.source.table_name:
                names.add(self.source.table_name.lower())
            if self.source.sfdc_table_name:
                names.add(self.source.sfdc_table_name.lower())
                names.add(pascal_to_snake(self.source.sfdc_table_name).lower())
        return frozenset(names)


class SfdcFoundationTableSettings(pydantic.RootModel[list[SfdcFoundationTableConfig]]):
    """Root configuration schema for Salesforce Data Foundation."""

    def get_table_items(
        self,
        version: str | None = None,
    ) -> Sequence[SfdcFoundationTableConfig]:
        """Returns all configured SFDC foundation table items."""
        del version
        return list(self.root)

    def get_enabled_tables(
        self,
        version: str | None = None,
        *,
        lowercase: bool = True,
        include_source_aliases: bool = True,
    ) -> set[str]:
        """Returns the set of table names enabled in these settings."""
        del version
        enabled: set[str] = set()
        for item in self.root:
            if include_source_aliases and item.source:
                if item.source.table_name:
                    val = item.source.table_name
                    enabled.add(val.lower() if lowercase else val)
                if item.source.sfdc_table_name:
                    val = item.source.sfdc_table_name
                    enabled.add(val.lower() if lowercase else val)
            if item.target and item.target.table_name:
                val = item.target.table_name
                enabled.add(val.lower() if lowercase else val)
        return enabled

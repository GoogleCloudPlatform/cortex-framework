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

"""SAP Data Foundation module settings, taxonomy enums, and table settings schemas."""

from __future__ import annotations

from collections.abc import Sequence
from enum import StrEnum

import pydantic

from common.sdk import (
    BaseFoundationTableItem,
    BaseFoundationTarget,
    BaseSchemaModel,
    BigQueryLabel,
    ClusterDetails,
    CortexBaseModel,
    NonEmptyString,
    PartitionDetails,
    SapVersion,
)


class SapLineOfBusiness(StrEnum):
    """Valid SAP line-of-business tag and label values."""

    CROSS_DOMAIN = "cross_domain"
    FINANCE = "finance"
    HR = "hr"
    IT = "it"
    MANUFACTURING = "manufacturing"
    SALES = "sales"
    SUPPLY_CHAIN = "supply_chain"


class SapModule(StrEnum):
    """Valid SAP module tag and label values."""

    SAP_BASIS = "sap_basis"
    SAP_CO = "sap_co"
    SAP_FI = "sap_fi"
    SAP_FSCM = "sap_fscm"
    SAP_HCM = "sap_hcm"
    SAP_LE = "sap_le"
    SAP_MM = "sap_mm"
    SAP_PP = "sap_pp"
    SAP_PS = "sap_ps"
    SAP_SD = "sap_sd"
    SAP_TRM = "sap_trm"


class NullPrimaryKeyHandlingMode(StrEnum):
    """Policy controlling how SQL NULL primary keys in SAP source tables are handled."""

    PRESERVE = "preserve"
    SAP_INITIAL_VALUE = "sap_initial_value"


class NullPrimaryKeyHandlingConfig(CortexBaseModel):
    """Scoped null primary-key handling configuration for SAP foundation modules."""

    mode: NullPrimaryKeyHandlingMode = NullPrimaryKeyHandlingMode.PRESERVE
    include_tables: list[NonEmptyString] | None = None
    exclude_tables: list[NonEmptyString] | None = None

    @pydantic.model_validator(mode="after")
    def validate_table_scoping(self) -> NullPrimaryKeyHandlingConfig:
        if self.include_tables is not None:
            self.include_tables = list(
                dict.fromkeys(str(t).strip().lower() for t in self.include_tables if str(t).strip())
            )
            if not self.include_tables:
                raise ValueError("'includeTables' cannot be empty when specified.")
        if self.exclude_tables is not None:
            self.exclude_tables = list(
                dict.fromkeys(str(t).strip().lower() for t in self.exclude_tables if str(t).strip())
            )
            if not self.exclude_tables:
                raise ValueError("'excludeTables' cannot be empty when specified.")
        if self.include_tables is not None and self.exclude_tables is not None:
            raise ValueError(
                "Cannot specify both 'includeTables' and 'excludeTables' under "
                "'nullPrimaryKeyHandling'."
            )
        if self.mode == NullPrimaryKeyHandlingMode.PRESERVE and (
            self.include_tables is not None or self.exclude_tables is not None
        ):
            raise ValueError(
                "'includeTables' and 'excludeTables' require "
                "nullPrimaryKeyHandling.mode='sap_initial_value'."
            )
        return self


class SAPModuleSettings(CortexBaseModel):
    """SAP-specific foundation module settings."""

    sap_version: SapVersion
    mandt: NonEmptyString
    null_primary_key_handling: NullPrimaryKeyHandlingMode | NullPrimaryKeyHandlingConfig = (
        NullPrimaryKeyHandlingMode.PRESERVE
    )


class SapFoundationSource(BaseSchemaModel):
    """Source table configuration for SAP Data Foundation."""

    table_name: str
    sap_table_name: str | None = None
    keys: list[str] | None = None
    is_cdc: bool = True

    @pydantic.model_validator(mode="after")
    def normalize_sap_table_name(self) -> SapFoundationSource:
        if not self.sap_table_name:
            self.sap_table_name = self.table_name
        return self


class SapFoundationTarget(BaseFoundationTarget):
    """Publish targeting settings for SAP Data Foundation."""

    null_primary_key_handling: NullPrimaryKeyHandlingMode | None = None


class SapFoundationTableItem(BaseFoundationTableItem[SapFoundationTarget]):
    """Item descriptor schema for SAP Data Foundation mappings block."""

    source: SapFoundationSource | None = None
    target: SapFoundationTarget = pydantic.Field(default_factory=SapFoundationTarget)

    @pydantic.model_validator(mode="after")
    def normalize_target_table_name(self) -> SapFoundationTableItem:
        if self.source and self.source.sap_table_name and not self.target.table_name:
            self.target.table_name = self.source.sap_table_name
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
        return self.source.table_name if self.source else ""

    @property
    def resolved_target_table_name(self) -> str:
        raw = (
            (self.target.table_name if self.target else None)
            or (self.source.sap_table_name if self.source else None)
            or (self.source.table_name if self.source else "")
        )
        return raw.lower()

    @property
    def match_names(self) -> frozenset[str]:
        names: set[str] = set()
        if self.target and self.target.table_name:
            names.add(self.target.table_name.lower())
        if self.source:
            if self.source.table_name:
                names.add(self.source.table_name.lower())
            if self.source.sap_table_name:
                names.add(self.source.sap_table_name.lower())
        return frozenset(names)


class SapFoundationTableSettings(BaseSchemaModel):
    """Root configuration schema for SAP Data Foundation."""

    ecc: list[SapFoundationTableItem] = pydantic.Field(default_factory=list)
    s4: list[SapFoundationTableItem] = pydantic.Field(default_factory=list)
    common: list[SapFoundationTableItem] = pydantic.Field(default_factory=list)

    def get_table_items(
        self,
        version: str | None = None,
    ) -> Sequence[SapFoundationTableItem]:
        """Returns SAP foundation table items active for ``version`` (or all sections if None)."""
        items: list[SapFoundationTableItem] = list(self.common)
        if version is not None:
            v_lower = str(version).lower()
            if v_lower == SapVersion.ECC:
                items.extend(self.ecc)
            elif v_lower == SapVersion.S4:
                items.extend(self.s4)
        else:
            items.extend(self.ecc)
            items.extend(self.s4)
        return items

    def get_enabled_tables(
        self,
        version: str | None = None,
        *,
        lowercase: bool = True,
        include_source_aliases: bool = True,
    ) -> set[str]:
        """Returns enabled table names for ``version``."""
        enabled_tables: set[str] = set()
        for item in self.get_table_items(version=version):
            if include_source_aliases and item.source:
                if item.source.table_name:
                    val = item.source.table_name
                    enabled_tables.add(val.lower() if lowercase else val)
                if item.source.sap_table_name:
                    val = item.source.sap_table_name
                    enabled_tables.add(val.lower() if lowercase else val)
            if item.target and item.target.table_name:
                val = item.target.table_name
                enabled_tables.add(val.lower() if lowercase else val)
        return enabled_tables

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

import enum


class ModuleCategory(enum.StrEnum):
    FOUNDATION = "foundation"
    FOUNDATIONAL_PRODUCT = "source_aligned_product"
    COMPOSITE_PRODUCT = "consumption_product"


class ConfigModuleCategory(enum.StrEnum):
    """Top-level module section keys in generated Dataform ``includes/config.js``."""

    FOUNDATION = "foundation"
    PRODUCT = "product"


class DeploymentTargetType(enum.StrEnum):
    DATAFORM = "dataform"
    GIT = "git"


class PartitionType(enum.StrEnum):
    """BigQuery table partitioning strategy."""

    TIME = "time"
    INTEGER = "integer"


class PartitionDataType(enum.StrEnum):
    """Physical BigQuery column data type for a time-partitioned table."""

    DATE = "DATE"
    DATETIME = "DATETIME"
    TIMESTAMP = "TIMESTAMP"


class MaterializationType(enum.StrEnum):
    INCREMENTAL = "incremental"
    TABLE = "table"
    VIEW = "view"


class StandardRuleType(enum.StrEnum):
    NON_NULL = "non_null"
    UNIQUE_KEY = "unique_key"
    RANGE = "range"
    FOREIGN_KEY = "foreign_key"
    ACCEPTED_VALUES = "accepted_values"
    CROSS_LAYER_PARITY = "cross_layer_parity"


class ParityConversion(enum.StrEnum):
    """Conversion applied to a metric before a cross_layer_parity comparison."""

    NONE = "none"
    SAP_CURRENCY_DECIMAL_SHIFT = "sap_currency_decimal_shift"

    @property
    def required_tables(self) -> tuple[str, ...]:
        """Returns auxiliary lookup table names required by this parity conversion."""
        if self is ParityConversion.SAP_CURRENCY_DECIMAL_SHIFT:
            return ("tcurx",)
        return ()


class AgentContextVersion(enum.StrEnum):
    """Target context version for a Conversational Analytics DataAgent."""

    PUBLISHED = "published"
    STAGING = "staging"


class AgentSyncAction(enum.StrEnum):
    """Action determined by comparing desired resource state against live GCP API state."""

    NEEDS_CREATION = "NEEDS_CREATION"
    NEEDS_UPDATE = "NEEDS_UPDATE"
    NO_CHANGE = "NO_CHANGE"
    NOT_MANAGED = "NOT_MANAGED"


class AgentSyncStatus(enum.StrEnum):
    """Result status of synchronizing a Conversational Analytics or Gemini asset."""

    SUCCESS = "SUCCESS"
    PRECONDITION_NOT_MET = "PRECONDITION_NOT_MET"
    ERROR = "ERROR"


class DataClass(enum.StrEnum):
    """Valid data asset classification label and tag values."""

    MASTERDATA = "masterdata"
    TRANSACTIONAL = "transactional"
    REPORTING = "reporting"


class ProductScheduleCadence(enum.StrEnum):
    """Valid Dataform schedule cadence tags for data products."""

    HOURLY = "hourly"
    DAILY = "daily"
    MONTHLY = "monthly"


class FoundationScheduleCadence(enum.StrEnum):
    """Valid Dataform schedule cadence tags for data foundations."""

    HOURLY = "hourly"
    DAILY = "daily"
    WEEKLY = "weekly"
    MONTHLY = "monthly"
    YEARLY = "yearly"
    ONCE = "once"

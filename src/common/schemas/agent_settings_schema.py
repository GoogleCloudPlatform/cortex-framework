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

"""Configuration schema models for Conversational Analytics agent settings."""

import re
import types
from collections.abc import Mapping
from typing import Annotated, Final

import pydantic
from pydantic import BeforeValidator, StringConstraints, alias_generators

from .base import (
    NonEmptyString,
    OptionalNonEmptyString,
    _empty_to_none,
)

OptionalDisplayName = Annotated[
    Annotated[str, StringConstraints(min_length=1, max_length=256, strip_whitespace=True)] | None,
    BeforeValidator(_empty_to_none),
]

AGENT_ID_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z]([a-z0-9-]{0,61}[a-z0-9])?$")
GCP_LOCATION_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")


def validate_gcp_agent_id(value: str) -> str:
    """Validates `agentId` against GCP DataAgent resource ID constraints.

    Args:
        value: Candidate `agentId` string.

    Returns:
        Validated `agentId` string.

    Raises:
        ValueError: If `value` violates GCP DataAgent resource ID rules.
    """
    if not AGENT_ID_RE.match(value):
        raise ValueError(
            f"Invalid agentId '{value}'. Must be 1-63 characters of lowercase letters, "
            "digits, and hyphens, starting with a letter and not ending with a hyphen."
        )
    return value


def validate_gcp_location(value: str | None, field_desc: str = "location") -> str | None:
    """Validates and normalizes an optional GCP location identifier.

    Args:
        value: Raw location string from configuration, or None.
        field_desc: Human-readable field label included in validation errors.

    Returns:
        Normalized lowercase location string, or None if unset.

    Raises:
        ValueError: If `value` contains invalid characters or formatting.
    """
    if value is None:
        return None
    normalized = value.strip().lower()
    if not normalized or not GCP_LOCATION_RE.match(normalized):
        raise ValueError(
            f"Invalid {field_desc} '{value}'. Location must contain only letters, digits, "
            "and hyphens (e.g., 'us', 'eu', 'global', 'us-east4', 'europe-west2')."
        )
    return normalized


SUPPORTED_BQ_PARAMETER_TYPES: Final[frozenset[str]] = frozenset(
    {
        "STRING",
        "INT64",
        "INTEGER",
        "FLOAT64",
        "FLOAT",
        "NUMERIC",
        "BIGNUMERIC",
        "BOOL",
        "BOOLEAN",
        "DATE",
        "DATETIME",
        "TIME",
        "TIMESTAMP",
        "BYTES",
        "GEOGRAPHY",
        "JSON",
    }
)

_CANONICAL_PARAMETER_TYPE_ALIASES: Final[Mapping[str, str]] = types.MappingProxyType(
    {
        "INTEGER": "INT64",
        "FLOAT": "FLOAT64",
        "BOOLEAN": "BOOL",
    }
)

MAX_CONVERSATIONAL_ANALYTICS_BILLED_BYTES: Final[int] = 500_000_000_000  # 500 GB API limit
DEFAULT_MAX_BILLED_BYTES: Final[int] = 10_737_418_240  # 10 GiB default

_PARAMETER_NAME_RE: Final[re.Pattern[str]] = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")
_LABEL_KEY_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z][a-z0-9_-]{0,62}$")
_LABEL_VALUE_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z0-9_-]{0,63}$")
GOLDEN_QUERY_PLACEHOLDER_RE: Final[re.Pattern[str]] = re.compile(
    r"\{([a-zA-Z0-9_-]+)\.(project_id|projectId|dataset_id|datasetId)\}"
)


class AgentSettingsBaseModel(pydantic.BaseModel):
    """Base model with camelCase alias support and strict field validation."""

    model_config = pydantic.ConfigDict(
        extra="forbid",
        alias_generator=alias_generators.to_camel,
        populate_by_name=True,
    )


class QueryParameterConfig(AgentSettingsBaseModel):
    """Parameter definition for parameterized golden SQL queries."""

    name: NonEmptyString
    data_type: NonEmptyString
    description: str = ""

    @pydantic.field_validator("name")
    @classmethod
    def validate_parameter_name(cls, value: str) -> str:
        """Validates that the parameter name is a valid identifier without leading '@'."""
        if not _PARAMETER_NAME_RE.match(value):
            raise ValueError(
                f"Invalid query parameter name '{value}'. Must be alphanumeric/underscores "
                "without a leading '@' (e.g., 'country', 'start_date')."
            )
        return value

    @pydantic.field_validator("data_type")
    @classmethod
    def validate_data_type(cls, value: str) -> str:
        """Validates and normalizes the BigQuery GoogleSQL parameter data type."""
        upper_val = value.strip().upper()
        if upper_val not in SUPPORTED_BQ_PARAMETER_TYPES:
            supported_str = ", ".join(sorted(SUPPORTED_BQ_PARAMETER_TYPES))
            raise ValueError(
                f"Unsupported parameter dataType '{value}'. Must be one of: {supported_str}."
            )
        return _CANONICAL_PARAMETER_TYPE_ALIASES.get(upper_val, upper_val)


class GoldenQueryConfig(AgentSettingsBaseModel):
    """Verified natural-language-to-SQL example query configuration."""

    question: NonEmptyString
    sql: OptionalNonEmptyString = None
    inline_sql: OptionalNonEmptyString = None
    parameters: list[QueryParameterConfig] = pydantic.Field(default_factory=list)

    _resolved_sql: str | None = pydantic.PrivateAttr(default=None)

    @property
    def resolved_sql(self) -> str | None:
        """Returns the resolved SQL text (from external .sql file or inlineSql)."""
        if self._resolved_sql is not None:
            return self._resolved_sql
        return self.inline_sql

    @resolved_sql.setter
    def resolved_sql(self, sql_text: str) -> None:
        """Sets the resolved SQL text loaded from an external .sql file."""
        self._resolved_sql = sql_text

    @pydantic.model_validator(mode="after")
    def validate_sql_exclusivity(self) -> "GoldenQueryConfig":
        """Ensures exactly one of 'sql' or 'inlineSql' is provided."""
        if self.sql is not None and self.inline_sql is not None:
            raise ValueError("Cannot specify both 'sql' and 'inlineSql' in a goldenQuery entry.")
        if self.sql is None and self.inline_sql is None:
            raise ValueError("Must specify either 'sql' or 'inlineSql' in a goldenQuery entry.")
        return self


class GlossaryTermConfig(AgentSettingsBaseModel):
    """Domain business glossary term and KPI definition."""

    display_name: NonEmptyString
    description: NonEmptyString
    labels: list[str] = pydantic.Field(default_factory=list)


class SchemaTableEndpointConfig(AgentSettingsBaseModel):
    """Left or right table endpoint in a schema relationship join definition."""

    data_product: NonEmptyString
    table: NonEmptyString
    columns: list[NonEmptyString] = pydantic.Field(min_length=1)


class SchemaRelationshipConfig(AgentSettingsBaseModel):
    """Explicit intra-product or cross-product table join path."""

    left_table: SchemaTableEndpointConfig
    right_table: SchemaTableEndpointConfig
    confidence_score: float = pydantic.Field(default=1.0, ge=0.0, le=1.0)

    @pydantic.model_validator(mode="after")
    def validate_column_counts(self) -> "SchemaRelationshipConfig":
        """Ensures leftTable and rightTable join column lists have equal length."""
        if len(self.left_table.columns) != len(self.right_table.columns):
            raise ValueError(
                "leftTable.columns and rightTable.columns must have the same number of columns."
            )
        return self


class AgentOptionsConfig(AgentSettingsBaseModel):
    """Runtime execution options for a Conversational Analytics Data Agent."""

    enable_python_analysis: bool = False
    max_billed_bytes: int | None = pydantic.Field(
        default=DEFAULT_MAX_BILLED_BYTES,
        ge=1,
        le=MAX_CONVERSATIONAL_ANALYTICS_BILLED_BYTES,
    )


class AgentDataProductConfig(AgentSettingsBaseModel):
    """Data Product dependency reference for a Conversational Analytics Data Agent."""

    id: NonEmptyString
    include_tables: list[NonEmptyString] | None = None

    @pydantic.field_validator("include_tables")
    @classmethod
    def validate_include_tables(cls, value: list[str] | None) -> list[str] | None:
        """Ensures includeTables is non-empty when explicitly specified."""
        if value is not None and len(value) == 0:
            raise ValueError("includeTables cannot be an empty list when specified.")
        return value


class AgentSettingsModel(AgentSettingsBaseModel):
    """Domain model for agentSettings YAML files and inlineAgentSettings blocks."""

    display_name: OptionalDisplayName = None
    description: Annotated[str, StringConstraints(min_length=1, max_length=1024)]
    labels: dict[str, str] = pydantic.Field(default_factory=dict)
    data_products: list[AgentDataProductConfig] = pydantic.Field(min_length=1)
    system_instruction: OptionalNonEmptyString = None
    inline_system_instruction: OptionalNonEmptyString = None
    schema_relationships: list[SchemaRelationshipConfig] = pydantic.Field(default_factory=list)
    glossary_terms: list[GlossaryTermConfig] = pydantic.Field(default_factory=list)
    golden_queries: list[GoldenQueryConfig] = pydantic.Field(default_factory=list)
    options: AgentOptionsConfig = pydantic.Field(default_factory=AgentOptionsConfig)

    _resolved_system_instruction: str | None = pydantic.PrivateAttr(default=None)

    @pydantic.field_validator("labels")
    @classmethod
    def validate_labels(cls, value: dict[str, str]) -> dict[str, str]:
        """Validates that DataAgent labels conform to Google Cloud resource label constraints."""
        if len(value) > 63:
            raise ValueError(
                "DataAgent 'labels' cannot exceed 63 key-value pairs to reserve headroom for "
                "Cortex management labels (max 64 total)."
            )
        for k, v in value.items():
            if not _LABEL_KEY_RE.match(k):
                raise ValueError(
                    f"Invalid label key '{k}'. Keys must start with a lowercase letter, "
                    "contain only lowercase letters, numbers, underscores, or hyphens, "
                    "and be at most 63 characters."
                )
            if not _LABEL_VALUE_RE.match(v):
                raise ValueError(
                    f"Invalid label value '{v}' for key '{k}'. Values must contain only "
                    "lowercase letters, numbers, underscores, or hyphens, and be at most "
                    "63 characters."
                )
        return value

    @property
    def resolved_system_instruction(self) -> str:
        """Returns the resolved system instruction text."""
        if self._resolved_system_instruction is not None:
            return self._resolved_system_instruction
        return self.inline_system_instruction or ""

    @resolved_system_instruction.setter
    def resolved_system_instruction(self, instruction: str) -> None:
        """Sets the resolved system instruction loaded from an external file."""
        self._resolved_system_instruction = instruction

    @pydantic.model_validator(mode="after")
    def validate_system_instruction_exclusivity(self) -> "AgentSettingsModel":
        """Ensures systemInstruction and inlineSystemInstruction are mutually exclusive."""
        if self.system_instruction is not None and self.inline_system_instruction is not None:
            raise ValueError(
                "Cannot specify both 'systemInstruction' and 'inlineSystemInstruction'."
            )
        return self

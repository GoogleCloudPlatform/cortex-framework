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

"""Source-agnostic declarative data quality assertion schema models."""

from __future__ import annotations

import re
from typing import Annotated, Any

import pydantic
from pydantic import ValidationInfo, alias_generators

from .enums import ParityConversion, StandardRuleType
from .errors import (
    AssertionErrorCode,
    raise_assertion_error,
)

_IDENTIFIER_PATTERN = re.compile(r"^[a-zA-Z0-9_]+$")
_COLUMN_PATH_PATTERN = re.compile(r"^[a-zA-Z0-9_]+(?:\.[a-zA-Z0-9_]+)*$")

# A table reference of one to three dot-separated segments. The ceiling is not arbitrary:
# the generated JS splits on '.' and spreads the parts into Dataform's ref(), which accepts
# at most ref(database, schema, name). When three segments are provided, the first segment
# represents the GCP project ID and may contain hyphens.
_QUALIFIED_NAME_PATTERN = re.compile(
    r"^([a-zA-Z0-9_]+(\.[a-zA-Z0-9_]+)?|[a-zA-Z0-9_-]+\.[a-zA-Z0-9_]+\.[a-zA-Z0-9_]+)$"
)

# BigQuery's maximum table/view ID length. Dataform imposes no stricter limit of its own,
# so this is the real ceiling for a generated assertion action name.
MAX_ASSERTION_NAME_LENGTH = 1024

NonEmptyString = Annotated[str, pydantic.StringConstraints(min_length=1)]
StrictFiniteFloat = Annotated[float, pydantic.Field(strict=True, allow_inf_nan=False)]
AllowedValue = pydantic.StrictStr | pydantic.StrictInt | StrictFiniteFloat


def validate_identifier(value: str, context: str) -> str:
    """Validates that a string is a safe SQL/Dataform identifier (alphanumeric and underscores)."""
    if not _IDENTIFIER_PATTERN.match(value):
        raise_assertion_error(AssertionErrorCode.INVALID_IDENTIFIER, context=context, value=value)
    return value


def validate_column_path(value: str, context: str) -> str:
    """Validates a column identifier or dot-separated nested STRUCT field path."""
    if not _COLUMN_PATH_PATTERN.match(value):
        raise_assertion_error(AssertionErrorCode.INVALID_IDENTIFIER, context=context, value=value)
    return value


def validate_qualified_name(value: str, context: str) -> str:
    """Validates a table reference of up to three dot-separated identifier segments."""
    if not _QUALIFIED_NAME_PATTERN.match(value):
        raise_assertion_error(
            AssertionErrorCode.INVALID_QUALIFIED_NAME, context=context, value=value
        )
    return value


def validate_lookback_days(value: Any) -> Any:
    """Validates that lookback_days is an integer greater than or equal to 1."""
    # In Python, bool subclasses int (isinstance(True, int) evaluates to True).
    # Explicitly reject booleans before evaluating integer bounds so boolean values
    # (such as lookback_days: true) are not silently coerced to integer 1.
    if value is not None and (isinstance(value, bool) or (isinstance(value, int) and value < 1)):
        raise_assertion_error(AssertionErrorCode.INVALID_LOOKBACK_DAYS, value=value)
    return value


class BaseSchemaModel(pydantic.BaseModel):
    """Base model with camelCase alias support for YAML loads."""

    model_config = pydantic.ConfigDict(
        extra="ignore",
        alias_generator=alias_generators.to_camel,
        populate_by_name=True,
    )


class StrictAssertionSchemaModel(BaseSchemaModel):
    """Base model for assertion configurations that rejects unknown keys."""

    model_config = pydantic.ConfigDict(
        extra="forbid",
        alias_generator=alias_generators.to_camel,
        populate_by_name=True,
    )


class ParityMetricConfig(StrictAssertionSchemaModel):
    """One metric compared by a cross_layer_parity rule."""

    name: str | None = None
    column: str
    parent_column: str
    conversion: ParityConversion = ParityConversion.NONE
    # Exactly one of these is set when conversion applies currency scaling. The parent-side
    # column is preferred: shifting the parent value also catches a child that picked the
    # wrong currency column, whereas un-shifting the child with its own currency cancels that out.
    currency_column: str | None = None
    parent_currency_column: str | None = None

    @pydantic.field_validator("name")
    @classmethod
    def validate_metric_name(cls, value: str | None, info: ValidationInfo) -> str | None:
        if value is not None:
            validate_identifier(value, f"{info.field_name} in parity metric")
        return value

    @pydantic.field_validator(
        "column", "parent_column", "currency_column", "parent_currency_column"
    )
    @classmethod
    def validate_column_paths(cls, value: str | None, info: ValidationInfo) -> str | None:
        if value is not None:
            validate_column_path(value, f"{info.field_name} in parity metric")
        return value

    @property
    def resolved_name(self) -> str:
        """Returns the metric label reported in failing rows."""
        return self.name or self.column.replace(".", "_")

    @pydantic.model_validator(mode="after")
    def validate_conversion(self) -> ParityMetricConfig:
        has_child_currency = self.currency_column is not None
        has_parent_currency = self.parent_currency_column is not None
        if self.conversion != ParityConversion.NONE:
            if has_child_currency == has_parent_currency:
                raise_assertion_error(
                    AssertionErrorCode.PARITY_CURRENCY_SOURCE, name=self.resolved_name
                )
        elif has_child_currency or has_parent_currency:
            raise_assertion_error(
                AssertionErrorCode.PARITY_CURRENCY_WITHOUT_SHIFT,
                name=self.resolved_name,
                conversion=self.conversion.value,
            )
        return self


def _validate_parity_filter(
    value: dict[str, list[AllowedValue]] | None, context: str
) -> dict[str, list[AllowedValue]] | None:
    """Validates a structured parity filter: column keys mapped to non-empty IN-lists."""
    if value is None:
        return value
    for column, allowed in value.items():
        validate_column_path(column, context)
        if not allowed:
            raise_assertion_error(AssertionErrorCode.PARITY_EMPTY_FILTER_VALUES, column=column)
    return value


class StandardRuleConfig(StrictAssertionSchemaModel):
    """Configuration for an out-of-the-box standard data quality assertion."""

    rule_type: StandardRuleType
    name: str | None = None
    enabled: bool = True
    # Every standard rule takes its target columns as a list. Rules that are inherently
    # single-column (currently only 'range') enforce a length of one in the semantics
    # validator rather than by exposing a second, singular field: one field per concept
    # keeps the Python schema and assertion_helper.js from drifting on precedence.
    columns: list[str] | None = None
    min_value: float | None = None
    max_value: float | None = None
    allowed_values: list[AllowedValue] | None = None
    parent_table: str | None = None
    parent_columns: list[str] | None = None
    blocking: bool = False
    # No framework default: the fallback comes from data.default_assertion_severity,
    # so the vocabulary and its default stay entirely customer-owned.
    severity: str | None = None
    lookback_days: int | None = None
    prune_partition: bool = False
    # cross_layer_parity only. 'columns'/'parent_columns'/'parent_table' carry the join key.
    metrics: list[ParityMetricConfig] | None = None
    tolerance: float | None = None
    compare_row_counts: bool = True
    # Structured row scoping: each column maps to an IN-list, and all columns are ANDed.
    # Deliberately not free-form SQL, so the generated query stays fully validated.
    parent_filter: dict[str, list[AllowedValue]] | None = None
    child_filter: dict[str, list[AllowedValue]] | None = None

    @pydantic.field_validator("lookback_days", mode="before")
    @classmethod
    def validate_lookback(cls, value: Any) -> Any:
        return validate_lookback_days(value)

    @pydantic.field_validator("name")
    @classmethod
    def validate_name(cls, value: str | None) -> str | None:
        if value is not None:
            validate_identifier(value, "standard assertion rule name")
        return value

    @pydantic.field_validator("parent_table")
    @classmethod
    def validate_parent_table(cls, value: str | None) -> str | None:
        if value is not None:
            validate_qualified_name(value, "parent_table in standard assertion rule")
        return value

    @pydantic.field_validator("columns", "parent_columns")
    @classmethod
    def validate_columns(cls, value: list[str] | None, info: ValidationInfo) -> list[str] | None:
        if value is not None:
            for col in value:
                validate_column_path(col, f"{info.field_name} in standard assertion rule")
        return value

    @pydantic.field_validator("parent_filter", "child_filter")
    @classmethod
    def validate_filters(
        cls, value: dict[str, list[AllowedValue]] | None, info: ValidationInfo
    ) -> dict[str, list[AllowedValue]] | None:
        return _validate_parity_filter(value, f"{info.field_name} column in standard rule")

    @property
    def resolved_parent_columns(self) -> list[str]:
        """Returns the parent-side columns of a foreign key or parity key, matched positionally."""
        return list(self.parent_columns or self.columns or [])

    @property
    def resolved_name(self) -> str:
        """Returns the stable suffix used to build the Dataform assertion action name."""
        if self.name:
            return self.name
        rule_type = self.rule_type.value
        cols = [c.replace(".", "_") for c in (self.columns or [])]
        # Extract only the leaf table name, excluding project and dataset qualifiers.
        parent_table_name = (self.parent_table or "").split(".")[-1]
        if self.rule_type == StandardRuleType.FOREIGN_KEY:
            return f"{rule_type}_{'_'.join(cols)}_to_{parent_table_name}"
        if self.rule_type == StandardRuleType.CROSS_LAYER_PARITY:
            # Join columns are omitted so multi-column composite keys keep action names concise.
            return f"{rule_type}_to_{parent_table_name}"
        return f"{rule_type}_{'_'.join(cols)}" if cols else rule_type

    @pydantic.model_validator(mode="after")
    def validate_rule_semantics(self) -> StandardRuleConfig:
        if self.rule_type == StandardRuleType.NON_NULL:
            if not self.columns:
                raise_assertion_error(
                    AssertionErrorCode.MISSING_COLUMNS, rule_type=self.rule_type.value
                )
        elif self.rule_type == StandardRuleType.RANGE:
            if not self.columns or len(self.columns) != 1:
                raise_assertion_error(AssertionErrorCode.RANGE_REQUIRES_SINGLE_COLUMN)
            if self.min_value is None and self.max_value is None:
                raise_assertion_error(AssertionErrorCode.RANGE_REQUIRES_BOUND)
            if (
                self.min_value is not None
                and self.max_value is not None
                and self.min_value > self.max_value
            ):
                raise_assertion_error(
                    AssertionErrorCode.RANGE_MIN_GREATER_THAN_MAX,
                    min_value=self.min_value,
                    max_value=self.max_value,
                )
        elif self.rule_type == StandardRuleType.FOREIGN_KEY:
            if not self.columns:
                raise_assertion_error(AssertionErrorCode.FOREIGN_KEY_MISSING_COLUMN)
            if not self.parent_table:
                raise_assertion_error(AssertionErrorCode.FOREIGN_KEY_MISSING_PARENT_TABLE)
            parent_columns = self.resolved_parent_columns
            if len(parent_columns) != len(self.columns):
                raise_assertion_error(
                    AssertionErrorCode.FOREIGN_KEY_ARITY_MISMATCH,
                    child_count=len(self.columns),
                    parent_count=len(parent_columns),
                )
        elif self.rule_type == StandardRuleType.ACCEPTED_VALUES:
            if not self.columns:
                raise_assertion_error(
                    AssertionErrorCode.MISSING_COLUMNS, rule_type=self.rule_type.value
                )
            if not self.allowed_values:
                raise_assertion_error(AssertionErrorCode.ACCEPTED_VALUES_EMPTY)
        elif self.rule_type == StandardRuleType.CROSS_LAYER_PARITY:
            self._validate_parity_semantics()
        return self

    def _validate_parity_semantics(self) -> None:
        """Validates the cross_layer_parity-specific configuration."""
        if not self.columns:
            raise_assertion_error(AssertionErrorCode.PARITY_MISSING_COLUMN)
        if not self.parent_table:
            raise_assertion_error(AssertionErrorCode.PARITY_MISSING_PARENT_TABLE)
        parent_columns = self.resolved_parent_columns
        if len(parent_columns) != len(self.columns):
            raise_assertion_error(
                AssertionErrorCode.PARITY_ARITY_MISMATCH,
                child_count=len(self.columns),
                parent_count=len(parent_columns),
            )
        if not self.metrics:
            raise_assertion_error(AssertionErrorCode.PARITY_MISSING_METRICS)
        seen_metrics: set[str] = set()
        for metric in self.metrics:
            if metric.resolved_name in seen_metrics:
                raise_assertion_error(
                    AssertionErrorCode.PARITY_DUPLICATE_METRIC, name=metric.resolved_name
                )
            seen_metrics.add(metric.resolved_name)
        if self.tolerance is not None and self.tolerance < 0:
            raise_assertion_error(
                AssertionErrorCode.PARITY_NEGATIVE_TOLERANCE, value=self.tolerance
            )
        if self.prune_partition:
            raise_assertion_error(AssertionErrorCode.PARITY_PRUNE_NOT_SUPPORTED)
        if self.blocking:
            raise_assertion_error(AssertionErrorCode.PARITY_BLOCKING_NOT_SUPPORTED)


class CustomRuleConfig(StrictAssertionSchemaModel):
    """Configuration for a custom SQL assertion rule."""

    name: str
    enabled: bool = True
    blocking: bool = False
    severity: str | None = None
    tags: list[str] = pydantic.Field(default_factory=list)
    sql_expression: str | None = None
    template_file: str | None = None
    params: dict[str, Any] = pydantic.Field(default_factory=dict)

    @pydantic.field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        return validate_identifier(value, "custom assertion rule name")

    @property
    def resolved_name(self) -> str:
        """Returns the stable suffix used to build the Dataform assertion action name."""
        return self.name

    @pydantic.model_validator(mode="after")
    def validate_query_source(self) -> CustomRuleConfig:
        if not self.sql_expression and not self.template_file:
            raise_assertion_error(AssertionErrorCode.CUSTOM_RULE_MISSING_SOURCE, name=self.name)
        if self.sql_expression and self.template_file:
            raise_assertion_error(AssertionErrorCode.CUSTOM_RULE_CONFLICTING_SOURCE, name=self.name)
        return self


class TableAssertionsConfig(StrictAssertionSchemaModel):
    """Container for table-level data quality assertions."""

    enabled: bool = True
    lookback_days: int | None = None
    standard_rules: list[StandardRuleConfig] = pydantic.Field(default_factory=list)
    custom_rules: list[CustomRuleConfig] = pydantic.Field(default_factory=list)

    @pydantic.field_validator("lookback_days", mode="before")
    @classmethod
    def validate_lookback(cls, value: Any) -> Any:
        return validate_lookback_days(value)

    @pydantic.model_validator(mode="after")
    def validate_unique_rule_names(self) -> TableAssertionsConfig:
        """Rejects rules that would collapse onto the same Dataform action name."""
        seen: set[str] = set()
        all_rules: list[StandardRuleConfig | CustomRuleConfig] = [
            *self.standard_rules,
            *self.custom_rules,
        ]
        for rule in all_rules:
            name = rule.resolved_name
            if name in seen:
                raise_assertion_error(AssertionErrorCode.DUPLICATE_RULE_NAME, name=name)
            seen.add(name)
        return self


__all__ = (
    "MAX_ASSERTION_NAME_LENGTH",
    "AllowedValue",
    "BaseSchemaModel",
    "CustomRuleConfig",
    "NonEmptyString",
    "ParityMetricConfig",
    "StandardRuleConfig",
    "StrictAssertionSchemaModel",
    "StrictFiniteFloat",
    "TableAssertionsConfig",
    "_validate_parity_filter",
    "validate_column_path",
    "validate_identifier",
    "validate_lookback_days",
    "validate_qualified_name",
)

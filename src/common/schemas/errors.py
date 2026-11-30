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

"""Error codes and message templates for schema validation."""

import enum
import typing
from typing import Any

from pydantic_core import PydanticCustomError


class AssertionErrorCode(enum.StrEnum):
    """Machine-readable error codes for assertion and schema validation errors."""

    INVALID_IDENTIFIER = "invalid_identifier"
    INVALID_QUALIFIED_NAME = "invalid_qualified_name"
    MISSING_COLUMNS = "missing_columns"
    RANGE_REQUIRES_SINGLE_COLUMN = "range_requires_single_column"
    RANGE_REQUIRES_BOUND = "range_requires_bound"
    RANGE_MIN_GREATER_THAN_MAX = "range_min_greater_than_max"
    FOREIGN_KEY_MISSING_COLUMN = "foreign_key_missing_column"
    FOREIGN_KEY_MISSING_PARENT_TABLE = "foreign_key_missing_parent_table"
    FOREIGN_KEY_ARITY_MISMATCH = "foreign_key_arity_mismatch"
    ACCEPTED_VALUES_EMPTY = "accepted_values_empty"
    CUSTOM_RULE_MISSING_SOURCE = "custom_rule_missing_source"
    CUSTOM_RULE_CONFLICTING_SOURCE = "custom_rule_conflicting_source"
    INVALID_LOOKBACK_DAYS = "invalid_lookback_days"
    DUPLICATE_RULE_NAME = "duplicate_rule_name"
    ASSERTION_NAME_TOO_LONG = "assertion_name_too_long"
    PARITY_MISSING_COLUMN = "parity_missing_column"
    PARITY_MISSING_PARENT_TABLE = "parity_missing_parent_table"
    PARITY_ARITY_MISMATCH = "parity_arity_mismatch"
    PARITY_MISSING_METRICS = "parity_missing_metrics"
    PARITY_DUPLICATE_METRIC = "parity_duplicate_metric"
    PARITY_CURRENCY_SOURCE = "parity_currency_source"
    PARITY_CURRENCY_WITHOUT_SHIFT = "parity_currency_without_shift"
    PARITY_NEGATIVE_TOLERANCE = "parity_negative_tolerance"
    PARITY_PRUNE_NOT_SUPPORTED = "parity_prune_not_supported"
    PARITY_BLOCKING_NOT_SUPPORTED = "parity_blocking_not_supported"
    PARITY_EMPTY_FILTER_VALUES = "parity_empty_filter_values"


ASSERTION_ERROR_TEMPLATES: dict[AssertionErrorCode, str] = {
    AssertionErrorCode.INVALID_IDENTIFIER: (
        "Invalid {context}: {value}. Must be alphanumeric and underscores only."
    ),
    AssertionErrorCode.INVALID_QUALIFIED_NAME: (
        "Invalid {context}: {value}. Must be one to three dot-separated segments of "
        "alphanumerics and underscores, matching Dataform's ref('name'), "
        "ref('schema', 'name') or ref('database', 'schema', 'name')."
    ),
    AssertionErrorCode.MISSING_COLUMNS: (
        "Standard rule '{rule_type}' requires 'columns' to be specified."
    ),
    AssertionErrorCode.RANGE_REQUIRES_SINGLE_COLUMN: (
        "Standard rule 'range' requires exactly one column in 'columns'. Bounds apply to a "
        "single column, so declare one rule per column."
    ),
    AssertionErrorCode.RANGE_REQUIRES_BOUND: (
        "Standard rule 'range' requires at least one of 'min_value' or 'max_value'."
    ),
    AssertionErrorCode.RANGE_MIN_GREATER_THAN_MAX: (
        "Standard rule 'range' has min_value ({min_value}) greater than max_value ({max_value})."
    ),
    AssertionErrorCode.FOREIGN_KEY_MISSING_COLUMN: (
        "Standard rule 'foreign_key' requires child columns specified via 'columns'."
    ),
    AssertionErrorCode.FOREIGN_KEY_MISSING_PARENT_TABLE: (
        "Standard rule 'foreign_key' requires 'parent_table' to be specified."
    ),
    AssertionErrorCode.FOREIGN_KEY_ARITY_MISMATCH: (
        "Standard rule 'foreign_key' declares {child_count} child column(s) but "
        "{parent_count} parent column(s). Columns are matched positionally, so the two "
        "lists must be the same length. Omit 'parent_columns' entirely when the parent "
        "names its columns identically."
    ),
    AssertionErrorCode.ACCEPTED_VALUES_EMPTY: (
        "Standard rule 'accepted_values' requires a non-empty 'allowed_values' list."
    ),
    AssertionErrorCode.CUSTOM_RULE_MISSING_SOURCE: (
        "Custom rule '{name}' must specify either 'sql_expression' or 'template_file'."
    ),
    AssertionErrorCode.CUSTOM_RULE_CONFLICTING_SOURCE: (
        "Custom rule '{name}' cannot specify both 'sql_expression' and 'template_file'."
    ),
    AssertionErrorCode.INVALID_LOOKBACK_DAYS: (
        "'lookback_days' must be an integer greater than or equal to 1, got {value}."
    ),
    AssertionErrorCode.DUPLICATE_RULE_NAME: (
        "Two assertion rules resolve to the same name '{name}'. "
        "Set an explicit 'name' on one of them to disambiguate."
    ),
    AssertionErrorCode.ASSERTION_NAME_TOO_LONG: (
        "Assertion action name '{name}' is {length} characters, exceeding the BigQuery "
        "limit of {limit}. Set a shorter explicit 'name' on the rule."
    ),
    AssertionErrorCode.PARITY_MISSING_COLUMN: (
        "Standard rule 'cross_layer_parity' requires the child join columns specified via "
        "'columns'."
    ),
    AssertionErrorCode.PARITY_MISSING_PARENT_TABLE: (
        "Standard rule 'cross_layer_parity' requires 'parent_table' to be specified."
    ),
    AssertionErrorCode.PARITY_ARITY_MISMATCH: (
        "Standard rule 'cross_layer_parity' declares {child_count} child join column(s) but "
        "{parent_count} parent join column(s). Columns are matched positionally, so the two "
        "lists must be the same length. Omit 'parent_columns' entirely when the parent "
        "names its columns identically."
    ),
    AssertionErrorCode.PARITY_MISSING_METRICS: (
        "Standard rule 'cross_layer_parity' requires a non-empty 'metrics' list."
    ),
    AssertionErrorCode.PARITY_DUPLICATE_METRIC: (
        "Standard rule 'cross_layer_parity' declares metric name '{name}' more than once. "
        "Set an explicit 'name' on one of the metrics to disambiguate."
    ),
    AssertionErrorCode.PARITY_CURRENCY_SOURCE: (
        "Parity metric '{name}' uses a currency-scaling conversion and must specify "
        "exactly one of 'parent_currency_column' (shift the parent value, preferred) or "
        "'currency_column' (un-shift the child value)."
    ),
    AssertionErrorCode.PARITY_CURRENCY_WITHOUT_SHIFT: (
        "Parity metric '{name}' specifies a currency column but its conversion is "
        "'{conversion}'. Currency columns are only used by currency-scaling conversions."
    ),
    AssertionErrorCode.PARITY_NEGATIVE_TOLERANCE: (
        "Standard rule 'cross_layer_parity' requires 'tolerance' to be greater than or equal "
        "to 0, got {value}."
    ),
    AssertionErrorCode.PARITY_PRUNE_NOT_SUPPORTED: (
        "Standard rule 'cross_layer_parity' does not support 'prune_partition'. Pruning only "
        "one side would report every parent row outside the window as missing in the child."
    ),
    AssertionErrorCode.PARITY_BLOCKING_NOT_SUPPORTED: (
        "Standard rule 'cross_layer_parity' does not support 'blocking: true'. The rule scans "
        "both tables in full, which is too expensive to run inside a gating transaction."
    ),
    AssertionErrorCode.PARITY_EMPTY_FILTER_VALUES: (
        "Standard rule 'cross_layer_parity' filter on column '{column}' requires a non-empty "
        "list of values."
    ),
}


def raise_assertion_error(code: AssertionErrorCode, **context: Any) -> typing.NoReturn:
    """Raises a PydanticCustomError using the canonical template for the error code."""
    raise PydanticCustomError(code.value, ASSERTION_ERROR_TEMPLATES[code], context)

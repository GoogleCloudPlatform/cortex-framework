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

"""Source-agnostic configuration schema models for table_settings.yaml."""

from __future__ import annotations

import abc
import dataclasses
import datetime
import difflib
import logging
import re
import zoneinfo
from collections.abc import Iterator, Mapping, Sequence
from collections.abc import Set as AbstractSet
from types import MappingProxyType
from typing import Annotated, Any, ClassVar, Final, Protocol, Self

import pydantic
from pydantic import alias_generators
from pydantic_core import PydanticCustomError

from common.utils.deprecation import warn_deprecated
from common.utils.labels import validate_label_key

from .assertion_schema import (
    MAX_ASSERTION_NAME_LENGTH,
    AllowedValue,
    BaseSchemaModel,
    CustomRuleConfig,
    NonEmptyString,
    ParityMetricConfig,
    StandardRuleConfig,
    StrictAssertionSchemaModel,
    StrictFiniteFloat,
    TableAssertionsConfig,
    _validate_parity_filter,
    validate_column_path,
    validate_identifier,
    validate_lookback_days,
    validate_qualified_name,
)
from .enums import (
    MaterializationType,
    PartitionDataType,
    PartitionType,
    StandardRuleType,
)
from .security_schema import TableSecurityConfig

logger = logging.getLogger(__name__)

_LABEL_VALUE_PATTERN = re.compile(r"^[a-z0-9_-]{0,63}$")
_LEGACY_PARTITION_DATA_TYPES: Final[frozenset[str]] = frozenset(m.value for m in PartitionDataType)
# Time grains BigQuery accepts in a partition expression.
PARTITION_TIME_GRAINS: Final[tuple[str, ...]] = ("HOUR", "DAY", "MONTH", "YEAR")
# Number of columns BigQuery accepts in CLUSTER BY.
MAX_CLUSTER_COLUMNS: Final[int] = 4

# Maximum lookback window (10 years = 365.25 * 10 * 24 * 60 minutes), shared with JS includes.
MAX_LOOKBACK_MINUTES: Final[int] = 5_259_600
MAX_PARTITION_PRUNING_LOOKBACK_DAYS: Final[int] = 36_500
MAX_PARTITION_PRUNING_LOOKBACK_HOURS: Final[int] = 876_000
_MIN_INT64: Final[int] = -(2**63)
_MAX_INT64: Final[int] = 2**63 - 1
_IANA_TIMEZONE_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z0-9_/+.-]+$")
_ISO_DATE_RE: Final[re.Pattern[str]] = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_ISO_DATETIME_RE: Final[re.Pattern[str]] = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2}):(\d{2})(?:\.(\d{1,6}))?)?$"
)
_ISO_TIMESTAMP_RE: Final[re.Pattern[str]] = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2}):(\d{2})"
    r"(?:\.(\d{1,6}))?(Z|z|[+-]\d{2}(?::\d{2})?)$"
)
_AVAILABLE_TIMEZONES: Final[frozenset[str]] = frozenset(zoneinfo.available_timezones())
_DISALLOWED_TIMEZONES: Final[frozenset[str]] = frozenset({"Factory", "localtime", "posixrules"})

LookbackMinutes = Annotated[
    pydantic.StrictInt,
    pydantic.Field(ge=0, le=MAX_LOOKBACK_MINUTES),
]
LookbackMinutesAdapter: Final[pydantic.TypeAdapter[int]] = pydantic.TypeAdapter(LookbackMinutes)


def validate_unique_key_prune_partition_conflict(
    assertions: TableAssertionsConfig | None,
    *,
    table_label: str | None = None,
    setting_name: str = "partitionPruning",
) -> None:
    """Rejects ``prunePartition: true`` on active ``unique_key`` assertions when
    partition pruning is enabled on the same table."""
    if assertions is None or not assertions.enabled:
        return
    pruned_unique_rules = [
        rule.resolved_name
        for rule in assertions.standard_rules
        if rule.enabled and rule.rule_type == StandardRuleType.UNIQUE_KEY and rule.prune_partition
    ]
    if pruned_unique_rules:
        prefix = f"Table '{table_label}': " if table_label else ""
        rules_str = ", ".join(f"'{name}'" for name in pruned_unique_rules)
        raise ValueError(
            f"{prefix}'{setting_name}' cannot be combined with 'prunePartition: true' "
            f"on unique_key assertion(s) ({rules_str}): a pruned unique_key check only scans "
            "recent partitions and cannot detect duplicate primary keys written across "
            "partitions outside the pruned target window. Set 'prunePartition: false' "
            "on unique_key assertions so uniqueness is verified across the full table."
        )


def _validate_iana_timezone(value: Any) -> str:
    """Validates an IANA time zone name (for example ``'UTC'`` or ``'America/New_York'``)."""
    if not isinstance(value, str):
        raise ValueError(f"'timeZone' must be a string, got {type(value).__name__}.")
    tz = value.strip()
    if not tz or not _IANA_TIMEZONE_RE.fullmatch(tz) or tz in _DISALLOWED_TIMEZONES:
        raise ValueError(f"Invalid IANA time zone '{value}'.")
    if _AVAILABLE_TIMEZONES and tz not in _AVAILABLE_TIMEZONES:
        raise ValueError(f"Unknown IANA time zone '{tz}'.")
    try:
        zoneinfo.ZoneInfo(tz)
    except zoneinfo.ZoneInfoNotFoundError as exc:
        raise ValueError(f"Unknown IANA time zone '{tz}'.") from exc
    return tz


def _validate_iso_date_literal(value: Any, *, column: str, prefix: str) -> str:
    """Validates a strict ``YYYY-MM-DD`` calendar date for a ``DATE`` partition floor."""
    if not isinstance(value, str):
        raise ValueError(
            f"{prefix}'partitionPruning.minValue' for DATE partition column '{column}' must be "
            f"an ISO date string ('YYYY-MM-DD'), got {type(value).__name__}."
        )
    if not _ISO_DATE_RE.fullmatch(value):
        raise ValueError(
            f"{prefix}'partitionPruning.minValue' for DATE partition column '{column}' must use "
            f"ISO 'YYYY-MM-DD' format, got {value!r}."
        )
    try:
        datetime.date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(
            f"{prefix}'partitionPruning.minValue' {value!r} is not a valid calendar date for "
            f"DATE partition column '{column}'."
        ) from exc
    return value


def _validate_iso_datetime_literal(value: Any, *, column: str, prefix: str) -> str:
    """Validates a naive ISO date/datetime literal for a ``DATETIME`` partition floor."""
    if not isinstance(value, str):
        raise ValueError(
            f"{prefix}'partitionPruning.minValue' for DATETIME partition column '{column}' must "
            f"be a naive ISO date/datetime string (e.g. '2025-01-01' or '2025-01-01T00:00:00'), "
            f"got {type(value).__name__}."
        )
    match = _ISO_DATETIME_RE.fullmatch(value)
    if not match:
        raise ValueError(
            f"{prefix}'partitionPruning.minValue' for DATETIME partition column '{column}' must "
            "use naive ISO format 'YYYY-MM-DD' or 'YYYY-MM-DD[T ]HH:MM:SS[.ffffff]' (without "
            f"timezone offset), got {value!r}."
        )
    try:
        parsed = datetime.datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(
            f"{prefix}'partitionPruning.minValue' {value!r} is not a valid calendar datetime for "
            f"DATETIME partition column '{column}'."
        ) from exc
    if parsed.tzinfo is not None:
        raise ValueError(
            f"{prefix}'partitionPruning.minValue' for DATETIME partition column '{column}' must "
            f"not include a timezone offset, got {value!r}."
        )
    return value


def _validate_iso_timestamp_literal(value: Any, *, column: str, prefix: str) -> str:
    """Validates a strict ISO-8601/RFC 3339 timestamp with explicit timezone for ``TIMESTAMP``."""
    if not isinstance(value, str):
        raise ValueError(
            f"{prefix}'partitionPruning.minValue' for TIMESTAMP partition column '{column}' must "
            "be an ISO-8601 timestamp string with explicit timezone (e.g. "
            f"'2025-01-01T00:00:00Z'), got {type(value).__name__}."
        )
    match = _ISO_TIMESTAMP_RE.fullmatch(value)
    if not match:
        raise ValueError(
            f"{prefix}'partitionPruning.minValue' for TIMESTAMP partition column '{column}' must "
            "be an ISO-8601/RFC 3339 timestamp with explicit timezone (e.g. "
            f"'2025-01-01T00:00:00Z'), got {value!r}."
        )
    yr, mo, dy, hr, mi, sc, _frac, tz = match.groups()
    try:
        datetime.datetime(int(yr), int(mo), int(dy), int(hr), int(mi), int(sc))
    except ValueError as exc:
        raise ValueError(
            f"{prefix}'partitionPruning.minValue' {value!r} is not a valid calendar timestamp "
            f"for TIMESTAMP partition column '{column}'."
        ) from exc
    if tz not in ("Z", "z"):
        parts = tz[1:].split(":")
        off_hours = int(parts[0])
        off_mins = int(parts[1]) if len(parts) == 2 else 0
        if off_mins > 59 or off_hours * 60 + off_mins > 14 * 60:
            raise ValueError(
                f"{prefix}'partitionPruning.minValue' timezone offset must be within "
                f"-14:00..+14:00 for TIMESTAMP partition column '{column}', got {value!r}."
            )
    return f"{value[:-1]}Z" if tz == "z" else value


class PartitionPruning(StrictAssertionSchemaModel):
    """Declarative target partition pruning policy compiled into a BigQuery ``MERGE ON`` predicate.

    Specify exactly one lower bound:

    - ``lookbackDays``: rolling window (snapped down to ``partitionDetails.timeGrain``) for
      ``DATE``, ``DATETIME``, or ``TIMESTAMP`` partitions.
    - ``lookbackHours``: rolling window (snapped down to ``partitionDetails.timeGrain``) for
      ``DATETIME`` or ``TIMESTAMP`` partitions.
    - ``minValue``: explicit static floor (left unsnapped) for ``INT64``, ``DATE``, ``DATETIME``,
      or ``TIMESTAMP`` partitions.

    Optional ``timeZone`` (IANA name, default ``"UTC"``) applies only to rolling bounds on
    ``DATE`` and ``DATETIME`` partitions.
    """

    lookback_days: (
        Annotated[
            pydantic.StrictInt,
            pydantic.Field(ge=1, le=MAX_PARTITION_PRUNING_LOOKBACK_DAYS),
        ]
        | None
    ) = None
    lookback_hours: (
        Annotated[
            pydantic.StrictInt,
            pydantic.Field(ge=1, le=MAX_PARTITION_PRUNING_LOOKBACK_HOURS),
        ]
        | None
    ) = None
    min_value: pydantic.StrictInt | str | None = None
    time_zone: str | None = None

    @pydantic.field_validator("min_value", mode="before")
    @classmethod
    def _normalize_min_value(cls, value: Any) -> int | str | None:
        if value is None:
            return None
        if isinstance(value, bool):
            raise ValueError("'minValue' cannot be a boolean.")
        if isinstance(value, datetime.datetime):
            iso = value.isoformat()
            if value.tzinfo is not None and iso.endswith("+00:00"):
                return f"{iso[:-6]}Z"
            return iso
        if isinstance(value, datetime.date):
            return value.isoformat()
        if isinstance(value, int):
            if value < _MIN_INT64 or value > _MAX_INT64:
                raise ValueError(
                    f"'minValue' integer {value} is outside BigQuery INT64 bounds "
                    f"[{_MIN_INT64}, {_MAX_INT64}]."
                )
            return value
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                raise ValueError("'minValue' must not be empty.")
            return stripped
        raise ValueError(
            "'minValue' must be an integer or ISO date/timestamp string, "
            f"got {type(value).__name__}."
        )

    @pydantic.field_validator("time_zone", mode="before")
    @classmethod
    def _validate_time_zone(cls, value: Any) -> str | None:
        if value is None:
            return None
        return _validate_iana_timezone(value)

    @pydantic.model_validator(mode="after")
    def _validate_mutually_exclusive_bounds(self) -> Self:
        bounds_set = sum(
            val is not None for val in (self.lookback_days, self.lookback_hours, self.min_value)
        )
        if bounds_set != 1:
            raise ValueError(
                "'partitionPruning' must specify exactly one of 'lookbackDays', "
                "'lookbackHours', or 'minValue'."
            )
        if self.min_value is not None and self.time_zone is not None:
            raise ValueError(
                "'partitionPruning.timeZone' cannot be combined with 'minValue'; it only "
                "applies to rolling 'lookbackDays' or 'lookbackHours' on DATE/DATETIME partitions."
            )
        return self


def validate_partition_pruning_lookback_window(
    pruning: PartitionPruning,
    effective_lookback_minutes: int,
    *,
    table_label: str | None = None,
) -> None:
    """Rejects rolling ``partitionPruning`` windows not exceeding ``effective_lookback_minutes``."""
    if pruning.lookback_days is not None:
        rolling_minutes = pruning.lookback_days * 24 * 60
        bound_desc = f"lookbackDays={pruning.lookback_days} ({rolling_minutes} minutes)"
    elif pruning.lookback_hours is not None:
        rolling_minutes = pruning.lookback_hours * 60
        bound_desc = f"lookbackHours={pruning.lookback_hours} ({rolling_minutes} minutes)"
    else:
        return

    if rolling_minutes <= effective_lookback_minutes:
        prefix = f"Table '{table_label}': " if table_label else ""
        raise ValueError(
            f"{prefix}'partitionPruning' rolling window ({bound_desc}) must strictly exceed "
            f"the effective steady-state 'lookbackMinutes' ({effective_lookback_minutes} "
            "minutes); otherwise incremental runs can re-read rows from outside the pruned "
            "target window and insert duplicate primary keys (or skip deletes). Increase "
            "'partitionPruning' or reduce 'lookbackMinutes'."
        )


def compile_partition_pruning_filter(
    pruning: PartitionPruning,
    partition: PartitionDetails | None,
    *,
    table_label: str | None = None,
) -> str:
    """Compiles a declarative ``PartitionPruning`` config into a BigQuery ``MERGE ON`` predicate.

    Rolling bounds (``lookbackDays`` / ``lookbackHours``) are automatically snapped down to the
    configured ``partitionDetails.timeGrain`` boundary so BigQuery never skips matching rows
    within a partition that is already scanned. Static ``minValue`` bounds are emitted unsnapped.
    """
    prefix = f"Table '{table_label}': " if table_label else ""
    if partition is None:
        raise ValueError(f"{prefix}'partitionPruning' requires 'partitionDetails' on the table.")

    col = partition.column
    col_sql = f"`{col}`"

    if partition.partition_type == PartitionType.INTEGER:
        if pruning.time_zone is not None:
            raise ValueError(
                f"{prefix}'partitionPruning.timeZone' is not supported for INT64 partition "
                f"column '{col}'."
            )
        if pruning.lookback_days is not None or pruning.lookback_hours is not None:
            raise ValueError(
                f"{prefix}'partitionPruning.lookbackDays' and 'lookbackHours' are not supported "
                f"for INT64 partition column '{col}'; use 'minValue' with an integer."
            )
        if isinstance(pruning.min_value, bool) or not isinstance(pruning.min_value, int):
            raise ValueError(
                f"{prefix}'partitionPruning.minValue' for INT64 partition column '{col}' must be "
                f"an integer, got {type(pruning.min_value).__name__}."
            )
        return f"{col_sql} >= {pruning.min_value}"

    if partition.data_type is None:
        raise ValueError(
            f"{prefix}'partitionPruning' requires explicit 'partitionDetails.dataType' "
            "('DATE', 'DATETIME', or 'TIMESTAMP') when 'partitionType' is 'time'."
        )

    col_type = partition.data_type.value
    grain = (partition.time_grain or "DAY").upper()

    if col_type == PartitionDataType.DATE.value:
        if grain not in ("DAY", "MONTH", "YEAR"):
            raise ValueError(
                f"{prefix}Partition column '{col}' (DATE) does not support 'timeGrain' "
                f"'{partition.time_grain}'; supported time grains for DATE are DAY, MONTH, YEAR."
            )
        if pruning.lookback_hours is not None:
            raise ValueError(
                f"{prefix}'partitionPruning.lookbackHours' is not supported for DATE partition "
                f"column '{col}'; use 'lookbackDays' or 'minValue'."
            )
        if pruning.lookback_days is not None:
            tz = pruning.time_zone or "UTC"
            base = f"DATE_SUB(CURRENT_DATE('{tz}'), INTERVAL {pruning.lookback_days} DAY)"
            if grain == "DAY":
                return f"{col_sql} >= {base}"
            return f"{col_sql} >= DATE_TRUNC({base}, {grain})"
        lit = _validate_iso_date_literal(pruning.min_value, column=col, prefix=prefix)
        return f"{col_sql} >= DATE '{lit}'"

    if col_type == PartitionDataType.DATETIME.value:
        if pruning.lookback_days is not None:
            tz = pruning.time_zone or "UTC"
            base = f"DATETIME_SUB(CURRENT_DATETIME('{tz}'), INTERVAL {pruning.lookback_days} DAY)"
            return f"{col_sql} >= DATETIME_TRUNC({base}, {grain})"
        if pruning.lookback_hours is not None:
            tz = pruning.time_zone or "UTC"
            base = f"DATETIME_SUB(CURRENT_DATETIME('{tz}'), INTERVAL {pruning.lookback_hours} HOUR)"
            return f"{col_sql} >= DATETIME_TRUNC({base}, {grain})"
        lit = _validate_iso_datetime_literal(pruning.min_value, column=col, prefix=prefix)
        return f"{col_sql} >= DATETIME '{lit}'"

    if col_type == PartitionDataType.TIMESTAMP.value:
        if pruning.time_zone is not None:
            raise ValueError(
                f"{prefix}'partitionPruning.timeZone' is not supported for TIMESTAMP partition "
                f"column '{col}'; TIMESTAMP rolling bounds always evaluate in UTC."
            )
        if pruning.lookback_days is not None:
            hours = pruning.lookback_days * 24
            base = f"TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL {hours} HOUR)"
            return f"{col_sql} >= TIMESTAMP_TRUNC({base}, {grain}, 'UTC')"
        if pruning.lookback_hours is not None:
            base = f"TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL {pruning.lookback_hours} HOUR)"
            return f"{col_sql} >= TIMESTAMP_TRUNC({base}, {grain}, 'UTC')"
        lit = _validate_iso_timestamp_literal(pruning.min_value, column=col, prefix=prefix)
        return f"{col_sql} >= TIMESTAMP '{lit}'"

    raise ValueError(f"{prefix}Unsupported partition dataType '{col_type}' for column '{col}'.")


def _reject_misplaced_partition_pruning(data: Any, *, placement_hint: str) -> None:
    """Rejects misplaced 'partitionPruning' / 'partition_pruning' keys."""
    if not isinstance(data, Mapping):
        return
    for key in data:
        if isinstance(key, str) and key.replace("_", "").lower() == "partitionpruning":
            raise PydanticCustomError(
                "foundation_misplaced_partition_pruning",
                "'{bad_key}' cannot be placed here; place it under '{placement_hint}' instead.",
                {"bad_key": key, "placement_hint": placement_hint},
            )


def _reject_misplaced_lookback_minutes(data: Any, *, placement_hint: str) -> None:
    """Rejects misplaced 'lookbackMinutes' / 'lookback_minutes' keys."""
    if not isinstance(data, Mapping):
        return
    for key in data:
        if isinstance(key, str) and key.replace("_", "").lower() == "lookbackminutes":
            raise PydanticCustomError(
                "foundation_misplaced_lookback_minutes",
                "'{bad_key}' cannot be placed here; place it under '{placement_hint}' instead.",
                {"bad_key": key, "placement_hint": placement_hint},
            )


# Exclude shared fields like ``enabled`` (already valid on ProductTableItem) and derive the
# security-specific child keys directly from TableSecurityConfig so the list cannot drift.
_MISPLACED_SECURITY_CHILD_KEYS_LOWER: Final[frozenset[str]] = frozenset(
    name.lower()
    for field_name, field_info in TableSecurityConfig.model_fields.items()
    if field_name != "enabled"
    for name in ((field_name, field_info.alias) if field_info.alias else (field_name,))
)


def _is_security_key_typo(key: str) -> bool:
    """Returns True when a key != 'security' is a case variant or close typo of 'security'."""
    if key == "security":
        return False
    lower = key.lower()
    if lower == "security":
        return True
    # Cutoff 0.76 sits just above 'severity' (0.750, a valid product custom field) and catches
    # 1-2 character typos such as 'secutiy'/'secruty' (0.800) and 'securtiy' (0.875); by trade-off
    # it also rejects product extra keys very close to 'security' (e.g. 'securities', 'securityId').
    return bool(difflib.get_close_matches(lower, ("security",), n=1, cutoff=0.76))


def reject_misplaced_or_typo_security_keys(
    data: Any,
    *,
    allow_security: bool,
    placement_hint: str,
    reject_target_security: bool = False,
) -> Any:
    """Rejects misplaced 'security', child security keys outside 'security', and typos."""
    if not isinstance(data, Mapping):
        return data
    for key in data:
        if not isinstance(key, str):
            continue
        if key == "security" and not allow_security:
            raise PydanticCustomError(
                "foundation_root_security_not_allowed",
                "Security configuration cannot be placed here; place it under "
                "{placement_hint} instead.",
                {"placement_hint": placement_hint},
            )
        if key.lower() in _MISPLACED_SECURITY_CHILD_KEYS_LOWER:
            if allow_security:
                raise PydanticCustomError(
                    "misplaced_security_child_key",
                    "Security key '{bad_key}' must be nested under 'security' in {placement_hint}.",
                    {"bad_key": key, "placement_hint": placement_hint},
                )
            raise PydanticCustomError(
                "misplaced_security_child_key",
                "Security key '{bad_key}' cannot be placed here; nest it under "
                "{placement_hint} instead.",
                {"bad_key": key, "placement_hint": placement_hint},
            )
        if _is_security_key_typo(key):
            if allow_security:
                raise PydanticCustomError(
                    "typo_security_key",
                    "Unknown key '{bad_key}' looks like a misspelled 'security' key; "
                    "use exact lowercase 'security' under {placement_hint}.",
                    {"bad_key": key, "placement_hint": placement_hint},
                )
            raise PydanticCustomError(
                "foundation_misplaced_or_typo_security_key",
                "Unknown key '{bad_key}' looks like a misspelled or misplaced 'security' key; "
                "place 'security' under {placement_hint} instead.",
                {"bad_key": key, "placement_hint": placement_hint},
            )
    if reject_target_security:
        for key, val in data.items():
            if isinstance(key, str) and key.lower() == "target" and isinstance(val, Mapping):
                for sub_key in val:
                    if isinstance(sub_key, str) and (
                        sub_key == "security"
                        or sub_key.lower() in _MISPLACED_SECURITY_CHILD_KEYS_LOWER
                        or _is_security_key_typo(sub_key)
                    ):
                        raise PydanticCustomError(
                            "product_misplaced_target_security",
                            "Product table item does not use a nested 'target' block; "
                            "place 'security' directly at the table item root instead.",
                            {},
                        )
    return data


class CortexBaseModel(pydantic.BaseModel):
    model_config = pydantic.ConfigDict(
        extra="forbid",
        alias_generator=alias_generators.to_camel,
        # populate_by_name set to false so that Pydantic catches snake_case or unknown keys
        # as extra_forbidden errors during external dictionary validation.
        populate_by_name=False,
    )


class BigQueryLabel(StrictAssertionSchemaModel):
    key: str
    value: str

    @pydantic.field_validator("key")
    @classmethod
    def validate_key(cls, value: str) -> str:
        return validate_label_key(value)

    @pydantic.field_validator("value")
    @classmethod
    def validate_value(cls, value: str) -> str:
        if not _LABEL_VALUE_PATTERN.match(value):
            raise ValueError(
                f"Invalid label value '{value}': must be 0 to 63 characters and contain only "
                "lowercase letters, digits, underscores, or hyphens."
            )
        return value


def _partition_details_error(message_template: str, **context: Any) -> PydanticCustomError:
    """Builds the validation error for partition settings no column could satisfy."""
    return PydanticCustomError("invalid_partition_details", message_template, context)


class PartitionDetails(StrictAssertionSchemaModel):
    column: str
    partition_type: PartitionType
    data_type: PartitionDataType | None = None
    time_grain: str | None = None
    range_start: int | None = None
    range_end: int | None = None
    range_interval: int | None = None

    @pydantic.model_validator(mode="before")
    @classmethod
    def _migrate_legacy_data_type_in_partition_type(cls, data: Any) -> Any:
        """Normalizes legacy 'partitionType: DATE|DATETIME|TIMESTAMP' to 'time' + 'dataType'."""
        if not isinstance(data, Mapping):
            return data
        raw_pt = (
            data.get("partitionType") if "partitionType" in data else data.get("partition_type")
        )
        if isinstance(raw_pt, str) and raw_pt in _LEGACY_PARTITION_DATA_TYPES:
            explicit_dt = (
                data.get("dataType") if data.get("dataType") is not None else data.get("data_type")
            )
            if explicit_dt is not None and str(explicit_dt) != raw_pt:
                raise ValueError(
                    f"Conflicting 'partitionType' '{raw_pt}' and 'dataType' '{explicit_dt}' "
                    "in partitionDetails."
                )
            msg = (
                f"'partitionType' '{raw_pt}' in partitionDetails is deprecated; "
                f"use 'partitionType: \"time\"' with 'dataType: \"{raw_pt}\"'."
            )
            logger.warning(msg)
            warn_deprecated(msg, removal_version="8.0")
            normalized = dict(data)
            normalized.pop("partition_type", None)
            normalized["partitionType"] = PartitionType.TIME.value
            if explicit_dt is None:
                normalized.pop("data_type", None)
                normalized["dataType"] = raw_pt
            return normalized
        return data

    @pydantic.field_validator("column")
    @classmethod
    def validate_column(cls, value: str) -> str:
        return validate_identifier(value, "column name in partition details")

    @pydantic.model_validator(mode="after")
    def _validate_partition_type_settings(self) -> Self:
        """Rejects settings BigQuery accepts for no partition column, whatever its type.

        Whether the settings suit the column's type is checked at build time, when the type
        is known (``common.schemas.partitioning.validate_partition_details``).
        """
        if self.partition_type == PartitionType.INTEGER:
            if self.range_start is None or self.range_end is None or self.range_interval is None:
                raise _partition_details_error(
                    "'partitionType: integer' on column '{column}' needs 'rangeStart', "
                    "'rangeEnd' and 'rangeInterval'.",
                    column=self.column,
                )
            if self.range_start >= self.range_end:
                raise _partition_details_error(
                    "'rangeStart' {range_start} of column '{column}' is not below 'rangeEnd' "
                    "{range_end}.",
                    column=self.column,
                    range_start=self.range_start,
                    range_end=self.range_end,
                )
            if self.range_interval <= 0:
                raise _partition_details_error(
                    "'rangeInterval' {range_interval} of column '{column}' must be greater than 0.",
                    column=self.column,
                    range_interval=self.range_interval,
                )
            if self.time_grain:
                raise _partition_details_error(
                    "'partitionType: integer' on column '{column}' has no 'timeGrain' "
                    "('{time_grain}' is set). Remove 'timeGrain'.",
                    column=self.column,
                    time_grain=self.time_grain,
                )
            if self.data_type is not None:
                raise _partition_details_error(
                    "'partitionType: integer' on column '{column}' has no 'dataType' "
                    "('{data_type}' is set). Remove 'dataType'.",
                    column=self.column,
                    data_type=self.data_type.value,
                )
        else:
            if (
                self.range_start is not None
                or self.range_end is not None
                or self.range_interval is not None
            ):
                raise _partition_details_error(
                    "'partitionType: time' on column '{column}' has no 'rangeStart', "
                    "'rangeEnd' or 'rangeInterval'. Remove them.",
                    column=self.column,
                )
            if self.time_grain and self.time_grain.upper() not in PARTITION_TIME_GRAINS:
                raise _partition_details_error(
                    "'timeGrain' '{time_grain}' of column '{column}' is not supported; use "
                    "one of: {supported}.",
                    column=self.column,
                    time_grain=self.time_grain,
                    supported=", ".join(PARTITION_TIME_GRAINS),
                )
        return self


class ClusterDetails(StrictAssertionSchemaModel):
    columns: list[str]

    @pydantic.field_validator("columns")
    @classmethod
    def validate_columns(cls, value: list[str]) -> list[str]:
        """Rejects a column list BigQuery accepts for no table, whatever the column types.

        Whether a column's type can be clustered by is checked at build time, when the type
        is known (``common.schemas.clustering.validate_cluster_column_type``).
        """
        if len(value) > MAX_CLUSTER_COLUMNS:
            raise ValueError(
                f"'clusterDetails' lists {len(value)} columns; BigQuery clusters a table by at "
                f"most {MAX_CLUSTER_COLUMNS}."
            )
        seen: set[str] = set()
        for column in value:
            validate_identifier(column, "column name in cluster details")
            # BigQuery column names are case-insensitive.
            if column.lower() in seen:
                raise ValueError(f"Column '{column}' is listed more than once in 'clusterDetails'.")
            seen.add(column.lower())
        return value


class BaseFoundationTarget(BaseSchemaModel):
    """Shared target configuration base schema for Data Foundation table mappings."""

    model_config = pydantic.ConfigDict(
        extra="forbid",
        alias_generator=alias_generators.to_camel,
        populate_by_name=True,
    )

    table_name: str | None = None
    big_query_labels: list[BigQueryLabel] = pydantic.Field(default_factory=list)
    dataform_tags: list[str] = pydantic.Field(default_factory=list)
    cluster_details: ClusterDetails | None = None
    partition_details: PartitionDetails | None = None
    partition_pruning: PartitionPruning | None = None
    lookback_minutes: LookbackMinutes | None = None
    assertions: TableAssertionsConfig | None = None
    security: TableSecurityConfig | None = None

    @pydantic.model_validator(mode="before")
    @classmethod
    def reject_typo_security_keys(cls, data: Any) -> Any:
        """Rejects misspelled or wrongly cased 'security' keys on foundation targets."""
        return reject_misplaced_or_typo_security_keys(
            data, allow_security=True, placement_hint="target"
        )

    @pydantic.model_validator(mode="after")
    def _validate_partition_pruning(self) -> Self:
        """Validates target.partitionPruning against partitionDetails, lookback, and assertions."""
        if self.partition_pruning is not None:
            compile_partition_pruning_filter(self.partition_pruning, self.partition_details)
            if self.lookback_minutes is not None:
                validate_partition_pruning_lookback_window(
                    self.partition_pruning,
                    self.lookback_minutes,
                )
            validate_unique_key_prune_partition_conflict(self.assertions)
        return self


class BaseFoundationTableItem[TTarget: BaseFoundationTarget = BaseFoundationTarget](
    BaseSchemaModel
):
    """Shared base item descriptor for Data Foundation table mappings."""

    target: TTarget
    assertions: TableAssertionsConfig | None = None
    deploy_always: bool = False

    @pydantic.model_validator(mode="before")
    @classmethod
    def reject_root_security(cls, data: Any) -> Any:
        """Rejects misplaced security, partitionPruning, or lookbackMinutes keys."""
        reject_misplaced_or_typo_security_keys(
            data, allow_security=False, placement_hint="target.security"
        )
        _reject_misplaced_partition_pruning(data, placement_hint="target.partitionPruning")
        _reject_misplaced_lookback_minutes(data, placement_hint="target.lookbackMinutes")
        if isinstance(data, Mapping) and isinstance(source_data := data.get("source"), Mapping):
            reject_misplaced_or_typo_security_keys(
                source_data, allow_security=False, placement_hint="target.security"
            )
            _reject_misplaced_partition_pruning(
                source_data, placement_hint="target.partitionPruning"
            )
            _reject_misplaced_lookback_minutes(source_data, placement_hint="target.lookbackMinutes")
        return data

    @pydantic.model_validator(mode="after")
    def _sync_assertions(self) -> Self:
        """Synchronizes item-level assertions and target.assertions."""
        if self.assertions and not self.target.assertions:
            self.target.assertions = self.assertions
        elif self.target.assertions and not self.assertions:
            self.assertions = self.target.assertions
        return self

    @pydantic.model_validator(mode="after")
    def _validate_target_incremental_settings(self) -> Self:
        """Validates CDC-only foundation target settings and assertion compatibility."""
        is_cdc = getattr(getattr(self, "source", None), "is_cdc", False) is True
        if self.target.partition_pruning is not None:
            if not is_cdc:
                raise ValueError(
                    "'target.partitionPruning' is only supported for CDC foundation tables "
                    "('source.isCdc: true'); non-CDC tables materialize as full-refresh tables, "
                    "not MERGE."
                )
            validate_unique_key_prune_partition_conflict(self.target.assertions or self.assertions)
        if self.target.lookback_minutes is not None and not is_cdc:
            raise ValueError(
                "'target.lookbackMinutes' is only supported for CDC foundation tables "
                "('source.isCdc: true'); non-CDC tables materialize as full-refresh tables."
            )
        return self


class ProductTableItem(BaseSchemaModel):
    """Item descriptor schema for Data Products."""

    table_name: str | None = None
    materialization_type: MaterializationType = MaterializationType.INCREMENTAL
    dataform_tags: list[str] = pydantic.Field(default_factory=list)
    big_query_labels: list[BigQueryLabel] = pydantic.Field(default_factory=list)
    cluster_details: ClusterDetails | None = None
    partition_details: PartitionDetails | None = None
    partition_pruning: PartitionPruning | None = None
    lookback_minutes: LookbackMinutes | None = None
    assertions: TableAssertionsConfig | None = None
    security: TableSecurityConfig | None = None
    enabled: bool = True
    bigquery: dict[str, Any] | None = None
    filters: dict[str, Any] | None = None

    model_config = pydantic.ConfigDict(
        extra="allow",
        alias_generator=alias_generators.to_camel,
        populate_by_name=True,
    )

    @pydantic.model_validator(mode="before")
    @classmethod
    def reject_typo_or_target_security(cls, data: Any) -> Any:
        """Rejects misspelled 'security' keys or nested 'target.security' on product items."""
        return reject_misplaced_or_typo_security_keys(
            data,
            allow_security=True,
            placement_hint="the table item root",
            reject_target_security=True,
        )

    @pydantic.field_validator("table_name")
    @classmethod
    def validate_table_name(cls, value: str | None) -> str | None:
        if value is not None:
            return validate_identifier(value, "tableName in product table settings")
        return value

    @pydantic.field_validator("dataform_tags")
    @classmethod
    def validate_unique_dataform_tags(cls, value: list[str]) -> list[str]:
        seen: set[str] = set()
        duplicates: list[str] = []
        for tag in value:
            if tag in seen and tag not in duplicates:
                duplicates.append(tag)
            seen.add(tag)
        if duplicates:
            raise PydanticCustomError(
                "duplicate_dataform_tags",
                "Duplicate entries found in dataformTags: {duplicates_str}",
                {"duplicates": duplicates, "duplicates_str": ", ".join(duplicates)},
            )
        return value

    @pydantic.field_validator("big_query_labels")
    @classmethod
    def validate_unique_big_query_label_keys(
        cls, value: list[BigQueryLabel]
    ) -> list[BigQueryLabel]:
        seen: set[str] = set()
        duplicates: list[str] = []
        for label in value:
            if label.key in seen and label.key not in duplicates:
                duplicates.append(label.key)
            seen.add(label.key)
        if duplicates:
            raise PydanticCustomError(
                "duplicate_bigquery_label_keys",
                "Duplicate BigQueryLabel keys found in bigQueryLabels: {duplicates_str}",
                {"duplicates": duplicates, "duplicates_str": ", ".join(duplicates)},
            )
        return value

    @pydantic.model_validator(mode="after")
    def _validate_partition_pruning(self) -> Self:
        """Validates partitionPruning, lookbackMinutes, and legacy updatePartitionFilter."""
        if isinstance(self.bigquery, dict):
            for key in self.bigquery:
                if isinstance(key, str) and key.replace("_", "").lower() == "partitionpruning":
                    raise ValueError(
                        f"'{key}' cannot be placed under 'bigquery'; place 'partitionPruning' "
                        "directly at the table item root instead."
                    )

        is_explicit_non_incremental = (
            "materialization_type" in self.model_fields_set
            and self.materialization_type != MaterializationType.INCREMENTAL
        )
        if self.lookback_minutes is not None and is_explicit_non_incremental:
            raise ValueError(
                "'lookbackMinutes' is only supported for 'incremental' "
                f"materialization, not '{self.materialization_type.value}'."
            )

        legacy_bq_upf = (
            self.bigquery.get("updatePartitionFilter") if isinstance(self.bigquery, dict) else None
        )
        has_legacy_bq_upf = legacy_bq_upf is not None

        if self.partition_pruning is not None and has_legacy_bq_upf:
            raise ValueError(
                "Cannot combine 'partitionPruning' with legacy 'bigquery.updatePartitionFilter'; "
                "use declarative 'partitionPruning' alone."
            )

        if has_legacy_bq_upf:
            msg = (
                "'bigquery.updatePartitionFilter' is deprecated and will be removed in "
                "Cortex 8.0; use declarative 'partitionPruning' instead."
            )
            logger.warning(msg)
            warn_deprecated(msg, removal_version="8.0")
            if not is_explicit_non_incremental and (
                not isinstance(legacy_bq_upf, str) or legacy_bq_upf.strip()
            ):
                validate_unique_key_prune_partition_conflict(
                    self.assertions,
                    setting_name="bigquery.updatePartitionFilter",
                )

        if self.partition_pruning is not None:
            if is_explicit_non_incremental:
                raise ValueError(
                    "'partitionPruning' is only supported for 'incremental' "
                    f"materialization, not '{self.materialization_type.value}'."
                )
            if self.partition_details is not None or "partition_details" in self.model_fields_set:
                compile_partition_pruning_filter(self.partition_pruning, self.partition_details)
            if self.lookback_minutes is not None:
                validate_partition_pruning_lookback_window(
                    self.partition_pruning,
                    self.lookback_minutes,
                )
            validate_unique_key_prune_partition_conflict(self.assertions)

        return self


_PRODUCT_ITEM_KEYS: frozenset[str] = frozenset(
    {
        *(field_name for field_name in ProductTableItem.model_fields),
        *(alias_generators.to_camel(field_name) for field_name in ProductTableItem.model_fields),
    }
)


def _is_section_wrapper_entry(
    key: str,
    val: Any,
    forbidden_keys: frozenset[str] = frozenset({"common"}),
) -> bool:
    """Detects nested version-section wrappers passed to a flat product table settings schema."""
    if key.lower() in forbidden_keys:
        return True
    if isinstance(val, list) and bool(val) and all(isinstance(item, dict) for item in val):
        return True
    if isinstance(val, dict) and bool(val):
        if any(sub_k in _PRODUCT_ITEM_KEYS for sub_k in val):
            return False
        return all(
            isinstance(sub_v, dict) and (not sub_v or bool(set(sub_v.keys()) & _PRODUCT_ITEM_KEYS))
            for sub_v in val.values()
        )
    return False


class FlatProductTableSettings(pydantic.RootModel[dict[str, ProductTableItem]]):
    """Root configuration schema for flat (non-sectioned) data products."""

    _product_label: ClassVar[str] = "Flat"
    _forbidden_section_keys: ClassVar[frozenset[str]] = frozenset({"common"})

    @pydantic.model_validator(mode="before")
    @classmethod
    def reject_section_wrappers(cls, data: Any) -> Any:
        """Rejects version-section wrappers before flat table entries are validated."""
        if isinstance(data, dict):
            section_keys = sorted(
                key
                for key, val in data.items()
                if isinstance(key, str)
                and _is_section_wrapper_entry(key, val, cls._forbidden_section_keys)
            )
            if section_keys:
                raise PydanticCustomError(
                    "section_keys_not_allowed",
                    "{product_label} product table settings are flat (table name -> settings); "
                    "remove version section keys: {section_keys_str}",
                    {
                        "product_label": cls._product_label,
                        "section_keys": section_keys,
                        "section_keys_str": ", ".join(section_keys),
                    },
                )
        return data

    @pydantic.model_validator(mode="after")
    def validate_no_duplicate_resolved_table_names(self) -> FlatProductTableSettings:
        """Rejects distinct enabled entries that resolve to the same published table name."""
        seen: dict[str, str] = {}
        duplicates: set[str] = set()
        for key, item in self.root.items():
            if not item.enabled:
                continue
            resolved = item.table_name or key
            if resolved in seen and seen[resolved] != key:
                duplicates.add(resolved)
            else:
                seen[resolved] = key
        if duplicates:
            sorted_dups = sorted(duplicates)
            raise PydanticCustomError(
                "duplicate_resolved_table_name",
                "Multiple enabled entries in {product_label} product table settings resolve to "
                "the same tableName: {duplicates_str}",
                {
                    "product_label": self._product_label,
                    "duplicates": sorted_dups,
                    "duplicates_str": ", ".join(sorted_dups),
                },
            )
        return self

    def get_table_map(self, version: str | None = None) -> dict[str, ProductTableItem]:
        """Returns the flat ``{table_key: ProductTableItem}`` mapping."""
        del version
        return dict(self.root)

    def iter_enabled_table_items(
        self,
        version: str | None = None,
    ) -> Iterator[tuple[str, ProductTableItem]]:
        """Yields (table_name, ProductTableItem) pairs for enabled tables in these settings."""
        del version
        for table_name, item in self.root.items():
            if item.enabled:
                yield item.table_name or table_name, item

    def get_enabled_tables(
        self,
        version: str | None = None,
        *,
        lowercase: bool = True,
        include_source_aliases: bool = True,
    ) -> set[str]:
        """Returns the set of table names enabled in these settings."""
        del version, include_source_aliases
        return {
            table_name.lower() if lowercase else table_name
            for table_name, _ in self.iter_enabled_table_items()
        }


class GenericProductTableSettings(FlatProductTableSettings):
    """Root configuration schema for generic and composite data products."""

    _product_label: ClassVar[str] = "Generic"


class ProductTableSettingsBase(CortexBaseModel, abc.ABC):
    """Abstract base class for custom non-RootModel product table settings schemas."""

    model_config = pydantic.ConfigDict(
        extra="forbid",
        frozen=True,
        populate_by_name=True,
        validate_by_name=True,
        validate_by_alias=True,
        alias_generator=alias_generators.to_camel,
    )

    @abc.abstractmethod
    def get_table_map(self, version: str | None = None) -> Mapping[str, ProductTableItem]:
        """Returns the ``{table_key: ProductTableItem}`` mapping for ``version``."""

    @pydantic.model_validator(mode="after")
    def validate_no_duplicate_resolved_table_names(self) -> Self:
        """Rejects distinct enabled entries that resolve to the same published table name."""
        seen: dict[str, str] = {}
        duplicates: set[str] = set()
        for key, item in self.get_table_map(version=None).items():
            if not item.enabled:
                continue
            resolved = item.table_name or key
            if resolved in seen and seen[resolved] != key:
                duplicates.add(resolved)
            else:
                seen[resolved] = key
        if duplicates:
            sorted_dups = sorted(duplicates)
            raise PydanticCustomError(
                "duplicate_resolved_table_name",
                "Multiple enabled entries in product table settings resolve to "
                "the same tableName: {duplicates_str}",
                {
                    "duplicates": sorted_dups,
                    "duplicates_str": ", ".join(sorted_dups),
                },
            )
        return self

    def iter_enabled_table_items(
        self,
        version: str | None = None,
    ) -> Iterator[tuple[str, ProductTableItem]]:
        """Yields ``(resolved_table_name, ProductTableItem)`` pairs for enabled tables."""
        for table_name, item in self.get_table_map(version=version).items():
            if item.enabled:
                yield item.table_name or table_name, item

    def get_enabled_tables(
        self,
        version: str | None = None,
        *,
        lowercase: bool = True,
        include_source_aliases: bool = True,
    ) -> set[str]:
        """Returns the set of table names enabled in these settings."""
        del include_source_aliases
        return {
            table_name.lower() if lowercase else table_name
            for table_name, _ in self.iter_enabled_table_items(version=version)
        }


class VersionedProductTableSettings(pydantic.RootModel[dict[str, dict[str, ProductTableItem]]]):
    """Root configuration schema for version-sectioned data products ('common' + variant keys)."""

    _allowed_sections: ClassVar[frozenset[str] | None] = None

    @pydantic.model_validator(mode="before")
    @classmethod
    def validate_sections_before(cls, data: Any) -> Any:
        """Validates allowed section names (when restricted) and normalizes empty YAML sections."""
        if not isinstance(data, dict):
            return data
        normalized: dict[Any, Any] = {}
        for raw_key, raw_val in data.items():
            if not isinstance(raw_key, str):
                normalized[raw_key] = raw_val
                continue
            key_lower = raw_key.lower()
            if cls._allowed_sections is not None and key_lower not in cls._allowed_sections:
                allowed_str = ", ".join(sorted(cls._allowed_sections))
                raise PydanticCustomError(
                    "invalid_version_section",
                    "Unsupported section '{section}' in versioned product table settings; "
                    "expected one of: {allowed}",
                    {"section": raw_key, "allowed": allowed_str},
                )
            normalized[key_lower] = {} if raw_val is None else raw_val
        return normalized

    @property
    def common(self) -> dict[str, ProductTableItem]:
        """Returns the shared 'common' section mapping."""
        return self.root.get("common", {})

    def get_section(self, section: str) -> dict[str, ProductTableItem]:
        """Returns the table item map for a case-insensitive section key."""
        return self.root.get(section.lower(), {})

    def get_table_map(self, version: str | None = None) -> dict[str, ProductTableItem]:
        """Returns merged 'common' + variant-specific table item configurations."""
        merged: dict[str, ProductTableItem] = dict(self.common)
        if version is not None:
            merged.update(self.get_section(str(version)))
        else:
            for sec_key, sec_map in self.root.items():
                if sec_key == "common":
                    continue
                for tbl_key, item in sec_map.items():
                    existing = merged.get(tbl_key)
                    if existing is None or (item.enabled and not existing.enabled):
                        merged[tbl_key] = item
        return merged

    @pydantic.model_validator(mode="after")
    def validate_no_common_version_overlap(self) -> VersionedProductTableSettings:
        """Rejects table entries defined in both 'common' and version-specific sections."""
        common_map = self.common
        if not common_map:
            return self
        common_lower = {k.lower() for k in common_map}
        overlapping_tables: set[str] = set()
        overlapping_sections: list[str] = []
        for section_name, section_map in self.root.items():
            if section_name == "common":
                continue
            section_overlap = {k.lower() for k in section_map if k.lower() in common_lower}
            if section_overlap:
                overlapping_sections.append(section_name)
                overlapping_tables.update(section_overlap)
        if overlapping_tables:
            sorted_tables = sorted(overlapping_tables)
            raise PydanticCustomError(
                "overlapping_common_and_version_tables",
                "Tables cannot be defined in both 'common' and version-specific sections "
                "({sections_str}): {overlapping_tables_str}",
                {
                    "sections": overlapping_sections,
                    "sections_str": ", ".join(overlapping_sections),
                    "overlapping_tables": sorted_tables,
                    "overlapping_tables_str": ", ".join(sorted_tables),
                },
            )
        return self

    @pydantic.model_validator(mode="after")
    def validate_no_duplicate_resolved_table_names(self) -> VersionedProductTableSettings:
        """Rejects distinct enabled entries that resolve to the same published table name."""
        slices: list[tuple[str, dict[str, ProductTableItem]]] = [("common", self.common)]
        for section_name, section_map in self.root.items():
            if section_name != "common":
                slices.append((section_name, {**self.common, **section_map}))

        for section_name, section_map in slices:
            seen: dict[str, str] = {}
            duplicates: set[str] = set()
            for key, item in section_map.items():
                if not item.enabled:
                    continue
                resolved = item.table_name or key
                if resolved in seen and seen[resolved] != key:
                    duplicates.add(resolved)
                else:
                    seen[resolved] = key
            if duplicates:
                sorted_dups = sorted(duplicates)
                raise PydanticCustomError(
                    "duplicate_resolved_table_name",
                    "Multiple enabled entries in section '{section}' resolve to the same "
                    "tableName: {duplicates_str}",
                    {
                        "section": section_name,
                        "duplicates": sorted_dups,
                        "duplicates_str": ", ".join(sorted_dups),
                    },
                )
        return self

    def iter_enabled_table_items(
        self,
        version: str | None = None,
    ) -> Iterator[tuple[str, ProductTableItem]]:
        """Yields (table_name, ProductTableItem) pairs for enabled tables in these settings."""
        for table_name, item in self.get_table_map(version=version).items():
            if item.enabled:
                yield item.table_name or table_name, item

    def get_enabled_tables(
        self,
        version: str | None = None,
        *,
        lowercase: bool = True,
        include_source_aliases: bool = True,
    ) -> set[str]:
        """Returns the set of table names enabled in these settings."""
        del include_source_aliases
        return {
            table_name.lower() if lowercase else table_name
            for table_name, _ in self.iter_enabled_table_items(version=version)
        }


class CatalogTableSettings(BaseSchemaModel):
    """Table whitelist configuration for external catalogs (Lakehouse and Analytics Hub)."""

    tables: list[NonEmptyString] = pydantic.Field(default_factory=list)
    variants: dict[str, list[NonEmptyString]] = pydantic.Field(default_factory=dict)

    model_config = pydantic.ConfigDict(
        extra="forbid",
        alias_generator=alias_generators.to_camel,
        populate_by_name=True,
    )

    @pydantic.field_validator("tables")
    @classmethod
    def validate_non_blank_tables(cls, v: list[str]) -> list[str]:
        """Rejects whitespace-only table names."""
        for name in v:
            if not name.strip():
                raise ValueError("Catalog table names must not be empty or whitespace-only.")
        return v

    @pydantic.field_validator("variants")
    @classmethod
    def validate_and_normalize_variants(cls, v: dict[str, list[str]]) -> dict[str, list[str]]:
        """Normalizes variant keys to lowercase and validates non-blank keys and table lists."""
        normalized: dict[str, list[str]] = {}
        for raw_key, table_list in v.items():
            key_norm = raw_key.strip().lower()
            if not key_norm:
                raise ValueError("Catalog variant key must not be empty or whitespace-only.")
            if key_norm in normalized:
                raise ValueError(f"Duplicate catalog variant key '{key_norm}'.")
            if not table_list:
                raise ValueError(f"Catalog variant '{key_norm}' must declare at least one table.")
            for name in table_list:
                if not name.strip():
                    raise ValueError(
                        f"Catalog table names in variant '{key_norm}' must not be empty or "
                        "whitespace-only."
                    )
            normalized[key_norm] = table_list
        return normalized

    @pydantic.model_validator(mode="after")
    def validate_non_empty_catalog_settings(self) -> CatalogTableSettings:
        """Requires at least one table across 'tables' or 'variants'."""
        if not self.tables and not any(self.variants.values()):
            raise ValueError(
                "Catalog table settings must declare at least one table in 'tables' or 'variants'."
            )
        return self

    def get_enabled_tables(
        self,
        version: str | None = None,
        *,
        lowercase: bool = True,
        include_source_aliases: bool = True,
    ) -> set[str]:
        """Returns enabled catalog table names, optionally filtered by variant version."""
        del include_source_aliases
        selected: list[str] = [*self.tables, *self.variants.get("common", [])]
        if version is not None:
            ver_key = str(version).strip().lower()
            if ver_key != "common":
                selected.extend(self.variants.get(ver_key, []))
        else:
            for sec_key, sec_names in self.variants.items():
                if sec_key != "common":
                    selected.extend(sec_names)
        return {name.lower() if lowercase else name for name in selected}


def extract_enabled_tables(
    model: Any,
    version: str | None = None,
    *,
    lowercase: bool = False,
    include_source_aliases: bool = True,
) -> set[str]:
    """Extracts enabled physical table names from a built-in or custom table settings model."""
    if model is None:
        return set()
    get_fn = getattr(model, "get_enabled_tables", None)
    if callable(get_fn):
        return set(
            get_fn(
                version=version,
                lowercase=lowercase,
                include_source_aliases=include_source_aliases,
            )
        )
    if isinstance(model, pydantic.RootModel) and isinstance(model.root, Mapping):
        return {
            (v.table_name or str(k)).lower() if lowercase else (v.table_name or str(k))
            for k, v in model.root.items()
            if isinstance(v, ProductTableItem) and v.enabled
        }
    return set()


def extract_product_table_map(
    model: Any,
    version: str | None = None,
) -> dict[str, ProductTableItem]:
    """Returns ``{stem: ProductTableItem}`` from a built-in or custom product settings model."""
    if model is None:
        return {}
    get_map = getattr(model, "get_table_map", None)
    if callable(get_map):
        return dict(get_map(version=version))
    if isinstance(model, pydantic.RootModel) and isinstance(model.root, Mapping):
        return {k: v for k, v in model.root.items() if isinstance(v, ProductTableItem)}
    return {}


def iter_enabled_product_table_items(
    model: Any,
    version: str | None = None,
) -> Iterator[tuple[str, ProductTableItem]]:
    """Yields ``(resolved_table_name, ProductTableItem)`` pairs for enabled product tables."""
    if model is None:
        return
    iter_fn = getattr(model, "iter_enabled_table_items", None)
    if callable(iter_fn):
        yield from iter_fn(version=version)
        return
    if isinstance(model, pydantic.RootModel) and isinstance(model.root, Mapping):
        for k, v in model.root.items():
            if isinstance(v, ProductTableItem) and v.enabled:
                yield v.table_name or str(k), v


def extract_foundation_table_items(
    model: Any,
    version: str | None = None,
) -> list[Any]:
    """Returns foundation table items from a built-in or custom foundation settings model."""
    if model is None:
        return []
    get_items = getattr(model, "get_table_items", None)
    if callable(get_items):
        return list(get_items(version=version))
    return []


class _ProductOverrideKeyResolver:
    """Resolves override keys against default product table keys with exact merge parity."""

    def __init__(
        self,
        default_map: Mapping[str, ProductTableItem],
        override_keys_lower: AbstractSet[str],
        known_stems: AbstractSet[str] | None = None,
    ) -> None:
        self._default_map = default_map
        self._override_keys_lower = override_keys_lower
        self._exact_stems = set(known_stems) if known_stems else set()
        self._lower_stems = {s.lower() for s in self._exact_stems}

        self._lower_by_key: dict[str, str | None] = {}
        self._enabled_exact_by_table_name: dict[str, str | None] = {}
        self._enabled_lower_by_table_name: dict[str, str | None] = {}
        self._disabled_exact_by_table_name: dict[str, str | None] = {}
        self._disabled_lower_by_table_name: dict[str, str | None] = {}

        def _put_unique(bucket: dict[str, str | None], lookup_key: str, target_key: str) -> None:
            if lookup_key not in bucket:
                bucket[lookup_key] = target_key
            elif bucket[lookup_key] != target_key:
                bucket[lookup_key] = None

        for def_key, def_item in default_map.items():
            _put_unique(self._lower_by_key, def_key.lower(), def_key)
            if def_item.table_name:
                if def_item.enabled:
                    _put_unique(self._enabled_exact_by_table_name, def_item.table_name, def_key)
                    _put_unique(
                        self._enabled_lower_by_table_name,
                        def_item.table_name.lower(),
                        def_key,
                    )
                else:
                    _put_unique(self._disabled_exact_by_table_name, def_item.table_name, def_key)
                    _put_unique(
                        self._disabled_lower_by_table_name,
                        def_item.table_name.lower(),
                        def_key,
                    )

    def _allowed_alias(self, cand_key: str | None, cur_over_lower: str) -> str | None:
        if cand_key is None:
            return None
        if cand_key.lower() != cur_over_lower and cand_key.lower() in self._override_keys_lower:
            return None
        return cand_key

    def resolve(self, over_key: str) -> str | None:
        """Resolves a single customer override key to a key in ``default_map``, or None."""
        if over_key in self._default_map:
            return over_key
        if over_key in self._exact_stems:
            return None
        over_lower = over_key.lower()
        matched_key = self._allowed_alias(
            self._enabled_exact_by_table_name.get(over_key), over_lower
        )
        if matched_key is None:
            matched_key = self._lower_by_key.get(over_lower)
        if matched_key is None and over_lower not in self._lower_stems:
            matched_key = (
                self._allowed_alias(self._enabled_lower_by_table_name.get(over_lower), over_lower)
                or self._allowed_alias(self._disabled_exact_by_table_name.get(over_key), over_lower)
                or self._allowed_alias(
                    self._disabled_lower_by_table_name.get(over_lower), over_lower
                )
            )
        return matched_key


@dataclasses.dataclass(frozen=True, slots=True)
class ProductMaterializationOverride:
    """Materialization type override detected between default and custom product entries."""

    table_key: str
    default_type: MaterializationType
    override_type: MaterializationType


@dataclasses.dataclass(frozen=True, slots=True)
class ProductTableOverrideSummary:
    """Summary of field-level differences between default and custom product table settings."""

    matched_table_count: int
    default_table_count: int
    identical_field_count: int
    differing_field_count: int
    materialization_overrides: tuple[ProductMaterializationOverride, ...]
    changed_fields_by_table: Mapping[str, tuple[str, ...]]
    looks_like_full_copy: bool


@dataclasses.dataclass(frozen=True, slots=True)
class FoundationTagDrift:
    """Tag/cadence difference between default and custom foundation table items."""

    table_name: str
    default_tags: tuple[str, ...]
    custom_tags: tuple[str, ...]


@dataclasses.dataclass(frozen=True, slots=True)
class FoundationTableOverrideSummary:
    """Summary of dropped assertions, tag drift, and omitted tables for a foundation override."""

    default_table_count: int
    custom_table_count: int
    dropped_assertion_tables: tuple[str, ...]
    changed_tag_tables: tuple[FoundationTagDrift, ...]
    omitted_default_tables: tuple[str, ...]


def is_full_copy_override(
    *,
    matched_table_count: int,
    default_table_count: int,
    identical_field_count: int,
    differing_field_count: int,
) -> bool:
    """Returns True when custom product overrides appear to be a full copy of defaults."""
    if default_table_count >= 2:
        if matched_table_count >= 5 and identical_field_count >= 10 and differing_field_count == 0:
            return True
        if matched_table_count < 2 or matched_table_count * 2 < default_table_count:
            return False
        if identical_field_count >= 4 and identical_field_count >= 2 * differing_field_count:
            return True
        if (
            matched_table_count >= 4
            and identical_field_count >= 4
            and identical_field_count >= differing_field_count
        ):
            return True
        return (
            matched_table_count >= 5
            and matched_table_count * 4 >= default_table_count * 3
            and identical_field_count >= 2
        )
    if default_table_count == 1:
        return (
            matched_table_count == 1
            and identical_field_count >= 2
            and identical_field_count >= 2 * differing_field_count
        )
    return False


def _validate_merged_product_item(table_key: str, item: ProductTableItem) -> None:
    """Validates partition pruning and assertion invariants on a final merged product item."""
    legacy_bq_upf = (
        item.bigquery.get("updatePartitionFilter") if isinstance(item.bigquery, dict) else None
    )
    has_legacy_bq_upf = legacy_bq_upf is not None

    if item.partition_pruning is not None and has_legacy_bq_upf:
        raise ValueError(
            f"Table '{table_key}': cannot combine 'partitionPruning' with legacy "
            "'bigquery.updatePartitionFilter'; use declarative 'partitionPruning' alone."
        )

    if item.partition_pruning is not None:
        compile_partition_pruning_filter(
            item.partition_pruning,
            item.partition_details,
            table_label=table_key,
        )
        if item.lookback_minutes is not None:
            validate_partition_pruning_lookback_window(
                item.partition_pruning,
                item.lookback_minutes,
                table_label=table_key,
            )
        validate_unique_key_prune_partition_conflict(
            item.assertions,
            table_label=table_key,
        )
    elif has_legacy_bq_upf:
        is_explicit_non_inc = (
            "materialization_type" in item.model_fields_set
            and item.materialization_type != MaterializationType.INCREMENTAL
        )
        if not is_explicit_non_inc and (
            not isinstance(legacy_bq_upf, str) or legacy_bq_upf.strip()
        ):
            validate_unique_key_prune_partition_conflict(
                item.assertions,
                table_label=table_key,
                setting_name="bigquery.updatePartitionFilter",
            )


def validate_product_table_map(table_map: Mapping[str, ProductTableItem]) -> None:
    """Validates every effective product table entry against cross-field partition pruning rules."""
    for table_key, item in table_map.items():
        _validate_merged_product_item(table_key, item)


def merge_product_table_maps(
    default_map: Mapping[str, ProductTableItem],
    override_map: Mapping[str, ProductTableItem],
    *,
    known_stems: AbstractSet[str] | None = None,
) -> dict[str, ProductTableItem]:
    """Merges explicit customer ``override_map`` fields onto ``default_map`` entries."""
    if not default_map:
        result = dict(override_map)
        validate_product_table_map(result)
        return result
    if not override_map:
        result = dict(default_map)
        validate_product_table_map(result)
        return result

    merged: dict[str, ProductTableItem] = dict(default_map)
    resolver = _ProductOverrideKeyResolver(
        default_map,
        {k.lower() for k in override_map},
        known_stems=known_stems,
    )

    for over_key, over_item in override_map.items():
        matched_key = resolver.resolve(over_key)
        if matched_key is not None:
            def_item = merged[matched_key]
            defined_fields = type(over_item).model_fields
            explicit_updates: dict[str, Any] = {
                f: getattr(over_item, f) for f in over_item.model_fields_set if f in defined_fields
            }
            if def_item.model_extra or over_item.model_extra:
                explicit_updates.update(def_item.model_extra or {})
                explicit_updates.update(over_item.model_extra or {})

            merged_mt = explicit_updates.get("materialization_type", def_item.materialization_type)
            merged_mt_explicit = (
                "materialization_type" in over_item.model_fields_set
                or "materialization_type" in def_item.model_fields_set
            )
            if merged_mt_explicit and merged_mt != MaterializationType.INCREMENTAL:
                if (
                    "partition_pruning" in over_item.model_fields_set
                    and over_item.partition_pruning is not None
                ):
                    raise ValueError(
                        f"Table '{matched_key}': 'partitionPruning' is only supported for "
                        f"'incremental' materialization, not '{merged_mt.value}'."
                    )
                if def_item.partition_pruning is not None:
                    explicit_updates["partition_pruning"] = None
                if (
                    "lookback_minutes" in over_item.model_fields_set
                    and over_item.lookback_minutes is not None
                ):
                    raise ValueError(
                        f"Table '{matched_key}': 'lookbackMinutes' is only supported for "
                        f"'incremental' materialization, not '{merged_mt.value}'."
                    )
                if def_item.lookback_minutes is not None:
                    explicit_updates["lookback_minutes"] = None

            merged[matched_key] = def_item.model_copy(update=explicit_updates)
        else:
            merged[over_key] = over_item

    validate_product_table_map(merged)
    return merged


def diff_product_table_maps(
    default_map: Mapping[str, ProductTableItem],
    override_map: Mapping[str, ProductTableItem],
    *,
    known_stems: AbstractSet[str] | None = None,
    default_materialization_type: MaterializationType | None = None,
) -> ProductTableOverrideSummary:
    """Computes explicit field-level drift between default and custom product table maps."""
    if not default_map or not override_map:
        return ProductTableOverrideSummary(
            matched_table_count=0,
            default_table_count=len(default_map),
            identical_field_count=0,
            differing_field_count=0,
            materialization_overrides=(),
            changed_fields_by_table=MappingProxyType({}),
            looks_like_full_copy=False,
        )

    resolver = _ProductOverrideKeyResolver(
        default_map,
        {k.lower() for k in override_map},
        known_stems=known_stems,
    )
    defined_fields = ProductTableItem.model_fields
    matched_table_count = 0
    identical_field_count = 0
    differing_field_count = 0
    materialization_overrides: list[ProductMaterializationOverride] = []
    changed_fields_by_table: dict[str, tuple[str, ...]] = {}

    for over_key, over_item in override_map.items():
        matched_key = resolver.resolve(over_key)
        if matched_key is None:
            continue
        def_item = default_map[matched_key]
        matched_table_count += 1
        changed_fields: list[str] = []

        for field_name in sorted(over_item.model_fields_set & defined_fields.keys()):
            if field_name == "materialization_type":
                def_mt = (
                    def_item.materialization_type
                    if (
                        "materialization_type" in def_item.model_fields_set
                        or default_materialization_type is None
                    )
                    else default_materialization_type
                )
                over_mt = over_item.materialization_type
                is_diff = over_mt != def_mt
                if is_diff:
                    materialization_overrides.append(
                        ProductMaterializationOverride(
                            table_key=matched_key,
                            default_type=def_mt,
                            override_type=over_mt,
                        )
                    )
            elif field_name == "dataform_tags":
                is_diff = set(over_item.dataform_tags) != set(def_item.dataform_tags)
            elif field_name == "big_query_labels":
                over_labels = {(lbl.key, lbl.value) for lbl in over_item.big_query_labels}
                def_labels = {(lbl.key, lbl.value) for lbl in def_item.big_query_labels}
                is_diff = over_labels != def_labels
            else:
                is_diff = getattr(over_item, field_name) != getattr(def_item, field_name)

            if is_diff:
                differing_field_count += 1
                changed_fields.append(alias_generators.to_camel(field_name))
            else:
                identical_field_count += 1

        over_extra = over_item.model_extra or {}
        def_extra = def_item.model_extra or {}
        for extra_key in sorted(over_extra):
            if over_extra[extra_key] != def_extra.get(extra_key):
                differing_field_count += 1
                changed_fields.append(extra_key)
            else:
                identical_field_count += 1

        if changed_fields:
            changed_fields_by_table[matched_key] = tuple(changed_fields)

    looks_like_full_copy = is_full_copy_override(
        matched_table_count=matched_table_count,
        default_table_count=len(default_map),
        identical_field_count=identical_field_count,
        differing_field_count=differing_field_count,
    )
    return ProductTableOverrideSummary(
        matched_table_count=matched_table_count,
        default_table_count=len(default_map),
        identical_field_count=identical_field_count,
        differing_field_count=differing_field_count,
        materialization_overrides=tuple(materialization_overrides),
        changed_fields_by_table=MappingProxyType(changed_fields_by_table),
        looks_like_full_copy=looks_like_full_copy,
    )


def _has_active_assertions(assertions: TableAssertionsConfig | None) -> bool:
    """Returns True when assertions are enabled and at least one rule is active."""
    return (
        assertions is not None
        and assertions.enabled
        and (
            any(r.enabled for r in assertions.standard_rules)
            or any(r.enabled for r in assertions.custom_rules)
        )
    )


class _FoundationDiffItemProtocol(Protocol):
    """Structural foundation item contract kept local to avoid AST cycles with protocols.py."""

    @property
    def target(self) -> Any: ...

    @property
    def assertions(self) -> TableAssertionsConfig | None: ...

    @property
    def match_names(self) -> frozenset[str]: ...

    @property
    def resolved_source_table_name(self) -> str: ...

    @property
    def resolved_target_table_name(self) -> str: ...


_FOUNDATION_DIFF_REQUIRED_ATTRS: tuple[str, ...] = (
    "target",
    "assertions",
    "match_names",
    "resolved_source_table_name",
    "resolved_target_table_name",
)


def _supports_foundation_diff(item: Any) -> bool:
    """Returns True when a foundation table item exposes standard diff attributes."""
    return all(hasattr(item, attr) for attr in _FOUNDATION_DIFF_REQUIRED_ATTRS)


def _extract_foundation_tags(item: _FoundationDiffItemProtocol) -> tuple[str, ...]:
    """Returns sorted unique target dataform tags for a foundation table item."""
    raw_tags = getattr(item.target, "dataform_tags", None) if item.target is not None else None
    return tuple(sorted({str(t) for t in (raw_tags or ())}))


def diff_foundation_table_items(
    default_items: Sequence[Any],
    custom_items: Sequence[Any],
) -> FoundationTableOverrideSummary:
    """Compares custom foundation items against defaults for dropped assertions and drift."""
    # Custom Plugin SDK FoundationTableSettingsProtocol models may return arbitrary Pydantic items
    # (for example, root-list builders) that do not expose BaseFoundationTableItem attributes.
    if not all(_supports_foundation_diff(item) for item in default_items) or not all(
        _supports_foundation_diff(item) for item in custom_items
    ):
        logger.debug(
            "Skipping foundation tableSettings diff: items do not expose standard "
            "foundation diff attributes."
        )
        return FoundationTableOverrideSummary(
            default_table_count=len(default_items),
            custom_table_count=len(custom_items),
            dropped_assertion_tables=(),
            changed_tag_tables=(),
            omitted_default_tables=(),
        )
    custom_by_target: dict[str, int | None] = {}
    custom_by_alias: dict[str, int | None] = {}

    def _put_unique_idx(bucket: dict[str, int | None], key: str, idx: int) -> None:
        if not key:
            return
        if key not in bucket:
            bucket[key] = idx
        elif bucket[key] != idx:
            bucket[key] = None

    for idx, c_item in enumerate(custom_items):
        tgt_lower = (c_item.resolved_target_table_name or "").lower()
        _put_unique_idx(custom_by_target, tgt_lower, idx)
        for alias in c_item.match_names:
            _put_unique_idx(custom_by_alias, alias.lower(), idx)

    dropped_assertions: set[str] = set()
    changed_tags_by_name: dict[str, FoundationTagDrift] = {}
    omitted_tables: set[str] = set()

    for def_item in default_items:
        canonical = def_item.resolved_target_table_name or def_item.resolved_source_table_name
        def_tgt_lower = (def_item.resolved_target_table_name or "").lower()
        matched_idx = custom_by_target.get(def_tgt_lower) if def_tgt_lower else None
        if matched_idx is None:
            cand_idxs: set[int] = set()
            ambiguous = False
            for alias in def_item.match_names:
                alias_lower = alias.lower()
                if alias_lower in custom_by_alias:
                    val = custom_by_alias[alias_lower]
                    if val is None:
                        ambiguous = True
                    else:
                        cand_idxs.add(val)
            if not ambiguous and len(cand_idxs) == 1:
                matched_idx = next(iter(cand_idxs))

        if matched_idx is None:
            omitted_tables.add(canonical)
            continue

        custom_item = custom_items[matched_idx]
        def_assertions = (
            def_item.assertions
            if def_item.assertions is not None
            else getattr(def_item.target, "assertions", None)
        )
        cust_assertions = (
            custom_item.assertions
            if custom_item.assertions is not None
            else getattr(custom_item.target, "assertions", None)
        )
        if _has_active_assertions(def_assertions) and cust_assertions is None:
            dropped_assertions.add(canonical)

        def_tags = _extract_foundation_tags(def_item)
        cust_tags = _extract_foundation_tags(custom_item)
        if def_tags and set(def_tags) != set(cust_tags):
            changed_tags_by_name[canonical] = FoundationTagDrift(
                table_name=canonical,
                default_tags=def_tags,
                custom_tags=cust_tags,
            )

    return FoundationTableOverrideSummary(
        default_table_count=len(default_items),
        custom_table_count=len(custom_items),
        dropped_assertion_tables=tuple(sorted(dropped_assertions)),
        changed_tag_tables=tuple(
            changed_tags_by_name[name] for name in sorted(changed_tags_by_name)
        ),
        omitted_default_tables=tuple(sorted(omitted_tables)),
    )


__all__ = (
    "MAX_ASSERTION_NAME_LENGTH",
    "MAX_LOOKBACK_MINUTES",
    "MAX_PARTITION_PRUNING_LOOKBACK_DAYS",
    "MAX_PARTITION_PRUNING_LOOKBACK_HOURS",
    "PARTITION_TIME_GRAINS",
    "AllowedValue",
    "BaseFoundationTarget",
    "BaseSchemaModel",
    "BigQueryLabel",
    "CatalogTableSettings",
    "ClusterDetails",
    "CortexBaseModel",
    "CustomRuleConfig",
    "FlatProductTableSettings",
    "FoundationTableOverrideSummary",
    "FoundationTagDrift",
    "GenericProductTableSettings",
    "LookbackMinutes",
    "LookbackMinutesAdapter",
    "MaterializationType",
    "NonEmptyString",
    "ParityMetricConfig",
    "PartitionDataType",
    "PartitionDetails",
    "PartitionPruning",
    "PartitionType",
    "ProductMaterializationOverride",
    "ProductTableItem",
    "ProductTableOverrideSummary",
    "ProductTableSettingsBase",
    "StandardRuleConfig",
    "StandardRuleType",
    "StrictAssertionSchemaModel",
    "StrictFiniteFloat",
    "TableAssertionsConfig",
    "VersionedProductTableSettings",
    "_PRODUCT_ITEM_KEYS",
    "_validate_parity_filter",
    "compile_partition_pruning_filter",
    "diff_foundation_table_items",
    "diff_product_table_maps",
    "extract_enabled_tables",
    "extract_foundation_table_items",
    "extract_product_table_map",
    "is_full_copy_override",
    "iter_enabled_product_table_items",
    "merge_product_table_maps",
    "validate_column_path",
    "validate_identifier",
    "validate_lookback_days",
    "validate_partition_pruning_lookback_window",
    "validate_product_table_map",
    "validate_qualified_name",
    "validate_unique_key_prune_partition_conflict",
)

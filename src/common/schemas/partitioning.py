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

"""Domain rules for BigQuery table partitioning, shared by foundations, products, and services.

BigQuery partitions a table either by time (``PartitionType.TIME``) or by integer range
(``PartitionType.INTEGER``). A time-partitioned table needs the column's data type
(``DATE``, ``DATETIME`` or ``TIMESTAMP``) to choose the partition expression: a foundation
reads that type from the source table (falling back to ``PartitionDetails.data_type`` when
the source table does not exist yet, and to the type ``sql_helper.getPartitionExpression``
assumes when that is not stated either), whereas a product has no source table and takes it
from ``PartitionDetails.data_type``.

Rules that hold whatever the column's type are enforced by ``PartitionDetails`` itself when
table settings are loaded. This module holds the rules that need the column's type.
"""

from __future__ import annotations

from collections.abc import Mapping

from common.errors import CortexConfigError
from common.schemas.enums import PartitionType
from common.schemas.table_settings_schema import PARTITION_TIME_GRAINS, PartitionDetails

# INFORMATION_SCHEMA reports INT64; the BigQuery API reports the same type as INTEGER.
_INTEGER_COLUMN_TYPES = frozenset({"INT64", "INTEGER"})
# Time grains BigQuery accepts in a partition expression, per column type: a DATE column
# has no hour.
_TIME_GRAINS_BY_COLUMN_TYPE: Mapping[str, tuple[str, ...]] = {
    "DATE": ("DAY", "MONTH", "YEAR"),
    "DATETIME": PARTITION_TIME_GRAINS,
    "TIMESTAMP": PARTITION_TIME_GRAINS,
}


def declared_column_type(details: PartitionDetails) -> str | None:
    """Returns the partition column's type as stated in the settings, or ``None``.

    ``partitionType: integer`` states an ``INT64`` column and ``partitionType: time`` states
    its ``dataType``. ``time`` without ``dataType`` states no type and leaves it to the
    source table.
    """
    if details.partition_type == PartitionType.INTEGER:
        return "INT64"
    return details.data_type.value if details.data_type is not None else None


def effective_product_partition(details: PartitionDetails | None) -> PartitionDetails | None:
    """Returns ``details`` when it partitions a product table, or ``None`` when unpartitioned.

    A product has no source table to read a time column's type from, so it is partitioned
    only when its settings state the column's type (see ``declared_column_type``).
    ``partitionType: time`` without ``dataType`` leaves the table unpartitioned (7.0
    compatibility; deprecated for 8.0).
    """
    if details is None or declared_column_type(details) is None:
        return None
    return details


def validate_partition_details(
    partition: PartitionDetails,
    column_type: str,
    target_name: str,
) -> None:
    """Rejects partition settings BigQuery would not accept for a column of ``column_type``."""
    physical_type = column_type.upper()
    where = f"Partition column '{partition.column}' ({column_type}) of table '{target_name}'"
    fix = (
        f"Change 'partitionDetails' of '{target_name}' in the table settings to match the "
        "column, or remove it."
    )
    declared_type = partition.partition_type.value

    if physical_type in _INTEGER_COLUMN_TYPES:
        if partition.partition_type != PartitionType.INTEGER:
            raise CortexConfigError(
                f"{where} is an integer column, but 'partitionType' is '{declared_type}'.",
                hint=(
                    f"Use partitionType '{PartitionType.INTEGER.value}' with 'rangeStart', "
                    f"'rangeEnd' and 'rangeInterval'. {fix}"
                ),
            )
        return

    time_grains = _TIME_GRAINS_BY_COLUMN_TYPE.get(physical_type)
    if time_grains is None:
        raise CortexConfigError(
            f"{where} has a type BigQuery cannot partition on.",
            hint=f"BigQuery partitions on DATE, DATETIME, TIMESTAMP or INT64 columns. {fix}",
        )
    if partition.partition_type == PartitionType.INTEGER:
        raise CortexConfigError(
            f"{where} is not an integer column, but 'partitionType' is '{declared_type}'.",
            hint=f"Use partitionType '{PartitionType.TIME.value}'. {fix}",
        )
    if (partition.time_grain or "DAY").upper() not in time_grains:
        raise CortexConfigError(
            f"{where} cannot be partitioned by 'timeGrain' '{partition.time_grain}'.",
            hint=f"Supported for {physical_type}: {', '.join(time_grains)}. {fix}",
        )


__all__ = (
    "declared_column_type",
    "effective_product_partition",
    "validate_partition_details",
)

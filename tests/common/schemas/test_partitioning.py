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

"""Unit tests for the partitioning domain rules in common.schemas.partitioning."""

from __future__ import annotations

from typing import Any

import pytest

from common.errors import CortexConfigError
from common.schemas.enums import PartitionDataType, PartitionType
from common.schemas.partitioning import (
    declared_column_type,
    effective_product_partition,
    validate_partition_details,
)
from common.schemas.table_settings_schema import PartitionDetails

_INTEGER_RANGE = {"rangeStart": 0, "rangeEnd": 100, "rangeInterval": 10}


def _details(**settings: Any) -> PartitionDetails:
    return PartitionDetails.model_validate({"column": "c", **settings})


def test_declared_column_type_is_int64_for_integer() -> None:
    assert declared_column_type(_details(partitionType="integer", **_INTEGER_RANGE)) == "INT64"


@pytest.mark.parametrize("data_type", list(PartitionDataType))
def test_declared_column_type_is_the_data_type_for_time(data_type: PartitionDataType) -> None:
    details = _details(partitionType="time", dataType=data_type.value)
    assert declared_column_type(details) == data_type.value


def test_declared_column_type_is_none_for_time_without_data_type() -> None:
    assert declared_column_type(_details(partitionType="time")) is None


def test_effective_product_partition_returns_none_for_none_or_time_without_data_type() -> None:
    assert effective_product_partition(None) is None
    assert (
        effective_product_partition(PartitionDetails(column="c", partition_type=PartitionType.TIME))
        is None
    )


@pytest.mark.parametrize("data_type", list(PartitionDataType))
def test_effective_product_partition_keeps_time_when_data_type_is_set(
    data_type: PartitionDataType,
) -> None:
    details = PartitionDetails(
        column="c",
        partition_type=PartitionType.TIME,
        data_type=data_type,
    )
    assert effective_product_partition(details) is details


def test_effective_product_partition_keeps_integer_partition() -> None:
    details = _details(partitionType="integer", **_INTEGER_RANGE)
    assert effective_product_partition(details) is details


@pytest.mark.parametrize(
    ("settings", "column_type"),
    [
        ({"partitionType": "integer", **_INTEGER_RANGE}, "INT64"),
        ({"partitionType": "integer", **_INTEGER_RANGE}, "INTEGER"),
        ({"partitionType": "time"}, "DATE"),
        ({"partitionType": "time", "timeGrain": "month"}, "DATE"),
        ({"partitionType": "time", "timeGrain": "HOUR"}, "TIMESTAMP"),
        ({"partitionType": "time", "timeGrain": "hour"}, "datetime"),
        # The column's type decides, not a 'dataType' that differs from it.
        ({"partitionType": "time", "dataType": "DATE", "timeGrain": "hour"}, "TIMESTAMP"),
    ],
)
def test_validate_partition_details_accepts_settings_that_suit_the_column(
    settings: dict[str, Any], column_type: str
) -> None:
    validate_partition_details(_details(**settings), column_type, "orders")


@pytest.mark.parametrize(
    ("settings", "column_type", "expected_fragment"),
    [
        ({"partitionType": "time"}, "INT64", "is an integer column, but 'partitionType' is 'time'"),
        (
            {"partitionType": "integer", **_INTEGER_RANGE},
            "DATE",
            "is not an integer column, but 'partitionType' is 'integer'",
        ),
        ({"partitionType": "time"}, "STRING", "has a type BigQuery cannot partition on"),
        (
            {"partitionType": "time", "timeGrain": "hour"},
            "DATE",
            "cannot be partitioned by 'timeGrain' 'hour'",
        ),
    ],
)
def test_validate_partition_details_rejects_settings_the_column_type_does_not_support(
    settings: dict[str, Any],
    column_type: str,
    expected_fragment: str,
) -> None:
    with pytest.raises(CortexConfigError) as exc_info:
        validate_partition_details(_details(**settings), column_type, "orders")
    assert expected_fragment in exc_info.value.message
    assert f"Partition column 'c' ({column_type}) of table 'orders'" in exc_info.value.message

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

"""Unit tests for the clustering rules in common.schemas.clustering."""

from __future__ import annotations

import pytest

from common.errors import CortexConfigError
from common.schemas.clustering import validate_cluster_column_type

# Both lists were checked against BigQuery with dry-run CREATE TABLE ... CLUSTER BY statements.
_CLUSTERABLE_TYPES = [
    "STRING",
    "STRING(10)",
    "INT64",
    "INTEGER",
    "NUMERIC",
    "NUMERIC(10, 2)",
    "BIGNUMERIC",
    "BOOL",
    "BOOLEAN",
    "DATE",
    "DATETIME",
    "TIMESTAMP",
    "GEOGRAPHY",
    "RANGE<DATE>",
]
_UNCLUSTERABLE_TYPES = [
    "FLOAT64",
    "FLOAT",
    "BYTES",
    "BYTES(16)",
    "JSON",
    "TIME",
    "INTERVAL",
    "STRUCT<a INT64>",
    "RECORD",
    "ARRAY<STRING>",
]


@pytest.mark.parametrize("column_type", _CLUSTERABLE_TYPES)
def test_clusterable_column_types_are_accepted(column_type: str) -> None:
    validate_cluster_column_type("c", column_type, "t")


@pytest.mark.parametrize("column_type", _UNCLUSTERABLE_TYPES)
def test_unclusterable_column_types_are_rejected(column_type: str) -> None:
    with pytest.raises(CortexConfigError) as exc_info:
        validate_cluster_column_type("amount", column_type, "orders")

    message = str(exc_info.value)
    assert f"Cluster column 'amount' ({column_type}) of table 'orders'" in message
    assert "Remove the column from 'clusterDetails' of 'orders'" in message


def test_the_type_name_is_matched_without_regard_to_case() -> None:
    with pytest.raises(CortexConfigError):
        validate_cluster_column_type("c", "float64", "t")


def test_a_type_that_is_not_known_to_be_unclusterable_is_left_to_bigquery() -> None:
    validate_cluster_column_type("c", "SOME_FUTURE_TYPE", "t")

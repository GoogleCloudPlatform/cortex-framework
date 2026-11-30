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

"""Unit tests for FoundationBuilder.resolve_cluster_details."""

from __future__ import annotations

import logging
from types import SimpleNamespace
from typing import cast

import pytest

from common.builders.foundation_builder import FoundationBuilder
from common.errors import CortexConfigError
from common.schemas.protocols import FoundationTableItemProtocol
from common.schemas.table_settings_schema import ClusterDetails

_LOGGER = "common.builders.foundation_builder"


def _item(*columns: str, target: str = "orders") -> FoundationTableItemProtocol:
    """A foundation table item with only what ``resolve_cluster_details`` reads."""
    cluster = ClusterDetails(columns=list(columns)) if columns else None
    return cast(
        FoundationTableItemProtocol,
        SimpleNamespace(cluster_details=cluster, resolved_target_table_name=target),
    )


def test_returns_none_without_cluster_details() -> None:
    assert FoundationBuilder.resolve_cluster_details(_item(), {"id": "STRING"}) is None


def test_without_column_types_the_columns_are_not_checked(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING, logger=_LOGGER):
        details = FoundationBuilder.resolve_cluster_details(_item("amount", "no_such_column"))

    assert details == {"columns": ["amount", "no_such_column"]}
    assert caplog.records == []


def test_clusterable_columns_are_returned_without_a_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING, logger=_LOGGER):
        details = FoundationBuilder.resolve_cluster_details(
            _item("customer_id", "order_date"),
            {"customer_id": "STRING", "order_date": "DATE", "amount": "FLOAT64"},
        )

    assert details == {"columns": ["customer_id", "order_date"]}
    assert caplog.records == []


def test_a_column_of_an_unclusterable_type_fails() -> None:
    with pytest.raises(CortexConfigError, match=r"Cluster column 'amount' \(FLOAT64\) of table"):
        FoundationBuilder.resolve_cluster_details(
            _item("customer_id", "amount"), {"customer_id": "STRING", "amount": "FLOAT64"}
        )


def test_columns_are_matched_without_regard_to_case() -> None:
    assert FoundationBuilder.resolve_cluster_details(_item("accountid"), {"AccountId": "STRING"})
    with pytest.raises(CortexConfigError, match="Cluster column 'AMOUNT'"):
        FoundationBuilder.resolve_cluster_details(_item("AMOUNT"), {"amount": "FLOAT64"})


def test_columns_missing_from_the_schema_are_reported_in_one_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING, logger=_LOGGER):
        details = FoundationBuilder.resolve_cluster_details(
            _item("customer_id", "region", "channel"), {"customer_id": "STRING"}
        )

    assert details == {"columns": ["customer_id", "region", "channel"]}
    assert [record.getMessage() for record in caplog.records] == [
        "Cluster column(s) 'region', 'channel' defined for target 'orders', but not found in "
        "schema."
    ]


def test_an_empty_column_list_means_no_clustering(
    caplog: pytest.LogCaptureFixture,
) -> None:
    item = cast(
        FoundationTableItemProtocol,
        SimpleNamespace(
            cluster_details=ClusterDetails(columns=[]), resolved_target_table_name="orders"
        ),
    )

    with caplog.at_level(logging.WARNING, logger=_LOGGER):
        assert FoundationBuilder.resolve_cluster_details(item) is None
        assert FoundationBuilder.resolve_cluster_details(item, {"id": "STRING"}) is None

    assert caplog.records == []


def test_the_given_target_name_is_used_in_messages() -> None:
    with pytest.raises(CortexConfigError, match="of table 'explicit_name'"):
        FoundationBuilder.resolve_cluster_details(
            _item("amount"), {"amount": "FLOAT64"}, "explicit_name"
        )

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

"""Unit tests for DataProductTableResolver in common.services.dataplex.bq_table_extractor."""

from __future__ import annotations

from unittest import mock

import pytest

from common.clients.bq.bigquery import BigQueryManager
from common.clients.bq.model import TableInfo
from common.clients.model.exception import ClientError, FailedOperationError
from common.services.dataplex.bq_table_extractor import DataProductTableResolver
from common.utils import labels


def test_resolve_tables_reraises_client_error_and_does_not_cache_failure() -> None:
    """BigQuery listing errors fail closed instead of returning an empty table list."""
    mock_bq = mock.MagicMock(spec=BigQueryManager)
    fqn = "cortex.erp.products.orders"
    expected_labels = labels.get_module_labels(
        module_id="erp_orders",
        namespaced_type=fqn,
        module_type="orders",
    )
    mock_bq.list_dataset_tables.side_effect = [
        FailedOperationError("Transient BigQuery backend error"),
        [TableInfo(id="orders_table", dataset_id="dp_ds", labels=expected_labels)],
    ]

    resolver = DataProductTableResolver(bigquery_client=mock_bq)

    with pytest.raises(ClientError, match="Transient BigQuery backend error"):
        resolver.resolve_data_product_tables(
            project_id="test-proj",
            dataset_id="dp_ds",
            data_product_type_fqn=fqn,
            module_id="erp_orders",
        )

    # Because the failed lookup was not cached, a subsequent call after recovery succeeds.
    assert resolver.resolve_data_product_tables(
        project_id="test-proj",
        dataset_id="dp_ds",
        data_product_type_fqn=fqn,
        module_id="erp_orders",
    ) == ["orders_table"]
    assert mock_bq.list_dataset_tables.call_count == 2


def test_resolve_tables_strict_namespaced_type_prevents_cross_namespace_collision() -> None:
    """Tables with namespaced_module_type must not fall back to unqualified module_type."""
    alpha_fqn = "alpha_ns.domain.products.accounts"
    beta_fqn = "beta_ns.domain.products.accounts"
    gamma_fqn = "gamma_ns.domain.products.accounts"

    alpha_labels = labels.get_module_labels(
        module_id="alpha_accounts",
        namespaced_type=alpha_fqn,
        module_type="accounts",
    )
    beta_labels = labels.get_module_labels(
        module_id="beta_accounts",
        namespaced_type=beta_fqn,
        module_type="accounts",
    )

    mock_bq = mock.MagicMock(spec=BigQueryManager)
    mock_bq.list_dataset_tables.return_value = [
        TableInfo(id="alpha_accounts_tbl", dataset_id="shared_ds", labels=alpha_labels),
        TableInfo(id="beta_accounts_tbl", dataset_id="shared_ds", labels=beta_labels),
    ]

    resolver = DataProductTableResolver(bigquery_client=mock_bq)

    assert resolver.resolve_data_product_tables(
        project_id="test-proj",
        dataset_id="shared_ds",
        data_product_type_fqn=alpha_fqn,
    ) == ["alpha_accounts_tbl"]
    assert resolver.resolve_data_product_tables(
        project_id="test-proj",
        dataset_id="shared_ds",
        data_product_type_fqn=beta_fqn,
    ) == ["beta_accounts_tbl"]
    assert (
        resolver.resolve_data_product_tables(
            project_id="test-proj",
            dataset_id="shared_ds",
            data_product_type_fqn=gamma_fqn,
        )
        == []
    )
    mock_bq.list_dataset_tables.assert_called_once()


def test_resolve_tables_disambiguates_multiple_instances_by_module_id() -> None:
    """Multiple instances of the same data product type in one dataset isolate via module_id."""
    fqn = "cortex.erp.products.orders"
    emea_labels = labels.get_module_labels(
        module_id="orders_emea",
        namespaced_type=fqn,
        module_type="orders",
    )
    amer_labels = labels.get_module_labels(
        module_id="orders_amer",
        namespaced_type=fqn,
        module_type="orders",
    )

    mock_bq = mock.MagicMock(spec=BigQueryManager)
    mock_bq.list_dataset_tables.return_value = [
        TableInfo(id="orders_emea_fact", dataset_id="shared_ds", labels=emea_labels),
        TableInfo(id="orders_amer_fact", dataset_id="shared_ds", labels=amer_labels),
    ]

    resolver = DataProductTableResolver(bigquery_client=mock_bq)

    assert resolver.resolve_data_product_tables(
        project_id="test-proj",
        dataset_id="shared_ds",
        data_product_type_fqn=fqn,
        module_id="orders_emea",
    ) == ["orders_emea_fact"]
    assert resolver.resolve_data_product_tables(
        project_id="test-proj",
        dataset_id="shared_ds",
        data_product_type_fqn=fqn,
        module_id="orders_amer",
    ) == ["orders_amer_fact"]
    # Omitting module_id preserves backward-compatible matching across instances of that type.
    assert resolver.resolve_data_product_tables(
        project_id="test-proj",
        dataset_id="shared_ds",
        data_product_type_fqn=fqn,
    ) == ["orders_emea_fact", "orders_amer_fact"]


def test_resolve_tables_sanitizes_and_clamps_module_id_for_matching() -> None:
    """Module ID matching applies the same sanitization and 63-char clamping as table labeling."""
    fqn = "cortex.erp.products.orders"
    long_id_a = "Orders.Region.Instance_" + ("x" * 50) + "_a"
    long_id_b = "Orders.Region.Instance_" + ("x" * 50) + "_b"

    labels_a = labels.get_module_labels(
        module_id=long_id_a,
        namespaced_type=fqn,
        module_type="orders",
    )
    labels_b = labels.get_module_labels(
        module_id=long_id_b,
        namespaced_type=fqn,
        module_type="orders",
    )
    assert labels_a[labels.LABEL_MODULE_ID] != labels_b[labels.LABEL_MODULE_ID]

    mock_bq = mock.MagicMock(spec=BigQueryManager)
    mock_bq.list_dataset_tables.return_value = [
        TableInfo(id="orders_a", dataset_id="shared_ds", labels=labels_a),
        TableInfo(id="orders_b", dataset_id="shared_ds", labels=labels_b),
    ]

    resolver = DataProductTableResolver(bigquery_client=mock_bq)

    assert resolver.resolve_data_product_tables(
        project_id="test-proj",
        dataset_id="shared_ds",
        data_product_type_fqn=fqn,
        module_id=long_id_a,
    ) == ["orders_a"]
    assert resolver.resolve_data_product_tables(
        project_id="test-proj",
        dataset_id="shared_ds",
        data_product_type_fqn=fqn,
        module_id=long_id_b,
    ) == ["orders_b"]


def test_resolve_tables_legacy_module_type_fallback_only_when_namespaced_label_absent() -> None:
    """Legacy tables without namespaced_module_type still resolve via module_type."""
    target_fqn = "cortex.erp.products.orders"
    other_ns_labels = labels.get_module_labels(
        module_id="orders_emea",
        namespaced_type="other_ns.erp.products.orders",
        module_type="orders",
    )

    mock_bq = mock.MagicMock(spec=BigQueryManager)
    mock_bq.list_dataset_tables.return_value = [
        TableInfo(
            id="legacy_no_module_id",
            dataset_id="dp_ds",
            labels={labels.LABEL_MODULE_TYPE: "orders"},
        ),
        TableInfo(
            id="legacy_matching_module_id",
            dataset_id="dp_ds",
            labels={
                labels.LABEL_MODULE_TYPE: "orders",
                labels.LABEL_MODULE_ID: "orders_emea",
            },
        ),
        TableInfo(
            id="legacy_other_module_id",
            dataset_id="dp_ds",
            labels={
                labels.LABEL_MODULE_TYPE: "orders",
                labels.LABEL_MODULE_ID: "orders_amer",
            },
        ),
        TableInfo(
            id="modern_other_namespace",
            dataset_id="dp_ds",
            labels=other_ns_labels,
        ),
        TableInfo(
            id="unlabeled_table",
            dataset_id="dp_ds",
            labels={},
        ),
    ]

    resolver = DataProductTableResolver(bigquery_client=mock_bq)

    assert resolver.resolve_data_product_tables(
        project_id="test-proj",
        dataset_id="dp_ds",
        data_product_type_fqn=target_fqn,
        module_id="orders_emea",
    ) == ["legacy_no_module_id", "legacy_matching_module_id"]


def test_resolve_tables_validates_required_arguments() -> None:
    """Empty project_id, dataset_id, or data_product_type_fqn raises ValueError."""
    mock_bq = mock.MagicMock(spec=BigQueryManager)
    resolver = DataProductTableResolver(bigquery_client=mock_bq)

    with pytest.raises(ValueError, match="Project id is required"):
        resolver.resolve_data_product_tables(
            project_id="",
            dataset_id="dp_ds",
            data_product_type_fqn="cortex.erp.products.orders",
        )
    with pytest.raises(ValueError, match="Dataset id is required"):
        resolver.resolve_data_product_tables(
            project_id="test-proj",
            dataset_id="",
            data_product_type_fqn="cortex.erp.products.orders",
        )
    with pytest.raises(ValueError, match="Data product type fqn is required"):
        resolver.resolve_data_product_tables(
            project_id="test-proj",
            dataset_id="dp_ds",
            data_product_type_fqn="",
        )
    mock_bq.list_dataset_tables.assert_not_called()


def test_resolve_tables_requires_module_id_for_modern_tables_and_normalizes_whitespace() -> None:
    """Modern tables without module_id are skipped for named instances; blank id normalizes."""
    fqn = "cortex.erp.products.orders"
    emea_labels = labels.get_module_labels(
        module_id="orders_emea",
        namespaced_type=fqn,
        module_type="orders",
    )
    amer_labels = labels.get_module_labels(
        module_id="orders_amer",
        namespaced_type=fqn,
        module_type="orders",
    )
    modern_no_module_id_labels = labels.get_module_labels(
        namespaced_type=fqn,
        module_type="orders",
    )
    assert labels.LABEL_MODULE_ID not in modern_no_module_id_labels

    mock_bq = mock.MagicMock(spec=BigQueryManager)
    mock_bq.list_dataset_tables.return_value = [
        TableInfo(id="orders_emea_fact", dataset_id="shared_ds", labels=emea_labels),
        TableInfo(id="orders_amer_fact", dataset_id="shared_ds", labels=amer_labels),
        TableInfo(
            id="orders_migrated_no_id",
            dataset_id="shared_ds",
            labels=modern_no_module_id_labels,
        ),
    ]

    resolver = DataProductTableResolver(bigquery_client=mock_bq)

    # Specific instances only match modern tables carrying their own module_id.
    assert resolver.resolve_data_product_tables(
        project_id="test-proj",
        dataset_id="shared_ds",
        data_product_type_fqn=fqn,
        module_id="orders_emea",
    ) == ["orders_emea_fact"]
    assert resolver.resolve_data_product_tables(
        project_id="test-proj",
        dataset_id="shared_ds",
        data_product_type_fqn=fqn,
        module_id="  orders_amer  ",
    ) == ["orders_amer_fact"]

    # Whitespace-only module_id is treated as omitted rather than sanitized to underscores.
    assert resolver.resolve_data_product_tables(
        project_id="test-proj",
        dataset_id="shared_ds",
        data_product_type_fqn=fqn,
        module_id="   ",
    ) == ["orders_emea_fact", "orders_amer_fact", "orders_migrated_no_id"]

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

"""Unit tests verifying product metadata extraction for RLS-intercepted hasOutput operations."""

from __future__ import annotations

import pathlib
from unittest import mock

import pytest

from common.schemas.annotation_schema import FieldAnnotation, TableAnnotation
from common.schemas.manifest_schema import ManifestConfig
from common.schemas.metadata_schema import TableMetadata
from common.schemas.table_settings_schema import ProductTableItem
from common.services.dataform_compiler import (
    DataformActionDescriptor,
    DataformColumnDescriptor,
    DataformCompilationGraph,
    DataformOperationAction,
    DataformTarget,
)
from common.services.metadata_extractors.product_extractor import extract_product_metadata
from common.services.metadata_manager import MetadataManager


def test_extract_product_metadata_preserves_table_properties_for_has_output_rls_operation(
    tmp_path: pathlib.Path,
) -> None:
    op_action = DataformOperationAction(
        target=DataformTarget(database="proj-tgt", schema="ds_rep", name="orders_mart"),
        hasOutput=True,
        queries=[
            "BEGIN\n"
            "  DECLARE target_exists BOOL DEFAULT FALSE;\n"
            "  BEGIN\n"
            "    BEGIN TRANSACTION;\n"
            "    DELETE FROM `proj-tgt.ds_rep.orders_mart` WHERE TRUE;\n"
            "    SET target_exists = TRUE;\n"
            "    INSERT INTO `proj-tgt.ds_rep.orders_mart`\n"
            "    SELECT order_id, region_code FROM `proj-tgt.ds_fnd.orders_base`;\n"
            "    COMMIT TRANSACTION;\n"
            "  EXCEPTION WHEN ERROR THEN\n"
            "    ROLLBACK TRANSACTION;\n"
            "    IF NOT target_exists AND @@error.message LIKE '%Not found: Table%' THEN\n"
            "      CREATE OR REPLACE TABLE `proj-tgt.ds_rep.orders_mart`\n"
            "      PARTITION BY DATE(order_date)\n"
            "      CLUSTER BY `region_code`\n"
            "      AS\n"
            "      SELECT order_id, region_code FROM `proj-tgt.ds_fnd.orders_base`;\n"
            "    ELSE\n"
            "      RAISE USING MESSAGE = @@error.message;\n"
            "    END IF;\n"
            "  END;\n"
            "END;"
        ],
        fileName="definitions/products/mod_orders/orders_mart.js",
        actionDescriptor=DataformActionDescriptor(
            description="Orders Mart",
            columns=[
                DataformColumnDescriptor(path=["order_id"], description="Order ID"),
                DataformColumnDescriptor(path=["region_code"], description="Region Code"),
            ],
        ),
        tags=["reporting"],
    )
    graph = DataformCompilationGraph(operations=[op_action])

    table_item = ProductTableItem.model_validate(
        {
            "materializationType": "table",
            "clusterDetails": {"columns": ["region_code"]},
            "partitionDetails": {
                "column": "order_date",
                "partitionType": "time",
                "dataType": "DATE",
                "timeGrain": "day",
            },
            "bigQueryLabels": [{"key": "env", "value": "dev"}],
        }
    )

    resolved_module = mock.MagicMock()
    resolved_module.module_id = "mod_orders"
    resolved_module.module_path = "cortex.generic.products.orders"
    resolved_module.definitions_dir = "definitions/products/mod_orders"
    resolved_module.effective_table_settings = {"orders_mart": table_item}
    resolved_module.manifest = ManifestConfig.model_validate(
        {
            "category": "consumption_product",
            "builder": "flat_product",
            "displayName": "Orders",
            "description": "Orders product",
        }
    )
    resolved_module.load_table_annotation.return_value = TableAnnotation(
        description="Annotated Orders Mart",
        fields=[
            FieldAnnotation(name="order_id", description="Canonical Order Identifier"),
            FieldAnnotation(name="region_code", description="Sales Region Code"),
        ],
    )

    workspace = mock.MagicMock()
    workspace.all_products = [resolved_module]
    workspace.all_foundations = []
    workspace.global_config.build_environment.build_project_id = None

    manager = MetadataManager(cache_dir=tmp_path / "cache")
    counts = extract_product_metadata(
        target_info={
            "module_id": "mod_orders",
            "module_path": "cortex.generic.products.orders",
            "target_project_id": "proj-tgt",
            "target_dataset_id": "ds_rep",
            "resolved_module": resolved_module,
        },
        graph=graph,
        manager=manager,
        workspace=workspace,
        skip_upstream_extraction=True,
    )

    assert counts == {"products": 1}
    meta = manager.get_table_metadata("mod_orders", "orders_mart", category="products")
    assert meta is not None
    assert meta.table_properties.table_type == "TABLE"
    assert meta.table_properties.cluster_columns == ["region_code"]
    assert meta.table_properties.partition_column == "order_date"
    assert meta.labels["env"] == "dev"
    assert meta.labels["module_id"] == "mod_orders"
    assert meta.labels["module_category"] == "consumption_product"
    assert [c.name for c in meta.columns] == ["order_id", "region_code"]
    assert meta.columns[0].description == "Canonical Order Identifier"
    assert "SELECT" in (meta.compiled_query or "")
    assert "BEGIN TRANSACTION" not in (meta.compiled_query or "")


def _extract_accounts_operation_metadata(
    tmp_path: pathlib.Path,
    target_project_id: str,
    queries: list[str],
) -> TableMetadata:
    """Runs extract_product_metadata on an incremental `accounts` operation with custom SQL."""
    op_action = DataformOperationAction(
        target=DataformTarget(database=target_project_id, schema="ds_rep", name="accounts"),
        hasOutput=True,
        queries=queries,
        fileName="definitions/products/mod_accounts/accounts.js",
        actionDescriptor=DataformActionDescriptor(
            description="Accounts",
            columns=[
                DataformColumnDescriptor(path=["account_id"], description="Account ID"),
                DataformColumnDescriptor(path=["region"], description="Region"),
            ],
        ),
    )
    graph = DataformCompilationGraph(operations=[op_action])

    table_item = ProductTableItem.model_validate({"materializationType": "incremental"})
    resolved_module = mock.MagicMock()
    resolved_module.module_id = "mod_accounts"
    resolved_module.module_path = "cortex.generic.products.accounts"
    resolved_module.definitions_dir = "definitions/products/mod_accounts"
    resolved_module.effective_table_settings = {"accounts": table_item}
    resolved_module.manifest = ManifestConfig.model_validate(
        {
            "category": "source_aligned_product",
            "builder": "flat_product",
            "displayName": "Accounts",
            "description": "Accounts product",
        }
    )
    resolved_module.load_table_annotation.return_value = None

    workspace = mock.MagicMock()
    workspace.all_products = [resolved_module]
    workspace.all_foundations = []
    workspace.global_config.build_environment.build_project_id = None

    manager = MetadataManager(cache_dir=tmp_path / "cache")
    counts = extract_product_metadata(
        target_info={
            "module_id": "mod_accounts",
            "module_path": "cortex.generic.products.accounts",
            "target_project_id": target_project_id,
            "target_dataset_id": "ds_rep",
            "resolved_module": resolved_module,
        },
        graph=graph,
        manager=manager,
        workspace=workspace,
        skip_upstream_extraction=True,
    )
    assert counts == {"products": 1}
    meta = manager.get_table_metadata("mod_accounts", "accounts", category="products")
    assert meta is not None
    return meta


@pytest.mark.parametrize("target_project_id", ["proj-tgt", "corp.com:proj-tgt"])
def test_extract_product_metadata_preserves_incremental_keys_and_query_for_governed_operation(
    tmp_path: pathlib.Path,
    target_project_id: str,
) -> None:
    meta = _extract_accounts_operation_metadata(
        tmp_path,
        target_project_id,
        [
            "BEGIN\n"
            "  DECLARE _cortex_target_exists BOOL DEFAULT FALSE;\n"
            "  IF NOT _cortex_target_exists THEN\n"
            f"    CREATE TABLE `{target_project_id}.ds_rep.accounts`\n"
            "    AS\n"
            "    SELECT * FROM (\n"
            "      WITH base AS "
            f"(SELECT id AS account_id, region FROM `{target_project_id}.ds_fnd.account`)\n"
            "      SELECT account_id, region FROM base\n"
            "    ) WHERE FALSE;\n"
            "    CREATE OR REPLACE ROW ACCESS POLICY `reg_pol` "
            f"ON `{target_project_id}.ds_rep.accounts` "
            "GRANT TO ('group:amer@example.com') FILTER USING (region = 'AMER');\n"
            f"    INSERT INTO `{target_project_id}.ds_rep.accounts`\n"
            "    WITH base AS "
            f"(SELECT id AS account_id, region FROM `{target_project_id}.ds_fnd.account`)\n"
            "    SELECT account_id, region FROM base;\n"
            "  ELSE\n"
            "    BEGIN\n"
            "      CREATE TEMP TABLE _cortex_refresh_staging AS\n"
            "      WITH base AS "
            f"(SELECT id AS account_id, region FROM `{target_project_id}.ds_fnd.account`)\n"
            "      SELECT account_id, region FROM base WHERE 1 = 1;\n"
            "      EXECUTE IMMEDIATE FORMAT(\n"
            f'        "MERGE `{target_project_id}.ds_rep.accounts` T '
            "USING _cortex_refresh_staging S "
            "ON T.`account_id` = S.`account_id` WHEN MATCHED THEN UPDATE SET %s "
            'WHEN NOT MATCHED THEN INSERT (%s) VALUES (%s)",\n'
            "        _cortex_update_list, _cortex_col_list, _cortex_src_col_list\n"
            "      );\n"
            "    END;\n"
            "  END IF;\n"
            "END;"
        ],
    )
    assert meta.table_properties.table_type == "INCREMENTAL"
    assert meta.table_properties.unique_keys == ["account_id"]
    assert meta.columns[0].is_unique_key is True
    assert meta.columns[1].is_unique_key is False
    assert "WITH base AS" in (meta.compiled_query or "")
    assert "WHERE FALSE" not in (meta.compiled_query or "")
    assert "_cortex_refresh_staging" not in (meta.compiled_query or "")


def test_extract_product_metadata_uses_ast_for_complex_merge_on_fallback(
    tmp_path: pathlib.Path,
) -> None:
    """Verify MERGE ... ON unique_keys extraction handles non-T/S aliases and JOIN...ON in USING."""
    meta = _extract_accounts_operation_metadata(
        tmp_path,
        "corp.com:proj-tgt",
        [
            "BEGIN\n"
            "  MERGE `corp.com:proj-tgt.ds_rep.accounts` dst\n"
            "  USING (\n"
            "    SELECT s.`account_id`, CASE WHEN d.`flag` = 'Y' THEN 'A' ELSE 'B' END AS region\n"
            "    FROM `corp.com:proj-tgt.ds_fnd.account` s\n"
            "    JOIN `corp.com:proj-tgt.ds_fnd.dim` d ON s.`account_id` = d.`account_id`\n"
            "  ) src\n"
            "  ON dst.`account_id` = src.`account_id`\n"
            "  WHEN MATCHED THEN UPDATE SET dst.`region` = src.`region`;\n"
            "END;"
        ],
    )
    assert meta.table_properties.unique_keys == ["account_id"]
    assert meta.columns[0].is_unique_key is True
    assert meta.columns[1].is_unique_key is False


def test_extract_product_metadata_scopes_merge_keys_to_target_and_handles_token_errors(
    tmp_path: pathlib.Path,
) -> None:
    """Verify multi-MERGE scripts scope unique_keys to act.target and TokenError never aborts."""
    multi_merge_meta = _extract_accounts_operation_metadata(
        tmp_path / "multi",
        "corp.com:proj-tgt",
        [
            "BEGIN\n"
            "  MERGE `corp.com:proj-tgt.ds_rep.accounts` T\n"
            "  USING (SELECT `account_id`, `region` FROM `corp.com:proj-tgt.ds_fnd.account`) S\n"
            "  ON T.`account_id` = S.`account_id`\n"
            "  WHEN MATCHED THEN UPDATE SET T.`region` = S.`region`;\n"
            "  MERGE `corp.com:proj-tgt.ds_rep._cortex_watermarks` W\n"
            "  USING (SELECT 'accounts' AS `table_name`) X\n"
            "  ON W.`table_name` = X.`table_name`\n"
            "  WHEN MATCHED THEN DELETE;\n"
            "END;"
        ],
    )
    assert multi_merge_meta.table_properties.unique_keys == ["account_id"]
    assert multi_merge_meta.columns[0].is_unique_key is True
    assert multi_merge_meta.columns[1].is_unique_key is False

    malformed_meta = _extract_accounts_operation_metadata(
        tmp_path / "tok_err",
        "corp.com:proj-tgt",
        [
            "BEGIN MERGE `corp.com:proj-tgt.ds_rep.accounts` T USING (...) S "
            "ON T.`account_id` = S.`account_id` WHEN MATCHED THEN UPDATE SET x = 'oops; END;"
        ],
    )
    assert malformed_meta.table_properties.unique_keys == []
    assert malformed_meta.columns[0].is_unique_key is False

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

"""Unit tests for BigQuery TableFieldSchema.policyTags reconciliation (tables.patch)."""

from __future__ import annotations

import logging
import pathlib
from unittest import mock

import pytest
from google.api_core import exceptions as api_exceptions
from google.auth import exceptions as auth_exceptions
from google.cloud import bigquery
from requests import exceptions as requests_exceptions

from common.errors import CortexGcpError
from common.schemas.config_schema import GlobalConfig
from common.schemas.enums import MaterializationType
from common.schemas.security_schema import ColumnTagOverride, TableSecurityConfig
from common.schemas.table_settings_schema import ProductTableItem
from common.services.deployment_orchestrator import DeploymentOrchestrator
from common.services.security_reconciler import (
    SecuritySchemaReconciler,
    _list_live_row_access_policy_ids,
    apply_policy_tags_to_schema,
)

TAG_PII = "projects/sec-proj/locations/us/taxonomies/100/policyTags/200"
TAG_FIN = "projects/sec-proj/locations/us/taxonomies/100/policyTags/300"


def _make_security_global_config(*, security_enabled: bool = True) -> GlobalConfig:
    return GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "datasets": [
                    {
                        "id": "ds_tgt",
                        "projectId": "proj-tgt",
                        "datasetId": "ds_tgt",
                    }
                ],
                "security": {
                    "enabled": security_enabled,
                    "policyTags": {
                        "pii_email": TAG_PII,
                        "fin_amount": TAG_FIN,
                    },
                    "domainRules": [
                        {
                            "name": "crm_cls_rule",
                            "moduleIds": ["mod_orders"],
                            "columnTags": [
                                {
                                    "matchExact": ["buyer_email"],
                                    "policyTag": "pii_email",
                                    "allowTableOverride": True,
                                },
                                {
                                    "matchExact": ["net_amount"],
                                    "policyTag": "fin_amount",
                                    "enabled": False,
                                    "allowTableOverride": True,
                                },
                            ],
                        }
                    ],
                },
                "modules": {
                    "products": [
                        {
                            "moduleId": "mod_orders",
                            "modulePath": "cortex.generic.products.orders",
                            "dataTargetId": "ds_tgt",
                        }
                    ]
                },
            },
            "deployment": {
                "targets": [
                    {
                        "type": "dataform",
                        "enabled": True,
                        "targetSettings": {
                            "repositoryProjectId": "proj-df",
                            "repositoryRegion": "us-central1",
                            "repositoryName": "repo",
                            "workspaceName": "ws",
                            "serviceAccount": "df-sa@proj-df.iam.gserviceaccount.com",
                        },
                    }
                ]
            },
        }
    )


def test_apply_policy_tags_to_schema_sets_and_clears_case_insensitively() -> None:
    initial_schema = [
        bigquery.SchemaField("ORDER_ID", "STRING", description="Primary ID"),
        bigquery.SchemaField("BUYER_EMAIL", "STRING", description="Email"),
        bigquery.SchemaField(
            "NET_AMOUNT",
            "NUMERIC",
            description="Amount",
            policy_tags=bigquery.PolicyTagList(names=[TAG_FIN]),
        ),
    ]

    updated, changed = apply_policy_tags_to_schema(
        initial_schema,
        column_tags={"buyer_email": TAG_PII},
        cleared_columns=["net_amount"],
    )

    assert changed is True
    assert updated[0].to_api_repr().get("policyTags") is None
    assert updated[1].to_api_repr()["policyTags"] == {"names": [TAG_PII]}
    assert updated[2].to_api_repr()["policyTags"] == {"names": []}
    assert updated[2].description == "Amount"

    # Re-applying identical state is idempotent (changed=False)
    _, second_changed = apply_policy_tags_to_schema(
        updated,
        column_tags={"buyer_email": TAG_PII},
        cleared_columns=["net_amount"],
    )
    assert second_changed is False


def test_reconciler_patches_materialized_table_and_skips_missing_day0_table() -> None:
    global_cfg = _make_security_global_config()
    p_mod_cfg = global_cfg.data.modules.products[0]

    orders_item = ProductTableItem(
        materializationType=MaterializationType.TABLE,
        security=TableSecurityConfig(
            columnTags={"extra_col": ColumnTagOverride(policyTag=None)},
        ),
    )
    missing_item = ProductTableItem(materializationType=MaterializationType.TABLE)
    view_item = ProductTableItem(materializationType=MaterializationType.VIEW)

    p_node = mock.MagicMock()
    p_node.enabled = True
    p_node.module_id = "mod_orders"
    p_node.module_path = "cortex.generic.products.orders"
    p_node.config = p_mod_cfg
    p_node.target_dataset = global_cfg.data.datasets[0]
    p_node.effective_table_settings = {
        "orders": orders_item,
        "orders_day0": missing_item,
        "orders_view": view_item,
    }

    workspace = mock.MagicMock()
    workspace.global_config = global_cfg
    workspace.foundations = ()
    workspace.products = (p_node,)

    live_orders_table = bigquery.Table("proj-tgt.ds_tgt.orders")
    live_orders_table.schema = [
        bigquery.SchemaField("BUYER_EMAIL", "STRING"),
        bigquery.SchemaField(
            "NET_AMOUNT",
            "NUMERIC",
            policy_tags=bigquery.PolicyTagList(names=[TAG_FIN]),
        ),
        bigquery.SchemaField(
            "EXTRA_COL",
            "STRING",
            policy_tags=bigquery.PolicyTagList(names=[TAG_PII]),
        ),
    ]

    mock_client = mock.MagicMock()

    def get_table_side_effect(ref: str) -> bigquery.Table:
        if ref == "proj-tgt.ds_tgt.orders":
            return live_orders_table
        raise api_exceptions.NotFound(f"Not found: {ref}")

    mock_client.get_table.side_effect = get_table_side_effect
    mock_bq_mgr = mock.MagicMock()
    mock_bq_mgr.get_client.return_value = mock_client

    reconciler = SecuritySchemaReconciler(bq_manager=mock_bq_mgr)
    patched = reconciler.reconcile_workspace_policy_tags(workspace)

    assert patched == 1
    assert mock_client.get_table.call_count == 2
    mock_client.update_table.assert_called_once_with(live_orders_table, ["schema"])
    schema_by_name = {f.name: f.to_api_repr() for f in live_orders_table.schema}
    assert schema_by_name["BUYER_EMAIL"]["policyTags"] == {"names": [TAG_PII]}
    assert schema_by_name["NET_AMOUNT"]["policyTags"] == {"names": []}
    assert schema_by_name["EXTRA_COL"]["policyTags"] == {"names": []}


def test_orchestrator_never_mutates_bigquery_security_on_deploy(
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    global_cfg = GlobalConfig.model_validate(
        {
            **_make_security_global_config(security_enabled=True).model_dump(by_alias=True),
            "deployment": {
                "targets": [
                    {
                        "type": "dataform",
                        "enabled": True,
                        "targetSettings": {
                            "repositoryProjectId": "proj-df",
                            "repositoryRegion": "us-central1",
                            "repositoryName": "repo",
                            "workspaceName": "ws",
                            "serviceAccount": "df-sa@proj-df.iam.gserviceaccount.com",
                        },
                    },
                    {
                        "type": "git",
                        "enabled": True,
                        "targetSettings": {
                            "repositoryUrl": "https://example.com/repo.git",
                        },
                    },
                ]
            },
        }
    )
    p_mod_cfg = global_cfg.data.modules.products[0]

    p_node = mock.MagicMock()
    p_node.enabled = True
    p_node.module_id = "mod_orders"
    p_node.module_path = "cortex.generic.products.orders"
    p_node.config = p_mod_cfg
    p_node.target_dataset = global_cfg.data.datasets[0]
    p_node.effective_table_settings = {
        "orders": ProductTableItem(materializationType=MaterializationType.TABLE),
    }

    workspace = mock.MagicMock()
    workspace.global_config = global_cfg
    workspace.foundations = ()
    workspace.products = (p_node,)

    fake_df_deployer = mock.MagicMock()
    fake_df_deployer.deploy.return_value = True
    fake_df_deployer.create_telemetry_logger.return_value = None
    fake_git_deployer = mock.MagicMock()
    fake_git_deployer.deploy.return_value = True
    fake_git_deployer.create_telemetry_logger.return_value = None

    with (
        mock.patch("common.clients.bq.bigquery.BigQueryManager") as mock_bq_cls,
        caplog.at_level(logging.INFO, logger="common.services.deployment_orchestrator"),
    ):
        orchestrator = DeploymentOrchestrator(
            workspace=workspace,
            output_dir=tmp_path,
            deployer_factories={
                "dataform": lambda: fake_df_deployer,
                "git": lambda: fake_git_deployer,
            },
        )
        assert orchestrator.execute_deployments() is True

    mock_bq_cls.assert_not_called()
    fake_df_deployer.deploy.assert_called_once()
    fake_git_deployer.deploy.assert_called_once()
    sec_warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(sec_warnings) == 1
    assert "cortex-apply-security --config <config.yaml>" in sec_warnings[0].message
    assert "remain unattached" in sec_warnings[0].message


def test_reconciler_clears_deleted_managed_tags_and_reconciles_row_access_policies() -> None:
    ext_tag = "projects/ext-proj/locations/us/taxonomies/999/policyTags/888"
    global_cfg = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "datasets": [{"id": "ds_tgt", "projectId": "proj-tgt", "datasetId": "ds_tgt"}],
                "security": {
                    "enabled": True,
                    "pipelineServiceAccount": "df-sa@proj-df.iam.gserviceaccount.com",
                    "policyTags": {"pii_email": TAG_PII, "fin_amount": TAG_FIN},
                },
                "modules": {
                    "products": [
                        {
                            "moduleId": "mod_orders",
                            "modulePath": "cortex.generic.products.orders",
                            "dataTargetId": "ds_tgt",
                        }
                    ]
                },
            }
        }
    )
    p_mod_cfg = global_cfg.data.modules.products[0]

    # Table 1: renamed policy old_pol -> new_pol; deleted managed tag cleared; external tag kept
    renamed_item = ProductTableItem.model_validate(
        {
            "materializationType": "table",
            "security": {
                "columnTags": {"buyer_email": {"policyTag": "pii_email"}},
                "rowAccessPolicies": [
                    {
                        "name": "new_pol",
                        "grantees": ["group:emea@example.com"],
                        "filterPredicate": "region = 'EMEA'",
                    }
                ],
            },
        }
    )
    # Table 2: all security YAML removed on Day 2 while old policy + bypass remain in BigQuery
    deleted_yaml_item = ProductTableItem.model_validate({"materializationType": "table"})

    p_node = mock.MagicMock()
    p_node.enabled = True
    p_node.module_id = "mod_orders"
    p_node.module_path = "cortex.generic.products.orders"
    p_node.config = p_mod_cfg
    p_node.target_dataset = global_cfg.data.datasets[0]
    p_node.effective_table_settings = {
        "orders_renamed": renamed_item,
        "orders_deleted_yaml": deleted_yaml_item,
    }

    workspace = mock.MagicMock()
    workspace.global_config = global_cfg
    workspace.foundations = ()
    workspace.products = (p_node,)

    t_renamed = bigquery.Table("proj-tgt.ds_tgt.orders_renamed")
    t_renamed.schema = [
        bigquery.SchemaField("buyer_email", "STRING"),
        bigquery.SchemaField(
            "removed_tag_col", "STRING", policy_tags=bigquery.PolicyTagList(names=[TAG_FIN])
        ),
        bigquery.SchemaField(
            "external_col", "STRING", policy_tags=bigquery.PolicyTagList(names=[ext_tag])
        ),
    ]
    t_deleted = bigquery.Table("proj-tgt.ds_tgt.orders_deleted_yaml")
    t_deleted.schema = [
        bigquery.SchemaField(
            "buyer_email", "STRING", policy_tags=bigquery.PolicyTagList(names=[TAG_PII])
        )
    ]

    mock_client = mock.MagicMock()
    mock_client.get_table.side_effect = lambda ref: (
        t_renamed if ref.endswith(".orders_renamed") else t_deleted
    )

    def api_request_side_effect(*, method: str, path: str, query_params: dict[str, str]) -> dict:
        del method, query_params
        if path.endswith("/tables/orders_renamed/rowAccessPolicies"):
            return {
                "rowAccessPolicies": [
                    {"rowAccessPolicyReference": {"policyId": "new_pol"}},
                    {"rowAccessPolicyReference": {"policyId": "old_pol"}},
                    {"rowAccessPolicyReference": {"policyId": "cortex_pipeline_sa_bypass"}},
                ]
            }
        return {
            "rowAccessPolicies": [
                {"rowAccessPolicyReference": {"policyId": "deleted_pol"}},
                {"rowAccessPolicyReference": {"policyId": "cortex_pipeline_sa_bypass"}},
            ]
        }

    mock_client._connection.api_request.side_effect = api_request_side_effect
    mock_bq_mgr = mock.MagicMock()
    mock_bq_mgr.get_client.return_value = mock_client

    patched = SecuritySchemaReconciler(bq_manager=mock_bq_mgr).reconcile_workspace_policy_tags(
        workspace
    )
    assert patched == 2

    renamed_schema = {f.name: f.to_api_repr() for f in t_renamed.schema}
    assert renamed_schema["buyer_email"]["policyTags"] == {"names": [TAG_PII]}
    assert renamed_schema["removed_tag_col"]["policyTags"] == {"names": []}
    assert renamed_schema["external_col"]["policyTags"] == {"names": [ext_tag]}
    assert t_deleted.schema[0].to_api_repr()["policyTags"] == {"names": []}

    executed_sql = [call.args[0] for call in mock_client.query.call_args_list]
    assert executed_sql == [
        "DROP ROW ACCESS POLICY IF EXISTS `old_pol` ON `proj-tgt.ds_tgt.orders_renamed`;",
        "DROP ALL ROW ACCESS POLICIES ON `proj-tgt.ds_tgt.orders_deleted_yaml`;",
    ]


def test_reconciler_preserves_external_governance_and_defers_premature_rls_drops() -> None:
    ext_tag = "projects/cust-sec/locations/us/taxonomies/999/policyTags/888"
    # 1. Global disable clears only Cortex-managed tags/policies and preserves external governance
    disabled_cfg = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "datasets": [
                    {"id": "ds_tgt", "projectId": "corp.com:proj-tgt", "datasetId": "ds_tgt"}
                ],
                "security": {
                    "enabled": False,
                    "policyTags": {"pii_email": TAG_PII},
                },
                "modules": {
                    "products": [
                        {
                            "moduleId": "mod_orders",
                            "modulePath": "cortex.generic.products.orders",
                            "dataTargetId": "ds_tgt",
                        }
                    ]
                },
            }
        }
    )
    p_node = mock.MagicMock()
    p_node.enabled = True
    p_node.module_id = "mod_orders"
    p_node.module_path = "cortex.generic.products.orders"
    p_node.config = disabled_cfg.data.modules.products[0]
    p_node.target_dataset = disabled_cfg.data.datasets[0]
    p_node.effective_table_settings = {
        "orders": ProductTableItem(materializationType=MaterializationType.TABLE),
    }
    ws_disabled = mock.MagicMock()
    ws_disabled.global_config = disabled_cfg
    ws_disabled.catalogs = ()
    ws_disabled.foundations = ()
    ws_disabled.products = (p_node,)

    live_tbl = bigquery.Table("corp.com:proj-tgt.ds_tgt.orders")
    live_tbl._properties["location"] = "EU"
    live_tbl.schema = [
        bigquery.SchemaField(
            "cortex_col", "STRING", policy_tags=bigquery.PolicyTagList(names=[TAG_PII])
        ),
        bigquery.SchemaField(
            "customer_col", "STRING", policy_tags=bigquery.PolicyTagList(names=[ext_tag])
        ),
    ]
    client_dis = mock.MagicMock()
    client_dis.get_table.return_value = live_tbl
    client_dis._connection.api_request.return_value = {
        "rowAccessPolicies": [
            {"rowAccessPolicyReference": {"policyId": "customer_external_rls"}},
        ]
    }
    bq_dis = mock.MagicMock()
    bq_dis.get_client.return_value = client_dis

    assert (
        SecuritySchemaReconciler(bq_manager=bq_dis).reconcile_workspace_policy_tags(ws_disabled)
        == 1
    )
    by_name = {f.name: f.to_api_repr() for f in live_tbl.schema}
    assert by_name["cortex_col"]["policyTags"] == {"names": []}
    assert by_name["customer_col"]["policyTags"] == {"names": [ext_tag]}
    client_dis.query.assert_not_called()
    req_path = client_dis._connection.api_request.call_args.kwargs["path"]
    assert "corp.com%3Aproj-tgt" in req_path

    # 2. Pre-workflow rename (only old_pol + bypass live, new_pol not yet created) must NOT drop
    #    old_pol; pending Tier 3 columns, live VIEWs, and nested RECORD tags are handled safely.
    active_cfg = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "datasets": [{"id": "ds_tgt", "projectId": "proj-tgt", "datasetId": "ds_tgt"}],
                "security": {
                    "enabled": True,
                    "pipelineServiceAccount": "df-sa@proj-df.iam.gserviceaccount.com",
                    "policyTags": {"pii_email": TAG_PII},
                    "domainRules": [
                        {
                            "name": "email_rule",
                            "moduleIds": ["mod_orders"],
                            "columnTags": [{"matchExact": ["email"], "policyTag": "pii_email"}],
                        }
                    ],
                },
                "modules": {
                    "products": [
                        {
                            "moduleId": "mod_orders",
                            "modulePath": "cortex.generic.products.orders",
                            "dataTargetId": "ds_tgt",
                        }
                    ]
                },
            }
        }
    )
    p_node2 = mock.MagicMock()
    p_node2.enabled = True
    p_node2.module_id = "mod_orders"
    p_node2.module_path = "cortex.generic.products.orders"
    p_node2.config = active_cfg.data.modules.products[0]
    p_node2.target_dataset = active_cfg.data.datasets[0]
    p_node2.effective_table_settings = {
        "orders": ProductTableItem.model_validate(
            {
                "materializationType": "table",
                "security": {
                    "columnTags": {"pending_day2_email": {"policyTag": "pii_email"}},
                    "rowAccessPolicies": [
                        {
                            "name": "new_pol",
                            "grantees": ["group:sales@example.com"],
                            "filterPredicate": "id IS NOT NULL",
                        }
                    ],
                },
            }
        ),
        "legacy_view": ProductTableItem(materializationType=MaterializationType.TABLE),
    }
    ws_active = mock.MagicMock()
    ws_active.global_config = active_cfg
    ws_active.catalogs = ()
    ws_active.foundations = ()
    ws_active.products = (p_node2,)

    t_orders = bigquery.Table("proj-tgt.ds_tgt.orders")
    t_orders.schema = [
        bigquery.SchemaField("id", "STRING"),
        bigquery.SchemaField(
            "contact",
            "RECORD",
            fields=[
                bigquery.SchemaField(
                    "email", "STRING", policy_tags=bigquery.PolicyTagList(names=[TAG_PII])
                )
            ],
        ),
    ]
    t_view = bigquery.Table("proj-tgt.ds_tgt.legacy_view")
    t_view._properties["type"] = "VIEW"

    client_act = mock.MagicMock()
    client_act.get_table.side_effect = lambda r: t_view if r.endswith(".legacy_view") else t_orders
    client_act._connection.api_request.return_value = {
        "rowAccessPolicies": [
            {"rowAccessPolicyReference": {"policyId": "old_pol"}},
            {"rowAccessPolicyReference": {"policyId": "cortex_pipeline_sa_bypass"}},
        ]
    }
    bq_act = mock.MagicMock()
    bq_act.get_client.return_value = client_act

    assert (
        SecuritySchemaReconciler(bq_manager=bq_act).reconcile_workspace_policy_tags(ws_active) == 0
    )
    client_act.query.assert_not_called()
    client_act.update_table.assert_not_called()
    assert t_orders.schema[1].to_api_repr()["fields"][0]["policyTags"] == {"names": [TAG_PII]}


def test_reconciler_dry_run_previews_cls_and_rls_updates_without_mutating_bigquery(
    caplog: pytest.LogCaptureFixture,
) -> None:
    global_cfg = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "datasets": [{"id": "ds_tgt", "projectId": "proj-tgt", "datasetId": "ds_tgt"}],
                "security": {
                    "enabled": True,
                    "pipelineServiceAccount": "df-sa@proj-df.iam.gserviceaccount.com",
                    "policyTags": {"pii_email": TAG_PII, "fin_amount": TAG_FIN},
                },
                "modules": {
                    "products": [
                        {
                            "moduleId": "mod_orders",
                            "modulePath": "cortex.generic.products.orders",
                            "dataTargetId": "ds_tgt",
                        }
                    ]
                },
            }
        }
    )
    p_node = mock.MagicMock()
    p_node.enabled = True
    p_node.module_id = "mod_orders"
    p_node.module_path = "cortex.generic.products.orders"
    p_node.config = global_cfg.data.modules.products[0]
    p_node.target_dataset = global_cfg.data.datasets[0]
    p_node.effective_table_settings = {
        "orders_active": ProductTableItem.model_validate(
            {
                "materializationType": "table",
                "security": {
                    "columnTags": {"buyer_email": {"policyTag": "pii_email"}},
                    "rowAccessPolicies": [
                        {
                            "name": "new_pol",
                            "grantees": ["group:emea@example.com"],
                            "filterPredicate": "region = 'EMEA'",
                        }
                    ],
                },
            }
        ),
        "orders_teardown": ProductTableItem.model_validate({"materializationType": "table"}),
    }
    ws = mock.MagicMock()
    ws.global_config = global_cfg
    ws.catalogs = ()
    ws.foundations = ()
    ws.products = (p_node,)

    t_active = bigquery.Table("proj-tgt.ds_tgt.orders_active")
    t_active.schema = [bigquery.SchemaField("buyer_email", "STRING")]
    t_teardown = bigquery.Table("proj-tgt.ds_tgt.orders_teardown")
    t_teardown.schema = [
        bigquery.SchemaField(
            "buyer_email", "STRING", policy_tags=bigquery.PolicyTagList(names=[TAG_PII])
        )
    ]

    mock_client = mock.MagicMock()
    mock_client.get_table.side_effect = lambda ref: (
        t_active if ref.endswith(".orders_active") else t_teardown
    )
    mock_client._connection.api_request.side_effect = lambda *, method, path, query_params: (
        {
            "rowAccessPolicies": [
                {"rowAccessPolicyReference": {"policyId": "new_pol"}},
                {"rowAccessPolicyReference": {"policyId": "old_pol"}},
                {"rowAccessPolicyReference": {"policyId": "cortex_pipeline_sa_bypass"}},
            ]
        }
        if path.endswith("/tables/orders_active/rowAccessPolicies")
        else {
            "rowAccessPolicies": [
                {"rowAccessPolicyReference": {"policyId": "deleted_pol"}},
                {"rowAccessPolicyReference": {"policyId": "cortex_pipeline_sa_bypass"}},
            ]
        }
    )
    mock_bq_mgr = mock.MagicMock()
    mock_bq_mgr.get_client.return_value = mock_client

    with caplog.at_level(logging.INFO, logger="common.services.security_reconciler"):
        would_update = SecuritySchemaReconciler(
            bq_manager=mock_bq_mgr
        ).reconcile_workspace_policy_tags(ws, dry_run=True)

    assert would_update == 2
    mock_client.update_table.assert_not_called()
    mock_client.query.assert_not_called()
    assert t_active.schema[0].to_api_repr().get("policyTags") is None
    assert t_teardown.schema[0].to_api_repr()["policyTags"] == {"names": [TAG_PII]}
    dry_logs = [r.message for r in caplog.records if "[DRY-RUN]" in r.message]
    assert len(dry_logs) == 4


def test_reconciler_warns_to_run_apply_security_when_governed_tables_missing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    raw_t3_tag = "projects/raw-proj/locations/us/taxonomies/555/policyTags/777"
    global_cfg = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "datasets": [{"id": "ds_tgt", "projectId": "proj-tgt", "datasetId": "ds_tgt"}],
                "security": {
                    "enabled": True,
                    "policyTags": {"pii_email": TAG_PII},
                    "domainRules": [
                        {
                            "name": "cls_email",
                            "moduleIds": ["mod_orders"],
                            "columnTags": [
                                {
                                    "matchSuffix": ["_email"],
                                    "policyTag": "pii_email",
                                    "allowTableOverride": True,
                                }
                            ],
                        }
                    ],
                },
                "modules": {
                    "products": [
                        {
                            "moduleId": "mod_orders",
                            "modulePath": "cortex.generic.products.orders",
                            "dataTargetId": "ds_tgt",
                        },
                        {
                            "moduleId": "mod_other",
                            "modulePath": "cortex.generic.products.other",
                            "dataTargetId": "ds_tgt",
                        },
                    ]
                },
            }
        }
    )
    p_orders = mock.MagicMock()
    p_orders.enabled = True
    p_orders.module_id = "mod_orders"
    p_orders.module_path = "cortex.generic.products.orders"
    p_orders.config = global_cfg.data.modules.products[0]
    p_orders.target_dataset = global_cfg.data.datasets[0]
    p_orders.effective_table_settings = {
        "day0_missing": ProductTableItem(materializationType=MaterializationType.TABLE),
        "opted_out_live": ProductTableItem.model_validate(
            {
                "materializationType": "table",
                "security": {
                    "enabled": False,
                    "columnTags": {"raw_col": {"policyTag": raw_t3_tag}},
                },
            }
        ),
    }
    p_other = mock.MagicMock()
    p_other.enabled = True
    p_other.module_id = "mod_other"
    p_other.module_path = "cortex.generic.products.other"
    p_other.config = global_cfg.data.modules.products[1]
    p_other.target_dataset = global_cfg.data.datasets[0]
    p_other.effective_table_settings = {
        "ungoverned_missing": ProductTableItem(materializationType=MaterializationType.TABLE),
    }

    ws = mock.MagicMock()
    ws.global_config = global_cfg
    ws.catalogs = ()
    ws.foundations = ()
    ws.products = (p_orders, p_other)

    live_opted_out = bigquery.Table("proj-tgt.ds_tgt.opted_out_live")
    live_opted_out.schema = [
        bigquery.SchemaField(
            "raw_col", "STRING", policy_tags=bigquery.PolicyTagList(names=[raw_t3_tag])
        )
    ]

    def get_table_side_effect(ref: str) -> bigquery.Table:
        if ref.endswith(".opted_out_live"):
            return live_opted_out
        raise api_exceptions.NotFound(f"Not found: {ref}")

    mock_client = mock.MagicMock()
    mock_client.get_table.side_effect = get_table_side_effect
    mock_client._connection.api_request.return_value = {}
    mock_bq_mgr = mock.MagicMock()
    mock_bq_mgr.get_client.return_value = mock_client

    with caplog.at_level(logging.WARNING, logger="common.services.security_reconciler"):
        updated = SecuritySchemaReconciler(bq_manager=mock_bq_mgr).reconcile_workspace_policy_tags(
            ws
        )

    assert updated == 1
    mock_client.query.assert_not_called()
    assert live_opted_out.schema[0].to_api_repr()["policyTags"] == {"names": []}
    warnings = [r.message for r in caplog.records]
    assert len(warnings) == 1
    assert "proj-tgt.ds_tgt.day0_missing" in warnings[0]
    assert "ungoverned_missing" not in warnings[0]
    assert "cortex-apply-security --config <config.yaml>" in warnings[0]


def test_reconciler_deploy_always_foundation_adhoc_optout_external_rls_and_forbidden() -> None:
    adhoc_day1_tag = "projects/adhoc-proj/locations/us/taxonomies/444/policyTags/555"
    global_cfg = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "datasets": [
                    {"id": "ds_src", "projectId": "proj-src", "datasetId": "ds_src"},
                    {"id": "ds_tgt", "projectId": "proj-tgt", "datasetId": "ds_tgt"},
                ],
                "security": {
                    "enabled": True,
                    "autoGrantDataformServiceAccount": False,
                    "policyTags": {"pii_email": TAG_PII},
                    "domainRules": [
                        {
                            "name": "fnd_cls",
                            "moduleIds": ["fnd_erp"],
                            "columnTags": [{"matchExact": ["email_col"], "policyTag": "pii_email"}],
                        }
                    ],
                },
                "modules": {
                    "foundations": [
                        {
                            "moduleId": "fnd_erp",
                            "modulePath": "cortex.generic.foundations.erp",
                            "dataSourceId": "ds_src",
                            "dataTargetId": "ds_tgt",
                        }
                    ],
                    "products": [
                        {
                            "moduleId": "mod_orders",
                            "modulePath": "cortex.generic.products.orders",
                            "dataTargetId": "ds_tgt",
                        }
                    ],
                },
            }
        }
    )

    f_item_always = mock.MagicMock()
    f_item_always.enabled = True
    f_item_always.deploy_always = True
    f_item_always.resolved_source_table_name = "dd03l_meta"
    f_item_always.resolved_target_table_name = "dd03l_meta"
    f_item_always.target = None
    f_item_always.assertions = None

    f_item_unneeded = mock.MagicMock()
    f_item_unneeded.enabled = True
    f_item_unneeded.deploy_always = False
    f_item_unneeded.resolved_source_table_name = "unused_tbl"
    f_item_unneeded.resolved_target_table_name = "unused_tbl"
    f_item_unneeded.target = None
    f_item_unneeded.assertions = None

    f_node = mock.MagicMock()
    f_node.enabled = True
    f_node.external = False
    f_node.module_id = "fnd_erp"
    f_node.module_path = "cortex.generic.foundations.erp"
    f_node.config = global_cfg.data.modules.foundations[0]
    f_node.target_dataset = global_cfg.data.datasets[1]
    f_node.active_variant = None
    f_node.required_tables = frozenset({"some_other_req"})
    f_node.table_settings = [f_item_always, f_item_unneeded]

    p_node = mock.MagicMock()
    p_node.enabled = True
    p_node.module_id = "mod_orders"
    p_node.module_path = "cortex.generic.products.orders"
    p_node.config = global_cfg.data.modules.products[0]
    p_node.target_dataset = global_cfg.data.datasets[1]
    p_node.effective_table_settings = {
        # 1. Day-2 security: { enabled: false } without repeating Day-1 ad-hoc columnTags URI
        "opted_out_adhoc": ProductTableItem.model_validate(
            {
                "materializationType": "table",
                "security": {"enabled": False},
            }
        ),
        # 2. autoGrantDataformServiceAccount: false with active + tombstoned Cortex policies
        #    coexisting alongside an external customer Row Access Policy
        "coexisting_rls": ProductTableItem.model_validate(
            {
                "materializationType": "table",
                "security": {
                    "rowAccessPolicies": [
                        {
                            "name": "active_cortex_pol",
                            "grantees": ["group:emea@example.com"],
                            "filterPredicate": "region = 'EMEA'",
                        },
                        {
                            "name": "retired_cortex_pol",
                            "enabled": False,
                        },
                    ]
                },
            }
        ),
    }

    ws = mock.MagicMock()
    ws.global_config = global_cfg
    ws.catalogs = ()
    ws.foundations = (f_node,)
    ws.products = (p_node,)

    t_dd = bigquery.Table("proj-tgt.ds_tgt.dd03l_meta")
    t_dd.schema = [bigquery.SchemaField("email_col", "STRING")]
    t_adhoc = bigquery.Table("proj-tgt.ds_tgt.opted_out_adhoc")
    t_adhoc.schema = [
        bigquery.SchemaField(
            "secret_note",
            "STRING",
            policy_tags=bigquery.PolicyTagList(names=[adhoc_day1_tag]),
        )
    ]
    t_coexist = bigquery.Table("proj-tgt.ds_tgt.coexisting_rls")
    t_coexist.schema = [bigquery.SchemaField("region", "STRING")]

    tables_by_ref = {
        "proj-tgt.ds_tgt.dd03l_meta": t_dd,
        "proj-tgt.ds_tgt.opted_out_adhoc": t_adhoc,
        "proj-tgt.ds_tgt.coexisting_rls": t_coexist,
    }
    mock_client = mock.MagicMock()
    mock_client.get_table.side_effect = lambda ref: tables_by_ref[ref]

    def api_req_side_effect(*, method: str, path: str, query_params: dict[str, str]) -> dict:
        del method, query_params
        if path.endswith("/tables/coexisting_rls/rowAccessPolicies"):
            return {
                "rowAccessPolicies": [
                    {"rowAccessPolicyReference": {"policyId": "active_cortex_pol"}},
                    {"rowAccessPolicyReference": {"policyId": "retired_cortex_pol"}},
                    {"rowAccessPolicyReference": {"policyId": "external_sec_team_pol"}},
                ]
            }
        return {}

    mock_client._connection.api_request.side_effect = api_req_side_effect
    mock_bq_mgr = mock.MagicMock()
    mock_bq_mgr.get_client.return_value = mock_client

    with mock.patch(
        "common.builders.foundation_table_filter.extract_foundation_table_items",
        return_value=[f_item_always, f_item_unneeded],
    ):
        updated = SecuritySchemaReconciler(bq_manager=mock_bq_mgr).reconcile_workspace_policy_tags(
            ws
        )

    assert updated == 3
    assert t_dd.schema[0].to_api_repr()["policyTags"] == {"names": [TAG_PII]}
    assert t_adhoc.schema[0].to_api_repr()["policyTags"] == {"names": []}
    executed_sql = [c.args[0] for c in mock_client.query.call_args_list]
    assert executed_sql == [
        "DROP ROW ACCESS POLICY IF EXISTS `retired_cortex_pol` ON `proj-tgt.ds_tgt.coexisting_rls`;"
    ]

    # 3. 403 Forbidden on rowAccessPolicies.list fails closed with CortexGcpError
    mock_client._connection.api_request.side_effect = api_exceptions.Forbidden(
        "Access Denied: missing bigquery.rowAccessPolicies.list"
    )
    with (
        mock.patch(
            "common.builders.foundation_table_filter.extract_foundation_table_items",
            return_value=[f_item_always],
        ),
        pytest.raises(CortexGcpError, match="rowAccessPolicies.list"),
    ):
        SecuritySchemaReconciler(bq_manager=mock_bq_mgr).reconcile_workspace_policy_tags(ws)


def test_reconciler_tier3_rls_removal_with_target_sa_and_unrecognized_policy_warnings(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # 1. pipelineServiceAccount=None, domainRules=[], policyTags={}, targetSettings.serviceAccount
    #    set -> deleting Tier 3 security block on Day 2 still drops stale policy + bypass.
    cfg_target_sa = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "datasets": [{"id": "ds_tgt", "projectId": "proj-tgt", "datasetId": "ds_tgt"}],
                "security": {
                    "enabled": True,
                    "autoGrantDataformServiceAccount": True,
                },
                "modules": {
                    "products": [
                        {
                            "moduleId": "mod_orders",
                            "modulePath": "cortex.generic.products.orders",
                            "dataTargetId": "ds_tgt",
                        }
                    ]
                },
            },
            "deployment": {
                "targets": [
                    {
                        "type": "dataform",
                        "enabled": True,
                        "targetSettings": {
                            "repositoryProjectId": "proj-df",
                            "repositoryRegion": "us-central1",
                            "repositoryName": "repo",
                            "workspaceName": "ws",
                            "serviceAccount": "df-sa@proj-df.iam.gserviceaccount.com",
                        },
                    }
                ]
            },
        }
    )
    p_node = mock.MagicMock()
    p_node.enabled = True
    p_node.module_id = "mod_orders"
    p_node.module_path = "cortex.generic.products.orders"
    p_node.config = cfg_target_sa.data.modules.products[0]
    p_node.target_dataset = cfg_target_sa.data.datasets[0]
    p_node.effective_table_settings = {
        "orders_rls_deleted": ProductTableItem(materializationType=MaterializationType.TABLE),
    }
    ws_sa = mock.MagicMock()
    ws_sa.global_config = cfg_target_sa
    ws_sa.catalogs = ()
    ws_sa.foundations = ()
    ws_sa.products = (p_node,)

    t_deleted = bigquery.Table("proj-tgt.ds_tgt.orders_rls_deleted")
    t_deleted.schema = [bigquery.SchemaField("order_id", "STRING")]
    client_sa = mock.MagicMock()
    client_sa.get_table.return_value = t_deleted
    client_sa._connection.api_request.return_value = {
        "rowAccessPolicies": [
            {"rowAccessPolicyReference": {"policyId": "removed_tier3_pol"}},
            {"rowAccessPolicyReference": {"policyId": "cortex_pipeline_sa_bypass"}},
        ]
    }
    bq_sa = mock.MagicMock()
    bq_sa.get_client.return_value = client_sa

    assert SecuritySchemaReconciler(bq_manager=bq_sa).reconcile_workspace_policy_tags(ws_sa) == 1
    client_sa.query.assert_called_once_with(
        "DROP ALL ROW ACCESS POLICIES ON `proj-tgt.ds_tgt.orders_rls_deleted`;"
    )

    # 2. autoGrantDataformServiceAccount=False logs WARNING on unrecognized live policies
    #    for both non-tombstoned policy rename and sole-policy deletion.
    cfg_no_bypass = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "datasets": [{"id": "ds_tgt", "projectId": "proj-tgt", "datasetId": "ds_tgt"}],
                "security": {
                    "enabled": True,
                    "autoGrantDataformServiceAccount": False,
                    "policyTags": {"pii_email": TAG_PII},
                },
                "modules": {
                    "products": [
                        {
                            "moduleId": "mod_orders",
                            "modulePath": "cortex.generic.products.orders",
                            "dataTargetId": "ds_tgt",
                        }
                    ]
                },
            }
        }
    )
    p_nb = mock.MagicMock()
    p_nb.enabled = True
    p_nb.module_id = "mod_orders"
    p_nb.module_path = "cortex.generic.products.orders"
    p_nb.config = cfg_no_bypass.data.modules.products[0]
    p_nb.target_dataset = cfg_no_bypass.data.datasets[0]
    p_nb.effective_table_settings = {
        "orders_renamed": ProductTableItem.model_validate(
            {
                "materializationType": "table",
                "security": {
                    "rowAccessPolicies": [
                        {
                            "name": "eu_readers_v2",
                            "grantees": ["group:eu@example.com"],
                            "filterPredicate": "region = 'EU'",
                        }
                    ]
                },
            }
        ),
        "orders_sole_deleted": ProductTableItem(materializationType=MaterializationType.TABLE),
    }
    ws_nb = mock.MagicMock()
    ws_nb.global_config = cfg_no_bypass
    ws_nb.catalogs = ()
    ws_nb.foundations = ()
    ws_nb.products = (p_nb,)

    t_ren = bigquery.Table("proj-tgt.ds_tgt.orders_renamed")
    t_ren.schema = [bigquery.SchemaField("region", "STRING")]
    t_sole = bigquery.Table("proj-tgt.ds_tgt.orders_sole_deleted")
    t_sole.schema = [bigquery.SchemaField("region", "STRING")]

    client_nb = mock.MagicMock()
    client_nb.get_table.side_effect = lambda ref: (
        t_ren if ref.endswith(".orders_renamed") else t_sole
    )
    client_nb._connection.api_request.side_effect = lambda *, method, path, query_params: (
        {
            "rowAccessPolicies": [
                {"rowAccessPolicyReference": {"policyId": "eu_readers_v1"}},
                {"rowAccessPolicyReference": {"policyId": "eu_readers_v2"}},
            ]
        }
        if path.endswith("/tables/orders_renamed/rowAccessPolicies")
        else {
            "rowAccessPolicies": [
                {"rowAccessPolicyReference": {"policyId": "eu_readers_v1"}},
            ]
        }
    )
    bq_nb = mock.MagicMock()
    bq_nb.get_client.return_value = client_nb

    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="common.services.security_reconciler"):
        assert (
            SecuritySchemaReconciler(bq_manager=bq_nb).reconcile_workspace_policy_tags(ws_nb) == 0
        )

    client_nb.query.assert_not_called()
    warn_msgs = [r.message for r in caplog.records if "Preserving unrecognized" in r.message]
    assert len(warn_msgs) == 2
    assert any("orders_renamed" in m and "eu_readers_v1" in m for m in warn_msgs)
    assert any("orders_sole_deleted" in m and "eu_readers_v1" in m for m in warn_msgs)


@pytest.mark.parametrize(
    ("api_error", "expected_msg_part", "expected_hint_part"),
    [
        (
            auth_exceptions.RefreshError("Token refresh failed"),
            "Authentication failed while updating column policy tags on 'proj-tgt.ds_tgt.orders'",
            "gcloud auth application-default login",
        ),
        (
            api_exceptions.Unauthorized("401 Invalid credentials"),
            "Authentication failed while updating column policy tags on 'proj-tgt.ds_tgt.orders'",
            "gcloud auth application-default login",
        ),
        (
            api_exceptions.NotFound("Table was dropped concurrently"),
            "BigQuery table 'proj-tgt.ds_tgt.orders' was not found while updating column policy",
            "dropped or recreated concurrently",
        ),
        (
            api_exceptions.BadRequest(
                "Policy tag belongs to a different organization than the target table."
            ),
            "Failed to update column policy tags on 'proj-tgt.ds_tgt.orders'",
            "same Google Cloud organization and BigQuery location",
        ),
        (
            api_exceptions.Forbidden("Access Denied: missing bigquery.tables.setCategory"),
            "insufficient IAM permissions",
            "bigquery.tables.setCategory",
        ),
        (
            api_exceptions.InternalServerError("Transient backend failure"),
            "BigQuery API error while updating column policy tags on 'proj-tgt.ds_tgt.orders'",
            "re-run 'cortex-apply-security'",
        ),
        (
            api_exceptions.RetryError(
                "Deadline exceeded during tables.patch",
                cause=api_exceptions.ServiceUnavailable("503"),
            ),
            "BigQuery API error while updating column policy tags on 'proj-tgt.ds_tgt.orders'",
            "re-run 'cortex-apply-security'",
        ),
        (
            requests_exceptions.ConnectionError("Connection reset by peer"),
            "BigQuery API error while updating column policy tags on 'proj-tgt.ds_tgt.orders'",
            "network connectivity",
        ),
        (
            TimeoutError("Request timed out"),
            "BigQuery API error while updating column policy tags on 'proj-tgt.ds_tgt.orders'",
            "re-run 'cortex-apply-security'",
        ),
    ],
)
def test_reconciler_wraps_tables_patch_api_errors_in_cortex_gcp_error(
    api_error: Exception,
    expected_msg_part: str,
    expected_hint_part: str,
) -> None:
    global_cfg = _make_security_global_config(security_enabled=True)
    p_node = mock.MagicMock()
    p_node.enabled = True
    p_node.module_id = "mod_orders"
    p_node.module_path = "cortex.generic.products.orders"
    p_node.config = global_cfg.data.modules.products[0]
    p_node.target_dataset = global_cfg.data.datasets[0]
    p_node.effective_table_settings = {
        "orders": ProductTableItem(materializationType=MaterializationType.TABLE),
    }

    workspace = mock.MagicMock()
    workspace.global_config = global_cfg
    workspace.catalogs = ()
    workspace.foundations = ()
    workspace.products = (p_node,)

    live_table = bigquery.Table("proj-tgt.ds_tgt.orders")
    live_table.schema = [bigquery.SchemaField("buyer_email", "STRING")]

    mock_client = mock.MagicMock()
    mock_client.get_table.return_value = live_table
    mock_client.update_table.side_effect = api_error
    mock_bq_mgr = mock.MagicMock()
    mock_bq_mgr.get_client.return_value = mock_client

    with pytest.raises(CortexGcpError) as exc_info:
        SecuritySchemaReconciler(bq_manager=mock_bq_mgr).reconcile_workspace_policy_tags(workspace)

    assert exc_info.value.__cause__ is api_error
    assert expected_msg_part in exc_info.value.message
    assert exc_info.value.hint is not None
    assert expected_hint_part in exc_info.value.hint
    assert "\nHint: " in str(exc_info.value)


def test_reconciler_bq_manager_property_honors_module_attribute_patch() -> None:
    with mock.patch("common.clients.bq.bigquery.BigQueryManager") as mock_bq_cls:
        reconciler = SecuritySchemaReconciler()
        resolved_mgr = reconciler.bq_manager

    mock_bq_cls.assert_called_once_with()
    assert resolved_mgr is mock_bq_cls.return_value


def test_reconciler_wraps_global_disabled_tables_patch_bad_request() -> None:
    global_cfg = _make_security_global_config(security_enabled=False)
    p_node = mock.MagicMock()
    p_node.enabled = True
    p_node.module_id = "mod_orders"
    p_node.module_path = "cortex.generic.products.orders"
    p_node.config = global_cfg.data.modules.products[0]
    p_node.target_dataset = global_cfg.data.datasets[0]
    p_node.effective_table_settings = {
        "orders": ProductTableItem(materializationType=MaterializationType.TABLE),
    }

    workspace = mock.MagicMock()
    workspace.global_config = global_cfg
    workspace.catalogs = ()
    workspace.foundations = ()
    workspace.products = (p_node,)

    live_table = bigquery.Table("proj-tgt.ds_tgt.orders")
    live_table.schema = [
        bigquery.SchemaField(
            "buyer_email",
            "STRING",
            policy_tags=bigquery.PolicyTagList(names=[TAG_PII]),
        )
    ]

    bad_req = api_exceptions.BadRequest("Invalid schema patch during teardown")
    mock_client = mock.MagicMock()
    mock_client.get_table.return_value = live_table
    mock_client.update_table.side_effect = bad_req
    mock_bq_mgr = mock.MagicMock()
    mock_bq_mgr.get_client.return_value = mock_client

    with pytest.raises(CortexGcpError) as exc_info:
        SecuritySchemaReconciler(bq_manager=mock_bq_mgr).reconcile_workspace_policy_tags(workspace)

    assert exc_info.value.__cause__ is bad_req
    assert "proj-tgt.ds_tgt.orders" in exc_info.value.message
    assert exc_info.value.hint is not None
    assert "\nHint: " in str(exc_info.value)


def test_reconciler_wraps_get_table_list_rls_and_ddl_api_errors() -> None:
    global_cfg = _make_security_global_config(security_enabled=False)
    p_node = mock.MagicMock()
    p_node.enabled = True
    p_node.module_id = "mod_orders"
    p_node.module_path = "cortex.generic.products.orders"
    p_node.config = global_cfg.data.modules.products[0]
    p_node.target_dataset = global_cfg.data.datasets[0]
    p_node.effective_table_settings = {
        "orders": ProductTableItem(materializationType=MaterializationType.TABLE),
    }

    workspace = mock.MagicMock()
    workspace.global_config = global_cfg
    workspace.catalogs = ()
    workspace.foundations = ()
    workspace.products = (p_node,)

    # 1. get_client() GoogleAuthError -> CortexGcpError with ADC hint
    auth_err_client = auth_exceptions.DefaultCredentialsError("ADC credentials missing")
    bq_auth = mock.MagicMock()
    bq_auth.get_client.side_effect = auth_err_client
    with pytest.raises(CortexGcpError) as auth_exc:
        SecuritySchemaReconciler(bq_manager=bq_auth).reconcile_workspace_policy_tags(workspace)
    assert auth_exc.value.__cause__ is auth_err_client
    assert auth_exc.value.hint is not None
    assert "gcloud auth application-default login" in auth_exc.value.hint

    # 2. get_table Forbidden / RetryError -> CortexGcpError
    client_get = mock.MagicMock()
    get_forbidden = api_exceptions.Forbidden("Access Denied: get_table")
    client_get.get_table.side_effect = get_forbidden
    bq_get = mock.MagicMock()
    bq_get.get_client.return_value = client_get
    with pytest.raises(CortexGcpError) as get_exc:
        SecuritySchemaReconciler(bq_manager=bq_get).reconcile_workspace_policy_tags(workspace)
    assert get_exc.value.__cause__ is get_forbidden
    assert get_exc.value.hint is not None and "bigquery.tables.get" in get_exc.value.hint

    get_retry = api_exceptions.RetryError(
        "Retry deadline exceeded on get_table",
        cause=api_exceptions.ServiceUnavailable("503"),
    )
    client_get.get_table.side_effect = get_retry
    with pytest.raises(CortexGcpError) as get_retry_exc:
        SecuritySchemaReconciler(bq_manager=bq_get).reconcile_workspace_policy_tags(workspace)
    assert get_retry_exc.value.__cause__ is get_retry
    assert get_retry_exc.value.hint is not None

    # 3. rowAccessPolicies.list BadRequest / RequestException / GoogleAuthError -> CortexGcpError
    t_plain = bigquery.Table("proj-tgt.ds_tgt.orders")
    t_plain.schema = [bigquery.SchemaField("order_id", "STRING")]
    client_list = mock.MagicMock()
    client_list.get_table.return_value = t_plain
    bq_list = mock.MagicMock()
    bq_list.get_client.return_value = client_list

    list_bad_req = api_exceptions.BadRequest("Malformed list")
    client_list._connection.api_request.side_effect = list_bad_req
    with pytest.raises(CortexGcpError) as list_exc:
        SecuritySchemaReconciler(bq_manager=bq_list).reconcile_workspace_policy_tags(workspace)
    assert list_exc.value.__cause__ is list_bad_req
    assert "listing Row Access Policies" in list_exc.value.message
    assert list_exc.value.hint is not None

    list_req_err = requests_exceptions.RequestException("Transport error")
    client_list._connection.api_request.side_effect = list_req_err
    with pytest.raises(CortexGcpError) as list_conn_exc:
        SecuritySchemaReconciler(bq_manager=bq_list).reconcile_workspace_policy_tags(workspace)
    assert list_conn_exc.value.__cause__ is list_req_err
    assert "listing Row Access Policies" in list_conn_exc.value.message
    assert list_conn_exc.value.hint is not None

    list_retry_err = api_exceptions.RetryError(
        "Retry deadline exceeded on rowAccessPolicies.list",
        cause=requests_exceptions.ConnectionError("Connection reset"),
    )
    client_list._connection.api_request.side_effect = list_retry_err
    with pytest.raises(CortexGcpError) as list_retry_exc:
        SecuritySchemaReconciler(bq_manager=bq_list).reconcile_workspace_policy_tags(workspace)
    assert list_retry_exc.value.__cause__ is list_retry_err
    assert "listing Row Access Policies" in list_retry_exc.value.message
    assert list_retry_exc.value.hint is not None

    # Verify real DEFAULT_RETRY wrapper retries transient ConnectionError and succeeds on retry.
    client_retry_ok = mock.MagicMock()
    client_retry_ok._connection.api_request.side_effect = [
        requests_exceptions.ConnectionError("transient reset"),
        {"rowAccessPolicies": [{"rowAccessPolicyReference": {"policyId": "p1"}}]},
    ]
    with mock.patch("time.sleep"):
        live_ids = _list_live_row_access_policy_ids(
            client_retry_ok,
            project_id="proj-tgt",
            dataset_id="ds_tgt",
            table_name="orders",
        )
    assert live_ids == ["p1"]
    assert client_retry_ok._connection.api_request.call_count == 2

    list_auth_err = auth_exceptions.RefreshError("Expired OAuth token")
    client_list._connection.api_request.side_effect = list_auth_err
    with pytest.raises(CortexGcpError) as list_auth_exc:
        SecuritySchemaReconciler(bq_manager=bq_list).reconcile_workspace_policy_tags(workspace)
    assert list_auth_exc.value.__cause__ is list_auth_err
    assert list_auth_exc.value.hint is not None
    assert "gcloud auth application-default login" in list_auth_exc.value.hint

    # 4. DDL DROP query: client.query(...) submission & job.result() failures -> CortexGcpError
    client_ddl = mock.MagicMock()
    client_ddl.get_table.return_value = t_plain
    client_ddl._connection.api_request.return_value = {
        "rowAccessPolicies": [
            {"rowAccessPolicyReference": {"policyId": "cortex_pipeline_sa_bypass"}}
        ]
    }
    bq_ddl = mock.MagicMock()
    bq_ddl.get_client.return_value = client_ddl

    query_submit_err = api_exceptions.RetryError(
        "Retry deadline exceeded on client.query",
        cause=api_exceptions.TooManyRequests("429"),
    )
    client_ddl.query.side_effect = query_submit_err
    with pytest.raises(CortexGcpError) as submit_exc:
        SecuritySchemaReconciler(bq_manager=bq_ddl).reconcile_workspace_policy_tags(workspace)
    assert submit_exc.value.__cause__ is query_submit_err
    assert "proj-tgt.ds_tgt.orders" in submit_exc.value.message
    assert submit_exc.value.hint is not None
    client_ddl.query.side_effect = None

    ddl_cases: list[tuple[Exception, str, str]] = [
        (
            auth_exceptions.RefreshError("Token expired during DDL"),
            "Authentication failed while reconciling Row Access Policies",
            "gcloud auth application-default login",
        ),
        (
            api_exceptions.NotFound("Table dropped before DROP ROW ACCESS POLICY"),
            "was not found while reconciling Row Access Policies",
            "dropped or recreated concurrently",
        ),
        (
            api_exceptions.Forbidden("Missing bigquery.rowAccessPolicies.delete"),
            "proj-tgt.ds_tgt.orders",
            "bigquery.rowAccessPolicies.delete",
        ),
        (
            api_exceptions.BadRequest("Invalid DDL"),
            "Failed to reconcile Row Access Policies",
            "Row Access Policy names and BigQuery location",
        ),
        (
            TimeoutError("DDL job polling timed out"),
            "BigQuery API error while reconciling Row Access Policies",
            "re-run 'cortex-apply-security'",
        ),
    ]
    for orig_err, msg_part, hint_part in ddl_cases:
        client_ddl.query.return_value.result.side_effect = orig_err
        with pytest.raises(CortexGcpError) as ddl_exc:
            SecuritySchemaReconciler(bq_manager=bq_ddl).reconcile_workspace_policy_tags(workspace)
        assert ddl_exc.value.__cause__ is orig_err
        assert msg_part in ddl_exc.value.message
        assert ddl_exc.value.hint is not None
        assert hint_part in ddl_exc.value.hint


def test_reconciler_includes_assertion_retained_foundation_table_from_template_file(
    tmp_path: pathlib.Path,
) -> None:
    """Assertion-retained foundation tables via templateFile are reconciled consistently."""
    import dataclasses
    from types import MappingProxyType

    import pydantic
    import yaml

    from common.builders.foundation_builder import FoundationBuilder
    from common.schemas.table_settings_schema import (
        BaseFoundationTableItem,
        BaseFoundationTarget,
    )
    from common.services.builder_resolver import PluginOverrides
    from common.services.workspace_resolver import WorkspaceResolver

    class _Item(BaseFoundationTableItem[BaseFoundationTarget]):
        source: dict[str, object]

        @property
        def resolved_source_table_name(self) -> str:
            return str(self.source["tableName"])

        @property
        def resolved_target_table_name(self) -> str:
            return self.target.table_name or self.resolved_source_table_name

        @property
        def match_names(self) -> frozenset[str]:
            return frozenset(
                n.lower()
                for n in (self.resolved_source_table_name, self.resolved_target_table_name)
                if n
            )

    class _Settings(pydantic.BaseModel):
        common: list[_Item] = []

        def get_table_items(self, version: str | None = None) -> list[_Item]:
            del version
            return list(self.common)

        def get_enabled_tables(
            self,
            version: str | None = None,
            *,
            lowercase: bool = True,
            include_source_aliases: bool = True,
        ) -> set[str]:
            del version
            names: set[str] = set()
            for item in self.common:
                names.add(item.resolved_target_table_name)
                if include_source_aliases:
                    names.add(item.resolved_source_table_name)
            return {n.lower() for n in names} if lowercase else names

    class _FndBuilder(FoundationBuilder):
        plugin_id = "reconcile_tpl_fnd"
        table_settings_schema = _Settings

        def prepare_metadata(self, node, tables_to_process, ctx, **kwargs):
            del node, tables_to_process, ctx, kwargs
            return None

        def render_table_js(self, **kwargs):
            del kwargs
            return ""

    ns_root = tmp_path / "rec_ns"
    fnd_dir = ns_root / "foundations" / "erp_fnd"
    (fnd_dir / "assertions").mkdir(parents=True, exist_ok=True)
    (fnd_dir / "manifest.yaml").write_text(
        yaml.safe_dump({"category": "foundation", "builder": "reconcile_tpl_fnd"}),
        encoding="utf-8",
    )
    (fnd_dir / "assertions" / "check_parent.sql").write_text(
        'SELECT * FROM ${self()} LEFT JOIN ${ref("z_parent")} ON 1=1 WHERE z_parent.id IS NULL',
        encoding="utf-8",
    )
    (fnd_dir / "table_settings.default.yaml").write_text(
        yaml.safe_dump(
            {
                "common": [
                    {
                        "source": {"tableName": "vbap"},
                        "target": {
                            "tableName": "vbap",
                            "assertions": {
                                "customRules": [
                                    {"name": "tpl_fk", "templateFile": "check_parent.sql"}
                                ]
                            },
                        },
                    },
                    {
                        "source": {"tableName": "z_parent"},
                        "target": {
                            "tableName": "z_parent",
                            "security": {"columnTags": {"buyer_email": {"policyTag": "pii_email"}}},
                        },
                    },
                    {
                        "source": {"tableName": "unused_tbl"},
                        "target": {
                            "tableName": "unused_tbl",
                            "security": {"columnTags": {"net_amount": {"policyTag": "fin_amount"}}},
                        },
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    prod_dir = ns_root / "products" / "orders_p"
    prod_dir.mkdir(parents=True, exist_ok=True)
    (prod_dir / "manifest.yaml").write_text(
        yaml.safe_dump(
            {
                "category": "source_aligned_product",
                "builder": "flat_product",
                "dependencies": {
                    "erp": {
                        "modulePath": "rec_ns.foundations.erp_fnd",
                        "tables": ["vbap"],
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    cfg = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [{"name": "rec_ns", "path": str(ns_root)}],
                "datasets": [
                    {"id": "raw", "projectId": "proj-raw", "datasetId": "ds_raw"},
                    {"id": "cdc", "projectId": "proj-tgt", "datasetId": "ds_cdc"},
                    {"id": "prd", "projectId": "proj-tgt", "datasetId": "ds_prd"},
                ],
                "security": {
                    "enabled": True,
                    "policyTags": {"pii_email": TAG_PII, "fin_amount": TAG_FIN},
                },
                "modules": {
                    "foundations": [
                        {
                            "moduleId": "fnd_erp",
                            "modulePath": "rec_ns.foundations.erp_fnd",
                            "dataSourceId": "raw",
                            "dataTargetId": "cdc",
                        }
                    ],
                    "products": [
                        {
                            "moduleId": "mod_orders",
                            "modulePath": "rec_ns.products.orders_p",
                            "dataTargetId": "prd",
                            "dependencyBindings": {"erp": "fnd_erp"},
                        }
                    ],
                },
            }
        }
    )

    ws = WorkspaceResolver.resolve(
        cfg,
        config_dir=tmp_path,
        plugins=PluginOverrides(builders=MappingProxyType({"reconcile_tpl_fnd": _FndBuilder})),
    )
    assert not ws.resolution_errors, ws.resolution_errors

    # Exercise both WorkspaceResolver-populated active_table_items and unexpanded fallback path
    f_unexpanded = dataclasses.replace(ws.foundations[0], required_tables=frozenset({"vbap"}))
    assert f_unexpanded.active_table_items is None
    ws_unexpanded = dataclasses.replace(ws, foundations=(f_unexpanded,))

    for test_ws in (ws, ws_unexpanded):
        t_vbap = bigquery.Table("proj-tgt.ds_cdc.vbap")
        t_vbap.schema = [bigquery.SchemaField("vbeln", "STRING")]
        t_parent = bigquery.Table("proj-tgt.ds_cdc.z_parent")
        t_parent.schema = [bigquery.SchemaField("buyer_email", "STRING")]
        tables_by_ref = {
            "proj-tgt.ds_cdc.vbap": t_vbap,
            "proj-tgt.ds_cdc.z_parent": t_parent,
        }
        mock_client = mock.MagicMock()
        mock_client.get_table.side_effect = lambda ref, m=tables_by_ref: m[ref]
        mock_client._connection.api_request.return_value = {}
        mock_bq_mgr = mock.MagicMock()
        mock_bq_mgr.get_client.return_value = mock_client

        patched = SecuritySchemaReconciler(bq_manager=mock_bq_mgr).reconcile_workspace_policy_tags(
            test_ws
        )

        assert patched == 1
        inspected_refs = [c.args[0] for c in mock_client.get_table.call_args_list]
        assert "proj-tgt.ds_cdc.z_parent" in inspected_refs
        assert "proj-tgt.ds_cdc.unused_tbl" not in inspected_refs
        assert t_parent.schema[0].to_api_repr()["policyTags"] == {"names": [TAG_PII]}


def test_reconciler_skips_custom_default_view_product_builder_tables(
    tmp_path: pathlib.Path,
) -> None:
    """Product builders whose default_materialization_type is VIEW skip implicit views."""
    import dataclasses
    from types import MappingProxyType
    from typing import ClassVar

    import yaml

    from common.builders.flat_product_builder import FlatProductBuilder
    from common.services.builder_resolver import PluginOverrides
    from common.services.workspace_resolver import WorkspaceResolver

    class _ViewDefaultProductBuilder(FlatProductBuilder):
        plugin_id = "view_default_sec_prod"
        default_materialization_type: ClassVar[MaterializationType | None] = (
            MaterializationType.VIEW
        )

    ns_root = tmp_path / "view_sec_ns"
    mod_dir = ns_root / "products" / "reporting"
    mod_dir.mkdir(parents=True, exist_ok=True)
    (mod_dir / "manifest.yaml").write_text(
        yaml.safe_dump({"category": "consumption_product", "builder": "view_default_sec_prod"}),
        encoding="utf-8",
    )

    cfg = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [{"name": "view_sec_ns", "path": str(ns_root)}],
                "datasets": [{"id": "ds_tgt", "projectId": "proj-tgt", "datasetId": "ds_tgt"}],
                "security": {
                    "enabled": True,
                    "policyTags": {"pii_email": TAG_PII},
                    "domainRules": [
                        {
                            "name": "cls_all",
                            "moduleIds": ["mod_reporting"],
                            "columnTags": [
                                {"matchExact": ["buyer_email"], "policyTag": "pii_email"}
                            ],
                        }
                    ],
                },
                "modules": {
                    "products": [
                        {
                            "moduleId": "mod_reporting",
                            "modulePath": "view_sec_ns.products.reporting",
                            "dataTargetId": "ds_tgt",
                            "inlineTableSettings": {
                                "implicit_view": {"enabled": True},
                                "renamed_view": {
                                    "enabled": True,
                                    "tableName": "pub_renamed_view",
                                },
                                "explicit_table": {
                                    "enabled": True,
                                    "materializationType": "table",
                                },
                            },
                        }
                    ]
                },
            }
        }
    )

    ws = WorkspaceResolver.resolve(
        cfg,
        config_dir=tmp_path,
        plugins=PluginOverrides(
            builders=MappingProxyType({"view_default_sec_prod": _ViewDefaultProductBuilder})
        ),
    )
    assert not ws.resolution_errors, ws.resolution_errors

    # Also test fallback when table_materializations is empty on a manually constructed node
    p_no_map = dataclasses.replace(ws.products[0], table_materializations={})
    ws_no_map = dataclasses.replace(ws, products=(p_no_map,))

    for test_ws in (ws, ws_no_map):
        live_tbl = bigquery.Table("proj-tgt.ds_tgt.explicit_table")
        live_tbl.schema = [bigquery.SchemaField("buyer_email", "STRING")]
        mock_client = mock.MagicMock()
        mock_client.get_table.return_value = live_tbl
        mock_client._connection.api_request.return_value = {}
        mock_bq_mgr = mock.MagicMock()
        mock_bq_mgr.get_client.return_value = mock_client

        patched = SecuritySchemaReconciler(bq_manager=mock_bq_mgr).reconcile_workspace_policy_tags(
            test_ws
        )

        assert patched == 1
        assert [c.args[0] for c in mock_client.get_table.call_args_list] == [
            "proj-tgt.ds_tgt.explicit_table"
        ]
        assert live_tbl.schema[0].to_api_repr()["policyTags"] == {"names": [TAG_PII]}


def test_reconciler_isolates_per_table_api_errors_and_raises_consolidated_error(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Per-table Forbidden/API errors continue patching remaining tables; auth errors fail fast."""
    global_cfg = _make_security_global_config(security_enabled=True)
    p_node = mock.MagicMock()
    p_node.enabled = True
    p_node.module_id = "mod_orders"
    p_node.module_path = "cortex.generic.products.orders"
    p_node.config = global_cfg.data.modules.products[0]
    p_node.target_dataset = global_cfg.data.datasets[0]
    p_node.effective_table_settings = {
        "orders_forbidden_get": ProductTableItem(materializationType=MaterializationType.TABLE),
        "orders_cls_api_err": ProductTableItem(materializationType=MaterializationType.TABLE),
        "orders_rls_forbidden": ProductTableItem(materializationType=MaterializationType.TABLE),
        "orders_ok": ProductTableItem(materializationType=MaterializationType.TABLE),
    }

    workspace = mock.MagicMock()
    workspace.global_config = global_cfg
    workspace.catalogs = ()
    workspace.foundations = ()
    workspace.products = (p_node,)

    t_cls_err = bigquery.Table("proj-tgt.ds_tgt.orders_cls_api_err")
    t_cls_err.schema = [bigquery.SchemaField("buyer_email", "STRING")]
    t_rls_err = bigquery.Table("proj-tgt.ds_tgt.orders_rls_forbidden")
    t_rls_err.schema = [bigquery.SchemaField("order_id", "STRING")]
    t_ok = bigquery.Table("proj-tgt.ds_tgt.orders_ok")
    t_ok.schema = [bigquery.SchemaField("buyer_email", "STRING")]

    def get_table_side_effect(ref: str) -> bigquery.Table:
        if ref.endswith(".orders_forbidden_get"):
            raise api_exceptions.Forbidden("Access Denied: missing bigquery.tables.get")
        if ref.endswith(".orders_cls_api_err"):
            return t_cls_err
        if ref.endswith(".orders_rls_forbidden"):
            return t_rls_err
        return t_ok

    def update_table_side_effect(table: bigquery.Table, fields: list[str]) -> bigquery.Table:
        del fields
        if table is t_cls_err:
            raise api_exceptions.InternalServerError("Transient 500 during tables.patch")
        return table

    def api_request_side_effect(*, method: str, path: str, query_params: dict[str, str]) -> dict:
        del method, query_params
        if path.endswith("/tables/orders_rls_forbidden/rowAccessPolicies"):
            raise api_exceptions.Forbidden("Access Denied: missing bigquery.rowAccessPolicies.list")
        return {}

    mock_client = mock.MagicMock()
    mock_client.get_table.side_effect = get_table_side_effect
    mock_client.update_table.side_effect = update_table_side_effect
    mock_client._connection.api_request.side_effect = api_request_side_effect
    mock_bq_mgr = mock.MagicMock()
    mock_bq_mgr.get_client.return_value = mock_client

    with (
        caplog.at_level(logging.ERROR, logger="common.services.security_reconciler"),
        pytest.raises(CortexGcpError) as exc_info,
    ):
        SecuritySchemaReconciler(bq_manager=mock_bq_mgr).reconcile_workspace_policy_tags(workspace)

    # Remaining governed table 'orders_ok' was still patched despite earlier failures
    assert t_ok.schema[0].to_api_repr()["policyTags"] == {"names": [TAG_PII]}
    assert mock_client.get_table.call_count == 4
    assert any(call.args[0] is t_ok for call in mock_client.update_table.call_args_list)

    # Consolidated error summarizes succeeded/patched vs failed tables and preserves hints
    err = exc_info.value
    assert "3 table(s)" in err.message
    assert "1 succeeded, 1 patched" in err.message
    assert "proj-tgt.ds_tgt.orders_forbidden_get" in err.message
    assert "proj-tgt.ds_tgt.orders_cls_api_err" in err.message
    assert "proj-tgt.ds_tgt.orders_rls_forbidden" in err.message
    assert err.hint is not None
    assert "bigquery.tables.get" in err.hint
    assert "bigquery.rowAccessPolicies.list" in err.hint
    error_logs = [r.message for r in caplog.records if r.levelno == logging.ERROR]
    assert len(error_logs) == 3

    # Authentication errors remain fail-fast and do not attempt subsequent tables
    auth_err = auth_exceptions.RefreshError("Expired ADC token")
    client_auth = mock.MagicMock()
    client_auth.get_table.side_effect = [auth_err, t_ok]
    bq_auth = mock.MagicMock()
    bq_auth.get_client.return_value = client_auth
    with pytest.raises(CortexGcpError) as auth_exc:
        SecuritySchemaReconciler(bq_manager=bq_auth).reconcile_workspace_policy_tags(workspace)
    assert auth_exc.value.__cause__ is auth_err
    assert client_auth.get_table.call_count == 1

    # Unauthorized during CLS tables.patch also fails fast without continuing to later tables
    unauth_err = api_exceptions.Unauthorized("401 Invalid credentials")
    t_first = bigquery.Table("proj-tgt.ds_tgt.orders_forbidden_get")
    t_first.schema = [bigquery.SchemaField("buyer_email", "STRING")]
    client_unauth = mock.MagicMock()
    client_unauth.get_table.side_effect = [t_first, t_ok]
    client_unauth.update_table.side_effect = unauth_err
    bq_unauth = mock.MagicMock()
    bq_unauth.get_client.return_value = client_unauth
    with pytest.raises(CortexGcpError) as unauth_exc:
        SecuritySchemaReconciler(bq_manager=bq_unauth).reconcile_workspace_policy_tags(workspace)
    assert unauth_exc.value.__cause__ is unauth_err
    assert client_unauth.get_table.call_count == 1


def test_reconciler_preserves_prior_failed_tables_when_later_table_aborts() -> None:
    """Prior per-table failures are preserved when a later table raises an aborting error."""
    from common.errors import CortexConfigError

    global_cfg = _make_security_global_config(security_enabled=True)
    p_node = mock.MagicMock()
    p_node.enabled = True
    p_node.module_id = "mod_orders"
    p_node.module_path = "cortex.generic.products.orders"
    p_node.config = global_cfg.data.modules.products[0]
    p_node.target_dataset = global_cfg.data.datasets[0]
    p_node.effective_table_settings = {
        "orders_forbidden": ProductTableItem(materializationType=MaterializationType.TABLE),
        "orders_ok": ProductTableItem(materializationType=MaterializationType.TABLE),
        "orders_bad_cfg": ProductTableItem(materializationType=MaterializationType.TABLE),
    }

    workspace = mock.MagicMock()
    workspace.global_config = global_cfg
    workspace.catalogs = ()
    workspace.foundations = ()
    workspace.products = (p_node,)

    t_ok = bigquery.Table("proj-tgt.ds_tgt.orders_ok")
    t_ok.schema = [bigquery.SchemaField("buyer_email", "STRING")]
    t_bad_cfg = bigquery.Table("proj-tgt.ds_tgt.orders_bad_cfg")
    t_bad_cfg.schema = [bigquery.SchemaField("buyer_email", "STRING")]

    def get_table_cfg_case(ref: str) -> bigquery.Table:
        if ref.endswith(".orders_forbidden"):
            raise api_exceptions.Forbidden("Access Denied: missing bigquery.tables.get")
        if ref.endswith(".orders_ok"):
            return t_ok
        return t_bad_cfg

    mock_client = mock.MagicMock()
    mock_client.get_table.side_effect = get_table_cfg_case
    mock_client._connection.api_request.return_value = {}
    mock_bq_mgr = mock.MagicMock()
    mock_bq_mgr.get_client.return_value = mock_client

    orig_cfg_err = CortexConfigError(
        "Invalid policy expression on orders_bad_cfg",
        hint="Fix the security policy expression.",
    )
    real_resolve = __import__(
        "common.services.security_reconciler", fromlist=["resolve_table_security"]
    ).resolve_table_security

    def resolve_side_effect(**kwargs: object) -> object:
        if kwargs.get("table_name") == "orders_bad_cfg":
            raise orig_cfg_err
        return real_resolve(**kwargs)

    with (
        mock.patch(
            "common.services.security_reconciler.resolve_table_security",
            side_effect=resolve_side_effect,
        ),
        pytest.raises(CortexConfigError) as cfg_exc,
    ):
        SecuritySchemaReconciler(bq_manager=mock_bq_mgr).reconcile_workspace_policy_tags(workspace)

    assert cfg_exc.value.__cause__ is orig_cfg_err
    assert "proj-tgt.ds_tgt.orders_forbidden" in cfg_exc.value.message
    assert "proj-tgt.ds_tgt.orders_bad_cfg" in cfg_exc.value.message
    assert "1 succeeded, 1 patched" in cfg_exc.value.message
    assert cfg_exc.value.hint is not None
    assert "bigquery.tables.get" in cfg_exc.value.hint
    assert "Fix the security policy expression." in cfg_exc.value.hint

    # Prior Forbidden failure is also preserved when a later table fails with an auth error
    auth_err = auth_exceptions.RefreshError("Expired ADC token")
    client_mixed_auth = mock.MagicMock()
    client_mixed_auth.get_table.side_effect = [
        api_exceptions.Forbidden("Access Denied: missing bigquery.tables.get"),
        auth_err,
        t_bad_cfg,
    ]
    bq_mixed_auth = mock.MagicMock()
    bq_mixed_auth.get_client.return_value = client_mixed_auth
    with pytest.raises(CortexGcpError) as mixed_auth_exc:
        SecuritySchemaReconciler(bq_manager=bq_mixed_auth).reconcile_workspace_policy_tags(
            workspace
        )
    assert client_mixed_auth.get_table.call_count == 2
    assert "proj-tgt.ds_tgt.orders_forbidden" in mixed_auth_exc.value.message
    assert "proj-tgt.ds_tgt.orders_ok" in mixed_auth_exc.value.message
    assert mixed_auth_exc.value.hint is not None
    assert "bigquery.tables.get" in mixed_auth_exc.value.hint
    assert "gcloud auth application-default login" in mixed_auth_exc.value.hint

    # When no prior table failed, a standalone CortexConfigError propagates unchanged
    p_single = mock.MagicMock()
    p_single.enabled = True
    p_single.module_id = "mod_orders"
    p_single.module_path = "cortex.generic.products.orders"
    p_single.config = global_cfg.data.modules.products[0]
    p_single.target_dataset = global_cfg.data.datasets[0]
    p_single.effective_table_settings = {
        "orders_bad_cfg": ProductTableItem(materializationType=MaterializationType.TABLE),
    }
    ws_single = mock.MagicMock()
    ws_single.global_config = global_cfg
    ws_single.catalogs = ()
    ws_single.foundations = ()
    ws_single.products = (p_single,)
    client_single = mock.MagicMock()
    client_single.get_table.return_value = t_bad_cfg
    bq_single = mock.MagicMock()
    bq_single.get_client.return_value = client_single
    with (
        mock.patch(
            "common.services.security_reconciler.resolve_table_security",
            side_effect=orig_cfg_err,
        ),
        pytest.raises(CortexConfigError) as single_cfg_exc,
    ):
        SecuritySchemaReconciler(bq_manager=bq_single).reconcile_workspace_policy_tags(ws_single)
    assert single_cfg_exc.value is orig_cfg_err


def test_reconciler_reports_partial_cls_patch_when_rls_fails(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """When CLS policy tags are patched before RLS fails, errors note the partial update."""
    global_cfg = _make_security_global_config(security_enabled=True)
    p_single = mock.MagicMock()
    p_single.enabled = True
    p_single.module_id = "mod_orders"
    p_single.module_path = "cortex.generic.products.orders"
    p_single.config = global_cfg.data.modules.products[0]
    p_single.target_dataset = global_cfg.data.datasets[0]
    p_single.effective_table_settings = {
        "orders_partial": ProductTableItem(materializationType=MaterializationType.TABLE),
    }
    ws_single = mock.MagicMock()
    ws_single.global_config = global_cfg
    ws_single.catalogs = ()
    ws_single.foundations = ()
    ws_single.products = (p_single,)

    # 1. Single-table CLS-succeeds-then-RLS-fails surfaces the partial patch instead of raw error
    t_partial = bigquery.Table("proj-tgt.ds_tgt.orders_partial")
    t_partial.schema = [bigquery.SchemaField("buyer_email", "STRING")]
    client_single = mock.MagicMock()
    client_single.get_table.return_value = t_partial
    client_single.update_table.side_effect = lambda tbl, fields: tbl
    client_single._connection.api_request.side_effect = api_exceptions.Forbidden(
        "Access Denied: missing bigquery.rowAccessPolicies.list"
    )
    bq_single = mock.MagicMock()
    bq_single.get_client.return_value = client_single

    with (
        caplog.at_level(logging.ERROR, logger="common.services.security_reconciler"),
        pytest.raises(CortexGcpError) as single_exc,
    ):
        SecuritySchemaReconciler(bq_manager=bq_single).reconcile_workspace_policy_tags(ws_single)

    assert t_partial.schema[0].to_api_repr()["policyTags"] == {"names": [TAG_PII]}
    assert "0 succeeded, 0 patched, 1 partially patched" in single_exc.value.message
    assert "CLS policy tags already patched; RLS reconciliation failed" in single_exc.value.message
    assert "rowAccessPolicies.list" in single_exc.value.message
    assert any("CLS policy tags already patched" in rec.message for rec in caplog.records)

    # 2. Multi-table batch reports both fully patched and partially patched counts accurately
    p_batch = mock.MagicMock()
    p_batch.enabled = True
    p_batch.module_id = "mod_orders"
    p_batch.module_path = "cortex.generic.products.orders"
    p_batch.config = global_cfg.data.modules.products[0]
    p_batch.target_dataset = global_cfg.data.datasets[0]
    p_batch.effective_table_settings = {
        "orders_ok": ProductTableItem(materializationType=MaterializationType.TABLE),
        "orders_partial": ProductTableItem(materializationType=MaterializationType.TABLE),
    }
    ws_batch = mock.MagicMock()
    ws_batch.global_config = global_cfg
    ws_batch.catalogs = ()
    ws_batch.foundations = ()
    ws_batch.products = (p_batch,)

    t_ok = bigquery.Table("proj-tgt.ds_tgt.orders_ok")
    t_ok.schema = [bigquery.SchemaField("buyer_email", "STRING")]
    t_partial_2 = bigquery.Table("proj-tgt.ds_tgt.orders_partial")
    t_partial_2.schema = [bigquery.SchemaField("buyer_email", "STRING")]
    client_batch = mock.MagicMock()
    client_batch.get_table.side_effect = [t_ok, t_partial_2]
    client_batch.update_table.side_effect = lambda tbl, fields: tbl

    def batch_api_req(*, method: str, path: str, query_params: dict[str, str]) -> dict[str, str]:
        del method, query_params
        if path.endswith("/tables/orders_partial/rowAccessPolicies"):
            raise api_exceptions.Forbidden("Access Denied: missing bigquery.rowAccessPolicies.list")
        return {}

    client_batch._connection.api_request.side_effect = batch_api_req
    bq_batch = mock.MagicMock()
    bq_batch.get_client.return_value = client_batch

    with pytest.raises(CortexGcpError) as batch_exc:
        SecuritySchemaReconciler(bq_manager=bq_batch).reconcile_workspace_policy_tags(ws_batch)

    assert "1 succeeded, 1 patched, 1 partially patched" in batch_exc.value.message
    assert "CLS policy tags already patched; RLS reconciliation failed" in batch_exc.value.message

    # 3. Single-table auth abort during RLS after CLS patch preserves the partial-patch note
    t_auth = bigquery.Table("proj-tgt.ds_tgt.orders_partial")
    t_auth.schema = [bigquery.SchemaField("buyer_email", "STRING")]
    client_auth = mock.MagicMock()
    client_auth.get_table.return_value = t_auth
    client_auth.update_table.side_effect = lambda tbl, fields: tbl
    client_auth._connection.api_request.side_effect = auth_exceptions.RefreshError("Expired token")
    bq_auth = mock.MagicMock()
    bq_auth.get_client.return_value = client_auth

    with pytest.raises(CortexGcpError) as auth_exc:
        SecuritySchemaReconciler(bq_manager=bq_auth).reconcile_workspace_policy_tags(ws_single)

    assert "CLS policy tags already patched; RLS reconciliation failed" in auth_exc.value.message

    # 4. Dry-run partial failure uses dry-run wording
    t_dry = bigquery.Table("proj-tgt.ds_tgt.orders_partial")
    t_dry.schema = [bigquery.SchemaField("buyer_email", "STRING")]
    client_dry = mock.MagicMock()
    client_dry.get_table.return_value = t_dry
    client_dry._connection.api_request.side_effect = api_exceptions.Forbidden(
        "Access Denied: missing bigquery.rowAccessPolicies.list"
    )
    bq_dry = mock.MagicMock()
    bq_dry.get_client.return_value = client_dry

    with pytest.raises(CortexGcpError) as dry_exc:
        SecuritySchemaReconciler(bq_manager=bq_dry).reconcile_workspace_policy_tags(
            ws_single, dry_run=True
        )

    assert "1 would be partially patched" in dry_exc.value.message
    assert "CLS policy tags would be patched; RLS reconciliation failed" in dry_exc.value.message

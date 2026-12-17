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

"""Unit tests for GcpEnvironmentChecker Row- and Column-Level Security preflight."""

from __future__ import annotations

import pathlib
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from common.clients.datacatalog import PolicyTagInfo, TaxonomyInfo
from common.deployers.dataform.deployer import DataformDeployer
from common.deployers.git.deployer import GitDeployer
from common.errors import CortexGcpError
from common.schemas.config_schema import GlobalConfig
from common.services.conversational_analytics.validator import AgentPreFlightValidator
from common.services.gcp_environment_checker import GcpEnvironmentChecker, PreflightScope
from common.services.gemini.validator import GeminiPreFlightValidator
from common.services.workspace_resolver import WorkspaceResolver

TAG_URI_1 = "projects/tax-proj/locations/us/taxonomies/111/policyTags/222"
TAG_CANON_1 = "projects/999999999/locations/us/taxonomies/111/policyTags/222"
TAX_CANON_1 = "projects/999999999/locations/us/taxonomies/111"


def _build_config(
    *,
    security: dict[str, Any] | None,
    service_account: str | None = "df-sa@df-proj.iam.gserviceaccount.com",
) -> GlobalConfig:
    target_settings: dict[str, Any] = {
        "repositoryProjectId": "df-proj",
        "repositoryRegion": "us-central1",
        "repositoryName": "cortex-repo",
        "workspaceName": "dev-ws",
    }
    if service_account is not None:
        target_settings["serviceAccount"] = service_account

    payload: dict[str, Any] = {
        "buildEnvironment": {"buildProjectId": "build-proj"},
        "data": {
            "bigQueryLocation": "US",
            "datasets": [
                {"id": "src_ds", "projectId": "src-proj", "datasetId": "raw_sap"},
                {"id": "fnd_ds", "projectId": "fnd-proj", "datasetId": "cdc_sap"},
                {"id": "prd_ds", "projectId": "prd-proj", "datasetId": "rep_sap"},
                {"id": "ent_ds", "projectId": "sec-proj", "datasetId": "entitlements"},
            ],
            "modules": {
                "foundation": [
                    {
                        "enabled": True,
                        "moduleId": "sap_fnd",
                        "modulePath": "cortex.sap.foundations.sap",
                        "dataSourceId": "src_ds",
                        "dataTargetId": "fnd_ds",
                        "moduleSettings": {"sapVersion": "s4", "mandt": "100"},
                        "inlineTableSettings": {
                            "common": [
                                {
                                    "source": {
                                        "tableName": "vbak",
                                        "sapTableName": "VBAK",
                                        "isCdc": True,
                                    },
                                    "target": {
                                        "tableName": "vbak",
                                        "security": {
                                            "columnTags": {
                                                "smtp_addr": {
                                                    "policyTag": "pii_email",
                                                }
                                            },
                                            "rowAccessPolicies": [
                                                {
                                                    "name": "vkorg_rls",
                                                    "grantees": ["group:sales@example.com"],
                                                    "filterPredicate": (
                                                        "vkorg IN (SELECT vkorg FROM "
                                                        "${ref('ent_ds', 'user_orgs')})"
                                                    ),
                                                }
                                            ],
                                        },
                                    },
                                }
                            ]
                        },
                    }
                ],
                "product": [
                    {
                        "enabled": True,
                        "moduleId": "sales_orders",
                        "modulePath": "cortex.sap.products.sales_orders",
                        "dataTargetId": "prd_ds",
                        "dependencyBindings": {"sap_foundation": "sap_fnd"},
                    }
                ],
            },
        },
        "deployment": {
            "targets": [
                {
                    "enabled": True,
                    "type": "dataform",
                    "targetSettings": target_settings,
                }
            ]
        },
    }
    if security is not None:
        payload["data"]["security"] = security
    return GlobalConfig.model_validate(payload)


def test_security_disabled_skips_security_apis_and_rpcs() -> None:
    cfg = _build_config(
        security={
            "enabled": False,
            "policyTags": {"pii_email": TAG_URI_1},
        }
    )
    dc = MagicMock()
    checker = GcpEnvironmentChecker(cfg, datacatalog_client=dc)
    apis = checker._get_required_apis()
    for proj_apis in apis.values():
        assert "datacatalog.googleapis.com" not in proj_apis

    assert checker.validate_security() is True
    dc.get_policy_tag.assert_not_called()


def test_required_apis_and_security_preflight_happy_path(tmp_path: pathlib.Path) -> None:
    cfg = _build_config(
        security={
            "enabled": True,
            "policyTags": {"pii_email": TAG_URI_1, "unused_tag": TAG_URI_1.replace("222", "999")},
        }
    )
    ws = WorkspaceResolver.resolve(cfg, config_dir=tmp_path)
    dc = MagicMock()
    dc.get_policy_tag.return_value = PolicyTagInfo(
        name=TAG_CANON_1,
        display_name="PII Email",
        taxonomy_name=TAX_CANON_1,
        project="999999999",
        location="us",
        configured_uri=TAG_URI_1,
    )
    dc.get_taxonomy.return_value = TaxonomyInfo(
        name=TAX_CANON_1,
        display_name="Security Taxonomy",
        fine_grained_access_enabled=True,
    )

    su = MagicMock()
    su.is_api_enabled.return_value = True
    checker = GcpEnvironmentChecker(
        ws.global_config,
        service_usage_client=su,
        datacatalog_client=dc,
        workspace=ws,
    )

    # BUILD_INPUTS must NOT require datacatalog.googleapis.com
    for proj_apis in checker._get_required_apis(scope=PreflightScope.BUILD_INPUTS).values():
        assert "datacatalog.googleapis.com" not in proj_apis

    # DEPLOYMENT_TARGETS and ALL include datacatalog.googleapis.com on tag + target projects
    for scope in (PreflightScope.DEPLOYMENT_TARGETS, PreflightScope.ALL):
        target_apis = checker._get_required_apis(scope=scope)
        assert "datacatalog.googleapis.com" in target_apis["tax-proj"]
        assert "datacatalog.googleapis.com" in target_apis["fnd-proj"]

    assert checker.validate_security() is True
    called_su = {(c.args[0], c.args[1]) for c in su.is_api_enabled.call_args_list}
    assert ("tax-proj", "datacatalog.googleapis.com") in called_su
    assert ("fnd-proj", "datacatalog.googleapis.com") in called_su
    dc.get_policy_tag.assert_called_once_with(TAG_URI_1)
    dc.get_taxonomy.assert_called_once_with(TAX_CANON_1)


def test_build_inputs_does_not_call_datacatalog(tmp_path: pathlib.Path) -> None:
    cfg = _build_config(security={"enabled": True, "policyTags": {"pii_email": TAG_URI_1}})
    ws = WorkspaceResolver.resolve(cfg, config_dir=tmp_path)
    dc = MagicMock()
    su = MagicMock()
    su.is_api_enabled.return_value = True
    bq = MagicMock()
    bq.dataset_exists.return_value = True
    bq.get_dataset.return_value = MagicMock(location="US")
    bq.is_dataset_in_location.return_value = True

    checker = GcpEnvironmentChecker(
        ws.global_config,
        service_usage_client=su,
        bq_manager=bq,
        datacatalog_client=dc,
        workspace=ws,
    )
    assert checker.validate_build_inputs() is True
    dc.get_policy_tag.assert_not_called()


def test_policy_tag_not_found_and_location_mismatch_raise(tmp_path: pathlib.Path) -> None:
    cfg = _build_config(security={"enabled": True, "policyTags": {"pii_email": TAG_URI_1}})
    ws = WorkspaceResolver.resolve(cfg, config_dir=tmp_path)
    dc = MagicMock()
    dc.get_policy_tag.return_value = None
    su = MagicMock()
    su.is_api_enabled.return_value = True
    checker = GcpEnvironmentChecker(
        ws.global_config,
        service_usage_client=su,
        datacatalog_client=dc,
        workspace=ws,
    )
    with pytest.raises(CortexGcpError, match="does not exist"):
        checker.validate_security()

    dc.get_policy_tag.return_value = PolicyTagInfo(
        name=TAG_CANON_1,
        display_name="PII Email",
        taxonomy_name=TAX_CANON_1,
        project="999999999",
        location="eu",
        configured_uri=TAG_URI_1,
    )
    with pytest.raises(CortexGcpError, match="location 'eu'"):
        checker.validate_security()

    # Taxonomy without FINE_GRAINED_ACCESS_CONTROL fails preflight closed
    dc.get_policy_tag.return_value = PolicyTagInfo(
        name=TAG_CANON_1,
        display_name="PII Email",
        taxonomy_name=TAX_CANON_1,
        project="999999999",
        location="us",
        configured_uri=TAG_URI_1,
    )
    dc.get_taxonomy.return_value = TaxonomyInfo(
        name=TAX_CANON_1,
        display_name="Classification Only",
        fine_grained_access_enabled=False,
    )
    with pytest.raises(CortexGcpError, match="FINE_GRAINED_ACCESS_CONTROL"):
        checker.validate_security()


def test_dataform_deployer_preflight_validates_policy_tags_and_git_deployer_skips(
    tmp_path: pathlib.Path,
) -> None:
    cfg = _build_config(security={"enabled": True, "policyTags": {"pii_email": TAG_URI_1}})
    ws = WorkspaceResolver.resolve(cfg, config_dir=tmp_path)
    assert ws.global_config.deployment is not None
    df_target = ws.global_config.deployment.targets[0]

    # GitDeployer.preflight makes zero DataCatalogClient calls
    with patch("common.services.gcp_environment_checker.DataCatalogClient") as mock_dc_cls:
        git_deployer = GitDeployer()
        git_cfg = GlobalConfig.model_validate(
            {
                **cfg.model_dump(by_alias=True),
                "deployment": {
                    "targets": [
                        {
                            "enabled": True,
                            "type": "git",
                            "targetSettings": {
                                "repositoryUrl": "https://example.com/repo.git",
                                "branch": "main",
                            },
                        }
                    ]
                },
            }
        )
        assert git_cfg.deployment is not None
        git_target = git_cfg.deployment.targets[0]
        git_deployer.preflight(ws, [git_target])
        mock_dc_cls.assert_not_called()

    # DataformDeployer.preflight runs validate_deployment_targets() -> validate_security()
    with (
        patch("common.deployers.dataform.deployer.DataformClient"),
        patch("common.services.gcp_environment_checker.ServiceUsageClient") as mock_su_cls,
        patch("common.services.gcp_environment_checker.BigQueryManager") as mock_bq_cls,
        patch("common.services.gcp_environment_checker.DataCatalogClient") as mock_dc_cls,
    ):
        mock_su_cls.return_value.is_api_enabled.return_value = True
        mock_bq_cls.return_value.dataset_exists.return_value = True
        mock_bq_cls.return_value.get_dataset.return_value = MagicMock(location="US")
        mock_bq_cls.return_value.is_dataset_in_location.return_value = True
        mock_dc_cls.return_value.get_policy_tag.return_value = None

        df_deployer = DataformDeployer()
        with pytest.raises(CortexGcpError, match="does not exist"):
            df_deployer.preflight(ws, [df_target])
        mock_dc_cls.return_value.get_policy_tag.assert_called_once_with(TAG_URI_1)


def test_agent_and_gemini_validators_do_not_require_datacatalog_api(
    tmp_path: pathlib.Path,
) -> None:
    cfg = _build_config(security={"enabled": True, "policyTags": {"pii_email": TAG_URI_1}})
    ws = WorkspaceResolver.resolve(cfg, config_dir=tmp_path)

    ctx_builder = MagicMock()
    ctx_builder.build_project_id = "build-proj"
    ctx_builder.location = "us"
    agent_validator = AgentPreFlightValidator(
        workspace=ws,
        bq_manager=MagicMock(),
        context_builder=ctx_builder,
        ca_client=MagicMock(),
    )
    agent_su = MagicMock()
    agent_su.is_api_enabled.return_value = True
    agent_validator._env_checker._service_usage_client = agent_su
    assert agent_validator.validate_all(enabled_agents=()) is True
    for c in agent_su.is_api_enabled.call_args_list:
        assert c.args[1] != "datacatalog.googleapis.com"

    gemini_validator = GeminiPreFlightValidator(
        workspace=ws,
        gemini_client=MagicMock(),
        ca_client=MagicMock(),
    )
    gemini_su = MagicMock()
    gemini_su.is_api_enabled.return_value = True
    gemini_validator._env_checker._service_usage_client = gemini_su
    assert gemini_validator.validate_all(enabled_agents=()) == {}
    for c in gemini_su.is_api_enabled.call_args_list:
        assert c.args[1] != "datacatalog.googleapis.com"


def test_preflight_checks_assertion_and_source_alias_retained_foundation_tables(
    tmp_path: pathlib.Path,
) -> None:
    """Assertion-retained and source-alias foundation tables are persisted in required_tables."""
    tag_assertion_uri = "projects/tax-proj/locations/us/taxonomies/111/policyTags/333"
    tag_alias_uri = "projects/tax-proj/locations/us/taxonomies/111/policyTags/444"
    cfg = _build_config(
        security={
            "enabled": True,
            "policyTags": {
                "pii_email": TAG_URI_1,
                "tag_assertion": tag_assertion_uri,
                "tag_alias": tag_alias_uri,
            },
        }
    )
    prod_cfg = cfg.data.modules.product[0]
    prod_cfg.module_path = "cortex.sap.products.sales_documents"
    prod_cfg.dependency_bindings = {"sapModule": "sap_fnd"}
    fnd_cfg = cfg.data.modules.foundation[0]
    assert isinstance(fnd_cfg.inline_table_settings, dict)
    fnd_cfg.inline_table_settings["common"].extend(
        [
            {
                "source": {"tableName": "vbap", "sapTableName": "VBAP", "isCdc": True},
                "target": {
                    "tableName": "vbap",
                    "assertions": {
                        "standardRules": [
                            {
                                "name": "fk_parent",
                                "ruleType": "foreign_key",
                                "columns": ["vbeln"],
                                "parentTable": "z_parent",
                                "parentColumns": ["vbeln"],
                            }
                        ]
                    },
                },
            },
            {
                "source": {"tableName": "z_parent", "sapTableName": "Z_PARENT", "isCdc": True},
                "target": {
                    "tableName": "z_parent",
                    "security": {
                        "columnTags": {"secret_col": {"policyTag": "tag_assertion"}},
                    },
                },
            },
            {
                "source": {"tableName": "vbpa", "sapTableName": "VBPA", "isCdc": True},
                "target": {
                    "tableName": "z_vbpa_target",
                    "security": {
                        "columnTags": {"alias_col": {"policyTag": "tag_alias"}},
                    },
                },
            },
        ]
    )
    ws = WorkspaceResolver.resolve(cfg, config_dir=tmp_path)
    assert not ws.resolution_errors, f"Unexpected errors: {ws.resolution_errors}"
    f_node = ws.foundations[0]
    assert f_node.required_tables is not None
    assert "z_parent" in f_node.required_tables
    assert "z_vbpa_target" in f_node.required_tables

    checker = GcpEnvironmentChecker(cfg, workspace=ws)
    plan = checker._collect_security_preflight_plan()
    assert plan.policy_tag_uris == {TAG_URI_1, tag_assertion_uri, tag_alias_uri}


def test_validate_security_include_target_bigquery_apis_skips_lakehouse_catalogs(
    tmp_path: pathlib.Path,
) -> None:
    cfg_dict = _build_config(
        security={"enabled": True, "policyTags": {"pii_email": TAG_URI_1}}
    ).model_dump(by_alias=True)
    cfg_dict["data"]["modules"]["catalogs"] = [
        {
            "id": "lh_cat",
            "type": "lakehouse_delta_share",
            "enabled": True,
            "connectionSettings": {
                "catalogId": "sap_cat",
                "projectId": "cat-proj",
                "location": "us",
                "shares": [{"shareId": "share_a"}],
            },
        }
    ]
    cfg = GlobalConfig.model_validate(cfg_dict)
    ws = WorkspaceResolver.resolve(cfg, config_dir=tmp_path)

    su = MagicMock()
    su.is_api_enabled.return_value = True
    dc = MagicMock()
    dc.get_policy_tag.return_value = PolicyTagInfo(
        name=TAG_CANON_1,
        display_name="PII Email",
        taxonomy_name=TAX_CANON_1,
        project="999999999",
        location="us",
        configured_uri=TAG_URI_1,
    )
    dc.get_taxonomy.return_value = TaxonomyInfo(
        name=TAX_CANON_1,
        display_name="Security Taxonomy",
        fine_grained_access_enabled=True,
    )

    checker = GcpEnvironmentChecker(
        ws.global_config,
        service_usage_client=su,
        datacatalog_client=dc,
        workspace=ws,
    )
    assert checker.validate_security(include_target_bigquery_apis=True) is True

    api_calls = [(c.args[0], c.args[1]) for c in su.is_api_enabled.call_args_list]
    assert set(api_calls) == {
        ("fnd-proj", "bigquery.googleapis.com"),
        ("prd-proj", "bigquery.googleapis.com"),
        ("fnd-proj", "datacatalog.googleapis.com"),
        ("tax-proj", "datacatalog.googleapis.com"),
    }
    assert len(api_calls) == len(set(api_calls))
    assert all(proj != "cat-proj" for proj, _ in api_calls)


def test_preflight_retains_template_assertion_and_source_alias_without_preexpanded_required_tables(
    tmp_path: pathlib.Path,
) -> None:
    """Preflight matches template-file assertion parents and source aliases even unexpanded."""
    import dataclasses

    tag_assertion_uri = "projects/tax-proj/locations/us/taxonomies/111/policyTags/333"
    tag_alias_uri = "projects/tax-proj/locations/us/taxonomies/111/policyTags/444"
    tag_unused_uri = "projects/tax-proj/locations/us/taxonomies/111/policyTags/555"

    tpl_dir = tmp_path / "assertions"
    tpl_dir.mkdir(parents=True, exist_ok=True)
    (tpl_dir / "check_parent.sql").write_text(
        'SELECT * FROM ${self()} LEFT JOIN ${ref("z_parent")} ON 1=1 WHERE z_parent.vbeln IS NULL',
        encoding="utf-8",
    )

    cfg = _build_config(
        security={
            "enabled": True,
            "policyTags": {
                "pii_email": TAG_URI_1,
                "tag_assertion": tag_assertion_uri,
                "tag_alias": tag_alias_uri,
                "tag_unused": tag_unused_uri,
            },
        }
    )
    prod_cfg = cfg.data.modules.product[0]
    prod_cfg.module_path = "cortex.sap.products.sales_documents"
    prod_cfg.dependency_bindings = {"sapModule": "sap_fnd"}
    fnd_cfg = cfg.data.modules.foundation[0]
    assert isinstance(fnd_cfg.inline_table_settings, dict)
    fnd_cfg.inline_table_settings["common"].extend(
        [
            {
                "source": {"tableName": "vbap", "sapTableName": "VBAP", "isCdc": True},
                "target": {
                    "tableName": "vbap",
                    "assertions": {
                        "customRules": [
                            {
                                "name": "fk_parent_tpl",
                                "templateFile": "assertions/check_parent.sql",
                            }
                        ]
                    },
                },
            },
            {
                "source": {"tableName": "z_parent", "sapTableName": "Z_PARENT", "isCdc": True},
                "target": {
                    "tableName": "z_parent",
                    "security": {
                        "columnTags": {"secret_col": {"policyTag": "tag_assertion"}},
                    },
                },
            },
            {
                "source": {"tableName": "vbpa", "sapTableName": "VBPA", "isCdc": True},
                "target": {
                    "tableName": "z_vbpa_target",
                    "security": {
                        "columnTags": {"alias_col": {"policyTag": "tag_alias"}},
                    },
                },
            },
            {
                "source": {"tableName": "z_unused", "sapTableName": "Z_UNUSED", "isCdc": True},
                "target": {
                    "tableName": "z_unused",
                    "security": {
                        "columnTags": {"unused_col": {"policyTag": "tag_unused"}},
                    },
                },
            },
        ]
    )
    ws = WorkspaceResolver.resolve(cfg, config_dir=tmp_path)
    assert not ws.resolution_errors, f"Unexpected errors: {ws.resolution_errors}"

    # 1. Resolved workspace with populated active_table_items
    resolved_plan = GcpEnvironmentChecker(cfg, workspace=ws)._collect_security_preflight_plan()
    assert resolved_plan.policy_tag_uris == {TAG_URI_1, tag_assertion_uri, tag_alias_uri}

    # 2. Unexpanded required_tables (source alias 'vbpa' + 'vbap') with active_table_items=None
    f_unexpanded = dataclasses.replace(
        ws.foundations[0],
        required_tables=frozenset({"vbak", "vbap", "vbpa"}),
    )
    assert f_unexpanded.active_table_items is None
    ws_unexpanded = dataclasses.replace(ws, foundations=(f_unexpanded,))
    fallback_plan = GcpEnvironmentChecker(
        cfg, workspace=ws_unexpanded
    )._collect_security_preflight_plan()
    assert fallback_plan.policy_tag_uris == {TAG_URI_1, tag_assertion_uri, tag_alias_uri}


def test_preflight_skips_default_view_product_builder_tables_without_materialization_map(
    tmp_path: pathlib.Path,
) -> None:
    """Preflight uses canonical product materialization resolution even with empty map."""
    import dataclasses
    from types import MappingProxyType
    from typing import ClassVar

    import yaml

    from common.builders.flat_product_builder import FlatProductBuilder
    from common.schemas.enums import MaterializationType
    from common.services.builder_resolver import PluginOverrides

    class _ViewDefaultBuilder(FlatProductBuilder):
        plugin_id = "preflight_view_default"
        default_materialization_type: ClassVar[MaterializationType | None] = (
            MaterializationType.VIEW
        )

    ns_root = tmp_path / "pf_view_ns"
    mod_dir = ns_root / "products" / "views_only"
    mod_dir.mkdir(parents=True, exist_ok=True)
    (mod_dir / "manifest.yaml").write_text(
        yaml.safe_dump({"category": "consumption_product", "builder": "preflight_view_default"}),
        encoding="utf-8",
    )

    cfg = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [{"name": "pf_view_ns", "path": str(ns_root)}],
                "datasets": [{"id": "prd_ds", "projectId": "prd-proj", "datasetId": "rep_ds"}],
                "security": {
                    "enabled": True,
                    "policyTags": {"pii_email": TAG_URI_1},
                    "domainRules": [
                        {
                            "name": "view_only_rule",
                            "moduleIds": ["views_only_prod"],
                            "columnTags": [{"matchExact": ["email"], "policyTag": "pii_email"}],
                        }
                    ],
                },
                "modules": {
                    "products": [
                        {
                            "moduleId": "views_only_prod",
                            "modulePath": "pf_view_ns.products.views_only",
                            "dataTargetId": "prd_ds",
                            "inlineTableSettings": {
                                "implicit_view": {"enabled": True},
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
            builders=MappingProxyType({"preflight_view_default": _ViewDefaultBuilder})
        ),
    )
    assert not ws.resolution_errors, ws.resolution_errors

    # Even with empty table_materializations, _collect_product_items_security skips implicit views
    p_no_map = dataclasses.replace(ws.products[0], table_materializations={})
    ws_no_map = dataclasses.replace(ws, products=(p_no_map,))
    plan = GcpEnvironmentChecker(cfg, workspace=ws_no_map)._collect_security_preflight_plan()
    assert plan.policy_tag_uris == set()
    assert plan.cls_target_projects == set()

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

"""Unit tests for the 3-tier Row- and Column-Level Security resolver and SQL syntax validator."""

from __future__ import annotations

import logging
import pathlib
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError

from common.builders.context import SecurityBuildContext, Source
from common.builders.flat_product_builder import FlatProductBuilder
from common.builders.foundation_builder import FoundationBuilder
from common.builders.security_resolver import (
    SecurityResolutionResult,
    SecurityResolutionTracker,
    resolve_pipeline_service_accounts,
    resolve_predicate_refs,
    resolve_table_security,
)
from common.errors import CortexConfigError
from common.schemas import annotation_schema, config_schema, table_settings_schema
from common.schemas.enums import MaterializationType, ModuleCategory
from common.schemas.manifest_schema import ManifestConfig
from common.schemas.security_schema import TableSecurityConfig
from common.schemas.workspace_schema import (
    ResolvedCatalog,
    ResolvedFoundationModule,
    ResolvedProductModule,
    ResolvedWorkspace,
)

TAG_EMAIL_URI = "projects/sec-proj/locations/us/taxonomies/111/policyTags/222"
TAG_REV_URI = "projects/sec-proj/locations/us/taxonomies/111/policyTags/333"
TAG_ALT_URI = "projects/sec-proj/locations/us/taxonomies/111/policyTags/444"
PIPELINE_SA = "df-exec@target-proj.iam.gserviceaccount.com"


class _InlineFoundationSettings:
    """Lightweight FoundationTableSettingsProtocol adapter for unit test fixtures."""

    def __init__(self, raw: dict[str, Any] | list[Any] | None) -> None:
        self._raw = raw

    def get_table_items(self, version: str | None = None) -> list[Any]:
        del version
        return []

    def get_enabled_tables(
        self,
        version: str | None = None,
        *,
        lowercase: bool = True,
        include_source_aliases: bool = True,
    ) -> set[str]:
        items: list[dict[str, Any]] = []
        if isinstance(self._raw, list):
            items.extend(self._raw)
        elif isinstance(self._raw, dict):
            items.extend(self._raw.get("common") or [])
            if version and version != "common":
                items.extend(self._raw.get(version) or [])
            elif version is None:
                for k, v in self._raw.items():
                    if k != "common" and isinstance(v, list):
                        items.extend(v)
        names: set[str] = set()
        for entry in items:
            tgt = (entry.get("target") or {}).get("tableName")
            src = (entry.get("source") or {}).get("tableName")
            val = tgt or src
            if val:
                names.add(val.lower() if lowercase else val)
            if include_source_aliases and src:
                names.add(src.lower() if lowercase else src)
        return names


def _make_global_config(
    *,
    security: dict[str, Any] | None = None,
    extra_datasets: list[dict[str, str]] | None = None,
    extra_foundations: list[dict[str, Any]] | None = None,
    extra_products: list[dict[str, Any]] | None = None,
    extra_catalogs: list[dict[str, Any]] | None = None,
    deployment: dict[str, Any] | None = None,
) -> config_schema.GlobalConfig:
    datasets = [
        {"id": "sap_raw", "projectId": "raw-proj", "datasetId": "sap_cdc_raw"},
        {"id": "sap_cdc", "projectId": "target-proj", "datasetId": "sap_cdc_processed"},
        {"id": "sap_reporting", "projectId": "target-proj", "datasetId": "sap_reporting_ds"},
        {"id": "sec_ds", "projectId": "sec-proj", "datasetId": "entitlements_ds"},
        *(extra_datasets or []),
    ]
    foundations = [
        {
            "enabled": True,
            "moduleId": "sap_fnd",
            "modulePath": "cortex.sap.foundations.sap",
            "dataSourceId": "sap_raw",
            "dataTargetId": "sap_cdc",
            "moduleSettings": {"sapVersion": "s4", "mandt": "100"},
            "inlineTableSettings": {
                "common": [
                    {
                        "source": {"tableName": "vbak", "sapTableName": "VBAK", "isCdc": True},
                        "target": {"tableName": "vbak"},
                    },
                    {
                        "source": {
                            "tableName": "z_user_orgs",
                            "sapTableName": "Z_USER_ORGS",
                            "isCdc": False,
                        },
                        "target": {"tableName": "z_user_orgs"},
                    },
                ]
            },
        },
        *(extra_foundations or []),
    ]
    products = [
        {
            "enabled": True,
            "moduleId": "sales_orders",
            "modulePath": "cortex.sap.products.sales_orders",
            "dataTargetId": "sap_reporting",
            "dependencyBindings": {"sap_foundation": "sap_fnd"},
            "inlineTableSettings": {
                "s4": {
                    "sales_orders": {"enabled": True, "materializationType": "table"},
                    "helper_view": {"enabled": True, "materializationType": "view"},
                }
            },
        },
        *(extra_products or []),
    ]
    payload: dict[str, Any] = {
        "data": {
            "bigQueryLocation": "US",
            "datasets": datasets,
            "modules": {
                "foundation": foundations,
                "product": products,
                "catalogs": extra_catalogs or [],
            },
        }
    }
    if security is not None:
        payload["data"]["security"] = security
    if deployment is not None:
        payload["deployment"] = deployment

    return config_schema.GlobalConfig.model_validate(payload)


def _make_test_workspace(cfg: config_schema.GlobalConfig) -> ResolvedWorkspace:
    """Constructs a ResolvedWorkspace IR matching ``cfg`` for unit tests."""
    datasets_map = {d.id: d for d in cfg.data.datasets}
    ns_roots = {"cortex": pathlib.Path("/tmp/cortex")}

    f_nodes: list[ResolvedFoundationModule] = []
    for f_mod in cfg.data.modules.foundation:
        sap_ver = (f_mod.module_settings or {}).get("sapVersion")
        f_nodes.append(
            ResolvedFoundationModule(
                module_id=f_mod.module_id,
                module_path=f_mod.module_path,
                namespace=f_mod.namespace or "cortex",
                enabled=f_mod.enabled,
                category=ModuleCategory.FOUNDATION,
                manifest=ManifestConfig(category=ModuleCategory.FOUNDATION),
                module_dir=pathlib.Path(f"/tmp/{f_mod.module_id}"),
                namespace_root=ns_roots["cortex"],
                definitions_dir=f"definitions/{f_mod.module_id}",
                builder_cls=FoundationBuilder,  # type: ignore[arg-type]
                module_settings=f_mod.module_settings,
                table_settings=_InlineFoundationSettings(f_mod.inline_table_settings),  # type: ignore[arg-type]
                table_settings_file=None,
                domain_variants={"sap_version": frozenset({sap_ver})} if sap_ver else {},
                resolved_dependencies={},
                config=f_mod,
                source_dataset=datasets_map[f_mod.data_source_id],
                target_dataset=(
                    datasets_map[f_mod.data_target_id] if f_mod.data_target_id else None
                ),
                external=f_mod.external,
            )
        )

    p_nodes: list[ResolvedProductModule] = []
    for p_mod in cfg.data.modules.product:
        raw_its = p_mod.inline_table_settings or {}
        if isinstance(raw_its, dict) and any(k in raw_its for k in ("ecc", "s4", "common")):
            p_ts: Any = table_settings_schema.VersionedProductTableSettings.model_validate(raw_its)
            dom_vars: dict[str, frozenset[str]] = {"sap_version": frozenset({"s4"})}
            fallback_ver: str | None = "s4"
        else:
            p_ts = table_settings_schema.GenericProductTableSettings.model_validate(
                raw_its if isinstance(raw_its, dict) else {}
            )
            dom_vars = {}
            fallback_ver = None

        p_nodes.append(
            ResolvedProductModule(
                module_id=p_mod.module_id,
                module_path=p_mod.module_path,
                namespace=p_mod.namespace or "cortex",
                enabled=p_mod.enabled,
                category=ModuleCategory.FOUNDATIONAL_PRODUCT,
                manifest=ManifestConfig(category=ModuleCategory.FOUNDATIONAL_PRODUCT),
                module_dir=pathlib.Path(f"/tmp/{p_mod.module_id}"),
                namespace_root=ns_roots["cortex"],
                definitions_dir=f"definitions/{p_mod.module_id}",
                builder_cls=FlatProductBuilder,  # type: ignore[arg-type]
                module_settings=p_mod.module_settings,
                table_settings=p_ts,
                table_settings_file=None,
                domain_variants=dom_vars,
                resolved_dependencies={},
                _fallback_active_variant=fallback_ver,
                config=p_mod,
                target_dataset=datasets_map[p_mod.data_target_id],
            )
        )

    c_nodes = tuple(
        ResolvedCatalog(
            id=cat.id,
            catalog_type=cat.type,
            enabled=cat.enabled,
            config=cat,
            builder_cls=object,
        )
        for cat in cfg.data.modules.catalogs
    )

    return ResolvedWorkspace(
        global_config=cfg,
        config_dir=pathlib.Path("/tmp/config"),
        workspace_root=pathlib.Path("/tmp"),
        namespace_roots=ns_roots,
        datasets=datasets_map,
        catalogs=tuple(c for c in c_nodes if c.enabled),
        all_catalogs=c_nodes,
        foundations=tuple(f for f in f_nodes if f.enabled),
        all_foundations=tuple(f_nodes),
        products=tuple(p for p in p_nodes if p.enabled),
        all_products=tuple(p_nodes),
        agents=(),
        all_agents=(),
        build_stages=(),
    )


def test_unknown_materialization_type_raises_when_security_is_in_scope() -> None:
    cfg = _make_global_config(
        security={
            "enabled": True,
            "policyTags": {"pii_email": TAG_EMAIL_URI},
            "domainRules": [
                {
                    "name": "sap_cls",
                    "modulePaths": ["cortex.sap.*"],
                    "columnTags": [{"policyTag": "pii_email", "matchExact": ["smtp_addr"]}],
                }
            ],
        }
    )
    p_mod = cfg.data.modules.product[0]

    # When materialization_type is None and Tier 2 or Tier 3 security applies, fail closed.
    with pytest.raises(CortexConfigError, match="is not declared in table settings"):
        resolve_table_security(
            module_id="sales_orders",
            module_config=p_mod,
            global_config=cfg,
            table_name="mystery_model",
            columns=["smtp_addr"],
            materialization_type=None,
        )

    # When no Tier 2 or Tier 3 security applies, returns None without error.
    cfg_no_rules = _make_global_config(
        security={"enabled": True, "policyTags": {"pii_email": TAG_EMAIL_URI}}
    )
    assert (
        resolve_table_security(
            module_id="sales_orders",
            module_config=cfg_no_rules.data.modules.product[0],
            global_config=cfg_no_rules,
            table_name="mystery_model",
            columns=["smtp_addr"],
            materialization_type=None,
        )
        is None
    )


def test_cls_three_tier_precedence_opt_out_and_unannotated_passthrough(
    caplog: pytest.LogCaptureFixture,
) -> None:
    cfg = _make_global_config(
        security={
            "enabled": True,
            "pipelineServiceAccount": PIPELINE_SA,
            "policyTags": {
                "pii_email": TAG_EMAIL_URI,
                "fin_rev": TAG_REV_URI,
                "alt_tag": TAG_ALT_URI,
            },
            "domainRules": [
                {
                    "name": "sap_cls",
                    "modulePaths": ["cortex.sap.*"],
                    "columnTags": [
                        {
                            "policyTag": "pii_email",
                            "matchExact": ["smtp_addr"],
                            "matchSuffix": ["_email"],
                            "allowTableOverride": True,
                        },
                        {
                            "policyTag": "fin_rev",
                            "enabled": False,
                            "matchExact": ["netwr"],
                        },
                    ],
                }
            ],
        }
    )
    f_mod = cfg.data.modules.foundation[0]
    p_mod = cfg.data.modules.product[0]
    tracker = SecurityResolutionTracker()

    # Tier 3 overrides buyer_email -> None (opt-out) and kbetr -> alt_tag
    t3 = TableSecurityConfig.model_validate(
        {
            "columnTags": {
                "buyer_email": {"policyTag": None},
                "kbetr": {"policyTag": "alt_tag"},
            }
        }
    )
    resolved = resolve_table_security(
        module_id="sap_fnd",
        module_config=f_mod,
        global_config=cfg,
        table_name="vbak",
        columns=["MANDT", "SMTP_ADDR", "buyer_email", "NETWR", "KBETR"],
        table_security=t3,
        tracker=tracker,
    )
    assert isinstance(resolved, SecurityResolutionResult)
    assert resolved.to_table_config_dict() == {
        "columnTags": {
            "SMTP_ADDR": TAG_EMAIL_URI,
            "KBETR": TAG_ALT_URI,
        },
        "clearedColumnTags": ["buyer_email", "NETWR"],
    }
    tracker.validate_tier2_matches(cfg)

    # Un-annotated product model (columns=None) warns, skips Tier 2 selectors, passes Tier 3
    with caplog.at_level(logging.WARNING):
        unannotated_res = resolve_table_security(
            module_id="sales_orders",
            module_config=p_mod,
            global_config=cfg,
            table_name="custom_unannotated",
            columns=None,
            materialization_type="table",
            table_security=TableSecurityConfig.model_validate(
                {"columnTags": {"custom_col": {"policyTag": "alt_tag"}}}
            ),
        )
    assert unannotated_res is not None
    assert unannotated_res.to_table_config_dict() == {"columnTags": {"custom_col": TAG_ALT_URI}}
    assert "no column metadata (columns=None)" in caplog.text

    # Coarse table-level opt-out succeeds when matching Tier 2 rule has allowTableOverride=True
    disabled_table_res = resolve_table_security(
        module_id="sap_fnd",
        module_config=f_mod,
        global_config=cfg,
        table_name="vbak",
        columns=["MANDT", "SMTP_ADDR"],
        table_security=TableSecurityConfig.model_validate({"enabled": False}),
    )
    assert disabled_table_res is not None
    assert disabled_table_res.enabled is False
    assert disabled_table_res.to_table_config_dict() == {
        "enabled": False,
        "clearedColumnTags": ["MANDT", "SMTP_ADDR"],
    }


def test_cls_conflicting_tier2_rules_missing_column_and_tier3_disambiguation() -> None:
    cfg = _make_global_config(
        security={
            "enabled": True,
            "policyTags": {"tag_a": TAG_EMAIL_URI, "tag_b": TAG_REV_URI},
            "domainRules": [
                {
                    "name": "rule_a",
                    "modulePaths": ["cortex.sap.*"],
                    "columnTags": [
                        {
                            "policyTag": "tag_a",
                            "matchExact": ["smtp_addr"],
                            "allowTableOverride": True,
                        }
                    ],
                },
                {
                    "name": "rule_b",
                    "moduleIds": ["sap_fnd"],
                    "columnTags": [
                        {
                            "policyTag": "tag_b",
                            "matchSuffix": ["_addr"],
                            "allowTableOverride": True,
                        }
                    ],
                },
            ],
        }
    )
    f_mod = cfg.data.modules.foundation[0]
    with pytest.raises(CortexConfigError, match="Conflicting Tier 2 columnTags"):
        resolve_table_security(
            module_id="sap_fnd",
            module_config=f_mod,
            global_config=cfg,
            table_name="vbak",
            columns=["smtp_addr"],
        )

    # Disambiguating via Tier 3 succeeds when allowTableOverride=True
    resolved = resolve_table_security(
        module_id="sap_fnd",
        module_config=f_mod,
        global_config=cfg,
        table_name="vbak",
        columns=["smtp_addr"],
        table_security=TableSecurityConfig.model_validate(
            {"columnTags": {"smtp_addr": {"policyTag": "tag_b"}}}
        ),
    )
    assert resolved is not None
    assert resolved.to_table_config_dict() == {"columnTags": {"smtp_addr": TAG_REV_URI}}

    # Unknown Tier 3 column fails when physical/annotated columns are provided
    with pytest.raises(CortexConfigError, match="does not exist on table"):
        resolve_table_security(
            module_id="sap_fnd",
            module_config=f_mod,
            global_config=cfg,
            table_name="vbak",
            columns=["smtp_addr"],
            table_security=TableSecurityConfig.model_validate(
                {"columnTags": {"missing_col": {"policyTag": "tag_b"}}}
            ),
        )


def test_rls_tight_and_composition_refs_and_sources_registry() -> None:
    cfg = _make_global_config(
        security={
            "enabled": True,
            "pipelineServiceAccount": PIPELINE_SA,
            "domainRules": [
                {
                    "name": "sap_mandt_rls",
                    "modulePaths": ["cortex.sap.*"],
                    "mandatoryRowFilters": [
                        {
                            "name": "mandt_isolation",
                            "applyIfColumnsExist": ["mandt"],
                            "defaultGrantees": ["group:sap-users@example.com"],
                            "filterPredicate": "mandt = '100'",
                            "allowTableOverride": True,
                        }
                    ],
                }
            ],
        }
    )
    ws = _make_test_workspace(cfg)
    p_mod = cfg.data.modules.product[0]
    sources_reg: set[Source] = set()

    t3 = TableSecurityConfig.model_validate(
        {
            "rowAccessPolicies": [
                {
                    "name": "vkorg_entitlement",
                    "inheritDomainFilter": True,
                    "grantees": ["group:emea-sales@example.com"],
                    "filterPredicate": (
                        "vkorg IN (SELECT allowed_vkorg "
                        "FROM ${ref('sap_foundation', 'z_user_orgs')} "
                        "WHERE client = '100') AND EXISTS ("
                        "SELECT 1 FROM ${ref('sec_ds', 'global_admins')} a "
                        "WHERE a.email = SESSION_USER())"
                    ),
                },
                {
                    "name": "exec_override",
                    "inheritDomainFilter": False,
                    "grantees": ["group:cfo@example.com"],
                    "filterPredicate": "TRUE",
                },
                {
                    "name": "disabled_policy",
                    "enabled": False,
                },
            ]
        }
    )

    resolved = resolve_table_security(
        module_id="sales_orders",
        module_config=p_mod,
        global_config=cfg,
        workspace=ws,
        table_name="sales_orders",
        columns=["mandt", "vbeln", "vkorg"],
        table_security=t3,
        sources_registry=sources_reg,
    )
    assert resolved is not None
    assert resolved.to_table_config_dict() == {
        "rowAccessPolicies": [
            {
                "name": "vkorg_entitlement",
                "grantees": ["group:emea-sales@example.com"],
                "filterPredicate": (
                    "(mandt = '100') AND ("
                    "vkorg IN (SELECT allowed_vkorg FROM "
                    '${ref("target-proj", "sap_cdc_processed", "z_user_orgs")} '
                    "WHERE client = '100') AND EXISTS ("
                    'SELECT 1 FROM ${ref("sec-proj", "entitlements_ds", "global_admins")} a '
                    "WHERE a.email = SESSION_USER()))"
                ),
            },
            {
                "name": "exec_override",
                "grantees": ["group:cfo@example.com"],
                "filterPredicate": "TRUE",
            },
            {
                "name": "cortex_pipeline_sa_bypass",
                "grantees": [f"serviceAccount:{PIPELINE_SA}"],
                "filterPredicate": "TRUE",
            },
        ],
        "droppedRowAccessPolicies": ["mandt_isolation", "disabled_policy"],
    }

    # Internal DAG 'z_user_orgs' is NOT added to sources_registry; external 'global_admins' IS.
    assert sources_reg == {
        Source(project="sec-proj", dataset="entitlements_ds", table="global_admins")
    }


def test_rls_missing_pipeline_sa_and_view_lookup_rejection() -> None:
    cfg_no_sa = _make_global_config(
        security={"enabled": True, "autoGrantDataformServiceAccount": True}
    )
    ws_no_sa = _make_test_workspace(cfg_no_sa)
    f_mod = cfg_no_sa.data.modules.foundation[0]
    with pytest.raises(CortexConfigError, match="cortex_pipeline_sa_bypass"):
        resolve_table_security(
            module_id="sap_fnd",
            module_config=f_mod,
            global_config=cfg_no_sa,
            workspace=ws_no_sa,
            table_name="vbak",
            columns=["mandt"],
            table_security=TableSecurityConfig.model_validate(
                {
                    "rowAccessPolicies": [
                        {
                            "name": "p1",
                            "grantees": ["group:g@example.com"],
                            "filterPredicate": "mandt = '100'",
                        }
                    ]
                }
            ),
        )

    cfg_sa = _make_global_config(security={"enabled": True, "pipelineServiceAccount": PIPELINE_SA})
    ws_sa = _make_test_workspace(cfg_sa)
    f_mod_sa = cfg_sa.data.modules.foundation[0]
    with pytest.raises(CortexConfigError, match="references view 'helper_view'"):
        resolve_table_security(
            module_id="sap_fnd",
            module_config=f_mod_sa,
            global_config=cfg_sa,
            workspace=ws_sa,
            table_name="vbak",
            columns=["mandt"],
            table_security=TableSecurityConfig.model_validate(
                {
                    "rowAccessPolicies": [
                        {
                            "name": "bad_view_ref",
                            "grantees": ["group:g@example.com"],
                            "filterPredicate": (
                                "mandt IN (SELECT mandt FROM "
                                "${ref('sap_reporting', 'helper_view')})"
                            ),
                        }
                    ]
                }
            ),
        )


def test_resolve_predicate_refs_allows_hyphenated_tables_and_rejects_backticks() -> None:
    cfg = _make_global_config()
    ws = _make_test_workspace(cfg)
    f_mod = cfg.data.modules.foundation[0]

    rendered, targets = resolve_predicate_refs(
        'vkorg IN (SELECT allowed_org FROM ${ref("p", "d", "user-entitlements")} '
        "WHERE user_email = SESSION_USER())",
        module_config=f_mod,
        global_config=cfg,
        workspace=ws,
        policy_name="p1",
        table_name="vbak",
    )
    assert rendered == (
        'vkorg IN (SELECT allowed_org FROM ${ref("p", "d", "user-entitlements")} '
        "WHERE user_email = SESSION_USER())"
    )
    assert len(targets) == 1
    assert targets[0].table_name == "user-entitlements"

    with pytest.raises(CortexConfigError, match="invalid argument"):
        resolve_predicate_refs(
            'vkorg IN (SELECT 1 FROM ${ref("p", "d", "bad`tbl")})',
            module_config=f_mod,
            global_config=cfg,
            workspace=ws,
            policy_name="p1",
            table_name="vbak",
        )


def test_view_guard_zero_match_error_and_undefined_alias_error() -> None:
    cfg = _make_global_config(
        security={
            "enabled": True,
            "policyTags": {"pii_email": TAG_EMAIL_URI},
            "domainRules": [
                {
                    "name": "unmatched_rule",
                    "modulePaths": ["cortex.sap.*"],
                    "columnTags": [{"policyTag": "pii_email", "matchExact": ["mandt"]}],
                }
            ],
        }
    )
    p_mod = cfg.data.modules.product[0]
    tracker = SecurityResolutionTracker()

    # Tier 2 skips view without recording a match; zero-match fails validation cleanly
    res = resolve_table_security(
        module_id="sales_orders",
        module_config=p_mod,
        global_config=cfg,
        table_name="helper_view",
        columns=["mandt"],
        materialization_type=MaterializationType.VIEW,
        tracker=tracker,
    )
    assert res is None
    with pytest.raises(CortexConfigError, match="matched zero enabled materialized tables"):
        tracker.validate_tier2_matches(cfg)

    # Explicit Tier 3 on view hard-fails
    with pytest.raises(CortexConfigError, match="materializationType 'view'"):
        resolve_table_security(
            module_id="sales_orders",
            module_config=p_mod,
            global_config=cfg,
            table_name="helper_view",
            columns=["mandt"],
            materialization_type="view",
            table_security=TableSecurityConfig.model_validate(
                {"columnTags": {"mandt": {"policyTag": "pii_email"}}}
            ),
        )

    # Undefined policyTag alias in enabled Tier 2 rule fails at schema validation and
    # defensively in SecurityResolutionTracker.validate_tier2_matches if bypassed via mutation
    with pytest.raises(ValidationError, match="Undefined policyTag alias 'typo_alias'"):
        _make_global_config(
            security={
                "enabled": True,
                "policyTags": {},
                "domainRules": [
                    {
                        "name": "bad_alias_rule",
                        "modulePaths": ["nonexistent.*"],
                        "columnTags": [{"policyTag": "typo_alias", "matchExact": ["mandt"]}],
                    }
                ],
            }
        )

    cfg_bad_alias = _make_global_config(
        security={
            "enabled": True,
            "policyTags": {},
            "domainRules": [
                {
                    "name": "bad_alias_rule",
                    "modulePaths": ["nonexistent.*"],
                    "columnTags": [{"policyTag": TAG_EMAIL_URI, "matchExact": ["mandt"]}],
                }
            ],
        }
    )
    assert cfg_bad_alias.data.security is not None
    cfg_bad_alias.data.security.domain_rules[0].column_tags[0].policy_tag = "typo_alias"
    with pytest.raises(CortexConfigError, match="Undefined policyTag alias 'typo_alias'"):
        SecurityResolutionTracker().validate_tier2_matches(cfg_bad_alias)


def test_global_security_disabled_sandbox_bypass() -> None:
    cfg = _make_global_config(
        security={
            "enabled": False,
            "domainRules": [
                {
                    "name": "never_evaluated",
                    "modulePaths": ["nonexistent.*"],
                    "columnTags": [{"policyTag": "undefined_alias", "matchExact": ["nope"]}],
                }
            ],
        }
    )
    f_mod = cfg.data.modules.foundation[0]
    tracker = SecurityResolutionTracker()
    assert (
        resolve_table_security(
            module_id="sap_fnd",
            module_config=f_mod,
            global_config=cfg,
            table_name="vbak",
            columns=["mandt"],
            tracker=tracker,
        )
        is None
    )
    tracker.validate_tier2_matches(cfg)


def test_allow_table_override_enforcement() -> None:
    cfg = _make_global_config(
        security={
            "enabled": True,
            "pipelineServiceAccount": PIPELINE_SA,
            "policyTags": {"pii_email": TAG_EMAIL_URI, "alt_tag": TAG_ALT_URI},
            "domainRules": [
                {
                    "name": "strict_rule",
                    "modulePaths": ["cortex.sap.*"],
                    "columnTags": [
                        {
                            "policyTag": "pii_email",
                            "matchExact": ["smtp_addr"],
                        }
                    ],
                    "mandatoryRowFilters": [
                        {
                            "name": "strict_mandt",
                            "applyIfColumnsExist": ["mandt"],
                            "defaultGrantees": ["group:sap-users@example.com"],
                            "filterPredicate": "mandt = '100'",
                        }
                    ],
                }
            ],
        }
    )
    f_mod = cfg.data.modules.foundation[0]

    # 1. Coarse security.enabled=false blocked by non-overridable CLS/RLS rule
    with pytest.raises(CortexConfigError, match="allowTableOverride: false"):
        resolve_table_security(
            module_id="sap_fnd",
            module_config=f_mod,
            global_config=cfg,
            table_name="vbak",
            columns=["mandt", "smtp_addr"],
            table_security=TableSecurityConfig.model_validate({"enabled": False}),
        )

    # 2. Coarse opt-out also fails closed when columns=None and active non-overridable rules match
    with pytest.raises(CortexConfigError, match="allowTableOverride: false"):
        resolve_table_security(
            module_id="sap_fnd",
            module_config=f_mod,
            global_config=cfg,
            table_name="vbak",
            columns=None,
            table_security=TableSecurityConfig.model_validate({"enabled": False}),
        )

    # 3. Tier 3 CLS nullification & replacement blocked by allowTableOverride: false
    with pytest.raises(CortexConfigError, match="allowTableOverride: false"):
        resolve_table_security(
            module_id="sap_fnd",
            module_config=f_mod,
            global_config=cfg,
            table_name="vbak",
            columns=["smtp_addr"],
            table_security=TableSecurityConfig.model_validate(
                {"columnTags": {"smtp_addr": {"policyTag": None}}}
            ),
        )

    with pytest.raises(CortexConfigError, match="allowTableOverride: false"):
        resolve_table_security(
            module_id="sap_fnd",
            module_config=f_mod,
            global_config=cfg,
            table_name="vbak",
            columns=["smtp_addr"],
            table_security=TableSecurityConfig.model_validate(
                {"columnTags": {"smtp_addr": {"policyTag": "alt_tag"}}}
            ),
        )

    # 4. Idempotent identical Tier 3 tag is allowed
    same_res = resolve_table_security(
        module_id="sap_fnd",
        module_config=f_mod,
        global_config=cfg,
        table_name="vbak",
        columns=["smtp_addr"],
        table_security=TableSecurityConfig.model_validate(
            {"columnTags": {"smtp_addr": {"policyTag": "pii_email"}}}
        ),
    )
    assert same_res is not None
    assert same_res.column_tags == {"smtp_addr": TAG_EMAIL_URI}

    # 5. inheritDomainFilter=False fails when zero overridable Tier 2 filters are in scope
    with pytest.raises(CortexConfigError, match="only non-overridable Tier 2 filter"):
        resolve_table_security(
            module_id="sap_fnd",
            module_config=f_mod,
            global_config=cfg,
            table_name="vbak",
            columns=["mandt"],
            table_security=TableSecurityConfig.model_validate(
                {
                    "rowAccessPolicies": [
                        {
                            "name": "override",
                            "inheritDomainFilter": False,
                            "grantees": ["group:execs@example.com"],
                            "filterPredicate": "TRUE",
                        }
                    ]
                }
            ),
        )


def test_mixed_overridable_and_locked_rls_and_multi_tier2_and() -> None:
    cfg = _make_global_config(
        security={
            "enabled": True,
            "pipelineServiceAccount": PIPELINE_SA,
            "domainRules": [
                {
                    "name": "rls_rule",
                    "modulePaths": ["cortex.sap.*"],
                    "mandatoryRowFilters": [
                        {
                            "name": "locked_mandt",
                            "applyIfColumnsExist": ["mandt"],
                            "defaultGrantees": [
                                "group:all-sap-users@example.com",
                                "group:shared-controllers@example.com",
                            ],
                            "filterPredicate": "mandt = '100'",
                            "allowTableOverride": False,
                        },
                        {
                            "name": "overridable_org",
                            "applyIfColumnsExist": ["vkorg"],
                            "defaultGrantees": [
                                "group:shared-controllers@example.com",
                                "group:org-leads@example.com",
                            ],
                            "filterPredicate": (
                                "vkorg IN (SELECT vkorg FROM "
                                "${ref('sec_ds', 'nonexistent_if_overridden')})"
                            ),
                            "allowTableOverride": True,
                        },
                    ],
                }
            ],
        }
    )
    ws = _make_test_workspace(cfg)
    f_mod = cfg.data.modules.foundation[0]

    # When Tier 3 sets inheritDomainFilter=False and an overridable filter exists:
    # - locked_mandt is STILL ANDed into the predicate
    # - overridable_org is dropped without resolving its ${ref(...)}
    t3 = TableSecurityConfig.model_validate(
        {
            "rowAccessPolicies": [
                {
                    "name": "exec_view",
                    "inheritDomainFilter": False,
                    "grantees": ["group:exec@example.com"],
                    "filterPredicate": "bukrs = '1000'",
                }
            ]
        }
    )
    res_override = resolve_table_security(
        module_id="sap_fnd",
        module_config=f_mod,
        global_config=cfg,
        workspace=ws,
        table_name="vbak",
        columns=["mandt", "vkorg", "bukrs"],
        table_security=t3,
    )
    assert res_override is not None
    assert [p.filter_predicate for p in res_override.row_access_policies] == [
        "(mandt = '100') AND (bukrs = '1000')",
        "TRUE",
    ]
    assert res_override.dropped_row_access_policies == (
        "locked_mandt",
        "overridable_org",
        "locked_mandt_and_overridable_org",
    )

    # Without Tier 3 overrides, multiple Tier 2 filters are conjoined via AND with intersected
    # least-privilege defaultGrantees and deterministic combined policy name.
    res_t2_only = resolve_table_security(
        module_id="sap_fnd",
        module_config=f_mod,
        global_config=cfg,
        workspace=ws,
        table_name="vbak",
        columns=["mandt", "vkorg"],
    )
    assert res_t2_only is not None
    t2_pol = res_t2_only.row_access_policies[0]
    assert t2_pol.name == "locked_mandt_and_overridable_org"
    assert t2_pol.grantees == ("group:shared-controllers@example.com",)
    assert t2_pol.filter_predicate == (
        "(mandt = '100') AND (vkorg IN "
        '(SELECT vkorg FROM ${ref("sec-proj", "entitlements_ds", "nonexistent_if_overridden")}))'
    )
    assert res_t2_only.dropped_row_access_policies == ("locked_mandt", "overridable_org")

    # Case-insensitive IAM email/domain matching preserves first filter's spelling while keeping
    # Workforce Identity principal:// subjects case-sensitive.
    cfg_case_grantees = _make_global_config(
        security={
            "enabled": True,
            "pipelineServiceAccount": PIPELINE_SA,
            "domainRules": [
                {
                    "name": "sap_case_grantees",
                    "modulePaths": ["cortex.sap.*"],
                    "mandatoryRowFilters": [
                        {
                            "name": "mandt_filter",
                            "applyIfColumnsExist": ["mandt"],
                            "defaultGrantees": [
                                "group:SAP-Finance@Example.com",
                                "domain:Example.COM",
                                "principal://iam.googleapis.com/locations/global/subject/Alice",
                            ],
                            "filterPredicate": "mandt = '100'",
                        },
                        {
                            "name": "bukrs_filter",
                            "applyIfColumnsExist": ["bukrs"],
                            "defaultGrantees": [
                                "group:sap-finance@example.com",
                                "domain:example.com",
                                "principal://iam.googleapis.com/locations/global/subject/alice",
                            ],
                            "filterPredicate": "bukrs = '1000'",
                        },
                    ],
                }
            ],
        }
    )
    res_case = resolve_table_security(
        module_id="sap_fnd",
        module_config=cfg_case_grantees.data.modules.foundation[0],
        global_config=cfg_case_grantees,
        table_name="acdoca",
        columns=["mandt", "bukrs"],
    )
    assert res_case is not None
    assert res_case.row_access_policies[0].grantees == (
        "group:SAP-Finance@Example.com",
        "domain:Example.COM",
    )

    # Disjoint Tier 2 defaultGrantees without Tier 3 rowAccessPolicies fail closed.
    cfg_disjoint = _make_global_config(
        security={
            "enabled": True,
            "pipelineServiceAccount": PIPELINE_SA,
            "domainRules": [
                {
                    "name": "sap_multi_filter",
                    "modulePaths": ["cortex.sap.*"],
                    "mandatoryRowFilters": [
                        {
                            "name": "mandt_isolation",
                            "applyIfColumnsExist": ["mandt"],
                            "defaultGrantees": ["group:all-sap-users@example.com"],
                            "filterPredicate": "mandt = '100'",
                        },
                        {
                            "name": "bukrs_org_filter",
                            "applyIfColumnsExist": ["bukrs"],
                            "defaultGrantees": ["group:finance-controllers@example.com"],
                            "filterPredicate": "bukrs = '1000'",
                        },
                        {
                            "name": "werks_plant_filter",
                            "applyIfColumnsExist": ["werks"],
                            "defaultGrantees": ["group:plant-managers@example.com"],
                            "filterPredicate": "werks = '1010'",
                        },
                    ],
                }
            ],
        }
    )
    with pytest.raises(CortexConfigError, match="disjoint 'defaultGrantees'"):
        resolve_table_security(
            module_id="sap_fnd",
            module_config=cfg_disjoint.data.modules.foundation[0],
            global_config=cfg_disjoint,
            table_name="mseggo",
            columns=["mandt", "bukrs", "werks"],
        )


def test_resolve_predicate_refs_syntax_and_catalog_service() -> None:
    cfg = _make_global_config()
    ws = _make_test_workspace(cfg)
    p_mod = cfg.data.modules.product[0]

    with pytest.raises(CortexConfigError, match="Malformed \\$\\{ref"):
        resolve_predicate_refs(
            'mandt IN (SELECT mandt FROM ${ref("sec_ds", "ent")',
            module_config=p_mod,
            global_config=cfg,
            workspace=ws,
            policy_name="p1",
            table_name="sales_orders",
        )

    # Whitespace between ref and ( is supported
    rendered, targets = resolve_predicate_refs(
        'mandt IN (SELECT mandt FROM ${ref  ("sec_ds", "users")})',
        module_config=p_mod,
        global_config=cfg,
        workspace=ws,
        policy_name="p1",
        table_name="sales_orders",
    )
    assert rendered == (
        'mandt IN (SELECT mandt FROM ${ref("sec-proj", "entitlements_ds", "users")})'
    )
    assert targets[0].dataset_id == "entitlements_ds"

    # CatalogService integration for LakehouseCatalogConfig bindings
    cfg_cat = _make_global_config(
        extra_catalogs=[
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
        ],
        extra_products=[
            {
                "enabled": True,
                "moduleId": "cat_product",
                "modulePath": "cortex.sap.products.sales_orders",
                "dataTargetId": "sap_reporting",
                "dependencyBindings": {"lakehouse_src": "lh_cat.share_a.schema_b"},
            }
        ],
    )
    ws_with_cat = _make_test_workspace(cfg_cat)
    cat_mod = cfg_cat.data.modules.product[1]
    mock_catalog_svc = SimpleNamespace(
        resolve_catalog_schema=lambda _b: SimpleNamespace(
            project_id="cat-proj",
            physical_dataset_id="cat_linked_ds",
            get_table_fqn=lambda tbl: f"cat-proj.cat_linked_ds.{tbl}",
        ),
        get_tables_for_module=lambda _b: {"ent_tbl"},
    )
    with pytest.raises(CortexConfigError, match="without CatalogService"):
        resolve_predicate_refs(
            'id IN (SELECT id FROM ${ref("lakehouse_src", "ent_tbl")})',
            module_config=cat_mod,
            global_config=cfg_cat,
            workspace=ws_with_cat,
            catalog_service=None,
            policy_name="p1",
            table_name="sales_orders",
        )
    with pytest.raises(CortexConfigError, match="is not an enabled table in catalog binding"):
        resolve_predicate_refs(
            'id IN (SELECT id FROM ${ref("lakehouse_src", "unknown_tbl")})',
            module_config=cat_mod,
            global_config=cfg_cat,
            workspace=ws_with_cat,
            catalog_service=mock_catalog_svc,
            policy_name="p1",
            table_name="sales_orders",
        )
    cat_rendered, cat_targets = resolve_predicate_refs(
        'id IN (SELECT id FROM ${ref("lakehouse_src", "ENT-TBL")})',
        module_config=cat_mod,
        global_config=cfg_cat,
        workspace=ws_with_cat,
        catalog_service=mock_catalog_svc,
        policy_name="p1",
        table_name="sales_orders",
    )
    assert cat_rendered == 'id IN (SELECT id FROM ${ref("cat-proj", "cat_linked_ds", "ent_tbl")})'
    assert cat_targets[0].project_id == "cat-proj"
    assert cat_targets[0].dataset_id == "cat_linked_ds"
    assert cat_targets[0].table_name == "ent_tbl"


def test_tracker_records_matches_before_tier3_override_and_empty_columns_fails_closed() -> None:
    cfg_overridable = _make_global_config(
        security={
            "enabled": True,
            "pipelineServiceAccount": PIPELINE_SA,
            "policyTags": {"pii_email": TAG_EMAIL_URI},
            "domainRules": [
                {
                    "name": "overridable_rule",
                    "modulePaths": ["cortex.sap.*"],
                    "columnTags": [
                        {
                            "policyTag": "pii_email",
                            "matchExact": ["smtp_addr"],
                            "allowTableOverride": True,
                        }
                    ],
                    "mandatoryRowFilters": [
                        {
                            "name": "overridable_rls",
                            "applyIfColumnsExist": ["mandt"],
                            "defaultGrantees": ["group:sap@example.com"],
                            "filterPredicate": "mandt = '100'",
                            "allowTableOverride": True,
                        }
                    ],
                }
            ],
        }
    )
    ws = _make_test_workspace(cfg_overridable)
    f_mod = cfg_overridable.data.modules.foundation[0]
    tracker = SecurityResolutionTracker()

    # Even when Tier 3 opts out of both Tier 2 columnTag and Tier 2 mandatoryRowFilter,
    # the Tier 2 selectors matched the table and must be recorded in tracker.
    resolve_table_security(
        module_id="sap_fnd",
        module_config=f_mod,
        global_config=cfg_overridable,
        workspace=ws,
        table_name="vbak",
        columns=["mandt", "smtp_addr"],
        table_security=TableSecurityConfig.model_validate(
            {
                "columnTags": {"smtp_addr": {"policyTag": None}},
                "rowAccessPolicies": [
                    {
                        "name": "override_rls",
                        "inheritDomainFilter": False,
                        "grantees": ["group:exec@example.com"],
                        "filterPredicate": "TRUE",
                    }
                ],
            }
        ),
        tracker=tracker,
    )
    tracker.validate_tier2_matches(cfg_overridable)

    # Empty columns=[] behaves like columns=None: fails closed when allowTableOverride=False
    cfg_locked = _make_global_config(
        security={
            "enabled": True,
            "policyTags": {"pii_email": TAG_EMAIL_URI},
            "domainRules": [
                {
                    "name": "locked_rule",
                    "modulePaths": ["cortex.sap.*"],
                    "columnTags": [
                        {
                            "policyTag": "pii_email",
                            "matchExact": ["smtp_addr"],
                            "allowTableOverride": False,
                        }
                    ],
                }
            ],
        }
    )
    with pytest.raises(CortexConfigError, match="allowTableOverride: false"):
        resolve_table_security(
            module_id="sales_orders",
            module_config=cfg_locked.data.modules.product[0],
            global_config=cfg_locked,
            table_name="orders",
            columns=[],
        )

    # Foundation with empty columns=[] fails closed even when allowTableOverride=True
    with pytest.raises(CortexConfigError, match="has no column metadata"):
        resolve_table_security(
            module_id="sap_fnd",
            module_config=f_mod,
            global_config=cfg_overridable,
            table_name="vbak",
            columns=[],
        )

    # Unannotated product (columns=None) with allowTableOverride=True and no Tier 3 override
    # warns without recording synthetic tracker matches
    p_mod = cfg_overridable.data.modules.product[0]
    unmatched_tracker = SecurityResolutionTracker()
    assert (
        resolve_table_security(
            module_id="sales_orders",
            module_config=p_mod,
            global_config=cfg_overridable,
            workspace=ws,
            table_name="sales_orders",
            columns=None,
            tracker=unmatched_tracker,
        )
        is None
    )
    with pytest.raises(CortexConfigError, match="matched zero enabled materialized tables"):
        unmatched_tracker.validate_tier2_matches(cfg_overridable)

    # Unannotated product (columns=None) with inheritDomainFilter=True fails closed
    with pytest.raises(CortexConfigError, match="inheritDomainFilter: true"):
        resolve_table_security(
            module_id="sales_orders",
            module_config=p_mod,
            global_config=cfg_overridable,
            workspace=ws,
            table_name="sales_orders",
            columns=None,
            table_security=TableSecurityConfig.model_validate(
                {
                    "rowAccessPolicies": [
                        {
                            "name": "inherit_rls",
                            "inheritDomainFilter": True,
                            "grantees": ["group:exec@example.com"],
                            "filterPredicate": "TRUE",
                        }
                    ]
                }
            ),
        )

    # Unannotated product (columns=None) exercising explicit Tier 3 overrides records matches
    override_tracker = SecurityResolutionTracker()
    resolve_table_security(
        module_id="sales_orders",
        module_config=p_mod,
        global_config=cfg_overridable,
        workspace=ws,
        table_name="sales_orders",
        columns=None,
        table_security=TableSecurityConfig.model_validate(
            {
                "columnTags": {"smtp_addr": {"policyTag": None}},
                "rowAccessPolicies": [
                    {
                        "name": "override_rls",
                        "inheritDomainFilter": False,
                        "grantees": ["group:exec@example.com"],
                        "filterPredicate": "TRUE",
                    }
                ],
            }
        ),
        tracker=override_tracker,
    )
    override_tracker.validate_tier2_matches(cfg_overridable)


def test_resolve_pipeline_service_accounts_injected_and_missing_target_sa_error() -> None:
    cfg = _make_global_config(
        security={"enabled": True},
        deployment={
            "targets": [
                {
                    "enabled": True,
                    "type": "dataform",
                    "targetSettings": {
                        "repositoryProjectId": "df-proj",
                        "repositoryRegion": "us-central1",
                        "repositoryName": "repo",
                        "workspaceName": "ws",
                    },
                }
            ]
        },
    )
    # Missing targetSettings.serviceAccount and pipelineServiceAccount raises CortexConfigError
    with pytest.raises(
        CortexConfigError, match="Cannot resolve Dataform execution service account"
    ):
        resolve_pipeline_service_accounts(cfg)

    # Explicit targetSettings.serviceAccount takes precedence over pipelineServiceAccount
    cfg_prec = _make_global_config(
        security={"enabled": True, "pipelineServiceAccount": PIPELINE_SA},
        deployment={
            "targets": [
                {
                    "enabled": True,
                    "type": "dataform",
                    "targetSettings": {
                        "repositoryProjectId": "df-proj",
                        "repositoryRegion": "us-central1",
                        "repositoryName": "repo",
                        "workspaceName": "ws",
                        "serviceAccount": "target-sa@df-proj.iam.gserviceaccount.com",
                    },
                }
            ]
        },
    )
    assert resolve_pipeline_service_accounts(cfg_prec) == [
        "target-sa@df-proj.iam.gserviceaccount.com"
    ]


def test_day2_teardown_only_disabled_rules_and_downstream_propagation_warnings(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Verifies Option B teardown-only resolution and S5 downstream propagation warnings."""
    cfg = _make_global_config(
        security={
            "enabled": True,
            "pipelineServiceAccount": PIPELINE_SA,
            "policyTags": {"email_tag": TAG_EMAIL_URI},
            "domainRules": [
                {
                    "name": "disabled_domain_rule",
                    "enabled": False,
                    "moduleIds": ["sap_fnd"],
                    "columnTags": [
                        {
                            "policyTag": "email_tag",
                            "matchExact": ["smtp_addr"],
                        }
                    ],
                    "mandatoryRowFilters": [
                        {
                            "name": "legacy_mandt_filter",
                            "filterPredicate": "mandt = '100'",
                            "applyIfColumnsExist": ["mandt"],
                            "defaultGrantees": ["group:legacy@example.com"],
                        }
                    ],
                }
            ],
        },
    )
    f_mod = cfg.data.modules.foundation[0]
    p_mod = cfg.data.modules.product[0]
    tracker = SecurityResolutionTracker()

    # Table in sap_fnd where only disabled Tier 2 rules match still emits teardown metadata
    teardown_only = resolve_table_security(
        module_id="sap_fnd",
        module_config=f_mod,
        global_config=cfg,
        table_name="adr6",
        columns=["MANDT", "SMTP_ADDR"],
        tracker=tracker,
    )
    assert teardown_only is not None
    assert teardown_only.to_table_config_dict() == {
        "clearedColumnTags": ["SMTP_ADDR"],
        "droppedRowAccessPolicies": ["legacy_mandt_filter"],
    }

    # Governed foundation table vbak
    gov_res = resolve_table_security(
        module_id="sap_fnd",
        module_config=f_mod,
        global_config=cfg,
        table_name="vbak",
        columns=["MANDT", "SMTP_ADDR"],
        table_security=TableSecurityConfig.model_validate(
            {"columnTags": {"SMTP_ADDR": {"policyTag": "email_tag"}}}
        ),
        tracker=tracker,
    )
    assert gov_res is not None
    assert "sap_fnd" in tracker.governed_tables_by_module
    assert "vbak" in tracker.governed_tables_by_module["sap_fnd"]

    # Downstream view does NOT trigger a warning
    resolve_table_security(
        module_id="sales_orders",
        module_config=p_mod,
        global_config=cfg,
        table_name="sales_orders_view",
        columns=["MANDT", "SMTP_ADDR"],
        materialization_type="view",
        tracker=tracker,
    )

    # Downstream ungoverned materialized table DOES trigger a warning
    resolve_table_security(
        module_id="sales_orders",
        module_config=p_mod,
        global_config=cfg,
        table_name="sales_orders_mat",
        columns=["MANDT", "SMTP_ADDR"],
        materialization_type="table",
        tracker=tracker,
    )

    ws = _make_test_workspace(cfg)
    with caplog.at_level(logging.WARNING):
        warnings = tracker.validate_downstream_propagation(ws)

    assert len(warnings) == 1
    assert "sales_orders_mat" in warnings[0]
    assert "sap_fnd.vbak" in warnings[0]
    assert "sales_orders_view" not in warnings[0]

    # Downstream materialized table with CLS-only consuming an RLS-governed upstream also warns
    tracker_rls = SecurityResolutionTracker()
    resolve_table_security(
        module_id="sap_fnd",
        module_config=f_mod,
        global_config=cfg,
        table_name="vbak",
        columns=["MANDT", "SMTP_ADDR"],
        table_security=TableSecurityConfig.model_validate(
            {
                "rowAccessPolicies": [
                    {
                        "name": "vbak_rls",
                        "grantees": ["group:sales@example.com"],
                        "filterPredicate": "MANDT = '100'",
                    }
                ]
            }
        ),
        tracker=tracker_rls,
    )
    resolve_table_security(
        module_id="sales_orders",
        module_config=p_mod,
        global_config=cfg,
        table_name="sales_orders_cls_only",
        columns=["SMTP_ADDR"],
        materialization_type="table",
        table_security=TableSecurityConfig.model_validate(
            {"columnTags": {"SMTP_ADDR": {"policyTag": "email_tag"}}}
        ),
        tracker=tracker_rls,
    )
    rls_warnings = tracker_rls.validate_downstream_propagation(ws)
    assert len(rls_warnings) == 1
    assert "sales_orders_cls_only" in rls_warnings[0]
    assert "RLS-governed upstream" in rls_warnings[0]


def test_three_tier2_filters_subset_teardown_and_coarse_opt_out_explicit_tags() -> None:
    cfg = _make_global_config(
        security={
            "enabled": True,
            "pipelineServiceAccount": PIPELINE_SA,
            "policyTags": {"email_tag": TAG_EMAIL_URI},
            "domainRules": [
                {
                    "name": "multi_rls",
                    "modulePaths": ["cortex.sap.*"],
                    "mandatoryRowFilters": [
                        {
                            "name": "f1",
                            "enabled": True,
                            "applyIfColumnsExist": ["mandt"],
                            "defaultGrantees": ["group:g1@example.com"],
                            "filterPredicate": "mandt = '100'",
                            "allowTableOverride": True,
                        },
                        {
                            "name": "f2",
                            "enabled": False,
                            "applyIfColumnsExist": ["vkorg"],
                            "defaultGrantees": ["group:g2@example.com"],
                            "filterPredicate": "vkorg = '1000'",
                            "allowTableOverride": True,
                        },
                        {
                            "name": "f3",
                            "enabled": False,
                            "applyIfColumnsExist": ["spart"],
                            "defaultGrantees": ["group:g3@example.com"],
                            "filterPredicate": "spart = '01'",
                            "allowTableOverride": True,
                        },
                    ],
                }
            ],
        }
    )
    f_mod = cfg.data.modules.foundation[0]
    res = resolve_table_security(
        module_id="sap_fnd",
        module_config=f_mod,
        global_config=cfg,
        table_name="vbak",
        columns=["mandt", "vkorg", "spart"],
    )
    assert res is not None
    assert [p.name for p in res.row_access_policies] == ["f1", "cortex_pipeline_sa_bypass"]
    # Intermediate 2-filter subset f1_and_f2 is emitted alongside f1_and_f2_and_f3
    assert "f1_and_f2" in res.dropped_row_access_policies
    assert "f1_and_f3" in res.dropped_row_access_policies
    assert "f2_and_f3" in res.dropped_row_access_policies
    assert "f1_and_f2_and_f3" in res.dropped_row_access_policies

    # Coarse opt-out with columns=None preserves explicit table_security.column_tags keys
    p_mod = cfg.data.modules.products[0]
    opt_out = resolve_table_security(
        module_id="sales_orders",
        module_config=p_mod,
        global_config=cfg,
        table_name="unannotated_tbl",
        columns=None,
        materialization_type="table",
        table_security=TableSecurityConfig.model_validate(
            {
                "enabled": False,
                "columnTags": {
                    "buyer_email": {"policyTag": "email_tag"},
                    "secret_note": {"policyTag": None},
                },
            }
        ),
    )
    assert opt_out is not None
    assert opt_out.enabled is False
    assert opt_out.cleared_column_tags == ("buyer_email", "secret_note")


def test_flat_product_builder_build_table_config_excludes_record_parents_from_cls() -> None:
    """build_table_config passes only top-level leaf columns to resolve_table_security."""
    cfg = _make_global_config(
        security={
            "enabled": True,
            "policyTags": {"email_tag": TAG_EMAIL_URI},
            "domainRules": [
                {
                    "name": "sap_cls",
                    "modulePaths": ["cortex.sap.*"],
                    "columnTags": [
                        {
                            "policyTag": "email_tag",
                            "matchExact": ["comments_email"],
                            "matchSuffix": ["_email"],
                        }
                    ],
                }
            ],
        }
    )
    p_mod = cfg.data.modules.product[0]
    sec_ctx = SecurityBuildContext(
        module_id="sales_orders",
        module_config=p_mod,
        global_config=cfg,
    )
    annotations = annotation_schema.TableAnnotation.model_validate(
        {
            "description": "Sales orders mart",
            "fields": [
                {"name": "order_id", "description": "Order ID"},
                {"name": "contact_email", "description": "Primary Contact Email"},
                {
                    "name": "comments_email",
                    "description": "Nested email comments record",
                    "fields": [
                        {"name": "author_email", "description": "Author Email"},
                    ],
                },
            ],
        }
    )
    table_cfg = FlatProductBuilder().build_table_config(
        table_name="sales_orders",
        t_config=table_settings_schema.ProductTableItem.model_validate(
            {"enabled": True, "materializationType": "table"}
        ),
        module_id="sales_orders",
        module_path="cortex.sap.products.sales_orders",
        manifest=ManifestConfig(category=ModuleCategory.FOUNDATIONAL_PRODUCT),
        annotations=annotations,
        security_context=sec_ctx,
        resolved_materialization_type="table",
    )

    assert table_cfg["security"]["columnTags"] == {"contact_email": TAG_EMAIL_URI}
    assert "comments_email" not in table_cfg["security"]["columnTags"]
    assert table_cfg["columns"]["comments_email"] == {
        "description": "Nested email comments record",
        "columns": {"author_email": "Author Email"},
    }


def test_self_referencing_entitlement_table_rls_guard() -> None:
    """Rejects Row Access Policies whose ${ref(...)} subquery targets the protected table itself."""
    cfg = _make_global_config(
        security={
            "enabled": True,
            "pipelineServiceAccount": PIPELINE_SA,
            "domainRules": [
                {
                    "name": "sap_org_rls",
                    "modulePaths": ["cortex.sap.*"],
                    "mandatoryRowFilters": [
                        {
                            "name": "vkorg_lookup",
                            "applyIfColumnsExist": ["vkorg"],
                            "defaultGrantees": ["group:sales@example.com"],
                            "filterPredicate": (
                                "vkorg IN (SELECT allowed_vkorg "
                                "FROM ${ref('sap_cdc', 'z_user_orgs')} "
                                "WHERE user_email = SESSION_USER())"
                            ),
                            "allowTableOverride": True,
                        }
                    ],
                }
            ],
        }
    )
    ws = _make_test_workspace(cfg)
    f_mod = cfg.data.modules.foundation[0]
    p_mod = cfg.data.modules.product[0]

    # Sibling table 'vbak' referencing 'z_user_orgs' succeeds cleanly
    sibling_res = resolve_table_security(
        module_id="sap_fnd",
        module_config=f_mod,
        global_config=cfg,
        workspace=ws,
        table_name="vbak",
        columns=["mandt", "vkorg"],
    )
    assert sibling_res is not None

    # Same-table Tier 2 filter on 'z_user_orgs' itself fails closed
    with pytest.raises(CortexConfigError, match="references the protected target table itself"):
        resolve_table_security(
            module_id="sap_fnd",
            module_config=f_mod,
            global_config=cfg,
            workspace=ws,
            table_name="z_user_orgs",
            columns=["vkorg", "user_email"],
        )

    # Case-insensitive 3-arg self-reference on product table also fails closed
    with pytest.raises(CortexConfigError, match="references the protected target table itself"):
        resolve_table_security(
            module_id="sales_orders",
            module_config=p_mod,
            global_config=cfg,
            workspace=ws,
            table_name="sales_orders",
            columns=["vbeln"],
            table_security=TableSecurityConfig.model_validate(
                {
                    "rowAccessPolicies": [
                        {
                            "name": "self_subquery",
                            "grantees": ["group:sales@example.com"],
                            "filterPredicate": (
                                "vbeln IN (SELECT vbeln FROM "
                                "${ref('target-proj', 'sap_reporting_ds', 'SALES_ORDERS')})"
                            ),
                        }
                    ]
                }
            ),
        )

    # Opting out 'z_user_orgs' via security: {enabled: false} succeeds when overridable
    opted_out = resolve_table_security(
        module_id="sap_fnd",
        module_config=f_mod,
        global_config=cfg,
        workspace=ws,
        table_name="z_user_orgs",
        columns=["vkorg", "user_email"],
        table_security=TableSecurityConfig.model_validate({"enabled": False}),
    )
    assert opted_out is not None
    assert opted_out.enabled is False


def test_security_resolver_retains_assertion_and_alias_foundation_tables_in_rls_refs(
    tmp_path: pathlib.Path,
) -> None:
    """RLS ${ref(...)} retains assertion-template parent and source-alias foundation tables."""
    import dataclasses

    from common.schemas.table_settings_schema import (
        BaseFoundationTableItem,
        BaseFoundationTarget,
    )

    class _TestFoundationItem(BaseFoundationTableItem[BaseFoundationTarget]):
        source: dict[str, Any]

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

    class _TestFoundationSettings:
        def __init__(self, items: list[_TestFoundationItem]) -> None:
            self._items = items

        def get_table_items(self, version: str | None = None) -> list[_TestFoundationItem]:
            del version
            return list(self._items)

        def get_enabled_tables(
            self,
            version: str | None = None,
            *,
            lowercase: bool = True,
            include_source_aliases: bool = True,
        ) -> set[str]:
            del version
            names: set[str] = set()
            for item in self._items:
                names.add(item.resolved_target_table_name)
                if include_source_aliases:
                    names.add(item.resolved_source_table_name)
            return {n.lower() for n in names} if lowercase else names

    mod_dir = tmp_path / "fnd_mod"
    (mod_dir / "assertions").mkdir(parents=True, exist_ok=True)
    (mod_dir / "assertions" / "check_parent.sql").write_text(
        'SELECT * FROM ${self()} LEFT JOIN ${ref("z_parent")} ON 1=1 WHERE z_parent.id IS NULL',
        encoding="utf-8",
    )

    items = [
        _TestFoundationItem.model_validate(
            {
                "source": {"tableName": "vbap"},
                "target": {
                    "tableName": "vbap",
                    "assertions": {
                        "customRules": [
                            {"name": "tpl_parent_fk", "templateFile": "check_parent.sql"}
                        ]
                    },
                },
            }
        ),
        _TestFoundationItem.model_validate(
            {"source": {"tableName": "z_parent"}, "target": {"tableName": "z_parent"}}
        ),
        _TestFoundationItem.model_validate(
            {"source": {"tableName": "vbpa"}, "target": {"tableName": "z_vbpa_target"}}
        ),
        _TestFoundationItem.model_validate(
            {"source": {"tableName": "unused_tbl"}, "target": {"tableName": "unused_tbl"}}
        ),
    ]

    cfg = _make_global_config(security={"enabled": True, "pipelineServiceAccount": PIPELINE_SA})
    base_ws = _make_test_workspace(cfg)
    f_node = dataclasses.replace(
        base_ws.foundations[0],
        module_dir=mod_dir,
        table_settings=_TestFoundationSettings(items),  # type: ignore[arg-type]
        required_tables=frozenset({"vbap", "vbpa"}),
        active_table_items=None,
    )
    ws = dataclasses.replace(base_ws, foundations=(f_node,), all_foundations=(f_node,))
    p_mod_cfg = cfg.data.modules.product[0]

    # Transitive template-file assertion parent is retained via both dep key and dataset ID
    rendered_dep, targets_dep = resolve_predicate_refs(
        "id IN (SELECT id FROM ${ref('sap_foundation', 'z_parent')})",
        module_config=p_mod_cfg,
        global_config=cfg,
        policy_name="p_parent",
        table_name="sales_orders",
        workspace=ws,
    )
    assert (
        rendered_dep
        == 'id IN (SELECT id FROM ${ref("target-proj", "sap_cdc_processed", "z_parent")})'
    )
    assert targets_dep[0].is_external_to_dag is False

    rendered_ds, _ = resolve_predicate_refs(
        "id IN (SELECT id FROM ${ref('sap_cdc', 'z_parent')})",
        module_config=p_mod_cfg,
        global_config=cfg,
        policy_name="p_parent_ds",
        table_name="sales_orders",
        workspace=ws,
    )
    assert (
        rendered_ds
        == 'id IN (SELECT id FROM ${ref("target-proj", "sap_cdc_processed", "z_parent")})'
    )

    # Source-alias foundation target is also retained
    rendered_alias, _ = resolve_predicate_refs(
        "id IN (SELECT id FROM ${ref('sap_foundation', 'z_vbpa_target')})",
        module_config=p_mod_cfg,
        global_config=cfg,
        policy_name="p_alias",
        table_name="sales_orders",
        workspace=ws,
    )
    assert (
        rendered_alias
        == 'id IN (SELECT id FROM ${ref("target-proj", "sap_cdc_processed", "z_vbpa_target")})'
    )

    # Genuinely pruned table still raises CortexConfigError
    with pytest.raises(CortexConfigError, match="is pruned from 'required_tables'"):
        resolve_predicate_refs(
            "id IN (SELECT id FROM ${ref('sap_foundation', 'unused_tbl')})",
            module_config=p_mod_cfg,
            global_config=cfg,
            policy_name="p_pruned",
            table_name="sales_orders",
            workspace=ws,
        )


def test_security_resolver_rejects_pruned_target_colliding_with_retained_source_alias() -> None:
    """Pruned target matching another retained item's source alias is rejected as pruned."""
    import dataclasses

    from common.builders.security_resolver import _is_foundation_table_retained
    from common.schemas.table_settings_schema import (
        BaseFoundationTableItem,
        BaseFoundationTarget,
    )

    class _AliasItem(BaseFoundationTableItem[BaseFoundationTarget]):
        source: dict[str, Any]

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

    class _AliasSettings:
        def __init__(self, items: list[_AliasItem]) -> None:
            self._items = items

        def get_table_items(self, version: str | None = None) -> list[_AliasItem]:
            del version
            return list(self._items)

        def get_enabled_tables(
            self,
            version: str | None = None,
            *,
            lowercase: bool = True,
            include_source_aliases: bool = True,
        ) -> set[str]:
            del version
            names: set[str] = set()
            for item in self._items:
                names.add(item.resolved_target_table_name)
                if include_source_aliases:
                    names.add(item.resolved_source_table_name)
            return {n.lower() for n in names} if lowercase else names

    items = [
        _AliasItem.model_validate(
            {"source": {"tableName": "vbpa"}, "target": {"tableName": "z_vbpa_curated"}}
        ),
        _AliasItem.model_validate(
            {"source": {"tableName": "vbpa_raw"}, "target": {"tableName": "vbpa"}}
        ),
    ]
    cfg = _make_global_config(security={"enabled": True, "pipelineServiceAccount": PIPELINE_SA})
    base_ws = _make_test_workspace(cfg)
    f_node = dataclasses.replace(
        base_ws.foundations[0],
        table_settings=_AliasSettings(items),  # type: ignore[arg-type]
        required_tables=frozenset({"z_vbpa_curated"}),
        active_table_items=None,
    )
    ws = dataclasses.replace(base_ws, foundations=(f_node,), all_foundations=(f_node,))
    p_mod_cfg = cfg.data.modules.product[0]

    # Retained target 'z_vbpa_curated' resolves cleanly
    rendered, _ = resolve_predicate_refs(
        "id IN (SELECT id FROM ${ref('sap_foundation', 'z_vbpa_curated')})",
        module_config=p_mod_cfg,
        global_config=cfg,
        policy_name="p_retained",
        table_name="sales_orders",
        workspace=ws,
    )
    assert (
        rendered
        == 'id IN (SELECT id FROM ${ref("target-proj", "sap_cdc_processed", "z_vbpa_curated")})'
    )

    # Pruned target 'vbpa' must NOT falsely pass via retained item A's source alias 'vbpa'
    with pytest.raises(CortexConfigError, match="is pruned from 'required_tables'"):
        resolve_predicate_refs(
            "id IN (SELECT id FROM ${ref('sap_foundation', 'vbpa')})",
            module_config=p_mod_cfg,
            global_config=cfg,
            policy_name="p_pruned_collision",
            table_name="sales_orders",
            workspace=ws,
        )

    # Fallback to required_tables applies only when active_table_items and table_settings are None
    mock_node = SimpleNamespace(
        active_table_items=None,
        table_settings=None,
        required_tables=frozenset({"vbak"}),
    )
    assert _is_foundation_table_retained(mock_node, "vbak") is True
    assert _is_foundation_table_retained(mock_node, "other") is False

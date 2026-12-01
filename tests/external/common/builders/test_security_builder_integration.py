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

"""Unit tests for 3-tier security integration across Foundation and Product builders."""

from __future__ import annotations

import json
import pathlib
from types import MappingProxyType
from typing import Any
from unittest import mock

import pytest
import yaml
from cortex.builders.sap_foundation_builder import (
    SapDataFoundationBuilder,
)
from cortex.builders.sap_foundation_builder import (
    _render_data_foundation_js as render_sap_js,
)
from cortex.builders.sfdc_foundation_builder import (
    SfdcFoundationBuilder,
)
from cortex.builders.sfdc_foundation_builder import (
    _render_data_foundation_js as render_sfdc_js,
)
from cortex.schemas.sap_foundation_schemas import (
    SapFoundationTableItem,
    SapFoundationTableSettings,
    SAPModuleSettings,
)
from cortex.schemas.sfdc_schemas import (
    SfdcFoundationTableConfig,
    SfdcFoundationTableSettings,
)

from common.builders.context import BuildContext
from common.builders.flat_product_builder import FlatProductBuilder
from common.builders.foundation_builder import FoundationBuilder
from common.errors import CortexConfigError
from common.schemas import annotation_schema, config_schema, manifest_schema
from common.schemas.enums import ModuleCategory
from common.schemas.table_settings_schema import FlatProductTableSettings
from common.schemas.workspace_schema import (
    ResolvedFoundationModule,
    ResolvedProductModule,
    ResolvedWorkspace,
)

TAG_EMAIL_URI = "projects/sec-proj/locations/us/taxonomies/111/policyTags/222"
TAG_MANDT_URI = "projects/sec-proj/locations/us/taxonomies/111/policyTags/333"
PIPELINE_SA = "df-sa@sec-proj.iam.gserviceaccount.com"


def _make_builder_global_config(
    *,
    security: dict[str, Any] | None = None,
    extra_products: list[dict[str, Any]] | None = None,
) -> config_schema.GlobalConfig:
    payload: dict[str, Any] = {
        "data": {
            "bigQueryLocation": "US",
            "datasets": [
                {"id": "sap_raw", "projectId": "raw-proj", "datasetId": "sap_cdc_raw"},
                {"id": "sap_cdc", "projectId": "target-proj", "datasetId": "sap_cdc_processed"},
                {"id": "sfdc_raw", "projectId": "raw-proj", "datasetId": "sfdc_raw_ds"},
                {"id": "sfdc_cdc", "projectId": "target-proj", "datasetId": "sfdc_cdc_ds"},
                {
                    "id": "sap_reporting",
                    "projectId": "target-proj",
                    "datasetId": "sap_reporting_ds",
                },
            ],
            "modules": {
                "foundation": [
                    {
                        "enabled": True,
                        "moduleId": "sap_fnd",
                        "modulePath": "cortex.sap.foundations.sap",
                        "dataSourceId": "sap_raw",
                        "dataTargetId": "sap_cdc",
                        "moduleSettings": {"sapVersion": "s4", "mandt": "100"},
                    },
                    {
                        "enabled": True,
                        "moduleId": "sfdc_fnd",
                        "modulePath": "cortex.sfdc.foundations.sfdc",
                        "dataSourceId": "sfdc_raw",
                        "dataTargetId": "sfdc_cdc",
                    },
                ],
                "products": extra_products or [],
                "catalogs": [],
            },
        }
    }
    if security is not None:
        payload["data"]["security"] = security
    return config_schema.GlobalConfig.model_validate(payload)


def _make_resolved_workspace(
    cfg: config_schema.GlobalConfig, root: pathlib.Path
) -> ResolvedWorkspace:
    return ResolvedWorkspace(
        global_config=cfg,
        workspace_root=root,
        config_dir=root,
        namespace_roots=MappingProxyType({}),
        datasets=MappingProxyType({d.id: d for d in cfg.data.datasets}),
        catalogs=(),
        all_catalogs=(),
        foundations=(),
        all_foundations=(),
        products=(),
        all_products=(),
        agents=(),
        all_agents=(),
        build_stages=(),
    )


def test_sap_sfdc_and_flat_product_builders_emit_security_and_preserve_byte_identical_default(
    tmp_path: pathlib.Path,
) -> None:
    sap_item = SapFoundationTableItem.model_validate(
        {
            "source": {"tableName": "vbak", "sapTableName": "VBAK", "isCdc": True},
            "target": {"tableName": "vbak"},
        }
    )
    sap_without = render_sap_js(
        module_id="sap_fnd",
        table_config=sap_item,
        columns=["mandt", "vbeln"],
        keys=["mandt", "vbeln"],
        column_types={"mandt": "STRING", "vbeln": "STRING"},
        annotations=annotation_schema.TableAnnotation(),
    )
    assert "security:" not in sap_without

    sap_with = render_sap_js(
        module_id="sap_fnd",
        table_config=sap_item,
        columns=["mandt", "vbeln"],
        keys=["mandt", "vbeln"],
        column_types={"mandt": "STRING", "vbeln": "STRING"},
        annotations=annotation_schema.TableAnnotation(),
        security={"columnTags": {"vbeln": TAG_EMAIL_URI}},
    )
    assert f'"vbeln": "{TAG_EMAIL_URI}"' in sap_with

    sfdc_item = SfdcFoundationTableConfig.model_validate(
        {
            "source": {"tableName": "Account", "sfdcTableName": "Account", "isCdc": True},
            "target": {"tableName": "account"},
        }
    )
    sfdc_without = render_sfdc_js(
        module_id="sfdc_fnd",
        table_config=sfdc_item,
        columns=["Id", "Email"],
        keys=["Id"],
        column_types={"Id": "STRING", "Email": "STRING"},
        annotations=annotation_schema.TableAnnotation(),
        watermark_column="SystemModstamp",
    )
    assert "security:" not in sfdc_without

    sfdc_with = render_sfdc_js(
        module_id="sfdc_fnd",
        table_config=sfdc_item,
        columns=["Id", "Email"],
        keys=["Id"],
        column_types={"Id": "STRING", "Email": "STRING"},
        annotations=annotation_schema.TableAnnotation(),
        watermark_column="SystemModstamp",
        security={"columnTags": {"Email": TAG_EMAIL_URI}},
    )
    assert f'"Email": "{TAG_EMAIL_URI}"' in sfdc_with

    # Real FlatProductBuilder.build(node, ctx):
    # - annotated_orders.js uses annotations/annotated_orders.yaml to match Tier 2 rules
    # - unannotated_orders.js has no annotations file and passes Tier 3 columnTags through
    mod_src = tmp_path / "prod_mod"
    (mod_src / "definitions").mkdir(parents=True)
    (mod_src / "annotations").mkdir(parents=True)

    (mod_src / "definitions" / "annotated_orders.js").write_text(
        """// ___MODULE_CONTEXT___
// ___TABLE_CONFIG___
publisher.publish("annotated_orders", { type: tableConfig.materializationType || "table" }).query(
  (ctx) => `SELECT mandt, vbeln, buyer_email FROM ${ctx.ref("sap_cdc", "vbak")}`
);
""",
        encoding="utf-8",
    )
    (mod_src / "annotations" / "annotated_orders.yaml").write_text(
        """description: "Annotated orders"
fields:
  - name: "mandt"
    description: "Client"
  - name: "vbeln"
    description: "Order"
  - name: "buyer_email"
    description: "Buyer Email"
""",
        encoding="utf-8",
    )
    (mod_src / "definitions" / "unannotated_orders.js").write_text(
        """// ___MODULE_CONTEXT___
// ___TABLE_CONFIG___
publisher.publish("unannotated_orders", { type: tableConfig.materializationType || "table" }).query(
  (ctx) => `SELECT mandt, custom_email FROM ${ctx.ref("sap_cdc", "vbak")}`
);
""",
        encoding="utf-8",
    )

    cfg = _make_builder_global_config(
        security={
            "enabled": True,
            "policyTags": {"pii_email": TAG_EMAIL_URI, "mandt_tag": TAG_MANDT_URI},
            "domainRules": [
                {
                    "name": "custom_domain_cls",
                    "modulePaths": ["custom.products.*"],
                    "columnTags": [
                        {
                            "policyTag": "mandt_tag",
                            "matchExact": ["mandt"],
                            "allowTableOverride": True,
                        }
                    ],
                }
            ],
        },
        extra_products=[
            {
                "enabled": True,
                "moduleId": "custom_prod",
                "modulePath": "custom.products.orders",
                "dataTargetId": "sap_reporting",
                "dependencyBindings": {},
                "inlineTableSettings": {
                    "annotated_orders": {
                        "enabled": True,
                        "materializationType": "table",
                        "security": {"columnTags": {"buyer_email": {"policyTag": "pii_email"}}},
                    },
                    "unannotated_orders": {
                        "enabled": True,
                        "materializationType": "table",
                        "security": {"columnTags": {"custom_email": {"policyTag": "pii_email"}}},
                    },
                },
            }
        ],
    )
    custom_mod = cfg.data.modules.product[-1]
    manifest = manifest_schema.ManifestConfig.model_validate(
        {"category": "consumption_product", "builder": "flat_product", "dependencies": {}}
    )
    eff_map = FlatProductTableSettings.model_validate(
        custom_mod.inline_table_settings
    ).get_table_map()
    prod_node = ResolvedProductModule(
        module_id="custom_prod",
        module_path="custom.products.orders",
        namespace="custom",
        enabled=True,
        category=ModuleCategory.COMPOSITE_PRODUCT,
        manifest=manifest,
        module_dir=mod_src,
        namespace_root=mod_src.parent,
        definitions_dir="definitions/orders",
        builder_cls=FlatProductBuilder,
        module_settings=None,
        table_settings=FlatProductTableSettings.model_validate(custom_mod.inline_table_settings),
        table_settings_file=None,
        domain_variants=MappingProxyType({}),
        resolved_dependencies=MappingProxyType({}),
        config=custom_mod,
        target_dataset=cfg.get_dataset("sap_reporting"),
        effective_table_settings=eff_map,
    )
    out_root = tmp_path / "dist"
    ws = _make_resolved_workspace(cfg, tmp_path)
    ctx = BuildContext(output_dir=out_root, workspace=ws)

    FlatProductBuilder().build(prod_node, ctx)

    prod_out = ctx.module_output_dir(prod_node)
    ann_rendered = (prod_out / "annotated_orders.js").read_text(encoding="utf-8")
    ann_tc = json.loads(ann_rendered.split("const tableConfig = ", 1)[1].split(";\n", 1)[0])
    assert ann_tc["security"] == {
        "columnTags": {"mandt": TAG_MANDT_URI, "buyer_email": TAG_EMAIL_URI}
    }

    unann_rendered = (prod_out / "unannotated_orders.js").read_text(encoding="utf-8")
    unann_tc = json.loads(unann_rendered.split("const tableConfig = ", 1)[1].split(";\n", 1)[0])
    assert unann_tc["security"] == {"columnTags": {"custom_email": TAG_EMAIL_URI}}


def test_sap_and_sfdc_builders_resolve_security_through_consolidated_build(
    tmp_path: pathlib.Path,
) -> None:
    cfg = _make_builder_global_config(
        security={
            "enabled": True,
            "pipelineServiceAccount": PIPELINE_SA,
            "policyTags": {"pii_email": TAG_EMAIL_URI, "mandt_tag": TAG_MANDT_URI},
            "domainRules": [
                {
                    "name": "sap_mandt_cls",
                    "modulePaths": ["cortex.sap.*"],
                    "columnTags": [{"policyTag": "mandt_tag", "matchExact": ["mandt"]}],
                }
            ],
        }
    )
    ws = _make_resolved_workspace(cfg, tmp_path)
    out_root = tmp_path / "dist_fnd"

    # SAP foundation end-to-end
    sap_ts = SapFoundationTableSettings.model_validate(
        {
            "common": [
                {
                    "source": {"tableName": "vbak", "sapTableName": "VBAK", "isCdc": True},
                    "target": {
                        "tableName": "vbak",
                        "security": {"columnTags": {"kunnr_email": {"policyTag": "pii_email"}}},
                    },
                }
            ]
        }
    )
    sap_node = ResolvedFoundationModule(
        module_id="sap_fnd",
        module_path="cortex.sap.foundations.sap",
        namespace="cortex",
        enabled=True,
        category=ModuleCategory.FOUNDATION,
        manifest=manifest_schema.ManifestConfig(
            category=ModuleCategory.FOUNDATION, builder="sap_foundation"
        ),
        module_dir=tmp_path / "sap_mod",
        namespace_root=tmp_path,
        definitions_dir="definitions/sap",
        builder_cls=SapDataFoundationBuilder,
        module_settings=SAPModuleSettings.model_validate({"sapVersion": "s4", "mandt": "100"}),
        table_settings=sap_ts,
        table_settings_file=None,
        domain_variants=MappingProxyType({"sap": frozenset({"s4"})}),
        resolved_dependencies=MappingProxyType({}),
        config=cfg.data.modules.foundation[0],
        source_dataset=cfg.get_dataset("sap_raw"),
        target_dataset=cfg.get_dataset("sap_cdc"),
    )
    sap_provider = mock.MagicMock()
    sap_provider.get_schema_and_keys.return_value = (
        ["mandt", "vbeln", "kunnr_email"],
        ["mandt", "vbeln"],
        {},
    )
    sap_ctx = BuildContext(
        output_dir=out_root,
        workspace=ws,
    )
    SapDataFoundationBuilder().build(sap_node, sap_ctx, provider=sap_provider)
    sap_js = (sap_ctx.module_output_dir(sap_node) / "vbak.js").read_text(encoding="utf-8")
    assert f'"mandt": "{TAG_MANDT_URI}"' in sap_js
    assert f'"kunnr_email": "{TAG_EMAIL_URI}"' in sap_js

    # SFDC foundation end-to-end
    sfdc_ts = SfdcFoundationTableSettings.model_validate(
        [
            {
                "source": {"tableName": "Contact", "sfdcTableName": "Contact", "isCdc": True},
                "target": {
                    "tableName": "contact",
                    "security": {
                        "rowAccessPolicies": [
                            {
                                "name": "region_rls",
                                "grantees": ["group:sales@example.com"],
                                "filterPredicate": "Region = 'US'",
                            }
                        ]
                    },
                },
            }
        ]
    )
    sfdc_node = ResolvedFoundationModule(
        module_id="sfdc_fnd",
        module_path="cortex.sfdc.foundations.sfdc",
        namespace="cortex",
        enabled=True,
        category=ModuleCategory.FOUNDATION,
        manifest=manifest_schema.ManifestConfig(
            category=ModuleCategory.FOUNDATION, builder="sfdc_foundation"
        ),
        module_dir=tmp_path / "sfdc_mod",
        namespace_root=tmp_path,
        definitions_dir="definitions/sfdc",
        builder_cls=SfdcFoundationBuilder,
        module_settings=None,
        table_settings=sfdc_ts,
        table_settings_file=None,
        domain_variants=MappingProxyType({}),
        resolved_dependencies=MappingProxyType({}),
        config=cfg.data.modules.foundation[1],
        source_dataset=cfg.get_dataset("sfdc_raw"),
        target_dataset=cfg.get_dataset("sfdc_cdc"),
    )
    sfdc_provider = mock.MagicMock()
    sfdc_provider.get_schema_and_keys.return_value = (["Id", "Region"], ["Id"], {})
    sfdc_provider.get_watermark_column.return_value = "SystemModstamp"
    sfdc_ctx = BuildContext(
        output_dir=out_root,
        workspace=ws,
    )
    SfdcFoundationBuilder().build(sfdc_node, sfdc_ctx, provider=sfdc_provider)
    sfdc_js = (sfdc_ctx.module_output_dir(sfdc_node) / "contact.js").read_text(encoding="utf-8")
    assert '"name": "region_rls"' in sfdc_js
    assert f'"serviceAccount:{PIPELINE_SA}"' in sfdc_js


def test_foundation_tier3_self_sibling_rls_ref_retained_and_custom_builder_fails_closed(
    tmp_path: pathlib.Path,
) -> None:
    """WorkspaceResolver retains foundation 2-arg/3-arg RLS siblings; unsafe builder fails."""
    items = [
        SapFoundationTableItem.model_validate(
            {
                "source": {"tableName": "vbak", "sapTableName": "VBAK"},
                "target": {
                    "tableName": "vbak",
                    "security": {
                        "rowAccessPolicies": [
                            {
                                "name": "p1",
                                "grantees": ["group:g@example.com"],
                                "filterPredicate": (
                                    "vkorg IN (SELECT vkorg FROM ${ref('sap_cdc', 'z_auth')}) "
                                    "AND werks IN (SELECT werks FROM "
                                    "${ref('target-proj', 'sap_cdc_processed', 'z_3arg_auth')})"
                                ),
                            }
                        ]
                    },
                },
            }
        ),
        SapFoundationTableItem.model_validate(
            {
                "source": {"tableName": "z_auth", "sapTableName": "Z_AUTH"},
                "target": {"tableName": "z_auth"},
            }
        ),
        SapFoundationTableItem.model_validate(
            {
                "source": {"tableName": "z_3arg_auth", "sapTableName": "Z_3ARG_AUTH"},
                "target": {"tableName": "z_3arg_auth"},
            }
        ),
        SapFoundationTableItem.model_validate(
            {
                "source": {"tableName": "unused_tbl", "sapTableName": "UNUSED_TBL"},
                "target": {"tableName": "unused_tbl"},
            }
        ),
    ]
    # FoundationBuilder.filter_required_tables operates cleanly on already-resolved required_tables
    kept = FoundationBuilder.filter_required_tables(items, {"vbak", "z_auth", "z_3arg_auth"})
    assert [i.target.table_name for i in kept if i.target] == ["vbak", "z_auth", "z_3arg_auth"]

    # 1. Custom FoundationBuilder with default supports_table_security=False fails closed
    class _LegacyFoundationBuilder(FoundationBuilder):
        plugin_id = "strict_legacy_fnd"
        table_settings_schema = SapFoundationTableSettings

        def prepare_metadata(self, node, tables_to_process, ctx, **kwargs):
            del node, tables_to_process, ctx, kwargs
            return None

        def get_table_columns(self, *, node, table_config, provider):
            del node, table_config, provider
            return ["mandt", "vkorg", "werks"]

        def render_table_js(
            self,
            *,
            node,
            table_config,
            target_name,
            provider,
            annotations,
            assertions,
            cluster_details,
            merged_labels,
        ):
            del (
                node,
                table_config,
                provider,
                annotations,
                assertions,
                cluster_details,
                merged_labels,
            )
            return f"// {target_name}"

    # 2. Custom FoundationBuilder with supports_table_security=True ignoring `security` fails closed
    class _UnserializedSecurityFoundationBuilder(_LegacyFoundationBuilder):
        plugin_id = "unserialized_sec_fnd"
        supports_table_security = True

        def render_table_js(
            self,
            *,
            node,
            table_config,
            target_name,
            provider,
            annotations,
            assertions,
            cluster_details,
            merged_labels,
            security=None,
        ):
            del (
                node,
                table_config,
                provider,
                annotations,
                assertions,
                cluster_details,
                merged_labels,
                security,
            )
            return f"// {target_name} without security"

    # 3. Custom FoundationBuilder with supports_table_security=True serializing `security` succeeds
    captured_security: dict[str, Any] = {}

    class _CustomFoundationBuilder(_LegacyFoundationBuilder):
        plugin_id = "custom_sec_fnd"
        supports_table_security = True

        def render_table_js(
            self,
            *,
            node,
            table_config,
            target_name,
            provider,
            annotations,
            assertions,
            cluster_details,
            merged_labels,
            security=None,
        ):
            del (
                node,
                table_config,
                provider,
                annotations,
                assertions,
                cluster_details,
                merged_labels,
            )
            if security is not None:
                captured_security[target_name] = dict(security)
            return f"// {target_name}: {json.dumps(security)}"

    cfg = _make_builder_global_config(
        security={"enabled": True, "pipelineServiceAccount": PIPELINE_SA}
    )
    ns_root = tmp_path / "fnd_ns"
    (ns_root / "foundations" / "sap_fnd").mkdir(parents=True)
    (ns_root / "foundations" / "sap_fnd" / "manifest.yaml").write_text(
        yaml.safe_dump({"category": "foundation", "builder": "strict_legacy_fnd"}),
        encoding="utf-8",
    )
    f_node = ResolvedFoundationModule(
        module_id="sap_fnd",
        module_path="cortex.sap.foundations.sap",
        namespace="cortex",
        enabled=True,
        category=ModuleCategory.FOUNDATION,
        manifest=manifest_schema.ManifestConfig(category=ModuleCategory.FOUNDATION),
        module_dir=ns_root / "foundations" / "sap_fnd",
        namespace_root=ns_root,
        definitions_dir="definitions/sap_fnd",
        builder_cls=_LegacyFoundationBuilder,  # type: ignore[arg-type]
        module_settings=SAPModuleSettings.model_validate({"sapVersion": "s4", "mandt": "100"}),
        table_settings=SapFoundationTableSettings(common=items[:2]),
        table_settings_file=None,
        domain_variants={"sap": frozenset({"s4"})},
        resolved_dependencies={},
        config=cfg.data.modules.foundation[0],
        source_dataset=cfg.get_dataset("sap_raw"),
        target_dataset=cfg.get_dataset("sap_cdc"),
    )
    ws = _make_resolved_workspace(cfg, tmp_path)
    ctx = BuildContext(output_dir=tmp_path / "dist", workspace=ws)

    with pytest.raises(CortexConfigError, match="supports_table_security = True"):
        _LegacyFoundationBuilder().build(f_node, ctx)

    with pytest.raises(CortexConfigError, match="did not serialize resolved security"):
        _UnserializedSecurityFoundationBuilder().build(f_node, ctx)

    # 2b. Partial-read builder (reads columnTags only, drops rowAccessPolicies) also fails closed
    import dataclasses

    class _PartialReadSecurityFoundationBuilder(_LegacyFoundationBuilder):
        plugin_id = "partial_sec_fnd"
        supports_table_security = True

        def render_table_js(
            self,
            *,
            node,
            table_config,
            target_name,
            provider,
            annotations,
            assertions,
            cluster_details,
            merged_labels,
            security=None,
        ):
            del (
                node,
                table_config,
                provider,
                annotations,
                assertions,
                cluster_details,
                merged_labels,
            )
            col_tags = security.get("columnTags") if security else None
            return f"// {target_name}: {json.dumps(col_tags)}"

    both_cls_rls_items = [
        SapFoundationTableItem.model_validate(
            {
                "source": {"tableName": "vbak", "sapTableName": "VBAK"},
                "target": {
                    "tableName": "vbak",
                    "security": {
                        "columnTags": {
                            "vkorg": {
                                "policyTag": "projects/p/locations/us/taxonomies/1/policyTags/2"
                            },
                        },
                        "rowAccessPolicies": [
                            {
                                "name": "vbak_rls",
                                "grantees": ["group:sales@example.com"],
                                "filterPredicate": "vkorg = '1000'",
                            }
                        ],
                    },
                },
            }
        )
    ]
    f_node_both = dataclasses.replace(
        f_node,
        table_settings=SapFoundationTableSettings(common=both_cls_rls_items),
    )
    with pytest.raises(CortexConfigError, match="did not serialize resolved security"):
        _PartialReadSecurityFoundationBuilder().build(f_node_both, ctx)

    # 2c. CLS-only drop is caught even when column names appear in the emitted JS
    cls_only_items = [
        SapFoundationTableItem.model_validate(
            {
                "source": {"tableName": "vbak", "sapTableName": "VBAK"},
                "target": {
                    "tableName": "vbak",
                    "security": {
                        "columnTags": {
                            "vkorg": {
                                "policyTag": "projects/p/locations/us/taxonomies/1/policyTags/2"
                            },
                        }
                    },
                },
            }
        )
    ]
    f_node_cls_only = dataclasses.replace(
        f_node,
        table_settings=SapFoundationTableSettings(common=cls_only_items),
    )
    with pytest.raises(CortexConfigError, match="did not serialize resolved security"):
        _UnserializedSecurityFoundationBuilder().build(f_node_cls_only, ctx)

    # 2d. Subclass setting supports_table_security=True with 8-arg render_table_js fails at def time
    with pytest.raises(TypeError, match="does not accept a 'security' keyword argument"):

        class _BrokenSignatureSecurityBuilder(_LegacyFoundationBuilder):
            plugin_id = "broken_sig_sec_fnd"
            supports_table_security = True

    # 2e. Explicit Day-2 teardown blocks also fail closed on unsupported or unserialized builders
    opt_out_items = [
        SapFoundationTableItem.model_validate(
            {
                "source": {"tableName": "vbak", "sapTableName": "VBAK"},
                "target": {"tableName": "vbak", "security": {"enabled": False}},
            }
        )
    ]
    f_node_opt_out = dataclasses.replace(
        f_node,
        table_settings=SapFoundationTableSettings(common=opt_out_items),
    )
    with pytest.raises(CortexConfigError, match="supports_table_security = True"):
        _LegacyFoundationBuilder().build(f_node_opt_out, ctx)
    with pytest.raises(CortexConfigError, match="did not serialize resolved security"):
        _UnserializedSecurityFoundationBuilder().build(f_node_opt_out, ctx)

    null_tag_items = [
        SapFoundationTableItem.model_validate(
            {
                "source": {"tableName": "vbak", "sapTableName": "VBAK"},
                "target": {
                    "tableName": "vbak",
                    "security": {"columnTags": {"vkorg": {"policyTag": None}}},
                },
            }
        )
    ]
    f_node_null_tag = dataclasses.replace(
        f_node,
        table_settings=SapFoundationTableSettings(common=null_tag_items),
    )
    with pytest.raises(CortexConfigError, match="supports_table_security = True"):
        _LegacyFoundationBuilder().build(f_node_null_tag, ctx)

    disabled_pol_items = [
        SapFoundationTableItem.model_validate(
            {
                "source": {"tableName": "vbak", "sapTableName": "VBAK"},
                "target": {
                    "tableName": "vbak",
                    "security": {
                        "rowAccessPolicies": [
                            {
                                "name": "legacy_pol",
                                "enabled": False,
                                "grantees": ["group:sales@example.com"],
                                "filterPredicate": "vkorg = '1000'",
                            }
                        ]
                    },
                },
            }
        )
    ]
    f_node_disabled_pol = dataclasses.replace(
        f_node,
        table_settings=SapFoundationTableSettings(common=disabled_pol_items),
    )
    with pytest.raises(CortexConfigError, match="supports_table_security = True"):
        _LegacyFoundationBuilder().build(f_node_disabled_pol, ctx)

    _CustomFoundationBuilder().build(f_node_opt_out, ctx)
    assert captured_security["vbak"] == {
        "enabled": False,
        "clearedColumnTags": ["mandt", "vkorg", "werks"],
    }

    _CustomFoundationBuilder().build(f_node, ctx)
    assert "vbak" in captured_security
    assert captured_security["vbak"]["rowAccessPolicies"][0]["name"] == "p1"


def test_foundation_aliases_and_product_view_and_intramodule_propagation(
    tmp_path: pathlib.Path,
) -> None:
    """Foundation match_names, intermediate view hops, and intra-module refs propagate warnings."""
    sap_item = SapFoundationTableItem.model_validate(
        {
            "source": {"tableName": "z_adr6_raw", "sapTableName": "ADR6"},
            "target": {
                "tableName": "custom_adr6",
                "security": {"columnTags": {"smtp_addr": {"policyTag": "pii_email"}}},
            },
        }
    )
    cfg = _make_builder_global_config(
        security={
            "enabled": True,
            "pipelineServiceAccount": PIPELINE_SA,
            "policyTags": {"pii_email": TAG_EMAIL_URI},
        },
        extra_products=[
            {
                "enabled": True,
                "moduleId": "mod_src_aligned",
                "modulePath": "custom.products.addresses",
                "dataTargetId": "sap_reporting",
                "dependencyBindings": {"sapModule": "sap_fnd"},
                "inlineTableSettings": {
                    "addresses": {
                        "enabled": True,
                        "tableName": "published_addresses",
                        "materializationType": "view",
                    },
                    "unrelated_lookup": {
                        "enabled": True,
                        "materializationType": "view",
                    },
                },
            },
            {
                "enabled": True,
                "moduleId": "mod_consumption",
                "modulePath": "custom.products.insights",
                "dataTargetId": "sap_reporting",
                "dependencyBindings": {"addrModule": "mod_src_aligned"},
                "inlineTableSettings": {
                    "customer_detail": {
                        "enabled": True,
                        "materializationType": "table",
                        "security": {"columnTags": {"email": {"policyTag": "pii_email"}}},
                    },
                    "customer_overview": {
                        "enabled": True,
                        "materializationType": "table",
                    },
                    "lookup_summary": {
                        "enabled": True,
                        "materializationType": "table",
                    },
                },
            },
        ],
    )

    src_mod_dir = tmp_path / "src_mod"
    (src_mod_dir / "definitions").mkdir(parents=True)
    (src_mod_dir / "definitions" / "addresses.js").write_text(
        """// ___MODULE_CONTEXT___
// ___TABLE_CONFIG___
const moduleConfig = config.product[moduleContext.moduleId];
const sapDs = moduleConfig.sources.sapModule.datasetId;
publisher.publish("addresses", { type: "view" }).query(
  (ctx) => `SELECT smtp_addr AS email FROM ${ctx.ref(sapDs, "adr6")}`
);
""",
        encoding="utf-8",
    )
    (src_mod_dir / "definitions" / "unrelated_lookup.js").write_text(
        """// ___MODULE_CONTEXT___
// ___TABLE_CONFIG___
const moduleConfig = config.product[moduleContext.moduleId];
publisher.publish("unrelated_lookup", { type: "view" }).query(
  (ctx) => `SELECT code FROM ${ctx.ref(moduleConfig.sources.sapModule.datasetId, "t006")}`
);
""",
        encoding="utf-8",
    )

    cons_mod_dir = tmp_path / "cons_mod"
    (cons_mod_dir / "definitions").mkdir(parents=True)
    (cons_mod_dir / "definitions" / "customer_detail.js").write_text(
        """// ___MODULE_CONTEXT___
// ___TABLE_CONFIG___
const moduleConfig = config.product[moduleContext.moduleId];
publisher.publish("customer_detail", { type: "table" }).query(
  (ctx) => `SELECT email FROM ${ctx.ref(moduleConfig.sources.addrModule.datasetId, "addresses")}`
);
""",
        encoding="utf-8",
    )
    (cons_mod_dir / "definitions" / "customer_overview.js").write_text(
        """// ___MODULE_CONTEXT___
// ___TABLE_CONFIG___
const moduleConfig = config.product[moduleContext.moduleId];
publisher.publish("customer_overview", { type: "table" }).query(
  (ctx) => `SELECT COUNT(*) AS cnt FROM ${ctx.ref(moduleConfig.targetDatasetId, "customer_detail")}`
);
""",
        encoding="utf-8",
    )
    (cons_mod_dir / "definitions" / "lookup_summary.js").write_text(
        """// ___MODULE_CONTEXT___
// ___TABLE_CONFIG___
const moduleConfig = config.product[moduleContext.moduleId];
const addrDs = moduleConfig.sources.addrModule.datasetId;
publisher.publish("lookup_summary", { type: "table" }).query(
  (ctx) => `SELECT code FROM ${ctx.ref(addrDs, "unrelated_lookup")}`
);
""",
        encoding="utf-8",
    )

    f_node = ResolvedFoundationModule(
        module_id="sap_fnd",
        module_path="cortex.sap.foundations.sap",
        namespace="cortex",
        enabled=True,
        category=ModuleCategory.FOUNDATION,
        manifest=manifest_schema.ManifestConfig(category=ModuleCategory.FOUNDATION),
        module_dir=tmp_path / "sap_fnd",
        namespace_root=tmp_path,
        definitions_dir="definitions/sap_fnd",
        builder_cls=SapDataFoundationBuilder,
        module_settings=SAPModuleSettings.model_validate({"sapVersion": "s4", "mandt": "100"}),
        table_settings=SapFoundationTableSettings(common=[sap_item]),
        table_settings_file=None,
        domain_variants={"sap": frozenset({"s4"})},
        resolved_dependencies={},
        config=cfg.data.modules.foundation[0],
        source_dataset=cfg.get_dataset("sap_raw"),
        target_dataset=cfg.get_dataset("sap_cdc"),
    )
    p_src_node = ResolvedProductModule(
        module_id="mod_src_aligned",
        module_path="custom.products.addresses",
        namespace="custom",
        enabled=True,
        category=ModuleCategory.COMPOSITE_PRODUCT,
        manifest=manifest_schema.ManifestConfig.model_validate(
            {
                "category": "source_aligned_product",
                "builder": "flat_product",
                "dependencies": {
                    "sapModule": {
                        "modulePath": "cortex.sap.foundations.sap",
                        "tables": ["adr6", "t006"],
                    }
                },
            }
        ),
        module_dir=src_mod_dir,
        namespace_root=tmp_path,
        definitions_dir="definitions/mod_src_aligned",
        builder_cls=FlatProductBuilder,
        module_settings=None,
        table_settings=FlatProductTableSettings.model_validate(
            cfg.data.modules.products[0].inline_table_settings
        ),
        table_settings_file=None,
        domain_variants={},
        resolved_dependencies={"sapModule": f_node},
        config=cfg.data.modules.products[0],
        target_dataset=cfg.get_dataset("sap_reporting"),
        is_table_settings_configured=True,
    )
    p_cons_node = ResolvedProductModule(
        module_id="mod_consumption",
        module_path="custom.products.insights",
        namespace="custom",
        enabled=True,
        category=ModuleCategory.COMPOSITE_PRODUCT,
        manifest=manifest_schema.ManifestConfig.model_validate(
            {
                "category": "consumption_product",
                "builder": "flat_product",
                "dependencies": {
                    "addrModule": {
                        "modulePath": "custom.products.addresses",
                        "tables": ["addresses", "unrelated_lookup"],
                    }
                },
            }
        ),
        module_dir=cons_mod_dir,
        namespace_root=tmp_path,
        definitions_dir="definitions/mod_consumption",
        builder_cls=FlatProductBuilder,
        module_settings=None,
        table_settings=FlatProductTableSettings.model_validate(
            cfg.data.modules.products[1].inline_table_settings
        ),
        table_settings_file=None,
        domain_variants={},
        resolved_dependencies={"addrModule": p_src_node},
        config=cfg.data.modules.products[1],
        target_dataset=cfg.get_dataset("sap_reporting"),
        is_table_settings_configured=True,
    )

    ws = ResolvedWorkspace(
        global_config=cfg,
        workspace_root=tmp_path,
        config_dir=tmp_path,
        namespace_roots=MappingProxyType({}),
        datasets=MappingProxyType({d.id: d for d in cfg.data.datasets}),
        catalogs=(),
        all_catalogs=(),
        foundations=(f_node,),
        all_foundations=(f_node,),
        products=(p_src_node, p_cons_node),
        all_products=(p_src_node, p_cons_node),
        agents=(),
        all_agents=(),
        build_stages=(),
    )
    ctx = BuildContext(output_dir=tmp_path / "dist2", workspace=ws)

    fake_provider = mock.MagicMock()
    fake_provider.get_schema_and_keys.return_value = (
        ["mandt", "smtp_addr"],
        ["mandt"],
        {"mandt": "STRING", "smtp_addr": "STRING"},
    )
    SapDataFoundationBuilder().build(f_node, ctx, provider=fake_provider)
    FlatProductBuilder().build(p_src_node, ctx)
    FlatProductBuilder().build(p_cons_node, ctx)

    # All foundation aliases (target, source, and DDIC sapTableName) are registered
    assert {"custom_adr6", "z_adr6_raw", "adr6"}.issubset(
        ctx.security_tracker.governed_tables_by_module["sap_fnd"]
    )

    warnings = ctx.security_tracker.validate_downstream_propagation(ws)
    # customer_overview warns on intra-module customer_detail; lookup_summary has zero warnings.
    assert any(
        "customer_overview" in w and "mod_consumption.customer_detail" in w for w in warnings
    )
    assert not any("lookup_summary" in w for w in warnings)

    # Also verify direct ungoverned table reading the aliased governed view emits a warning
    ctx.security_tracker.record_ungoverned_materialized_table(
        "mod_consumption", "direct_view_consumer", "table"
    )
    ctx.security_tracker.record_table_refs(
        "mod_consumption",
        "direct_view_consumer",
        (("source:addrModule", "addresses"),),
    )
    warnings_with_view = ctx.security_tracker.validate_downstream_propagation(ws)
    assert any(
        "direct_view_consumer" in w and "mod_src_aligned.addresses" in w for w in warnings_with_view
    )


def test_source_alias_ref_parsing_dropped_rls_column_and_sql_extractors() -> None:
    from common.builders.security_resolver import (
        extract_definition_table_refs,
        resolve_table_security,
    )
    from common.services.metadata_extractors.foundation_extractor import (
        _extract_metadata_from_compiled_query,
    )
    from common.services.sql_rewriter import extract_executable_query

    # 1. Alias chains (`const sources = moduleConfig.sources`, `const s = sources.dep`, dynamic tbl)
    js_src = """
    const sources = moduleConfig.sources;
    const custSrc = sources.sapCustomers;
    const dynTbl = cfg.deliveryTable;
    publisher.publish("ar_insights", { type: "table" }).query((ctx) => `
      SELECT * FROM ${ctx.ref(moduleConfig.sources.sapAr.datasetId, "accounts_receivable")}
      JOIN ${ctx.ref(sources.sapBilling.datasetId, "billing_headers")}
      JOIN ${ctx.ref(custSrc.datasetId, "customers")}
      JOIN ${ctx.ref(sources.sapDeliveries.datasetId, dynTbl)}
      JOIN ${ctx.ref(moduleConfig.targetDatasetId, "fiscal_helper")}
    `);
    """
    refs = extract_definition_table_refs(js_src)
    assert ("source:sapAr", "accounts_receivable") in refs
    assert ("source:sapBilling", "billing_headers") in refs
    assert ("source:sapCustomers", "customers") in refs
    assert ("source_dynamic:sapDeliveries", "*") in refs
    assert ("self", "fiscal_helper") in refs

    # 2. Removing an RLS-filtered column drops prior combined policy; toggling allowTableOverride
    #    keeps deterministic declaration-order combined policy name and cleans split-order legacy.
    cfg_day2 = _make_builder_global_config(
        security={
            "enabled": True,
            "pipelineServiceAccount": PIPELINE_SA,
            "domainRules": [
                {
                    "name": "sap_rls",
                    "moduleIds": ["sap_fnd"],
                    "mandatoryRowFilters": [
                        {
                            "name": "mandt_f",
                            "applyIfColumnsExist": ["mandt"],
                            "filterPredicate": "mandt = '100'",
                            "defaultGrantees": ["group:sap@example.com"],
                            "allowTableOverride": True,
                        },
                        {
                            "name": "vkorg_f",
                            "applyIfColumnsExist": ["vkorg"],
                            "filterPredicate": "vkorg = '1000'",
                            "defaultGrantees": ["group:sap@example.com"],
                            "allowTableOverride": False,
                        },
                        {
                            "name": "zz_org_f",
                            "applyIfColumnsExist": ["zz_sec_org"],
                            "filterPredicate": "zz_sec_org = 'A'",
                            "defaultGrantees": ["group:sap@example.com"],
                        },
                    ],
                }
            ],
        }
    )
    resolved = resolve_table_security(
        module_id="sap_fnd",
        module_config=cfg_day2.data.modules.foundation[0],
        global_config=cfg_day2,
        table_name="vbak",
        columns=["mandt", "vkorg", "vbeln"],
        materialization_type="table",
    )
    assert resolved is not None
    active_names = [p.name for p in resolved.row_access_policies]
    assert active_names == ["mandt_f_and_vkorg_f", "cortex_pipeline_sa_bypass"]
    assert "vkorg_f_and_mandt_f" in resolved.dropped_row_access_policies
    assert "mandt_f_and_zz_org_f" in resolved.dropped_row_access_policies
    assert "mandt_f_and_vkorg_f_and_zz_org_f" in resolved.dropped_row_access_policies
    assert "zz_org_f" in resolved.dropped_row_access_policies

    # 3. Governed incremental SQL extraction returns self-ref-free cold query & true MERGE key Id
    governed_sfdc_script = (
        "BEGIN\n"
        "  CREATE TABLE `tgt.sfdc_cdc.contact`\n"
        "  PARTITION BY DATE(`SystemModstamp`)\n"
        "  AS SELECT * FROM (SELECT `Id`, `Email` FROM `raw.sfdc.Contact`) WHERE FALSE;\n"
        "  INSERT INTO `tgt.sfdc_cdc.contact`\n"
        "  SELECT `Id`, `Email` FROM `raw.sfdc.Contact`;\n"
        "  CREATE TEMP TABLE _cortex_refresh_staging AS\n"
        "  SELECT `Id`, `Email` FROM `raw.sfdc.Contact` "
        "WHERE `SystemModstamp` >= (SELECT MAX(`SystemModstamp`) FROM `tgt.sfdc_cdc.contact`);\n"
        '  EXECUTE IMMEDIATE FORMAT("MERGE `tgt.sfdc_cdc.contact` T '
        "USING _cortex_refresh_staging S ON T.`Id` = S.`Id` "
        'WHEN MATCHED THEN UPDATE SET %s", _u);\n'
        "END;"
    )
    exec_q = extract_executable_query(governed_sfdc_script)
    assert exec_q is not None
    assert "tgt.sfdc_cdc.contact" not in exec_q
    _, _, keys, cols = _extract_metadata_from_compiled_query(governed_sfdc_script)
    assert keys == ["Id"]
    assert cols == ["Id", "Email"]


def test_zetasql_parses_generated_governed_scripts_with_valid_declare_order() -> None:
    import json
    import shutil
    import subprocess
    import tempfile

    pytest.importorskip("zetasql")
    from zetasql import api as zapi  # type: ignore[import-untyped]
    from zetasql.types import LanguageOptions  # type: ignore[import-untyped]

    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node binary not on PATH")

    core_root = pathlib.Path(__file__).resolve().parents[4]
    opts = LanguageOptions()
    opts.enable_maximum_language_features()
    if hasattr(opts, "enable_supports_all_statement_kinds"):
        opts.enable_supports_all_statement_kinds()

    valid_bq_sys_vars = {
        "@@error.message",
        "@@error.stack_trace",
        "@@error.statement_text",
        "@@error.formatted_stack_trace",
        "@@row_count",
        "@@script.job_id",
        "@@script.bytes_processed",
        "@@script.bytes_billed",
        "@@script.slot_ms",
        "@@script.creation_time",
        "@@session_id",
        "@@time_zone",
        "@@query_label",
        "@@project_id",
        "@@dataset_id",
        "@@dataset_project_id",
        "@@location",
        "@@current_job_id",
        "@@last_job_id",
    }

    def _assert_valid_script(sql: str) -> None:
        import re as _re

        for sys_m in _re.finditer(r"@@[A-Za-z_][A-Za-z0-9_.]*", sql):
            assert sys_m.group(0).lower() in valid_bq_sys_vars, (
                f"Unknown BigQuery system variable: {sys_m.group(0)}"
            )
        assert not _re.search(
            r"\b(?:EXCEPTION\s+WHEN\s+ERROR\s+THEN|THEN|ELSE)\s+DECLARE\b",
            sql,
            flags=_re.IGNORECASE,
        ), "DECLARE is only permitted at the start of a script or BEGIN block"

        ast = zapi.Parser.parse_script_static(sql, opts)
        seen: set[int] = set()

        def _collect_identifiers(node: object, out: set[str], visited: set[int]) -> None:
            nid = id(node)
            if nid in visited:
                return
            visited.add(nid)
            if type(node).__name__ == "ASTIdentifier":
                raw_id = getattr(node, "id_string", "")
                if raw_id:
                    out.add(str(raw_id).lower())
            for attr in dir(node):
                if attr.startswith("_") or attr in {"parent", "children"}:
                    continue
                try:
                    val = getattr(node, attr)
                except Exception:
                    continue
                if callable(val):
                    continue
                if val.__class__.__module__.startswith("zetasql"):
                    _collect_identifiers(val, out, visited)
                elif isinstance(val, (list, tuple)):
                    for item in val:
                        if item.__class__.__module__.startswith("zetasql"):
                            _collect_identifiers(item, out, visited)

        def _walk(node: object, *, parent_cls: str = "") -> None:
            nid = id(node)
            if nid in seen:
                return
            seen.add(nid)
            cls_name = type(node).__name__
            if cls_name == "ASTBeginEndBlock":
                body_list = getattr(node, "statement_list_node", None)
                exc_list = getattr(node, "exception_handler_list", None)
                if body_list is not None and exc_list is not None:
                    body_decls: set[str] = set()
                    for st in getattr(body_list, "statement_list", ()):
                        if "VariableDeclaration" in type(st).__name__:
                            vlist = getattr(st, "variable_list", None)
                            for vid in getattr(vlist, "identifier_list", ()) if vlist else ():
                                body_decls.add(str(getattr(vid, "id_string", "")).lower())
                    if body_decls:
                        exc_ids: set[str] = set()
                        _collect_identifiers(exc_list, exc_ids, set())
                        leaked = body_decls & exc_ids
                        assert not leaked, (
                            f"EXCEPTION handler references out-of-scope block variable(s): {leaked}"
                        )
            if cls_name == "ASTStatementList":
                allow_decl = parent_cls in {"ASTScript", "ASTBeginEndBlock"}
                saw_exec = False
                for stmt in getattr(node, "statement_list", ()):
                    if "VariableDeclaration" in type(stmt).__name__:
                        assert allow_decl, f"DECLARE forbidden inside {parent_cls}: {stmt}"
                        assert not saw_exec, f"Misplaced DECLARE after statement: {stmt}"
                    else:
                        saw_exec = True
            for attr in dir(node):
                if attr.startswith("_") or attr in {"parent", "children"}:
                    continue
                try:
                    val = getattr(node, attr)
                except Exception:
                    continue
                if callable(val):
                    continue
                if val.__class__.__module__.startswith("zetasql"):
                    _walk(val, parent_cls=cls_name)
                elif isinstance(val, (list, tuple)):
                    for item in val:
                        if item.__class__.__module__.startswith("zetasql"):
                            _walk(item, parent_cls=cls_name)

        _walk(ast)

    with tempfile.TemporaryDirectory() as tmp_str:
        inc_dir = pathlib.Path(tmp_str) / "includes"
        shutil.copytree(core_root / "src" / "dataform_includes", inc_dir)
        shutil.copy2(
            core_root / "src" / "data_modules" / "cortex" / "includes" / "sap_cdc.js",
            inc_dir / "sap_cdc.js",
        )
        probe_js = f"""
        const sec = require({json.dumps(str(inc_dir / "security_helper.js"))});
        const sap = require({json.dumps(str(inc_dir / "sap_cdc.js"))});
        const ctx = {{ self: () => "`p.ds.t`", ref: (...a) => "`p.ds." + a[a.length - 1] + "`" }};
        const s = {{
          enabled: true,
          columnTags: {{ email: "projects/p/locations/us/taxonomies/1/policyTags/2" }},
          rowAccessPolicies: [
            {{ name: "p1", grantees: ["group:a@example.com"], filterPredicate: "mandt = '100'" }},
          ],
          droppedRowAccessPolicies: ["p0"],
        }};
        const bqCfg = {{
          partitionBy: "DATE(dt)",
          requirePartitionFilter: true,
          partitionExpirationDays: 30,
        }};
        const incCfg = {{ uniqueKey: ["id"], onSchemaChange: "SYNCHRONIZE", security: s }};
        const incExtendCfg = {{
          uniqueKey: ["id"],
          onSchemaChange: "EXTEND",
          bigquery: bqCfg,
          security: s,
        }};
        const incPre = {{
          full: ["DECLARE a INT64 DEFAULT 1;"],
          inc: ["DECLARE a INT64 DEFAULT 2;"],
        }};
        const vbakTypes = {{
          mandt: "STRING",
          vbeln: "STRING",
          email: "STRING",
          recordstamp: "TIMESTAMP",
          operation_flag: "STRING",
        }};
        const out = [
          sec.buildZeroFailOpenTableRefreshSql(
            "`p.ds.t`", "SELECT id, email, dt FROM `p.raw.t`", {{ bigquery: bqCfg, security: s }},
            ctx, [], ["DECLARE done BOOL DEFAULT TRUE;"]
          ),
          sec.buildZeroFailOpenIncrementalRefreshSql(
            "`p.ds.t`", "SELECT id, email FROM `p.raw.t`", "SELECT id, email FROM `p.raw.t`",
            incCfg, ctx, incPre, []
          ),
          sec.buildZeroFailOpenIncrementalRefreshSql(
            "`p.ds.t`",
            "SELECT id, email, dt FROM `p.raw.t`",
            "SELECT id, email, dt FROM `p.raw.t` WHERE id > 0",
            incExtendCfg,
            ctx,
            ["SET @@query_label = 'k:v' -- comment"],
            ["DECLARE done BOOL DEFAULT TRUE;"]
          ),
          sap.generateIncrementalMergeScript(ctx, {{
            table_name: "vbak",
            source_ref: "`p.raw.vbak`",
            target_ref: "`p.cdc.vbak`",
            is_cdc: true,
            keys: ["mandt", "vbeln"],
            columns: ["mandt", "vbeln", "email", "recordstamp", "operation_flag"],
            column_types: vbakTypes,
            on_schema_change: "SYNCHRONIZE",
            security: s,
          }}),
          sap.generateIncrementalMergeScript(ctx, {{
            table_name: "t001w",
            source_ref: "`p.raw.t001w`",
            target_ref: "`p.cdc.t001w`",
            is_cdc: false,
            keys: ["mandt", "werks"],
            columns: ["mandt", "werks", "email"],
            column_types: {{ mandt: "STRING", werks: "STRING", email: "STRING" }},
            security: s,
          }}),
        ];
        console.log(JSON.stringify(out));
        """
        scripts = json.loads(subprocess.check_output([node_bin, "-e", probe_js], text=True))
        for sql in scripts:
            _assert_valid_script(sql)

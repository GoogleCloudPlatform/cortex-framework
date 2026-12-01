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

"""Unit tests for DataformWorkspaceBuilder and product metadata extractor helpers."""

from __future__ import annotations

import dataclasses
import hashlib
import json
import logging
import pathlib
import shutil
import subprocess
import warnings
from collections.abc import Sequence
from types import MappingProxyType
from typing import Any
from unittest import mock
from unittest.mock import MagicMock

import pydantic
import pytest
import yaml

from common.builders.assertion_resolver import BlockingAssertions
from common.builders.base import BuildContext
from common.errors import CortexBuildError
from common.schemas.config_schema import CortexBaseModel, GlobalConfig
from common.schemas.enums import ConfigModuleCategory
from common.schemas.workspace_schema import BuildStage, ResolvedWorkspace, Source
from common.sdk import (
    BaseFoundationTableItem,
    BaseFoundationTarget,
    FlatProductBuilder,
    FoundationBuilder,
    PluginOverrides,
)
from common.services.dataform_workspace_builder import DataformWorkspaceBuilder
from common.services.metadata_extractors.product_extractor import (
    _dry_run_query_schema_with_error,
    _is_routine_ddl,
    _resolve_dependency_reference,
)
from common.services.namespace_import import LocalNamespaceFinder
from common.services.workspace_resolver import WorkspaceResolver
from common.utils.dataform_js import dict_to_js_with_vars


def test_three_layer_canonical_includes_mro_and_peer_dependency_isolation_and_legacy_bridge(
    tmp_path: pathlib.Path,
) -> None:
    ns_root = tmp_path / "custom_ns"
    builder_base_inc = tmp_path / "builder_base_includes"
    builder_sub_inc = tmp_path / "builder_sub_includes"
    builder_base_inc.mkdir(parents=True)
    builder_sub_inc.mkdir(parents=True)

    # Layer 2 (MRO base -> subclass builder includes)
    (builder_base_inc / "shared.js").write_text("// layer2-base\n", encoding="utf-8")
    (builder_base_inc / "base_only.js").write_text("// layer2-base-only\n", encoding="utf-8")
    (builder_sub_inc / "shared.js").write_text("// layer2-subclass\n", encoding="utf-8")
    (builder_sub_inc / "con_builder.js").write_text("// layer2-con-builder\n", encoding="utf-8")

    # Layer 3 (canonical <ns_root>/includes) overrides Layer 2 cleanly with 0 warnings
    (ns_root / "includes").mkdir(parents=True)
    (ns_root / "includes" / "con_builder.js").write_text("// layer3-ns-root\n", encoding="utf-8")

    class BaseSdkBuilder(FlatProductBuilder):
        @classmethod
        def get_includes_dirs(cls) -> Sequence[pathlib.Path]:
            return (builder_base_inc,)

    class SubSdkBuilder(BaseSdkBuilder):
        @classmethod
        def get_includes_dirs(cls) -> Sequence[pathlib.Path]:
            return (*super().get_includes_dirs(), builder_sub_inc)

    mod_base_dir = ns_root / "products" / "up_mod"
    mod_con_dir = ns_root / "products" / "con_mod"
    mod_base_dir.mkdir(parents=True)
    mod_con_dir.mkdir(parents=True)
    (mod_base_dir / "manifest.yaml").write_text(
        yaml.safe_dump({"category": "consumption_product", "builder": "base_plugin"}),
        encoding="utf-8",
    )
    (mod_con_dir / "manifest.yaml").write_text(
        yaml.safe_dump(
            {
                "category": "consumption_product",
                "builder": "sub_plugin",
                "dependencies": {"up": {"modulePath": "custom_ns.products.up_mod"}},
            }
        ),
        encoding="utf-8",
    )

    cfg = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [{"name": "custom_ns", "path": str(ns_root)}],
                "datasets": [{"id": "tgt", "projectId": "p", "datasetId": "ds"}],
                "modules": {
                    "products": [
                        {
                            "moduleId": "up_1",
                            "modulePath": "custom_ns.products.up_mod",
                            "dataTargetId": "tgt",
                        },
                        {
                            "moduleId": "con_1",
                            "modulePath": "custom_ns.products.con_mod",
                            "dataTargetId": "tgt",
                            "dependencyBindings": {"up": "up_1"},
                        },
                    ]
                },
            }
        }
    )

    with warnings.catch_warnings():
        warnings.simplefilter("error", DeprecationWarning)
        ws = WorkspaceResolver.resolve(
            cfg,
            config_dir=tmp_path,
            plugins=PluginOverrides(
                builders={"base_plugin": BaseSdkBuilder, "sub_plugin": SubSdkBuilder}
            ),
        )
        assert not ws.resolution_errors
        out_dir = tmp_path / "dist"
        df_builder = DataformWorkspaceBuilder(ws, out_dir, write_credentials=False)
        staged_includes, ok = df_builder._prepare_workspace_and_stage_includes()

    assert ok is True
    assert isinstance(staged_includes, MappingProxyType)

    with pytest.raises(TypeError):
        staged_includes["mutated.js"] = ("bad", "00")  # type: ignore[index]

    # Layer 1 core includes present
    assert "publisher.js" in staged_includes
    assert staged_includes["publisher.js"][0] == "common"

    # Layer 2 MRO base -> subclass -> Layer 3 canonical namespace root verified
    assert (out_dir / "includes" / "base_only.js").read_text(
        encoding="utf-8"
    ) == "// layer2-base-only\n"
    assert (out_dir / "includes" / "shared.js").read_text(
        encoding="utf-8"
    ) == "// layer2-subclass\n"
    expected_root = "// layer3-ns-root\n"
    assert (out_dir / "includes" / "con_builder.js").read_text(encoding="utf-8") == expected_root
    assert staged_includes["con_builder.js"] == (
        "custom_ns",
        hashlib.sha256(expected_root.encode("utf-8")).hexdigest(),
    )

    # Layer 4 (7.x Legacy Bridge): non-root module-local `includes/` emits 8.0 DeprecationWarning
    (mod_con_dir / "includes").mkdir(parents=True)
    expected_leaf = "// layer4-module-local\n"
    (mod_con_dir / "includes" / "con_builder.js").write_text(expected_leaf, encoding="utf-8")
    out_legacy = tmp_path / "dist_legacy"
    with warnings.catch_warnings(record=True) as rec_leg:
        warnings.simplefilter("always", DeprecationWarning)
        staged_leg, ok_leg = DataformWorkspaceBuilder(
            ws, out_legacy, write_credentials=False
        )._prepare_workspace_and_stage_includes()
    assert ok_leg is True
    assert len(rec_leg) == 1
    assert "8.0" in str(rec_leg[0].message)
    assert (out_legacy / "includes" / "con_builder.js").read_text(encoding="utf-8") == expected_leaf
    assert staged_leg["con_builder.js"][0] == "custom_ns"

    # Peer custom namespaces with `dependencyBindings`: NO cross-dependency JS overwrite!
    peer_up_root = tmp_path / "peer_up_ns"
    peer_down_root = tmp_path / "peer_down_ns"
    (peer_up_root / "includes").mkdir(parents=True)
    (peer_down_root / "includes").mkdir(parents=True)
    (peer_up_root / "includes" / "conflict.js").write_text("// from upstream\n", encoding="utf-8")
    (peer_down_root / "includes" / "conflict.js").write_text(
        "// from downstream\n", encoding="utf-8"
    )
    (peer_up_root / "products" / "up").mkdir(parents=True)
    (peer_down_root / "products" / "down").mkdir(parents=True)
    (peer_up_root / "products" / "up" / "manifest.yaml").write_text(
        yaml.safe_dump({"category": "source_aligned_product", "builder": "flat_product"}),
        encoding="utf-8",
    )
    (peer_down_root / "products" / "down" / "manifest.yaml").write_text(
        yaml.safe_dump(
            {
                "category": "consumption_product",
                "builder": "flat_product",
                "dependencies": {"up": {"modulePath": "peer_up_ns.products.up"}},
            }
        ),
        encoding="utf-8",
    )
    peer_cfg = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [
                    {"name": "peer_up_ns", "path": str(peer_up_root)},
                    {"name": "peer_down_ns", "path": str(peer_down_root)},
                ],
                "datasets": [{"id": "tgt", "projectId": "p", "datasetId": "ds"}],
                "modules": {
                    "products": [
                        {
                            "moduleId": "up_m",
                            "modulePath": "peer_up_ns.products.up",
                            "dataTargetId": "tgt",
                        },
                        {
                            "moduleId": "down_m",
                            "modulePath": "peer_down_ns.products.down",
                            "dataTargetId": "tgt",
                            "dependencyBindings": {"up": "up_m"},
                        },
                    ]
                },
            }
        }
    )
    ws_peers = WorkspaceResolver.resolve(peer_cfg, config_dir=tmp_path)
    assert not ws_peers.resolution_errors
    with pytest.raises(CortexBuildError, match="includes/conflict.js"):
        DataformWorkspaceBuilder(
            ws_peers, tmp_path / "dist_peers", write_credentials=False
        )._prepare_workspace_and_stage_includes()


def test_intra_stage_error_aggregation_and_inter_stage_fail_fast_barrier(
    tmp_path: pathlib.Path,
) -> None:
    executed: list[str] = []

    class _FakeNode:
        def __init__(self, module_id: str, exc: Exception | None = None) -> None:
            self.module_id = module_id
            self._exc = exc

        def execute_build(self, ctx: BuildContext) -> None:
            del ctx
            executed.append(self.module_id)
            if self._exc is not None:
                raise self._exc

    cfg = GlobalConfig.model_validate({"data": {"bigQueryLocation": "US", "modules": {}}})
    ws = WorkspaceResolver.resolve(cfg, config_dir=tmp_path)
    staged_ws: ResolvedWorkspace = dataclasses.replace(
        ws,
        build_stages=(
            BuildStage(
                name="stage_1_foundations",
                nodes=(
                    _FakeNode("f_fail_1", CortexBuildError("boom 1")),
                    _FakeNode("f_fail_2", RuntimeError("boom 2")),
                ),
            ),
            BuildStage(
                name="stage_2_products",
                nodes=(_FakeNode("p_downstream_skipped"),),
            ),
        ),
    )

    df_builder = DataformWorkspaceBuilder(staged_ws, tmp_path / "dist", write_credentials=False)
    assert df_builder.build() is False
    # Both Stage 1 nodes ran; Stage 2 was skipped by the inter-stage fail-fast barrier
    assert executed == ["f_fail_1", "f_fail_2"]


def test_declaration_order_config_js_and_routine_ddl_and_analytics_hub_dep_resolution(
    tmp_path: pathlib.Path,
) -> None:
    ns_root = tmp_path / "ord_ns"
    for name in ("p_first", "p_second"):
        mod_dir = ns_root / "products" / name
        mod_dir.mkdir(parents=True)
        (mod_dir / "manifest.yaml").write_text(
            yaml.safe_dump({"category": "consumption_product", "builder": "flat_product"}),
            encoding="utf-8",
        )

    cfg = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [{"name": "ord_ns", "path": str(ns_root)}],
                "datasets": [{"id": "tgt", "projectId": "proj-1", "datasetId": "ds_1"}],
                "modules": {
                    "catalogs": [
                        {
                            "id": "ah_cat",
                            "type": "analytics_hub",
                            "connectionSettings": {
                                "projectId": "sub-proj",
                                "datasetId": "ah_linked_ds",
                            },
                            "inlineTableSettings": {"tables": ["shared_orders"]},
                        }
                    ],
                    "products": [
                        {
                            "moduleId": "prod_first",
                            "modulePath": "ord_ns.products.p_first",
                            "dataTargetId": "tgt",
                        },
                        {
                            "moduleId": "prod_second",
                            "modulePath": "ord_ns.products.p_second",
                            "dataTargetId": "tgt",
                        },
                    ],
                },
            }
        }
    )

    ws = WorkspaceResolver.resolve(cfg, config_dir=tmp_path)
    out_dir = tmp_path / "dist"
    (out_dir / "includes").mkdir(parents=True)
    df_builder = DataformWorkspaceBuilder(ws, out_dir, write_credentials=False)

    ctx = BuildContext(output_dir=out_dir, workspace=ws)
    # Insert in reverse order; DataformWorkspaceBuilder restores config.yaml declaration order
    ctx.add_config_entry("product", "prod_second", {"id": "second"})
    ctx.add_config_entry("product", "prod_first", {"id": "first"})
    ctx.blocking_assertions.append(
        BlockingAssertions(
            category=ConfigModuleCategory.PRODUCT,
            module_id="prod_second",
            table_name="t2",
            assertion_names=("a2",),
        )
    )
    ctx.blocking_assertions.append(
        BlockingAssertions(
            category=ConfigModuleCategory.PRODUCT,
            module_id="prod_first",
            table_name="t1",
            assertion_names=("a1",),
        )
    )

    ordered_payload = df_builder._assemble_ordered_config_payload(ctx)
    assert list(ordered_payload["product"].keys()) == ["prod_first", "prod_second"]

    js_code = dict_to_js_with_vars(ordered_payload, [], {})
    df_builder._write_config_js(js_code, ctx.blocking_assertions)
    rendered_js = (out_dir / "includes" / "config.js").read_text(encoding="utf-8")
    assert rendered_js.index('"prod_first"') < rendered_js.index('"prod_second"')
    assert rendered_js.index('"a1"') < rendered_js.index('"a2"')

    # Routine DDL statements are skipped cleanly without invoking BigQuery dry-run
    mock_bq = MagicMock()
    for ddl in (
        "CREATE OR REPLACE TABLE FUNCTION `p.ds.my_tvf`(x INT64) AS SELECT x",
        "-- leading header comment\nCREATE TEMP FUNCTION fn_x() RETURNS INT64 AS (1);",
        "CREATE OR REPLACE PROCEDURE `p.ds.sp_run`() BEGIN SELECT 1; END;",
    ):
        assert _is_routine_ddl(ddl) is True
        assert _dry_run_query_schema_with_error(mock_bq, ddl) == (None, None)
    mock_bq.query.assert_not_called()
    assert _is_routine_ddl("SELECT 1 AS id") is False

    # Analytics Hub catalog (which has no .catalog_id attribute) resolves cleanly
    dep_ref, bucket = _resolve_dependency_reference(
        "shared_orders",
        "ah_linked_ds",
        ws,
        dep_project_id="sub-proj",
    )
    assert bucket == "catalogs"
    assert dep_ref.category == "catalogs"
    assert dep_ref.module_id == "ah_cat"
    assert dep_ref.table_name == "shared_orders"


def test_centralized_sources_domain_scoped_project_and_collision_disambiguation(
    tmp_path: pathlib.Path,
) -> None:

    cfg = GlobalConfig.model_validate({"data": {"bigQueryLocation": "US", "modules": {}}})
    ws = WorkspaceResolver.resolve(cfg, config_dir=tmp_path)
    out_dir = tmp_path / "dist"
    df_builder = DataformWorkspaceBuilder(ws, out_dir, write_credentials=False)

    df_builder._generate_centralized_sources(
        {
            Source(project="example.com:my-proj", dataset="raw_ds", table="tbl_colon"),
            Source(project="example.com_my-proj", dataset="raw_ds", table="tbl_underscore"),
        }
    )

    src_files = sorted((out_dir / "definitions" / "sources").glob("*_sources.js"))
    assert len(src_files) == 2
    assert all(":" not in f.name for f in src_files)
    combined = "\n".join(f.read_text(encoding="utf-8") for f in src_files)
    assert '"example.com:my-proj"' in combined
    assert '"tbl_colon"' in combined
    assert '"example.com_my-proj"' in combined
    assert '"tbl_underscore"' in combined


@pytest.mark.filterwarnings("ignore:Nested Dataform includes directory:DeprecationWarning")
def test_same_layer_peer_includes_collision_and_idempotence_and_frozen_build_context(
    tmp_path: pathlib.Path,
) -> None:
    ns_root = tmp_path / "peer_ns"
    for mod_name, body in (("mod_a", "// same\n"), ("mod_b", "// same\n")):
        mdir = ns_root / "products" / mod_name
        (mdir / "includes").mkdir(parents=True)
        (mdir / "includes" / "shared_helper.js").write_text(body, encoding="utf-8")
        (mdir / "manifest.yaml").write_text(
            yaml.safe_dump({"category": "consumption_product", "builder": "flat_product"}),
            encoding="utf-8",
        )

    raw_cfg = {
        "data": {
            "bigQueryLocation": "US",
            "namespaces": [{"name": "peer_ns", "path": str(ns_root)}],
            "datasets": [{"id": "tgt", "projectId": "p", "datasetId": "ds"}],
            "modules": {
                "products": [
                    {
                        "moduleId": "pa",
                        "modulePath": "peer_ns.products.mod_a",
                        "dataTargetId": "tgt",
                    },
                    {
                        "moduleId": "pb",
                        "modulePath": "peer_ns.products.mod_b",
                        "dataTargetId": "tgt",
                    },
                ]
            },
        }
    }
    ws_ok = WorkspaceResolver.resolve(GlobalConfig.model_validate(raw_cfg), config_dir=tmp_path)
    df_ok = DataformWorkspaceBuilder(ws_ok, tmp_path / "dist_ok", write_credentials=False)
    staged, ok = df_ok._prepare_workspace_and_stage_includes()
    assert ok is True
    assert "shared_helper.js" in staged

    # BuildContext.__post_init__ wraps plain dicts in MappingProxyType
    ctx = BuildContext(
        output_dir=tmp_path / "dist_ok",
        workspace=ws_ok,
        staged_includes={"plain.js": ("peer_ns", "00")},
    )
    assert isinstance(ctx.staged_includes, MappingProxyType)
    with pytest.raises(TypeError):
        ctx.staged_includes["mut.js"] = ("bad", "11")  # type: ignore[index]

    # Conflicting bytes in same layer across peer modules MUST raise CortexBuildError
    (ns_root / "products" / "mod_b" / "includes" / "shared_helper.js").write_text(
        "// divergent!\n", encoding="utf-8"
    )
    df_bad = DataformWorkspaceBuilder(ws_ok, tmp_path / "dist_bad", write_credentials=False)
    with pytest.raises(CortexBuildError, match="includes/shared_helper.js"):
        df_bad._prepare_workspace_and_stage_includes()


def test_temp_udf_preamble_with_trailing_select_executes_dry_run_on_relation_actions() -> None:
    temp_udf_select = (
        "CREATE TEMP FUNCTION add_one(x INT64) RETURNS INT64 AS (x + 1);\n"
        "SELECT add_one(1) AS result_val"
    )
    assert _is_routine_ddl(temp_udf_select) is False

    mock_bq = MagicMock()
    mock_field = MagicMock()
    mock_field.name = "result_val"
    mock_field.field_type = "INTEGER"
    mock_field.mode = "NULLABLE"
    mock_field.description = None
    mock_field.fields = ()
    mock_bq.query.return_value = MagicMock(schema=[mock_field])

    cols, err = _dry_run_query_schema_with_error(mock_bq, temp_udf_select)
    assert err is None
    assert cols is not None and len(cols) == 1
    assert cols[0].name == "result_val"
    mock_bq.query.assert_called_once()


@pytest.mark.filterwarnings("ignore:Nested Dataform includes directory:DeprecationWarning")
def test_ancestor_includes_override_order_independent_across_multi_module_namespace(
    tmp_path: pathlib.Path,
) -> None:
    ns_root = tmp_path / "multi_ns"
    (ns_root / "includes").mkdir(parents=True)
    (ns_root / "includes" / "helper.js").write_text("// root default\n", encoding="utf-8")
    (ns_root / "products" / "includes").mkdir(parents=True)
    (ns_root / "products" / "includes" / "cat_helper.js").write_text(
        "// products shared\n", encoding="utf-8"
    )

    mod_a_dir = ns_root / "products" / "mod_a"
    (mod_a_dir / "includes").mkdir(parents=True)
    (mod_a_dir / "includes" / "helper.js").write_text("// mod_a override\n", encoding="utf-8")
    (mod_a_dir / "manifest.yaml").write_text(
        yaml.safe_dump({"category": "consumption_product", "builder": "flat_product"}),
        encoding="utf-8",
    )

    mod_b_dir = ns_root / "products" / "mod_b"
    mod_b_dir.mkdir(parents=True)
    (mod_b_dir / "manifest.yaml").write_text(
        yaml.safe_dump({"category": "consumption_product", "builder": "flat_product"}),
        encoding="utf-8",
    )

    mod_entries = {
        "a": {
            "moduleId": "pa",
            "modulePath": "multi_ns.products.mod_a",
            "dataTargetId": "tgt",
        },
        "b": {
            "moduleId": "pb",
            "modulePath": "multi_ns.products.mod_b",
            "dataTargetId": "tgt",
        },
    }

    def _build_in_order(order: tuple[str, str], label: str) -> pathlib.Path:
        cfg = GlobalConfig.model_validate(
            {
                "data": {
                    "bigQueryLocation": "US",
                    "namespaces": [{"name": "multi_ns", "path": str(ns_root)}],
                    "datasets": [{"id": "tgt", "projectId": "p", "datasetId": "ds"}],
                    "modules": {"products": [mod_entries[k] for k in order]},
                }
            }
        )
        ws = WorkspaceResolver.resolve(cfg, config_dir=tmp_path)
        dist_dir = tmp_path / f"dist_{label}_{order[0]}_{order[1]}"
        df = DataformWorkspaceBuilder(ws, dist_dir, write_credentials=False)
        _, ok = df._prepare_workspace_and_stage_includes()
        assert ok is True
        return dist_dir

    # 1. Single module override of shared ancestor include succeeds in BOTH declaration orders
    for order in (("a", "b"), ("b", "a")):
        dist_dir = _build_in_order(order, "single_override")
        assert (dist_dir / "includes" / "helper.js").read_text(
            encoding="utf-8"
        ) == "// mod_a override\n"
        assert (dist_dir / "includes" / "cat_helper.js").read_text(
            encoding="utf-8"
        ) == "// products shared\n"

    # 2. Divergent sibling overrides raise CortexBuildError in BOTH declaration orders
    (mod_b_dir / "includes").mkdir(parents=True)
    for b_body, label in (
        ("// mod_b divergent\n", "divergent"),
        ("// root default\n", "matches_root_diverges_sibling"),
    ):
        (mod_b_dir / "includes" / "helper.js").write_text(b_body, encoding="utf-8")
        for order in (("a", "b"), ("b", "a")):
            with pytest.raises(CortexBuildError, match="includes/helper.js"):
                _build_in_order(order, label)


def test_layer3_mro_topological_depth_subclass_and_cross_ns_builder_when_both_active(
    tmp_path: pathlib.Path,
) -> None:
    """`CustomerProdBuilder(PartnerProdBuilder)` and `builder: partner_ns.partner_prod` override
    `partner_ns/includes/*.js` both when `partner_ns` is inactive AND when `partner_ns` +
    `customer_ns` are BOTH active, while unrelated peer custom namespaces still collide.
    """

    partner_root = tmp_path / "partner_ns"
    customer_root = tmp_path / "customer_ns"
    direct_root = tmp_path / "direct_customer_ns"
    peer_a_root = tmp_path / "peer_acme_a"
    peer_b_root = tmp_path / "peer_acme_b"

    (partner_root / "includes").mkdir(parents=True)
    (partner_root / "includes" / "shared_util.js").write_text("// partner base\n", encoding="utf-8")
    (partner_root / "includes" / "partner_only.js").write_text(
        "// partner only\n", encoding="utf-8"
    )
    (partner_root / "builders").mkdir(parents=True)
    (partner_root / "builders" / "partner_builder.py").write_text(
        "from common.sdk import FlatProductBuilder\n"
        "class PartnerProdBuilder(FlatProductBuilder):\n"
        "    plugin_id = 'partner_prod'\n",
        encoding="utf-8",
    )
    (partner_root / "products" / "partner_orders").mkdir(parents=True)
    (partner_root / "products" / "partner_orders" / "manifest.yaml").write_text(
        yaml.safe_dump({"category": "consumption_product", "builder": "partner_prod"}),
        encoding="utf-8",
    )

    (customer_root / "includes").mkdir(parents=True)
    (customer_root / "includes" / "shared_util.js").write_text(
        "// customer subclass override\n", encoding="utf-8"
    )
    (customer_root / "builders").mkdir(parents=True)
    (customer_root / "builders" / "customer_builder.py").write_text(
        "from partner_ns.builders.partner_builder import PartnerProdBuilder\n"
        "class CustomerProdBuilder(PartnerProdBuilder):\n"
        "    plugin_id = 'customer_prod'\n",
        encoding="utf-8",
    )
    (customer_root / "products" / "customer_orders").mkdir(parents=True)
    (customer_root / "products" / "customer_orders" / "manifest.yaml").write_text(
        yaml.safe_dump({"category": "consumption_product", "builder": "customer_prod"}),
        encoding="utf-8",
    )

    # Direct external builder opt-in (`builder: partner_prod` via PluginOverrides, no subclass)
    (direct_root / "includes").mkdir(parents=True)
    (direct_root / "includes" / "shared_util.js").write_text(
        "// direct consumer override\n", encoding="utf-8"
    )
    (direct_root / "products" / "direct_orders").mkdir(parents=True)
    (direct_root / "products" / "direct_orders" / "manifest.yaml").write_text(
        yaml.safe_dump({"category": "consumption_product", "builder": "partner_prod"}),
        encoding="utf-8",
    )

    try:
        # 1. `partner_ns` mounted for Python import, ONLY `customer_ns` module active (Layer 2 -> 3)
        cfg_only_cust = GlobalConfig.model_validate(
            {
                "data": {
                    "bigQueryLocation": "US",
                    "namespaces": [
                        {"name": "partner_ns", "path": str(partner_root)},
                        {"name": "customer_ns", "path": str(customer_root)},
                    ],
                    "datasets": [{"id": "tgt", "projectId": "p", "datasetId": "ds"}],
                    "modules": {
                        "products": [
                            {
                                "moduleId": "cust_mod",
                                "modulePath": "customer_ns.products.customer_orders",
                                "dataTargetId": "tgt",
                            }
                        ]
                    },
                }
            }
        )
        ws_only_cust = WorkspaceResolver.resolve(cfg_only_cust, config_dir=tmp_path)
        dist_only_cust = tmp_path / "dist_only_cust"
        _, ok1 = DataformWorkspaceBuilder(
            ws_only_cust, dist_only_cust, write_credentials=False
        )._prepare_workspace_and_stage_includes()
        assert ok1 is True
        assert (dist_only_cust / "includes" / "shared_util.js").read_text(
            encoding="utf-8"
        ) == "// customer subclass override\n"
        assert (dist_only_cust / "includes" / "partner_only.js").read_text(
            encoding="utf-8"
        ) == "// partner only\n"

        # 2. BOTH `partner_ns` AND `customer_ns` active in the same workspace (both orders!)
        for prod_list, tag in (
            (
                [
                    {
                        "moduleId": "part_mod",
                        "modulePath": "partner_ns.products.partner_orders",
                        "dataTargetId": "tgt",
                    },
                    {
                        "moduleId": "cust_mod",
                        "modulePath": "customer_ns.products.customer_orders",
                        "dataTargetId": "tgt",
                    },
                ],
                "part_then_cust",
            ),
            (
                [
                    {
                        "moduleId": "cust_mod",
                        "modulePath": "customer_ns.products.customer_orders",
                        "dataTargetId": "tgt",
                    },
                    {
                        "moduleId": "part_mod",
                        "modulePath": "partner_ns.products.partner_orders",
                        "dataTargetId": "tgt",
                    },
                ],
                "cust_then_part",
            ),
        ):
            cfg_both = GlobalConfig.model_validate(
                {
                    "data": {
                        "bigQueryLocation": "US",
                        "namespaces": [
                            {"name": "partner_ns", "path": str(partner_root)},
                            {"name": "customer_ns", "path": str(customer_root)},
                        ],
                        "datasets": [{"id": "tgt", "projectId": "p", "datasetId": "ds"}],
                        "modules": {"products": prod_list},
                    }
                }
            )
            ws_both = WorkspaceResolver.resolve(cfg_both, config_dir=tmp_path)
            dist_both = tmp_path / f"dist_both_{tag}"
            _, ok_both = DataformWorkspaceBuilder(
                ws_both, dist_both, write_credentials=False
            )._prepare_workspace_and_stage_includes()
            assert ok_both is True
            assert (dist_both / "includes" / "shared_util.js").read_text(
                encoding="utf-8"
            ) == "// customer subclass override\n"
            assert (dist_both / "includes" / "partner_only.js").read_text(
                encoding="utf-8"
            ) == "// partner only\n"

        # 3. Direct `builder: partner_prod` (via cortex.builders entry point) + `partner_ns` active

        ep = mock.MagicMock()
        ep.name = "partner_prod"
        ep.value = "partner_ns.builders.partner_builder:PartnerProdBuilder"
        ep.module = "partner_ns.builders.partner_builder"
        ep.load.side_effect = lambda: (
            __import__(
                "partner_ns.builders.partner_builder", fromlist=["PartnerProdBuilder"]
            ).PartnerProdBuilder
        )
        cfg_direct = GlobalConfig.model_validate(
            {
                "data": {
                    "bigQueryLocation": "US",
                    "namespaces": [
                        {"name": "partner_ns", "path": str(partner_root)},
                        {"name": "direct_customer_ns", "path": str(direct_root)},
                    ],
                    "datasets": [{"id": "tgt", "projectId": "p", "datasetId": "ds"}],
                    "modules": {
                        "products": [
                            {
                                "moduleId": "part_mod",
                                "modulePath": "partner_ns.products.partner_orders",
                                "dataTargetId": "tgt",
                            },
                            {
                                "moduleId": "direct_mod",
                                "modulePath": "direct_customer_ns.products.direct_orders",
                                "dataTargetId": "tgt",
                            },
                        ]
                    },
                }
            }
        )
        with mock.patch(
            "common.services.builder_resolver._builder_entry_points", return_value=(ep,)
        ):
            ws_direct = WorkspaceResolver.resolve(cfg_direct, config_dir=tmp_path)
        dist_direct = tmp_path / "dist_direct"
        _, ok_direct = DataformWorkspaceBuilder(
            ws_direct, dist_direct, write_credentials=False
        )._prepare_workspace_and_stage_includes()
        assert ok_direct is True
        assert (dist_direct / "includes" / "shared_util.js").read_text(
            encoding="utf-8"
        ) == "// direct consumer override\n"

        # 4. Unrelated peer custom namespaces (`peer_acme_a`, `peer_acme_b`, both mro_depth == 0)
        # still collide with CortexBuildError even when bound via `dependencyBindings`!
        (peer_a_root / "includes").mkdir(parents=True)
        (peer_a_root / "includes" / "shared_util.js").write_text("// a\n", encoding="utf-8")
        (peer_a_root / "products" / "base_p").mkdir(parents=True)
        (peer_a_root / "products" / "base_p" / "manifest.yaml").write_text(
            yaml.safe_dump({"category": "consumption_product", "builder": "flat_product"}),
            encoding="utf-8",
        )
        (peer_b_root / "includes").mkdir(parents=True)
        (peer_b_root / "includes" / "shared_util.js").write_text("// b\n", encoding="utf-8")
        (peer_b_root / "products" / "cons_p").mkdir(parents=True)
        (peer_b_root / "products" / "cons_p" / "manifest.yaml").write_text(
            yaml.safe_dump(
                {
                    "category": "consumption_product",
                    "builder": "flat_product",
                    "dependencies": {"upMod": {"modulePath": "peer_acme_a.products.base_p"}},
                }
            ),
            encoding="utf-8",
        )
        cfg_peers = GlobalConfig.model_validate(
            {
                "data": {
                    "bigQueryLocation": "US",
                    "namespaces": [
                        {"name": "peer_acme_a", "path": str(peer_a_root)},
                        {"name": "peer_acme_b", "path": str(peer_b_root)},
                    ],
                    "datasets": [{"id": "tgt", "projectId": "p", "datasetId": "ds"}],
                    "modules": {
                        "products": [
                            {
                                "moduleId": "pa",
                                "modulePath": "peer_acme_a.products.base_p",
                                "dataTargetId": "tgt",
                            },
                            {
                                "moduleId": "pb",
                                "modulePath": "peer_acme_b.products.cons_p",
                                "dataTargetId": "tgt",
                                "dependencyBindings": {"upMod": "pa"},
                            },
                        ]
                    },
                }
            }
        )
        ws_peers = WorkspaceResolver.resolve(cfg_peers, config_dir=tmp_path)
        with pytest.raises(CortexBuildError, match="includes/shared_util.js"):
            DataformWorkspaceBuilder(
                ws_peers, tmp_path / "dist_peers", write_credentials=False
            )._prepare_workspace_and_stage_includes()
    finally:
        LocalNamespaceFinder.reconcile(())


def test_deprecated_nested_includes_respect_layer3_custom_rank_peer_collision_and_multi_root(
    tmp_path: pathlib.Path,
) -> None:
    """2.1 regression: deprecated nested `includes/` stages at Layer 3 (`sub_rank=ns_sub_rank`)
    so (a) built-in nested `includes/` never overwrites custom canonical `<custom_ns>/includes/`,
    (b) peer collision between canonical `<ns_a>/includes/foo.js` and nested
    `<ns_b>/sub/includes/foo.js` raises `CortexBuildError`, and (c) multi-root
    `[overlay_root, base_root]` preserves `overlay_root/includes/foo.js` over
    `base_root/products/mod/includes/foo.js`.
    """

    try:
        # (a) Built-in deprecated nested `cortex/products/b_mod/includes/helper.js` does NOT
        # overwrite custom canonical `acme_custom/includes/helper.js`
        builtin_cortex = tmp_path / "builtin_cortex"
        (builtin_cortex / "products" / "b_mod" / "includes").mkdir(parents=True)
        (builtin_cortex / "products" / "b_mod" / "includes" / "helper.js").write_text(
            "// builtin nested legacy\n", encoding="utf-8"
        )
        (builtin_cortex / "products" / "b_mod" / "manifest.yaml").write_text(
            yaml.safe_dump({"category": "consumption_product", "builder": "flat_product"}),
            encoding="utf-8",
        )

        custom_ns = tmp_path / "acme_custom"
        (custom_ns / "includes").mkdir(parents=True)
        (custom_ns / "includes" / "helper.js").write_text(
            "// custom canonical override\n", encoding="utf-8"
        )
        (custom_ns / "products" / "c_mod").mkdir(parents=True)
        (custom_ns / "products" / "c_mod" / "manifest.yaml").write_text(
            yaml.safe_dump({"category": "consumption_product", "builder": "flat_product"}),
            encoding="utf-8",
        )

        cfg_a = GlobalConfig.model_validate(
            {
                "data": {
                    "bigQueryLocation": "US",
                    "namespaces": [
                        {"name": "acme_custom", "path": str(custom_ns)},
                        {"name": "cortex", "path": str(builtin_cortex)},
                    ],
                    "datasets": [{"id": "tgt", "projectId": "p", "datasetId": "ds"}],
                    "modules": {
                        "products": [
                            {
                                "moduleId": "c_mod",
                                "modulePath": "acme_custom.products.c_mod",
                                "dataTargetId": "tgt",
                            },
                            {
                                "moduleId": "b_mod",
                                "modulePath": "cortex.products.b_mod",
                                "dataTargetId": "tgt",
                            },
                        ]
                    },
                }
            }
        )
        ws_a = WorkspaceResolver.resolve(cfg_a, config_dir=tmp_path)
        dist_a = tmp_path / "dist_a"
        with pytest.warns(DeprecationWarning, match="Nested Dataform includes directory"):
            _, ok_a = DataformWorkspaceBuilder(
                ws_a, dist_a, write_credentials=False
            )._prepare_workspace_and_stage_includes()
        assert ok_a is True
        assert (dist_a / "includes" / "helper.js").read_text(
            encoding="utf-8"
        ) == "// custom canonical override\n"

        # (b) Peer namespace collision between canonical `<ns_a>/includes/foo.js` and deprecated
        # nested `<ns_b>/products/mod_b/includes/foo.js` raises CortexBuildError
        ns_a = tmp_path / "peer_ns_a"
        (ns_a / "includes").mkdir(parents=True)
        (ns_a / "includes" / "foo.js").write_text("// from ns_a canonical\n", encoding="utf-8")
        (ns_a / "products" / "mod_a").mkdir(parents=True)
        (ns_a / "products" / "mod_a" / "manifest.yaml").write_text(
            yaml.safe_dump({"category": "consumption_product", "builder": "flat_product"}),
            encoding="utf-8",
        )

        ns_b = tmp_path / "peer_ns_b"
        (ns_b / "products" / "mod_b" / "includes").mkdir(parents=True)
        (ns_b / "products" / "mod_b" / "includes" / "foo.js").write_text(
            "// from ns_b nested\n", encoding="utf-8"
        )
        (ns_b / "products" / "mod_b" / "manifest.yaml").write_text(
            yaml.safe_dump({"category": "consumption_product", "builder": "flat_product"}),
            encoding="utf-8",
        )

        cfg_b = GlobalConfig.model_validate(
            {
                "data": {
                    "bigQueryLocation": "US",
                    "namespaces": [
                        {"name": "peer_ns_a", "path": str(ns_a)},
                        {"name": "peer_ns_b", "path": str(ns_b)},
                    ],
                    "datasets": [{"id": "tgt", "projectId": "p", "datasetId": "ds"}],
                    "modules": {
                        "products": [
                            {
                                "moduleId": "ma",
                                "modulePath": "peer_ns_a.products.mod_a",
                                "dataTargetId": "tgt",
                            },
                            {
                                "moduleId": "mb",
                                "modulePath": "peer_ns_b.products.mod_b",
                                "dataTargetId": "tgt",
                            },
                        ]
                    },
                }
            }
        )
        ws_b = WorkspaceResolver.resolve(cfg_b, config_dir=tmp_path)
        with (
            pytest.warns(DeprecationWarning, match="Nested Dataform includes directory"),
            pytest.raises(CortexBuildError, match="includes/foo.js"),
        ):
            DataformWorkspaceBuilder(
                ws_b, tmp_path / "dist_b", write_credentials=False
            )._prepare_workspace_and_stage_includes()

        # (c) Multi-root `[overlay_root, base_root]` preserves `overlay_root/includes/foo.js`
        # over `base_root/products/mod/includes/foo.js`
        overlay_root = tmp_path / "overlay_root"
        (overlay_root / "includes").mkdir(parents=True)
        (overlay_root / "includes" / "foo.js").write_text(
            "// overlay canonical wins\n", encoding="utf-8"
        )

        base_root = tmp_path / "base_root"
        (base_root / "products" / "mod" / "includes").mkdir(parents=True)
        (base_root / "products" / "mod" / "includes" / "foo.js").write_text(
            "// base nested loses\n", encoding="utf-8"
        )
        (base_root / "products" / "mod" / "manifest.yaml").write_text(
            yaml.safe_dump({"category": "consumption_product", "builder": "flat_product"}),
            encoding="utf-8",
        )

        cfg_c = GlobalConfig.model_validate(
            {
                "data": {
                    "bigQueryLocation": "US",
                    "namespaces": [
                        {
                            "name": "tiered_ns",
                            "path": str(base_root),
                        }
                    ],
                    "datasets": [{"id": "tgt", "projectId": "p", "datasetId": "ds"}],
                    "modules": {
                        "products": [
                            {
                                "moduleId": "m_tiered",
                                "modulePath": "tiered_ns.products.mod",
                                "dataTargetId": "tgt",
                            }
                        ]
                    },
                }
            }
        )
        ws_c = dataclasses.replace(
            WorkspaceResolver.resolve(cfg_c, config_dir=tmp_path),
            namespace_root_tiers=MappingProxyType({"tiered_ns": (overlay_root, base_root)}),
        )
        dist_c = tmp_path / "dist_c"
        with pytest.warns(DeprecationWarning, match="Nested Dataform includes directory"):
            _, ok_c = DataformWorkspaceBuilder(
                ws_c, dist_c, write_credentials=False
            )._prepare_workspace_and_stage_includes()
        assert ok_c is True
        assert (dist_c / "includes" / "foo.js").read_text(
            encoding="utf-8"
        ) == "// overlay canonical wins\n"
    finally:
        LocalNamespaceFinder.reconcile(())


def test_nonexistent_assertions_path_returns_false_without_raising(
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Missing `assertions_path` file logs an error and returns `False` cleanly."""
    ns_root = tmp_path / "assert_guard_ns"
    (ns_root / "products" / "mod_a").mkdir(parents=True)
    (ns_root / "products" / "mod_a" / "manifest.yaml").write_text(
        yaml.safe_dump({"category": "consumption_product", "builder": "flat_product"}),
        encoding="utf-8",
    )
    cfg = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [{"name": "assert_guard_ns", "path": str(ns_root)}],
                "datasets": [{"id": "tgt", "projectId": "p", "datasetId": "ds"}],
                "modules": {
                    "products": [
                        {
                            "moduleId": "m1",
                            "modulePath": "assert_guard_ns.products.mod_a",
                            "dataTargetId": "tgt",
                        }
                    ]
                },
            }
        }
    )
    ws = WorkspaceResolver.resolve(cfg, config_dir=tmp_path)
    missing_file = tmp_path / "does_not_exist.sqlx"
    caplog.set_level("ERROR")
    df = DataformWorkspaceBuilder(
        ws,
        tmp_path / "dist_missing_assert",
        assertions_path=missing_file,
        write_credentials=False,
    )
    assert df.build() is False
    assert "Assertions file does not exist" in caplog.text


def test_b3_get_includes_dirs_runtime_error_handled_cleanly_while_build_error_propagates(
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Regression test for B3: an unexpected RuntimeError in custom builder get_includes_dirs()
    is logged and returns False from DataformWorkspaceBuilder.build(), while CortexBuildError
    continues propagating.
    """

    class _RuntimeErrorIncludesBuilder(FlatProductBuilder):
        plugin_id = "runtime_err_inc_builder"

        @classmethod
        def get_includes_dirs(cls) -> Sequence[pathlib.Path]:
            raise RuntimeError("boom in custom get_includes_dirs")

    class _CortexBuildErrorIncludesBuilder(FlatProductBuilder):
        plugin_id = "cortex_build_err_inc_builder"

        @classmethod
        def get_includes_dirs(cls) -> Sequence[pathlib.Path]:
            raise CortexBuildError("intentional build error in get_includes_dirs")

    ns_root = tmp_path / "inc_err_ns"
    (ns_root / "products" / "mod_rt").mkdir(parents=True)
    (ns_root / "products" / "mod_rt" / "manifest.yaml").write_text(
        yaml.safe_dump({"category": "consumption_product", "builder": "runtime_err_inc_builder"}),
        encoding="utf-8",
    )
    (ns_root / "products" / "mod_cbe").mkdir(parents=True)
    (ns_root / "products" / "mod_cbe" / "manifest.yaml").write_text(
        yaml.safe_dump(
            {"category": "consumption_product", "builder": "cortex_build_err_inc_builder"}
        ),
        encoding="utf-8",
    )

    overrides = PluginOverrides(
        builders=MappingProxyType(
            {
                "runtime_err_inc_builder": _RuntimeErrorIncludesBuilder,
                "cortex_build_err_inc_builder": _CortexBuildErrorIncludesBuilder,
            }
        )
    )

    cfg_rt = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [{"name": "inc_err_ns", "path": str(ns_root)}],
                "datasets": [{"id": "tgt", "projectId": "p", "datasetId": "ds"}],
                "modules": {
                    "products": [
                        {
                            "moduleId": "m_rt",
                            "modulePath": "inc_err_ns.products.mod_rt",
                            "dataTargetId": "tgt",
                        }
                    ]
                },
            }
        }
    )
    ws_rt = WorkspaceResolver.resolve(cfg_rt, config_dir=tmp_path, plugins=overrides)
    caplog.set_level("ERROR")
    caplog.clear()
    df_rt = DataformWorkspaceBuilder(ws_rt, tmp_path / "dist_rt", write_credentials=False)
    assert df_rt.build() is False
    assert "boom in custom get_includes_dirs" in caplog.text

    cfg_cbe = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [{"name": "inc_err_ns", "path": str(ns_root)}],
                "datasets": [{"id": "tgt", "projectId": "p", "datasetId": "ds"}],
                "modules": {
                    "products": [
                        {
                            "moduleId": "m_cbe",
                            "modulePath": "inc_err_ns.products.mod_cbe",
                            "dataTargetId": "tgt",
                        }
                    ]
                },
            }
        }
    )
    ws_cbe = WorkspaceResolver.resolve(cfg_cbe, config_dir=tmp_path, plugins=overrides)
    df_cbe = DataformWorkspaceBuilder(ws_cbe, tmp_path / "dist_cbe", write_credentials=False)
    with pytest.raises(CortexBuildError, match="intentional build error in get_includes_dirs"):
        df_cbe.build()


def test_build_warns_on_zero_match_tier2_rule_and_fails_on_undefined_policy_tag_alias(
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Zero-match Tier 2 rules warn without failing build; undefined policyTag aliases fail."""
    ns_root = tmp_path / "sec_ns"
    (ns_root / "products" / "empty_p").mkdir(parents=True)
    (ns_root / "products" / "empty_p" / "manifest.yaml").write_text(
        yaml.safe_dump({"category": "consumption_product", "builder": "flat_product"}),
        encoding="utf-8",
    )
    (ns_root / "products" / "empty_p" / "definitions").mkdir(parents=True)
    (ns_root / "products" / "empty_p" / "definitions" / "orders.js").write_text(
        "// ___TABLE_CONFIG___\npublish('orders');\n",
        encoding="utf-8",
    )
    (ns_root / "products" / "empty_p" / "table_settings.default.yaml").write_text(
        yaml.safe_dump({"orders": {"enabled": True, "materializationType": "table"}}),
        encoding="utf-8",
    )

    def _make_cfg(policy_tag: str) -> dict[str, object]:
        return {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [{"name": "sec_ns", "path": str(ns_root)}],
                "security": {
                    "enabled": True,
                    "domainRules": [
                        {
                            "name": "unmatched_rule",
                            "moduleIds": ["nonexistent_module_id"],
                            "columnTags": [{"matchExact": ["NETWR"], "policyTag": policy_tag}],
                        }
                    ],
                },
                "datasets": [{"id": "tgt", "projectId": "p", "datasetId": "ds"}],
                "modules": {
                    "products": [
                        {
                            "moduleId": "p1",
                            "modulePath": "sec_ns.products.empty_p",
                            "dataTargetId": "tgt",
                        }
                    ]
                },
            }
        }

    ws_zero_match = WorkspaceResolver.resolve(
        GlobalConfig.model_validate(_make_cfg("projects/p/locations/us/taxonomies/1/policyTags/2")),
        config_dir=tmp_path,
    )
    caplog.set_level("ERROR")
    caplog.clear()
    builder_zero_match = DataformWorkspaceBuilder(
        ws_zero_match, tmp_path / "dist_ok", write_credentials=False
    )
    assert builder_zero_match.build() is False
    assert "matched zero enabled materialized tables" in caplog.text

    cfg_bad = GlobalConfig.model_validate(
        _make_cfg("projects/p/locations/us/taxonomies/1/policyTags/2")
    )
    assert cfg_bad.data.security is not None
    cfg_bad.data.security.domain_rules[0].column_tags[0].policy_tag = "undefined_alias"
    ws_bad = WorkspaceResolver.resolve(cfg_bad, config_dir=tmp_path)
    builder_bad = DataformWorkspaceBuilder(ws_bad, tmp_path / "dist_bad", write_credentials=False)
    assert builder_bad.build() is False


def test_build_retains_rls_upstream_tables_in_config_js_and_injects_pipeline_sa(
    tmp_path: pathlib.Path,
) -> None:
    """DataformWorkspaceBuilder emits RLS-referenced upstream tables in config.js and bypass SA."""

    class _SimpleFoundationItem(BaseFoundationTableItem[BaseFoundationTarget]):
        source: dict[str, object]

        @property
        def partition_details(self) -> None:
            return None

        @property
        def cluster_details(self) -> None:
            return None

        @property
        def labels(self) -> tuple[()]:
            return ()

        @property
        def resolved_source_table_name(self) -> str:
            return str(self.source["tableName"])

        @property
        def resolved_target_table_name(self) -> str:
            return str(self.target.table_name or self.resolved_source_table_name)

        @property
        def match_names(self) -> frozenset[str]:
            return frozenset({self.resolved_source_table_name, self.resolved_target_table_name})

    class _SimpleFoundationSettings(pydantic.BaseModel):
        common: list[_SimpleFoundationItem] = []

        def get_table_items(self, version: str | None = None) -> list[_SimpleFoundationItem]:
            del version
            return list(self.common)

        def get_enabled_tables(
            self,
            version: str | None = None,
            *,
            lowercase: bool = True,
            include_source_aliases: bool = True,
        ) -> set[str]:
            del version, include_source_aliases
            names = {item.resolved_target_table_name for item in self.common}
            return {n.lower() for n in names} if lowercase else names

    class _NoopFoundationBuilder(FoundationBuilder):
        plugin_id = "noop_fnd"
        table_settings_schema = _SimpleFoundationSettings

        def prepare_metadata(self, node, tables_to_process, ctx, **kwargs):
            del node, tables_to_process, ctx, kwargs
            return None

        def render_table_js(self, **kwargs):
            del kwargs
            return ""

    ns_root = tmp_path / "rls_build_ns"
    (ns_root / "foundations" / "sap_fnd").mkdir(parents=True)
    (ns_root / "foundations" / "sap_fnd" / "manifest.yaml").write_text(
        yaml.safe_dump({"category": "foundation", "builder": "noop_fnd"}),
        encoding="utf-8",
    )
    (ns_root / "foundations" / "sap_fnd" / "table_settings.default.yaml").write_text(
        yaml.safe_dump(
            {
                "common": [
                    {
                        "source": {"tableName": "vbak", "sapTableName": "VBAK"},
                        "target": {"tableName": "vbak"},
                    },
                    {
                        "source": {"tableName": "usr02", "sapTableName": "USR02"},
                        "target": {"tableName": "usr02"},
                    },
                    {
                        "source": {"tableName": "unused_tbl", "sapTableName": "UNUSED"},
                        "target": {"tableName": "unused_tbl"},
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    (ns_root / "products" / "sales_orders" / "definitions").mkdir(parents=True)
    (ns_root / "products" / "sales_orders" / "manifest.yaml").write_text(
        yaml.safe_dump(
            {
                "category": "source_aligned_product",
                "builder": "flat_product",
                "dependencies": {
                    "sap_foundation": {
                        "modulePath": "rls_build_ns.foundations.sap_fnd",
                        "tables": ["vbak"],
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    (ns_root / "products" / "sales_orders" / "definitions" / "orders.js").write_text(
        "// ___TABLE_CONFIG___\n"
        "publisher.publish('orders', { type: tableConfig.materializationType });\n",
        encoding="utf-8",
    )
    (ns_root / "products" / "sales_orders" / "table_settings.default.yaml").write_text(
        yaml.safe_dump(
            {
                "orders": {
                    "enabled": True,
                    "materializationType": "table",
                    "security": {
                        "rowAccessPolicies": [
                            {
                                "name": "auth_filter",
                                "filterPredicate": (
                                    "VKORG IN (SELECT vkorg FROM "
                                    '${ref("sap_foundation", "usr02")} '
                                    "WHERE bname = SESSION_USER())"
                                ),
                                "grantees": ["group:sales@example.com"],
                            }
                        ]
                    },
                }
            }
        ),
        encoding="utf-8",
    )

    cfg = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [{"name": "rls_build_ns", "path": str(ns_root)}],
                "security": {
                    "enabled": True,
                    "pipelineServiceAccount": "df-sa@tgt-proj.iam.gserviceaccount.com",
                },
                "datasets": [
                    {"id": "raw", "projectId": "raw-proj", "datasetId": "sap_raw"},
                    {"id": "cdc", "projectId": "tgt-proj", "datasetId": "sap_cdc"},
                    {"id": "prod", "projectId": "tgt-proj", "datasetId": "sap_rep"},
                ],
                "modules": {
                    "foundation": [
                        {
                            "enabled": True,
                            "moduleId": "test_foundation",
                            "modulePath": "rls_build_ns.foundations.sap_fnd",
                            "dataSourceId": "raw",
                            "dataTargetId": "cdc",
                        }
                    ],
                    "products": [
                        {
                            "enabled": True,
                            "moduleId": "test_product",
                            "modulePath": "rls_build_ns.products.sales_orders",
                            "dataTargetId": "prod",
                            "dependencyBindings": {"sap_foundation": "test_foundation"},
                        }
                    ],
                },
            }
        }
    )

    overrides = PluginOverrides(builders=MappingProxyType({"noop_fnd": _NoopFoundationBuilder}))
    ws = WorkspaceResolver.resolve(cfg, config_dir=tmp_path, plugins=overrides)
    assert not ws.resolution_errors, f"Unexpected errors: {ws.resolution_errors}"

    dist_dir = tmp_path / "dist"
    builder = DataformWorkspaceBuilder(
        ws,
        dist_dir,
        write_credentials=False,
    )
    assert builder.build() is True

    config_js = (dist_dir / "includes" / "config.js").read_text(encoding="utf-8")
    assert '"vbak"' in config_js
    assert '"usr02"' in config_js
    assert '"unused_tbl"' not in config_js

    orders_js = (
        dist_dir / "definitions" / "rls_build_ns" / "products" / "test_product" / "orders.js"
    ).read_text(encoding="utf-8")
    tc = json.loads(orders_js.split("const tableConfig = ", 1)[1].split(";\n", 1)[0])
    grantees = [g for pol in tc["security"]["rowAccessPolicies"] for g in pol["grantees"]]
    assert "serviceAccount:df-sa@tgt-proj.iam.gserviceaccount.com" in grantees


def test_validate_safe_output_dir_rejects_symlinks_and_regular_files(
    tmp_path: pathlib.Path,
) -> None:
    """Symlinked, dangling-symlink, and regular-file output_dir paths fail with CortexBuildError."""
    cfg = GlobalConfig.model_validate({"data": {"bigQueryLocation": "US", "modules": {}}})
    ws = WorkspaceResolver.resolve(cfg, config_dir=tmp_path)

    # 1. Symlink pointing to a safe external directory must raise CortexBuildError without deleting.
    external_target = tmp_path / "external_scratch"
    external_target.mkdir()
    marker = external_target / "keep.txt"
    marker.write_text("preserve me", encoding="utf-8")
    symlink_dir = tmp_path / "dist_symlink"
    symlink_dir.symlink_to(external_target)

    with pytest.raises(CortexBuildError, match="symbolic link"):
        DataformWorkspaceBuilder(ws, symlink_dir, write_credentials=False).build()
    assert symlink_dir.is_symlink()
    assert marker.read_text(encoding="utf-8") == "preserve me"

    # 2. Dangling symlink must also raise CortexBuildError (not FileExistsError on mkdir).
    dangling_link = tmp_path / "dangling_dist"
    dangling_link.symlink_to(tmp_path / "nonexistent_target")
    with pytest.raises(CortexBuildError, match="symbolic link"):
        DataformWorkspaceBuilder(ws, dangling_link, write_credentials=False).build()
    assert dangling_link.is_symlink()

    # 3. Existing regular file must raise CortexBuildError (not NotADirectoryError on rmtree).
    regular_file = tmp_path / "dist_file"
    regular_file.write_text("file contents", encoding="utf-8")
    with pytest.raises(CortexBuildError, match="not a directory"):
        DataformWorkspaceBuilder(ws, regular_file, write_credentials=False).build()
    assert regular_file.read_text(encoding="utf-8") == "file contents"


def test_validate_safe_output_dir_tolerates_unresolvable_home(
    tmp_path: pathlib.Path,
) -> None:
    """Headless containers where Path.home() raises RuntimeError still build and guard paths."""
    workspace_dir = tmp_path / "workspace"
    workspace_dir.mkdir()
    cfg = GlobalConfig.model_validate({"data": {"bigQueryLocation": "US", "modules": {}}})
    ws = WorkspaceResolver.resolve(cfg, config_dir=workspace_dir, workspace_root=workspace_dir)

    with mock.patch.object(
        pathlib.Path,
        "home",
        side_effect=RuntimeError("Could not determine home directory."),
    ):
        safe_out = workspace_dir / "dist"
        assert DataformWorkspaceBuilder(ws, safe_out, write_credentials=False).build() is True
        assert (safe_out / "workflow_settings.yaml").is_file()

        with pytest.raises(CortexBuildError, match="Refusing to clean unsafe build output"):
            DataformWorkspaceBuilder(ws, workspace_dir, write_credentials=False).build()


def test_validate_safe_output_dir_protects_asset_root_namespace_roots_and_assertions(
    tmp_path: pathlib.Path,
) -> None:
    """Blocks output_dir targeting _asset_root, external namespace roots/tiers, or assertions."""
    workspace_dir = tmp_path / "workspace"
    workspace_dir.mkdir()

    ext_parent = tmp_path / "ext_ns_parent"
    ext_ns = ext_parent / "ext_custom_ns"
    (ext_ns / "includes").mkdir(parents=True)
    ext_sentinel = ext_ns / "includes" / "keep.js"
    ext_sentinel.write_text("// preserve external namespace\n", encoding="utf-8")

    tier_parent = tmp_path / "tier_ns_parent"
    tier_ns = tier_parent / "tier_overlay_ns"
    tier_ns.mkdir(parents=True)
    tier_sentinel = tier_ns / "keep_tier.txt"
    tier_sentinel.write_text("preserve tiered namespace", encoding="utf-8")

    pkg_parent = tmp_path / "pkg_parent"
    fake_asset_root = pkg_parent / "src"
    (fake_asset_root / "dataform_includes").mkdir(parents=True)
    asset_sentinel = fake_asset_root / "dataform_includes" / "sentinel.js"
    asset_sentinel.write_text("// preserve package asset root\n", encoding="utf-8")

    assertions_parent = tmp_path / "assertions_parent"
    assertions_dir = assertions_parent / "nested"
    assertions_dir.mkdir(parents=True)
    assertions_file = assertions_dir / "assertions.sqlx"
    assertions_file.write_text("config { type: 'assertion' }\nSELECT 1\n", encoding="utf-8")

    assertions_link_dir = tmp_path / "assertions_link_dir"
    assertions_link_dir.mkdir()
    assertions_link = assertions_link_dir / "linked_assertions.sqlx"
    assertions_link.symlink_to(assertions_file)

    cfg = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [{"name": "ext_custom_ns", "path": str(ext_ns)}],
                "modules": {},
            }
        }
    )

    try:
        base_ws = WorkspaceResolver.resolve(
            cfg,
            config_dir=workspace_dir,
            workspace_root=workspace_dir,
        )
        ws = dataclasses.replace(
            base_ws,
            namespace_root_tiers=MappingProxyType(
                {
                    **base_ws.namespace_root_tiers,
                    "tier_only_ns": (tier_ns,),
                }
            ),
        )

        # 1. Real package _asset_root (e.g. `--output-dir src`) is rejected before rmtree.
        probe_builder = DataformWorkspaceBuilder(
            ws, workspace_dir / "dist_probe", write_credentials=False
        )
        with pytest.raises(CortexBuildError, match="Refusing to clean unsafe build output"):
            DataformWorkspaceBuilder(
                ws, probe_builder._asset_root, write_credentials=False
            )._validate_safe_output_dir()

        # Scratch _asset_root, its ancestor, and subdirectories inside it are protected.
        for bad_asset_out in (fake_asset_root, pkg_parent, fake_asset_root / "dataform_includes"):
            asset_builder = DataformWorkspaceBuilder(ws, bad_asset_out, write_credentials=False)
            asset_builder._asset_root = fake_asset_root
            with pytest.raises(CortexBuildError, match="Refusing to clean unsafe build output"):
                asset_builder.build()
        assert asset_sentinel.read_text(encoding="utf-8") == "// preserve package asset root\n"

        # 2. External namespace roots (namespace_roots and namespace_root_tiers) and ancestors.
        for bad_ns_out in (ext_ns, ext_parent, ext_ns / "includes", tier_ns, tier_parent):
            with pytest.raises(CortexBuildError, match="Refusing to clean unsafe build output"):
                DataformWorkspaceBuilder(ws, bad_ns_out, write_credentials=False).build()
        assert ext_sentinel.read_text(encoding="utf-8") == "// preserve external namespace\n"
        assert tier_sentinel.read_text(encoding="utf-8") == "preserve tiered namespace"

        # 3. Directories containing --assertions (direct parent, ancestor, or symlink container).
        for bad_assert_out in (assertions_dir, assertions_parent):
            with pytest.raises(CortexBuildError, match="Refusing to clean unsafe build output"):
                DataformWorkspaceBuilder(
                    ws,
                    bad_assert_out,
                    assertions_path=assertions_file,
                    write_credentials=False,
                ).build()
        with pytest.raises(CortexBuildError, match="Refusing to clean unsafe build output"):
            DataformWorkspaceBuilder(
                ws,
                assertions_link_dir,
                assertions_path=assertions_link,
                write_credentials=False,
            ).build()
        assert assertions_link.is_symlink()
        assert assertions_file.read_text(encoding="utf-8") == (
            "config { type: 'assertion' }\nSELECT 1\n"
        )

        # 4. A dedicated output dir outside all protected paths still succeeds with assertions.
        safe_dist = workspace_dir / "dist"
        assert (
            DataformWorkspaceBuilder(
                ws,
                safe_dist,
                assertions_path=assertions_file,
                write_credentials=False,
            ).build()
            is True
        )
        assert (safe_dist / "definitions" / "assertions" / "assertions.sqlx").read_text(
            encoding="utf-8"
        ) == "config { type: 'assertion' }\nSELECT 1\n"
    finally:
        LocalNamespaceFinder.reconcile(())


_STAGED_DATAFORM_LOADER_JS = r"""
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

function createWorkspaceLoader(distDir, vars, extraIncludes = {}) {
  const includesDir = path.join(distDir, "includes");
  const cache = new Map();
  let lastAction = null;

  const dataformGlobal = { projectConfig: { vars } };
  const publishFn = (name, cfg) => {
    const action = {
      name,
      cfg,
      _query: null,
      dependencies() { return this; },
      query(fn) {
        this._query = fn;
        return this;
      },
      preOps() { return this; },
      postOps() { return this; },
      tags() { return this; },
      config() { return this; },
    };
    lastAction = action;
    return action;
  };
  const assertFn = () => ({ query() { return this; }, dependencies() { return this; } });

  function resolveIncludeFile(req) {
    const stripped = req.startsWith("includes/")
      ? req.slice("includes/".length)
      : req.startsWith("./")
        ? req.slice(2)
        : req;
    if (Object.prototype.hasOwnProperty.call(extraIncludes, stripped)) {
      return extraIncludes[stripped];
    }
    return path.join(includesDir, stripped);
  }

  function loadInclude(req) {
    const filePath = resolveIncludeFile(req);
    if (cache.has(filePath)) {
      return cache.get(filePath).exports;
    }
    const mod = { exports: {} };
    cache.set(filePath, mod);
    const subCtx = {
      dataform: dataformGlobal,
      global: { publish: publishFn, operate: publishFn, assert: assertFn },
      publish: publishFn,
      operate: publishFn,
      assert: assertFn,
      module: mod,
      exports: mod.exports,
      require: loadInclude,
    };
    if (path.basename(filePath) !== "config.js") {
      subCtx.config = loadInclude("includes/config.js");
    }
    vm.runInNewContext(fs.readFileSync(filePath, "utf8"), subCtx, { filename: filePath });
    return mod.exports;
  }

  const loadedConfig = loadInclude("includes/config.js");

  function renderDefinition(relPath) {
    lastAction = null;
    const defPath = path.join(distDir, relPath);
    const ctx = {
      config: loadedConfig,
      dataform: dataformGlobal,
      global: { publish: publishFn, operate: publishFn, assert: assertFn },
      publish: publishFn,
      operate: publishFn,
      assert: assertFn,
      require: loadInclude,
    };
    vm.runInNewContext(fs.readFileSync(defPath, "utf8"), ctx, { filename: defPath });
    if (!lastAction || typeof lastAction._query !== "function") {
      throw new Error(`Definition ${relPath} did not register a publish().query() callback.`);
    }
    const actionCtx = {
      ref: (...parts) => "`" + parts.join(".") + "`",
      resolve: (...parts) => "`" + parts.join(".") + "`",
      self: () => "`self`",
      dependencies: () => {},
      incremental: () => false,
      when: (cond, sql) => (cond ? sql : ""),
    };
    return lastAction._query(actionCtx);
  }

  return { config: loadedConfig, loadInclude, renderDefinition };
}

const [distDir, varsJson, extraJson, defPathsJson] = process.argv.slice(1);
const vars = JSON.parse(varsJson);
const extraIncludes = JSON.parse(extraJson);
const defPaths = JSON.parse(defPathsJson);
const loader = createWorkspaceLoader(distDir, vars, extraIncludes);
const rendered = {};
for (const [key, relPath] of Object.entries(defPaths)) {
  rendered[key] = loader.renderDefinition(relPath);
}
process.stdout.write(JSON.stringify({ config: loader.config, rendered }));
"""


def _evaluate_staged_workspace(
    dist_dir: pathlib.Path,
    definitions: dict[str, str] | None = None,
    *,
    extra_includes: dict[str, pathlib.Path] | None = None,
) -> tuple[dict[str, Any], dict[str, str]]:
    """Evaluates staged ``includes/config.js`` and optional definitions via real ``includes/``."""
    node_bin = shutil.which("node")
    if node_bin is None:
        pytest.fail("node runtime is required to evaluate staged Dataform includes/config.js")
    wf_settings = yaml.safe_load((dist_dir / "workflow_settings.yaml").read_text(encoding="utf-8"))
    wf_vars = wf_settings.get("vars", {})
    extra_map = {k: str(v) for k, v in (extra_includes or {}).items()}
    proc = subprocess.run(
        [
            node_bin,
            "-e",
            _STAGED_DATAFORM_LOADER_JS,
            str(dist_dir),
            json.dumps(wf_vars),
            json.dumps(extra_map),
            json.dumps(definitions or {}),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    payload = json.loads(proc.stdout)
    return payload["config"], payload["rendered"]


def test_workspace_build_emits_product_module_settings_without_polluting_workflow_vars(
    tmp_path: pathlib.Path,
) -> None:
    """Verifies schemaless + typed product moduleSettings emit cleanly into includes/config.js
    without generating colliding/non-string vars in workflow_settings.yaml.
    """

    class _CustomFinanceSettings(CortexBaseModel):
        reporting_currency: str = pydantic.Field(alias="reportingCurrency")
        fiscal_start_month: int = pydantic.Field(default=4, alias="fiscalStartMonth")
        sap_client: str | None = pydantic.Field(default=None, alias="sapClient")

    class _TypedFinanceBuilder(FlatProductBuilder):
        plugin_id = "typed_finance_test"
        module_settings_schema_cls = _CustomFinanceSettings

    ns_root = tmp_path / "ms_ns"
    for mod_name, builder_id in (
        ("schemaless_a", "flat_product"),
        ("schemaless_b", "flat_product"),
        ("typed_fin", "typed_finance_test"),
    ):
        mod_dir = ns_root / "products" / mod_name
        (mod_dir / "definitions").mkdir(parents=True)
        (mod_dir / "definitions" / "tbl.js").write_text(
            "// ___MODULE_CONTEXT___\n// ___TABLE_CONFIG___\n",
            encoding="utf-8",
        )
        (mod_dir / "manifest.yaml").write_text(
            yaml.safe_dump({"category": "consumption_product", "builder": builder_id}),
            encoding="utf-8",
        )
        (mod_dir / "table_settings.default.yaml").write_text(
            yaml.safe_dump({"tbl": {"materializationType": "view"}}),
            encoding="utf-8",
        )

    cfg = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [{"name": "ms_ns", "path": str(ns_root)}],
                "datasets": [{"id": "tgt", "projectId": "p-proj", "datasetId": "p_ds"}],
                "modules": {
                    "products": [
                        {
                            "moduleId": "prod_a",
                            "modulePath": "ms_ns.products.schemaless_a",
                            "dataTargetId": "tgt",
                            "moduleSettings": {
                                "targetCurrencies": ["EUR", "GBP"],
                                "rateType": "P",
                                "nested": {
                                    "freezing_temp_c": 0.0,
                                    "forecast_init_lookback_days": None,
                                    "flag": False,
                                    "empty": "",
                                },
                            },
                        },
                        {
                            "moduleId": "prod_b",
                            "modulePath": "ms_ns.products.schemaless_b",
                            "dataTargetId": "tgt",
                            "moduleSettings": {
                                "targetCurrencies": ["JPY"],
                                "languages": ["D"],
                            },
                        },
                        {
                            "moduleId": "prod_typed",
                            "modulePath": "ms_ns.products.typed_fin",
                            "dataTargetId": "tgt",
                            "moduleSettings": {"reportingCurrency": "CHF"},
                        },
                    ]
                },
            }
        }
    )

    ws = WorkspaceResolver.resolve(
        cfg,
        config_dir=tmp_path,
        plugins=PluginOverrides(
            builders=MappingProxyType({"typed_finance_test": _TypedFinanceBuilder})
        ),
    )
    assert not ws.resolution_errors

    dist_dir = tmp_path / "dist"
    assert DataformWorkspaceBuilder(ws, dist_dir, write_credentials=False).build() is True

    wf_settings = yaml.safe_load((dist_dir / "workflow_settings.yaml").read_text(encoding="utf-8"))
    wf_vars = wf_settings.get("vars", {})
    assert not any("moduleSettings" in k for k in wf_vars)
    assert "cortex_0" not in wf_vars
    assert "cortex_product_0" not in wf_vars
    assert "cortex_rateType" not in wf_vars
    assert all(isinstance(v, str) for v in wf_vars.values())

    evaluated_config, _ = _evaluate_staged_workspace(dist_dir)
    evaluated_products = evaluated_config["product"]
    assert evaluated_products["prod_a"]["moduleSettings"] == {
        "targetCurrencies": ["EUR", "GBP"],
        "rateType": "P",
        "nested": {
            "freezing_temp_c": 0.0,
            "forecast_init_lookback_days": None,
            "flag": False,
            "empty": "",
        },
    }
    assert evaluated_products["prod_b"]["moduleSettings"] == {
        "targetCurrencies": ["JPY"],
        "languages": ["D"],
    }
    assert evaluated_products["prod_typed"]["moduleSettings"] == {
        "reportingCurrency": "CHF",
        "fiscalStartMonth": 4,
        "sapClient": None,
    }


@pytest.mark.parametrize(
    ("bad_settings", "expected_log"),
    [
        ({"payload": b"binary-blob"}, "Unsupported moduleSettings value of type 'bytes'"),
        ({"threshold": float("nan")}, "Non-finite float value"),
        ({"limit": float("inf")}, "Non-finite float value"),
    ],
)
def test_workspace_build_attributes_invalid_module_settings_to_failing_module(
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
    bad_settings: dict[str, Any],
    expected_log: str,
) -> None:
    """Invalid product moduleSettings fail inside the per-node CortexError handler with
    module attribution rather than crashing later during includes/config.js JSON emission.
    """
    ns_root = tmp_path / "bad_ns"
    mod_dir = ns_root / "products" / "bad_mod"
    (mod_dir / "definitions").mkdir(parents=True)
    (mod_dir / "definitions" / "tbl.js").write_text(
        "// ___MODULE_CONTEXT___\n// ___TABLE_CONFIG___\n",
        encoding="utf-8",
    )
    (mod_dir / "manifest.yaml").write_text(
        yaml.safe_dump({"category": "consumption_product", "builder": "flat_product"}),
        encoding="utf-8",
    )
    (mod_dir / "table_settings.default.yaml").write_text(
        yaml.safe_dump({"tbl": {"materializationType": "view"}}),
        encoding="utf-8",
    )

    cfg = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [{"name": "bad_ns", "path": str(ns_root)}],
                "datasets": [{"id": "tgt", "projectId": "p-proj", "datasetId": "p_ds"}],
                "modules": {
                    "products": [
                        {
                            "moduleId": "offending_product",
                            "modulePath": "bad_ns.products.bad_mod",
                            "dataTargetId": "tgt",
                            "moduleSettings": bad_settings,
                        }
                    ]
                },
            }
        }
    )
    ws = WorkspaceResolver.resolve(cfg, config_dir=tmp_path)
    assert not ws.resolution_errors

    dist_dir = tmp_path / "dist"
    with caplog.at_level(logging.ERROR):
        built = DataformWorkspaceBuilder(ws, dist_dir, write_credentials=False).build()

    assert built is False
    assert any(
        "Failed to process node 'offending_product'" in rec.message and expected_log in rec.message
        for rec in caplog.records
    )


def test_v6_compatibility_products_consume_emitted_module_settings_end_to_end(
    tmp_path: pathlib.Path,
) -> None:
    """Builds real cortex_v6_compatibility products with non-default moduleSettings and
    verifies rendered JS definitions use the configured values rather than hardcoded defaults.
    """
    cfg = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [
                    {"name": "cortex"},
                    {"name": "cortex_v6_compatibility"},
                ],
                "datasets": [
                    {"id": "raw", "projectId": "p", "datasetId": "raw_ds"},
                    {"id": "cdc", "projectId": "p", "datasetId": "cdc_ds"},
                    {"id": "v6", "projectId": "p", "datasetId": "v6_ds"},
                ],
                "modules": {
                    "foundations": [
                        {
                            "moduleId": "erp",
                            "modulePath": "cortex.sap.foundations.sap",
                            "dataSourceId": "raw",
                            "external": True,
                            "moduleSettings": {"sapVersion": "s4", "mandt": "100"},
                        }
                    ],
                    "products": [
                        {
                            "moduleId": "v6_md",
                            "modulePath": "cortex_v6_compatibility.sap.products.master_data",
                            "dataTargetId": "v6",
                            "dependencyBindings": {"sapModule": "erp"},
                        },
                        {
                            "moduleId": "v6_fin",
                            "modulePath": "cortex_v6_compatibility.sap.products.finance",
                            "dataTargetId": "v6",
                            "dependencyBindings": {
                                "sapModule": "erp",
                                "sapMasterData": "v6_md",
                            },
                            "moduleSettings": {
                                "targetCurrencies": ["EUR", "GBP"],
                                "rateType": "P",
                                "languages": ["D"],
                                "costCenterHierarchySubclass": "B200",
                            },
                        },
                        {
                            "moduleId": "v6_fin_default_lang",
                            "modulePath": "cortex_v6_compatibility.sap.products.finance",
                            "dataTargetId": "v6",
                            "dependencyBindings": {
                                "sapModule": "erp",
                                "sapMasterData": "v6_md",
                            },
                            "moduleSettings": {
                                "targetCurrencies": ["EUR"],
                                "rateType": "P",
                            },
                        },
                        {
                            "moduleId": "v6_purch",
                            "modulePath": "cortex_v6_compatibility.sap.products.purchasing",
                            "dataTargetId": "v6",
                            "dependencyBindings": {
                                "sapModule": "erp",
                                "sapMasterData": "v6_md",
                            },
                            "moduleSettings": {
                                "targetCurrencies": ["EUR"],
                                "rateType": "P",
                                "languages": ["D"],
                            },
                        },
                        {
                            "moduleId": "v6_ap",
                            "modulePath": "cortex_v6_compatibility.sap.products.accounts_payable",
                            "dataTargetId": "v6",
                            "dependencyBindings": {
                                "sapModule": "erp",
                                "sapMasterData": "v6_md",
                                "sapFinance": "v6_fin",
                                "sapPurchasing": "v6_purch",
                            },
                            "moduleSettings": {
                                "targetCurrencies": ["EUR", "JPY"],
                                "rateType": "P",
                                "paymentDocTypes": ["ZP"],
                                "cashDiscountTransactionKey": "SKT",
                                "parkedInvoiceStatuses": ["A"],
                                "invoiceDocTypes": ["RE", "KR"],
                            },
                        },
                    ],
                },
            }
        }
    )

    ws = WorkspaceResolver.resolve(cfg, config_dir=tmp_path)
    assert not ws.resolution_errors, f"Unexpected errors: {ws.resolution_errors}"

    dist_dir = tmp_path / "dist"
    assert DataformWorkspaceBuilder(ws, dist_dir, write_credentials=False).build() is True

    _, sql_map = _evaluate_staged_workspace(
        dist_dir,
        {
            "ap": "definitions/cortex_v6_compatibility/sap/products/v6_ap/accounts_payable.js",
            "apTurnover": (
                "definitions/cortex_v6_compatibility/sap/products/v6_ap/"
                "accounts_payable_turnover.js"
            ),
            "balanceSheet": (
                "definitions/cortex_v6_compatibility/sap/products/v6_fin/balance_sheet.js"
            ),
            "costCenters": (
                "definitions/cortex_v6_compatibility/sap/products/v6_fin/cost_centers.js"
            ),
            "ar": (
                "definitions/cortex_v6_compatibility/sap/products/v6_fin/"
                "accounting_documents_receivable.js"
            ),
            "fsvDefault": (
                "definitions/cortex_v6_compatibility/sap/products/"
                "v6_fin_default_lang/fsv_hierarchy_flattened.js"
            ),
            "bsDefault": (
                "definitions/cortex_v6_compatibility/sap/products/"
                "v6_fin_default_lang/balance_sheet.js"
            ),
        },
    )

    assert 'UNNEST(["EUR","JPY"])' in sql_map["ap"]
    assert "ExchangeRateType_KURST = 'P'" in sql_map["ap"]
    assert "IN ('ZP')" in sql_map["ap"]
    assert "'SKT'" in sql_map["ap"]
    assert "IN ('A')" in sql_map["ap"]
    assert "IN ('RE', 'KR')" in sql_map["apTurnover"]
    assert 'UNNEST(["EUR","GBP"])' in sql_map["balanceSheet"]
    assert "ExchangeRateType_KURST = 'P'" in sql_map["balanceSheet"]
    assert 'UNNEST(["D"])' in sql_map["balanceSheet"]
    assert "subclass = 'B200'" in sql_map["costCenters"]
    assert "WHERE kurst = 'P' AND tcurr = 'EUR'" in sql_map["ar"]
    # Omitting languages preserves distinct table defaults: ['E', 'S'] for flattened hierarchies,
    # ['E'] for balance_sheet / profit_and_loss.
    assert 'UNNEST(["E","S"])' in sql_map["fsvDefault"]
    assert 'UNNEST(["E"])' in sql_map["bsDefault"]


def test_weather_risk_sample_consumes_emitted_module_settings_end_to_end(
    tmp_path: pathlib.Path,
) -> None:
    """Verifies ``weathernext_config_common.js`` reads emitted ``moduleSettings`` against
    real compiled ``tableConfig`` objects (both sparse and shipped default-filter layouts).
    """
    repo_root = pathlib.Path(__file__).resolve().parents[3]
    wx_config_path = (
        repo_root
        / "src"
        / "data_modules"
        / "cortex_samples"
        / "includes"
        / "weathernext_config_common.js"
    )
    shipped_table_settings = yaml.safe_load(
        (
            repo_root
            / "src"
            / "data_modules"
            / "cortex_samples"
            / "sap_bdc"
            / "products"
            / "supplier_plant_weather_risk_insights"
            / "table_settings.default.yaml"
        ).read_text(encoding="utf-8")
    )

    def_body = (
        "// ___MODULE_CONTEXT___\n"
        "// ___TABLE_CONFIG___\n"
        "const moduleConfig = config.product[moduleContext.moduleId];\n"
        'const wxCommon = require("includes/weathernext_config_common.js");\n'
        'const publisher = require("includes/publisher.js");\n'
        "const resolved = wxCommon.getWeatherAndScheduleConfig(moduleConfig, tableConfig);\n"
        'publisher.publish(tableConfig.tableName, { type: "view" }).query(\n'
        "  () => JSON.stringify(resolved)\n"
        ");\n"
    )
    ns_root = tmp_path / "wx_ns"
    mod_dir = ns_root / "products" / "wx_demo"
    (mod_dir / "definitions").mkdir(parents=True)
    for stem in ("wx_sparse", "wx_plant_risk", "wx_inbound"):
        (mod_dir / "definitions" / f"{stem}.js").write_text(def_body, encoding="utf-8")
    (mod_dir / "manifest.yaml").write_text(
        yaml.safe_dump({"category": "consumption_product", "builder": "flat_product"}),
        encoding="utf-8",
    )
    (mod_dir / "table_settings.default.yaml").write_text(
        yaml.safe_dump(
            {
                "wx_sparse": {"materializationType": "view"},
                "wx_plant_risk": {
                    "materializationType": "view",
                    "filters": shipped_table_settings["supplier_plant_weather_risk_insights"][
                        "filters"
                    ],
                },
                "wx_inbound": {
                    "materializationType": "table",
                    "filters": shipped_table_settings["inbound_delivery_insights"]["filters"],
                },
            }
        ),
        encoding="utf-8",
    )

    cfg = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [{"name": "wx_ns", "path": str(ns_root)}],
                "datasets": [{"id": "tgt", "projectId": "p", "datasetId": "ds"}],
                "modules": {
                    "products": [
                        {
                            "moduleId": "wx_prod",
                            "modulePath": "wx_ns.products.wx_demo",
                            "dataTargetId": "tgt",
                            "moduleSettings": {
                                "sap_client": None,
                                "source_tables": {
                                    "city_directory_table": "custom_city_directory",
                                    "port_directory_table": "custom_port_directory",
                                },
                                "weather_thresholds": {
                                    "freezing_temp_c": -5.0,
                                    "severe_1hr_precip_mm": 0.0,
                                    "swell_wind_cutoff_mps": 9.5,
                                    "forecast_init_lookback_days": None,
                                },
                                "country_name_iso_overrides": {"CUSTOMLAND": "CL"},
                            },
                        }
                    ]
                },
            }
        }
    )
    ws = WorkspaceResolver.resolve(cfg, config_dir=tmp_path)
    assert not ws.resolution_errors

    dist_dir = tmp_path / "dist"
    assert DataformWorkspaceBuilder(ws, dist_dir, write_credentials=False).build() is True

    _, rendered = _evaluate_staged_workspace(
        dist_dir,
        {
            "sparse": "definitions/wx_ns/products/wx_prod/wx_sparse.js",
            "plant_risk": "definitions/wx_ns/products/wx_prod/wx_plant_risk.js",
            "inbound": "definitions/wx_ns/products/wx_prod/wx_inbound.js",
        },
        extra_includes={"weathernext_config_common.js": wx_config_path},
    )

    # Sparse table (no table_settings filters): emitted moduleSettings flow through intact,
    # preserving negative float, falsy zero, and explicit null values.
    sparse_cfg = json.loads(rendered["sparse"])
    assert sparse_cfg["sapClient"] is None
    assert sparse_cfg["cityDirectoryTable"] == "custom_city_directory"
    assert sparse_cfg["portDirectoryTable"] == "custom_port_directory"
    assert sparse_cfg["freezingTempCutoff"] == -5.0
    assert sparse_cfg["severe1hrPrecipCutoff"] == 0.0
    assert sparse_cfg["swellWindCutoff"] == 9.5
    assert sparse_cfg["forecastInitLookbackDays"] is None
    assert sparse_cfg["countryNameIsoOverrides"] == {"CUSTOMLAND": "CL"}

    # Compiled tableConfig populated with shipped supplier_plant_weather_risk_insights filters:
    # unshadowed moduleSettings keys take effect while tableConfig.filters retain precedence.
    plant_cfg = json.loads(rendered["plant_risk"])
    assert plant_cfg["sapClient"] is None
    assert plant_cfg["cityDirectoryTable"] == "custom_city_directory"
    assert plant_cfg["portDirectoryTable"] == "custom_port_directory"
    assert plant_cfg["swellWindCutoff"] == 9.5
    assert plant_cfg["countryNameIsoOverrides"] == {"CUSTOMLAND": "CL"}
    assert plant_cfg["freezingTempCutoff"] == 0.0
    assert plant_cfg["forecastInitLookbackDays"] == 7

    # Compiled tableConfig populated with shipped inbound_delivery_insights filters:
    # filters.sap_client ('100') shadows moduleSettings.sap_client (None).
    inbound_cfg = json.loads(rendered["inbound"])
    assert inbound_cfg["sapClient"] == "100"
    assert inbound_cfg["cityDirectoryTable"] == "custom_city_directory"
    assert inbound_cfg["countryNameIsoOverrides"] == {"CUSTOMLAND": "CL"}

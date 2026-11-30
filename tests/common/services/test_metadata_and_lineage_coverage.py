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

"""Unit tests for collect_foundation_queries, LineageService, and single-pass metadata CLI."""

from __future__ import annotations

import argparse
import pathlib
from unittest.mock import patch

import pytest
import yaml

from common.errors import CortexConfigError
from common.schemas.config_schema import GlobalConfig
from common.schemas.metadata_schema import (
    ColumnMetadata,
    DependencyReference,
    TableMetadata,
    TableProperties,
)
from common.services.dataform_compiler import DataformCompilationGraph
from common.services.lineage_service import UNKNOWN_CATEGORY, LineageService
from common.services.metadata_extractors.foundation_extractor import extract_foundation_metadata
from common.services.metadata_manager import MetadataManager, collect_foundation_queries
from common.services.sql_rewriter import build_inlined_product_query
from common.services.workspace_resolver import WorkspaceResolver
from tools.metadata import handle_fetch, load_resolved_workspace, main


def test_collect_foundation_queries_3part_key_filtering_and_empty_query_skip(
    tmp_path: pathlib.Path,
) -> None:
    """collect_foundation_queries keys by (project, dataset, table), filters modules/categories,
    and skips entries without a non-empty compiled_query.
    """
    manager = MetadataManager(workspace_root=tmp_path)

    # Two foundations with the same table name in distinct projects/datasets
    manager.save_table_metadata(
        TableMetadata(
            category="foundations",
            module_id="erp_s4",
            project_id="Proj-S4",
            dataset_id="S4_FND",
            table_name="KNA1",
            compiled_query="SELECT kunnr FROM `proj-s4.s4_raw.kna1`",
        )
    )
    manager.save_table_metadata(
        TableMetadata(
            category="foundations",
            module_id="erp_ecc",
            project_id="Proj-ECC",
            dataset_id="ECC_FND",
            table_name="kna1",
            compiled_query="SELECT kunnr FROM `proj-ecc.ecc_raw.kna1`",
        )
    )
    # Foundation entries with missing or empty compiled_query are skipped
    manager.save_table_metadata(
        TableMetadata(
            category="foundations",
            module_id="erp_s4",
            project_id="Proj-S4",
            dataset_id="S4_FND",
            table_name="empty_tbl",
            compiled_query="",
        )
    )
    manager.save_table_metadata(
        TableMetadata(
            category="foundations",
            module_id="erp_s4",
            project_id="Proj-S4",
            dataset_id="S4_FND",
            table_name="none_tbl",
            compiled_query=None,
        )
    )
    # Product, raw, and catalog entries
    manager.save_table_metadata(
        TableMetadata(
            category="products",
            module_id="sales_prod",
            project_id="Proj-S4",
            dataset_id="MARTS",
            table_name="customer_mart",
            compiled_query="SELECT kunnr FROM `proj-s4.s4_fnd.kna1`",
        )
    )
    manager.save_table_metadata(
        TableMetadata(
            category="raw",
            data_source_id="s4_raw",
            project_id="Proj-S4",
            dataset_id="S4_RAW",
            table_name="kna1",
            compiled_query="SELECT * FROM raw_should_be_ignored",
        )
    )

    fnd_only = collect_foundation_queries(manager)
    assert fnd_only == {
        ("proj-s4", "s4_fnd", "kna1"): "SELECT kunnr FROM `proj-s4.s4_raw.kna1`",
        ("proj-ecc", "ecc_fnd", "kna1"): "SELECT kunnr FROM `proj-ecc.ecc_raw.kna1`",
    }

    filtered = collect_foundation_queries(manager, module_ids={"erp_s4"})
    assert filtered == {
        ("proj-s4", "s4_fnd", "kna1"): "SELECT kunnr FROM `proj-s4.s4_raw.kna1`",
    }

    with_products = collect_foundation_queries(manager, include_products=True)
    assert with_products == {
        ("proj-s4", "s4_fnd", "kna1"): "SELECT kunnr FROM `proj-s4.s4_raw.kna1`",
        ("proj-ecc", "ecc_fnd", "kna1"): "SELECT kunnr FROM `proj-ecc.ecc_raw.kna1`",
        ("proj-s4", "marts", "customer_mart"): "SELECT kunnr FROM `proj-s4.s4_fnd.kna1`",
    }


def test_extract_and_collect_foundation_queries_from_compiled_graph_dict(
    tmp_path: pathlib.Path,
) -> None:
    """Compiled graph dict with tables, views, operations, unrelated datasets, and empty queries
    populates foundation metadata cleanly for collect_foundation_queries.
    """
    raw_graph_dict = {
        "tables": [
            {
                "name": "opportunity",
                "type": "table",
                "target": {"database": "acme-dwh", "schema": "crm_core", "name": "opportunity"},
                "fileName": "definitions/cortex/sfdc/foundations/crm/opportunity.sqlx",
                "query": "SELECT Id, Amount FROM `acme-raw.sf_landing.opportunity`",
            },
            {
                "name": "account_view",
                "type": "view",
                "target": {"database": "acme-dwh", "schema": "crm_core", "name": "account_view"},
                "fileName": "definitions/cortex/sfdc/foundations/crm/account_view.sqlx",
                "query": "SELECT Id, Name FROM `acme-raw.sf_landing.account`",
            },
            {
                "name": "empty_model",
                "type": "table",
                "target": {"database": "acme-dwh", "schema": "crm_core", "name": "empty_model"},
                "fileName": "definitions/cortex/sfdc/foundations/crm/empty_model.sqlx",
                "query": "",
            },
            {
                "name": "unrelated_tbl",
                "type": "table",
                "target": {
                    "database": "acme-dwh",
                    "schema": "other_dataset",
                    "name": "unrelated_tbl",
                },
                "fileName": "definitions/cortex/sfdc/foundations/crm/unrelated_tbl.sqlx",
                "query": "SELECT 1 AS id",
            },
        ],
        "operations": [
            {
                "target": {"database": "acme-dwh", "schema": "crm_core", "name": "cdc_lead"},
                "fileName": "definitions/cortex/sfdc/foundations/crm/cdc_lead.sqlx",
                "queries": [
                    "CREATE OR REPLACE TABLE `acme-dwh.crm_core.cdc_lead` AS "
                    "SELECT Id FROM `acme-raw.sf_landing.lead`"
                ],
            }
        ],
    }
    graph = DataformCompilationGraph.model_validate(raw_graph_dict)
    manager = MetadataManager(workspace_root=tmp_path)
    workspace = WorkspaceResolver.resolve(
        GlobalConfig.model_validate(
            {
                "data": {
                    "bigQueryLocation": "US",
                    "datasets": [
                        {"id": "crm_landing", "projectId": "acme-raw", "datasetId": "sf_landing"},
                        {"id": "crm_core", "projectId": "acme-dwh", "datasetId": "crm_core"},
                    ],
                    "modules": {
                        "foundations": [
                            {
                                "moduleId": "crm",
                                "modulePath": "cortex.sfdc.foundations.sfdc",
                                "dataSourceId": "crm_landing",
                                "dataTargetId": "crm_core",
                            }
                        ]
                    },
                }
            }
        )
    )
    target_info = {
        "module_id": "crm",
        "definitions_dir": "definitions/cortex/sfdc/foundations/crm",
        "data_source_id": "crm_landing",
        "raw_project_id": "",
        "raw_dataset_id": "",
        "target_project_id": "acme-dwh",
        "target_dataset_id": "crm_core",
    }

    extract_foundation_metadata(
        target_info=target_info,
        graph=graph,
        manager=manager,
        workspace=workspace,
        use_ddic=False,
    )

    queries = collect_foundation_queries(manager)
    assert set(queries) == {
        ("acme-dwh", "crm_core", "opportunity"),
        ("acme-dwh", "crm_core", "account_view"),
        ("acme-dwh", "crm_core", "cdc_lead"),
    }
    assert "sf_landing.opportunity" in queries[("acme-dwh", "crm_core", "opportunity")]
    assert "sf_landing.account" in queries[("acme-dwh", "crm_core", "account_view")]
    assert "sf_landing.lead" in queries[("acme-dwh", "crm_core", "cdc_lead")]


def test_inlining_disambiguates_same_table_across_projects_and_datasets() -> None:
    """build_inlined_product_query disambiguates 3-tuple keys across projects and datasets."""
    product_sql = (
        "SELECT a.kunnr, b.kunnr AS b_kunnr "
        "FROM `proj-a.shared_fnd.kna1` AS a "
        "JOIN `proj-b.shared_fnd.kna1` AS b ON a.kunnr = b.kunnr "
        "JOIN `proj-a.unrelated.kna1` AS u ON a.kunnr = u.kunnr"
    )
    queries = {
        ("proj-a", "shared_fnd", "kna1"): "SELECT kunnr FROM `proj-a.raw_a.kna1`",
        ("proj-b", "shared_fnd", "kna1"): "SELECT kunnr FROM `proj-b.raw_b.kna1`",
    }
    inlined = build_inlined_product_query(product_sql, queries)
    assert "proj_a__shared_fnd__kna1" in inlined
    assert "proj_b__shared_fnd__kna1" in inlined
    assert "raw_a" in inlined and "raw_b" in inlined
    assert "`proj-a.unrelated.kna1`" in inlined or "unrelated.kna1" in inlined


def test_column_lineage_unknown_category_never_guesses_module(tmp_path: pathlib.Path) -> None:
    """Unclassified dataset/table references resolve to UNKNOWN_CATEGORY without guessing."""
    manager = MetadataManager(workspace_root=tmp_path)
    manager.save_table_metadata(
        TableMetadata(
            category="raw",
            data_source_id="crm_landing",
            project_id="acme-raw",
            dataset_id="sf_landing",
            table_name="opportunity",
            columns=[
                ColumnMetadata(name="Id", data_type="STRING"),
                ColumnMetadata(name="Amount", data_type="NUMERIC"),
            ],
        )
    )
    manager.save_table_metadata(
        TableMetadata(
            category="foundations",
            module_id="crm",
            project_id="acme-dwh",
            dataset_id="crm_core",
            table_name="opportunity",
            columns=[
                ColumnMetadata(name="Id", data_type="STRING"),
                ColumnMetadata(name="Amount", data_type="NUMERIC"),
            ],
            compiled_query="SELECT Id, Amount FROM `acme-raw.sf_landing.opportunity`",
            table_properties=TableProperties(
                dependencies=[
                    DependencyReference(
                        category="raw",
                        data_source_id="crm_landing",
                        table_name="opportunity",
                    )
                ]
            ),
        )
    )
    manager.save_table_metadata(
        TableMetadata(
            category="products",
            module_id="pipeline",
            project_id="acme-dwh",
            dataset_id="marts",
            table_name="opportunity_pipeline",
            columns=[
                ColumnMetadata(name="amount", data_type="NUMERIC"),
                ColumnMetadata(name="mystery_flag", data_type="STRING"),
            ],
            compiled_query=(
                "SELECT opp.Amount AS amount, ext.flag AS mystery_flag "
                "FROM `acme-dwh.crm_core.opportunity` AS opp "
                "JOIN `acme-dwh.unclassified_ds.external_lookup` AS ext ON opp.Id = ext.id"
            ),
            table_properties=TableProperties(
                dependencies=[
                    DependencyReference(
                        category="foundations",
                        module_id="crm",
                        table_name="opportunity",
                    )
                ]
            ),
        )
    )

    service = LineageService(manager=manager)
    unknown_res = service.get_column_lineage("pipeline", "opportunity_pipeline", "mystery_flag")
    assert unknown_res is not None
    labels = {
        (s.category, s.module_id) for s in unknown_res.direct_sources + unknown_res.root_sources
    }
    assert labels == {(UNKNOWN_CATEGORY, "")}
    assert not any(m in {"erp", "sap_raw", "crm", "crm_landing"} for _, m in labels)

    # Formatting helpers handle UNKNOWN_CATEGORY cleanly without crashing
    tree_out = service.format_column_lineage_tree(unknown_res)
    mermaid_out = service.format_multi_column_mermaid([unknown_res])
    assert "external_lookup" in tree_out
    assert "external_lookup" in mermaid_out


def test_multi_hop_transitive_product_to_product_lineage(tmp_path: pathlib.Path) -> None:
    """LineageService traces lineage across foundation -> product_a -> product_b."""
    manager = MetadataManager(workspace_root=tmp_path)
    manager.save_table_metadata(
        TableMetadata(
            category="raw",
            data_source_id="crm_landing",
            project_id="acme-raw",
            dataset_id="sf_landing",
            table_name="opportunity",
            columns=[
                ColumnMetadata(name="Id", data_type="STRING"),
                ColumnMetadata(name="Amount", data_type="NUMERIC"),
            ],
        )
    )
    manager.save_table_metadata(
        TableMetadata(
            category="foundations",
            module_id="crm",
            project_id="acme-dwh",
            dataset_id="crm_core",
            table_name="opportunity",
            columns=[
                ColumnMetadata(name="Id", data_type="STRING"),
                ColumnMetadata(name="Amount", data_type="NUMERIC"),
            ],
            compiled_query="SELECT Id, Amount FROM `acme-raw.sf_landing.opportunity`",
            table_properties=TableProperties(
                dependencies=[
                    DependencyReference(
                        category="raw",
                        data_source_id="crm_landing",
                        table_name="opportunity",
                    )
                ]
            ),
        )
    )
    manager.save_table_metadata(
        TableMetadata(
            category="products",
            module_id="product_a",
            project_id="acme-dwh",
            dataset_id="marts_stage",
            table_name="opportunity_stage",
            columns=[
                ColumnMetadata(name="Id", data_type="STRING"),
                ColumnMetadata(name="weighted_amount", data_type="NUMERIC"),
            ],
            compiled_query=(
                "SELECT opp.Id AS Id, opp.Amount * 2 AS weighted_amount "
                "FROM `acme-dwh.crm_core.opportunity` AS opp"
            ),
            table_properties=TableProperties(
                dependencies=[
                    DependencyReference(
                        category="foundations",
                        module_id="crm",
                        table_name="opportunity",
                    )
                ]
            ),
        )
    )
    manager.save_table_metadata(
        TableMetadata(
            category="products",
            module_id="product_b",
            project_id="acme-dwh",
            dataset_id="marts_exec",
            table_name="revenue_summary",
            columns=[
                ColumnMetadata(name="total_weighted", data_type="NUMERIC"),
            ],
            compiled_query=(
                "SELECT SUM(stg.weighted_amount) AS total_weighted "
                "FROM `acme-dwh.marts_stage.opportunity_stage` AS stg"
            ),
            table_properties=TableProperties(
                dependencies=[
                    DependencyReference(
                        category="products",
                        module_id="product_a",
                        table_name="opportunity_stage",
                    )
                ]
            ),
        )
    )

    service = LineageService(manager=manager)
    col_res = service.get_column_lineage("product_b", "revenue_summary", "total_weighted")
    assert col_res is not None

    # Direct hop points to product_a.opportunity_stage.weighted_amount
    direct_tuples = [
        (s.category, s.module_id, s.table_name, s.column_name) for s in col_res.direct_sources
    ]
    assert direct_tuples == [("products", "product_a", "opportunity_stage", "weighted_amount")]

    # Transitive root hop resolves all the way through product_a and foundation to raw crm_landing
    root_tuples = [
        (s.category, s.module_id, s.table_name, s.column_name) for s in col_res.root_sources
    ]
    assert root_tuples == [("raw", "crm_landing", "opportunity", "amount")]
    assert col_res.root_sources[0].data_type == "NUMERIC"

    # Recursive upstream chain: product_b -> product_a -> foundation (crm)
    assert len(col_res.upstream) == 1
    hop_product_a = col_res.upstream[0]
    assert (hop_product_a.target_category, hop_product_a.target_module_id) == (
        "products",
        "product_a",
    )
    assert len(hop_product_a.upstream) == 1
    hop_foundation = hop_product_a.upstream[0]
    assert (hop_foundation.target_category, hop_foundation.target_module_id) == (
        "foundations",
        "crm",
    )

    # Table-level lineage also captures product_b -> product_a -> crm -> crm_landing
    tbl_res = service.get_table_lineage("product_b", "revenue_summary")
    assert tbl_res is not None
    assert tbl_res.target.upstream[0].module_id == "product_a"
    assert tbl_res.target.upstream[0].upstream[0].module_id == "crm"
    assert tbl_res.target.upstream[0].upstream[0].upstream[0].module_id == "crm_landing"

    stage_lineage = service.get_table_lineage("product_a", "opportunity_stage")
    assert stage_lineage is not None
    assert any(c["moduleId"] == "product_b" for c in stage_lineage.downstream_consumers)


def test_cyclic_product_dependencies_terminate_cleanly(tmp_path: pathlib.Path) -> None:
    """_upstream_foundation_deps breaks cycles between products via its visited set."""
    manager = MetadataManager(workspace_root=tmp_path)
    meta_a = TableMetadata(
        category="products",
        module_id="prod_a",
        project_id="p",
        dataset_id="ds",
        table_name="tbl_a",
        table_properties=TableProperties(
            dependencies=[
                DependencyReference(category="products", module_id="prod_b", table_name="tbl_b")
            ]
        ),
    )
    meta_b = TableMetadata(
        category="products",
        module_id="prod_b",
        project_id="p",
        dataset_id="ds",
        table_name="tbl_b",
        table_properties=TableProperties(
            dependencies=[
                DependencyReference(category="products", module_id="prod_a", table_name="tbl_a")
            ]
        ),
    )
    manager.save_table_metadata(meta_a)
    manager.save_table_metadata(meta_b)

    service = LineageService(manager=manager)
    deps = service._upstream_foundation_deps(meta_a)
    assert len(deps) == 2


def test_metadata_cli_fetch_resolves_workspace_once_and_propagates_type_error(
    tmp_path: pathlib.Path,
) -> None:
    """CLI fetch loads and resolves WorkspaceResolver.resolve once, and never swallows TypeError."""
    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    cfg_file = cfg_dir / "config.yaml"
    cfg_payload = {
        "buildEnvironment": {"buildProjectId": "test-build-proj"},
        "data": {
            "bigQueryLocation": "US",
            "datasets": [
                {"id": "sap_raw", "projectId": "raw-proj", "datasetId": "SAP_RAW"},
                {"id": "sap_fnd", "projectId": "tgt-proj", "datasetId": "SAP_FND"},
            ],
            "modules": {
                "foundations": [
                    {
                        "moduleId": "erp",
                        "modulePath": "cortex.sap.foundations.sap",
                        "dataSourceId": "sap_raw",
                        "dataTargetId": "sap_fnd",
                        "moduleSettings": {"sapVersion": "ecc", "mandt": "100"},
                    }
                ],
                "products": [],
            },
        },
    }
    cfg_file.write_text(yaml.safe_dump(cfg_payload), encoding="utf-8")

    with (
        patch.object(WorkspaceResolver, "resolve", wraps=WorkspaceResolver.resolve) as spy_resolve,
        patch(
            "tools.metadata.compile_and_extract_manifest",
            return_value=DataformCompilationGraph(),
        ) as mock_compile,
        patch("tools.metadata.extract_foundation_metadata", return_value={"foundations": 1}),
    ):
        rc = main(["fetch", "-c", str(cfg_file), "-w", str(tmp_path)])
        assert rc == 0
        assert spy_resolve.call_count == 1
        assert mock_compile.call_args.kwargs["workspace"] is not None

    # Verify TypeError inside compile_and_extract_manifest is NOT swallowed by a fallback shim
    workspace = WorkspaceResolver.resolve(GlobalConfig.model_validate(cfg_payload))
    manager = MetadataManager(workspace_root=tmp_path)
    args = argparse.Namespace(
        discover_only=False,
        keep_temp=False,
        strict=False,
        no_ddic=True,
        module_id="erp",
        table_name=None,
        pos_module_id="erp",
        pos_table_name=None,
    )
    with (
        patch("tools.metadata.compile_and_extract_manifest", side_effect=TypeError("boom")),
        pytest.raises(TypeError, match="boom"),
    ):
        handle_fetch(
            args=args,
            manager=manager,
            workspace=workspace,
            config_file=cfg_file,
            workspace_root=tmp_path,
        )


def test_load_resolved_workspace_raises_config_error_on_missing_or_invalid_config(
    tmp_path: pathlib.Path,
) -> None:
    """load_resolved_workspace raises CortexConfigError when config is missing or invalid."""
    missing = tmp_path / "missing.yaml"
    with pytest.raises(CortexConfigError, match="Config file not found"):
        load_resolved_workspace(missing)

    invalid = tmp_path / "invalid.yaml"
    invalid.write_text(
        yaml.safe_dump(
            {
                "data": {
                    "bigQueryLocation": "US",
                    "modules": {
                        "foundations": [
                            {
                                "moduleId": "erp",
                                "modulePath": "cortex.sap.foundations.sap",
                                "dataSourceId": "missing_ds",
                                "dataTargetId": "missing_tgt",
                            }
                        ]
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(CortexConfigError, match="Configuration validation failed"):
        load_resolved_workspace(invalid, workspace_root=tmp_path)

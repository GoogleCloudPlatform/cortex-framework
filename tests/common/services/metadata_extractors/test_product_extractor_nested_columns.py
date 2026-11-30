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

"""Unit tests for nested STRUCT reconstruction in offline product metadata extraction."""

from __future__ import annotations

import pathlib

import yaml

from common.builders.flat_product_builder import FlatProductBuilder
from common.schemas import config_schema, table_settings_schema
from common.schemas.enums import ModuleCategory
from common.schemas.manifest_schema import ManifestConfig
from common.schemas.workspace_schema import ResolvedProductModule, ResolvedWorkspace
from common.services.dataform_compiler import (
    DataformActionDescriptor,
    DataformColumnDescriptor,
    DataformCompilationGraph,
    DataformTableAction,
    DataformTarget,
)
from common.services.metadata_extractors.product_extractor import (
    _build_columns_from_action_descriptors,
    _build_product_target_info,
    extract_product_metadata,
)
from common.services.metadata_manager import MetadataManager


def test_build_columns_from_action_descriptors_nested_hierarchy() -> None:
    """Multi-segment Dataform column paths reconstruct recursive RECORD trees."""
    descriptors = [
        DataformColumnDescriptor(path=["case_id"], description="Compiled case ID"),
        DataformColumnDescriptor(path=["case_comments", "case_id"], description="Child fallback"),
        DataformColumnDescriptor(path=["case_comments", "comment_body"], description="Body text"),
        # Parent descriptor arriving after children must keep RECORD type & existing fields
        DataformColumnDescriptor(path=["case_comments"], description="Compiled parent desc"),
        # Empty path is skipped cleanly
        DataformColumnDescriptor(path=[], description="Ignored"),
        # Multi-level nesting + parent descriptor before children
        DataformColumnDescriptor(path=["outer_struct"], description="Outer compiled"),
        DataformColumnDescriptor(
            path=["outer_struct", "inner_struct", "leaf_col"],
            description="Leaf compiled",
        ),
    ]
    annot_col_descs = {
        "case_id": "Case Unique Identifier",
        "case_comments.case_id": "Parent Case Identifier",
        "outer_struct.inner_struct": "Inner Struct Annotated",
    }

    cols = _build_columns_from_action_descriptors(
        descriptors,
        annot_col_descs,
        uk_set={"case_id"},
    )

    assert [c.name for c in cols] == ["case_id", "case_comments", "outer_struct"]
    assert all("." not in c.name for c in cols)

    case_id_col = cols[0]
    assert case_id_col.data_type == "STRING"
    assert case_id_col.description == "Case Unique Identifier"
    assert case_id_col.is_unique_key is True
    assert case_id_col.fields == []

    comments_col = cols[1]
    assert comments_col.data_type == "RECORD"
    assert comments_col.description == "Compiled parent desc"
    assert [f.name for f in comments_col.fields] == ["case_id", "comment_body"]
    assert comments_col.fields[0].data_type == "STRING"
    assert comments_col.fields[0].description == "Parent Case Identifier"
    assert comments_col.fields[0].is_unique_key is False
    assert comments_col.fields[1].description == "Body text"

    outer_col = cols[2]
    assert outer_col.data_type == "RECORD"
    assert outer_col.description == "Outer compiled"
    assert len(outer_col.fields) == 1
    inner_col = outer_col.fields[0]
    assert inner_col.name == "inner_struct"
    assert inner_col.data_type == "RECORD"
    assert inner_col.description == "Inner Struct Annotated"
    assert [f.name for f in inner_col.fields] == ["leaf_col"]
    assert inner_col.fields[0].data_type == "STRING"
    assert inner_col.fields[0].description == "Leaf compiled"


def test_extract_product_metadata_offline_reconstructs_nested_columns(
    tmp_path: pathlib.Path,
) -> None:
    """extract_product_metadata saves hierarchical ColumnMetadata when BigQuery is absent."""
    mod_dir = tmp_path / "case_management"
    ann_dir = mod_dir / "annotations"
    ann_dir.mkdir(parents=True)
    (ann_dir / "case_management.yaml").write_text(
        yaml.safe_dump(
            {
                "description": "Case management analytics mart",
                "fields": [
                    {"name": "case_id", "description": "Case Identifier"},
                    {
                        "name": "case_comments",
                        "description": "Associated Case Comments",
                        "fields": [
                            {"name": "case_id", "description": "Case ID"},
                            {"name": "comment_body", "description": "Comment Text"},
                        ],
                    },
                ],
            }
        ),
        encoding="utf-8",
    )

    cfg = config_schema.GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "datasets": [{"id": "mart_ds", "projectId": "tgt-proj", "datasetId": "marts"}],
                "modules": {
                    "product": [
                        {
                            "enabled": True,
                            "moduleId": "case_management",
                            "modulePath": "cortex.sfdc.products.case_management",
                            "dataTargetId": "mart_ds",
                            "inlineTableSettings": {
                                "case_management": {
                                    "enabled": True,
                                    "materializationType": "table",
                                    "assertions": {
                                        "standardRules": [
                                            {"ruleType": "unique_key", "columns": ["case_id"]}
                                        ]
                                    },
                                }
                            },
                        }
                    ]
                },
            }
        }
    )
    p_mod_cfg = cfg.data.modules.product[0]
    p_ts = table_settings_schema.GenericProductTableSettings.model_validate(
        p_mod_cfg.inline_table_settings
    )
    p_mod = ResolvedProductModule(
        module_id="case_management",
        module_path="cortex.sfdc.products.case_management",
        namespace="cortex",
        enabled=True,
        category=ModuleCategory.COMPOSITE_PRODUCT,
        manifest=ManifestConfig(category=ModuleCategory.COMPOSITE_PRODUCT),
        module_dir=mod_dir,
        namespace_root=tmp_path,
        definitions_dir="definitions/case_management",
        builder_cls=FlatProductBuilder,  # type: ignore[arg-type]
        module_settings=None,
        table_settings=p_ts,
        effective_table_settings=p_ts.get_table_map(),
        table_settings_file=None,
        domain_variants={},
        resolved_dependencies={},
        config=p_mod_cfg,
        target_dataset=cfg.data.datasets[0],
        published_tables=("case_management",),
    )
    workspace = ResolvedWorkspace(
        global_config=cfg,
        config_dir=tmp_path,
        workspace_root=tmp_path,
        namespace_roots={"cortex": tmp_path},
        datasets={"mart_ds": cfg.data.datasets[0]},
        catalogs=(),
        all_catalogs=(),
        foundations=(),
        all_foundations=(),
        products=(p_mod,),
        all_products=(p_mod,),
        agents=(),
        all_agents=(),
        build_stages=(),
    )

    graph = DataformCompilationGraph(
        tables=[
            DataformTableAction(
                name="case_management",
                target=DataformTarget(database="tgt-proj", schema="marts", name="case_management"),
                type="table",
                query=(
                    "SELECT '1' AS case_id, [STRUCT('1' AS case_id, 'hi' AS comment_body)] "
                    "AS case_comments"
                ),
                fileName="definitions/case_management/case_management.sqlx",
                uniqueKey=["case_id"],
                actionDescriptor=DataformActionDescriptor(
                    description="Case management analytics mart",
                    columns=[
                        DataformColumnDescriptor(path=["case_id"], description="Case Identifier"),
                        DataformColumnDescriptor(
                            path=["case_comments"],
                            description="Associated Case Comments",
                        ),
                        DataformColumnDescriptor(
                            path=["case_comments", "case_id"],
                            description="Case ID",
                        ),
                        DataformColumnDescriptor(
                            path=["case_comments", "comment_body"],
                            description="Comment Text",
                        ),
                    ],
                ),
            )
        ]
    )

    manager = MetadataManager(workspace_root=tmp_path)
    target_info = _build_product_target_info(p_mod, workspace)
    counts = extract_product_metadata(
        target_info=target_info,
        graph=graph,
        manager=manager,
        workspace=workspace,
        skip_upstream_extraction=True,
        bq_client=None,
    )

    assert counts == {"products": 1}
    saved = manager.get_table_metadata("case_management", "case_management", "products")
    assert saved is not None
    assert [c.name for c in saved.columns] == ["case_id", "case_comments"]
    assert saved.columns[0].is_unique_key is True
    comments = saved.columns[1]
    assert comments.data_type == "RECORD"
    assert comments.description == "Associated Case Comments"
    assert [(f.name, f.data_type, f.description) for f in comments.fields] == [
        ("case_id", "STRING", "Case ID"),
        ("comment_body", "STRING", "Comment Text"),
    ]

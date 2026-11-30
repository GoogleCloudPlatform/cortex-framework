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

"""Unit tests for annotation schema validation and nested Dataform column serialization."""

from __future__ import annotations

import logging
import pathlib

import pydantic
import pytest

from common.builders.flat_product_builder import FlatProductBuilder
from common.schemas import annotation_schema
from common.schemas.enums import MaterializationType, ModuleCategory
from common.schemas.manifest_schema import ManifestConfig
from common.schemas.table_settings_schema import ProductTableItem


def test_table_and_field_annotation_reject_exact_case_duplicate_siblings() -> None:
    """Exact-case duplicate sibling names fail validation at table and struct levels."""
    with pytest.raises(pydantic.ValidationError, match="Duplicate field annotation names:"):
        annotation_schema.TableAnnotation.model_validate(
            {
                "description": "Cases table",
                "fields": [
                    {"name": "case_id", "description": "Case identifier"},
                    {"name": "case_id", "description": "Duplicate identifier"},
                ],
            }
        )

    with pytest.raises(pydantic.ValidationError, match="Duplicate field annotation names:"):
        annotation_schema.TableAnnotation.model_validate(
            {
                "description": "Cases table",
                "fields": [
                    {
                        "name": "case_comments",
                        "description": "Nested comments",
                        "fields": [
                            {"name": "created_by_id", "description": "Creator ID"},
                            {"name": "created_by_id", "description": "Duplicate creator ID"},
                        ],
                    }
                ],
            }
        )


def test_table_and_field_annotation_deduplicate_case_variant_siblings_with_warning(
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Case-only duplicate sibling names warn and retain the first occurrence for 7.0 YAMLs."""
    yaml_path = tmp_path / "legacy_table.yaml"
    yaml_path.write_text(
        "\n".join(
            [
                "description: Legacy orders table",
                "fields:",
                "  - name: MANDT",
                "    description: Client",
                "  - name: mandt",
                "    description: Lowercase duplicate client",
                "  - name: lines",
                "    description: Order lines",
                "    fields:",
                "      - name: ItemId",
                "        description: Line item ID",
                "      - name: itemid",
                "        description: Duplicate line item ID",
                "      - name: netwr",
                "        description: Net amount",
            ]
        ),
        encoding="utf-8",
    )

    with caplog.at_level(logging.WARNING):
        annot = annotation_schema.load_table_annotation_file(yaml_path)

    assert annot is not None
    assert annot.description == "Legacy orders table"
    assert [(f.name, f.description) for f in annot.fields] == [
        ("MANDT", "Client"),
        ("lines", "Order lines"),
    ]
    assert [(sf.name, sf.description) for sf in annot.fields[1].fields] == [
        ("ItemId", "Line item ID"),
        ("netwr", "Net amount"),
    ]
    assert (
        "Ignoring case-variant duplicate field annotation 'mandt' (already defined as 'MANDT')"
        in caplog.text
    )
    assert (
        "Ignoring case-variant duplicate field annotation 'itemid' (already defined as 'ItemId')"
        in caplog.text
    )


def test_identical_nested_subfield_names_allowed_under_distinct_parents() -> None:
    """Identical child field names under distinct sibling STRUCTs validate cleanly."""
    annot = annotation_schema.TableAnnotation.model_validate(
        {
            "description": "Case management analytics mart",
            "fields": [
                {"name": "is_deleted", "description": "Indicator: Case Is Deleted"},
                {
                    "name": "case_comments",
                    "description": "Associated case comments",
                    "fields": [
                        {"name": "is_deleted", "description": "Indicator: Comment Is Deleted"},
                        {"name": "created_date", "description": "Comment Created Date"},
                    ],
                },
                {
                    "name": "case_history",
                    "description": "Associated case history entries",
                    "fields": [
                        {"name": "is_deleted", "description": "Indicator: History Is Deleted"},
                        {"name": "created_date", "description": "History Created Date"},
                    ],
                },
            ],
        }
    )

    assert len(annot.fields) == 3
    assert [f.name for f in annot.fields[1].fields] == ["is_deleted", "created_date"]
    assert [f.name for f in annot.fields[2].fields] == ["is_deleted", "created_date"]


def test_build_dataform_columns_preserves_nested_record_descriptors() -> None:
    """build_dataform_columns emits Dataform IRecordDescriptor dicts alongside flat helpers."""
    fields = [
        annotation_schema.FieldAnnotation(name="id", description="Unique Identifier"),
        annotation_schema.FieldAnnotation(name="empty_scalar"),
        annotation_schema.FieldAnnotation(
            name="case_comments",
            description="All Case Comments",
            fields=[
                annotation_schema.FieldAnnotation(name="case_id", description="Case ID"),
                annotation_schema.FieldAnnotation(name="empty_child"),
            ],
        ),
        annotation_schema.FieldAnnotation(
            name="outer_record",
            description="Outer Record",
            fields=[
                annotation_schema.FieldAnnotation(
                    name="inner_record",
                    description="Inner Record",
                    fields=[
                        annotation_schema.FieldAnnotation(name="leaf", description="Leaf Value"),
                    ],
                ),
            ],
        ),
        annotation_schema.FieldAnnotation(
            name="bare_parent",
            fields=[
                annotation_schema.FieldAnnotation(name="child", description="Child Value"),
            ],
        ),
        annotation_schema.FieldAnnotation(
            name="unannotated_children",
            description="Parent Description Only",
            fields=[
                annotation_schema.FieldAnnotation(name="no_desc_child"),
            ],
        ),
        annotation_schema.FieldAnnotation(
            name="completely_empty_struct",
            fields=[annotation_schema.FieldAnnotation(name="empty_leaf")],
        ),
    ]

    result = annotation_schema.build_dataform_columns(fields)

    assert result == {
        "id": "Unique Identifier",
        "case_comments": {
            "description": "All Case Comments",
            "columns": {"case_id": "Case ID"},
        },
        "outer_record": {
            "description": "Outer Record",
            "columns": {
                "inner_record": {
                    "description": "Inner Record",
                    "columns": {"leaf": "Leaf Value"},
                }
            },
        },
        "bare_parent": {
            "columns": {"child": "Child Value"},
        },
        "unannotated_children": "Parent Description Only",
    }
    assert annotation_schema.flatten_field_annotations(fields) == {
        "id": "Unique Identifier",
        "case_comments": "All Case Comments",
        "case_comments.case_id": "Case ID",
        "outer_record": "Outer Record",
        "outer_record.inner_record": "Inner Record",
        "outer_record.inner_record.leaf": "Leaf Value",
        "bare_parent.child": "Child Value",
        "unannotated_children": "Parent Description Only",
    }


def test_flat_product_builder_emits_nested_dataform_columns() -> None:
    """FlatProductBuilder.build_table_config emits nested columns for Dataform config blocks."""
    builder = FlatProductBuilder()
    manifest = ManifestConfig(category=ModuleCategory.COMPOSITE_PRODUCT)
    t_config = ProductTableItem(enabled=True, materializationType=MaterializationType.TABLE)
    annot = annotation_schema.TableAnnotation.model_validate(
        {
            "description": "Case management mart",
            "fields": [
                {"name": "id", "description": "Case Identifier"},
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
    )

    table_config = builder.build_table_config(
        table_name="case_management",
        t_config=t_config,
        module_id="case_management",
        module_path="cortex.sfdc.products.case_management",
        manifest=manifest,
        annotations=annot,
    )

    assert table_config["columns"] == {
        "id": "Case Identifier",
        "case_comments": {
            "description": "Associated Case Comments",
            "columns": {
                "case_id": "Case ID",
                "comment_body": "Comment Text",
            },
        },
    }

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

"""Configuration schema models and YAML loader for table annotation files."""

from __future__ import annotations

import logging
import pathlib
from collections.abc import Sequence
from typing import Any

import pydantic
import yaml

from common.errors import CortexError
from common.schemas.assertion_schema import BaseSchemaModel
from common.utils.file_utils import SafeLoader

logger = logging.getLogger(__name__)

# Models Dataform's input ``IColumnsDescriptor`` entry value (``string | IRecordDescriptor``),
# distinct from compiled ``DataformColumnDescriptor`` entries in ``dataform_compiler.py``.
DataformColumnsDescriptorValue = str | dict[str, Any]


def _normalize_sibling_fields(fields: Sequence[FieldAnnotation]) -> list[FieldAnnotation]:
    """Rejects exact-case sibling duplicates and keeps first-seen case variants with warning."""
    seen_exact: set[str] = set()
    exact_dups: list[str] = []
    seen_exact_dups: set[str] = set()
    for field in fields:
        if field.name in seen_exact and field.name not in seen_exact_dups:
            exact_dups.append(field.name)
            seen_exact_dups.add(field.name)
        seen_exact.add(field.name)
    if exact_dups:
        raise ValueError(f"Duplicate field annotation names: {', '.join(exact_dups)}")

    seen_lower: dict[str, str] = {}
    deduped: list[FieldAnnotation] = []
    for field in fields:
        key = field.name.lower()
        first_name = seen_lower.get(key)
        if first_name is not None:
            logger.warning(
                "Ignoring case-variant duplicate field annotation '%s' (already defined as '%s')",
                field.name,
                first_name,
            )
            continue
        seen_lower[key] = field.name
        deduped.append(field)
    return deduped


class FieldAnnotation(BaseSchemaModel):
    """Schema for a single field annotation."""

    model_config = pydantic.ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = pydantic.Field(min_length=1)
    description: str | None = None
    fields: list[FieldAnnotation] = pydantic.Field(
        default_factory=list,
        validation_alias=pydantic.AliasChoices("fields", "subfields"),
    )

    @pydantic.model_validator(mode="after")
    def _validate_sibling_field_names(self) -> FieldAnnotation:
        self.fields = _normalize_sibling_fields(self.fields)
        return self


class TableAnnotation(BaseSchemaModel):
    """Schema for a table annotation."""

    model_config = pydantic.ConfigDict(extra="forbid")

    description: str | None = None
    fields: list[FieldAnnotation] = pydantic.Field(default_factory=list)

    @pydantic.model_validator(mode="after")
    def _validate_sibling_field_names(self) -> TableAnnotation:
        self.fields = _normalize_sibling_fields(self.fields)
        return self


def flatten_field_annotations(
    fields: Sequence[FieldAnnotation],
    prefix: str = "",
) -> dict[str, str]:
    """Flattens top-level and nested ``FieldAnnotation.fields`` into dotted column keys."""
    result: dict[str, str] = {}
    for field in fields:
        full_name = f"{prefix}.{field.name}" if prefix else field.name
        if field.description:
            result[full_name] = field.description
        if field.fields:
            result.update(flatten_field_annotations(field.fields, prefix=full_name))
    return result


def build_dataform_columns(
    fields: Sequence[FieldAnnotation],
) -> dict[str, DataformColumnsDescriptorValue]:
    """Builds Dataform ``columns`` config values (``str`` leaves or nested records)."""
    result: dict[str, DataformColumnsDescriptorValue] = {}
    for field in fields:
        nested_columns = build_dataform_columns(field.fields) if field.fields else {}
        if nested_columns:
            record_desc: dict[str, Any] = {}
            if field.description:
                record_desc["description"] = field.description
            record_desc["columns"] = nested_columns
            result[field.name] = record_desc
        elif field.description:
            result[field.name] = field.description
    return result


def load_table_annotation_file(annotation_path: pathlib.Path) -> TableAnnotation | None:
    """Safely loads and validates a YAML table annotation file if present."""
    if not annotation_path.is_file():
        return None
    try:
        with open(annotation_path, encoding="utf-8") as f:
            raw = yaml.load(f, Loader=SafeLoader) or {}
        if isinstance(raw, dict):
            return TableAnnotation.model_validate(raw)
        logger.warning("Invalid annotation format in %s", annotation_path)
    except (OSError, yaml.YAMLError, ValueError, CortexError) as exc:
        logger.warning("Failed to load or validate annotations from %s: %s", annotation_path, exc)
    return None

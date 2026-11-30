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

"""Validation tests for SAP foundation CDC column annotations."""

from __future__ import annotations

import pathlib
from collections.abc import Sequence

import yaml
from cortex.builders.sap_foundation_builder import SapDataFoundationBuilder
from cortex.schemas.sap_foundation_schemas import (
    SapFoundationTableItem,
    SapFoundationTableSettings,
    SAPModuleSettings,
)

from common.schemas.config_schema import DataFoundationModuleConfig, DatasetConfig
from common.schemas.enums import ModuleCategory
from common.schemas.manifest_schema import ManifestConfig
from common.schemas.workspace_schema import ResolvedFoundationModule

_REQUIRED_CDC_FIELDS: tuple[str, ...] = ("operation_flag", "is_deleted", "recordstamp")


def _make_sap_foundation_node(
    module_dir: pathlib.Path,
    namespace_root: pathlib.Path,
    sap_version: str,
    table_settings: SapFoundationTableSettings,
) -> ResolvedFoundationModule:
    """Constructs a minimal ResolvedFoundationModule pointing at ``module_dir``."""
    return ResolvedFoundationModule(
        module_id="sap_foundation",
        module_path="cortex.sap.foundations.sap",
        namespace="cortex",
        enabled=True,
        category=ModuleCategory.FOUNDATION,
        manifest=ManifestConfig(category=ModuleCategory.FOUNDATION),
        module_dir=module_dir,
        namespace_root=namespace_root,
        definitions_dir="definitions",
        builder_cls=SapDataFoundationBuilder,  # type: ignore[arg-type]
        module_settings=SAPModuleSettings.model_validate(
            {"sapVersion": sap_version, "mandt": "100"}
        ),
        table_settings=table_settings,
        table_settings_file=module_dir / "table_settings.default.yaml",
        domain_variants={"sap": frozenset({sap_version})},
        resolved_dependencies={},
        config=DataFoundationModuleConfig(
            enabled=True,
            moduleId="sap_foundation",
            modulePath="cortex.sap.foundations.sap",
            dataSourceId="sap_raw",
            dataTargetId="sap_cdc",
            moduleSettings={"sapVersion": sap_version, "mandt": "100"},
        ),
        source_dataset=DatasetConfig(id="sap_raw", projectId="raw-proj", datasetId="sap_raw"),
        target_dataset=DatasetConfig(id="sap_cdc", projectId="tgt-proj", datasetId="sap_cdc"),
    )


def _find_missing_sap_cdc_annotations(
    module_dir: pathlib.Path,
    namespace_root: pathlib.Path,
    table_settings: SapFoundationTableSettings,
) -> tuple[int, list[str]]:
    """Checks all is_cdc tables across common/ecc/s4 for CDC column descriptions."""
    builder = SapDataFoundationBuilder()
    violations: list[str] = []
    checked = 0

    section_variants: list[tuple[str, Sequence[SapFoundationTableItem], tuple[str, ...]]] = [
        ("common", table_settings.common, ("ecc", "s4")),
        ("ecc", table_settings.ecc, ("ecc",)),
        ("s4", table_settings.s4, ("s4",)),
    ]

    for section, items, variants in section_variants:
        nodes = {
            v: _make_sap_foundation_node(module_dir, namespace_root, v, table_settings)
            for v in variants
        }
        for item in items:
            if not item.source or not item.source.is_cdc:
                continue
            checked += 1
            sap_table = (item.source.sap_table_name or item.source.table_name).lower()
            target_name = item.resolved_target_table_name
            for variant, node in nodes.items():
                annot = builder.resolve_table_annotation(node, item, target_name)
                field_descs = {
                    (f.name or "").lower(): (f.description or "").strip() for f in annot.fields
                }
                missing = [col for col in _REQUIRED_CDC_FIELDS if not field_descs.get(col)]
                if missing:
                    violations.append(
                        f"[{section}/{variant}] {sap_table}: missing CDC field descriptions "
                        f"for {', '.join(missing)}"
                    )

    return checked, violations


def test_all_sap_cdc_tables_have_cdc_column_annotations(repo_root: pathlib.Path) -> None:
    """Every SAP foundation is_cdc table across common/ecc/s4 defines CDC technical fields."""
    sap_module_dir = repo_root / "src" / "data_modules" / "cortex" / "sap" / "foundations" / "sap"
    settings_path = sap_module_dir / "table_settings.default.yaml"
    settings_raw = yaml.safe_load(settings_path.read_text(encoding="utf-8"))
    settings = SapFoundationTableSettings.model_validate(settings_raw)

    checked, violations = _find_missing_sap_cdc_annotations(
        sap_module_dir,
        repo_root / "src" / "data_modules" / "cortex",
        settings,
    )

    assert checked > 0
    assert not violations, "\n".join(violations)


def test_missing_sap_cdc_annotation_fails_check(tmp_path: pathlib.Path) -> None:
    """Negative test: missing CDC technical column description is detected."""
    mod_dir = tmp_path / "sap"
    ann_dir = mod_dir / "annotations"
    ann_dir.mkdir(parents=True)
    (ann_dir / "kna1.yaml").write_text(
        yaml.safe_dump(
            {
                "description": "Customer Master",
                "fields": [
                    {"name": "mandt", "description": "Client"},
                    {"name": "operation_flag", "description": "Operation Flag"},
                    {"name": "is_deleted", "description": "Is Deleted"},
                ],
            }
        ),
        encoding="utf-8",
    )
    settings = SapFoundationTableSettings.model_validate(
        {
            "common": [
                {
                    "source": {"tableName": "kna1", "sapTableName": "kna1", "isCdc": True},
                    "target": {"tableName": "kna1"},
                }
            ]
        }
    )

    checked, violations = _find_missing_sap_cdc_annotations(mod_dir, tmp_path, settings)

    assert checked == 1
    assert len(violations) == 2
    assert all("recordstamp" in v for v in violations)

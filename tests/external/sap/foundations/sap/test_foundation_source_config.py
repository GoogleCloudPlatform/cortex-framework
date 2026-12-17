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

"""Tests for the foundation source config that products receive as `config.product[id].sources`."""

from __future__ import annotations

import pathlib
from types import MappingProxyType

from cortex.builders.sap_foundation_builder import SapDataFoundationBuilder
from cortex.schemas.sap_foundation_schemas import SapFoundationTableSettings, SAPModuleSettings

from common.schemas.config_schema import DataFoundationModuleConfig, DatasetConfig
from common.schemas.enums import ModuleCategory
from common.schemas.manifest_schema import ManifestConfig
from common.schemas.workspace_schema import ResolvedFoundationModule
from common.utils.dataform_js import DataformVar


def _foundation(tmp_path: pathlib.Path, module_settings: SAPModuleSettings | None):
    raw_settings = {"sapVersion": "s4", "mandt": "250"}
    config = DataFoundationModuleConfig.model_validate(
        {
            "moduleId": "erp",
            "modulePath": "cortex.sap.foundations.sap",
            "dataSourceId": "sap_source",
            "dataTargetId": "sap_target",
            "moduleSettings": raw_settings,
        }
    )
    return ResolvedFoundationModule(
        module_id="erp",
        module_path="cortex.sap.foundations.sap",
        namespace="cortex",
        enabled=True,
        category=ModuleCategory.FOUNDATION,
        manifest=ManifestConfig(
            category=ModuleCategory.FOUNDATION, builder="cortex.sap_foundation", dependencies={}
        ),
        module_dir=tmp_path,
        namespace_root=tmp_path.parent,
        definitions_dir="definitions/cortex/sap/foundations/erp",
        builder_cls=SapDataFoundationBuilder,
        module_settings=module_settings,
        table_settings=SapFoundationTableSettings.model_validate(
            {"common": [{"source": {"tableName": "t001"}}]}
        ),
        table_settings_file=None,
        domain_variants=MappingProxyType({"sap": frozenset({"s4"})}),
        resolved_dependencies=MappingProxyType({}),
        config=config,
        source_dataset=DatasetConfig(id="sap_source", projectId="src-proj", datasetId="src-ds"),
        target_dataset=DatasetConfig(id="sap_target", projectId="tgt-proj", datasetId="tgt-ds"),
    )


def _dep_info():
    manifest = ManifestConfig.model_validate(
        {
            "category": "consumption_product",
            "builder": "sap_product",
            "dependencies": {
                "sapModule": {
                    "modulePath": "cortex.sap.foundations.sap",
                    "supportedVersions": ["s4"],
                    "tables": {"common": ["t001"]},
                }
            },
        }
    )
    return manifest.dependencies["sapModule"]


def test_foundation_source_config_exposes_module_settings_as_literal(
    tmp_path: pathlib.Path,
) -> None:
    settings = SAPModuleSettings.model_validate({"sapVersion": "s4", "mandt": "250"})

    source = _foundation(tmp_path, settings).build_source_config(
        dep_key="sapModule", dep_info=_dep_info(), consumer_variant=lambda _: None
    )

    assert source["datasetId"].value == "tgt-ds"
    module_settings = source["moduleSettings"]
    assert isinstance(module_settings, DataformVar)
    assert module_settings.fallbacks == []
    assert module_settings.value == {
        "sapVersion": "s4",
        "mandt": "250",
        "nullPrimaryKeyHandling": "preserve",
    }


def test_foundation_source_config_exposes_enabled_null_primary_key_handling(
    tmp_path: pathlib.Path,
) -> None:
    settings = SAPModuleSettings.model_validate(
        {
            "sapVersion": "s4",
            "mandt": "250",
            "nullPrimaryKeyHandling": "sap_initial_value",
        }
    )

    source = _foundation(tmp_path, settings).build_source_config(
        dep_key="sapModule", dep_info=_dep_info(), consumer_variant=lambda _: None
    )

    module_settings = source["moduleSettings"]
    assert isinstance(module_settings, DataformVar)
    assert module_settings.value == {
        "sapVersion": "s4",
        "mandt": "250",
        "nullPrimaryKeyHandling": "sap_initial_value",
    }


def test_foundation_source_config_exposes_scoped_null_primary_key_handling(
    tmp_path: pathlib.Path,
) -> None:
    settings = SAPModuleSettings.model_validate(
        {
            "sapVersion": "s4",
            "mandt": "250",
            "nullPrimaryKeyHandling": {
                "mode": "sap_initial_value",
                "excludeTables": ["ekbe"],
            },
        }
    )

    source = _foundation(tmp_path, settings).build_source_config(
        dep_key="sapModule", dep_info=_dep_info(), consumer_variant=lambda _: None
    )

    module_settings = source["moduleSettings"]
    assert isinstance(module_settings, DataformVar)
    assert module_settings.value == {
        "sapVersion": "s4",
        "mandt": "250",
        "nullPrimaryKeyHandling": {
            "mode": "sap_initial_value",
            "includeTables": None,
            "excludeTables": ["ekbe"],
        },
    }


def test_foundation_source_config_omits_module_settings_when_none(tmp_path: pathlib.Path) -> None:
    source = _foundation(tmp_path, None).build_source_config(
        dep_key="sapModule", dep_info=_dep_info(), consumer_variant=lambda _: None
    )

    assert "moduleSettings" not in source

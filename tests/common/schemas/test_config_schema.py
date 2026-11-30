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

import pathlib

import pytest
from pydantic import ValidationError

from common.schemas.config_schema import (
    AnalyticsHubCatalogConfig,
    CatalogConfig,
    DataConfig,
    DataProductModuleConfig,
    GlobalConfig,
    LakehouseCatalogConfig,
)
from common.services.config_validator import ConfigValidator
from common.services.workspace_resolver import WorkspaceResolver


def test_data_product_module_config_four_part():
    """Verify Pydantic model validation accepts combined 4-part namespaced types."""
    config_combined = DataProductModuleConfig.model_validate(
        {
            "moduleId": "dp1",
            "modulePath": "cortex.sap.products.customers",
            "dataTargetId": "target1",
        }
    )
    assert config_combined.module_path == "cortex.sap.products.customers"
    assert config_combined.namespace == "cortex"
    assert config_combined.namespaced_type == "cortex.sap.products.customers"

    config_separate = DataProductModuleConfig.model_validate(
        {
            "moduleId": "dp2",
            "modulePath": "my_dp",
            "namespace": "cortex",
            "dataTargetId": "target1",
        }
    )
    assert config_separate.module_path == "my_dp"
    assert config_separate.namespace == "cortex"


def test_data_product_module_config_missing_namespace_rejected():
    """Verify that specifying a dotless type without a separate namespace raises ValidationError."""
    with pytest.raises(ValidationError, match="must be namespaced"):
        DataProductModuleConfig.model_validate(
            {"moduleId": "dp1", "modulePath": "my_dp", "dataTargetId": "target1"}
        )


def test_catalog_config_valid():
    config_dict = {
        "data": {
            "bigQueryLocation": "US",
            "datasets": [
                {"id": "src1", "projectId": "p1", "datasetId": "d1"},
                {"id": "tgt1", "projectId": "p2", "datasetId": "d2"},
            ],
            "modules": {
                "foundation": [],
                "product": [],
                "catalogs": [
                    {
                        "id": "cat_sap",
                        "type": "lakehouse_delta_share",
                        "enabled": True,
                        "bindsNamespaces": ["sap_bdc"],
                        "connectionSettings": {
                            "catalogId": "sap_catalog_1",
                            "projectId": "proj-cat",
                            "location": "us",
                            "shares": [{"shareId": "share_1"}],
                        },
                    }
                ],
            },
        }
    }
    config = GlobalConfig.model_validate(config_dict)
    assert len(config.data.modules.catalogs) == 1
    cat = config.data.modules.catalogs[0]
    assert isinstance(cat, LakehouseCatalogConfig)
    assert cat.id == "cat_sap"
    assert cat.type == "lakehouse_delta_share"
    assert cat.binds_namespaces == ["sap_bdc"]
    assert cat.connection_settings.catalog_id == "sap_catalog_1"
    assert cat.connection_settings.project_id == "proj-cat"
    assert len(cat.connection_settings.shares) == 1
    assert cat.connection_settings.shares[0].share_id == "share_1"


def test_catalog_config_missing_required_fields():
    config_dict = {
        "data": {
            "bigQueryLocation": "US",
            "datasets": [
                {"id": "src1", "projectId": "p1", "datasetId": "d1"},
                {"id": "tgt1", "projectId": "p2", "datasetId": "d2"},
            ],
            "modules": {
                "foundation": [],
                "product": [],
                "catalogs": [
                    {
                        "id": "cat_sap",
                        "type": "lakehouse_delta_share",
                        "enabled": True,
                    }
                ],
            },
        }
    }
    with pytest.raises(ValidationError, match="Field required"):
        GlobalConfig.model_validate(config_dict)


def test_catalog_id_uniqueness():
    config_dict = {
        "data": {
            "bigQueryLocation": "US",
            "datasets": [
                {"id": "duplicate_id", "projectId": "p1", "datasetId": "d1"},
                {"id": "tgt1", "projectId": "p2", "datasetId": "d2"},
            ],
            "modules": {
                "foundation": [],
                "product": [],
                "catalogs": [
                    {
                        "id": "duplicate_id",
                        "type": "lakehouse_delta_share",
                        "enabled": True,
                        "connectionSettings": {
                            "catalogId": "sap_catalog_1",
                            "projectId": "p1",
                            "location": "us",
                            "shares": [],
                        },
                    }
                ],
            },
        }
    }
    config = GlobalConfig.model_validate(config_dict)
    workspace = WorkspaceResolver.resolve(config, config_dir=pathlib.Path.cwd())
    errors = ConfigValidator.validate(workspace)
    assert any("Duplicate ID 'duplicate_id'" in e for e in errors)


def test_pluralized_categories_and_4_segment_types():
    config_dict = {
        "data": {
            "bigQueryLocation": "US",
            "namespaces": [{"name": "cortex"}],
            "datasets": [
                {"id": "src1", "projectId": "p1", "datasetId": "d1"},
                {"id": "tgt1", "projectId": "p2", "datasetId": "d2"},
            ],
            "modules": {
                "foundations": [
                    {
                        "moduleId": "erp",
                        "modulePath": "cortex.sap.foundations.sap",
                        "moduleType": "sap",
                        "dataSourceId": "src1",
                        "dataTargetId": "tgt1",
                        "moduleSettings": {"sapVersion": "ecc", "mandt": "100"},
                    }
                ],
                "products": [
                    {
                        "moduleId": "sap_customers",
                        "modulePath": "cortex.sap.products.customers",
                        "dataTargetId": "tgt1",
                        "dependencyBindings": {"sapModule": "erp"},
                    }
                ],
            },
        }
    }
    with pytest.warns(DeprecationWarning, match="moduleType"):
        config = GlobalConfig.model_validate(config_dict)
    assert len(config.data.modules.foundation) == 1
    assert len(config.data.modules.product) == 1

    f_mod = config.data.modules.foundation[0]
    assert f_mod.namespace == "cortex"
    assert f_mod.module_path == "cortex.sap.foundations.sap"

    p_mod = config.data.modules.product[0]
    assert p_mod.namespace == "cortex"
    assert p_mod.module_path == "cortex.sap.products.customers"


def test_analytics_hub_catalog_config_valid():
    raw_data = {
        "id": "ah_dnb",
        "type": "analytics_hub",
        "enabled": True,
        "bindsNamespaces": ["cortex.external.dnb"],
        "connectionSettings": {
            "projectId": "proj-consumer",
            "datasetId": "dnb_linked_dataset",
        },
        "inlineTableSettings": {
            "tables": ["Company_Profile", "contact_authority"],
        },
    }
    cat = CatalogConfig.model_validate(raw_data)
    assert isinstance(cat, AnalyticsHubCatalogConfig)
    assert cat.id == "ah_dnb"
    assert cat.type == "analytics_hub"
    assert cat.binds_namespaces == ["cortex.external.dnb"]
    assert cat.connection_settings.project_id == "proj-consumer"
    assert cat.connection_settings.dataset_id == "dnb_linked_dataset"
    assert cat.get_enabled_tables() == {"company_profile", "contact_authority"}


def test_analytics_hub_catalog_config_in_global_config():
    config_dict = {
        "data": {
            "bigQueryLocation": "US",
            "datasets": [
                {"id": "src1", "projectId": "p1", "datasetId": "d1"},
                {"id": "tgt1", "projectId": "p2", "datasetId": "d2"},
            ],
            "modules": {
                "catalogs": [
                    {
                        "id": "ah_dnb",
                        "type": "analytics_hub",
                        "connectionSettings": {
                            "projectId": "p1",
                            "datasetId": "dnb_sample",
                        },
                        "inlineTableSettings": {"tables": ["companies"]},
                    }
                ],
            },
        }
    }
    global_config = GlobalConfig.model_validate(config_dict)
    assert len(global_config.data.modules.catalogs) == 1
    cat = global_config.data.modules.catalogs[0]
    assert isinstance(cat, AnalyticsHubCatalogConfig)
    assert cat.id == "ah_dnb"
    assert cat.get_enabled_tables() == {"companies"}


def test_analytics_hub_catalog_config_missing_inline_table_settings():
    with pytest.raises(ValidationError):
        CatalogConfig.model_validate(
            {
                "id": "ah_dnb",
                "type": "analytics_hub",
                "connectionSettings": {
                    "projectId": "p1",
                    "datasetId": "dnb_sample",
                },
            }
        )


def test_analytics_hub_catalog_config_empty_tables_rejected():
    with pytest.raises(ValidationError):
        CatalogConfig.model_validate(
            {
                "id": "ah_dnb",
                "type": "analytics_hub",
                "connectionSettings": {
                    "projectId": "p1",
                    "datasetId": "dnb_sample",
                },
                "inlineTableSettings": {"tables": []},
            }
        )


# --- Assertion Severity Vocabulary Tests ---


def _data_config(**overrides):
    payload = {"bigQueryLocation": "US", "modules": {}}
    payload.update(overrides)
    return DataConfig.model_validate(payload)


def test_data_config_assertion_severities_omitted_entirely():
    """Severities are opt-in: omitting both keys disables the feature."""
    config = _data_config()
    assert config.assertion_severities is None
    assert config.default_assertion_severity is None


def test_data_config_assertion_severities_accepts_custom_vocabulary():
    config = _data_config(assertionSeverities=["critical", "warn"], defaultAssertionSeverity="warn")
    assert config.assertion_severities == ["critical", "warn"]
    assert config.default_assertion_severity == "warn"


def test_data_config_assertion_severities_requires_default():
    with pytest.raises(ValidationError, match="requires 'default_assertion_severity'"):
        _data_config(assertionSeverities=["P0", "P1"])


def test_data_config_default_assertion_severity_requires_vocabulary():
    with pytest.raises(ValidationError, match="requires 'assertion_severities'"):
        _data_config(defaultAssertionSeverity="P1")


def test_data_config_default_assertion_severity_must_be_in_vocabulary():
    with pytest.raises(ValidationError, match="must be one of 'assertion_severities'"):
        _data_config(assertionSeverities=["P0", "P1"], defaultAssertionSeverity="P9")


def test_data_config_assertion_severities_reject_tag_unsafe_values():
    """Severities become Dataform tags, so separators would break tag selectors."""
    with pytest.raises(ValidationError, match="Invalid assertion severity value"):
        _data_config(assertionSeverities=["P0", "high priority"], defaultAssertionSeverity="P0")


def test_data_config_assertions_enabled_defaults_to_true():
    config = _data_config()
    assert config.assertions_enabled is True


def test_data_config_assertions_enabled_can_be_disabled():
    config = _data_config(assertionsEnabled=False)
    assert config.assertions_enabled is False


def test_pydantic_validator_deprecation_warnings_attribute_to_caller_file():
    """DeprecationWarnings from GlobalConfig and ManifestConfig point to caller, not pydantic."""
    import warnings

    from common.schemas.manifest_schema import ManifestConfig

    expected_file = str(pathlib.Path(__file__).resolve())

    with warnings.catch_warnings(record=True) as recorded:
        warnings.simplefilter("always", DeprecationWarning)
        GlobalConfig.model_validate(
            {
                "data": {
                    "bigQueryLocation": "US",
                    "datasets": [{"id": "src1", "projectId": "p1", "datasetId": "d1"}],
                    "modules": {
                        "foundations": [
                            {
                                "moduleId": "erp",
                                "modulePath": "cortex.sap.foundations.sap",
                                "moduleType": "sap",
                                "dataSourceId": "src1",
                            }
                        ]
                    },
                }
            }
        )
        ManifestConfig.model_validate(
            {
                "category": "foundation",
                "type": "sap",
                "builder": "sap_foundation",
            }
        )

    dep_warnings = [w for w in recorded if issubclass(w.category, DeprecationWarning)]
    assert len(dep_warnings) == 2
    for w in dep_warnings:
        assert str(pathlib.Path(w.filename).resolve()) == expected_file


def test_namespace_config_optional_path_and_empty_whitespace_rejection(
    tmp_path: pathlib.Path,
) -> None:
    """NamespaceConfig allows omitted/None path while rejecting empty or whitespace strings."""
    from common.schemas.config_schema import NamespaceConfig

    ns_omitted = NamespaceConfig(name="cortex")
    assert ns_omitted.path is None
    assert ns_omitted.resolve_path(tmp_path) is None

    ns_dict_omitted = NamespaceConfig.model_validate({"name": "cortex"})
    assert ns_dict_omitted.path is None
    assert ns_dict_omitted.resolve_path(tmp_path) is None

    ns_dict_none = NamespaceConfig.model_validate({"name": "cortex", "path": None})
    assert ns_dict_none.path is None
    assert ns_dict_none.resolve_path(tmp_path) is None

    ns_rel = NamespaceConfig(name="acme", path="../src/data_modules/acme")
    assert ns_rel.resolve_path(tmp_path) == (tmp_path / "../src/data_modules/acme").resolve()

    for bad_path in ("", " ", "   ", "\t\n"):
        with pytest.raises(ValidationError):
            NamespaceConfig(name="cortex", path=bad_path)
        with pytest.raises(ValidationError):
            NamespaceConfig.model_validate({"name": "cortex", "path": bad_path})

    cfg_omitted = _data_config()
    assert cfg_omitted.namespaces is None
    assert cfg_omitted.namespaces_strict is False

    cfg_empty_list = _data_config(namespaces=[])
    assert cfg_empty_list.namespaces == []
    assert cfg_empty_list.namespaces_strict is True
    assert cfg_omitted != cfg_empty_list

    cfg_installed = _data_config(namespaces=[{"name": "cortex"}])
    assert cfg_installed.namespaces_strict is True
    assert len(cfg_installed.namespaces) == 1
    assert cfg_installed.namespaces[0].name == "cortex"
    assert cfg_installed.namespaces[0].path is None

    # An explicit null (for example a YAML list with every entry commented out) is rejected.
    import yaml

    commented_out = yaml.safe_load("namespaces:\n  # - name: cortex\n")
    assert commented_out == {"namespaces": None}
    with pytest.raises(ValidationError, match="omit 'namespaces' for auto-discovery"):
        _data_config(**commented_out)

    # Dumps use one spelling per meaning: key absent for auto-discovery, a list for strict.
    assert "namespaces" not in cfg_omitted.model_dump(by_alias=True)
    assert "namespaces" not in cfg_omitted.model_dump()
    assert cfg_empty_list.model_dump(by_alias=True)["namespaces"] == []

    for original in (cfg_omitted, cfg_empty_list, cfg_installed):
        roundtripped = DataConfig.model_validate(original.model_dump(by_alias=True))
        assert roundtripped.namespaces_strict is original.namespaces_strict
        assert roundtripped == original


def test_modules_config_canonical_plural_and_singular_aliases_and_example_config() -> None:
    """ModulesConfig accepts plural/singular YAML keys, round-trips, and example is plural."""
    import yaml

    from common.services.config_loader import ConfigLoader

    base_datasets = [
        {"id": "src1", "projectId": "p1", "datasetId": "d1"},
        {"id": "tgt1", "projectId": "p2", "datasetId": "d2"},
    ]
    fnd_entry = {
        "moduleId": "erp",
        "modulePath": "cortex.sap.foundations.sap",
        "dataSourceId": "src1",
        "dataTargetId": "tgt1",
        "moduleSettings": {"sapVersion": "s4", "mandt": "100"},
    }
    prd_entry = {
        "moduleId": "sap_customers",
        "modulePath": "cortex.sap.products.customers",
        "dataTargetId": "tgt1",
        "dependencyBindings": {"sapModule": "erp"},
    }

    plural_cfg = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [{"name": "cortex"}],
                "datasets": base_datasets,
                "modules": {"foundations": [fnd_entry], "products": [prd_entry]},
            }
        }
    )
    singular_cfg = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [{"name": "cortex"}],
                "datasets": base_datasets,
                "modules": {"foundation": [fnd_entry], "product": [prd_entry]},
            }
        }
    )

    for cfg in (plural_cfg, singular_cfg):
        assert len(cfg.data.modules.foundations) == 1
        assert len(cfg.data.modules.products) == 1
        assert cfg.data.modules.foundations == cfg.data.modules.foundation
        assert cfg.data.modules.products == cfg.data.modules.product

        raw_dump = cfg.model_dump()
        assert "foundation" in raw_dump["data"]["modules"]
        assert "product" in raw_dump["data"]["modules"]

        alias_dump = cfg.model_dump(by_alias=True)
        assert "foundations" in alias_dump["data"]["modules"]
        assert "products" in alias_dump["data"]["modules"]
        assert "foundation" not in alias_dump["data"]["modules"]
        assert "product" not in alias_dump["data"]["modules"]

        ws, errors = ConfigLoader.load_and_resolve_dict(
            alias_dump,
            config_dir=pathlib.Path.cwd(),
        )
        assert errors == []
        assert ws is not None
        assert [m.module_id for m in ws.foundations] == ["erp"]
        assert [m.module_id for m in ws.products] == ["sap_customers"]

    example_path = pathlib.Path(__file__).resolve().parents[3] / "config" / "config.yaml.example"
    example_yaml = yaml.safe_load(example_path.read_text(encoding="utf-8"))
    example_modules = example_yaml["data"]["modules"]
    assert "foundations" in example_modules
    assert "products" in example_modules
    assert "catalogs" in example_modules
    assert "foundation" not in example_modules
    assert "product" not in example_modules

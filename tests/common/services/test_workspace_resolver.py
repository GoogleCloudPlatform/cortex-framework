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

"""Unit tests for WorkspaceResolver semantic IR resolution, cycles, variants, and lattices."""

from __future__ import annotations

import pathlib
from collections.abc import Iterator
from types import MappingProxyType

import pydantic
import pytest
import yaml
from pydantic import ValidationError

from common.schemas.config_schema import GlobalConfig
from common.schemas.table_settings_schema import BaseFoundationTableItem, BaseFoundationTarget
from common.sdk import FoundationBuilder, PluginOverrides
from common.services.config_validator import ConfigValidator
from common.services.namespace_import import LocalNamespaceFinder
from common.services.workspace_resolver import WorkspaceResolver


@pytest.fixture(autouse=True)
def _restore_mounts() -> Iterator[None]:
    LocalNamespaceFinder.reconcile(())
    yield
    LocalNamespaceFinder.reconcile(())


def _write_yaml(path: pathlib.Path, payload: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(payload), encoding="utf-8")


def test_three_color_dfs_extracts_minimal_cycle_without_blaming_sink(
    tmp_path: pathlib.Path,
) -> None:
    ns_root = tmp_path / "acme"
    _write_yaml(
        ns_root / "products" / "prod_a" / "manifest.yaml",
        {
            "category": "consumption_product",
            "builder": "flat_product",
            "dependencies": {
                "upB": {"modulePath": "acme.products.prod_b", "tables": ["tbl_b"]},
            },
        },
    )
    _write_yaml(
        ns_root / "products" / "prod_b" / "manifest.yaml",
        {
            "category": "consumption_product",
            "builder": "flat_product",
            "dependencies": {
                "upA": {"modulePath": "acme.products.prod_a", "tables": ["tbl_a"]},
            },
        },
    )
    _write_yaml(
        ns_root / "products" / "prod_sink" / "manifest.yaml",
        {
            "category": "consumption_product",
            "builder": "flat_product",
            "dependencies": {
                "upA": {"modulePath": "acme.products.prod_a", "tables": ["tbl_a"]},
            },
        },
    )

    cfg = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [{"name": "acme", "path": str(ns_root)}],
                "datasets": [{"id": "tgt", "projectId": "p", "datasetId": "ds"}],
                "modules": {
                    "products": [
                        {
                            "moduleId": "sink_c",
                            "modulePath": "acme.products.prod_sink",
                            "dataTargetId": "tgt",
                            "dependencyBindings": {"upA": "node_a"},
                        },
                        {
                            "moduleId": "node_a",
                            "modulePath": "acme.products.prod_a",
                            "dataTargetId": "tgt",
                            "dependencyBindings": {"upB": "node_b"},
                        },
                        {
                            "moduleId": "node_b",
                            "modulePath": "acme.products.prod_b",
                            "dataTargetId": "tgt",
                            "dependencyBindings": {"upA": "node_a"},
                        },
                    ]
                },
            }
        }
    )

    ws = WorkspaceResolver.resolve(cfg, config_dir=tmp_path)
    assert len(ws.cycle_paths) == 1
    cycle = ws.cycle_paths[0]
    assert cycle in (("node_a", "node_b", "node_a"), ("node_b", "node_a", "node_b"))
    assert "sink_c" not in cycle

    errors = ConfigValidator.validate(ws)
    cycle_errors = [e for e in errors if "Circular dependency" in e or "cycle" in e.lower()]
    assert cycle_errors
    assert all("sink_c" not in e for e in cycle_errors)


def test_domain_variants_preserve_multi_version_for_composite_and_reject_single_domain_conflict(
    tmp_path: pathlib.Path,
) -> None:
    ns_root = tmp_path / "custom"

    _write_yaml(
        ns_root / "products" / "multi_erp_composite" / "manifest.yaml",
        {
            "category": "consumption_product",
            "builder": "flat_product",
            "dependencies": {
                "eccErp": {
                    "modulePath": "cortex.sap.foundations.sap",
                    "supportedVersions": ["ecc", "s4"],
                    "tables": {"ecc": ["t001"], "s4": ["t001"]},
                },
                "s4Erp": {
                    "modulePath": "cortex.sap.foundations.sap",
                    "supportedVersions": ["ecc", "s4"],
                    "tables": {"ecc": ["t001"], "s4": ["t001"]},
                },
            },
        },
    )
    _write_yaml(
        ns_root / "products" / "conflicting_sap_product" / "manifest.yaml",
        {
            "category": "source_aligned_product",
            "builder": "sap_product",
            "dependencies": {
                "eccErp": {
                    "modulePath": "cortex.sap.foundations.sap",
                    "supportedVersions": ["ecc", "s4"],
                    "tables": {"ecc": ["t001"], "s4": ["t001"]},
                },
                "s4Erp": {
                    "modulePath": "cortex.sap.foundations.sap",
                    "supportedVersions": ["ecc", "s4"],
                    "tables": {"ecc": ["t001"], "s4": ["t001"]},
                },
            },
        },
    )

    base_raw = {
        "data": {
            "bigQueryLocation": "US",
            "namespaces": [
                {"name": "cortex"},
                {"name": "custom", "path": str(ns_root)},
            ],
            "datasets": [
                {"id": "raw_ecc", "projectId": "p", "datasetId": "raw_ecc"},
                {"id": "cdc_ecc", "projectId": "p", "datasetId": "cdc_ecc"},
                {"id": "raw_s4", "projectId": "p", "datasetId": "raw_s4"},
                {"id": "cdc_s4", "projectId": "p", "datasetId": "cdc_s4"},
                {"id": "prod_ds", "projectId": "p", "datasetId": "prod_ds"},
            ],
            "modules": {
                "foundations": [
                    {
                        "moduleId": "erp_ecc",
                        "modulePath": "cortex.sap.foundations.sap",
                        "dataSourceId": "raw_ecc",
                        "dataTargetId": "cdc_ecc",
                        "moduleSettings": {"sapVersion": "ecc", "mandt": "100"},
                    },
                    {
                        "moduleId": "erp_s4",
                        "modulePath": "cortex.sap.foundations.sap",
                        "dataSourceId": "raw_s4",
                        "dataTargetId": "cdc_s4",
                        "moduleSettings": {"sapVersion": "s4", "mandt": "100"},
                    },
                ],
                "products": [
                    {
                        "moduleId": "sap_cust",
                        "modulePath": "cortex.sap.products.customers",
                        "dataTargetId": "prod_ds",
                        "dependencyBindings": {"sapModule": "erp_s4"},
                    },
                    {
                        "moduleId": "comp_erp",
                        "modulePath": "custom.products.multi_erp_composite",
                        "dataTargetId": "prod_ds",
                        "dependencyBindings": {"eccErp": "erp_ecc", "s4Erp": "erp_s4"},
                    },
                ],
            },
        }
    }

    ws = WorkspaceResolver.resolve(GlobalConfig.model_validate(base_raw), config_dir=tmp_path)
    assert not ConfigValidator.validate(ws)

    by_id = {p.module_id: p for p in ws.products}
    assert by_id["sap_cust"].domain_variants["sap"] == frozenset({"s4"})
    assert by_id["sap_cust"].variant("sap") == "s4"
    assert by_id["comp_erp"].domain_variants["sap"] == frozenset({"ecc", "s4"})
    assert by_id["comp_erp"].variant("sap") is None

    # Adding a single-domain SapProductBuilder bound to conflicting ecc + s4 fails ConfigValidator
    conflict_raw = yaml.safe_load(yaml.safe_dump(base_raw))
    conflict_raw["data"]["modules"]["products"].append(
        {
            "moduleId": "bad_sap_prod",
            "modulePath": "custom.products.conflicting_sap_product",
            "dataTargetId": "prod_ds",
            "dependencyBindings": {"eccErp": "erp_ecc", "s4Erp": "erp_s4"},
        }
    )
    ws_conflict = WorkspaceResolver.resolve(
        GlobalConfig.model_validate(conflict_raw), config_dir=tmp_path
    )
    errors = ConfigValidator.validate(ws_conflict)
    assert any("bad_sap_prod" in err and ("ecc" in err and "s4" in err) for err in errors)


def test_catalog_only_consumer_infers_variant_from_unambiguous_single_version_dep(
    tmp_path: pathlib.Path,
) -> None:
    ns_root = tmp_path / "cat_ns"
    _write_yaml(
        ns_root / "products" / "s4_cat_consumer" / "manifest.yaml",
        {
            "category": "consumption_product",
            "builder": "sap_product",
            "dependencies": {
                "catSource": {
                    "modulePath": "cortex.sap.products.customers",
                    "supportedVersions": ["s4"],
                    "tables": ["customers"],
                }
            },
        },
    )

    cfg = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [
                    {"name": "cortex"},
                    {"name": "cat_ns", "path": str(ns_root)},
                ],
                "datasets": [{"id": "prod_ds", "projectId": "p", "datasetId": "prod_ds"}],
                "modules": {
                    "catalogs": [
                        {
                            "id": "ah_sap",
                            "type": "analytics_hub",
                            "connectionSettings": {
                                "projectId": "sub-proj",
                                "datasetId": "linked_sap_s4",
                            },
                            "inlineTableSettings": {"tables": ["customers"]},
                        }
                    ],
                    "products": [
                        {
                            "moduleId": "s4_from_cat",
                            "modulePath": "cat_ns.products.s4_cat_consumer",
                            "dataTargetId": "prod_ds",
                            "dependencyBindings": {"catSource": "ah_sap"},
                        }
                    ],
                },
            }
        }
    )

    ws = WorkspaceResolver.resolve(cfg, config_dir=tmp_path)
    assert not ws.resolution_errors
    prod = ws.products[0]
    assert prod.domain_variants.get("sap") == frozenset({"s4"})
    assert prod.variant("sap") == "s4"


def test_required_tables_absorbing_lattice_for_standalone_bounded_and_unbounded_consumers(
    tmp_path: pathlib.Path,
) -> None:
    ns_root = tmp_path / "lat_ns"

    _write_yaml(
        ns_root / "products" / "bounded_a" / "manifest.yaml",
        {
            "category": "consumption_product",
            "builder": "flat_product",
            "dependencies": {
                "erp": {
                    "modulePath": "cortex.sap.foundations.sap",
                    "supportedVersions": ["s4"],
                    "tables": {"s4": ["t001", "kna1"]},
                }
            },
        },
    )
    _write_yaml(
        ns_root / "products" / "bounded_b" / "manifest.yaml",
        {
            "category": "consumption_product",
            "builder": "flat_product",
            "dependencies": {
                "erp": {
                    "modulePath": "cortex.sap.foundations.sap",
                    "supportedVersions": ["s4"],
                    "tables": {"s4": ["t001", "adr6"]},
                }
            },
        },
    )
    _write_yaml(
        ns_root / "products" / "unbounded_c" / "manifest.yaml",
        {
            "category": "consumption_product",
            "builder": "flat_product",
            "dependencies": {
                "erp": {
                    "modulePath": "cortex.sap.foundations.sap",
                }
            },
        },
    )

    def _make_cfg(products: list[dict[str, object]]) -> GlobalConfig:
        return GlobalConfig.model_validate(
            {
                "data": {
                    "bigQueryLocation": "US",
                    "namespaces": [
                        {"name": "cortex"},
                        {"name": "lat_ns", "path": str(ns_root)},
                    ],
                    "datasets": [
                        {"id": "raw", "projectId": "p", "datasetId": "raw"},
                        {"id": "cdc", "projectId": "p", "datasetId": "cdc"},
                        {"id": "prod", "projectId": "p", "datasetId": "prod"},
                    ],
                    "modules": {
                        "foundations": [
                            {
                                "moduleId": "erp",
                                "modulePath": "cortex.sap.foundations.sap",
                                "dataSourceId": "raw",
                                "dataTargetId": "cdc",
                                "moduleSettings": {"sapVersion": "s4", "mandt": "100"},
                            }
                        ],
                        "products": products,
                    },
                }
            }
        )

    # 1. Standalone foundation (or only disabled consumers) -> required_tables is None
    ws_standalone = WorkspaceResolver.resolve(
        _make_cfg(
            [
                {
                    "moduleId": "disabled_a",
                    "enabled": False,
                    "modulePath": "lat_ns.products.bounded_a",
                    "dataTargetId": "prod",
                    "dependencyBindings": {"erp": "erp"},
                }
            ]
        ),
        config_dir=tmp_path,
    )
    assert ws_standalone.foundations[0].required_tables is None

    # 2. All enabled consumers declare explicit tables -> union frozenset (plus deployAlways DDIC)
    ws_bounded = WorkspaceResolver.resolve(
        _make_cfg(
            [
                {
                    "moduleId": "p_a",
                    "modulePath": "lat_ns.products.bounded_a",
                    "dataTargetId": "prod",
                    "dependencyBindings": {"erp": "erp"},
                },
                {
                    "moduleId": "p_b",
                    "modulePath": "lat_ns.products.bounded_b",
                    "dataTargetId": "prod",
                    "dependencyBindings": {"erp": "erp"},
                },
            ]
        ),
        config_dir=tmp_path,
    )
    assert ws_bounded.foundations[0].required_tables == frozenset(
        {"t001", "kna1", "adr6", "dd01l", "dd03l", "dd04t", "dd07l", "dd07t", "dd08l"}
    )

    # 3. Absorbing lattice top (None U S = None) when any enabled consumer is unbounded
    ws_unbounded = WorkspaceResolver.resolve(
        _make_cfg(
            [
                {
                    "moduleId": "p_a",
                    "modulePath": "lat_ns.products.bounded_a",
                    "dataTargetId": "prod",
                    "dependencyBindings": {"erp": "erp"},
                },
                {
                    "moduleId": "p_c",
                    "modulePath": "lat_ns.products.unbounded_c",
                    "dataTargetId": "prod",
                    "dependencyBindings": {"erp": "erp"},
                },
            ]
        ),
        config_dir=tmp_path,
    )
    assert ws_unbounded.foundations[0].required_tables is None


def test_workspace_resolver_catalog_table_settings_canonical_and_malformed_errors(
    tmp_path: pathlib.Path,
) -> None:
    valid_ts_file = tmp_path / "valid_cat_ts.yaml"
    valid_ts_file.write_text(
        "tables:\n  - t001\nvariants:\n  s4:\n    - acdoca\n  ecc:\n    - bseg\n",
        encoding="utf-8",
    )
    empty_ts_file = tmp_path / "empty_cat_ts.yaml"
    empty_ts_file.write_text("# empty file\n", encoding="utf-8")
    bad_scalar_file = tmp_path / "bad_scalar_ts.yaml"
    bad_scalar_file.write_text("not_a_mapping\n", encoding="utf-8")
    legacy_shape_file = tmp_path / "legacy_shape_ts.yaml"
    legacy_shape_file.write_text("Orders:\n  enabled: true\n", encoding="utf-8")

    def _lh_cat(cat_id: str, **extra: object) -> dict[str, object]:
        return {
            "id": cat_id,
            "type": "lakehouse_delta_share",
            "connectionSettings": {
                "catalogId": f"phys_{cat_id}",
                "projectId": "cat-proj",
                "location": "US",
                "shares": [{"shareId": "s1"}],
            },
            **extra,
        }

    cfg_valid = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "modules": {
                    "catalogs": [
                        _lh_cat("c_inline_flat", inlineTableSettings={"tables": ["t1"]}),
                        _lh_cat(
                            "c_inline_variants",
                            variants={"sap": "s4"},
                            inlineTableSettings={
                                "tables": ["t001"],
                                "variants": {"s4": ["acdoca"], "ecc": ["bseg"]},
                            },
                        ),
                        _lh_cat(
                            "c_file_variants",
                            variants={"sap": "s4"},
                            tableSettings=valid_ts_file.name,
                        ),
                    ]
                },
            }
        }
    )
    ws_ok = WorkspaceResolver.resolve(cfg_valid, config_dir=tmp_path)
    assert not ws_ok.resolution_errors
    cats = {c.id: c for c in ws_ok.catalogs}
    assert cats["c_inline_flat"].table_settings is not None
    assert cats["c_inline_flat"].table_settings.get_enabled_tables() == {"t1"}
    assert cats["c_inline_variants"].table_settings is not None
    assert cats["c_inline_variants"].table_settings.get_enabled_tables(version="s4") == {
        "t001",
        "acdoca",
    }
    assert cats["c_file_variants"].table_settings is not None
    assert cats["c_file_variants"].table_settings.get_enabled_tables(version="s4") == {
        "t001",
        "acdoca",
    }

    with pytest.raises(ValidationError):
        GlobalConfig.model_validate(
            {
                "data": {
                    "bigQueryLocation": "US",
                    "modules": {
                        "catalogs": [
                            _lh_cat("bad_inline", inlineTableSettings={"Orders": {"enabled": True}})
                        ]
                    },
                }
            }
        )

    cfg_bad = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "modules": {
                    "catalogs": [
                        _lh_cat("empty_file", tableSettings=empty_ts_file.name),
                        _lh_cat("bad_file", tableSettings=bad_scalar_file.name),
                        _lh_cat("legacy_file", tableSettings=legacy_shape_file.name),
                    ]
                },
            }
        }
    )
    ws_bad = WorkspaceResolver.resolve(cfg_bad, config_dir=tmp_path)
    assert any("empty_file" in err for err in ws_bad.resolution_errors)
    assert any("bad_file" in err for err in ws_bad.resolution_errors)
    assert any("legacy_file" in err for err in ws_bad.resolution_errors)


def test_catalog_only_single_version_versioned_dep_infers_and_multi_version_fails_validator(
    tmp_path: pathlib.Path,
) -> None:
    ns_root = tmp_path / "h01_ns"
    _write_yaml(
        ns_root / "products" / "downstream_s4" / "manifest.yaml",
        {
            "category": "consumption_product",
            "builder": "sap_product",
            "dependencies": {
                "ujMod": {
                    "modulePath": "cortex.sap.products.universal_journal",
                    "supportedVersions": ["ecc", "s4"],
                    "tables": {"ecc": ["universal_journal"], "s4": ["universal_journal"]},
                }
            },
        },
    )

    # 1. Single-version VersionedDependencyInfo (universal_journal) bound to catalog
    # without variants infers 's4' and propagates 's4' to downstream consumers.
    uj_tables = ["acdoca", "faglflext", "finsc_cmp_versnd", "finsc_ld_cmp", "ska1", "skat", "t001"]
    cfg_single = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [
                    {"name": "cortex"},
                    {"name": "h01_ns", "path": str(ns_root)},
                ],
                "datasets": [
                    {"id": "d1", "projectId": "p", "datasetId": "d1"},
                    {"id": "d2", "projectId": "p", "datasetId": "d2"},
                ],
                "modules": {
                    "catalogs": [
                        {
                            "id": "ah_sap_s4",
                            "type": "analytics_hub",
                            "connectionSettings": {"projectId": "sub", "datasetId": "sap_cdc"},
                            "inlineTableSettings": {
                                "tables": [t.strip() for t in uj_tables]
                                + ["skb1", "t009", "t009b", "t882g", "tbsl", "tbslt", "tcurx"]
                            },
                        }
                    ],
                    "products": [
                        {
                            "moduleId": "uj_prod",
                            "modulePath": "cortex.sap.products.universal_journal",
                            "dataTargetId": "d1",
                            "dependencyBindings": {"sapModule": "ah_sap_s4"},
                        },
                        {
                            "moduleId": "down_prod",
                            "modulePath": "h01_ns.products.downstream_s4",
                            "dataTargetId": "d2",
                            "dependencyBindings": {"ujMod": "uj_prod"},
                        },
                    ],
                },
            }
        }
    )
    ws_single = WorkspaceResolver.resolve(cfg_single, config_dir=tmp_path)
    prods = {p.module_id: p for p in ws_single.products}
    assert prods["uj_prod"].active_variant == "s4"
    assert prods["down_prod"].active_variant == "s4"

    # 2. Multi-version product (customers: ecc, s4) bound to catalog without variants
    # MUST fail ConfigValidator.
    cfg_multi = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [{"name": "cortex"}],
                "datasets": [{"id": "d1", "projectId": "p", "datasetId": "d1"}],
                "modules": {
                    "catalogs": [
                        {
                            "id": "ah_sap_ambig",
                            "type": "analytics_hub",
                            "connectionSettings": {"projectId": "sub", "datasetId": "sap_cdc"},
                            "inlineTableSettings": {"tables": ["kna1", "t001"]},
                        }
                    ],
                    "products": [
                        {
                            "moduleId": "cust_ambig",
                            "modulePath": "cortex.sap.products.customers",
                            "dataTargetId": "d1",
                            "dependencyBindings": {"sapModule": "ah_sap_ambig"},
                        }
                    ],
                },
            }
        }
    )
    ws_multi = WorkspaceResolver.resolve(cfg_multi, config_dir=tmp_path)
    assert ws_multi.products[0].active_variant is None
    val_errors = ConfigValidator.validate(ws_multi)
    assert any("cust_ambig" in e and "variants" in e for e in val_errors)


def test_product_module_settings_hydration_schemaless_and_typed(
    tmp_path: pathlib.Path,
) -> None:
    from types import MappingProxyType
    from typing import Any, ClassVar

    import pydantic
    import pytest

    from common.schemas.config_schema import CortexBaseModel
    from common.sdk import FlatProductBuilder
    from common.services.builder_resolver import PluginOverrides

    ns_root = tmp_path / "prod_settings_ns"
    _write_yaml(
        ns_root / "products" / "schemaless_prod" / "manifest.yaml",
        {
            "category": "consumption_product",
            "builder": "flat_product",
        },
    )
    _write_yaml(
        ns_root / "products" / "typed_prod" / "manifest.yaml",
        {
            "category": "consumption_product",
            "builder": "custom_typed_product",
        },
    )

    class CustomProductSettings(CortexBaseModel):
        reporting_currency: str = pydantic.Field(alias="reportingCurrency")
        fiscal_month: int = pydantic.Field(default=1, alias="fiscalMonth")

    class CustomTypedProductBuilder(FlatProductBuilder):
        plugin_id: ClassVar[str | None] = "custom_typed_product"
        module_settings_schema_cls: ClassVar[type[Any] | None] = CustomProductSettings

    overrides = PluginOverrides(builders={"custom_typed_product": CustomTypedProductBuilder})

    # (a) Schemaless FlatProductBuilder + (b) Valid typed CustomTypedProductBuilder
    cfg_ok = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [{"name": "prod_settings_ns", "path": str(ns_root)}],
                "datasets": [{"id": "d1", "projectId": "p", "datasetId": "d1"}],
                "modules": {
                    "products": [
                        {
                            "moduleId": "p_schemaless",
                            "modulePath": "prod_settings_ns.products.schemaless_prod",
                            "dataTargetId": "d1",
                            "moduleSettings": {"reportingCurrency": "EUR"},
                        },
                        {
                            "moduleId": "p_typed_valid",
                            "modulePath": "prod_settings_ns.products.typed_prod",
                            "dataTargetId": "d1",
                            "moduleSettings": {"reportingCurrency": "GBP", "fiscalMonth": 4},
                        },
                    ]
                },
            }
        }
    )
    ws_ok = WorkspaceResolver.resolve(cfg_ok, config_dir=tmp_path, plugins=overrides)
    assert not ws_ok.resolution_errors, ws_ok.resolution_errors
    prods_ok = {p.module_id: p for p in ws_ok.products}

    schemaless_mod = prods_ok["p_schemaless"]
    assert isinstance(schemaless_mod.module_settings, MappingProxyType)
    assert dict(schemaless_mod.module_settings) == {"reportingCurrency": "EUR"}
    with pytest.raises(TypeError):
        schemaless_mod.module_settings["mutated"] = "nope"  # type: ignore[index]

    typed_mod = prods_ok["p_typed_valid"]
    assert isinstance(typed_mod.module_settings, CustomProductSettings)
    assert typed_mod.module_settings.reporting_currency == "GBP"
    assert typed_mod.module_settings.fiscal_month == 4

    # (b) Missing required field & invalid field on CustomTypedProductBuilder record errors
    cfg_bad = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [{"name": "prod_settings_ns", "path": str(ns_root)}],
                "datasets": [{"id": "d1", "projectId": "p", "datasetId": "d1"}],
                "modules": {
                    "products": [
                        {
                            "moduleId": "p_typed_missing",
                            "modulePath": "prod_settings_ns.products.typed_prod",
                            "dataTargetId": "d1",
                        },
                        {
                            "moduleId": "p_typed_invalid",
                            "modulePath": "prod_settings_ns.products.typed_prod",
                            "dataTargetId": "d1",
                            "moduleSettings": {"reportingCurrency": "GBP", "fiscalMonth": "bad"},
                        },
                    ]
                },
            }
        }
    )
    ws_bad = WorkspaceResolver.resolve(cfg_bad, config_dir=tmp_path, plugins=overrides)
    assert any(
        "Invalid or missing 'moduleSettings'" in e and "p_typed_missing" in e
        for e in ws_bad.resolution_errors
    )
    assert any(
        "Invalid 'moduleSettings'" in e and "p_typed_invalid" in e for e in ws_bad.resolution_errors
    )


def test_product_table_settings_base_custom_schema_e2e_waist(
    tmp_path: pathlib.Path,
) -> None:
    """ProductTableSettingsBase custom table_settings_schema works end-to-end without adapters."""
    from types import SimpleNamespace
    from typing import Any, ClassVar
    from unittest.mock import MagicMock

    import pydantic

    from common.schemas.enums import MaterializationType
    from common.schemas.protocols import ProductTableSettingsProtocol, TableSettingsProtocol
    from common.schemas.table_settings_schema import (
        CustomRuleConfig,
        PartitionDetails,
        ProductTableItem,
        ProductTableSettingsBase,
        TableAssertionsConfig,
    )
    from common.sdk import FlatProductBuilder
    from common.services.builder_resolver import PluginOverrides
    from common.services.config_loader import ConfigLoader
    from common.services.dataform_workspace_builder import DataformWorkspaceBuilder
    from common.services.partition_drift import warn_partition_drift

    class CustomOrderSettings(ProductTableSettingsBase):
        renamed_orders_table: str = pydantic.Field(alias="renamedOrdersTable")
        check_vbap: bool = pydantic.Field(default=True, alias="checkVbap")

        def get_table_map(self, version: str | None = None) -> dict[str, ProductTableItem]:
            del version
            assertions = (
                TableAssertionsConfig(
                    custom_rules=[
                        CustomRuleConfig(
                            name="orders_vbap_exists",
                            sql_expression=(
                                "SELECT vbeln FROM ${self()} "
                                "WHERE vbeln NOT IN (SELECT vbeln FROM ${ref('vbap')})"
                            ),
                        )
                    ]
                )
                if self.check_vbap
                else None
            )
            return {
                "orders": ProductTableItem(
                    enabled=True,
                    tableName=self.renamed_orders_table,
                    materializationType=MaterializationType.TABLE,
                    partitionDetails=PartitionDetails.model_validate(
                        {
                            "partitionType": "time",
                            "dataType": "DATE",
                            "column": "erdat",
                            "timeGrain": "DAY",
                        }
                    ),
                    assertions=assertions,
                )
            }

    class CustomOrderBuilder(FlatProductBuilder):
        plugin_id: ClassVar[str | None] = "custom_order_builder"
        table_settings_schema: ClassVar[type[Any] | None] = CustomOrderSettings

    ns_root = tmp_path / "acme_ns"
    # Custom product p_orders
    p_orders_dir = ns_root / "products" / "orders_mod"
    _write_yaml(
        p_orders_dir / "manifest.yaml",
        {
            "category": "source_aligned_product",
            "builder": "custom_order_builder",
            "dependencies": {
                "erp": {
                    "modulePath": "cortex.sap.foundations.sap",
                    "tables": ["vbak"],
                }
            },
        },
    )
    _write_yaml(
        p_orders_dir / "table_settings.default.yaml",
        {"renamedOrdersTable": "orders_renamed", "checkVbap": True},
    )
    _write_yaml(
        p_orders_dir / "annotations" / "orders.yaml",
        {
            "description": "Orders domain table annotation",
            "fields": [{"name": "vbeln", "description": "Sales Document"}],
        },
    )
    (p_orders_dir / "definitions").mkdir(parents=True, exist_ok=True)
    (p_orders_dir / "definitions" / "orders.js").write_text(
        "// ___MODULE_CONTEXT___\n// ___TABLE_CONFIG___\n",
        encoding="utf-8",
    )

    # Downstream composite product c_kpi depending on renamed table 'orders_renamed'
    c_kpi_dir = ns_root / "products" / "kpi_mod"
    _write_yaml(
        c_kpi_dir / "manifest.yaml",
        {
            "category": "consumption_product",
            "builder": "flat_product",
            "dependencies": {
                "ordersDep": {
                    "modulePath": "acme_ns.products.orders_mod",
                    "tables": ["orders_renamed"],
                }
            },
        },
    )
    _write_yaml(
        c_kpi_dir / "table_settings.default.yaml",
        {"kpi": {"enabled": True, "materializationType": "view"}},
    )
    (c_kpi_dir / "definitions").mkdir(parents=True, exist_ok=True)
    (c_kpi_dir / "definitions" / "kpi.js").write_text(
        "// ___MODULE_CONTEXT___\n// ___TABLE_CONFIG___\n",
        encoding="utf-8",
    )

    overrides = PluginOverrides(builders={"custom_order_builder": CustomOrderBuilder})

    for mode in ("default", "inline"):
        p_orders_cfg: dict[str, Any] = {
            "moduleId": "p_orders",
            "modulePath": "acme_ns.products.orders_mod",
            "dataTargetId": "rep_ds",
            "dependencyBindings": {"erp": "f_erp"},
        }
        if mode == "inline":
            p_orders_cfg["inlineTableSettings"] = {
                "renamedOrdersTable": "orders_renamed",
                "checkVbap": True,
            }

        cfg_path = tmp_path / f"config_{mode}.yaml"
        _write_yaml(
            cfg_path,
            {
                "buildEnvironment": {"buildProjectId": "build-proj"},
                "data": {
                    "bigQueryLocation": "US",
                    "assertionsEnabled": True,
                    "namespaces": [
                        {"name": "cortex"},
                        {"name": "acme_ns", "path": str(ns_root)},
                    ],
                    "datasets": [
                        {"id": "raw_ds", "projectId": "proj", "datasetId": "raw_ds"},
                        {"id": "cdc_ds", "projectId": "proj", "datasetId": "cdc_ds"},
                        {"id": "rep_ds", "projectId": "proj", "datasetId": "rep_ds"},
                    ],
                    "modules": {
                        "foundations": [
                            {
                                "moduleId": "f_erp",
                                "modulePath": "cortex.sap.foundations.sap",
                                "dataSourceId": "raw_ds",
                                "external": True,
                                "moduleSettings": {"sapVersion": "ecc", "mandt": "100"},
                            }
                        ],
                        "products": [
                            p_orders_cfg,
                            {
                                "moduleId": "c_kpi",
                                "modulePath": "acme_ns.products.kpi_mod",
                                "dataTargetId": "rep_ds",
                                "dependencyBindings": {"ordersDep": "p_orders"},
                            },
                        ],
                    },
                },
            },
        )

        ws, val_errors = ConfigLoader.load_and_resolve(
            cfg_path,
            workspace_root=tmp_path,
            plugins=overrides,
        )
        assert val_errors == [], f"[{mode}] unexpected errors: {val_errors}"
        assert ws is not None

        f_erp = {f.module_id: f for f in ws.foundations}["f_erp"]
        assert f_erp.required_tables == frozenset(
            {"vbak", "vbap", "dd01l", "dd03l", "dd04t", "dd07l", "dd07t", "dd08l"}
        )

        prods = {p.module_id: p for p in ws.products}
        p_orders = prods["p_orders"]
        assert isinstance(p_orders.table_settings, CustomOrderSettings)
        assert isinstance(p_orders.table_settings, TableSettingsProtocol)
        assert isinstance(p_orders.table_settings, ProductTableSettingsProtocol)
        assert dict(p_orders.published_to_stem) == {"orders_renamed": "orders"}

        builder_inst = CustomOrderBuilder()
        loaded_ann = builder_inst.load_annotations(p_orders, "orders_renamed")
        assert loaded_ann is not None
        assert loaded_ann.description == "Orders domain table annotation"

        out_dir = tmp_path / f"dist_{mode}"
        assert DataformWorkspaceBuilder(ws, out_dir, write_credentials=False).build() is True

        config_js = (out_dir / "includes" / "config.js").read_text(encoding="utf-8")
        # p_orders sources include both manifest 'vbak' and assertion-referenced 'vbap'
        p_orders_block = config_js.split('"p_orders":')[1].split('"c_kpi":')[0]
        assert '"vbak"' in p_orders_block
        assert '"vbap"' in p_orders_block
        # c_kpi sources include adapted published name 'orders_renamed'
        c_kpi_block = config_js.split('"c_kpi":')[1]
        assert '"orders_renamed"' in c_kpi_block

        orders_js = (out_dir / p_orders.definitions_dir / "orders.js").read_text(encoding="utf-8")
        assert '"tableName": "orders_renamed"' in orders_js
        assert "Orders domain table annotation" in orders_js

        # warn_partition_drift inspects adapted ProductTableSettingsProtocol
        fake_client = MagicMock()
        fake_client.list_tables.side_effect = lambda ds_fqn: (
            [SimpleNamespace(table_id="orders_renamed")] if ds_fqn == "proj.rep_ds" else []
        )
        fake_client.get_table.return_value = SimpleNamespace(
            time_partitioning=None,
            range_partitioning=None,
        )
        fake_bq_mgr = MagicMock()
        fake_bq_mgr.get_client.return_value = fake_client

        drift_warnings = warn_partition_drift(
            ws,
            bq_manager=fake_bq_mgr,
        )
        assert len(drift_warnings) == 1
        assert "proj.rep_ds.orders_renamed" in drift_warnings[0]
        assert "p_orders" in drift_warnings[0]


def test_installed_wheel_workspace_root_and_dual_assertion_search_dirs(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fix 2: Installed wheel falls back to Path.cwd(), and config_dir + workspace_root align."""
    import common.services.workspace_resolver as wr_mod
    from common.services.config_loader import ConfigLoader
    from common.services.dataform_workspace_builder import DataformWorkspaceBuilder

    # Part A: Simulate installed .whl layout without <parents[3]>/src/data_modules
    fake_venv_file = (
        tmp_path
        / "fake_venv"
        / "lib"
        / "python3.13"
        / "site-packages"
        / "common"
        / "services"
        / "workspace_resolver.py"
    )
    fake_venv_file.parent.mkdir(parents=True, exist_ok=True)
    fake_venv_file.write_text("# simulated wheel location\n", encoding="utf-8")
    assert not (fake_venv_file.resolve().parents[3] / "src" / "data_modules").is_dir()

    customer_cwd = tmp_path / "customer_workspace"
    customer_cwd.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(wr_mod, "__file__", str(fake_venv_file))
    monkeypatch.chdir(customer_cwd)

    minimal_cfg = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [{"name": "cortex"}],
                "datasets": [{"id": "d1", "projectId": "p", "datasetId": "d1"}],
                "modules": {},
            }
        }
    )
    ws_wheel = WorkspaceResolver.resolve(minimal_cfg)
    assert ws_wheel.workspace_root == customer_cwd.resolve()

    # Part B: config_dir != workspace_root with both config_dir-relative and workspace_root-relative
    # custom assertion templateFile paths
    configs_subdir = customer_cwd / "configs"
    (configs_subdir / "cfg_sql").mkdir(parents=True, exist_ok=True)
    (customer_cwd / "ws_sql").mkdir(parents=True, exist_ok=True)

    (configs_subdir / "cfg_sql" / "from_config_dir.sql").write_text(
        "SELECT vbeln FROM ${self()} WHERE vbeln NOT IN (SELECT vbeln FROM ${ref('vbap')})\n",
        encoding="utf-8",
    )
    (customer_cwd / "ws_sql" / "from_workspace_root.sql").write_text(
        "SELECT vbeln FROM ${self()} WHERE vbeln NOT IN (SELECT vbeln FROM ${ref('lips')})\n",
        encoding="utf-8",
    )

    ns_root = tmp_path / "dual_sql_ns"
    prod_dir = ns_root / "products" / "ship_orders"
    _write_yaml(
        prod_dir / "manifest.yaml",
        {
            "category": "consumption_product",
            "builder": "flat_product",
            "dependencies": {
                "erp": {
                    "modulePath": "cortex.sap.foundations.sap",
                    "tables": ["vbak"],
                }
            },
        },
    )
    (prod_dir / "definitions").mkdir(parents=True, exist_ok=True)
    (prod_dir / "definitions" / "ship_orders.js").write_text(
        "// ___MODULE_CONTEXT___\n// ___TABLE_CONFIG___\n",
        encoding="utf-8",
    )

    cfg_file = configs_subdir / "config.yaml"
    _write_yaml(
        cfg_file,
        {
            "buildEnvironment": {"buildProjectId": "build-proj"},
            "data": {
                "bigQueryLocation": "US",
                "assertionsEnabled": True,
                "namespaces": [
                    {"name": "cortex"},
                    {"name": "dual_sql_ns", "path": str(ns_root)},
                ],
                "datasets": [
                    {"id": "raw_ds", "projectId": "proj", "datasetId": "raw_ds"},
                    {"id": "cdc_ds", "projectId": "proj", "datasetId": "cdc_ds"},
                    {"id": "rep_ds", "projectId": "proj", "datasetId": "rep_ds"},
                ],
                "modules": {
                    "foundations": [
                        {
                            "moduleId": "f_erp",
                            "modulePath": "cortex.sap.foundations.sap",
                            "dataSourceId": "raw_ds",
                            "external": True,
                            "moduleSettings": {"sapVersion": "ecc", "mandt": "100"},
                        }
                    ],
                    "products": [
                        {
                            "moduleId": "p_ship",
                            "modulePath": "dual_sql_ns.products.ship_orders",
                            "dataTargetId": "rep_ds",
                            "dependencyBindings": {"erp": "f_erp"},
                            "inlineTableSettings": {
                                "ship_orders": {
                                    "enabled": True,
                                    "materializationType": "table",
                                    "assertions": {
                                        "customRules": [
                                            {
                                                "name": "chk_cfg_rel",
                                                "templateFile": "cfg_sql/from_config_dir.sql",
                                            },
                                            {
                                                "name": "chk_ws_rel",
                                                "templateFile": "ws_sql/from_workspace_root.sql",
                                            },
                                        ]
                                    },
                                }
                            },
                        }
                    ],
                },
            },
        },
    )

    ws_dual, errs_dual = ConfigLoader.load_and_resolve(cfg_file)
    assert errs_dual == [], errs_dual
    assert ws_dual is not None
    assert ws_dual.workspace_root == customer_cwd.resolve()
    assert ws_dual.config_dir == configs_subdir.resolve()

    f_erp = {f.module_id: f for f in ws_dual.foundations}["f_erp"]
    assert f_erp.required_tables == frozenset(
        {"vbak", "vbap", "lips", "dd01l", "dd03l", "dd04t", "dd07l", "dd07t", "dd08l"}
    )

    out_dir = tmp_path / "dist_dual"
    assert DataformWorkspaceBuilder(ws_dual, out_dir, write_credentials=False).build() is True
    config_js = (out_dir / "includes" / "config.js").read_text(encoding="utf-8")
    assert '"vbak"' in config_js
    assert '"vbap"' in config_js
    assert '"lips"' in config_js
    assert '"kna1"' not in config_js


def test_custom_versioned_product_builder_default_domain_non_rootmodel_waist(
    tmp_path: pathlib.Path,
) -> None:
    """Round 2 Fix: VersionedProductBuilder (variant_domain=None) propagates active_variant."""
    from types import SimpleNamespace
    from typing import Any, ClassVar
    from unittest.mock import MagicMock

    import pydantic

    from common.schemas.config_schema import CortexBaseModel
    from common.schemas.enums import MaterializationType
    from common.schemas.table_settings_schema import (
        PartitionDetails,
        ProductTableItem,
        ProductTableSettingsBase,
    )
    from common.sdk import VersionedProductBuilder
    from common.services.builder_resolver import PluginOverrides
    from common.services.config_loader import ConfigLoader
    from common.services.dataform_workspace_builder import DataformWorkspaceBuilder
    from common.services.partition_drift import warn_partition_drift

    seen_versions: list[str | None] = []

    class CustomVariantSlice(CortexBaseModel):
        enabled: bool
        table_name: str | None = pydantic.Field(default=None, alias="tableName")

    class CustomVersionedSettings(ProductTableSettingsBase):
        ecc: CustomVariantSlice
        s4: CustomVariantSlice

        def get_table_map(self, version: str | None = None) -> dict[str, ProductTableItem]:
            if version is None:
                return {}
            seen_versions.append(version)
            sec = getattr(self, version)
            return {
                "orders": ProductTableItem(
                    enabled=sec.enabled,
                    tableName=sec.table_name,
                    materializationType=MaterializationType.TABLE,
                    partitionDetails=PartitionDetails.model_validate(
                        {
                            "partitionType": "time",
                            "dataType": "DATE",
                            "column": "erdat",
                            "timeGrain": "DAY",
                        }
                    ),
                )
            }

    class CustomVersionedOrderBuilder(VersionedProductBuilder):
        plugin_id: ClassVar[str | None] = "custom_versioned_orders"
        table_settings_schema: ClassVar[type[Any] | None] = CustomVersionedSettings
        # Intentionally inherits default variant_domain = None and requires_variant = True!

    assert CustomVersionedOrderBuilder.variant_domain is None
    assert CustomVersionedOrderBuilder.requires_variant is True

    ns_root = tmp_path / "ver_ns"
    p_dir = ns_root / "products" / "ver_orders"
    _write_yaml(
        p_dir / "manifest.yaml",
        {
            "category": "source_aligned_product",
            "builder": "custom_versioned_orders",
            "dependencies": {
                "erp": {
                    "modulePath": "cortex.sap.foundations.sap",
                    "supportedVersions": ["ecc", "s4"],
                    "tables": {"ecc": ["vbak"], "s4": ["vbak"]},
                }
            },
        },
    )
    settings_payload: dict[str, object] = {
        "ecc": {"enabled": False, "tableName": "orders_ecc"},
        "s4": {"enabled": True, "tableName": "orders_s4"},
    }
    _write_yaml(p_dir / "table_settings.default.yaml", settings_payload)
    (p_dir / "definitions" / "s4").mkdir(parents=True, exist_ok=True)
    (p_dir / "definitions" / "s4" / "orders.js").write_text(
        "// ___MODULE_CONTEXT___\n// ___TABLE_CONFIG___\n",
        encoding="utf-8",
    )

    c_kpi_dir = ns_root / "products" / "ver_kpi"
    _write_yaml(
        c_kpi_dir / "manifest.yaml",
        {
            "category": "consumption_product",
            "builder": "flat_product",
            "dependencies": {
                "ordersDep": {
                    "modulePath": "ver_ns.products.ver_orders",
                    "tables": ["orders_s4"],
                }
            },
        },
    )
    _write_yaml(
        c_kpi_dir / "table_settings.default.yaml",
        {"kpi": {"enabled": True, "materializationType": "view"}},
    )
    (c_kpi_dir / "definitions").mkdir(parents=True, exist_ok=True)
    (c_kpi_dir / "definitions" / "kpi.js").write_text(
        "// ___MODULE_CONTEXT___\n// ___TABLE_CONFIG___\n",
        encoding="utf-8",
    )

    overrides = PluginOverrides(builders={"custom_versioned_orders": CustomVersionedOrderBuilder})

    for mode in ("default", "inline"):
        seen_versions.clear()
        p_cfg: dict[str, Any] = {
            "moduleId": "p_orders",
            "modulePath": "ver_ns.products.ver_orders",
            "dataTargetId": "rep_ds",
            "dependencyBindings": {"erp": "f_erp"},
        }
        if mode == "inline":
            p_cfg["inlineTableSettings"] = settings_payload

        cfg_path = tmp_path / f"ver_cfg_{mode}.yaml"
        _write_yaml(
            cfg_path,
            {
                "buildEnvironment": {"buildProjectId": "build-proj"},
                "data": {
                    "bigQueryLocation": "US",
                    "namespaces": [
                        {"name": "cortex"},
                        {"name": "ver_ns", "path": str(ns_root)},
                    ],
                    "datasets": [
                        {"id": "raw_ds", "projectId": "proj", "datasetId": "raw_ds"},
                        {"id": "rep_ds", "projectId": "proj", "datasetId": "rep_ds"},
                    ],
                    "modules": {
                        "foundations": [
                            {
                                "moduleId": "f_erp",
                                "modulePath": "cortex.sap.foundations.sap",
                                "dataSourceId": "raw_ds",
                                "external": True,
                                "moduleSettings": {"sapVersion": "s4", "mandt": "100"},
                            }
                        ],
                        "products": [
                            p_cfg,
                            {
                                "moduleId": "c_kpi",
                                "modulePath": "ver_ns.products.ver_kpi",
                                "dataTargetId": "rep_ds",
                                "dependencyBindings": {"ordersDep": "p_orders"},
                            },
                        ],
                    },
                },
            },
        )

        ws, val_errors = ConfigLoader.load_and_resolve(
            cfg_path,
            workspace_root=tmp_path,
            plugins=overrides,
        )
        assert val_errors == [], f"[{mode}] unexpected errors: {val_errors}"
        assert ws is not None
        assert None not in seen_versions
        assert set(seen_versions) == {"s4"}

        p_node = {p.module_id: p for p in ws.products}["p_orders"]
        assert p_node.active_variant == "s4"
        assert dict(p_node.published_to_stem) == {"orders_s4": "orders"}

        out_dir = tmp_path / f"ver_dist_{mode}"
        assert DataformWorkspaceBuilder(ws, out_dir, write_credentials=False).build() is True
        assert None not in seen_versions

        orders_js = (out_dir / p_node.definitions_dir / "orders.js").read_text(encoding="utf-8")
        assert '"tableName": "orders_s4"' in orders_js

        fake_client = MagicMock()
        fake_client.list_tables.side_effect = lambda ds_fqn: (
            [SimpleNamespace(table_id="orders_s4")] if ds_fqn == "proj.rep_ds" else []
        )
        fake_client.get_table.return_value = SimpleNamespace(
            time_partitioning=None,
            range_partitioning=None,
        )
        fake_bq_mgr = MagicMock()
        fake_bq_mgr.get_client.return_value = fake_client

        drift_warnings = warn_partition_drift(
            ws,
            bq_manager=fake_bq_mgr,
        )
        assert len(drift_warnings) == 1
        assert "proj.rep_ds.orders_s4" in drift_warnings[0]


def test_builtin_versioned_product_active_variant_isolation_in_waist(
    tmp_path: pathlib.Path,
) -> None:
    """Round 2 Fix: Built-in versioned_product isolates inactive variant tables and assertions."""
    from common.services.config_loader import ConfigLoader

    ns_root = tmp_path / "builtin_ver_ns"

    ver_dir = ns_root / "products" / "erp_orders"
    _write_yaml(
        ver_dir / "manifest.yaml",
        {
            "category": "source_aligned_product",
            "builder": "versioned_product",
            "dependencies": {
                "erp": {
                    "modulePath": "cortex.sap.foundations.sap",
                    "supportedVersions": ["ecc", "s4"],
                    "tables": {"ecc": ["vbak"], "s4": ["vbak"]},
                }
            },
        },
    )
    _write_yaml(
        ver_dir / "table_settings.default.yaml",
        {
            "ecc": {
                "orders_ecc": {
                    "enabled": True,
                    "materializationType": "table",
                    "assertions": {
                        "customRules": [
                            {
                                "name": "ecc_only_lips_check",
                                "sqlExpression": (
                                    "SELECT vbeln FROM ${self()} "
                                    "WHERE vbeln NOT IN (SELECT vbeln FROM ${ref('lips')})"
                                ),
                            }
                        ]
                    },
                }
            },
            "s4": {
                "orders_s4": {
                    "enabled": True,
                    "materializationType": "table",
                }
            },
        },
    )

    bad_kpi_dir = ns_root / "products" / "bad_ecc_consumer"
    _write_yaml(
        bad_kpi_dir / "manifest.yaml",
        {
            "category": "consumption_product",
            "builder": "flat_product",
            "dependencies": {
                "ordersDep": {
                    "modulePath": "builtin_ver_ns.products.erp_orders",
                    "tables": ["orders_ecc"],
                }
            },
        },
    )
    _write_yaml(
        bad_kpi_dir / "table_settings.default.yaml",
        {"kpi": {"enabled": True, "materializationType": "view"}},
    )

    cfg_path = tmp_path / "builtin_ver_s4.yaml"
    _write_yaml(
        cfg_path,
        {
            "buildEnvironment": {"buildProjectId": "build-proj"},
            "data": {
                "bigQueryLocation": "US",
                "assertionsEnabled": True,
                "namespaces": [
                    {"name": "cortex"},
                    {"name": "builtin_ver_ns", "path": str(ns_root)},
                ],
                "datasets": [
                    {"id": "raw_ds", "projectId": "proj", "datasetId": "raw_ds"},
                    {"id": "rep_ds", "projectId": "proj", "datasetId": "rep_ds"},
                ],
                "modules": {
                    "foundations": [
                        {
                            "moduleId": "f_erp",
                            "modulePath": "cortex.sap.foundations.sap",
                            "dataSourceId": "raw_ds",
                            "external": True,
                            "moduleSettings": {"sapVersion": "s4", "mandt": "100"},
                        }
                    ],
                    "products": [
                        {
                            "moduleId": "p_ver",
                            "modulePath": "builtin_ver_ns.products.erp_orders",
                            "dataTargetId": "rep_ds",
                            "dependencyBindings": {"erp": "f_erp"},
                        },
                        {
                            "moduleId": "c_kpi",
                            "modulePath": "builtin_ver_ns.products.bad_ecc_consumer",
                            "dataTargetId": "rep_ds",
                            "dependencyBindings": {"ordersDep": "p_ver"},
                        },
                    ],
                },
            },
        },
    )

    # Resolve workspace directly to inspect lattice & active_variant, then validate
    raw_dict = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    cfg_obj, syn_errs = ConfigLoader.load_dict(raw_dict, config_dir=tmp_path)
    assert syn_errs == [] and cfg_obj is not None
    ws = WorkspaceResolver.resolve(cfg_obj, config_dir=tmp_path, workspace_root=tmp_path)

    p_ver = {p.module_id: p for p in ws.products}["p_ver"]
    assert p_ver.active_variant == "s4"

    # Inactive 'ecc' assertion referencing 'lips' MUST NOT leak into s4 foundation required_tables!
    f_erp = {f.module_id: f for f in ws.foundations}["f_erp"]
    assert f_erp.required_tables == frozenset(
        {"vbak", "dd01l", "dd03l", "dd04t", "dd07l", "dd07t", "dd08l"}
    )

    # Downstream c_kpi requiring inactive 'orders_ecc' MUST fail validation on an 's4' workspace!
    ws_validated, val_errors = ConfigLoader.load_and_resolve(cfg_path, workspace_root=tmp_path)
    assert ws_validated is None
    assert any(
        "c_kpi" in err and "orders_ecc" in err and "missing or disabled" in err
        for err in val_errors
    ), val_errors


def test_versioned_product_unresolved_and_conflicting_variants_never_crash_and_fail_validation(
    tmp_path: pathlib.Path,
) -> None:
    """Round 3 Fix 1 & 2: Unresolved/ambiguous/conflicting variants never crash and fail cleanly."""
    from typing import Any, ClassVar

    import pydantic

    from common.schemas.config_schema import CortexBaseModel
    from common.schemas.enums import MaterializationType
    from common.schemas.table_settings_schema import (
        CustomRuleConfig,
        ProductTableItem,
        ProductTableSettingsBase,
        TableAssertionsConfig,
    )
    from common.sdk import FlatProductBuilder, VersionedProductBuilder
    from common.services.builder_resolver import PluginOverrides
    from common.services.config_loader import ConfigLoader

    seen_versions: list[str | None] = []

    class CustomVariantSlice(CortexBaseModel):
        enabled: bool
        table_name: str | None = pydantic.Field(default=None, alias="tableName")

    class CustomVersionedSettings(ProductTableSettingsBase):
        ecc: CustomVariantSlice
        s4: CustomVariantSlice

        def get_table_map(self, version: str | None = None) -> dict[str, ProductTableItem]:
            if version is None:
                return {}
            seen_versions.append(version)
            sec = getattr(self, version)
            return {
                "orders": ProductTableItem(
                    enabled=sec.enabled,
                    tableName=sec.table_name,
                    materializationType=MaterializationType.TABLE,
                    assertions=TableAssertionsConfig(
                        custom_rules=[
                            CustomRuleConfig(
                                name="ref_vbak",
                                sql_expression=(
                                    "SELECT 1 FROM ${self()} "
                                    "WHERE id IN (SELECT id FROM ${ref('vbak')})"
                                ),
                            )
                        ]
                    ),
                )
            }

    class StrictVersionedBuilder(VersionedProductBuilder):
        plugin_id: ClassVar[str | None] = "strict_ver_builder"
        table_settings_schema: ClassVar[type[Any] | None] = CustomVersionedSettings

    class StrictDomainBuilder(FlatProductBuilder):
        plugin_id: ClassVar[str | None] = "strict_erp_domain_builder"
        variant_domain: ClassVar[str | None] = "erp"
        table_settings_schema: ClassVar[type[Any] | None] = CustomVersionedSettings

    overrides = PluginOverrides(
        builders={
            "strict_ver_builder": StrictVersionedBuilder,
            "strict_erp_domain_builder": StrictDomainBuilder,
        }
    )

    ns_root = tmp_path / "r3_ns"
    # Upstream flat product with no variants (for C1: len(domain_variants) == 0)
    flat_up_dir = ns_root / "products" / "flat_up"
    _write_yaml(
        flat_up_dir / "manifest.yaml",
        {
            "category": "source_aligned_product",
            "builder": "flat_product",
            "dependencies": {},
        },
    )
    _write_yaml(
        flat_up_dir / "table_settings.default.yaml",
        {
            "vbak": {"enabled": True, "materializationType": "table"},
            "acct": {"enabled": True, "materializationType": "table"},
        },
    )

    # 1. Built-in versioned_product module
    builtin_dir = ns_root / "products" / "builtin_ver"
    _write_yaml(
        builtin_dir / "manifest.yaml",
        {
            "category": "consumption_product",
            "builder": "versioned_product",
            "dependencies": {
                "depA": {"modulePath": "r3_ns.products.flat_up", "tables": ["vbak"]},
                "depB": {"modulePath": "r3_ns.products.flat_up", "tables": ["acct"]},
            },
        },
    )
    _write_yaml(
        builtin_dir / "table_settings.default.yaml",
        {
            "ecc": {"orders": {"enabled": True, "materializationType": "table"}},
            "s4": {"orders": {"enabled": True, "materializationType": "table"}},
        },
    )

    # 2. Custom VersionedProductBuilder subclass module
    custom_dir = ns_root / "products" / "custom_ver"
    _write_yaml(
        custom_dir / "manifest.yaml",
        {
            "category": "consumption_product",
            "builder": "strict_ver_builder",
            "dependencies": {
                "depA": {"modulePath": "r3_ns.products.flat_up", "tables": ["vbak"]},
                "depB": {"modulePath": "r3_ns.products.flat_up", "tables": ["acct"]},
            },
        },
    )
    custom_ts: dict[str, object] = {
        "ecc": {"enabled": True, "tableName": "orders_ecc"},
        "s4": {"enabled": True, "tableName": "orders_s4"},
    }
    _write_yaml(custom_dir / "table_settings.default.yaml", custom_ts)

    # 3. Custom FlatProductBuilder with variant_domain = "erp"
    dom_dir = ns_root / "products" / "dom_ver"
    _write_yaml(
        dom_dir / "manifest.yaml",
        {
            "category": "consumption_product",
            "builder": "strict_erp_domain_builder",
            "dependencies": {
                "depA": {"modulePath": "r3_ns.products.flat_up", "tables": ["vbak"]},
                "depB": {"modulePath": "r3_ns.products.flat_up", "tables": ["acct"]},
            },
        },
    )
    _write_yaml(dom_dir / "table_settings.default.yaml", custom_ts)

    # Downstream consumer depending on target module
    for target_kind, mod_path in (
        ("builtin", "r3_ns.products.builtin_ver"),
        ("custom", "r3_ns.products.custom_ver"),
    ):
        kpi_dir = ns_root / "products" / f"kpi_{target_kind}"
        _write_yaml(
            kpi_dir / "manifest.yaml",
            {
                "category": "consumption_product",
                "builder": "flat_product",
                "dependencies": {
                    "ordersDep": {"modulePath": mod_path, "tables": ["orders"]},
                },
            },
        )
        _write_yaml(
            kpi_dir / "table_settings.default.yaml",
            {"kpi": {"enabled": True, "materializationType": "view"}},
        )

    catalogs_payload: list[dict[str, object]] = [
        {
            "id": "cat_erp_s4",
            "type": "analytics_hub",
            "connectionSettings": {"projectId": "sub", "datasetId": "erp_s4"},
            "variants": {"erp": "s4"},
            "inlineTableSettings": {"tables": ["vbak", "acct"]},
        },
        {
            "id": "cat_erp_ecc",
            "type": "analytics_hub",
            "connectionSettings": {"projectId": "sub", "datasetId": "erp_ecc"},
            "variants": {"erp": "ecc"},
            "inlineTableSettings": {"tables": ["vbak", "acct"]},
        },
        {
            "id": "cat_crm_v2",
            "type": "analytics_hub",
            "connectionSettings": {"projectId": "sub", "datasetId": "crm_v2"},
            "variants": {"crm": "v2"},
            "inlineTableSettings": {"tables": ["vbak", "acct"]},
        },
    ]

    scenarios: list[tuple[str, dict[str, str], str]] = [
        (
            "c1_no_variants",
            {"depA": "p_flat_up", "depB": "p_flat_up"},
            "requires an active variant, which could not be resolved",
        ),
        (
            "c1_omitted_bindings",
            {},
            "missing from 'dependencyBindings'",
        ),
        (
            "c2_multi_domain",
            {"depA": "cat_erp_s4", "depB": "cat_crm_v2"},
            "span multiple variant domains: ['crm', 'erp']",
        ),
        (
            "c3_conflicting_variants",
            {"depA": "cat_erp_ecc", "depB": "cat_erp_s4"},
            "different 'erp' variants: ['ecc', 's4']",
        ),
    ]

    for target_kind, mod_path in (
        ("builtin", "r3_ns.products.builtin_ver"),
        ("custom", "r3_ns.products.custom_ver"),
    ):
        for scen_name, bindings, expected_substr in scenarios:
            seen_versions.clear()
            cfg_path = tmp_path / f"{target_kind}_{scen_name}.yaml"
            _write_yaml(
                cfg_path,
                {
                    "buildEnvironment": {"buildProjectId": "build-proj"},
                    "data": {
                        "bigQueryLocation": "US",
                        "assertionsEnabled": True,
                        "namespaces": [{"name": "r3_ns", "path": str(ns_root)}],
                        "datasets": [
                            {"id": "rep_ds", "projectId": "proj", "datasetId": "rep_ds"},
                        ],
                        "modules": {
                            "catalogs": catalogs_payload,
                            "products": [
                                {
                                    "moduleId": "p_flat_up",
                                    "modulePath": "r3_ns.products.flat_up",
                                    "dataTargetId": "rep_ds",
                                },
                                {
                                    "moduleId": "p_target",
                                    "modulePath": mod_path,
                                    "dataTargetId": "rep_ds",
                                    "dependencyBindings": bindings,
                                },
                                {
                                    "moduleId": "c_kpi",
                                    "modulePath": f"r3_ns.products.kpi_{target_kind}",
                                    "dataTargetId": "rep_ds",
                                    "dependencyBindings": {"ordersDep": "p_target"},
                                },
                            ],
                        },
                    },
                },
            )
            ws, errs = ConfigLoader.load_and_resolve(
                cfg_path,
                workspace_root=tmp_path,
                plugins=overrides,
            )
            assert ws is None, f"[{target_kind}/{scen_name}] expected validation failure"
            assert seen_versions == [], (
                f"[{target_kind}/{scen_name}] should never invoke _parse_table_settings(None), "
                f"saw {seen_versions}"
            )
            assert any("p_target" in e and expected_substr in e for e in errs), (
                f"[{target_kind}/{scen_name}] missing '{expected_substr}' in {errs}"
            )

    # Also verify variant_domain='erp' custom builder never receives version=None when unresolved
    seen_versions.clear()
    dom_cfg_path = tmp_path / "dom_conflict.yaml"
    _write_yaml(
        dom_cfg_path,
        {
            "buildEnvironment": {"buildProjectId": "build-proj"},
            "data": {
                "bigQueryLocation": "US",
                "assertionsEnabled": True,
                "namespaces": [{"name": "r3_ns", "path": str(ns_root)}],
                "datasets": [{"id": "rep_ds", "projectId": "proj", "datasetId": "rep_ds"}],
                "modules": {
                    "catalogs": catalogs_payload,
                    "products": [
                        {
                            "moduleId": "p_dom",
                            "modulePath": "r3_ns.products.dom_ver",
                            "dataTargetId": "rep_ds",
                            "dependencyBindings": {"depA": "cat_erp_ecc", "depB": "cat_erp_s4"},
                        }
                    ],
                },
            },
        },
    )
    ws_dom, dom_errs = ConfigLoader.load_and_resolve(
        dom_cfg_path,
        workspace_root=tmp_path,
        plugins=overrides,
    )
    assert ws_dom is None
    assert seen_versions == []
    assert any("different 'erp' variants: ['ecc', 's4']" in e for e in dom_errs), dom_errs


def test_custom_product_table_settings_semantic_value_error_caught_cleanly(
    tmp_path: pathlib.Path,
) -> None:
    """Semantic ValueError and unexpected TypeError in custom table_settings_schema are caught."""
    from typing import Any, ClassVar

    import pydantic

    from common.schemas.table_settings_schema import ProductTableItem, ProductTableSettingsBase
    from common.sdk import VersionedProductBuilder
    from common.services.builder_resolver import PluginOverrides
    from common.services.config_loader import ConfigLoader

    raise_type_error = False

    class RawOrderSettings(ProductTableSettingsBase):
        mode: str

        @pydantic.model_validator(mode="after")
        def _validate_mode(self) -> RawOrderSettings:
            if raise_type_error:
                raise TypeError("genuine programming bug in custom schema")
            if self.mode.startswith("bad_"):
                raise ValueError(f"unsupported custom mode '{self.mode}'")
            return self

        def get_table_map(self, version: str | None = None) -> dict[str, ProductTableItem]:
            del version
            return {"orders_s4": ProductTableItem(enabled=True)}

    class FailingVersionedBuilder(VersionedProductBuilder):
        plugin_id: ClassVar[str | None] = "failing_ver_builder"
        table_settings_schema: ClassVar[type[Any] | None] = RawOrderSettings

    overrides = PluginOverrides(builders={"failing_ver_builder": FailingVersionedBuilder})
    ns_root = tmp_path / "fail_ver_ns"

    p_dir = ns_root / "products" / "orders"
    _write_yaml(
        p_dir / "manifest.yaml",
        {
            "category": "source_aligned_product",
            "builder": "failing_ver_builder",
            "dependencies": {
                "erp": {
                    "modulePath": "cortex.sap.foundations.sap",
                    "supportedVersions": ["ecc", "s4"],
                    "tables": {"ecc": ["vbak"], "s4": ["vbak"]},
                }
            },
        },
    )
    _write_yaml(p_dir / "table_settings.default.yaml", {"mode": "bad_default"})

    kpi_dir = ns_root / "products" / "orders_kpi"
    _write_yaml(
        kpi_dir / "manifest.yaml",
        {
            "category": "consumption_product",
            "builder": "flat_product",
            "dependencies": {
                "ordersDep": {
                    "modulePath": "fail_ver_ns.products.orders",
                    "tables": ["orders_s4"],
                }
            },
        },
    )
    _write_yaml(
        kpi_dir / "table_settings.default.yaml",
        {"kpi": {"enabled": True, "materializationType": "view"}},
    )

    agent_settings = tmp_path / "orders_agent_settings.yaml"
    _write_yaml(
        agent_settings,
        {
            "displayName": "Orders Agent",
            "description": "Orders conversational agent.",
            "inlineSystemInstruction": "Help with orders.",
            "dataProducts": [{"id": "p_orders", "tables": ["orders_s4"]}],
        },
    )

    for assertions_flag in (True, False):
        for use_inline, expected_src, expected_mode in (
            (False, "default file", "bad_default"),
            (True, "inlineTableSettings", "bad_inline"),
        ):
            p_mod_cfg: dict[str, object] = {
                "moduleId": "p_orders",
                "modulePath": "fail_ver_ns.products.orders",
                "dataTargetId": "rep_ds",
                "dependencyBindings": {"erp": "f_erp"},
            }
            if use_inline:
                p_mod_cfg["inlineTableSettings"] = {"mode": "bad_inline"}

            cfg_path = tmp_path / f"fail_s4_assert_{assertions_flag}_inline_{use_inline}.yaml"
            _write_yaml(
                cfg_path,
                {
                    "buildEnvironment": {"buildProjectId": "build-proj"},
                    "conversationalAnalytics": {
                        "enabled": True,
                        "location": "global",
                        "agents": [
                            {
                                "agentId": "orders-agent",
                                "enabled": True,
                                "agentSettings": str(agent_settings),
                            }
                        ],
                    },
                    "data": {
                        "bigQueryLocation": "US",
                        "assertionsEnabled": assertions_flag,
                        "namespaces": [
                            {"name": "cortex"},
                            {"name": "fail_ver_ns", "path": str(ns_root)},
                        ],
                        "datasets": [
                            {"id": "raw_ds", "projectId": "proj", "datasetId": "raw_ds"},
                            {"id": "rep_ds", "projectId": "proj", "datasetId": "rep_ds"},
                        ],
                        "modules": {
                            "foundations": [
                                {
                                    "moduleId": "f_erp",
                                    "modulePath": "cortex.sap.foundations.sap",
                                    "dataSourceId": "raw_ds",
                                    "external": True,
                                    "moduleSettings": {"sapVersion": "s4", "mandt": "100"},
                                }
                            ],
                            "products": [
                                p_mod_cfg,
                                {
                                    "moduleId": "c_kpi",
                                    "modulePath": "fail_ver_ns.products.orders_kpi",
                                    "dataTargetId": "rep_ds",
                                    "dependencyBindings": {"ordersDep": "p_orders"},
                                },
                            ],
                        },
                    },
                },
            )

            ws, errs = ConfigLoader.load_and_resolve(
                cfg_path,
                workspace_root=tmp_path,
                plugins=overrides,
            )
            assert ws is None
            assert any(
                "Invalid table settings format in " in e
                and expected_src in e
                and "for module 'p_orders'" in e
                and f"unsupported custom mode '{expected_mode}'" in e
                for e in errs
            ), f"[assertions={assertions_flag}, inline={use_inline}] got {errs}"

    # Programming TypeError inside custom schema validator is ALSO caught cleanly (B3)
    raise_type_error = True
    type_err_cfg = tmp_path / "fail_s4_assert_True_inline_False.yaml"
    ws_type_err, errs_type_err = ConfigLoader.load_and_resolve(
        type_err_cfg,
        workspace_root=tmp_path,
        plugins=overrides,
    )
    assert ws_type_err is None
    assert any(
        "Invalid table settings format in " in e
        and "for module 'p_orders'" in e
        and "genuine programming bug in custom schema" in e
        for e in errs_type_err
    ), f"got {errs_type_err}"


def test_flat_product_get_effective_table_settings_fallback_and_strict_deployment_targets(
    tmp_path: pathlib.Path,
) -> None:
    """#8 & #10: FlatProductBuilder default fallback and strict deployment targets."""
    from unittest.mock import MagicMock

    import pydantic

    from common.errors import CortexConfigError
    from common.schemas.config_schema import (
        DataformDeploymentTargetConfig,
        GitDeploymentTargetConfig,
    )
    from common.sdk import FlatProductBuilder

    # #8: FlatProductBuilder.get_effective_table_settings falls back to table_settings.default.yaml
    # when table_settings is None or unconfigured_empty, and raises CortexConfigError when absent.
    empty_dir = tmp_path / "empty_mod"
    empty_dir.mkdir(parents=True)
    node_missing = MagicMock(
        module_id="m_empty",
        module_dir=empty_dir,
        table_settings=None,
        active_variant=None,
    )
    with pytest.raises(CortexConfigError, match="No table settings found for module 'm_empty'"):
        FlatProductBuilder().get_effective_table_settings(node_missing)

    def_dir = tmp_path / "def_mod"
    _write_yaml(
        def_dir / "table_settings.default.yaml",
        {"orders_fact": {"enabled": True, "materializationType": "table"}},
    )
    node_with_default = MagicMock(
        module_id="m_def",
        module_dir=def_dir,
        table_settings=None,
        active_variant=None,
    )
    eff = FlatProductBuilder().get_effective_table_settings(node_with_default)
    assert list(eff) == ["orders_fact"]
    assert eff["orders_fact"].enabled is True

    # #10: DataformDeploymentTargetConfig and GitDeploymentTargetConfig forbid unknown extra keys.
    with pytest.raises(pydantic.ValidationError, match="Extra inputs are not permitted"):
        DataformDeploymentTargetConfig.model_validate(
            {
                "type": "dataform",
                "targetSettings": {
                    "repositoryProjectId": "p",
                    "repositoryRegion": "us-central1",
                    "repositoryName": "r",
                    "workspaceName": "w",
                },
                "unexpectedExtraKey": True,
            }
        )

    with pytest.raises(pydantic.ValidationError, match="Extra inputs are not permitted"):
        GitDeploymentTargetConfig.model_validate(
            {
                "type": "git",
                "targetSettings": {
                    "repositoryUrl": "https://example.com/repo.git",
                    "branch": "main",
                },
                "unexpectedExtraKey": "oops",
            }
        )


def test_pr584_r221725a_sparse_disable_on_sfdc_activities_preserves_tasks_defaults(
    tmp_path: pathlib.Path,
) -> None:
    """#221725(a): Sparse disable on activities keeps tasks enabled with full default settings."""
    import json
    import re

    from cortex.builders.sfdc_product_builder import SfdcProductBuilder

    from common.builders.context import BuildContext
    from common.services.config_validator import ConfigValidator

    ns_dir = tmp_path / "custom_sales_ns"
    sales_dir = ns_dir / "sfdc" / "products" / "sfdc_sales"
    (sales_dir / "definitions").mkdir(parents=True)
    (sales_dir / "definitions" / "sales_summary.js").write_text(
        "// ___MODULE_CONTEXT___\n// ___TABLE_CONFIG___\n",
        encoding="utf-8",
    )
    _write_yaml(
        sales_dir / "manifest.yaml",
        {
            "category": "consumption_product",
            "builder": "flat_product",
            "dependencies": {
                "sfdcActivities": {
                    "modulePath": "cortex.sfdc.products.activities",
                    "tables": ["tasks"],
                },
                "sfdcActivitiesWildcard": {
                    "modulePath": "cortex.sfdc.products.activities",
                },
            },
        },
    )
    _write_yaml(
        sales_dir / "table_settings.default.yaml",
        {"sales_summary": {"materializationType": "view"}},
    )

    cfg = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [
                    {"name": "cortex"},
                    {"name": "custom_sales_ns", "path": str(ns_dir)},
                ],
                "datasets": [
                    {"id": "sfdc_raw", "projectId": "p", "datasetId": "raw"},
                    {"id": "sfdc_cdc", "projectId": "p", "datasetId": "cdc"},
                    {"id": "sfdc_prod", "projectId": "p", "datasetId": "prod"},
                ],
                "modules": {
                    "foundation": [
                        {
                            "moduleId": "sfdc_fnd",
                            "modulePath": "cortex.sfdc.foundations.sfdc",
                            "dataSourceId": "sfdc_raw",
                            "dataTargetId": "sfdc_cdc",
                        }
                    ],
                    "product": [
                        {
                            "moduleId": "sfdc_activities",
                            "modulePath": "cortex.sfdc.products.activities",
                            "dataTargetId": "sfdc_prod",
                            "dependencyBindings": {"sfdcModule": "sfdc_fnd"},
                            "inlineTableSettings": {"events": {"enabled": False}},
                        },
                        {
                            "moduleId": "sfdc_sales",
                            "modulePath": "custom_sales_ns.sfdc.products.sfdc_sales",
                            "dataTargetId": "sfdc_prod",
                            "dependencyBindings": {
                                "sfdcActivities": "sfdc_activities",
                                "sfdcActivitiesWildcard": "sfdc_activities",
                            },
                        },
                    ],
                },
            }
        }
    )

    ws = WorkspaceResolver.resolve(cfg, config_dir=tmp_path)
    assert ConfigValidator.validate(ws) == []

    activities_mod = ws.resolve_product_reference("sfdc_activities")
    assert activities_mod.get_enabled_tables() == {"tasks"}
    assert activities_mod.effective_table_settings is not None
    assert activities_mod.effective_table_settings["events"].enabled is False
    assert activities_mod.effective_table_settings["tasks"].enabled is True

    out_dir = tmp_path / "dist"
    ctx = BuildContext(output_dir=out_dir, workspace=ws)
    SfdcProductBuilder().build(activities_mod, ctx)

    mod_out = ctx.module_output_dir(activities_mod)
    assert not (mod_out / "events.js").exists()
    assert (mod_out / "tasks.js").exists()

    tasks_js = (mod_out / "tasks.js").read_text(encoding="utf-8")
    m = re.search(r"const tableConfig = (\{.*?\});", tasks_js, re.DOTALL)
    assert m is not None
    tasks_cfg = json.loads(m.group(1))
    assert tasks_cfg["tableName"] == "tasks"
    assert tasks_cfg["materializationType"] == "incremental"
    assert "salesforce" in tasks_cfg["tags"]
    assert tasks_cfg["labels"]["line_of_business"] == "sales"
    assert tasks_cfg["labels"]["data_class"] == "transactional"

    sales_mod = ws.resolve_product_reference("sfdc_sales")
    SfdcProductBuilder().build(sales_mod, ctx)
    sales_sources = ctx.config_entries["product"]["sfdc_sales"]["sources"]
    assert [v.value for v in sales_sources["sfdcActivities"]["tables"]] == ["tasks"]
    assert [v.value for v in sales_sources["sfdcActivitiesWildcard"]["tables"]] == ["tasks"]


def test_pr584_r221725b_sparse_override_preserves_table_name_materialization_and_annotations(
    tmp_path: pathlib.Path,
) -> None:
    """#221725(b): Sparse override preserves default tableName, materializationType, annotations."""
    from common.schemas.enums import MaterializationType

    # 1. Flat product with disabled default VIEW + CamelCase tableName + stem annotation
    ns_dir = tmp_path / "compat_ns"
    ap_dir = ns_dir / "erp" / "products" / "accounts_payable"
    (ap_dir / "definitions").mkdir(parents=True)
    (ap_dir / "annotations").mkdir(parents=True)
    (ap_dir / "definitions" / "accounts_payable.js").write_text(
        "// ___MODULE_CONTEXT___\n// ___TABLE_CONFIG___\n",
        encoding="utf-8",
    )
    _write_yaml(
        ap_dir / "manifest.yaml",
        {
            "category": "consumption_product",
            "builder": "flat_product",
            "dependencies": {},
        },
    )
    _write_yaml(
        ap_dir / "table_settings.default.yaml",
        {
            "accounts_payable": {
                "enabled": False,
                "tableName": "AccountsPayable",
                "materializationType": "view",
            }
        },
    )
    _write_yaml(
        ap_dir / "annotations" / "accounts_payable.yaml",
        {
            "description": "Accounts Payable compatibility view",
            "fields": [{"name": "VendorId", "description": "Vendor identifier"}],
        },
    )

    cfg_flat = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [{"name": "compat_ns", "path": str(ns_dir)}],
                "datasets": [{"id": "tgt", "projectId": "p", "datasetId": "d"}],
                "modules": {
                    "foundation": [],
                    "product": [
                        {
                            "moduleId": "ap_compat",
                            "modulePath": "compat_ns.erp.products.accounts_payable",
                            "dataTargetId": "tgt",
                            "inlineTableSettings": {"accounts_payable": {"enabled": True}},
                        }
                    ],
                },
            }
        }
    )
    ws_flat = WorkspaceResolver.resolve(cfg_flat, config_dir=tmp_path)
    ap_mod = ws_flat.resolve_product_reference("ap_compat")
    assert ap_mod.effective_table_settings is not None
    ap_item = ap_mod.effective_table_settings["accounts_payable"]
    assert ap_item.enabled is True
    assert ap_item.table_name == "AccountsPayable"
    assert ap_item.materialization_type == MaterializationType.VIEW
    assert ap_mod.get_enabled_tables(lowercase=False) == {"AccountsPayable"}
    ann = ap_mod.load_table_annotation("AccountsPayable")
    assert ann is not None
    assert ann.description == "Accounts Payable compatibility view"

    # 2. Real cortex_v6_compatibility.sap.products.accounts_payable sparse s4 override
    cfg_v6 = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "datasets": [
                    {"id": "raw", "projectId": "p", "datasetId": "raw"},
                    {"id": "cdc", "projectId": "p", "datasetId": "cdc"},
                    {"id": "tgt", "projectId": "p", "datasetId": "tgt"},
                ],
                "modules": {
                    "foundation": [
                        {
                            "moduleId": "sap_cdc",
                            "modulePath": "cortex.sap.foundations.sap",
                            "dataSourceId": "raw",
                            "dataTargetId": "cdc",
                            "moduleSettings": {"sapVersion": "s4", "mandt": "100"},
                        }
                    ],
                    "product": [
                        {
                            "moduleId": "v6_ap",
                            "modulePath": "cortex_v6_compatibility.sap.products.accounts_payable",
                            "dataTargetId": "tgt",
                            "dependencyBindings": {"sapModule": "sap_cdc"},
                            "inlineTableSettings": {"s4": {"accounts_payable": {"enabled": True}}},
                        }
                    ],
                },
            }
        }
    )
    ws_v6 = WorkspaceResolver.resolve(cfg_v6, config_dir=tmp_path)
    v6_ap = ws_v6.resolve_product_reference("v6_ap")
    assert v6_ap.effective_table_settings is not None
    assert v6_ap.effective_table_settings["accounts_payable"].table_name == "AccountsPayable"
    assert (
        v6_ap.effective_table_settings["accounts_payable"].materialization_type
        == MaterializationType.TABLE
    )
    assert "AccountsPayable" in v6_ap.get_enabled_tables(lowercase=False)
    assert "DaysPayableOutstanding" in v6_ap.get_enabled_tables(lowercase=False)
    assert v6_ap.load_table_annotation("AccountsPayable") is not None


def test_pr584_r221725c_empty_default_table_settings_preserves_published_stem_and_none_t_config(
    tmp_path: pathlib.Path,
) -> None:
    """#221725(c): Empty {} table_settings.default.yaml keeps stem enabled and t_config=None."""
    import json
    import re

    from common.builders.context import BuildContext
    from common.builders.flat_product_builder import FlatProductBuilder

    ns_dir = tmp_path / "bdc_ns"
    sp_dir = ns_dir / "sap_bdc" / "products" / "sales_performance"
    (sp_dir / "definitions").mkdir(parents=True)
    (sp_dir / "definitions" / "sales_performance.js").write_text(
        "// ___MODULE_CONTEXT___\n// ___TABLE_CONFIG___\n",
        encoding="utf-8",
    )
    _write_yaml(
        sp_dir / "manifest.yaml",
        {
            "category": "consumption_product",
            "builder": "sap_bdc_product",
            "dependencies": {},
        },
    )
    (sp_dir / "table_settings.default.yaml").write_text("{}\n", encoding="utf-8")

    cfg = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [{"name": "bdc_ns", "path": str(ns_dir)}],
                "datasets": [{"id": "tgt", "projectId": "p", "datasetId": "d"}],
                "modules": {
                    "foundation": [],
                    "product": [
                        {
                            "moduleId": "bdc_sales_perf",
                            "modulePath": "bdc_ns.sap_bdc.products.sales_performance",
                            "dataTargetId": "tgt",
                        }
                    ],
                },
            }
        }
    )
    with pytest.warns(DeprecationWarning, match="flat_product"):
        ws = WorkspaceResolver.resolve(cfg, config_dir=tmp_path)
    sp_mod = ws.resolve_product_reference("bdc_sales_perf")
    assert sp_mod.get_enabled_tables() == {"sales_performance"}
    assert dict(sp_mod.effective_table_settings or {}) == {}
    assert FlatProductBuilder.default_materialization_type is None

    out_dir = tmp_path / "dist"
    ctx = BuildContext(output_dir=out_dir, workspace=ws)
    FlatProductBuilder().build(sp_mod, ctx)

    rendered = (ctx.module_output_dir(sp_mod) / "sales_performance.js").read_text(encoding="utf-8")
    m = re.search(r"const tableConfig = (\{.*?\});", rendered, re.DOTALL)
    assert m is not None
    t_cfg = json.loads(m.group(1))
    assert t_cfg["tableName"] == "sales_performance"
    assert "materializationType" not in t_cfg


def test_pr584_r221729_get_module_variant_plugin_crash_captured_without_cascade(
    tmp_path: pathlib.Path,
) -> None:
    """#221729: Crashing get_module_variant records structured error and suppresses cascades."""
    from typing import Any, ClassVar

    from common.builders.context import BuildContext
    from common.schemas.protocols import ModuleVariant
    from common.sdk import FoundationBuilder, ResolvedFoundationModule
    from common.services.builder_resolver import PluginOverrides
    from common.services.config_validator import ConfigValidator

    class BrokenVariantFoundationBuilder(FoundationBuilder):
        plugin_id: ClassVar[str | None] = "broken_var_fnd"
        variant_domain: ClassVar[str | None] = "sap"

        @classmethod
        def get_module_variant(cls, module_settings: Any) -> ModuleVariant | None:
            del module_settings
            raise RuntimeError("boom")

        def build(self, node: ResolvedFoundationModule, ctx: BuildContext) -> None:
            del node, ctx

    ns_dir = tmp_path / "broken_ns"
    fnd_dir = ns_dir / "erp" / "foundations" / "broken"
    fnd_dir.mkdir(parents=True)
    _write_yaml(
        fnd_dir / "manifest.yaml",
        {"category": "foundation", "builder": "broken_var_fnd"},
    )

    cfg = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [
                    {"name": "cortex"},
                    {"name": "broken_ns", "path": str(ns_dir)},
                ],
                "datasets": [
                    {"id": "raw", "projectId": "p", "datasetId": "raw"},
                    {"id": "cdc", "projectId": "p", "datasetId": "cdc"},
                    {"id": "prod", "projectId": "p", "datasetId": "prod"},
                ],
                "modules": {
                    "foundation": [
                        {
                            "moduleId": "broken_fnd",
                            "modulePath": "broken_ns.erp.foundations.broken",
                            "dataSourceId": "raw",
                            "dataTargetId": "cdc",
                        }
                    ],
                    "product": [
                        {
                            "moduleId": "sap_gl",
                            "modulePath": "cortex.sap.products.general_ledger_accounts",
                            "dataTargetId": "prod",
                            "dependencyBindings": {"sapModule": "broken_fnd"},
                        },
                        {
                            "moduleId": "sap_cust",
                            "modulePath": "cortex.sap.products.customers",
                            "dataTargetId": "prod",
                            "dependencyBindings": {"sapModule": "broken_fnd"},
                        },
                    ],
                },
            }
        }
    )

    ws = WorkspaceResolver.resolve(
        cfg,
        config_dir=tmp_path,
        plugins=PluginOverrides(builders={"broken_var_fnd": BrokenVariantFoundationBuilder}),
    )
    assert len(ws.resolution_errors) == 1
    assert (
        "Failed to resolve module variant for module 'broken_fnd' "
        "via BrokenVariantFoundationBuilder.get_module_variant(): boom"
    ) in ws.resolution_errors[0]

    val_errors = ConfigValidator.validate(ws)
    assert val_errors == list(ws.resolution_errors)
    assert not any("does not resolve to" in e for e in val_errors)
    assert not any("requires an active" in e for e in val_errors)


def test_pr584_merged_product_table_name_collision_and_case_coexistence(
    tmp_path: pathlib.Path,
) -> None:
    """Exact merged tableName collisions fail fast; case-distinct tables & annotations coexist."""
    import dataclasses

    from common.builders.context import BuildContext
    from common.builders.flat_product_builder import FlatProductBuilder
    from common.errors import CortexConfigError
    from common.schemas.config_schema import GlobalConfig
    from common.schemas.enums import MaterializationType
    from common.schemas.table_settings_schema import ProductTableItem, merge_product_table_maps
    from common.services.config_validator import ConfigValidator
    from common.services.workspace_resolver import WorkspaceResolver

    ns_dir = tmp_path / "custom_ns"
    mod_dir = ns_dir / "fin" / "products" / "ap"
    (mod_dir / "definitions").mkdir(parents=True)
    for stem in ("ap_summary", "accounts_payable"):
        (mod_dir / "definitions" / f"{stem}.js").write_text(
            "// ___MODULE_CONTEXT___\n// ___TABLE_CONFIG___\n",
            encoding="utf-8",
        )
    _write_yaml(
        mod_dir / "manifest.yaml",
        {"category": "consumption_product", "builder": "flat_product"},
    )
    _write_yaml(
        mod_dir / "table_settings.default.yaml",
        {
            "ap_summary": {"enabled": True, "tableName": "ApSummary"},
            "accounts_payable": {"enabled": False, "tableName": "AccountsPayable"},
        },
    )

    # 1a. Exact merged collision ("ApSummary") fails fast in WorkspaceResolver & ConfigValidator
    cfg_dup = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [{"name": "custom_ns", "path": str(ns_dir)}],
                "datasets": [{"id": "tgt", "projectId": "p", "datasetId": "d"}],
                "modules": {
                    "foundation": [],
                    "product": [
                        {
                            "moduleId": "ap_mod",
                            "modulePath": "custom_ns.fin.products.ap",
                            "dataTargetId": "tgt",
                            "inlineTableSettings": {
                                "accounts_payable": {
                                    "enabled": True,
                                    "tableName": "ApSummary",
                                }
                            },
                        }
                    ],
                },
            }
        }
    )
    ws_dup = WorkspaceResolver.resolve(cfg_dup, config_dir=tmp_path)
    assert len(ws_dup.resolution_errors) == 1
    assert "Duplicate published table name" in ws_dup.resolution_errors[0]
    assert ws_dup.products[0].has_table_settings_error is True
    assert ConfigValidator.validate(ws_dup) == list(ws_dup.resolution_errors)

    # 1b. Case-distinct BigQuery/Dataform names ("apsummary" vs "ApSummary") coexist cleanly
    cfg_case_ok = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [{"name": "custom_ns", "path": str(ns_dir)}],
                "datasets": [{"id": "tgt", "projectId": "p", "datasetId": "d"}],
                "modules": {
                    "foundation": [],
                    "product": [
                        {
                            "moduleId": "ap_mod",
                            "modulePath": "custom_ns.fin.products.ap",
                            "dataTargetId": "tgt",
                            "inlineTableSettings": {
                                "accounts_payable": {
                                    "enabled": True,
                                    "tableName": "apsummary",
                                }
                            },
                        }
                    ],
                },
            }
        }
    )
    ws_case_ok = WorkspaceResolver.resolve(cfg_case_ok, config_dir=tmp_path)
    assert ws_case_ok.resolution_errors == ()
    assert set(ws_case_ok.products[0].published_tables or ()) == {"ApSummary", "apsummary"}

    # 1c. Versioned SAP product exact sparse collision fails fast without cascade
    cfg_sap = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "datasets": [
                    {"id": "raw", "projectId": "p", "datasetId": "raw"},
                    {"id": "cdc", "projectId": "p", "datasetId": "cdc"},
                    {"id": "rep", "projectId": "p", "datasetId": "rep"},
                ],
                "modules": {
                    "foundation": [
                        {
                            "moduleId": "sap_cdc",
                            "modulePath": "cortex.sap.foundations.sap",
                            "dataSourceId": "raw",
                            "dataTargetId": "cdc",
                            "moduleSettings": {"sapVersion": "s4", "mandt": "100"},
                        }
                    ],
                    "product": [
                        {
                            "moduleId": "acc_docs",
                            "modulePath": "cortex.sap.products.accounting_documents",
                            "dataTargetId": "rep",
                            "dependencyBindings": {"sapModule": "sap_cdc"},
                            "inlineTableSettings": {
                                "s4": {
                                    "accounting_documents_header": {
                                        "tableName": "accounting_documents_item"
                                    }
                                }
                            },
                        }
                    ],
                },
            }
        }
    )
    ws_sap = WorkspaceResolver.resolve(cfg_sap, config_dir=tmp_path)
    assert len(ws_sap.resolution_errors) == 1
    assert "Duplicate published table name" in ws_sap.resolution_errors[0]
    assert ConfigValidator.validate(ws_sap) == list(ws_sap.resolution_errors)

    # 1d. Unconfigured stem exact collision fails in WorkspaceResolver and standalone build()
    unconf_dir = ns_dir / "fin" / "products" / "unconf_dup"
    (unconf_dir / "definitions").mkdir(parents=True)
    for stem in ("ApSummary", "other_doc"):
        (unconf_dir / "definitions" / f"{stem}.js").write_text(
            "// ___MODULE_CONTEXT___\n// ___TABLE_CONFIG___\n",
            encoding="utf-8",
        )
    _write_yaml(
        unconf_dir / "manifest.yaml",
        {"category": "consumption_product", "builder": "flat_product"},
    )
    _write_yaml(
        unconf_dir / "table_settings.default.yaml",
        {"other_doc": {"enabled": True, "tableName": "ApSummary"}},
    )
    cfg_unconf = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [{"name": "custom_ns", "path": str(ns_dir)}],
                "datasets": [{"id": "tgt", "projectId": "p", "datasetId": "d"}],
                "modules": {
                    "foundation": [],
                    "product": [
                        {
                            "moduleId": "unconf_mod",
                            "modulePath": "custom_ns.fin.products.unconf_dup",
                            "dataTargetId": "tgt",
                        }
                    ],
                },
            }
        }
    )
    ws_unconf = WorkspaceResolver.resolve(cfg_unconf, config_dir=tmp_path)
    assert len(ws_unconf.resolution_errors) == 1
    assert "Duplicate published table name" in ws_unconf.resolution_errors[0]

    standalone_node = dataclasses.replace(
        ws_unconf.products[0],
        effective_table_settings=None,
    )
    ctx_direct = BuildContext(output_dir=tmp_path / "dist_direct", workspace=ws_unconf)
    try:
        FlatProductBuilder().build(standalone_node, ctx_direct)
        raise AssertionError("Expected CortexConfigError for duplicate published table name")
    except CortexConfigError as exc:
        assert "resolve to 'ApSummary'" in str(exc)

    # 2. merge_product_table_maps prevents disabled default tableName hijacking/shadowing
    m_2a1 = merge_product_table_maps(
        {"legacy_ap": ProductTableItem(enabled=False, tableName="AccountsPayable")},
        {
            "AccountsPayable": ProductTableItem(
                enabled=True, materializationType=MaterializationType.TABLE
            )
        },
        known_stems={"legacy_ap", "AccountsPayable"},
    )
    assert m_2a1["legacy_ap"].enabled is False
    assert m_2a1["AccountsPayable"].enabled is True
    assert m_2a1["AccountsPayable"].materialization_type == MaterializationType.TABLE

    m_2a2 = merge_product_table_maps(
        {
            "legacy_ap": ProductTableItem(enabled=False, tableName="AccountsPayable"),
            "accountspayable": ProductTableItem(enabled=True),
        },
        {
            "AccountsPayable": ProductTableItem(
                enabled=True, materializationType=MaterializationType.TABLE
            )
        },
    )
    assert m_2a2["legacy_ap"].enabled is False
    assert m_2a2["accountspayable"].materialization_type == MaterializationType.TABLE

    m_2a3 = merge_product_table_maps(
        {
            "legacy_ap": ProductTableItem(enabled=False, tableName="AccountsPayable"),
            "current_ap": ProductTableItem(enabled=True, tableName="AccountsPayable"),
        },
        {"AccountsPayable": ProductTableItem(materializationType=MaterializationType.TABLE)},
    )
    assert m_2a3["legacy_ap"].enabled is False
    assert m_2a3["current_ap"].materialization_type == MaterializationType.TABLE

    # 3. Coexisting snake_case 'orders' + PascalCase 'Orders' never steal sibling annotations
    coex_dir = ns_dir / "sales" / "products" / "orders_coex"
    (coex_dir / "definitions").mkdir(parents=True)
    (coex_dir / "annotations").mkdir(parents=True)
    for stem in ("orders", "orders_legacy"):
        (coex_dir / "definitions" / f"{stem}.js").write_text(
            "// ___MODULE_CONTEXT___\n// ___TABLE_CONFIG___\n",
            encoding="utf-8",
        )
    _write_yaml(
        coex_dir / "manifest.yaml",
        {"category": "consumption_product", "builder": "flat_product"},
    )
    _write_yaml(
        coex_dir / "table_settings.default.yaml",
        {
            "orders": {"enabled": True, "materializationType": "table"},
            "orders_legacy": {
                "enabled": True,
                "tableName": "Orders",
                "materializationType": "view",
            },
        },
    )
    _write_yaml(
        coex_dir / "annotations" / "orders.yaml",
        {"description": "Strictly orders.js", "fields": [{"name": "id", "description": "ID"}]},
    )
    cfg_coex = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [{"name": "custom_ns", "path": str(ns_dir)}],
                "datasets": [{"id": "tgt", "projectId": "p", "datasetId": "d"}],
                "modules": {
                    "foundation": [],
                    "product": [
                        {
                            "moduleId": "coex_mod",
                            "modulePath": "custom_ns.sales.products.orders_coex",
                            "dataTargetId": "tgt",
                        }
                    ],
                },
            }
        }
    )
    ws_coex = WorkspaceResolver.resolve(cfg_coex, config_dir=tmp_path)
    assert ws_coex.resolution_errors == ()
    coex_node = ws_coex.products[0]
    assert coex_node.published_to_stem["orders"] == "orders"
    assert coex_node.published_to_stem["Orders"] == "orders_legacy"
    assert coex_node.load_table_annotation("orders") is not None
    assert coex_node.load_table_annotation("Orders") is None

    # Reverse: only orders_legacy.yaml exists -> 'orders' must NOT steal orders_legacy.yaml
    (coex_dir / "annotations" / "orders.yaml").unlink()
    _write_yaml(
        coex_dir / "annotations" / "orders_legacy.yaml",
        {"description": "Legacy only", "fields": [{"name": "id", "description": "ID"}]},
    )
    assert FlatProductBuilder().load_annotations(coex_node, "orders") is None
    assert coex_node.load_table_annotation("orders") is None
    assert coex_node.load_table_annotation("Orders") is not None

    # Exact-case Orders.yaml alongside orders.js resolves for 'Orders' without leaking to 'orders'
    (coex_dir / "annotations" / "orders_legacy.yaml").unlink()
    _write_yaml(
        coex_dir / "annotations" / "Orders.yaml",
        {"description": "PascalCase Orders only", "fields": [{"name": "id", "description": "ID"}]},
    )
    assert coex_node.load_table_annotation("orders") is None
    orders_pascal_ann = coex_node.load_table_annotation("Orders")
    assert orders_pascal_ann is not None
    assert orders_pascal_ann.description == "PascalCase Orders only"
    assert FlatProductBuilder().load_annotations(coex_node, "Orders") is not None

    # Ambiguous alias buckets in merge_product_table_maps invalidate to None (never arbitrary pick)
    from common.schemas.table_settings_schema import ProductTableItem, merge_product_table_maps

    ambig_merged = merge_product_table_maps(
        {
            "orders_a": ProductTableItem.model_validate({"enabled": True, "tableName": "Orders"}),
            "orders_b": ProductTableItem.model_validate({"enabled": True, "tableName": "Orders"}),
        },
        {"Orders": ProductTableItem.model_validate({"enabled": False})},
    )
    assert ambig_merged["orders_a"].enabled is True
    assert ambig_merged["orders_b"].enabled is True
    assert ambig_merged["Orders"].enabled is False

    # Versioned product with broken upstream sapVersion does not emit bogus cross-variant collision
    ver_dir = ns_dir / "sap" / "products" / "orders_ver"
    (ver_dir / "definitions" / "ecc").mkdir(parents=True)
    (ver_dir / "definitions" / "s4").mkdir(parents=True)
    (ver_dir / "definitions" / "ecc" / "orders_ecc.js").write_text("// ecc\n", encoding="utf-8")
    (ver_dir / "definitions" / "s4" / "orders_s4.js").write_text("// s4\n", encoding="utf-8")
    _write_yaml(
        ver_dir / "manifest.yaml",
        {
            "category": "source_aligned_product",
            "builder": "sap_product",
            "dependencies": {
                "erp": {
                    "modulePath": "cortex.sap.foundations.sap",
                    "supportedVersions": ["ecc", "s4"],
                    "tables": {"ecc": ["vbak"], "s4": ["vbak"]},
                }
            },
        },
    )
    _write_yaml(
        ver_dir / "table_settings.default.yaml",
        {
            "ecc": {"orders_ecc": {"enabled": True, "tableName": "Orders"}},
            "s4": {"orders_s4": {"enabled": True, "tableName": "Orders"}},
        },
    )
    cfg_ver = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [
                    {"name": "cortex"},
                    {"name": "custom_ns", "path": str(ns_dir)},
                ],
                "datasets": [
                    {"id": "raw", "projectId": "p", "datasetId": "raw"},
                    {"id": "tgt", "projectId": "p", "datasetId": "tgt"},
                ],
                "modules": {
                    "foundation": [
                        {
                            "moduleId": "sap_cdc",
                            "modulePath": "cortex.sap.foundations.sap",
                            "dataSourceId": "raw",
                            "external": True,
                            "moduleSettings": {"sapVersion": "invalid_ver", "mandt": "100"},
                        }
                    ],
                    "product": [
                        {
                            "moduleId": "orders_ver",
                            "modulePath": "custom_ns.sap.products.orders_ver",
                            "dataTargetId": "tgt",
                            "dependencyBindings": {"erp": "sap_cdc"},
                        }
                    ],
                },
            }
        }
    )
    ws_ver = WorkspaceResolver.resolve(cfg_ver, config_dir=tmp_path)
    val_errs_ver = ConfigValidator.validate(ws_ver)
    assert len(val_errs_ver) == 1
    assert "sapVersion" in val_errs_ver[0]
    assert not any("Duplicate published table name" in e for e in val_errs_ver)


def test_pr584_r225716_variant_producer_detection_and_invariants(tmp_path: pathlib.Path) -> None:
    """#225716: Only true variant producers set has_variant_error; invalid overrides fail fast."""
    from typing import Any, ClassVar

    import pydantic

    from common.builders.context import BuildContext
    from common.schemas.protocols import ModuleVariant
    from common.sdk import (
        CortexBaseModel,
        FlatProductBuilder,
        FoundationBuilder,
        ResolvedFoundationModule,
        VersionedProductBuilder,
    )
    from common.services.builder_resolver import PluginOverrides
    from common.services.config_validator import ConfigValidator

    class StrictModuleSettings(CortexBaseModel):
        required_token: str = pydantic.Field(alias="requiredToken", min_length=1)

    class NonVariantFoundationBuilder(FoundationBuilder):
        plugin_id: ClassVar[str | None] = "non_variant_fnd"
        module_settings_schema_cls = StrictModuleSettings

        def build(self, node: ResolvedFoundationModule, ctx: BuildContext) -> None:
            del node, ctx

    class NonVariantProductBuilder(FlatProductBuilder):
        plugin_id: ClassVar[str | None] = "non_variant_prod"
        module_settings_schema_cls = StrictModuleSettings

    class SapConsumerWithSettingsBuilder(VersionedProductBuilder):
        plugin_id: ClassVar[str | None] = "sap_consumer_with_settings"
        variant_domain: ClassVar[str | None] = "sap"
        module_settings_schema_cls = StrictModuleSettings

    class StaticMethodVariantFoundationBuilder(FoundationBuilder):
        plugin_id: ClassVar[str | None] = "static_var_fnd"
        variant_domain: ClassVar[str | None] = "erp"
        module_settings_schema_cls = StrictModuleSettings

        @staticmethod
        def get_module_variant(module_settings: Any) -> ModuleVariant | None:  # type: ignore[override]
            if isinstance(module_settings, StrictModuleSettings):
                return ModuleVariant(domain="erp", value="v1")
            return None

        def build(self, node: ResolvedFoundationModule, ctx: BuildContext) -> None:
            del node, ctx

    class MissingDomainVariantBuilder(FoundationBuilder):
        plugin_id: ClassVar[str | None] = "missing_domain_var_fnd"

        @classmethod
        def get_module_variant(cls, module_settings: Any) -> ModuleVariant | None:
            del module_settings
            return None

        def build(self, node: ResolvedFoundationModule, ctx: BuildContext) -> None:
            del node, ctx

    class MismatchedDomainVariantBuilder(FoundationBuilder):
        plugin_id: ClassVar[str | None] = "mismatched_domain_var_fnd"
        variant_domain: ClassVar[str | None] = "erp"

        @classmethod
        def get_module_variant(cls, module_settings: Any) -> ModuleVariant | None:
            del module_settings
            return ModuleVariant(domain="other", value="v1")

        def build(self, node: ResolvedFoundationModule, ctx: BuildContext) -> None:
            del node, ctx

    assert not NonVariantFoundationBuilder.is_variant_producer()
    assert not NonVariantProductBuilder.is_variant_producer()
    assert not SapConsumerWithSettingsBuilder.is_variant_producer()
    assert StaticMethodVariantFoundationBuilder.is_variant_producer()

    ns_dir = tmp_path / "var_test_ns"
    for rel, cat_name, b_id in [
        ("foundations/non_var_fnd", "foundation", "non_variant_fnd"),
        ("products/non_var_prod", "source_aligned_product", "non_variant_prod"),
        ("products/sap_cons", "source_aligned_product", "sap_consumer_with_settings"),
        ("foundations/static_erp", "foundation", "static_var_fnd"),
        ("foundations/missing_dom", "foundation", "missing_domain_var_fnd"),
        ("foundations/mismatch_dom", "foundation", "mismatched_domain_var_fnd"),
    ]:
        mod_dir = ns_dir / rel
        mod_dir.mkdir(parents=True)
        _write_yaml(mod_dir / "manifest.yaml", {"category": cat_name, "builder": b_id})
        if cat_name != "foundation":
            (mod_dir / "definitions").mkdir()
            (mod_dir / "definitions" / "t1.js").write_text("// ok\n", encoding="utf-8")
            if b_id == "sap_consumer_with_settings":
                _write_yaml(
                    mod_dir / "table_settings.default.yaml",
                    {"s4": {"t1": {"enabled": True}}},
                )
            else:
                _write_yaml(mod_dir / "table_settings.default.yaml", {"t1": {"enabled": True}})

    overrides = PluginOverrides(
        builders={
            "non_variant_fnd": NonVariantFoundationBuilder,
            "non_variant_prod": NonVariantProductBuilder,
            "sap_consumer_with_settings": SapConsumerWithSettingsBuilder,
            "static_var_fnd": StaticMethodVariantFoundationBuilder,
            "missing_domain_var_fnd": MissingDomainVariantBuilder,
            "mismatched_domain_var_fnd": MismatchedDomainVariantBuilder,
        }
    )

    # 1-3: Invalid moduleSettings on non-variant builders & consumers -> has_variant_error=False;
    #      on true variant producer -> has_variant_error=True.
    cfg_invalid_settings = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [{"name": "var_test_ns", "path": str(ns_dir)}],
                "datasets": [
                    {"id": "raw", "projectId": "p", "datasetId": "raw"},
                    {"id": "tgt", "projectId": "p", "datasetId": "tgt"},
                ],
                "modules": {
                    "foundation": [
                        {
                            "moduleId": "nv_fnd",
                            "modulePath": "var_test_ns.foundations.non_var_fnd",
                            "dataSourceId": "raw",
                            "external": True,
                            "moduleSettings": {"requiredToken": ""},
                        },
                        {
                            "moduleId": "st_erp",
                            "modulePath": "var_test_ns.foundations.static_erp",
                            "dataSourceId": "raw",
                            "external": True,
                            "moduleSettings": {"requiredToken": ""},
                        },
                    ],
                    "product": [
                        {
                            "moduleId": "nv_prod",
                            "modulePath": "var_test_ns.products.non_var_prod",
                            "dataTargetId": "tgt",
                            "moduleSettings": {"requiredToken": ""},
                        },
                        {
                            "moduleId": "sap_cons",
                            "modulePath": "var_test_ns.products.sap_cons",
                            "dataTargetId": "tgt",
                            "moduleSettings": {"requiredToken": ""},
                        },
                    ],
                },
            }
        }
    )
    ws = WorkspaceResolver.resolve(cfg_invalid_settings, config_dir=tmp_path, plugins=overrides)
    fnds = {f.module_id: f for f in ws.foundations}
    prods = {p.module_id: p for p in ws.products}
    assert fnds["nv_fnd"].has_variant_error is False
    assert prods["nv_prod"].has_variant_error is False
    assert prods["sap_cons"].has_variant_error is False
    assert fnds["st_erp"].has_variant_error is True

    # Because sap_cons is a consumer (not a producer), missing upstream 'sap' variant is NOT masked!
    val_errs = ConfigValidator.validate(ws)
    assert any("requires an active 'sap' variant" in e for e in val_errs)

    # 4 & 5: Overriding get_module_variant without variant_domain fails builder validation;
    #        returning mismatched domain records a structured resolution error.
    cfg_bad_plugins = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [{"name": "var_test_ns", "path": str(ns_dir)}],
                "datasets": [{"id": "raw", "projectId": "p", "datasetId": "raw"}],
                "modules": {
                    "foundation": [
                        {
                            "moduleId": "bad_no_dom",
                            "modulePath": "var_test_ns.foundations.missing_dom",
                            "dataSourceId": "raw",
                            "external": True,
                        },
                        {
                            "moduleId": "bad_mismatch",
                            "modulePath": "var_test_ns.foundations.mismatch_dom",
                            "dataSourceId": "raw",
                            "external": True,
                        },
                    ],
                    "product": [],
                },
            }
        }
    )
    ws_bad = WorkspaceResolver.resolve(cfg_bad_plugins, config_dir=tmp_path, plugins=overrides)
    assert any(
        "overrides 'get_module_variant()' without declaring a non-empty 'variant_domain'" in e
        for e in ws_bad.resolution_errors
    )
    assert any(
        "declares variant_domain='erp' but get_module_variant() returned domain 'other'" in e
        for e in ws_bad.resolution_errors
    )
    assert ws_bad.foundations[0].module_id == "bad_mismatch"
    assert ws_bad.foundations[0].has_variant_error is True


def test_pr584_domain_scoped_variant_error_propagation_multi_domain_dags(
    tmp_path: pathlib.Path,
) -> None:
    """Domain-scoped variant_error_domains avoids cross-domain masking and cross-domain drops."""
    from typing import Any, ClassVar

    import pydantic

    from common.builders.context import BuildContext
    from common.schemas.protocols import ModuleVariant
    from common.sdk import (
        CortexBaseModel,
        FlatProductBuilder,
        FoundationBuilder,
        ResolvedFoundationModule,
        VersionedProductBuilder,
    )
    from common.services.builder_resolver import BuilderResolver, PluginOverrides
    from common.services.config_validator import ConfigValidator
    from common.services.module_catalog import ModuleCatalog
    from common.services.namespace_import import LocalNamespaceFinder

    class VariantSettings(CortexBaseModel):
        ver: str = pydantic.Field(min_length=1)

    class CrmFoundationBuilder(FoundationBuilder):
        plugin_id: ClassVar[str | None] = "crm_fnd_builder"
        variant_domain: ClassVar[str | None] = "crm"
        module_settings_schema_cls = VariantSettings

        @classmethod
        def get_module_variant(cls, module_settings: Any) -> ModuleVariant | None:
            if isinstance(module_settings, VariantSettings):
                return ModuleVariant(domain="crm", value=module_settings.ver)
            return None

        def build(self, node: ResolvedFoundationModule, ctx: BuildContext) -> None:
            del node, ctx

    class SapLikeFoundationBuilder(FoundationBuilder):
        plugin_id: ClassVar[str | None] = "sap_like_fnd_builder"
        variant_domain: ClassVar[str | None] = "sap"
        module_settings_schema_cls = VariantSettings

        @classmethod
        def get_module_variant(cls, module_settings: Any) -> ModuleVariant | None:
            if isinstance(module_settings, VariantSettings):
                return ModuleVariant(domain="sap", value=module_settings.ver)
            return None

        def build(self, node: ResolvedFoundationModule, ctx: BuildContext) -> None:
            del node, ctx

    class FlatMidBuilder(FlatProductBuilder):
        plugin_id: ClassVar[str | None] = "flat_mid_builder"

    class CrmConsumerBuilder(VersionedProductBuilder):
        plugin_id: ClassVar[str | None] = "crm_consumer_builder"
        variant_domain: ClassVar[str | None] = "crm"

    class SapConsumerBuilder(VersionedProductBuilder):
        plugin_id: ClassVar[str | None] = "sap_consumer_builder"
        variant_domain: ClassVar[str | None] = "sap"

    ns_dir = tmp_path / "md_ns"
    blueprints: list[tuple[str, dict[str, Any], dict[str, Any] | None]] = [
        ("foundations/crm", {"category": "foundation", "builder": "crm_fnd_builder"}, None),
        ("foundations/sap", {"category": "foundation", "builder": "sap_like_fnd_builder"}, None),
        (
            "products/flat_mid",
            {
                "category": "consumption_product",
                "builder": "flat_mid_builder",
                "dependencies": {"up": {"modulePath": "md_ns.foundations.crm"}},
            },
            {"t1": {"enabled": True}},
        ),
        (
            "products/sap_unversioned_edge",
            {
                "category": "consumption_product",
                "builder": "sap_consumer_builder",
                "dependencies": {
                    "mid": {"modulePath": "md_ns.products.flat_mid", "tables": ["t1"]}
                },
            },
            {"s4": {"t1": {"enabled": True}}, "ecc": {"t1": {"enabled": True}}},
        ),
        (
            "products/sap_versioned_edge",
            {
                "category": "consumption_product",
                "builder": "sap_consumer_builder",
                "dependencies": {
                    "mid": {
                        "modulePath": "md_ns.products.flat_mid",
                        "supportedVersions": ["ecc", "s4"],
                        "tables": ["t1"],
                    }
                },
            },
            {"s4": {"t1": {"enabled": True}}, "ecc": {"t1": {"enabled": True}}},
        ),
        (
            "products/crm_mid",
            {
                "category": "consumption_product",
                "builder": "crm_consumer_builder",
                "dependencies": {
                    "crmUp": {"modulePath": "md_ns.foundations.crm"},
                    "sapUp": {"modulePath": "md_ns.foundations.sap"},
                },
            },
            {"v1": {"t1": {"enabled": True}}},
        ),
        (
            "products/sap_after_crm",
            {
                "category": "consumption_product",
                "builder": "sap_consumer_builder",
                "dependencies": {
                    "crmMid": {"modulePath": "md_ns.products.crm_mid", "tables": ["t1"]}
                },
            },
            {"s4": {"t1": {"enabled": True}}},
        ),
        (
            "products/sap_parallel",
            {
                "category": "consumption_product",
                "builder": "sap_consumer_builder",
                "dependencies": {
                    "sapA": {"modulePath": "md_ns.foundations.sap"},
                    "sapB": {"modulePath": "md_ns.foundations.sap"},
                },
            },
            {"s4": {"t1": {"enabled": True}}},
        ),
    ]
    for rel, manifest_payload, ts_payload in blueprints:
        mod_dir = ns_dir / rel
        mod_dir.mkdir(parents=True)
        _write_yaml(mod_dir / "manifest.yaml", manifest_payload)
        if ts_payload is not None:
            (mod_dir / "definitions").mkdir()
            (mod_dir / "definitions" / "t1.js").write_text("// ok\n", encoding="utf-8")
            _write_yaml(mod_dir / "table_settings.default.yaml", ts_payload)

    overrides = PluginOverrides(
        builders={
            "crm_fnd_builder": CrmFoundationBuilder,
            "sap_like_fnd_builder": SapLikeFoundationBuilder,
            "flat_mid_builder": FlatMidBuilder,
            "crm_consumer_builder": CrmConsumerBuilder,
            "sap_consumer_builder": SapConsumerBuilder,
        }
    )
    cat = ModuleCatalog.from_workspace_namespaces([("md_ns", ns_dir)], config_dir=tmp_path)
    br = BuilderResolver(module_catalog=cat, plugin_overrides=overrides)

    # 1. False-positive repro: crm1 (broken 'crm') -> mid1 (flat) -> sap1 / sap1_ver (unbound 'sap')
    #    MUST still report missing 'sap' variant on sap1 and sap1_ver!
    cfg_fp = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [{"name": "md_ns", "path": str(ns_dir)}],
                "datasets": [
                    {"id": "raw", "projectId": "p", "datasetId": "raw"},
                    {"id": "tgt", "projectId": "p", "datasetId": "tgt"},
                ],
                "modules": {
                    "foundation": [
                        {
                            "moduleId": "crm1",
                            "modulePath": "md_ns.foundations.crm",
                            "dataSourceId": "raw",
                            "external": True,
                            "moduleSettings": {"ver": ""},
                        }
                    ],
                    "product": [
                        {
                            "moduleId": "mid1",
                            "modulePath": "md_ns.products.flat_mid",
                            "dataTargetId": "tgt",
                            "dependencyBindings": {"up": "crm1"},
                        },
                        {
                            "moduleId": "sap1",
                            "modulePath": "md_ns.products.sap_unversioned_edge",
                            "dataTargetId": "tgt",
                            "dependencyBindings": {"mid": "mid1"},
                        },
                        {
                            "moduleId": "sap1_ver",
                            "modulePath": "md_ns.products.sap_versioned_edge",
                            "dataTargetId": "tgt",
                            "dependencyBindings": {"mid": "mid1"},
                        },
                    ],
                },
            }
        }
    )
    ws_fp = WorkspaceResolver.resolve(
        cfg_fp, config_dir=tmp_path, module_catalog=cat, builder_resolver=br
    )
    fp_fnds = {f.module_id: f for f in ws_fp.foundations}
    fp_prods = {p.module_id: p for p in ws_fp.products}
    assert fp_fnds["crm1"].has_variant_error is True
    assert fp_fnds["crm1"].variant_error_domains == frozenset({"crm"})
    assert fp_prods["mid1"].has_variant_error is False
    assert fp_prods["mid1"].variant_error_domains == frozenset({"crm"})
    assert fp_prods["mid1"].has_unresolved_variant("crm") is True
    assert fp_prods["mid1"].has_unresolved_variant("sap") is False
    assert fp_prods["mid1"].has_unresolved_variant(None) is True
    assert fp_prods["sap1"].has_variant_error is False
    assert fp_prods["sap1"].variant_error_domains == frozenset({"crm"})
    assert fp_prods["sap1"].has_unresolved_variant("sap") is False
    assert fp_prods["sap1_ver"].has_variant_error is False
    assert fp_prods["sap1_ver"].variant_error_domains == frozenset({"crm"})

    errs_fp = ConfigValidator.validate(ws_fp)
    assert any("crm1" in e and "moduleSettings" in e for e in errs_fp)
    assert any("module 'sap1' requires an active 'sap' variant" in e for e in errs_fp)
    assert any(
        "module 'sap1_ver' depends on module 'mid1'" in e and "active 'sap' variant" in e
        for e in errs_fp
    )

    # 2. False-negative repro: sap1 (broken 'sap') -> crm_mid1 (domain='crm') -> sap_cons1 ('sap')
    #    AND sap1 (broken 'sap') -> flat_mid1 -> sap_edge_cons1 ('sap')
    #    MUST suppress cascading 'sap' variant errors on sap_cons1 and sap_edge_cons1,
    #    while parallel valid sap_ok ('s4') clears 'sap' from sap_parallel_cons!
    cfg_fn = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [{"name": "md_ns", "path": str(ns_dir)}],
                "datasets": [
                    {"id": "raw", "projectId": "p", "datasetId": "raw"},
                    {"id": "tgt", "projectId": "p", "datasetId": "tgt"},
                ],
                "modules": {
                    "foundation": [
                        {
                            "moduleId": "sap1",
                            "modulePath": "md_ns.foundations.sap",
                            "dataSourceId": "raw",
                            "external": True,
                            "moduleSettings": {"ver": ""},
                        },
                        {
                            "moduleId": "crm_ok",
                            "modulePath": "md_ns.foundations.crm",
                            "dataSourceId": "raw",
                            "external": True,
                            "moduleSettings": {"ver": "v1"},
                        },
                        {
                            "moduleId": "sap_ok",
                            "modulePath": "md_ns.foundations.sap",
                            "dataSourceId": "raw",
                            "external": True,
                            "moduleSettings": {"ver": "s4"},
                        },
                    ],
                    "product": [
                        {
                            "moduleId": "crm_mid1",
                            "modulePath": "md_ns.products.crm_mid",
                            "dataTargetId": "tgt",
                            "dependencyBindings": {"crmUp": "crm_ok", "sapUp": "sap1"},
                        },
                        {
                            "moduleId": "sap_cons1",
                            "modulePath": "md_ns.products.sap_after_crm",
                            "dataTargetId": "tgt",
                            "dependencyBindings": {"crmMid": "crm_mid1"},
                        },
                        {
                            "moduleId": "flat_mid1",
                            "modulePath": "md_ns.products.flat_mid",
                            "dataTargetId": "tgt",
                            "dependencyBindings": {"up": "sap1"},
                        },
                        {
                            "moduleId": "sap_edge_cons1",
                            "modulePath": "md_ns.products.sap_versioned_edge",
                            "dataTargetId": "tgt",
                            "dependencyBindings": {"mid": "flat_mid1"},
                        },
                        {
                            "moduleId": "sap_parallel_cons",
                            "modulePath": "md_ns.products.sap_parallel",
                            "dataTargetId": "tgt",
                            "dependencyBindings": {"sapA": "sap1", "sapB": "sap_ok"},
                        },
                    ],
                },
            }
        }
    )
    ws_fn = WorkspaceResolver.resolve(
        cfg_fn, config_dir=tmp_path, module_catalog=cat, builder_resolver=br
    )
    fn_fnds = {f.module_id: f for f in ws_fn.foundations}
    fn_prods = {p.module_id: p for p in ws_fn.products}
    assert fn_fnds["sap1"].variant_error_domains == frozenset({"sap"})
    assert fn_prods["crm_mid1"].active_variant == "v1"
    assert fn_prods["crm_mid1"].has_variant_error is False
    assert fn_prods["crm_mid1"].variant_error_domains == frozenset({"sap"})
    assert fn_prods["crm_mid1"].has_unresolved_variant("crm") is False
    assert fn_prods["crm_mid1"].has_unresolved_variant("sap") is True
    assert fn_prods["sap_cons1"].has_variant_error is True
    assert fn_prods["sap_cons1"].variant_error_domains == frozenset({"sap"})
    assert fn_prods["sap_cons1"].has_unresolved_variant("sap") is True
    assert fn_prods["flat_mid1"].has_variant_error is False
    assert fn_prods["flat_mid1"].variant_error_domains == frozenset({"sap"})
    assert fn_prods["flat_mid1"].has_unresolved_variant("sap") is True
    assert fn_prods["sap_parallel_cons"].active_variant == "s4"
    assert fn_prods["sap_parallel_cons"].has_variant_error is False
    assert fn_prods["sap_parallel_cons"].variant_error_domains == frozenset()
    assert fn_prods["sap_parallel_cons"].has_unresolved_variant("sap") is False

    errs_fn = ConfigValidator.validate(ws_fn)
    assert len(errs_fn) == 1
    assert "sap1" in errs_fn[0]
    assert not any("sap_cons1" in e or "sap_edge_cons1" in e for e in errs_fn)
    LocalNamespaceFinder.reconcile(())


def test_pr584_builder_variant_domain_and_untrusted_get_module_variant_validation(
    tmp_path: pathlib.Path,
) -> None:
    """Domain types enforce their own invariants; untrusted get_module_variant() fails safely."""
    from collections.abc import Callable
    from typing import Any, ClassVar

    import pydantic
    import pytest

    from common.builders.context import BuildContext
    from common.errors import CortexConfigError
    from common.schemas.enums import ModuleCategory
    from common.schemas.manifest_schema import ManifestConfig
    from common.schemas.protocols import ModuleVariant
    from common.sdk import (
        CortexBaseModel,
        FoundationBuilder,
        ResolvedFoundationModule,
        VersionedProductBuilder,
    )
    from common.services.builder_resolver import (
        BuilderResolver,
        PluginOverrides,
        _validate_module_builder_class,
    )
    from common.services.module_catalog import ModuleCatalog
    from common.services.namespace_import import LocalNamespaceFinder

    # 1. ModuleVariant.__post_init__ enforces non-empty, unpadded string invariants directly.
    assert ModuleVariant("erp", "v1") == ModuleVariant(domain="erp", value="v1")
    for bad_str in ("", "   ", " erp ", None, 123):
        with pytest.raises(ValueError, match="ModuleVariant.domain"):
            ModuleVariant(bad_str, "v1")  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="ModuleVariant.value"):
            ModuleVariant("erp", bad_str)  # type: ignore[arg-type]

    # 2. ModuleBuilder.__init_subclass__ rejects invalid variant_domain at class creation time,
    #    and BuilderResolver wraps post-creation mutation / local builder.py TypeError cleanly.
    for bad_dom in ("", "   ", " erp ", 123):
        with pytest.raises(TypeError, match="variant_domain must be None or a non-empty"):

            class _BadConsumerBuilder(VersionedProductBuilder):
                variant_domain: ClassVar[str | None] = bad_dom  # type: ignore[assignment]

        with pytest.raises(TypeError, match="variant_domain must be None or a non-empty"):

            class _BadProducerBuilder(FoundationBuilder):
                variant_domain: ClassVar[str | None] = bad_dom  # type: ignore[assignment]

                @classmethod
                def get_module_variant(cls, module_settings: Any) -> ModuleVariant | None:
                    del module_settings
                    return ModuleVariant("erp", "v1")

                def build(self, node: ResolvedFoundationModule, ctx: BuildContext) -> None:
                    del node, ctx

        class MutatedConsumerBuilder(VersionedProductBuilder):
            plugin_id: ClassVar[str | None] = "mut_cons"

        MutatedConsumerBuilder.variant_domain = bad_dom  # type: ignore[assignment]
        with pytest.raises(CortexConfigError, match="variant_domain"):
            _validate_module_builder_class(
                MutatedConsumerBuilder,
                category=ModuleCategory.FOUNDATIONAL_PRODUCT,
                source_desc="mutated consumer",
            )
        resolver = BuilderResolver(
            plugin_overrides=PluginOverrides(builders={"mut_cons": MutatedConsumerBuilder})
        )
        with pytest.raises(CortexConfigError, match="variant_domain"):
            resolver.resolve_module_builder(
                ManifestConfig(
                    category=ModuleCategory.FOUNDATIONAL_PRODUCT,
                    builder="mut_cons",
                ),
                module_path="pkg.p",
            )

    # Dynamic builder.py defining invalid variant_domain wraps class TypeError as CortexConfigError
    bad_dyn_ns = tmp_path / "bad_dyn_ns"
    bad_dyn_mod = bad_dyn_ns / "foundations" / "bad_dyn"
    bad_dyn_mod.mkdir(parents=True)
    _write_yaml(bad_dyn_mod / "manifest.yaml", {"category": "foundation"})
    (bad_dyn_mod / "builder.py").write_text(
        "from common.sdk import FoundationBuilder\n"
        "class BadDynBuilder(FoundationBuilder):\n"
        "    variant_domain = ' erp '\n"
        "    def build(self, node, ctx):\n"
        "        pass\n",
        encoding="utf-8",
    )
    try:
        dyn_cat = ModuleCatalog.from_workspace_namespaces([("bad_dyn_ns", bad_dyn_ns)])
        dyn_bp = dyn_cat.get_blueprint("bad_dyn_ns.foundations.bad_dyn")
        assert dyn_bp is not None
        with pytest.raises(CortexConfigError, match="Invalid builder class definition"):
            BuilderResolver(module_catalog=dyn_cat).resolve_module_builder(
                dyn_bp.manifest, blueprint=dyn_bp
            )
    finally:
        LocalNamespaceFinder.reconcile(())

    # 3. Malformed get_module_variant() return values ("v1", ModuleVariant("erp", ""),
    #    ModuleVariant("erp", " v1 "), ModuleVariant("erp", None)) are captured in
    #    resolution_errors without crashing WorkspaceResolver.resolve() in both valid & invalid
    #    moduleSettings branches.
    class StrictSettings(CortexBaseModel):
        token: str = pydantic.Field(min_length=1)

    malformed_factories: dict[str, Callable[[], Any]] = {
        "str_ret": lambda: "v1",
        "empty_val": lambda: ModuleVariant("erp", ""),
        "padded_val": lambda: ModuleVariant("erp", " v1 "),
        "none_val": lambda: ModuleVariant("erp", None),  # type: ignore[arg-type]
    }
    builders_map: dict[str, type[Any]] = {}
    ns_dir = tmp_path / "untrusted_ns"

    for key, factory in malformed_factories.items():

        def _make_builder(b_id: str, fn: Callable[[], Any]) -> type[FoundationBuilder]:
            class _UntrustedBuilder(FoundationBuilder):
                plugin_id: ClassVar[str | None] = b_id
                variant_domain: ClassVar[str | None] = "erp"
                module_settings_schema_cls = StrictSettings

                @classmethod
                def get_module_variant(cls, module_settings: Any) -> ModuleVariant | None:
                    del module_settings
                    return fn()  # type: ignore[no-any-return]

                def build(self, node: ResolvedFoundationModule, ctx: BuildContext) -> None:
                    del node, ctx

            return _UntrustedBuilder

        b_id = f"untrusted_{key}"
        builders_map[b_id] = _make_builder(b_id, factory)
        mod_dir = ns_dir / "foundations" / key
        mod_dir.mkdir(parents=True)
        _write_yaml(mod_dir / "manifest.yaml", {"category": "foundation", "builder": b_id})

    overrides = PluginOverrides(builders=builders_map)

    # 3a. Valid moduleSettings -> records diagnostic per module in resolution_errors
    cfg_valid_settings = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [{"name": "untrusted_ns", "path": str(ns_dir)}],
                "datasets": [{"id": "raw", "projectId": "p", "datasetId": "raw"}],
                "modules": {
                    "foundation": [
                        {
                            "moduleId": f"m_{key}",
                            "modulePath": f"untrusted_ns.foundations.{key}",
                            "dataSourceId": "raw",
                            "external": True,
                            "moduleSettings": {"token": "ok"},
                        }
                        for key in malformed_factories
                    ],
                    "product": [],
                },
            }
        }
    )
    ws_valid = WorkspaceResolver.resolve(cfg_valid_settings, config_dir=tmp_path, plugins=overrides)
    assert len(ws_valid.resolution_errors) == len(malformed_factories)
    assert any("returned invalid variant 'v1'" in e for e in ws_valid.resolution_errors)
    assert any(
        "ModuleVariant.value must be a non-empty, unpadded string; got ''" in e
        for e in ws_valid.resolution_errors
    )
    assert any(
        "ModuleVariant.value must be a non-empty, unpadded string; got ' v1 '" in e
        for e in ws_valid.resolution_errors
    )
    assert any(
        "ModuleVariant.value must be a non-empty, unpadded string; got None" in e
        for e in ws_valid.resolution_errors
    )
    for f_mod in ws_valid.foundations:
        assert f_mod.has_variant_error is True
        assert f_mod.variant_error_domains == frozenset({"erp"})
        assert f_mod.has_unresolved_variant("erp") is True
        assert f_mod.domain_variants == {}

    # 3b. Invalid moduleSettings -> does not crash with AttributeError; sets has_variant_error=True
    cfg_invalid_settings = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [{"name": "untrusted_ns", "path": str(ns_dir)}],
                "datasets": [{"id": "raw", "projectId": "p", "datasetId": "raw"}],
                "modules": {
                    "foundation": [
                        {
                            "moduleId": f"m_{key}",
                            "modulePath": f"untrusted_ns.foundations.{key}",
                            "dataSourceId": "raw",
                            "external": True,
                            "moduleSettings": {"token": ""},
                        }
                        for key in malformed_factories
                    ],
                    "product": [],
                },
            }
        }
    )
    ws_invalid = WorkspaceResolver.resolve(
        cfg_invalid_settings, config_dir=tmp_path, plugins=overrides
    )
    assert len(ws_invalid.resolution_errors) == len(malformed_factories)
    for f_mod in ws_invalid.foundations:
        assert f_mod.has_variant_error is True
        assert f_mod.variant_error_domains == frozenset({"erp"})
        assert f_mod.has_unresolved_variant("erp") is True
        assert f_mod.domain_variants == {}


def test_pr584_high3_prebuilt_module_catalog_and_shared_legacy_blueprint_warn_once(
    tmp_path: pathlib.Path,
) -> None:
    """Pre-built ModuleCatalog and shared legacy blueprints emit each DeprecationWarning once."""
    import types
    import warnings

    import pytest

    from common.services.builder_resolver import BuilderResolver
    from common.services.config_loader import ConfigLoader
    from common.services.module_catalog import ModuleCatalog
    from common.services.namespace_import import LocalNamespaceFinder

    moved_cfg_dir = tmp_path / "moved_cfg"
    moved_cfg_dir.mkdir(parents=True)
    custom_ns_dir = tmp_path / "custom_high3_ns"
    leg_prod_dir = custom_ns_dir / "products" / "shared_legacy"
    leg_prod_dir.mkdir(parents=True)
    (leg_prod_dir / "manifest.yaml").write_text(
        "type: legacy_shared_type\n"
        "category: consumption_product\n"
        "builder: generic_composite_product\n"
        "dependencies:\n"
        "  sfdcUp:\n"
        "    modulePath: cortex.sfdc.foundations.sfdc\n"
        "    tables: [account]\n"
        "  sapOptional:\n"
        "    modulePath: cortex.sap.foundations.sap\n"
        "    supportedVersions: [ecc]\n"
        "    tables: [kna1]\n",
        encoding="utf-8",
    )
    (leg_prod_dir / "table_settings.yaml").write_text(
        "tables:\n  - name: out_tbl\n    enabled: true\n",
        encoding="utf-8",
    )

    raw_namespaces = [
        {"name": "cortex", "path": "../src/data_modules/cortex"},
        {"name": "cortex_samples", "path": "../src/data_modules/cortex_samples"},
        {"name": "custom_high3_ns", "path": str(custom_ns_dir)},
    ]
    raw_cfg = {
        "data": {
            "bigQueryLocation": "US",
            "namespaces": raw_namespaces,
            "datasets": [
                {"id": "raw", "projectId": "p", "datasetId": "raw"},
                {"id": "cdc", "projectId": "p", "datasetId": "cdc"},
                {"id": "tgt_prod", "projectId": "p", "datasetId": "tgt_prod"},
                {"id": "tgt_sandbox", "projectId": "p", "datasetId": "tgt_sandbox"},
            ],
            "modules": {
                "foundation": [
                    {
                        "moduleId": "sfdc_fnd",
                        "modulePath": "cortex.sfdc.foundations.sfdc",
                        "dataSourceId": "raw",
                        "dataTargetId": "cdc",
                    }
                ],
                "product": [
                    {
                        "moduleId": "p_prod",
                        "modulePath": "custom_high3_ns.products.shared_legacy",
                        "dataTargetId": "tgt_prod",
                        "dependencyBindings": {"sfdcUp": "sfdc_fnd"},
                    },
                    {
                        "moduleId": "p_sandbox",
                        "modulePath": "custom_high3_ns.products.shared_legacy",
                        "dataTargetId": "tgt_sandbox",
                        "dependencyBindings": {"sfdcUp": "sfdc_fnd"},
                    },
                ],
            },
        }
    }

    try:
        expected_caller = pathlib.Path(__file__).resolve()

        # 1. Pre-building ModuleCatalog emits:
        #    - 2 legacy namespace warnings (1 for cortex, 1 for cortex_samples)
        #    - 1 legacy manifest `type` warning when indexing shared_legacy/manifest.yaml
        with warnings.catch_warnings(record=True) as rec_cat:
            warnings.simplefilter("always", DeprecationWarning)
            prebuilt_cat = ModuleCatalog.from_workspace_namespaces(
                raw_namespaces,
                config_dir=moved_cfg_dir,
            )
        assert prebuilt_cat.namespace_resolution is not None
        ns_cat_warns = [w for w in rec_cat if "auto-discovered in Cortex 7.1" in str(w.message)]
        type_cat_warns = [w for w in rec_cat if "'type'" in str(w.message)]
        assert len(ns_cat_warns) == 2
        for w in ns_cat_warns:
            assert pathlib.Path(w.filename).resolve() == expected_caller
        assert len(type_cat_warns) == 1

        # 2. Passing prebuilt_cat into ConfigLoader.load_and_resolve_dict emits:
        #    - 0 duplicate legacy namespace warnings!
        #    - 1 legacy builder alias warning across BOTH p_prod and p_sandbox (not 2)!
        with warnings.catch_warnings(record=True) as rec_loader:
            warnings.simplefilter("always", DeprecationWarning)
            ws, errs = ConfigLoader.load_and_resolve_dict(
                raw_cfg,
                config_dir=moved_cfg_dir,
                module_catalog=prebuilt_cat,
            )
        assert errs == []
        assert ws is not None
        assert [w for w in rec_loader if "auto-discovered in Cortex 7.1" in str(w.message)] == []
        builder_warns = [
            w
            for w in rec_loader
            if "Builder alias 'generic_composite_product' is deprecated" in str(w.message)
        ]
        assert len(builder_warns) == 1
        assert pathlib.Path(builder_warns[0].filename).resolve() == expected_caller

        # 3. Passing prebuilt_cat into WorkspaceResolver.resolve directly also emits 0 duplicate
        #    namespace warnings and 1 builder alias warning attributed outside src/common/!
        parsed_cfg = GlobalConfig.model_validate(raw_cfg)
        fresh_br = BuilderResolver(module_catalog=prebuilt_cat)
        assert not hasattr(fresh_br, "_last_legacy_warning")
        with warnings.catch_warnings(record=True) as rec_ws:
            warnings.simplefilter("always", DeprecationWarning)
            ws_direct = WorkspaceResolver.resolve(
                parsed_cfg,
                config_dir=moved_cfg_dir,
                module_catalog=prebuilt_cat,
                builder_resolver=fresh_br,
            )
        assert ws_direct.resolution_errors == ()
        assert not hasattr(fresh_br, "_last_legacy_warning")
        assert [w for w in rec_ws if "auto-discovered in Cortex 7.1" in str(w.message)] == []
        ws_builder_warns = [
            w
            for w in rec_ws
            if "Builder alias 'generic_composite_product' is deprecated" in str(w.message)
        ]
        assert len(ws_builder_warns) == 1
        assert pathlib.Path(ws_builder_warns[0].filename).resolve() == expected_caller

        # 4. Multi-depth caller attribution across WorkspaceResolver.resolve_with_context,
        #    ConfigLoader.load_and_resolve, ConfigLoader.load_and_validate, and
        #    ConfigLoader.load_and_validate_dict (invoked directly with no wrapper frame so both
        #    undershoot into src/common/ and overshoot into pytest are caught!)
        import yaml

        cfg_file = moved_cfg_dir / "config.yaml"
        cfg_file.write_text(yaml.safe_dump(raw_cfg), encoding="utf-8")

        with warnings.catch_warnings(record=True) as rec_rwc:
            warnings.simplefilter("always", DeprecationWarning)
            WorkspaceResolver.resolve_with_context(parsed_cfg, config_dir=moved_cfg_dir)

        with warnings.catch_warnings(record=True) as rec_lar:
            warnings.simplefilter("always", DeprecationWarning)
            ConfigLoader.load_and_resolve(cfg_file)

        with warnings.catch_warnings(record=True) as rec_lav:
            warnings.simplefilter("always", DeprecationWarning)
            ConfigLoader.load_and_validate(cfg_file)

        with warnings.catch_warnings(record=True) as rec_lavd:
            warnings.simplefilter("always", DeprecationWarning)
            ConfigLoader.load_and_validate_dict(raw_cfg, config_dir=moved_cfg_dir)

        for label, rec_entry in (
            ("resolve_with_context", rec_rwc),
            ("load_and_resolve", rec_lar),
            ("load_and_validate", rec_lav),
            ("load_and_validate_dict", rec_lavd),
        ):
            ns_entry_warns = [
                w for w in rec_entry if "auto-discovered in Cortex 7.1" in str(w.message)
            ]
            bld_entry_warns = [
                w
                for w in rec_entry
                if "Builder alias 'generic_composite_product' is deprecated" in str(w.message)
            ]
            assert len(ns_entry_warns) == 2, label
            assert len(bld_entry_warns) == 1, label
            for w in (*ns_entry_warns, *bld_entry_warns):
                assert "/src/common/" not in w.filename.replace("\\", "/"), (label, w.filename)
                assert pathlib.Path(w.filename).resolve() == expected_caller, (label, w.filename)

        # 4. ResolvedModule.dependency_domains is populated and immutable (MappingProxyType)
        prods = {p.module_id: p for p in ws_direct.products}
        assert isinstance(prods["p_prod"].dependency_domains, types.MappingProxyType)
        assert dict(prods["p_prod"].dependency_domains) == {
            "cortex.sfdc.foundations.sfdc": None,
            "cortex.sap.foundations.sap": "sap",
        }
        with pytest.raises(TypeError):
            prods["p_prod"].dependency_domains["injected"] = "sap"  # type: ignore[index]

        # 5. Missing explicit non-legacy namespace in config_dict is STILL caught even when a
        #    pre-built ModuleCatalog is supplied!
        bad_raw_cfg = {
            "data": {
                **raw_cfg["data"],
                "namespaces": [
                    *raw_namespaces,
                    {"name": "missing_explicit", "path": "./does_not_exist"},
                ],
            }
        }
        with warnings.catch_warnings(record=True) as rec_bad:
            warnings.simplefilter("always", DeprecationWarning)
            ws_bad, errs_bad = ConfigLoader.load_and_resolve_dict(
                bad_raw_cfg,
                config_dir=moved_cfg_dir,
                module_catalog=prebuilt_cat,
            )
        assert ws_bad is None
        assert any("Namespace 'missing_explicit' at data -> namespaces[3]" in e for e in errs_bad)
        assert [w for w in rec_bad if "auto-discovered in Cortex 7.1" in str(w.message)] == []
    finally:
        LocalNamespaceFinder.reconcile(())


def test_blueprint_derived_known_variants_union_validation_and_unrestricted_fallback(
    tmp_path: pathlib.Path,
) -> None:
    """Verifies `known_variants` derivation, override section & active_variant checks, and single
    default YAML read per module draft.
    """
    from typing import Any
    from unittest import mock

    from common.builders.versioned_product_builder import VersionedProductBuilder
    from common.errors import CortexBuildError
    from common.schemas.config_schema import GlobalConfig
    from common.services.config_validator import ConfigValidator
    from common.services.module_catalog import ModuleCatalog
    from common.services.namespace_import import LocalNamespaceFinder
    from common.utils.file_utils import load_yaml as real_load_yaml

    ns_dir = tmp_path / "kv_ns"
    # 1. Versioned product with 3 distinct variant sources (`ecc` from default YAML, `s4` from
    #    definitions/s4/, `hana_cloud` from supportedVersions, ignoring `common`/`.`/`_`)
    vp_dir = ns_dir / "products" / "rich_versioned"
    (vp_dir / "definitions" / "common").mkdir(parents=True)
    (vp_dir / "definitions" / "s4").mkdir(parents=True)
    (vp_dir / "definitions" / ".hidden_var").mkdir(parents=True)
    (vp_dir / "definitions" / "_private_var").mkdir(parents=True)
    (vp_dir / "definitions" / "common" / "shared_dim.js").write_text("publish('shared_dim');\n")
    (vp_dir / "definitions" / "s4" / "orders.js").write_text("publish('orders');\n")
    (vp_dir / "manifest.yaml").write_text(
        "category: consumption_product\n"
        "builder: versioned_product\n"
        "dependencies:\n"
        "  erpSrc:\n"
        "    modulePath: ext.erp\n"
        "    supportedVersions: [ecc, s4, hana_cloud]\n"
        "    tables:\n"
        "      common: [vbak]\n"
        "      hana_cloud: [vbap]\n",
        encoding="utf-8",
    )
    default_ts_path = vp_dir / "table_settings.default.yaml"
    default_ts_path.write_text(
        "common:\n  shared_dim:\n    enabled: true\necc:\n  orders:\n    enabled: true\n",
        encoding="utf-8",
    )

    # 2. Minimal synthetic versioned_product with 0 variant hints -> unrestricted `known_variants`
    empty_vp_dir = ns_dir / "products" / "minimal_versioned"
    (empty_vp_dir / "definitions").mkdir(parents=True)
    (empty_vp_dir / "definitions" / "items.js").write_text("publish('items');\n")
    (empty_vp_dir / "manifest.yaml").write_text(
        "category: consumption_product\n"
        "builder: versioned_product\n"
        "dependencies:\n"
        "  erpSrc:\n"
        "    modulePath: ext.erp\n",
        encoding="utf-8",
    )

    try:
        cat = ModuleCatalog.from_workspace_namespaces([("kv_ns", ns_dir)])
        base_cfg_dict: dict[str, Any] = {
            "data": {
                "bigQueryLocation": "US",
                "datasets": [{"id": "tgt", "projectId": "p", "datasetId": "d"}],
                "modules": {
                    "catalogs": [
                        {
                            "id": "erp_cat",
                            "type": "analytics_hub",
                            "connectionSettings": {"projectId": "p", "datasetId": "raw"},
                            "bindsNamespaces": ["ext.erp"],
                            "variants": {"erp": "s4"},
                            "inlineTableSettings": {"tables": ["vbak", "vbap"]},
                        }
                    ],
                    "products": [
                        {
                            "moduleId": "p_rich",
                            "modulePath": "kv_ns.products.rich_versioned",
                            "dataTargetId": "tgt",
                            "dependencyBindings": {"erpSrc": "erp_cat"},
                            "inlineTableSettings": {"s4": {"orders": {"enabled": True}}},
                        },
                        {
                            "moduleId": "p_min",
                            "modulePath": "kv_ns.products.minimal_versioned",
                            "dataTargetId": "tgt",
                            "dependencyBindings": {"erpSrc": "erp_cat"},
                            "inlineTableSettings": {"custom_v99": {"items": {"enabled": True}}},
                        },
                    ],
                },
            }
        }

        load_calls: list[pathlib.Path] = []

        def _spy_load_yaml(path: pathlib.Path) -> Any:
            load_calls.append(pathlib.Path(path).resolve())
            return real_load_yaml(path)

        with mock.patch("common.services.workspace_resolver.load_yaml", side_effect=_spy_load_yaml):
            ws_ok = WorkspaceResolver.resolve(
                GlobalConfig.model_validate(base_cfg_dict), module_catalog=cat
            )
        assert not ws_ok.resolution_errors, ws_ok.resolution_errors
        assert ConfigValidator.validate(ws_ok) == []
        # Default YAML file was read strictly once even with explicit inlineTableSettings!
        assert load_calls.count(default_ts_path.resolve()) == 1

        prods = {p.module_id: p for p in ws_ok.products}
        assert prods["p_rich"].known_variants == frozenset({"ecc", "s4", "hana_cloud"})
        assert prods["p_min"].known_variants == frozenset()

        # Minimal synthetic blueprint stays unrestricted for custom active_variant too
        custom_var_dict = {
            "data": {
                **base_cfg_dict["data"],
                "modules": {
                    "catalogs": [
                        {
                            **base_cfg_dict["data"]["modules"]["catalogs"][0],
                            "variants": {"erp": "custom_v99"},
                        }
                    ],
                    "products": [base_cfg_dict["data"]["modules"]["products"][1]],
                },
            }
        }
        ws_min_custom = WorkspaceResolver.resolve(
            GlobalConfig.model_validate(custom_var_dict), module_catalog=cat
        )
        assert not ws_min_custom.resolution_errors
        assert ConfigValidator.validate(ws_min_custom) == []
        assert (
            VersionedProductBuilder()._require_active_variant(ws_min_custom.products[0])
            == "custom_v99"
        )

        # User override section typo (`eec`) on `p_rich` is rejected cleanly in WorkspaceResolver
        bad_sec_dict = {
            "data": {
                **base_cfg_dict["data"],
                "modules": {
                    "catalogs": base_cfg_dict["data"]["modules"]["catalogs"],
                    "products": [
                        {
                            **base_cfg_dict["data"]["modules"]["products"][0],
                            "inlineTableSettings": {"eec": {"orders": {"enabled": True}}},
                        }
                    ],
                },
            }
        }
        ws_bad_sec = WorkspaceResolver.resolve(
            GlobalConfig.model_validate(bad_sec_dict), module_catalog=cat
        )
        assert ws_bad_sec.products[0].has_table_settings_error is True
        assert any(
            "Invalid table settings format in inlineTableSettings for module 'p_rich': "
            "Unsupported section 'eec' in versioned product table settings; "
            "expected one of: common, ecc, hana_cloud, s4" in e
            for e in ws_bad_sec.resolution_errors
        ), ws_bad_sec.resolution_errors

        # Invalid active_variant (`s4_typo`) on `p_rich` is rejected by ConfigValidator AND builder
        bad_act_dict = {
            "data": {
                **base_cfg_dict["data"],
                "modules": {
                    "catalogs": [
                        {
                            **base_cfg_dict["data"]["modules"]["catalogs"][0],
                            "variants": {"erp": "s4_typo"},
                        }
                    ],
                    "products": [
                        {
                            "moduleId": "p_rich",
                            "modulePath": "kv_ns.products.rich_versioned",
                            "dataTargetId": "tgt",
                            "dependencyBindings": {"erpSrc": "erp_cat"},
                        }
                    ],
                },
            }
        }
        ws_bad_act = WorkspaceResolver.resolve(
            GlobalConfig.model_validate(bad_act_dict), module_catalog=cat
        )
        assert not ws_bad_act.resolution_errors
        val_errs = ConfigValidator.validate(ws_bad_act)
        # Note: dependency `erpSrc` also checks `supportedVersions`, so test a blueprint without
        # `supportedVersions` too so Step 4 `known_variants` fires directly!
        assert val_errs

        # Blueprint with `known_variants` from default YAML only (no `supportedVersions` on dep)
        ts_only_dir = ns_dir / "products" / "ts_only_versioned"
        (ts_only_dir / "definitions").mkdir(parents=True)
        (ts_only_dir / "definitions" / "orders.js").write_text("publish('orders');\n")
        (ts_only_dir / "manifest.yaml").write_text(
            "category: consumption_product\n"
            "builder: versioned_product\n"
            "dependencies:\n"
            "  erpSrc:\n"
            "    modulePath: ext.erp\n",
            encoding="utf-8",
        )
        (ts_only_dir / "table_settings.default.yaml").write_text(
            "ecc:\n  orders:\n    enabled: true\ns4:\n  orders:\n    enabled: true\n",
            encoding="utf-8",
        )
        cat2 = ModuleCatalog.from_workspace_namespaces([("kv_ns", ns_dir)])
        ts_only_bad_act = {
            "data": {
                **bad_act_dict["data"],
                "modules": {
                    "catalogs": bad_act_dict["data"]["modules"]["catalogs"],
                    "products": [
                        {
                            "moduleId": "p_ts_only",
                            "modulePath": "kv_ns.products.ts_only_versioned",
                            "dataTargetId": "tgt",
                            "dependencyBindings": {"erpSrc": "erp_cat"},
                        }
                    ],
                },
            }
        }
        ws_ts_only = WorkspaceResolver.resolve(
            GlobalConfig.model_validate(ts_only_bad_act), module_catalog=cat2
        )
        assert not ws_ts_only.resolution_errors
        expected_msg = (
            "Product module 'p_ts_only' resolved active variant 's4_typo', which is not "
            "supported by blueprint 'kv_ns.products.ts_only_versioned' "
            "(supported variants: [ecc, s4])."
        )
        assert ConfigValidator.validate(ws_ts_only) == [expected_msg]
        with pytest.raises(CortexBuildError, match=r"resolved active variant 's4_typo'") as exc_b:
            VersionedProductBuilder()._require_active_variant(ws_ts_only.products[0])
        assert expected_msg in str(exc_b.value)
    finally:
        LocalNamespaceFinder.reconcile(())


def test_versioned_product_without_variant_domain_infers_single_supported_version_from_catalog(
    tmp_path: pathlib.Path,
) -> None:
    """2.3 regression: `versioned_product` (`variant_domain=None`) bound to a catalog without
    `variants:` whose manifest dependency declares `supportedVersions: [s4]` resolves
    `active_variant == 's4'`.
    """
    from common.services.module_catalog import ModuleCatalog

    ns_dir = tmp_path / "ver_cat_ns"
    mod_dir = ns_dir / "products" / "s4_only_orders"
    (mod_dir / "definitions" / "s4").mkdir(parents=True)
    (mod_dir / "definitions" / "s4" / "orders.js").write_text("publish('orders');\n")
    (mod_dir / "manifest.yaml").write_text(
        "category: consumption_product\n"
        "builder: versioned_product\n"
        "dependencies:\n"
        "  erpSrc:\n"
        "    modulePath: ext.erp\n"
        "    supportedVersions: [s4]\n"
        "    tables:\n"
        "      s4: [vbak]\n",
        encoding="utf-8",
    )
    (mod_dir / "table_settings.default.yaml").write_text(
        "s4:\n  orders:\n    enabled: true\n",
        encoding="utf-8",
    )

    cat = ModuleCatalog.from_workspace_namespaces([("ver_cat_ns", ns_dir)])
    cfg = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "datasets": [{"id": "tgt", "projectId": "p", "datasetId": "d"}],
                "modules": {
                    "catalogs": [
                        {
                            "id": "erp_cat",
                            "type": "analytics_hub",
                            "connectionSettings": {"projectId": "p", "datasetId": "raw"},
                            "bindsNamespaces": ["ext.erp"],
                            "inlineTableSettings": {"tables": ["vbak"]},
                        }
                    ],
                    "products": [
                        {
                            "moduleId": "p_s4_only",
                            "modulePath": "ver_cat_ns.products.s4_only_orders",
                            "dataTargetId": "tgt",
                            "dependencyBindings": {"erpSrc": "erp_cat"},
                        }
                    ],
                },
            }
        }
    )

    ws = WorkspaceResolver.resolve(cfg, module_catalog=cat)
    assert not ws.resolution_errors, ws.resolution_errors
    assert ConfigValidator.validate(ws) == []
    assert ws.products[0].active_variant == "s4"


def test_disabled_modules_with_invalid_table_settings_and_foundation_protocol_guard(
    tmp_path: pathlib.Path,
) -> None:
    """4.1.2 & 4.1.7 regression: (a) disabled (`enabled: false`) modules with missing/corrupt
    `tableSettings`, corrupt `table_settings.default.yaml`, or invalid versioned sections record
    0 `resolution_errors` while setting `has_table_settings_error is True`, and (b) an enabled
    foundation builder whose `table_settings_schema` does not implement
    `FoundationTableSettingsProtocol` is flagged cleanly instead of crashing on
    `.get_table_items()`.
    """
    from typing import Any, ClassVar

    from common.schemas.table_settings_schema import ProductTableItem, ProductTableSettingsBase
    from common.sdk import BuildContext, FoundationBuilder
    from common.services.builder_resolver import BuilderResolver, PluginOverrides
    from common.services.module_catalog import ModuleCatalog

    ns_dir = tmp_path / "disabled_ts_ns"

    # 1. Product with corrupt default YAML
    corrupt_def_dir = ns_dir / "products" / "corrupt_default"
    corrupt_def_dir.mkdir(parents=True)
    (corrupt_def_dir / "manifest.yaml").write_text(
        "category: consumption_product\nbuilder: flat_product\n",
        encoding="utf-8",
    )
    (corrupt_def_dir / "table_settings.default.yaml").write_text(
        "bad: [unterminated\n",
        encoding="utf-8",
    )

    # 2. Versioned product with known variants [ecc, s4]
    ver_dir = ns_dir / "products" / "ver_prod"
    (ver_dir / "definitions" / "s4").mkdir(parents=True)
    (ver_dir / "definitions" / "s4" / "orders.js").write_text("publish('orders');\n")
    (ver_dir / "manifest.yaml").write_text(
        "category: consumption_product\nbuilder: versioned_product\n",
        encoding="utf-8",
    )
    (ver_dir / "table_settings.default.yaml").write_text(
        "ecc:\n  orders:\n    enabled: true\ns4:\n  orders:\n    enabled: true\n",
        encoding="utf-8",
    )

    # 3. Foundation builder with wrong protocol (ProductTableSettingsBase)
    class _WrongFoundationSettings(ProductTableSettingsBase):
        def get_table_map(self, version: str | None = None) -> dict[str, ProductTableItem]:
            del version
            return {}

    with pytest.raises(TypeError, match="does not implement FoundationTableSettingsProtocol"):

        class _RejectedAtSubclassTime(FoundationBuilder):
            table_settings_schema: ClassVar[type[Any] | None] = _WrongFoundationSettings

            def build(self, node: Any, ctx: BuildContext) -> None:
                del node, ctx

    class _WrongFoundationBuilder(FoundationBuilder):
        plugin_id: ClassVar[str | None] = "wrong_fnd_builder"

        def build(self, node: Any, ctx: BuildContext) -> None:
            del node, ctx

    _WrongFoundationBuilder.table_settings_schema = _WrongFoundationSettings

    fnd_dir = ns_dir / "foundations" / "wrong_fnd"
    fnd_dir.mkdir(parents=True)
    (fnd_dir / "manifest.yaml").write_text(
        "category: foundation\nbuilder: wrong_fnd_builder\n",
        encoding="utf-8",
    )

    corrupt_explicit_file = tmp_path / "corrupt_explicit.yaml"
    corrupt_explicit_file.write_text("invalid: [yaml\n", encoding="utf-8")

    cat = ModuleCatalog.from_workspace_namespaces([("disabled_ts_ns", ns_dir)])
    overrides = PluginOverrides(builders={"wrong_fnd_builder": _WrongFoundationBuilder})
    br = BuilderResolver(module_catalog=cat, plugin_overrides=overrides)

    # (a) All broken modules disabled -> 0 resolution_errors, has_table_settings_error is True
    cfg_disabled = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "datasets": [{"id": "tgt", "projectId": "p", "datasetId": "d"}],
                "modules": {
                    "foundations": [
                        {
                            "moduleId": "f_wrong_disabled",
                            "modulePath": "disabled_ts_ns.foundations.wrong_fnd",
                            "dataSourceId": "tgt",
                            "external": True,
                            "enabled": False,
                            "inlineTableSettings": {},
                        }
                    ],
                    "products": [
                        {
                            "moduleId": "p_missing_file",
                            "modulePath": "disabled_ts_ns.products.ver_prod",
                            "dataTargetId": "tgt",
                            "enabled": False,
                            "tableSettings": "nonexistent_ts.yaml",
                        },
                        {
                            "moduleId": "p_corrupt_file",
                            "modulePath": "disabled_ts_ns.products.ver_prod",
                            "dataTargetId": "tgt",
                            "enabled": False,
                            "tableSettings": str(corrupt_explicit_file),
                        },
                        {
                            "moduleId": "p_corrupt_default",
                            "modulePath": "disabled_ts_ns.products.corrupt_default",
                            "dataTargetId": "tgt",
                            "enabled": False,
                        },
                        {
                            "moduleId": "p_bad_section",
                            "modulePath": "disabled_ts_ns.products.ver_prod",
                            "dataTargetId": "tgt",
                            "enabled": False,
                            "inlineTableSettings": {"eec": {"orders": {"enabled": True}}},
                        },
                        {
                            "moduleId": "p_bad_schema",
                            "modulePath": "disabled_ts_ns.products.ver_prod",
                            "dataTargetId": "tgt",
                            "enabled": False,
                            "inlineTableSettings": {"s4": "not-a-dict"},
                        },
                    ],
                },
            }
        }
    )
    ws_disabled = WorkspaceResolver.resolve(
        cfg_disabled,
        config_dir=tmp_path,
        module_catalog=cat,
        builder_resolver=br,
    )
    assert ws_disabled.resolution_errors == ()
    assert ws_disabled.all_foundations[0].has_table_settings_error is True
    assert all(p.has_table_settings_error is True for p in ws_disabled.all_products)

    # (b) Enabled foundation module with non-FoundationTableSettingsProtocol schema reports
    # clean error without crashing on `.get_table_items()`
    cfg_enabled_wrong_fnd = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "datasets": [{"id": "tgt", "projectId": "p", "datasetId": "d"}],
                "modules": {
                    "foundations": [
                        {
                            "moduleId": "f_wrong_enabled",
                            "modulePath": "disabled_ts_ns.foundations.wrong_fnd",
                            "dataSourceId": "tgt",
                            "external": True,
                            "inlineTableSettings": {},
                        }
                    ],
                },
            }
        }
    )
    ws_wrong_fnd = WorkspaceResolver.resolve(
        cfg_enabled_wrong_fnd,
        config_dir=tmp_path,
        module_catalog=cat,
        builder_resolver=br,
    )
    assert ws_wrong_fnd.foundations[0].has_table_settings_error is True
    assert any(
        "does not implement FoundationTableSettingsProtocol" in e
        for e in ws_wrong_fnd.resolution_errors
    ), ws_wrong_fnd.resolution_errors
    assert ConfigValidator.validate(ws_wrong_fnd) == list(ws_wrong_fnd.resolution_errors)


def test_h1_missing_dataset_references_populate_resolution_errors_and_strict_raises(
    tmp_path: pathlib.Path,
) -> None:
    """H1: Missing dataset references populate resolution_errors without duplication in
    ConfigValidator, and strict=True / raise_if_invalid() raise CortexConfigError.
    """
    from common.errors import CortexConfigError

    ns_root = tmp_path / "h1_ns"
    _write_yaml(
        ns_root / "products" / "p1" / "manifest.yaml",
        {"category": "consumption_product", "builder": "flat_product"},
    )
    cfg = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "datasets": [{"id": "known_ds", "projectId": "proj", "datasetId": "ds"}],
                "namespaces": [{"name": "h1_ns", "path": str(ns_root)}],
                "modules": {
                    "foundations": [
                        {
                            "moduleId": "f_missing_ds",
                            "modulePath": "cortex.sfdc.foundations.sfdc",
                            "dataSourceId": "unknown_raw",
                        }
                    ],
                    "products": [
                        {
                            "moduleId": "p_missing_tgt",
                            "modulePath": "h1_ns.products.p1",
                            "dataTargetId": "unknown_tgt",
                        }
                    ],
                },
            }
        }
    )

    ws = WorkspaceResolver.resolve(cfg, config_dir=tmp_path)
    assert ws.is_valid is False
    assert any("unknown_raw" in err for err in ws.resolution_errors), ws.resolution_errors
    assert any("dataTargetId" in err for err in ws.resolution_errors), ws.resolution_errors
    assert any("unknown_tgt" in err for err in ws.resolution_errors), ws.resolution_errors

    val_errors = ConfigValidator.validate(ws)
    assert len(val_errors) == len(set(val_errors)), val_errors

    with pytest.raises(CortexConfigError):
        ws.raise_if_invalid()

    with pytest.raises(CortexConfigError):
        WorkspaceResolver.resolve(cfg, config_dir=tmp_path, strict=True)

    cfg_ok = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "datasets": [{"id": "known_ds", "projectId": "proj", "datasetId": "ds"}],
                "namespaces": [{"name": "h1_ns", "path": str(ns_root)}],
                "modules": {
                    "products": [
                        {
                            "moduleId": "p_ok",
                            "modulePath": "h1_ns.products.p1",
                            "dataTargetId": "known_ds",
                        }
                    ]
                },
            }
        }
    )
    ws_ok = WorkspaceResolver.resolve(cfg_ok, config_dir=tmp_path, strict=True)
    assert ws_ok.is_valid is True
    assert ws_ok.raise_if_invalid() is ws_ok


def test_h2_ambiguous_product_reference_error_raised_and_caught_without_string_sniffing(
    tmp_path: pathlib.Path,
) -> None:
    """H2: ResolvedWorkspace.resolve_product_reference raises AmbiguousProductReferenceError,
    caught directly by ConfigValidator and AgentContextBuilder.
    """
    from common.errors import AmbiguousProductReferenceError
    from common.schemas.agent_settings_schema import AgentDataProductConfig
    from common.services.conversational_analytics.context_builder import AgentContextBuilder

    ns1 = tmp_path / "ns1"
    ns2 = tmp_path / "ns2"
    for ns in (ns1, ns2):
        _write_yaml(
            ns / "products" / "orders" / "manifest.yaml",
            {"category": "consumption_product", "builder": "flat_product"},
        )
        _write_yaml(
            ns / "products" / "orders" / "table_settings.yaml",
            {
                "tables": [
                    {
                        "name": "orders_tbl",
                        "materializationType": "VIEW",
                        "enabled": True,
                    }
                ]
            },
        )

    cfg = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "datasets": [{"id": "tgt", "projectId": "proj", "datasetId": "ds"}],
                "namespaces": [
                    {"name": "ns1", "path": str(ns1)},
                    {"name": "ns2", "path": str(ns2)},
                ],
                "modules": {
                    "products": [
                        {
                            "moduleId": "ns1_orders",
                            "modulePath": "ns1.products.orders",
                            "dataTargetId": "tgt",
                        },
                        {
                            "moduleId": "ns2_orders",
                            "modulePath": "ns2.products.orders",
                            "dataTargetId": "tgt",
                        },
                    ]
                },
            }
        }
    )
    ws = WorkspaceResolver.resolve(cfg, config_dir=tmp_path)
    with pytest.raises(AmbiguousProductReferenceError):
        ws.resolve_product_reference("orders")

    ctx_builder = AgentContextBuilder(ws)
    with pytest.raises(AmbiguousProductReferenceError):
        ctx_builder.rewrite_golden_query_sql(
            "SELECT * FROM `{orders.project_id}.{orders.dataset_id}.orders_tbl`",
            agent_id="ag1",
            data_products=[AgentDataProductConfig(id="orders")],
        )


def test_h3_domainless_versioned_product_does_not_leak_synthetic_default_into_domain_variants(
    tmp_path: pathlib.Path,
) -> None:
    """H3: A domainless VersionedProductBuilder resolving an unambiguous version from catalog
    supportedVersions exposes active_variant without leaking '_default' into domain_variants.
    """
    ns_root = tmp_path / "h3_ns"
    (ns_root / "builders").mkdir(parents=True, exist_ok=True)
    (ns_root / "builders" / "domainless_ver.py").write_text(
        "from common.sdk import VersionedProductBuilder\n"
        "class DomainlessVerBuilder(VersionedProductBuilder):\n"
        "    plugin_id = 'domainless_ver'\n"
        "    variant_domain = None\n",
        encoding="utf-8",
    )
    _write_yaml(
        ns_root / "products" / "ver_p" / "manifest.yaml",
        {
            "category": "consumption_product",
            "builder": "domainless_ver",
            "dependencies": {
                "extDep": {
                    "modulePath": "h3_ns.foundations.ext",
                    "supportedVersions": ["v1"],
                    "tables": {"v1": ["fact_v1"]},
                }
            },
        },
    )
    _write_yaml(
        ns_root / "products" / "ver_p" / "table_settings.yaml",
        {
            "v1": {
                "kpi_v1": {
                    "materializationType": "VIEW",
                    "enabled": True,
                }
            }
        },
    )

    cfg = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "datasets": [{"id": "tgt", "projectId": "proj", "datasetId": "ds"}],
                "namespaces": [{"name": "h3_ns", "path": str(ns_root)}],
                "modules": {
                    "catalogs": [
                        {
                            "id": "ah_cat",
                            "type": "analytics_hub",
                            "bindsNamespaces": ["h3_ns.foundations"],
                            "connectionSettings": {
                                "projectId": "proj",
                                "datasetId": "linked_ds",
                            },
                            "inlineTableSettings": {"tables": ["fact_v1"]},
                        }
                    ],
                    "products": [
                        {
                            "moduleId": "ver_prod",
                            "modulePath": "h3_ns.products.ver_p",
                            "dependencyBindings": {"extDep": "ah_cat"},
                            "dataTargetId": "tgt",
                        }
                    ],
                },
            }
        }
    )
    ws = WorkspaceResolver.resolve(cfg, config_dir=tmp_path)
    assert ws.is_valid, ws.resolution_errors
    prod = ws.products[0]
    assert prod.active_variant == "v1"
    assert "_default" not in prod.domain_variants
    assert dict(prod.domain_variants) == {}


def test_h5_unbroken_cycle_in_build_execution_stages_raises_config_error(
    tmp_path: pathlib.Path,
) -> None:
    """H5: _build_execution_stages raises CortexConfigError rather than silently flattening
    if an unbroken cycle reaches stage topological layering.
    """
    from common.errors import CortexConfigError

    ns_root = tmp_path / "h5_ns"
    _write_yaml(
        ns_root / "products" / "pa" / "manifest.yaml",
        {
            "category": "consumption_product",
            "builder": "flat_product",
            "dependencies": {"upB": {"modulePath": "h5_ns.products.pb", "tables": ["t1"]}},
        },
    )
    _write_yaml(
        ns_root / "products" / "pb" / "manifest.yaml",
        {
            "category": "consumption_product",
            "builder": "flat_product",
            "dependencies": {"upA": {"modulePath": "h5_ns.products.pa", "tables": ["t1"]}},
        },
    )
    ws_cyc = WorkspaceResolver.resolve(
        GlobalConfig.model_validate(
            {
                "data": {
                    "bigQueryLocation": "US",
                    "datasets": [{"id": "tgt", "projectId": "p", "datasetId": "ds"}],
                    "namespaces": [{"name": "h5_ns", "path": str(ns_root)}],
                    "modules": {
                        "products": [
                            {
                                "moduleId": "mod_a",
                                "modulePath": "h5_ns.products.pa",
                                "dependencyBindings": {"upB": "mod_b"},
                                "dataTargetId": "tgt",
                            },
                            {
                                "moduleId": "mod_b",
                                "modulePath": "h5_ns.products.pb",
                                "dependencyBindings": {"upA": "mod_a"},
                                "dataTargetId": "tgt",
                            },
                        ]
                    },
                }
            }
        ),
        config_dir=tmp_path,
    )
    with pytest.raises(CortexConfigError, match="mod_a"):
        WorkspaceResolver._build_execution_stages(
            enabled_catalogs=(),
            enabled_foundations=(),
            enabled_products=ws_cyc.products,
            cycle_back_edges=set(),
        )


def test_deploy_cli_deprecated_assertions_flag_warns_without_exiting_2(
    tmp_path: pathlib.Path,
) -> None:
    """CLI --assertions compatibility: cortex-deploy accepts --assertions with a
    DeprecationWarning rather than argparse SystemExit(2).
    """
    from tools import deploy

    missing_cfg = tmp_path / "nonexistent_config.yaml"
    assertions_file = tmp_path / "assertions.yaml"
    with (
        pytest.warns(
            DeprecationWarning,
            match="CLI flag '--assertions' on cortex-deploy is deprecated",
        ),
        pytest.raises(SystemExit) as exc_info,
    ):
        deploy.main(
            [
                "--config",
                str(missing_cfg),
                "--assertions",
                str(assertions_file),
                "--disable-telemetry",
            ]
        )
    assert exc_info.value.code == 1


def test_shipped_first_party_configs_and_manifests_resolve_with_zero_deprecation_warnings() -> None:
    """The shipped example config resolves with 0 DeprecationWarnings.

    The reference configs under ``tests/internal`` are checked by
    ``tests/internal/unit/validation/test_internal_reference_configs.py``: that directory is
    not part of the staged package, where this test also runs.
    """
    import warnings

    from common.services.config_loader import ConfigLoader

    repo_root = pathlib.Path(__file__).resolve().parents[3]
    config_paths = [
        repo_root / "config" / "config.yaml.example",
    ]

    for cfg_path in config_paths:
        assert cfg_path.exists(), f"Missing reference config: {cfg_path}"
        with warnings.catch_warnings():
            warnings.simplefilter("error", DeprecationWarning)
            ws, errors = ConfigLoader.load_and_resolve(cfg_path)
        assert ws is not None, f"{cfg_path}: workspace was None ({errors})"
        assert errors == [], f"{cfg_path}: unexpected errors: {errors}"


def test_b3_custom_plugin_model_validate_runtime_error_caught_cleanly(
    tmp_path: pathlib.Path,
) -> None:
    """Regression test for B3: custom module_settings_schema_cls and table_settings_schema
    raising RuntimeError inside model_validate are captured into validation errors when
    enabled: true and do not crash ConfigLoader.load_and_resolve_dict when enabled: false.
    """
    from types import MappingProxyType
    from typing import Any

    import pydantic

    from common.sdk import FlatProductBuilder, PluginOverrides, ProductTableSettingsBase
    from common.services.config_loader import ConfigLoader

    class _ExplodingModuleSettings(pydantic.BaseModel):
        @pydantic.model_validator(mode="before")
        @classmethod
        def _explode(cls, data: Any) -> Any:
            del data
            raise RuntimeError("boom in custom module_settings_schema_cls")

    class _ExplodingTableSettings(ProductTableSettingsBase):
        @pydantic.model_validator(mode="before")
        @classmethod
        def _explode(cls, data: Any) -> Any:
            del data
            raise RuntimeError("boom in custom table_settings_schema")

        def get_enabled_tables(
            self,
            version: str | None = None,
            *,
            lowercase: bool = True,
            include_source_aliases: bool = True,
        ) -> set[str]:
            del version, lowercase, include_source_aliases
            return set()

        def get_table_map(self, version: str | None = None) -> dict[str, Any]:
            del version
            return {}

        def iter_enabled_table_items(self, version: str | None = None) -> Any:
            del version
            return iter(())

    class _ExplodingModSettingsBuilder(FlatProductBuilder):
        plugin_id = "exploding_mod_settings_builder"
        module_settings_schema_cls = _ExplodingModuleSettings

    class _ExplodingTableSettingsBuilder(FlatProductBuilder):
        plugin_id = "exploding_ts_builder"
        table_settings_schema = _ExplodingTableSettings

    ns_root = tmp_path / "b3_ns"
    for mod_name, builder_id in (
        ("mod_ms", "exploding_mod_settings_builder"),
        ("mod_ts", "exploding_ts_builder"),
    ):
        mod_dir = ns_root / "products" / mod_name
        mod_dir.mkdir(parents=True)
        (mod_dir / "manifest.yaml").write_text(
            yaml.safe_dump({"category": "consumption_product", "builder": builder_id}),
            encoding="utf-8",
        )

    overrides = PluginOverrides(
        builders=MappingProxyType(
            {
                "exploding_mod_settings_builder": _ExplodingModSettingsBuilder,
                "exploding_ts_builder": _ExplodingTableSettingsBuilder,
            }
        )
    )

    def _make_cfg(enabled: bool, with_mod_settings: bool) -> dict[str, Any]:
        ms_entry: dict[str, Any] = {
            "moduleId": "p_ms",
            "modulePath": "b3_ns.products.mod_ms",
            "dataTargetId": "tgt",
            "enabled": enabled,
        }
        if with_mod_settings:
            ms_entry["moduleSettings"] = {"foo": "bar"}
        ts_entry: dict[str, Any] = {
            "moduleId": "p_ts",
            "modulePath": "b3_ns.products.mod_ts",
            "dataTargetId": "tgt",
            "enabled": enabled,
            "inlineTableSettings": {"orders": {"enabled": True}},
        }
        return {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [{"name": "b3_ns", "path": str(ns_root)}],
                "datasets": [{"id": "tgt", "projectId": "p", "datasetId": "ds"}],
                "modules": {"products": [ms_entry, ts_entry]},
            }
        }

    # 1. enabled: true (with and without explicit moduleSettings) captures both RuntimeErrors
    for with_ms in (False, True):
        ws_err, errs = ConfigLoader.load_and_resolve_dict(
            _make_cfg(enabled=True, with_mod_settings=with_ms),
            config_dir=tmp_path,
            plugins=overrides,
        )
        assert ws_err is None
        assert any("boom in custom module_settings_schema_cls" in e for e in errs)
        assert any("boom in custom table_settings_schema" in e for e in errs)

    # 2. enabled: false does NOT crash and produces zero errors
    for with_ms in (False, True):
        ws_disabled, errs_disabled = ConfigLoader.load_and_resolve_dict(
            _make_cfg(enabled=False, with_mod_settings=with_ms),
            config_dir=tmp_path,
            plugins=overrides,
        )
        assert ws_disabled is not None
        assert errs_disabled == []


def test_b3_custom_plugin_discover_definitions_and_shared_assertion_dirs_caught_cleanly(
    tmp_path: pathlib.Path,
) -> None:
    """Regression test for B3: custom discover_definition_files and get_shared_assertion_dirs
    raising RuntimeError are captured cleanly when enabled: true and do not crash when
    enabled: false.
    """
    from collections.abc import Sequence
    from types import MappingProxyType
    from typing import Any

    from common.sdk import FlatProductBuilder, PluginOverrides
    from common.services.config_loader import ConfigLoader

    class _ExplodingDiscoverBuilder(FlatProductBuilder):
        plugin_id = "exploding_discover_builder"

        @classmethod
        def discover_definition_files(
            cls,
            module_dir: pathlib.Path,
            active_variant: str | None = None,
            *,
            warn_overrides: bool = True,
        ) -> dict[str, pathlib.Path]:
            del module_dir, active_variant, warn_overrides
            raise RuntimeError("boom in custom discover_definition_files")

    class _ExplodingSharedAssertionsBuilder(FlatProductBuilder):
        plugin_id = "exploding_shared_assertions_builder"

        @classmethod
        def get_shared_assertion_dirs(cls) -> Sequence[pathlib.Path]:
            raise RuntimeError("boom in custom get_shared_assertion_dirs")

    ns_root = tmp_path / "b3_hooks_ns"
    up_dir = ns_root / "products" / "up_prod"
    (up_dir / "definitions").mkdir(parents=True)
    (up_dir / "definitions" / "orders.js").write_text("// ok\n", encoding="utf-8")
    (up_dir / "manifest.yaml").write_text(
        yaml.safe_dump({"category": "consumption_product", "builder": "flat_product"}),
        encoding="utf-8",
    )
    (up_dir / "table_settings.default.yaml").write_text(
        yaml.safe_dump({"orders": {"enabled": True}}),
        encoding="utf-8",
    )

    disc_dir = ns_root / "products" / "disc_prod"
    disc_dir.mkdir(parents=True)
    (disc_dir / "manifest.yaml").write_text(
        yaml.safe_dump(
            {"category": "consumption_product", "builder": "exploding_discover_builder"}
        ),
        encoding="utf-8",
    )

    sa_dir = ns_root / "products" / "sa_prod"
    (sa_dir / "definitions").mkdir(parents=True)
    (sa_dir / "definitions" / "summary.js").write_text("// ok\n", encoding="utf-8")
    (sa_dir / "manifest.yaml").write_text(
        yaml.safe_dump(
            {
                "category": "consumption_product",
                "builder": "exploding_shared_assertions_builder",
                "dependencies": {
                    "up": {"modulePath": "b3_hooks_ns.products.up_prod", "tables": ["orders"]}
                },
            }
        ),
        encoding="utf-8",
    )
    (sa_dir / "table_settings.default.yaml").write_text(
        yaml.safe_dump({"summary": {"enabled": True}}),
        encoding="utf-8",
    )

    overrides = PluginOverrides(
        builders=MappingProxyType(
            {
                "exploding_discover_builder": _ExplodingDiscoverBuilder,
                "exploding_shared_assertions_builder": _ExplodingSharedAssertionsBuilder,
            }
        )
    )

    def _cfg(disc_enabled: bool, sa_enabled: bool) -> dict[str, Any]:
        return {
            "data": {
                "bigQueryLocation": "US",
                "assertionsEnabled": True,
                "namespaces": [{"name": "b3_hooks_ns", "path": str(ns_root)}],
                "datasets": [{"id": "tgt", "projectId": "p", "datasetId": "ds"}],
                "modules": {
                    "products": [
                        {
                            "moduleId": "up_p",
                            "modulePath": "b3_hooks_ns.products.up_prod",
                            "dataTargetId": "tgt",
                            "enabled": True,
                        },
                        {
                            "moduleId": "disc_p",
                            "modulePath": "b3_hooks_ns.products.disc_prod",
                            "dataTargetId": "tgt",
                            "enabled": disc_enabled,
                            "inlineTableSettings": {"orders": {"enabled": True}},
                        },
                        {
                            "moduleId": "sa_p",
                            "modulePath": "b3_hooks_ns.products.sa_prod",
                            "dataTargetId": "tgt",
                            "dependencyBindings": {"up": "up_p"},
                            "enabled": sa_enabled,
                        },
                    ]
                },
            }
        }

    # 1. Both broken custom builders disabled -> zero errors, zero crash
    ws_ok, errs_ok = ConfigLoader.load_and_resolve_dict(
        _cfg(disc_enabled=False, sa_enabled=False),
        config_dir=tmp_path,
        plugins=overrides,
    )
    assert ws_ok is not None and errs_ok == []

    # 2. Both broken custom builders enabled -> captured into errors without uncaught RuntimeError
    ws_err, errs_err = ConfigLoader.load_and_resolve_dict(
        _cfg(disc_enabled=True, sa_enabled=True),
        config_dir=tmp_path,
        plugins=overrides,
    )
    assert ws_err is None
    assert any("boom in custom discover_definition_files" in e for e in errs_err)
    assert any("boom in custom get_shared_assertion_dirs" in e for e in errs_err)


def test_b3_custom_foundation_table_settings_protocol_exceptions_caught_cleanly(
    tmp_path: pathlib.Path,
) -> None:
    """Regression test for B3: custom FoundationTableSettingsProtocol raising inside
    get_table_items or get_enabled_tables never escapes WorkspaceResolver / ConfigValidator
    uncaught (for both assertionsEnabled=True and assertionsEnabled=False, and enabled=False/True).
    """
    from types import MappingProxyType
    from typing import Any

    import pydantic

    from common.sdk import FoundationBuilder, PluginOverrides
    from common.services.config_loader import ConfigLoader

    class _ExplodingItemsSettings(pydantic.BaseModel):
        def get_table_items(self, version: str | None = None) -> list[Any]:
            del version
            raise RuntimeError("fnd_get_table_items_boom")

        def get_enabled_tables(
            self,
            version: str | None = None,
            *,
            lowercase: bool = True,
            include_source_aliases: bool = True,
        ) -> set[str]:
            del version, lowercase, include_source_aliases
            return {"orders"}

    class _ExplodingEnabledSettings(pydantic.BaseModel):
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
            del version, lowercase, include_source_aliases
            raise KeyError("fnd_get_enabled_tables_boom")

    class _ItemsBoomBuilder(FoundationBuilder):
        plugin_id = "fnd_items_boom"
        table_settings_schema = _ExplodingItemsSettings

    class _EnabledBoomBuilder(FoundationBuilder):
        plugin_id = "fnd_enabled_boom"
        table_settings_schema = _ExplodingEnabledSettings

    ns_root = tmp_path / "b3_fnd_ns"
    for name, b_id in (("f_items", "fnd_items_boom"), ("f_enabled", "fnd_enabled_boom")):
        d = ns_root / "foundations" / name
        d.mkdir(parents=True)
        (d / "manifest.yaml").write_text(
            yaml.safe_dump({"category": "foundation", "builder": b_id}),
            encoding="utf-8",
        )
        (d / "table_settings.default.yaml").write_text("{}", encoding="utf-8")

    p_dir = ns_root / "products" / "cons"
    (p_dir / "definitions").mkdir(parents=True)
    (p_dir / "definitions" / "t1.js").write_text("// ok\n", encoding="utf-8")
    (p_dir / "manifest.yaml").write_text(
        yaml.safe_dump(
            {
                "category": "consumption_product",
                "builder": "flat_product",
                "dependencies": {
                    "a": {"modulePath": "b3_fnd_ns.foundations.f_items", "tables": ["orders"]},
                    "b": {"modulePath": "b3_fnd_ns.foundations.f_enabled", "tables": ["orders"]},
                },
            }
        ),
        encoding="utf-8",
    )
    (p_dir / "table_settings.default.yaml").write_text(
        yaml.safe_dump({"t1": {"enabled": True}}),
        encoding="utf-8",
    )

    overrides = PluginOverrides(
        builders=MappingProxyType(
            {
                "fnd_items_boom": _ItemsBoomBuilder,
                "fnd_enabled_boom": _EnabledBoomBuilder,
            }
        )
    )

    def _cfg(enabled: bool, assertions_enabled: bool) -> dict[str, Any]:
        return {
            "data": {
                "bigQueryLocation": "US",
                "assertionsEnabled": assertions_enabled,
                "namespaces": [{"name": "b3_fnd_ns", "path": str(ns_root)}],
                "datasets": [
                    {"id": "raw", "projectId": "p", "datasetId": "raw"},
                    {"id": "cdc", "projectId": "p", "datasetId": "cdc"},
                    {"id": "prod", "projectId": "p", "datasetId": "prod"},
                ],
                "modules": {
                    "foundation": [
                        {
                            "moduleId": "f1",
                            "modulePath": "b3_fnd_ns.foundations.f_items",
                            "dataSourceId": "raw",
                            "dataTargetId": "cdc",
                            "enabled": enabled,
                        },
                        {
                            "moduleId": "f2",
                            "modulePath": "b3_fnd_ns.foundations.f_enabled",
                            "dataSourceId": "raw",
                            "dataTargetId": "cdc",
                            "enabled": enabled,
                        },
                    ],
                    "product": [
                        {
                            "moduleId": "p1",
                            "modulePath": "b3_fnd_ns.products.cons",
                            "dataTargetId": "prod",
                            "dependencyBindings": {"a": "f1", "b": "f2"},
                            "enabled": enabled,
                        }
                    ],
                },
            }
        }

    for assertions_enabled in (True, False):
        ws_dis, errs_dis = ConfigLoader.load_and_resolve_dict(
            _cfg(enabled=False, assertions_enabled=assertions_enabled),
            config_dir=tmp_path,
            plugins=overrides,
        )
        assert ws_dis is not None and errs_dis == []

        ws_en, errs_en = ConfigLoader.load_and_resolve_dict(
            _cfg(enabled=True, assertions_enabled=assertions_enabled),
            config_dir=tmp_path,
            plugins=overrides,
        )
        assert ws_en is None
        assert any("fnd_get_table_items_boom" in e for e in errs_en)
        assert any("fnd_get_enabled_tables_boom" in e for e in errs_en)


def test_strict_allowlist_uninstalled_and_broken_entry_point_namespaces(
    tmp_path: pathlib.Path,
) -> None:
    """Path-less uninstalled/broken EPs fail when listed, while unlisted broken EPs are ignored."""
    import importlib.metadata
    from typing import Any
    from unittest import mock

    from common.services.config_loader import ConfigLoader

    base_datasets = [
        {"id": "sfdc_raw", "projectId": "p", "datasetId": "raw"},
        {"id": "sfdc_cdc", "projectId": "p", "datasetId": "cdc"},
    ]
    sfdc_foundation = {
        "moduleId": "sfdc",
        "modulePath": "cortex.sfdc.foundations.sfdc",
        "dataSourceId": "sfdc_raw",
        "dataTargetId": "sfdc_cdc",
    }

    # 1. Uninstalled path-less namespace fails at data -> namespaces[0]
    ws_uninstalled, errs_uninstalled = ConfigLoader.load_and_resolve_dict(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [{"name": "nonexistent_wheel_ns"}],
                "datasets": base_datasets,
                "modules": {"foundations": [], "products": []},
            }
        },
        config_dir=tmp_path,
    )
    assert ws_uninstalled is None
    assert any(
        "Namespace 'nonexistent_wheel_ns' at data -> namespaces[0] omits 'path', and no "
        "installed 'cortex.namespaces' package provides 'nonexistent_wheel_ns'." in e
        for e in errs_uninstalled
    )

    # 2. Broken entry point: fails when listed, ignored when unlisted under strict allowlist
    broken_ep = mock.MagicMock(spec=importlib.metadata.EntryPoint)
    broken_ep.name = "broken_ep_ns"
    broken_ep.value = "broken_ep_pkg:broken_root"
    broken_ep.load.side_effect = ImportError("missing native C extension")

    orig_eps = importlib.metadata.entry_points

    def _fake_eps(*args: Any, **kwargs: Any) -> Any:
        if kwargs.get("group") == "cortex.namespaces":
            return (*orig_eps(*args, **kwargs), broken_ep)
        return orig_eps(*args, **kwargs)

    with mock.patch("importlib.metadata.entry_points", side_effect=_fake_eps):
        ws_listed, errs_listed = ConfigLoader.load_and_resolve_dict(
            {
                "data": {
                    "bigQueryLocation": "US",
                    "namespaces": [{"name": "cortex"}, {"name": "broken_ep_ns"}],
                    "datasets": base_datasets,
                    "modules": {"foundations": [sfdc_foundation], "products": []},
                }
            },
            config_dir=tmp_path,
        )
        assert ws_listed is None
        assert any(
            "Namespace 'broken_ep_ns' at data -> namespaces[1] could not be loaded from its "
            "'cortex.namespaces' entry point:"
            in e
            and "missing native C extension" in e
            for e in errs_listed
        )

        # Unlisted broken_ep_ns does NOT break a workspace listing only 'cortex'!
        ws_isolated, errs_isolated = ConfigLoader.load_and_resolve_dict(
            {
                "data": {
                    "bigQueryLocation": "US",
                    "namespaces": [{"name": "cortex"}],
                    "datasets": base_datasets,
                    "modules": {"foundations": [sfdc_foundation], "products": []},
                }
            },
            config_dir=tmp_path,
        )
        assert errs_isolated == []
        assert ws_isolated is not None
        assert len(ws_isolated.foundations) == 1


def test_strict_allowlist_blocks_unlisted_modules_and_explicit_builder_refs(
    tmp_path: pathlib.Path,
) -> None:
    """Strict allowlist blocks unlisted namespaces for both blueprints and explicit builder refs."""
    from common.errors import CortexConfigError
    from common.schemas.manifest_schema import ManifestConfig
    from common.services.config_loader import ConfigLoader

    datasets = [
        {"id": "raw", "projectId": "p", "datasetId": "raw"},
        {"id": "cdc", "projectId": "p", "datasetId": "cdc"},
        {"id": "prod", "projectId": "p", "datasetId": "prod"},
    ]

    # 1. namespaces: [] blocks installed ('cortex') and unknown ('mystery_ns') namespaces
    ws_empty, errs_empty = ConfigLoader.load_and_resolve_dict(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [],
                "datasets": datasets,
                "modules": {
                    "foundations": [
                        {
                            "moduleId": "sfdc",
                            "modulePath": "cortex.sfdc.foundations.sfdc",
                            "dataSourceId": "raw",
                            "dataTargetId": "cdc",
                        }
                    ],
                    "products": [
                        {
                            "moduleId": "mystery",
                            "modulePath": "mystery_ns.sales.orders",
                            "dataTargetId": "prod",
                        }
                    ],
                },
            }
        },
        config_dir=tmp_path,
    )
    assert ws_empty is None
    assert any(
        "Module 'sfdc' has invalid or undiscoverable type 'cortex.sfdc.foundations.sfdc': "
        "namespace 'cortex' is installed but not listed in 'data.namespaces'. "
        "Add '- name: cortex' under 'data.namespaces' in config.yaml." in e
        for e in errs_empty
    )
    assert any(
        "Module 'mystery' has invalid or undiscoverable type 'mystery_ns.sales.orders': "
        "namespace 'mystery_ns' is not listed in 'data.namespaces'. "
        "Register 'mystery_ns' under 'data.namespaces' in config.yaml." in e
        for e in errs_empty
    )

    # 2. namespaces: [{"name": "cortex"}] blocks cortex_samples.* with targeted hint
    ws_no_samples, errs_no_samples = ConfigLoader.load_and_resolve_dict(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [{"name": "cortex"}],
                "datasets": datasets,
                "modules": {
                    "foundations": [],
                    "products": [
                        {
                            "moduleId": "sample_prod",
                            "modulePath": "cortex_samples.sap.products.sales_orders_sample",
                            "dataTargetId": "prod",
                        }
                    ],
                },
            }
        },
        config_dir=tmp_path,
    )
    assert ws_no_samples is None
    assert any(
        "has invalid or undiscoverable type 'cortex_samples.sap.products.sales_orders_sample': "
        "namespace 'cortex_samples' is installed but not listed in 'data.namespaces'. "
        "Add '- name: cortex_samples' under 'data.namespaces' in config.yaml." in e
        for e in errs_no_samples
    )

    # 3. namespaces: [{"name": "acme", "path": ...}] allows SDK builders while blocking cortex.*
    acme_dir = tmp_path / "acme"
    flat_dir = acme_dir / "fin" / "products" / "ledger"
    (flat_dir / "definitions").mkdir(parents=True)
    (flat_dir / "definitions" / "ledger.js").write_text("// ok\n", encoding="utf-8")
    _write_yaml(
        flat_dir / "manifest.yaml",
        {"category": "consumption_product", "builder": "flat_product"},
    )
    _write_yaml(
        flat_dir / "table_settings.default.yaml",
        {"ledger": {"materializationType": "view"}},
    )

    sap_dir = acme_dir / "sap" / "products" / "orders"
    (sap_dir / "definitions").mkdir(parents=True)
    (sap_dir / "definitions" / "orders.js").write_text("// ok\n", encoding="utf-8")
    _write_yaml(
        sap_dir / "manifest.yaml",
        {"category": "consumption_product", "builder": "sap_product"},
    )
    _write_yaml(
        sap_dir / "table_settings.default.yaml",
        {"common": {"orders": {"materializationType": "view"}}},
    )

    cfg_acme_ok = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [{"name": "acme", "path": str(acme_dir)}],
                "datasets": datasets,
                "modules": {
                    "foundations": [],
                    "products": [
                        {
                            "moduleId": "acme_ledger",
                            "modulePath": "acme.fin.products.ledger",
                            "dataTargetId": "prod",
                        },
                        {
                            "moduleId": "acme_orders",
                            "modulePath": "acme.sap.products.orders",
                            "dataTargetId": "prod",
                        },
                    ],
                },
            }
        }
    )
    ws_acme, cat_acme, resolver_acme = WorkspaceResolver.resolve_with_context(
        cfg_acme_ok,
        config_dir=tmp_path,
    )
    assert ws_acme.resolution_errors == ()
    assert cat_acme.namespaces == frozenset({"acme"})
    assert len(ws_acme.products) == 2

    # Direct explicit cortex.*:Class ref cannot bypass data.namespaces strict allowlist!
    with pytest.raises(CortexConfigError, match="targets unmounted package 'cortex'"):
        resolver_acme.resolve_module_builder(
            ManifestConfig.model_validate(
                {
                    "category": "consumption_product",
                    "builder": "cortex.builders.sfdc_product_builder:SfdcProductBuilder",
                }
            )
        )

    # Enabling a cortex.* module or a manifest referencing cortex.*:Class fails workspace resolution
    bypass_dir = acme_dir / "crm" / "products" / "bypass"
    bypass_dir.mkdir(parents=True)
    _write_yaml(
        bypass_dir / "manifest.yaml",
        {
            "category": "consumption_product",
            "builder": "cortex.builders.sfdc_product_builder:SfdcProductBuilder",
        },
    )
    ws_blocked, errs_blocked = ConfigLoader.load_and_resolve_dict(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [{"name": "acme", "path": str(acme_dir)}],
                "datasets": datasets,
                "modules": {
                    "foundations": [
                        {
                            "moduleId": "sfdc",
                            "modulePath": "cortex.sfdc.foundations.sfdc",
                            "dataSourceId": "raw",
                            "dataTargetId": "cdc",
                        }
                    ],
                    "products": [
                        {
                            "moduleId": "acme_bypass",
                            "modulePath": "acme.crm.products.bypass",
                            "dataTargetId": "prod",
                        }
                    ],
                },
            }
        },
        config_dir=tmp_path,
    )
    assert ws_blocked is None
    assert any("Add '- name: cortex'" in e for e in errs_blocked)
    assert any("targets unmounted package 'cortex'" in e for e in errs_blocked)


def test_multi_tier_wheel_safe_override_and_shipped_package_fallback(
    tmp_path: pathlib.Path,
) -> None:
    """[{name: cortex, path: override}, {name: cortex}] resolves Tier 1 override + Tier 2."""
    import warnings

    from common.services.config_loader import ConfigLoader

    override_dir = tmp_path / "cortex_override"
    # Tier 1 override blueprint + Tier 1 custom shared builder under override_dir/builders/
    (override_dir / "builders").mkdir(parents=True)
    (override_dir / "builders" / "custom_override_builder.py").write_text(
        "from common.sdk import FlatProductBuilder\n"
        "class CustomOverrideBuilder(FlatProductBuilder):\n"
        "    plugin_id = 'tier1_override_product'\n",
        encoding="utf-8",
    )
    ov_prod = override_dir / "sfdc" / "products" / "accounts"
    (ov_prod / "definitions").mkdir(parents=True)
    (ov_prod / "definitions" / "accounts_custom.js").write_text("// tier1\n", encoding="utf-8")
    _write_yaml(
        ov_prod / "manifest.yaml",
        {
            "category": "source_aligned_product",
            "builder": "cortex.tier1_override_product",
            "dependencies": {
                "sfdcModule": {
                    "modulePath": "cortex.sfdc.foundations.sfdc",
                    "tables": ["account"],
                }
            },
        },
    )
    _write_yaml(
        ov_prod / "table_settings.default.yaml",
        {"accounts_custom": {"materializationType": "table"}},
    )

    raw_cfg = {
        "data": {
            "bigQueryLocation": "US",
            "namespaces": [
                {"name": "cortex", "path": str(override_dir)},
                {"name": "cortex"},
            ],
            "datasets": [
                {"id": "raw", "projectId": "p", "datasetId": "raw"},
                {"id": "cdc", "projectId": "p", "datasetId": "cdc"},
                {"id": "prod", "projectId": "p", "datasetId": "prod"},
            ],
            "modules": {
                "foundations": [
                    {
                        # Resolved from Tier 2 shipped cortex blueprint + sfdc_foundation builder
                        "moduleId": "sfdc",
                        "modulePath": "cortex.sfdc.foundations.sfdc",
                        "dataSourceId": "raw",
                        "dataTargetId": "cdc",
                    }
                ],
                "products": [
                    {
                        # Resolved from Tier 1 override blueprint + Tier 1 custom shared builder
                        "moduleId": "sfdc_accounts",
                        "modulePath": "cortex.sfdc.products.accounts",
                        "dataTargetId": "prod",
                        "dependencyBindings": {"sfdcModule": "sfdc"},
                    },
                    {
                        # Resolved from Tier 2 shipped cortex blueprint + sfdc_product builder
                        "moduleId": "sfdc_contacts",
                        "modulePath": "cortex.sfdc.products.contacts",
                        "dataTargetId": "prod",
                        "dependencyBindings": {"sfdcModule": "sfdc"},
                    },
                ],
            },
        }
    }

    with warnings.catch_warnings():
        warnings.simplefilter("error", DeprecationWarning)
        ws, errors = ConfigLoader.load_and_resolve_dict(raw_cfg, config_dir=tmp_path)

    assert errors == []
    assert ws is not None
    acc_mod = ws.resolve_product_reference("sfdc_accounts")
    assert acc_mod.module_dir == ov_prod.resolve()
    assert acc_mod.builder_cls.__name__ == "CustomOverrideBuilder"
    assert acc_mod.get_enabled_tables() == {"accounts_custom"}

    contacts_mod = ws.resolve_product_reference("sfdc_contacts")
    assert contacts_mod.builder_cls.__name__ == "SfdcProductBuilder"


def test_omitting_namespaces_key_preserves_auto_discovery_default(
    tmp_path: pathlib.Path,
) -> None:
    """Omitting 'namespaces' from DataConfig keeps auto-discovering installed packages."""
    cfg = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "datasets": [
                    {"id": "raw", "projectId": "p", "datasetId": "raw"},
                    {"id": "cdc", "projectId": "p", "datasetId": "cdc"},
                ],
                "modules": {
                    "foundations": [
                        {
                            "moduleId": "sfdc",
                            "modulePath": "cortex.sfdc.foundations.sfdc",
                            "dataSourceId": "raw",
                            "dataTargetId": "cdc",
                        }
                    ],
                    "products": [],
                },
            }
        }
    )
    assert cfg.data.namespaces_strict is False
    ws, cat, _ = WorkspaceResolver.resolve_with_context(cfg, config_dir=tmp_path)
    assert ws.resolution_errors == ()
    assert "cortex" in cat.namespaces
    assert "cortex_samples" in cat.namespaces
    assert len(ws.foundations) == 1

    # Round-trip via model_dump(by_alias=True) preserves strictness in both directions!
    cfg_rt = GlobalConfig.model_validate(cfg.model_dump(by_alias=True))
    assert cfg_rt.data.namespaces_strict is False
    ws_rt, cat_rt, _ = WorkspaceResolver.resolve_with_context(cfg_rt, config_dir=tmp_path)
    assert "cortex" in cat_rt.namespaces
    assert "cortex_samples" in cat_rt.namespaces

    cfg_empty = GlobalConfig.model_validate(
        {
            "data": {
                **cfg.model_dump(by_alias=True)["data"],
                "namespaces": [],
            }
        }
    )
    assert cfg_empty.data.namespaces_strict is True
    with pytest.raises(ValidationError) as strict_key_exc:
        GlobalConfig.model_validate(
            {
                "data": {
                    **cfg.model_dump(by_alias=True)["data"],
                    "namespaces": [],
                    "namespacesStrict": False,
                }
            }
        )
    assert [(err["type"], err["loc"][-1]) for err in strict_key_exc.value.errors()] == [
        ("extra_forbidden", "namespacesStrict")
    ]
    cfg_empty_rt = GlobalConfig.model_validate(cfg_empty.model_dump(by_alias=True))
    assert cfg_empty_rt.data.namespaces_strict is True
    ws_empty_rt = WorkspaceResolver.resolve(cfg_empty_rt, config_dir=tmp_path)
    assert any("Add '- name: cortex'" in e for e in ws_empty_rt.resolution_errors)

    cfg_only_cortex = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [{"name": "cortex"}],
                "datasets": [
                    {"id": "raw", "projectId": "p", "datasetId": "raw"},
                    {"id": "cdc", "projectId": "p", "datasetId": "cdc"},
                ],
                "modules": {
                    "foundations": [
                        {
                            "moduleId": "sfdc",
                            "modulePath": "cortex.sfdc.foundations.sfdc",
                            "dataSourceId": "raw",
                            "dataTargetId": "cdc",
                        }
                    ],
                    "products": [],
                },
            }
        }
    )
    cfg_only_cortex_rt = GlobalConfig.model_validate(cfg_only_cortex.model_dump(by_alias=True))
    ws_cortex_rt, cat_cortex_rt, _ = WorkspaceResolver.resolve_with_context(
        cfg_only_cortex_rt, config_dir=tmp_path
    )
    assert cat_cortex_rt.namespaces == frozenset({"cortex"})
    assert ws_cortex_rt.resolution_errors == ()


def test_prebuilt_catalog_and_default_builder_resolver_enforce_strict_allowlist(
    tmp_path: pathlib.Path,
) -> None:
    """Prebuilt ModuleCatalog and default BuilderResolver() cannot bypass strict data.namespaces."""
    from unittest import mock

    from common.errors import CortexConfigError
    from common.schemas.manifest_schema import ManifestConfig
    from common.sdk import FlatProductBuilder, PluginOverrides
    from common.services import module_catalog as mc_mod
    from common.services.builder_resolver import BuilderResolver
    from common.services.module_catalog import ModuleCatalog

    class _CustomOverrideBuilder(FlatProductBuilder):
        plugin_id = "custom_ov_product"

    # Pre-built non-strict catalog indexing cortex + cortex_samples + cortex_v6_compatibility
    prebuilt_cat = ModuleCatalog.from_workspace_namespaces()
    assert "cortex_samples" in prebuilt_cat.namespaces

    datasets = [
        {"id": "raw", "projectId": "p", "datasetId": "raw"},
        {"id": "cdc", "projectId": "p", "datasetId": "cdc"},
        {"id": "prod", "projectId": "p", "datasetId": "prod"},
    ]

    # 1. Passing module_catalog=prebuilt_cat with namespaces=[{name: cortex}] does 0 disk rescans
    #    and blocks cortex_samples.* without mutating prebuilt_cat!
    cfg_only_cortex = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [{"name": "cortex"}],
                "datasets": datasets,
                "modules": {
                    "foundations": [],
                    "products": [
                        {
                            "moduleId": "sample_prod",
                            "modulePath": "cortex_samples.sap.products.sales_orders_sample",
                            "dataTargetId": "prod",
                        }
                    ],
                },
            }
        }
    )
    with mock.patch.object(
        mc_mod, "_scan_namespace_root", wraps=mc_mod._scan_namespace_root
    ) as spy_scan:
        ws_scoped, cat_scoped, br_scoped = WorkspaceResolver.resolve_with_context(
            cfg_only_cortex,
            config_dir=tmp_path,
            module_catalog=prebuilt_cat,
        )
    assert spy_scan.call_count == 0
    assert cat_scoped.namespaces == frozenset({"cortex"})
    assert "cortex_samples" in prebuilt_cat.namespaces
    assert any("Add '- name: cortex_samples'" in e for e in ws_scoped.resolution_errors)
    with pytest.raises(CortexConfigError, match="not listed in 'data.namespaces'"):
        br_scoped.resolve_module_builder(
            ManifestConfig.model_validate(
                {"category": "consumption_product", "builder": "cortex_samples.flat_product"}
            )
        )

    # 2. Passing module_catalog=prebuilt_cat with an extra local namespace scans ONLY the new root
    acme_dir = tmp_path / "acme"
    prod_dir = acme_dir / "sales" / "products" / "orders"
    (prod_dir / "definitions").mkdir(parents=True)
    (prod_dir / "definitions" / "orders.js").write_text("// ok\n", encoding="utf-8")
    _write_yaml(
        prod_dir / "manifest.yaml",
        {"category": "consumption_product", "builder": "custom_ov_product"},
    )
    _write_yaml(
        prod_dir / "table_settings.default.yaml",
        {"orders": {"materializationType": "view"}},
    )

    cfg_acme_only = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [{"name": "acme", "path": str(acme_dir)}],
                "datasets": datasets,
                "modules": {
                    "foundations": [],
                    "products": [
                        {
                            "moduleId": "acme_orders",
                            "modulePath": "acme.sales.products.orders",
                            "dataTargetId": "prod",
                        }
                    ],
                },
            }
        }
    )
    with mock.patch.object(
        mc_mod, "_scan_namespace_root", wraps=mc_mod._scan_namespace_root
    ) as spy_scan_acme:
        ws_acme_cat, cat_acme_scoped, _ = WorkspaceResolver.resolve_with_context(
            cfg_acme_only,
            config_dir=tmp_path,
            module_catalog=prebuilt_cat,
            plugins=PluginOverrides(builders={"custom_ov_product": _CustomOverrideBuilder}),
        )
    assert spy_scan_acme.call_count == 1
    assert ws_acme_cat.resolution_errors == ()
    assert cat_acme_scoped.namespaces == frozenset({"acme"})

    # 3. Default BuilderResolver(plugin_overrides=...) without explicit module_catalog preserves
    #    plugin_overrides while enforcing strict allowlist (including Tier 3 'cortex.flat_product'
    #    with blueprint=None!)
    default_br = BuilderResolver(
        plugin_overrides=PluginOverrides(builders={"custom_ov_product": _CustomOverrideBuilder})
    )
    assert default_br.has_explicit_catalog is False
    ws_def_br, cat_def_br, eff_br = WorkspaceResolver.resolve_with_context(
        cfg_acme_only,
        config_dir=tmp_path,
        builder_resolver=default_br,
    )
    assert ws_def_br.resolution_errors == ()
    assert cat_def_br.namespaces == frozenset({"acme"})
    assert ws_def_br.products[0].builder_cls is _CustomOverrideBuilder

    # Tier 3 'cortex.flat_product' with blueprint=None is rejected when 'cortex' is excluded!
    with pytest.raises(
        CortexConfigError,
        match="targets namespace 'cortex', which is not listed in 'data.namespaces'",
    ):
        eff_br.resolve_module_builder(
            ManifestConfig.model_validate(
                {"category": "consumption_product", "builder": "cortex.flat_product"}
            )
        )

    # 4. Prebuilt catalog that mounted an entry point ('secret_ep') onto LocalNamespaceFinder
    #    immediately unmounts 'secret_ep' when ConfigLoader.load_and_resolve_dict runs with
    #    module_catalog=prebuilt_ep_cat and strict 'namespaces': [{'name': 'cortex'}]!
    import importlib.metadata

    from common.services.config_loader import ConfigLoader
    from common.services.namespace_import import LocalNamespaceFinder

    secret_ep_dir = tmp_path / "secret_ep_pkg_root"
    (secret_ep_dir / "products" / "secret_mod").mkdir(parents=True)
    _write_yaml(
        secret_ep_dir / "products" / "secret_mod" / "manifest.yaml",
        {"category": "consumption_product", "builder": "flat_product"},
    )
    secret_ep = mock.MagicMock(spec=importlib.metadata.EntryPoint)
    secret_ep.name = "secret_ep"
    secret_ep.value = "secret_ep_dist:get_root"
    secret_ep.load.return_value = lambda: secret_ep_dir

    orig_eps = importlib.metadata.entry_points

    def _eps_with_secret(*args: object, **kwargs: object) -> object:
        if kwargs.get("group") == "cortex.namespaces":
            return (*orig_eps(*args, **kwargs), secret_ep)  # type: ignore[arg-type]
        return orig_eps(*args, **kwargs)  # type: ignore[arg-type]

    with mock.patch("importlib.metadata.entry_points", side_effect=_eps_with_secret):
        prebuilt_ep_cat = ModuleCatalog.from_workspace_namespaces()
        assert LocalNamespaceFinder.is_mounted("secret_ep") is True
        assert "secret_ep" in prebuilt_ep_cat.namespaces

        ws_unmounted, errs_unmounted = ConfigLoader.load_and_resolve_dict(
            {
                "data": {
                    "bigQueryLocation": "US",
                    "namespaces": [{"name": "cortex"}],
                    "datasets": datasets,
                    "modules": {"foundations": [], "products": []},
                }
            },
            config_dir=tmp_path,
            module_catalog=prebuilt_ep_cat,
        )
        assert errs_unmounted == []
        assert ws_unmounted is not None
        assert not LocalNamespaceFinder.is_mounted("secret_ep")
        assert LocalNamespaceFinder.get_active_namespaces() == frozenset({"cortex"})

    # 5. Passing module_catalog=prebuilt_cat with 'namespaces': [{'name': 'cortex', 'path': ov_dir}]
    #    resolves ov_dir's overridden cortex blueprint instead of stale shipped cortex!
    ov_dir = tmp_path / "cortex_local_fork"
    ov_prod = ov_dir / "sfdc" / "products" / "accounts"
    (ov_prod / "definitions").mkdir(parents=True)
    (ov_prod / "definitions" / "forked_accounts.js").write_text("// fork\n", encoding="utf-8")
    _write_yaml(
        ov_prod / "manifest.yaml",
        {"category": "consumption_product", "builder": "flat_product"},
    )
    _write_yaml(
        ov_prod / "table_settings.default.yaml",
        {"forked_accounts": {"materializationType": "table"}},
    )

    ws_fork, errs_fork = ConfigLoader.load_and_resolve_dict(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [{"name": "cortex", "path": str(ov_dir)}],
                "datasets": datasets,
                "modules": {
                    "foundations": [],
                    "products": [
                        {
                            "moduleId": "sfdc_accounts",
                            "modulePath": "cortex.sfdc.products.accounts",
                            "dataTargetId": "prod",
                        }
                    ],
                },
            }
        },
        config_dir=tmp_path,
        module_catalog=prebuilt_cat,
    )
    assert errs_fork == []
    assert ws_fork is not None
    fork_mod = ws_fork.resolve_product_reference("sfdc_accounts")
    assert fork_mod.module_dir == ov_prod.resolve()
    assert fork_mod.get_enabled_tables() == {"forked_accounts"}


def test_explicit_includes_override_is_staged_under_strict_allowlist(
    tmp_path: pathlib.Path,
) -> None:
    """An explicit ``get_includes_dirs()`` override is trusted and staged as returned."""
    from unittest import mock

    from common.sdk import FlatProductBuilder, PluginOverrides
    from common.services.dataform_workspace_builder import DataformWorkspaceBuilder

    unlisted_ns_root = tmp_path / "unlisted_builtin_ns"
    override_inc_dir = unlisted_ns_root / "sub" / "includes"
    override_inc_dir.mkdir(parents=True)
    (override_inc_dir / "override_helper.js").write_text("module.exports = {};\n", encoding="utf-8")

    class _OverrideBuilder(FlatProductBuilder):
        plugin_id = "override_test_builder"

        @classmethod
        def get_includes_dirs(cls) -> tuple[pathlib.Path, ...]:
            return (override_inc_dir,)

    acme_dir = tmp_path / "acme_ns"
    _write_flat_product(acme_dir / "fin" / "products" / "rep", "override_test_builder", "rep")
    cfg = GlobalConfig.model_validate(
        _ns_cfg(
            [{"name": "acme_ns", "path": str(acme_dir)}],
            [_product("acme_rep", "acme_ns.fin.products.rep")],
        )
    )
    ws = WorkspaceResolver.resolve(
        cfg,
        config_dir=tmp_path,
        plugins=PluginOverrides(builders={"override_test_builder": _OverrideBuilder}),
    )
    assert ws.resolution_errors == ()

    out_dir = tmp_path / "dist_out"
    # The directory sits under an unlisted built-in root; it is still staged because the
    # allowlist governs framework discovery, not what admitted builder code returns.
    with mock.patch(
        "common.services.dataform_workspace_builder.discover_builtin_namespace_roots",
        return_value={"cortex": (unlisted_ns_root.resolve(),)},
    ):
        staged_map, ok = DataformWorkspaceBuilder(
            workspace=ws,
            output_dir=out_dir,
        )._prepare_workspace_and_stage_includes()

    assert ok is True
    assert "override_helper.js" in staged_map
    assert (out_dir / "includes" / "override_helper.js").exists()


def test_builtin_namespace_redundant_valid_path_and_missing_non_legacy_path_nudges(
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Redundant valid built-in path warns + preserves addon EPs; missing non-legacy hints."""
    import importlib.metadata
    import logging
    import warnings
    from unittest import mock

    from common.services.config_loader import ConfigLoader

    repo_root = pathlib.Path(__file__).resolve().parents[3]
    repo_config_dir = repo_root / "config"

    addon_cortex_dir = tmp_path / "cortex_addon_portion"
    addon_prod = addon_cortex_dir / "sfdc" / "products" / "addon_pipeline"
    (addon_prod / "definitions").mkdir(parents=True)
    (addon_prod / "definitions" / "addon_deals.js").write_text("// addon\n", encoding="utf-8")
    _write_yaml(
        addon_prod / "manifest.yaml",
        {"category": "consumption_product", "builder": "flat_product"},
    )
    _write_yaml(
        addon_prod / "table_settings.default.yaml",
        {"addon_deals": {"materializationType": "view"}},
    )

    addon_ep = mock.MagicMock(spec=importlib.metadata.EntryPoint)
    addon_ep.name = "cortex"
    addon_ep.value = "cortex_addon_pkg:get_root"
    addon_ep.load.return_value = lambda: addon_cortex_dir

    orig_eps = importlib.metadata.entry_points

    def _eps_with_addon(*args: object, **kwargs: object) -> object:
        if kwargs.get("group") == "cortex.namespaces":
            return (*orig_eps(*args, **kwargs), addon_ep)  # type: ignore[arg-type]
        return orig_eps(*args, **kwargs)  # type: ignore[arg-type]

    expected_msg = (
        "'path' is redundant for built-in namespace 'cortex' "
        "('../src/data_modules/cortex'); omit it: '- name: cortex'."
    )
    with (
        mock.patch("importlib.metadata.entry_points", side_effect=_eps_with_addon),
        warnings.catch_warnings(record=True) as caught_warns,
        caplog.at_level(logging.WARNING, logger="common.services.workspace_resolver"),
    ):
        warnings.simplefilter("always", DeprecationWarning)
        ws_redundant, errs_redundant = ConfigLoader.load_and_resolve_dict(
            {
                "data": {
                    "bigQueryLocation": "US",
                    "namespaces": [{"name": "cortex", "path": "../src/data_modules/cortex"}],
                    "datasets": [{"id": "prod", "projectId": "p", "datasetId": "prod"}],
                    "modules": {
                        "foundations": [],
                        "products": [
                            {
                                "moduleId": "addon_mod",
                                "modulePath": "cortex.sfdc.products.addon_pipeline",
                                "dataTargetId": "prod",
                            }
                        ],
                    },
                }
            },
            config_dir=repo_config_dir,
        )

    assert errs_redundant == []
    assert ws_redundant is not None
    assert [m.module_id for m in ws_redundant.products] == ["addon_mod"]
    dep_msgs = [str(w.message) for w in caught_warns if issubclass(w.category, DeprecationWarning)]
    assert expected_msg in dep_msgs
    assert any(expected_msg in rec.message for rec in caplog.records)

    # Missing non-legacy path on built-in namespace fails with error + targeted package hint
    ws_missing, errs_missing = ConfigLoader.load_and_resolve_dict(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [{"name": "cortex", "path": "./nonexistent_custom_fork"}],
                "datasets": [{"id": "prod", "projectId": "p", "datasetId": "prod"}],
                "modules": {"foundations": [], "products": []},
            }
        },
        config_dir=tmp_path,
    )
    assert ws_missing is None
    assert len(errs_missing) == 1
    assert (
        "Namespace 'cortex' at data -> namespaces[0] points to a directory that does not exist:"
        in errs_missing[0]
    )
    assert (
        "built-in namespaces no longer require 'path'; use '- name: cortex'"
        in errs_missing[0].lower()
    )


def _write_flat_product(prod_dir: pathlib.Path, builder: str, table: str) -> None:
    (prod_dir / "definitions").mkdir(parents=True)
    (prod_dir / "definitions" / f"{table}.js").write_text("// ok\n", encoding="utf-8")
    _write_yaml(prod_dir / "manifest.yaml", {"category": "consumption_product", "builder": builder})
    _write_yaml(prod_dir / "table_settings.default.yaml", {table: {"materializationType": "view"}})


def _ns_cfg(
    namespaces: list[dict[str, str]] | None,
    products: list[dict[str, str]],
) -> dict[str, object]:
    data: dict[str, object] = {
        "bigQueryLocation": "US",
        "datasets": [{"id": "prod", "projectId": "p", "datasetId": "d"}],
        "modules": {"foundations": [], "products": products},
    }
    if namespaces is not None:
        data["namespaces"] = namespaces
    return {"data": data}


def _product(module_id: str, module_path: str) -> dict[str, str]:
    return {"moduleId": module_id, "modulePath": module_path, "dataTargetId": "prod"}


def _install_partner_wheel(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    callable_ep: bool,
    broken: bool = False,
) -> pathlib.Path:
    """Installs a fake ``partner_ep`` ``cortex.namespaces`` distribution; returns its root.

    ``callable_ep=False`` ships ``partner_ep`` as an importable package on ``sys.path``;
    ``callable_ep=True`` exposes it through ``partner_pkg:get_root`` with the namespace root
    outside ``sys.path`` (importable only through ``LocalNamespaceFinder``).
    """
    site = tmp_path / "site"
    site.mkdir()
    ns_root = (tmp_path / "outside" / "partner_ep") if callable_ep else (site / "partner_ep")
    (ns_root / "builders").mkdir(parents=True)
    (ns_root / "builders" / "pb.py").write_text(
        "from common.sdk import FlatProductBuilder\n"
        "class PartnerBuilder(FlatProductBuilder):\n"
        "    plugin_id = 'partner_prod'\n",
        encoding="utf-8",
    )
    (ns_root / "includes").mkdir()
    (ns_root / "includes" / "partner_helper.js").write_text("module.exports = {};\n")
    (ns_root / "assertions").mkdir()
    (ns_root / "assertions" / "partner_rule.sql").write_text("SELECT 1\n")
    _write_flat_product(ns_root / "x" / "products" / "p", "partner_prod", "p")
    dist = site / "partner_dist-0.1.0.dist-info"
    dist.mkdir()
    (dist / "METADATA").write_text("Metadata-Version: 2.1\nName: partner-dist\nVersion: 0.1.0\n")
    if callable_ep:
        (site / "partner_pkg").mkdir()
        body = (
            "raise RuntimeError('broken partner wheel')" if broken else f"return {str(ns_root)!r}"
        )
        (site / "partner_pkg" / "__init__.py").write_text(
            f"CALLS = 0\ndef get_root():\n    global CALLS\n    CALLS += 1\n    {body}\n",
            encoding="utf-8",
        )
        (dist / "top_level.txt").write_text("partner_pkg\n")
        (dist / "entry_points.txt").write_text(
            "[cortex.namespaces]\npartner_ep = partner_pkg:get_root\n"
        )
    else:
        (dist / "top_level.txt").write_text("partner_ep\n")
        (dist / "entry_points.txt").write_text("[cortex.namespaces]\npartner_ep = partner_ep\n")
    monkeypatch.syspath_prepend(str(site))
    return ns_root


@pytest.fixture
def purge_partner_modules() -> Iterator[None]:
    import sys

    yield
    for key in [
        m for m in sys.modules if m.split(".", 1)[0] in {"partner_ep", "partner_pkg", "acme_ext"}
    ]:
        sys.modules.pop(key, None)


@pytest.mark.usefixtures("purge_partner_modules")
def test_strict_allowlist_rejects_builder_inheriting_from_unlisted_installed_namespace(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A builder inheriting from an installed but unlisted namespace fails at resolution."""
    from common.sdk import ModuleBuilder

    partner_root = _install_partner_wheel(tmp_path, monkeypatch, callable_ep=False)
    ext = tmp_path / "acme_ext"
    (ext / "builders").mkdir(parents=True)
    (ext / "builders" / "ab.py").write_text(
        "from partner_ep.builders.pb import PartnerBuilder\n"
        "class AcmeExtBuilder(PartnerBuilder):\n"
        "    plugin_id = 'acme_ext_prod'\n",
        encoding="utf-8",
    )
    _write_flat_product(ext / "x" / "products" / "q", "acme_ext_prod", "q")
    products = [_product("q", "acme_ext.x.products.q")]
    local = {"name": "acme_ext", "path": str(ext)}

    ws_unlisted = WorkspaceResolver.resolve(
        GlobalConfig.model_validate(_ns_cfg([local], products)), config_dir=tmp_path
    )
    assert ws_unlisted.products == ()
    assert len(ws_unlisted.resolution_errors) == 1
    err = ws_unlisted.resolution_errors[0]
    assert "Builder 'AcmeExtBuilder' for module 'q'" in err
    assert "inherits from namespace(s) 'partner_ep' not listed in 'data.namespaces'" in err
    assert "Add '- name: partner_ep'" in err

    ws_listed = WorkspaceResolver.resolve(
        GlobalConfig.model_validate(_ns_cfg([local, {"name": "partner_ep"}], products)),
        config_dir=tmp_path,
    )
    assert ws_listed.resolution_errors == ()
    builder_cls = ws_listed.products[0].builder_cls
    assert issubclass(builder_cls, ModuleBuilder)
    assert builder_cls.mro_namespaces() == ("acme_ext", "partner_ep")
    assert (partner_root / "includes").resolve() in builder_cls.get_includes_dirs()
    assert (partner_root / "assertions").resolve() in builder_cls.get_shared_assertion_dirs()


@pytest.mark.usefixtures("purge_partner_modules")
def test_prebuilt_catalog_reused_strict_then_non_strict_restores_entry_point_mounts(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A non-strict resolve lifts the allowlist left on the finder by an earlier strict one."""
    from common.services.module_catalog import ModuleCatalog

    _install_partner_wheel(tmp_path, monkeypatch, callable_ep=True)
    prebuilt = ModuleCatalog.from_workspace_namespaces()
    assert LocalNamespaceFinder.is_mounted("partner_ep")

    ws_strict = WorkspaceResolver.resolve(
        GlobalConfig.model_validate(_ns_cfg([{"name": "cortex"}], [])),
        config_dir=tmp_path,
        module_catalog=prebuilt,
    )
    assert ws_strict.resolution_errors == ()
    assert not LocalNamespaceFinder.is_mounted("partner_ep")

    ws_auto = WorkspaceResolver.resolve(
        GlobalConfig.model_validate(_ns_cfg(None, [_product("p", "partner_ep.x.products.p")])),
        config_dir=tmp_path,
        module_catalog=prebuilt,
    )
    assert LocalNamespaceFinder.is_mounted("partner_ep")
    assert ws_auto.resolution_errors == ()
    assert [m.module_id for m in ws_auto.products] == ["p"]


def test_pathless_namespace_entries_resolve_from_injected_catalog_roots(
    tmp_path: pathlib.Path,
) -> None:
    """Path-less entries use an injected catalog's roots; an explicit path still wins."""
    from common.services.config_loader import ConfigLoader
    from common.services.module_catalog import ModuleCatalog

    hermetic = tmp_path / "hermetic_cortex"
    hermetic_prod = hermetic / "sfdc" / "products" / "accounts"
    _write_flat_product(hermetic_prod, "flat_product", "hermetic_tbl")
    synth = tmp_path / "synth_ns"
    _write_flat_product(synth / "prod", "flat_product", "t")
    catalog = ModuleCatalog([("cortex", hermetic), ("synth_ns", synth)])
    products = [_product("acc", "cortex.sfdc.products.accounts"), _product("s", "synth_ns.prod")]

    ws, errors = ConfigLoader.load_and_resolve_dict(
        _ns_cfg([{"name": "cortex"}, {"name": "synth_ns"}], products),
        config_dir=tmp_path,
        module_catalog=catalog,
    )
    assert errors == []
    assert ws is not None
    assert {m.module_id: m.module_dir for m in ws.products} == {
        "acc": hermetic_prod.resolve(),
        "s": (synth / "prod").resolve(),
    }

    fork_prod = tmp_path / "cortex_fork" / "sfdc" / "products" / "accounts"
    _write_flat_product(fork_prod, "flat_product", "fork_tbl")
    ws_fork, errors_fork = ConfigLoader.load_and_resolve_dict(
        _ns_cfg([{"name": "cortex", "path": str(tmp_path / "cortex_fork")}], products[:1]),
        config_dir=tmp_path,
        module_catalog=catalog,
    )
    assert errors_fork == []
    assert ws_fork is not None
    assert ws_fork.products[0].module_dir == fork_prod.resolve()


def test_resolve_with_context_reconciles_once_and_reports_catalog_errors_once(
    tmp_path: pathlib.Path,
) -> None:
    """A strict ``resolve_with_context`` reconciles the finder once and never repeats errors."""
    from unittest import mock

    from common.errors import CortexConfigError

    cfg = GlobalConfig.model_validate(_ns_cfg([{"name": "cortex"}], []))
    with mock.patch.object(
        LocalNamespaceFinder, "reconcile", wraps=LocalNamespaceFinder.reconcile
    ) as spy:
        ws, _, _ = WorkspaceResolver.resolve_with_context(cfg, config_dir=tmp_path)
    assert ws.resolution_errors == ()
    assert spy.call_count == 1

    with mock.patch.object(
        LocalNamespaceFinder, "reconcile", side_effect=CortexConfigError("boom")
    ):
        ws_err, _, _ = WorkspaceResolver.resolve_with_context(cfg, config_dir=tmp_path)
    assert sum("boom" in e for e in ws_err.resolution_errors) == 1


@pytest.mark.usefixtures("purge_partner_modules")
def test_strict_path_override_does_not_load_the_overridden_entry_point(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A local ``path`` override bypasses a broken entry point without executing it."""
    import logging
    import sys

    from common.utils.namespace_discovery import get_entry_point_load_errors

    _install_partner_wheel(tmp_path, monkeypatch, callable_ep=True, broken=True)
    fork = tmp_path / "local_fork"
    _write_flat_product(fork / "x" / "products" / "p", "flat_product", "p")
    products = [_product("p", "partner_ep.x.products.p")]

    # Control: the path-less entry does load the entry point and surfaces its failure.
    ws_pathless = WorkspaceResolver.resolve(
        GlobalConfig.model_validate(_ns_cfg([{"name": "partner_ep"}], products)),
        config_dir=tmp_path,
    )
    assert any("broken partner wheel" in e for e in ws_pathless.resolution_errors)
    calls_before = sys.modules["partner_pkg"].CALLS
    assert calls_before >= 1

    caplog.clear()
    with caplog.at_level(logging.WARNING):
        ws = WorkspaceResolver.resolve(
            GlobalConfig.model_validate(
                _ns_cfg([{"name": "partner_ep", "path": str(fork)}], products)
            ),
            config_dir=tmp_path,
        )
    assert ws.resolution_errors == ()
    assert [m.module_id for m in ws.products] == ["p"]
    calls_after = sys.modules["partner_pkg"].CALLS
    assert calls_after == calls_before
    assert get_entry_point_load_errors() == {}
    assert "broken partner wheel" not in caplog.text


def test_non_strict_resolve_with_injected_catalog_replaces_stale_fork_override(
    tmp_path: pathlib.Path,
) -> None:
    """A non-strict resolve remounts the injected catalog's roots after a strict fork."""
    from common.services.module_catalog import ModuleCatalog
    from common.services.namespace_import import discover_builtin_namespace_roots

    shipped_cortex = discover_builtin_namespace_roots()["cortex"]
    prebuilt = ModuleCatalog.from_workspace_namespaces()
    fork = tmp_path / "partial_fork"
    _write_flat_product(fork / "sfdc" / "products" / "accounts", "flat_product", "t")

    ws_fork = WorkspaceResolver.resolve(
        GlobalConfig.model_validate(_ns_cfg([{"name": "cortex", "path": str(fork)}], [])),
        config_dir=tmp_path,
        module_catalog=prebuilt,
    )
    assert ws_fork.resolution_errors == ()
    assert LocalNamespaceFinder.get_effective_roots()["cortex"] == (fork.resolve(),)

    auto_cfg = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "datasets": [
                    {"id": "raw", "projectId": "p", "datasetId": "raw"},
                    {"id": "cdc", "projectId": "p", "datasetId": "cdc"},
                ],
                "modules": {
                    "foundations": [
                        {
                            "moduleId": "sfdc",
                            "modulePath": "cortex.sfdc.foundations.sfdc",
                            "dataSourceId": "raw",
                            "dataTargetId": "cdc",
                        }
                    ],
                    "products": [],
                },
            }
        }
    )
    ws_auto = WorkspaceResolver.resolve(auto_cfg, config_dir=tmp_path, module_catalog=prebuilt)
    assert LocalNamespaceFinder.get_effective_roots()["cortex"] == shipped_cortex
    assert ws_auto.resolution_errors == ()
    assert [m.module_id for m in ws_auto.foundations] == ["sfdc"]


def test_non_strict_resolve_mounts_python_builders_of_injected_catalog(
    tmp_path: pathlib.Path,
) -> None:
    """With ``namespaces`` omitted, an injected catalog's own roots are importable."""
    from common.services.module_catalog import ModuleCatalog

    synth = tmp_path / "synth_py_ns"
    (synth / "builders").mkdir(parents=True)
    (synth / "builders" / "b.py").write_text(
        "from common.sdk import FlatProductBuilder\n"
        "class SynthPyBuilder(FlatProductBuilder):\n"
        "    plugin_id = 'synth_py_prod'\n",
        encoding="utf-8",
    )
    _write_flat_product(synth / "prod", "synth_py_prod", "t")
    catalog = ModuleCatalog([("synth_py_ns", synth)])

    ws = WorkspaceResolver.resolve(
        GlobalConfig.model_validate(_ns_cfg(None, [_product("s", "synth_py_ns.prod")])),
        config_dir=tmp_path,
        module_catalog=catalog,
    )
    assert LocalNamespaceFinder.is_mounted("synth_py_ns")
    assert ws.resolution_errors == ()
    assert [m.module_id for m in ws.products] == ["s"]


def test_installed_namespace_reports_broken_addon_entry_point_however_it_is_listed(
    tmp_path: pathlib.Path,
) -> None:
    """A namespace resolved from the installed package reports its entry-point failure.

    Auto-discovery, a path-less entry, and an override with a path-less fallback all consult
    the entry point, so all three must name the broken add-on. Only a pure ``path`` override
    bypasses it.
    """
    import importlib.metadata
    from unittest import mock

    broken = mock.MagicMock(spec=importlib.metadata.EntryPoint)
    broken.name = "cortex"
    broken.value = "cortex_addon_pkg:get_root"
    broken.load.side_effect = RuntimeError("addon wheel is broken")
    orig_eps = importlib.metadata.entry_points

    def eps(*args: object, **kwargs: object) -> object:
        if kwargs.get("group") == "cortex.namespaces":
            return (*orig_eps(*args, **kwargs), broken)  # type: ignore[arg-type]
        return orig_eps(*args, **kwargs)  # type: ignore[arg-type]

    override = tmp_path / "cortex_override"
    _write_flat_product(override / "x" / "products" / "only_override", "flat_product", "t")
    products = [_product("addon", "cortex.sfdc.products.addon_only_module")]
    consulted: list[tuple[str, list[dict[str, str]] | None]] = [
        ("auto-discovery", None),
        ("path-less entry", [{"name": "cortex"}]),
        (
            "override with installed fallback",
            [{"name": "cortex", "path": str(override)}, {"name": "cortex"}],
        ),
    ]

    with mock.patch("importlib.metadata.entry_points", side_effect=eps):
        for label, namespaces in consulted:
            ws, catalog, _ = WorkspaceResolver.resolve_with_context(
                GlobalConfig.model_validate(_ns_cfg(namespaces, products)), config_dir=tmp_path
            )
            assert set(catalog.namespace_errors) == {"cortex"}, label
            assert len(ws.resolution_errors) == 1, (label, ws.resolution_errors)
            assert "addon wheel is broken" in ws.resolution_errors[0], label
            assert "also failed to load" in ws.resolution_errors[0], label

        # A path-less entry is not an override: the finder still serves the shipped package.
        WorkspaceResolver.resolve(
            GlobalConfig.model_validate(_ns_cfg([{"name": "cortex"}], [])), config_dir=tmp_path
        )
        assert LocalNamespaceFinder.get_roots("cortex") == ()

        # A pure path override bypasses the entry point entirely.
        calls_before = broken.load.call_count
        ws_path, catalog_path, _ = WorkspaceResolver.resolve_with_context(
            GlobalConfig.model_validate(
                _ns_cfg(
                    [{"name": "cortex", "path": str(override)}],
                    [_product("o", "cortex.x.products.only_override")],
                )
            ),
            config_dir=tmp_path,
        )
        assert ws_path.resolution_errors == ()
        assert dict(catalog_path.namespace_errors) == {}
        assert broken.load.call_count == calls_before


def test_reused_catalog_keeps_installed_namespaces_installed(tmp_path: pathlib.Path) -> None:
    """Reusing a catalog does not turn its installed namespaces into path overrides.

    A namespace the catalog resolved from the installed package keeps following package
    discovery when the catalog is injected into a later resolve, with or without an
    allowlist: the finder records no override and a broken add-on is still reported.
    """
    import importlib.metadata
    from unittest import mock

    auto_cfg = GlobalConfig.model_validate(_ns_cfg(None, []))
    _, healthy_catalog, _ = WorkspaceResolver.resolve_with_context(auto_cfg, config_dir=tmp_path)
    assert LocalNamespaceFinder.has_active_overrides() is False

    # Without an allowlist the finder is left exactly as a fresh resolve leaves it.
    _, reused, _ = WorkspaceResolver.resolve_with_context(
        auto_cfg, config_dir=tmp_path, module_catalog=healthy_catalog
    )
    assert reused is healthy_catalog
    assert LocalNamespaceFinder.has_active_overrides() is False

    broken = mock.MagicMock(spec=importlib.metadata.EntryPoint)
    broken.name = "cortex"
    broken.value = "cortex_addon_pkg:get_root"
    broken.load.side_effect = RuntimeError("addon wheel is broken")
    orig_eps = importlib.metadata.entry_points

    def eps(*args: object, **kwargs: object) -> object:
        if kwargs.get("group") == "cortex.namespaces":
            return (*orig_eps(*args, **kwargs), broken)  # type: ignore[arg-type]
        return orig_eps(*args, **kwargs)  # type: ignore[arg-type]

    products = [_product("addon", "cortex.sfdc.products.addon_only_module")]
    with mock.patch("importlib.metadata.entry_points", side_effect=eps):
        _, prebuilt, _ = WorkspaceResolver.resolve_with_context(
            GlobalConfig.model_validate(_ns_cfg(None, products)), config_dir=tmp_path
        )
        assert set(prebuilt.namespace_errors) == {"cortex"}

        # A path-less entry served from the reused catalog still consults the entry point.
        calls_before = broken.load.call_count
        ws, scoped, _ = WorkspaceResolver.resolve_with_context(
            GlobalConfig.model_validate(_ns_cfg([{"name": "cortex"}], products)),
            config_dir=tmp_path,
            module_catalog=prebuilt,
        )
        assert broken.load.call_count > calls_before
        assert set(scoped.namespace_errors) == {"cortex"}
        assert len(ws.resolution_errors) == 1, ws.resolution_errors
        assert "also failed to load" in ws.resolution_errors[0]
        assert "addon wheel is broken" in ws.resolution_errors[0]

        # The scoped catalog can be reused in turn and keeps answering the same way.
        ws_again, scoped_again, _ = WorkspaceResolver.resolve_with_context(
            GlobalConfig.model_validate(_ns_cfg([{"name": "cortex"}], products)),
            config_dir=tmp_path,
            module_catalog=scoped,
        )
        assert set(scoped_again.namespace_errors) == {"cortex"}
        assert ws_again.resolution_errors == ws.resolution_errors


@pytest.mark.usefixtures("purge_partner_modules")
def test_catalog_from_strict_resolve_answers_for_the_current_non_strict_resolve(
    tmp_path: pathlib.Path,
) -> None:
    """An injected catalog never carries an earlier resolve's allowlist into a new resolve."""
    from common.services.module_catalog import ModuleCatalog

    ext = tmp_path / "acme_ext"
    (ext / "builders").mkdir(parents=True)
    (ext / "builders" / "ab.py").write_text(
        "from cortex.builders.sfdc_product_builder import SfdcProductBuilder\n"
        "class AcmeOnCortexBuilder(SfdcProductBuilder):\n"
        "    plugin_id = 'acme_on_cortex'\n",
        encoding="utf-8",
    )
    _write_flat_product(ext / "x" / "products" / "q", "acme_on_cortex", "q")
    products = [_product("q", "acme_ext.x.products.q")]
    local = {"name": "acme_ext", "path": str(ext)}

    # The strict resolve rejects the builder: it inherits from unlisted 'cortex'.
    ws_strict, strict_catalog, _ = WorkspaceResolver.resolve_with_context(
        GlobalConfig.model_validate(_ns_cfg([local], products)), config_dir=tmp_path
    )
    assert any("inherits from namespace(s) 'cortex'" in e for e in ws_strict.resolution_errors)
    assert strict_catalog.namespace_resolution is not None
    assert strict_catalog.namespace_resolution.strict_allowlist is True

    # Reused for a config without 'data.namespaces', the catalog answers for that resolve.
    cfg_auto = GlobalConfig.model_validate(_ns_cfg(None, products))
    ws_auto, auto_catalog, _ = WorkspaceResolver.resolve_with_context(
        cfg_auto, config_dir=tmp_path, module_catalog=strict_catalog
    )
    assert ws_auto.resolution_errors == ()
    assert [m.module_id for m in ws_auto.products] == ["q"]
    assert auto_catalog is not strict_catalog
    assert auto_catalog.namespace_resolution is not None
    assert auto_catalog.namespace_resolution.strict_allowlist is False
    assert auto_catalog.blueprints == strict_catalog.blueprints
    # The injected catalog itself is left untouched.
    assert strict_catalog.namespace_resolution.strict_allowlist is True

    # The returned view can be reused in turn: 'acme_ext' stays pinned to its local path.
    ws_again, _, _ = WorkspaceResolver.resolve_with_context(
        cfg_auto, config_dir=tmp_path, module_catalog=auto_catalog
    )
    assert ws_again.resolution_errors == ()
    assert LocalNamespaceFinder.get_roots("acme_ext") == (ext.resolve(),)

    # A module the injected catalog does not index is reported as unknown, not as "unlisted":
    # the config being resolved has no allowlist to list it in.
    ws_missing = WorkspaceResolver.resolve(
        GlobalConfig.model_validate(
            _ns_cfg(None, [_product("a", "cortex.sfdc.products.accounts")])
        ),
        config_dir=tmp_path,
        module_catalog=strict_catalog,
    )
    assert len(ws_missing.resolution_errors) == 1
    assert "invalid or undiscoverable type" in ws_missing.resolution_errors[0]
    assert "data.namespaces" not in ws_missing.resolution_errors[0]

    # A catalog that never saw a strict resolve is returned as is.
    plain = ModuleCatalog([("acme_ext", ext)])
    _, same_catalog, _ = WorkspaceResolver.resolve_with_context(
        cfg_auto, config_dir=tmp_path, module_catalog=plain
    )
    assert same_catalog is plain


def test_cortex_7_0_namespace_config_shapes_under_the_strict_allowlist() -> None:
    """Pins how 7.0-era ``data.namespaces`` shapes behave now that the list is an allowlist.

    In 7.0 the list only added or overrode namespaces and unlisted built-ins stayed available.
    Two 7.0 shapes therefore fail in 7.1 by design, each with a single actionable error and no
    derived noise; the 7.0 ``config.yaml.example`` shape keeps working with a deprecation.
    """
    from common.services.config_loader import ConfigLoader

    repo_root = pathlib.Path(__file__).resolve().parents[3]
    erp = {
        "moduleId": "erp",
        "modulePath": "cortex.sap.foundations.sap",
        "dataSourceId": "raw",
        "dataTargetId": "cdc",
        "moduleSettings": {"sapVersion": "s4", "mandt": "100"},
    }
    master_data = {
        "moduleId": "sap_cortex_v6_compatibility_master_data",
        "modulePath": "cortex_v6_compatibility.sap.products.master_data",
        "dataTargetId": "prod",
        "dependencyBindings": {"sapModule": "erp"},
        "moduleSettings": {"targetCurrencies": ["USD"], "rateType": "M", "languages": ["E"]},
    }

    def _load(namespaces: list[dict[str, str]], config_dir: pathlib.Path) -> list[str]:
        _, errors = ConfigLoader.load_and_resolve_dict(
            {
                "data": {
                    "bigQueryLocation": "US",
                    "namespaces": namespaces,
                    "datasets": [
                        {"id": "raw", "projectId": "p", "datasetId": "raw"},
                        {"id": "cdc", "projectId": "p", "datasetId": "cdc"},
                        {"id": "prod", "projectId": "p", "datasetId": "d"},
                    ],
                    "modules": {"foundations": [erp], "products": [master_data]},
                }
            },
            config_dir=config_dir,
        )
        return errors

    unlisted_cortex = (
        "Module 'erp' has invalid or undiscoverable type 'cortex.sap.foundations.sap': "
        "namespace 'cortex' is installed but not listed in 'data.namespaces'. "
        "Add '- name: cortex' under 'data.namespaces' in config.yaml."
    )

    # 1. The 7.0 cortex_v6_compatibility README listed only the compatibility namespace. The
    #    product bound to the unresolved 'erp' foundation adds no derived variant error.
    with pytest.warns(DeprecationWarning, match="redundant for built-in namespace"):
        readme_errors = _load(
            [
                {
                    "name": "cortex_v6_compatibility",
                    "path": "src/data_modules/cortex_v6_compatibility",
                }
            ],
            repo_root,
        )
    assert readme_errors == [unlisted_cortex]

    # 2. 'namespaces: []' meant "no overrides" in 7.0; it is now an empty allowlist.
    empty_errors = _load([], repo_root)
    assert unlisted_cortex in empty_errors
    assert not any("requires an active" in e for e in empty_errors)

    # 3. The 7.0 config.yaml.example shape (every built-in listed with its path) still resolves.
    with pytest.warns(DeprecationWarning, match="redundant for built-in namespace"):
        example_errors = _load(
            [
                {"name": "cortex", "path": "../src/data_modules/cortex"},
                {"name": "cortex_samples", "path": "../src/data_modules/cortex_samples"},
                {
                    "name": "cortex_v6_compatibility",
                    "path": "../src/data_modules/cortex_v6_compatibility",
                },
            ],
            repo_root / "config",
        )
    assert example_errors == []


def test_workspace_resolver_retains_upstream_foundation_table_from_rls_ref(
    tmp_path: pathlib.Path,
) -> None:
    """RLS ${ref(...)} predicates retain referenced foundation tables in required_tables."""

    class _SimpleFoundationSettings(pydantic.BaseModel):
        common: list[dict[str, dict[str, str]]] = []

        def get_table_items(self, version: str | None = None) -> list[object]:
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
            names = {str(item["target"]["tableName"]) for item in self.common}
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

    ns_root = tmp_path / "rls_ns"
    _write_yaml(
        ns_root / "foundations" / "sap_fnd" / "manifest.yaml",
        {"category": "foundation", "builder": "noop_fnd"},
    )
    _write_yaml(
        ns_root / "foundations" / "sap_fnd" / "table_settings.default.yaml",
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
                    "source": {"tableName": "z_3arg", "sapTableName": "Z_3ARG"},
                    "target": {"tableName": "z_3arg"},
                },
                {
                    "source": {"tableName": "unused_tbl", "sapTableName": "UNUSED"},
                    "target": {"tableName": "unused_tbl"},
                },
            ]
        },
    )
    _write_yaml(
        ns_root / "products" / "orders_prod" / "manifest.yaml",
        {
            "category": "source_aligned_product",
            "builder": "flat_product",
            "dependencies": {
                "sap_foundation": {
                    "modulePath": "rls_ns.foundations.sap_fnd",
                    "tables": ["vbak"],
                }
            },
        },
    )
    _write_yaml(
        ns_root / "products" / "orders_prod" / "table_settings.default.yaml",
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
                                '${ref("sap_foundation", "usr02")}) '
                                "AND WERKS IN (SELECT werks FROM "
                                '${ref("tgt-proj", "sap_cdc", "z_3arg")})'
                            ),
                            "grantees": ["group:sales@example.com"],
                        }
                    ]
                },
            }
        },
    )

    cfg = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [{"name": "rls_ns", "path": str(ns_root)}],
                "security": {"enabled": True},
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
                            "modulePath": "rls_ns.foundations.sap_fnd",
                            "dataSourceId": "raw",
                            "dataTargetId": "cdc",
                        }
                    ],
                    "products": [
                        {
                            "enabled": True,
                            "moduleId": "test_product",
                            "modulePath": "rls_ns.products.orders_prod",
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
    f_node = next(f for f in ws.foundations if f.module_id == "test_foundation")
    assert f_node.required_tables == frozenset({"vbak", "usr02", "z_3arg"})


def test_workspace_resolver_retains_self_siblings_pruning_scope_and_non_manifest_rls_binding(
    tmp_path: pathlib.Path,
) -> None:
    """Foundation Tier 3 self-siblings follow retained tables; non-manifest bindings retain refs."""

    class _SimpleFoundationItem(BaseFoundationTableItem[BaseFoundationTarget]):
        source: dict[str, object]

        @property
        def resolved_source_table_name(self) -> str:
            return str(self.source["tableName"])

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
            names = {
                (item.target.table_name if item.target else None) or item.resolved_source_table_name
                for item in self.common
            }
            return {n.lower() for n in names} if lowercase else names

    class _NoopFoundationBuilder(FoundationBuilder):
        plugin_id = "noop_fnd2"
        table_settings_schema = _SimpleFoundationSettings

        def prepare_metadata(self, node, tables_to_process, ctx, **kwargs):
            del node, tables_to_process, ctx, kwargs
            return None

        def render_table_js(self, **kwargs):
            del kwargs
            return ""

    ns_root = tmp_path / "rls_ns2"
    _write_yaml(
        ns_root / "foundations" / "sap_fnd" / "manifest.yaml",
        {"category": "foundation", "builder": "noop_fnd2"},
    )
    _write_yaml(
        ns_root / "foundations" / "sap_fnd" / "table_settings.default.yaml",
        {
            "common": [
                {
                    "source": {"tableName": "vbak"},
                    "target": {
                        "tableName": "vbak",
                        "security": {
                            "rowAccessPolicies": [
                                {
                                    "name": "self_sib",
                                    "grantees": ["group:g@example.com"],
                                    "filterPredicate": (
                                        "vkorg IN (SELECT vkorg FROM ${ref('cdc', 'z_auth')}) "
                                        "AND werks IN (SELECT werks FROM "
                                        "${ref('tgt-proj', 'sap_cdc', 'z_3arg_auth')})"
                                    ),
                                }
                            ]
                        },
                    },
                },
                {"source": {"tableName": "z_auth"}, "target": {"tableName": "z_auth"}},
                {"source": {"tableName": "z_3arg_auth"}, "target": {"tableName": "z_3arg_auth"}},
                {
                    "source": {"tableName": "pruned_tbl"},
                    "target": {
                        "tableName": "pruned_tbl",
                        "security": {
                            "rowAccessPolicies": [
                                {
                                    "name": "pruned_sib",
                                    "grantees": ["group:g@example.com"],
                                    "filterPredicate": (
                                        "kunnr IN (SELECT kunnr FROM "
                                        "${ref('cdc', 'pruned_only_sib')})"
                                    ),
                                }
                            ]
                        },
                    },
                },
                {
                    "source": {"tableName": "pruned_only_sib"},
                    "target": {"tableName": "pruned_only_sib"},
                },
                {
                    "deployAlways": True,
                    "source": {"tableName": "always_tbl"},
                    "target": {
                        "tableName": "always_tbl",
                        "security": {
                            "rowAccessPolicies": [
                                {
                                    "name": "always_sib",
                                    "grantees": ["group:g@example.com"],
                                    "filterPredicate": (
                                        "mandt IN (SELECT mandt FROM ${ref('cdc', 'always_auth')})"
                                    ),
                                }
                            ]
                        },
                    },
                },
                {
                    "source": {"tableName": "always_auth"},
                    "target": {"tableName": "always_auth"},
                },
            ]
        },
    )
    _write_yaml(
        ns_root / "foundations" / "ent_fnd" / "manifest.yaml",
        {"category": "foundation", "builder": "noop_fnd2"},
    )
    _write_yaml(
        ns_root / "foundations" / "ent_fnd" / "table_settings.default.yaml",
        {
            "common": [
                {"source": {"tableName": "org_map"}, "target": {"tableName": "org_map"}},
                {"source": {"tableName": "unused_ent"}, "target": {"tableName": "unused_ent"}},
            ]
        },
    )
    _write_yaml(
        ns_root / "products" / "orders_prod" / "manifest.yaml",
        {
            "category": "source_aligned_product",
            "builder": "flat_product",
            "dependencies": {
                "sap_foundation": {
                    "modulePath": "rls_ns2.foundations.sap_fnd",
                    "tables": ["vbak"],
                }
            },
        },
    )
    (ns_root / "products" / "orders_prod" / "definitions").mkdir(parents=True, exist_ok=True)
    (ns_root / "products" / "orders_prod" / "definitions" / "orders.sqlx").write_text(
        'config { type: "table" }\nSELECT 1', encoding="utf-8"
    )
    (ns_root / "products" / "orders_prod" / "definitions" / "orders_view.sqlx").write_text(
        'config { type: "view" }\nSELECT 1', encoding="utf-8"
    )
    _write_yaml(
        ns_root / "products" / "orders_prod" / "table_settings.default.yaml",
        {
            "orders": {
                "enabled": True,
                "materializationType": "table",
                "security": {
                    "rowAccessPolicies": [
                        {
                            "name": "auth_filter",
                            "filterPredicate": (
                                'vkorg IN (SELECT vkorg FROM ${ref("entitlement_fnd", "org_map")})'
                            ),
                            "grantees": ["group:sales@example.com"],
                        }
                    ]
                },
            },
            "orders_view": {"enabled": True, "materializationType": "view"},
        },
    )

    cfg = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [{"name": "rls_ns2", "path": str(ns_root)}],
                "security": {"enabled": True},
                "datasets": [
                    {"id": "raw", "projectId": "raw-proj", "datasetId": "sap_raw"},
                    {"id": "cdc", "projectId": "tgt-proj", "datasetId": "sap_cdc"},
                    {"id": "ent", "projectId": "tgt-proj", "datasetId": "ent_ds"},
                    {"id": "prod", "projectId": "tgt-proj", "datasetId": "sap_rep"},
                ],
                "modules": {
                    "foundation": [
                        {
                            "enabled": True,
                            "moduleId": "sap_fnd",
                            "modulePath": "rls_ns2.foundations.sap_fnd",
                            "dataSourceId": "raw",
                            "dataTargetId": "cdc",
                        },
                        {
                            "enabled": True,
                            "moduleId": "ent_fnd",
                            "modulePath": "rls_ns2.foundations.ent_fnd",
                            "dataSourceId": "raw",
                            "dataTargetId": "ent",
                        },
                    ],
                    "products": [
                        {
                            "enabled": True,
                            "moduleId": "orders_prod",
                            "modulePath": "rls_ns2.products.orders_prod",
                            "dataTargetId": "prod",
                            "dependencyBindings": {
                                "sap_foundation": "sap_fnd",
                                "entitlement_fnd": "ent_fnd",
                            },
                        }
                    ],
                },
            }
        }
    )

    overrides = PluginOverrides(builders=MappingProxyType({"noop_fnd2": _NoopFoundationBuilder}))
    ws = WorkspaceResolver.resolve(cfg, config_dir=tmp_path, plugins=overrides)
    assert not ws.resolution_errors, f"Unexpected errors: {ws.resolution_errors}"
    sap_f = next(f for f in ws.foundations if f.module_id == "sap_fnd")
    ent_f = next(f for f in ws.foundations if f.module_id == "ent_fnd")
    p_mod = next(p for p in ws.products if p.module_id == "orders_prod")
    # 'pruned_tbl' was pruned, so 'pruned_only_sib' is NOT pulled in;
    # 'always_tbl' has deployAlways=True so 'always_tbl' and RLS ref 'always_auth' ARE retained!
    assert sap_f.required_tables == frozenset(
        {"vbak", "z_auth", "z_3arg_auth", "always_tbl", "always_auth"}
    )
    # Non-manifest dependencyBinding 'entitlement_fnd' records security_upstream_refs on product
    # while unpruned standalone foundation keeps required_tables=None
    assert ent_f.required_tables is None
    assert p_mod.security_upstream_refs == {"entitlement_fnd": ("org_map",)}
    # .sqlx view keeps "view" instead of defaulting to "incremental"
    assert p_mod.table_materializations["orders_view"] == "view"
    assert p_mod.table_materializations["orders"] == "table"


def test_workspace_resolver_validates_security_semantics(tmp_path: pathlib.Path) -> None:
    """VIEW + explicit security and invalid policyTag aliases are reported at resolution."""
    ns_root = tmp_path / "sem_ns"
    _write_yaml(
        ns_root / "products" / "p_sec" / "manifest.yaml",
        {"category": "consumption_product", "builder": "flat_product"},
    )
    (ns_root / "products" / "p_sec" / "definitions").mkdir(parents=True, exist_ok=True)
    (ns_root / "products" / "p_sec" / "definitions" / "my_view.sqlx").write_text(
        'config { type: "view" }\nSELECT 1', encoding="utf-8"
    )
    (ns_root / "products" / "p_sec" / "definitions" / "missing_mt.sqlx").write_text(
        "SELECT 1", encoding="utf-8"
    )
    (ns_root / "products" / "p_sec" / "definitions" / "unlisted_def.sqlx").write_text(
        "SELECT 1", encoding="utf-8"
    )
    _write_yaml(
        ns_root / "products" / "p_sec" / "table_settings.default.yaml",
        {
            "my_view": {
                "enabled": True,
                "materializationType": "view",
                "security": {
                    "rowAccessPolicies": [
                        {
                            "name": "bad_view_rls",
                            "grantees": ["group:g@example.com"],
                            "filterPredicate": "TRUE",
                        }
                    ]
                },
            },
            "missing_mt": {
                "enabled": True,
                "security": {
                    "columnTags": {"col_a": {"policyTag": "valid_tag"}},
                },
            },
            "no_file_declared_mt": {
                "enabled": True,
                "materializationType": "table",
                "security": {
                    "columnTags": {"col_a": {"policyTag": "valid_tag"}},
                },
            },
            "no_file_undeclared_mt": {
                "enabled": True,
            },
        },
    )
    cfg = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [{"name": "sem_ns", "path": str(ns_root)}],
                "security": {
                    "enabled": True,
                    "policyTags": {
                        "valid_tag": "projects/p/locations/us/taxonomies/1/policyTags/2"
                    },
                    "domainRules": [
                        {
                            "name": "t2_rule",
                            "moduleIds": ["p1"],
                            "columnTags": [
                                {
                                    "matchExact": ["col_a"],
                                    "policyTag": "valid_tag",
                                }
                            ],
                        }
                    ],
                },
                "datasets": [{"id": "tgt", "projectId": "p", "datasetId": "ds"}],
                "modules": {
                    "products": [
                        {
                            "moduleId": "p1",
                            "modulePath": "sem_ns.products.p_sec",
                            "dataTargetId": "tgt",
                        }
                    ]
                },
            }
        }
    )
    ws = WorkspaceResolver.resolve(cfg, config_dir=tmp_path)
    assert any(
        "cannot declare explicit Row- or Column-Level Security" in e for e in ws.resolution_errors
    )
    assert any(
        "Materialization type for table 'missing_mt' in module 'p1' is not declared" in e
        for e in ws.resolution_errors
    )
    assert any(
        "Materialization type for table 'unlisted_def' in module 'p1' is not declared" in e
        for e in ws.resolution_errors
    )
    assert not any("no_file_declared_mt" in e for e in ws.resolution_errors)
    assert not any("no_file_undeclared_mt" in e for e in ws.resolution_errors)


def test_product_override_key_resolver_matches_merge_semantics() -> None:
    """_ProductOverrideKeyResolver resolves exact, alias, disabled, and stem keys identically."""
    from common.schemas.enums import MaterializationType
    from common.schemas.table_settings_schema import (
        ProductTableItem,
        _ProductOverrideKeyResolver,
        merge_product_table_maps,
    )

    default_map = {
        "orders": ProductTableItem.model_validate({"enabled": True, "tableName": "Orders"}),
        "legacy_ap": ProductTableItem.model_validate(
            {"enabled": False, "tableName": "AccountsPayable"}
        ),
        "orders_a": ProductTableItem.model_validate({"enabled": True, "tableName": "SharedOut"}),
        "orders_b": ProductTableItem.model_validate({"enabled": True, "tableName": "SharedOut"}),
        "case_tbl": ProductTableItem.model_validate({"enabled": True}),
    }
    override_map = {
        "orders": ProductTableItem.model_validate({"materializationType": "table"}),
        "AccountsPayable": ProductTableItem.model_validate(
            {"enabled": True, "materializationType": "table"}
        ),
        "SharedOut": ProductTableItem.model_validate({"enabled": False}),
        "CASE_TBL": ProductTableItem.model_validate({"materializationType": "view"}),
        "new_stem": ProductTableItem.model_validate({"enabled": True}),
    }
    known_stems = {"orders", "legacy_ap", "AccountsPayable", "orders_a", "orders_b", "new_stem"}

    resolver = _ProductOverrideKeyResolver(
        default_map,
        {k.lower() for k in override_map},
        known_stems=known_stems,
    )
    merged = merge_product_table_maps(default_map, override_map, known_stems=known_stems)

    assert resolver.resolve("orders") == "orders"
    assert merged["orders"].materialization_type == MaterializationType.TABLE
    # Stem short-circuit + disabled default protection
    assert resolver.resolve("AccountsPayable") is None
    assert merged["legacy_ap"].enabled is False
    # Ambiguous alias invalidation
    assert resolver.resolve("SharedOut") is None
    assert merged["orders_a"].enabled is True
    # Case-insensitive key lookup
    assert resolver.resolve("CASE_TBL") == "case_tbl"
    assert merged["case_tbl"].materialization_type == MaterializationType.VIEW
    # Unmatched custom key
    assert resolver.resolve("new_stem") is None


def test_diff_product_table_maps_and_is_full_copy_override() -> None:
    """diff_product_table_maps detects full copies and materialization overrides accurately."""
    from common.schemas.enums import MaterializationType
    from common.schemas.table_settings_schema import (
        ProductTableItem,
        diff_product_table_maps,
        is_full_copy_override,
    )

    assert not is_full_copy_override(
        matched_table_count=0,
        default_table_count=0,
        identical_field_count=0,
        differing_field_count=0,
    )
    assert not is_full_copy_override(
        matched_table_count=1,
        default_table_count=1,
        identical_field_count=1,
        differing_field_count=0,
    )
    assert is_full_copy_override(
        matched_table_count=1,
        default_table_count=1,
        identical_field_count=2,
        differing_field_count=1,
    )
    assert not is_full_copy_override(
        matched_table_count=1,
        default_table_count=1,
        identical_field_count=2,
        differing_field_count=2,
    )
    assert is_full_copy_override(
        matched_table_count=1,
        default_table_count=1,
        identical_field_count=3,
        differing_field_count=1,
    )
    assert not is_full_copy_override(
        matched_table_count=1,
        default_table_count=1,
        identical_field_count=3,
        differing_field_count=2,
    )
    assert not is_full_copy_override(
        matched_table_count=3,
        default_table_count=3,
        identical_field_count=4,
        differing_field_count=3,
    )
    assert not is_full_copy_override(
        matched_table_count=3,
        default_table_count=7,
        identical_field_count=6,
        differing_field_count=0,
    )
    assert is_full_copy_override(
        matched_table_count=4,
        default_table_count=7,
        identical_field_count=8,
        differing_field_count=1,
    )
    assert is_full_copy_override(
        matched_table_count=7,
        default_table_count=7,
        identical_field_count=16,
        differing_field_count=9,
    )
    assert is_full_copy_override(
        matched_table_count=9,
        default_table_count=10,
        identical_field_count=2,
        differing_field_count=7,
    )
    assert is_full_copy_override(
        matched_table_count=14,
        default_table_count=33,
        identical_field_count=14,
        differing_field_count=0,
    )

    default_map = {
        f"tbl_{i}": ProductTableItem.model_validate(
            {
                "materializationType": "table" if i == 0 else "incremental",
                "dataformTags": ["domain", "hourly"],
                "bigQueryLabels": [{"key": "lob", "value": "sales"}],
            }
        )
        for i in range(5)
    }
    full_copy_override = {
        f"tbl_{i}": ProductTableItem.model_validate(
            {
                "materializationType": "incremental",
                "dataformTags": ["hourly", "domain"] if i != 1 else ["monthly", "domain"],
                "bigQueryLabels": [{"key": "lob", "value": "sales"}],
            }
        )
        for i in range(3)
    }
    summary = diff_product_table_maps(default_map, full_copy_override)
    assert summary.looks_like_full_copy is True
    assert summary.matched_table_count == 3
    assert summary.default_table_count == 5
    assert summary.identical_field_count == 7
    assert summary.differing_field_count == 2
    assert len(summary.materialization_overrides) == 1
    assert summary.materialization_overrides[0].table_key == "tbl_0"
    assert summary.materialization_overrides[0].default_type == MaterializationType.TABLE
    assert summary.materialization_overrides[0].override_type == MaterializationType.INCREMENTAL
    assert summary.changed_fields_by_table == {
        "tbl_0": ("materializationType",),
        "tbl_1": ("dataformTags",),
    }

    # Explicit default_materialization_type=TABLE when default item omits materializationType.
    bare_default = {"tbl_0": ProductTableItem.model_validate({})}
    inc_override = {
        "tbl_0": ProductTableItem.model_validate({"materializationType": "incremental"})
    }
    gen_summary = diff_product_table_maps(
        bare_default,
        inc_override,
        default_materialization_type=MaterializationType.TABLE,
    )
    assert len(gen_summary.materialization_overrides) == 1
    assert gen_summary.materialization_overrides[0].default_type == MaterializationType.TABLE


def test_diff_foundation_table_items_edge_cases() -> None:
    """Covers dropped assertions, explicit opt-outs, disabled rules, tag drift, and SFDC aliases."""
    from cortex.schemas.sfdc_schemas import SfdcFoundationTableSettings

    from common.schemas.table_settings_schema import diff_foundation_table_items

    default_items = SfdcFoundationTableSettings.model_validate(
        [
            {
                "source": {"tableName": "header_tbl"},
                "target": {
                    "tableName": "header_tbl",
                    "dataformTags": ["erp", "daily"],
                    "assertions": {
                        "enabled": True,
                        "standardRules": [{"ruleType": "non_null", "columns": ["id"]}],
                    },
                },
            },
            {
                "source": {"tableName": "opt_out_tbl"},
                "target": {
                    "tableName": "opt_out_tbl",
                    "dataformTags": [],
                    "assertions": {
                        "enabled": True,
                        "standardRules": [{"ruleType": "non_null", "columns": ["id"]}],
                    },
                },
            },
            {
                "source": {"tableName": "disabled_rule_tbl"},
                "target": {
                    "tableName": "disabled_rule_tbl",
                    "assertions": {
                        "enabled": True,
                        "customRules": [
                            {
                                "name": "r_off",
                                "enabled": False,
                                "sqlExpression": "SELECT 1 WHERE FALSE",
                            }
                        ],
                    },
                },
            },
            {
                "source": {"tableName": "new_release_tbl"},
                "target": {"tableName": "new_release_tbl"},
            },
        ]
    ).get_table_items()
    custom_items = SfdcFoundationTableSettings.model_validate(
        [
            {
                "source": {"tableName": "header_tbl"},
                "target": {
                    "tableName": "header_tbl",
                    "dataformTags": ["erp", "yearly"],
                },
            },
            {
                "source": {"tableName": "opt_out_tbl"},
                "target": {
                    "tableName": "opt_out_tbl",
                    "dataformTags": ["custom_only"],
                    "assertions": {"enabled": False},
                },
            },
            {
                "source": {"tableName": "disabled_rule_tbl"},
                "target": {"tableName": "disabled_rule_tbl"},
            },
        ]
    ).get_table_items()

    summary = diff_foundation_table_items(default_items, custom_items)
    assert summary.dropped_assertion_tables == ("header_tbl",)
    assert len(summary.changed_tag_tables) == 1
    assert summary.changed_tag_tables[0].table_name == "header_tbl"
    assert summary.changed_tag_tables[0].default_tags == ("daily", "erp")
    assert summary.changed_tag_tables[0].custom_tags == ("erp", "yearly")
    assert summary.omitted_default_tables == ("new_release_tbl",)

    # SFDC PascalCase / acronym matching produces 0 false missing tables.
    sfdc_raw = [
        {"source": {"tableName": name}}
        for name in (
            "CampaignMember",
            "Account_Custom",
            "My_Custom_Object__c",
            "AccountID",
            "HTTPRequest",
        )
    ]
    sfdc_def = SfdcFoundationTableSettings.model_validate(sfdc_raw).get_table_items()
    sfdc_cust = SfdcFoundationTableSettings.model_validate(
        [
            {"source": {"tableName": "CampaignMember"}, "target": {"tableName": "campaign_member"}},
            {"source": {"sfdcTableName": "Account_Custom", "tableName": "Account_Custom"}},
            {"source": {"tableName": "My_Custom_Object__c"}},
            {"source": {"tableName": "AccountID"}},
            {"source": {"tableName": "HTTPRequest"}},
        ]
    ).get_table_items()
    sfdc_summary = diff_foundation_table_items(sfdc_def, sfdc_cust)
    assert sfdc_summary.omitted_default_tables == ()

    # Custom Plugin SDK foundation items without standard target/assertion attributes skip cleanly.
    class _CustomSdkItem:
        def __init__(self, feed_code: str) -> None:
            self.feed_code = feed_code

    sdk_summary = diff_foundation_table_items(
        [_CustomSdkItem("FEED_A")],
        [_CustomSdkItem("FEED_B")],
    )
    assert sdk_summary.default_table_count == 1
    assert sdk_summary.custom_table_count == 1
    assert sdk_summary.dropped_assertion_tables == ()
    assert sdk_summary.changed_tag_tables == ()
    assert sdk_summary.omitted_default_tables == ()


def test_workspace_resolver_product_override_warnings_and_clean_sparse(
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Product warnings fire on full copies and table/view->incremental overrides."""
    ns_root = tmp_path / "prod_warn_ns"
    mod_dir = ns_root / "fin" / "products" / "orders_p"
    (mod_dir / "definitions").mkdir(parents=True)
    for stem in ("t1", "v1", "t2", "t3", "t4", "t5", "t6", "t7"):
        (mod_dir / "definitions" / f"{stem}.js").write_text("// stub\n", encoding="utf-8")
    _write_yaml(
        mod_dir / "manifest.yaml",
        {"category": "consumption_product", "builder": "flat_product"},
    )
    _write_yaml(
        mod_dir / "table_settings.default.yaml",
        {
            "t1": {"materializationType": "table", "dataformTags": ["hourly"]},
            "v1": {"materializationType": "view", "dataformTags": ["hourly"]},
            **{
                f"t{i}": {
                    "materializationType": "incremental",
                    "dataformTags": ["hourly"],
                    "bigQueryLabels": [{"key": "lob", "value": "fin"}],
                }
                for i in range(2, 8)
            },
        },
    )

    def _resolve_with_override(
        override_payload: dict[str, object], *, enabled: bool = True
    ) -> list[tuple[str, str]]:
        cfg = GlobalConfig.model_validate(
            {
                "data": {
                    "bigQueryLocation": "US",
                    "namespaces": [{"name": "prod_warn_ns", "path": str(ns_root)}],
                    "datasets": [{"id": "tgt", "projectId": "p", "datasetId": "ds"}],
                    "modules": {
                        "foundation": [],
                        "products": [
                            {
                                "enabled": enabled,
                                "moduleId": "orders_mod",
                                "modulePath": "prod_warn_ns.fin.products.orders_p",
                                "dataTargetId": "tgt",
                                "inlineTableSettings": override_payload,
                            }
                        ],
                    },
                }
            }
        )
        caplog.clear()
        with caplog.at_level("INFO", logger="common.services.workspace_resolver"):
            ws = WorkspaceResolver.resolve(cfg, config_dir=tmp_path)
        assert ws.resolution_errors == ()
        return [
            (rec.levelname, rec.getMessage())
            for rec in caplog.records
            if rec.name == "common.services.workspace_resolver"
        ]

    # Full-copy override (5 of 8 tables) with stale tag and table->incremental on t1.
    copy_payload = {
        "t1": {"materializationType": "incremental", "dataformTags": ["hourly"]},
        **{
            f"t{i}": {
                "materializationType": "incremental",
                "dataformTags": ["monthly" if i == 2 else "hourly"],
                "bigQueryLabels": [{"key": "lob", "value": "fin"}],
            }
            for i in range(2, 6)
        },
    }
    copy_logs = _resolve_with_override(copy_payload)
    copy_warnings = [msg for lvl, msg in copy_logs if lvl == "WARNING"]
    assert any(
        "overrides materializationType on 't1' from default 'table' to 'incremental', "
        "which will fail Dataform compilation" in m
        for m in copy_warnings
    )
    assert any(
        "repeats 5/8 default product entries" in m and "t2 (dataformTags)" in m
        for m in copy_warnings
    )

    # Sparse view->incremental override warns clearly without full-copy noise.
    view_inc_logs = _resolve_with_override({"v1": {"materializationType": "incremental"}})
    view_inc_warnings = [msg for lvl, msg in view_inc_logs if lvl == "WARNING"]
    assert len(view_inc_warnings) == 1
    assert (
        "overrides materializationType on 'v1' from default 'view' to 'incremental', "
        "which will fail Dataform compilation" in view_inc_warnings[0]
    )

    # Intentional sparse override emits zero WARNINGs and one INFO summary.
    sparse_logs = _resolve_with_override(
        {
            "t2": {"materializationType": "view", "dataformTags": ["daily"]},
            "t3": {"bigQueryLabels": [{"key": "lob", "value": "custom"}]},
        }
    )
    assert [msg for lvl, msg in sparse_logs if lvl == "WARNING"] == []
    assert any(
        lvl == "INFO" and "sparse custom tableSettings overrides" in msg for lvl, msg in sparse_logs
    )

    # Disabled product emits zero override warnings or info logs.
    assert _resolve_with_override(copy_payload, enabled=False) == []


def test_workspace_resolver_foundation_override_warnings_and_opt_outs(
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Foundation warnings flag dropped assertions, tag drift, and omissions."""

    def _run_sap_override(
        custom_payload: dict[str, object],
        *,
        assertions_enabled: bool = True,
        external: bool = False,
        enabled: bool = True,
    ) -> tuple[list[tuple[str, str]], tuple[str, ...]]:
        cfg = GlobalConfig.model_validate(
            {
                "data": {
                    "bigQueryLocation": "US",
                    "assertionsEnabled": assertions_enabled,
                    "namespaces": [{"name": "cortex"}],
                    "datasets": [
                        {"id": "raw", "projectId": "p", "datasetId": "raw"},
                        {"id": "cdc", "projectId": "p", "datasetId": "cdc"},
                    ],
                    "modules": {
                        "foundation": [
                            {
                                "enabled": enabled,
                                "external": external,
                                "moduleId": "erp",
                                "modulePath": "cortex.sap.foundations.sap",
                                "dataSourceId": "raw",
                                "dataTargetId": "cdc",
                                "moduleSettings": {"sapVersion": "ecc", "mandt": "100"},
                                "inlineTableSettings": custom_payload,
                            }
                        ],
                        "products": [],
                    },
                }
            }
        )
        caplog.clear()
        with caplog.at_level("INFO", logger="common.services.workspace_resolver"):
            ws = WorkspaceResolver.resolve(cfg, config_dir=tmp_path)
        logs = [
            (rec.levelname, rec.getMessage())
            for rec in caplog.records
            if rec.name == "common.services.workspace_resolver"
        ]
        return logs, ws.resolution_errors

    # SAP ECC override omits assertions on makt/vbak, freezes anlc tag, and omits remaining tables.
    ecc_drift_logs, ecc_drift_errs = _run_sap_override(
        {
            "common": [
                {"source": {"tableName": "vbak"}, "target": {"tableName": "vbak"}},
                {"source": {"tableName": "makt"}, "target": {"tableName": "makt"}},
            ],
            "ecc": [
                {
                    "source": {"tableName": "anlc"},
                    "target": {"tableName": "anlc", "dataformTags": ["sap", "yearly"]},
                }
            ],
        }
    )
    assert ecc_drift_errs == ()
    ecc_drift_warnings = [msg for lvl, msg in ecc_drift_logs if lvl == "WARNING"]
    assert len(ecc_drift_warnings) == 1
    assert "makt, vbak" in ecc_drift_warnings[0]
    assert "anlc" in ecc_drift_warnings[0]
    assert any(lvl == "INFO" and "omits" in msg for lvl, msg in ecc_drift_logs)

    # Retained assertions with customized anlc tags emit zero WARNINGs and INFO logs only.
    retained_logs, retained_errs = _run_sap_override(
        {
            "common": [
                {
                    "source": {"tableName": "vbak"},
                    "target": {
                        "tableName": "vbak",
                        "assertions": {
                            "enabled": True,
                            "standardRules": [{"ruleType": "non_null", "columns": ["vbeln"]}],
                        },
                    },
                },
                {
                    "source": {"tableName": "makt"},
                    "target": {
                        "tableName": "makt",
                        "assertions": {
                            "enabled": True,
                            "standardRules": [{"ruleType": "non_null", "columns": ["matnr"]}],
                        },
                    },
                },
            ],
            "ecc": [
                {
                    "source": {"tableName": "anlc"},
                    "target": {"tableName": "anlc", "dataformTags": ["sap", "weekly"]},
                }
            ],
        }
    )
    assert retained_errs == ()
    assert [msg for lvl, msg in retained_logs if lvl == "WARNING"] == []
    assert any(
        lvl == "INFO" and "differs from default dataformTags" in msg for lvl, msg in retained_logs
    )
    assert any(lvl == "INFO" and "omits" in msg for lvl, msg in retained_logs)

    # Explicit assertions: {enabled: false} opt-out emits zero WARNINGs.
    opt_out_logs, _ = _run_sap_override(
        {
            "common": [
                {
                    "source": {"tableName": "vbak"},
                    "target": {"tableName": "vbak", "assertions": {"enabled": False}},
                },
                {
                    "source": {"tableName": "makt"},
                    "target": {"tableName": "makt", "assertions": {"enabled": False}},
                },
            ]
        }
    )
    assert [msg for lvl, msg in opt_out_logs if lvl == "WARNING"] == []

    # Global assertionsEnabled: false suppresses dropped-assertion WARNINGs.
    global_disabled_logs, _ = _run_sap_override(
        {"common": [{"source": {"tableName": "vbak"}, "target": {"tableName": "vbak"}}]},
        assertions_enabled=False,
    )
    assert [msg for lvl, msg in global_disabled_logs if lvl == "WARNING"] == []

    # External and disabled foundations skip foundation diff logs completely.
    external_logs, _ = _run_sap_override(
        {"common": [{"source": {"tableName": "vbak"}, "target": {"tableName": "vbak"}}]},
        external=True,
    )
    assert external_logs == []
    disabled_logs, _ = _run_sap_override(
        {"common": [{"source": {"tableName": "vbak"}, "target": {"tableName": "vbak"}}]},
        enabled=False,
    )
    assert disabled_logs == []

    # Invalid foundation table_settings.default.yaml does not fail explicit override build.
    from cortex.builders.sap_foundation_builder import SapDataFoundationBuilder

    broken_ns = tmp_path / "broken_fnd_ns"
    broken_mod = broken_ns / "custom" / "foundations" / "bad_def"
    _write_yaml(
        broken_mod / "manifest.yaml",
        {"category": "foundation", "builder": "broken_def_fnd"},
    )
    (broken_mod / "table_settings.default.yaml").write_text(":::invalid yaml", encoding="utf-8")
    cfg_bad_default = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [
                    {"name": "cortex"},
                    {"name": "broken_fnd_ns", "path": str(broken_ns)},
                ],
                "datasets": [
                    {"id": "raw", "projectId": "p", "datasetId": "raw"},
                    {"id": "cdc", "projectId": "p", "datasetId": "cdc"},
                ],
                "modules": {
                    "foundation": [
                        {
                            "moduleId": "bad_fnd",
                            "modulePath": "broken_fnd_ns.custom.foundations.bad_def",
                            "dataSourceId": "raw",
                            "dataTargetId": "cdc",
                            "moduleSettings": {"sapVersion": "s4", "mandt": "100"},
                            "inlineTableSettings": {
                                "common": [
                                    {"source": {"tableName": "t1"}, "target": {"tableName": "t1"}}
                                ]
                            },
                        }
                    ],
                    "products": [],
                },
            }
        }
    )
    ws_bad_default = WorkspaceResolver.resolve(
        cfg_bad_default,
        config_dir=tmp_path,
        plugins=PluginOverrides(
            builders=MappingProxyType({"broken_def_fnd": SapDataFoundationBuilder})
        ),
    )
    assert ws_bad_default.resolution_errors == ()
    assert ws_bad_default.foundations[0].has_table_settings_error is False


def test_workspace_resolver_validates_unmerged_default_product_partition_pruning(
    tmp_path: pathlib.Path,
) -> None:
    """Unmerged default product table settings fail if partitionPruning lacks partitionDetails."""
    ns_dir = tmp_path / "pruning_ns"
    mod_dir = ns_dir / "custom" / "products" / "bad_pruning"
    _write_yaml(
        mod_dir / "manifest.yaml",
        {"category": "consumption_product", "builder": "flat_product"},
    )
    (mod_dir / "definitions").mkdir(parents=True, exist_ok=True)
    (mod_dir / "definitions" / "orders.js").write_text("// stub\n", encoding="utf-8")
    _write_yaml(
        mod_dir / "table_settings.default.yaml",
        {
            "orders": {
                "materializationType": "incremental",
                "partitionPruning": {"lookbackDays": 30},
            }
        },
    )

    cfg = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [
                    {"name": "cortex"},
                    {"name": "pruning_ns", "path": str(ns_dir)},
                ],
                "datasets": [{"id": "out", "projectId": "p", "datasetId": "out"}],
                "modules": {
                    "foundation": [],
                    "products": [
                        {
                            "moduleId": "bad_pruning_mod",
                            "modulePath": "pruning_ns.custom.products.bad_pruning",
                            "dataTargetId": "out",
                        }
                    ],
                },
            }
        }
    )
    ws = WorkspaceResolver.resolve(cfg, config_dir=tmp_path)
    assert ws.products[0].has_table_settings_error is True
    assert any(
        "bad_pruning_mod" in err and "partitionDetails" in err for err in ws.resolution_errors
    )


def test_workspace_resolver_populates_active_table_items_and_invalidates_on_replace(
    tmp_path: pathlib.Path,
) -> None:
    """ResolvedFoundationModule caches active items and invalidates on replace mutations."""
    import dataclasses
    from typing import cast

    from common.builders.foundation_table_filter import resolve_active_foundation_table_items
    from common.schemas.protocols import ModuleBuilderProtocol

    class _AliasFoundationItem(BaseFoundationTableItem[BaseFoundationTarget]):
        source: dict[str, object]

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

    class _AliasFoundationSettings(pydantic.BaseModel):
        common: list[_AliasFoundationItem] = []

        def get_table_items(self, version: str | None = None) -> list[_AliasFoundationItem]:
            del version
            return list(self.common)

        def get_enabled_tables(
            self,
            version: str | None = None,
            *,
            lowercase: bool = True,
            include_source_aliases: bool = True,
        ) -> set[str]:
            del version
            names: set[str] = set()
            for item in self.common:
                names.add(item.resolved_target_table_name)
                if include_source_aliases:
                    names.add(item.resolved_source_table_name)
            return {n.lower() for n in names} if lowercase else names

    class _AliasFoundationBuilder(FoundationBuilder):
        plugin_id = "alias_fnd_builder"
        table_settings_schema = _AliasFoundationSettings

        def prepare_metadata(self, node, tables_to_process, ctx, **kwargs):
            del node, tables_to_process, ctx, kwargs
            return None

        def render_table_js(self, **kwargs):
            del kwargs
            return ""

    ns_root = tmp_path / "active_fnd_ns"
    fnd_dir = ns_root / "foundations" / "core_fnd"
    _write_yaml(
        fnd_dir / "manifest.yaml",
        {"category": "foundation", "builder": "alias_fnd_builder"},
    )
    (fnd_dir / "assertions").mkdir(parents=True, exist_ok=True)
    (fnd_dir / "assertions" / "check_parent.sql").write_text(
        'SELECT * FROM ${self()} LEFT JOIN ${ref("z_parent")} ON 1=1 WHERE z_parent.id IS NULL',
        encoding="utf-8",
    )
    _write_yaml(
        fnd_dir / "table_settings.default.yaml",
        {
            "common": [
                {
                    "source": {"tableName": "vbap"},
                    "target": {
                        "tableName": "vbap",
                        "assertions": {
                            "customRules": [
                                {"name": "parent_ref", "templateFile": "check_parent.sql"}
                            ]
                        },
                    },
                },
                {"source": {"tableName": "z_parent"}, "target": {"tableName": "z_parent"}},
                {"source": {"tableName": "vbpa"}, "target": {"tableName": "z_vbpa_target"}},
                {
                    "deployAlways": True,
                    "source": {"tableName": "meta_always"},
                    "target": {"tableName": "meta_always"},
                },
                {"source": {"tableName": "unused_tbl"}, "target": {"tableName": "unused_tbl"}},
            ]
        },
    )
    _write_yaml(
        ns_root / "products" / "orders_prod" / "manifest.yaml",
        {
            "category": "source_aligned_product",
            "builder": "flat_product",
            "dependencies": {
                "core": {
                    "modulePath": "active_fnd_ns.foundations.core_fnd",
                    "tables": ["vbap", "vbpa"],
                }
            },
        },
    )

    cfg = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [{"name": "active_fnd_ns", "path": str(ns_root)}],
                "datasets": [
                    {"id": "raw", "projectId": "p", "datasetId": "raw"},
                    {"id": "cdc", "projectId": "p", "datasetId": "cdc"},
                    {"id": "prod", "projectId": "p", "datasetId": "prod"},
                ],
                "modules": {
                    "foundations": [
                        {
                            "moduleId": "core_fnd",
                            "modulePath": "active_fnd_ns.foundations.core_fnd",
                            "dataSourceId": "raw",
                            "dataTargetId": "cdc",
                        }
                    ],
                    "products": [
                        {
                            "moduleId": "orders_prod",
                            "modulePath": "active_fnd_ns.products.orders_prod",
                            "dataTargetId": "prod",
                            "dependencyBindings": {"core": "core_fnd"},
                        }
                    ],
                },
            }
        }
    )

    ws = WorkspaceResolver.resolve(
        cfg,
        config_dir=tmp_path,
        plugins=PluginOverrides(
            builders=MappingProxyType({"alias_fnd_builder": _AliasFoundationBuilder})
        ),
    )
    assert not ws.resolution_errors, ws.resolution_errors
    f_node = ws.foundations[0]
    assert f_node.active_table_items is not None
    assert [i.resolved_target_table_name for i in f_node.active_table_items] == [
        "vbap",
        "z_parent",
        "z_vbpa_target",
        "meta_always",
    ]

    # Mutating required_tables via dataclasses.replace invalidates cached active_table_items
    narrowed = dataclasses.replace(f_node, required_tables=frozenset({"vbap"}))
    assert narrowed.active_table_items is None
    recomputed = resolve_active_foundation_table_items(narrowed, workspace=ws)
    assert [i.resolved_target_table_name for i in recomputed] == [
        "vbap",
        "z_parent",
        "meta_always",
    ]

    # Mutating any signature-tracked metadata or error/config state also invalidates the cache
    class _OtherFoundationBuilder(_AliasFoundationBuilder):
        plugin_id = "other_fnd_builder"

    for mutated in (
        dataclasses.replace(f_node, module_dir=tmp_path / "other_dir"),
        dataclasses.replace(
            f_node, builder_cls=cast(type[ModuleBuilderProtocol], _OtherFoundationBuilder)
        ),
        dataclasses.replace(f_node, table_settings_file=tmp_path / "other.yaml"),
        dataclasses.replace(f_node, namespace_root=tmp_path / "other_ns"),
        dataclasses.replace(f_node, namespace="other_ns"),
    ):
        assert mutated.active_table_items is None

    errored = dataclasses.replace(f_node, has_table_settings_error=True)
    assert errored.active_table_items is None
    assert resolve_active_foundation_table_items(errored, workspace=ws) == []

    unconfigured = dataclasses.replace(f_node, is_table_settings_configured=False)
    assert unconfigured.active_table_items is None
    assert resolve_active_foundation_table_items(unconfigured, workspace=ws) == []


def test_workspace_resolver_records_foundation_shared_assertion_dir_errors(
    tmp_path: pathlib.Path,
) -> None:
    """Exceptions in foundation get_shared_assertion_dirs() are surfaced cleanly."""
    import dataclasses

    from common.builders.foundation_table_filter import (
        build_foundation_assertion_search_dirs,
        resolve_active_foundation_table_items,
    )
    from common.errors import CortexConfigError

    class _Item(BaseFoundationTableItem[BaseFoundationTarget]):
        source: dict[str, object]

        @property
        def resolved_source_table_name(self) -> str:
            return str(self.source["tableName"])

        @property
        def resolved_target_table_name(self) -> str:
            return self.target.table_name or self.resolved_source_table_name

        @property
        def match_names(self) -> frozenset[str]:
            return frozenset({self.resolved_source_table_name.lower()})

    class _Settings(pydantic.BaseModel):
        common: list[_Item] = []

        def get_table_items(self, version: str | None = None) -> list[_Item]:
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

    class _BrokenSharedDirFoundationBuilder(FoundationBuilder):
        plugin_id = "broken_shared_dir_fnd"
        table_settings_schema = _Settings

        @classmethod
        def get_shared_assertion_dirs(cls) -> tuple[pathlib.Path, ...]:
            raise RuntimeError("shared dir lookup failed")

        def prepare_metadata(self, node, tables_to_process, ctx, **kwargs):
            del node, tables_to_process, ctx, kwargs
            return None

        def render_table_js(self, **kwargs):
            del kwargs
            return ""

    ns_root = tmp_path / "broken_dir_ns"
    _write_yaml(
        ns_root / "foundations" / "core_fnd" / "manifest.yaml",
        {"category": "foundation", "builder": "broken_shared_dir_fnd"},
    )
    _write_yaml(
        ns_root / "foundations" / "core_fnd" / "table_settings.default.yaml",
        {"common": [{"source": {"tableName": "vbap"}, "target": {"tableName": "vbap"}}]},
    )
    _write_yaml(
        ns_root / "products" / "orders_prod" / "manifest.yaml",
        {
            "category": "source_aligned_product",
            "builder": "flat_product",
            "dependencies": {
                "core": {
                    "modulePath": "broken_dir_ns.foundations.core_fnd",
                    "tables": ["vbap"],
                }
            },
        },
    )

    cfg = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [{"name": "broken_dir_ns", "path": str(ns_root)}],
                "datasets": [
                    {"id": "raw", "projectId": "p", "datasetId": "raw"},
                    {"id": "cdc", "projectId": "p", "datasetId": "cdc"},
                    {"id": "prod", "projectId": "p", "datasetId": "prod"},
                ],
                "modules": {
                    "foundations": [
                        {
                            "moduleId": "core_fnd",
                            "modulePath": "broken_dir_ns.foundations.core_fnd",
                            "dataSourceId": "raw",
                            "dataTargetId": "cdc",
                        }
                    ],
                    "products": [
                        {
                            "moduleId": "orders_prod",
                            "modulePath": "broken_dir_ns.products.orders_prod",
                            "dataTargetId": "prod",
                            "dependencyBindings": {"core": "core_fnd"},
                        }
                    ],
                },
            }
        }
    )

    ws = WorkspaceResolver.resolve(
        cfg,
        config_dir=tmp_path,
        plugins=PluginOverrides(
            builders=MappingProxyType({"broken_shared_dir_fnd": _BrokenSharedDirFoundationBuilder})
        ),
    )
    matching_errors = [
        err
        for err in ws.resolution_errors
        if "core_fnd" in err
        and "get_shared_assertion_dirs()" in err
        and "shared dir lookup failed" in err
    ]
    assert len(matching_errors) == 1

    # Direct search-dir helper and fallback recompute fail closed with CortexConfigError
    f_node = dataclasses.replace(ws.foundations[0], active_table_items=None)
    with pytest.raises(CortexConfigError, match="core_fnd.*shared dir lookup failed"):
        build_foundation_assertion_search_dirs(f_node, workspace=ws)
    with pytest.raises(CortexConfigError, match="core_fnd.*shared dir lookup failed"):
        resolve_active_foundation_table_items(f_node, workspace=ws)

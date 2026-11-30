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

"""Focused tests for BuilderResolver purity and single-emission legacy warning semantics."""

from __future__ import annotations

import os
import pathlib
import warnings

import pytest

from common.schemas.enums import ModuleCategory
from common.schemas.manifest_schema import ManifestConfig
from common.services.builder_resolver import BuilderResolver
from common.services.module_catalog import BlueprintEntry, ModuleCatalog
from common.services.namespace_import import LocalNamespaceFinder
from common.utils.namespace_discovery import clear_entry_point_discovery_cache


def test_builder_resolver_has_no_last_legacy_warning_and_warns_once_per_blueprint(
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """BuilderResolver threads legacy warnings purely and emits once per cached blueprint."""
    ns_dir = tmp_path / "br_pure_ns"
    leg_unqualified_dir = ns_dir / "products" / "leg_unqualified"
    leg_cross_dir = ns_dir / "products" / "leg_cross"
    broken_syntax_dir = ns_dir / "products" / "broken_syntax"
    for d in (leg_unqualified_dir, leg_cross_dir, broken_syntax_dir):
        d.mkdir(parents=True)

    (ns_dir / "builders").mkdir(parents=True)
    (ns_dir / "builders" / "shared.py").write_text(
        "from common.sdk import FlatProductBuilder\n"
        "class PureSharedBuilder(FlatProductBuilder):\n"
        "    plugin_id = 'pure_shared'\n"
        "    legacy_aliases = ('old_pure_shared',)\n",
        encoding="utf-8",
    )
    (leg_unqualified_dir / "manifest.yaml").write_text(
        "category: consumption_product\nbuilder: generic_composite_product\n",
        encoding="utf-8",
    )
    (leg_cross_dir / "manifest.yaml").write_text(
        "category: consumption_product\nbuilder: br_pure_ns.old_pure_shared\n",
        encoding="utf-8",
    )
    (broken_syntax_dir / "manifest.yaml").write_text(
        "category: source_aligned_product\n",
        encoding="utf-8",
    )
    (broken_syntax_dir / "builder.py").write_text(
        "def broken(:\n",
        encoding="utf-8",
    )

    try:
        cat = ModuleCatalog.from_workspace_namespaces([("br_pure_ns", ns_dir)])
        resolver = BuilderResolver(module_catalog=cat)
        assert not hasattr(resolver, "_last_legacy_warning")

        bp_unq = cat.blueprints["br_pure_ns.products.leg_unqualified"]
        bp_cross = cat.blueprints["br_pure_ns.products.leg_cross"]

        caplog.set_level("WARNING")
        caplog.clear()
        with warnings.catch_warnings(record=True) as rec1:
            warnings.simplefilter("always", DeprecationWarning)
            cls_unq = resolver.resolve_module_builder(bp_unq.manifest, blueprint=bp_unq)
            cls_cross = resolver.resolve_module_builder(bp_cross.manifest, blueprint=bp_cross)

        assert not hasattr(resolver, "_last_legacy_warning")
        assert len(rec1) == 2
        expected_caller = pathlib.Path(__file__).resolve()
        for w in rec1:
            assert pathlib.Path(w.filename).resolve() == expected_caller
        for cached_val in resolver._module_builder_cache.values():
            assert isinstance(cached_val, type)

        # Second resolution via blueprint OR (module_path, module_dir) hits cache with 0 warnings
        caplog.clear()
        with warnings.catch_warnings():
            warnings.simplefilter("error", DeprecationWarning)
            assert resolver.resolve_module_builder(bp_unq.manifest, blueprint=bp_unq) is cls_unq
            assert (
                resolver.resolve_module_builder(
                    bp_unq.manifest,
                    module_path=bp_unq.module_path,
                    module_dir=bp_unq.module_dir,
                )
                is cls_unq
            )
            assert resolver.resolve_module_builder(bp_cross.manifest, blueprint=bp_cross) is (
                cls_cross
            )
            assert resolver.resolve_if_exists(bp_unq.module_path) is cls_unq
            assert resolver.resolve_if_exists("br_pure_ns.products.broken_syntax") is None
        assert caplog.text == ""

        # Clearing discovery epoch invalidates memoized cache; passive `resolve_if_exists`
        # neither emits DeprecationWarning nor populates `_module_builder_cache`, so a later
        # explicit `resolve_module_builder` call still emits once to the real caller.
        clear_entry_point_discovery_cache()
        caplog.clear()
        with warnings.catch_warnings():
            warnings.simplefilter("error", DeprecationWarning)
            assert resolver.resolve_if_exists(bp_unq.module_path) is cls_unq
        assert caplog.text == ""
        assert len(resolver._module_builder_cache) == 0

        with warnings.catch_warnings(record=True) as rec_explicit:
            warnings.simplefilter("always", DeprecationWarning)
            assert resolver.resolve_module_builder(bp_unq.manifest, blueprint=bp_unq) is cls_unq
        assert len(rec_explicit) == 1
        assert pathlib.Path(rec_explicit[0].filename).resolve() == expected_caller
        assert "/src/common/" not in rec_explicit[0].filename.replace("\\", "/")

        # Relative-path BlueprintEntry normalizes module_dir in cache_key (LOW-3 parity)
        rel_dir = pathlib.Path(os.path.relpath(bp_unq.module_dir, pathlib.Path.cwd()))
        assert not rel_dir.is_absolute()
        rel_bp = BlueprintEntry(
            module_path=bp_unq.module_path,
            namespace=bp_unq.namespace,
            module_dir=rel_dir,
            manifest=bp_unq.manifest,
            local_builder_module=bp_unq.local_builder_module,
        )
        with warnings.catch_warnings():
            warnings.simplefilter("error", DeprecationWarning)
            assert resolver.resolve_module_builder(rel_bp.manifest, blueprint=rel_bp) is cls_unq
            assert len(resolver._module_builder_cache) == 1

        # Reverse order: seed cache with relative BlueprintEntry, hit with resolved module_dir
        fresh_rel_resolver = BuilderResolver(module_catalog=cat)
        with warnings.catch_warnings(record=True) as rec_rel_seed:
            warnings.simplefilter("always", DeprecationWarning)
            assert (
                fresh_rel_resolver.resolve_module_builder(rel_bp.manifest, blueprint=rel_bp)
                is cls_unq
            )
        assert len(rec_rel_seed) == 1
        assert pathlib.Path(rec_rel_seed[0].filename).resolve() == expected_caller
        with warnings.catch_warnings():
            warnings.simplefilter("error", DeprecationWarning)
            assert (
                fresh_rel_resolver.resolve_module_builder(
                    bp_unq.manifest,
                    module_path=bp_unq.module_path,
                    module_dir=bp_unq.module_dir.resolve(),
                )
                is cls_unq
            )
            assert (
                fresh_rel_resolver.resolve_module_builder(bp_unq.manifest, blueprint=bp_unq)
                is cls_unq
            )
        assert len(fresh_rel_resolver._module_builder_cache) == 1

        # Ad-hoc ManifestConfig without blueprint/module_dir still resolves cleanly
        adhoc = ManifestConfig(
            category=ModuleCategory.COMPOSITE_PRODUCT,
            builder="generic_composite_product",
        )
        with pytest.warns(DeprecationWarning, match="flat_product") as rec_adhoc:
            assert resolver.resolve_module_builder(adhoc) is cls_unq
        assert pathlib.Path(rec_adhoc[0].filename).resolve() == expected_caller
        assert not hasattr(resolver, "_last_legacy_warning")
    finally:
        LocalNamespaceFinder.reconcile(())


def test_module_catalog_recursive_root_builders_silent_and_nested_builders_deprecated(
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Root `builders/<subpkg>/*.py` indexes silently; nested `<seg>/builders/*.py` warns."""
    from common.errors import CortexConfigError

    expected_caller = pathlib.Path(__file__).resolve()
    clean_ns = tmp_path / "clean_opt_b_ns"
    subpkg_dir = clean_ns / "builders" / "erp"
    subpkg_dir.mkdir(parents=True)
    (subpkg_dir / "erp_product_builder.py").write_text(
        "from common.sdk import FlatProductBuilder\n"
        "class ErpSubpkgBuilder(FlatProductBuilder):\n"
        "    plugin_id = 'erp_subpkg_product'\n",
        encoding="utf-8",
    )
    prod_dir = clean_ns / "erp" / "products" / "orders"
    prod_dir.mkdir(parents=True)
    (prod_dir / "manifest.yaml").write_text(
        "category: source_aligned_product\nbuilder: erp_subpkg_product\n",
        encoding="utf-8",
    )
    # Empty nested builders directory without .py files should not emit false-positive warnings
    (clean_ns / "crm" / "builders").mkdir(parents=True)

    nested_ns = tmp_path / "legacy_nested_ns"
    nested_builders = nested_ns / "erp" / "builders"
    nested_builders.mkdir(parents=True)
    (nested_builders / "legacy_erp_builder.py").write_text(
        "from common.sdk import FlatProductBuilder\n"
        "class LegacyNestedBuilder(FlatProductBuilder):\n"
        "    plugin_id = 'legacy_nested_product'\n",
        encoding="utf-8",
    )

    try:
        # 1. Canonical root `builders/erp/*.py` (0 __init__.py) indexes & resolves with 0 warnings
        with warnings.catch_warnings():
            warnings.simplefilter("error", DeprecationWarning)
            cat_clean = ModuleCatalog.from_workspace_namespaces([("clean_opt_b_ns", clean_ns)])
            assert cat_clean.get_shared_builder_modules("clean_opt_b_ns") == (
                "clean_opt_b_ns.builders.erp.erp_product_builder",
            )
            fb_cat = ModuleCatalog(fallback_roots={"clean_opt_b_ns": (clean_ns,)})
            assert fb_cat.get_shared_builder_modules("clean_opt_b_ns") == (
                "clean_opt_b_ns.builders.erp.erp_product_builder",
            )
            clean_resolver = BuilderResolver(module_catalog=cat_clean)
            bp_orders = cat_clean.blueprints["clean_opt_b_ns.erp.products.orders"]
            resolved_cls = clean_resolver.resolve_module_builder(
                bp_orders.manifest, blueprint=bp_orders
            )
            assert resolved_cls.__name__ == "ErpSubpkgBuilder"

            with pytest.raises(CortexConfigError) as exc_info:
                clean_resolver.resolve_module_builder(
                    ManifestConfig(
                        category=ModuleCategory.FOUNDATIONAL_PRODUCT,
                        builder="clean_opt_b_ns.does_not_exist",
                    )
                )
            assert exc_info.value.hint is not None
            assert "'clean_opt_b_ns/builders/*.py'" in exc_info.value.hint
            assert "**/builders/*.py" not in exc_info.value.hint

        # 2. Legacy nested `<ns>/erp/builders/*.py` still indexes & emits caller-attributed warning
        caplog.set_level("WARNING")
        caplog.clear()
        with warnings.catch_warnings(record=True) as rec_nested:
            warnings.simplefilter("always", DeprecationWarning)
            cat_nested = ModuleCatalog.from_workspace_namespaces([("legacy_nested_ns", nested_ns)])
        assert cat_nested.get_shared_builder_modules("legacy_nested_ns") == (
            "legacy_nested_ns.erp.builders.legacy_erp_builder",
        )
        assert len(rec_nested) == 1
        assert pathlib.Path(rec_nested[0].filename).resolve() == expected_caller
        expected_sub = (
            f"Nested shared builders directory '{nested_builders.resolve()}' in namespace "
            f"'legacy_nested_ns' is deprecated; move shared builders directly under "
            f"'{(nested_ns.resolve() / 'builders')}'."
        )
        assert str(rec_nested[0].message) == expected_sub
        assert expected_sub in caplog.text

        # Fallback `_scan_shared_builders_only` path also emits the same caller-attributed warning
        with warnings.catch_warnings(record=True) as rec_fb_nested:
            warnings.simplefilter("always", DeprecationWarning)
            fb_nested = ModuleCatalog(fallback_roots={"legacy_nested_ns": (nested_ns,)})
            assert fb_nested.get_shared_builder_modules("legacy_nested_ns") == (
                "legacy_nested_ns.erp.builders.legacy_erp_builder",
            )
        assert len(rec_fb_nested) == 1
        assert pathlib.Path(rec_fb_nested[0].filename).resolve() == expected_caller
    finally:
        LocalNamespaceFinder.reconcile(())


def test_local_builder_py_deprecation_across_tier0_tier2_and_tier4(
    tmp_path: pathlib.Path,
) -> None:
    """Blueprint-local `./builder.py` emits caller-attributed DeprecationWarning on Tiers 0/2/4."""
    expected_caller = pathlib.Path(__file__).resolve()
    ns_dir = tmp_path / "loc_dep_ns"
    (ns_dir / "builders").mkdir(parents=True)
    (ns_dir / "builders" / "shared_builder.py").write_text(
        "from common.sdk import FlatProductBuilder\n"
        "class SharedCleanBuilder(FlatProductBuilder):\n"
        "    plugin_id = 'shared_clean'\n",
        encoding="utf-8",
    )

    t0_dir = ns_dir / "products" / "t0_mod"
    t2_local_dir = ns_dir / "products" / "t2_local_mod"
    t2_shared_dir = ns_dir / "products" / "t2_shared_mod"
    t4_act_dir = ns_dir / "products" / "t4_act_mod"
    t4_leg_dir = ns_dir / "products" / "t4_leg_mod"
    for d in (t0_dir, t2_local_dir, t2_shared_dir, t4_act_dir, t4_leg_dir):
        d.mkdir(parents=True)

    (t0_dir / "manifest.yaml").write_text("category: source_aligned_product\n", encoding="utf-8")
    (t0_dir / "builder.py").write_text(
        "from common.sdk import FlatProductBuilder\n"
        "class Tier0LocalBuilder(FlatProductBuilder):\n"
        "    pass\n",
        encoding="utf-8",
    )

    (t2_local_dir / "manifest.yaml").write_text(
        "category: source_aligned_product\n"
        "builder: loc_dep_ns.products.t2_local_mod.builder:Tier2LocalBuilder\n",
        encoding="utf-8",
    )
    (t2_local_dir / "builder.py").write_text(
        "from common.sdk import FlatProductBuilder\n"
        "class Tier2LocalBuilder(FlatProductBuilder):\n"
        "    pass\n",
        encoding="utf-8",
    )

    (t2_shared_dir / "manifest.yaml").write_text(
        "category: source_aligned_product\n"
        "builder: loc_dep_ns.builders.shared_builder:SharedCleanBuilder\n",
        encoding="utf-8",
    )

    (t4_act_dir / "manifest.yaml").write_text(
        "category: source_aligned_product\nbuilder: tier4_local_id\n",
        encoding="utf-8",
    )
    (t4_act_dir / "builder.py").write_text(
        "from common.sdk import FlatProductBuilder\n"
        "class Tier4LocalBuilder(FlatProductBuilder):\n"
        "    plugin_id = 'tier4_local_id'\n",
        encoding="utf-8",
    )

    (t4_leg_dir / "manifest.yaml").write_text(
        "category: source_aligned_product\nbuilder: tier4_old_alias\n",
        encoding="utf-8",
    )
    (t4_leg_dir / "builder.py").write_text(
        "from common.sdk import FlatProductBuilder\n"
        "class Tier4LegacyLocalBuilder(FlatProductBuilder):\n"
        "    plugin_id = 'tier4_canonical_id'\n"
        "    legacy_aliases = ('tier4_old_alias',)\n",
        encoding="utf-8",
    )

    try:
        cat = ModuleCatalog.from_workspace_namespaces([("loc_dep_ns", ns_dir)])
        resolver = BuilderResolver(module_catalog=cat)

        # Tier 2 non-local explicit class ref emits 0 warnings
        bp_t2_shared = cat.blueprints["loc_dep_ns.products.t2_shared_mod"]
        with warnings.catch_warnings():
            warnings.simplefilter("error", DeprecationWarning)
            cls_shared = resolver.resolve_module_builder(
                bp_t2_shared.manifest, blueprint=bp_t2_shared
            )
            assert cls_shared.__name__ == "SharedCleanBuilder"

        # Tier 0, Tier 2 local, and Tier 4 active each emit exact local builder deprecation once
        for bp_key, expected_cls_name in (
            ("loc_dep_ns.products.t0_mod", "Tier0LocalBuilder"),
            ("loc_dep_ns.products.t2_local_mod", "Tier2LocalBuilder"),
            ("loc_dep_ns.products.t4_act_mod", "Tier4LocalBuilder"),
        ):
            bp = cat.blueprints[bp_key]
            with warnings.catch_warnings(record=True) as rec:
                warnings.simplefilter("always", DeprecationWarning)
                cls = resolver.resolve_module_builder(bp.manifest, blueprint=bp)
            assert cls.__name__ == expected_cls_name
            assert len(rec) == 1
            assert pathlib.Path(rec[0].filename).resolve() == expected_caller
            assert str(rec[0].message) == (
                f"Blueprint-local builder module '{bp_key}.builder' is deprecated; "
                f"move builder '{expected_cls_name}' to '<namespace>/builders/' and "
                "reference its plugin_id in manifest.yaml."
            )
            # Cached repeat call is silent
            with warnings.catch_warnings():
                warnings.simplefilter("error", DeprecationWarning)
                assert resolver.resolve_module_builder(bp.manifest, blueprint=bp) is cls

        # Tier 4 legacy alias preserves BOTH legacy alias notice AND local builder deprecation
        bp_t4_leg = cat.blueprints["loc_dep_ns.products.t4_leg_mod"]
        with warnings.catch_warnings(record=True) as rec_leg:
            warnings.simplefilter("always", DeprecationWarning)
            cls_leg = resolver.resolve_module_builder(bp_t4_leg.manifest, blueprint=bp_t4_leg)
        assert cls_leg.__name__ == "Tier4LegacyLocalBuilder"
        assert len(rec_leg) == 1
        assert pathlib.Path(rec_leg[0].filename).resolve() == expected_caller
        msg_leg = str(rec_leg[0].message)
        assert (
            "Builder alias 'tier4_old_alias' is deprecated; use 'tier4_canonical_id' instead."
            in msg_leg
        )
        assert (
            "Blueprint-local builder module 'loc_dep_ns.products.t4_leg_mod.builder' is deprecated"
            in msg_leg
        )
    finally:
        LocalNamespaceFinder.reconcile(())


def test_resolve_namespace_subdirs_multi_root_precedence_and_no_subpackage_import(
    tmp_path: pathlib.Path,
) -> None:
    """`ModuleBuilder.resolve_namespace_subdirs` merges PEP-420 roots without importing subdirs."""
    import importlib
    import sys

    override_root = tmp_path / "override_sub_ns"
    base_root = tmp_path / "base_sub_ns"
    (override_root / "includes").mkdir(parents=True)
    (base_root / "includes").mkdir(parents=True)
    (base_root / "assertions").mkdir(parents=True)
    (base_root / "sap" / "products").mkdir(parents=True)
    (override_root / "builders").mkdir(parents=True)
    (override_root / "builders" / "sap_product_builder.py").write_text(
        "from common.sdk import FlatProductBuilder\n"
        "class SubNsSapBuilder(FlatProductBuilder):\n"
        "    plugin_id = 'sub_ns_sap_product'\n",
        encoding="utf-8",
    )

    try:
        LocalNamespaceFinder.reconcile([("sub_ns_test", override_root), ("sub_ns_test", base_root)])
        mod = importlib.import_module("sub_ns_test.builders.sap_product_builder")
        builder_cls = mod.SubNsSapBuilder

        fwd = builder_cls.resolve_namespace_subdirs("includes", reverse=False)
        rev = builder_cls.get_includes_dirs()
        assertions = builder_cls.get_shared_assertion_dirs()

        assert fwd == (
            (override_root / "includes").resolve(),
            (base_root / "includes").resolve(),
        )
        assert rev == (
            (base_root / "includes").resolve(),
            (override_root / "includes").resolve(),
        )
        assert assertions == ((base_root / "assertions").resolve(),)
        assert "sub_ns_test.sap" not in sys.modules
    finally:
        LocalNamespaceFinder.reconcile(())


def test_resolve_namespace_subdirs_mro_cross_namespace_main_and_synthetic_modules(
    tmp_path: pathlib.Path,
) -> None:
    """`resolve_namespace_subdirs`, `get_includes_dirs`, & `get_shared_assertion_dirs` walk MRO
    across namespaces and tolerate `__main__` / synthetic modules.
    """
    import importlib

    from common.sdk import FlatProductBuilder

    base_root = tmp_path / "base_vendor_ns"
    partner_root = tmp_path / "partner_ns"
    shared_inc = base_root / "includes"
    shared_inc.mkdir(parents=True)
    (base_root / "assertions").mkdir(parents=True)
    (base_root / "base_only_assertions").mkdir(parents=True)
    (partner_root / "includes").mkdir(parents=True)
    (partner_root / "assertions").mkdir(parents=True)

    (base_root / "builders").mkdir(parents=True)
    (base_root / "builders" / "sap_product_builder.py").write_text(
        "from common.sdk import FlatProductBuilder\n"
        "class BaseVendorSapBuilder(FlatProductBuilder):\n"
        "    plugin_id = 'base_vendor_sap'\n",
        encoding="utf-8",
    )
    (partner_root / "builders").mkdir(parents=True)
    (partner_root / "builders" / "partner_sap_builder.py").write_text(
        "from base_vendor_ns.builders.sap_product_builder import BaseVendorSapBuilder\n"
        "class PartnerSapBuilder(BaseVendorSapBuilder):\n"
        "    plugin_id = 'partner_sap'\n",
        encoding="utf-8",
    )

    try:
        LocalNamespaceFinder.reconcile(
            [
                ("base_vendor_ns", base_root),
                ("partner_ns", partner_root),
                # Duplicate root mount to verify order-preserving deduplication
                ("dup_ns", base_root),
            ]
        )
        base_cls = importlib.import_module(
            "base_vendor_ns.builders.sap_product_builder"
        ).BaseVendorSapBuilder
        partner_cls = importlib.import_module(
            "partner_ns.builders.partner_sap_builder"
        ).PartnerSapBuilder

        # 1. Cross-namespace subclass: get_includes_dirs() stages base first, subclass overlaid
        assert partner_cls.get_includes_dirs() == (
            (base_root / "includes").resolve(),
            (partner_root / "includes").resolve(),
        )
        # get_shared_assertion_dirs() (reverse=False) searches subclass first, falling back to base
        assert partner_cls.get_shared_assertion_dirs() == (
            (partner_root / "assertions").resolve(),
            (base_root / "assertions").resolve(),
        )
        # Inherited base-only subdir is preserved when absent in subclass namespace
        assert partner_cls.resolve_namespace_subdirs("base_only_assertions", reverse=False) == (
            (base_root / "base_only_assertions").resolve(),
        )

        # Deduplication when two namespaces point to the same physical directory
        class DupOverlayBuilder(partner_cls):  # type: ignore[valid-type, misc]
            __module__ = "dup_ns.builders.dup_builder"

        assert DupOverlayBuilder.get_includes_dirs() == (
            (partner_root / "includes").resolve(),
            (base_root / "includes").resolve(),
        )
        assert DupOverlayBuilder.get_shared_assertion_dirs() == (
            (base_root / "assertions").resolve(),
            (partner_root / "assertions").resolve(),
        )

        # 2. Subclassing in `__main__`
        class MainSubBuilder(base_cls):  # type: ignore[valid-type, misc]
            __module__ = "__main__"

        class MainDirectBuilder(FlatProductBuilder):
            __module__ = "__main__"

        assert MainSubBuilder.get_includes_dirs() == ((base_root / "includes").resolve(),)
        assert MainDirectBuilder.get_includes_dirs() == ()

        # 3. Synthetic non-package test module (no ModuleNotFoundError)
        class SyntheticSubBuilder(base_cls):  # type: ignore[valid-type, misc]
            __module__ = "nonexistent_synthetic_pkg_xyz.test_case"

        class SyntheticDirectBuilder(FlatProductBuilder):
            __module__ = "nonexistent_synthetic_pkg_xyz"

        assert SyntheticSubBuilder.get_includes_dirs() == ((base_root / "includes").resolve(),)
        assert SyntheticDirectBuilder.get_includes_dirs() == ()
        assert (
            FlatProductBuilder.resolve_package_subdirs("nonexistent_synthetic_pkg_xyz", "includes")
            == ()
        )
    finally:
        LocalNamespaceFinder.reconcile(())


def test_resolve_if_exists_passive_workspace_inspection_suppresses_unconfigured_warnings(
    tmp_path: pathlib.Path,
) -> None:
    """Passive `WorkspaceResolver` catalog inspection via `resolve_if_exists` emits 0 warnings on
    unconfigured legacy blueprints while preserving explicit `resolve_module_builder` warnings.
    """
    from common.schemas.config_schema import GlobalConfig
    from common.services.workspace_resolver import WorkspaceResolver

    ns_root = tmp_path / "passive_ns"
    unconfigured_dir = ns_root / "erp" / "products" / "legacy_orders"
    consumer_dir = ns_root / "analytics" / "products" / "summary"
    unconfigured_dir.mkdir(parents=True)
    consumer_dir.mkdir(parents=True)

    (unconfigured_dir / "builder.py").write_text(
        "from common.sdk import FlatProductBuilder\n"
        "class LegacyOrdersBuilder(FlatProductBuilder):\n"
        "    variant_domain = 'erp'\n",
        encoding="utf-8",
    )
    (unconfigured_dir / "manifest.yaml").write_text(
        "category: source_aligned_product\n",
        encoding="utf-8",
    )
    (consumer_dir / "manifest.yaml").write_text(
        "category: consumption_product\n"
        "builder: flat_product\n"
        "dependencies:\n"
        "  erpOrders:\n"
        "    modulePath: passive_ns.erp.products.legacy_orders\n",
        encoding="utf-8",
    )

    try:
        LocalNamespaceFinder.reconcile([("passive_ns", ns_root)])
        cat = ModuleCatalog([("passive_ns", ns_root)], fallback_roots={})
        resolver = BuilderResolver(module_catalog=cat)
        cfg = GlobalConfig.model_validate(
            {
                "buildEnvironment": {"buildProjectId": "p-build"},
                "data": {
                    "bigQueryLocation": "US",
                    "datasets": [{"id": "tgt", "projectId": "p", "datasetId": "ds"}],
                    "modules": {
                        "catalogs": [
                            {
                                "id": "erp_hub",
                                "type": "analytics_hub",
                                "connectionSettings": {
                                    "projectId": "p-hub",
                                    "datasetId": "erp_share",
                                },
                                "bindsNamespaces": ["passive_ns.erp.products"],
                                "variants": {"erp": "v1"},
                                "inlineTableSettings": {"tables": ["orders"]},
                            }
                        ],
                        "products": [
                            {
                                "moduleId": "summary",
                                "modulePath": "passive_ns.analytics.products.summary",
                                "dataTargetId": "tgt",
                                "dependencyBindings": {"erpOrders": "erp_hub"},
                            }
                        ],
                    },
                },
            }
        )

        # Passive inspection of `passive_ns.erp.products.legacy_orders` via `resolve_if_exists`
        # during `WorkspaceResolver.resolve` must NOT emit a DeprecationWarning!
        with warnings.catch_warnings():
            warnings.simplefilter("error", DeprecationWarning)
            ws = WorkspaceResolver.resolve(cfg, module_catalog=cat, builder_resolver=resolver)
        assert not ws.resolution_errors, ws.resolution_errors

        # Explicit resolution of that legacy blueprint later still emits its DeprecationWarning.
        bp_legacy = cat.get_blueprint("passive_ns.erp.products.legacy_orders")
        assert bp_legacy is not None
        with warnings.catch_warnings(record=True) as rec:
            warnings.simplefilter("always", DeprecationWarning)
            resolver.resolve_module_builder(bp_legacy.manifest, blueprint=bp_legacy)
        assert len(rec) == 1
    finally:
        LocalNamespaceFinder.reconcile(())


def test_module_catalog_skip_dirs_prunes_node_modules_venv_build_and_dist(
    tmp_path: pathlib.Path,
) -> None:
    """`SKIP_DIRS` prunes `node_modules`, `venv`, `build`, and `dist` during catalog discovery."""
    from common.services.module_catalog import SKIP_DIRS

    assert {"node_modules", "venv", "build", "dist"}.issubset(SKIP_DIRS)

    ns_root = tmp_path / "js_ns"
    valid_mod = ns_root / "products" / "orders"
    valid_builders = ns_root / "builders"
    valid_mod.mkdir(parents=True)
    valid_builders.mkdir(parents=True)
    (valid_mod / "manifest.yaml").write_text(
        "category: source_aligned_product\nbuilder: clean_orders\n",
        encoding="utf-8",
    )
    (valid_builders / "orders_builder.py").write_text(
        "from common.sdk import FlatProductBuilder\n"
        "class CleanOrdersBuilder(FlatProductBuilder):\n"
        "    plugin_id = 'clean_orders'\n",
        encoding="utf-8",
    )

    for ignored in ("node_modules", "venv", "build", "dist"):
        rogue_pkg = ns_root / ignored / "some_pkg"
        rogue_builders = ns_root / ignored / "builders"
        rogue_pkg.mkdir(parents=True)
        rogue_builders.mkdir(parents=True)
        (rogue_pkg / "manifest.yaml").write_text(
            "category: source_aligned_product\nbuilder: flat_product\n",
            encoding="utf-8",
        )
        (rogue_builders / "rogue_builder.py").write_text(
            "raise RuntimeError('should never be scanned or imported!')\n",
            encoding="utf-8",
        )

    try:
        LocalNamespaceFinder.reconcile([("js_ns", ns_root)])
        cat = ModuleCatalog([("js_ns", ns_root)], fallback_roots={"fb_js_ns": (ns_root,)})
        assert set(cat.blueprints.keys()) == {"js_ns.products.orders"}
        js_mods = cat.get_shared_builder_modules("js_ns")
        fb_mods = cat.get_shared_builder_modules("fb_js_ns")
        assert js_mods == ("js_ns.builders.orders_builder",)
        assert fb_mods == ("fb_js_ns.builders.orders_builder",)
        resolver = BuilderResolver(module_catalog=cat)
        bp = cat.get_blueprint("js_ns.products.orders")
        assert bp is not None
        assert resolver.resolve_module_builder(bp.manifest, blueprint=bp).__name__ == (
            "CleanOrdersBuilder"
        )
    finally:
        LocalNamespaceFinder.reconcile(())


def test_resolve_catalog_builder_entry_points_legacy_aliases_strip_and_module_builder_guard(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """`resolve_catalog_builder` strips whitespace and resolves `cortex.builders` entry points."""
    from typing import Any
    from unittest import mock

    from common.builders.analytics_hub_catalog_builder import AnalyticsHubCatalogBuilder
    from common.builders.base import CatalogBuilder
    from common.builders.flat_product_builder import FlatProductBuilder
    from common.errors import CortexConfigError

    class EpCustomCatalogBuilder(CatalogBuilder):
        plugin_id = "ep_custom_catalog"
        plugin_aliases = ("ep_catalog_alias",)
        legacy_aliases = ("ep_old_catalog",)

        def build(self, node: Any, ctx: Any) -> None:
            pass

    class EpProductBuilder(FlatProductBuilder):
        plugin_id = "ep_mod_only"

    ep_cat = mock.MagicMock()
    ep_cat.name = "ep_custom_catalog"
    ep_cat.value = "partner_pkg.catalogs:EpCustomCatalogBuilder"
    ep_cat.load.return_value = EpCustomCatalogBuilder

    ep_mod = mock.MagicMock()
    ep_mod.name = "ep_mod_only"
    ep_mod.value = "partner_pkg.builders:EpProductBuilder"
    ep_mod.load.return_value = EpProductBuilder

    monkeypatch.setattr(
        "common.services.builder_resolver._builder_entry_points",
        lambda: (ep_cat, ep_mod),
    )

    resolver = BuilderResolver()
    assert resolver.resolve_catalog_builder("  analytics_hub  ") is AnalyticsHubCatalogBuilder
    assert resolver.resolve_catalog_builder("  ep_custom_catalog  ") is EpCustomCatalogBuilder
    assert resolver.resolve_catalog_builder("ep_catalog_alias") is EpCustomCatalogBuilder

    caplog.set_level("WARNING")
    caplog.clear()
    with pytest.warns(DeprecationWarning, match="ep_custom_catalog"):
        assert resolver.resolve_catalog_builder("  ep_old_catalog ") is EpCustomCatalogBuilder
    assert "ep_custom_catalog" in caplog.text

    with pytest.raises(CortexConfigError, match="is a module builder, not a catalog builder"):
        resolver.resolve_catalog_builder("ep_mod_only")

    with pytest.raises(CortexConfigError) as exc_info:
        resolver.resolve_catalog_builder("unknown_catalog_xyz")
    assert exc_info.value.hint is not None
    assert "'ep_custom_catalog'" in exc_info.value.hint
    assert "'ep_catalog_alias'" in exc_info.value.hint
    assert "'ep_mod_only'" not in exc_info.value.hint


def test_resolve_module_builder_cache_key_strips_whitespace_and_validates_foundation_schema(
    tmp_path: pathlib.Path,
) -> None:
    """`resolve_module_builder` normalizes padded builder names in `cache_key` and validates
    custom `FoundationBuilder.table_settings_schema`.
    """
    from typing import Any

    import pydantic

    from common.builders.foundation_builder import FoundationBuilder
    from common.builders.generic_product_builder import GenericProductBuilder

    ns_dir = tmp_path / "ws_strip_ns"
    mod_dir = ns_dir / "products" / "p_mod"
    mod_dir.mkdir(parents=True)
    (mod_dir / "manifest.yaml").write_text(
        "category: consumption_product\nbuilder: '  generic_composite_product  '\n",
        encoding="utf-8",
    )
    try:
        cat = ModuleCatalog.from_workspace_namespaces([("ws_strip_ns", ns_dir)])
        resolver = BuilderResolver(module_catalog=cat)
        bp = cat.blueprints["ws_strip_ns.products.p_mod"]
        with pytest.warns(DeprecationWarning, match="flat_product"):
            cls1 = resolver.resolve_module_builder(bp.manifest, blueprint=bp)
        assert cls1 is GenericProductBuilder

        unpadded_manifest = ManifestConfig(
            category=ModuleCategory.COMPOSITE_PRODUCT,
            builder="generic_composite_product",
        )
        with warnings.catch_warnings():
            warnings.simplefilter("error", DeprecationWarning)
            cls2 = resolver.resolve_module_builder(
                unpadded_manifest,
                module_path=bp.module_path,
                module_dir=bp.module_dir,
            )
        assert cls2 is GenericProductBuilder
        assert len(resolver._module_builder_cache) == 1
    finally:
        LocalNamespaceFinder.reconcile(())

    class BadTableSettings(pydantic.BaseModel):
        unrelated: int = 1

    with pytest.raises(TypeError, match="FoundationTableSettingsProtocol"):

        class InvalidFoundationBuilder(FoundationBuilder):
            plugin_id = "bad_fnd"
            table_settings_schema = BadTableSettings

            def build(self, node: Any, ctx: Any) -> None:
                pass


def test_catalog_service_get_tables_for_module_2part_case_insensitive_and_nonexistent() -> None:
    """`CatalogService.get_tables_for_module` resolves 2-part mixed-case table bindings without
    leaking sibling tables from the same `analytics_hub` catalog.
    """
    from common.schemas.config_schema import AnalyticsHubCatalogConfig
    from common.services.catalog_service import CatalogService

    ah_cat = AnalyticsHubCatalogConfig.model_validate(
        {
            "id": "ah_cat",
            "type": "analytics_hub",
            "connectionSettings": {"projectId": "p-hub", "datasetId": "ds_hub"},
            "inlineTableSettings": {"tables": ["customers_md", "orders_md", "items-md"]},
        }
    )
    svc = CatalogService((ah_cat,))
    assert svc.get_tables_for_module("ah_cat") == {"customers_md", "orders_md", "items-md"}
    assert svc.get_tables_for_module("ah_cat.customers_md") == {"customers_md"}
    assert svc.get_tables_for_module("  ah_cat.Customers_MD  ") == {"customers_md"}
    assert svc.get_tables_for_module("ah_cat.Items-MD") == {"items-md"}
    assert svc.get_tables_for_module("ah_cat.Items_MD") == {"items-md"}
    assert svc.get_tables_for_module("ah_cat.NonExistent") == set()

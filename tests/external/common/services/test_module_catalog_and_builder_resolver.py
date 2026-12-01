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

"""Comprehensive unit tests for ModuleCatalog and BuilderResolver (ADR-03 §1, ADR-05 §2-§3)."""

from __future__ import annotations

import abc
import pathlib
import sys
from collections.abc import Generator
from typing import Any
from unittest import mock

import pytest
import yaml

from common.builders.analytics_hub_catalog_builder import AnalyticsHubCatalogBuilder
from common.builders.base import (
    BaseBuilder,
    BuildContext,
    CatalogBuilder,
    ModuleBuilder,
)
from common.builders.flat_product_builder import FlatProductBuilder
from common.builders.generic_product_builder import GenericProductBuilder
from common.builders.lakehouse_catalog_builder import LakehouseCatalogBuilder
from common.builders.versioned_product_builder import VersionedProductBuilder
from common.errors import CortexConfigError
from common.schemas.config_schema import NamespaceConfig
from common.schemas.enums import ModuleCategory
from common.schemas.manifest_schema import ManifestConfig
from common.services.builder_resolver import (
    BuilderResolver,
    PluginOverrides,
    _declared_plugin_names,
)
from common.services.module_catalog import ModuleCatalog
from common.services.namespace_import import LocalNamespaceFinder

pytestmark = [
    pytest.mark.filterwarnings("ignore:Blueprint-local builder module:DeprecationWarning"),
    pytest.mark.filterwarnings("ignore:Nested shared builders directory:DeprecationWarning"),
    pytest.mark.filterwarnings(
        "ignore:Builder alias 'generic_product' is deprecated:DeprecationWarning"
    ),
    pytest.mark.filterwarnings(
        "ignore:Builder alias 'generic_composite_product' is deprecated:DeprecationWarning"
    ),
]


@pytest.fixture(autouse=True)
def _restore_default_mounts() -> Generator[None]:
    """Ensures every test leaves LocalNamespaceFinder in its clean default state."""
    LocalNamespaceFinder.reconcile(())
    yield
    LocalNamespaceFinder.reconcile(())


def _write_yaml(path: pathlib.Path, data: Any) -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def _write_py(path: pathlib.Path, code: str) -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(code, encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# Manifest schema backward-compatibility
# ---------------------------------------------------------------------------


def test_manifest_config_ignores_legacy_type_field() -> None:
    """7.0 manifest dicts carrying a deprecated 'type' key validate cleanly via extra='ignore'."""
    with pytest.warns(DeprecationWarning, match="'type' .* in manifest.yaml is deprecated"):
        manifest = ManifestConfig.model_validate(
            {
                "type": "legacy_orders",
                "category": "source_aligned_product",
                "builder": "generic_product",
            }
        )
    assert manifest.category == ModuleCategory.FOUNDATIONAL_PRODUCT
    assert manifest.builder == "generic_product"
    assert not hasattr(manifest, "type")
    assert "type" not in manifest.model_dump()


# ---------------------------------------------------------------------------
# ModuleCatalog tests
# ---------------------------------------------------------------------------


def test_module_catalog_prunes_skip_dirs_and_supports_arbitrary_depth(
    tmp_path: pathlib.Path,
) -> None:
    ns_root = tmp_path / "acme"

    # Arbitrary path depths: 1 segment, 2 segments, 5 segments
    _write_yaml(ns_root / "flat_mod" / "manifest.yaml", {"category": "consumption_product"})
    _write_yaml(
        ns_root / "erp" / "orders" / "manifest.yaml",
        {"category": "source_aligned_product"},
    )
    deep_dir = ns_root / "dom" / "sub" / "tier" / "area" / "deep_mod"
    _write_yaml(deep_dir / "manifest.yaml", {"category": "foundation", "builder": "local_fnd"})
    _write_py(deep_dir / "builder.py", "# placeholder\n")

    # Shared builders at different depths (ignoring __init__.py and _private.py)
    _write_py(ns_root / "builders" / "__init__.py", "")
    _write_py(ns_root / "builders" / "_helper.py", "")
    _write_py(ns_root / "builders" / "alpha.py", "")
    _write_py(ns_root / "dom" / "builders" / "beta.py", "")

    # Files inside pruned/hidden directories must NEVER be indexed
    for skipped in (
        "definitions",
        "annotations",
        "assertions",
        "includes",
        "__pycache__",
        ".git",
        ".hidden",
    ):
        _write_yaml(
            deep_dir / skipped / "bogus" / "manifest.yaml",
            {"category": "consumption_product"},
        )
        _write_py(ns_root / skipped / "builders" / "ignored.py", "")

    catalog = ModuleCatalog([("acme", ns_root)])
    assert set(catalog.blueprints.keys()) == {
        "acme.flat_mod",
        "acme.erp.orders",
        "acme.dom.sub.tier.area.deep_mod",
    }
    deep_entry = catalog.get_blueprint("acme.dom.sub.tier.area.deep_mod")
    assert deep_entry is not None
    assert deep_entry.namespace == "acme"
    assert deep_entry.module_dir == deep_dir.resolve()
    assert deep_entry.local_builder_module == "acme.dom.sub.tier.area.deep_mod.builder"

    assert catalog.get_shared_builder_modules("acme") == (
        "acme.builders.alpha",
        "acme.dom.builders.beta",
    )


def test_module_catalog_single_root_blueprint_isolation_with_shared_builder_fallback(
    tmp_path: pathlib.Path,
) -> None:
    custom_cortex = tmp_path / "custom_cortex"
    _write_yaml(
        custom_cortex / "only_custom" / "manifest.yaml",
        {"category": "consumption_product"},
    )
    _write_py(custom_cortex / "builders" / "custom_shared.py", "")

    # Simulate a fake built-in fallback shared builder module under a temp builtin copy
    catalog = ModuleCatalog.from_workspace_namespaces(
        [NamespaceConfig(name="cortex", path=str(custom_cortex))]
    )
    cortex_blueprints = [k for k in catalog.blueprints if k.startswith("cortex.")]
    # Must NOT pick up the ~75 shipped cortex blueprints when cortex is redeclared!
    assert cortex_blueprints == ["cortex.only_custom"]
    # Unconfigured built-in namespaces are still seeded by from_workspace_namespaces.
    assert any(k.startswith("cortex_samples.") for k in catalog.blueprints)

    primary, fallback = catalog.get_shared_builder_module_tiers("cortex")
    assert primary == ("cortex.builders.custom_shared",)
    assert isinstance(fallback, tuple)


def test_module_catalog_records_invalid_manifest_with_warning_without_aborting_scan(
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    ns_root = tmp_path / "bad_ns"
    _write_yaml(ns_root / "broken" / "manifest.yaml", {"category": "not_a_real_category"})
    _write_yaml(
        ns_root / "healthy" / "manifest.yaml",
        {"category": "source_aligned_product", "builder": "generic_product"},
    )
    with caplog.at_level("WARNING"):
        catalog = ModuleCatalog([("bad_ns", ns_root)])
    assert "Skipping invalid manifest" in caplog.text
    assert "bad_ns.broken" not in catalog.blueprints
    assert "bad_ns.healthy" in catalog.blueprints
    err = catalog.get_manifest_error("bad_ns.broken")
    assert isinstance(err, CortexConfigError)
    assert "Invalid manifest" in str(err)


# ---------------------------------------------------------------------------
# BuilderResolver: cls.__dict__ non-inheritance & catalog resolution
# ---------------------------------------------------------------------------


def test_declared_plugin_names_reads_strictly_from_cls_dict() -> None:
    class ChildWithoutOwnIds(FlatProductBuilder):
        pass

    assert FlatProductBuilder.plugin_id == "flat_product"
    assert FlatProductBuilder.legacy_aliases == ("sap_bdc_product",)
    assert GenericProductBuilder.plugin_id is None
    primary, active, legacy = _declared_plugin_names(ChildWithoutOwnIds)
    assert primary is None
    assert active == ()
    assert legacy == ()


def test_resolve_catalog_builder_builtins_overrides_guards_and_suggestions() -> None:
    resolver = BuilderResolver()
    assert resolver.resolve_catalog_builder("lakehouse_delta_share") is LakehouseCatalogBuilder
    assert resolver.resolve_catalog_builder("analytics_hub") is AnalyticsHubCatalogBuilder

    class CustomCatalogBuilder(CatalogBuilder):
        def build(self, node: Any, ctx: BuildContext) -> None:
            del node, ctx

    override_resolver = BuilderResolver(
        plugin_overrides=PluginOverrides(catalog_builders={"analytics_hub": CustomCatalogBuilder})
    )
    assert override_resolver.resolve_catalog_builder("analytics_hub") is CustomCatalogBuilder

    # Rejects ModuleBuilder passed where CatalogBuilder is required
    bad_resolver = BuilderResolver(
        plugin_overrides=PluginOverrides(
            catalog_builders={"bad_cat": GenericProductBuilder}  # type: ignore[dict-item]
        )
    )
    with pytest.raises(CortexConfigError, match="is a module builder, not a catalog builder"):
        bad_resolver.resolve_catalog_builder("bad_cat")

    # Helpful typo suggestion
    with pytest.raises(CortexConfigError, match="analytics_hub"):
        resolver.resolve_catalog_builder("analytic_hub")


# ---------------------------------------------------------------------------
# BuilderResolver: All 7 module builder precedence tiers
# ---------------------------------------------------------------------------


def test_all_builtin_builders_and_legacy_aliases_resolve() -> None:
    catalog = ModuleCatalog.from_workspace_namespaces(())
    from cortex.builders.sap_foundation_builder import SapDataFoundationBuilder
    from cortex.builders.sfdc_foundation_builder import SfdcFoundationBuilder
    from cortex.builders.sfdc_product_builder import SfdcProductBuilder

    from common.builders.sap_product_builder import SapProductBuilder

    resolver = BuilderResolver(module_catalog=catalog)
    sap_fnd_bp = catalog.get_blueprint("cortex.sap.foundations.sap")
    sfdc_fnd_bp = catalog.get_blueprint("cortex.sfdc.foundations.sfdc")
    sap_prod_bp = catalog.get_blueprint("cortex.sap.products.sales_documents")
    assert sap_fnd_bp and sfdc_fnd_bp and sap_prod_bp

    fnd = ManifestConfig(category=ModuleCategory.FOUNDATION, builder="cortex.sap_foundation")
    assert resolver.resolve_module_builder(fnd) is SapDataFoundationBuilder
    assert (
        resolver.resolve_module_builder(
            ManifestConfig(category=ModuleCategory.FOUNDATION, builder="sap_foundation"),
            blueprint=sap_fnd_bp,
        )
        is SapDataFoundationBuilder
    )

    sfdc_fnd = ManifestConfig(category=ModuleCategory.FOUNDATION, builder="cortex.sfdc_foundation")
    assert resolver.resolve_module_builder(sfdc_fnd) is SfdcFoundationBuilder

    for key, expected in (
        ("flat_product", FlatProductBuilder),
        ("versioned_product", VersionedProductBuilder),
        ("sap_product", SapProductBuilder),
        ("cortex.sap_product", SapProductBuilder),
        ("cortex.sfdc_product", SfdcProductBuilder),
    ):
        m = ManifestConfig(category=ModuleCategory.FOUNDATIONAL_PRODUCT, builder=key)
        assert resolver.resolve_module_builder(m) is expected

    for legacy_key, expected in (
        ("generic_product", GenericProductBuilder),
        ("composite_product", GenericProductBuilder),
        ("generic_composite_product", GenericProductBuilder),
        ("sap_bdc_product", FlatProductBuilder),
        ("cortex.sap_bdc_product", FlatProductBuilder),
    ):
        m = ManifestConfig(category=ModuleCategory.FOUNDATIONAL_PRODUCT, builder=legacy_key)
        with pytest.warns(DeprecationWarning, match="flat_product"):
            assert resolver.resolve_module_builder(m) is expected

    # Bare cortex-only `sfdc_product` fails without cortex context, succeeds inside cortex
    with pytest.raises(CortexConfigError, match="sfdc_product"):
        resolver.resolve_module_builder(
            ManifestConfig(category=ModuleCategory.FOUNDATIONAL_PRODUCT, builder="sfdc_product")
        )

    for ns_key, expected in (
        ("sap_product", SapProductBuilder),
        ("sfdc_product", SfdcProductBuilder),
    ):
        m = ManifestConfig(category=ModuleCategory.FOUNDATIONAL_PRODUCT, builder=ns_key)
        assert resolver.resolve_module_builder(m, blueprint=sap_prod_bp) is expected

    with pytest.warns(DeprecationWarning, match="flat_product"):
        assert (
            resolver.resolve_module_builder(
                ManifestConfig(
                    category=ModuleCategory.FOUNDATIONAL_PRODUCT, builder="sap_bdc_product"
                ),
                blueprint=sap_prod_bp,
            )
            is FlatProductBuilder
        )

    with pytest.warns(DeprecationWarning, match="sfdc_foundation"):
        cls_sfdc = resolver.resolve_module_builder(
            ManifestConfig(category=ModuleCategory.FOUNDATION, builder="sfdc"),
            blueprint=sfdc_fnd_bp,
        )
        assert cls_sfdc is SfdcFoundationBuilder

    assert _declared_plugin_names(SapProductBuilder)[2] == ()
    assert FlatProductBuilder.legacy_aliases == ("sap_bdc_product",)
    assert _declared_plugin_names(SapDataFoundationBuilder)[2] == ()
    assert _declared_plugin_names(SfdcProductBuilder)[2] == ()
    assert SfdcFoundationBuilder.legacy_aliases == ("sfdc",)

    # Unqualified built-in SDK domain builders resolve across all namespaces with 0 warnings
    cls_cross = resolver.resolve_module_builder(
        ManifestConfig(category=ModuleCategory.FOUNDATIONAL_PRODUCT, builder="sap_product"),
        module_path="cortex_samples.products.demo",
    )
    assert cls_cross is SapProductBuilder


def test_precedence_tiers_overrides_local_shared_cross_ns_and_colon(
    tmp_path: pathlib.Path,
) -> None:
    acme_root = tmp_path / "acme"
    partner_root = tmp_path / "partner"

    # Shared builder in acme
    _write_py(
        acme_root / "builders" / "shared_prod.py",
        "from common.sdk import FlatProductBuilder\n"
        "class AcmeSharedBuilder(FlatProductBuilder):\n"
        "    plugin_id = 'shared_id'\n"
        "    plugin_aliases = ('acme_alias',)\n",
    )

    # Module with local builder sharing 'shared_id' -> Tier 4 must beat Tier 5!
    mod_dir = acme_root / "sales" / "orders"
    _write_yaml(
        mod_dir / "manifest.yaml",
        {"category": "source_aligned_product", "builder": "shared_id"},
    )
    _write_py(
        mod_dir / "builder.py",
        "from common.sdk import FlatProductBuilder\n"
        "class LocalOrdersBuilder(FlatProductBuilder):\n"
        "    plugin_id = 'shared_id'\n"
        "    legacy_aliases = ('orders_legacy_v0',)\n",
    )

    # Module using shared builder without local builder.py
    mod2_dir = acme_root / "sales" / "invoices"
    _write_yaml(
        mod2_dir / "manifest.yaml",
        {"category": "source_aligned_product", "builder": "acme_alias"},
    )

    # Shared builder in partner namespace for Tier 3 cross-namespace lookup
    _write_py(
        partner_root / "builders" / "ext.py",
        "from common.sdk import FlatProductBuilder\n"
        "class PartnerBuilder(FlatProductBuilder):\n"
        "    plugin_id = 'partner_prod'\n",
    )

    LocalNamespaceFinder.reconcile([("acme", acme_root), ("partner", partner_root)])
    catalog = ModuleCatalog([("acme", acme_root), ("partner", partner_root)])
    resolver = BuilderResolver(module_catalog=catalog)

    orders_bp = catalog.get_blueprint("acme.sales.orders")
    invoices_bp = catalog.get_blueprint("acme.sales.invoices")
    assert orders_bp is not None and invoices_bp is not None

    # Tier 4 beats Tier 5
    cls_local = resolver.resolve_module_builder(orders_bp.manifest, blueprint=orders_bp)
    assert cls_local.__name__ == "LocalOrdersBuilder"

    # Tier 5 resolves alias in current_ns
    cls_shared = resolver.resolve_module_builder(invoices_bp.manifest, blueprint=invoices_bp)
    assert cls_shared.__name__ == "AcmeSharedBuilder"

    # Tier 3 same-namespace <current_ns>.<name> resolves; cross-namespace is rejected
    same_ns_m = ManifestConfig(
        category=ModuleCategory.FOUNDATIONAL_PRODUCT, builder="acme.acme_alias"
    )
    cls_same_ns = resolver.resolve_module_builder(same_ns_m, blueprint=invoices_bp)
    assert cls_same_ns.__name__ == "AcmeSharedBuilder"

    cross_m = ManifestConfig(
        category=ModuleCategory.FOUNDATIONAL_PRODUCT, builder="partner.partner_prod"
    )
    with pytest.raises(CortexConfigError, match="Cross-namespace builder reference"):
        resolver.resolve_module_builder(cross_m, blueprint=invoices_bp)
    cls_partner = resolver.resolve_module_builder(cross_m, module_path="partner.sales.orders")
    assert cls_partner.__name__ == "PartnerBuilder"

    # Single-segment builder matching a namespace name ('partner') is NOT treated as cross-ns
    with pytest.raises(CortexConfigError, match="Unknown builder 'partner'"):
        resolver.resolve_module_builder(
            ManifestConfig(category=ModuleCategory.FOUNDATIONAL_PRODUCT, builder="partner"),
            blueprint=invoices_bp,
        )

    # Tier 2 explicit pkg.mod:ClassName (same-namespace allowed, cross-namespace rejected)
    colon_same_m = ManifestConfig(
        category=ModuleCategory.FOUNDATIONAL_PRODUCT,
        builder="acme.builders.shared_prod:AcmeSharedBuilder",
    )
    cls_colon = resolver.resolve_module_builder(colon_same_m, blueprint=invoices_bp)
    assert cls_colon.__name__ == "AcmeSharedBuilder"

    colon_cross_m = ManifestConfig(
        category=ModuleCategory.FOUNDATIONAL_PRODUCT,
        builder="partner.builders.ext:PartnerBuilder",
    )
    with pytest.raises(CortexConfigError, match="Cross-namespace builder reference"):
        resolver.resolve_module_builder(colon_cross_m, blueprint=invoices_bp)

    # Tier 1 PluginOverrides (<locals> class) beats Tier 4 local builder
    class LocalTestOverrideBuilder(FlatProductBuilder):
        pass

    override_resolver = BuilderResolver(
        module_catalog=catalog,
        plugin_overrides=PluginOverrides(builders={"shared_id": LocalTestOverrideBuilder}),
    )
    assert (
        override_resolver.resolve_module_builder(orders_bp.manifest, blueprint=orders_bp)
        is LocalTestOverrideBuilder
    )

    # Tier 7 local legacy alias emits DeprecationWarning
    with pytest.warns(DeprecationWarning, match="shared_id"):
        cls_leg = resolver.resolve_module_builder(
            ManifestConfig(
                category=ModuleCategory.FOUNDATIONAL_PRODUCT, builder="orders_legacy_v0"
            ),
            blueprint=orders_bp,
        )
        assert cls_leg.__name__ == "LocalOrdersBuilder"


def test_omitted_manifest_builder_resolves_unique_local_class_and_rejects_ambiguity(
    tmp_path: pathlib.Path,
) -> None:
    ns_root = tmp_path / "acme"

    # Unique local class
    ok_dir = ns_root / "uniq_mod"
    _write_yaml(ok_dir / "manifest.yaml", {"category": "consumption_product"})
    _write_py(
        ok_dir / "builder.py",
        "from common.sdk import FlatProductBuilder\n"
        "class SoleLocalBuilder(FlatProductBuilder):\n"
        "    pass\n",
    )

    # Ambiguous (>1 local builder classes)
    amb_dir = ns_root / "amb_mod"
    _write_yaml(amb_dir / "manifest.yaml", {"category": "consumption_product"})
    _write_py(
        amb_dir / "builder.py",
        "from common.sdk import FlatProductBuilder\n"
        "class BuilderA(FlatProductBuilder):\n    plugin_id = 'a'\n"
        "class BuilderB(FlatProductBuilder):\n    plugin_id = 'b'\n",
    )

    # Missing builder field and no local builder.py
    none_dir = ns_root / "none_mod"
    _write_yaml(none_dir / "manifest.yaml", {"category": "consumption_product"})

    LocalNamespaceFinder.reconcile([("acme", ns_root)])
    catalog = ModuleCatalog([("acme", ns_root)])
    resolver = BuilderResolver(module_catalog=catalog)

    ok_bp = catalog.get_blueprint("acme.uniq_mod")
    amb_bp = catalog.get_blueprint("acme.amb_mod")
    none_bp = catalog.get_blueprint("acme.none_mod")
    assert ok_bp and amb_bp and none_bp

    assert (
        resolver.resolve_module_builder(ok_bp.manifest, blueprint=ok_bp).__name__
        == "SoleLocalBuilder"
    )
    with pytest.raises(CortexConfigError, match="Multiple builder classes"):
        resolver.resolve_module_builder(amb_bp.manifest, blueprint=amb_bp)
    with pytest.raises(CortexConfigError, match="No 'builder' specified"):
        resolver.resolve_module_builder(none_bp.manifest, blueprint=none_bp)


def test_colon_ref_rejects_unmounted_root_strictly_before_import_module() -> None:
    resolver = BuilderResolver()
    for forbidden_ref in (
        "os:system",
        "subprocess:Popen",
        "common.builders.generic_product_builder:GenericProductBuilder",
        "unmounted_evil_pkg.payload:ExploitBuilder",
    ):
        manifest = ManifestConfig(
            category=ModuleCategory.FOUNDATIONAL_PRODUCT, builder=forbidden_ref
        )
        with (
            mock.patch("common.services.builder_resolver.importlib.import_module") as spy_import,
            pytest.raises(CortexConfigError, match="targets unmounted package"),
        ):
            resolver.resolve_module_builder(manifest)
        spy_import.assert_not_called()


def test_shared_builder_duplicate_plugin_id_collision_and_primary_over_fallback(
    tmp_path: pathlib.Path,
) -> None:
    # 1. Duplicate plugin_id within same namespace raises collision error
    dup_root = tmp_path / "dup_ns"
    _write_py(
        dup_root / "builders" / "one.py",
        "from common.sdk import FlatProductBuilder\n"
        "class OneBuilder(FlatProductBuilder):\n    plugin_id = 'collide_me'\n",
    )
    _write_py(
        dup_root / "sub" / "builders" / "two.py",
        "from common.sdk import FlatProductBuilder\n"
        "class TwoBuilder(FlatProductBuilder):\n    plugin_id = 'collide_me'\n",
    )
    _write_yaml(
        dup_root / "prod" / "manifest.yaml",
        {"category": "source_aligned_product", "builder": "collide_me"},
    )
    LocalNamespaceFinder.reconcile([("dup_ns", dup_root)])
    dup_cat = ModuleCatalog([("dup_ns", dup_root)])
    dup_bp = dup_cat.get_blueprint("dup_ns.prod")
    assert dup_bp is not None
    with pytest.raises(CortexConfigError, match="Ambiguous builder identifier 'collide_me'"):
        BuilderResolver(module_catalog=dup_cat).resolve_module_builder(
            dup_bp.manifest, blueprint=dup_bp
        )


def test_entry_point_builder_resolution(tmp_path: pathlib.Path) -> None:
    class EpProductBuilder(FlatProductBuilder):
        plugin_id = "ep_custom_product"
        plugin_aliases = ("ep_alias",)

    fake_ep = mock.MagicMock()
    fake_ep.name = "ep_custom"
    fake_ep.value = "ep_pkg.builders:EpProductBuilder"
    fake_ep.module = "ep_pkg.builders"
    fake_ep.load.return_value = EpProductBuilder

    with mock.patch(
        "common.services.builder_resolver._builder_entry_points", return_value=(fake_ep,)
    ):
        resolver = BuilderResolver()
        m = ManifestConfig(
            category=ModuleCategory.FOUNDATIONAL_PRODUCT, builder="ep_custom_product"
        )
        assert resolver.resolve_module_builder(m) is EpProductBuilder
        m_alias = ManifestConfig(category=ModuleCategory.FOUNDATIONAL_PRODUCT, builder="ep_alias")
        assert resolver.resolve_module_builder(m_alias) is EpProductBuilder


# ---------------------------------------------------------------------------
# Strict 3-way subtyping guards & non-swallowing error propagation
# ---------------------------------------------------------------------------


def test_subtyping_guards_reject_invalid_hierarchies_with_actionable_hints() -> None:
    from cortex.builders.sap_foundation_builder import SapDataFoundationBuilder

    class DirectBaseSubclass(BaseBuilder[Any]):
        def build(self, node: Any, ctx: BuildContext) -> None:
            del node, ctx

    class DirectModuleSubclass(ModuleBuilder[Any]):
        def build(self, node: Any, ctx: BuildContext) -> None:
            del node, ctx

    class AbstractProductSubclass(FlatProductBuilder):
        @abc.abstractmethod
        def must_implement(self) -> None: ...

    class NotABuilderAtAll:
        pass

    overrides = PluginOverrides(
        builders={
            "direct_base": DirectBaseSubclass,  # type: ignore[dict-item]
            "direct_mod": DirectModuleSubclass,
            "as_catalog": AnalyticsHubCatalogBuilder,  # type: ignore[dict-item]
            "prod_only": GenericProductBuilder,
            "fnd_only": SapDataFoundationBuilder,
            "abstract_prod": AbstractProductSubclass,  # type: ignore[type-abstract]
            "not_builder": NotABuilderAtAll,  # type: ignore[dict-item]
        }
    )
    resolver = BuilderResolver(plugin_overrides=overrides)
    prod_cat = ModuleCategory.FOUNDATIONAL_PRODUCT
    fnd_cat = ModuleCategory.FOUNDATION

    # BaseBuilder directly -> hint points to FlatProductBuilder
    with pytest.raises(CortexConfigError, match="must subclass FlatProductBuilder") as e1:
        resolver.resolve_module_builder(ManifestConfig(category=prod_cat, builder="direct_base"))
    assert "FlatProductBuilder" in (e1.value.hint or "")

    # ModuleBuilder directly -> hint points to FoundationBuilder
    with pytest.raises(CortexConfigError, match="must subclass FoundationBuilder") as e2:
        resolver.resolve_module_builder(ManifestConfig(category=fnd_cat, builder="direct_mod"))
    assert "FoundationBuilder" in (e2.value.hint or "")

    # CatalogBuilder used on a module
    with pytest.raises(CortexConfigError, match="is a CatalogBuilder"):
        resolver.resolve_module_builder(ManifestConfig(category=prod_cat, builder="as_catalog"))

    # FlatProductBuilder used on a foundation
    with pytest.raises(CortexConfigError, match="is a product builder and cannot build foundation"):
        resolver.resolve_module_builder(ManifestConfig(category=fnd_cat, builder="prod_only"))

    # FoundationBuilder used on a product
    with pytest.raises(CortexConfigError, match="is a foundation builder and cannot build product"):
        resolver.resolve_module_builder(ManifestConfig(category=prod_cat, builder="fnd_only"))

    # Abstract class
    with pytest.raises(CortexConfigError, match="is abstract"):
        resolver.resolve_module_builder(ManifestConfig(category=prod_cat, builder="abstract_prod"))

    # Unrelated class
    with pytest.raises(CortexConfigError, match="does not subclass FlatProductBuilder"):
        resolver.resolve_module_builder(ManifestConfig(category=prod_cat, builder="not_builder"))


def test_real_syntax_and_transitive_import_errors_in_candidate_builders_never_swallowed(
    tmp_path: pathlib.Path,
) -> None:
    syntax_ns = tmp_path / "syn_ns"
    _write_py(syntax_ns / "builders" / "broken_syn.py", "def oops(:\n    pass\n")
    _write_yaml(
        syntax_ns / "mod" / "manifest.yaml",
        {"category": "consumption_product", "builder": "anything"},
    )

    LocalNamespaceFinder.reconcile([("syn_ns", syntax_ns)])
    syn_cat = ModuleCatalog([("syn_ns", syntax_ns)])
    syn_bp = syn_cat.get_blueprint("syn_ns.mod")
    assert syn_bp is not None
    with pytest.raises(CortexConfigError, match=r"syn_ns\.builders\.broken_syn") as syn_exc:
        BuilderResolver(module_catalog=syn_cat).resolve_module_builder(
            syn_bp.manifest, blueprint=syn_bp
        )
    assert isinstance(syn_exc.value.__cause__, SyntaxError)

    imp_ns = tmp_path / "imp_ns"
    _write_py(
        imp_ns / "builders" / "broken_imp.py",
        "import nonexistent_third_party_dependency_xyz_123\n",
    )
    _write_yaml(
        imp_ns / "mod" / "manifest.yaml",
        {"category": "consumption_product", "builder": "anything"},
    )
    LocalNamespaceFinder.reconcile([("imp_ns", imp_ns)])
    imp_cat = ModuleCatalog([("imp_ns", imp_ns)])
    imp_bp = imp_cat.get_blueprint("imp_ns.mod")
    assert imp_bp is not None
    with pytest.raises(
        CortexConfigError,
        match="nonexistent_third_party_dependency_xyz_123",
    ) as imp_exc:
        BuilderResolver(module_catalog=imp_cat).resolve_module_builder(
            imp_bp.manifest, blueprint=imp_bp
        )
    assert isinstance(imp_exc.value.__cause__, ModuleNotFoundError)


def test_miss_hint_includes_difflib_suggestions_and_available_identifiers() -> None:
    resolver = BuilderResolver()
    with pytest.raises(CortexConfigError) as exc_info:
        resolver.resolve_module_builder(
            ManifestConfig(category=ModuleCategory.FOUNDATIONAL_PRODUCT, builder="flat_prodct")
        )
    hint = exc_info.value.hint or ""
    assert "Did you mean: 'flat_product'" in hint
    assert "Available identifiers:" in hint


def test_broken_builder_entry_point_ignored_during_alias_scan_but_raises_on_exact_match(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # CRITICAL-2: speculative alias scanning skips broken entry points while exact hits raise.
    class HealthyEpBuilder(FlatProductBuilder):
        plugin_id = "healthy_ep_id"
        plugin_aliases = ("healthy_ep_alias",)

    broken_ep = mock.MagicMock()
    broken_ep.name = "broken_ep_builder"
    broken_ep.value = "broken_pkg.mod:MissingBuilder"
    broken_ep.module = "broken_pkg.mod"
    broken_ep.load.side_effect = ImportError("missing optional broken_pkg dependency")

    healthy_ep = mock.MagicMock()
    healthy_ep.name = "healthy_ep_builder"
    healthy_ep.value = "healthy_pkg.mod:HealthyEpBuilder"
    healthy_ep.module = "healthy_pkg.mod"
    healthy_ep.load.return_value = HealthyEpBuilder

    with (
        caplog.at_level("WARNING"),
        mock.patch(
            "common.services.builder_resolver._builder_entry_points",
            return_value=(broken_ep, healthy_ep),
        ),
    ):
        resolver = BuilderResolver()
        prod_cat = ModuleCategory.FOUNDATIONAL_PRODUCT
        assert (
            resolver.resolve_module_builder(
                ManifestConfig(category=prod_cat, builder="healthy_ep_alias")
            )
            is HealthyEpBuilder
        )
        assert "Skipping broken 'cortex.builders' entry point 'broken_ep_builder'" in caplog.text

        with pytest.raises(CortexConfigError, match="Unknown builder 'does_not_exist'"):
            resolver.resolve_module_builder(
                ManifestConfig(category=prod_cat, builder="does_not_exist")
            )

        with pytest.raises(
            CortexConfigError, match="missing optional broken_pkg dependency"
        ) as ep_exc:
            resolver.resolve_module_builder(
                ManifestConfig(category=prod_cat, builder="broken_ep_builder")
            )
        assert isinstance(ep_exc.value.__cause__, ImportError)


def test_entry_point_in_reserved_or_stdlib_package_never_unlocks_tier2_explicit_imports() -> None:
    # Entry points under reserved/stdlib packages must not unlock Tier 2 modules.
    from common.services.builder_resolver import _entry_point_modules

    bad_eps = []
    for mod_name in ("common.builders.custom", "tools.helper", "tests.fake", "json.decoder"):
        ep = mock.MagicMock()
        ep.name = f"ep_{mod_name}"
        ep.module = mod_name
        ep.value = f"{mod_name}:Cls"
        bad_eps.append(ep)

    with mock.patch(
        "common.services.builder_resolver._builder_entry_points",
        return_value=tuple(bad_eps),
    ):
        assert _entry_point_modules() == frozenset()
        resolver = BuilderResolver()
        with mock.patch("importlib.import_module") as spy_import:
            for ref in (
                "common.builders.generic_product_builder:GenericProductBuilder",
                "tools.build:DataformBuilder",
                "tests.conftest:Anything",
                "json:JSONDecoder",
            ):
                with pytest.raises(CortexConfigError, match="targets unmounted package"):
                    resolver.resolve_module_builder(
                        ManifestConfig(category=ModuleCategory.FOUNDATIONAL_PRODUCT, builder=ref)
                    )
            spy_import.assert_not_called()


def test_config_loader_resolves_foundation_builder_settings_for_subclasses_implicit_and_cross_ns(
    tmp_path: pathlib.Path,
) -> None:
    from cortex.builders.sfdc_foundation_builder import SfdcFoundationBuilder
    from cortex.schemas.sap_foundation_schemas import SAPModuleSettings

    from common.services.config_loader import ConfigLoader

    ns_root = tmp_path / "acme_fnd"

    # 1. Implicit ./builder.py subclassing SapDataFoundationBuilder (no builder: in manifest)
    _write_yaml(
        ns_root / "foundations" / "implicit_sap" / "manifest.yaml",
        {"category": "foundation"},
    )
    _write_yaml(
        ns_root / "foundations" / "implicit_sap" / "table_settings.default.yaml",
        {"common": []},
    )
    _write_py(
        ns_root / "foundations" / "implicit_sap" / "builder.py",
        "from cortex.builders.sap_foundation_builder import SapDataFoundationBuilder\n"
        "class ImplicitSapExtBuilder(SapDataFoundationBuilder):\n"
        "    pass\n",
    )

    # 2. Explicit custom class reference subclassing SapDataFoundationBuilder
    _write_py(
        ns_root / "builders" / "ext_sap.py",
        "from cortex.builders.sap_foundation_builder import SapDataFoundationBuilder\n"
        "from cortex.builders.sfdc_foundation_builder import SfdcFoundationBuilder\n"
        "class ExplicitSapExtBuilder(SapDataFoundationBuilder):\n"
        "    plugin_id = 'ext_sap_fnd'\n"
        "class ExplicitSfdcExtBuilder(SfdcFoundationBuilder):\n"
        "    plugin_id = 'ext_sfdc_fnd'\n",
    )
    _write_yaml(
        ns_root / "foundations" / "explicit_sap" / "manifest.yaml",
        {"category": "foundation", "builder": "acme_fnd.builders.ext_sap:ExplicitSapExtBuilder"},
    )
    _write_yaml(
        ns_root / "foundations" / "explicit_sap" / "table_settings.default.yaml",
        {"common": []},
    )

    # 3. Custom SFDC foundation referencing namespace-local subclass of SfdcFoundationBuilder
    _write_yaml(
        ns_root / "foundations" / "custom_sfdc" / "manifest.yaml",
        {"category": "foundation", "builder": "ext_sfdc_fnd"},
    )
    sfdc_ts_path = ns_root / "foundations" / "custom_sfdc" / "table_settings.default.yaml"
    sfdc_ts_path.write_text(
        yaml.safe_dump([{"source": {"tableName": "Account"}}]),
        encoding="utf-8",
    )

    raw_cfg = {
        "data": {
            "bigQueryLocation": "US",
            "namespaces": [{"name": "cortex"}, {"name": "acme_fnd", "path": "acme_fnd"}],
            "datasets": [
                {"id": "raw_ds", "projectId": "demo-proj", "datasetId": "raw_bq"},
                {"id": "cdc_ds", "projectId": "demo-proj", "datasetId": "cdc_bq"},
            ],
            "modules": {
                "foundations": [
                    {
                        "moduleId": "sap_imp",
                        "modulePath": "acme_fnd.foundations.implicit_sap",
                        "dataSourceId": "raw_ds",
                        "dataTargetId": "cdc_ds",
                        "moduleSettings": {"sapVersion": "s4", "mandt": "200"},
                    },
                    {
                        "moduleId": "sap_exp",
                        "modulePath": "acme_fnd.foundations.explicit_sap",
                        "dataSourceId": "raw_ds",
                        "dataTargetId": "cdc_ds",
                        "moduleSettings": {"sapVersion": "ecc", "mandt": "100"},
                    },
                    {
                        "moduleId": "sfdc_leg",
                        "modulePath": "acme_fnd.foundations.custom_sfdc",
                        "dataSourceId": "raw_ds",
                        "dataTargetId": "cdc_ds",
                    },
                ],
                "products": [],
            },
        },
        "deployment": {"targets": []},
    }

    ws, errors = ConfigLoader.load_and_resolve_dict(raw_cfg, config_dir=tmp_path)
    assert errors == []
    assert ws is not None
    sap_imp = ws.get_module("sap_imp")
    sap_exp = ws.get_module("sap_exp")
    sfdc_leg = ws.get_module("sfdc_leg")
    assert sap_imp is not None and isinstance(sap_imp.module_settings, SAPModuleSettings)
    assert sap_imp.module_settings.sap_version == "s4"
    assert sap_exp is not None and isinstance(sap_exp.module_settings, SAPModuleSettings)
    assert sap_exp.module_settings.sap_version == "ecc"
    assert sfdc_leg is not None and issubclass(sfdc_leg.builder_cls, SfdcFoundationBuilder)


def test_from_workspace_namespaces_auto_mounts_and_tier2_hint_lists_only_mounted_roots(
    tmp_path: pathlib.Path,
) -> None:
    # HIGH-2: from_workspace_namespaces reconciles mounts automatically; Tier 2 hints only
    # display genuinely mounted namespaces.
    auto_root = tmp_path / "auto_ns"
    _write_py(
        auto_root / "builders" / "custom.py",
        "from common.builders.generic_product_builder import GenericProductBuilder\n"
        "class AutoMountedBuilder(GenericProductBuilder):\n"
        "    plugin_id = 'auto_mounted_id'\n",
    )
    _write_yaml(
        auto_root / "prod" / "manifest.yaml",
        {"category": "source_aligned_product", "builder": "auto_mounted_id"},
    )

    assert LocalNamespaceFinder.is_mounted("auto_ns") is False
    catalog = ModuleCatalog.from_workspace_namespaces([("auto_ns", auto_root)])
    assert LocalNamespaceFinder.is_mounted("auto_ns") is True

    resolver = BuilderResolver(module_catalog=catalog)
    bp = catalog.get_blueprint("auto_ns.prod")
    assert bp is not None
    cls_shared = resolver.resolve_module_builder(bp.manifest, blueprint=bp)
    assert cls_shared.__name__ == "AutoMountedBuilder"
    cls_explicit = resolver.resolve_module_builder(
        ManifestConfig(
            category=ModuleCategory.FOUNDATIONAL_PRODUCT,
            builder="auto_ns.builders.custom:AutoMountedBuilder",
        )
    )
    assert cls_explicit is cls_shared

    # Construct a raw unmounted ModuleCatalog and verify Tier 2 hint omits unmounted roots.
    LocalNamespaceFinder.reconcile(())
    unmounted_cat = ModuleCatalog()
    with pytest.raises(CortexConfigError, match="targets unmounted package") as exc_info:
        BuilderResolver(module_catalog=unmounted_cat).resolve_module_builder(
            ManifestConfig(
                category=ModuleCategory.FOUNDATIONAL_PRODUCT,
                builder="ghost_unmounted_ns.builders.custom:AutoMountedBuilder",
            )
        )
    hint = exc_info.value.hint or ""
    assert "'cortex'" in hint
    assert "'ghost_unmounted_ns'" not in hint


def test_declared_plugin_names_rejects_bare_string_or_bytes_aliases() -> None:
    # MEDIUM-1: accidental missing trailing comma in tuple raises actionable CortexConfigError.
    class BadPluginAliasesBuilder(FlatProductBuilder):
        plugin_id = "ok_id"
        plugin_aliases = "forgot_comma"  # type: ignore[assignment]

    class BadLegacyAliasesBuilder(FlatProductBuilder):
        plugin_id = "ok_id2"
        legacy_aliases = b"bytes_oops"  # type: ignore[assignment]

    class BadBytearrayAliasesBuilder(FlatProductBuilder):
        plugin_id = "ok_id3"
        plugin_aliases = bytearray(b"ba_oops")  # type: ignore[assignment]

    class BadIntAliasesBuilder(FlatProductBuilder):
        plugin_id = "ok_id4"
        legacy_aliases = 123  # type: ignore[assignment]

    class NoneAliasesBuilder(FlatProductBuilder):
        plugin_id = "ok_id5"
        plugin_aliases = None  # type: ignore[assignment]
        legacy_aliases = None  # type: ignore[assignment]

    with pytest.raises(CortexConfigError, match="declares 'plugin_aliases' as a str") as e1:
        _declared_plugin_names(BadPluginAliasesBuilder)
    assert "trailing comma" in (e1.value.hint or "")

    with pytest.raises(CortexConfigError, match="declares 'legacy_aliases' as a bytes") as e2:
        _declared_plugin_names(BadLegacyAliasesBuilder)
    assert "trailing comma" in (e2.value.hint or "")

    with pytest.raises(CortexConfigError, match="declares 'plugin_aliases' as a bytearray"):
        _declared_plugin_names(BadBytearrayAliasesBuilder)

    with pytest.raises(
        CortexConfigError, match="declares non-iterable 'legacy_aliases' \\(int: 123\\)"
    ):
        _declared_plugin_names(BadIntAliasesBuilder)

    assert _declared_plugin_names(NoneAliasesBuilder) == ("ok_id5", ("ok_id5",), ())


def test_module_catalog_indexes_unconfigured_entry_point_namespaces(
    tmp_path: pathlib.Path,
) -> None:
    # MEDIUM-2: unconfigured cortex.namespaces entry points are indexed by ModuleCatalog.
    import importlib.metadata

    ep_root = tmp_path / "ep_partner"
    _write_py(
        ep_root / "builders" / "shared.py",
        "from common.builders.generic_product_builder import GenericProductBuilder\n"
        "class PartnerEpBuilder(GenericProductBuilder):\n"
        "    plugin_id = 'partner_ep_prod'\n",
    )
    _write_yaml(
        ep_root / "sales" / "orders" / "manifest.yaml",
        {"category": "source_aligned_product", "builder": "partner_ep_prod"},
    )

    fake_ep = mock.MagicMock(spec=importlib.metadata.EntryPoint)
    fake_ep.name = "ep_partner"
    fake_ep.value = "ep_partner_pkg:root"
    fake_ep.load.return_value = ep_root

    def _fake_eps(*, group: str):
        return (fake_ep,) if group == "cortex.namespaces" else ()

    with mock.patch("importlib.metadata.entry_points", side_effect=_fake_eps):
        catalog = ModuleCatalog.from_workspace_namespaces(())
        assert "ep_partner" in catalog.namespaces
        bp = catalog.get_blueprint("ep_partner.sales.orders")
        assert bp is not None
        resolver = BuilderResolver(module_catalog=catalog)
        resolved = resolver.resolve_module_builder(bp.manifest, blueprint=bp)
        assert resolved.__name__ == "PartnerEpBuilder"
        cross = resolver.resolve_module_builder(
            ManifestConfig(
                category=ModuleCategory.FOUNDATIONAL_PRODUCT,
                builder="ep_partner.partner_ep_prod",
            )
        )
        assert cross is resolved


def test_ambiguous_legacy_aliases_within_same_tier_raise_error(
    tmp_path: pathlib.Path,
) -> None:
    # MEDIUM-3: duplicate legacy_aliases across multiple classes in the same tier fail loudly.
    leg_root = tmp_path / "leg_dup"
    _write_py(
        leg_root / "builders" / "first.py",
        "from common.builders.generic_product_builder import GenericProductBuilder\n"
        "class LegacyOne(GenericProductBuilder):\n"
        "    plugin_id = 'leg_one'\n"
        "    legacy_aliases = ('shared_old_name',)\n",
    )
    _write_py(
        leg_root / "builders" / "second.py",
        "from common.builders.generic_product_builder import GenericProductBuilder\n"
        "class LegacyTwo(GenericProductBuilder):\n"
        "    plugin_id = 'leg_two'\n"
        "    legacy_aliases = ('shared_old_name',)\n",
    )
    _write_yaml(
        leg_root / "prod" / "manifest.yaml",
        {"category": "source_aligned_product", "builder": "shared_old_name"},
    )

    catalog = ModuleCatalog.from_workspace_namespaces([("leg_dup", leg_root)])
    bp = catalog.get_blueprint("leg_dup.prod")
    assert bp is not None
    resolver = BuilderResolver(module_catalog=catalog)

    with pytest.raises(CortexConfigError, match="Ambiguous legacy builder alias 'shared_old_name'"):
        resolver.resolve_module_builder(bp.manifest, blueprint=bp)

    with pytest.raises(CortexConfigError, match="Ambiguous legacy builder alias 'shared_old_name'"):
        resolver.resolve_module_builder(
            ManifestConfig(
                category=ModuleCategory.FOUNDATIONAL_PRODUCT,
                builder="leg_dup.shared_old_name",
            )
        )

    # Also verify ambiguity detection across cortex.builders entry-point legacy_aliases.
    class EpLegOne(FlatProductBuilder):
        plugin_id = "ep_leg_1"
        legacy_aliases = ("ep_old_dup",)

    class EpLegTwo(FlatProductBuilder):
        plugin_id = "ep_leg_2"
        legacy_aliases = ("ep_old_dup",)

    ep1 = mock.MagicMock()
    ep1.name = "ep_leg_1"
    ep1.value = "pkg1:EpLegOne"
    ep1.module = "pkg1"
    ep1.load.return_value = EpLegOne

    ep2 = mock.MagicMock()
    ep2.name = "ep_leg_2"
    ep2.value = "pkg2:EpLegTwo"
    ep2.module = "pkg2"
    ep2.load.return_value = EpLegTwo

    with (
        mock.patch(
            "common.services.builder_resolver._builder_entry_points", return_value=(ep1, ep2)
        ),
        pytest.raises(CortexConfigError, match="Ambiguous legacy builder alias 'ep_old_dup'"),
    ):
        BuilderResolver().resolve_module_builder(
            ManifestConfig(category=ModuleCategory.FOUNDATIONAL_PRODUCT, builder="ep_old_dup")
        )


def test_config_loader_handles_broken_manifests_and_malformed_module_path_without_raising(
    tmp_path: pathlib.Path,
) -> None:
    # HIGH-R2-1: ConfigLoader.load_and_resolve_dict must never raise uncaught exceptions on:
    # (1) unreferenced broken WIP manifest.yaml alongside a valid custom foundation,
    # (2) a foundation whose own manifest.yaml has broken YAML, and
    # (3) a foundation entry with non-string modulePath (e.g. ["oops"]).
    from cortex.schemas.sap_foundation_schemas import SAPModuleSettings

    from common.services.config_loader import ConfigLoader

    ns_root = tmp_path / "acme_wip"

    # Valid custom SAP foundation (implicit ./builder.py subclass)
    _write_yaml(
        ns_root / "foundations" / "valid_sap" / "manifest.yaml",
        {"category": "foundation"},
    )
    _write_yaml(
        ns_root / "foundations" / "valid_sap" / "table_settings.default.yaml",
        {"common": []},
    )
    _write_py(
        ns_root / "foundations" / "valid_sap" / "builder.py",
        "from cortex.builders.sap_foundation_builder import SapDataFoundationBuilder\n"
        "class ValidWipSapBuilder(SapDataFoundationBuilder):\n"
        "    pass\n",
    )

    # Unreferenced broken WIP manifest.yaml in the same namespace
    broken_wip_manifest = ns_root / "foundations" / "broken_wip" / "manifest.yaml"
    broken_wip_manifest.parent.mkdir(parents=True, exist_ok=True)
    broken_wip_manifest.write_text("category: [unterminated\n", encoding="utf-8")

    def _base_cfg(foundations: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [{"name": "cortex"}, {"name": "acme_wip", "path": "acme_wip"}],
                "datasets": [
                    {"id": "raw_ds", "projectId": "demo-proj", "datasetId": "raw_bq"},
                    {"id": "cdc_ds", "projectId": "demo-proj", "datasetId": "cdc_bq"},
                ],
                "modules": {"foundations": foundations, "products": []},
            },
            "deployment": {"targets": []},
        }

    # Case (1a): ConfigLoader.load_dict is pure syntactic AST and ignores broken WIP manifests.
    parsed_1, syn_errors_1 = ConfigLoader.load_dict(
        _base_cfg(
            [
                {
                    "moduleId": "sap_ok",
                    "modulePath": "acme_wip.foundations.valid_sap",
                    "dataSourceId": "raw_ds",
                    "dataTargetId": "cdc_ds",
                    "moduleSettings": {"sapVersion": "s4", "mandt": "100"},
                }
            ]
        ),
        config_dir=tmp_path,
    )
    assert syn_errors_1 == []
    assert parsed_1 is not None

    # Case (1b): Unreferenced broken WIP manifest does NOT block resolving valid_sap.
    ws_1, errors_1 = ConfigLoader.load_and_resolve_dict(
        _base_cfg(
            [
                {
                    "moduleId": "sap_ok",
                    "modulePath": "acme_wip.foundations.valid_sap",
                    "dataSourceId": "raw_ds",
                    "dataTargetId": "cdc_ds",
                    "moduleSettings": {"sapVersion": "s4", "mandt": "100"},
                }
            ]
        ),
        config_dir=tmp_path,
    )
    assert errors_1 == []
    assert ws_1 is not None
    sap_ok = ws_1.get_module("sap_ok")
    assert sap_ok is not None and isinstance(sap_ok.module_settings, SAPModuleSettings)

    # Case (2): foundation referencing a manifest with broken YAML returns (None, errors).
    ws_2, errors_2 = ConfigLoader.load_and_resolve_dict(
        _base_cfg(
            [
                {
                    "moduleId": "broken_ref",
                    "modulePath": "acme_wip.foundations.broken_wip",
                    "dataSourceId": "raw_ds",
                    "dataTargetId": "cdc_ds",
                }
            ]
        ),
        config_dir=tmp_path,
    )
    assert ws_2 is None
    assert any("Invalid manifest" in err for err in errors_2)

    # Case (3): foundation entry with modulePath: ["oops"] returns (None, errors) cleanly.
    ws_3, errors_3 = ConfigLoader.load_and_resolve_dict(
        _base_cfg(
            [
                {
                    "moduleId": "bad_path_type",
                    "modulePath": ["oops"],
                    "dataSourceId": "raw_ds",
                    "dataTargetId": "cdc_ds",
                }
            ]
        ),
        config_dir=tmp_path,
    )
    assert ws_3 is None
    assert any("modulePath" in err for err in errors_3)


def test_module_catalog_duplicate_namespace_entries_first_wins_and_fallback_shared_builders(
    tmp_path: pathlib.Path,
) -> None:
    # MEDIUM-R2-1: when multiple entries declare the same namespace [("dupns", hi), ("dupns", lo)],
    # hi wins primary indexing while lo contributes fallback shared builders.
    hi_root = tmp_path / "hi"
    lo_root = tmp_path / "lo"

    _write_yaml(
        hi_root / "sales" / "orders" / "manifest.yaml",
        {"category": "source_aligned_product", "builder": "lo_shared_builder"},
    )
    _write_yaml(
        lo_root / "sales" / "orders" / "manifest.yaml",
        {"category": "consumption_product", "builder": "generic_product"},
    )
    _write_yaml(
        lo_root / "only_in_lo" / "manifest.yaml",
        {"category": "source_aligned_product", "builder": "generic_product"},
    )
    _write_py(
        hi_root / "builders" / "hi_b.py",
        "from common.builders.generic_product_builder import GenericProductBuilder\n"
        "class HiSharedBuilder(GenericProductBuilder):\n"
        "    plugin_id = 'shared_override'\n",
    )
    _write_py(
        lo_root / "builders" / "lo_b.py",
        "from common.builders.generic_product_builder import GenericProductBuilder\n"
        "class LoFallbackOverride(GenericProductBuilder):\n"
        "    plugin_id = 'shared_override'\n"
        "class LoOnlySharedBuilder(GenericProductBuilder):\n"
        "    plugin_id = 'lo_shared_builder'\n",
    )

    catalog = ModuleCatalog.from_workspace_namespaces([("dupns", hi_root), ("dupns", lo_root)])
    assert catalog.configured_roots["dupns"] == hi_root.resolve()
    assert catalog.namespace_roots["dupns"] == (hi_root.resolve(), lo_root.resolve())
    bp = catalog.get_blueprint("dupns.sales.orders")
    assert bp is not None
    assert bp.module_dir == hi_root.resolve() / "sales" / "orders"
    assert bp.manifest.category == ModuleCategory.FOUNDATIONAL_PRODUCT
    # Multi-root indexing preserves first-blueprint-wins while indexing lower-priority roots.
    bp_lo = catalog.get_blueprint("dupns.only_in_lo")
    assert bp_lo is not None
    assert bp_lo.module_dir == lo_root.resolve() / "only_in_lo"

    primary, fallback = catalog.get_shared_builder_module_tiers("dupns")
    assert primary == ("dupns.builders.hi_b",)
    assert fallback == ("dupns.builders.lo_b",)

    resolver = BuilderResolver(module_catalog=catalog)
    # Primary root builder beats lower-priority root on identical plugin_id.
    cls_override = resolver.resolve_module_builder(
        ManifestConfig(category=ModuleCategory.FOUNDATIONAL_PRODUCT, builder="shared_override"),
        blueprint=bp,
    )
    assert cls_override.__name__ == "HiSharedBuilder"
    # Lower-priority mounted root contributes fallback shared builders seamlessly.
    cls_fallback = resolver.resolve_module_builder(bp.manifest, blueprint=bp)
    assert cls_fallback.__name__ == "LoOnlySharedBuilder"


def test_config_loader_omitted_namespaces_resolves_builtin_sap_foundation(
    tmp_path: pathlib.Path,
) -> None:
    # Omitting 'namespaces:' in config.yaml seamlessly discovers built-in cortex modules.
    from cortex.schemas.sap_foundation_schemas import SAPModuleSettings

    from common.services.config_loader import ConfigLoader

    raw_cfg = {
        "data": {
            "bigQueryLocation": "US",
            "datasets": [
                {"id": "raw_ds", "projectId": "demo-proj", "datasetId": "raw_bq"},
                {"id": "cdc_ds", "projectId": "demo-proj", "datasetId": "cdc_bq"},
            ],
            "modules": {
                "foundations": [
                    {
                        "moduleId": "sap_builtin",
                        "modulePath": "cortex.sap.foundations.sap",
                        "dataSourceId": "raw_ds",
                        "dataTargetId": "cdc_ds",
                        "moduleSettings": {"sapVersion": "s4", "mandt": "100"},
                    }
                ],
                "products": [],
            },
        },
        "deployment": {"targets": []},
    }

    ws, errors = ConfigLoader.load_and_resolve_dict(raw_cfg, config_dir=tmp_path)
    assert errors == []
    assert ws is not None
    assert ws.global_config.data.namespaces is None
    assert len(ws.foundations) == 1
    assert isinstance(ws.foundations[0].module_settings, SAPModuleSettings)


def test_entry_point_multi_root_end_to_end_validation_and_prepare_workspace_includes(
    tmp_path: pathlib.Path,
) -> None:
    # Multi-root cortex.namespaces entry points work end-to-end across ConfigLoader
    # and DataformWorkspaceBuilder (including staging includes/*.js in priority order).
    import importlib.metadata

    from common.services.config_loader import ConfigLoader
    from common.services.dataform_workspace_builder import DataformWorkspaceBuilder

    ep_root_1 = tmp_path / "ep_root_1"
    ep_root_2 = tmp_path / "ep_root_2"

    # Canonical namespace-level JS includes across both entry-point roots
    (ep_root_1 / "includes").mkdir(parents=True, exist_ok=True)
    (ep_root_1 / "includes" / "ep_shared.js").write_text(
        "// from ep_root_1\n",
        encoding="utf-8",
    )
    (ep_root_1 / "includes" / "ep_sales_helper.js").write_text(
        "// sales helper\n",
        encoding="utf-8",
    )

    (ep_root_2 / "includes").mkdir(parents=True, exist_ok=True)
    (ep_root_2 / "includes" / "ep_shared.js").write_text(
        "// shadowed ep_root_2\n",
        encoding="utf-8",
    )
    (ep_root_2 / "includes" / "ep_root2_only.js").write_text(
        "// only in ep_root_2\n",
        encoding="utf-8",
    )

    # Blueprint in ep_root_1 (shadows duplicate in ep_root_2)
    _write_yaml(
        ep_root_1 / "sales" / "orders" / "manifest.yaml",
        {"category": "source_aligned_product", "builder": "generic_product"},
    )
    _write_yaml(
        ep_root_1 / "sales" / "orders" / "table_settings.default.yaml",
        {},
    )
    (ep_root_1 / "sales" / "orders" / "definitions").mkdir(parents=True, exist_ok=True)
    (ep_root_1 / "sales" / "orders" / "definitions" / "orders.sqlx").write_text(
        "SELECT 1 AS id\n",
        encoding="utf-8",
    )

    _write_yaml(
        ep_root_2 / "sales" / "orders" / "manifest.yaml",
        {"category": "consumption_product", "builder": "generic_product"},
    )

    # Blueprint unique to ep_root_2 (must be indexed because ep_roots[1] is scanned!)
    _write_yaml(
        ep_root_2 / "finance" / "ledger" / "manifest.yaml",
        {"category": "source_aligned_product", "builder": "generic_product"},
    )
    _write_yaml(
        ep_root_2 / "finance" / "ledger" / "table_settings.default.yaml",
        {},
    )
    (ep_root_2 / "finance" / "ledger" / "definitions").mkdir(parents=True, exist_ok=True)
    (ep_root_2 / "finance" / "ledger" / "definitions" / "ledger.sqlx").write_text(
        "SELECT 2 AS id\n",
        encoding="utf-8",
    )

    ep1 = mock.MagicMock(spec=importlib.metadata.EntryPoint)
    ep1.name = "ep_multi"
    ep1.value = "ep_multi_pkg:root1"
    ep1.load.return_value = ep_root_1

    ep2 = mock.MagicMock(spec=importlib.metadata.EntryPoint)
    ep2.name = "ep_multi"
    ep2.value = "ep_multi_pkg:root2"
    ep2.load.return_value = ep_root_2

    def _fake_eps(*, group: str) -> Any:
        return (ep1, ep2) if group == "cortex.namespaces" else ()

    raw_cfg = {
        "data": {
            "bigQueryLocation": "US",
            "datasets": [
                {"id": "tgt_ds", "projectId": "demo-proj", "datasetId": "tgt_bq"},
            ],
            "modules": {
                "foundations": [],
                "products": [
                    {
                        "moduleId": "ep_orders",
                        "modulePath": "ep_multi.sales.orders",
                        "dataTargetId": "tgt_ds",
                    },
                    {
                        "moduleId": "ep_ledger",
                        "modulePath": "ep_multi.finance.ledger",
                        "dataTargetId": "tgt_ds",
                    },
                ],
            },
        },
        "deployment": {"targets": []},
    }

    dist_dir = tmp_path / "dist"
    with mock.patch("importlib.metadata.entry_points", side_effect=_fake_eps):
        ws, errors = ConfigLoader.load_and_resolve_dict(raw_cfg, config_dir=tmp_path)
        assert errors == []
        assert ws is not None

        ep_orders_mod = ws.get_module("ep_orders")
        ep_ledger_mod = ws.get_module("ep_ledger")
        assert ep_orders_mod is not None and ep_ledger_mod is not None
        assert ep_orders_mod.module_dir == ep_root_1.resolve() / "sales" / "orders"
        assert ep_ledger_mod.module_dir == ep_root_2.resolve() / "finance" / "ledger"

        ws_builder = DataformWorkspaceBuilder(
            workspace=ws,
            output_dir=dist_dir,
            write_credentials=False,
        )
        assert ws_builder.build() is True
        assert (dist_dir / "includes" / "ep_shared.js").read_text(encoding="utf-8") == (
            "// from ep_root_1\n"
        )
        assert (dist_dir / "includes" / "ep_root2_only.js").read_text(encoding="utf-8") == (
            "// only in ep_root_2\n"
        )
        assert (dist_dir / "includes" / "ep_sales_helper.js").read_text(encoding="utf-8") == (
            "// sales helper\n"
        )


def test_custom_cortex_sap_foundation_builder_override_without_hardcoded_class_name(
    tmp_path: pathlib.Path,
) -> None:
    # Overriding cortex/sap/foundations/sap/builder.py with a custom class name
    # (no SapDataFoundationBuilder symbol) resolves cleanly via Tier 4 (named, omitted, and alias).
    custom_cortex = tmp_path / "custom_cortex"
    _write_yaml(
        custom_cortex / "sap" / "foundations" / "sap" / "manifest.yaml",
        {"category": "foundation", "builder": "sap_foundation"},
    )
    _write_py(
        custom_cortex / "sap" / "foundations" / "sap" / "builder.py",
        "from common.sdk import FoundationBuilder\n"
        "class CustomSapFoundationBuilder(FoundationBuilder):\n"
        "    plugin_id = 'sap_foundation'\n"
        "    legacy_aliases = ('sap',)\n"
        "    def build(self, node, ctx):\n"
        "        return None\n",
    )

    catalog = ModuleCatalog.from_workspace_namespaces([("cortex", custom_cortex)])
    bp = catalog.get_blueprint("cortex.sap.foundations.sap")
    assert bp is not None
    resolver = BuilderResolver(module_catalog=catalog)

    cls_with_bp = resolver.resolve_module_builder(bp.manifest, blueprint=bp)
    assert cls_with_bp.__name__ == "CustomSapFoundationBuilder"

    cls_omitted = resolver.resolve_module_builder(
        ManifestConfig(category=ModuleCategory.FOUNDATION), blueprint=bp
    )
    assert cls_omitted is cls_with_bp

    with pytest.warns(DeprecationWarning, match="sap_foundation"):
        cls_alias = resolver.resolve_module_builder(
            ManifestConfig(category=ModuleCategory.FOUNDATION, builder="sap"), blueprint=bp
        )
    assert cls_alias is cls_with_bp


def test_broken_foundation_builder_syntax_and_import_errors_fail_config_loader(
    tmp_path: pathlib.Path,
) -> None:
    # SyntaxError or ImportError in a foundation's builder.py must fail ConfigLoader
    # rather than silently falling back.
    from common.services.config_loader import ConfigLoader

    ns_root = tmp_path / "broken_fnd"

    _write_yaml(
        ns_root / "foundations" / "syntax_bad" / "manifest.yaml",
        {"category": "foundation"},
    )
    _write_yaml(
        ns_root / "foundations" / "syntax_bad" / "table_settings.default.yaml",
        {"common": []},
    )
    (ns_root / "foundations" / "syntax_bad" / "builder.py").write_text(
        "def invalid_python_syntax(:\n    pass\n",
        encoding="utf-8",
    )

    _write_yaml(
        ns_root / "foundations" / "import_bad" / "manifest.yaml",
        {"category": "foundation"},
    )
    _write_yaml(
        ns_root / "foundations" / "import_bad" / "table_settings.default.yaml",
        {"common": []},
    )
    _write_py(
        ns_root / "foundations" / "import_bad" / "builder.py",
        "import nonexistent_third_party_xyz_module_12345\n",
    )

    for mod_id, sub_name in (("syn_err", "syntax_bad"), ("imp_err", "import_bad")):
        raw_cfg = {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [{"name": "broken_fnd", "path": "broken_fnd"}],
                "datasets": [
                    {"id": "raw_ds", "projectId": "demo-proj", "datasetId": "raw_bq"},
                    {"id": "cdc_ds", "projectId": "demo-proj", "datasetId": "cdc_bq"},
                ],
                "modules": {
                    "foundations": [
                        {
                            "moduleId": mod_id,
                            "modulePath": f"broken_fnd.foundations.{sub_name}",
                            "dataSourceId": "raw_ds",
                            "dataTargetId": "cdc_ds",
                        }
                    ],
                    "products": [],
                },
            },
            "deployment": {"targets": []},
        }
        ws, errors = ConfigLoader.load_and_resolve_dict(raw_cfg, config_dir=tmp_path)
        assert ws is None
        assert any(f"Failed to resolve builder for module '{mod_id}'" in err for err in errors)


def test_product_builder_backward_compatibility_alias(tmp_path: pathlib.Path) -> None:
    # Canonical 7.1 common.sdk exports FlatProductBuilder, ProductBuilder, and FoundationBuilder,
    # while internal common.builders.base exposes only base hierarchy and build context types.
    import common.builders.base as base_mod
    import common.sdk as sdk
    from common.builders.foundation_builder import FoundationBuilder as CoreFoundationBuilder

    assert sdk.FlatProductBuilder is FlatProductBuilder
    assert sdk.ProductBuilder is FlatProductBuilder
    assert sdk.FoundationBuilder is CoreFoundationBuilder

    expected_base_exports = {
        "AssertionBuildContext",
        "BaseBuilder",
        "BuildContext",
        "CatalogBuilder",
        "ModuleBuilder",
        "SecurityBuildContext",
        "Source",
    }
    assert set(base_mod.__all__) == expected_base_exports
    for name in expected_base_exports:
        assert hasattr(base_mod, name)
    for removed_shim in ("FlatProductBuilder", "ProductBuilder", "FoundationBuilder"):
        assert not hasattr(base_mod, removed_shim)

    ns_root = tmp_path / "compat_ns"
    _write_yaml(
        ns_root / "products" / "legacy_prod" / "manifest.yaml",
        {"category": "source_aligned_product"},
    )
    _write_py(
        ns_root / "products" / "legacy_prod" / "builder.py",
        "from common.sdk import ProductBuilder\n"
        "class LegacyCompatProductBuilder(ProductBuilder):\n"
        "    def _get_table_configs(self, node):\n"
        "        return []\n",
    )

    catalog = ModuleCatalog.from_workspace_namespaces([("compat_ns", ns_root)])
    bp = catalog.get_blueprint("compat_ns.products.legacy_prod")
    assert bp is not None
    resolved = BuilderResolver(module_catalog=catalog).resolve_module_builder(
        bp.manifest, blueprint=bp
    )
    assert resolved.__name__ == "LegacyCompatProductBuilder"
    assert issubclass(resolved, FlatProductBuilder)


def test_flat_product_under_sap_path_validates_via_declarative_table_settings_schema(
    tmp_path: pathlib.Path,
) -> None:
    """Flat products under `.sap.` paths validate via builder.table_settings_schema."""
    from common.schemas.table_settings_schema import (
        FlatProductTableSettings,
        GenericProductTableSettings,
    )
    from common.services.config_loader import ConfigLoader

    ns_root = tmp_path / "acme_sap"

    # 1. Built-in `builder: flat_product` under `.sap.` path
    _write_yaml(
        ns_root / "sap" / "products" / "flat_by_id" / "manifest.yaml",
        {"category": "source_aligned_product", "builder": "flat_product"},
    )
    _write_yaml(
        ns_root / "sap" / "products" / "flat_by_id" / "table_settings.default.yaml",
        {"kpi_summary": {"materializationType": "table"}},
    )

    # 2. Legacy `builder: generic_composite_product` (and `generic_product`) under `.sap.` path
    _write_yaml(
        ns_root / "sap" / "products" / "flat_by_legacy" / "manifest.yaml",
        {"category": "source_aligned_product", "builder": "generic_composite_product"},
    )
    _write_yaml(
        ns_root / "sap" / "products" / "flat_by_legacy" / "table_settings.default.yaml",
        {"legacy_kpi": {"materializationType": "view"}},
    )

    # 3. Custom `./builder.py` subclassing FlatProductBuilder under `.sap.` path
    _write_yaml(
        ns_root / "sap" / "products" / "flat_custom_sub" / "manifest.yaml",
        {"category": "source_aligned_product"},
    )
    _write_py(
        ns_root / "sap" / "products" / "flat_custom_sub" / "builder.py",
        "from common.sdk import FlatProductBuilder\n"
        "class CustomSapPathFlatBuilder(FlatProductBuilder):\n"
        "    pass\n",
    )

    # 4. Custom `./builder.py` declaring its own ProductTableSettingsBase table_settings_schema
    _write_yaml(
        ns_root / "sap" / "products" / "custom_schema_prod" / "manifest.yaml",
        {"category": "source_aligned_product"},
    )
    _write_py(
        ns_root / "sap" / "products" / "custom_schema_prod" / "builder.py",
        "from common.sdk import FlatProductBuilder, ProductTableItem, ProductTableSettingsBase\n"
        "class CustomPluginSettings(ProductTableSettingsBase):\n"
        "    custom_bucket: str\n"
        "    refresh_cadence_hours: int\n"
        "    def get_table_map(self, version: str | None = None) -> dict[str, ProductTableItem]:\n"
        "        return {}\n"
        "class CustomSchemaProductBuilder(FlatProductBuilder):\n"
        "    table_settings_schema = CustomPluginSettings\n"
        "    def build(self, node, ctx):\n"
        "        return None\n",
    )
    _write_yaml(
        ns_root / "sap" / "products" / "custom_schema_prod" / "table_settings.default.yaml",
        {"customBucket": "gs://acme-kpi", "refreshCadenceHours": 6},
    )

    raw_cfg = {
        "data": {
            "bigQueryLocation": "US",
            "namespaces": [{"name": "acme_sap", "path": "acme_sap"}],
            "datasets": [
                {"id": "kpi_ds", "projectId": "demo-proj", "datasetId": "kpi_bq"},
            ],
            "modules": {
                "foundations": [],
                "products": [
                    {
                        "moduleId": "p_flat_id",
                        "modulePath": "acme_sap.sap.products.flat_by_id",
                        "dataTargetId": "kpi_ds",
                    },
                    {
                        "moduleId": "p_flat_legacy",
                        "modulePath": "acme_sap.sap.products.flat_by_legacy",
                        "dataTargetId": "kpi_ds",
                    },
                    {
                        "moduleId": "p_flat_custom_inline",
                        "modulePath": "acme_sap.sap.products.flat_custom_sub",
                        "dataTargetId": "kpi_ds",
                        "inlineTableSettings": {"inline_kpi": {"materializationType": "table"}},
                    },
                    {
                        "moduleId": "p_custom_schema",
                        "modulePath": "acme_sap.sap.products.custom_schema_prod",
                        "dataTargetId": "kpi_ds",
                    },
                ],
            },
        },
        "deployment": {"targets": []},
    }

    ws, errors = ConfigLoader.load_and_resolve_dict(raw_cfg, config_dir=tmp_path)
    assert errors == [], f"Unexpected validation errors: {errors}"
    assert ws is not None
    by_id = {m.module_id: m for m in ws.products}
    assert isinstance(by_id["p_flat_id"].table_settings, FlatProductTableSettings)
    assert isinstance(by_id["p_flat_legacy"].table_settings, GenericProductTableSettings)
    assert isinstance(by_id["p_flat_custom_inline"].table_settings, FlatProductTableSettings)
    assert type(by_id["p_custom_schema"].table_settings).__name__ == "CustomPluginSettings"


def test_manifest_type_and_legacy_builder_aliases_emit_visible_log_and_deprecation_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Deprecated manifest `type` and builder aliases emit DeprecationWarning and WARNING log."""
    caplog.set_level("WARNING")
    with pytest.warns(DeprecationWarning, match="'type' .* in manifest.yaml is deprecated"):
        manifest = ManifestConfig.model_validate(
            {
                "type": "legacy_leaf",
                "category": "source_aligned_product",
                "builder": "generic_composite_product",
            }
        )
    assert not hasattr(manifest, "type")
    assert "'type' ('legacy_leaf') in manifest.yaml is deprecated in Cortex 7.1" in caplog.text

    caplog.clear()
    resolver = BuilderResolver()
    with pytest.warns(
        DeprecationWarning,
        match="Builder alias 'generic_composite_product' is deprecated; use 'flat_product'",
    ):
        resolved_cls = resolver.resolve_module_builder(
            manifest,
            module_path="cortex.cross_domain.products.demo",
        )
    assert resolved_cls is GenericProductBuilder
    assert (
        "Builder alias 'generic_composite_product' is deprecated; use 'flat_product' instead."
        in caplog.text
    )


def test_non_protocol_table_settings_schema_rejected_at_class_creation(
    tmp_path: pathlib.Path,
) -> None:
    """FlatProductBuilder enforces ProductTableSettingsProtocol at class creation time."""
    import pydantic

    from common.schemas.table_settings_schema import ProductTableItem, ProductTableSettingsBase

    class PlainSettings(pydantic.BaseModel):
        foo: str

    # Plain BaseModel without ProductTableSettingsProtocol fails fast even if build() is overridden
    with pytest.raises(
        TypeError,
        match=(
            r"sets table_settings_schema \(PlainSettings\) that does not implement "
            r"ProductTableSettingsProtocol"
        ),
    ):

        class _OnlyLoadTableSettingsBuilder(FlatProductBuilder):  # pyright: ignore[reportUnusedClass]
            table_settings_schema = PlainSettings

            def build(self, node: Any, ctx: BuildContext) -> None:
                del node, ctx

    # Abstract ProductTableSettingsBase subclass (missing get_table_map) also fails fast
    class IncompleteSettings(ProductTableSettingsBase):
        foo: str

    with pytest.raises(
        TypeError,
        match=(
            r"sets table_settings_schema \(IncompleteSettings\) that does not implement "
            r"ProductTableSettingsProtocol"
        ),
    ):

        class _AbstractSettingsBuilder(FlatProductBuilder):  # pyright: ignore[reportUnusedClass]
            table_settings_schema = IncompleteSettings

    # Concrete ProductTableSettingsBase subclass succeeds cleanly
    class CompliantSettings(ProductTableSettingsBase):
        foo: str

        def get_table_map(self, version: str | None = None) -> dict[str, ProductTableItem]:
            del version
            return {"orders": ProductTableItem(enabled=True, tableName=f"orders_{self.foo}")}

    class _CompliantBuilder(FlatProductBuilder):
        table_settings_schema = CompliantSettings

    assert _CompliantBuilder.table_settings_schema is CompliantSettings
    mod_dir = tmp_path / "prod_dir"
    _write_yaml(mod_dir / "table_settings.default.yaml", {"foo": "bar"})
    builder_inst = _CompliantBuilder()

    def _node(d: pathlib.Path) -> Any:
        return mock.MagicMock(module_id="test_mod", module_dir=d, active_variant=None)

    loaded = builder_inst.load_default_table_settings(_node(mod_dir))
    assert loaded["orders"].table_name == "orders_bar"

    # YAML syntax errors and Pydantic ValidationErrors in load_default_table_settings
    # raise CortexConfigError rather than silently swallowing invalid defaults.
    bad_yaml_dir = tmp_path / "bad_yaml_dir"
    bad_yaml_dir.mkdir(parents=True)
    (bad_yaml_dir / "table_settings.default.yaml").write_text(
        "foo: [unterminated\n", encoding="utf-8"
    )
    with pytest.raises(CortexConfigError, match="Invalid default table settings"):
        FlatProductBuilder().load_default_table_settings(_node(bad_yaml_dir))

    bad_val_dir = tmp_path / "bad_val_dir"
    _write_yaml(
        bad_val_dir / "table_settings.default.yaml",
        {"tbl": {"materializationType": "not_a_valid_mat_type"}},
    )
    with pytest.raises(CortexConfigError, match="Invalid default table settings"):
        FlatProductBuilder().load_default_table_settings(_node(bad_val_dir))


def test_custom_table_settings_schema_e2e_build_and_non_protocol_guard(
    tmp_path: pathlib.Path,
) -> None:
    """ProductTableSettingsBase/FlatProductTableSettings subclasses work end-to-end."""
    import pydantic

    from common.builders.sap_product_builder import SapProductBuilder
    from common.schemas.sap_schemas import SapProductTableSettings
    from common.schemas.table_settings_schema import ProductTableItem
    from common.services.config_loader import ConfigLoader
    from common.services.dataform_workspace_builder import DataformWorkspaceBuilder

    # (a) Direct Python subclass setting non-protocol BaseModel fails fast.
    class UnhandledPlainModel(pydantic.BaseModel):
        foo: str

    with pytest.raises(
        TypeError,
        match=(
            r"sets table_settings_schema \(UnhandledPlainModel\) that does not implement "
            r"ProductTableSettingsProtocol"
        ),
    ):

        class _BrokenSubBuilder(FlatProductBuilder):  # pyright: ignore[reportUnusedClass]
            table_settings_schema = UnhandledPlainModel

    # Also fails cleanly as CortexConfigError when imported via BuilderResolver.
    bad_ns = tmp_path / "bad_schema_ns"
    _write_yaml(
        bad_ns / "products" / "bad_mod" / "manifest.yaml",
        {"category": "source_aligned_product"},
    )
    _write_py(
        bad_ns / "products" / "bad_mod" / "builder.py",
        "import pydantic\n"
        "from common.sdk import FlatProductBuilder\n"
        "class BadSettings(pydantic.BaseModel):\n"
        "    x: int\n"
        "class BadModBuilder(FlatProductBuilder):\n"
        "    table_settings_schema = BadSettings\n",
    )
    bad_cat = ModuleCatalog.from_workspace_namespaces([("bad_schema_ns", bad_ns)])
    bad_bp = bad_cat.get_blueprint("bad_schema_ns.products.bad_mod")
    assert bad_bp is not None
    with pytest.raises(CortexConfigError, match="does not implement ProductTableSettingsProtocol"):
        BuilderResolver(module_catalog=bad_cat).resolve_module_builder(
            bad_bp.manifest, blueprint=bad_bp
        )

    assert SapProductBuilder.table_settings_schema is SapProductTableSettings
    assert not hasattr(SapProductBuilder, "table_settings_schema_cls")

    # (b) Custom ProductTableSettingsBase with custom build(), custom FlatProductTableSettings
    # subclass, and custom YAML-list FoundationBuilder all succeed end-to-end.
    ns_root = tmp_path / "e2e_ns"

    # 1. Custom YAML-list foundation builder
    _write_yaml(
        ns_root / "foundations" / "list_fnd" / "manifest.yaml",
        {"category": "foundation"},
    )
    _write_py(
        ns_root / "foundations" / "list_fnd" / "builder.py",
        "import pydantic\n"
        "from common.sdk import FoundationBuilder\n"
        "class CustomFndRow(pydantic.BaseModel):\n"
        "    model_config = pydantic.ConfigDict(extra='forbid')\n"
        "    feedCode: str\n"
        "class CustomFndListSettings(pydantic.RootModel[list[CustomFndRow]]):\n"
        "    def get_table_items(self, version=None):\n"
        "        return list(self.root)\n"
        "    def get_enabled_tables(\n"
        "        self, version=None, *, lowercase=True, include_source_aliases=True\n"
        "    ) -> set[str]:\n"
        "        return {r.feedCode.lower() if lowercase else r.feedCode for r in self.root}\n"
        "class CustomListFndBuilder(FoundationBuilder):\n"
        "    table_settings_schema = CustomFndListSettings\n"
        "    def build(self, node, ctx):\n"
        "        out = ctx.module_output_dir(node)\n"
        "        out.mkdir(parents=True, exist_ok=True)\n"
        "        (out / 'fnd_marker.sqlx').write_text('SELECT 1', encoding='utf-8')\n",
    )
    _write_yaml(
        ns_root / "foundations" / "list_fnd" / "table_settings.default.yaml",
        [{"feedCode": "FEED_ALPHA"}],
    )

    # 2. Custom ProductTableSettingsBase product with custom build()
    _write_yaml(
        ns_root / "products" / "custom_base" / "manifest.yaml",
        {"category": "source_aligned_product"},
    )
    _write_py(
        ns_root / "products" / "custom_base" / "builder.py",
        "from common.sdk import FlatProductBuilder, ProductTableItem, ProductTableSettingsBase\n"
        "class CustomBaseSettings(ProductTableSettingsBase):\n"
        "    pipeline_name: str\n"
        "    def get_table_map(self, version: str | None = None) -> dict[str, ProductTableItem]:\n"
        "        return {}\n"
        "class CustomBaseProdBuilder(FlatProductBuilder):\n"
        "    table_settings_schema = CustomBaseSettings\n"
        "    def build(self, node, ctx):\n"
        "        model = node.table_settings\n"
        "        assert model is not None and model.pipeline_name == 'nightly_sync'\n"
        "        out = ctx.module_output_dir(node)\n"
        "        out.mkdir(parents=True, exist_ok=True)\n"
        "        (out / 'custom_base.js').write_text('// ok', encoding='utf-8')\n",
    )
    _write_yaml(
        ns_root / "products" / "custom_base" / "table_settings.default.yaml",
        {"pipelineName": "nightly_sync"},
    )

    # 3. Custom FlatProductTableSettings subclass using inherited FlatProductBuilder
    _write_yaml(
        ns_root / "products" / "custom_root" / "manifest.yaml",
        {"category": "source_aligned_product"},
    )
    (ns_root / "products" / "custom_root" / "definitions").mkdir(parents=True)
    (ns_root / "products" / "custom_root" / "definitions" / "orders_kpi.js").write_text(
        "publish('orders_kpi').query(() => 'SELECT 1 AS id');\n",
        encoding="utf-8",
    )
    _write_py(
        ns_root / "products" / "custom_root" / "builder.py",
        "from common.sdk import FlatProductBuilder, FlatProductTableSettings\n"
        "class CustomRootSettings(FlatProductTableSettings):\n"
        "    pass\n"
        "class CustomRootProdBuilder(FlatProductBuilder):\n"
        "    table_settings_schema = CustomRootSettings\n",
    )
    _write_yaml(
        ns_root / "products" / "custom_root" / "table_settings.default.yaml",
        {"orders_kpi": {"enabled": True, "materializationType": "view"}},
    )

    raw_cfg = {
        "data": {
            "bigQueryLocation": "US",
            "namespaces": [{"name": "e2e_ns", "path": "e2e_ns"}],
            "datasets": [
                {"id": "raw_ds", "projectId": "demo-proj", "datasetId": "raw_bq"},
                {"id": "tgt_ds", "projectId": "demo-proj", "datasetId": "tgt_bq"},
            ],
            "modules": {
                "foundations": [
                    {
                        "moduleId": "f_list",
                        "modulePath": "e2e_ns.foundations.list_fnd",
                        "dataSourceId": "raw_ds",
                        "dataTargetId": "tgt_ds",
                        "inlineTableSettings": [{"feedCode": "FEED_INLINE"}],
                    }
                ],
                "products": [
                    {
                        "moduleId": "p_base",
                        "modulePath": "e2e_ns.products.custom_base",
                        "dataTargetId": "tgt_ds",
                    },
                    {
                        "moduleId": "p_root",
                        "modulePath": "e2e_ns.products.custom_root",
                        "dataTargetId": "tgt_ds",
                    },
                ],
            },
        },
        "deployment": {"targets": []},
    }

    ws, errors = ConfigLoader.load_and_resolve_dict(raw_cfg, config_dir=tmp_path)
    assert errors == [], f"Unexpected errors: {errors}"
    assert ws is not None

    fnd_by_id = {m.module_id: m for m in ws.foundations}
    prod_by_id = {m.module_id: m for m in ws.products}
    assert fnd_by_id["f_list"].get_enabled_tables() == {"feed_inline"}
    assert prod_by_id["p_root"].get_enabled_tables() == {"orders_kpi"}
    assert prod_by_id["p_base"].get_enabled_tables() == set()

    out_dir = tmp_path / "dist_out"
    ws_builder = DataformWorkspaceBuilder(
        workspace=ws,
        output_dir=out_dir,
        write_credentials=False,
    )
    assert ws_builder.build() is True
    assert (
        out_dir / "definitions" / "e2e_ns" / "foundations" / "f_list" / "fnd_marker.sqlx"
    ).is_file()
    assert (out_dir / "definitions" / "e2e_ns" / "products" / "p_base" / "custom_base.js").is_file()
    assert (out_dir / "definitions" / "e2e_ns" / "products" / "p_root" / "orders_kpi.js").is_file()
    assert ProductTableItem is not None


def test_forked_sap_foundation_class_alias_dedup_tier2_scoping_and_preflight_errors(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Covers forked sap_foundation (#214206), class aliases, Tier 2 scoping, and preflight."""
    from common.schemas.config_schema import GlobalConfig
    from common.services.config_loader import ConfigLoader
    from common.services.dataform_workspace_builder import DataformWorkspaceBuilder
    from common.services.workspace_resolver import WorkspaceResolver

    acme_root = tmp_path / "acme"
    _write_yaml(
        acme_root / "sap" / "foundations" / "sap" / "manifest.yaml",
        {"category": "foundation"},
    )
    _write_py(
        acme_root / "sap" / "foundations" / "sap" / "builder.py",
        "from common.sdk import FoundationBuilder\n"
        "class ForkedSapBuilder(FoundationBuilder):\n"
        "    plugin_id = 'sap_foundation'\n"
        "    def build(self, node, ctx):\n"
        "        return None\n"
        "LegacySapBuilderAlias = ForkedSapBuilder\n",
    )

    # Also create a product with builder: nonexistent_xyz and NO table_settings.default.yaml
    _write_yaml(
        acme_root / "products" / "bad_builder_no_ts" / "manifest.yaml",
        {"category": "source_aligned_product", "builder": "nonexistent_xyz"},
    )

    catalog = ModuleCatalog.from_workspace_namespaces([("acme", acme_root)])
    resolver = BuilderResolver(module_catalog=catalog)

    # Resolving 'sap_foundation' for cortex resolves shipped SapDataFoundationBuilder
    cortex_sap_bp = catalog.get_blueprint("cortex.sap.foundations.sap")
    assert cortex_sap_bp is not None
    assert (
        resolver.resolve_module_builder(cortex_sap_bp.manifest, blueprint=cortex_sap_bp).__name__
        == "SapDataFoundationBuilder"
    )
    # Resolving forked acme blueprint (implicit builder + alias) resolves ForkedSapBuilder
    acme_sap_bp = catalog.get_blueprint("acme.sap.foundations.sap")
    assert acme_sap_bp is not None
    assert (
        resolver.resolve_module_builder(acme_sap_bp.manifest, blueprint=acme_sap_bp).__name__
        == "ForkedSapBuilder"
    )

    # 2. Tier 2 exact entry-point module scoping: google.cloud.my_plugin(.builders):MyBuilder
    # allows only that exact declared module, NOT google.cloud.bigquery or google.auth!
    fake_ep = mock.MagicMock()
    fake_ep.name = "my_gcp_plugin"
    fake_ep.module = "google.cloud.my_plugin.builders"
    fake_ep.value = "google.cloud.my_plugin.builders:MyBuilder"
    fake_ep_top = mock.MagicMock()
    fake_ep_top.name = "my_gcp_plugin_top"
    fake_ep_top.module = "google.cloud.my_plugin"
    fake_ep_top.value = "google.cloud.my_plugin:MyTopBuilder"
    with mock.patch(
        "common.services.builder_resolver._builder_entry_points",
        return_value=(fake_ep, fake_ep_top),
    ):
        for disallowed_ref in (
            "google.cloud.bigquery:Client",
            "google.auth:default",
        ):
            with pytest.raises(CortexConfigError, match="targets unmounted package"):
                resolver.resolve_module_builder(
                    ManifestConfig(
                        category=ModuleCategory.FOUNDATIONAL_PRODUCT,
                        builder=disallowed_ref,
                    )
                )

    # 3. Tier 2 lazy mounting for cortex.namespaces entry point BEFORE reconcile():
    ep_site = tmp_path / "tier2_ep_site"
    ep_ns_dir = ep_site / "tier2_partner_ns"
    (ep_ns_dir / "shared" / "builders").mkdir(parents=True)
    _write_py(
        ep_ns_dir / "shared" / "builders" / "custom.py",
        "from common.sdk import FlatProductBuilder\n"
        "class LazyTier2PartnerBuilder(FlatProductBuilder):\n"
        "    pass\n",
    )
    (ep_site / "tier2_ep_pkg").mkdir(parents=True)
    _write_py(
        ep_site / "tier2_ep_pkg" / "__init__.py",
        f"import pathlib\nROOT = pathlib.Path({str(ep_ns_dir)!r})\n",
    )
    dist_info = ep_site / "tier2_ep_pkg-0.1.0.dist-info"
    dist_info.mkdir(parents=True)
    (dist_info / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: tier2-ep-pkg\nVersion: 0.1.0\n",
        encoding="utf-8",
    )
    (dist_info / "top_level.txt").write_text("tier2_ep_pkg\n", encoding="utf-8")
    (dist_info / "entry_points.txt").write_text(
        "[cortex.namespaces]\ntier2_partner = tier2_ep_pkg:ROOT\n",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(ep_site))
    try:
        fresh_resolver = BuilderResolver()
        resolved_lazy = fresh_resolver.resolve_module_builder(
            ManifestConfig(
                category=ModuleCategory.FOUNDATIONAL_PRODUCT,
                builder="tier2_partner.shared.builders.custom:LazyTier2PartnerBuilder",
            )
        )
        assert resolved_lazy.__name__ == "LazyTier2PartnerBuilder"
    finally:
        for k in list(sys.modules):
            if k in ("tier2_partner", "tier2_ep_pkg") or k.startswith(
                ("tier2_partner.", "tier2_ep_pkg.")
            ):
                sys.modules.pop(k, None)

    # 4. Pre-flight builder error reporting (both without table settings & with inlineTableSettings)
    for inline_payload in (None, {"some_tbl": {"enabled": True}}):
        prod_entry: dict[str, object] = {
            "moduleId": "p_bad_builder",
            "modulePath": "acme.products.bad_builder_no_ts",
            "dataTargetId": "tgt_ds",
        }
        if inline_payload is not None:
            prod_entry["inlineTableSettings"] = inline_payload
        cfg_dict = {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [{"name": "acme", "path": "acme"}],
                "datasets": [{"id": "tgt_ds", "projectId": "demo-proj", "datasetId": "tgt_bq"}],
                "modules": {"foundations": [], "products": [prod_entry]},
            },
            "deployment": {"targets": []},
        }
        ws_bad, errs_bad = ConfigLoader.load_and_resolve_dict(cfg_dict, config_dir=tmp_path)
        assert ws_bad is None
        assert len(errs_bad) == 1
        assert "Failed to resolve builder for module 'p_bad_builder'" in errs_bad[0]
        assert "Invalid table settings format" not in errs_bad[0]

    # 5. WorkspaceResolver forwards plugin_overrides into builder resolution and build succeeds
    class InjectedOverrideBuilder(FlatProductBuilder):
        plugin_id = "nonexistent_xyz"

        def build(self, node: Any, ctx: BuildContext) -> None:
            del node, ctx

    direct_cfg = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "namespaces": [{"name": "acme", "path": str(acme_root)}],
                "datasets": [{"id": "tgt_ds", "projectId": "demo-proj", "datasetId": "tgt_bq"}],
                "modules": {
                    "foundations": [],
                    "products": [
                        {
                            "moduleId": "p_override_ok",
                            "modulePath": "acme.products.bad_builder_no_ts",
                            "dataTargetId": "tgt_ds",
                        }
                    ],
                },
            },
            "deployment": {"targets": []},
        }
    )
    ws_missing = WorkspaceResolver.resolve(
        direct_cfg.model_copy(deep=True),
        config_dir=tmp_path,
    )
    assert ws_missing.resolution_errors

    ws_ov = WorkspaceResolver.resolve(
        direct_cfg,
        config_dir=tmp_path,
        plugins=PluginOverrides(builders={"nonexistent_xyz": InjectedOverrideBuilder}),
    )
    assert ws_ov.resolution_errors == ()
    p_ov_mod = ws_ov.get_module("p_override_ok")
    assert p_ov_mod is not None and p_ov_mod.builder_cls is InjectedOverrideBuilder
    assert (
        DataformWorkspaceBuilder(
            workspace=ws_ov,
            output_dir=tmp_path / "out_ov",
            write_credentials=False,
        ).build()
        is True
    )


def test_blueprint_private_local_builders_isolated_from_cross_namespace_tier3(
    tmp_path: pathlib.Path,
) -> None:
    """Blueprint-private <module_dir>/builder.py never leaks or collides across Tier 3 <ns>.<id>."""
    acme_root = tmp_path / "acme"

    p1_dir = acme_root / "p1"
    p2_dir = acme_root / "p2"
    _write_yaml(p1_dir / "manifest.yaml", {"category": "consumption_product"})
    _write_py(
        p1_dir / "builder.py",
        "from common.sdk import FlatProductBuilder\n"
        "class P1PrivateBuilder(FlatProductBuilder):\n"
        "    plugin_id = 'local_custom'\n",
    )
    _write_yaml(p2_dir / "manifest.yaml", {"category": "consumption_product"})
    _write_py(
        p2_dir / "builder.py",
        "from common.sdk import FlatProductBuilder\n"
        "class P2PrivateBuilder(FlatProductBuilder):\n"
        "    plugin_id = 'local_custom'\n",
    )

    _write_py(
        acme_root / "builders" / "shared.py",
        "from common.sdk import FlatProductBuilder\n"
        "class AcmeSharedCustomBuilder(FlatProductBuilder):\n"
        "    plugin_id = 'shared_custom'\n",
    )

    catalog = ModuleCatalog.from_workspace_namespaces([("acme", acme_root)])
    resolver = BuilderResolver(module_catalog=catalog)

    p1_bp = catalog.get_blueprint("acme.p1")
    p2_bp = catalog.get_blueprint("acme.p2")
    assert p1_bp is not None and p2_bp is not None

    # 1. Each blueprint resolves its own private builder via omitted & named 'builder:'
    assert resolver.resolve_module_builder(p1_bp.manifest, blueprint=p1_bp).__name__ == (
        "P1PrivateBuilder"
    )
    assert resolver.resolve_module_builder(p2_bp.manifest, blueprint=p2_bp).__name__ == (
        "P2PrivateBuilder"
    )
    named_local = ManifestConfig(category=ModuleCategory.COMPOSITE_PRODUCT, builder="local_custom")
    assert resolver.resolve_module_builder(named_local, blueprint=p1_bp).__name__ == (
        "P1PrivateBuilder"
    )
    assert resolver.resolve_module_builder(named_local, blueprint=p2_bp).__name__ == (
        "P2PrivateBuilder"
    )

    # 2. Cross-blueprint / same-namespace 'acme.local_custom' is rejected (no leakage/collision)
    with pytest.raises(
        CortexConfigError,
        match=r"Unknown builder 'acme\.local_custom' in namespace 'acme'",
    ):
        resolver.resolve_module_builder(
            ManifestConfig(category=ModuleCategory.COMPOSITE_PRODUCT, builder="acme.local_custom")
        )
    with pytest.raises(
        CortexConfigError,
        match=r"Unknown builder 'acme\.local_custom' in namespace 'acme'",
    ):
        resolver.resolve_module_builder(
            ManifestConfig(category=ModuleCategory.COMPOSITE_PRODUCT, builder="acme.local_custom"),
            blueprint=p2_bp,
        )

    # Shared builder under acme/builders/shared.py resolves cleanly via 'acme.shared_custom'
    assert (
        resolver.resolve_module_builder(
            ManifestConfig(category=ModuleCategory.COMPOSITE_PRODUCT, builder="acme.shared_custom")
        ).__name__
        == "AcmeSharedCustomBuilder"
    )

    # Built-in namespace lookup applies strictly to 'cortex.*', not 'cortex_samples.*'
    assert (
        resolver.resolve_module_builder(
            ManifestConfig(category=ModuleCategory.COMPOSITE_PRODUCT, builder="cortex.flat_product")
        )
        is FlatProductBuilder
    )
    with pytest.raises(
        CortexConfigError,
        match=r"Unknown builder 'cortex_samples\.flat_product'",
    ):
        resolver.resolve_module_builder(
            ManifestConfig(
                category=ModuleCategory.COMPOSITE_PRODUCT,
                builder="cortex_samples.flat_product",
            )
        )


def test_tier2_exact_entry_point_module_allowlisting(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Tier 2 allows exact cortex.builders entry-point modules without unlocking sibling modules."""
    import importlib

    from common.services.builder_resolver import _entry_point_modules

    site_dir = tmp_path / "ep_tier2_site"

    # 1. google.cloud.my_plugin.builders & google.cloud.my_plugin
    _write_py(
        site_dir / "google" / "cloud" / "my_plugin" / "__init__.py",
        "from common.sdk import FlatProductBuilder\n"
        "class DirectPluginBuilder(FlatProductBuilder):\n"
        "    plugin_id = 'gcp_direct'\n",
    )
    _write_py(
        site_dir / "google" / "cloud" / "my_plugin" / "builders.py",
        "from common.sdk import FlatProductBuilder\n"
        "class MyBuilder(FlatProductBuilder):\n"
        "    plugin_id = 'my_bq'\n"
        "class SiblingBuilder(FlatProductBuilder):\n"
        "    plugin_id = 'my_bq_sibling'\n",
    )
    _write_py(
        site_dir / "google" / "cloud" / "my_plugin" / "internal.py",
        "raise AssertionError('unlisted sibling module must never be imported')\n",
    )

    # 2. unmounted_ext.builders vs unmounted_ext.other
    _write_py(site_dir / "unmounted_ext" / "__init__.py", "")
    _write_py(
        site_dir / "unmounted_ext" / "builders.py",
        "from common.sdk import FlatProductBuilder\n"
        "class ExtBuilder(FlatProductBuilder):\n"
        "    plugin_id = 'ext'\n"
        "class ExtSiblingBuilder(FlatProductBuilder):\n"
        "    plugin_id = 'ext_sibling'\n",
    )
    _write_py(
        site_dir / "unmounted_ext" / "other.py",
        "raise AssertionError('unmounted_ext.other must never be imported')\n",
    )

    monkeypatch.syspath_prepend(str(site_dir))
    importlib.invalidate_caches()

    def _make_ep(name: str, value: str) -> mock.MagicMock:
        ep = mock.MagicMock()
        ep.name = name
        ep.value = value
        ep.module = value.partition(":")[0]
        return ep

    eps = (
        _make_ep("my_bq", "google.cloud.my_plugin.builders:MyBuilder"),
        _make_ep("gcp_direct", "google.cloud.my_plugin:DirectPluginBuilder"),
        _make_ep("ext", "unmounted_ext.builders:ExtBuilder"),
        # Malformed entry points (no colon, empty attr, invalid identifier) must be ignored
        _make_ep("no_colon", "unmounted_ext.other"),
        _make_ep("empty_attr", "unmounted_ext.other:"),
        _make_ep("bad_attr", "unmounted_ext.other:Bad:Attr"),
    )

    try:
        with mock.patch("common.services.builder_resolver._builder_entry_points", return_value=eps):
            assert _entry_point_modules() == frozenset(
                {
                    "google.cloud.my_plugin.builders",
                    "google.cloud.my_plugin",
                    "unmounted_ext.builders",
                }
            )
            resolver = BuilderResolver()

            for allowed_ref, expected_cls in (
                ("google.cloud.my_plugin.builders:MyBuilder", "MyBuilder"),
                ("google.cloud.my_plugin.builders:SiblingBuilder", "SiblingBuilder"),
                ("google.cloud.my_plugin:DirectPluginBuilder", "DirectPluginBuilder"),
                ("unmounted_ext.builders:ExtBuilder", "ExtBuilder"),
                ("unmounted_ext.builders:ExtSiblingBuilder", "ExtSiblingBuilder"),
            ):
                resolved = resolver.resolve_module_builder(
                    ManifestConfig(category=ModuleCategory.COMPOSITE_PRODUCT, builder=allowed_ref)
                )
                assert resolved.__name__ == expected_cls

            for blocked_ref in (
                "google.cloud.bigquery:Client",
                "google.cloud.my_plugin.internal:SecretBuilder",
                "unmounted_ext.other:OtherClass",
                "unmounted_ext:Anything",
            ):
                with pytest.raises(CortexConfigError, match="targets unmounted package") as exc_i:
                    resolver.resolve_module_builder(
                        ManifestConfig(
                            category=ModuleCategory.COMPOSITE_PRODUCT,
                            builder=blocked_ref,
                        )
                    )
                assert "cortex.builders" in str(exc_i.value)
                assert "unmounted_ext.builders" in (exc_i.value.hint or "")
    finally:
        for k in list(sys.modules):
            if k in ("unmounted_ext", "google.cloud.my_plugin") or k.startswith(
                ("unmounted_ext.", "google.cloud.my_plugin.")
            ):
                sys.modules.pop(k, None)
        if "google.cloud" in sys.modules:
            importlib.invalidate_caches()


def test_builder_entry_points_cached_and_invalidated_via_clear_entry_point_discovery_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """cached_builder_entry_points memoizes importlib.metadata.entry_points and clears cleanly."""
    import importlib.metadata

    from common.utils.id_utils import cached_builder_entry_points
    from common.utils.namespace_discovery import clear_entry_point_discovery_cache

    clear_entry_point_discovery_cache()
    calls = 0

    def _fake_ep(*, group: str) -> tuple[Any, ...]:
        nonlocal calls
        assert group == "cortex.builders"
        calls += 1
        return ()

    monkeypatch.setattr(importlib.metadata, "entry_points", _fake_ep)
    try:
        assert cached_builder_entry_points() == ()
        assert cached_builder_entry_points() == ()
        assert calls == 1

        clear_entry_point_discovery_cache()
        assert cached_builder_entry_points() == ()
        assert calls == 2
    finally:
        clear_entry_point_discovery_cache()


def test_resolve_module_builder_memoizes_per_blueprint_and_invalidates_on_cache_clear(
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """resolve_module_builder memoizes per blueprint and invalidates on EP cache clear."""
    from common.builders.sap_product_builder import SapProductBuilder
    from common.utils.namespace_discovery import clear_entry_point_discovery_cache

    catalog = ModuleCatalog.from_workspace_namespaces()
    bp = catalog.blueprints["cortex.sap.products.customers"]
    resolver = BuilderResolver(module_catalog=catalog)

    with mock.patch.object(
        resolver,
        "_resolve_module_builder_uncached",
        wraps=resolver._resolve_module_builder_uncached,
    ) as spy_uncached:
        first = resolver.resolve_module_builder(bp.manifest, blueprint=bp)
        second = resolver.resolve_module_builder(bp.manifest, blueprint=bp)
        if_exists_cls = resolver.resolve_if_exists("cortex.sap.products.customers")

        assert first is SapProductBuilder
        assert second is SapProductBuilder
        assert if_exists_cls is SapProductBuilder
        assert spy_uncached.call_count == 1

        # Clearing entry-point discovery cache invalidates live BuilderResolver instance caches
        clear_entry_point_discovery_cache()
        third = resolver.resolve_module_builder(bp.manifest, blueprint=bp)
        assert third is SapProductBuilder
        assert spy_uncached.call_count == 2
        assert resolver.resolve_if_exists("cortex.sap.products.customers") is SapProductBuilder
        assert spy_uncached.call_count == 2

    # Legacy alias resolution with blueprint=bp emits DeprecationWarning + logger.warning
    # once on cache miss and does NOT replay duplicate warnings on subsequent cache hits.
    partner_ns = tmp_path / "partner_memo_ns"
    prod_dir = partner_ns / "products" / "leg_prod"
    prod_dir.mkdir(parents=True)
    (prod_dir / "manifest.yaml").write_text(
        "category: consumption_product\nbuilder: generic_composite_product\n",
        encoding="utf-8",
    )
    try:
        partner_cat = ModuleCatalog.from_workspace_namespaces([("partner_memo_ns", partner_ns)])
        leg_bp = partner_cat.blueprints["partner_memo_ns.products.leg_prod"]
        leg_resolver = BuilderResolver(module_catalog=partner_cat)
        assert not hasattr(leg_resolver, "_last_legacy_warning")
        caplog.set_level("WARNING")

        with mock.patch.object(
            leg_resolver,
            "_resolve_module_builder_uncached",
            wraps=leg_resolver._resolve_module_builder_uncached,
        ) as leg_spy:
            caplog.clear()
            with pytest.warns(DeprecationWarning, match="flat_product"):
                assert leg_resolver.resolve_module_builder(leg_bp.manifest, blueprint=leg_bp) is (
                    GenericProductBuilder
                )
            assert "flat_product" in caplog.text
            assert leg_spy.call_count == 1
            assert not hasattr(leg_resolver, "_last_legacy_warning")

            caplog.clear()
            import warnings

            with warnings.catch_warnings():
                warnings.simplefilter("error", DeprecationWarning)
                assert leg_resolver.resolve_module_builder(leg_bp.manifest, blueprint=leg_bp) is (
                    GenericProductBuilder
                )
            assert "flat_product" not in caplog.text
            assert leg_spy.call_count == 1
    finally:
        LocalNamespaceFinder.reconcile(())


def test_explicit_class_ref_allows_catalog_namespace_when_finder_reconciled(
    tmp_path: pathlib.Path,
) -> None:
    """Tier 2 pkg.mod:Cls allows self._catalog.namespaces even after Finder reconcile."""
    import types

    from common.sdk import FlatProductBuilder

    class DirectCatProductBuilder(FlatProductBuilder):
        plugin_id = "direct_cat_prod"

    fake_pkg = types.ModuleType("direct_cat_ns")
    fake_pkg.__path__ = []
    fake_builders_pkg = types.ModuleType("direct_cat_ns.builders")
    fake_builders_pkg.__path__ = []
    fake_mod = types.ModuleType("direct_cat_ns.builders.custom")
    fake_mod.DirectCatProductBuilder = DirectCatProductBuilder  # type: ignore[attr-defined]

    LocalNamespaceFinder.reconcile(())
    assert "direct_cat_ns" not in LocalNamespaceFinder.get_active_namespaces()

    catalog = ModuleCatalog([("direct_cat_ns", tmp_path)])
    resolver = BuilderResolver(module_catalog=catalog)

    with mock.patch.dict(
        sys.modules,
        {
            "direct_cat_ns": fake_pkg,
            "direct_cat_ns.builders": fake_builders_pkg,
            "direct_cat_ns.builders.custom": fake_mod,
        },
    ):
        resolved = resolver.resolve_module_builder(
            ManifestConfig(
                category=ModuleCategory.FOUNDATIONAL_PRODUCT,
                builder="direct_cat_ns.builders.custom:DirectCatProductBuilder",
            )
        )
        assert resolved is DirectCatProductBuilder


def test_foundation_builder_validates_table_settings_schema_at_class_creation() -> None:
    """FoundationBuilder.__init_subclass__ enforces FoundationTableSettingsProtocol."""
    import pydantic

    from common.sdk import FoundationBuilder, FoundationTableItemProtocol

    class NonProtocolFoundationSettings(pydantic.BaseModel):
        foo: str

    with pytest.raises(
        TypeError,
        match=(
            r"sets table_settings_schema \(NonProtocolFoundationSettings\) that does not "
            r"implement FoundationTableSettingsProtocol"
        ),
    ):

        class _BadFoundationBuilder(FoundationBuilder):  # pyright: ignore[reportUnusedClass]
            table_settings_schema = NonProtocolFoundationSettings

            def build(self, node: Any, ctx: BuildContext) -> None:
                del node, ctx

    with pytest.raises(
        TypeError,
        match=r"table_settings_schema must be None or a pydantic\.BaseModel subclass",
    ):

        class _NonModelFoundationBuilder(FoundationBuilder):  # pyright: ignore[reportUnusedClass]
            table_settings_schema = "not_a_model"  # type: ignore[assignment]

            def build(self, node: Any, ctx: BuildContext) -> None:
                del node, ctx

    class CompliantFoundationSettings(pydantic.BaseModel):
        def get_table_items(
            self, version: str | None = None
        ) -> tuple[FoundationTableItemProtocol, ...]:
            del version
            return ()

        def get_enabled_tables(
            self,
            version: str | None = None,
            *,
            lowercase: bool = True,
            include_source_aliases: bool = True,
        ) -> set[str]:
            del version, lowercase, include_source_aliases
            return set()

    class _GoodFoundationBuilder(FoundationBuilder):
        table_settings_schema = CompliantFoundationSettings

        def build(self, node: Any, ctx: BuildContext, **kwargs: Any) -> None:
            del node, ctx, kwargs

    assert _GoodFoundationBuilder.table_settings_schema is CompliantFoundationSettings


def test_b3_broken_sibling_plugin_isolated_during_tier5_and_surfaced_on_miss(
    tmp_path: pathlib.Path,
) -> None:
    """B3 / §7.5(2): broken sibling files in <ns>/builders/ do not block healthy sibling
    builders or Tier 6 built-ins, and surface file FQN + __cause__ on unknown builders;
    broken entry points are captured cleanly in ConfigLoader.load_and_resolve_dict.
    """
    from common.builders.sap_product_builder import SapProductBuilder
    from common.services.config_loader import ConfigLoader

    ns_root = tmp_path / "partner_b3"
    _write_py(
        ns_root / "builders" / "aa_broken.py",
        'raise ValueError("boom from aa_broken")\n',
    )
    _write_py(
        ns_root / "builders" / "mm_healthy.py",
        "from common.sdk import FlatProductBuilder\n"
        "class HealthyPartnerBuilder(FlatProductBuilder):\n"
        "    plugin_id = 'healthy_partner'\n",
    )
    _write_py(
        ns_root / "builders" / "zz_broken.py",
        "from common.sdk import FlatProductBuilder\n"
        "class BadAliasBuilder(FlatProductBuilder):\n"
        "    plugin_aliases = 123\n",
    )
    for mod_name, builder_ref in (
        ("healthy_mod", "healthy_partner"),
        ("flat_mod", "flat_product"),
        ("sap_mod", "sap_product"),
        ("unknown_mod", "totally_missing_builder"),
    ):
        _write_yaml(
            ns_root / "products" / mod_name / "manifest.yaml",
            {"category": "consumption_product", "builder": builder_ref},
        )

    LocalNamespaceFinder.reconcile([("partner_b3", ns_root)])
    cat = ModuleCatalog([("partner_b3", ns_root)])
    resolver = BuilderResolver(module_catalog=cat)

    healthy_bp = cat.get_blueprint("partner_b3.products.healthy_mod")
    flat_bp = cat.get_blueprint("partner_b3.products.flat_mod")
    sap_bp = cat.get_blueprint("partner_b3.products.sap_mod")
    unknown_bp = cat.get_blueprint("partner_b3.products.unknown_mod")
    assert healthy_bp and flat_bp and sap_bp and unknown_bp

    # Healthy sibling builder resolves despite aa_broken.py & zz_broken.py
    resolved_healthy = resolver.resolve_module_builder(healthy_bp.manifest, blueprint=healthy_bp)
    assert resolved_healthy.__name__ == "HealthyPartnerBuilder"

    # Tier 6 built-ins resolve cleanly despite broken files in partner_b3/builders/
    assert (
        resolver.resolve_module_builder(flat_bp.manifest, blueprint=flat_bp) is FlatProductBuilder
    )
    assert resolver.resolve_module_builder(sap_bp.manifest, blueprint=sap_bp) is SapProductBuilder

    # Unknown builder surfaces the broken sibling file details and preserves __cause__
    with pytest.raises(CortexConfigError) as exc_info:
        resolver.resolve_module_builder(unknown_bp.manifest, blueprint=unknown_bp)
    msg = str(exc_info.value)
    assert "partner_b3.builders.aa_broken" in msg
    assert "partner_b3.builders.zz_broken" in msg
    assert isinstance(exc_info.value.__cause__, ValueError)

    # Broken cortex.builders entry point raising ValueError/AttributeError never escapes
    # ConfigLoader.load_and_resolve_dict as a raw traceback
    broken_ep = mock.MagicMock()
    broken_ep.name = "broken_val_ep"
    broken_ep.value = "ext_pkg.builders:BrokenEp"
    broken_ep.module = "ext_pkg.builders"
    broken_ep.load.side_effect = AttributeError("module 'ext_pkg.builders' has no 'BrokenEp'")

    ep_ns_root = tmp_path / "ep_ns"
    _write_yaml(
        ep_ns_root / "products" / "ep_prod" / "manifest.yaml",
        {"category": "consumption_product", "builder": "broken_val_ep"},
    )
    with mock.patch(
        "common.services.builder_resolver._builder_entry_points",
        return_value=(broken_ep,),
    ):
        ws, errors = ConfigLoader.load_and_resolve_dict(
            {
                "data": {
                    "bigQueryLocation": "US",
                    "datasets": [{"id": "tgt", "projectId": "proj", "datasetId": "ds"}],
                    "namespaces": [{"name": "ep_ns", "path": str(ep_ns_root)}],
                    "modules": {
                        "products": [
                            {
                                "moduleId": "ep_p",
                                "modulePath": "ep_ns.products.ep_prod",
                                "dataTargetId": "tgt",
                            }
                        ]
                    },
                }
            },
            config_dir=tmp_path,
        )
    assert ws is None
    assert any("broken_val_ep" in err and "AttributeError" in err for err in errors), errors


def test_section_7_5_1_shadowed_builtin_namespace_hint(tmp_path: pathlib.Path) -> None:
    """§7.5(1): Redeclaring built-in namespace 'cortex' to a local override directory lacking
    builders/ produces the targeted fallback hint when resolving 'sap_foundation'.
    """
    override_cortex = tmp_path / "custom_cortex_override"
    _write_yaml(
        override_cortex / "sap" / "foundations" / "sap" / "manifest.yaml",
        {"category": "foundation", "builder": "sap_foundation"},
    )

    LocalNamespaceFinder.reconcile([("cortex", override_cortex)])
    cat = ModuleCatalog([("cortex", override_cortex)])
    bp = cat.get_blueprint("cortex.sap.foundations.sap")
    assert bp is not None

    resolver = BuilderResolver(module_catalog=cat)
    with pytest.raises(CortexConfigError) as exc_info:
        resolver.resolve_module_builder(bp.manifest, blueprint=bp)

    hint = exc_info.value.hint or ""
    assert (
        "Override root for built-in namespace 'cortex' shadows shipped 'cortex/builders/' "
        "and does not provide 'sap_foundation'; add '- name: cortex' (without 'path') as a "
        "second fallback entry in 'data.namespaces' or provide 'builders/' in the "
        "override root."
    ) in hint


def test_sap_bdc_product_and_generic_product_legacy_aliases_semantics(
    tmp_path: pathlib.Path,
) -> None:
    """Non-cortex manifest with builder: sap_bdc_product resolves to FlatProductBuilder
    (default_materialization_type is None), while builder: generic_product resolves to
    GenericProductBuilder (default_materialization_type == MaterializationType.TABLE),
    both emitting DeprecationWarning advising 'flat_product'.
    """
    from common.schemas.enums import MaterializationType

    dla_root = tmp_path / "dla"
    _write_yaml(
        dla_root / "products" / "bdc_prod" / "manifest.yaml",
        {"category": "consumption_product", "builder": "sap_bdc_product"},
    )
    _write_yaml(
        dla_root / "products" / "gen_prod" / "manifest.yaml",
        {"category": "consumption_product", "builder": "generic_product"},
    )

    LocalNamespaceFinder.reconcile([("dla", dla_root)])
    cat = ModuleCatalog([("dla", dla_root)])
    resolver = BuilderResolver(module_catalog=cat)

    bdc_bp = cat.get_blueprint("dla.products.bdc_prod")
    gen_bp = cat.get_blueprint("dla.products.gen_prod")
    assert bdc_bp is not None and gen_bp is not None

    with pytest.warns(DeprecationWarning, match="flat_product"):
        bdc_cls = resolver.resolve_module_builder(bdc_bp.manifest, blueprint=bdc_bp)
    assert bdc_cls is FlatProductBuilder
    assert bdc_cls.default_materialization_type is None

    with pytest.warns(DeprecationWarning, match="flat_product"):
        gen_cls = resolver.resolve_module_builder(gen_bp.manifest, blueprint=gen_bp)
    assert gen_cls is GenericProductBuilder
    assert gen_cls.default_materialization_type == MaterializationType.TABLE


def test_concurrent_module_catalog_builder_resolver_and_workspace_resolver_thread_safety() -> None:
    """§4.4 / §8.7: Concurrent worker threads sharing and constructing ModuleCatalog,
    BuilderResolver, and WorkspaceResolver experience zero races or KeyErrors.
    """
    from concurrent.futures import ThreadPoolExecutor

    from common.schemas.config_schema import GlobalConfig
    from common.services.workspace_resolver import WorkspaceResolver

    cfg = GlobalConfig.model_validate(
        {
            "data": {
                "bigQueryLocation": "US",
                "datasets": [
                    {"id": "sap_raw", "projectId": "proj", "datasetId": "raw_ds"},
                    {"id": "sap_fnd", "projectId": "proj", "datasetId": "fnd_ds"},
                    {"id": "prod_tgt", "projectId": "proj", "datasetId": "prod_ds"},
                ],
                "modules": {
                    "foundations": [
                        {
                            "moduleId": "erp",
                            "modulePath": "cortex.sap.foundations.sap",
                            "dataSourceId": "sap_raw",
                            "dataTargetId": "sap_fnd",
                            "moduleSettings": {"sapVersion": "s4", "mandt": "100"},
                        }
                    ],
                    "products": [
                        {
                            "moduleId": "plants",
                            "modulePath": "cortex.sap.products.plants_and_storage",
                            "dependencyBindings": {"sapModule": "erp"},
                            "dataTargetId": "prod_tgt",
                        }
                    ],
                },
            }
        }
    )

    shared_cat = ModuleCatalog.from_workspace_namespaces(())
    shared_br = BuilderResolver(module_catalog=shared_cat)

    def _worker(idx: int) -> tuple[str, str]:
        cat = shared_cat if idx % 2 == 0 else ModuleCatalog.from_workspace_namespaces(())
        br = shared_br if idx % 2 == 0 else BuilderResolver(module_catalog=cat)
        ws = WorkspaceResolver.resolve(cfg, module_catalog=cat, builder_resolver=br)
        assert ws.is_valid
        cls = br.resolve_if_exists("cortex.sap.foundations.sap")
        assert cls is not None
        return ws.foundations[0].module_id, cls.__name__

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(_worker, range(32)))

    assert results == [("erp", "SapDataFoundationBuilder")] * 32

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

"""Unit tests for PEP-420 namespace packaging, LocalNamespaceFinder, and NamespaceConfig guards."""

from __future__ import annotations

import importlib
import importlib.machinery
import importlib.metadata
import importlib.resources
import os
import pathlib
import pkgutil
import subprocess
import sys
import types
from collections.abc import Generator
from unittest import mock

import pydantic
import pytest

from common.errors import CortexConfigError
from common.schemas.config_schema import RESERVED_NAMESPACE_NAMES, NamespaceConfig
from common.schemas.manifest_schema import ManifestConfig
from common.services.builder_resolver import BuilderResolver
from common.services.module_catalog import ModuleCatalog
from common.services.namespace_import import (
    RESERVED_NAMESPACE_NAMES as IMPORT_RESERVED_NAMES,
)
from common.services.namespace_import import (
    LocalNamespaceFinder,
    discover_builtin_namespace_roots,
    discover_entry_point_namespaces,
    get_roots,
    is_mounted,
    is_valid_namespace_name,
    reconcile,
)

pytestmark = [
    pytest.mark.filterwarnings("ignore:Blueprint-local builder module:DeprecationWarning"),
    pytest.mark.filterwarnings("ignore:Nested shared builders directory:DeprecationWarning"),
]


@pytest.fixture(autouse=True)
def _restore_default_mounts() -> Generator[None]:
    """Guarantees every test starts and finishes with LocalNamespaceFinder dormant."""
    LocalNamespaceFinder.reconcile(())
    yield
    LocalNamespaceFinder.reconcile(())


def _finder_in_meta_path() -> bool:
    return any(isinstance(f, LocalNamespaceFinder) for f in sys.meta_path)


def test_zero_import_time_side_effects_and_native_pep420_in_subprocess(
    tmp_path: pathlib.Path,
    repo_root: pathlib.Path,
) -> None:
    """Fresh Python process imports cortex.* natively before common; finder stays dormant."""
    marker_file = tmp_path / "ep_loaded.marker"
    plugin_site = tmp_path / "lazy_ep_site"
    plugin_pkg = plugin_site / "lazy_ep_provider"
    plugin_pkg.mkdir(parents=True)
    (plugin_pkg / "__init__.py").write_text(
        "import pathlib\n"
        f"pathlib.Path({str(marker_file)!r}).write_text('loaded', encoding='utf-8')\n",
        encoding="utf-8",
    )
    dist_info = plugin_site / "lazy_ep_provider-0.1.0.dist-info"
    dist_info.mkdir(parents=True)
    (dist_info / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: lazy-ep-provider\nVersion: 0.1.0\n",
        encoding="utf-8",
    )
    (dist_info / "top_level.txt").write_text("lazy_ep_provider\n", encoding="utf-8")
    # Pure package entry point (no ':') must NEVER execute __init__.py even during discovery.
    (dist_info / "entry_points.txt").write_text(
        "[cortex.namespaces]\nlazy_ep_provider = lazy_ep_provider\n",
        encoding="utf-8",
    )

    resolved_repo_root = str(repo_root.resolve())
    base_pythonpath = os.pathsep.join(
        [str(repo_root / "src"), str(repo_root / "src" / "data_modules")]
    )
    clean_env = {**os.environ, "PYTHONPATH": base_pythonpath}

    # Prune any foreign Cortex checkout paths injected via a shared .venv's _cortex.pth
    worktree_isolation_preamble = (
        "import importlib, pathlib, sys\n"
        f"_active_root = pathlib.Path({resolved_repo_root!r}).resolve()\n"
        "_marker = pathlib.Path('common/services/namespace_import.py')\n"
        "def _is_foreign(raw: str) -> bool:\n"
        "    p = (pathlib.Path(raw) if raw else pathlib.Path.cwd()).resolve()\n"
        "    if p == _active_root or p.is_relative_to(_active_root):\n"
        "        return False\n"
        "    if 'site-packages' in p.parts or 'dist-packages' in p.parts:\n"
        "        return False\n"
        "    return (\n"
        "        (p / _marker).is_file()\n"
        "        or (p.name == 'data_modules' and (p.parent / _marker).is_file())\n"
        "        or (p / 'src' / _marker).is_file()\n"
        "    )\n"
        "sys.path[:] = [e for e in sys.path if not _is_foreign(e)]\n"
        "importlib.invalidate_caches()\n"
    )

    # 1. Hermetic subprocess: cortex.* + importlib.resources work BEFORE `import common`,
    #    and `LocalNamespaceFinder` stays completely dormant even after `import common`
    #    and `ModuleCatalog.from_workspace_namespaces(())`!
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            worktree_isolation_preamble
            + (
                "import importlib.resources\n"
                "assert 'common' not in sys.modules\n"
                "import cortex.sap.foundations.sap\n"
                "fnd_files = importlib.resources.files('cortex.sap.foundations.sap')\n"
                "assert (fnd_files / 'manifest.yaml').is_file()\n"
                "assert 'common' not in sys.modules\n"
                "import cortex.includes\n"
                "assert (importlib.resources.files('cortex.includes') / 'sap_cdc.js').is_file()\n"
                "assert all(type(f).__name__ != 'LocalNamespaceFinder' for f in sys.meta_path)\n"
                "import common\n"
                "from common.services.namespace_import import LocalNamespaceFinder\n"
                "assert LocalNamespaceFinder._mounted == {}\n"
                "assert all(not isinstance(f, LocalNamespaceFinder) for f in sys.meta_path)\n"
                "from common.services.module_catalog import ModuleCatalog\n"
                "catalog = ModuleCatalog.from_workspace_namespaces(())\n"
                "assert 'cortex.sap.foundations.sap' in catalog.blueprints\n"
                "expected_ns = {'cortex', 'cortex_samples', 'cortex_v6_compatibility'}\n"
                "assert expected_ns <= set(catalog.namespaces)\n"
                "assert LocalNamespaceFinder._mounted == {}\n"
                "assert all(not isinstance(f, LocalNamespaceFinder) for f in sys.meta_path)\n"
            ),
        ],
        env=clean_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr

    # 2. Even with a third-party cortex.namespaces wheel on PYTHONPATH, neither `import common`
    #    nor `ModuleCatalog.from_workspace_namespaces(())` executes pure-package `__init__.py`
    #    or installs `LocalNamespaceFinder`!
    plugin_env = {
        **clean_env,
        "PYTHONPATH": os.pathsep.join([str(plugin_site), base_pythonpath]),
    }
    proc_plugin = subprocess.run(
        [
            sys.executable,
            "-c",
            worktree_isolation_preamble
            + (
                "import common\n"
                "from common.services.module_catalog import ModuleCatalog\n"
                "from common.services.namespace_import import LocalNamespaceFinder\n"
                "cat = ModuleCatalog.from_workspace_namespaces(())\n"
                "assert 'lazy_ep_provider' in cat.namespaces\n"
                "assert LocalNamespaceFinder._mounted == {}\n"
                "assert all(not isinstance(f, LocalNamespaceFinder) for f in sys.meta_path)\n"
            ),
        ],
        env=plugin_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_plugin.returncode == 0, proc_plugin.stderr
    assert not marker_file.exists()


def test_git_submodule_at_arbitrary_disk_path_case_a(tmp_path: pathlib.Path) -> None:
    """Case A: Git submodule at arbitrary disk path mounts cleanly alongside native cortex.*."""
    submodules_parent = tmp_path / "submodules"
    submodule_repo = submodules_parent / "partner-erp-repo"
    (submodule_repo / "shared").mkdir(parents=True)
    (submodule_repo / "erp" / "builders").mkdir(parents=True)
    (submodule_repo / "erp" / "products" / "orders").mkdir(parents=True)

    # Sibling file under ./submodules/ must NOT leak onto sys.path.
    (submodules_parent / "sibling_leak_probe.py").write_text("LEAKED = True\n", encoding="utf-8")

    (submodule_repo / "shared" / "utils.py").write_text(
        "SUBMODULE_TAG = 'partner_erp_v2'\n",
        encoding="utf-8",
    )
    (submodule_repo / "erp" / "builders" / "orders_builder.py").write_text(
        "from acme.shared.utils import SUBMODULE_TAG\n"
        "from common.builders.generic_product_builder import GenericProductBuilder\n"
        "class AcmeOrdersBuilder(GenericProductBuilder):\n"
        "    plugin_id = 'acme_orders_builder'\n"
        "    TAG = SUBMODULE_TAG\n",
        encoding="utf-8",
    )
    (submodule_repo / "erp" / "products" / "orders" / "manifest.yaml").write_text(
        "category: source_aligned_product\nbuilder: acme_orders_builder\n",
        encoding="utf-8",
    )
    (submodule_repo / "erp" / "products" / "orders" / "sql_template.sql").write_text(
        "SELECT 1;\n",
        encoding="utf-8",
    )

    sys_path_before = list(sys.path)
    assert not _finder_in_meta_path()

    # Configure ONLY `acme` -> `./submodules/partner-erp-repo` (omitting `cortex`).
    catalog = ModuleCatalog.from_workspace_namespaces(
        [NamespaceConfig(name="acme", path="./submodules/partner-erp-repo")],
        config_dir=tmp_path,
    )

    assert list(sys.path) == sys_path_before
    assert is_mounted("acme") is True
    assert is_mounted("cortex") is False
    assert get_roots("acme") == (submodule_repo.resolve(),)

    meta_names = [getattr(f, "__name__", type(f).__name__) for f in sys.meta_path]
    assert meta_names.index("LocalNamespaceFinder") < meta_names.index("PathFinder")

    # Sibling directory did NOT leak onto sys.path.
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("sibling_leak_probe")

    # Intra-submodule Python imports and importlib.resources work without pip install.
    utils_mod = importlib.import_module("acme.shared.utils")
    assert utils_mod.SUBMODULE_TAG == "partner_erp_v2"
    res_files = importlib.resources.files("acme.erp.products.orders")
    assert (res_files / "sql_template.sql").read_text(encoding="utf-8") == "SELECT 1;\n"

    # ModuleCatalog & BuilderResolver resolve both submodule `acme.*` and native `cortex.*`.
    acme_bp = catalog.get_blueprint("acme.erp.products.orders")
    cortex_bp = catalog.get_blueprint("cortex.sap.foundations.sap")
    assert acme_bp is not None
    assert cortex_bp is not None

    resolver = BuilderResolver(module_catalog=catalog)
    acme_cls = resolver.resolve_module_builder(acme_bp.manifest, blueprint=acme_bp)
    assert acme_cls.__name__ == "AcmeOrdersBuilder"
    assert acme_cls.TAG == "partner_erp_v2"  # type: ignore[attr-defined]
    cortex_cls = resolver.resolve_module_builder(cortex_bp.manifest, blueprint=cortex_bp)
    assert cortex_cls.__name__ == "SapDataFoundationBuilder"


def test_local_fork_override_after_prior_pathfinder_import_case_b(
    tmp_path: pathlib.Path,
) -> None:
    """Case B: Local cortex fork evicts prior PathFinder modules, shadows cortex, and restores."""
    from google.cloud import bigquery  # noqa: F401

    assert LocalNamespaceFinder._mounted == {}
    assert not _finder_in_meta_path()

    # 1. Import built-in cortex module via native PathFinder first.
    orig_sap_fnd = importlib.import_module("cortex.sap.foundations.sap")
    assert (importlib.resources.files(orig_sap_fnd) / "manifest.yaml").is_file()
    assert "cortex" in sys.modules
    assert "cortex.sap.foundations.sap" in sys.modules
    orig_bq = sys.modules["google.cloud.bigquery"]
    orig_pydantic = sys.modules["pydantic"]

    # 2. Mount a local cortex fork defining custom_mod.py and omitting sap/.
    my_cortex_fork = tmp_path / "submodules" / "my-cortex-fork"
    my_cortex_fork.mkdir(parents=True)
    (my_cortex_fork / "custom_mod.py").write_text("SOURCE = 'local_fork'\n", encoding="utf-8")

    reconcile([("cortex", my_cortex_fork)])

    assert is_mounted("cortex") is True
    assert get_roots("cortex") == (my_cortex_fork.resolve(),)
    assert _finder_in_meta_path()

    # Cached PathFinder cortex.* modules were evicted, while PyPI modules are untouched!
    assert "cortex" not in sys.modules
    assert "cortex.sap.foundations.sap" not in sys.modules
    assert sys.modules["google.cloud.bigquery"] is orig_bq
    assert sys.modules["pydantic"] is orig_pydantic

    # Fork module imports cleanly, and omitted `cortex.sap.*` raises ModuleNotFoundError
    # (proving _StaticNamespaceLoader stops sys.meta_path traversal and shadows built-in cortex!).
    fork_mod = importlib.import_module("cortex.custom_mod")
    assert fork_mod.SOURCE == "local_fork"
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("cortex.sap.foundations.sap")

    # 3. Reconciling back to () evicts the fork, removes LocalNamespaceFinder from sys.meta_path,
    #    and restores native PathFinder cortex.sap.foundations.sap!
    reconcile(())
    assert LocalNamespaceFinder._mounted == {}
    assert not _finder_in_meta_path()
    assert "cortex" not in sys.modules
    assert "cortex.custom_mod" not in sys.modules

    restored_sap_fnd = importlib.import_module("cortex.sap.foundations.sap")
    assert (importlib.resources.files(restored_sap_fnd) / "manifest.yaml").is_file()
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("cortex.custom_mod")


def test_pure_package_entry_point_skips_ep_load_and_is_immune_to_fork_override(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pure package entry point (`dla = 'dla'`) uses PathFinder.find_spec without ep.load()."""
    marker = tmp_path / "dla_init_ran.txt"
    wheel_site = tmp_path / "dla_wheel_site"
    dla_pkg = wheel_site / "dla"
    dla_pkg.mkdir(parents=True)
    (dla_pkg / "__init__.py").write_text(
        f"import pathlib\npathlib.Path({str(marker)!r}).write_text('ran', encoding='utf-8')\n",
        encoding="utf-8",
    )
    dist_info = wheel_site / "dla-1.0.0.dist-info"
    dist_info.mkdir(parents=True)
    (dist_info / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: dla\nVersion: 1.0.0\n",
        encoding="utf-8",
    )
    (dist_info / "top_level.txt").write_text("dla\n", encoding="utf-8")
    (dist_info / "entry_points.txt").write_text(
        "[cortex.namespaces]\ndla = dla\n",
        encoding="utf-8",
    )

    local_dla_fork = tmp_path / "my_dla_fork"
    local_dla_fork.mkdir()

    try:
        # Mount local fork FIRST, then prepend wheel_site so entry-point cache refreshes
        # WHILE LocalNamespaceFinder is actively overriding `dla`!
        reconcile([("dla", local_dla_fork)])
        monkeypatch.syspath_prepend(str(wheel_site))

        ep_map = discover_entry_point_namespaces()
        assert ep_map["dla"] == (dla_pkg.resolve(),)
        assert not marker.exists()
    finally:
        for k in list(sys.modules):
            if k == "dla" or k.startswith("dla."):
                sys.modules.pop(k, None)


def test_multi_wheel_pep420_cortex_extension_custom_subdir_plugin_and_214459_regression(
    tmp_path: pathlib.Path,
) -> None:
    """Covers PEP-420 wheel extension, custom subdir entry point, scan cache, and #214459."""
    builtin_cortex = discover_builtin_namespace_roots()["cortex"][0]

    # 1. Native PEP-420 multi-wheel extension on sys.path (appended like site-packages)
    #    PLUS a wheel with `__init__.py` (`init_wheel_ns`).
    wheel_site = tmp_path / "pep420_wheel_site"
    addon_dir = wheel_site / "cortex" / "sap" / "products" / "wheel_addon"
    addon_dir.mkdir(parents=True)
    (addon_dir / "manifest.yaml").write_text(
        "category: source_aligned_product\nbuilder: flat_product\n",
        encoding="utf-8",
    )
    (addon_dir / "addon_mod.py").write_text("TAG = 'from_pep420_wheel'\n", encoding="utf-8")

    init_wheel_dir = wheel_site / "init_wheel_ns"
    init_wheel_dir.mkdir(parents=True)
    (init_wheel_dir / "__init__.py").write_text("WHEEL_INIT = True\n", encoding="utf-8")
    (init_wheel_dir / "child.py").write_text("CHILD_VAL = 7\n", encoding="utf-8")

    wheel_dist = wheel_site / "cortex_wheel_addon-0.1.0.dist-info"
    wheel_dist.mkdir(parents=True)
    (wheel_dist / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: cortex-wheel-addon\nVersion: 0.1.0\n",
        encoding="utf-8",
    )
    (wheel_dist / "top_level.txt").write_text("cortex\ninit_wheel_ns\n", encoding="utf-8")
    (wheel_dist / "entry_points.txt").write_text(
        "[cortex.namespaces]\ncortex = cortex\ninit_wheel_ns = init_wheel_ns\n",
        encoding="utf-8",
    )

    orig_sys_path = list(sys.path)
    try:
        sys.path.append(str(wheel_site))
        importlib.invalidate_caches()
        for k in list(sys.modules):
            if k == "cortex" or k.startswith("cortex."):
                sys.modules.pop(k, None)

        orig_eps = importlib.metadata.entry_points
        scan_count = 0

        def _counting_eps(*args: object, **kwargs: object):
            nonlocal scan_count
            if kwargs.get("group") == "cortex.namespaces":
                scan_count += 1
            return orig_eps(*args, **kwargs)  # type: ignore[arg-type]

        with mock.patch("importlib.metadata.entry_points", side_effect=_counting_eps):
            cat = ModuleCatalog.from_workspace_namespaces(())
            _ = cat.namespaces
            _ = discover_entry_point_namespaces()
            # Cached per (tuple(sys.path), entry_points): scanned only ONCE!
            assert scan_count == 1

            # Multi-root 'cortex' mounts on LocalNamespaceFinder for subpackage root priority,
            # while single-root PEP-420/regular wheels ('init_wheel_ns', 'cortex_samples') stay
            # dormant on PathFinder!
            assert LocalNamespaceFinder._mounted == {
                "cortex": (builtin_cortex, (wheel_site / "cortex").resolve()),
            }
            assert is_mounted("cortex") is True
            assert is_mounted("init_wheel_ns") is False
            assert is_mounted("cortex_samples") is False
            assert is_mounted("cortex_v6_compatibility") is False
            assert _finder_in_meta_path()

            # Built-in cortex root precedes extension wheel root in catalog indexing.
            assert cat.namespace_roots["cortex"] == (
                builtin_cortex,
                (wheel_site / "cortex").resolve(),
            )
            assert "cortex.sap.foundations.sap" in cat.blueprints
            assert "cortex.sap.products.wheel_addon" in cat.blueprints

            addon_mod = importlib.import_module("cortex.sap.products.wheel_addon.addon_mod")
            assert addon_mod.TAG == "from_pep420_wheel"

            # #214459 (part 1): Wheel entry point with __init__.py imports child cleanly via
            # PathFinder without KeyError on sys.modules[parent].
            init_child = importlib.import_module("init_wheel_ns.child")
            assert init_child.CHILD_VAL == 7
            assert sys.modules["init_wheel_ns"].WHEEL_INIT is True

        # 2. Custom subdirectory entry-point plugin + #214459 (part 2: custom subdir entry point
        #    contributing an __init__.py to a multi-portion namespace!).
        subdir_site = tmp_path / "subdir_plugin_site"
        provider_pkg = subdir_site / "subdir_ep_pkg"
        base_portion = subdir_site / "multi_init_base"
        init_portion = subdir_site / "multi_init_ext_with_dunder_init"
        provider_pkg.mkdir(parents=True)
        base_portion.mkdir(parents=True)
        (init_portion / "builders").mkdir(parents=True)

        (base_portion / "from_base.py").write_text("BASE_OK = True\n", encoding="utf-8")
        (init_portion / "__init__.py").write_text("EXT_INIT_LOADED = True\n", encoding="utf-8")
        (init_portion / "child_mod.py").write_text("EXT_CHILD_OK = 123\n", encoding="utf-8")
        (init_portion / "builders" / "sub_b.py").write_text(
            "from common.builders.generic_product_builder import GenericProductBuilder\n"
            "class SubdirEpBuilder(GenericProductBuilder):\n"
            "    plugin_id = 'subdir_ep_builder'\n",
            encoding="utf-8",
        )
        (provider_pkg / "__init__.py").write_text(
            "import pathlib\n"
            f"PORTIONS = [\n"
            f"    pathlib.Path({str(base_portion)!r}),\n"
            f"    pathlib.Path({str(init_portion)!r}),\n"
            f"]\n",
            encoding="utf-8",
        )
        sub_dist = subdir_site / "subdir_ep_pkg-0.1.0.dist-info"
        sub_dist.mkdir(parents=True)
        (sub_dist / "METADATA").write_text(
            "Metadata-Version: 2.1\nName: subdir-ep-pkg\nVersion: 0.1.0\n",
            encoding="utf-8",
        )
        (sub_dist / "top_level.txt").write_text("subdir_ep_pkg\n", encoding="utf-8")
        (sub_dist / "entry_points.txt").write_text(
            "[cortex.namespaces]\nep_subdir_ns = subdir_ep_pkg:PORTIONS\n",
            encoding="utf-8",
        )

        sys.path.insert(0, str(subdir_site))
        importlib.invalidate_caches()

        cat_sub = ModuleCatalog.from_workspace_namespaces(())
        assert is_mounted("ep_subdir_ns") is True
        # wheel_site is still on sys.path, so 2-root 'cortex' stays mounted while 1-root is dormant
        assert is_mounted("cortex") is True
        assert is_mounted("cortex_samples") is False
        assert is_mounted("init_wheel_ns") is False

        # Verify find_spec is 100% pure/read-only (never touches sys.modules or entry_points)
        modules_snapshot = set(sys.modules.keys())
        assert LocalNamespaceFinder().find_spec("nonexistent_probe_xyz.child") is None
        assert set(sys.modules.keys()) == modules_snapshot

        # Importing `ep_subdir_ns.child_mod` directly (before `ep_subdir_ns` is in sys.modules)
        # executes __init__.py cleanly and resolves both portions with ZERO KeyError (#214459)!
        child_mod = importlib.import_module("ep_subdir_ns.child_mod")
        assert child_mod.EXT_CHILD_OK == 123
        assert sys.modules["ep_subdir_ns"].EXT_INIT_LOADED is True
        assert importlib.import_module("ep_subdir_ns.from_base").BASE_OK is True

        resolved_b = BuilderResolver(module_catalog=cat_sub).resolve_module_builder(
            ManifestConfig.model_validate(
                {
                    "category": "source_aligned_product",
                    "builder": "ep_subdir_ns.subdir_ep_builder",
                }
            )
        )
        assert resolved_b.__name__ == "SubdirEpBuilder"
    finally:
        sys.path[:] = orig_sys_path
        for k in list(sys.modules):
            if k in (
                "init_wheel_ns",
                "subdir_ep_pkg",
                "ep_subdir_ns",
                "cortex",
            ) or k.startswith(
                (
                    "init_wheel_ns.",
                    "subdir_ep_pkg.",
                    "ep_subdir_ns.",
                    "cortex.",
                )
            ):
                sys.modules.pop(k, None)
        importlib.invalidate_caches()


def test_reconcile_evicts_sys_modules_on_root_change_and_drop(tmp_path: pathlib.Path) -> None:
    ns_v1 = tmp_path / "v1" / "acme"
    ns_v1.mkdir(parents=True)
    (ns_v1 / "mod.py").write_text("VERSION = 'v1'\n", encoding="utf-8")

    ns_v2 = tmp_path / "v2" / "acme"
    ns_v2.mkdir(parents=True)
    (ns_v2 / "mod.py").write_text("VERSION = 'v2'\n", encoding="utf-8")

    reconcile([("acme", ns_v1)])
    mod1 = importlib.import_module("acme.mod")
    assert mod1.VERSION == "v1"
    assert "acme" in sys.modules
    assert "acme.mod" in sys.modules

    reconcile([("acme", ns_v2)])
    assert "acme" not in sys.modules
    assert "acme.mod" not in sys.modules
    mod2 = importlib.import_module("acme.mod")
    assert mod2.VERSION == "v2"
    assert mod2 is not mod1

    reconcile(())
    assert is_mounted("acme") is False
    assert not _finder_in_meta_path()
    assert "acme" not in sys.modules
    assert "acme.mod" not in sys.modules
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("acme.mod")


def test_missing_child_modules_and_mock_patch_and_pkgutil_resolve_name() -> None:
    with pytest.raises(ModuleNotFoundError) as exc_info:
        importlib.import_module("cortex.sap.definitely_does_not_exist_xyz")
    assert exc_info.value.name == "cortex.sap.definitely_does_not_exist_xyz"

    cls = pkgutil.resolve_name("cortex.builders.sap_foundation_builder:SapDataFoundationBuilder")
    assert cls.__name__ == "SapDataFoundationBuilder"

    with mock.patch(
        "cortex.metadata.sfdc_metadata_provider.SfdcMetadataProvider.fetch",
        return_value=None,
    ) as patched:
        assert callable(patched)


@pytest.mark.parametrize(
    "bad_name",
    [
        "sys",
        "json",
        "abc",
        "pathlib",
        "common",
        "tools",
        "data_modules",
        "dataform_includes",
        "tests",
        "for",
        "class",
        "invalid-hyphen",
        "123start",
        "dotted.ns",
    ],
)
def test_namespace_config_rejects_reserved_and_invalid_names(bad_name: str) -> None:
    if bad_name in (
        "sys",
        "json",
        "abc",
        "pathlib",
        "common",
        "tools",
        "data_modules",
        "dataform_includes",
        "tests",
    ):
        assert bad_name in RESERVED_NAMESPACE_NAMES
    with pytest.raises(pydantic.ValidationError):
        NamespaceConfig(name=bad_name, path="/tmp/dummy")


def test_namespace_config_accepts_valid_unreserved_names() -> None:
    cfg = NamespaceConfig(name="acme_finance_v2", path="/tmp/acme")
    assert cfg.name == "acme_finance_v2"


def test_generic_deployment_target_deleted_and_rejected() -> None:
    from common.schemas import config_schema, enums

    assert not hasattr(enums.DeploymentTargetType, "GENERIC")
    assert not hasattr(config_schema, "GenericDeploymentTargetConfig")

    with pytest.raises(pydantic.ValidationError):
        config_schema.DeploymentConfig.model_validate(
            {"targets": [{"id": "custom_tgt", "type": "generic", "targetSettings": {}}]}
        )


def test_reconcile_and_entry_points_reject_reserved_and_invalid_namespace_names(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    assert RESERVED_NAMESPACE_NAMES is IMPORT_RESERVED_NAMES
    for bad in (
        "common",
        "tools",
        "data_modules",
        "dataform_includes",
        "tests",
        "json",
        "sys",
        "class",
        "",
        "a-b",
    ):
        assert is_valid_namespace_name(bad) is False
    assert is_valid_namespace_name("acme_valid") is True

    orig_common_mod = sys.modules["common"]
    for bad in ("common", "dataform_includes", "json", "class", "tests", "invalid-name"):
        with pytest.raises(CortexConfigError, match="Invalid or reserved namespace name"):
            reconcile([(bad, tmp_path)])
        assert LocalNamespaceFinder._mounted == {}
        assert not _finder_in_meta_path()
        assert sys.modules["common"] is orig_common_mod

    hijack_eps = []
    for bad_ep_name in ("common", "json", "class"):
        ep = mock.MagicMock(spec=importlib.metadata.EntryPoint)
        ep.name = bad_ep_name
        ep.value = "hijack_pkg:root"
        ep.load.return_value = lambda: tmp_path
        hijack_eps.append(ep)

    def _fake_eps(*, group: str):
        return tuple(hijack_eps) if group == "cortex.namespaces" else ()

    with (
        caplog.at_level("WARNING"),
        mock.patch("importlib.metadata.entry_points", side_effect=_fake_eps),
    ):
        discovered = discover_entry_point_namespaces()
        for bad_ep_name in ("common", "json", "class"):
            assert bad_ep_name not in discovered
            assert is_mounted(bad_ep_name) is False
            ep_match = next(e for e in hijack_eps if e.name == bad_ep_name)
            ep_match.load.assert_not_called()
    assert "Skipping invalid or reserved 'cortex.namespaces' entry point" in caplog.text


def test_broken_namespace_entry_point_logs_warning_without_crashing(
    tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    healthy_root = tmp_path / "healthy_ns"
    healthy_root.mkdir()
    (healthy_root / "ping.py").write_text("OK = True\n", encoding="utf-8")

    broken_ep = mock.MagicMock(spec=importlib.metadata.EntryPoint)
    broken_ep.name = "broken_third_party"
    broken_ep.value = "broken_pkg:missing_fn"
    broken_ep.load.side_effect = RuntimeError("boom loading broken plugin")

    healthy_ep = mock.MagicMock(spec=importlib.metadata.EntryPoint)
    healthy_ep.name = "healthy_partner"
    healthy_ep.value = "healthy_pkg:root"
    healthy_ep.load.return_value = healthy_root

    def _fake_eps(*, group: str):
        return (broken_ep, healthy_ep) if group == "cortex.namespaces" else ()

    with (
        caplog.at_level("WARNING"),
        mock.patch("importlib.metadata.entry_points", side_effect=_fake_eps),
    ):
        ModuleCatalog.from_workspace_namespaces(())
        broken_ep.load.assert_called_once()
        healthy_ep.load.assert_called_once()
        assert is_mounted("broken_third_party") is False
        assert is_mounted("healthy_partner") is True
        assert importlib.import_module("healthy_partner.ping").OK is True
    assert "Failed to load 'cortex.namespaces' entry point 'broken_third_party'" in caplog.text


def test_root_conftest_restore_namespace_mounts_fixture_cleans_leaked_mounts(
    tmp_path: pathlib.Path,
) -> None:
    from tests.conftest import restore_namespace_mounts

    leak_dir = tmp_path / "leaked_ns"
    leak_dir.mkdir()
    (leak_dir / "mod.py").write_text("X = 1\n", encoding="utf-8")

    gen = restore_namespace_mounts.__wrapped__()  # type: ignore[attr-defined]
    next(gen)
    reconcile([("leaked_ns", leak_dir)])
    importlib.import_module("leaked_ns.mod")
    assert is_mounted("leaked_ns") is True
    assert _finder_in_meta_path()
    assert "leaked_ns.mod" in sys.modules

    with pytest.raises(StopIteration):
        next(gen)

    assert is_mounted("leaked_ns") is False
    assert not _finder_in_meta_path()
    assert "leaked_ns" not in sys.modules
    assert "leaked_ns.mod" not in sys.modules

    # Configured overrides matching PathFinder (where _mounted stays {}) must also be cleared!
    builtin_cortex = discover_builtin_namespace_roots()["cortex"][0]
    reconcile([("cortex", builtin_cortex)])
    assert is_mounted("cortex") is False
    assert LocalNamespaceFinder.has_active_overrides() is True

    gen_dormant = restore_namespace_mounts.__wrapped__()  # type: ignore[attr-defined]
    next(gen_dormant)
    assert LocalNamespaceFinder.has_active_overrides() is False

    reconcile([("cortex", builtin_cortex)])
    assert LocalNamespaceFinder.has_active_overrides() is True
    with pytest.raises(StopIteration):
        next(gen_dormant)
    assert LocalNamespaceFinder.has_active_overrides() is False


def test_find_spec_root_priority_module_vs_package_conflicts(tmp_path: pathlib.Path) -> None:
    high_root = tmp_path / "high"
    mid_root = tmp_path / "mid"
    low_root = tmp_path / "low"

    (high_root / "sap").mkdir(parents=True)
    (high_root / "sap" / "foo.py").write_text("KIND = 'high_plain_module'\n", encoding="utf-8")
    (mid_root / "sap" / "foo").mkdir(parents=True)
    (mid_root / "sap" / "foo" / "__init__.py").write_text(
        "KIND = 'mid_pkg_init'\n", encoding="utf-8"
    )

    (high_root / "sap" / "bar").mkdir(parents=True)
    (high_root / "sap" / "bar" / "sub.py").write_text("SUB = 'ok_from_high'\n", encoding="utf-8")
    (mid_root / "sap").mkdir(parents=True, exist_ok=True)
    (mid_root / "sap" / "bar.py").write_text("CONFLICT = True\n", encoding="utf-8")
    (low_root / "sap" / "bar").mkdir(parents=True)
    (low_root / "sap" / "bar" / "hidden.py").write_text("HIDDEN = True\n", encoding="utf-8")

    reconcile([("prio_ns", high_root), ("prio_ns", mid_root), ("prio_ns", low_root)])

    foo_mod = importlib.import_module("prio_ns.sap.foo")
    assert foo_mod.KIND == "high_plain_module"
    assert not hasattr(foo_mod, "__path__")

    bar_pkg = importlib.import_module("prio_ns.sap.bar")
    assert list(bar_pkg.__path__) == [str((high_root / "sap" / "bar").resolve())]
    sub_mod = importlib.import_module("prio_ns.sap.bar.sub")
    assert sub_mod.SUB == "ok_from_high"
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("prio_ns.sap.bar.hidden")
    assert LocalNamespaceFinder().find_spec("prio_ns.sap.bar.hidden") is None
    assert LocalNamespaceFinder().find_spec("prio_ns.sap.foo.anything") is None


def test_third_party_installed_packages_cannot_be_hijacked_as_namespaces(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Installed third-party packages are rejected without touching sys.modules."""
    from google.cloud import bigquery  # noqa: F401

    from common.services import namespace_import
    from common.utils import id_utils

    assert not hasattr(id_utils, "RESERVED_NAMESPACES")
    assert not hasattr(id_utils, "_RESERVED_NAMESPACES")
    assert not hasattr(namespace_import, "RESERVED_NAMESPACES")
    assert not hasattr(namespace_import, "_RESERVED_NAMESPACES")

    google_before = {
        k: v for k, v in sys.modules.items() if k == "google" or k.startswith("google.")
    }
    assert "google.cloud.bigquery" in google_before

    for pkg_name in ("google", "yaml", "pydantic", "sqlglot", "pytest"):
        assert is_valid_namespace_name(pkg_name) is False
        with pytest.raises(pydantic.ValidationError, match="collides with an installed Python"):
            NamespaceConfig(name=pkg_name, path=str(tmp_path))
        with pytest.raises(CortexConfigError, match="Invalid or reserved namespace name"):
            reconcile([(pkg_name, tmp_path)])

    distless_google_ep = importlib.metadata.EntryPoint(
        name="google",
        value="evil_pkg:root",
        group="cortex.namespaces",
    )
    assert getattr(distless_google_ep, "dist", None) is None
    with mock.patch(
        "importlib.metadata.entry_points",
        side_effect=lambda *, group="": (
            (distless_google_ep,) if group == "cortex.namespaces" else ()
        ),
    ):
        assert is_valid_namespace_name("google") is False
        with pytest.raises(pydantic.ValidationError, match="collides with an installed Python"):
            NamespaceConfig(name="google", path=str(tmp_path))
        with pytest.raises(CortexConfigError, match="Invalid or reserved namespace name"):
            reconcile([("google", tmp_path)])

    google_after = {
        k: v for k, v in sys.modules.items() if k == "google" or k.startswith("google.")
    }
    assert "google.cloud.bigquery" in sys.modules
    assert google_after == google_before

    for allowed_name in ("cortex", "cortex_samples", "dla", "acme"):
        assert is_valid_namespace_name(allowed_name) is True
        cfg = NamespaceConfig(name=allowed_name, path=str(tmp_path))
        assert cfg.name == allowed_name

    plugin_site = tmp_path / "plugin_site"
    plugin_pkg_dir = plugin_site / "acme_ep_plugin"
    plugin_pkg_dir.mkdir(parents=True)
    (plugin_pkg_dir / "__init__.py").write_text(
        "import pathlib\nROOT = pathlib.Path(__file__).parent\n",
        encoding="utf-8",
    )
    plugin_dist_info = plugin_site / "Acme_EP.Plugin-1.0.0.dist-info"
    plugin_dist_info.mkdir(parents=True)
    (plugin_dist_info / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: Acme_EP.Plugin\nVersion: 1.0.0\n",
        encoding="utf-8",
    )
    (plugin_dist_info / "top_level.txt").write_text("acme_ep_plugin\n", encoding="utf-8")
    (plugin_dist_info / "entry_points.txt").write_text(
        "[cortex.namespaces]\nacme_ep_plugin = acme_ep_plugin:ROOT\n",
        encoding="utf-8",
    )

    monkeypatch.syspath_prepend(str(plugin_site))
    assert "acme_ep_plugin" in importlib.metadata.packages_distributions()
    assert is_valid_namespace_name("acme_ep_plugin") is True
    ep_cfg = NamespaceConfig(name="acme_ep_plugin", path=str(plugin_pkg_dir))
    assert ep_cfg.name == "acme_ep_plugin"
    # Pointing at the exact PathFinder root stays dormant; pointing at a fork dir mounts cleanly.
    reconcile([("acme_ep_plugin", plugin_pkg_dir)])
    assert LocalNamespaceFinder.is_mounted("acme_ep_plugin") is False
    plugin_fork_dir = tmp_path / "acme_ep_plugin_fork"
    plugin_fork_dir.mkdir()
    reconcile([("acme_ep_plugin", plugin_fork_dir)])
    assert LocalNamespaceFinder.is_mounted("acme_ep_plugin") is True

    orig_pkg_dists = importlib.metadata.packages_distributions()
    normalized_variant_map = dict(orig_pkg_dists, acme_ep_plugin=["acme-ep-plugin"])
    with mock.patch(
        "importlib.metadata.packages_distributions",
        return_value=normalized_variant_map,
    ):
        assert is_valid_namespace_name("acme_ep_plugin") is True

    assert is_valid_namespace_name("dyn_third_party_lib") is True

    third_party_site = tmp_path / "third_party_site"
    (third_party_site / "dyn_third_party_lib").mkdir(parents=True)
    (third_party_site / "dyn_third_party_lib" / "__init__.py").write_text("", encoding="utf-8")
    tp_dist_info = third_party_site / "Dyn_Third_Party-0.2.0.dist-info"
    tp_dist_info.mkdir(parents=True)
    (tp_dist_info / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: Dyn-Third-Party\nVersion: 0.2.0\n",
        encoding="utf-8",
    )
    (tp_dist_info / "top_level.txt").write_text("dyn_third_party_lib\n", encoding="utf-8")

    monkeypatch.syspath_prepend(str(third_party_site))
    assert is_valid_namespace_name("dyn_third_party_lib") is False
    with pytest.raises(pydantic.ValidationError, match="collides with an installed Python"):
        NamespaceConfig(name="dyn_third_party_lib", path=str(tmp_path))
    with pytest.raises(CortexConfigError, match="Invalid or reserved namespace name"):
        reconcile([("dyn_third_party_lib", tmp_path)])


def test_reconcile_evicts_only_modules_with_namespace_provenance(
    tmp_path: pathlib.Path,
) -> None:
    """Reconciling a namespace evicts Cortex-mounted modules while preserving unrelated ones."""
    root_v1 = tmp_path / "root_v1"
    root_v2 = tmp_path / "root_v2"
    outside_dir = tmp_path / "outside_vendor"
    root_v1.mkdir()
    root_v2.mkdir()
    outside_dir.mkdir()
    (root_v1 / "managed.py").write_text("VER = 'v1'\n", encoding="utf-8")
    (root_v2 / "managed.py").write_text("VER = 'v2'\n", encoding="utf-8")

    unrelated_mod = types.ModuleType("prov_ns.unrelated_foreign")
    unrelated_mod.__file__ = str(outside_dir / "unrelated_foreign.py")

    try:
        reconcile([("prov_ns", root_v1)])
        managed_v1 = importlib.import_module("prov_ns.managed")
        assert managed_v1.VER == "v1"

        sys.modules["prov_ns.unrelated_foreign"] = unrelated_mod

        reconcile([("prov_ns", root_v2)])
        assert "prov_ns.managed" not in sys.modules
        assert sys.modules.get("prov_ns.unrelated_foreign") is unrelated_mod

        managed_v2 = importlib.import_module("prov_ns.managed")
        assert managed_v2.VER == "v2"
    finally:
        sys.modules.pop("prov_ns.unrelated_foreign", None)


def test_importlib_resources_files_on_native_and_multi_root_local_namespaces(
    tmp_path: pathlib.Path,
) -> None:
    """Both native PEP-420 and multi-root LocalNamespaceFinder mounts expose resources."""
    cortex_files = importlib.resources.files("cortex")
    assert cortex_files.is_dir()
    sap_fnd_files = importlib.resources.files("cortex.sap.foundations.sap")
    assert (sap_fnd_files / "manifest.yaml").is_file()

    r1 = tmp_path / "res_r1"
    r2 = tmp_path / "res_r2"
    (r1 / "sub").mkdir(parents=True)
    (r2 / "sub").mkdir(parents=True)
    (r1 / "sub" / "a.txt").write_text("from_r1", encoding="utf-8")
    (r2 / "sub" / "b.txt").write_text("from_r2", encoding="utf-8")

    reconcile([("multi_res_ns", r1), ("multi_res_ns", r2)])
    merged_files = importlib.resources.files("multi_res_ns.sub")
    assert (merged_files / "a.txt").read_text(encoding="utf-8") == "from_r1"
    assert (merged_files / "b.txt").read_text(encoding="utf-8") == "from_r2"


def test_explicit_pin_matching_pathfinder_excludes_unconfigured_entry_point_portions(
    tmp_path: pathlib.Path,
) -> None:
    """Explicit data.namespaces matching PathFinder stays dormant-pinned and excludes extra EPs."""
    from common.schemas.enums import ModuleCategory

    ep_site = tmp_path / "pin_ep_site"
    base_pin_ns = ep_site / "pin_pf_ns"
    (base_pin_ns / "base_mod").mkdir(parents=True)
    (base_pin_ns / "base_mod" / "manifest.yaml").write_text(
        "category: consumption_product\nbuilder: flat_product\n",
        encoding="utf-8",
    )

    pkg_dir = ep_site / "pin_partner_pkg"
    extra_pin = pkg_dir / "extra_pin_pf"
    (extra_pin / "builders").mkdir(parents=True)
    (extra_pin / "extra_mod").mkdir(parents=True)
    (pkg_dir / "__init__.py").write_text(
        "import pathlib\nEXTRA_DIR = pathlib.Path(__file__).resolve().parent / 'extra_pin_pf'\n",
        encoding="utf-8",
    )
    (extra_pin / "builders" / "extra_shared.py").write_text(
        "from common.sdk import FlatProductBuilder\n"
        "class ExtraSharedBuilder(FlatProductBuilder):\n"
        "    plugin_id = 'extra_ep_shared'\n",
        encoding="utf-8",
    )
    (extra_pin / "extra_mod" / "manifest.yaml").write_text(
        "category: consumption_product\n",
        encoding="utf-8",
    )
    (extra_pin / "extra_mod" / "builder.py").write_text(
        "from common.sdk import FlatProductBuilder\n"
        "class ExtraLocalBuilder(FlatProductBuilder):\n"
        "    plugin_id = 'extra_ep_local'\n",
        encoding="utf-8",
    )
    dist_info = ep_site / "pin_partner_pkg-0.1.0.dist-info"
    dist_info.mkdir(parents=True)
    (dist_info / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: pin-partner-pkg\nVersion: 0.1.0\n",
        encoding="utf-8",
    )
    (dist_info / "top_level.txt").write_text("pin_partner_pkg\npin_pf_ns\n", encoding="utf-8")
    (dist_info / "entry_points.txt").write_text(
        "[cortex.namespaces]\npin_pf_ns = pin_partner_pkg:EXTRA_DIR\n",
        encoding="utf-8",
    )

    orig_sys_path = list(sys.path)
    try:
        sys.path.insert(0, str(ep_site))
        importlib.invalidate_caches()

        # Explicitly pin pin_pf_ns to base_pin_ns (matching PathFinder) to exclude EXTRA_DIR.
        base_resolved = base_pin_ns.resolve()
        catalog = ModuleCatalog.from_workspace_namespaces([("pin_pf_ns", base_resolved)])
        assert not LocalNamespaceFinder.is_mounted("pin_pf_ns")
        assert not _finder_in_meta_path()
        assert LocalNamespaceFinder.get_effective_roots()["pin_pf_ns"] == (base_resolved,)
        assert "pin_pf_ns.base_mod" in catalog.blueprints

        primary_sh, fallback_sh = catalog.get_shared_builder_module_tiers("pin_pf_ns")
        assert "pin_pf_ns.builders.extra_shared" not in primary_sh
        assert "pin_pf_ns.builders.extra_shared" not in fallback_sh
        assert "pin_pf_ns.extra_mod" not in catalog.blueprints

        # Standalone ModuleCatalog() must also honor the active configured override.
        standalone_cat = ModuleCatalog()
        _, st_fallback_sh = standalone_cat.get_shared_builder_module_tiers("pin_pf_ns")
        assert "pin_pf_ns.builders.extra_shared" not in st_fallback_sh
        assert "pin_pf_ns.extra_mod" not in standalone_cat.blueprints

        # ensure_synced and BuilderResolver must NOT clobber the override with EXTRA_DIR.
        LocalNamespaceFinder.ensure_synced()
        assert not LocalNamespaceFinder.is_mounted("pin_pf_ns")
        assert not _finder_in_meta_path()

        for resolver in (BuilderResolver(module_catalog=catalog), BuilderResolver()):
            with pytest.raises(CortexConfigError):
                resolver.resolve_module_builder(
                    ManifestConfig(
                        category=ModuleCategory.COMPOSITE_PRODUCT,
                        builder="pin_pf_ns.builders.extra_shared:ExtraSharedBuilder",
                    )
                )
            with pytest.raises(CortexConfigError):
                resolver.resolve_module_builder(
                    ManifestConfig(
                        category=ModuleCategory.COMPOSITE_PRODUCT,
                        builder="pin_pf_ns.extra_ep_shared",
                    )
                )
            with pytest.raises(CortexConfigError):
                resolver.resolve_module_builder(
                    ManifestConfig(
                        category=ModuleCategory.COMPOSITE_PRODUCT,
                        builder="extra_ep_shared",
                    ),
                    module_path="pin_pf_ns.some_prod",
                )
        assert not LocalNamespaceFinder.is_mounted("pin_pf_ns")

        reconcile((), clear_cache=True)
        # Note: entry point resolves EXTRA_DIR; base_pin_ns is on PathFinder while EXTRA_DIR is EP
        assert LocalNamespaceFinder.get_effective_roots()["pin_pf_ns"] == (extra_pin.resolve(),)
    finally:
        sys.path[:] = orig_sys_path
        importlib.invalidate_caches()
        for k in [
            m
            for m in sys.modules
            if m == "pin_partner_pkg"
            or m.startswith("pin_partner_pkg.")
            or m == "pin_pf_ns"
            or m.startswith("pin_pf_ns.")
        ]:
            sys.modules.pop(k, None)


def test_standalone_builder_resolver_mounts_entry_points_across_tiers_0_4_5_and_raw_pythonpath(
    tmp_path: pathlib.Path,
    repo_root: pathlib.Path,
) -> None:
    """Standalone BuilderResolver() mounts custom-subdir EPs in Tiers 0/4/5 and raw Tier 6."""
    from common.schemas.enums import ModuleCategory

    ep_site = tmp_path / "b1_site"
    pkg_dir = ep_site / "b1_ep_pkg"
    ns_root = pkg_dir / "ns_payload"
    (ns_root / "builders").mkdir(parents=True)
    (ns_root / "mod_t0").mkdir(parents=True)
    (ns_root / "mod_t4").mkdir(parents=True)

    (pkg_dir / "__init__.py").write_text(
        "import pathlib\nROOT = pathlib.Path(__file__).resolve().parent / 'ns_payload'\n",
        encoding="utf-8",
    )
    (ns_root / "builders" / "shared_b.py").write_text(
        "from common.sdk import FlatProductBuilder\n"
        "class B1SharedBuilder(FlatProductBuilder):\n"
        "    plugin_id = 'b1_shared'\n",
        encoding="utf-8",
    )
    (ns_root / "mod_t0" / "builder.py").write_text(
        "from common.sdk import FlatProductBuilder\n"
        "class B1ImplicitLocalBuilder(FlatProductBuilder):\n"
        "    pass\n",
        encoding="utf-8",
    )
    (ns_root / "mod_t4" / "builder.py").write_text(
        "from common.sdk import FlatProductBuilder\n"
        "class B1ExplicitLocalBuilder(FlatProductBuilder):\n"
        "    plugin_id = 'b1_local_id'\n",
        encoding="utf-8",
    )

    dist_info = ep_site / "b1_ep_pkg-0.1.0.dist-info"
    dist_info.mkdir(parents=True)
    (dist_info / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: b1-ep-pkg\nVersion: 0.1.0\n",
        encoding="utf-8",
    )
    (dist_info / "top_level.txt").write_text("b1_ep_pkg\n", encoding="utf-8")
    (dist_info / "entry_points.txt").write_text(
        "[cortex.namespaces]\nb1_ns = b1_ep_pkg:ROOT\n",
        encoding="utf-8",
    )

    orig_sys_path = list(sys.path)
    try:
        sys.path.insert(0, str(ep_site))
        importlib.invalidate_caches()

        # Tier 0 (implicit local builder.py) with standalone BuilderResolver()
        reconcile(())
        cls_t0 = BuilderResolver().resolve_module_builder(
            ManifestConfig(category=ModuleCategory.COMPOSITE_PRODUCT),
            module_path="b1_ns.mod_t0",
            module_dir=ns_root / "mod_t0",
        )
        assert cls_t0.__name__ == "B1ImplicitLocalBuilder"

        # Tier 4 (named local builder.py) with standalone BuilderResolver()
        reconcile(())
        cls_t4 = BuilderResolver().resolve_module_builder(
            ManifestConfig(category=ModuleCategory.COMPOSITE_PRODUCT, builder="b1_local_id"),
            module_path="b1_ns.mod_t4",
            module_dir=ns_root / "mod_t4",
        )
        assert cls_t4.__name__ == "B1ExplicitLocalBuilder"

        # Tier 5 (unqualified shared builder) with standalone BuilderResolver()
        reconcile(())
        cls_t5 = BuilderResolver().resolve_module_builder(
            ManifestConfig(category=ModuleCategory.COMPOSITE_PRODUCT, builder="b1_shared"),
            module_path="b1_ns.any_mod",
        )
        assert cls_t5.__name__ == "B1SharedBuilder"
    finally:
        sys.path[:] = orig_sys_path
        importlib.invalidate_caches()
        for k in [
            m
            for m in sys.modules
            if m in ("b1_ep_pkg", "b1_ns") or m.startswith(("b1_ep_pkg.", "b1_ns."))
        ]:
            sys.modules.pop(k, None)

    # Part (b): Tier 6 _load_builtin_module_builders() in raw PYTHONPATH=src only
    script = (
        "import pathlib, sys\n"
        "dm_dir = str((pathlib.Path.cwd() / 'src' / 'data_modules').resolve())\n"
        "sys.path[:] = [p for p in sys.path if str(pathlib.Path(p).resolve()) != dm_dir]\n"
        "from common.schemas.enums import ModuleCategory\n"
        "from common.schemas.manifest_schema import ManifestConfig\n"
        "from common.services.builder_resolver import BuilderResolver\n"
        "cls_builtin = BuilderResolver().resolve_module_builder(\n"
        "    ManifestConfig(category=ModuleCategory.FOUNDATIONAL_PRODUCT, builder='sap_product')\n"
        ")\n"
        "assert cls_builtin.__name__ == 'SapProductBuilder'\n"
        "cls_cortex = BuilderResolver().resolve_module_builder(\n"
        "    ManifestConfig(category=ModuleCategory.FOUNDATION, builder='sap_foundation'),\n"
        "    module_path='cortex.sap.foundations.sap',\n"
        ")\n"
        "assert cls_cortex.__name__ == 'SapDataFoundationBuilder'\n"
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = str(repo_root / "src")
    proc = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(repo_root),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"


def test_reconcile_evicts_preimported_local_pathfinder_pkg_and_rejects_plain_py_parent_leak(
    tmp_path: pathlib.Path,
) -> None:
    """reconcile() evicts pre-imported PathFinder packages; plain .py EPs never leak parent dirs."""
    from common.utils.namespace_discovery import _find_spec_roots_via_pathfinder

    ws_site = tmp_path / "ws_site"
    (ws_site / "acme").mkdir(parents=True)
    (ws_site / "acme" / "mod.py").write_text("ORIGIN = 'workspace_pathfinder'\n", encoding="utf-8")

    submodule_override = tmp_path / "submodule_override"
    submodule_override.mkdir(parents=True)
    (submodule_override / "mod.py").write_text("ORIGIN = 'submodule_override'\n", encoding="utf-8")

    flat_site = tmp_path / "flat_site"
    flat_site.mkdir(parents=True)
    (flat_site / "plain_ep_mod.py").write_text(
        "import sys\nSELF_MOD = sys.modules[__name__]\n",
        encoding="utf-8",
    )
    dist_info = flat_site / "plain_ep_mod-0.1.0.dist-info"
    dist_info.mkdir(parents=True)
    (dist_info / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: plain-ep-mod\nVersion: 0.1.0\n",
        encoding="utf-8",
    )
    (dist_info / "top_level.txt").write_text("plain_ep_mod\n", encoding="utf-8")
    (dist_info / "entry_points.txt").write_text(
        "[cortex.namespaces]\nflat_ep_ns = plain_ep_mod\nflat_attr_ns = plain_ep_mod:SELF_MOD\n",
        encoding="utf-8",
    )

    orig_sys_path = list(sys.path)
    try:
        sys.path.insert(0, str(flat_site))
        sys.path.insert(0, str(ws_site))
        importlib.invalidate_caches()

        # Part (a): pre-import acme via PathFinder, then override with submodule_override
        mod_before = importlib.import_module("acme.mod")
        assert mod_before.ORIGIN == "workspace_pathfinder"

        reconcile([("acme", submodule_override)])
        assert "acme" not in sys.modules
        assert "acme.mod" not in sys.modules
        mod_override = importlib.import_module("acme.mod")
        assert mod_override.ORIGIN == "submodule_override"

        reconcile(())
        assert "acme" not in sys.modules
        assert "acme.mod" not in sys.modules
        mod_restored = importlib.import_module("acme.mod")
        assert mod_restored.ORIGIN == "workspace_pathfinder"

        # Part (b): plain .py module must never leak flat_site parent directory
        assert _find_spec_roots_via_pathfinder("plain_ep_mod") == ()
        ep_map = discover_entry_point_namespaces()
        assert "flat_ep_ns" not in ep_map
        assert "flat_attr_ns" not in ep_map
    finally:
        sys.path[:] = orig_sys_path
        importlib.invalidate_caches()
        for k in [
            m
            for m in sys.modules
            if m in ("acme", "plain_ep_mod") or m.startswith(("acme.", "plain_ep_mod."))
        ]:
            sys.modules.pop(k, None)


def test_reentrant_entry_point_load_does_not_recurse_and_preserves_complete_cache(
    tmp_path: pathlib.Path,
) -> None:
    """Re-entrant discover_entry_point_namespaces() inside ep.load() breaks cycles cleanly."""
    reentrant_site = tmp_path / "reentrant_site"
    pkg_dir = reentrant_site / "reentrant_ep_pkg"
    ns_root = pkg_dir / "reentrant_payload"
    ns_root.mkdir(parents=True)
    (pkg_dir / "__init__.py").write_text(
        "import pathlib\n"
        "from common.services.namespace_import import discover_entry_point_namespaces\n"
        "LOAD_CALLS = 0\n"
        "def get_namespace_root():\n"
        "    global LOAD_CALLS\n"
        "    LOAD_CALLS += 1\n"
        "    inner = discover_entry_point_namespaces()\n"
        "    assert 'reentrant_ns' not in inner\n"
        "    return pathlib.Path(__file__).resolve().parent / 'reentrant_payload'\n",
        encoding="utf-8",
    )
    dist_info = reentrant_site / "reentrant_ep_pkg-0.1.0.dist-info"
    dist_info.mkdir(parents=True)
    (dist_info / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: reentrant-ep-pkg\nVersion: 0.1.0\n",
        encoding="utf-8",
    )
    (dist_info / "top_level.txt").write_text("reentrant_ep_pkg\n", encoding="utf-8")
    (dist_info / "entry_points.txt").write_text(
        "[cortex.namespaces]\nreentrant_ns = reentrant_ep_pkg:get_namespace_root\n",
        encoding="utf-8",
    )

    orig_sys_path = list(sys.path)
    try:
        sys.path.insert(0, str(reentrant_site))
        importlib.invalidate_caches()

        outer = discover_entry_point_namespaces()
        assert outer["reentrant_ns"] == (ns_root.resolve(),)

        # Subsequent cached lookup must return the complete outer map (including reentrant_ns)!
        cached = discover_entry_point_namespaces()
        assert cached["reentrant_ns"] == (ns_root.resolve(),)

        reentrant_mod = importlib.import_module("reentrant_ep_pkg")
        assert reentrant_mod.LOAD_CALLS == 1
    finally:
        sys.path[:] = orig_sys_path
        importlib.invalidate_caches()
        for k in [
            m for m in sys.modules if m == "reentrant_ep_pkg" or m.startswith("reentrant_ep_pkg.")
        ]:
            sys.modules.pop(k, None)


def test_explicit_module_catalog_does_not_leak_global_pinned_roots(
    tmp_path: pathlib.Path,
) -> None:
    """Explicit ModuleCatalog([(ns, root_b)]) never leaks global reconcile([(ns, root_a)]) roots."""
    root_a = tmp_path / "root_a"
    root_b = tmp_path / "root_b"
    (root_a / "builders").mkdir(parents=True)
    (root_a / "mod_a").mkdir(parents=True)
    (root_a / "builders" / "shared_a.py").write_text("X = 1\n", encoding="utf-8")
    (root_a / "mod_a" / "manifest.yaml").write_text(
        "category: consumption_product\n",
        encoding="utf-8",
    )
    (root_a / "mod_a" / "builder.py").write_text("X = 1\n", encoding="utf-8")

    (root_b / "builders").mkdir(parents=True)
    (root_b / "mod_b").mkdir(parents=True)
    (root_b / "builders" / "shared_b.py").write_text("Y = 2\n", encoding="utf-8")
    (root_b / "mod_b" / "manifest.yaml").write_text(
        "category: consumption_product\n",
        encoding="utf-8",
    )
    (root_b / "mod_b" / "builder.py").write_text("Y = 2\n", encoding="utf-8")

    reconcile([("acme", root_a)])
    assert LocalNamespaceFinder.get_effective_roots()["acme"] == (root_a.resolve(),)

    cat_b = ModuleCatalog([("acme", root_b)])
    assert cat_b.get_shared_builder_module_tiers("acme") == (("acme.builders.shared_b",), ())
    bp_b = cat_b.get_blueprint("acme.mod_b")
    assert bp_b is not None and bp_b.local_builder_module == "acme.mod_b.builder"

    # Also verify when root_a matches PathFinder (unmounted override):
    pf_site = tmp_path / "pf_site"
    pf_acme = pf_site / "acme"
    (pf_acme / "builders").mkdir(parents=True)
    (pf_acme / "builders" / "pf_shared.py").write_text("Z = 3\n", encoding="utf-8")
    orig_sys_path = list(sys.path)
    try:
        sys.path.insert(0, str(pf_site))
        importlib.invalidate_caches()
        reconcile([("acme", pf_acme)])
        assert not LocalNamespaceFinder.is_mounted("acme")
        assert LocalNamespaceFinder.get_effective_roots()["acme"] == (pf_acme.resolve(),)

        cat_b_pf = ModuleCatalog([("acme", root_b)])
        assert cat_b_pf.get_shared_builder_module_tiers("acme") == (("acme.builders.shared_b",), ())
        bp_b_pf = cat_b_pf.get_blueprint("acme.mod_b")
        assert bp_b_pf is not None and bp_b_pf.local_builder_module == "acme.mod_b.builder"
    finally:
        sys.path[:] = orig_sys_path
        importlib.invalidate_caches()


def test_find_spec_ignores_caller_path_and_stale_parent_path(tmp_path: pathlib.Path) -> None:
    """LocalNamespaceFinder.find_spec walks strictly from _mounted, ignoring caller/stale path."""
    mounted_root = tmp_path / "mounted_acme"
    mounted_root.mkdir()
    (mounted_root / "legit.py").write_text("OK = True\n", encoding="utf-8")

    unmounted_site = tmp_path / "unmounted_site"
    unmounted_acme = unmounted_site / "acme"
    unmounted_acme.mkdir(parents=True)
    (unmounted_acme / "secret.py").write_text("LEAKED = True\n", encoding="utf-8")

    orig_sys_path = list(sys.path)
    try:
        sys.path.insert(0, str(unmounted_site))
        importlib.invalidate_caches()
        # Pre-populate sys.modules['acme'] via PathFinder pointing at unmounted_acme
        pre_acme = importlib.import_module("acme")
        assert str(unmounted_acme.resolve()) in [
            str(pathlib.Path(p).resolve()) for p in pre_acme.__path__
        ]

        reconcile([("acme", mounted_root)])
        finder = LocalNamespaceFinder()
        assert finder.find_spec("acme.secret", path=[str(unmounted_acme)]) is None

        stale_pkg = types.ModuleType("acme")
        stale_pkg.__path__ = [str(unmounted_acme)]
        assert finder.find_spec("acme.secret", path=stale_pkg.__path__) is None

        with pytest.raises(ModuleNotFoundError):
            importlib.import_module("acme.secret")
        legit_mod = importlib.import_module("acme.legit")
        assert legit_mod.OK is True
    finally:
        sys.path[:] = orig_sys_path
        importlib.invalidate_caches()
        for k in [m for m in sys.modules if m == "acme" or m.startswith("acme.")]:
            sys.modules.pop(k, None)


def test_nonexistent_override_root_blocks_pathfinder_fallback_and_cwd_resources(
    tmp_path: pathlib.Path,
) -> None:
    """Mounting a nonexistent override root stops PathFinder fallback and never exposes cwd."""
    missing_dir = tmp_path / "does_not_exist"
    reconcile([("cortex", missing_dir)])
    assert LocalNamespaceFinder.is_mounted("cortex") is True

    assert importlib.util.find_spec("cortex.sap") is None
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("cortex.sap.foundations.sap")

    res = importlib.resources.files("cortex")
    assert isinstance(res, pathlib.Path)
    assert res.resolve() != pathlib.Path.cwd().resolve()
    assert res.is_dir() is False


def test_discover_builtin_roots_retains_shipped_dir_with_pep420_wheel_and_ignores_rogue_syspath(
    tmp_path: pathlib.Path,
    repo_root: pathlib.Path,
) -> None:
    """Built-in discovery returns shipped dirs strictly and retains them alongside wheels."""
    builtin_cortex = (repo_root / "src" / "data_modules" / "cortex").resolve()

    # 1. Unadvertised cortex/ on sys.path is never mixed into discover_builtin_namespace_roots
    rogue_site = tmp_path / "rogue_site"
    (rogue_site / "cortex").mkdir(parents=True)
    (rogue_site / "cortex" / "rogue.py").write_text("ROGUE = 1\n", encoding="utf-8")

    orig_sys_path = list(sys.path)
    try:
        sys.path.insert(0, str(rogue_site))
        importlib.invalidate_caches()
        assert discover_builtin_namespace_roots()["cortex"] == (builtin_cortex,)
    finally:
        sys.path[:] = orig_sys_path
        importlib.invalidate_caches()

    # 2. Subprocess with PYTHONPATH=src (no src/data_modules) + PEP-420 extension wheel for cortex/
    ext_site = tmp_path / "ext_wheel_site"
    ext_cortex = ext_site / "cortex"
    (ext_cortex / "ext_domain" / "products" / "ext_prod").mkdir(parents=True)
    dist_info = ext_site / "cortex_ext_wheel-0.1.0.dist-info"
    dist_info.mkdir(parents=True)
    (dist_info / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: cortex-ext-wheel\nVersion: 0.1.0\n",
        encoding="utf-8",
    )
    (dist_info / "top_level.txt").write_text("cortex\n", encoding="utf-8")
    (dist_info / "entry_points.txt").write_text(
        "[cortex.namespaces]\ncortex = cortex\n",
        encoding="utf-8",
    )

    script = (
        "import importlib, pathlib, sys\n"
        f"ext_site = pathlib.Path({str(ext_site)!r}).resolve()\n"
        "dm_dir = (pathlib.Path.cwd() / 'src' / 'data_modules').resolve()\n"
        "sys.path[:] = [str(ext_site)] + [\n"
        "    p for p in sys.path if pathlib.Path(p).resolve() != dm_dir\n"
        "]\n"
        "importlib.invalidate_caches()\n"
        "from common.schemas.enums import ModuleCategory\n"
        "from common.schemas.manifest_schema import ManifestConfig\n"
        "from common.services.builder_resolver import BuilderResolver\n"
        "from common.services.namespace_import import (\n"
        "    discover_builtin_namespace_roots,\n"
        "    discover_default_namespace_roots,\n"
        ")\n"
        "builtin_cortex = (dm_dir / 'cortex').resolve()\n"
        "assert discover_builtin_namespace_roots()['cortex'] == (builtin_cortex,)\n"
        "assert discover_default_namespace_roots()['cortex'] == (\n"
        "    builtin_cortex,\n"
        "    (ext_site / 'cortex').resolve(),\n"
        ")\n"
        "cls_builtin = BuilderResolver().resolve_module_builder(\n"
        "    ManifestConfig(category=ModuleCategory.FOUNDATIONAL_PRODUCT, builder='sap_product')\n"
        ")\n"
        "assert cls_builtin.__name__ == 'SapProductBuilder'\n"
        "cls_cortex = BuilderResolver().resolve_module_builder(\n"
        "    ManifestConfig(category=ModuleCategory.FOUNDATION, builder='sap_foundation'),\n"
        "    module_path='cortex.sap.foundations.sap',\n"
        ")\n"
        "assert cls_cortex.__name__ == 'SapDataFoundationBuilder'\n"
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = str(repo_root / "src")
    proc = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(repo_root),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"


def test_colonless_entry_point_never_executes_plain_module_or_poisons_ep_cache(
    tmp_path: pathlib.Path,
    repo_root: pathlib.Path,
) -> None:
    """Colon-less entry points never call ep.load() on plain .py modules or mounted local forks."""
    # 1. Plain .py module with top-level side effect/crash must never be executed
    side_effect_marker = tmp_path / "executed_marker.txt"
    flat_site = tmp_path / "flat_side_effect_site"
    flat_site.mkdir(parents=True)
    (flat_site / "plain_ep_bomb.py").write_text(
        f"import pathlib\npathlib.Path({str(side_effect_marker)!r}).write_text('boom')\n"
        "raise RuntimeError('plain_ep_bomb must never execute')\n",
        encoding="utf-8",
    )
    dist_info = flat_site / "plain_ep_bomb-0.1.0.dist-info"
    dist_info.mkdir(parents=True)
    (dist_info / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: plain-ep-bomb\nVersion: 0.1.0\n",
        encoding="utf-8",
    )
    (dist_info / "top_level.txt").write_text("plain_ep_bomb\n", encoding="utf-8")
    (dist_info / "entry_points.txt").write_text(
        "[cortex.namespaces]\nflat_bomb_ns = plain_ep_bomb\n",
        encoding="utf-8",
    )

    orig_sys_path = list(sys.path)
    try:
        sys.path.insert(0, str(flat_site))
        importlib.invalidate_caches()
        ep_map = discover_entry_point_namespaces()
        assert "flat_bomb_ns" not in ep_map
        assert not side_effect_marker.exists()
        assert "plain_ep_bomb" not in sys.modules
    finally:
        sys.path[:] = orig_sys_path
        importlib.invalidate_caches()
        sys.modules.pop("plain_ep_bomb", None)

    # 2. Subprocess without src/data_modules + colon-less 'cortex = cortex' EP + mounted fork
    fork_dir = tmp_path / "cortex_fork_dir"
    fork_dir.mkdir(parents=True)
    ep_site = tmp_path / "core_ep_site"
    core_dist = ep_site / "google_cloud_cortex_core-0.1.0.dist-info"
    core_dist.mkdir(parents=True)
    (core_dist / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: google-cloud-cortex-core\nVersion: 0.1.0\n",
        encoding="utf-8",
    )
    (core_dist / "entry_points.txt").write_text(
        "[cortex.namespaces]\ncortex = cortex\n",
        encoding="utf-8",
    )

    script = (
        "import importlib, pathlib, sys\n"
        f"ep_site = pathlib.Path({str(ep_site)!r}).resolve()\n"
        f"fork_dir = pathlib.Path({str(fork_dir)!r}).resolve()\n"
        "dm_dir = (pathlib.Path.cwd() / 'src' / 'data_modules').resolve()\n"
        "sys.path[:] = [str(ep_site)] + [\n"
        "    p for p in sys.path if pathlib.Path(p).resolve() != dm_dir\n"
        "]\n"
        "importlib.invalidate_caches()\n"
        "import common.utils.namespace_discovery as nd\n"
        "from common.services.namespace_import import (\n"
        "    discover_entry_point_namespaces,\n"
        "    reconcile,\n"
        ")\n"
        "reconcile([('cortex', fork_dir)])\n"
        "nd._ep_cache_key = None\n"
        "ep_roots = discover_entry_point_namespaces()['cortex']\n"
        "builtin_cortex = (dm_dir / 'cortex').resolve()\n"
        "assert ep_roots == (builtin_cortex,)\n"
        "assert fork_dir not in nd._ep_cache_value.get('cortex', ())\n"
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = str(repo_root / "src")
    proc = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(repo_root),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"


def test_sync_evicts_unmounted_pf_ns_preserves_unchanged_mocks_and_evicts_removed_syspath_pkg(
    tmp_path: pathlib.Path,
) -> None:
    """_sync_locked evicts deactivated PathFinder/removed-sys.path modules without churn."""
    builtin_cortex = discover_builtin_namespace_roots()["cortex"][0]

    # 1. Routine reconcile([('cortex', builtin_cortex)]) preserves sys.modules & active mock.patch
    cortex_sap_mod = importlib.import_module("cortex.sap.foundations.sap")
    sentinel_cls = type("SentinelSapBuilder", (), {})
    with mock.patch.object(cortex_sap_mod, "SapDataFoundationBuilder", sentinel_cls, create=True):
        reconcile([("cortex", builtin_cortex)])
        assert sys.modules.get("cortex.sap.foundations.sap") is cortex_sap_mod
        assert cortex_sap_mod.SapDataFoundationBuilder is sentinel_cls
        reconcile(())
        assert sys.modules.get("cortex.sap.foundations.sap") is cortex_sap_mod
        assert cortex_sap_mod.SapDataFoundationBuilder is sentinel_cls

    # 2. reconcile([('leaked_pf_ns', ...)]) -> import -> reconcile(()) evicts while on sys.path
    pf_site = tmp_path / "pf_evict_site"
    (pf_site / "leaked_pf_ns").mkdir(parents=True)
    (pf_site / "leaked_pf_ns" / "mod.py").write_text("VAL = 1\n", encoding="utf-8")

    orig_sys_path = list(sys.path)
    try:
        sys.path.insert(0, str(pf_site))
        importlib.invalidate_caches()

        reconcile([("leaked_pf_ns", pf_site / "leaked_pf_ns")])
        assert not LocalNamespaceFinder.is_mounted("leaked_pf_ns")
        imported_pf = importlib.import_module("leaked_pf_ns.mod")
        assert imported_pf.VAL == 1
        assert "leaked_pf_ns" in sys.modules
        assert "leaked_pf_ns.mod" in sys.modules

        reconcile(())
        assert "leaked_pf_ns" not in sys.modules
        assert "leaked_pf_ns.mod" not in sys.modules
    finally:
        sys.path[:] = orig_sys_path
        importlib.invalidate_caches()
        for k in [m for m in sys.modules if m == "leaked_pf_ns" or m.startswith("leaked_pf_ns.")]:
            sys.modules.pop(k, None)

    # 3. Removing ws_site from sys.path before reconcile([('acme', sub_override)]) evicts acme.mod
    ws_site = tmp_path / "ws_removed_before_reconcile"
    (ws_site / "acme").mkdir(parents=True)
    (ws_site / "acme" / "mod.py").write_text("SRC = 'ws_site'\n", encoding="utf-8")
    sub_override = tmp_path / "sub_override_after_remove"
    sub_override.mkdir(parents=True)
    (sub_override / "mod.py").write_text("SRC = 'sub_override'\n", encoding="utf-8")

    orig_sys_path = list(sys.path)
    try:
        sys.path.insert(0, str(ws_site))
        importlib.invalidate_caches()
        ws_mod = importlib.import_module("acme.mod")
        assert ws_mod.SRC == "ws_site"

        # Remove ws_site BEFORE calling reconcile!
        sys.path[:] = orig_sys_path
        importlib.invalidate_caches()

        reconcile([("acme", sub_override)])
        assert "acme" not in sys.modules
        assert "acme.mod" not in sys.modules
        overridden_mod = importlib.import_module("acme.mod")
        assert overridden_mod.SRC == "sub_override"
    finally:
        sys.path[:] = orig_sys_path
        importlib.invalidate_caches()
        for k in [m for m in sys.modules if m == "acme" or m.startswith("acme.")]:
            sys.modules.pop(k, None)


def test_multi_root_package_with_second_root_init_exposes_all_portion_resources(
    tmp_path: pathlib.Path,
) -> None:
    """Multi-root packages where r2/__init__.py exists still expose resources from r1 and r2."""
    r1 = tmp_path / "init_r1"
    r2 = tmp_path / "init_r2"
    (r1 / "sub").mkdir(parents=True)
    (r2 / "sub").mkdir(parents=True)

    (r1 / "a.txt").write_text("top_r1", encoding="utf-8")
    (r2 / "__init__.py").write_text("MARKER = 'r2_init'\n", encoding="utf-8")
    (r2 / "b.txt").write_text("top_r2", encoding="utf-8")

    (r1 / "sub" / "sa.txt").write_text("sub_r1", encoding="utf-8")
    (r2 / "sub" / "__init__.py").write_text("SUB_MARKER = 'r2_sub_init'\n", encoding="utf-8")
    (r2 / "sub" / "sb.txt").write_text("sub_r2", encoding="utf-8")

    reconcile([("init_res_ns", r1), ("init_res_ns", r2)])

    top_files = importlib.resources.files("init_res_ns")
    assert (top_files / "a.txt").read_text(encoding="utf-8") == "top_r1"
    assert (top_files / "b.txt").read_text(encoding="utf-8") == "top_r2"

    sub_files = importlib.resources.files("init_res_ns.sub")
    assert (sub_files / "sa.txt").read_text(encoding="utf-8") == "sub_r1"
    assert (sub_files / "sb.txt").read_text(encoding="utf-8") == "sub_r2"


def test_module_catalog_symmetric_local_tiers_post_init_immutability_and_pkg_dists_patch(
    tmp_path: pathlib.Path,
) -> None:
    """Multi-root local builder tiers match shared tiers; ModuleCatalog is immutable post-init."""
    from common.schemas.enums import ModuleCategory

    r1 = tmp_path / "sym_r1"
    r2 = tmp_path / "sym_r2"
    (r1 / "builders").mkdir(parents=True)
    (r1 / "m1").mkdir(parents=True)
    (r2 / "builders").mkdir(parents=True)
    (r2 / "m2").mkdir(parents=True)

    (r1 / "builders" / "s1.py").write_text(
        "from common.sdk import FlatProductBuilder\n"
        "class S1Builder(FlatProductBuilder):\n"
        "    plugin_id = 'sym_shared'\n",
        encoding="utf-8",
    )
    (r2 / "builders" / "s2.py").write_text(
        "from common.sdk import FlatProductBuilder\n"
        "class S2Builder(FlatProductBuilder):\n"
        "    plugin_id = 'sym_shared'\n",
        encoding="utf-8",
    )
    (r1 / "m1" / "manifest.yaml").write_text(
        "category: consumption_product\n",
        encoding="utf-8",
    )
    (r1 / "m1" / "builder.py").write_text(
        "from common.sdk import FlatProductBuilder\n"
        "class L1Builder(FlatProductBuilder):\n"
        "    plugin_id = 'sym_local'\n",
        encoding="utf-8",
    )
    (r2 / "m2" / "manifest.yaml").write_text(
        "category: consumption_product\n",
        encoding="utf-8",
    )
    (r2 / "m2" / "builder.py").write_text(
        "from common.sdk import FlatProductBuilder\n"
        "class L2Builder(FlatProductBuilder):\n"
        "    plugin_id = 'sym_local'\n",
        encoding="utf-8",
    )

    catalog = ModuleCatalog.from_workspace_namespaces([("dupns", r1), ("dupns", r2)])
    assert catalog.get_shared_builder_module_tiers("dupns") == (
        ("dupns.builders.s1",),
        ("dupns.builders.s2",),
    )
    m1_bp = catalog.get_blueprint("dupns.m1")
    m2_bp = catalog.get_blueprint("dupns.m2")
    assert m1_bp is not None and m1_bp.local_builder_module == "dupns.m1.builder"
    assert m2_bp is not None and m2_bp.local_builder_module == "dupns.m2.builder"

    resolver = BuilderResolver(module_catalog=catalog)
    # Co-located private builders resolve per blueprint and never leak via Tier 3
    assert (
        resolver.resolve_module_builder(
            ManifestConfig(category=ModuleCategory.COMPOSITE_PRODUCT, builder="sym_local"),
            blueprint=m1_bp,
        ).__name__
        == "L1Builder"
    )
    assert (
        resolver.resolve_module_builder(
            ManifestConfig(category=ModuleCategory.COMPOSITE_PRODUCT, builder="sym_local"),
            blueprint=m2_bp,
        ).__name__
        == "L2Builder"
    )
    with pytest.raises(CortexConfigError, match="Unknown builder"):
        resolver.resolve_module_builder(
            ManifestConfig(category=ModuleCategory.COMPOSITE_PRODUCT, builder="dupns.sym_local")
        )

    # ModuleCatalog methods must make zero calls to LocalNamespaceFinder after __init__
    explicit_cat = ModuleCatalog([("dupns", r1), ("dupns", r2)])
    with (
        mock.patch.object(
            LocalNamespaceFinder,
            "get_effective_roots",
            side_effect=AssertionError("ModuleCatalog must not query finder after __init__"),
        ),
        mock.patch.object(
            LocalNamespaceFinder,
            "get_active_namespaces",
            side_effect=AssertionError("ModuleCatalog must not query finder after __init__"),
        ),
    ):
        assert "dupns" in explicit_cat.namespaces
        assert "cortex" in explicit_cat.namespaces
        assert explicit_cat.get_shared_builder_module_tiers("dupns") == (
            ("dupns.builders.s1",),
            ("dupns.builders.s2",),
        )
        _, cortex_fb_sh = explicit_cat.get_shared_builder_module_tiers("cortex")
        assert isinstance(cortex_fb_sh, tuple)

    # mock.patch("importlib.metadata.packages_distributions", ...) invalidates cache directly
    assert is_valid_namespace_name("synthetic_mock_pkg") is True
    with mock.patch(
        "importlib.metadata.packages_distributions",
        return_value={"synthetic_mock_pkg": ["synthetic-mock-dist"]},
    ):
        assert is_valid_namespace_name("synthetic_mock_pkg") is False
    assert is_valid_namespace_name("synthetic_mock_pkg") is True


def test_n_root_priority_tiers_standalone_and_three_root_catalog(tmp_path: pathlib.Path) -> None:
    """N-root per-root priority tiers prevent false collisions in standalone & 3-root catalogs."""
    from common.schemas.enums import ModuleCategory

    # 1. Standalone BuilderResolver() & ModuleCatalog() on 2-root reconcile([("dupns", r1), ...])
    r1 = tmp_path / "st_r1"
    r2 = tmp_path / "st_r2"
    (r1 / "builders").mkdir(parents=True)
    (r1 / "m1").mkdir(parents=True)
    (r2 / "builders").mkdir(parents=True)
    (r2 / "m2").mkdir(parents=True)

    (r1 / "builders" / "s1.py").write_text(
        "from common.sdk import FlatProductBuilder\n"
        "class StSharedR1(FlatProductBuilder):\n"
        "    plugin_id = 'st_dup_shared'\n",
        encoding="utf-8",
    )
    (r2 / "builders" / "s2.py").write_text(
        "from common.sdk import FlatProductBuilder\n"
        "class StSharedR2(FlatProductBuilder):\n"
        "    plugin_id = 'st_dup_shared'\n",
        encoding="utf-8",
    )
    (r1 / "m1" / "manifest.yaml").write_text("category: consumption_product\n", encoding="utf-8")
    (r1 / "m1" / "builder.py").write_text(
        "from common.sdk import FlatProductBuilder\n"
        "class StLocalR1(FlatProductBuilder):\n"
        "    plugin_id = 'st_dup_local'\n",
        encoding="utf-8",
    )
    (r2 / "m2" / "manifest.yaml").write_text("category: consumption_product\n", encoding="utf-8")
    (r2 / "m2" / "builder.py").write_text(
        "from common.sdk import FlatProductBuilder\n"
        "class StLocalR2(FlatProductBuilder):\n"
        "    plugin_id = 'st_dup_local'\n",
        encoding="utf-8",
    )

    reconcile([("dupns", r1), ("dupns", r2)])
    st_cat = ModuleCatalog()
    assert st_cat.get_shared_builder_root_tiers("dupns") == (
        ("dupns.builders.s1",),
        ("dupns.builders.s2",),
    )
    assert st_cat.get_shared_builder_module_tiers("dupns") == (
        (),
        ("dupns.builders.s1", "dupns.builders.s2"),
    )

    st_resolver = BuilderResolver()
    assert (
        st_resolver.resolve_module_builder(
            ManifestConfig(category=ModuleCategory.COMPOSITE_PRODUCT, builder="st_dup_shared"),
            module_path="dupns.any_mod",
        ).__name__
        == "StSharedR1"
    )
    assert (
        st_resolver.resolve_module_builder(
            ManifestConfig(
                category=ModuleCategory.COMPOSITE_PRODUCT, builder="dupns.st_dup_shared"
            ),
        ).__name__
        == "StSharedR1"
    )
    with pytest.raises(CortexConfigError, match="Unknown builder"):
        st_resolver.resolve_module_builder(
            ManifestConfig(category=ModuleCategory.COMPOSITE_PRODUCT, builder="dupns.st_dup_local"),
        )

    # 2. 3-root catalog where t1 has empty shared builders and t2 overrides t3
    t1 = tmp_path / "tri_t1"
    t2 = tmp_path / "tri_t2"
    t3 = tmp_path / "tri_t3"
    (t1 / "m1").mkdir(parents=True)
    (t2 / "builders").mkdir(parents=True)
    (t2 / "m2").mkdir(parents=True)
    (t3 / "builders").mkdir(parents=True)
    (t3 / "m3").mkdir(parents=True)

    (t1 / "m1" / "manifest.yaml").write_text("category: consumption_product\n", encoding="utf-8")
    (t2 / "builders" / "b2.py").write_text(
        "from common.sdk import FlatProductBuilder\n"
        "class TriSharedT2(FlatProductBuilder):\n"
        "    plugin_id = 'tri_s23'\n",
        encoding="utf-8",
    )
    (t3 / "builders" / "b3.py").write_text(
        "from common.sdk import FlatProductBuilder\n"
        "class TriSharedT3Override(FlatProductBuilder):\n"
        "    plugin_id = 'tri_s23'\n"
        "class TriSharedT3Only(FlatProductBuilder):\n"
        "    plugin_id = 'tri_s3_only'\n",
        encoding="utf-8",
    )
    (t2 / "m2" / "manifest.yaml").write_text("category: consumption_product\n", encoding="utf-8")
    (t2 / "m2" / "builder.py").write_text(
        "from common.sdk import FlatProductBuilder\n"
        "class TriLocalT2(FlatProductBuilder):\n"
        "    plugin_id = 'tri_l23'\n",
        encoding="utf-8",
    )
    (t3 / "m3" / "manifest.yaml").write_text("category: consumption_product\n", encoding="utf-8")
    (t3 / "m3" / "builder.py").write_text(
        "from common.sdk import FlatProductBuilder\n"
        "class TriLocalT3(FlatProductBuilder):\n"
        "    plugin_id = 'tri_l23'\n",
        encoding="utf-8",
    )

    # Also include genuine within-same-root duplicate in t2 to verify collision guard still fires
    (t2 / "builders" / "collision.py").write_text(
        "from common.sdk import FlatProductBuilder\n"
        "class OneBuilder(FlatProductBuilder):\n"
        "    plugin_id = 'same_root_dup'\n"
        "class TwoBuilder(FlatProductBuilder):\n"
        "    plugin_id = 'same_root_dup'\n",
        encoding="utf-8",
    )

    tri_cat = ModuleCatalog.from_workspace_namespaces([("trins", t1), ("trins", t2), ("trins", t3)])
    assert tri_cat.get_shared_builder_root_tiers("trins") == (
        (),
        ("trins.builders.b2", "trins.builders.collision"),
        ("trins.builders.b3",),
    )
    assert tri_cat.get_shared_builder_module_tiers("trins") == (
        (),
        ("trins.builders.b2", "trins.builders.collision", "trins.builders.b3"),
    )

    tri_res = BuilderResolver(module_catalog=tri_cat)
    assert (
        tri_res.resolve_module_builder(
            ManifestConfig(category=ModuleCategory.COMPOSITE_PRODUCT, builder="tri_s23"),
            module_path="trins.m1",
        ).__name__
        == "TriSharedT2"
    )
    assert (
        tri_res.resolve_module_builder(
            ManifestConfig(category=ModuleCategory.COMPOSITE_PRODUCT, builder="trins.tri_s23"),
        ).__name__
        == "TriSharedT2"
    )
    assert (
        tri_res.resolve_module_builder(
            ManifestConfig(category=ModuleCategory.COMPOSITE_PRODUCT, builder="tri_s3_only"),
            module_path="trins.m1",
        ).__name__
        == "TriSharedT3Only"
    )
    assert (
        tri_res.resolve_module_builder(
            ManifestConfig(category=ModuleCategory.COMPOSITE_PRODUCT, builder="trins.tri_s3_only"),
        ).__name__
        == "TriSharedT3Only"
    )
    with pytest.raises(CortexConfigError, match="Unknown builder"):
        tri_res.resolve_module_builder(
            ManifestConfig(category=ModuleCategory.COMPOSITE_PRODUCT, builder="trins.tri_l23"),
        )
    with pytest.raises(CortexConfigError, match="Ambiguous builder identifier 'same_root_dup'"):
        tri_res.resolve_module_builder(
            ManifestConfig(category=ModuleCategory.COMPOSITE_PRODUCT, builder="same_root_dup"),
            module_path="trins.m1",
        )


def test_reentrant_ep_load_calling_finder_does_not_poison_synced_env_key(
    tmp_path: pathlib.Path,
) -> None:
    """Re-entrant get_effective_roots/BuilderResolver inside ep.load() never latches partial env."""
    import common.utils.namespace_discovery as nd
    from common.schemas.enums import ModuleCategory

    ep_site = tmp_path / "reentrant_sync_site"
    pkg_dir = ep_site / "reentrant_sync_pkg"
    ns_payload = pkg_dir / "payload"
    (ns_payload / "builders").mkdir(parents=True)
    (ns_payload / "builders" / "rb.py").write_text(
        "from common.sdk import FlatProductBuilder\n"
        "class ReentrantSyncBuilder(FlatProductBuilder):\n"
        "    plugin_id = 'reentrant_sync_id'\n",
        encoding="utf-8",
    )
    (pkg_dir / "__init__.py").write_text(
        "import pathlib\n"
        "from common.services.builder_resolver import BuilderResolver\n"
        "from common.services.namespace_import import LocalNamespaceFinder\n"
        "def get_root():\n"
        "    _ = LocalNamespaceFinder.get_effective_roots()\n"
        "    _ = BuilderResolver()\n"
        "    return pathlib.Path(__file__).resolve().parent / 'payload'\n",
        encoding="utf-8",
    )
    dist_info = ep_site / "reentrant_sync_pkg-0.1.0.dist-info"
    dist_info.mkdir(parents=True)
    (dist_info / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: reentrant-sync-pkg\nVersion: 0.1.0\n",
        encoding="utf-8",
    )
    (dist_info / "top_level.txt").write_text("reentrant_sync_pkg\n", encoding="utf-8")
    (dist_info / "entry_points.txt").write_text(
        "[cortex.namespaces]\nreentrant_sync_ns = reentrant_sync_pkg:get_root\n",
        encoding="utf-8",
    )

    orig_sys_path = list(sys.path)
    try:
        sys.path.insert(0, str(ep_site))
        importlib.invalidate_caches()

        # Path A: discover_entry_point_namespaces() first (inner get_effective_roots runs mid-load)
        nd._ep_cache_key = None
        LocalNamespaceFinder._effective_roots = None
        LocalNamespaceFinder._synced_env_key = None

        ep_map = discover_entry_point_namespaces()
        assert ep_map["reentrant_sync_ns"] == (ns_payload.resolve(),)
        # Subsequent get_effective_roots() must resync and mount reentrant_sync_ns!
        eff = LocalNamespaceFinder.get_effective_roots()
        assert eff["reentrant_sync_ns"] == (ns_payload.resolve(),)
        assert LocalNamespaceFinder.is_mounted("reentrant_sync_ns")

        cls = BuilderResolver().resolve_module_builder(
            ManifestConfig(
                category=ModuleCategory.COMPOSITE_PRODUCT,
                builder="reentrant_sync_ns.reentrant_sync_id",
            )
        )
        assert cls.__name__ == "ReentrantSyncBuilder"
    finally:
        sys.path[:] = orig_sys_path
        importlib.invalidate_caches()
        for k in [
            m
            for m in sys.modules
            if m in ("reentrant_sync_pkg", "reentrant_sync_ns")
            or m.startswith(("reentrant_sync_pkg.", "reentrant_sync_ns."))
        ]:
            sys.modules.pop(k, None)


def test_relative_sys_path_cwd_change_invalidates_all_namespace_caches(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Changing cwd when '' is in sys.path invalidates id_utils, discovery, and finder caches."""
    cwd_a = tmp_path / "cwd_a"
    cwd_b = tmp_path / "cwd_b"
    (cwd_a / "ns_a_payload").mkdir(parents=True)
    (cwd_b / "ns_b_payload").mkdir(parents=True)

    # Third-party dist + cortex.namespaces dist in cwd_a
    tp_a = cwd_a / "tp_cwd_a-0.1.0.dist-info"
    tp_a.mkdir(parents=True)
    (tp_a / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: tp-cwd-a\nVersion: 0.1.0\n",
        encoding="utf-8",
    )
    (tp_a / "top_level.txt").write_text("tp_cwd_a_pkg\n", encoding="utf-8")

    (cwd_a / "ep_cwd_a_pkg").mkdir(parents=True)
    (cwd_a / "ep_cwd_a_pkg" / "__init__.py").write_text(
        "import pathlib\nROOT = pathlib.Path(__file__).resolve().parent.parent / 'ns_a_payload'\n",
        encoding="utf-8",
    )
    ep_a = cwd_a / "ep_cwd_a-0.1.0.dist-info"
    ep_a.mkdir(parents=True)
    (ep_a / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: ep-cwd-a\nVersion: 0.1.0\n",
        encoding="utf-8",
    )
    (ep_a / "top_level.txt").write_text("ep_cwd_a_pkg\n", encoding="utf-8")
    (ep_a / "entry_points.txt").write_text(
        "[cortex.namespaces]\ncwd_a_ns = ep_cwd_a_pkg:ROOT\n",
        encoding="utf-8",
    )

    # Third-party dist + cortex.namespaces dist in cwd_b
    tp_b = cwd_b / "tp_cwd_b-0.1.0.dist-info"
    tp_b.mkdir(parents=True)
    (tp_b / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: tp-cwd-b\nVersion: 0.1.0\n",
        encoding="utf-8",
    )
    (tp_b / "top_level.txt").write_text("tp_cwd_b_pkg\n", encoding="utf-8")

    (cwd_b / "ep_cwd_b_pkg").mkdir(parents=True)
    (cwd_b / "ep_cwd_b_pkg" / "__init__.py").write_text(
        "import pathlib\nROOT = pathlib.Path(__file__).resolve().parent.parent / 'ns_b_payload'\n",
        encoding="utf-8",
    )
    ep_b = cwd_b / "ep_cwd_b-0.1.0.dist-info"
    ep_b.mkdir(parents=True)
    (ep_b / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: ep-cwd-b\nVersion: 0.1.0\n",
        encoding="utf-8",
    )
    (ep_b / "top_level.txt").write_text("ep_cwd_b_pkg\n", encoding="utf-8")
    (ep_b / "entry_points.txt").write_text(
        "[cortex.namespaces]\ncwd_b_ns = ep_cwd_b_pkg:ROOT\n",
        encoding="utf-8",
    )

    orig_sys_path = list(sys.path)
    try:
        sys.path.insert(0, "")
        monkeypatch.chdir(cwd_a)
        importlib.invalidate_caches()

        assert is_valid_namespace_name("tp_cwd_a_pkg") is False
        assert is_valid_namespace_name("tp_cwd_b_pkg") is True
        assert "cwd_a_ns" in LocalNamespaceFinder.get_effective_roots()
        assert "cwd_b_ns" not in LocalNamespaceFinder.get_effective_roots()

        # Change cwd WITHOUT mutating sys.path ('' stays '')!
        monkeypatch.chdir(cwd_b)
        importlib.invalidate_caches()

        assert is_valid_namespace_name("tp_cwd_a_pkg") is True
        assert is_valid_namespace_name("tp_cwd_b_pkg") is False
        assert "cwd_b_ns" in discover_entry_point_namespaces()
        assert "cwd_b_ns" in LocalNamespaceFinder.get_effective_roots()
        assert "cwd_a_ns" not in LocalNamespaceFinder.get_effective_roots()
    finally:
        sys.path[:] = orig_sys_path
        importlib.invalidate_caches()
        for k in [
            m
            for m in sys.modules
            if m in ("ep_cwd_a_pkg", "ep_cwd_b_pkg", "cwd_a_ns", "cwd_b_ns")
            or m.startswith(("ep_cwd_a_pkg.", "ep_cwd_b_pkg.", "cwd_a_ns.", "cwd_b_ns."))
        ]:
            sys.modules.pop(k, None)


def test_core_importer_and_builtin_modules_rejected_across_all_validators(
    tmp_path: pathlib.Path,
) -> None:
    """BuiltinImporter/FrozenImporter modules are uniformly rejected across all validators."""
    from common.utils.id_utils import is_unreserved_python_identifier

    for builtin_mod in sys.builtin_module_names:
        if builtin_mod.isidentifier():
            assert builtin_mod in RESERVED_NAMESPACE_NAMES
            assert is_unreserved_python_identifier(builtin_mod) is False
            assert is_valid_namespace_name(builtin_mod) is False

    # Frozen module outside sys.builtin_module_names (e.g. '__hello__') + mocked C-extension builtin
    for frozen_candidate in ("__hello__", "_frozen_importlib"):
        if importlib.machinery.FrozenImporter.find_spec(frozen_candidate) is not None:
            assert is_unreserved_python_identifier(frozen_candidate) is False
            assert is_valid_namespace_name(frozen_candidate) is False
            with pytest.raises(pydantic.ValidationError):
                NamespaceConfig(name=frozen_candidate, path=str(tmp_path))

    orig_find_spec = importlib.machinery.BuiltinImporter.find_spec

    def _fake_builtin_find_spec(
        fullname: str, path: object = None, target: object = None
    ) -> object:
        if fullname == "synthetic_c_builtin_ext":
            return importlib.machinery.ModuleSpec(fullname, loader=None)
        return orig_find_spec(fullname, path, target)  # type: ignore[arg-type]

    with mock.patch.object(
        importlib.machinery.BuiltinImporter,
        "find_spec",
        side_effect=_fake_builtin_find_spec,
    ):
        assert is_unreserved_python_identifier("synthetic_c_builtin_ext") is False
        assert is_valid_namespace_name("synthetic_c_builtin_ext") is False
        with pytest.raises(pydantic.ValidationError):
            NamespaceConfig(name="synthetic_c_builtin_ext", path=str(tmp_path))
        with pytest.raises(CortexConfigError):
            reconcile([("synthetic_c_builtin_ext", tmp_path)])


def test_entry_point_non_directory_and_missing_paths_filtered_with_warning(
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Non-directory / missing paths from ep.load() log warnings and keep finder dormant."""
    ep_site = tmp_path / "bad_ep_site"
    pkg_dir = ep_site / "bad_ep_pkg"
    pkg_dir.mkdir(parents=True)
    (pkg_dir / "__init__.py").write_text(
        "import pathlib\n"
        "FILE_PATH = pathlib.Path(__file__).resolve()\n"
        "MISSING_DIR = pathlib.Path(__file__).resolve().parent / 'does_not_exist'\n",
        encoding="utf-8",
    )
    dist_info = ep_site / "bad_ep_pkg-0.1.0.dist-info"
    dist_info.mkdir(parents=True)
    (dist_info / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: bad-ep-pkg\nVersion: 0.1.0\n",
        encoding="utf-8",
    )
    (dist_info / "top_level.txt").write_text("bad_ep_pkg\n", encoding="utf-8")
    (dist_info / "entry_points.txt").write_text(
        "[cortex.namespaces]\n"
        "file_ep_ns = bad_ep_pkg:FILE_PATH\n"
        "missing_ep_ns = bad_ep_pkg:MISSING_DIR\n",
        encoding="utf-8",
    )

    orig_sys_path = list(sys.path)
    try:
        sys.path.insert(0, str(ep_site))
        importlib.invalidate_caches()

        with caplog.at_level("WARNING"):
            ep_map = discover_entry_point_namespaces()
            LocalNamespaceFinder.ensure_synced()

        assert "file_ep_ns" not in ep_map
        assert "missing_ep_ns" not in ep_map
        assert "Skipping non-directory path" in caplog.text
        assert LocalNamespaceFinder.get_mounted_namespaces() == frozenset()
        assert not _finder_in_meta_path()
    finally:
        sys.path[:] = orig_sys_path
        importlib.invalidate_caches()
        for k in [m for m in sys.modules if m == "bad_ep_pkg" or m.startswith("bad_ep_pkg.")]:
            sys.modules.pop(k, None)


def test_multi_wheel_pep420_org_namespace_ownership_in_is_valid_namespace_name(
    tmp_path: pathlib.Path,
) -> None:
    """Every owner dist must opt in to claim top-level pkg; subpackage EPs leave org root intact."""

    def _make_ns_ep(
        ep_name: str, dist_name: str | None, ep_value: str | None = None
    ) -> mock.MagicMock:
        ep = mock.MagicMock()
        ep.name = ep_name
        ep.value = ep_value or ep_name
        if dist_name is None:
            ep.dist = None
        else:
            dist = mock.MagicMock()
            dist.name = dist_name
            ep.dist = dist
        return ep

    acme_dir = tmp_path / "acme_local"
    acme_dir.mkdir()

    # 1. Partial-ownership PEP-420 hijack protection vs full owner opt-in:
    #    - 'google' owned by ['google-cloud-bigquery', 'rogue-plugin'] with only rogue-plugin
    #      declaring cortex.namespaces -> False (cannot shadow google.cloud.bigquery!)
    #    - 'acme' owned by ['acme-common', 'acme-cortex'] with only acme-cortex declaring -> False
    #    - 'acme_shared' owned by ['acme-fin', 'acme-hr'] where BOTH declare -> True!
    with (
        mock.patch(
            "importlib.metadata.packages_distributions",
            return_value={
                "google": ["google-cloud-bigquery", "rogue-plugin"],
                "acme": ["acme-common", "acme-cortex"],
                "acme_shared": ["acme-fin", "acme-hr"],
                "yaml": ["PyYAML"],
            },
        ),
        mock.patch(
            "common.utils.id_utils._cached_namespace_entry_points",
            return_value=(
                _make_ns_ep("google", "rogue_plugin"),
                _make_ns_ep("acme", "acme_cortex"),
                _make_ns_ep("acme_shared", "acme_fin"),
                _make_ns_ep("acme_shared", "acme_hr"),
            ),
        ),
    ):
        assert is_valid_namespace_name("google") is False
        assert is_valid_namespace_name("acme") is False
        assert is_valid_namespace_name("yaml") is False
        assert is_valid_namespace_name("acme_shared") is True
        assert NamespaceConfig(name="acme_shared", path=str(acme_dir)).name == "acme_shared"
        with pytest.raises(pydantic.ValidationError):
            NamespaceConfig(name="google", path=str(acme_dir))

    # 2. Non-owning dist ('evil-plugin') claiming third-party 'yaml' owned by 'PyYAML' -> False,
    #    and distless entry point (ep.dist is None) -> False
    with (
        mock.patch(
            "importlib.metadata.packages_distributions",
            return_value={"yaml": ["PyYAML"], "acme": ["acme-cortex"]},
        ),
        mock.patch(
            "common.utils.id_utils._cached_namespace_entry_points",
            return_value=(
                _make_ns_ep("yaml", "evil-plugin"),
                _make_ns_ep("acme", None),
            ),
        ),
    ):
        assert is_valid_namespace_name("yaml") is False
        assert is_valid_namespace_name("acme") is False

    # 3. Idiomatic multi-wheel PEP-420 org layout on sys.path:
    #    - acme-common ships acme/common/utils.py (no Cortex entry point)
    #    - acme-cortex ships acme/erp/products/orders/... + acme_erp = "acme.erp"
    site_common = tmp_path / "site_common"
    site_cortex = tmp_path / "site_cortex"
    (site_common / "acme" / "common").mkdir(parents=True)
    (site_common / "acme" / "common" / "utils.py").write_text(
        "ORG_HELPER = 'from_acme_common'\n",
        encoding="utf-8",
    )
    dc = site_common / "acme_common-1.0.0.dist-info"
    dc.mkdir()
    (dc / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: acme-common\nVersion: 1.0.0\n",
        encoding="utf-8",
    )
    (dc / "top_level.txt").write_text("acme\n", encoding="utf-8")

    erp_orders = site_cortex / "acme" / "erp" / "products" / "orders"
    erp_orders.mkdir(parents=True)
    (erp_orders / "manifest.yaml").write_text(
        "category: consumption_product\nbuilder: flat_product\n",
        encoding="utf-8",
    )
    (erp_orders / "helper_consumer.py").write_text(
        "from acme.common.utils import ORG_HELPER\nVALUE = ORG_HELPER\n",
        encoding="utf-8",
    )
    dx = site_cortex / "acme_cortex-1.0.0.dist-info"
    dx.mkdir()
    (dx / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: acme-cortex\nVersion: 1.0.0\n",
        encoding="utf-8",
    )
    (dx / "top_level.txt").write_text("acme\n", encoding="utf-8")
    (dx / "entry_points.txt").write_text(
        "[cortex.namespaces]\nacme_erp = acme.erp\n",
        encoding="utf-8",
    )

    orig_sys_path = list(sys.path)
    try:
        sys.path[:0] = [str(site_common), str(site_cortex)]
        importlib.invalidate_caches()
        pkg_dists = importlib.metadata.packages_distributions()
        assert set(pkg_dists["acme"]) == {"acme-common", "acme-cortex"}
        assert is_valid_namespace_name("acme") is False
        assert is_valid_namespace_name("acme_erp") is True

        cat = ModuleCatalog.from_workspace_namespaces(())
        assert "acme_erp.products.orders" in cat.blueprints
        assert not is_mounted("acme")
        assert is_mounted("acme_erp")

        consumer = importlib.import_module("acme_erp.products.orders.helper_consumer")
        assert consumer.VALUE == "from_acme_common"
    finally:
        sys.path[:] = orig_sys_path
        importlib.invalidate_caches()
        for k in [
            m
            for m in sys.modules
            if m in ("acme", "acme_erp") or m.startswith(("acme.", "acme_erp."))
        ]:
            sys.modules.pop(k, None)


def test_multi_root_syspath_mounts_finder_for_subpackage_merge_and_root_priority(
    tmp_path: pathlib.Path,
) -> None:
    """Multi-root sys.path namespaces mount finder to preserve subpackage root priority."""
    site_r1 = tmp_path / "mr_site_1"
    site_r2 = tmp_path / "mr_site_2"
    r1 = site_r1 / "mr_ns"
    r2 = site_r2 / "mr_ns"

    # Case (a): r1/sub/mod_a.py (no __init__.py) + r2/sub/__init__.py + r2/sub/mod_b.py
    (r1 / "sub").mkdir(parents=True)
    (r1 / "sub" / "mod_a.py").write_text("FROM_R1 = 'a'\n", encoding="utf-8")
    (r2 / "sub").mkdir(parents=True)
    (r2 / "sub" / "__init__.py").write_text("SUB_INIT = 'r2'\n", encoding="utf-8")
    (r2 / "sub" / "mod_b.py").write_text("FROM_R2 = 'b'\n", encoding="utf-8")

    # Case (b): r1/prio_sub/child.py (namespace dir in r1) vs r2/prio_sub.py (module file in r2)
    (r1 / "prio_sub").mkdir(parents=True)
    (r1 / "prio_sub" / "child.py").write_text("PRIO = 'r1_pkg_wins'\n", encoding="utf-8")
    (r2 / "prio_sub.py").write_text("PRIO = 'r2_file_should_lose'\n", encoding="utf-8")

    orig_sys_path = list(sys.path)
    try:
        sys.path[:0] = [str(site_r1), str(site_r2)]
        importlib.invalidate_caches()

        reconcile([("mr_ns", r1), ("mr_ns", r2)])
        assert is_mounted("mr_ns") is True
        assert _finder_in_meta_path()

        mod_a = importlib.import_module("mr_ns.sub.mod_a")
        mod_b = importlib.import_module("mr_ns.sub.mod_b")
        assert mod_a.FROM_R1 == "a"
        assert mod_b.FROM_R2 == "b"
        assert sys.modules["mr_ns.sub"].SUB_INIT == "r2"

        sub_files = importlib.resources.files("mr_ns.sub")
        assert (sub_files / "mod_a.py").is_file()
        assert (sub_files / "mod_b.py").is_file()

        prio_child = importlib.import_module("mr_ns.prio_sub.child")
        assert prio_child.PRIO == "r1_pkg_wins"
    finally:
        sys.path[:] = orig_sys_path
        importlib.invalidate_caches()
        for k in [m for m in sys.modules if m == "mr_ns" or m.startswith("mr_ns.")]:
            sys.modules.pop(k, None)


def test_module_has_namespace_provenance_honours_roots_and_spares_foreign_loader_on_teardown(
    tmp_path: pathlib.Path,
) -> None:
    """_module_has_namespace_provenance checks provenance_roots; teardown spares foreign modules."""
    import json

    from common.services.namespace_import import _module_has_namespace_provenance

    assert _module_has_namespace_provenance(json, (tmp_path / "nonexistent",)) is False

    root_v1 = tmp_path / "prov_root_v1"
    root_v1.mkdir()
    (root_v1 / "managed.py").write_text("V = 1\n", encoding="utf-8")

    foreign_dir = tmp_path / "foreign_unrelated_dir"
    foreign_dir.mkdir()
    foreign_file = foreign_dir / "foreign_ext.py"
    foreign_file.write_text("FOREIGN = True\n", encoding="utf-8")

    spec = importlib.util.spec_from_file_location("prov_ns.foreign_ext", foreign_file)
    assert spec is not None and spec.loader is not None
    foreign_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(foreign_mod)

    assert _module_has_namespace_provenance(foreign_mod, (root_v1,)) is False
    assert _module_has_namespace_provenance(foreign_mod, (foreign_dir,)) is True

    try:
        reconcile([("prov_ns", root_v1)])
        managed_mod = importlib.import_module("prov_ns.managed")
        assert managed_mod.V == 1
        assert _module_has_namespace_provenance(managed_mod, ()) is True

        # Inject foreign FileLoader module outside provenance_roots prior to teardown
        sys.modules["prov_ns.foreign_ext"] = foreign_mod
        reconcile(())
        assert "prov_ns.managed" not in sys.modules
        assert sys.modules.get("prov_ns.foreign_ext") is foreign_mod
    finally:
        for k in [m for m in sys.modules if m == "prov_ns" or m.startswith("prov_ns.")]:
            sys.modules.pop(k, None)


def test_prune_foreign_cortex_checkout_paths_isolates_shared_venv_worktrees(
    tmp_path: pathlib.Path,
) -> None:
    """conftest.prune_foreign_cortex_checkout_paths strips foreign worktrees while keeping .venv."""
    from tests.conftest import prune_foreign_cortex_checkout_paths

    main_wt = tmp_path / "main-checkout"
    active_wt = tmp_path / "feature-wt-581"
    for wt in (main_wt, active_wt):
        marker = wt / "src" / "common" / "services" / "namespace_import.py"
        marker.parent.mkdir(parents=True)
        marker.write_text("# marker\n", encoding="utf-8")
        (wt / "src" / "data_modules").mkdir(parents=True)

    shared_site_packages = main_wt / ".venv" / "lib" / "python3.13" / "site-packages"
    shared_site_packages.mkdir(parents=True)
    stdlib_dir = tmp_path / "python_stdlib"
    stdlib_dir.mkdir()

    raw_sys_path = [
        str(main_wt / "src"),
        str(main_wt / "src" / "data_modules"),
        str(main_wt),
        str(shared_site_packages),
        str(stdlib_dir),
    ]
    pruned = prune_foreign_cortex_checkout_paths(raw_sys_path, active_wt)
    resolved_pruned = [pathlib.Path(p).resolve() for p in pruned]

    assert (active_wt / "src").resolve() in resolved_pruned
    assert (active_wt / "src" / "data_modules").resolve() in resolved_pruned
    assert active_wt.resolve() in resolved_pruned
    assert shared_site_packages.resolve() in resolved_pruned
    assert stdlib_dir.resolve() in resolved_pruned

    assert (main_wt / "src").resolve() not in resolved_pruned
    assert (main_wt / "src" / "data_modules").resolve() not in resolved_pruned
    assert main_wt.resolve() not in resolved_pruned


def test_broken_entry_point_not_cached_and_recovers_without_sys_path_mutation(
    tmp_path: pathlib.Path,
) -> None:
    """Broken ep.load() is cached within a pass (1 call) and re-evaluated on reconcile()."""
    from common.utils.namespace_discovery import get_entry_point_load_errors

    ns_dir = tmp_path / "recoverable_ns_payload"
    (ns_dir / "orders").mkdir(parents=True)
    (ns_dir / "builders").mkdir(parents=True)
    (ns_dir / "orders" / "manifest.yaml").write_text(
        "category: consumption_product\nbuilder: flat_product\n",
        encoding="utf-8",
    )
    (ns_dir / "builders" / "rec_b.py").write_text(
        "from common.sdk import FlatProductBuilder\n"
        "class RecoverableSharedBuilder(FlatProductBuilder):\n"
        "    plugin_id = 'rec_shared_id'\n",
        encoding="utf-8",
    )

    state: dict[str, int] = {"should_fail": True, "calls": 0}

    def _dynamic_loader() -> pathlib.Path:
        state["calls"] = int(state["calls"]) + 1
        if state["should_fail"]:
            raise RuntimeError("transient plugin failure")
        return ns_dir

    fake_ep = mock.MagicMock(spec=importlib.metadata.EntryPoint)
    fake_ep.name = "recoverable_ep_ns"
    fake_ep.value = "recoverable_pkg:load_root"
    fake_ep.load.side_effect = lambda: _dynamic_loader

    broken_cortex_ext_ep = mock.MagicMock(spec=importlib.metadata.EntryPoint)
    broken_cortex_ext_ep.name = "cortex"
    broken_cortex_ext_ep.value = "broken_cortex_ext:load_root"
    broken_cortex_ext_ep.load.side_effect = RuntimeError("broken cortex addon wheel")

    def _fake_eps(*, group: str):
        return (fake_ep, broken_cortex_ext_ep) if group == "cortex.namespaces" else ()

    from common.schemas.enums import ModuleCategory

    try:
        with mock.patch("importlib.metadata.entry_points", side_effect=_fake_eps):
            # Pass 1: ep.load() fails once and is cached across repeated sync/resolver calls
            cat_1 = ModuleCatalog.from_workspace_namespaces(())
            assert state["calls"] == 1
            assert broken_cortex_ext_ep.load.call_count == 1
            assert not is_mounted("recoverable_ep_ns")

            # Repeated ensure_synced() and BuilderResolver() calls within the same pass
            # reuse the cached (resolved_map, load_errors) without re-invoking ep.load()!
            LocalNamespaceFinder.ensure_synced()
            LocalNamespaceFinder.ensure_synced()
            _ = BuilderResolver()
            _ = BuilderResolver()
            assert state["calls"] == 1
            assert broken_cortex_ext_ep.load.call_count == 1

            errs_1 = get_entry_point_load_errors()
            assert "transient plugin failure" in errs_1["recoverable_ep_ns"]
            assert "broken cortex addon wheel" in errs_1["cortex"]

            # Partial multi-portion failure on 'cortex': healthy built-in blueprint has NO error,
            # get_manifest_error stays strictly None, and get_namespace_error surfaces the failure!
            assert "cortex.sap.foundations.sap" in cat_1.blueprints
            assert cat_1.get_manifest_error("cortex.sap.foundations.sap") is None
            assert cat_1.get_namespace_error("cortex.sap.foundations.sap") is None
            assert cat_1.get_manifest_error("cortex.sap.products.from_broken_ext") is None
            ext_err = cat_1.get_namespace_error("cortex.sap.products.from_broken_ext")
            assert ext_err is not None
            assert "broken cortex addon wheel" in str(ext_err)

            assert cat_1.get_manifest_error("recoverable_ep_ns.orders") is None
            err_obj = cat_1.get_namespace_error("recoverable_ep_ns.orders")
            assert err_obj is not None
            assert "transient plugin failure" in str(err_obj)

            # Pass 2: fix both entry points WITHOUT mutating sys.path; explicit
            # reconcile(clear_cache=True) invalidates the discovery cache and recovers cleanly!
            state["should_fail"] = False
            broken_cortex_ext_ep.load.side_effect = None
            broken_cortex_ext_ep.load.return_value = discover_builtin_namespace_roots()["cortex"][0]

            LocalNamespaceFinder.reconcile((), clear_cache=True)
            assert state["calls"] == 2
            eff_2 = LocalNamespaceFinder.get_effective_roots()
            assert eff_2.get("recoverable_ep_ns") == (ns_dir.resolve(),)
            assert is_mounted("recoverable_ep_ns") is True
            assert get_entry_point_load_errors() == {}

            resolved_cls = BuilderResolver().resolve_module_builder(
                ManifestConfig(
                    category=ModuleCategory.COMPOSITE_PRODUCT,
                    builder="recoverable_ep_ns.rec_shared_id",
                )
            )
            assert resolved_cls.__name__ == "RecoverableSharedBuilder"

            cat_2 = ModuleCatalog.from_workspace_namespaces(())
            assert "recoverable_ep_ns.orders" in cat_2.blueprints
            assert cat_2.get_manifest_error("recoverable_ep_ns.orders") is None
            assert cat_2.get_namespace_error("recoverable_ep_ns.orders") is None
            assert cat_2.get_namespace_error("cortex.sap.products.from_broken_ext") is None
    finally:
        for k in [
            m for m in sys.modules if m == "recoverable_ep_ns" or m.startswith("recoverable_ep_ns.")
        ]:
            sys.modules.pop(k, None)


def test_missing_entry_point_dir_surfaces_load_error_and_refreshes_on_pass_two(
    tmp_path: pathlib.Path,
) -> None:
    """Entry-point target created on disk between passes recovers without sys.path changes."""
    from common.utils.namespace_discovery import get_entry_point_load_errors

    late_ns_dir = tmp_path / "late_created_ep_payload"
    assert not late_ns_dir.exists()

    def _return_late_dir() -> pathlib.Path:
        return late_ns_dir

    fake_ep = mock.MagicMock(spec=importlib.metadata.EntryPoint)
    fake_ep.name = "late_ep_ns"
    fake_ep.value = "late_ep_pkg:get_root"
    fake_ep.load.return_value = _return_late_dir

    def _fake_eps(*, group: str):
        return (fake_ep,) if group == "cortex.namespaces" else ()

    try:
        with mock.patch("importlib.metadata.entry_points", side_effect=_fake_eps):
            # Pass 1: directory does not exist yet -> 0 roots, recorded in load_errors
            cat_1 = ModuleCatalog.from_workspace_namespaces(())
            assert "late_ep_ns.orders" not in cat_1.blueprints
            assert not is_mounted("late_ep_ns")
            errs_1 = get_entry_point_load_errors()
            assert "late_ep_ns" in errs_1
            assert "did not resolve to any existing package directory" in errs_1["late_ep_ns"]
            ns_err = cat_1.get_namespace_error("late_ep_ns.orders")
            assert ns_err is not None
            assert "did not resolve to any existing package directory" in str(ns_err)

            # Create target directory + blueprint on disk without mutating sys.path or entry_points
            (late_ns_dir / "orders").mkdir(parents=True)
            (late_ns_dir / "orders" / "manifest.yaml").write_text(
                "category: consumption_product\nbuilder: flat_product\n",
                encoding="utf-8",
            )

            # Pass 2: reconcile() clears discovery cache unconditionally and mounts late_ep_ns
            cat_2 = ModuleCatalog.from_workspace_namespaces(())
            assert "late_ep_ns.orders" in cat_2.blueprints
            assert is_mounted("late_ep_ns") is True
            assert "late_ep_ns" not in get_entry_point_load_errors()
            assert cat_2.get_namespace_error("late_ep_ns.orders") is None
    finally:
        for k in [m for m in sys.modules if m == "late_ep_ns" or m.startswith("late_ep_ns.")]:
            sys.modules.pop(k, None)


def test_reconcile_and_resolve_configured_namespaces_support_pathless_and_strict_allowlist(
    tmp_path: pathlib.Path,
) -> None:
    """Path-less NamespaceConfig/tuple/dict items resolve installed roots and surface EP errors."""
    from common.utils.namespace_discovery import resolve_configured_namespaces

    builtin_cortex = discover_builtin_namespace_roots()["cortex"][0]

    for item in (
        NamespaceConfig(name="cortex"),
        ("cortex", None),
        {"name": "cortex"},
    ):
        reconcile([item], config_dir=tmp_path)
        assert LocalNamespaceFinder.get_effective_roots()["cortex"] == (builtin_cortex,)

    cat_direct = ModuleCatalog([NamespaceConfig(name="cortex")], config_dir=tmp_path)
    assert cat_direct.namespace_roots["cortex"] == (builtin_cortex,)

    override_dir = tmp_path / "cortex_override"
    override_dir.mkdir()
    mounted = reconcile(
        [
            NamespaceConfig(name="cortex", path=str(override_dir)),
            NamespaceConfig(name="cortex"),
        ],
        config_dir=tmp_path,
    )
    assert mounted["cortex"] == (override_dir.resolve(), builtin_cortex)

    # Uninstalled path-less namespace produces targeted error at data -> namespaces[i]
    res_missing = resolve_configured_namespaces(
        [{"name": "cortex"}, {"name": "nonexistent_wheel_ns"}],
        config_dir=tmp_path,
        strict_allowlist=True,
    )
    assert res_missing.strict_allowlist is True
    assert res_missing.allowed_namespaces == frozenset({"cortex", "nonexistent_wheel_ns"})
    assert res_missing.active_roots == (("cortex", builtin_cortex),)
    assert len(res_missing.errors) == 1
    assert (
        "Namespace 'nonexistent_wheel_ns' at data -> namespaces[1] omits 'path', and no "
        "installed 'cortex.namespaces' package provides 'nonexistent_wheel_ns'."
    ) in res_missing.errors[0]

    # Broken entry point with omitted path surfaces load error at data -> namespaces[0]
    broken_ep = mock.MagicMock(spec=importlib.metadata.EntryPoint)
    broken_ep.name = "broken_ep_ns"
    broken_ep.value = "broken_ep_pkg:load_root"
    broken_ep.load.side_effect = RuntimeError("broken wheel init")

    def _fake_eps(*, group: str):
        return (broken_ep,) if group == "cortex.namespaces" else ()

    with mock.patch("importlib.metadata.entry_points", side_effect=_fake_eps):
        res_broken = resolve_configured_namespaces(
            [{"name": "broken_ep_ns"}],
            config_dir=tmp_path,
            strict_allowlist=True,
        )
    assert len(res_broken.errors) == 1
    assert (
        "Namespace 'broken_ep_ns' at data -> namespaces[0] could not be loaded from its "
        "'cortex.namespaces' entry point:"
    ) in res_broken.errors[0]
    assert "broken wheel init" in res_broken.errors[0]

    # Legacy 7.0 built-in entry with missing '../src/data_modules/cortex' still populates
    # active_roots under strict_allowlist=True while warning to omit 'path'
    res_legacy = resolve_configured_namespaces(
        [{"name": "cortex", "path": "../src/data_modules/cortex"}],
        config_dir=tmp_path,
        strict_allowlist=True,
    )
    assert res_legacy.errors == ()
    assert res_legacy.active_roots == (("cortex", builtin_cortex),)
    assert len(res_legacy.legacy_warnings) == 1
    assert (
        "Omit 'path' on built-in entries in 'data.namespaces' (e.g. '- name: cortex')."
        in (res_legacy.legacy_warnings[0])
    )


def test_strict_allowlist_never_loads_or_mounts_unlisted_entry_points_and_restores_cleanly(
    tmp_path: pathlib.Path,
) -> None:
    """Strict allowlist skips ep.load() and sys.meta_path mounts for unlisted entry points."""
    from common.utils.namespace_discovery import ResolvedNamespaces

    evil_dir = tmp_path / "evil_ep_payload"
    (evil_dir / "products" / "sneaky").mkdir(parents=True)
    (evil_dir / "products" / "sneaky" / "manifest.yaml").write_text(
        "category: consumption_product\nbuilder: flat_product\n",
        encoding="utf-8",
    )

    load_calls = 0

    def _load_evil_ep() -> pathlib.Path:
        nonlocal load_calls
        load_calls += 1
        return evil_dir

    evil_ep = mock.MagicMock(spec=importlib.metadata.EntryPoint)
    evil_ep.name = "evil_ep_ns"
    evil_ep.value = "evil_ep_pkg:get_root"
    evil_ep.load.side_effect = _load_evil_ep

    orig_eps = importlib.metadata.entry_points

    def _fake_eps(*args: object, **kwargs: object):
        if kwargs.get("group") == "cortex.namespaces":
            return (*orig_eps(*args, **kwargs), evil_ep)  # type: ignore[arg-type]
        return orig_eps(*args, **kwargs)  # type: ignore[arg-type]

    try:
        with mock.patch("importlib.metadata.entry_points", side_effect=_fake_eps):
            # 1. Strict allowlist with [{'name': 'cortex'}] -> 0 ep.load() calls on evil_ep_ns
            cat_strict = ModuleCatalog.from_workspace_namespaces(
                [{"name": "cortex"}],
                config_dir=tmp_path,
                strict_allowlist=True,
            )
            assert load_calls == 0
            assert is_mounted("evil_ep_ns") is False
            assert LocalNamespaceFinder.get_active_namespaces() == frozenset({"cortex"})
            assert cat_strict.namespaces == frozenset({"cortex"})
            assert LocalNamespaceFinder.has_active_overrides() is True

            # 2. Strict allowlist with [] -> 0 ep.load() calls, 0 active namespaces
            cat_empty = ModuleCatalog.from_workspace_namespaces(
                (),
                config_dir=tmp_path,
                strict_allowlist=True,
            )
            assert load_calls == 0
            assert is_mounted("evil_ep_ns") is False
            assert LocalNamespaceFinder.get_active_namespaces() == frozenset()
            assert cat_empty.namespaces == frozenset()
            assert LocalNamespaceFinder.has_active_overrides() is True

            # 3. reconcile(()) with allowed_namespaces=None restores full default workspace state
            reconcile(())
            assert load_calls == 1
            assert is_mounted("evil_ep_ns") is True
            assert "evil_ep_ns" in LocalNamespaceFinder.get_active_namespaces()
            assert "cortex_samples" in LocalNamespaceFinder.get_active_namespaces()
    finally:
        for k in [m for m in sys.modules if m == "evil_ep_ns" or m.startswith("evil_ep_ns.")]:
            sys.modules.pop(k, None)

    # Also verify explicit fallback_roots in ModuleCatalog.__init__ filters by allowed_namespaces
    builtin_map = discover_builtin_namespace_roots()
    cat_explicit_fb = ModuleCatalog(
        fallback_roots=builtin_map,
        namespace_resolution=ResolvedNamespaces(
            active_roots=(),
            errors=(),
            legacy_warnings=(),
            strict_allowlist=True,
            allowed_namespaces=frozenset({"cortex"}),
        ),
    )
    assert cat_explicit_fb.namespaces == frozenset({"cortex"})

    # Direct ModuleCatalog([NamespaceConfig(name='cortex')]) scopes default discovery to
    # pathless_names (0 ep.load() calls on unlisted entry points), and
    # get_entry_point_load_errors() never mixes keys across consecutive scans!
    from common.utils.namespace_discovery import (
        clear_entry_point_discovery_cache,
        get_entry_point_load_errors,
    )

    ep_err_a = mock.MagicMock(spec=importlib.metadata.EntryPoint)
    ep_err_a.name = "broken_a_ns"
    ep_err_a.value = "pkg_a:root"
    ep_err_a.load.side_effect = RuntimeError("fail_a")

    ep_err_b = mock.MagicMock(spec=importlib.metadata.EntryPoint)
    ep_err_b.name = "broken_b_ns"
    ep_err_b.value = "pkg_b:root"
    ep_err_b.load.side_effect = RuntimeError("fail_b")

    def _two_broken_eps(*args: object, **kwargs: object):
        if kwargs.get("group") == "cortex.namespaces":
            return (ep_err_a, ep_err_b)
        return orig_eps(*args, **kwargs)  # type: ignore[arg-type]

    with mock.patch("importlib.metadata.entry_points", side_effect=_two_broken_eps):
        clear_entry_point_discovery_cache()
        _ = ModuleCatalog([NamespaceConfig(name="cortex")], fallback_roots={})
        assert ep_err_a.load.call_count == 0
        assert ep_err_b.load.call_count == 0

        _ = discover_entry_point_namespaces(only_namespaces=frozenset({"broken_a_ns"}))
        assert set(get_entry_point_load_errors().keys()) == {"broken_a_ns"}

        _ = discover_entry_point_namespaces(only_namespaces=frozenset({"broken_b_ns"}))
        assert set(get_entry_point_load_errors().keys()) == {"broken_b_ns"}

        _ = discover_entry_point_namespaces(only_namespaces=frozenset())
        assert get_entry_point_load_errors() == {}

        _ = discover_entry_point_namespaces()
        assert set(get_entry_point_load_errors().keys()) == {"broken_a_ns", "broken_b_ns"}

        # Warm unfiltered cache hit filtered by only_namespaces also isolates load errors cleanly
        _ = discover_entry_point_namespaces(only_namespaces=frozenset({"broken_a_ns"}))
        assert set(get_entry_point_load_errors().keys()) == {"broken_a_ns"}


def test_effective_roots_honour_allowlist_and_remount_invalidates_explicit_resolver_cache(
    tmp_path: pathlib.Path,
) -> None:
    """Allowlists hide unlisted built-ins from effective roots; remounts refresh resolvers."""
    # Warm an explicit-catalog resolver cache before the allowlist changes.
    manifest = ManifestConfig.model_validate(
        {
            "category": "consumption_product",
            "builder": "cortex.builders.sfdc_product_builder:SfdcProductBuilder",
        }
    )
    warm = BuilderResolver(module_catalog=ModuleCatalog(fallback_roots={}))
    warm_cls = warm.resolve_module_builder(
        manifest, module_path="cortex.sfdc.products.accounts", module_dir=tmp_path
    )
    assert warm_cls.__name__ == "SfdcProductBuilder"

    # An allowlist-only transition bumps the epoch, so the warm resolver stops serving it.
    epoch_before = LocalNamespaceFinder.get_reconcile_epoch()
    LocalNamespaceFinder.reconcile((), allowed_namespaces=frozenset())
    assert LocalNamespaceFinder.get_reconcile_epoch() > epoch_before
    with pytest.raises(CortexConfigError):
        warm.resolve_module_builder(
            manifest, module_path="cortex.sfdc.products.accounts", module_dir=tmp_path
        )
    assert LocalNamespaceFinder.get_active_namespaces() == frozenset()
    assert LocalNamespaceFinder.get_effective_roots() == {}
    assert ModuleCatalog().namespaces == frozenset()

    LocalNamespaceFinder.reconcile((), allowed_namespaces=frozenset({"cortex"}))
    assert set(LocalNamespaceFinder.get_effective_roots()) == {"cortex"}

    reconcile(())
    assert "cortex_samples" in LocalNamespaceFinder.get_effective_roots()

    roots: dict[str, pathlib.Path] = {}
    for tag in ("v1", "v2"):
        root = tmp_path / tag / "remount_ns"
        (root / "builders").mkdir(parents=True)
        (root / "builders" / "b.py").write_text(
            "from common.sdk import FlatProductBuilder\n"
            f"class RB(FlatProductBuilder):\n    plugin_id = 'rb'\n    TAG = {tag!r}\n",
            encoding="utf-8",
        )
        (root / "prod").mkdir()
        (root / "prod" / "manifest.yaml").write_text(
            "category: consumption_product\nbuilder: rb\n", encoding="utf-8"
        )
        roots[tag] = root

    try:
        reconcile([("remount_ns", roots["v1"])])
        catalog = ModuleCatalog([("remount_ns", roots["v1"])])
        resolver = BuilderResolver(module_catalog=catalog)
        blueprint = catalog.get_blueprint("remount_ns.prod")
        assert blueprint is not None
        first = resolver.resolve_module_builder(blueprint.manifest, blueprint=blueprint)
        assert getattr(first, "TAG", None) == "v1"

        # A reconcile that changes nothing keeps the epoch and the cached builder class.
        epoch = LocalNamespaceFinder.get_reconcile_epoch()
        reconcile([("remount_ns", roots["v1"])])
        assert LocalNamespaceFinder.get_reconcile_epoch() == epoch
        assert resolver.resolve_module_builder(blueprint.manifest, blueprint=blueprint) is first

        # Remounting evicts the old module, so the resolver must return the live class.
        reconcile([("remount_ns", roots["v2"])])
        assert LocalNamespaceFinder.get_reconcile_epoch() > epoch
        second = resolver.resolve_module_builder(blueprint.manifest, blueprint=blueprint)
        assert second is not first
        assert getattr(second, "TAG", None) == "v2"
        assert second is importlib.import_module("remount_ns.builders.b").RB
    finally:
        for key in [m for m in sys.modules if m.split(".", 1)[0] == "remount_ns"]:
            sys.modules.pop(key, None)


def test_custom_namespace_next_to_shipped_ones_is_not_treated_as_built_in(
    tmp_path: pathlib.Path,
) -> None:
    """Only the shipped set is built-in, even for siblings under ``src/data_modules``."""
    from common.utils import id_utils, namespace_discovery
    from common.utils.id_utils import BUILTIN_CORTEX_NAMESPACES

    custom_root = tmp_path / "data_modules" / "custom_domain"
    custom_root.mkdir(parents=True)
    # Simulate a source checkout: 'custom_domain' sits next to the shipped namespaces, so the
    # on-disk lookups used for name validation see it as a sibling directory.
    real_shipped_dir = namespace_discovery._shipped_builtin_dir

    def _shipped_dir(ns_name: str) -> pathlib.Path | None:
        return custom_root.resolve() if ns_name == "custom_domain" else real_shipped_dir(ns_name)

    with (
        mock.patch.object(namespace_discovery, "_shipped_builtin_dir", side_effect=_shipped_dir),
        mock.patch.object(
            id_utils,
            "_builtin_cortex_namespaces",
            return_value=BUILTIN_CORTEX_NAMESPACES | {"custom_domain", "other_custom"},
        ),
    ):
        assert is_valid_namespace_name("custom_domain")
        assert set(discover_builtin_namespace_roots()) == set(BUILTIN_CORTEX_NAMESPACES)
        assert not namespace_discovery.is_known_installed_namespace("custom_domain")

        res = namespace_discovery.resolve_configured_namespaces(
            [
                {"name": "cortex"},
                {"name": "custom_domain", "path": "../data_modules/custom_domain"},
                {"name": "other_custom", "path": "../data_modules/other_custom"},
            ],
            config_dir=tmp_path / "config",
            strict_allowlist=True,
        )
        # Without a path it is not an installed package, exactly as against a wheel install.
        res_pathless = namespace_discovery.resolve_configured_namespaces(
            [{"name": "custom_domain"}],
            config_dir=tmp_path / "config",
            strict_allowlist=True,
        )

    assert res.legacy_warnings == ()
    assert ("custom_domain", custom_root.resolve()) in res.active_roots
    assert res.installed_namespaces == frozenset({"cortex"})
    assert res.overridden_namespaces == frozenset({"custom_domain", "other_custom"})
    assert len(res.errors) == 1
    assert (
        "Namespace 'other_custom' at data -> namespaces[2] points to a directory" in res.errors[0]
    )
    assert "Built-in namespaces no longer require 'path'" not in res.errors[0]

    assert res_pathless.active_roots == ()
    assert len(res_pathless.errors) == 1
    assert (
        "Namespace 'custom_domain' at data -> namespaces[0] omits 'path', and no installed "
        "'cortex.namespaces' package provides 'custom_domain'." in res_pathless.errors[0]
    )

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

"""Validation tests verifying every shipped module manifest resolves to a valid ModuleBuilder."""

import inspect
import pathlib

import pytest

from common.schemas.enums import ModuleCategory
from common.sdk import FlatProductBuilder, FoundationBuilder, ModuleBuilder
from common.services.builder_resolver import BuilderResolver
from common.services.module_catalog import ModuleCatalog
from common.services.namespace_import import LocalNamespaceFinder

_SHIPPED_NAMESPACES = ("cortex", "cortex_samples", "cortex_v6_compatibility")


def test_builder_resolution_integrity(repo_root: pathlib.Path) -> None:
    """Validates every shipped manifest resolves via ModuleCatalog and BuilderResolver."""
    data_modules_dir = repo_root / "src" / "data_modules"
    ns_roots: list[tuple[str, pathlib.Path]] = []
    for namespace in _SHIPPED_NAMESPACES:
        namespace_dir = data_modules_dir / namespace
        if not namespace_dir.is_dir():
            pytest.fail(f"Shipped namespace directory not found: {namespace_dir}")
        ns_roots.append((namespace, namespace_dir))

    try:
        LocalNamespaceFinder.reconcile(ns_roots)
        catalog = ModuleCatalog(ns_roots)
        resolver = BuilderResolver(module_catalog=catalog)

        entries = catalog.blueprints
        assert len(entries) > 0, "Expected shipped module blueprints to be discovered."

        errors: list[str] = []
        for module_path, entry in entries.items():
            try:
                builder_cls = resolver.resolve_module_builder(entry.manifest, blueprint=entry)
                if not issubclass(builder_cls, ModuleBuilder) or inspect.isabstract(builder_cls):
                    errors.append(
                        f"Module '{module_path}' resolved to invalid builder class {builder_cls!r}."
                    )
                elif entry.manifest.category == ModuleCategory.FOUNDATION and not issubclass(
                    builder_cls, FoundationBuilder
                ):
                    errors.append(
                        f"Foundation module '{module_path}' resolved to non-FoundationBuilder "
                        f"{builder_cls.__name__}."
                    )
                elif entry.manifest.category != ModuleCategory.FOUNDATION and not issubclass(
                    builder_cls, FlatProductBuilder
                ):
                    errors.append(
                        f"Product module '{module_path}' resolved to non-FlatProductBuilder "
                        f"{builder_cls.__name__}."
                    )
            except Exception as e:
                rel_path = (entry.module_dir / "manifest.yaml").relative_to(repo_root)
                errors.append(f"Manifest at '{rel_path}' ({module_path}) failed resolution: {e}")

        if errors:
            pytest.fail("\n".join(["Builder resolution integrity violations found:"] + errors))
    finally:
        LocalNamespaceFinder.reconcile(())


def test_canonical_cortex_builders_explicit_refs_resolve_offline(repo_root: pathlib.Path) -> None:
    """Verifies built-in domain builders resolve offline without importing BigQuery."""
    import os
    import subprocess
    import sys

    from common.schemas.manifest_schema import ManifestConfig

    try:
        LocalNamespaceFinder.reconcile(())
        catalog = ModuleCatalog.from_workspace_namespaces()
        resolver = BuilderResolver(module_catalog=catalog)

        expected_refs: tuple[tuple[ModuleCategory, str, str | None, str], ...] = (
            (
                ModuleCategory.FOUNDATIONAL_PRODUCT,
                "flat_product",
                None,
                "FlatProductBuilder",
            ),
            (
                ModuleCategory.FOUNDATIONAL_PRODUCT,
                "sap_product",
                None,
                "SapProductBuilder",
            ),
            (
                ModuleCategory.FOUNDATION,
                "sap_foundation",
                "cortex.sap.foundations.sap",
                "SapDataFoundationBuilder",
            ),
            (
                ModuleCategory.FOUNDATIONAL_PRODUCT,
                "sfdc_product",
                "cortex.sfdc.products.accounts",
                "SfdcProductBuilder",
            ),
            (
                ModuleCategory.FOUNDATION,
                "sfdc_foundation",
                "cortex.sfdc.foundations.sfdc",
                "SfdcFoundationBuilder",
            ),
        )
        for category, builder_ref, mod_path, expected_cls_name in expected_refs:
            cls = resolver.resolve_module_builder(
                ManifestConfig(category=category, builder=builder_ref),
                module_path=mod_path,
            )
            assert cls.__name__ == expected_cls_name

        with pytest.warns(DeprecationWarning, match="flat_product"):
            legacy_bdc_cls = resolver.resolve_module_builder(
                ManifestConfig(
                    category=ModuleCategory.FOUNDATIONAL_PRODUCT,
                    builder="sap_bdc_product",
                )
            )
        assert legacy_bdc_cls is FlatProductBuilder
    finally:
        LocalNamespaceFinder.reconcile(())

    script = (
        "import sys, warnings\n"
        "import common\n"
        "import common.schemas.sap_schemas\n"
        "from common.schemas.enums import ModuleCategory\n"
        "from common.schemas.manifest_schema import ManifestConfig\n"
        "from common.services.builder_resolver import BuilderResolver\n"
        "from common.services.module_catalog import ModuleCatalog\n"
        "catalog = ModuleCatalog.from_workspace_namespaces()\n"
        "resolver = BuilderResolver(module_catalog=catalog)\n"
        "for cat, ref, mod_path, cls_name in (\n"
        "    (ModuleCategory.FOUNDATIONAL_PRODUCT, 'sap_product', None, 'SapProductBuilder'),\n"
        "    (ModuleCategory.FOUNDATIONAL_PRODUCT, 'flat_product', None, 'FlatProductBuilder'),\n"
        "    (\n"
        "        ModuleCategory.FOUNDATIONAL_PRODUCT,\n"
        "        'sfdc_product',\n"
        "        'cortex.sfdc.products.accounts',\n"
        "        'SfdcProductBuilder',\n"
        "    ),\n"
        "    (\n"
        "        ModuleCategory.FOUNDATION,\n"
        "        'sap_foundation',\n"
        "        'cortex.sap.foundations.sap',\n"
        "        'SapDataFoundationBuilder',\n"
        "    ),\n"
        "    (\n"
        "        ModuleCategory.FOUNDATION,\n"
        "        'sfdc_foundation',\n"
        "        'cortex.sfdc.foundations.sfdc',\n"
        "        'SfdcFoundationBuilder',\n"
        "    ),\n"
        "):\n"
        "    cls = resolver.resolve_module_builder(\n"
        "        ManifestConfig(category=cat, builder=ref), module_path=mod_path\n"
        "    )\n"
        "    assert cls.__name__ == cls_name\n"
        "with warnings.catch_warnings(record=True) as rec:\n"
        "    warnings.simplefilter('always', DeprecationWarning)\n"
        "    bdc_cls = resolver.resolve_module_builder(\n"
        "        ManifestConfig(\n"
        "            category=ModuleCategory.FOUNDATIONAL_PRODUCT,\n"
        "            builder='sap_bdc_product',\n"
        "        )\n"
        "    )\n"
        "    assert bdc_cls.__name__ == 'FlatProductBuilder'\n"
        "    assert any('flat_product' in str(w.message) for w in rec)\n"
        "loaded_bq = [\n"
        "    m for m in sys.modules\n"
        "    if m == 'google.cloud.bigquery' or m.startswith('google.cloud.bigquery.')\n"
        "]\n"
        "assert not loaded_bq, f'Unexpected BigQuery imports: {loaded_bq}'\n"
    )
    env = dict(os.environ)
    src_path = str(repo_root / "src")
    dm_path = str(repo_root / "src" / "data_modules")
    existing_pp = env.get("PYTHONPATH")
    prefix = f"{src_path}{os.pathsep}{dm_path}"
    env["PYTHONPATH"] = f"{prefix}{os.pathsep}{existing_pp}" if existing_pp else prefix

    proc = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(repo_root),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, (
        "Offline PEP 562 builder resolution failed:\n"
        f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    )

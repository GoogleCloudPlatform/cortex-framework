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

"""Immutable catalog indexing blueprints and shared builder modules per namespace."""

from __future__ import annotations

import dataclasses
import logging
import os
import pathlib
import threading
from collections.abc import Mapping, Sequence
from types import MappingProxyType
from typing import Any, Final, Self

from common.errors import CortexConfigError
from common.schemas.manifest_schema import ManifestConfig
from common.services.namespace_import import LocalNamespaceFinder
from common.utils.deprecation import warn_deprecated
from common.utils.file_utils import load_yaml
from common.utils.namespace_discovery import (
    ResolvedNamespaces,
    coerce_optional_namespace_item,
    discover_default_namespace_roots,
    get_entry_point_load_errors,
    resolve_configured_namespaces,
)

logger = logging.getLogger(__name__)

SKIP_DIRS: Final[frozenset[str]] = frozenset(
    {
        "definitions",
        "annotations",
        "assertions",
        "includes",
        "node_modules",
        "venv",
        "build",
        "dist",
        "__pycache__",
        ".git",
    }
)


@dataclasses.dataclass(frozen=True, slots=True)
class BlueprintEntry:
    """Immutable metadata for a single discovered ``manifest.yaml`` blueprint."""

    module_path: str
    namespace: str
    module_dir: pathlib.Path
    manifest: ManifestConfig
    local_builder_module: str | None


def _collect_shared_builders_in_dir(
    ns_name: str,
    ns_root: pathlib.Path,
    root_path: pathlib.Path,
    rel_parts: tuple[str, ...],
    filenames: Sequence[str],
) -> list[str]:
    """Collects shared builder FQNs in ``root_path``, warning on legacy nested ``builders/``."""
    if not rel_parts or any(not p.isidentifier() for p in rel_parts):
        return []
    is_root_builders = rel_parts[0] == "builders"
    is_nested_builders = not is_root_builders and "builders" in rel_parts
    if not is_root_builders and not is_nested_builders:
        return []

    prefix = f"{ns_name}.{'.'.join(rel_parts)}"
    found: list[str] = []
    for fname in sorted(filenames):
        if fname.endswith(".py") and fname != "__init__.py" and not fname.startswith("_"):
            stem = fname[:-3]
            if stem.isidentifier():
                found.append(f"{prefix}.{stem}")

    if is_nested_builders and found:
        msg = (
            f"Nested shared builders directory '{root_path}' in namespace '{ns_name}' "
            f"is deprecated; move shared builders directly under '{ns_root / 'builders'}'."
        )
        logger.warning(msg)
        warn_deprecated(msg)
    return found


def _scan_shared_builders_only(ns_name: str, ns_root: pathlib.Path) -> tuple[str, ...]:
    """Walks ``ns_root`` discovering shared builder module FQNs under ``builders/**``."""
    if not ns_root.is_dir():
        return ()

    discovered: list[str] = []
    for current_root, dirnames, filenames in os.walk(ns_root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith("."))
        root_path = pathlib.Path(current_root)
        rel_parts = root_path.relative_to(ns_root).parts
        discovered.extend(
            _collect_shared_builders_in_dir(ns_name, ns_root, root_path, rel_parts, filenames)
        )

    return tuple(dict.fromkeys(discovered))


def _scan_namespace_root(
    ns_name: str, ns_root: pathlib.Path
) -> tuple[dict[str, BlueprintEntry], tuple[str, ...], dict[str, CortexConfigError]]:
    """Performs a single pruned walk over ``ns_root`` collecting blueprints and shared builders."""
    if not ns_root.is_dir():
        return {}, (), {}

    blueprints: dict[str, BlueprintEntry] = {}
    shared_builders: list[str] = []
    manifest_errors: dict[str, CortexConfigError] = {}

    for current_root, dirnames, filenames in os.walk(ns_root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith("."))
        root_path = pathlib.Path(current_root)
        rel_dir = root_path.relative_to(ns_root)
        rel_parts = rel_dir.parts

        shared_builders.extend(
            _collect_shared_builders_in_dir(ns_name, ns_root, root_path, rel_parts, filenames)
        )

        if "manifest.yaml" in filenames:
            manifest_path = root_path / "manifest.yaml"
            module_path = f"{ns_name}.{'.'.join(rel_parts)}" if rel_parts else ns_name
            try:
                raw_data = load_yaml(manifest_path) or {}
                manifest = ManifestConfig.model_validate(raw_data)
            except CortexConfigError as exc:
                logger.warning(
                    "Skipping invalid manifest at '%s' (%s): %s",
                    manifest_path,
                    module_path,
                    exc,
                )
                manifest_errors[module_path] = exc
                continue
            except Exception as exc:
                err = CortexConfigError(
                    f"Invalid manifest at '{manifest_path}': {exc}",
                    hint="Ensure manifest.yaml contains valid YAML matching ManifestConfig.",
                )
                logger.warning(
                    "Skipping invalid manifest at '%s' (%s): %s",
                    manifest_path,
                    module_path,
                    err,
                )
                manifest_errors[module_path] = err
                continue

            has_local_builder = "builder.py" in filenames and all(
                p.isidentifier() for p in rel_parts
            )
            local_builder_module = f"{module_path}.builder" if has_local_builder else None
            blueprints[module_path] = BlueprintEntry(
                module_path=module_path,
                namespace=ns_name,
                module_dir=root_path,
                manifest=manifest,
                local_builder_module=local_builder_module,
            )

    return blueprints, tuple(dict.fromkeys(shared_builders)), manifest_errors


def _namespace_load_errors(
    active_names: Sequence[str],
    namespace_resolution: ResolvedNamespaces | None,
) -> dict[str, CortexConfigError]:
    """Returns ``cortex.namespaces`` entry-point failures to report for a catalog.

    A namespace pinned only to explicit roots bypasses its entry point, so its failure is
    not reported. Every namespace resolved from the installed package reports its failure,
    whether it was listed path-less in ``data.namespaces`` or picked up by auto-discovery.
    """
    latest = get_entry_point_load_errors()
    if namespace_resolution is None:
        details = {ns: detail for ns, detail in latest.items() if ns not in active_names}
    else:
        bypassed = set(active_names) - namespace_resolution.installed_namespaces
        details = {
            ns: detail
            for ns, detail in namespace_resolution.reportable_entry_point_errors(latest).items()
            if ns not in bypassed
        }
    return {
        ns_name: CortexConfigError(
            f"Namespace '{ns_name}' could not be loaded from its "
            f"'cortex.namespaces' entry point: {err_detail}",
            hint=(
                "Fix or uninstall the broken plugin package, or override the namespace "
                "path under 'data.namespaces' in config.yaml."
            ),
        )
        for ns_name, err_detail in details.items()
    }


class ModuleCatalog:
    """Single-pass filesystem index of workspace blueprints and shared namespace builders."""

    def __init__(
        self,
        namespace_roots: Sequence[tuple[str, pathlib.Path | str] | Any] = (),
        *,
        config_dir: pathlib.Path | None = None,
        fallback_roots: Mapping[str, Sequence[pathlib.Path]] | None = None,
        namespace_errors: Mapping[str, CortexConfigError] | None = None,
        namespace_resolution: ResolvedNamespaces | None = None,
    ) -> None:
        roots_by_ns: dict[str, list[pathlib.Path]] = {}
        coerced = [coerce_optional_namespace_item(item, config_dir) for item in namespace_roots]
        pathless_names = frozenset(ns_name for ns_name, ns_root, _ in coerced if ns_root is None)
        defaults_cache: dict[str, tuple[pathlib.Path, ...]] = (
            discover_default_namespace_roots(only_namespaces=pathless_names)
            if pathless_names
            else {}
        )
        for ns_name, ns_root, _ in coerced:
            candidate_roots: Sequence[pathlib.Path] = (
                defaults_cache.get(ns_name, ()) if ns_root is None else (ns_root,)
            )
            if not candidate_roots:
                continue
            existing = roots_by_ns.setdefault(ns_name, [])
            for candidate in candidate_roots:
                if candidate not in existing:
                    existing.append(candidate)

        primary_roots: dict[str, pathlib.Path] = {}
        ordered_roots_by_ns: dict[str, tuple[pathlib.Path, ...]] = {}
        blueprints: dict[str, BlueprintEntry] = {}
        manifest_errors: dict[str, CortexConfigError] = {}
        shared_root_tiers_by_ns: dict[str, tuple[tuple[str, ...], ...]] = {}

        for ns_name, ns_roots in roots_by_ns.items():
            primary_roots[ns_name] = ns_roots[0]
            ordered_roots_by_ns[ns_name] = tuple(ns_roots)
            seen_shared: set[str] = set()
            shared_tiers: list[tuple[str, ...]] = []

            for ns_root in ns_roots:
                ns_blueprints, ns_shared, ns_errors = _scan_namespace_root(ns_name, ns_root)
                for mod_path, bp_entry in ns_blueprints.items():
                    if mod_path not in blueprints and mod_path not in manifest_errors:
                        blueprints[mod_path] = bp_entry
                for mod_path, mod_err in ns_errors.items():
                    if mod_path not in blueprints and mod_path not in manifest_errors:
                        manifest_errors[mod_path] = mod_err

                dedup_shared = tuple(m for m in ns_shared if m not in seen_shared)
                seen_shared.update(dedup_shared)
                shared_tiers.append(dedup_shared)

            shared_root_tiers_by_ns[ns_name] = tuple(shared_tiers)

        def _ns_allowed(ns: str) -> bool:
            return (
                namespace_resolution is None
                or not namespace_resolution.strict_allowlist
                or ns in namespace_resolution.allowed_namespaces
            )

        if fallback_roots is not None:
            raw_fallbacks = {
                ns: tuple(dict.fromkeys(p.resolve() for p in paths))
                for ns, paths in fallback_roots.items()
                if ns not in ordered_roots_by_ns and paths and _ns_allowed(ns)
            }
        else:
            raw_fallbacks = {
                ns: roots
                for ns, roots in LocalNamespaceFinder.get_effective_roots().items()
                if ns not in ordered_roots_by_ns and roots and _ns_allowed(ns)
            }

        self._set_parts(
            configured_roots=primary_roots,
            namespace_roots=ordered_roots_by_ns,
            fallback_roots=raw_fallbacks,
            blueprints=blueprints,
            manifest_errors=manifest_errors,
            namespace_errors=dict(namespace_errors) if namespace_errors else {},
            shared_root_tiers_by_ns=shared_root_tiers_by_ns,
            namespace_resolution=namespace_resolution,
        )

    def _set_parts(
        self,
        *,
        configured_roots: Mapping[str, pathlib.Path],
        namespace_roots: Mapping[str, tuple[pathlib.Path, ...]],
        fallback_roots: Mapping[str, tuple[pathlib.Path, ...]],
        blueprints: Mapping[str, BlueprintEntry],
        manifest_errors: Mapping[str, CortexConfigError],
        namespace_errors: Mapping[str, CortexConfigError],
        shared_root_tiers_by_ns: Mapping[str, tuple[tuple[str, ...], ...]],
        namespace_resolution: ResolvedNamespaces | None,
    ) -> None:
        self._configured_roots: Mapping[str, pathlib.Path] = MappingProxyType(
            dict(configured_roots)
        )
        self._namespace_roots: Mapping[str, tuple[pathlib.Path, ...]] = MappingProxyType(
            dict(namespace_roots)
        )
        self._fallback_roots: Mapping[str, tuple[pathlib.Path, ...]] = MappingProxyType(
            dict(fallback_roots)
        )
        self._blueprints: Mapping[str, BlueprintEntry] = MappingProxyType(dict(blueprints))
        self._manifest_errors: Mapping[str, CortexConfigError] = MappingProxyType(
            dict(manifest_errors)
        )
        self._namespace_errors: Mapping[str, CortexConfigError] = MappingProxyType(
            dict(namespace_errors)
        )
        self._shared_root_tiers_by_ns: Mapping[str, tuple[tuple[str, ...], ...]] = MappingProxyType(
            dict(shared_root_tiers_by_ns)
        )
        self._fallback_shared_cache: dict[str, tuple[tuple[str, ...], ...]] = {}
        self._cache_lock = threading.RLock()
        self._namespace_resolution: ResolvedNamespaces | None = namespace_resolution

    @classmethod
    def _from_parts(
        cls,
        *,
        configured_roots: Mapping[str, pathlib.Path],
        namespace_roots: Mapping[str, tuple[pathlib.Path, ...]],
        fallback_roots: Mapping[str, tuple[pathlib.Path, ...]],
        blueprints: Mapping[str, BlueprintEntry],
        manifest_errors: Mapping[str, CortexConfigError],
        namespace_errors: Mapping[str, CortexConfigError],
        shared_root_tiers_by_ns: Mapping[str, tuple[tuple[str, ...], ...]],
        namespace_resolution: ResolvedNamespaces | None,
    ) -> Self:
        instance = cls(fallback_roots={})
        instance._set_parts(
            configured_roots=configured_roots,
            namespace_roots=namespace_roots,
            fallback_roots=fallback_roots,
            blueprints=blueprints,
            manifest_errors=manifest_errors,
            namespace_errors=namespace_errors,
            shared_root_tiers_by_ns=shared_root_tiers_by_ns,
            namespace_resolution=namespace_resolution,
        )
        return instance

    @classmethod
    def from_active_namespaces(
        cls,
        active_namespaces: Sequence[tuple[str, pathlib.Path]],
        *,
        config_dir: pathlib.Path | None = None,
        namespace_resolution: ResolvedNamespaces | None = None,
    ) -> ModuleCatalog:
        """Reconciles pre-resolved ``active_namespaces`` and indexes blueprints without warning."""
        strict_allowlist = (
            namespace_resolution is not None and namespace_resolution.strict_allowlist
        )
        allowed_ns: frozenset[str] | None = (
            namespace_resolution.allowed_namespaces
            if strict_allowlist and namespace_resolution is not None
            else None
        )
        # Hand the finder the resolution's own view when it describes these roots, so
        # namespaces resolved from the installed package are not recorded as overrides.
        finder_entries: Sequence[tuple[str, pathlib.Path | None]] = (
            namespace_resolution.finder_namespaces()
            if namespace_resolution is not None
            and tuple(active_namespaces) == namespace_resolution.active_roots
            else active_namespaces
        )
        effective = LocalNamespaceFinder.reconcile_and_get_effective_roots(
            finder_entries,
            config_dir=config_dir,
            allowed_namespaces=allowed_ns,
        )
        explicit_names = list(dict.fromkeys(ns_name for ns_name, _ in active_namespaces))
        if strict_allowlist and namespace_resolution is not None:
            ordered_names = [
                ns for ns in explicit_names if ns in namespace_resolution.allowed_namespaces
            ]
        else:
            ordered_names = list(dict.fromkeys((*explicit_names, *effective.keys())))
        merged: list[tuple[str, pathlib.Path]] = [
            (ns, root) for ns in ordered_names if ns in effective for root in effective[ns]
        ]
        ns_errors = _namespace_load_errors(explicit_names, namespace_resolution)
        return cls(
            merged,
            config_dir=config_dir,
            fallback_roots={},
            namespace_errors=ns_errors,
            namespace_resolution=namespace_resolution,
        )

    @classmethod
    def from_workspace_namespaces(
        cls,
        configured_namespaces: Sequence[tuple[str, pathlib.Path | str | None] | Any] = (),
        *,
        config_dir: pathlib.Path | None = None,
        strict_allowlist: bool = False,
    ) -> ModuleCatalog:
        """Builds a catalog from configured namespaces plus unconfigured built-in/entry-point roots.

        When ``strict_allowlist`` is ``True``, only namespaces listed in ``configured_namespaces``
        are indexed. Otherwise, unconfigured built-in and ``cortex.namespaces`` entry-point roots
        are merged automatically.
        """
        res = resolve_configured_namespaces(
            configured_namespaces,
            config_dir=config_dir,
            strict_allowlist=strict_allowlist,
        )
        for msg in res.legacy_warnings:
            warn_deprecated(msg)
            logger.warning(msg)
        return cls.from_active_namespaces(
            res.active_roots,
            config_dir=config_dir,
            namespace_resolution=res,
        )

    @property
    def namespace_resolution(self) -> ResolvedNamespaces | None:
        """Returns the ``ResolvedNamespaces`` record that constructed this catalog, if any."""
        return self._namespace_resolution

    def _finder_entries(self) -> list[tuple[str, pathlib.Path | None]]:
        """Returns this catalog's namespaces as ``LocalNamespaceFinder.reconcile`` entries.

        A namespace resolved purely from the installed package is passed without a path, so
        the finder keeps it on default discovery instead of recording it as an override. A
        catalog built without a resolution record has only explicit roots.
        """
        res = self._namespace_resolution
        explicit = (
            frozenset(self._namespace_roots)
            if res is None
            else res.pinned_namespaces | res.overridden_namespaces
        )
        entries: list[tuple[str, pathlib.Path | None]] = []
        for ns_name, ns_roots in self._namespace_roots.items():
            if ns_name in explicit:
                entries.extend((ns_name, ns_root) for ns_root in ns_roots)
            else:
                entries.append((ns_name, None))
        return entries

    def scoped_to_resolution(self, ns_res: ResolvedNamespaces) -> ModuleCatalog:
        """Returns this catalog as seen by ``ns_res`` and reconciles finder mounts to match.

        The returned catalog always answers for ``ns_res``: its ``namespace_resolution`` is the
        one being resolved now, never one left over from the resolve that built ``self``. The
        global ``LocalNamespaceFinder`` mounts on ``sys.meta_path`` are reconciled as a side
        effect (this is not a pure view).

        * Strict ``ns_res``: the catalog is scoped to ``ns_res.allowed_namespaces``. Cached
          blueprints, manifest errors, and shared-builder tiers are reused without rescanning
          disk for any namespace whose ordered roots match ``ns_res.active_roots``; only new
          or overridden roots are scanned.
        * Non-strict ``ns_res``: the catalog's own namespaces are mounted with no allowlist,
          and its index is reused as is.

        Either way a namespace the catalog resolved from the installed package stays
        installed: it is not recorded as a finder override and keeps reporting its
        entry-point load failure.
        """
        if not ns_res.strict_allowlist:
            # Mount exactly this catalog's namespaces, so nothing (allowlist or overrides) is
            # inherited from an earlier resolve.
            LocalNamespaceFinder.reconcile(self._finder_entries(), allowed_namespaces=None)
            prior = self._namespace_resolution
            if prior is None or not prior.strict_allowlist:
                return self
            # The same roots, seen without an allowlist: the record keeps describing how
            # each root was obtained, which a later resolve reusing this view relies on.
            return type(self)._from_parts(
                configured_roots=self._configured_roots,
                namespace_roots=self._namespace_roots,
                fallback_roots=self._fallback_roots,
                blueprints=self._blueprints,
                manifest_errors=self._manifest_errors,
                namespace_errors=self._namespace_errors,
                shared_root_tiers_by_ns=self._shared_root_tiers_by_ns,
                namespace_resolution=dataclasses.replace(
                    prior, strict_allowlist=False, allowed_namespaces=frozenset()
                ),
            )

        allowed = ns_res.allowed_namespaces
        raw_desired: dict[str, list[pathlib.Path]] = {}
        for ns_name, ns_root in ns_res.active_roots:
            if ns_name in allowed:
                resolved = ns_root.resolve()
                bucket = raw_desired.setdefault(ns_name, [])
                if resolved not in bucket:
                    bucket.append(resolved)
        desired_roots_by_ns: dict[str, tuple[pathlib.Path, ...]] = {
            ns_name: tuple(roots_list) for ns_name, roots_list in raw_desired.items() if roots_list
        }

        LocalNamespaceFinder.reconcile(
            ns_res.finder_namespaces(),
            allowed_namespaces=allowed,
        )

        if (
            self._namespace_resolution is not None
            and self._namespace_resolution.strict_allowlist
            and self._namespace_resolution.allowed_namespaces == allowed
            and dict(self._namespace_roots) == desired_roots_by_ns
            and self.namespaces <= allowed
        ):
            return self

        primary_roots: dict[str, pathlib.Path] = {}
        ordered_roots_by_ns: dict[str, tuple[pathlib.Path, ...]] = {}
        blueprints: dict[str, BlueprintEntry] = {}
        manifest_errors: dict[str, CortexConfigError] = {}
        shared_root_tiers_by_ns: dict[str, tuple[tuple[str, ...], ...]] = {}

        for ns_name, desired_roots in desired_roots_by_ns.items():
            if self._namespace_roots.get(ns_name) == desired_roots:
                primary_roots[ns_name] = self._configured_roots[ns_name]
                ordered_roots_by_ns[ns_name] = desired_roots
                for mp, bp in self._blueprints.items():
                    if bp.namespace == ns_name:
                        blueprints[mp] = bp
                for mp, err in self._manifest_errors.items():
                    if mp.split(".", 1)[0] == ns_name:
                        manifest_errors[mp] = err
                shared_root_tiers_by_ns[ns_name] = self._shared_root_tiers_by_ns.get(ns_name, ())
            else:
                primary_roots[ns_name] = desired_roots[0]
                ordered_roots_by_ns[ns_name] = desired_roots
                seen_shared: set[str] = set()
                shared_tiers: list[tuple[str, ...]] = []
                for ns_root in desired_roots:
                    ns_bps, ns_shared, ns_errs = _scan_namespace_root(ns_name, ns_root)
                    for mod_path, bp_entry in ns_bps.items():
                        if mod_path not in blueprints and mod_path not in manifest_errors:
                            blueprints[mod_path] = bp_entry
                    for mod_path, mod_err in ns_errs.items():
                        if mod_path not in blueprints and mod_path not in manifest_errors:
                            manifest_errors[mod_path] = mod_err
                    dedup_shared = tuple(m for m in ns_shared if m not in seen_shared)
                    seen_shared.update(dedup_shared)
                    shared_tiers.append(dedup_shared)
                shared_root_tiers_by_ns[ns_name] = tuple(shared_tiers)

        # Failures observed for this resolution win over ones recorded when ``self`` was built.
        ns_errors = _namespace_load_errors(list(ordered_roots_by_ns), ns_res)
        for ns, err in self._namespace_errors.items():
            if ns in allowed and ns not in ordered_roots_by_ns:
                ns_errors.setdefault(ns, err)

        return type(self)._from_parts(
            configured_roots=primary_roots,
            namespace_roots=ordered_roots_by_ns,
            fallback_roots={},
            blueprints=blueprints,
            manifest_errors=manifest_errors,
            namespace_errors=ns_errors,
            shared_root_tiers_by_ns=shared_root_tiers_by_ns,
            namespace_resolution=ns_res,
        )

    @property
    def blueprints(self) -> Mapping[str, BlueprintEntry]:
        """Returns read-only mapping of ``module_path -> BlueprintEntry``."""
        return self._blueprints

    @property
    def manifest_errors(self) -> Mapping[str, CortexConfigError]:
        """Returns read-only mapping of ``module_path -> CortexConfigError`` for bad manifests."""
        return self._manifest_errors

    @property
    def namespace_errors(self) -> Mapping[str, CortexConfigError]:
        """Returns read-only mapping of ``namespace -> CortexConfigError`` for broken plugins."""
        return self._namespace_errors

    def get_manifest_error(self, module_path: str) -> CortexConfigError | None:
        """Returns the recorded ``CortexConfigError`` if ``module_path``'s manifest failed."""
        return self._manifest_errors.get(module_path)

    def get_namespace_error(self, module_path: str) -> CortexConfigError | None:
        """Returns the recorded namespace entry-point error if ``module_path`` is unresolved."""
        if not module_path or module_path in self._blueprints:
            return None
        ns_prefix = module_path.split(".", 1)[0]
        return self._namespace_errors.get(ns_prefix)

    @property
    def configured_roots(self) -> Mapping[str, pathlib.Path]:
        """Returns read-only mapping of ``namespace -> primary_resolved_root``."""
        return self._configured_roots

    @property
    def namespace_roots(self) -> Mapping[str, tuple[pathlib.Path, ...]]:
        """Returns read-only mapping of ``namespace -> ordered_resolved_roots``."""
        return self._namespace_roots

    @property
    def namespaces(self) -> frozenset[str]:
        """Returns all known namespace names across indexed and snapshotted fallback roots."""
        return frozenset(self._namespace_roots.keys()) | frozenset(self._fallback_roots.keys())

    def get_blueprint(self, module_path: str) -> BlueprintEntry | None:
        """Looks up a discovered blueprint by its dotted ``module_path``."""
        return self._blueprints.get(module_path)

    def get_shared_builder_root_tiers(self, namespace: str) -> tuple[tuple[str, ...], ...]:
        """Returns ordered per-root shared builder module tuples for ``namespace``."""
        if namespace in self._namespace_roots:
            return self._shared_root_tiers_by_ns.get(namespace, ())
        return self._get_fallback_shared_root_tiers(namespace)

    def get_shared_builder_module_tiers(
        self, namespace: str
    ) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """Returns ``(primary_modules, fallback_modules)`` for ``namespace``."""
        if namespace in self._namespace_roots:
            tiers = self._shared_root_tiers_by_ns.get(namespace, ())
            primary = tiers[0] if tiers else ()
            fallback = tuple(m for tier in tiers[1:] for m in tier)
            return primary, fallback
        tiers = self._get_fallback_shared_root_tiers(namespace)
        return (), tuple(m for tier in tiers for m in tier)

    def _get_fallback_shared_root_tiers(self, namespace: str) -> tuple[tuple[str, ...], ...]:
        if namespace in self._namespace_roots:
            return ()
        with self._cache_lock:
            if namespace in self._fallback_shared_cache:
                return self._fallback_shared_cache[namespace]

            seen: set[str] = set()
            tiers: list[tuple[str, ...]] = []
            for root in self._fallback_roots.get(namespace, ()):
                scanned = _scan_shared_builders_only(namespace, root)
                dedup = tuple(m for m in scanned if m not in seen)
                seen.update(dedup)
                tiers.append(dedup)

            result = tuple(tiers)
            self._fallback_shared_cache[namespace] = result
            return result

    def get_shared_builder_modules(self, namespace: str) -> tuple[str, ...]:
        """Returns ordered unique shared builder module FQNs for ``namespace``."""
        return tuple(m for tier in self.get_shared_builder_root_tiers(namespace) for m in tier)

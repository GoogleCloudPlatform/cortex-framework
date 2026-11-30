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

"""Dormant-by-default meta-path finder for local Cortex namespace mounts and overrides.

Single-root built-in namespaces (``cortex``, ``cortex_samples``, ``cortex_v6_compatibility``)
and single-root ``pip``-installed ``cortex.namespaces`` wheels on ``sys.path`` resolve natively
via CPython's PEP-420 ``PathFinder``. ``LocalNamespaceFinder`` remains unmounted and absent from
``sys.meta_path`` unless local git submodules, arbitrary disk directories, local fork overrides,
multi-root namespace overlays, or non-``PathFinder`` custom-subdirectory entry points are active.
"""

from __future__ import annotations

import importlib
import importlib.abc
import importlib.machinery
import importlib.metadata
import importlib.resources.abc
import importlib.resources.readers
import importlib.util
import os
import pathlib
import sys
import threading
import types
from collections.abc import Sequence
from collections.abc import Set as AbstractSet
from typing import Any, ClassVar, Final, Protocol, runtime_checkable

from common.errors import CortexConfigError
from common.utils.id_utils import (
    RESERVED_NAMESPACE_NAMES as RESERVED_NAMESPACE_NAMES,
)
from common.utils.id_utils import (
    is_valid_namespace_name as is_valid_namespace_name,
)
from common.utils.id_utils import (
    sys_path_cache_key,
)
from common.utils.namespace_discovery import (
    _CORE_IMPORTER_NAMES,
    _find_spec_roots_via_pathfinder,
    _is_core_importer_module,
    _roots_match_pathfinder,
    clear_entry_point_discovery_cache,
    get_entry_point_load_errors,
    is_resolving_entry_points,
)
from common.utils.namespace_discovery import (
    ResolvedNamespaces as ResolvedNamespaces,
)
from common.utils.namespace_discovery import (
    coerce_optional_namespace_item as _coerce_optional_namespace_item,
)
from common.utils.namespace_discovery import (
    discover_builtin_namespace_roots as discover_builtin_namespace_roots,
)
from common.utils.namespace_discovery import (
    discover_default_namespace_roots as discover_default_namespace_roots,
)
from common.utils.namespace_discovery import (
    discover_entry_point_namespaces as discover_entry_point_namespaces,
)
from common.utils.namespace_discovery import (
    resolve_configured_namespaces as resolve_configured_namespaces,
)

_CORTEX_SPEC_TAG: Final[object] = object()


def _tag_spec(
    spec: importlib.machinery.ModuleSpec | None,
) -> importlib.machinery.ModuleSpec | None:
    """Marks a ``ModuleSpec`` as originating from ``LocalNamespaceFinder``."""
    if spec is not None:
        spec.loader_state = _CORTEX_SPEC_TAG
    return spec


def _is_under_any_root(
    candidate: str | os.PathLike[str] | None,
    resolved_roots: tuple[pathlib.Path, ...],
) -> bool:
    """Returns True if ``candidate`` resolves equal or relative to ``resolved_roots``."""
    if not candidate or not resolved_roots:
        return False
    raw_str = os.fspath(candidate)
    if raw_str in ("built-in", "frozen", "namespace"):
        return False
    try:
        resolved = pathlib.Path(raw_str).resolve()
    except (OSError, ValueError):
        return False
    return any(resolved == root or resolved.is_relative_to(root) for root in resolved_roots)


def _module_has_namespace_provenance(
    mod: Any,
    provenance_roots: Sequence[pathlib.Path],
) -> bool:
    """Returns True if ``mod`` originated from ``LocalNamespaceFinder`` or ``provenance_roots``."""
    if not isinstance(mod, types.ModuleType):
        return False

    spec = getattr(mod, "__spec__", None)
    if spec is not None and getattr(spec, "loader_state", None) is _CORTEX_SPEC_TAG:
        return True

    resolved_roots = tuple(dict.fromkeys(r.resolve() for r in provenance_roots))
    if not resolved_roots:
        return False

    if _is_under_any_root(getattr(mod, "__file__", None), resolved_roots):
        return True

    if spec is not None:
        if _is_under_any_root(getattr(spec, "origin", None), resolved_roots):
            return True
        sub_locs = getattr(spec, "submodule_search_locations", None)
        if sub_locs is not None:
            raw_sub_locs = getattr(sub_locs, "_path", sub_locs)
            for loc in raw_sub_locs:
                if _is_under_any_root(loc, resolved_roots):
                    return True

    mod_paths = getattr(mod, "__path__", None)
    if mod_paths is not None:
        raw_mod_paths = getattr(mod_paths, "_path", mod_paths)
        for loc in raw_mod_paths:
            if _is_under_any_root(loc, resolved_roots):
                return True

    return False


def _is_standard_pathfinder_module(mod: Any) -> bool:
    """Returns True if ``mod`` carries a standard ``FileLoader`` or ``NamespaceLoader`` spec."""
    if not isinstance(mod, types.ModuleType):
        return False
    spec = getattr(mod, "__spec__", None)
    if spec is None:
        return False
    loader = getattr(spec, "loader", None)
    return (
        isinstance(loader, (importlib.abc.FileLoader, importlib.machinery.NamespaceLoader))
        or getattr(spec, "origin", None) == "namespace"
    )


@runtime_checkable
class _NamespaceLike(Protocol):
    name: str
    path: str | None


class _StaticNamespaceResourceReader(importlib.resources.abc.TraversableResources):
    """``TraversableResources`` reader over static multi-portion namespace directories."""

    def __init__(
        self,
        paths: Sequence[str],
        fallback_sentinel: pathlib.Path | None = None,
    ) -> None:
        self._paths = tuple(dict.fromkeys(paths))
        self._fallback_sentinel = fallback_sentinel

    def files(self) -> importlib.resources.abc.Traversable:
        existing = [p for raw in self._paths if (p := pathlib.Path(raw)).is_dir()]
        if len(existing) == 1:
            return existing[0]
        if len(existing) > 1:
            return importlib.resources.readers.MultiplexedPath(*existing)
        if self._paths:
            return pathlib.Path(self._paths[0])
        if self._fallback_sentinel is not None:
            return self._fallback_sentinel
        return pathlib.Path("/__cortex_nonexistent_namespace_root__")


class _StaticNamespaceLoader(importlib.abc.Loader):
    """Namespace package loader stopping ``sys.meta_path`` fallback for local overrides."""

    def __init__(
        self,
        paths: Sequence[str],
        fallback_sentinel: pathlib.Path | None = None,
    ) -> None:
        self._paths = list(paths)
        self._fallback_sentinel = fallback_sentinel

    def create_module(self, spec: importlib.machinery.ModuleSpec) -> types.ModuleType | None:
        del spec
        return None

    def exec_module(self, module: types.ModuleType) -> None:
        if not hasattr(module, "__path__"):
            module.__path__ = list(self._paths)

    def get_resource_reader(self, fullname: str) -> importlib.resources.abc.TraversableResources:
        mod = sys.modules.get(fullname)
        mod_paths = getattr(mod, "__path__", None) if mod is not None else None
        active_paths = list(mod_paths) if mod_paths is not None else list(self._paths)
        return _StaticNamespaceResourceReader(
            active_paths,
            fallback_sentinel=self._fallback_sentinel,
        )


class _MultiRootSourceFileLoader(importlib.machinery.SourceFileLoader):
    """``SourceFileLoader`` exposing multi-portion ``__path__`` via ``TraversableResources``."""

    def __init__(self, fullname: str, path: str, search_paths: Sequence[str]) -> None:
        super().__init__(fullname, path)
        self._search_paths = tuple(dict.fromkeys(search_paths))

    def get_resource_reader(  # type: ignore[override]
        self, fullname: str | None = None
    ) -> importlib.resources.abc.TraversableResources:
        target_name = fullname or self.name
        mod = sys.modules.get(target_name)
        mod_paths = getattr(mod, "__path__", None) if mod is not None else None
        active_paths = list(mod_paths) if mod_paths is not None else list(self._search_paths)
        return _StaticNamespaceResourceReader(active_paths)


class LocalNamespaceFinder(importlib.abc.MetaPathFinder):
    """Dormant-by-default meta-path finder for local submodules and fork overrides.

    Absent from ``sys.meta_path`` whenever ``_mounted`` is empty. ``find_spec()`` is strictly
    pure and read-only over ``_mounted`` with zero ``entry_points()`` queries and zero
    ``sys.modules`` mutations.
    """

    _lock: ClassVar[threading.RLock] = threading.RLock()
    _singleton: ClassVar[LocalNamespaceFinder | None] = None
    _configured_overrides: ClassVar[dict[str, tuple[pathlib.Path, ...]]] = {}
    _allowed_namespaces: ClassVar[frozenset[str] | None] = None
    _effective_roots: ClassVar[dict[str, tuple[pathlib.Path, ...]] | None] = None
    _mounted: ClassVar[dict[str, tuple[pathlib.Path, ...]]] = {}
    _synced_env_key: ClassVar[tuple[tuple[str, ...], Any] | None] = None
    _reconcile_epoch: ClassVar[int] = 0

    @staticmethod
    def _resolve_segment(
        parent_dirs: Sequence[pathlib.Path],
        segment: str,
    ) -> tuple[list[pathlib.Path], pathlib.Path | None, pathlib.Path | None]:
        """Resolves ``segment`` across ordered ``parent_dirs`` in strict priority order."""
        pkg_dirs: list[pathlib.Path] = []
        first_init_py: pathlib.Path | None = None
        leaf_py = f"{segment}.py"

        for parent_dir in parent_dirs:
            pkg_dir = parent_dir / segment
            has_dir = pkg_dir.is_dir()
            init_py = pkg_dir / "__init__.py"
            has_init = has_dir and init_py.is_file()
            mod_py = parent_dir / leaf_py
            has_mod = mod_py.is_file()

            if has_init:
                pkg_dirs.append(pkg_dir)
                if first_init_py is None:
                    first_init_py = init_py
            elif has_mod:
                if not pkg_dirs:
                    return [], None, mod_py
                break
            elif has_dir:
                pkg_dirs.append(pkg_dir)

        return pkg_dirs, first_init_py, None

    def _resolve_spec_from_roots(
        self,
        fullname: str,
        roots: Sequence[pathlib.Path],
        parts: tuple[str, ...],
    ) -> importlib.machinery.ModuleSpec | None:
        if not parts:
            top_pkg_dirs = [str(r) for r in roots if r.is_dir()]
            for r in roots:
                init_py = r / "__init__.py"
                if r.is_dir() and init_py.is_file():
                    loader = _MultiRootSourceFileLoader(fullname, str(init_py), top_pkg_dirs)
                    return _tag_spec(
                        importlib.util.spec_from_file_location(
                            fullname,
                            init_py,
                            loader=loader,
                            submodule_search_locations=top_pkg_dirs,
                        )
                    )
            spec = importlib.machinery.ModuleSpec(
                fullname,
                loader=_StaticNamespaceLoader(
                    top_pkg_dirs,
                    fallback_sentinel=roots[0] if roots else None,
                ),
                is_package=True,
            )
            spec.submodule_search_locations = top_pkg_dirs
            return _tag_spec(spec)

        search_dirs = [r for r in roots if r.is_dir()]
        for ancestor_seg in parts[:-1]:
            search_dirs, _, ancestor_mod = self._resolve_segment(search_dirs, ancestor_seg)
            if ancestor_mod is not None or not search_dirs:
                return None

        pkg_paths, first_init_py, plain_mod_py = self._resolve_segment(search_dirs, parts[-1])
        if plain_mod_py is not None:
            return _tag_spec(importlib.util.spec_from_file_location(fullname, plain_mod_py))

        pkg_dirs = [str(d) for d in pkg_paths]
        if first_init_py is not None:
            loader = _MultiRootSourceFileLoader(fullname, str(first_init_py), pkg_dirs)
            return _tag_spec(
                importlib.util.spec_from_file_location(
                    fullname,
                    first_init_py,
                    loader=loader,
                    submodule_search_locations=pkg_dirs,
                )
            )

        if pkg_dirs:
            spec = importlib.machinery.ModuleSpec(
                fullname,
                loader=_StaticNamespaceLoader(pkg_dirs),
                is_package=True,
            )
            spec.submodule_search_locations = pkg_dirs
            return _tag_spec(spec)

        return None

    def find_spec(
        self,
        fullname: str,
        path: Sequence[str] | None = None,
        target: types.ModuleType | None = None,
    ) -> importlib.machinery.ModuleSpec | None:
        """Pure, read-only spec lookup strictly over ``self._mounted``."""
        del path, target
        root_ns, _, rest = fullname.partition(".")
        roots = self._mounted.get(root_ns)
        if roots is None:
            return None

        parts: tuple[str, ...]
        if rest:
            parts = tuple(rest.split("."))
            if any(not p or not p.isidentifier() for p in parts):
                return None
        else:
            parts = ()

        return self._resolve_spec_from_roots(fullname, roots, parts)

    @classmethod
    def _sync_meta_path_locked(cls) -> None:
        """Installs the singleton when ``_mounted`` is non-empty; removes it when empty."""
        if not cls._mounted:
            if cls._singleton is not None:
                while cls._singleton in sys.meta_path:
                    sys.meta_path.remove(cls._singleton)
            return

        if cls._singleton is None:
            cls._singleton = cls()

        finder = cls._singleton
        target_index = 0
        for idx, existing in enumerate(sys.meta_path):
            name = getattr(existing, "__name__", type(existing).__name__)
            if name in _CORE_IMPORTER_NAMES:
                target_index = idx + 1
            else:
                break

        try:
            current_index = sys.meta_path.index(finder)
        except ValueError:
            sys.meta_path.insert(target_index, finder)
        else:
            if current_index != target_index:
                sys.meta_path.pop(current_index)
                insert_at = 0
                for idx, existing in enumerate(sys.meta_path):
                    name = getattr(existing, "__name__", type(existing).__name__)
                    if name in _CORE_IMPORTER_NAMES:
                        insert_at = idx + 1
                    else:
                        break
                sys.meta_path.insert(insert_at, finder)

    @staticmethod
    def _current_env_key() -> tuple[tuple[str, ...], Any]:
        return (sys_path_cache_key(), importlib.metadata.entry_points)

    @classmethod
    def _sync_locked(
        cls,
        new_overrides: dict[str, tuple[pathlib.Path, ...]] | None = None,
        *,
        update_allowed_namespaces: bool = False,
        allowed_namespaces: frozenset[str] | None = None,
    ) -> None:
        if new_overrides is not None:
            cls._configured_overrides = dict(new_overrides)
        prev_allowed = cls._allowed_namespaces
        if update_allowed_namespaces:
            cls._allowed_namespaces = allowed_namespaces

        active_overrides = (
            {
                ns: roots
                for ns, roots in cls._configured_overrides.items()
                if ns in cls._allowed_namespaces
            }
            if cls._allowed_namespaces is not None
            else cls._configured_overrides
        )
        # Under a strict allowlist, overridden namespaces never consult their entry point (an
        # override replaces the default roots), so a broken plugin can be bypassed with 'path'.
        ep_only = (
            cls._allowed_namespaces - active_overrides.keys()
            if cls._allowed_namespaces is not None
            else None
        )
        builtin_map = discover_builtin_namespace_roots()
        ep_map = discover_entry_point_namespaces(only_namespaces=ep_only)
        defaults: dict[str, tuple[pathlib.Path, ...]] = {}
        for ns_name in dict.fromkeys((*builtin_map.keys(), *ep_map.keys())):
            combined = tuple(
                dict.fromkeys((*builtin_map.get(ns_name, ()), *ep_map.get(ns_name, ())))
            )
            if combined:
                defaults[ns_name] = combined
        next_effective: dict[str, tuple[pathlib.Path, ...]] = {
            **defaults,
            **active_overrides,
        }

        if cls._effective_roots is not None:
            prev_effective = cls._effective_roots
        else:
            prev_effective = {
                ns: pf for ns in next_effective if (pf := _find_spec_roots_via_pathfinder(ns))
            }

        desired_mounted = {
            ns: roots
            for ns, roots in next_effective.items()
            if (cls._allowed_namespaces is None or ns in cls._allowed_namespaces)
            and not _roots_match_pathfinder(ns, roots)
        }
        old_mounted = dict(cls._mounted)
        all_ns = set(prev_effective) | set(next_effective) | set(old_mounted) | set(desired_mounted)
        changed = {
            ns
            for ns in all_ns
            if prev_effective.get(ns) != next_effective.get(ns)
            or old_mounted.get(ns) != desired_mounted.get(ns)
        }

        pf_cache: dict[str, tuple[pathlib.Path, ...]] = {
            ns: _find_spec_roots_via_pathfinder(ns) for ns in changed
        }

        cls._effective_roots = next_effective
        cls._mounted = desired_mounted
        cls._synced_env_key = None if is_resolving_entry_points() else cls._current_env_key()
        cls._sync_meta_path_locked()

        if changed or prev_allowed != cls._allowed_namespaces:
            cls._reconcile_epoch += 1
        if changed:
            to_evict: list[str] = []
            for mod_key, mod_obj in list(sys.modules.items()):
                root_pkg, _, _ = mod_key.partition(".")
                if root_pkg in changed:
                    provenance_roots = (
                        *old_mounted.get(root_pkg, ()),
                        *prev_effective.get(root_pkg, ()),
                        *next_effective.get(root_pkg, ()),
                        *pf_cache[root_pkg],
                    )
                    if _module_has_namespace_provenance(mod_obj, provenance_roots) or (
                        root_pkg in desired_mounted and _is_standard_pathfinder_module(mod_obj)
                    ):
                        to_evict.append(mod_key)
            for mod_key in to_evict:
                sys.modules.pop(mod_key, None)
            importlib.invalidate_caches()
        elif old_mounted != desired_mounted:
            importlib.invalidate_caches()

    @classmethod
    def reconcile(
        cls,
        configured_namespaces: Sequence[tuple[str, pathlib.Path | str | None] | Any] | None = None,
        *,
        config_dir: pathlib.Path | None = None,
        allowed_namespaces: AbstractSet[str] | None = None,
        clear_cache: bool = False,
    ) -> dict[str, tuple[pathlib.Path, ...]]:
        """Reconciles configured local namespace overrides against workspace defaults.

        Only a namespace with at least one explicit path becomes an override; path-less
        entries of such a namespace contribute its installed roots at their position. A
        namespace listed only without a path is not an override: it keeps resolving through
        default discovery (subject to ``allowed_namespaces``), so later environment changes
        and entry-point load failures still apply to it.

        When ``clear_cache`` is ``True``, invalidates cached entry-point discovery state prior
        to syncing (per-pass callers using ``resolve_configured_namespaces`` already clear once
        and leave ``clear_cache=False``).
        """
        with cls._lock:
            if clear_cache:
                clear_entry_point_discovery_cache()
            eff_allowed: frozenset[str] | None = (
                frozenset(allowed_namespaces) if allowed_namespaces is not None else None
            )
            explicit_by_ns: dict[str, list[pathlib.Path]] = {}
            defaults_cache: dict[str, tuple[pathlib.Path, ...]] | None = None
            if configured_namespaces:
                coerced_items = [
                    _coerce_optional_namespace_item(item, config_dir)
                    for item in configured_namespaces
                ]
                overridden_names = frozenset(
                    ns_name
                    for ns_name, resolved_root, _ in coerced_items
                    if resolved_root is not None
                )
                # Installed roots are only needed where a path-less entry sits next to an
                # explicit path for the same namespace (override first, installed fallback).
                pathless_names = frozenset(
                    ns_name
                    for ns_name, resolved_root, _ in coerced_items
                    if resolved_root is None and ns_name in overridden_names
                )
                for ns_name, resolved_root, _ in coerced_items:
                    if not is_valid_namespace_name(ns_name) or _is_core_importer_module(ns_name):
                        raise CortexConfigError(
                            f"Invalid or reserved namespace name {ns_name!r}.",
                            hint=(
                                "Namespace names must be valid non-keyword Python identifiers "
                                "and cannot collide with Python standard library, installed "
                                "third-party packages, or reserved Cortex packages "
                                "('common', 'tools', 'data_modules', 'dataform_includes', 'tests')."
                            ),
                        )
                    if ns_name not in overridden_names:
                        continue
                    if resolved_root is None:
                        if defaults_cache is None:
                            only_ns = (
                                pathless_names & eff_allowed
                                if eff_allowed is not None
                                else pathless_names
                            )
                            defaults_cache = discover_default_namespace_roots(
                                only_namespaces=only_ns
                            )
                        explicit_by_ns.setdefault(ns_name, []).extend(
                            defaults_cache.get(ns_name, ())
                        )
                    else:
                        explicit_by_ns.setdefault(ns_name, []).append(resolved_root)

            explicit: dict[str, tuple[pathlib.Path, ...]] = {
                ns_name: deduped
                for ns_name, custom_roots in explicit_by_ns.items()
                if (deduped := tuple(dict.fromkeys(custom_roots)))
            }
            cls._sync_locked(
                new_overrides=explicit,
                update_allowed_namespaces=True,
                allowed_namespaces=eff_allowed,
            )
            return dict(cls._mounted)

    @classmethod
    def reconcile_and_get_effective_roots(
        cls,
        configured_namespaces: Sequence[tuple[str, pathlib.Path | str | None] | Any] | None = None,
        *,
        config_dir: pathlib.Path | None = None,
        allowed_namespaces: AbstractSet[str] | None = None,
        clear_cache: bool = False,
    ) -> dict[str, tuple[pathlib.Path, ...]]:
        """Reconciles ``configured_namespaces`` once and returns ``_effective_roots``."""
        with cls._lock:
            cls.reconcile(
                configured_namespaces,
                config_dir=config_dir,
                allowed_namespaces=allowed_namespaces,
                clear_cache=clear_cache,
            )
            return cls._visible_effective_roots_locked()

    @classmethod
    def get_reconcile_epoch(cls) -> int:
        """Returns a counter that increases when a sync changes mounts or the allowlist."""
        return cls._reconcile_epoch

    @classmethod
    def _visible_effective_roots_locked(cls) -> dict[str, tuple[pathlib.Path, ...]]:
        """Returns effective roots restricted to the active allowlist, if any."""
        roots = cls._effective_roots or {}
        if cls._allowed_namespaces is None:
            return dict(roots)
        return {ns: r for ns, r in roots.items() if ns in cls._allowed_namespaces}

    @classmethod
    def ensure_synced(cls) -> None:
        """Lazily syncs namespace roots when ``sys.path`` or entry points change."""
        if cls._effective_roots is not None and cls._synced_env_key == cls._current_env_key():
            return
        with cls._lock:
            if cls._effective_roots is not None and cls._synced_env_key == cls._current_env_key():
                return
            cls._sync_locked(new_overrides=None)

    @classmethod
    def get_effective_roots(cls) -> dict[str, tuple[pathlib.Path, ...]]:
        """Returns ordered active physical roots per namespace across overrides and defaults.

        When a strict allowlist is active, only allowed namespaces are returned.
        """
        cls.ensure_synced()
        with cls._lock:
            return cls._visible_effective_roots_locked()

    @classmethod
    def get_active_namespaces(cls) -> frozenset[str]:
        """Returns all active namespace names across overrides, built-ins, and entry points."""
        cls.ensure_synced()
        keys = frozenset((cls._effective_roots or {}).keys())
        if cls._allowed_namespaces is not None:
            return keys & cls._allowed_namespaces
        return keys

    @classmethod
    def has_active_overrides(cls) -> bool:
        """Returns True if configured overrides, allowlists, active mounts, or stale env exist."""
        return (
            bool(cls._configured_overrides)
            or cls._allowed_namespaces is not None
            or bool(cls._mounted)
            or bool(get_entry_point_load_errors())
            or (cls._synced_env_key is not None and cls._synced_env_key != cls._current_env_key())
        )

    @classmethod
    def is_mounted(cls, namespace: str) -> bool:
        """Returns whether ``namespace`` is currently mounted on ``LocalNamespaceFinder``."""
        return namespace in cls._mounted

    @classmethod
    def get_roots(cls, namespace: str) -> tuple[pathlib.Path, ...]:
        """Returns the ordered physical roots mounted for ``namespace`` (or ``()``)."""
        return cls._mounted.get(namespace, ())

    @classmethod
    def get_mounted_namespaces(cls) -> frozenset[str]:
        """Returns all currently mounted namespace names."""
        return frozenset(cls._mounted.keys())


def reconcile(
    configured_namespaces: Sequence[tuple[str, pathlib.Path | str | None] | Any] | None = None,
    *,
    config_dir: pathlib.Path | None = None,
    allowed_namespaces: AbstractSet[str] | None = None,
    clear_cache: bool = False,
) -> dict[str, tuple[pathlib.Path, ...]]:
    """Reconciles ``LocalNamespaceFinder`` mounts against ``configured_namespaces``."""
    return LocalNamespaceFinder.reconcile(
        configured_namespaces,
        config_dir=config_dir,
        allowed_namespaces=allowed_namespaces,
        clear_cache=clear_cache,
    )


def is_mounted(namespace: str) -> bool:
    """Returns whether ``namespace`` is currently mounted on ``LocalNamespaceFinder``."""
    return LocalNamespaceFinder.is_mounted(namespace)


def get_roots(namespace: str) -> tuple[pathlib.Path, ...]:
    """Returns the ordered filesystem roots currently mounted for ``namespace``."""
    return LocalNamespaceFinder.get_roots(namespace)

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

"""Stateless discovery helpers for built-in and entry-point Cortex namespaces."""

from __future__ import annotations

import dataclasses
import importlib.machinery
import importlib.metadata
import logging
import os
import pathlib
import threading
from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from typing import Any, Final

from common.utils.id_utils import (
    BUILTIN_CORTEX_NAMESPACES,
    _cached_namespace_entry_points,
    clear_id_utils_caches,
    is_valid_namespace_name,
    sys_path_cache_key,
)
from common.utils.id_utils import (
    _is_core_importer_module as _is_core_importer_module,
)

logger = logging.getLogger(__name__)

_CORE_IMPORTER_NAMES: Final[frozenset[str]] = frozenset({"BuiltinImporter", "FrozenImporter"})

_ep_cache_lock = threading.RLock()
_ep_cache_key: tuple[tuple[str, ...], Any] | None = None
_ep_cache_value: dict[str, tuple[pathlib.Path, ...]] = {}
_ep_cached_load_errors: dict[str, str] = {}
_last_ep_load_errors: dict[str, str] = {}
_resolving_eps: set[tuple[str, str]] = set()


def clear_entry_point_discovery_cache() -> None:
    """Clears cached ``cortex.namespaces`` and ``cortex.builders`` entry-point discovery results."""
    global _ep_cache_key, _ep_cache_value, _ep_cached_load_errors
    with _ep_cache_lock:
        _ep_cache_key = None
        _ep_cache_value = {}
        _ep_cached_load_errors = {}
        _last_ep_load_errors.clear()
        clear_id_utils_caches()


def is_resolving_entry_points() -> bool:
    """Returns True while a ``cortex.namespaces`` entry point ``ep.load()`` is in progress."""
    with _ep_cache_lock:
        return bool(_resolving_eps)


def get_entry_point_load_errors() -> dict[str, str]:
    """Returns ``{ns_name: error_detail}`` strictly from the latest entry-point discovery call."""
    with _ep_cache_lock:
        return dict(_last_ep_load_errors)


def _shipped_builtin_dir(ns_name: str) -> pathlib.Path | None:
    """Returns the co-located shipped directory for ``ns_name``, if present on disk."""
    base = pathlib.Path(__file__).resolve().parents[2]
    repo_candidate = base / "data_modules" / ns_name
    if repo_candidate.is_dir():
        return repo_candidate.resolve()
    wheel_candidate = base / ns_name
    if wheel_candidate.is_dir():
        return wheel_candidate.resolve()
    return None


def _find_spec_roots_via_pathfinder(module_name: str) -> tuple[pathlib.Path, ...]:
    """Resolves package search roots strictly via ``PathFinder`` without executing module code."""
    segments = module_name.split(".")
    if not segments or any(not seg.isidentifier() for seg in segments):
        return ()

    search_path: Sequence[str] | None = None
    spec: importlib.machinery.ModuleSpec | None = None
    for idx, segment in enumerate(segments):
        # Pass unqualified ``segment`` with narrowed ``search_path`` so CPython's
        # ``_NamespacePath.__init__`` never indexes ``sys.modules[parent]`` on unimported prefixes.
        spec = importlib.machinery.PathFinder.find_spec(segment, search_path)
        if spec is None or spec.submodule_search_locations is None:
            return ()
        raw_sub_locs = getattr(
            spec.submodule_search_locations, "_path", spec.submodule_search_locations
        )
        if idx < len(segments) - 1:
            search_path = list(raw_sub_locs)

    if spec is None or spec.submodule_search_locations is None:
        return ()
    final_locs = getattr(spec.submodule_search_locations, "_path", spec.submodule_search_locations)
    roots = [p for loc in final_locs if (p := pathlib.Path(loc).resolve()).is_dir()]
    return tuple(dict.fromkeys(roots))


def discover_builtin_namespace_roots() -> dict[str, tuple[pathlib.Path, ...]]:
    """Returns co-located shipped directories for built-in Cortex namespaces.

    "Built-in" is the shipped set (``BUILTIN_CORTEX_NAMESPACES``) in every layout. A user
    namespace that sits next to the shipped ones under ``src/data_modules`` in a source
    checkout is a local namespace and must be registered with a ``path``, exactly as it
    would be against a wheel install.
    """
    return {
        ns_name: (shipped_dir,)
        for ns_name in sorted(BUILTIN_CORTEX_NAMESPACES)
        if is_valid_namespace_name(ns_name)
        and (shipped_dir := _shipped_builtin_dir(ns_name)) is not None
    }


def _filter_existing_ep_dirs(
    ep: importlib.metadata.EntryPoint,
    candidates: Sequence[str | os.PathLike[str]],
) -> tuple[pathlib.Path, ...]:
    """Resolves ``candidates`` and retains only existing directories, warning on invalid paths."""
    valid_dirs: list[pathlib.Path] = []
    for raw in candidates:
        resolved = pathlib.Path(raw).resolve()
        if resolved.is_dir():
            valid_dirs.append(resolved)
        else:
            logger.warning(
                "Skipping non-directory path %r exported by 'cortex.namespaces' "
                "entry point %r (%s).",
                str(resolved),
                ep.name,
                getattr(ep, "value", ""),
            )
    return tuple(dict.fromkeys(valid_dirs))


def _resolve_entry_point_roots(
    ep: importlib.metadata.EntryPoint,
) -> tuple[pathlib.Path, ...]:
    """Resolves filesystem package roots exported by a ``cortex.namespaces`` entry point."""
    raw_value = getattr(ep, "value", None)
    if isinstance(raw_value, str) and ":" not in raw_value:
        pkg_name = raw_value.strip()
        if not pkg_name or any(not seg.isidentifier() for seg in pkg_name.split(".")):
            return ()
        pf_roots = _find_spec_roots_via_pathfinder(pkg_name)
        if not pf_roots and pkg_name in BUILTIN_CORTEX_NAMESPACES:
            shipped = _shipped_builtin_dir(pkg_name)
            return (shipped,) if shipped is not None else ()
        return pf_roots

    loaded = ep.load()
    if callable(loaded) and not isinstance(loaded, type):
        loaded = loaded()

    if isinstance(loaded, (str, os.PathLike)):
        return _filter_existing_ep_dirs(ep, (loaded,))

    if isinstance(loaded, Sequence) and not isinstance(loaded, (bytes, bytearray)):
        seq_items = [item for item in loaded if isinstance(item, (str, os.PathLike))]
        if seq_items:
            return _filter_existing_ep_dirs(ep, seq_items)

    mod_paths = getattr(loaded, "__path__", None)
    if mod_paths:
        path_items = [p for p in mod_paths if isinstance(p, (str, os.PathLike))]
        if path_items:
            return _filter_existing_ep_dirs(ep, path_items)

    return ()


def discover_known_installed_namespaces() -> frozenset[str]:
    """Returns all shipped built-in and declared ``cortex.namespaces`` entry-point names."""
    ep_names = {
        ep.name
        for ep in _cached_namespace_entry_points()
        if is_valid_namespace_name(ep.name) and not _is_core_importer_module(ep.name)
    }
    return BUILTIN_CORTEX_NAMESPACES | frozenset(ep_names)


def is_known_installed_namespace(ns_name: str) -> bool:
    """Returns True if ``ns_name`` is a shipped built-in or declared ``cortex.namespaces`` EP."""
    return ns_name in discover_known_installed_namespaces()


def discover_entry_point_namespaces(
    only_namespaces: AbstractSet[str] | None = None,
) -> dict[str, tuple[pathlib.Path, ...]]:
    """Discovers namespace roots advertised via ``cortex.namespaces`` entry points.

    Cached per ``(sys_path_cache_key(), importlib.metadata.entry_points)`` when unfiltered so
    repeated queries within a single validation or build pass do not rescan ``.dist-info``
    directories, while guarding against re-entrant ``ep.load()`` cycles. When ``only_namespaces``
    is provided, unlisted entry points are skipped prior to ``ep.load()`` without poisoning the
    unfiltered cache. ``get_entry_point_load_errors()`` reflects strictly the latest discovery
    call without mixing keys across scans.
    """
    global _ep_cache_key, _ep_cache_value, _ep_cached_load_errors
    if only_namespaces is not None and not only_namespaces:
        with _ep_cache_lock:
            _last_ep_load_errors.clear()
        return {}

    sys_path_snapshot = sys_path_cache_key()
    ep_callable = importlib.metadata.entry_points

    with _ep_cache_lock:
        cached_key = _ep_cache_key
        if (
            cached_key is not None
            and cached_key[0] == sys_path_snapshot
            and cached_key[1] is ep_callable
        ):
            if only_namespaces is None:
                _last_ep_load_errors.clear()
                _last_ep_load_errors.update(_ep_cached_load_errors)
                return dict(_ep_cache_value)
            _last_ep_load_errors.clear()
            _last_ep_load_errors.update(
                {
                    ns_key: err
                    for ns_key, err in _ep_cached_load_errors.items()
                    if ns_key in only_namespaces
                }
            )
            return {
                ns_key: roots
                for ns_key, roots in _ep_cache_value.items()
                if ns_key in only_namespaces
            }

        discovered: dict[str, list[pathlib.Path]] = {}
        exc_errors: dict[str, list[str]] = {}
        empty_errors: dict[str, list[str]] = {}
        raw_eps = _cached_namespace_entry_points()
        for ep in raw_eps:
            ns_name = ep.name
            if only_namespaces is not None and ns_name not in only_namespaces:
                continue
            ep_token = (ns_name, getattr(ep, "value", ""))
            if ep_token in _resolving_eps:
                continue
            if not is_valid_namespace_name(ns_name) or _is_core_importer_module(ns_name):
                logger.warning(
                    "Skipping invalid or reserved 'cortex.namespaces' entry point %r.",
                    ns_name,
                )
                continue
            _resolving_eps.add(ep_token)
            try:
                roots = _resolve_entry_point_roots(ep)
            except Exception as exc:
                err_detail = f"Entry point {ns_name!r} ({ep.value}) failed to load: {exc}"
                exc_errors.setdefault(ns_name, []).append(err_detail)
                logger.warning(
                    "Failed to load 'cortex.namespaces' entry point %r (%s): %s",
                    ns_name,
                    ep.value,
                    exc,
                )
                continue
            finally:
                _resolving_eps.discard(ep_token)
            if roots:
                discovered.setdefault(ns_name, []).extend(roots)
            else:
                err_detail = (
                    f"Entry point {ns_name!r} ({ep.value}) did not resolve to any existing "
                    "package directory"
                )
                empty_errors.setdefault(ns_name, []).append(err_detail)
                logger.warning(
                    "'cortex.namespaces' entry point %r (%s) did not resolve to any existing "
                    "package directory.",
                    ns_name,
                    ep.value,
                )

        load_errors: dict[str, str] = {}
        for ns_name in dict.fromkeys((*exc_errors.keys(), *empty_errors.keys())):
            parts = list(exc_errors.get(ns_name, ()))
            if ns_name not in discovered:
                parts.extend(empty_errors.get(ns_name, ()))
            if parts:
                load_errors[ns_name] = "; ".join(parts)

        resolved_map = {
            ns_name: tuple(dict.fromkeys(paths)) for ns_name, paths in discovered.items()
        }
        _last_ep_load_errors.clear()
        _last_ep_load_errors.update(load_errors)
        if not _resolving_eps and only_namespaces is None:
            _ep_cache_key = (sys_path_snapshot, ep_callable)
            _ep_cache_value = resolved_map
            _ep_cached_load_errors = dict(load_errors)
        return dict(resolved_map)


def discover_default_namespace_roots(
    only_namespaces: AbstractSet[str] | None = None,
) -> dict[str, tuple[pathlib.Path, ...]]:
    """Returns merged built-in and ``cortex.namespaces`` entry-point roots in priority order."""
    if only_namespaces is not None and not only_namespaces:
        with _ep_cache_lock:
            _last_ep_load_errors.clear()
        return {}
    builtin_map = discover_builtin_namespace_roots()
    if only_namespaces is not None:
        builtin_map = {ns: roots for ns, roots in builtin_map.items() if ns in only_namespaces}
    ep_map = discover_entry_point_namespaces(only_namespaces=only_namespaces)
    merged: dict[str, tuple[pathlib.Path, ...]] = {}
    for ns_name in dict.fromkeys((*builtin_map.keys(), *ep_map.keys())):
        combined = tuple(dict.fromkeys((*builtin_map.get(ns_name, ()), *ep_map.get(ns_name, ()))))
        if combined:
            merged[ns_name] = combined
    return merged


def _roots_match_pathfinder(
    ns_name: str,
    desired_roots: Sequence[pathlib.Path],
) -> bool:
    """Returns True if CPython's ``PathFinder`` already serves single-root ``desired_roots``."""
    expected = tuple(dict.fromkeys(r.resolve() for r in desired_roots))
    if not expected:
        return True
    if len(expected) != 1:
        return False
    if not expected[0].is_dir():
        return False

    spec = importlib.machinery.PathFinder.find_spec(ns_name)
    if spec is None or spec.submodule_search_locations is None:
        return False

    raw_pf_locs = getattr(spec.submodule_search_locations, "_path", spec.submodule_search_locations)
    pf_roots = tuple(dict.fromkeys(pathlib.Path(loc).resolve() for loc in raw_pf_locs))
    return pf_roots == expected


def is_legacy_builtin_namespace_entry(
    ns_name: str,
    raw_path: str | os.PathLike[str],
) -> bool:
    """Returns True iff ``(ns_name, raw_path)`` matches legacy 7.0 ``data_modules/<ns>``."""
    if ns_name not in BUILTIN_CORTEX_NAMESPACES:
        return False
    normalized = str(raw_path).replace("\\", "/")
    parts = pathlib.PurePosixPath(normalized).parts
    return len(parts) >= 2 and parts[-2:] == ("data_modules", ns_name)


def coerce_optional_namespace_item(
    item: tuple[str, pathlib.Path | str | None] | Any,
    config_dir: pathlib.Path | None,
) -> tuple[str, pathlib.Path | None, Any]:
    """Normalizes a configured namespace item into ``(name, resolved_path_or_none, raw_path)``."""
    if isinstance(item, tuple):
        name, raw_path = item
        if raw_path is None:
            return str(name), None, None
        p = pathlib.Path(raw_path)
        if not p.is_absolute() and config_dir is not None:
            p = config_dir / p
        return str(name), p.resolve(), raw_path

    if isinstance(item, Mapping):
        name = str(item["name"])
        raw_path = item.get("path")
        if raw_path is None:
            return name, None, None
        p = pathlib.Path(raw_path)
        if not p.is_absolute() and config_dir is not None:
            p = config_dir / p
        return name, p.resolve(), raw_path

    ns_obj: Any = item
    name = str(ns_obj.name)
    raw_path = getattr(ns_obj, "path", None)
    if raw_path is None:
        return name, None, None
    resolve_fn = getattr(ns_obj, "resolve_path", None)
    if callable(resolve_fn) and config_dir is not None:
        resolved = resolve_fn(config_dir)
        if resolved is None:
            return name, None, None
        return name, pathlib.Path(resolved).resolve(), raw_path

    raw = pathlib.Path(raw_path)
    if not raw.is_absolute() and config_dir is not None:
        raw = config_dir / raw
    return name, raw.resolve(), raw_path


def coerce_namespace_item(
    item: tuple[str, pathlib.Path | str] | Any,
    config_dir: pathlib.Path | None,
) -> tuple[str, pathlib.Path]:
    """Normalizes a configured namespace item with an explicit path into ``(name, path)``."""
    name, resolved, _ = coerce_optional_namespace_item(item, config_dir)
    if resolved is None:
        raise ValueError(f"Namespace item {name!r} omits 'path'.")
    return name, resolved


@dataclasses.dataclass(frozen=True, slots=True)
class ResolvedNamespaces:
    """Single-pass resolution result for configured ``data.namespaces`` entries.

    Every configured entry resolves in one of two ways, and consumers must not confuse them:

    * *installed*: the entry has no usable ``path`` and resolves from the installed package
      (shipped directory plus ``cortex.namespaces`` entry points). Such a namespace keeps
      following package discovery and its entry-point load failures are reported.
    * *overridden*: the entry pins explicit roots (a local ``path``, or roots an injected
      catalog itself pinned). A namespace with only overridden entries never consults its
      entry point.

    A namespace listed with both kinds of entries (override first, installed fallback) is in
    both sets. Instances built without these sets treat every active root as an override.
    """

    active_roots: tuple[tuple[str, pathlib.Path], ...]
    errors: tuple[str, ...]
    legacy_warnings: tuple[str, ...]
    legacy_roots: tuple[tuple[str, pathlib.Path], ...] = ()
    strict_allowlist: bool = False
    allowed_namespaces: frozenset[str] = frozenset()
    installed_namespaces: frozenset[str] = frozenset()
    overridden_namespaces: frozenset[str] = frozenset()
    entry_point_errors: tuple[tuple[str, str], ...] = ()

    @property
    def pinned_namespaces(self) -> frozenset[str]:
        """Namespaces that resolve only from explicit roots and never consult their entry point."""
        active_names = {ns_name for ns_name, _ in self.active_roots}
        return frozenset((active_names | self.overridden_namespaces) - self.installed_namespaces)

    def finder_namespaces(self) -> tuple[tuple[str, pathlib.Path | None], ...]:
        """Returns the entries to hand to ``LocalNamespaceFinder.reconcile``.

        Namespaces resolved purely from the installed package are passed without a path, so
        the finder keeps treating them as defaults rather than recording them as overrides.
        """
        entries: list[tuple[str, pathlib.Path | None]] = []
        installed_only = self.installed_namespaces - self.overridden_namespaces
        seen_installed: set[str] = set()
        for ns_name, ns_root in self.active_roots:
            if ns_name not in installed_only:
                entries.append((ns_name, ns_root))
            elif ns_name not in seen_installed:
                seen_installed.add(ns_name)
                entries.append((ns_name, None))
        return tuple(entries)

    def reportable_entry_point_errors(self, latest_errors: Mapping[str, str]) -> dict[str, str]:
        """Merges captured and ``latest_errors`` entry-point failures that apply here.

        Failures captured while resolving take precedence over ``latest_errors`` (the finder's
        most recent discovery pass). Namespaces that only have overridden entries are left
        out because their entry point is bypassed, as are namespaces outside a strict
        allowlist.
        """
        bypassed = self.pinned_namespaces
        merged = {**latest_errors, **dict(self.entry_point_errors)}
        return {
            ns_name: detail
            for ns_name, detail in merged.items()
            if ns_name not in bypassed
            and (not self.strict_allowlist or ns_name in self.allowed_namespaces)
        }


def resolve_configured_namespaces(
    configured_namespaces: Sequence[tuple[str, pathlib.Path | str | None] | Any] = (),
    *,
    config_dir: pathlib.Path | None = None,
    strict_allowlist: bool = False,
    provided_roots: Mapping[str, Sequence[pathlib.Path]] | None = None,
    provided_resolution: ResolvedNamespaces | None = None,
) -> ResolvedNamespaces:
    """Resolves configured namespace entries once into active roots, errors, and legacy warnings.

    ``provided_roots`` (for example an injected ``ModuleCatalog``'s roots) are consulted before
    package discovery for path-less entries, so an injected catalog defines where a path-less
    namespace lives. Entries with an explicit ``path`` always resolve to that path.

    ``provided_resolution`` is the resolution that produced ``provided_roots``. A path-less
    entry served from ``provided_roots`` keeps the kind (installed or overridden) it has
    there; without it, every provided root counts as an override.
    """
    clear_entry_point_discovery_cache()
    provided = provided_roots or {}
    # Built-in ``path`` handling applies to the shipped set only, never to user namespaces that
    # merely sit next to it under ``src/data_modules`` in a source checkout.
    builtin_names = BUILTIN_CORTEX_NAMESPACES
    active_roots: list[tuple[str, pathlib.Path]] = []
    errors: list[str] = []
    legacy_warnings: list[str] = []
    legacy_roots: list[tuple[str, pathlib.Path]] = []
    seen_legacy: set[tuple[str, pathlib.Path]] = set()
    coerced_entries: list[tuple[str, pathlib.Path | None, Any]] = []
    allowed_names: list[str] = []
    # Namespaces with an entry resolved from the installed package (see ``ResolvedNamespaces``).
    lookup_names: set[str] = set()
    # Namespaces served from ``provided_roots`` that resolve from the installed package there.
    provided_installed: set[str] = set()
    # Namespaces with an entry pinned to explicit roots.
    overridden_names: set[str] = set()
    shipped_builtin_roots = discover_builtin_namespace_roots()

    for item in configured_namespaces:
        ns_name, resolved_root, raw_path = coerce_optional_namespace_item(item, config_dir)
        coerced_entries.append((ns_name, resolved_root, raw_path))
        allowed_names.append(ns_name)
        if raw_path is None or resolved_root is None:
            if not provided.get(ns_name):
                lookup_names.add(ns_name)
        elif (
            ns_name in builtin_names and resolved_root in shipped_builtin_roots.get(ns_name, ())
        ) or (not resolved_root.exists() and is_legacy_builtin_namespace_entry(ns_name, raw_path)):
            lookup_names.add(ns_name)

    defaults_cache: dict[str, tuple[pathlib.Path, ...]] = {}
    ep_errors_cache: dict[str, str] = {}
    if lookup_names:
        only_ns = frozenset(lookup_names) if strict_allowlist else None
        defaults_cache = discover_default_namespace_roots(only_namespaces=only_ns)
        ep_errors_cache = get_entry_point_load_errors()

    for index, (ns_name, resolved_root, raw_path) in enumerate(coerced_entries):
        if raw_path is None or resolved_root is None:
            if provided.get(ns_name):
                if provided_resolution is None or ns_name in provided_resolution.pinned_namespaces:
                    overridden_names.add(ns_name)
                else:
                    provided_installed.add(ns_name)
                    if ns_name in provided_resolution.overridden_namespaces:
                        overridden_names.add(ns_name)
                for root in provided[ns_name]:
                    active_roots.append((ns_name, root))
            elif ns_name in defaults_cache:
                for root in defaults_cache[ns_name]:
                    active_roots.append((ns_name, root))
            elif ns_name in ep_errors_cache:
                errors.append(
                    f"Namespace '{ns_name}' at data -> namespaces[{index}] could not be loaded "
                    f"from its 'cortex.namespaces' entry point: {ep_errors_cache[ns_name]}"
                )
            else:
                errors.append(
                    f"Namespace '{ns_name}' at data -> namespaces[{index}] omits 'path', and "
                    f"no installed 'cortex.namespaces' package provides '{ns_name}'. Install "
                    "the extension package or specify a local 'path'."
                )
            continue

        if ns_name in builtin_names and resolved_root in shipped_builtin_roots.get(ns_name, ()):
            for root in defaults_cache.get(ns_name, shipped_builtin_roots[ns_name]):
                active_roots.append((ns_name, root))
            if (ns_name, resolved_root) not in seen_legacy:
                seen_legacy.add((ns_name, resolved_root))
                legacy_roots.append((ns_name, resolved_root))
                legacy_warnings.append(
                    f"'path' is redundant for built-in namespace '{ns_name}' "
                    f"('{raw_path}'); omit it: '- name: {ns_name}'."
                )
            continue

        if resolved_root.is_dir():
            overridden_names.add(ns_name)
            active_roots.append((ns_name, resolved_root))
            continue

        if resolved_root.exists():
            overridden_names.add(ns_name)
            errors.append(
                f"Namespace '{ns_name}' at data -> namespaces[{index}] points to a "
                f"file rather than a directory: '{resolved_root}'. Verify the "
                "configured 'path'."
            )
            active_roots.append((ns_name, resolved_root))
        elif is_legacy_builtin_namespace_entry(ns_name, raw_path):
            for root in defaults_cache.get(ns_name, ()):
                active_roots.append((ns_name, root))
            if (ns_name, resolved_root) not in seen_legacy:
                seen_legacy.add((ns_name, resolved_root))
                legacy_roots.append((ns_name, resolved_root))
                legacy_warnings.append(
                    f"Built-in namespace '{ns_name}' is auto-discovered in Cortex 7.1; "
                    f"ignoring missing legacy path '{raw_path}' (resolved to "
                    f"'{resolved_root}') and falling back to the built-in namespace root. "
                    f"Omit 'path' on built-in entries in 'data.namespaces' "
                    f"(e.g. '- name: {ns_name}')."
                )
        else:
            builtin_hint = (
                f" Built-in namespaces no longer require 'path'; use '- name: {ns_name}' "
                "to resolve the installed package."
                if ns_name in builtin_names
                else ""
            )
            errors.append(
                f"Namespace '{ns_name}' at data -> namespaces[{index}] points to a "
                f"directory that does not exist: '{resolved_root}'. Verify the "
                f"configured 'path' or initialize the git submodule.{builtin_hint}"
            )
            overridden_names.add(ns_name)
            active_roots.append((ns_name, resolved_root))

    return ResolvedNamespaces(
        active_roots=tuple(active_roots),
        errors=tuple(errors),
        legacy_warnings=tuple(legacy_warnings),
        legacy_roots=tuple(legacy_roots),
        strict_allowlist=strict_allowlist,
        allowed_namespaces=frozenset(allowed_names),
        installed_namespaces=frozenset(lookup_names | provided_installed),
        overridden_namespaces=frozenset(overridden_names),
        entry_point_errors=tuple(
            (ns_name, detail)
            for ns_name, detail in sorted(ep_errors_cache.items())
            if ns_name in lookup_names
        ),
    )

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

"""Stateless, order-invariant resolver for Cortex module and catalog builders."""

from __future__ import annotations

import dataclasses
import difflib
import importlib
import importlib.metadata
import inspect
import logging
import pathlib
import threading
import types
from collections.abc import Iterable, Mapping, Sequence
from types import MappingProxyType
from typing import Any, Final

from common.builders.base import (
    BaseBuilder,
    CatalogBuilder,
    ModuleBuilder,
    _validate_module_variant_domain,
)
from common.builders.flat_product_builder import FlatProductBuilder
from common.builders.foundation_builder import FoundationBuilder
from common.errors import CortexConfigError, CortexError
from common.schemas.enums import ModuleCategory
from common.schemas.manifest_schema import ManifestConfig
from common.services.module_catalog import BlueprintEntry, ModuleCatalog
from common.services.namespace_import import (
    LocalNamespaceFinder,
    discover_builtin_namespace_roots,
)
from common.utils.deprecation import warn_deprecated
from common.utils.id_utils import (
    cached_builder_entry_points,
    get_entry_point_cache_epoch,
    is_unreserved_python_identifier,
    sys_path_cache_key,
)
from common.utils.namespace_discovery import is_known_installed_namespace

logger = logging.getLogger(__name__)

_BUILTIN_CATALOG_BUILDER_SPECS: Final[tuple[tuple[str, str], ...]] = (
    ("common.builders.lakehouse_catalog_builder", "LakehouseCatalogBuilder"),
    ("common.builders.analytics_hub_catalog_builder", "AnalyticsHubCatalogBuilder"),
)

_BUILTIN_MODULE_BUILDER_SPECS: Final[tuple[tuple[str, str], ...]] = (
    ("common.builders.flat_product_builder", "FlatProductBuilder"),
    ("common.builders.versioned_product_builder", "VersionedProductBuilder"),
    ("common.builders.sap_product_builder", "SapProductBuilder"),
    ("common.builders.generic_product_builder", "GenericProductBuilder"),
)


@dataclasses.dataclass(frozen=True, slots=True)
class PluginOverrides:
    """In-memory test/embedding overrides applied at highest resolution precedence."""

    builders: Mapping[str, type[ModuleBuilder[Any]]] = dataclasses.field(default_factory=dict)
    catalog_builders: Mapping[str, type[CatalogBuilder]] = dataclasses.field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "builders", MappingProxyType(dict(self.builders)))
        object.__setattr__(self, "catalog_builders", MappingProxyType(dict(self.catalog_builders)))


def _declared_plugin_names(
    cls: type[Any],
) -> tuple[str | None, tuple[str, ...], tuple[str, ...]]:
    """Extracts ``(plugin_id, active_names, legacy_names)`` strictly from ``cls.__dict__``."""
    raw_id = cls.__dict__.get("plugin_id")
    raw_aliases = cls.__dict__.get("plugin_aliases", ())
    raw_legacy = cls.__dict__.get("legacy_aliases", ())

    for field_name, raw_val in (
        ("plugin_aliases", raw_aliases),
        ("legacy_aliases", raw_legacy),
    ):
        if raw_val is None:
            continue
        if isinstance(raw_val, (str, bytes, bytearray)):
            raise CortexConfigError(
                f"Builder class '{cls.__module__}:{cls.__qualname__}' declares '{field_name}' "
                f"as a {type(raw_val).__name__} ({raw_val!r}) instead of a tuple/sequence.",
                hint=(
                    f"Wrap '{field_name}' in a tuple with a trailing comma, e.g., "
                    f"{field_name} = ({raw_val!r},)."
                ),
            )
        if not isinstance(raw_val, Iterable):
            raise CortexConfigError(
                f"Builder class '{cls.__module__}:{cls.__qualname__}' declares non-iterable "
                f"'{field_name}' ({type(raw_val).__name__}: {raw_val!r}).",
                hint=(
                    f"Set '{field_name}' to a tuple of string aliases, e.g., "
                    f"{field_name} = ('my_alias',)."
                ),
            )

    primary_id = raw_id if isinstance(raw_id, str) and raw_id else None
    active: list[str] = []
    if primary_id is not None:
        active.append(primary_id)
    for alias in raw_aliases or ():
        if isinstance(alias, str) and alias and alias not in active:
            active.append(alias)

    legacy: list[str] = []
    for alias in raw_legacy or ():
        if isinstance(alias, str) and alias and alias not in legacy:
            legacy.append(alias)

    return primary_id, tuple(active), tuple(legacy)


def _canonical_replacement_id(
    cls: type[Any],
    primary_id: str | None,
    active_names: tuple[str, ...],
    fallback: str,
) -> str:
    """Resolves the canonical target identifier advertised for deprecated ``legacy_aliases``."""
    raw_replacement = cls.__dict__.get("legacy_replacement_id")
    if isinstance(raw_replacement, str) and raw_replacement:
        return raw_replacement
    if primary_id:
        return primary_id
    if active_names:
        return active_names[0]
    inherited_replacement = getattr(cls, "legacy_replacement_id", None)
    if isinstance(inherited_replacement, str) and inherited_replacement:
        return inherited_replacement
    return fallback


def _format_local_builder_deprecation(local_builder_module: str, cls_name: str) -> str:
    """Formats the standardized deprecation notice for blueprint-local ``./builder.py`` plugins."""
    return (
        f"Blueprint-local builder module '{local_builder_module}' is deprecated; "
        f"move builder '{cls_name}' to '<namespace>/builders/' and reference its "
        "plugin_id in manifest.yaml."
    )


def _builder_entry_points() -> tuple[importlib.metadata.EntryPoint, ...]:
    """Returns declared ``cortex.builders`` entry points without loading them."""
    return cached_builder_entry_points()


def _entry_point_modules() -> frozenset[str]:
    """Returns exact unreserved module FQNs declared across ``cortex.builders`` entry points."""
    modules: set[str] = set()
    for ep in _builder_entry_points():
        raw_value = getattr(ep, "value", None)
        if not isinstance(raw_value, str):
            continue
        mod_part, sep, attr_part = raw_value.partition(":")
        mod_part = mod_part.strip()
        attr_part = attr_part.strip()
        if not sep or not mod_part or not attr_part:
            continue
        mod_segments = mod_part.split(".")
        attr_segments = attr_part.split(".")
        if any(not seg or not seg.isidentifier() for seg in mod_segments):
            continue
        if any(not seg or not seg.isidentifier() for seg in attr_segments):
            continue
        if not is_unreserved_python_identifier(mod_segments[0]):
            continue
        modules.add(mod_part)
    return frozenset(modules)


def _select_legacy_match(
    target_name: str,
    scope_label: str,
    matches: Sequence[tuple[type[Any], str, str]],
) -> tuple[type[Any], str, str]:
    """Selects a single legacy match from a tier or fails on multi-class collision."""
    unique_classes = list(dict.fromkeys(cls for cls, _, _ in matches))
    if len(unique_classes) > 1:
        locations = ", ".join(loc for _, _, loc in matches)
        raise CortexConfigError(
            f"Ambiguous legacy builder alias '{target_name}' in {scope_label}: "
            f"claimed by multiple classes ({locations}).",
            hint=(
                "Ensure each legacy_aliases entry maps to a single builder class within a tier, "
                "or reference the target explicitly via 'package.module:ClassName'."
            ),
        )
    return matches[0]


def _validate_catalog_builder_class(cls: Any, *, source_desc: str) -> type[CatalogBuilder]:
    """Validates that ``cls`` is a concrete ``CatalogBuilder`` subclass."""
    if not isinstance(cls, type):
        raise CortexConfigError(
            f"Resolved catalog builder {source_desc} ({cls!r}) is not a class.",
            hint="Catalog builders must be concrete classes subclassing CatalogBuilder.",
        )
    if issubclass(cls, ModuleBuilder):
        raise CortexConfigError(
            f"Builder '{cls.__qualname__}' ({source_desc}) is a module builder, "
            "not a catalog builder.",
            hint=(
                f"'{cls.__qualname__}' subclasses ModuleBuilder/FoundationBuilder/"
                "FlatProductBuilder. External catalogs require subclassing CatalogBuilder."
            ),
        )
    if issubclass(cls, BaseBuilder) and not issubclass(cls, CatalogBuilder):
        raise CortexConfigError(
            f"Catalog builder '{cls.__qualname__}' ({source_desc}) must subclass CatalogBuilder.",
            hint=(
                f"'{cls.__qualname__}' subclasses BaseBuilder directly instead of "
                "CatalogBuilder. Update its base class to CatalogBuilder."
            ),
        )
    if not issubclass(cls, CatalogBuilder):
        raise CortexConfigError(
            f"Catalog builder '{cls.__qualname__}' ({source_desc}) does not subclass "
            "CatalogBuilder.",
            hint="External catalog builders must inherit from common.builders.base.CatalogBuilder.",
        )
    if inspect.isabstract(cls):
        missing = ", ".join(sorted(getattr(cls, "__abstractmethods__", ())))
        raise CortexConfigError(
            f"Catalog builder '{cls.__qualname__}' ({source_desc}) is abstract.",
            hint=f"Implement all abstract methods on '{cls.__qualname__}': {missing}.",
        )
    return cls


def _required_module_base(category: ModuleCategory) -> type[ModuleBuilder[Any]]:
    """Maps a manifest category to its mandatory concrete builder base class."""
    if category == ModuleCategory.FOUNDATION:
        return FoundationBuilder
    if category in (ModuleCategory.FOUNDATIONAL_PRODUCT, ModuleCategory.COMPOSITE_PRODUCT):
        return FlatProductBuilder
    raise CortexConfigError(
        f"Unsupported module category '{category}'.",
        hint=(
            "Module category must be 'foundation', 'source_aligned_product', or "
            "'consumption_product'."
        ),
    )


def _validate_module_builder_class(
    cls: Any,
    *,
    category: ModuleCategory,
    source_desc: str,
) -> type[ModuleBuilder[Any]]:
    """Enforces strict subtyping of ``cls`` against ``category`` with actionable hints."""
    expected_base = _required_module_base(category)

    if not isinstance(cls, type):
        raise CortexConfigError(
            f"Resolved builder {source_desc} ({cls!r}) is not a class.",
            hint=(
                f"Module category '{category.value}' requires a concrete "
                f"{expected_base.__name__} subclass."
            ),
        )

    if issubclass(cls, CatalogBuilder):
        raise CortexConfigError(
            f"Builder '{cls.__qualname__}' ({source_desc}) is a CatalogBuilder and cannot build "
            f"module category '{category.value}'.",
            hint=(
                f"'{cls.__qualname__}' subclasses CatalogBuilder, which is reserved for "
                f"external catalogs. Subclass {expected_base.__name__} instead."
            ),
        )

    if expected_base is FoundationBuilder and issubclass(cls, FlatProductBuilder):
        raise CortexConfigError(
            f"Builder '{cls.__qualname__}' ({source_desc}) is a product builder and cannot build "
            f"foundation category '{category.value}'.",
            hint=(
                f"'{cls.__qualname__}' subclasses FlatProductBuilder, but category "
                f"'{category.value}' requires subclassing FoundationBuilder."
            ),
        )

    if expected_base is FlatProductBuilder and issubclass(cls, FoundationBuilder):
        raise CortexConfigError(
            f"Builder '{cls.__qualname__}' ({source_desc}) is a foundation builder and cannot "
            f"build product category '{category.value}'.",
            hint=(
                f"'{cls.__qualname__}' subclasses FoundationBuilder, but category "
                f"'{category.value}' requires subclassing FlatProductBuilder."
            ),
        )

    if issubclass(cls, BaseBuilder) and not issubclass(cls, expected_base):
        direct_bases = ", ".join(b.__name__ for b in cls.__bases__)
        raise CortexConfigError(
            f"Builder '{cls.__qualname__}' ({source_desc}) must subclass {expected_base.__name__} "
            f"for module category '{category.value}'.",
            hint=(
                f"'{cls.__qualname__}' inherits from ({direct_bases}) directly instead of "
                f"{expected_base.__name__}. Subclass common.builders.base.{expected_base.__name__}."
            ),
        )

    if not issubclass(cls, expected_base):
        raise CortexConfigError(
            f"Builder '{cls.__qualname__}' ({source_desc}) does not subclass "
            f"{expected_base.__name__}.",
            hint=(
                f"Module category '{category.value}' requires builder classes inheriting from "
                f"common.builders.base.{expected_base.__name__}."
            ),
        )

    if inspect.isabstract(cls):
        missing = ", ".join(sorted(getattr(cls, "__abstractmethods__", ())))
        raise CortexConfigError(
            f"Builder '{cls.__qualname__}' ({source_desc}) is abstract and cannot be instantiated.",
            hint=f"Implement abstract methods ({missing}) or choose a concrete subclass.",
        )

    try:
        _validate_module_variant_domain(cls)
    except TypeError as exc:
        raise CortexConfigError(
            f"Invalid builder class '{cls.__qualname__}' ({source_desc}): {exc}",
            hint=(
                "Set 'variant_domain: ClassVar[str | None] = \"<domain>\"' (with no leading or "
                "trailing whitespace) or 'None' on the builder class."
            ),
        ) from exc

    if cls.overrides_module_variant() and cls.variant_domain is None:
        raise CortexConfigError(
            f"Builder '{cls.__qualname__}' ({source_desc}) overrides 'get_module_variant()' "
            "without declaring a non-empty 'variant_domain' ClassVar.",
            hint=(
                "Set 'variant_domain: ClassVar[str | None] = \"<domain>\"' on the builder class, "
                "or remove the redundant 'get_module_variant()' override on non-variant builders."
            ),
        )

    if issubclass(cls, FlatProductBuilder):
        from common.builders.flat_product_builder import _validate_product_table_settings_schema

        try:
            _validate_product_table_settings_schema(cls)
        except TypeError as exc:
            raise CortexConfigError(
                f"Invalid builder class '{cls.__qualname__}' ({source_desc}): {exc}",
                hint=(
                    "Ensure custom FlatProductBuilder subclasses setting table_settings_schema "
                    "subclass FlatProductTableSettings, VersionedProductTableSettings, or "
                    "ProductTableSettingsBase."
                ),
            ) from exc

    return cls


def _import_builder_module(
    mod_name: str,
    *,
    scope_label: str | None = None,
    allow_missing_target: bool = False,
) -> types.ModuleType:
    """Imports ``mod_name``, wrapping non-``CortexError`` failures as ``CortexConfigError``."""
    scope_clause = f" ({scope_label})" if scope_label else ""
    try:
        return importlib.import_module(mod_name)
    except CortexError:
        raise
    except ModuleNotFoundError as exc:
        missing_name = exc.name or ""
        is_target_missing = missing_name == mod_name or mod_name.startswith(f"{missing_name}.")
        if allow_missing_target and is_target_missing:
            raise
        raise CortexConfigError(
            f"Failed to load builder plugin module '{mod_name}'{scope_clause}: "
            f"{type(exc).__name__}: {exc}",
            hint=f"Ensure all imports inside '{mod_name}' are installed and spelled correctly.",
        ) from exc
    except TypeError as exc:
        raise CortexConfigError(
            f"Invalid builder class definition in '{mod_name}'{scope_clause}: {exc}",
            hint=(
                "Ensure custom builder subclasses declare valid ClassVars (such as "
                "variant_domain set to None or a non-empty, unpadded string, and "
                "table_settings_schema subclassing FlatProductTableSettings, "
                "VersionedProductTableSettings, or ProductTableSettingsBase)."
            ),
        ) from exc
    except Exception as exc:
        raise CortexConfigError(
            f"Failed to load builder plugin module '{mod_name}'{scope_clause}: "
            f"{type(exc).__name__}: {exc}",
            hint=f"Fix the syntax or runtime error raised while importing '{mod_name}'.",
        ) from exc


def _classes_defined_in_module(mod: types.ModuleType) -> list[type[BaseBuilder[Any]]]:
    """Returns ``BaseBuilder`` subclasses defined or exported via ``__all__`` in ``mod``."""
    explicit_exports = set(getattr(mod, "__all__", ()) or ())
    found: list[type[BaseBuilder[Any]]] = []
    for name, obj in vars(mod).items():
        if (
            isinstance(obj, type)
            and (obj.__module__ == mod.__name__ or name in explicit_exports)
            and issubclass(obj, BaseBuilder)
            and obj not in (BaseBuilder, CatalogBuilder, ModuleBuilder)
            and obj not in found
        ):
            found.append(obj)
    return list(dict.fromkeys(found))


def _format_miss_hint(
    target_name: str,
    known_names: Sequence[str],
    *,
    prefix_hint: str,
) -> str:
    unique_sorted = sorted(dict.fromkeys(n for n in known_names if n))
    suggestions = difflib.get_close_matches(target_name, unique_sorted, n=3, cutoff=0.5)
    parts: list[str] = []
    if suggestions:
        quoted = ", ".join(f"'{s}'" for s in suggestions)
        parts.append(f"Did you mean: {quoted}?")
    parts.append(prefix_hint)
    if unique_sorted:
        preview = ", ".join(f"'{n}'" for n in unique_sorted)
        parts.append(f"Available identifiers: {preview}.")
    return " ".join(parts)


class BuilderResolver:
    """Stateless resolver mapping manifests and catalog configs to builder classes."""

    def __init__(
        self,
        module_catalog: ModuleCatalog | None = None,
        plugin_overrides: PluginOverrides | None = None,
    ) -> None:
        self._explicit_catalog = module_catalog is not None
        if module_catalog is not None:
            self._catalog = module_catalog
            self._catalog_effective_snapshot: dict[str, tuple[pathlib.Path, ...]] | None = None
        else:
            LocalNamespaceFinder.ensure_synced()
            eff = LocalNamespaceFinder.get_effective_roots()
            self._catalog = ModuleCatalog(fallback_roots=eff)
            self._catalog_effective_snapshot = eff
        self._overrides = plugin_overrides or PluginOverrides()
        self._lock = threading.RLock()
        self._module_builder_cache: dict[
            tuple[str, pathlib.Path, ModuleCategory, str | None],
            type[ModuleBuilder[Any]],
        ] = {}
        self._if_exists_cache: dict[str, type[ModuleBuilder[Any]] | None] = {}
        self._cache_sync_token = self._current_cache_sync_token()

    def _current_cache_sync_token(
        self,
    ) -> tuple[
        int,
        object,
        object,
        tuple[str, ...],
        dict[str, tuple[pathlib.Path, ...]] | None,
        int,
    ]:
        eff = None if self._explicit_catalog else LocalNamespaceFinder.get_effective_roots()
        return (
            get_entry_point_cache_epoch(),
            _builder_entry_points,
            importlib.metadata.entry_points,
            sys_path_cache_key(),
            eff,
            LocalNamespaceFinder.get_reconcile_epoch(),
        )

    def _ensure_caches_fresh(self) -> None:
        token = self._current_cache_sync_token()
        if token != self._cache_sync_token:
            self._module_builder_cache.clear()
            self._if_exists_cache.clear()
            self._cache_sync_token = token
            eff = token[4]
            if (
                not self._explicit_catalog
                and eff is not None
                and eff != self._catalog_effective_snapshot
            ):
                self._catalog = ModuleCatalog(fallback_roots=eff)
                self._catalog_effective_snapshot = eff

    @property
    def has_explicit_catalog(self) -> bool:
        """Returns True if this resolver was constructed with an explicit ``module_catalog``."""
        return self._explicit_catalog

    @property
    def module_catalog(self) -> ModuleCatalog:
        return self._catalog

    @property
    def plugin_overrides(self) -> PluginOverrides:
        return self._overrides

    def resolve_catalog_builder(self, catalog_type: str) -> type[CatalogBuilder]:
        """Resolves a ``CatalogBuilder`` class by ``catalog_type``."""
        try:
            return self._resolve_catalog_builder_inner(catalog_type)
        except CortexError:
            raise
        except Exception as exc:
            raise CortexConfigError(
                f"Failed to resolve catalog builder '{catalog_type}': {type(exc).__name__}: {exc}",
                hint="Check custom catalog builder plugins or 'cortex.builders' entry points.",
            ) from exc

    def _resolve_catalog_builder_inner(self, catalog_type: str) -> type[CatalogBuilder]:
        catalog_type = catalog_type.strip()
        if catalog_type in self._overrides.catalog_builders:
            return _validate_catalog_builder_class(
                self._overrides.catalog_builders[catalog_type],
                source_desc=f"plugin_overrides.catalog_builders[{catalog_type!r}]",
            )

        builtin_catalogs, builtin_catalog_legacy = self._load_builtin_catalog_builders()
        if catalog_type in builtin_catalogs:
            return _validate_catalog_builder_class(
                builtin_catalogs[catalog_type],
                source_desc=f"built-in catalog builder '{catalog_type}'",
            )

        ep_active_hit, ep_legacy_hits, _, ep_scan_errors = self._search_entry_points(catalog_type)
        if ep_active_hit is not None:
            cls, src = ep_active_hit
            return _validate_catalog_builder_class(cls, source_desc=src)

        if catalog_type in builtin_catalog_legacy:
            cls, canonical = builtin_catalog_legacy[catalog_type]
            msg = (
                f"Catalog builder alias '{catalog_type}' is deprecated; use '{canonical}' instead."
            )
            logger.warning(msg)
            warn_deprecated(msg)
            return _validate_catalog_builder_class(
                cls,
                source_desc=f"legacy catalog builder alias '{catalog_type}'",
            )

        if ep_legacy_hits:
            cls, canonical, src = _select_legacy_match(
                catalog_type,
                "'cortex.builders' entry points",
                ep_legacy_hits,
            )
            validated = _validate_catalog_builder_class(cls, source_desc=src)
            msg = (
                f"Catalog builder alias '{catalog_type}' is deprecated; use '{canonical}' instead."
            )
            logger.warning(msg)
            warn_deprecated(msg)
            return validated

        if catalog_type in self._overrides.builders:
            # Surfaces the clear "is a module builder, not a catalog builder" hint.
            _validate_catalog_builder_class(
                self._overrides.builders[catalog_type],
                source_desc=f"plugin_overrides.builders[{catalog_type!r}]",
            )

        known = list(self._overrides.catalog_builders.keys()) + list(builtin_catalogs.keys())
        for ep in _builder_entry_points():
            try:
                ep_cls = ep.load()
            except Exception:  # noqa: BLE001
                continue
            if isinstance(ep_cls, type) and issubclass(ep_cls, CatalogBuilder):
                if ep.name:
                    known.append(ep.name)
                try:
                    _, ep_active_names, _ = _declared_plugin_names(ep_cls)
                    known.extend(ep_active_names)
                except CortexConfigError:
                    pass
        miss_msg = f"Unknown catalog builder type '{catalog_type}'."
        if ep_scan_errors:
            details = "; ".join(e.message for e in ep_scan_errors)
            cause = ep_scan_errors[0].__cause__ or ep_scan_errors[0]
            raise CortexConfigError(
                f"{miss_msg} Encountered broken 'cortex.builders' entry point(s): {details}",
                hint=_format_miss_hint(
                    catalog_type,
                    known,
                    prefix_hint="Check the catalog 'type' field in config.yaml.",
                ),
            ) from cause
        raise CortexConfigError(
            miss_msg,
            hint=_format_miss_hint(
                catalog_type,
                known,
                prefix_hint="Check the catalog 'type' field in config.yaml.",
            ),
        )

    def _shadowed_builtin_ns_hint(self, ns: str | None, builder_ref: str) -> str | None:
        if not ns:
            return None
        builtin_roots = discover_builtin_namespace_roots().get(ns)
        if not builtin_roots:
            return None
        if ns in self._catalog.namespace_roots:
            active_roots = self._catalog.namespace_roots[ns]
        else:
            active_roots = LocalNamespaceFinder.get_effective_roots().get(ns, ())
        if active_roots and any(b_root not in active_roots for b_root in builtin_roots):
            return (
                f"Override root for built-in namespace '{ns}' shadows shipped '{ns}/builders/' "
                f"and does not provide '{builder_ref}'; add '- name: {ns}' (without 'path') as a "
                f"second fallback entry in 'data.namespaces' or provide 'builders/' in the "
                f"override root."
            )
        return None

    def resolve_module_builder(
        self,
        manifest: ManifestConfig,
        blueprint: BlueprintEntry | None = None,
        *,
        module_path: str | None = None,
        module_dir: pathlib.Path | None = None,
    ) -> type[ModuleBuilder[Any]]:
        """Resolves the concrete ``ModuleBuilder`` subclass for a module ``manifest``."""
        normalized_builder = manifest.builder.strip() if manifest.builder else None
        if blueprint is not None:
            cache_key: tuple[str, pathlib.Path, ModuleCategory, str | None] | None = (
                blueprint.module_path,
                blueprint.module_dir.resolve(),
                manifest.category,
                normalized_builder,
            )
        elif module_path is not None and module_dir is not None:
            cache_key = (
                module_path,
                module_dir.resolve(),
                manifest.category,
                normalized_builder,
            )
        else:
            cache_key = None

        with self._lock:
            self._ensure_caches_fresh()
            token_before = self._cache_sync_token
            if cache_key is not None and cache_key in self._module_builder_cache:
                return self._module_builder_cache[cache_key]

        can_cache_if_exists = blueprint is not None and blueprint.manifest is manifest
        try:
            resolved_cls, legacy_warning = self._resolve_module_builder_uncached(
                manifest,
                blueprint=blueprint,
                module_path=module_path,
                module_dir=module_dir,
            )
        except CortexError:
            if can_cache_if_exists and blueprint is not None:
                with self._lock:
                    if self._cache_sync_token == token_before:
                        self._if_exists_cache[blueprint.module_path] = None
            raise
        except Exception as exc:
            if can_cache_if_exists and blueprint is not None:
                with self._lock:
                    if self._cache_sync_token == token_before:
                        self._if_exists_cache[blueprint.module_path] = None
            eff_path = blueprint.module_path if blueprint is not None else module_path
            ctx = f" for module '{eff_path}'" if eff_path else ""
            raise CortexConfigError(
                f"Failed to resolve builder '{normalized_builder or './builder.py'}'{ctx}: "
                f"{type(exc).__name__}: {exc}",
                hint="Fix the broken custom builder plugin or manifest.yaml configuration.",
            ) from exc

        with self._lock:
            if self._cache_sync_token == token_before:
                if cache_key is not None:
                    self._module_builder_cache[cache_key] = resolved_cls
                if can_cache_if_exists and blueprint is not None:
                    self._if_exists_cache[blueprint.module_path] = resolved_cls
        if legacy_warning is not None:
            logger.warning(legacy_warning)
            warn_deprecated(legacy_warning)
        return resolved_cls

    def _resolve_module_builder_uncached(
        self,
        manifest: ManifestConfig,
        blueprint: BlueprintEntry | None = None,
        *,
        module_path: str | None = None,
        module_dir: pathlib.Path | None = None,
    ) -> tuple[type[ModuleBuilder[Any]], str | None]:
        LocalNamespaceFinder.ensure_synced()
        with self._lock:
            if not self._explicit_catalog:
                eff = LocalNamespaceFinder.get_effective_roots()
                if eff != self._catalog_effective_snapshot:
                    self._catalog = ModuleCatalog(fallback_roots=eff)
                    self._catalog_effective_snapshot = eff

        category = manifest.category
        eff_module_path = blueprint.module_path if blueprint is not None else module_path
        eff_module_dir = blueprint.module_dir if blueprint is not None else module_dir
        current_ns = (
            blueprint.namespace
            if blueprint is not None
            else (
                eff_module_path.split(".", 1)[0]
                if eff_module_path and "." in eff_module_path
                else None
            )
        )
        if blueprint is not None:
            local_builder_module = blueprint.local_builder_module
        elif (
            eff_module_path
            and eff_module_dir is not None
            and (eff_module_dir / "builder.py").is_file()
        ):
            local_builder_module = f"{eff_module_path}.builder"
        else:
            local_builder_module = None

        builder_ref = manifest.builder.strip() if manifest.builder else None
        if not builder_ref:
            resolved_local = self._resolve_implicit_local_builder(
                category=category,
                local_builder_module=local_builder_module,
                eff_module_path=eff_module_path,
            )
            local_warn = (
                _format_local_builder_deprecation(local_builder_module, resolved_local.__name__)
                if local_builder_module is not None
                else None
            )
            return resolved_local, local_warn

        # Tier 1: PluginOverrides.builders
        if builder_ref in self._overrides.builders:
            return (
                _validate_module_builder_class(
                    self._overrides.builders[builder_ref],
                    category=category,
                    source_desc=f"plugin_overrides.builders[{builder_ref!r}]",
                ),
                None,
            )

        # Tier 2: Explicit pkg.mod:ClassName reference
        if ":" in builder_ref:
            resolved_explicit = self._resolve_explicit_class_ref(
                builder_ref,
                category=category,
                current_ns=current_ns,
                eff_module_path=eff_module_path,
            )
            mod_name, _, _ = builder_ref.partition(":")
            mod_name = mod_name.strip()
            if local_builder_module is not None and mod_name == local_builder_module:
                return (
                    resolved_explicit,
                    _format_local_builder_deprecation(
                        local_builder_module, resolved_explicit.__name__
                    ),
                )
            return resolved_explicit, None

        # Tier 3: Same-namespace qualified <current_ns>.<name>
        if "." in builder_ref:
            target_ns, _, target_key = builder_ref.partition(".")
            if self._is_known_namespace(target_ns) and target_key:
                if current_ns is not None and target_ns != current_ns:
                    ctx = (
                        f" in module '{eff_module_path}'"
                        if eff_module_path
                        else f" in namespace '{current_ns}'"
                    )
                    raise CortexConfigError(
                        f"Cross-namespace builder reference '{builder_ref}' is not allowed{ctx} "
                        f"(cannot reference namespace '{target_ns}' from "
                        f"namespace '{current_ns}').",
                        hint=(
                            f"Module manifests in namespace '{current_ns}' may only reference "
                            f"builders from '{current_ns}', built-in SDK builders, or "
                            f"'cortex.builders' entry points."
                        ),
                    )
                ns_res = self._catalog.namespace_resolution
                allowed_ns = self._allowed_namespaces()
                if ns_res is not None and ns_res.strict_allowlist and target_ns not in allowed_ns:
                    mounted = ", ".join(f"'{n}'" for n in sorted(allowed_ns)) or "(none)"
                    raise CortexConfigError(
                        f"Builder reference '{builder_ref}' targets namespace '{target_ns}', "
                        f"which is not listed in 'data.namespaces' (active namespaces: {mounted}).",
                        hint=(
                            f"Add '- name: {target_ns}' under 'data.namespaces' in config.yaml, "
                            f"or use an unqualified built-in SDK builder plugin_id."
                        ),
                    )
                return self._resolve_same_namespace_builder(
                    builder_ref=builder_ref,
                    target_ns=target_ns,
                    target_key=target_key,
                    category=category,
                )

        legacy_tier_hit: tuple[str, list[tuple[type[Any], str, str]]] | None = None
        legacy_is_local_builder = False
        known_names: list[str] = list(self._overrides.builders.keys())
        scan_errors: list[CortexConfigError] = []

        # Tier 4: Blueprint-local <module_path>.builder matching plugin_id / aliases
        if local_builder_module:
            local_scope = f"local builder module '{local_builder_module}'"
            active_hit, legacy_hits, local_names, local_errs = self._search_module_fqns(
                (local_builder_module,),
                target_name=builder_ref,
                scope_label=local_scope,
            )
            known_names.extend(local_names)
            scan_errors.extend(local_errs)
            if active_hit is not None:
                cls, src = active_hit
                validated_local = _validate_module_builder_class(
                    cls, category=category, source_desc=src
                )
                return (
                    validated_local,
                    _format_local_builder_deprecation(
                        local_builder_module, validated_local.__name__
                    ),
                )
            if legacy_hits and legacy_tier_hit is None:
                legacy_tier_hit = (local_scope, legacy_hits)
                legacy_is_local_builder = True

        # Tier 5: Namespace-wide shared builders (current_ns, builder_ref)
        if current_ns:
            for root_idx, mod_fqns in enumerate(
                self._catalog.get_shared_builder_root_tiers(current_ns)
            ):
                if not mod_fqns:
                    continue
                tier_label = (
                    f"shared builders in namespace '{current_ns}'"
                    if root_idx == 0
                    else (
                        f"fallback shared builders (root {root_idx + 1}) "
                        f"in namespace '{current_ns}'"
                    )
                )
                active_hit, legacy_hits, tier_names, tier_errs = self._search_module_fqns(
                    mod_fqns,
                    target_name=builder_ref,
                    scope_label=tier_label,
                )
                known_names.extend(tier_names)
                scan_errors.extend(tier_errs)
                if active_hit is not None:
                    cls, src = active_hit
                    return (
                        _validate_module_builder_class(cls, category=category, source_desc=src),
                        None,
                    )
                if legacy_hits and legacy_tier_hit is None:
                    legacy_tier_hit = (tier_label, legacy_hits)

        # Tier 6: Built-in builders & cortex.builders entry points
        builtin_active, builtin_legacy = self._load_builtin_module_builders()
        known_names.extend(builtin_active.keys())
        if builder_ref in builtin_active:
            return (
                _validate_module_builder_class(
                    builtin_active[builder_ref],
                    category=category,
                    source_desc=f"built-in builder '{builder_ref}'",
                ),
                None,
            )
        if builder_ref in builtin_legacy and legacy_tier_hit is None:
            cls, canonical = builtin_legacy[builder_ref]
            legacy_tier_hit = (
                "built-in module builders",
                [(cls, canonical, f"built-in legacy alias '{builder_ref}'")],
            )

        ep_active_hit, ep_legacy_hits, ep_names, ep_errs = self._search_entry_points(builder_ref)
        known_names.extend(ep_names)
        scan_errors.extend(ep_errs)
        if ep_active_hit is not None:
            cls, src = ep_active_hit
            return _validate_module_builder_class(cls, category=category, source_desc=src), None
        if ep_legacy_hits and legacy_tier_hit is None:
            legacy_tier_hit = ("'cortex.builders' entry points", ep_legacy_hits)

        if legacy_tier_hit is not None:
            legacy_scope, legacy_matches = legacy_tier_hit
            cls, canonical, src = _select_legacy_match(builder_ref, legacy_scope, legacy_matches)
            validated = _validate_module_builder_class(cls, category=category, source_desc=src)
            msg = f"Builder alias '{builder_ref}' is deprecated; use '{canonical}' instead."
            if legacy_is_local_builder and local_builder_module is not None:
                msg = (
                    f"{msg} "
                    f"{_format_local_builder_deprecation(local_builder_module, validated.__name__)}"
                )
            return validated, msg

        if builder_ref in self._overrides.catalog_builders:
            _validate_module_builder_class(
                self._overrides.catalog_builders[builder_ref],
                category=category,
                source_desc=f"plugin_overrides.catalog_builders[{builder_ref!r}]",
            )
        builtin_catalogs, _ = self._load_builtin_catalog_builders()
        if builder_ref in builtin_catalogs:
            _validate_module_builder_class(
                builtin_catalogs[builder_ref],
                category=category,
                source_desc=f"catalog builder '{builder_ref}'",
            )

        ctx = f" for module '{eff_module_path}'" if eff_module_path else ""
        base_hint = _format_miss_hint(
            builder_ref,
            known_names,
            prefix_hint=(
                "Declare a valid builder plugin_id, '<namespace>.<builder>', or "
                "'<pkg.module>:<ClassName>' in manifest.yaml."
            ),
        )
        shadow_hint = self._shadowed_builtin_ns_hint(current_ns, builder_ref)
        final_hint = f"{shadow_hint} {base_hint}" if shadow_hint else base_hint
        if scan_errors:
            details = "; ".join(e.message for e in scan_errors)
            cause = scan_errors[0].__cause__ or scan_errors[0]
            raise CortexConfigError(
                f"Unknown builder '{builder_ref}'{ctx}; encountered broken builder plugin(s) "
                f"during discovery: {details}",
                hint=final_hint,
            ) from cause
        raise CortexConfigError(
            f"Unknown builder '{builder_ref}'{ctx}.",
            hint=final_hint,
        )

    def resolve_if_exists(self, module_path: str) -> type[ModuleBuilder[Any]] | None:
        """Resolves the builder class for ``module_path`` if its blueprint exists, else ``None``."""
        with self._lock:
            self._ensure_caches_fresh()
            token_before = self._cache_sync_token
            if module_path in self._if_exists_cache:
                return self._if_exists_cache[module_path]
        bp = self._catalog.get_blueprint(module_path)
        if bp is None:
            with self._lock:
                if self._cache_sync_token == token_before:
                    self._if_exists_cache[module_path] = None
            return None
        try:
            resolved, _ = self._resolve_module_builder_uncached(bp.manifest, blueprint=bp)
        except Exception:  # noqa: BLE001
            resolved = None
        with self._lock:
            if self._cache_sync_token == token_before:
                self._if_exists_cache[module_path] = resolved
        return resolved

    def _allowed_namespaces(self) -> frozenset[str]:
        ns_res = self._catalog.namespace_resolution
        if ns_res is not None and ns_res.strict_allowlist:
            return frozenset(self._catalog.namespaces)
        return LocalNamespaceFinder.get_active_namespaces() | frozenset(self._catalog.namespaces)

    def _is_known_namespace(self, namespace: str) -> bool:
        # Deliberately wider than _allowed_namespaces() so cross-namespace refs emit a
        # targeted "not listed in data.namespaces" error rather than a generic import failure.
        return namespace in self._allowed_namespaces() or is_known_installed_namespace(namespace)

    def _resolve_implicit_local_builder(
        self,
        *,
        category: ModuleCategory,
        local_builder_module: str | None,
        eff_module_path: str | None,
    ) -> type[ModuleBuilder[Any]]:
        ctx = f"module '{eff_module_path}'" if eff_module_path else "manifest"
        if not local_builder_module:
            expected_base = _required_module_base(category)
            raise CortexConfigError(
                f"No 'builder' specified in {ctx} and no sibling builder.py exists.",
                hint=(
                    f"Set 'builder' in manifest.yaml (for example, 'flat_product' or "
                    f"'generic_product'), or add a sibling builder.py defining a concrete "
                    f"{expected_base.__name__} subclass."
                ),
            )

        mod = _import_builder_module(
            local_builder_module,
            scope_label=f"implicit local builder for {ctx}",
        )
        candidates = [cls for cls in _classes_defined_in_module(mod) if not inspect.isabstract(cls)]

        if not candidates:
            all_classes = _classes_defined_in_module(mod)
            if len(all_classes) == 1:
                # Delegate to _validate_module_builder_class to report precise abstract hint.
                return _validate_module_builder_class(
                    all_classes[0],
                    category=category,
                    source_desc=f"local module '{local_builder_module}'",
                )
            raise CortexConfigError(
                f"No concrete builder subclass found in '{local_builder_module}' for {ctx}.",
                hint=(
                    f"Define a single concrete {_required_module_base(category).__name__} "
                    f"subclass in '{local_builder_module}', or declare 'builder' in manifest.yaml."
                ),
            )

        if len(candidates) > 1:
            names = ", ".join(c.__name__ for c in candidates)
            raise CortexConfigError(
                f"Multiple builder classes ({names}) found in '{local_builder_module}' for {ctx}, "
                "but manifest.yaml omits 'builder'.",
                hint=(
                    "Explicitly set 'builder' in manifest.yaml to the desired plugin_id or "
                    f"'{local_builder_module}:<ClassName>'."
                ),
            )

        return _validate_module_builder_class(
            candidates[0],
            category=category,
            source_desc=f"local module '{local_builder_module}'",
        )

    def _resolve_explicit_class_ref(
        self,
        builder_ref: str,
        *,
        category: ModuleCategory,
        current_ns: str | None = None,
        eff_module_path: str | None = None,
    ) -> type[ModuleBuilder[Any]]:
        mod_name, sep, class_name = builder_ref.partition(":")
        if (
            not sep
            or not mod_name
            or not class_name
            or ":" in class_name
            or not class_name.isidentifier()
            or any(not seg.isidentifier() for seg in mod_name.split("."))
        ):
            raise CortexConfigError(
                f"Invalid explicit builder reference '{builder_ref}'.",
                hint="Explicit class references must use the format 'package.module:ClassName'.",
            )

        top_pkg = mod_name.split(".", 1)[0]
        allowed_roots = self._allowed_namespaces()
        ep_modules = _entry_point_modules()
        if top_pkg not in allowed_roots and mod_name not in ep_modules:
            mounted = ", ".join(f"'{n}'" for n in sorted(allowed_roots)) or "(none)"
            ep_clause = (
                f"; registered 'cortex.builders' modules: "
                f"{', '.join(f'{m!r}' for m in sorted(ep_modules))}"
                if ep_modules
                else ""
            )
            raise CortexConfigError(
                f"Builder reference '{builder_ref}' targets unmounted package '{top_pkg}' "
                f"(and '{mod_name}' is not a registered 'cortex.builders' entry-point module).",
                hint=(
                    f"Explicit 'pkg.module:ClassName' builders may only import from active "
                    f"Cortex data namespaces (allowed roots: {mounted}) or exact modules "
                    f"registered under 'cortex.builders' entry points{ep_clause}."
                ),
            )
        if (
            current_ns is not None
            and top_pkg != current_ns
            and mod_name not in ep_modules
            and self._is_known_namespace(top_pkg)
        ):
            ctx = (
                f" in module '{eff_module_path}'"
                if eff_module_path
                else f" in namespace '{current_ns}'"
            )
            raise CortexConfigError(
                f"Cross-namespace builder reference '{builder_ref}' is not allowed{ctx} "
                f"(cannot reference namespace '{top_pkg}' from namespace '{current_ns}').",
                hint=(
                    f"Module manifests in namespace '{current_ns}' may only reference builders "
                    f"from '{current_ns}', built-in SDK builders, or "
                    f"'cortex.builders' entry points."
                ),
            )

        try:
            mod = _import_builder_module(
                mod_name,
                scope_label=f"explicit class reference '{builder_ref}'",
                allow_missing_target=True,
            )
        except ModuleNotFoundError as exc:
            base_missing_hint = (
                f"Verify that '{mod_name.replace('.', '/')}.py' exists in namespace '{top_pkg}'."
            )
            shadow_hint = self._shadowed_builtin_ns_hint(top_pkg, builder_ref)
            raise CortexConfigError(
                f"Builder module '{mod_name}' referenced by '{builder_ref}' could not be found.",
                hint=f"{shadow_hint} {base_missing_hint}" if shadow_hint else base_missing_hint,
            ) from exc

        if not hasattr(mod, class_name):
            defined = [c.__name__ for c in _classes_defined_in_module(mod)]
            raise CortexConfigError(
                f"Module '{mod_name}' has no builder class '{class_name}' (from '{builder_ref}').",
                hint=_format_miss_hint(
                    class_name,
                    defined,
                    prefix_hint=f"Check the class name exported by '{mod_name}'.",
                ),
            )

        return _validate_module_builder_class(
            getattr(mod, class_name),
            category=category,
            source_desc=f"explicit reference '{builder_ref}'",
        )

    def _resolve_same_namespace_builder(
        self,
        *,
        builder_ref: str,
        target_ns: str,
        target_key: str,
        category: ModuleCategory,
    ) -> tuple[type[ModuleBuilder[Any]], str | None]:
        shared_tiers = self._catalog.get_shared_builder_root_tiers(target_ns)
        known_in_ns: list[str] = []
        legacy_tier_hit: tuple[str, list[tuple[type[Any], str, str]]] | None = None
        scan_errors: list[CortexConfigError] = []

        for idx, mod_fqns in enumerate(shared_tiers):
            if not mod_fqns:
                continue
            tier_label = (
                f"shared builders in namespace '{target_ns}'"
                if idx == 0
                else f"fallback shared builders (root {idx + 1}) in namespace '{target_ns}'"
            )
            active_hit, legacy_hits, tier_names, tier_errs = self._search_module_fqns(
                mod_fqns,
                target_name=target_key,
                scope_label=tier_label,
            )
            known_in_ns.extend(f"{target_ns}.{n}" for n in tier_names)
            scan_errors.extend(tier_errs)
            if active_hit is not None:
                cls, src = active_hit
                return _validate_module_builder_class(cls, category=category, source_desc=src), None
            if legacy_hits and legacy_tier_hit is None:
                legacy_tier_hit = (tier_label, legacy_hits)

        if target_ns == "cortex":
            builtin_active, builtin_legacy = self._load_builtin_module_builders()
            known_in_ns.extend(f"{target_ns}.{n}" for n in builtin_active)
            if target_key in builtin_active:
                return (
                    _validate_module_builder_class(
                        builtin_active[target_key],
                        category=category,
                        source_desc=f"built-in builder '{builder_ref}'",
                    ),
                    None,
                )
            if target_key in builtin_legacy and legacy_tier_hit is None:
                cls, canonical = builtin_legacy[target_key]
                legacy_tier_hit = (
                    "built-in module builders",
                    [
                        (
                            cls,
                            f"{target_ns}.{canonical}",
                            f"built-in legacy alias '{builder_ref}'",
                        )
                    ],
                )

        if legacy_tier_hit is not None:
            legacy_scope, legacy_matches = legacy_tier_hit
            cls, canonical, src = _select_legacy_match(target_key, legacy_scope, legacy_matches)
            validated = _validate_module_builder_class(cls, category=category, source_desc=src)
            msg = f"Builder alias '{builder_ref}' is deprecated; use '{canonical}' instead."
            return validated, msg

        base_hint = _format_miss_hint(
            builder_ref,
            known_in_ns,
            prefix_hint=(
                f"Ensure a shared builder under '{target_ns}/builders/*.py' declares "
                f"plugin_id = '{target_key}'."
            ),
        )
        shadow_hint = self._shadowed_builtin_ns_hint(target_ns, builder_ref)
        final_hint = f"{shadow_hint} {base_hint}" if shadow_hint else base_hint
        if scan_errors:
            details = "; ".join(e.message for e in scan_errors)
            cause = scan_errors[0].__cause__ or scan_errors[0]
            raise CortexConfigError(
                f"Unknown builder '{builder_ref}' in namespace '{target_ns}'; encountered "
                f"broken builder plugin(s) during discovery: {details}",
                hint=final_hint,
            ) from cause
        raise CortexConfigError(
            f"Unknown builder '{builder_ref}' in namespace '{target_ns}'.",
            hint=final_hint,
        )

    @staticmethod
    def _search_module_fqns(
        module_fqns: Sequence[str],
        *,
        target_name: str,
        scope_label: str,
    ) -> tuple[
        tuple[type[Any], str] | None,
        list[tuple[type[Any], str, str]],
        list[str],
        list[CortexConfigError],
    ]:
        active_matches: list[tuple[type[Any], str]] = []
        legacy_matches: list[tuple[type[Any], str, str]] = []
        discovered_names: list[str] = []
        scan_errors: list[CortexConfigError] = []

        for mod_fqn in module_fqns:
            try:
                mod = _import_builder_module(mod_fqn, scope_label=scope_label)
                mod_classes = _classes_defined_in_module(mod)
                for cls in mod_classes:
                    primary_id, active_names, legacy_names = _declared_plugin_names(cls)
                    discovered_names.extend(active_names)
                    if target_name in active_names:
                        active_matches.append((cls, f"{mod_fqn}:{cls.__name__}"))
                    elif target_name in legacy_names:
                        canonical = _canonical_replacement_id(
                            cls, primary_id, active_names, cls.__name__
                        )
                        legacy_matches.append((cls, canonical, f"{mod_fqn}:{cls.__name__}"))
            except CortexConfigError as exc:
                scan_errors.append(exc)
            except Exception as exc:  # noqa: BLE001
                wrapped = CortexConfigError(
                    f"Failed to inspect builder plugin module '{mod_fqn}' ({scope_label}): "
                    f"{type(exc).__name__}: {exc}",
                    hint=f"Fix the builder class definition in '{mod_fqn}'.",
                )
                wrapped.__cause__ = exc
                scan_errors.append(wrapped)

        if len(active_matches) > 1:
            unique_classes = list(dict.fromkeys(cls for cls, _ in active_matches))
            if len(unique_classes) > 1:
                locations = ", ".join(loc for _, loc in active_matches)
                raise CortexConfigError(
                    f"Ambiguous builder identifier '{target_name}' in {scope_label}: "
                    f"claimed by multiple classes ({locations}).",
                    hint=(
                        "Give each shared builder a unique plugin_id, or reference the target "
                        "explicitly via 'package.module:ClassName'."
                    ),
                )

        if active_matches:
            return active_matches[0], legacy_matches, discovered_names, scan_errors
        return None, legacy_matches, discovered_names, scan_errors

    @staticmethod
    def _search_entry_points(
        target_name: str,
    ) -> tuple[
        tuple[type[Any], str] | None,
        list[tuple[type[Any], str, str]],
        list[str],
        list[CortexConfigError],
    ]:
        eps = _builder_entry_points()
        if not eps:
            return None, [], [], []

        discovered_names = [ep.name for ep in eps if ep.name]
        # Fast exact check on entry point registration name first.
        exact_eps = [ep for ep in eps if ep.name == target_name]
        if len(exact_eps) > 1:
            loaded_classes: list[Any] = []
            for ep in exact_eps:
                try:
                    loaded_classes.append(ep.load())
                except CortexError:
                    raise
                except TypeError as exc:
                    raise CortexConfigError(
                        f"Invalid builder class definition in 'cortex.builders' entry point "
                        f"'{target_name}' ({ep.value}): {exc}"
                    ) from exc
                except Exception as exc:
                    raise CortexConfigError(
                        f"Failed to load 'cortex.builders' entry point '{target_name}' "
                        f"({ep.value}): {type(exc).__name__}: {exc}",
                        hint="Fix or uninstall the broken 'cortex.builders' entry point package.",
                    ) from exc
            unique_classes = list(dict.fromkeys(loaded_classes))
            if len(unique_classes) > 1:
                sources = ", ".join(f"{ep.value}" for ep in exact_eps)
                raise CortexConfigError(
                    f"Ambiguous 'cortex.builders' entry point '{target_name}': {sources}.",
                    hint="Ensure only one installed distribution registers that builder name.",
                )
            return (
                (unique_classes[0], f"entry point '{target_name}' ({exact_eps[0].value})"),
                [],
                discovered_names,
                [],
            )

        if len(exact_eps) == 1:
            ep = exact_eps[0]
            try:
                loaded_cls = ep.load()
            except CortexError:
                raise
            except TypeError as exc:
                raise CortexConfigError(
                    f"Invalid builder class definition in entry point '{target_name}' "
                    f"({ep.value}): {exc}"
                ) from exc
            except Exception as exc:
                raise CortexConfigError(
                    f"Failed to load 'cortex.builders' entry point '{target_name}' "
                    f"({ep.value}): {type(exc).__name__}: {exc}",
                    hint="Fix or uninstall the broken 'cortex.builders' entry point package.",
                ) from exc
            return (
                (loaded_cls, f"entry point '{target_name}' ({ep.value})"),
                [],
                discovered_names,
                [],
            )

        # Check declared class aliases / legacy aliases across entry points on mismatch.
        active_matches: list[tuple[type[Any], str]] = []
        legacy_matches: list[tuple[type[Any], str, str]] = []
        scan_errors: list[CortexConfigError] = []
        for ep in eps:
            try:
                cls = ep.load()
                if not isinstance(cls, type):
                    continue
                primary_id, active_names, legacy_names = _declared_plugin_names(cls)
            except Exception as exc:
                logger.warning(
                    "Skipping broken 'cortex.builders' entry point %r (%s) during alias scan: %s",
                    ep.name,
                    ep.value,
                    exc,
                )
                wrapped = (
                    exc
                    if isinstance(exc, CortexConfigError)
                    else CortexConfigError(
                        f"Failed to load 'cortex.builders' entry point '{ep.name}' "
                        f"({ep.value}): {type(exc).__name__}: {exc}",
                        hint="Fix or uninstall the broken 'cortex.builders' entry point package.",
                    )
                )
                if wrapped is not exc:
                    wrapped.__cause__ = exc
                scan_errors.append(wrapped)
                continue
            discovered_names.extend(active_names)
            ep_desc = f"entry point '{ep.name}' ({ep.value})"
            if target_name in active_names:
                active_matches.append((cls, ep_desc))
            elif target_name in legacy_names:
                canonical = _canonical_replacement_id(cls, primary_id, active_names, ep.name)
                legacy_matches.append((cls, canonical, ep_desc))

        if len(active_matches) > 1:
            unique_classes = list(dict.fromkeys(cls for cls, _ in active_matches))
            if len(unique_classes) > 1:
                locations = ", ".join(loc for _, loc in active_matches)
                raise CortexConfigError(
                    f"Ambiguous builder identifier '{target_name}' across 'cortex.builders' "
                    f"entry points: claimed by multiple classes ({locations}).",
                    hint="Ensure only one installed entry point declares that builder alias.",
                )

        if active_matches:
            return active_matches[0], legacy_matches, discovered_names, scan_errors
        return None, legacy_matches, discovered_names, scan_errors

    @staticmethod
    def _load_builtin_catalog_builders() -> tuple[
        dict[str, type[CatalogBuilder]],
        dict[str, tuple[type[CatalogBuilder], str]],
    ]:
        active: dict[str, type[CatalogBuilder]] = {}
        legacy: dict[str, tuple[type[CatalogBuilder], str]] = {}
        for mod_name, cls_name in _BUILTIN_CATALOG_BUILDER_SPECS:
            mod = _import_builder_module(mod_name)
            cls = getattr(mod, cls_name)
            primary_id, active_names, legacy_names = _declared_plugin_names(cls)
            for name in active_names:
                active[name] = cls
            canonical = _canonical_replacement_id(cls, primary_id, active_names, cls_name)
            for alias in legacy_names:
                legacy[alias] = (cls, canonical)
        return active, legacy

    @staticmethod
    def _load_builtin_module_builders() -> tuple[
        dict[str, type[ModuleBuilder[Any]]],
        dict[str, tuple[type[ModuleBuilder[Any]], str]],
    ]:
        active: dict[str, type[ModuleBuilder[Any]]] = {}
        legacy: dict[str, tuple[type[ModuleBuilder[Any]], str]] = {}
        active_map = LocalNamespaceFinder.get_effective_roots()
        builtin_map = discover_builtin_namespace_roots()
        for mod_name, cls_name in _BUILTIN_MODULE_BUILDER_SPECS:
            root_pkg = mod_name.split(".", 1)[0]
            try:
                mod = _import_builder_module(mod_name)
            except ModuleNotFoundError as exc:
                missing_name = exc.name or ""
                is_target_missing = missing_name == mod_name or mod_name.startswith(
                    f"{missing_name}."
                )
                if (
                    is_target_missing
                    and root_pkg in active_map
                    and active_map.get(root_pkg) != builtin_map.get(root_pkg)
                ):
                    continue
                raise
            explicit_cls = getattr(mod, cls_name, None)
            if isinstance(explicit_cls, type) and issubclass(explicit_cls, ModuleBuilder):
                classes: list[type[BaseBuilder[Any]]] = [explicit_cls]
            else:
                classes = _classes_defined_in_module(mod)
            for cls in classes:
                if not issubclass(cls, ModuleBuilder):
                    continue
                primary_id, active_names, legacy_names = _declared_plugin_names(cls)
                for name in active_names:
                    active[name] = cls
                canonical = _canonical_replacement_id(cls, primary_id, active_names, cls.__name__)
                for alias in legacy_names:
                    legacy[alias] = (cls, canonical)
        return active, legacy

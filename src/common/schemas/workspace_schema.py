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

"""Immutable semantic IR models for an offline-resolved Cortex workspace."""

from __future__ import annotations

import dataclasses
import logging
import pathlib
from collections.abc import Callable, Collection, Mapping, Sequence
from types import MappingProxyType
from typing import Any, NamedTuple, Self

import pydantic

from common.errors import AmbiguousProductReferenceError, CortexConfigError
from common.utils.dataform_js import DataformVar, serialize_module_settings

from .agent_settings_schema import AgentSettingsModel
from .annotation_schema import TableAnnotation, load_table_annotation_file
from .config_schema import (
    AgentConfig,
    BaseCatalogConfig,
    DataFoundationModuleConfig,
    DataProductModuleConfig,
    DatasetConfig,
    GlobalConfig,
)
from .enums import MaterializationType, ModuleCategory
from .manifest_schema import DependencyType, ManifestConfig
from .protocols import (
    BuildNodeProtocol,
    FoundationTableItemProtocol,
    FoundationTableSettingsProtocol,
    ModuleBuilderProtocol,
    ProductTableSettingsProtocol,
    TableSettingsProtocol,
    UpstreamSourceBindingProtocol,
)
from .table_settings_schema import ProductTableItem, extract_enabled_tables

logger = logging.getLogger(__name__)


class Source(NamedTuple):
    """Represents a centralized Dataform source declaration."""

    project: str
    dataset: str
    table: str


def _load_annotation_yaml(yaml_path: pathlib.Path) -> TableAnnotation | None:
    """Safely loads and validates a YAML table annotation file if present."""
    return load_table_annotation_file(yaml_path)


def _encode_source_tables(
    *,
    dep_info: DependencyType,
    upstream_variant: str | None,
    upstream_default_tables: Callable[[], set[str]],
    upstream_all_enabled_tables: Callable[[], set[str]],
    assertion_upstream_tables: Sequence[str],
) -> list[DataformVar]:
    """Resolves and wraps upstream table names in ``DataformVar(t, [])`` preserving 7.0 order."""
    dep_tables = list(dep_info.get_required_tables(upstream_variant))
    if not dep_tables:
        dep_tables.extend(sorted(upstream_default_tables()))
    elif assertion_upstream_tables:
        upstream_enabled = {str(t).lower() for t in upstream_all_enabled_tables()}
        existing_lower = {str(t).lower() for t in dep_tables}
        for ref_table in assertion_upstream_tables:
            ref_lower = str(ref_table).lower()
            if ref_lower in upstream_enabled and ref_lower not in existing_lower:
                dep_tables.append(ref_lower)
                existing_lower.add(ref_lower)
    return [DataformVar(t, []) for t in dict.fromkeys(str(t).lower() for t in dep_tables)]


@dataclasses.dataclass(frozen=True)
class ResolvedCatalog:
    """Resolved external catalog node (BigLake Delta Sharing or Analytics Hub)."""

    id: str
    catalog_type: str
    enabled: bool
    config: BaseCatalogConfig
    builder_cls: type[Any]
    table_settings: TableSettingsProtocol | None = None
    table_settings_file: pathlib.Path | None = None
    variants: Mapping[str, str] = dataclasses.field(default_factory=lambda: MappingProxyType({}))

    @property
    def module_id(self) -> str:
        """Returns the catalog identifier."""
        return self.id

    def variant(self, domain: str | None) -> str | None:
        """Returns the configured variant for ``domain``, if declared on the catalog."""
        if not domain:
            return None
        val = self.variants.get(domain)
        if val is None:
            dom_lower = domain.lower()
            for k, v in self.variants.items():
                if k.lower() == dom_lower:
                    val = v
                    break
        return val.lower() if val else None

    def execute_build(self, ctx: Any) -> None:
        """Executes the catalog builder via double-dispatch."""
        builder = self.builder_cls()
        builder.build(self, ctx)


@dataclasses.dataclass(frozen=True)
class ResolvedCatalogBinding:
    """Polymorphic upstream binding representing a catalog reference in dependencyBindings."""

    binding_str: str
    catalog: ResolvedCatalog
    dependency_domain: str | None = None

    @property
    def schema_name(self) -> str:
        """Returns the scoped share/schema/table suffix after ``<catalog_id>.``, or ``''``."""
        parts = self.binding_str.split(".", 1)
        return parts[1].strip().lower() if len(parts) > 1 else ""

    def variant(self, domain: str | None) -> str | None:
        """Returns the catalog's configured variant for ``domain`` if declared."""
        return self.catalog.variant(domain)

    def build_source_config(
        self,
        *,
        dep_key: str,
        dep_info: DependencyType,
        consumer_variant: Callable[[str | None], str | None],
        dependency_domain: str | None = None,
        assertion_upstream_tables: Sequence[str] = (),
        catalog_service: Any = None,
    ) -> dict[str, Any]:
        """Constructs ``config.product[id].sources[dep_key]`` for an external catalog binding."""
        if not self.catalog.enabled:
            raise CortexConfigError(
                f"Dependency '{dep_key}' maps to catalog '{self.catalog.id}' which is disabled."
            )
        if catalog_service is None:
            raise CortexConfigError(
                f"Cannot resolve catalog binding '{self.binding_str}' without CatalogService."
            )
        resolved = catalog_service.resolve_catalog_schema(self.binding_str)
        if resolved is None:
            raise CortexConfigError(
                f"Dependency '{dep_key}' maps to external catalog schema '{self.binding_str}' "
                "which was not found."
            )

        eff_domain = self.dependency_domain or dependency_domain
        supported_lower = (
            {s.lower() for s in dep_info.supported_versions}
            if dep_info.supported_versions
            else None
        )

        domain_val: str | None = None
        if eff_domain:
            domain_val = self.catalog.variant(eff_domain) or consumer_variant(eff_domain)
        else:
            if self.catalog.variants:
                if supported_lower is not None:
                    matching_vals = list(
                        dict.fromkeys(
                            v.lower()
                            for v in self.catalog.variants.values()
                            if v.lower() in supported_lower
                        )
                    )
                    if len(matching_vals) == 1:
                        domain_val = matching_vals[0]
                elif len(self.catalog.variants) == 1:
                    domain_val = next(iter(self.catalog.variants.values())).lower()

            if domain_val is None:
                domain_val = consumer_variant(None)
                if domain_val is None and supported_lower is not None and len(supported_lower) == 1:
                    domain_val = next(iter(supported_lower))

        catalog_tables = sorted(catalog_service.get_tables_for_module(self.binding_str))
        encoded_tables = _encode_source_tables(
            dep_info=dep_info,
            upstream_variant=domain_val,
            upstream_default_tables=lambda: set(catalog_tables),
            upstream_all_enabled_tables=lambda: set(catalog_tables),
            assertion_upstream_tables=assertion_upstream_tables,
        )
        cat_id = self.catalog.id
        return {
            "projectId": DataformVar(
                resolved.project_id,
                [
                    f"cortex_catalogs_{cat_id}_{dep_key}_projectId",
                    f"cortex_catalogs_{cat_id}_projectId",
                ],
            ),
            "datasetId": DataformVar(
                resolved.physical_dataset_id,
                [
                    f"cortex_catalogs_{cat_id}_{dep_key}_datasetId",
                    f"cortex_catalogs_{cat_id}_datasetId",
                ],
            ),
            "tables": encoded_tables,
        }


def match_catalog_binding_id(
    binding_str: str,
    catalogs_by_id: Mapping[str, ResolvedCatalog],
) -> str | None:
    """Returns the matching catalog ID if ``binding_str`` targets a configured catalog."""
    for cat_id in catalogs_by_id:
        if binding_str == cat_id or binding_str.startswith(f"{cat_id}."):
            return cat_id
    return None


@dataclasses.dataclass(frozen=True)
class ResolvedModule:
    """Shared semantic IR base fields for resolved foundation and product modules."""

    module_id: str
    module_path: str
    namespace: str
    enabled: bool
    category: ModuleCategory
    manifest: ManifestConfig
    module_dir: pathlib.Path
    namespace_root: pathlib.Path
    definitions_dir: str
    builder_cls: type[ModuleBuilderProtocol]
    module_settings: pydantic.BaseModel | Mapping[str, Any] | None
    table_settings: TableSettingsProtocol
    table_settings_file: pathlib.Path | None
    domain_variants: Mapping[str, frozenset[str]]
    resolved_dependencies: Mapping[str, UpstreamSourceBindingProtocol]
    required_tables: frozenset[str] | None = None
    is_table_settings_configured: bool = dataclasses.field(default=True, kw_only=True)
    has_table_settings_error: bool = dataclasses.field(default=False, kw_only=True)
    has_variant_error: bool = dataclasses.field(default=False, kw_only=True)
    variant_error_domains: frozenset[str] = dataclasses.field(
        default_factory=frozenset, kw_only=True
    )
    dependency_domains: Mapping[str, str | None] = dataclasses.field(
        default_factory=dict, kw_only=True
    )
    security_upstream_refs: Mapping[str, tuple[str, ...]] = dataclasses.field(
        default_factory=dict, kw_only=True
    )
    _fallback_active_variant: str | None = dataclasses.field(default=None, kw_only=True, repr=False)

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "dependency_domains",
            MappingProxyType(dict(self.dependency_domains)),
        )
        object.__setattr__(
            self,
            "security_upstream_refs",
            MappingProxyType({k: tuple(v) for k, v in self.security_upstream_refs.items()}),
        )

    @property
    def module_name(self) -> str:
        """Returns the leaf module name."""
        return self.module_path.split(".")[-1]

    @property
    def annotations_dir(self) -> pathlib.Path:
        """Returns the module's ``annotations/`` directory path."""
        return self.module_dir / "annotations"

    def variant(self, domain: str | None) -> str | None:
        """Returns the unambiguous active variant value for ``domain`` (iff ``len == 1``)."""
        if not domain:
            return None
        values = self.domain_variants.get(domain)
        if values and len(values) == 1:
            return next(iter(values))
        return None

    @property
    def active_variant(self) -> str | None:
        """Returns the unambiguous active variant for this module's builder."""
        return (
            resolve_builder_active_variant(self.builder_cls, self.domain_variants)
            or self._fallback_active_variant
        )

    def has_unresolved_variant(self, domain: str | None = None) -> bool:
        """Returns True if ``domain`` (or any upstream variant when ``None``) failed to resolve."""
        if domain:
            return domain in self.variant_error_domains or (
                self.has_variant_error and self.builder_cls.variant_domain == domain
            )
        return self.has_variant_error or bool(self.variant_error_domains)

    def resolve_dependency_domain(
        self,
        dep_info: DependencyType | None,
        *,
        upstream_builder_cls: type[ModuleBuilderProtocol] | None = None,
    ) -> str | None:
        """Resolves the variant domain governing a manifest or bound dependency edge."""
        if upstream_builder_cls is not None and upstream_builder_cls.variant_domain:
            return upstream_builder_cls.variant_domain
        if dep_info is not None:
            dep_domain = self.dependency_domains.get(dep_info.module_path)
            if dep_domain:
                return dep_domain
        return self.builder_cls.variant_domain

    def get_enabled_tables(
        self,
        *,
        lowercase: bool = True,
        include_source_aliases: bool = True,
    ) -> set[str]:
        """Returns enabled table names using this module's resolved variant."""
        return extract_enabled_tables(
            self.table_settings,
            self.active_variant,
            lowercase=lowercase,
            include_source_aliases=include_source_aliases,
        )

    def _annotation_search_dirs(self) -> list[pathlib.Path]:
        """Returns ordered annotation directories (variant-specific first, then shared root)."""
        base = self.annotations_dir
        dirs: list[pathlib.Path] = []
        v = self.active_variant
        if v:
            dirs.append(base / v)
        else:
            for domain_vals in self.domain_variants.values():
                if len(domain_vals) == 1:
                    cand = base / next(iter(domain_vals))
                    if cand not in dirs:
                        dirs.append(cand)
        dirs.append(base)
        return dirs

    def _candidate_annotation_stems(self, table_name: str) -> list[str]:
        """Returns ordered candidate YAML stems (published name first, then definition stem)."""
        return [table_name]

    def _candidate_annotation_filenames(self, table_name: str) -> list[str]:
        """Returns ordered candidate YAML filenames for ``table_name``."""
        candidate_names: list[str] = []
        for stem in self._candidate_annotation_stems(table_name):
            for name in (f"{stem}.yaml", f"{stem.lower()}.yaml"):
                if name not in candidate_names:
                    candidate_names.append(name)
        return candidate_names

    def load_table_annotation(
        self,
        table_name: str,
        loader: Callable[[pathlib.Path], TableAnnotation | None] = _load_annotation_yaml,
    ) -> TableAnnotation | None:
        """Loads ``TableAnnotation`` for ``table_name`` with published-name -> stem fallback."""
        search_dirs = self._annotation_search_dirs()
        candidate_names = self._candidate_annotation_filenames(table_name)
        for d in search_dirs:
            if not d.is_dir():
                continue
            try:
                existing_names = {entry.name for entry in d.iterdir()}
            except OSError:
                existing_names = set()
            for fname in candidate_names:
                if fname in existing_names and (d / fname).is_file():
                    return loader(d / fname)
        return None

    def execute_build(self, ctx: Any) -> None:
        """Executes the resolved module's builder via double-dispatch."""
        builder = self.builder_cls()
        builder.build(self, ctx)


@dataclasses.dataclass(frozen=True)
class ResolvedFoundationModule(ResolvedModule):
    """Semantic IR node for a resolved Data Foundation module."""

    config: DataFoundationModuleConfig = dataclasses.field(kw_only=True)
    source_dataset: DatasetConfig = dataclasses.field(kw_only=True)
    target_dataset: DatasetConfig | None = dataclasses.field(kw_only=True)
    external: bool = dataclasses.field(default=False, kw_only=True)
    table_settings: FoundationTableSettingsProtocol = dataclasses.field(kw_only=True)
    active_table_items: tuple[FoundationTableItemProtocol, ...] | None = dataclasses.field(
        default=None, kw_only=True
    )
    _active_table_items_signature: tuple[Any, ...] | None = dataclasses.field(
        default=None, kw_only=True, repr=False, compare=False
    )

    @staticmethod
    def _compute_active_table_items_signature(
        *,
        active_table_items: tuple[FoundationTableItemProtocol, ...] | None,
        table_settings: FoundationTableSettingsProtocol,
        required_tables: frozenset[str] | None,
        active_variant: str | None,
        builder_cls: type[ModuleBuilderProtocol],
        module_dir: pathlib.Path,
        table_settings_file: pathlib.Path | None,
        namespace_root: pathlib.Path,
        namespace: str,
        is_table_settings_configured: bool,
        has_table_settings_error: bool,
    ) -> tuple[Any, ...]:
        """Builds the canonical signature guarding cached ``active_table_items``."""
        return (
            active_table_items,
            table_settings,
            required_tables,
            active_variant,
            builder_cls,
            module_dir,
            table_settings_file,
            namespace_root,
            namespace,
            is_table_settings_configured,
            has_table_settings_error,
        )

    def __post_init__(self) -> None:
        super().__post_init__()
        if self._active_table_items_signature is not None:
            sig = self._active_table_items_signature
            if sig[0] is not self.active_table_items:
                object.__setattr__(self, "_active_table_items_signature", None)
                return
            current_sig = self._compute_active_table_items_signature(
                active_table_items=self.active_table_items,
                table_settings=self.table_settings,
                required_tables=self.required_tables,
                active_variant=self.active_variant,
                builder_cls=self.builder_cls,
                module_dir=self.module_dir,
                table_settings_file=self.table_settings_file,
                namespace_root=self.namespace_root,
                namespace=self.namespace,
                is_table_settings_configured=self.is_table_settings_configured,
                has_table_settings_error=self.has_table_settings_error,
            )
            if sig[1] is not self.table_settings or sig[2:] != current_sig[2:]:
                object.__setattr__(self, "active_table_items", None)
                object.__setattr__(self, "_active_table_items_signature", None)

    @property
    def published_dataset(self) -> DatasetConfig:
        """Returns ``source_dataset`` when ``external: true``, otherwise ``target_dataset``."""
        if self.external:
            return self.source_dataset
        if self.target_dataset is None:
            raise CortexConfigError(
                f"dataTargetId is missing for non-external foundation module '{self.module_id}'.",
                hint="Set 'dataTargetId' on the foundation module or mark it 'external: true'.",
            )
        return self.target_dataset

    def _candidate_annotation_stems(self, table_name: str) -> list[str]:
        stems = [table_name]
        t_lower = table_name.lower()
        for item in self.table_settings.get_table_items(version=self.active_variant):
            if t_lower in item.match_names:
                for alias in (
                    item.resolved_target_table_name,
                    item.resolved_source_table_name,
                ):
                    if alias and alias not in stems:
                        stems.append(alias)
        return stems

    def build_source_config(
        self,
        *,
        dep_key: str,
        dep_info: DependencyType,
        consumer_variant: Callable[[str | None], str | None],
        dependency_domain: str | None = None,
        assertion_upstream_tables: Sequence[str] = (),
        catalog_service: Any = None,
    ) -> dict[str, Any]:
        """Constructs ``config.product[id].sources[dep_key]`` for an upstream foundation."""
        del consumer_variant, dependency_domain, catalog_service
        upstream_ver = self.active_variant
        encoded_tables = _encode_source_tables(
            dep_info=dep_info,
            upstream_variant=upstream_ver,
            upstream_default_tables=lambda: extract_enabled_tables(
                self.table_settings,
                upstream_ver,
                lowercase=True,
                include_source_aliases=False,
            ),
            upstream_all_enabled_tables=lambda: extract_enabled_tables(
                self.table_settings,
                upstream_ver,
                lowercase=True,
                include_source_aliases=True,
            ),
            assertion_upstream_tables=assertion_upstream_tables,
        )
        ds = self.published_dataset
        source: dict[str, Any] = {
            "projectId": DataformVar(ds.project_id, [f"cortex_datasets_{ds.id}_projectId"]),
            "datasetId": DataformVar(ds.dataset_id, [f"cortex_datasets_{ds.id}_datasetId"]),
            "tables": encoded_tables,
        }
        # Expose the foundation's own moduleSettings to consuming products as
        # config.product[<moduleId>].sources[<depKey>].moduleSettings (literal, no vars fallback).
        module_settings = serialize_module_settings(self.module_settings, module_id=self.module_id)
        if module_settings is not None:
            source["moduleSettings"] = DataformVar(module_settings, [])
        return source


@dataclasses.dataclass(frozen=True)
class ResolvedProductModule(ResolvedModule):
    """Semantic IR node for a resolved Data Product module."""

    config: DataProductModuleConfig = dataclasses.field(kw_only=True)
    target_dataset: DatasetConfig = dataclasses.field(kw_only=True)
    source_dataset: DatasetConfig | None = dataclasses.field(default=None, kw_only=True)
    table_settings: ProductTableSettingsProtocol = dataclasses.field(kw_only=True)
    effective_table_settings: Mapping[str, ProductTableItem] | None = dataclasses.field(
        default=None, kw_only=True
    )
    published_tables: tuple[str, ...] | None = dataclasses.field(default=None, kw_only=True)
    published_to_stem: Mapping[str, str] = dataclasses.field(
        default_factory=lambda: MappingProxyType({}), kw_only=True
    )
    all_definition_stems: frozenset[str] = dataclasses.field(
        default_factory=frozenset, kw_only=True
    )
    table_materializations: Mapping[str, str] = dataclasses.field(
        default_factory=lambda: MappingProxyType({}), kw_only=True
    )
    known_variants: frozenset[str] = dataclasses.field(default_factory=frozenset, kw_only=True)

    def __post_init__(self) -> None:
        super().__post_init__()
        object.__setattr__(
            self,
            "table_materializations",
            MappingProxyType(dict(self.table_materializations)),
        )

    @property
    def sync_to_kc(self) -> bool:
        """Returns whether Knowledge Catalog synchronization is enabled for this product."""
        return self.config.sync_to_kc

    def get_enabled_tables(
        self,
        *,
        lowercase: bool = True,
        include_source_aliases: bool = True,
    ) -> set[str]:
        """Returns enabled published table names across defaults, overrides, and definitions."""
        if self.published_tables is not None:
            del include_source_aliases
            return {t.lower() if lowercase else t for t in self.published_tables}
        return super().get_enabled_tables(
            lowercase=lowercase,
            include_source_aliases=include_source_aliases,
        )

    def _resolve_annotation_pair(self, table_name: str) -> tuple[str, str]:
        if table_name in self.published_to_stem:
            return table_name, self.published_to_stem[table_name]
        stem_matches = [
            (pub, stem) for pub, stem in self.published_to_stem.items() if stem == table_name
        ]
        if len(stem_matches) == 1:
            return stem_matches[0]
        lower_matches = [
            (pub, stem)
            for pub, stem in self.published_to_stem.items()
            if pub.lower() == table_name.lower()
        ]
        if len(lower_matches) == 1:
            return lower_matches[0]
        return table_name, table_name

    def _sibling_exact_identifiers(self, pub_name: str, stem: str) -> set[str]:
        sibling_exact = {
            ident
            for p, s in self.published_to_stem.items()
            if (p, s) != (pub_name, stem)
            for ident in (p, s)
        }
        sibling_exact.update(s for s in self.all_definition_stems if s != stem)
        return sibling_exact

    def _candidate_annotation_stems(self, table_name: str) -> list[str]:
        pub_name, stem = self._resolve_annotation_pair(table_name)
        stems = [stem]
        if pub_name != stem:
            sibling_exact = self._sibling_exact_identifiers(pub_name, stem)
            if pub_name not in sibling_exact and pub_name not in stems:
                stems.append(pub_name)
        return stems

    def _candidate_annotation_filenames(self, table_name: str) -> list[str]:
        pub_name, stem = self._resolve_annotation_pair(table_name)
        sibling_exact = self._sibling_exact_identifiers(pub_name, stem)
        sibling_lower = {x.lower() for x in sibling_exact}

        candidates: list[str] = []

        def _add(fname: str) -> None:
            if fname not in candidates:
                candidates.append(fname)

        _add(f"{stem}.yaml")
        if stem.lower() not in sibling_lower:
            _add(f"{stem.lower()}.yaml")
        if pub_name != stem and pub_name not in sibling_exact:
            _add(f"{pub_name}.yaml")
        if pub_name.lower() not in sibling_lower:
            _add(f"{pub_name.lower()}.yaml")
        return candidates

    def build_source_config(
        self,
        *,
        dep_key: str,
        dep_info: DependencyType,
        consumer_variant: Callable[[str | None], str | None],
        dependency_domain: str | None = None,
        assertion_upstream_tables: Sequence[str] = (),
        catalog_service: Any = None,
    ) -> dict[str, Any]:
        """Constructs ``config.product[id].sources[dep_key]`` for an upstream data product."""
        del consumer_variant, dependency_domain, catalog_service
        upstream_ver = self.active_variant
        if upstream_ver is None and len(self.domain_variants) == 1:
            only_vals = next(iter(self.domain_variants.values()))
            if len(only_vals) == 1:
                upstream_ver = next(iter(only_vals))

        encoded_tables = _encode_source_tables(
            dep_info=dep_info,
            upstream_variant=upstream_ver,
            upstream_default_tables=(
                (lambda: self.get_enabled_tables(lowercase=True, include_source_aliases=False))
                if self.published_tables is not None
                else (
                    lambda: extract_enabled_tables(
                        self.table_settings,
                        upstream_ver,
                        lowercase=True,
                        include_source_aliases=False,
                    )
                )
            ),
            upstream_all_enabled_tables=(
                (lambda: self.get_enabled_tables(lowercase=True, include_source_aliases=True))
                if self.published_tables is not None
                else (
                    lambda: extract_enabled_tables(
                        self.table_settings,
                        upstream_ver,
                        lowercase=True,
                        include_source_aliases=True,
                    )
                )
            ),
            assertion_upstream_tables=assertion_upstream_tables,
        )
        ds = self.target_dataset
        return {
            "projectId": DataformVar(ds.project_id, [f"cortex_datasets_{ds.id}_projectId"]),
            "datasetId": DataformVar(ds.dataset_id, [f"cortex_datasets_{ds.id}_datasetId"]),
            "tables": encoded_tables,
        }


@dataclasses.dataclass(frozen=True)
class ResolvedAgent:
    """Semantic IR node for a hydrated Conversational Analytics Data Agent."""

    agent_id: str
    enabled: bool
    config: AgentConfig
    settings: AgentSettingsModel
    effective_display_name: str
    settings_file: pathlib.Path | None = None


@dataclasses.dataclass(frozen=True)
class BuildStage:
    """An ordered topological execution wave of buildable workspace nodes."""

    name: str
    nodes: tuple[BuildNodeProtocol, ...]


@dataclasses.dataclass(frozen=True)
class ResolvedWorkspace:
    """Complete offline-resolved semantic IR of a Cortex workspace."""

    global_config: GlobalConfig
    config_dir: pathlib.Path
    workspace_root: pathlib.Path
    namespace_roots: Mapping[str, pathlib.Path]
    datasets: Mapping[str, DatasetConfig]
    catalogs: tuple[ResolvedCatalog, ...]
    all_catalogs: tuple[ResolvedCatalog, ...]
    foundations: tuple[ResolvedFoundationModule, ...]
    all_foundations: tuple[ResolvedFoundationModule, ...]
    products: tuple[ResolvedProductModule, ...]
    all_products: tuple[ResolvedProductModule, ...]
    agents: tuple[ResolvedAgent, ...]
    all_agents: tuple[ResolvedAgent, ...]
    build_stages: tuple[BuildStage, ...]
    resolution_errors: tuple[str, ...] = ()
    cycle_paths: tuple[tuple[str, ...], ...] = ()
    namespace_root_tiers: Mapping[str, tuple[pathlib.Path, ...]] = dataclasses.field(
        default_factory=lambda: MappingProxyType({})
    )

    def get_dataset(self, dataset_id: str) -> DatasetConfig:
        """Resolves a logical dataset ID to its ``DatasetConfig``."""
        ds = self.datasets.get(dataset_id)
        if ds is None:
            raise CortexConfigError(
                f"Dataset '{dataset_id}' not found in configuration",
                hint="Define this dataset in 'data -> datasets' in config.yaml.",
            )
        return ds

    def get_module(
        self, module_id: str, *, include_disabled: bool = False
    ) -> ResolvedFoundationModule | ResolvedProductModule | None:
        """Looks up a foundation or product module by ``module_id``."""
        f_iter = self.all_foundations if include_disabled else self.foundations
        for f_mod in f_iter:
            if f_mod.module_id == module_id:
                return f_mod
        p_iter = self.all_products if include_disabled else self.products
        for p_mod in p_iter:
            if p_mod.module_id == module_id:
                return p_mod
        return None

    def get_foundations_for_data_source(
        self,
        data_source_id: str,
        *,
        enabled_only: bool = False,
    ) -> tuple[ResolvedFoundationModule, ...]:
        """Returns foundations referencing ``data_source_id`` (enabled-only or all)."""
        candidates = self.foundations if enabled_only else self.all_foundations
        return tuple(f_mod for f_mod in candidates if f_mod.config.data_source_id == data_source_id)

    def resolve_product_reference(
        self,
        ref_id: str,
        *,
        require_enabled: bool = True,
    ) -> ResolvedProductModule:
        """Resolves a product by explicit ``moduleId`` or unambiguous canonical ``module_name``.

        Raises:
            CortexConfigError: If not found, disabled (when ``require_enabled=True``), or if
                ``ref_id`` matches multiple products' ``module_name`` values ambiguously.
        """
        for prod in self.all_products:
            if prod.module_id == ref_id:
                if require_enabled and not prod.enabled:
                    raise CortexConfigError(
                        f"Data product '{ref_id}' is disabled in config.yaml.",
                        hint=(
                            f"Set 'enabled: true' for product module '{prod.module_id}' "
                            "in config.yaml."
                        ),
                    )
                return prod

        enabled_matches = [p for p in self.products if p.module_name == ref_id]
        all_matches = [p for p in self.all_products if p.module_name == ref_id]

        if len(enabled_matches) > 1 or (not enabled_matches and len(all_matches) > 1):
            colliding = enabled_matches if len(enabled_matches) > 1 else all_matches
            ids_str = ", ".join(f"'{p.module_id}'" for p in colliding)
            raise AmbiguousProductReferenceError(
                f"Ambiguous data product reference '{ref_id}': multiple product modules share "
                f"module name '{ref_id}' ({ids_str}).",
                hint="Reference the explicit 'moduleId' instead of the shared module name.",
            )

        if len(enabled_matches) == 1:
            return enabled_matches[0]

        if len(all_matches) == 1:
            prod = all_matches[0]
            if require_enabled and not prod.enabled:
                raise CortexConfigError(
                    f"Data product '{ref_id}' is disabled in config.yaml.",
                    hint=(
                        f"Set 'enabled: true' for product module '{prod.module_id}' in config.yaml."
                    ),
                )
            return prod

        raise CortexConfigError(
            f"Data product '{ref_id}' not found in 'data -> modules -> products'.",
            hint=f"Define and enable product module '{ref_id}' in config.yaml.",
        )

    @property
    def product_topological_strata(self) -> tuple[tuple[ResolvedProductModule, ...], ...]:
        """Returns enabled products grouped into topological DAG waves."""
        strata: list[tuple[ResolvedProductModule, ...]] = []
        for stage in self.build_stages:
            prods = tuple(n for n in stage.nodes if isinstance(n, ResolvedProductModule))
            if prods:
                strata.append(prods)
        return tuple(strata)

    @property
    def is_valid(self) -> bool:
        """Returns ``True`` when the workspace has zero resolution errors and zero cycles."""
        return not self.resolution_errors and not self.cycle_paths

    def raise_if_invalid(self) -> Self:
        """Raises ``CortexConfigError`` if ``resolution_errors`` or ``cycle_paths`` is non-empty."""
        issues = list(self.resolution_errors)
        for cycle in self.cycle_paths:
            cycle_str = " -> ".join(cycle)
            issues.append(f"Circular dependency detected in module configuration: {cycle_str}.")
        if issues:
            errors_str = "\n".join(f"  - {err}" for err in issues)
            raise CortexConfigError(
                f"Workspace resolution failed with {len(issues)} error(s):\n{errors_str}",
                hint=(
                    "Fix the reported configuration, dataset, cycle, or plugin errors "
                    "in config.yaml."
                ),
            )
        return self


def resolve_builder_active_variant(
    builder_cls: type[ModuleBuilderProtocol],
    domain_variants: Mapping[str, Collection[str]],
) -> str | None:
    """Resolves the unambiguous active variant for ``builder_cls`` from ``domain_variants``."""
    if builder_cls.variant_domain:
        vals = domain_variants.get(builder_cls.variant_domain)
        return next(iter(vals)) if (vals and len(vals) == 1) else None
    if getattr(builder_cls, "requires_variant", False) and len(domain_variants) == 1:
        only_vals = next(iter(domain_variants.values()))
        return next(iter(only_vals)) if len(only_vals) == 1 else None
    return None


def resolve_product_table_materialization(
    p_node: Any,
    pub_name: str,
    p_item: Any | None = None,
    *,
    default_fallback: MaterializationType | str = MaterializationType.TABLE,
) -> str:
    """Resolves the canonical lowercase materialization type for a product table."""
    table_mats = getattr(p_node, "table_materializations", None)
    if isinstance(table_mats, Mapping):
        resolved_mt = table_mats.get(pub_name)
        if isinstance(resolved_mt, MaterializationType):
            return resolved_mt.value.lower()
        if isinstance(resolved_mt, str) and resolved_mt:
            return resolved_mt.lower()

    item_mt: MaterializationType | str | None = None
    if p_item is not None:
        raw_item_mt = getattr(p_item, "materialization_type", None)
        if isinstance(raw_item_mt, (MaterializationType, str)):
            item_mt = raw_item_mt
        fields_set = getattr(p_item, "model_fields_set", None)
        if (
            isinstance(fields_set, (set, frozenset))
            and "materialization_type" in fields_set
            and item_mt is not None
        ):
            if isinstance(item_mt, MaterializationType):
                return item_mt.value.lower()
            return item_mt.lower()

    builder_cls = getattr(p_node, "builder_cls", None)
    if isinstance(builder_cls, type):
        default_mt = getattr(builder_cls, "default_materialization_type", None)
        if isinstance(default_mt, MaterializationType):
            return default_mt.value.lower()
        if isinstance(default_mt, str) and default_mt:
            return default_mt.lower()

    if isinstance(item_mt, MaterializationType):
        return item_mt.value.lower()
    if isinstance(item_mt, str) and item_mt:
        return item_mt.lower()

    return (
        default_fallback.value.lower()
        if isinstance(default_fallback, MaterializationType)
        else str(default_fallback).lower()
    )


# Static structural verification of leaf protocols when typechecking.
def _verify_protocols(
    f_mod: ResolvedFoundationModule,
    p_mod: ResolvedProductModule,
    c_mod: ResolvedCatalog,
    c_bind: ResolvedCatalogBinding,
) -> tuple[BuildNodeProtocol, UpstreamSourceBindingProtocol]:
    _nodes: tuple[BuildNodeProtocol, ...] = (f_mod, p_mod, c_mod)
    _bindings: tuple[UpstreamSourceBindingProtocol, ...] = (f_mod, p_mod, c_bind)
    return _nodes[0], _bindings[0]

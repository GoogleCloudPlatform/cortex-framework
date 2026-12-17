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

"""Offline two-pass semantic workspace resolver producing an immutable ResolvedWorkspace."""

from __future__ import annotations

import dataclasses
import difflib
import logging
import pathlib
import posixpath
from collections.abc import Iterator, Mapping, Sequence
from types import MappingProxyType
from typing import Any, cast

import pydantic
import yaml

from common.builders.assertion_resolver import (
    build_assertion_search_dirs,
    extract_assertion_table_references,
)
from common.builders.base import ModuleBuilder
from common.builders.flat_product_builder import (
    FlatProductBuilder,
    resolve_product_definition_tables,
)
from common.builders.foundation_builder import FoundationBuilder
from common.builders.security_resolver import (
    collect_module_security_refs,
    domain_rule_matches_module,
    get_global_security,
    match_security_refs_for_dataset,
    resolve_policy_tag_uri,
)
from common.errors import CortexConfigError, CortexError
from common.schemas.agent_settings_schema import AgentSettingsModel
from common.schemas.config_schema import (
    AnalyticsHubCatalogConfig,
    DataFoundationModuleConfig,
    DataProductModuleConfig,
    DatasetConfig,
    GlobalConfig,
    LakehouseCatalogConfig,
)
from common.schemas.enums import MaterializationType, ModuleCategory
from common.schemas.manifest_schema import DependencyType
from common.schemas.protocols import (
    FoundationTableItemProtocol,
    FoundationTableSettingsProtocol,
    ModuleBuilderProtocol,
    ModuleVariant,
    ProductTableSettingsProtocol,
    TableSettingsProtocol,
    UpstreamSourceBindingProtocol,
)
from common.schemas.table_settings_schema import (
    CatalogTableSettings,
    ProductTableItem,
    VersionedProductTableSettings,
    diff_foundation_table_items,
    diff_product_table_maps,
    extract_enabled_tables,
    extract_foundation_table_items,
    extract_product_table_map,
    merge_product_table_maps,
    validate_product_table_map,
)
from common.schemas.workspace_schema import (
    BuildStage,
    ResolvedAgent,
    ResolvedCatalog,
    ResolvedCatalogBinding,
    ResolvedFoundationModule,
    ResolvedProductModule,
    ResolvedWorkspace,
    match_catalog_binding_id,
    resolve_builder_active_variant,
)
from common.services.builder_resolver import BuilderResolver, PluginOverrides
from common.services.module_catalog import BlueprintEntry, ModuleCatalog
from common.services.namespace_import import discover_builtin_namespace_roots
from common.utils.deprecation import warn_deprecated
from common.utils.file_utils import load_yaml
from common.utils.namespace_discovery import (
    ResolvedNamespaces,
    is_known_installed_namespace,
    resolve_configured_namespaces,
)

logger = logging.getLogger(__name__)


class _EmptyTableSettings:
    """Stateless null-object table settings satisfying foundation and product protocols."""

    def get_enabled_tables(
        self,
        version: str | None = None,
        *,
        lowercase: bool = True,
        include_source_aliases: bool = True,
    ) -> set[str]:
        del version, lowercase, include_source_aliases
        return set()

    def get_table_items(
        self,
        version: str | None = None,
    ) -> Sequence[FoundationTableItemProtocol]:
        del version
        return ()

    def get_table_map(
        self,
        version: str | None = None,
    ) -> Mapping[str, ProductTableItem]:
        del version
        return {}

    def iter_enabled_table_items(
        self,
        version: str | None = None,
    ) -> Iterator[tuple[str, ProductTableItem]]:
        del version
        return iter(())


@dataclasses.dataclass
class _DraftModule:
    """Internal intermediate representation used between Pass 1 and Pass 2."""

    mod_cfg: DataFoundationModuleConfig | DataProductModuleConfig
    is_foundation: bool
    blueprint: BlueprintEntry
    namespace_root: pathlib.Path
    definitions_dir: str
    builder_cls: type[ModuleBuilder[Any]]
    module_settings: pydantic.BaseModel | Mapping[str, Any] | None
    table_settings: TableSettingsProtocol
    default_table_settings: TableSettingsProtocol | None
    table_settings_file: pathlib.Path | None
    base_variant: ModuleVariant | None
    has_explicit_table_settings: bool = False
    is_table_settings_configured: bool = True
    has_table_settings_error: bool = False
    has_variant_error: bool = False
    known_variants: frozenset[str] = dataclasses.field(default_factory=frozenset)


def _compute_blueprint_known_variants(
    *,
    blueprint: BlueprintEntry,
    raw_default_ts: Any,
    is_versioned_ts_schema: bool,
) -> frozenset[str]:
    """Derives lowercase known variant names from a versioned product blueprint's files."""
    variants: set[str] = set()
    if is_versioned_ts_schema and isinstance(raw_default_ts, Mapping):
        for raw_key in raw_default_ts:
            if isinstance(raw_key, str):
                key_lower = raw_key.strip().lower()
                if key_lower and key_lower != "common":
                    variants.add(key_lower)

    defs_dir = blueprint.module_dir / "definitions"
    if defs_dir.is_dir():
        for child in defs_dir.iterdir():
            if child.is_dir() and not child.name.startswith((".", "_")):
                dir_lower = child.name.lower()
                if dir_lower != "common":
                    variants.add(dir_lower)

    for dep in blueprint.manifest.dependencies.values():
        if dep.supported_versions:
            for sv in dep.supported_versions:
                sv_lower = sv.lower()
                if sv_lower != "common":
                    variants.add(sv_lower)
        dep_tables = getattr(dep, "tables", None)
        if isinstance(dep_tables, Mapping):
            for tk in dep_tables:
                if isinstance(tk, str):
                    tk_lower = tk.lower()
                    if tk_lower != "common":
                        variants.add(tk_lower)

    return frozenset(variants)


_UNREFERENCED = object()


def _extract_module_variant(
    *,
    builder_cls: type[ModuleBuilder[Any]],
    module_settings: pydantic.BaseModel | Mapping[str, Any] | None,
    mod_settings_valid: bool,
    module_id: str,
    enabled: bool,
    resolution_errors: list[str],
) -> tuple[ModuleVariant | None, bool]:
    """Resolves and validates ``(base_variant, has_variant_error)`` for a module draft."""
    if not mod_settings_valid and module_settings is None:
        return None, builder_cls.is_variant_producer()

    try:
        raw_variant = builder_cls.get_module_variant(module_settings)
    except Exception as exc:  # noqa: BLE001
        if mod_settings_valid:
            if enabled:
                resolution_errors.append(
                    f"Failed to resolve module variant for module '{module_id}' "
                    f"via {builder_cls.__name__}.get_module_variant(): {exc}"
                )
            return None, True
        return None, builder_cls.is_variant_producer()

    if raw_variant is None:
        if not mod_settings_valid and builder_cls.is_variant_producer():
            return None, True
        return None, False

    if not isinstance(raw_variant, ModuleVariant):
        if mod_settings_valid:
            if enabled:
                resolution_errors.append(
                    f"Builder '{builder_cls.__name__}' for module '{module_id}' returned invalid "
                    f"variant {raw_variant!r} from get_module_variant(); expected ModuleVariant "
                    "or None."
                )
            return None, True
        return None, builder_cls.is_variant_producer()

    if builder_cls.variant_domain is not None and raw_variant.domain != builder_cls.variant_domain:
        if mod_settings_valid:
            if enabled:
                resolution_errors.append(
                    f"Builder '{builder_cls.__name__}' for module '{module_id}' "
                    f"declares variant_domain='{builder_cls.variant_domain}' but "
                    f"get_module_variant() returned domain '{raw_variant.domain}'."
                )
            return None, True
        return None, builder_cls.is_variant_producer()

    return raw_variant, False


def _compute_definitions_dir(
    blueprint: BlueprintEntry,
    ns_root: pathlib.Path,
    module_id: str,
    *,
    is_foundation: bool,
) -> str:
    """Computes the workspace-relative POSIX ``definitions/...`` output path for a module."""
    try:
        rel_dir = blueprint.module_dir.relative_to(ns_root)
        rel_parts = rel_dir.parts
    except ValueError:
        rel_parts = ()

    if len(rel_parts) >= 2:
        return posixpath.join("definitions", blueprint.namespace, *rel_parts[:-1], module_id)
    cat_segment = "data_foundation" if is_foundation else "data_product"
    return posixpath.join("definitions", blueprint.namespace, cat_segment, module_id)


def resolve_dependency_edge_domain(
    *,
    upstream_builder_cls: type[ModuleBuilderProtocol] | None,
    dep_info: DependencyType | None,
    consumer_builder_cls: type[ModuleBuilderProtocol],
    builder_resolver: BuilderResolver,
) -> str | None:
    """Resolves the variant domain governing a dependency edge."""
    if upstream_builder_cls is not None and upstream_builder_cls.variant_domain:
        return upstream_builder_cls.variant_domain
    if dep_info is not None:
        dep_builder = builder_resolver.resolve_if_exists(dep_info.module_path)
        if dep_builder is not None and dep_builder.variant_domain:
            return dep_builder.variant_domain
    return consumer_builder_cls.variant_domain


def _instantiate_empty_table_settings(
    schema_cls: type[pydantic.BaseModel] | None,
    *,
    is_foundation: bool = False,
) -> TableSettingsProtocol:
    """Creates an empty validated table settings model (or fallback) when none is supplied."""
    if schema_cls is None:
        return _EmptyTableSettings()
    required_protocol = (
        FoundationTableSettingsProtocol if is_foundation else ProductTableSettingsProtocol
    )
    empty_candidates: tuple[Any, ...] = ({}, [])
    for empty_payload in empty_candidates:
        try:
            validated = schema_cls.model_validate(empty_payload)
            if isinstance(validated, required_protocol):
                return validated
        except Exception:  # noqa: BLE001
            continue
    return _EmptyTableSettings()


@dataclasses.dataclass(frozen=True)
class _ProductTableResolution:
    effective_map: Mapping[str, ProductTableItem]
    published_tables: tuple[str, ...]
    published_to_stem: Mapping[str, str]
    all_definition_stems: frozenset[str]
    table_materializations: Mapping[str, str] = dataclasses.field(
        default_factory=lambda: MappingProxyType({})
    )


def _resolve_definition_materialization(
    *,
    table_item: ProductTableItem | None,
    default_materialization_type: MaterializationType | None,
) -> str | None:
    """Resolves a product definition table's materialization type from config or builder default."""
    if table_item is not None and "materialization_type" in table_item.model_fields_set:
        return table_item.materialization_type.value
    if default_materialization_type is not None:
        return default_materialization_type.value
    return None


def _prevalidate_foundation_table_settings(
    draft: _DraftModule,
    active_variant: str | None,
    resolution_errors: list[str],
) -> None:
    """Validates foundation table settings methods once during Pass 2."""
    if not draft.is_table_settings_configured or draft.has_table_settings_error:
        return
    if draft.builder_cls.table_settings_schema is None:
        return
    try:
        extract_foundation_table_items(draft.table_settings, version=active_variant)
        extract_enabled_tables(
            draft.table_settings,
            version=active_variant,
            lowercase=True,
            include_source_aliases=True,
        )
    except Exception as exc:  # noqa: BLE001
        draft.has_table_settings_error = True
        if draft.mod_cfg.enabled:
            resolution_errors.append(
                f"Failed to evaluate table settings for foundation module "
                f"'{draft.mod_cfg.module_id}': {exc}"
            )


def _compute_product_table_resolution(
    draft: _DraftModule,
    active_variant: str | None,
    resolution_errors: list[str],
) -> _ProductTableResolution:
    """Computes effective table settings, published tables, and stem maps once."""
    if not draft.is_table_settings_configured or draft.has_table_settings_error:
        return _ProductTableResolution(
            effective_map=MappingProxyType({}),
            published_tables=(),
            published_to_stem=MappingProxyType({}),
            all_definition_stems=frozenset(),
        )

    files_to_process: dict[str, pathlib.Path] = {}
    if issubclass(draft.builder_cls, FlatProductBuilder):
        try:
            files_to_process = draft.builder_cls.discover_definition_files(
                draft.blueprint.module_dir,
                active_variant=active_variant,
            )
        except Exception as exc:  # noqa: BLE001
            draft.has_table_settings_error = True
            if draft.mod_cfg.enabled:
                resolution_errors.append(
                    f"Failed to discover definition files for product module "
                    f"'{draft.mod_cfg.module_id}' via "
                    f"{draft.builder_cls.__name__}.discover_definition_files(): {exc}"
                )
            return _ProductTableResolution(
                effective_map=MappingProxyType({}),
                published_tables=(),
                published_to_stem=MappingProxyType({}),
                all_definition_stems=frozenset(),
            )
    known_stems = {fp.stem for fp in files_to_process.values()}

    try:
        if draft.builder_cls.table_settings_schema is None:
            eff_dict: dict[str, ProductTableItem] = {}
        elif draft.has_explicit_table_settings:
            default_map = (
                extract_product_table_map(draft.default_table_settings, version=active_variant)
                if draft.default_table_settings is not None
                else {}
            )
            override_map = extract_product_table_map(draft.table_settings, version=active_variant)
            if (
                draft.mod_cfg.enabled
                and draft.default_table_settings is not None
                and default_map
                and override_map
            ):
                summary = diff_product_table_maps(
                    default_map,
                    override_map,
                    known_stems=known_stems,
                    default_materialization_type=getattr(
                        draft.builder_cls, "default_materialization_type", None
                    ),
                )
                for mt_ov in summary.materialization_overrides:
                    if (
                        mt_ov.default_type in (MaterializationType.TABLE, MaterializationType.VIEW)
                        and mt_ov.override_type == MaterializationType.INCREMENTAL
                    ):
                        logger.warning(
                            "Module '%s': custom tableSettings/inlineTableSettings overrides "
                            "materializationType on '%s' from default '%s' to 'incremental', "
                            "which will fail Dataform compilation if the model defines no "
                            "uniqueKeys; remove the override to inherit the default.",
                            draft.mod_cfg.module_id,
                            mt_ov.table_key,
                            mt_ov.default_type.value,
                        )
                if summary.looks_like_full_copy:
                    changed_items = list(summary.changed_fields_by_table.items())[:10]
                    changed_desc = ", ".join(
                        f"{tbl} ({', '.join(fields)})" for tbl, fields in changed_items
                    )
                    suffix = (
                        f" Overrides currently shadowing changed defaults: {changed_desc}."
                        if changed_desc
                        else ""
                    )
                    logger.warning(
                        "Module '%s': custom tableSettings/inlineTableSettings repeats %d/%d "
                        "default product entries; product tableSettings merges per table and "
                        "field, so full copies silently freeze future release defaults.%s Trim "
                        "custom settings to only the tables and fields you intentionally "
                        "customize.",
                        draft.mod_cfg.module_id,
                        summary.matched_table_count,
                        summary.default_table_count,
                        suffix,
                    )
                elif summary.changed_fields_by_table:
                    changed_items = list(summary.changed_fields_by_table.items())[:10]
                    changed_desc = ", ".join(
                        f"{tbl} ({', '.join(fields)})" for tbl, fields in changed_items
                    )
                    logger.info(
                        "Module '%s': sparse custom tableSettings overrides applied for %d "
                        "table(s): %s.",
                        draft.mod_cfg.module_id,
                        len(summary.changed_fields_by_table),
                        changed_desc,
                    )
            eff_dict = merge_product_table_maps(
                default_map,
                override_map,
                known_stems=known_stems,
            )
        else:
            eff_dict = extract_product_table_map(draft.table_settings, version=active_variant)
            validate_product_table_map(eff_dict)
    except Exception as exc:  # noqa: BLE001
        draft.has_table_settings_error = True
        if draft.mod_cfg.enabled:
            resolution_errors.append(
                f"Failed to resolve table settings map for product module "
                f"'{draft.mod_cfg.module_id}': {exc}"
            )
        return _ProductTableResolution(
            effective_map=MappingProxyType({}),
            published_tables=(),
            published_to_stem=MappingProxyType({}),
            all_definition_stems=frozenset(known_stems),
        )

    eff_map: Mapping[str, ProductTableItem] = MappingProxyType(eff_dict)

    if not (draft.builder_cls.requires_variant and active_variant is None):
        seen_eff: dict[str, str] = {}
        eff_collisions: list[str] = []
        for cfg_key, cfg_item in eff_map.items():
            if not cfg_item.enabled:
                continue
            pub_name = cfg_item.table_name or cfg_key
            if pub_name in seen_eff and seen_eff[pub_name] != cfg_key:
                eff_collisions.append(f"'{seen_eff[pub_name]}' and '{cfg_key}' -> '{pub_name}'")
            else:
                seen_eff[pub_name] = cfg_key

        if eff_collisions:
            draft.has_table_settings_error = True
            if draft.mod_cfg.enabled:
                resolution_errors.append(
                    f"Duplicate published table name in effective table settings for product "
                    f"module '{draft.mod_cfg.module_id}': {', '.join(eff_collisions)}."
                )
            return _ProductTableResolution(
                effective_map=MappingProxyType({}),
                published_tables=(),
                published_to_stem=MappingProxyType({}),
                all_definition_stems=frozenset(known_stems),
            )

    pub_list: list[str] = []
    pub_to_stem_dict: dict[str, str] = {}
    table_mat_dict: dict[str, str] = {}
    all_stems: set[str] = set(known_stems)
    default_mt = getattr(draft.builder_cls, "default_materialization_type", None)
    if files_to_process:
        resolved_tables, _ = resolve_product_definition_tables(files_to_process, eff_map)
        seen_files: dict[str, pathlib.Path] = {}
        file_collisions: list[str] = []
        enabled_pairs: list[tuple[str, str]] = []
        for fp, (pub_name, tc) in resolved_tables.items():
            if tc is None or tc.enabled:
                if pub_name in seen_files:
                    prev_fp = seen_files[pub_name]
                    file_collisions.append(f"'{prev_fp.name}' and '{fp.name}' -> '{pub_name}'")
                    continue
                seen_files[pub_name] = fp
                enabled_pairs.append((pub_name, fp.stem))
                if pub_name not in pub_list:
                    pub_list.append(pub_name)
                resolved_mt = _resolve_definition_materialization(
                    table_item=tc,
                    default_materialization_type=default_mt,
                )
                if resolved_mt is not None:
                    table_mat_dict[pub_name] = resolved_mt
        if file_collisions:
            draft.has_table_settings_error = True
            if draft.mod_cfg.enabled:
                resolution_errors.append(
                    f"Duplicate published table name in product module "
                    f"'{draft.mod_cfg.module_id}': {', '.join(file_collisions)}."
                )
            return _ProductTableResolution(
                effective_map=MappingProxyType({}),
                published_tables=(),
                published_to_stem=MappingProxyType({}),
                all_definition_stems=frozenset(all_stems),
            )
        for pub_name, stem in enabled_pairs:
            pub_to_stem_dict[pub_name] = stem
        for fp, (pub_name, tc) in resolved_tables.items():
            if tc is not None and not tc.enabled:
                pub_to_stem_dict.setdefault(pub_name, fp.stem)
    else:
        stem_by_lower: dict[str, str] = {}
        defs_dir = draft.blueprint.module_dir / "definitions"
        if defs_dir.is_dir():
            for ext in ("*.js", "*.sqlx"):
                for def_path in sorted(defs_dir.rglob(ext)):
                    all_stems.add(def_path.stem)
                    stem_by_lower.setdefault(def_path.stem.lower(), def_path.stem)
        enabled_cfg_pairs: list[tuple[str, str]] = []
        for cfg_key, cfg_item in eff_map.items():
            pub_name = cfg_item.table_name or cfg_key
            stem_val = (
                cfg_key if cfg_key in all_stems else stem_by_lower.get(cfg_key.lower(), cfg_key)
            )
            if cfg_item.enabled:
                enabled_cfg_pairs.append((pub_name, stem_val))
                if pub_name not in pub_list:
                    pub_list.append(pub_name)
                resolved_mt = _resolve_definition_materialization(
                    table_item=cfg_item,
                    default_materialization_type=default_mt,
                )
                if resolved_mt is not None:
                    table_mat_dict[pub_name] = resolved_mt
        for pub_name, stem_val in enabled_cfg_pairs:
            pub_to_stem_dict[pub_name] = stem_val
        for cfg_key, cfg_item in eff_map.items():
            if not cfg_item.enabled:
                pub_name = cfg_item.table_name or cfg_key
                stem_val = (
                    cfg_key if cfg_key in all_stems else stem_by_lower.get(cfg_key.lower(), cfg_key)
                )
                pub_to_stem_dict.setdefault(pub_name, stem_val)
        for stem_exact in sorted(all_stems):
            if stem_exact not in pub_to_stem_dict.values():
                pub_to_stem_dict.setdefault(stem_exact, stem_exact)

    return _ProductTableResolution(
        effective_map=eff_map,
        published_tables=tuple(pub_list),
        published_to_stem=MappingProxyType(pub_to_stem_dict),
        all_definition_stems=frozenset(all_stems),
        table_materializations=MappingProxyType(table_mat_dict),
    )


def _default_workspace_root() -> pathlib.Path:
    """Returns the repository root when running from source, else ``Path.cwd().resolve()``."""
    repo_candidate = pathlib.Path(__file__).resolve().parents[3]
    if (repo_candidate / "src" / "data_modules").is_dir():
        return repo_candidate
    return pathlib.Path.cwd().resolve()


class WorkspaceResolver:
    """Offline two-pass compiler frontend mapping ``GlobalConfig`` -> ``ResolvedWorkspace``."""

    @staticmethod
    def _filter_unemitted_legacy_warnings(
        ns_res: ResolvedNamespaces,
        prior_res: ResolvedNamespaces | None,
    ) -> tuple[str, ...]:
        if prior_res is None:
            return ns_res.legacy_warnings
        prior_roots = set(prior_res.legacy_roots)
        prior_msgs = set(prior_res.legacy_warnings)
        unemitted: list[str] = []
        for idx, msg in enumerate(ns_res.legacy_warnings):
            root_item = ns_res.legacy_roots[idx] if idx < len(ns_res.legacy_roots) else None
            if msg in prior_msgs or (root_item is not None and root_item in prior_roots):
                continue
            unemitted.append(msg)
        return tuple(unemitted)

    @staticmethod
    def _record_enabled_dataset_errors(
        global_config: GlobalConfig,
        datasets_map: Mapping[str, DatasetConfig],
        resolution_errors: list[str],
    ) -> None:
        dataset_ids = set(datasets_map.keys())
        sorted_ids = sorted(dataset_ids)

        for f_module in global_config.data.modules.foundations:
            if not f_module.enabled:
                continue
            module_id = f_module.module_id
            data_source_id = f_module.data_source_id
            if data_source_id and data_source_id not in dataset_ids:
                matches = difflib.get_close_matches(data_source_id, sorted_ids)
                suggestion = f" Did you mean one of these: {matches}?" if matches else ""
                resolution_errors.append(
                    f"Foundation module '{module_id}' references unknown "
                    f"dataSourceId '{data_source_id}'.{suggestion} Please check "
                    "spelling or define this source ID in 'data -> datasets'. "
                    "(references unknown data source)"
                )

            data_target_id = f_module.data_target_id
            if not f_module.external and not data_target_id:
                resolution_errors.append(
                    f"Foundation module '{module_id}' is not external and "
                    "must specify a 'dataTargetId'."
                )
            elif f_module.external and data_target_id:
                resolution_errors.append("dataTargetId should not be set for external foundations")
            elif data_target_id and data_target_id not in dataset_ids:
                matches = difflib.get_close_matches(data_target_id, sorted_ids)
                suggestion = f" Did you mean one of these: {matches}?" if matches else ""
                resolution_errors.append(
                    f"Foundation module '{module_id}' references unknown "
                    f"dataTargetId '{data_target_id}'.{suggestion} Please check "
                    "spelling or define this target ID in 'data -> datasets'. "
                    "(references unknown data target)"
                )

        for p_module in global_config.data.modules.products:
            if not p_module.enabled:
                continue
            module_id = p_module.module_id
            p_src_id = p_module.data_source_id
            p_tgt_id = p_module.data_target_id
            if p_src_id and p_src_id not in dataset_ids:
                matches = difflib.get_close_matches(p_src_id, sorted_ids)
                suggestion = f" Did you mean one of these: {matches}?" if matches else ""
                resolution_errors.append(
                    f"Product module '{module_id}' references unknown "
                    f"dataSourceId '{p_src_id}'.{suggestion} Please check "
                    "spelling or define this source ID in 'data -> datasets'. "
                    "(references unknown data source)"
                )
            if p_tgt_id and p_tgt_id not in dataset_ids:
                matches = difflib.get_close_matches(p_tgt_id, sorted_ids)
                suggestion = f" Did you mean one of these: {matches}?" if matches else ""
                resolution_errors.append(
                    f"Product module '{module_id}' references unknown "
                    f"dataTargetId '{p_tgt_id}'.{suggestion} Please check "
                    "spelling or define this target ID in 'data -> datasets'. "
                    "(references unknown data target)"
                )

    @staticmethod
    def _select_catalog(
        provided_catalog: ModuleCatalog | None,
        ns_res: ResolvedNamespaces,
        config_dir: pathlib.Path,
    ) -> tuple[ModuleCatalog, tuple[str, ...]]:
        """Returns the catalog for ``ns_res`` plus any errors, reconciling the finder once."""
        try:
            if provided_catalog is None:
                return (
                    ModuleCatalog.from_active_namespaces(
                        ns_res.active_roots,
                        config_dir=config_dir,
                        namespace_resolution=ns_res,
                    ),
                    (),
                )
            return provided_catalog.scoped_to_resolution(ns_res), ()
        except CortexError as exc:
            return ModuleCatalog(fallback_roots={}, namespace_resolution=ns_res), (str(exc),)

    @classmethod
    def resolve_with_context(
        cls,
        global_config: GlobalConfig,
        *,
        config_dir: pathlib.Path | None = None,
        workspace_root: pathlib.Path | None = None,
        plugins: PluginOverrides | None = None,
        module_catalog: ModuleCatalog | None = None,
        builder_resolver: BuilderResolver | None = None,
        strict: bool = False,
    ) -> tuple[ResolvedWorkspace, ModuleCatalog, BuilderResolver]:
        """Resolves ``ResolvedWorkspace`` alongside the active ``ModuleCatalog`` and resolver."""
        eff_config_dir = (config_dir or pathlib.Path.cwd()).resolve()
        provided_catalog = (
            module_catalog
            if module_catalog is not None
            else (
                builder_resolver.module_catalog
                if builder_resolver is not None and builder_resolver.has_explicit_catalog
                else None
            )
        )
        prior_ns_res = (
            provided_catalog.namespace_resolution if provided_catalog is not None else None
        )
        strict_ns = global_config.data.namespaces_strict
        ns_res = resolve_configured_namespaces(
            global_config.data.namespaces or (),
            config_dir=eff_config_dir,
            strict_allowlist=strict_ns,
            provided_roots=(
                provided_catalog.namespace_roots if provided_catalog is not None else None
            ),
            provided_resolution=prior_ns_res,
        )
        for msg in cls._filter_unemitted_legacy_warnings(ns_res, prior_ns_res):
            warn_deprecated(msg)
            logger.warning(msg)

        catalog, catalog_errors = cls._select_catalog(provided_catalog, ns_res, eff_config_dir)
        extra_errors: tuple[str, ...] = (*ns_res.errors, *catalog_errors)

        if (
            builder_resolver is not None
            and builder_resolver.module_catalog is catalog
            and plugins is None
        ):
            eff_builder_resolver = builder_resolver
        else:
            eff_overrides = (
                plugins
                if plugins is not None
                else (builder_resolver.plugin_overrides if builder_resolver is not None else None)
            )
            eff_builder_resolver = BuilderResolver(
                module_catalog=catalog,
                plugin_overrides=eff_overrides,
            )
        workspace = cls.resolve(
            global_config,
            config_dir=eff_config_dir,
            workspace_root=workspace_root,
            plugins=plugins,
            module_catalog=catalog,
            builder_resolver=eff_builder_resolver,
            strict=strict,
            _resolved_namespaces=dataclasses.replace(
                ns_res,
                errors=extra_errors,
                legacy_warnings=(),
                legacy_roots=(),
            ),
        )
        return workspace, catalog, eff_builder_resolver

    @classmethod
    def resolve(
        cls,
        global_config: GlobalConfig,
        *,
        config_dir: pathlib.Path | None = None,
        workspace_root: pathlib.Path | None = None,
        plugins: PluginOverrides | None = None,
        module_catalog: ModuleCatalog | None = None,
        builder_resolver: BuilderResolver | None = None,
        strict: bool = False,
        _resolved_namespaces: ResolvedNamespaces | None = None,
    ) -> ResolvedWorkspace:
        """Resolves blueprints, builder plugins, schemas, variants, and build waves offline."""
        eff_config_dir = (config_dir or pathlib.Path.cwd()).resolve()
        eff_workspace_root = (
            workspace_root.resolve() if workspace_root is not None else _default_workspace_root()
        )
        resolution_errors: list[str] = []

        provided_catalog = (
            module_catalog
            if module_catalog is not None
            else (
                builder_resolver.module_catalog
                if builder_resolver is not None and builder_resolver.has_explicit_catalog
                else None
            )
        )
        prior_ns_res = (
            provided_catalog.namespace_resolution if provided_catalog is not None else None
        )
        ns_res = (
            _resolved_namespaces
            if _resolved_namespaces is not None
            else resolve_configured_namespaces(
                global_config.data.namespaces or (),
                config_dir=eff_config_dir,
                strict_allowlist=global_config.data.namespaces_strict,
                provided_roots=(
                    provided_catalog.namespace_roots if provided_catalog is not None else None
                ),
                provided_resolution=prior_ns_res,
            )
        )
        resolution_errors.extend(ns_res.errors)
        for msg in cls._filter_unemitted_legacy_warnings(ns_res, prior_ns_res):
            warn_deprecated(msg)
            logger.warning(msg)

        if _resolved_namespaces is not None and provided_catalog is not None:
            # ``resolve_with_context`` already selected and scoped this catalog for ``ns_res``.
            catalog = provided_catalog
        else:
            catalog, catalog_errors = cls._select_catalog(provided_catalog, ns_res, eff_config_dir)
            resolution_errors.extend(catalog_errors)

        if (
            builder_resolver is not None
            and builder_resolver.module_catalog is catalog
            and plugins is None
        ):
            eff_builder_resolver = builder_resolver
        else:
            eff_overrides = (
                plugins
                if plugins is not None
                else (builder_resolver.plugin_overrides if builder_resolver is not None else None)
            )
            eff_builder_resolver = BuilderResolver(
                module_catalog=catalog,
                plugin_overrides=eff_overrides,
            )

        datasets_map: dict[str, DatasetConfig] = {}
        for ds in global_config.data.datasets:
            datasets_map.setdefault(ds.id, ds)

        cls._record_enabled_dataset_errors(global_config, datasets_map, resolution_errors)

        # --- Pass 1A: Resolve External Catalogs ---
        all_catalogs_list = cls._resolve_catalogs(
            global_config=global_config,
            eff_config_dir=eff_config_dir,
            builder_resolver=eff_builder_resolver,
            resolution_errors=resolution_errors,
        )
        catalogs_by_id: dict[str, ResolvedCatalog] = {}
        for cat in all_catalogs_list:
            catalogs_by_id.setdefault(cat.id, cat)

        # --- Pass 1B: Resolve Foundation & Product Drafts ---
        drafts_ordered: list[_DraftModule] = []
        draft_by_id: dict[str, _DraftModule] = {}

        for f_cfg in global_config.data.modules.foundations:
            f_draft = cls._resolve_module_draft(
                mod_cfg=f_cfg,
                is_foundation=True,
                catalog=catalog,
                builder_resolver=eff_builder_resolver,
                eff_config_dir=eff_config_dir,
                resolution_errors=resolution_errors,
            )
            if f_draft is not None:
                drafts_ordered.append(f_draft)
                draft_by_id.setdefault(f_cfg.module_id, f_draft)

        for p_cfg in global_config.data.modules.products:
            p_draft = cls._resolve_module_draft(
                mod_cfg=p_cfg,
                is_foundation=False,
                catalog=catalog,
                builder_resolver=eff_builder_resolver,
                eff_config_dir=eff_config_dir,
                resolution_errors=resolution_errors,
            )
            if p_draft is not None:
                drafts_ordered.append(p_draft)
                draft_by_id.setdefault(p_cfg.module_id, p_draft)

        # --- Pass 1C: 3-Color Cycle-Extracting DFS on Enabled Modules ---
        enabled_ids = {m_id for m_id, d in draft_by_id.items() if d.mod_cfg.enabled}
        cycle_paths, cycle_back_edges = cls._extract_minimal_cycles(
            draft_by_id=draft_by_id,
            enabled_ids=enabled_ids,
        )

        # --- Pass 1D: Bottom-Up Multi-Domain Variant Resolution ---
        variants_by_id, fallback_active_variants = cls._compute_domain_variants(
            draft_by_id=draft_by_id,
            catalogs_by_id=catalogs_by_id,
            builder_resolver=eff_builder_resolver,
            cycle_back_edges=cycle_back_edges,
        )
        error_domains_by_id = cls._compute_variant_error_domains(
            draft_by_id=draft_by_id,
            variants_by_id=variants_by_id,
            catalogs_by_id=catalogs_by_id,
            cycle_back_edges=cycle_back_edges,
        )

        # --- Pass 2 Precompute: Canonical Product Table Maps & Foundation Validation ---
        product_table_resolutions: dict[str, _ProductTableResolution] = {}
        for m_id, draft in draft_by_id.items():
            m_variants = variants_by_id.get(m_id, MappingProxyType({}))
            active_ver = resolve_builder_active_variant(
                cast(type[ModuleBuilderProtocol], draft.builder_cls),
                m_variants,
            ) or fallback_active_variants.get(m_id)
            if draft.is_foundation:
                _prevalidate_foundation_table_settings(draft, active_ver, resolution_errors)
            else:
                product_table_resolutions[m_id] = _compute_product_table_resolution(
                    draft, active_ver, resolution_errors
                )

        # --- Pass 2A: Downstream -> Upstream required_tables Lattice ---
        warned_legacy_assertion_dirs: set[pathlib.Path] = set()
        required_tables_by_id, security_upstream_refs_by_id = cls._compute_required_tables_lattice(
            global_config=global_config,
            eff_config_dir=eff_config_dir,
            eff_workspace_root=eff_workspace_root,
            draft_by_id=draft_by_id,
            enabled_ids=enabled_ids,
            catalogs_by_id=catalogs_by_id,
            variants_by_id=variants_by_id,
            fallback_active_variants=fallback_active_variants,
            product_table_resolutions=product_table_resolutions,
            builder_resolver=eff_builder_resolver,
            cycle_back_edges=cycle_back_edges,
            namespace_root_tiers=catalog.namespace_roots,
            resolution_errors=resolution_errors,
            warned_legacy_assertion_dirs=warned_legacy_assertion_dirs,
        )

        # --- Materialize Immutable ResolvedModule Nodes ---
        resolved_by_id: dict[str, ResolvedFoundationModule | ResolvedProductModule] = {}
        all_foundations_list: list[ResolvedFoundationModule] = []
        all_products_list: list[ResolvedProductModule] = []

        # Materialize in bottom-up topological order so upstream nodes exist before consumers
        materialization_order = cls._topological_postorder_all(
            drafts_ordered=drafts_ordered,
            draft_by_id=draft_by_id,
            cycle_back_edges=cycle_back_edges,
        )

        for m_id in materialization_order:
            draft = draft_by_id[m_id]
            mod_variants = variants_by_id.get(m_id, MappingProxyType({}))
            mod_err_domains = error_domains_by_id.get(m_id, frozenset())
            resolved_deps = cls._build_resolved_dependencies(
                draft=draft,
                catalogs_by_id=catalogs_by_id,
                resolved_by_id=resolved_by_id,
                builder_resolver=eff_builder_resolver,
            )
            dep_domains: dict[str, str | None] = {}
            for dep_info in draft.blueprint.manifest.dependencies.values():
                dep_path = dep_info.module_path
                if dep_path not in dep_domains:
                    dep_builder_cls = eff_builder_resolver.resolve_if_exists(dep_path)
                    dep_domains[dep_path] = (
                        dep_builder_cls.variant_domain if dep_builder_cls is not None else None
                    )
            req_tables = required_tables_by_id.get(m_id) if draft.mod_cfg.enabled else None

            if draft.is_foundation:
                f_cfg = cast(DataFoundationModuleConfig, draft.mod_cfg)
                src_ds = datasets_map.get(f_cfg.data_source_id) or DatasetConfig.model_construct(
                    id=f_cfg.data_source_id,
                    project_id="",
                    dataset_id="",
                )
                tgt_ds: DatasetConfig | None = None
                if f_cfg.data_target_id:
                    tgt_ds = datasets_map.get(
                        f_cfg.data_target_id
                    ) or DatasetConfig.model_construct(
                        id=f_cfg.data_target_id,
                        project_id="",
                        dataset_id="",
                    )
                f_active_ver = resolve_builder_active_variant(
                    cast(type[ModuleBuilderProtocol], draft.builder_cls),
                    mod_variants,
                ) or fallback_active_variants.get(m_id)
                active_items = cls._compute_foundation_active_table_items(
                    draft=draft,
                    active_variant=f_active_ver,
                    required_tables=req_tables,
                    eff_config_dir=eff_config_dir,
                    eff_workspace_root=eff_workspace_root,
                    namespace_root_tiers=catalog.namespace_roots,
                    warned_legacy_dirs=warned_legacy_assertion_dirs,
                    resolution_errors=resolution_errors,
                )
                f_node = ResolvedFoundationModule(
                    module_id=f_cfg.module_id,
                    module_path=draft.blueprint.module_path,
                    namespace=draft.blueprint.namespace,
                    enabled=f_cfg.enabled,
                    category=draft.blueprint.manifest.category,
                    manifest=draft.blueprint.manifest,
                    module_dir=draft.blueprint.module_dir,
                    namespace_root=draft.namespace_root,
                    definitions_dir=draft.definitions_dir,
                    builder_cls=cast(type[ModuleBuilderProtocol], draft.builder_cls),
                    module_settings=draft.module_settings,
                    table_settings=cast(FoundationTableSettingsProtocol, draft.table_settings),
                    table_settings_file=draft.table_settings_file,
                    domain_variants=mod_variants,
                    resolved_dependencies=resolved_deps,
                    required_tables=req_tables,
                    is_table_settings_configured=draft.is_table_settings_configured,
                    has_table_settings_error=draft.has_table_settings_error,
                    has_variant_error=draft.has_variant_error,
                    variant_error_domains=mod_err_domains,
                    dependency_domains=dep_domains,
                    security_upstream_refs=security_upstream_refs_by_id.get(
                        m_id, MappingProxyType({})
                    ),
                    _fallback_active_variant=fallback_active_variants.get(m_id),
                    config=f_cfg,
                    source_dataset=src_ds,
                    target_dataset=tgt_ds,
                    external=f_cfg.external,
                    active_table_items=active_items,
                    _active_table_items_signature=(
                        ResolvedFoundationModule._compute_active_table_items_signature(
                            active_table_items=active_items,
                            table_settings=cast(
                                FoundationTableSettingsProtocol, draft.table_settings
                            ),
                            required_tables=req_tables,
                            active_variant=f_active_ver,
                            builder_cls=cast(type[ModuleBuilderProtocol], draft.builder_cls),
                            module_dir=draft.blueprint.module_dir,
                            table_settings_file=draft.table_settings_file,
                            namespace_root=draft.namespace_root,
                            namespace=draft.blueprint.namespace,
                            is_table_settings_configured=draft.is_table_settings_configured,
                            has_table_settings_error=draft.has_table_settings_error,
                        )
                    ),
                )
                if (
                    f_cfg.enabled
                    and not f_cfg.external
                    and draft.has_explicit_table_settings
                    and not draft.has_table_settings_error
                    and isinstance(draft.default_table_settings, FoundationTableSettingsProtocol)
                    and isinstance(draft.table_settings, FoundationTableSettingsProtocol)
                ):
                    f_summary = diff_foundation_table_items(
                        draft.default_table_settings.get_table_items(version=f_node.active_variant),
                        draft.table_settings.get_table_items(version=f_node.active_variant),
                    )
                    active_dropped = (
                        f_summary.dropped_assertion_tables
                        if global_config.data.assertions_enabled
                        else ()
                    )
                    tag_drift_sample = ", ".join(
                        f"{td.table_name} (default tags: [{', '.join(td.default_tags)}], "
                        f"custom: [{', '.join(td.custom_tags)}])"
                        for td in f_summary.changed_tag_tables[:8]
                    )
                    if active_dropped:
                        tag_suffix = (
                            f" Default tag/cadence updates are also shadowed on: "
                            f"{tag_drift_sample}."
                            if tag_drift_sample
                            else ""
                        )
                        logger.warning(
                            "Foundation module '%s': custom tableSettings/inlineTableSettings "
                            "replaces table_settings.default.yaml completely (no merge) and omits "
                            "active default assertions on: %s. Copy updated assertion rules from "
                            "table_settings.default.yaml, or set 'assertions: {enabled: false}' "
                            "explicitly to opt out.%s",
                            f_cfg.module_id,
                            ", ".join(active_dropped),
                            tag_suffix,
                        )
                    elif f_summary.changed_tag_tables:
                        logger.info(
                            "Foundation module '%s': custom tableSettings/inlineTableSettings "
                            "differs from default dataformTags on %d table(s): %s.",
                            f_cfg.module_id,
                            len(f_summary.changed_tag_tables),
                            tag_drift_sample,
                        )
                    if f_summary.omitted_default_tables:
                        sample = ", ".join(f_summary.omitted_default_tables[:5])
                        logger.info(
                            "Foundation module '%s': custom tableSettings/inlineTableSettings "
                            "omits %d default table(s) (replaces table_settings.default.yaml "
                            "completely; sample: %s).",
                            f_cfg.module_id,
                            len(f_summary.omitted_default_tables),
                            sample,
                        )
                resolved_by_id[m_id] = f_node
            else:
                p_cfg = cast(DataProductModuleConfig, draft.mod_cfg)
                p_tgt_ds = datasets_map.get(p_cfg.data_target_id) or DatasetConfig.model_construct(
                    id=p_cfg.data_target_id,
                    project_id="",
                    dataset_id="",
                )
                p_src_ds: DatasetConfig | None = None
                if p_cfg.data_source_id:
                    p_src_ds = datasets_map.get(
                        p_cfg.data_source_id
                    ) or DatasetConfig.model_construct(
                        id=p_cfg.data_source_id,
                        project_id="",
                        dataset_id="",
                    )
                p_ts = cast(ProductTableSettingsProtocol, draft.table_settings)
                prod_res = product_table_resolutions[m_id]
                consumer_dom = draft.builder_cls.variant_domain
                if consumer_dom is not None:
                    propagated_variant_error = draft.has_variant_error or (
                        consumer_dom in mod_err_domains
                    )
                elif draft.builder_cls.requires_variant:
                    propagated_variant_error = draft.has_variant_error or (
                        not mod_variants
                        and m_id not in fallback_active_variants
                        and bool(mod_err_domains)
                    )
                else:
                    propagated_variant_error = draft.has_variant_error
                p_node = ResolvedProductModule(
                    module_id=p_cfg.module_id,
                    module_path=draft.blueprint.module_path,
                    namespace=draft.blueprint.namespace,
                    enabled=p_cfg.enabled,
                    category=draft.blueprint.manifest.category,
                    manifest=draft.blueprint.manifest,
                    module_dir=draft.blueprint.module_dir,
                    namespace_root=draft.namespace_root,
                    definitions_dir=draft.definitions_dir,
                    builder_cls=cast(type[ModuleBuilderProtocol], draft.builder_cls),
                    module_settings=draft.module_settings,
                    table_settings=p_ts,
                    table_settings_file=draft.table_settings_file,
                    domain_variants=mod_variants,
                    resolved_dependencies=resolved_deps,
                    required_tables=req_tables,
                    is_table_settings_configured=draft.is_table_settings_configured,
                    has_table_settings_error=draft.has_table_settings_error,
                    has_variant_error=propagated_variant_error,
                    variant_error_domains=mod_err_domains,
                    dependency_domains=dep_domains,
                    security_upstream_refs=security_upstream_refs_by_id.get(
                        m_id, MappingProxyType({})
                    ),
                    _fallback_active_variant=fallback_active_variants.get(m_id),
                    config=p_cfg,
                    target_dataset=p_tgt_ds,
                    source_dataset=p_src_ds,
                    effective_table_settings=prod_res.effective_map,
                    published_tables=prod_res.published_tables,
                    published_to_stem=prod_res.published_to_stem,
                    all_definition_stems=prod_res.all_definition_stems,
                    table_materializations=prod_res.table_materializations,
                    known_variants=draft.known_variants,
                )
                resolved_by_id[m_id] = p_node

        # Preserve config.yaml declaration order on all_foundations / all_products
        seen_f: set[str] = set()
        for f_cfg in global_config.data.modules.foundations:
            if f_cfg.module_id not in seen_f and isinstance(
                resolved_by_id.get(f_cfg.module_id), ResolvedFoundationModule
            ):
                seen_f.add(f_cfg.module_id)
                all_foundations_list.append(
                    cast(ResolvedFoundationModule, resolved_by_id[f_cfg.module_id])
                )

        seen_p: set[str] = set()
        for p_cfg in global_config.data.modules.products:
            if p_cfg.module_id not in seen_p and isinstance(
                resolved_by_id.get(p_cfg.module_id), ResolvedProductModule
            ):
                seen_p.add(p_cfg.module_id)
                all_products_list.append(
                    cast(ResolvedProductModule, resolved_by_id[p_cfg.module_id])
                )

        enabled_catalogs = tuple(c for c in all_catalogs_list if c.enabled)
        enabled_foundations = tuple(f for f in all_foundations_list if f.enabled)
        enabled_products = tuple(p for p in all_products_list if p.enabled)

        cls._validate_security_semantics(
            global_config=global_config,
            enabled_foundations=enabled_foundations,
            enabled_products=enabled_products,
            resolution_errors=resolution_errors,
        )

        # --- Pass 1E: Hydrate Conversational Analytics Agents ---
        all_agents_list = cls._resolve_agents(
            global_config=global_config,
            eff_config_dir=eff_config_dir,
            eff_workspace_root=eff_workspace_root,
            resolution_errors=resolution_errors,
        )
        enabled_agents = tuple(a for a in all_agents_list if a.enabled)

        # --- Pass 2B: Build Stages (Catalogs -> Foundations -> Product Waves) ---
        build_stages = cls._build_execution_stages(
            enabled_catalogs=enabled_catalogs,
            enabled_foundations=enabled_foundations,
            enabled_products=enabled_products,
            cycle_back_edges=cycle_back_edges,
        )

        workspace = ResolvedWorkspace(
            global_config=global_config,
            config_dir=eff_config_dir,
            workspace_root=eff_workspace_root,
            namespace_roots=MappingProxyType(dict(catalog.configured_roots)),
            namespace_root_tiers=MappingProxyType(dict(catalog.namespace_roots)),
            datasets=MappingProxyType(datasets_map),
            catalogs=enabled_catalogs,
            all_catalogs=tuple(all_catalogs_list),
            foundations=enabled_foundations,
            all_foundations=tuple(all_foundations_list),
            products=enabled_products,
            all_products=tuple(all_products_list),
            agents=enabled_agents,
            all_agents=tuple(all_agents_list),
            build_stages=build_stages,
            resolution_errors=tuple(resolution_errors),
            cycle_paths=tuple(cycle_paths),
        )
        if strict:
            workspace.raise_if_invalid()
        return workspace

    @classmethod
    def _resolve_catalogs(
        cls,
        *,
        global_config: GlobalConfig,
        eff_config_dir: pathlib.Path,
        builder_resolver: BuilderResolver,
        resolution_errors: list[str],
    ) -> list[ResolvedCatalog]:
        resolved: list[ResolvedCatalog] = []
        for cat_cfg in global_config.data.modules.catalogs:
            try:
                builder_cls = builder_resolver.resolve_catalog_builder(cat_cfg.type)
            except CortexError as exc:
                resolution_errors.append(str(exc))
                continue

            variants_norm = MappingProxyType(
                {k.strip().lower(): v.strip().lower() for k, v in (cat_cfg.variants or {}).items()}
            )
            ts_model: TableSettingsProtocol | None = None
            ts_file: pathlib.Path | None = None

            if isinstance(cat_cfg, AnalyticsHubCatalogConfig):
                ts_model = cat_cfg.inline_table_settings
            elif isinstance(cat_cfg, LakehouseCatalogConfig):
                if cat_cfg.inline_table_settings is not None:
                    if isinstance(cat_cfg.inline_table_settings, CatalogTableSettings):
                        ts_model = cat_cfg.inline_table_settings
                    else:
                        try:
                            ts_model = CatalogTableSettings.model_validate(
                                cat_cfg.inline_table_settings
                            )
                        except (pydantic.ValidationError, ValueError) as exc:
                            resolution_errors.append(
                                f"Invalid table settings format in inlineTableSettings for "
                                f"catalog module '{cat_cfg.id}': {exc}"
                            )
                elif cat_cfg.table_settings:
                    raw_path = pathlib.Path(cat_cfg.table_settings)
                    ts_file = raw_path if raw_path.is_absolute() else (eff_config_dir / raw_path)
                    if not ts_file.exists():
                        resolution_errors.append(
                            f"Table settings file '{ts_file}' for catalog module "
                            f"'{cat_cfg.id}' does not exist."
                        )
                    else:
                        try:
                            loaded_yaml = load_yaml(ts_file)
                            ts_model = CatalogTableSettings.model_validate(
                                loaded_yaml if loaded_yaml is not None else {}
                            )
                        except yaml.YAMLError as exc:
                            resolution_errors.append(
                                f"Failed to load table settings file '{ts_file}' for "
                                f"catalog module '{cat_cfg.id}': {exc}"
                            )
                        except (OSError, CortexError, pydantic.ValidationError, ValueError) as exc:
                            resolution_errors.append(
                                f"Invalid table settings format in file '{ts_file}' for "
                                f"catalog module '{cat_cfg.id}': {exc}"
                            )

            resolved.append(
                ResolvedCatalog(
                    id=cat_cfg.id,
                    catalog_type=cat_cfg.type,
                    enabled=cat_cfg.enabled,
                    config=cat_cfg,
                    builder_cls=builder_cls,
                    table_settings=ts_model,
                    table_settings_file=ts_file,
                    variants=variants_norm,
                )
            )
        return resolved

    @classmethod
    def _load_explicit_table_settings_raw(
        cls,
        *,
        mod_cfg: DataFoundationModuleConfig | DataProductModuleConfig,
        category_label: str,
        eff_config_dir: pathlib.Path,
        resolution_errors: list[str],
        enabled: bool = True,
    ) -> tuple[Any | None, pathlib.Path | None, str | None, bool]:
        """Loads inline or file-based tableSettings, returning (raw, path, desc, failed)."""
        if mod_cfg.inline_table_settings is not None:
            return mod_cfg.inline_table_settings, None, "inlineTableSettings", False

        if mod_cfg.table_settings:
            raw_path = pathlib.Path(mod_cfg.table_settings)
            file_path = raw_path if raw_path.is_absolute() else (eff_config_dir / raw_path)
            if not file_path.exists():
                if enabled:
                    resolution_errors.append(
                        f"{category_label} module '{mod_cfg.module_id}' specifies a tableSettings "
                        f"file '{mod_cfg.table_settings}' that does not exist at '{file_path}'. "
                        "Please verify the path is correct and the file exists."
                    )
                return None, file_path, f"file '{file_path}'", True
            try:
                raw_data = load_yaml(file_path) or {}
                return raw_data, file_path, f"file '{file_path}'", False
            except yaml.YAMLError as exc:
                if enabled:
                    resolution_errors.append(
                        f"{category_label} module '{mod_cfg.module_id}' specifies a tableSettings "
                        f"file '{mod_cfg.table_settings}' that has invalid YAML syntax: {exc}"
                    )
                return None, file_path, f"file '{file_path}'", True
            except Exception as exc:  # noqa: BLE001
                if enabled:
                    resolution_errors.append(
                        f"{category_label} module '{mod_cfg.module_id}' specifies a tableSettings "
                        f"file '{mod_cfg.table_settings}' could not be loaded: {exc}"
                    )
                return None, file_path, f"file '{file_path}'", True

        return None, None, None, False

    @classmethod
    def _resolve_module_draft(
        cls,
        *,
        mod_cfg: DataFoundationModuleConfig | DataProductModuleConfig,
        is_foundation: bool,
        catalog: ModuleCatalog,
        builder_resolver: BuilderResolver,
        eff_config_dir: pathlib.Path,
        resolution_errors: list[str],
    ) -> _DraftModule | None:
        category_label = "Foundation" if is_foundation else "Product"
        raw_ts, ts_file, ts_source_desc, ts_failed = cls._load_explicit_table_settings_raw(
            mod_cfg=mod_cfg,
            category_label=category_label,
            eff_config_dir=eff_config_dir,
            resolution_errors=resolution_errors,
            enabled=mod_cfg.enabled,
        )

        full_path = mod_cfg.namespaced_type
        blueprint = catalog.get_blueprint(full_path)
        if blueprint is None:
            if mod_cfg.enabled:
                manifest_err = catalog.get_manifest_error(full_path)
                if manifest_err is not None:
                    resolution_errors.append(
                        f"Module '{mod_cfg.module_id}' ('{full_path}') "
                        f"has an invalid manifest: {manifest_err}"
                    )
                    return None
                ns_err = catalog.get_namespace_error(full_path)
                ns_prefix = full_path.split(".", 1)[0]
                if ns_err is not None and ns_prefix not in catalog.configured_roots:
                    resolution_errors.append(
                        f"Module '{mod_cfg.module_id}' ('{full_path}') "
                        f"could not be resolved: {ns_err}"
                    )
                    return None
                ns_res = catalog.namespace_resolution
                if (
                    ns_res is not None
                    and ns_res.strict_allowlist
                    and ns_prefix not in catalog.namespaces
                    and ns_prefix not in ns_res.allowed_namespaces
                ):
                    if is_known_installed_namespace(ns_prefix):
                        resolution_errors.append(
                            f"Module '{mod_cfg.module_id}' has invalid or undiscoverable type "
                            f"'{full_path}': namespace '{ns_prefix}' is installed but not listed "
                            f"in 'data.namespaces'. Add '- name: {ns_prefix}' under "
                            f"'data.namespaces' in config.yaml."
                        )
                    else:
                        resolution_errors.append(
                            f"Module '{mod_cfg.module_id}' has invalid or undiscoverable type "
                            f"'{full_path}': namespace '{ns_prefix}' is not listed in "
                            f"'data.namespaces'. Register '{ns_prefix}' under "
                            f"'data.namespaces' in config.yaml."
                        )
                    return None
                valid_types = sorted(catalog.blueprints.keys())
                matches = difflib.get_close_matches(full_path, valid_types)
                suggestion = f" Did you mean one of these: {matches}?" if matches else ""
                ns_note = (
                    f" (Note: an extension entry point for namespace '{ns_prefix}' "
                    f"also failed to load: {ns_err})"
                    if ns_err is not None
                    else ""
                )
                resolution_errors.append(
                    f"Module '{mod_cfg.module_id}' has invalid or undiscoverable type "
                    f"'{full_path}'.{suggestion} Please verify the directory path, "
                    f"spelling, or manifest.yaml configuration.{ns_note}"
                )
            return None

        manifest_cat = blueprint.manifest.category
        if is_foundation and manifest_cat != ModuleCategory.FOUNDATION:
            if mod_cfg.enabled:
                resolution_errors.append(
                    f"Module '{mod_cfg.module_id}' is declared under 'foundation' in config.yaml, "
                    f"but blueprint '{full_path}' has category '{manifest_cat.value}'."
                )
            return None
        if not is_foundation and manifest_cat == ModuleCategory.FOUNDATION:
            if mod_cfg.enabled:
                resolution_errors.append(
                    f"Module '{mod_cfg.module_id}' is declared under 'product' in config.yaml, "
                    f"but blueprint '{full_path}' has category 'foundation'."
                )
            return None

        try:
            builder_cls = builder_resolver.resolve_module_builder(
                blueprint.manifest,
                blueprint=blueprint,
            )
        except CortexError as exc:
            if mod_cfg.enabled:
                resolution_errors.append(
                    f"Failed to resolve builder for module '{mod_cfg.module_id}' "
                    f"('{full_path}'): {exc}"
                )
            return None

        ns_res = catalog.namespace_resolution
        if ns_res is not None and ns_res.strict_allowlist:
            unlisted = [
                ns
                for ns in builder_cls.mro_namespaces()
                if ns not in ns_res.allowed_namespaces and is_known_installed_namespace(ns)
            ]
            if unlisted:
                if mod_cfg.enabled:
                    hint = ", ".join(f"'- name: {ns}'" for ns in unlisted)
                    resolution_errors.append(
                        f"Builder '{builder_cls.__name__}' for module '{mod_cfg.module_id}' "
                        f"('{full_path}') inherits from namespace(s) "
                        f"{', '.join(repr(ns) for ns in unlisted)} not listed in "
                        f"'data.namespaces', so their shared includes and assertions would be "
                        f"unavailable. Add {hint} under 'data.namespaces' in config.yaml."
                    )
                return None

        # Validate moduleSettings via builder_cls.module_settings_schema_cls
        raw_mod_settings: Mapping[str, Any] | None = mod_cfg.module_settings
        validated_mod_settings: pydantic.BaseModel | Mapping[str, Any] | None = None
        mod_settings_valid = True
        mod_settings_schema = builder_cls.module_settings_schema_cls
        if mod_settings_schema is not None:
            if raw_mod_settings is None:
                if mod_cfg.enabled:
                    try:
                        validated_mod_settings = mod_settings_schema.model_validate({})
                    except Exception as exc:  # noqa: BLE001
                        mod_settings_valid = False
                        resolution_errors.append(
                            f"Invalid or missing 'moduleSettings' for module "
                            f"'{mod_cfg.module_id}': {exc}"
                        )
                else:
                    try:
                        validated_mod_settings = mod_settings_schema.model_validate({})
                    except Exception:  # noqa: BLE001
                        mod_settings_valid = False
            else:
                try:
                    validated_mod_settings = mod_settings_schema.model_validate(raw_mod_settings)
                except Exception as exc:  # noqa: BLE001
                    mod_settings_valid = False
                    validated_mod_settings = MappingProxyType(dict(raw_mod_settings))
                    if mod_cfg.enabled:
                        resolution_errors.append(
                            f"Invalid 'moduleSettings' for module '{mod_cfg.module_id}': {exc}"
                        )
        elif raw_mod_settings is not None:
            validated_mod_settings = MappingProxyType(dict(raw_mod_settings))

        base_variant, has_variant_error = _extract_module_variant(
            builder_cls=builder_cls,
            module_settings=validated_mod_settings,
            mod_settings_valid=mod_settings_valid,
            module_id=mod_cfg.module_id,
            enabled=mod_cfg.enabled,
            resolution_errors=resolution_errors,
        )

        # Validate tableSettings via builder_cls.table_settings_schema
        has_explicit_ts = mod_cfg.inline_table_settings is not None or bool(mod_cfg.table_settings)
        default_file = blueprint.module_dir / "table_settings.default.yaml"
        has_default_file = default_file.exists()
        ts_schema = builder_cls.table_settings_schema
        is_ts_configured = has_explicit_ts or has_default_file or (ts_schema is None)
        has_ts_error = ts_failed

        raw_default_ts: Any = None
        default_load_exc: Exception | None = None
        if has_default_file and (not ts_failed or not is_foundation):
            try:
                raw_default_ts = load_yaml(default_file) or {}
            except Exception as exc:  # noqa: BLE001
                default_load_exc = exc

        has_ts_source = raw_ts is not None
        if raw_ts is None and not ts_failed and has_default_file:
            ts_file = default_file
            ts_source_desc = f"default file '{default_file}'"
            has_ts_source = True
            if default_load_exc is not None:
                if mod_cfg.enabled:
                    resolution_errors.append(
                        f"Failed to load default table settings for module "
                        f"'{mod_cfg.module_id}': {default_load_exc}"
                    )
                has_ts_error = True
            else:
                raw_ts = raw_default_ts

        is_versioned_ts_schema = isinstance(ts_schema, type) and issubclass(
            ts_schema, VersionedProductTableSettings
        )
        known_variants: frozenset[str] = frozenset()
        if not is_foundation and getattr(builder_cls, "requires_variant", False):
            known_variants = _compute_blueprint_known_variants(
                blueprint=blueprint,
                raw_default_ts=raw_default_ts if default_load_exc is None else None,
                is_versioned_ts_schema=is_versioned_ts_schema,
            )

        allowed_sections_override: frozenset[str] | None = None
        if (
            is_versioned_ts_schema
            and getattr(ts_schema, "_allowed_sections", None) is None
            and known_variants
        ):
            allowed_sections_override = frozenset({"common"}) | known_variants

        validated_ts: TableSettingsProtocol
        if raw_ts is not None and ts_schema is not None:
            bad_section_key: str | None = None
            if allowed_sections_override is not None and isinstance(raw_ts, Mapping):
                for raw_k in raw_ts:
                    if isinstance(raw_k, str) and raw_k.lower() not in allowed_sections_override:
                        bad_section_key = raw_k
                        break
            if bad_section_key is not None and allowed_sections_override is not None:
                allowed_str = ", ".join(sorted(allowed_sections_override))
                if mod_cfg.enabled:
                    resolution_errors.append(
                        f"Invalid table settings format in {ts_source_desc} for module "
                        f"'{mod_cfg.module_id}': Unsupported section '{bad_section_key}' in "
                        f"versioned product table settings; expected one of: {allowed_str}"
                    )
                has_ts_error = True
                validated_ts = _instantiate_empty_table_settings(
                    ts_schema, is_foundation=is_foundation
                )
            else:
                try:
                    raw_validated = ts_schema.model_validate(raw_ts)
                    required_protocol = (
                        FoundationTableSettingsProtocol
                        if is_foundation
                        else ProductTableSettingsProtocol
                    )
                    if not isinstance(raw_validated, required_protocol):
                        raise CortexConfigError(
                            f"Table settings schema '{ts_schema.__name__}' for builder "
                            f"'{builder_cls.__name__}' does not implement "
                            f"{required_protocol.__name__}."
                        )
                    validated_ts = raw_validated
                except Exception as exc:  # noqa: BLE001
                    if mod_cfg.enabled:
                        resolution_errors.append(
                            f"Invalid table settings format in {ts_source_desc} for module "
                            f"'{mod_cfg.module_id}': {exc}"
                        )
                    has_ts_error = True
                    validated_ts = _instantiate_empty_table_settings(
                        ts_schema, is_foundation=is_foundation
                    )
        elif raw_ts is not None and ts_schema is None:
            validated_ts = _EmptyTableSettings()
        else:
            validated_ts = (
                _instantiate_empty_table_settings(ts_schema, is_foundation=is_foundation)
                if has_ts_source
                else _EmptyTableSettings()
            )

        default_validated_ts: TableSettingsProtocol | None = None
        if (
            not is_foundation
            and has_explicit_ts
            and has_default_file
            and ts_schema is not None
            and not has_ts_error
        ):
            try:
                if default_load_exc is not None:
                    raise default_load_exc
                parsed_def = ts_schema.model_validate(raw_default_ts)
                if isinstance(parsed_def, ProductTableSettingsProtocol):
                    default_validated_ts = parsed_def
            except Exception as exc:  # noqa: BLE001
                if mod_cfg.enabled:
                    resolution_errors.append(
                        f"Invalid default table settings in '{default_file}' for module "
                        f"'{mod_cfg.module_id}': {exc}"
                    )
                has_ts_error = True
        elif (
            is_foundation
            and has_explicit_ts
            and has_default_file
            and ts_schema is not None
            and not has_ts_error
            and not getattr(mod_cfg, "external", False)
            and default_load_exc is None
        ):
            try:
                parsed_def = ts_schema.model_validate(raw_default_ts)
                if isinstance(parsed_def, FoundationTableSettingsProtocol):
                    default_validated_ts = parsed_def
            except (
                OSError,
                ValueError,
                TypeError,
                pydantic.ValidationError,
                CortexConfigError,
            ) as exc:
                logger.debug(
                    "Skipping foundation default table settings diff for module '%s': %s",
                    mod_cfg.module_id,
                    exc,
                )

        resolved_mod_dir = blueprint.module_dir.resolve()
        candidate_ns_roots = (
            *catalog.namespace_roots.get(blueprint.namespace, ()),
            *discover_builtin_namespace_roots().get(blueprint.namespace, ()),
        )
        ns_root = next(
            (r for r in candidate_ns_roots if resolved_mod_dir.is_relative_to(r.resolve())),
            None,
        ) or (catalog.configured_roots.get(blueprint.namespace) or blueprint.module_dir.parent)
        definitions_dir = _compute_definitions_dir(
            blueprint=blueprint,
            ns_root=ns_root,
            module_id=mod_cfg.module_id,
            is_foundation=is_foundation,
        )

        return _DraftModule(
            mod_cfg=mod_cfg,
            is_foundation=is_foundation,
            blueprint=blueprint,
            namespace_root=ns_root,
            definitions_dir=definitions_dir,
            builder_cls=builder_cls,
            module_settings=validated_mod_settings,
            table_settings=validated_ts,
            default_table_settings=default_validated_ts,
            table_settings_file=ts_file,
            base_variant=base_variant,
            has_explicit_table_settings=has_explicit_ts,
            is_table_settings_configured=is_ts_configured,
            has_table_settings_error=has_ts_error,
            has_variant_error=has_variant_error,
            known_variants=known_variants,
        )

    @classmethod
    def _extract_minimal_cycles(
        cls,
        *,
        draft_by_id: Mapping[str, _DraftModule],
        enabled_ids: set[str],
    ) -> tuple[list[tuple[str, ...]], set[tuple[str, str]]]:
        """Runs 3-color DFS extracting minimal A -> B -> A cycles without blaming sinks."""
        color: dict[str, int] = {m_id: 0 for m_id in enabled_ids}
        stack: list[str] = []
        idx_in_stack: dict[str, int] = {}
        seen_canonical: set[tuple[str, ...]] = set()
        cycle_paths: list[tuple[str, ...]] = []
        back_edges: set[tuple[str, str]] = set()

        def _dfs(node_id: str) -> None:
            color[node_id] = 1
            idx_in_stack[node_id] = len(stack)
            stack.append(node_id)

            for target_id in draft_by_id[node_id].mod_cfg.dependency_bindings.values():
                if target_id not in enabled_ids:
                    continue
                state = color[target_id]
                if state == 1:
                    back_edges.add((node_id, target_id))
                    start = idx_in_stack[target_id]
                    minimal = tuple(stack[start:] + [target_id])
                    body = minimal[:-1]
                    min_pos = min(range(len(body)), key=lambda i: body[i])
                    canonical = body[min_pos:] + body[:min_pos]
                    if canonical not in seen_canonical:
                        seen_canonical.add(canonical)
                        cycle_paths.append(minimal)
                elif state == 0:
                    _dfs(target_id)

            stack.pop()
            del idx_in_stack[node_id]
            color[node_id] = 2

        for m_id in draft_by_id:
            if m_id in enabled_ids and color[m_id] == 0:
                _dfs(m_id)

        return cycle_paths, back_edges

    @classmethod
    def _compute_domain_variants(
        cls,
        *,
        draft_by_id: Mapping[str, _DraftModule],
        catalogs_by_id: Mapping[str, ResolvedCatalog],
        builder_resolver: BuilderResolver,
        cycle_back_edges: set[tuple[str, str]],
    ) -> tuple[dict[str, Mapping[str, frozenset[str]]], dict[str, str]]:
        memo: dict[str, Mapping[str, frozenset[str]]] = {}
        fallback_memo: dict[str, str] = {}

        def _resolve_for(m_id: str, visiting: set[str]) -> Mapping[str, frozenset[str]]:
            if m_id in memo:
                return memo[m_id]
            if m_id in visiting:
                return MappingProxyType({})

            visiting_next = visiting | {m_id}
            draft = draft_by_id[m_id]
            acc: dict[str, set[str]] = {}
            upstream_fallbacks: set[str] = set()

            if draft.base_variant is not None:
                acc.setdefault(draft.base_variant.domain, set()).add(
                    draft.base_variant.value.lower()
                )

            consumer_enabled = draft.mod_cfg.enabled

            for dep_key, binding_val in draft.mod_cfg.dependency_bindings.items():
                del dep_key
                if not binding_val:
                    continue
                cat_id = match_catalog_binding_id(binding_val, catalogs_by_id)
                if cat_id is not None:
                    cat = catalogs_by_id[cat_id]
                    if not consumer_enabled or cat.enabled:
                        for dom, val in cat.variants.items():
                            acc.setdefault(dom, set()).add(val.lower())
                    continue

                if (m_id, binding_val) in cycle_back_edges:
                    continue
                up_draft = draft_by_id.get(binding_val)
                if up_draft is None:
                    continue
                if consumer_enabled and not up_draft.mod_cfg.enabled:
                    continue

                up_variants = _resolve_for(binding_val, visiting_next)
                for dom, vals in up_variants.items():
                    acc.setdefault(dom, set()).update(vals)
                if binding_val in fallback_memo:
                    upstream_fallbacks.add(fallback_memo[binding_val])

            # Fallback for catalog-bound consumers with unambiguous single-version deps
            own_domain = draft.builder_cls.variant_domain
            requires_var = bool(getattr(draft.builder_cls, "requires_variant", False))
            default_cand_vers: set[str] | None = None
            has_non_variant_default_dep = False
            if draft.blueprint.manifest.dependencies:
                candidate_intersection: dict[str, set[str]] = {}
                has_non_variant_module_dep: set[str] = set()
                for dep_key, binding_val in draft.mod_cfg.dependency_bindings.items():
                    if not binding_val:
                        continue
                    dep_info = draft.blueprint.manifest.dependencies.get(dep_key)
                    if dep_info is None or not dep_info.supported_versions:
                        continue
                    up_draft_cand = draft_by_id.get(binding_val)
                    edge_dom = resolve_dependency_edge_domain(
                        upstream_builder_cls=(
                            up_draft_cand.builder_cls if up_draft_cand is not None else None
                        ),
                        dep_info=dep_info,
                        consumer_builder_cls=draft.builder_cls,
                        builder_resolver=builder_resolver,
                    )
                    target_dom = edge_dom or own_domain
                    cat_id = match_catalog_binding_id(binding_val, catalogs_by_id)
                    if target_dom is not None:
                        if target_dom in acc:
                            continue
                        if cat_id is not None:
                            if consumer_enabled and not catalogs_by_id[cat_id].enabled:
                                continue
                            vers = {v.lower() for v in dep_info.supported_versions}
                            if target_dom not in candidate_intersection:
                                candidate_intersection[target_dom] = vers
                            else:
                                candidate_intersection[target_dom] &= vers
                        elif up_draft_cand is not None:
                            if consumer_enabled and not up_draft_cand.mod_cfg.enabled:
                                continue
                            has_non_variant_module_dep.add(target_dom)
                    elif requires_var and not acc:
                        if cat_id is not None:
                            if consumer_enabled and not catalogs_by_id[cat_id].enabled:
                                continue
                            vers = {v.lower() for v in dep_info.supported_versions}
                            if default_cand_vers is None:
                                default_cand_vers = vers
                            else:
                                default_cand_vers &= vers
                        elif up_draft_cand is not None and binding_val not in fallback_memo:
                            if consumer_enabled and not up_draft_cand.mod_cfg.enabled:
                                continue
                            has_non_variant_default_dep = True

                for target_dom, cand_vers in candidate_intersection.items():
                    if target_dom not in has_non_variant_module_dep and len(cand_vers) == 1:
                        acc[target_dom] = cand_vers

            if requires_var and own_domain is None and not acc:
                if len(upstream_fallbacks) == 1:
                    fallback_memo[m_id] = next(iter(upstream_fallbacks))
                elif (
                    not upstream_fallbacks
                    and default_cand_vers is not None
                    and not has_non_variant_default_dep
                    and len(default_cand_vers) == 1
                ):
                    fallback_memo[m_id] = next(iter(default_cand_vers))

            frozen = MappingProxyType({k: frozenset(v) for k, v in acc.items() if v})
            memo[m_id] = frozen
            return frozen

        for m_id in draft_by_id:
            _resolve_for(m_id, set())
        return memo, fallback_memo

    @classmethod
    def _compute_variant_error_domains(
        cls,
        *,
        draft_by_id: Mapping[str, _DraftModule],
        variants_by_id: Mapping[str, Mapping[str, frozenset[str]]],
        catalogs_by_id: Mapping[str, ResolvedCatalog],
        cycle_back_edges: set[tuple[str, str]],
    ) -> dict[str, frozenset[str]]:
        memo: dict[str, frozenset[str]] = {}

        def _resolve_for(m_id: str, visiting: set[str]) -> frozenset[str]:
            if m_id in memo:
                return memo[m_id]
            if m_id in visiting:
                return frozenset()

            visiting_next = visiting | {m_id}
            draft = draft_by_id[m_id]
            acc: set[str] = set()

            own_dom = draft.builder_cls.variant_domain
            if draft.has_variant_error and own_dom is not None:
                acc.add(own_dom)

            consumer_enabled = draft.mod_cfg.enabled

            for binding_val in draft.mod_cfg.dependency_bindings.values():
                if not binding_val:
                    continue
                if match_catalog_binding_id(binding_val, catalogs_by_id) is not None:
                    continue
                if (m_id, binding_val) in cycle_back_edges:
                    continue
                up_draft = draft_by_id.get(binding_val)
                if up_draft is None:
                    continue
                if consumer_enabled and not up_draft.mod_cfg.enabled:
                    continue

                acc.update(_resolve_for(binding_val, visiting_next))

            mod_variants = variants_by_id.get(m_id, MappingProxyType({}))
            resolved_single_domains = {dom for dom, vals in mod_variants.items() if len(vals) == 1}
            frozen = frozenset(acc - resolved_single_domains)
            memo[m_id] = frozen
            return frozen

        for m_id in draft_by_id:
            _resolve_for(m_id, set())
        return memo

    @classmethod
    def _validate_security_semantics(
        cls,
        *,
        global_config: GlobalConfig,
        enabled_foundations: Sequence[ResolvedFoundationModule],
        enabled_products: Sequence[ResolvedProductModule],
        resolution_errors: list[str],
    ) -> None:
        """Validates security policyTag aliases and VIEW security misuse at resolution."""
        sec = get_global_security(global_config)
        if sec is None or not sec.enabled:
            return

        for d_rule in sec.domain_rules:
            if not d_rule.enabled:
                continue
            for tag_idx, tag_rule in enumerate(d_rule.column_tags):
                if not tag_rule.enabled:
                    continue
                try:
                    resolve_policy_tag_uri(
                        tag_rule.policy_tag,
                        sec,
                        context=f"domainRules['{d_rule.name}'].columnTags[{tag_idx}]",
                    )
                except CortexConfigError as exc:
                    resolution_errors.append(str(exc))

        def _validate_t3_aliases(t_sec: Any, *, table_name: str, module_id: str) -> None:
            for col_name, override in t_sec.column_tags.items():
                if override.policy_tag is None:
                    continue
                try:
                    resolve_policy_tag_uri(
                        override.policy_tag,
                        sec,
                        context=(
                            f"security.columnTags['{col_name}'] on table '{table_name}' "
                            f"(module '{module_id}')"
                        ),
                    )
                except CortexConfigError as exc:
                    resolution_errors.append(str(exc))

        for f_node in enabled_foundations:
            if f_node.external or f_node.has_table_settings_error:
                continue
            for f_item in extract_foundation_table_items(
                f_node.table_settings, version=f_node.active_variant
            ):
                if getattr(f_item, "enabled", True) is False:
                    continue
                t_sec = f_item.target.security if getattr(f_item, "target", None) else None
                if t_sec is None or not t_sec.enabled:
                    continue
                t_name = getattr(f_item, "resolved_target_table_name", f_node.module_id).lower()
                _validate_t3_aliases(t_sec, table_name=t_name, module_id=f_node.module_id)

        for p_node in enabled_products:
            if p_node.has_table_settings_error:
                continue
            has_active_t2 = any(
                d_rule.enabled
                and domain_rule_matches_module(
                    d_rule,
                    module_id=p_node.module_id,
                    module_path=p_node.module_path,
                )
                and (
                    any(t.enabled for t in d_rule.column_tags)
                    or any(
                        rf.enabled and rf.filter_predicate for rf in d_rule.mandatory_row_filters
                    )
                )
                for d_rule in sec.domain_rules
            )
            default_mt = getattr(p_node.builder_cls, "default_materialization_type", None)
            published_set = set(p_node.published_tables or ())
            checked_pub_names: set[str] = set()
            if p_node.effective_table_settings is not None:
                for stem, p_item in p_node.effective_table_settings.items():
                    if not p_item.enabled:
                        continue
                    pub_name = p_item.table_name or stem
                    checked_pub_names.add(pub_name)
                    is_published = not published_set or pub_name in published_set
                    t_sec = p_item.security
                    has_active_t3 = t_sec is not None and (
                        not t_sec.enabled
                        or bool(t_sec.column_tags)
                        or any(p.enabled for p in t_sec.row_access_policies)
                    )
                    eff_mt = p_node.table_materializations.get(
                        pub_name
                    ) or _resolve_definition_materialization(
                        table_item=p_item,
                        default_materialization_type=default_mt,
                    )
                    if eff_mt is None and ((has_active_t2 and is_published) or has_active_t3):
                        resolution_errors.append(
                            f"Materialization type for table '{pub_name}' in module "
                            f"'{p_node.module_id}' is not declared in table settings while Row- "
                            "or Column-Level Security is in scope."
                        )
                    if eff_mt == MaterializationType.VIEW.value:
                        if t_sec is not None and (
                            not t_sec.enabled
                            or bool(t_sec.column_tags)
                            or bool(t_sec.row_access_policies)
                        ):
                            resolution_errors.append(
                                f"Table '{pub_name}' in module '{p_node.module_id}' has "
                                "materializationType 'view' and cannot declare explicit Row- "
                                "or Column-Level Security settings."
                            )
                        continue
                    if t_sec is not None and t_sec.enabled:
                        _validate_t3_aliases(t_sec, table_name=pub_name, module_id=p_node.module_id)
            if has_active_t2:
                for pub_name in p_node.published_tables or ():
                    if (
                        pub_name not in checked_pub_names
                        and p_node.table_materializations.get(pub_name) is None
                    ):
                        resolution_errors.append(
                            f"Materialization type for table '{pub_name}' in module "
                            f"'{p_node.module_id}' is not declared in table settings while Row- "
                            "or Column-Level Security is in scope."
                        )

    @classmethod
    def _build_draft_assertion_search_dirs(
        cls,
        *,
        draft: _DraftModule,
        eff_config_dir: pathlib.Path,
        eff_workspace_root: pathlib.Path,
        namespace_root_tiers: Mapping[str, tuple[pathlib.Path, ...]],
        warned_legacy_dirs: set[pathlib.Path] | None = None,
        resolution_errors: list[str] | None = None,
    ) -> list[pathlib.Path]:
        ns_roots = namespace_root_tiers.get(draft.blueprint.namespace) or (draft.namespace_root,)
        get_shared_dirs = getattr(draft.builder_cls, "get_shared_assertion_dirs", None)
        try:
            shared_dirs = get_shared_dirs() if callable(get_shared_dirs) else ()
        except Exception as exc:  # noqa: BLE001
            if draft.mod_cfg.enabled and resolution_errors is not None:
                err_msg = (
                    f"Failed to resolve shared assertion directories for module "
                    f"'{draft.mod_cfg.module_id}' via "
                    f"{draft.builder_cls.__name__}.get_shared_assertion_dirs(): {exc}"
                )
                if err_msg not in resolution_errors:
                    resolution_errors.append(err_msg)
            shared_dirs = ()
        return build_assertion_search_dirs(
            draft.blueprint.module_dir / "annotations",
            table_settings_file=draft.table_settings_file,
            base_dir=eff_workspace_root,
            config_dir=eff_config_dir,
            shared_assertion_dirs=shared_dirs,
            namespace_root=draft.namespace_root,
            namespace_roots=ns_roots,
            warned_legacy_dirs=warned_legacy_dirs,
        )

    @classmethod
    def _compute_foundation_active_table_items(
        cls,
        *,
        draft: _DraftModule,
        active_variant: str | None,
        required_tables: frozenset[str] | None,
        eff_config_dir: pathlib.Path,
        eff_workspace_root: pathlib.Path,
        namespace_root_tiers: Mapping[str, tuple[pathlib.Path, ...]],
        warned_legacy_dirs: set[pathlib.Path],
        resolution_errors: list[str] | None = None,
    ) -> tuple[FoundationTableItemProtocol, ...]:
        """Computes canonical active foundation table items for a resolved foundation module."""
        if (
            not draft.is_table_settings_configured
            or draft.has_table_settings_error
            or draft.table_settings is None
        ):
            return ()
        raw_items = [
            item
            for item in extract_foundation_table_items(
                draft.table_settings,
                version=active_variant,
            )
            if getattr(item, "enabled", True) is not False
        ]
        if not raw_items:
            return ()
        if required_tables is None:
            return tuple(cast(Sequence[FoundationTableItemProtocol], raw_items))

        f_search_dirs = cls._build_draft_assertion_search_dirs(
            draft=draft,
            eff_config_dir=eff_config_dir,
            eff_workspace_root=eff_workspace_root,
            namespace_root_tiers=namespace_root_tiers,
            warned_legacy_dirs=warned_legacy_dirs,
            resolution_errors=resolution_errors,
        )
        filter_fn = getattr(
            draft.builder_cls,
            "filter_required_tables",
            FoundationBuilder.filter_required_tables,
        )
        filtered = filter_fn(
            raw_items,
            required_tables,
            search_dirs=f_search_dirs,
        )
        return tuple(cast(Sequence[FoundationTableItemProtocol], filtered))

    @classmethod
    def _compute_required_tables_lattice(
        cls,
        *,
        global_config: GlobalConfig,
        eff_config_dir: pathlib.Path,
        eff_workspace_root: pathlib.Path,
        draft_by_id: Mapping[str, _DraftModule],
        enabled_ids: set[str],
        catalogs_by_id: Mapping[str, ResolvedCatalog],
        variants_by_id: Mapping[str, Mapping[str, frozenset[str]]],
        fallback_active_variants: Mapping[str, str] = MappingProxyType({}),
        product_table_resolutions: Mapping[str, _ProductTableResolution],
        builder_resolver: BuilderResolver,
        cycle_back_edges: set[tuple[str, str]],
        namespace_root_tiers: Mapping[str, tuple[pathlib.Path, ...]] = MappingProxyType({}),
        resolution_errors: list[str] | None = None,
        warned_legacy_assertion_dirs: set[pathlib.Path] | None = None,
    ) -> tuple[dict[str, frozenset[str] | None], dict[str, dict[str, tuple[str, ...]]]]:
        """Computes downstream -> upstream absorbing lattice and RLS upstream table refs."""
        state: dict[str, set[str] | None | object] = {}
        for m_id in enabled_ids:
            draft = draft_by_id[m_id]
            state[m_id] = _UNREFERENCED if draft.is_foundation else None

        postorder = cls._topological_postorder_enabled(
            draft_by_id=draft_by_id,
            enabled_ids=enabled_ids,
            cycle_back_edges=cycle_back_edges,
        )

        def _variant_of(m_id: str, domain: str | None) -> str | None:
            if not domain:
                return None
            vals = variants_by_id.get(m_id, {}).get(domain)
            if vals and len(vals) == 1:
                return next(iter(vals))
            return None

        def _active_ver_of(m_id: str, mod_draft: _DraftModule) -> str | None:
            return resolve_builder_active_variant(
                cast(type[ModuleBuilderProtocol], mod_draft.builder_cls),
                variants_by_id.get(m_id, {}),
            ) or fallback_active_variants.get(m_id)

        assertions_enabled = global_config.data.assertions_enabled
        warned_dirs: set[pathlib.Path] = (
            warned_legacy_assertion_dirs if warned_legacy_assertion_dirs is not None else set()
        )
        datasets_by_id = {d.id: d for d in global_config.data.datasets}
        security_upstream_refs_by_id: dict[str, dict[str, tuple[str, ...]]] = {}

        def _security_refs_for(
            m_id: str,
            mod_draft: _DraftModule,
            *,
            retained_tables: set[str] | None = None,
        ) -> list[tuple[str, ...]]:
            eff_map = (
                product_table_resolutions[m_id].effective_map
                if not mod_draft.is_foundation and m_id in product_table_resolutions
                else None
            )
            return collect_module_security_refs(
                global_config,
                module_id=mod_draft.mod_cfg.module_id,
                module_path=mod_draft.mod_cfg.namespaced_type,
                table_settings=mod_draft.table_settings,
                effective_table_settings=eff_map,
                active_variant=_active_ver_of(m_id, mod_draft),
                is_foundation=mod_draft.is_foundation,
                retained_foundation_tables=retained_tables,
            )

        enabled_tables_cache: dict[tuple[str, str | None], set[str]] = {}

        def _draft_enabled_tables(m_id: str, mod_draft: _DraftModule, ver: str | None) -> set[str]:
            cache_key = (m_id, ver)
            if cache_key in enabled_tables_cache:
                return enabled_tables_cache[cache_key]
            if not mod_draft.is_foundation and m_id in product_table_resolutions:
                res = {t.lower() for t in product_table_resolutions[m_id].published_tables}
                enabled_tables_cache[cache_key] = res
                return res
            if mod_draft.has_table_settings_error:
                enabled_tables_cache[cache_key] = set()
                return set()
            try:
                res = extract_enabled_tables(
                    mod_draft.table_settings,
                    version=ver,
                    lowercase=True,
                    include_source_aliases=True,
                )
            except Exception as exc:  # noqa: BLE001
                mod_draft.has_table_settings_error = True
                if mod_draft.mod_cfg.enabled and resolution_errors is not None:
                    resolution_errors.append(
                        f"Failed to evaluate table settings for module "
                        f"'{mod_draft.mod_cfg.module_id}': {exc}"
                    )
                res = set()
            enabled_tables_cache[cache_key] = res
            return res

        def _target_dataset_coords(
            mod_draft: _DraftModule,
        ) -> tuple[str | None, DatasetConfig | None]:
            if mod_draft.is_foundation:
                f_cfg = cast(DataFoundationModuleConfig, mod_draft.mod_cfg)
                ds_id = f_cfg.data_source_id if f_cfg.external else f_cfg.data_target_id
            else:
                p_cfg = cast(DataProductModuleConfig, mod_draft.mod_cfg)
                ds_id = p_cfg.data_target_id
            return ds_id, (datasets_by_id.get(ds_id) if ds_id else None)

        for consumer_id in reversed(postorder):
            consumer = draft_by_id[consumer_id]
            manifest_deps = consumer.blueprint.manifest.dependencies
            consumer_retained = (
                cast(set[str], state[consumer_id])
                if consumer.is_foundation and isinstance(state[consumer_id], set)
                else None
            )
            consumer_sec_refs = _security_refs_for(
                consumer_id,
                consumer,
                retained_tables=consumer_retained,
            )

            # Lazily compute assertion-referenced tables for this consumer if needed
            consumer_assertion_refs: list[str] | None = None
            consumer_sec_by_dep = security_upstream_refs_by_id.setdefault(consumer_id, {})

            for dep_key, dep_info in manifest_deps.items():
                up_id = consumer.mod_cfg.dependency_bindings.get(dep_key)
                if not up_id:
                    continue
                if consumer_sec_refs:
                    cat_id = match_catalog_binding_id(up_id, catalogs_by_id)
                    if cat_id is not None and catalogs_by_id[cat_id].enabled:
                        cat_sec_refs = match_security_refs_for_dataset(
                            consumer_sec_refs,
                            dep_key=dep_key,
                        )
                        if cat_sec_refs:
                            consumer_sec_by_dep[dep_key] = tuple(cat_sec_refs)
                        continue
                if up_id not in enabled_ids or (consumer_id, up_id) in cycle_back_edges:
                    continue

                up_draft = draft_by_id[up_id]
                edge_domain = resolve_dependency_edge_domain(
                    upstream_builder_cls=up_draft.builder_cls,
                    dep_info=dep_info,
                    consumer_builder_cls=consumer.builder_cls,
                    builder_resolver=builder_resolver,
                )
                consumer_ver = (
                    _variant_of(consumer_id, edge_domain)
                    if edge_domain
                    else _active_ver_of(consumer_id, consumer)
                )
                if not dep_info.is_active_for_version(consumer_ver):
                    continue

                up_ver = (
                    _variant_of(up_id, edge_domain)
                    if edge_domain
                    else _active_ver_of(up_id, up_draft)
                ) or consumer_ver
                manifest_tables = dep_info.get_required_tables(up_ver)

                up_ds_id, up_ds = _target_dataset_coords(up_draft)
                sec_upstream = match_security_refs_for_dataset(
                    consumer_sec_refs,
                    dep_key=dep_key,
                    target_dataset_id=up_ds_id,
                    target_project_id=up_ds.project_id if up_ds else None,
                    target_physical_dataset_id=up_ds.dataset_id if up_ds else None,
                )
                if sec_upstream:
                    up_active_ver = up_ver or _active_ver_of(up_id, up_draft)
                    up_enabled = _draft_enabled_tables(up_id, up_draft, up_active_ver)
                    retained_sec = [ref_t for ref_t in sec_upstream if ref_t in up_enabled]
                    if retained_sec:
                        consumer_sec_by_dep[dep_key] = tuple(retained_sec)
                else:
                    retained_sec = []

                edge_req: set[str] | None
                if not manifest_tables:
                    edge_req = None
                else:
                    edge_req = {str(t).lower() for t in manifest_tables}
                    if assertions_enabled and consumer_assertion_refs is None:
                        consumer_active_ver = _active_ver_of(consumer_id, consumer)
                        consumer_assertion_refs = cls._extract_consumer_assertion_refs(
                            consumer=consumer,
                            consumer_ver=consumer_active_ver,
                            consumer_eff_map=(
                                product_table_resolutions[consumer_id].effective_map
                                if not consumer.is_foundation
                                and consumer_id in product_table_resolutions
                                else None
                            ),
                            eff_config_dir=eff_config_dir,
                            eff_workspace_root=eff_workspace_root,
                            namespace_root_tiers=namespace_root_tiers,
                            warned_legacy_dirs=warned_dirs,
                            resolution_errors=resolution_errors,
                        )
                    extra_refs = [*(consumer_assertion_refs or ()), *retained_sec]
                    if extra_refs:
                        up_active_ver = up_ver or _active_ver_of(up_id, up_draft)
                        up_enabled = _draft_enabled_tables(up_id, up_draft, up_active_ver)
                        for ref_t in extra_refs:
                            if ref_t in up_enabled:
                                edge_req.add(ref_t)

                cur = state[up_id]
                if cur is None or edge_req is None:
                    state[up_id] = None
                elif cur is _UNREFERENCED:
                    state[up_id] = set(edge_req)
                else:
                    cast(set[str], cur).update(edge_req)

            # Support RLS ${ref(bindingKey, table)} via non-manifest dependencyBindings as well.
            if consumer_sec_refs:
                for dep_key, binding_val in consumer.mod_cfg.dependency_bindings.items():
                    if dep_key in manifest_deps or not binding_val:
                        continue
                    cat_id = match_catalog_binding_id(binding_val, catalogs_by_id)
                    if cat_id is not None and catalogs_by_id[cat_id].enabled:
                        cat_sec_refs = match_security_refs_for_dataset(
                            consumer_sec_refs,
                            dep_key=dep_key,
                        )
                        if cat_sec_refs:
                            consumer_sec_by_dep[dep_key] = tuple(cat_sec_refs)
                        continue
                    if (
                        binding_val not in enabled_ids
                        or (
                            consumer_id,
                            binding_val,
                        )
                        in cycle_back_edges
                    ):
                        continue
                    up_draft = draft_by_id[binding_val]
                    up_ds_id, up_ds = _target_dataset_coords(up_draft)
                    sec_upstream = match_security_refs_for_dataset(
                        consumer_sec_refs,
                        dep_key=dep_key,
                        target_dataset_id=up_ds_id,
                        target_project_id=up_ds.project_id if up_ds else None,
                        target_physical_dataset_id=up_ds.dataset_id if up_ds else None,
                    )
                    if not sec_upstream:
                        continue
                    up_enabled = _draft_enabled_tables(
                        binding_val, up_draft, _active_ver_of(binding_val, up_draft)
                    )
                    retained_sec = [ref_t for ref_t in sec_upstream if ref_t in up_enabled]
                    if retained_sec:
                        consumer_sec_by_dep[dep_key] = tuple(retained_sec)
                        cur_up = state[binding_val]
                        if isinstance(cur_up, set):
                            cur_up.update(retained_sec)

        def _effective_retained_foundation_tables(
            f_id: str,
            f_draft: _DraftModule,
            base_required: set[str],
        ) -> set[str]:
            if f_draft.has_table_settings_error or f_draft.table_settings is None:
                return set(base_required)
            raw_items = [
                it
                for it in extract_foundation_table_items(
                    f_draft.table_settings,
                    version=_active_ver_of(f_id, f_draft),
                )
                if getattr(it, "enabled", True) is not False
            ]
            if not raw_items:
                return set(base_required)

            f_search_dirs = cls._build_draft_assertion_search_dirs(
                draft=f_draft,
                eff_config_dir=eff_config_dir,
                eff_workspace_root=eff_workspace_root,
                namespace_root_tiers=namespace_root_tiers,
                warned_legacy_dirs=warned_dirs,
                resolution_errors=resolution_errors,
            )
            expand_fn = getattr(
                f_draft.builder_cls,
                "expand_required_table_names",
                FoundationBuilder.expand_required_table_names,
            )
            return expand_fn(
                raw_items,
                base_required,
                search_dirs=f_search_dirs,
            )

        # Fixed-point pass for direct datasetId / (project, dataset) / self-sibling RLS refs
        # targeting pruned foundation modules, scoped strictly to retained foundation tables
        # (including deployAlways items and foundation-level assertion parent tables).
        pruned_foundations = [
            f_id
            for f_id in enabled_ids
            if draft_by_id[f_id].is_foundation and isinstance(state[f_id], set)
        ]
        if pruned_foundations:
            foundation_coords = {
                f_id: (
                    *_target_dataset_coords(draft_by_id[f_id]),
                    _draft_enabled_tables(
                        f_id, draft_by_id[f_id], _active_ver_of(f_id, draft_by_id[f_id])
                    ),
                )
                for f_id in pruned_foundations
            }

            changed = True
            while changed:
                changed = False
                for m_id in reversed(postorder):
                    m_draft = draft_by_id[m_id]
                    if m_draft.is_foundation and state[m_id] is _UNREFERENCED:
                        m_retained = None
                    elif m_draft.is_foundation and isinstance(state[m_id], set):
                        m_retained = _effective_retained_foundation_tables(
                            m_id,
                            m_draft,
                            cast(set[str], state[m_id]),
                        )
                    else:
                        m_retained = None
                    m_sec_refs = _security_refs_for(m_id, m_draft, retained_tables=m_retained)
                    if not m_sec_refs:
                        continue
                    bound_to_keys: dict[str, list[str]] = {}
                    for b_key, b_val in m_draft.mod_cfg.dependency_bindings.items():
                        if b_val:
                            bound_to_keys.setdefault(b_val, []).append(b_key)

                    for f_id, (f_ds_id, f_ds, f_enabled) in foundation_coords.items():
                        cur_req = cast(set[str], state[f_id])
                        dep_keys = bound_to_keys.get(f_id, [])
                        matched: list[str] = []
                        if dep_keys:
                            for d_key in dep_keys:
                                matched.extend(
                                    match_security_refs_for_dataset(
                                        m_sec_refs,
                                        dep_key=d_key,
                                        target_dataset_id=f_ds_id,
                                        target_project_id=f_ds.project_id if f_ds else None,
                                        target_physical_dataset_id=(
                                            f_ds.dataset_id if f_ds else None
                                        ),
                                    )
                                )
                        else:
                            matched.extend(
                                match_security_refs_for_dataset(
                                    m_sec_refs,
                                    target_dataset_id=f_ds_id,
                                    target_project_id=f_ds.project_id if f_ds else None,
                                    target_physical_dataset_id=f_ds.dataset_id if f_ds else None,
                                )
                            )
                        for extra_t in matched:
                            if extra_t in f_enabled and extra_t not in cur_req:
                                cur_req.add(extra_t)
                                changed = True

        final_req: dict[str, frozenset[str] | None] = {}
        for m_id in enabled_ids:
            val = state[m_id]
            if val is None or val is _UNREFERENCED:
                final_req[m_id] = None
            elif draft_by_id[m_id].is_foundation:
                final_req[m_id] = frozenset(
                    _effective_retained_foundation_tables(
                        m_id,
                        draft_by_id[m_id],
                        cast(set[str], val),
                    )
                )
            else:
                final_req[m_id] = frozenset(cast(set[str], val))
        return final_req, security_upstream_refs_by_id

    @classmethod
    def _extract_consumer_assertion_refs(
        cls,
        *,
        consumer: _DraftModule,
        consumer_ver: str | None,
        consumer_eff_map: Mapping[str, ProductTableItem] | None = None,
        eff_config_dir: pathlib.Path,
        eff_workspace_root: pathlib.Path,
        namespace_root_tiers: Mapping[str, tuple[pathlib.Path, ...]] = MappingProxyType({}),
        warned_legacy_dirs: set[pathlib.Path] | None = None,
        resolution_errors: list[str] | None = None,
    ) -> list[str]:
        """Extracts upstream table references from enabled assertions of ``consumer`` offline."""
        refs: list[str] = []
        seen: set[str] = set()
        search_dirs = cls._build_draft_assertion_search_dirs(
            draft=consumer,
            eff_config_dir=eff_config_dir,
            eff_workspace_root=eff_workspace_root,
            namespace_root_tiers=namespace_root_tiers,
            warned_legacy_dirs=warned_legacy_dirs,
            resolution_errors=resolution_errors,
        )

        if consumer.has_table_settings_error:
            return refs

        try:
            if consumer.is_foundation:
                fnd_items = extract_foundation_table_items(
                    consumer.table_settings, version=consumer_ver
                )
                raw_assertions = [
                    (item.target.assertions if item.target else None) or item.assertions
                    for item in fnd_items
                ]
            else:
                eff_items = (
                    consumer_eff_map
                    if consumer_eff_map is not None
                    else extract_product_table_map(consumer.table_settings, version=consumer_ver)
                )
                raw_assertions = [item.assertions for item in eff_items.values() if item.enabled]
        except Exception as exc:  # noqa: BLE001
            consumer.has_table_settings_error = True
            if consumer.mod_cfg.enabled and resolution_errors is not None:
                resolution_errors.append(
                    f"Failed to extract table assertions for module "
                    f"'{consumer.mod_cfg.module_id}': {exc}"
                )
            return refs

        for assertions in raw_assertions:
            if assertions is None:
                continue
            for ref in extract_assertion_table_references(
                assertions,
                search_dirs=search_dirs,
            ):
                if ref not in seen:
                    seen.add(ref)
                    refs.append(ref)
        return refs

    @classmethod
    def _topological_postorder_enabled(
        cls,
        *,
        draft_by_id: Mapping[str, _DraftModule],
        enabled_ids: set[str],
        cycle_back_edges: set[tuple[str, str]],
    ) -> list[str]:
        visited: set[str] = set()
        order: list[str] = []

        def _visit(m_id: str) -> None:
            if m_id in visited:
                return
            visited.add(m_id)
            for up_id in draft_by_id[m_id].mod_cfg.dependency_bindings.values():
                if up_id in enabled_ids and (m_id, up_id) not in cycle_back_edges:
                    _visit(up_id)
            order.append(m_id)

        for m_id in draft_by_id:
            if m_id in enabled_ids:
                _visit(m_id)
        return order

    @classmethod
    def _topological_postorder_all(
        cls,
        *,
        drafts_ordered: Sequence[_DraftModule],
        draft_by_id: Mapping[str, _DraftModule],
        cycle_back_edges: set[tuple[str, str]],
    ) -> list[str]:
        visited: set[str] = set()
        visiting: set[str] = set()
        order: list[str] = []

        def _visit(m_id: str) -> None:
            if m_id in visited or m_id in visiting:
                return
            visiting.add(m_id)
            for up_id in draft_by_id[m_id].mod_cfg.dependency_bindings.values():
                if up_id in draft_by_id and (m_id, up_id) not in cycle_back_edges:
                    _visit(up_id)
            visiting.remove(m_id)
            visited.add(m_id)
            order.append(m_id)

        for draft in drafts_ordered:
            if draft.mod_cfg.module_id in draft_by_id:
                _visit(draft.mod_cfg.module_id)
        return order

    @classmethod
    def _build_resolved_dependencies(
        cls,
        *,
        draft: _DraftModule,
        catalogs_by_id: Mapping[str, ResolvedCatalog],
        resolved_by_id: Mapping[str, ResolvedFoundationModule | ResolvedProductModule],
        builder_resolver: BuilderResolver,
    ) -> Mapping[str, UpstreamSourceBindingProtocol]:
        deps: dict[str, UpstreamSourceBindingProtocol] = {}
        consumer_enabled = draft.mod_cfg.enabled

        for dep_key, binding_val in draft.mod_cfg.dependency_bindings.items():
            if not binding_val:
                continue
            cat_id = match_catalog_binding_id(binding_val, catalogs_by_id)
            if cat_id is not None:
                cat = catalogs_by_id[cat_id]
                if not consumer_enabled or cat.enabled:
                    dep_info = draft.blueprint.manifest.dependencies.get(dep_key)
                    dep_domain = (
                        resolve_dependency_edge_domain(
                            upstream_builder_cls=None,
                            dep_info=dep_info,
                            consumer_builder_cls=draft.builder_cls,
                            builder_resolver=builder_resolver,
                        )
                        if dep_info is not None
                        else draft.builder_cls.variant_domain
                    )
                    deps[dep_key] = ResolvedCatalogBinding(
                        binding_str=binding_val,
                        catalog=cat,
                        dependency_domain=dep_domain,
                    )
                continue

            up_node = resolved_by_id.get(binding_val)
            if up_node is not None and (not consumer_enabled or up_node.enabled):
                deps[dep_key] = up_node

        return MappingProxyType(deps)

    @classmethod
    def _build_execution_stages(
        cls,
        *,
        enabled_catalogs: tuple[ResolvedCatalog, ...],
        enabled_foundations: tuple[ResolvedFoundationModule, ...],
        enabled_products: tuple[ResolvedProductModule, ...],
        cycle_back_edges: set[tuple[str, str]],
    ) -> tuple[BuildStage, ...]:
        stages: list[BuildStage] = []
        if enabled_catalogs:
            stages.append(BuildStage(name="catalogs", nodes=enabled_catalogs))
        if enabled_foundations:
            stages.append(BuildStage(name="foundations", nodes=enabled_foundations))

        if enabled_products:
            remaining: list[ResolvedProductModule] = list(enabled_products)
            product_ids = {p.module_id for p in enabled_products}
            placed: set[str] = set()
            wave_idx = 1

            while remaining:
                ready: list[ResolvedProductModule] = []
                next_remaining: list[ResolvedProductModule] = []

                for prod in remaining:
                    unmet_upstreams = [
                        up_id
                        for up_id in prod.config.dependency_bindings.values()
                        if up_id in product_ids
                        and up_id != prod.module_id
                        and (prod.module_id, up_id) not in cycle_back_edges
                        and up_id not in placed
                    ]
                    if not unmet_upstreams:
                        ready.append(prod)
                    else:
                        next_remaining.append(prod)

                if not ready:
                    cyclic_ids = ", ".join(f"'{p.module_id}'" for p in next_remaining)
                    raise CortexConfigError(
                        f"Unresolved cyclic dependency prevented topological staging for product "
                        f"module(s): {cyclic_ids}.",
                        hint=(
                            "Break the circular dependency under 'dependencyBindings' in "
                            "config.yaml before building execution stages."
                        ),
                    )

                stages.append(BuildStage(name=f"products_wave_{wave_idx}", nodes=tuple(ready)))
                placed.update(p.module_id for p in ready)
                remaining = next_remaining
                wave_idx += 1

        return tuple(stages)

    @classmethod
    def _resolve_agents(
        cls,
        *,
        global_config: GlobalConfig,
        eff_config_dir: pathlib.Path,
        eff_workspace_root: pathlib.Path,
        resolution_errors: list[str],
    ) -> list[ResolvedAgent]:
        ca_config = global_config.conversational_analytics
        if not ca_config:
            return []

        resolved_agents: list[ResolvedAgent] = []
        for agent in ca_config.agents:
            effective_enabled = bool(ca_config.enabled and agent.enabled)
            if not effective_enabled:
                if agent.inline_agent_settings is not None:
                    copied_inline = agent.inline_agent_settings.model_copy(deep=True)
                    disp = agent.display_name or copied_inline.display_name or ""
                    resolved_agents.append(
                        ResolvedAgent(
                            agent_id=agent.agent_id,
                            enabled=False,
                            config=agent,
                            settings=copied_inline,
                            effective_display_name=disp,
                            settings_file=None,
                        )
                    )
                continue

            model: AgentSettingsModel | None = None
            base_settings_dir = eff_config_dir
            settings_file: pathlib.Path | None = None

            if agent.inline_agent_settings is not None:
                model = agent.inline_agent_settings.model_copy(deep=True)
            elif agent.agent_settings:
                path = pathlib.Path(agent.agent_settings)
                file_path = path if path.is_absolute() else (eff_config_dir / path)
                if not file_path.exists() and not path.is_absolute():
                    alt_path = eff_workspace_root / path
                    if alt_path.exists():
                        file_path = alt_path
                if not file_path.exists() and not path.is_absolute() and "agents" in path.parts:
                    agents_idx = path.parts.index("agents")
                    rel_under_agents = pathlib.Path(*path.parts[agents_idx + 1 :])
                    pkg_agents_path = (
                        pathlib.Path(__file__).resolve().parents[2] / "agents" / rel_under_agents
                    )
                    if pkg_agents_path.exists():
                        file_path = pkg_agents_path

                if not file_path.exists():
                    resolution_errors.append(
                        f"Agent settings file '{file_path}' for agent '{agent.agent_id}' "
                        "does not exist."
                    )
                    continue

                settings_file = file_path
                try:
                    raw_data = load_yaml(file_path) or {}
                except (OSError, yaml.YAMLError, CortexError) as load_error:
                    resolution_errors.append(
                        f"Failed to load agent settings file '{file_path}' for agent "
                        f"'{agent.agent_id}': {load_error}"
                    )
                    continue

                try:
                    model = AgentSettingsModel.model_validate(raw_data)
                    base_settings_dir = file_path.parent
                except pydantic.ValidationError as validation_error:
                    resolution_errors.append(
                        f"Invalid agent settings format in file '{file_path}' for agent "
                        f"'{agent.agent_id}': {validation_error}"
                    )
                    continue

                if not agent.display_name and not model.display_name:
                    resolution_errors.append(
                        f"Agent '{agent.agent_id}' must specify 'displayName' either on the agent "
                        f"entry in config.yaml or inside '{file_path}'."
                    )

            if model is not None:
                cls._resolve_agent_external_files(
                    agent_id=agent.agent_id,
                    model=model,
                    base_settings_dir=base_settings_dir,
                    resolution_errors=resolution_errors,
                )
                eff_display = agent.display_name or model.display_name or ""
                resolved_agents.append(
                    ResolvedAgent(
                        agent_id=agent.agent_id,
                        enabled=True,
                        config=agent,
                        settings=model,
                        effective_display_name=eff_display,
                        settings_file=settings_file,
                    )
                )

        return resolved_agents

    @staticmethod
    def _read_external_agent_file(
        raw_path: str,
        base_settings_dir: pathlib.Path,
        agent_id: str,
        file_label: str,
        resolution_errors: list[str],
    ) -> str | None:
        path = pathlib.Path(raw_path)
        resolved_file = path if path.is_absolute() else (base_settings_dir / path)
        if not resolved_file.exists():
            resolution_errors.append(
                f"{file_label} file '{resolved_file}' for agent '{agent_id}' does not exist."
            )
            return None
        try:
            return resolved_file.read_text(encoding="utf-8").strip()
        except OSError as read_err:
            resolution_errors.append(
                f"Failed to read {file_label.lower()} file '{resolved_file}' for agent "
                f"'{agent_id}': {read_err}"
            )
            return None

    @classmethod
    def _resolve_agent_external_files(
        cls,
        *,
        agent_id: str,
        model: AgentSettingsModel,
        base_settings_dir: pathlib.Path,
        resolution_errors: list[str],
    ) -> None:
        if model.system_instruction:
            instruction_text = cls._read_external_agent_file(
                model.system_instruction,
                base_settings_dir,
                agent_id,
                "System instruction",
                resolution_errors,
            )
            if instruction_text is not None:
                model.resolved_system_instruction = instruction_text

        for gq in model.golden_queries:
            if gq.sql:
                sql_text = cls._read_external_agent_file(
                    gq.sql,
                    base_settings_dir,
                    agent_id,
                    "Golden query SQL",
                    resolution_errors,
                )
                if sql_text is not None:
                    gq.resolved_sql = sql_text

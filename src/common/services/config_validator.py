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

"""Semantic configuration and DAG contract validator operating on ResolvedWorkspace."""

from __future__ import annotations

import difflib
import logging
from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet

from common.errors import AmbiguousProductReferenceError, CortexConfigError
from common.schemas.agent_settings_schema import (
    GOLDEN_QUERY_PLACEHOLDER_RE,
    AgentSettingsModel,
)
from common.schemas.config_schema import (
    AnalyticsHubCatalogConfig,
    LakehouseCatalogConfig,
)
from common.schemas.enums import AgentContextVersion, ModuleCategory
from common.schemas.manifest_schema import (
    DependencyType,
    ModuleDependencyInfo,
    VersionedDependencyInfo,
)
from common.schemas.table_settings_schema import extract_enabled_tables
from common.schemas.workspace_schema import (
    ResolvedCatalog,
    ResolvedFoundationModule,
    ResolvedProductModule,
    ResolvedWorkspace,
    match_catalog_binding_id,
)
from common.services.catalog_service import CatalogService
from common.utils.id_utils import sanitize_bq_identifier

logger = logging.getLogger(__name__)


class ConfigValidator:
    """Sole validator of semantic workspace rules, DAG contracts, and agent references."""

    @classmethod
    def validate(
        cls,
        workspace: ResolvedWorkspace,
        *,
        catalog_service: CatalogService | None = None,
    ) -> list[str]:
        """Validates all business rules, DAG bindings, manifest contracts, and agents."""
        errors: list[str] = []

        errors.extend(cls._validate_id_uniqueness_and_datasets(workspace))
        for err in workspace.resolution_errors:
            if err not in errors:
                errors.append(err)

        for cycle in workspace.cycle_paths:
            cycle_str = " -> ".join(cycle)
            errors.append(
                f"Circular dependency detected in module configuration: {cycle_str}. "
                "Please resolve the circular dependency by updating 'dependencyBindings' "
                "mappings in 'config.yaml'."
            )

        errors.extend(
            cls._validate_dag_and_manifest_contracts(
                workspace=workspace,
                catalog_service=catalog_service,
            )
        )
        errors.extend(cls._validate_conversational_analytics(workspace))
        errors.extend(cls._validate_gemini(workspace))
        return errors

    @classmethod
    def _validate_id_uniqueness_and_datasets(cls, workspace: ResolvedWorkspace) -> list[str]:
        errors: list[str] = []
        global_config = workspace.global_config

        id_occurrences: dict[str, list[str]] = {}
        for index, dataset in enumerate(global_config.data.datasets):
            id_occurrences.setdefault(dataset.id, []).append(f"data -> datasets[{index}]")
        for index, f_module in enumerate(global_config.data.modules.foundations):
            loc = f"data -> modules -> foundations[{index}]"
            id_occurrences.setdefault(f_module.module_id, []).append(loc)
        for index, p_module in enumerate(global_config.data.modules.products):
            loc = f"data -> modules -> products[{index}]"
            id_occurrences.setdefault(p_module.module_id, []).append(loc)
        for index, c_module in enumerate(global_config.data.modules.catalogs):
            loc = f"data -> modules -> catalogs[{index}]"
            id_occurrences.setdefault(c_module.id, []).append(loc)

        for id_value, locations in id_occurrences.items():
            if len(locations) > 1:
                errors.append(
                    f"Duplicate ID '{id_value}' found across the configuration at: "
                    f"{', '.join(locations)}. Each ID in 'datasets' and "
                    "'modules' must be unique."
                )

        dataset_ids = set(workspace.datasets.keys())

        for f_module in global_config.data.modules.foundations:
            module_id = f_module.module_id
            data_source_id = f_module.data_source_id
            if data_source_id and data_source_id not in dataset_ids:
                matches = difflib.get_close_matches(data_source_id, sorted(dataset_ids))
                suggestion = f" Did you mean one of these: {matches}?" if matches else ""
                errors.append(
                    f"Foundation module '{module_id}' references unknown "
                    f"dataSourceId '{data_source_id}'.{suggestion} Please check "
                    "spelling or define this source ID in 'data -> datasets'. "
                    "(references unknown data source)"
                )

            data_target_id = f_module.data_target_id
            if not f_module.external and not data_target_id:
                errors.append(
                    f"Foundation module '{module_id}' is not external and "
                    "must specify a 'dataTargetId'."
                )
            elif f_module.external and data_target_id:
                errors.append("dataTargetId should not be set for external foundations")
            elif data_target_id and data_target_id not in dataset_ids:
                matches = difflib.get_close_matches(data_target_id, sorted(dataset_ids))
                suggestion = f" Did you mean one of these: {matches}?" if matches else ""
                errors.append(
                    f"Foundation module '{module_id}' references unknown "
                    f"dataTargetId '{data_target_id}'.{suggestion} Please check "
                    "spelling or define this target ID in 'data -> datasets'. "
                    "(references unknown data target)"
                )

        for p_module in global_config.data.modules.products:
            module_id = p_module.module_id
            p_src_id = p_module.data_source_id
            p_tgt_id = p_module.data_target_id
            if p_src_id and p_src_id not in dataset_ids:
                matches = difflib.get_close_matches(p_src_id, sorted(dataset_ids))
                suggestion = f" Did you mean one of these: {matches}?" if matches else ""
                errors.append(
                    f"Product module '{module_id}' references unknown "
                    f"dataSourceId '{p_src_id}'.{suggestion} Please check "
                    "spelling or define this source ID in 'data -> datasets'. "
                    "(references unknown data source)"
                )
            if p_tgt_id and p_tgt_id not in dataset_ids:
                matches = difflib.get_close_matches(p_tgt_id, sorted(dataset_ids))
                suggestion = f" Did you mean one of these: {matches}?" if matches else ""
                errors.append(
                    f"Product module '{module_id}' references unknown "
                    f"dataTargetId '{p_tgt_id}'.{suggestion} Please check "
                    "spelling or define this target ID in 'data -> datasets'. "
                    "(references unknown data target)"
                )

        dataset_by_path: dict[str, set[tuple[str, str]]] = {}
        for f_module in global_config.data.modules.foundations:
            if f_module.external or not f_module.data_target_id:
                continue
            target = workspace.datasets.get(f_module.data_target_id)
            if target is not None:
                target_key = (target.project_id, target.dataset_id)
                mod_path = f_module.namespaced_type
                seen_targets = dataset_by_path.setdefault(mod_path, set())
                if target_key in seen_targets:
                    errors.append(
                        f"Foundation module '{f_module.module_id}' of type '{mod_path}' "
                        f"shares target dataset '{target.project_id}.{target.dataset_id}' "
                        f"with another module of the same type."
                    )
                seen_targets.add(target_key)

        dataset_by_path.clear()
        for p_module in global_config.data.modules.products:
            if not p_module.data_target_id:
                continue
            target = workspace.datasets.get(p_module.data_target_id)
            if target is not None:
                target_key = (target.project_id, target.dataset_id)
                mod_path = p_module.namespaced_type
                seen_targets = dataset_by_path.setdefault(mod_path, set())
                if target_key in seen_targets:
                    errors.append(
                        f"Product module '{p_module.module_id}' of type '{mod_path}' "
                        f"shares target dataset '{target.project_id}.{target.dataset_id}' "
                        f"with another module of the same type."
                    )
                seen_targets.add(target_key)

        return errors

    @classmethod
    def _validate_dag_and_manifest_contracts(
        cls,
        *,
        workspace: ResolvedWorkspace,
        catalog_service: CatalogService | None,
    ) -> list[str]:
        errors: list[str] = []
        global_config = workspace.global_config

        all_mods_list: list[ResolvedFoundationModule | ResolvedProductModule] = [
            *workspace.all_foundations,
            *workspace.all_products,
        ]
        enabled_mods_list: list[ResolvedFoundationModule | ResolvedProductModule] = [
            *workspace.foundations,
            *workspace.products,
        ]
        all_mods_by_id: dict[str, ResolvedFoundationModule | ResolvedProductModule] = {
            m.module_id: m for m in all_mods_list
        }
        enabled_mods_by_id: dict[str, ResolvedFoundationModule | ResolvedProductModule] = {
            m.module_id: m for m in enabled_mods_list
        }
        all_cats_by_id: dict[str, ResolvedCatalog] = {c.id: c for c in workspace.all_catalogs}

        raw_all_ids: dict[str, bool] = {}
        for f_raw in global_config.data.modules.foundations:
            raw_all_ids.setdefault(f_raw.module_id, f_raw.enabled)
        for p_raw in global_config.data.modules.products:
            raw_all_ids.setdefault(p_raw.module_id, p_raw.enabled)

        for mod in enabled_mods_list:
            mod_errors_start = len(errors)
            category_label = (
                "Foundation" if isinstance(mod, ResolvedFoundationModule) else "Product"
            )

            # 1. Multi-domain conflict / ambiguity cardinality check
            consumer_domain = mod.builder_cls.variant_domain
            requires_var = bool(getattr(mod.builder_cls, "requires_variant", False))
            domain_vals: frozenset[str] = frozenset()
            if consumer_domain:
                domain_vals = mod.domain_variants.get(consumer_domain, frozenset())
                if len(domain_vals) > 1:
                    sorted_vals = sorted(domain_vals)
                    errors.append(
                        f"{category_label} module '{mod.module_id}' depends on multiple "
                        f"upstream dependencies with different '{consumer_domain}' variants: "
                        f"{sorted_vals}. All '{consumer_domain}' dependencies must resolve to "
                        "the same variant."
                    )
            elif requires_var:
                if len(mod.domain_variants) == 1:
                    only_dom, only_vals = next(iter(mod.domain_variants.items()))
                    if len(only_vals) > 1:
                        sorted_vals = sorted(only_vals)
                        errors.append(
                            f"{category_label} module '{mod.module_id}' depends on multiple "
                            f"upstream dependencies with different '{only_dom}' variants: "
                            f"{sorted_vals}. All '{only_dom}' dependencies must resolve to "
                            "the same variant."
                        )
                elif len(mod.domain_variants) > 1:
                    errors.append(
                        f"{category_label} module '{mod.module_id}' requires an unambiguous "
                        "active variant, but its upstream dependencies span multiple variant "
                        f"domains: {sorted(mod.domain_variants)}. Set 'variant_domain' on the "
                        "builder or bind dependencies from a single variant domain."
                    )

            # 2. Validate bound entries in dependencyBindings
            # An upstream module that is enabled in config.yaml but absent from the resolved
            # workspace already failed resolution and reported why. Diagnostics derived from
            # what it would have provided (step 4) would only bury that root cause.
            has_unresolved_upstream = False
            for dep_key, target_id in mod.config.dependency_bindings.items():
                dep_info = mod.manifest.dependencies.get(dep_key)
                up_candidate = all_mods_by_id.get(target_id)
                edge_domain = mod.resolve_dependency_domain(
                    dep_info,
                    upstream_builder_cls=(
                        up_candidate.builder_cls if up_candidate is not None else None
                    ),
                )
                consumer_ver = mod.variant(edge_domain) if edge_domain else mod.active_variant
                is_inactive_version_dep = (
                    dep_info is not None and not dep_info.is_active_for_version(consumer_ver)
                )

                matched_cat_id = match_catalog_binding_id(target_id, all_cats_by_id)
                if matched_cat_id is not None:
                    cat = all_cats_by_id[matched_cat_id]
                    cls._validate_catalog_binding(
                        mod=mod,
                        category_label=category_label,
                        dep_key=dep_key,
                        target_id=target_id,
                        dep_info=dep_info,
                        cat=cat,
                        edge_domain=edge_domain,
                        consumer_ver=consumer_ver,
                        is_inactive_version_dep=is_inactive_version_dep,
                        catalog_service=catalog_service,
                        errors=errors,
                    )
                    continue

                if target_id not in raw_all_ids:
                    matches = difflib.get_close_matches(target_id, sorted(raw_all_ids.keys()))
                    suggestion = f" Did you mean one of these: {matches}?" if matches else ""
                    errors.append(
                        f"{category_label} module '{mod.module_id}' dependencyBindings key "
                        f"'{dep_key}' maps to unknown module ID '{target_id}'.{suggestion} "
                        f"Please define module '{target_id}' in 'data -> modules' or update "
                        f"'dependencyBindings -> {dep_key}'."
                    )
                    continue

                if not raw_all_ids[target_id]:
                    if is_inactive_version_dep:
                        continue
                    errors.append(
                        f"{category_label} module '{mod.module_id}' dependencyBindings key "
                        f"'{dep_key}' maps to module '{target_id}' which is disabled. "
                        f"Please set 'enabled: true' for module '{target_id}' in 'config.yaml' "
                        f"or update 'dependencyBindings -> {dep_key}'."
                    )
                    continue

                up_mod = enabled_mods_by_id.get(target_id)
                if up_mod is None:
                    has_unresolved_upstream = True
                    continue
                if dep_info is None:
                    continue

                cls._validate_module_edge_contract(
                    mod=mod,
                    category_label=category_label,
                    dep_key=dep_key,
                    dep_info=dep_info,
                    up_mod=up_mod,
                    edge_domain=edge_domain,
                    is_inactive_version_dep=is_inactive_version_dep,
                    errors=errors,
                )

            # 3. Validate required manifest dependencies are bound
            for req_dep_key, dep_info in mod.manifest.dependencies.items():
                edge_domain = mod.resolve_dependency_domain(dep_info)
                consumer_ver = mod.variant(edge_domain) if edge_domain else mod.active_variant
                if (
                    mod.category == ModuleCategory.COMPOSITE_PRODUCT
                    and isinstance(dep_info, ModuleDependencyInfo)
                    and dep_info.supported_versions is not None
                    and (consumer_ver is None or not dep_info.is_active_for_version(consumer_ver))
                ):
                    continue

                if req_dep_key not in mod.config.dependency_bindings:
                    errors.append(
                        f"{category_label} module '{mod.module_id}' (type '{mod.module_path}') "
                        f"requires dependency '{req_dep_key}' declared in its manifest, but "
                        f"'{req_dep_key}' is missing from 'dependencyBindings' in 'config.yaml'. "
                        f"Please add 'dependencyBindings -> {req_dep_key}: <target_module_id>' "
                        f"under module '{mod.module_id}'."
                    )

            # 4. Ensure versioned products resolved an active variant
            if (
                isinstance(mod, ResolvedProductModule)
                and mod.active_variant is None
                and not mod.has_unresolved_variant(consumer_domain)
                and not has_unresolved_upstream
                and len(errors) == mod_errors_start
            ):
                if consumer_domain and len(domain_vals) == 0:
                    errors.append(
                        f"{category_label} module '{mod.module_id}' requires an active "
                        f"'{consumer_domain}' variant, which could not be resolved from its "
                        f"upstream dependencies. Configure 'variants: {{{consumer_domain}: "
                        f"<version>}}' on the bound catalog or bind a foundation providing "
                        f"domain '{consumer_domain}'."
                    )
                elif not consumer_domain and requires_var and len(mod.domain_variants) == 0:
                    errors.append(
                        f"{category_label} module '{mod.module_id}' requires an active "
                        "variant, which could not be resolved from its upstream dependencies. "
                        "Bind an enabled foundation or catalog that provides a variant."
                    )
            elif (
                isinstance(mod, ResolvedProductModule)
                and requires_var
                and mod.active_variant is not None
                and mod.known_variants
                and mod.active_variant.lower() not in mod.known_variants
                and len(errors) == mod_errors_start
            ):
                errors.append(
                    f"{category_label} module '{mod.module_id}' resolved active variant "
                    f"'{mod.active_variant}', which is not supported by blueprint "
                    f"'{mod.module_path}' (supported variants: "
                    f"[{', '.join(sorted(mod.known_variants))}])."
                )

        return errors

    @classmethod
    def _validate_catalog_binding(
        cls,
        *,
        mod: ResolvedFoundationModule | ResolvedProductModule,
        category_label: str,
        dep_key: str,
        target_id: str,
        dep_info: DependencyType | None,
        cat: ResolvedCatalog,
        edge_domain: str | None,
        consumer_ver: str | None,
        is_inactive_version_dep: bool,
        catalog_service: CatalogService | None,
        errors: list[str],
    ) -> None:
        if not cat.enabled:
            if not is_inactive_version_dep:
                errors.append(
                    f"{category_label} module '{mod.module_id}' dependencyBindings key "
                    f"'{dep_key}' maps to catalog '{cat.id}' which is disabled. "
                    f"Please set 'enabled: true' for catalog '{cat.id}' in 'config.yaml' "
                    f"or update 'dependencyBindings -> {dep_key}'."
                )
            return

        if dep_info is None:
            return

        if cat.config.binds_namespaces:
            expected_type = dep_info.module_path
            matched = any(
                expected_type == ns or expected_type.startswith(f"{ns}.")
                for ns in cat.config.binds_namespaces
            )
            if not matched:
                errors.append(
                    f"{category_label} module '{mod.module_id}' expects dependency "
                    f"'{dep_key}' to be of type '{expected_type}', but the external catalog "
                    f"'{target_id}' is configured to provide types: "
                    f"{list(cat.config.binds_namespaces)}."
                )
                return

        cat_unambig_ver = (
            next(iter(cat.variants.values()))
            if not edge_domain and len(cat.variants) == 1
            else None
        )
        cat_ver = cat.variant(edge_domain) or cat_unambig_ver or consumer_ver
        if dep_info.supported_versions is not None:
            supported_strs = list(dep_info.supported_versions)
            supported_lower = [v.lower() for v in supported_strs]
            if cat_ver is not None:
                if cat_ver not in supported_lower:
                    errors.append(
                        f"{category_label} module '{mod.module_id}' depends on catalog "
                        f"'{cat.id}' with variant '{cat_ver}', but dependency '{dep_key}' "
                        f"only supports: {supported_strs}."
                    )
                    return
            elif isinstance(dep_info, VersionedDependencyInfo) and len(supported_lower) > 1:
                domain_key = edge_domain or mod.builder_cls.variant_domain or "variant"
                errors.append(
                    f"{category_label} module '{mod.module_id}' depends on catalog "
                    f"'{cat.id}' for versioned dependency '{dep_key}' (supports: "
                    f"{supported_strs}), which could not resolve an active '{domain_key}' "
                    f"variant. Configure 'variants: {{{domain_key}: <version>}}' on catalog "
                    f"'{cat.id}' or bind a foundation providing domain '{domain_key}'."
                )
                return

        def _append_invalid_schema_error() -> None:
            errors.append(
                f"{category_label} module '{mod.module_id}' references dependency "
                f"'{dep_key}' with value '{target_id}' which is neither an enabled module ID "
                "nor a valid external catalog schema."
            )

        parts = [p.strip() for p in target_id.split(".")]
        if any(not p for p in parts):
            _append_invalid_schema_error()
            return
        if isinstance(cat.config, AnalyticsHubCatalogConfig):
            if len(parts) not in (1, 2):
                _append_invalid_schema_error()
                return
            if len(parts) == 2 and cat.table_settings is not None:
                cand = parts[1].lower()
                cand_san = sanitize_bq_identifier(cand).lower()
                ds_lower = cat.config.connection_settings.dataset_id.lower()
                valid_ah_targets = {ds_lower, sanitize_bq_identifier(ds_lower).lower()}
                for tbl in cat.table_settings.get_enabled_tables(version=cat_ver, lowercase=True):
                    tbl_l = tbl.lower()
                    valid_ah_targets.add(tbl_l)
                    valid_ah_targets.add(sanitize_bq_identifier(tbl_l).lower())
                if cand not in valid_ah_targets and cand_san not in valid_ah_targets:
                    _append_invalid_schema_error()
                    return
        elif isinstance(cat.config, LakehouseCatalogConfig):
            if len(parts) not in (2, 3):
                _append_invalid_schema_error()
                return
            if len(parts) == 3 and cat.config.connection_settings.shares:
                share_cand = parts[1].lower()
                share_cand_san = sanitize_bq_identifier(share_cand).lower()
                valid_shares = {
                    s.share_id.lower() for s in cat.config.connection_settings.shares
                } | {s.sanitized_share_id.lower() for s in cat.config.connection_settings.shares}
                if share_cand not in valid_shares and share_cand_san not in valid_shares:
                    _append_invalid_schema_error()
                    return

        if catalog_service is not None and not catalog_service.has_schema(target_id):
            _append_invalid_schema_error()
            return

        required_tables = dep_info.get_required_tables(cat_ver)
        if not required_tables:
            return

        available_tables: set[str] | None = None
        if cat.table_settings is not None:
            available_tables = cat.table_settings.get_enabled_tables(
                version=cat_ver,
                lowercase=True,
            )
        elif catalog_service is not None:
            available_tables = {t.lower() for t in catalog_service.get_tables_for_module(target_id)}

        if available_tables is not None:
            for req_table in required_tables:
                if req_table.lower() not in available_tables:
                    errors.append(
                        f"{category_label} module '{mod.module_id}' requires table "
                        f"'{req_table}' from external catalog dependency '{dep_key}' "
                        f"({target_id}), but the table was not found in the external "
                        "catalog share."
                    )

    @classmethod
    def _validate_module_edge_contract(
        cls,
        *,
        mod: ResolvedFoundationModule | ResolvedProductModule,
        category_label: str,
        dep_key: str,
        dep_info: DependencyType,
        up_mod: ResolvedFoundationModule | ResolvedProductModule,
        edge_domain: str | None,
        is_inactive_version_dep: bool,
        errors: list[str],
    ) -> None:
        if (
            mod.category == ModuleCategory.FOUNDATIONAL_PRODUCT
            and up_mod.category != ModuleCategory.FOUNDATION
        ):
            errors.append(
                f"Foundational product module '{mod.module_id}' cannot depend on "
                f"non-foundation module '{up_mod.module_id}' (which has category "
                f"'{up_mod.category.value}')."
            )

        if up_mod.module_path != dep_info.module_path:
            logger.warning(
                "Module '%s' dependency '%s' declares modulePath '%s', but bound upstream "
                "module '%s' has modulePath '%s'.",
                mod.module_id,
                dep_key,
                dep_info.module_path,
                up_mod.module_id,
                up_mod.module_path,
            )

        up_ver = up_mod.variant(edge_domain) or up_mod.active_variant

        if isinstance(dep_info, VersionedDependencyInfo):
            if dep_info.supported_versions is not None:
                supported_strs = list(dep_info.supported_versions)
                supported_lower = [v.lower() for v in supported_strs]
                if up_ver is None:
                    if up_mod.has_unresolved_variant(edge_domain):
                        return
                    domain_label = f"'{edge_domain}' " if edge_domain else ""
                    errors.append(
                        f"{category_label} module '{mod.module_id}' dependency '{dep_key}' "
                        f"expects an upstream module providing a {domain_label}variant "
                        f"(supports: {supported_strs}), but the provided module "
                        f"'{up_mod.module_id}' ('{up_mod.module_path}') does not resolve to "
                        "a variant."
                    )
                    return
                if up_ver not in supported_lower:
                    up_kind = (
                        "foundation" if up_mod.category == ModuleCategory.FOUNDATION else "module"
                    )
                    errors.append(
                        f"{category_label} module '{mod.module_id}' depends on {up_kind} "
                        f"'{up_mod.module_id}' with variant '{up_ver}', but this product "
                        f"only supports: {supported_strs}."
                    )
                    return
        elif isinstance(dep_info, ModuleDependencyInfo) and dep_info.supported_versions is not None:
            if up_mod.category == ModuleCategory.FOUNDATION:
                errors.append(
                    f"{category_label} module '{mod.module_id}' dependency '{dep_key}' "
                    f"targets foundation module '{up_mod.module_id}' with "
                    "supportedVersions, which must use sectioned tables."
                )
                return
            supported_strs = list(dep_info.supported_versions)
            supported_lower = [v.lower() for v in supported_strs]
            if up_ver is None:
                if up_mod.has_unresolved_variant(edge_domain):
                    return
                if not is_inactive_version_dep:
                    domain_label = f"'{edge_domain}' " if edge_domain else ""
                    errors.append(
                        f"{category_label} module '{mod.module_id}' depends on module "
                        f"'{up_mod.module_id}' for version-scoped dependency '{dep_key}' "
                        f"(supports: {supported_strs}), but '{up_mod.module_id}' does not "
                        f"resolve to an active {domain_label}variant."
                    )
                    return
            elif up_ver not in supported_lower:
                errors.append(
                    f"{category_label} module '{mod.module_id}' depends on module "
                    f"'{up_mod.module_id}' with variant '{up_ver}', but dependency '{dep_key}' "
                    f"only supports: {supported_strs}."
                )
                return

        required_tables = dep_info.get_required_tables(up_ver)
        if required_tables:
            if up_mod.has_table_settings_error:
                return
            if isinstance(up_mod, ResolvedProductModule) and up_mod.published_tables is not None:
                available_tables = up_mod.get_enabled_tables(
                    lowercase=True,
                    include_source_aliases=True,
                )
            else:
                try:
                    available_tables = extract_enabled_tables(
                        up_mod.table_settings,
                        version=up_ver,
                        lowercase=True,
                        include_source_aliases=True,
                    )
                except Exception as exc:  # noqa: BLE001
                    errors.append(
                        f"Failed to evaluate table settings for module '{up_mod.module_id}': {exc}"
                    )
                    return
            if not available_tables and not up_mod.is_table_settings_configured:
                errors.append(
                    f"Module '{up_mod.module_id}' does not specify tableSettings or "
                    f"inlineTableSettings required by {category_label.lower()} module "
                    f"'{mod.module_id}'."
                )
                return

            for req_table in required_tables:
                if req_table.lower() not in available_tables:
                    default_desc = f"'{up_mod.config.table_settings or 'default table settings'}'"
                    loc_desc = (
                        "inlineTableSettings"
                        if up_mod.config.inline_table_settings is not None
                        else default_desc
                    )
                    errors.append(
                        f"{category_label} module '{mod.module_id}' requires table "
                        f"'{req_table}' from dependency '{dep_key}' ({up_mod.module_id}), "
                        f"but it is missing or disabled in {loc_desc}."
                    )

    @classmethod
    def _check_agent_product_and_tables(
        cls,
        *,
        workspace: ResolvedWorkspace,
        candidate_product_names: Sequence[str],
        agent_id: str,
        dp_id: str,
        tables: Sequence[str] | None,
        context_label: str,
        errors: list[str],
    ) -> ResolvedProductModule | None:
        try:
            prod = workspace.resolve_product_reference(dp_id, require_enabled=False)
        except AmbiguousProductReferenceError as exc:
            errors.append(f"Agent '{agent_id}' ({context_label}): {exc.message}")
            return None
        except CortexConfigError:
            matches = difflib.get_close_matches(dp_id, candidate_product_names)
            suggestion = f" Did you mean one of these: {matches}?" if matches else ""
            errors.append(
                f"Agent '{agent_id}' ({context_label}) references unknown data product "
                f"'{dp_id}'.{suggestion} Please define product module '{dp_id}' under "
                "'data -> modules -> products' in 'config.yaml'."
            )
            return None

        if not prod.enabled:
            errors.append(
                f"Agent '{agent_id}' ({context_label}) references data product '{dp_id}' "
                "which is disabled. Please set 'enabled: true' for product module "
                f"'{prod.module_id}' in 'config.yaml'."
            )
            return prod

        if tables:
            enabled_tables = prod.get_enabled_tables(
                lowercase=False,
                include_source_aliases=False,
            )
            if enabled_tables:
                for tbl in tables:
                    if tbl not in enabled_tables:
                        errors.append(
                            f"Agent '{agent_id}' ({context_label}) references table '{tbl}' "
                            f"in data product '{dp_id}', but '{tbl}' is not enabled in "
                            f"'{dp_id}'."
                        )
        return prod

    @classmethod
    def _validate_agent_schema_relationships(
        cls,
        *,
        workspace: ResolvedWorkspace,
        candidate_product_names: Sequence[str],
        agent_id: str,
        settings: AgentSettingsModel,
        agent_included_tables: Mapping[str, AbstractSet[str] | None],
        errors: list[str],
    ) -> None:
        for rel in settings.schema_relationships:
            for endpoint_label, endpoint in (
                ("schemaRelationships.leftTable", rel.left_table),
                ("schemaRelationships.rightTable", rel.right_table),
            ):
                endpoint_prod = cls._check_agent_product_and_tables(
                    workspace=workspace,
                    candidate_product_names=candidate_product_names,
                    agent_id=agent_id,
                    dp_id=endpoint.data_product,
                    tables=(endpoint.table,),
                    context_label=endpoint_label,
                    errors=errors,
                )
                if endpoint_prod is None:
                    continue
                if endpoint_prod.module_id not in agent_included_tables:
                    errors.append(
                        f"Agent '{agent_id}' ({endpoint_label}) references data "
                        f"product '{endpoint.data_product}', which is not listed in the "
                        "agent's 'dataProducts'."
                    )
                    continue
                allowed_tables = agent_included_tables[endpoint_prod.module_id]
                if allowed_tables is not None and endpoint.table not in allowed_tables:
                    errors.append(
                        f"Agent '{agent_id}' ({endpoint_label}) references "
                        f"table '{endpoint.table}' in data product "
                        f"'{endpoint.data_product}', which is not included in the "
                        "agent's 'includeTables' for that data product."
                    )

    @classmethod
    def _validate_agent_golden_queries(
        cls,
        *,
        workspace: ResolvedWorkspace,
        candidate_product_names: Sequence[str],
        agent_id: str,
        settings: AgentSettingsModel,
        agent_included_tables: Mapping[str, AbstractSet[str] | None],
        errors: list[str],
    ) -> None:
        for gq in settings.golden_queries:
            seen_refs: set[str] = set()
            sql_text = gq.resolved_sql or ""
            for match in GOLDEN_QUERY_PLACEHOLDER_RE.finditer(sql_text):
                ref_name = match.group(1)
                if ref_name in seen_refs:
                    continue
                seen_refs.add(ref_name)
                context_label = f"goldenQueries: '{gq.question}'"
                ref_prod = cls._check_agent_product_and_tables(
                    workspace=workspace,
                    candidate_product_names=candidate_product_names,
                    agent_id=agent_id,
                    dp_id=ref_name,
                    tables=None,
                    context_label=context_label,
                    errors=errors,
                )
                if ref_prod is not None and ref_prod.module_id not in agent_included_tables:
                    errors.append(
                        f"Agent '{agent_id}' ({context_label}) references data "
                        f"product '{ref_name}', which is not listed in the "
                        "agent's 'dataProducts'."
                    )

    @classmethod
    def _validate_conversational_analytics(cls, workspace: ResolvedWorkspace) -> list[str]:
        errors: list[str] = []
        ca_config = workspace.global_config.conversational_analytics
        if not ca_config:
            return errors

        seen_agent_ids: set[str] = set()
        for agent_cfg in ca_config.agents:
            if agent_cfg.agent_id in seen_agent_ids:
                errors.append(
                    f"Duplicate agentId '{agent_cfg.agent_id}' found in "
                    "'conversationalAnalytics -> agents'. Each agentId must be unique."
                )
            seen_agent_ids.add(agent_cfg.agent_id)

        if not ca_config.enabled:
            return errors

        build_project_id = workspace.global_config.build_environment.build_project_id
        if any(a.enabled for a in ca_config.agents) and not (
            build_project_id and build_project_id.strip()
        ):
            errors.append(
                "Field 'buildEnvironment.buildProjectId' is required when Conversational "
                "Analytics has enabled agents. Please set 'buildEnvironment -> buildProjectId' "
                "in 'config.yaml'."
            )

        candidate_names = sorted(
            {p.module_id for p in workspace.all_products}
            | {p.module_name for p in workspace.all_products}
        )

        for resolved_agent in workspace.agents:
            settings = resolved_agent.settings
            agent_included_tables: dict[str, set[str] | None] = {}
            for dp_ref in settings.data_products:
                prod_mod = cls._check_agent_product_and_tables(
                    workspace=workspace,
                    candidate_product_names=candidate_names,
                    agent_id=resolved_agent.agent_id,
                    dp_id=dp_ref.id,
                    tables=dp_ref.include_tables,
                    context_label="dataProducts",
                    errors=errors,
                )
                if prod_mod is None:
                    continue
                if dp_ref.include_tables is None:
                    agent_included_tables[prod_mod.module_id] = None
                elif prod_mod.module_id not in agent_included_tables:
                    agent_included_tables[prod_mod.module_id] = set(dp_ref.include_tables)
                else:
                    existing_set = agent_included_tables[prod_mod.module_id]
                    if existing_set is not None:
                        existing_set.update(dp_ref.include_tables)

            cls._validate_agent_schema_relationships(
                workspace=workspace,
                candidate_product_names=candidate_names,
                agent_id=resolved_agent.agent_id,
                settings=settings,
                agent_included_tables=agent_included_tables,
                errors=errors,
            )
            cls._validate_agent_golden_queries(
                workspace=workspace,
                candidate_product_names=candidate_names,
                agent_id=resolved_agent.agent_id,
                settings=settings,
                agent_included_tables=agent_included_tables,
                errors=errors,
            )

        return errors

    @classmethod
    def _validate_gemini(cls, workspace: ResolvedWorkspace) -> list[str]:
        """Validates `gemini` section requirements and Conversational Analytics cross-references."""
        errors: list[str] = []
        global_config = workspace.global_config
        gemini_config = global_config.gemini
        if not gemini_config:
            return errors

        seen_agent_ids: set[str] = set()
        for gemini_agent in gemini_config.agents:
            if gemini_agent.agent_id in seen_agent_ids:
                errors.append(
                    f"Duplicate agentId '{gemini_agent.agent_id}' found in "
                    "'gemini -> agents'. Each agentId must be unique."
                )
            seen_agent_ids.add(gemini_agent.agent_id)

        if not gemini_config.enabled:
            return errors

        if gemini_config.app is None:
            errors.append(
                "Field 'gemini.app' is required when Gemini is enabled. "
                "Please configure 'gemini -> app -> appId' in 'config.yaml'."
            )

        build_project_id = global_config.build_environment.build_project_id
        if not (build_project_id and build_project_id.strip()):
            errors.append(
                "Field 'buildEnvironment.buildProjectId' is required when Gemini "
                "is enabled. Please set 'buildEnvironment -> buildProjectId' in 'config.yaml'."
            )

        ca_config = global_config.conversational_analytics
        ca_agents_by_id = {a.agent_id: a for a in ca_config.agents} if ca_config else {}

        for gemini_agent in gemini_config.agents:
            if not gemini_agent.enabled:
                continue

            agent_id = gemini_agent.agent_id
            if not ca_config or not ca_config.enabled:
                errors.append(
                    f"Gemini agent '{agent_id}' requires 'conversationalAnalytics' "
                    "to be enabled in 'config.yaml'."
                )
                continue

            ca_agent = ca_agents_by_id.get(agent_id)
            if ca_agent is None:
                matches = difflib.get_close_matches(agent_id, sorted(ca_agents_by_id.keys()))
                suggestion = f" Did you mean one of these: {matches}?" if matches else ""
                errors.append(
                    f"Gemini agent '{agent_id}' was not found in "
                    f"'conversationalAnalytics -> agents'.{suggestion} Please define agent "
                    f"'{agent_id}' under 'conversationalAnalytics -> agents' in 'config.yaml'."
                )
                continue

            if not ca_agent.enabled:
                errors.append(
                    f"Gemini agent '{agent_id}' references a disabled "
                    f"Conversational Analytics agent. Please set 'enabled: true' for agent "
                    f"'{agent_id}' under 'conversationalAnalytics -> agents' in 'config.yaml'."
                )

            if ca_agent.context_version != AgentContextVersion.PUBLISHED:
                errors.append(
                    f"Gemini agent '{agent_id}' has contextVersion "
                    f"'{ca_agent.context_version.value}' in 'conversationalAnalytics -> agents', "
                    "but Gemini registration requires 'contextVersion: published'."
                )

        return errors

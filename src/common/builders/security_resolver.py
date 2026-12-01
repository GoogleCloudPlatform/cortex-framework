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

"""Declarative 3-tier Row- and Column-Level Security (RCS) resolver."""

from __future__ import annotations

import dataclasses
import fnmatch
import itertools
import logging
import re
from collections.abc import Collection, Mapping, Sequence
from typing import TYPE_CHECKING, Any, Final

from common.errors import CortexConfigError
from common.schemas.config_schema import (
    BaseModuleConfig,
    DataFoundationModuleConfig,
    GlobalConfig,
)
from common.schemas.enums import DeploymentTargetType, MaterializationType
from common.schemas.security_schema import (
    POLICY_TAG_URI_RE,
    ColumnTagRule,
    DomainSecurityRule,
    GlobalSecurityConfig,
    MandatoryRowFilter,
    TableSecurityConfig,
    normalize_iam_grantee_key,
    normalize_service_account_email,
)
from common.schemas.table_settings_schema import (
    ProductTableItem,
    extract_foundation_table_items,
    iter_enabled_product_table_items,
)
from common.schemas.workspace_schema import Source
from common.utils.id_utils import sanitize_bq_identifier

if TYPE_CHECKING:
    from common.schemas.workspace_schema import (
        ResolvedProductModule,
        ResolvedWorkspace,
    )

logger = logging.getLogger(__name__)

__all__ = [
    "ResolvedRefTarget",
    "ResolvedRowAccessPolicy",
    "SecurityResolutionResult",
    "SecurityResolutionTracker",
    "collect_module_security_refs",
    "column_matches_tag_rule",
    "domain_rule_matches_module",
    "extract_definition_table_refs",
    "extract_raw_security_ref_pairs",
    "extract_raw_security_refs",
    "get_global_security",
    "match_security_refs_for_dataset",
    "resolve_pipeline_service_accounts",
    "resolve_policy_tag_uri",
    "resolve_predicate_refs",
    "resolve_table_security",
]

_REF_PLACEHOLDER_RE: Final[re.Pattern[str]] = re.compile(r"\$\{\s*ref\s*\(([^)]*)\)\s*\}")
_REF_CALL_PREFIX_RE: Final[re.Pattern[str]] = re.compile(r"(?<!\$)\$\{\s*ref\b")
_REF_STRING_ARG_RE: Final[re.Pattern[str]] = re.compile(r"""^\s*(?:"([^"]+)"|'([^']+)')\s*$""")
_VALID_REF_ARG_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z0-9_.:-]+$")


def get_global_security(global_config: Any) -> GlobalSecurityConfig | None:
    """Safely extracts a validated ``GlobalSecurityConfig`` from ``global_config.data.security``."""
    data = getattr(global_config, "data", None)
    sec = getattr(data, "security", None) if data is not None else None
    return sec if isinstance(sec, GlobalSecurityConfig) else None


@dataclasses.dataclass
class SecurityResolutionTracker:
    """Tracks Tier 2 domain rule, column tag, and row filter match counts across a build."""

    domain_rule_matches: dict[str, int] = dataclasses.field(default_factory=dict)
    column_tag_matches: dict[tuple[str, int], int] = dataclasses.field(default_factory=dict)
    row_filter_matches: dict[tuple[str, str], int] = dataclasses.field(default_factory=dict)
    governed_tables_by_module: dict[str, set[str]] = dataclasses.field(default_factory=dict)
    cls_governed_tables_by_module: dict[str, set[str]] = dataclasses.field(default_factory=dict)
    rls_governed_tables_by_module: dict[str, set[str]] = dataclasses.field(default_factory=dict)
    ungoverned_materialized_tables_by_module: dict[str, list[tuple[str, str]]] = dataclasses.field(
        default_factory=dict
    )
    partial_materialized_tables_by_module: dict[str, list[tuple[str, str, bool, bool]]] = (
        dataclasses.field(default_factory=dict)
    )
    view_tables_by_module: dict[str, set[str]] = dataclasses.field(default_factory=dict)
    table_alias_groups_by_module: dict[str, list[set[str]]] = dataclasses.field(
        default_factory=dict
    )
    parsed_table_refs_by_module: dict[str, dict[str, tuple[tuple[str, str], ...]]] = (
        dataclasses.field(default_factory=dict)
    )

    def record_table_aliases(self, module_id: str, *aliases: str) -> None:
        """Associates equivalent table identifiers (such as stem and custom ``tableName``)."""
        cleaned = {a.lower() for a in aliases if a}
        if len(cleaned) < 2:
            return
        groups = self.table_alias_groups_by_module.setdefault(module_id, [])
        overlapping = [g for g in groups if g & cleaned]
        if not overlapping:
            groups.append(cleaned)
            return
        merged = set(cleaned)
        for grp in overlapping:
            merged.update(grp)
            groups.remove(grp)
        groups.append(merged)

    def _expand_aliases(
        self,
        module_id: str,
        name_lower: str,
        extra_groups: Mapping[str, list[set[str]]] | None = None,
    ) -> set[str]:
        out = {name_lower}
        for grp in self.table_alias_groups_by_module.get(module_id, ()):
            if name_lower in grp:
                out.update(grp)
        if extra_groups:
            for grp in extra_groups.get(module_id, ()):
                if name_lower in grp:
                    out.update(grp)
        return out

    def record_view_table(self, module_id: str, *table_names: str) -> None:
        """Records a ``view`` table (and optional stem alias) for transitive propagation."""
        bucket = self.view_tables_by_module.setdefault(module_id, set())
        cleaned = [n for n in table_names if n]
        for name in cleaned:
            bucket.add(name.lower())
        if len(cleaned) > 1:
            self.record_table_aliases(module_id, *cleaned)

    def record_table_refs(
        self,
        module_id: str,
        table_name: str,
        refs: Sequence[tuple[str, str]],
        *,
        definition_stem: str | None = None,
    ) -> None:
        """Records extracted ``(scope, ref_table)`` edges for a product definition file."""
        deduped = tuple(dict.fromkeys((str(s), str(t)) for s, t in refs if t))
        mod_map = self.parsed_table_refs_by_module.setdefault(module_id, {})
        mod_map[table_name.lower()] = deduped
        if definition_stem and definition_stem.lower() != table_name.lower():
            mod_map[definition_stem.lower()] = deduped
            self.record_table_aliases(module_id, table_name, definition_stem)

    def record_column_tag_match(self, rule_name: str, tag_index: int) -> None:
        """Records that an enabled Tier 2 ColumnTagRule matched at least one column."""
        self.domain_rule_matches[rule_name] = self.domain_rule_matches.get(rule_name, 0) + 1
        key = (rule_name, tag_index)
        self.column_tag_matches[key] = self.column_tag_matches.get(key, 0) + 1

    def record_row_filter_match(self, rule_name: str, filter_name: str) -> None:
        """Records that an enabled Tier 2 MandatoryRowFilter matched an enabled table."""
        self.domain_rule_matches[rule_name] = self.domain_rule_matches.get(rule_name, 0) + 1
        key = (rule_name, filter_name)
        self.row_filter_matches[key] = self.row_filter_matches.get(key, 0) + 1

    def record_governed_table(
        self,
        module_id: str,
        *table_names: str,
        has_cls: bool = True,
        has_rls: bool = True,
    ) -> None:
        """Records that ``table_names`` in ``module_id`` have active resolved CLS and/or RLS."""
        bucket = self.governed_tables_by_module.setdefault(module_id, set())
        cls_bucket = self.cls_governed_tables_by_module.setdefault(module_id, set())
        rls_bucket = self.rls_governed_tables_by_module.setdefault(module_id, set())
        cleaned = [n for n in table_names if n]
        if len(cleaned) > 1:
            self.record_table_aliases(module_id, *cleaned)
        for name in cleaned:
            lower = name.lower()
            bucket.add(lower)
            if has_cls:
                cls_bucket.add(lower)
            if has_rls:
                rls_bucket.add(lower)

    def record_ungoverned_materialized_table(
        self,
        module_id: str,
        table_name: str,
        materialization_type: str,
    ) -> None:
        """Records a materialized (`table`/`incremental`) table without active CLS or RLS."""
        bucket = self.ungoverned_materialized_tables_by_module.setdefault(module_id, [])
        if all(existing_name != table_name for existing_name, _ in bucket):
            bucket.append((table_name, materialization_type))

    def record_partial_materialized_table(
        self,
        module_id: str,
        table_name: str,
        materialization_type: str,
        *,
        has_cls: bool,
        has_rls: bool,
    ) -> None:
        """Records a materialized table that has only CLS or only RLS for propagation checks."""
        bucket = self.partial_materialized_tables_by_module.setdefault(module_id, [])
        if all(existing_name != table_name for existing_name, _, _, _ in bucket):
            bucket.append((table_name, materialization_type, has_cls, has_rls))

    def validate_downstream_propagation(self, workspace: ResolvedWorkspace) -> list[str]:
        """Emits warnings when ungoverned materialized product tables consume governed upstreams.

        Propagates governance transitively across intermediate ``view`` hops, evaluates
        intra-module Layer 1 -> Layer 2 sibling ``ctx.ref`` dependencies, and resolves both
        product ``(published_name, definition_stem)`` and foundation ``match_names`` aliases.
        """
        security = get_global_security(workspace.global_config)
        if security is None or not security.enabled:
            return []

        products = list(getattr(workspace, "products", ()) or ())
        foundations = list(getattr(workspace, "foundations", ()) or ())

        extra_aliases: dict[str, list[set[str]]] = {}
        dataset_to_module_ids: dict[str, list[str]] = {}
        known_product_tables: dict[str, set[str]] = {}
        views_by_module: dict[str, set[str]] = {
            mod_id: set(v_set) for mod_id, v_set in self.view_tables_by_module.items()
        }

        def _add_extra_alias(mod_id: str, a: str, b: str) -> None:
            pair = {a.lower(), b.lower()}
            if len(pair) < 2:
                return
            grps = extra_aliases.setdefault(mod_id, [])
            hits = [g for g in grps if g & pair]
            merged = set(pair)
            for h in hits:
                merged.update(h)
                grps.remove(h)
            grps.append(merged)

        for f_node in foundations:
            f_ds = getattr(f_node, "target_dataset", None)
            if f_ds is not None and getattr(f_ds, "dataset_id", None):
                dataset_to_module_ids.setdefault(str(f_ds.dataset_id).lower(), []).append(
                    f_node.module_id
                )
            f_ts = getattr(f_node, "table_settings", None)
            if f_ts is not None:
                for f_item in extract_foundation_table_items(
                    f_ts, version=getattr(f_node, "active_variant", None)
                ):
                    tgt = getattr(f_item, "resolved_target_table_name", None)
                    src = getattr(f_item, "resolved_source_table_name", None)
                    if tgt and src:
                        _add_extra_alias(f_node.module_id, str(tgt), str(src))
                    src_obj = getattr(f_item, "source", None)
                    if tgt and src_obj is not None:
                        extra_match = getattr(f_item, "match_names", None)
                        if isinstance(extra_match, (set, frozenset, list, tuple)):
                            for m_name in extra_match:
                                if isinstance(m_name, str) and m_name:
                                    _add_extra_alias(f_node.module_id, str(tgt), m_name)
                        src_items = (
                            src_obj.items()
                            if isinstance(src_obj, Mapping)
                            else (vars(src_obj).items() if hasattr(src_obj, "__dict__") else ())
                        )
                        for fld_name, fld_val in src_items:
                            fld_str = str(fld_name)
                            if (
                                (
                                    fld_str.endswith("table_name")
                                    or fld_str.lower().endswith("tablename")
                                )
                                and isinstance(fld_val, str)
                                and fld_val
                            ):
                                _add_extra_alias(f_node.module_id, str(tgt), fld_val)

        parsed_refs: dict[str, dict[str, tuple[tuple[str, str], ...]]] = {
            mod_id: dict(t_map) for mod_id, t_map in self.parsed_table_refs_by_module.items()
        }

        for p_node in products:
            p_ds = getattr(p_node, "target_dataset", None)
            p_ds_id = (
                str(p_ds.dataset_id)
                if p_ds is not None and getattr(p_ds, "dataset_id", None)
                else None
            )
            if p_ds_id:
                dataset_to_module_ids.setdefault(p_ds_id.lower(), []).append(p_node.module_id)

            mod_known = known_product_tables.setdefault(p_node.module_id, set())
            pub_to_stem = getattr(p_node, "published_to_stem", None) or {}
            if isinstance(pub_to_stem, Mapping):
                for pub_n, stem_n in pub_to_stem.items():
                    if pub_n:
                        mod_known.add(str(pub_n).lower())
                    if stem_n:
                        mod_known.add(str(stem_n).lower())
                    if pub_n and stem_n:
                        _add_extra_alias(p_node.module_id, str(pub_n), str(stem_n))

            tbl_mats = getattr(p_node, "table_materializations", None) or {}
            if isinstance(tbl_mats, Mapping):
                for t_name, mt_val in tbl_mats.items():
                    t_str = str(t_name)
                    mod_known.add(t_str.lower())
                    if str(mt_val).lower() == MaterializationType.VIEW.value:
                        v_bucket = views_by_module.setdefault(p_node.module_id, set())
                        v_bucket.update(
                            self._expand_aliases(p_node.module_id, t_str.lower(), extra_aliases)
                        )

            eff_ts = getattr(p_node, "effective_table_settings", None)
            if isinstance(eff_ts, Mapping):
                for stem_k, p_item in eff_ts.items():
                    if not getattr(p_item, "enabled", True):
                        continue
                    pub_k = str(getattr(p_item, "table_name", None) or stem_k)
                    mod_known.add(str(stem_k).lower())
                    mod_known.add(pub_k.lower())
                    _add_extra_alias(p_node.module_id, pub_k, str(stem_k))
                    raw_mt = getattr(p_item, "materialization_type", None)
                    mt_str = (
                        raw_mt.value if isinstance(raw_mt, MaterializationType) else str(raw_mt)
                    ).lower()
                    if mt_str == MaterializationType.VIEW.value and (
                        "materialization_type" in getattr(p_item, "model_fields_set", set())
                    ):
                        v_bucket = views_by_module.setdefault(p_node.module_id, set())
                        v_bucket.update(
                            self._expand_aliases(p_node.module_id, pub_k.lower(), extra_aliases)
                        )

            for g_tbl in self.governed_tables_by_module.get(p_node.module_id, ()):
                mod_known.add(g_tbl)
            for u_tbl, _ in self.ungoverned_materialized_tables_by_module.get(p_node.module_id, ()):
                mod_known.add(u_tbl.lower())
            for p_tbl, _, _, _ in self.partial_materialized_tables_by_module.get(
                p_node.module_id, ()
            ):
                mod_known.add(p_tbl.lower())
            for v_tbl in views_by_module.get(p_node.module_id, ()):
                mod_known.add(v_tbl)

            # Fallback scan of on-disk definition files if validate_downstream_propagation is
            # called without prior FlatProductBuilder.build ref recording.
            if p_node.module_id not in parsed_refs:
                mod_dir = getattr(p_node, "module_dir", None)
                builder_cls = getattr(p_node, "builder_cls", None)
                discover_fn = (
                    getattr(builder_cls, "discover_definition_files", None)
                    if builder_cls is not None
                    else None
                )
                if mod_dir is not None and callable(discover_fn):
                    try:
                        disc_files = discover_fn(
                            mod_dir, active_variant=getattr(p_node, "active_variant", None)
                        )
                    except (OSError, TypeError, ValueError, CortexConfigError) as exc:
                        logger.debug(
                            "Skipping fallback definition scan for '%s': %s",
                            p_node.module_id,
                            exc,
                        )
                        disc_files = {}
                    if isinstance(disc_files, Mapping):
                        for fp in disc_files.values():
                            try:
                                raw_src = fp.read_text(encoding="utf-8")
                            except OSError:
                                continue
                            file_refs = extract_definition_table_refs(
                                raw_src, target_dataset_id=p_ds_id
                            )
                            if file_refs:
                                mod_ref_map = parsed_refs.setdefault(p_node.module_id, {})
                                for alias in self._expand_aliases(
                                    p_node.module_id, fp.stem.lower(), extra_aliases
                                ):
                                    mod_ref_map[alias] = file_refs

        eff_gov: dict[str, set[str]] = {}
        eff_cls: dict[str, set[str]] = {}
        eff_rls: dict[str, set[str]] = {}
        for mod_id, gov_set in self.governed_tables_by_module.items():
            cls_src = self.cls_governed_tables_by_module.get(mod_id, set())
            rls_src = self.rls_governed_tables_by_module.get(mod_id, set())
            g_out = eff_gov.setdefault(mod_id, set())
            c_out = eff_cls.setdefault(mod_id, set())
            r_out = eff_rls.setdefault(mod_id, set())
            for name_l in gov_set:
                expanded = self._expand_aliases(mod_id, name_l, extra_aliases)
                g_out.update(expanded)
                if name_l in cls_src:
                    c_out.update(expanded)
                if name_l in rls_src:
                    r_out.update(expanded)

        def _dep_key_to_module_id(p_node: Any, dep_key: str) -> str | None:
            resolved_deps = getattr(p_node, "resolved_dependencies", None) or {}
            raw_bindings = (
                getattr(getattr(p_node, "config", None), "dependency_bindings", None) or {}
            )
            up_binding = resolved_deps.get(dep_key)
            up_id = (
                getattr(up_binding, "module_id", None)
                if up_binding is not None
                else raw_bindings.get(dep_key)
            )
            return str(up_id) if up_id else None

        def _collect_manifest_upstreams(
            p_node: Any,
            *,
            exclude_dep_keys: frozenset[str] = frozenset(),
        ) -> tuple[list[str], list[str], list[str]]:
            gov_hits: list[str] = []
            cls_hits: list[str] = []
            rls_hits: list[str] = []
            resolved_deps = getattr(p_node, "resolved_dependencies", None) or {}
            raw_bindings = (
                getattr(getattr(p_node, "config", None), "dependency_bindings", None) or {}
            )
            dep_keys = list(dict.fromkeys([*resolved_deps.keys(), *raw_bindings.keys()]))
            for dep_key in dep_keys:
                if dep_key in exclude_dep_keys:
                    continue
                up_binding = resolved_deps.get(dep_key)
                up_module_id = _dep_key_to_module_id(p_node, dep_key)
                if not up_module_id:
                    continue
                up_governed = eff_gov.get(up_module_id)
                if not up_governed:
                    continue
                up_cls = eff_cls.get(up_module_id, set())
                up_rls = eff_rls.get(up_module_id, set())
                manifest = getattr(p_node, "manifest", None)
                dep_info = manifest.dependencies.get(dep_key) if manifest else None
                active_ver = getattr(up_binding, "active_variant", None) or getattr(
                    p_node, "active_variant", None
                )
                if (
                    dep_info is not None
                    and hasattr(dep_info, "is_active_for_version")
                    and not dep_info.is_active_for_version(active_ver)
                ):
                    continue
                if dep_info is not None and hasattr(dep_info, "get_required_tables"):
                    dep_tables = dep_info.get_required_tables(active_ver)
                else:
                    raw_tables = getattr(dep_info, "tables", None) if dep_info is not None else None
                    if isinstance(raw_tables, Mapping):
                        dep_tables = [t for tbl_list in raw_tables.values() for t in tbl_list]
                    else:
                        dep_tables = list(raw_tables) if raw_tables else []
                if dep_tables:
                    matched = [
                        t
                        for t in dep_tables
                        if self._expand_aliases(up_module_id, str(t).lower(), extra_aliases)
                        & up_governed
                    ]
                else:
                    matched = sorted(up_governed)
                for tbl in matched:
                    tbl_aliases = self._expand_aliases(
                        up_module_id, str(tbl).lower(), extra_aliases
                    )
                    ref_label = f"{up_module_id}.{tbl}"
                    if ref_label not in gov_hits:
                        gov_hits.append(ref_label)
                    if (tbl_aliases & up_cls) and ref_label not in cls_hits:
                        cls_hits.append(ref_label)
                    if (tbl_aliases & up_rls) and ref_label not in rls_hits:
                        rls_hits.append(ref_label)
            return gov_hits, cls_hits, rls_hits

        def _collect_explicit_ref_upstreams(
            p_node: Any,
            table_lower: str,
            *,
            intra_only: bool,
        ) -> tuple[list[str], list[str], list[str]]:
            gov_hits: list[str] = []
            cls_hits: list[str] = []
            rls_hits: list[str] = []
            self_aliases = self._expand_aliases(p_node.module_id, table_lower, extra_aliases)
            file_refs = parsed_refs.get(p_node.module_id, {}).get(table_lower, ())
            mod_known = known_product_tables.get(p_node.module_id, set())

            def _record_hit(target_mod_id: str, ref_tbl: str) -> None:
                tbl_l = ref_tbl.lower()
                if target_mod_id == p_node.module_id and tbl_l in self_aliases:
                    return
                up_g = eff_gov.get(target_mod_id)
                if not up_g:
                    return
                tbl_aliases = self._expand_aliases(target_mod_id, tbl_l, extra_aliases)
                if not (tbl_aliases & up_g):
                    return
                label = f"{target_mod_id}.{ref_tbl}"
                if label not in gov_hits:
                    gov_hits.append(label)
                if (tbl_aliases & eff_cls.get(target_mod_id, set())) and label not in cls_hits:
                    cls_hits.append(label)
                if (tbl_aliases & eff_rls.get(target_mod_id, set())) and label not in rls_hits:
                    rls_hits.append(label)

            for scope, ref_tbl in file_refs:
                if scope == "self":
                    _record_hit(p_node.module_id, ref_tbl)
                elif scope == "unqualified":
                    if ref_tbl.lower() in mod_known or (
                        self._expand_aliases(p_node.module_id, ref_tbl.lower(), extra_aliases)
                        & eff_gov.get(p_node.module_id, set())
                    ):
                        _record_hit(p_node.module_id, ref_tbl)
                    elif not intra_only:
                        resolved_deps = getattr(p_node, "resolved_dependencies", None) or {}
                        raw_bindings = (
                            getattr(getattr(p_node, "config", None), "dependency_bindings", None)
                            or {}
                        )
                        for dk in dict.fromkeys([*resolved_deps.keys(), *raw_bindings.keys()]):
                            up_mid = _dep_key_to_module_id(p_node, dk)
                            if up_mid:
                                _record_hit(up_mid, ref_tbl)
                elif scope.startswith("source:") and not intra_only:
                    dep_key = scope.split(":", 1)[1]
                    up_mid = _dep_key_to_module_id(p_node, dep_key)
                    if up_mid:
                        _record_hit(up_mid, ref_tbl)
                elif scope.startswith("dataset:"):
                    ds_l = scope.split(":", 1)[1].lower()
                    for cand_mod_id in dataset_to_module_ids.get(ds_l, ()):
                        if intra_only and cand_mod_id != p_node.module_id:
                            continue
                        _record_hit(cand_mod_id, ref_tbl)
            return gov_hits, cls_hits, rls_hits

        def _resolved_literal_source_dep_keys(
            file_refs: Sequence[tuple[str, str]],
        ) -> frozenset[str]:
            literal_keys = {
                scope.split(":", 1)[1] for scope, _ in file_refs if scope.startswith("source:")
            }
            dynamic_keys = {
                scope.split(":", 1)[1]
                for scope, _ in file_refs
                if scope.startswith("source_dynamic:")
            }
            return frozenset(literal_keys - dynamic_keys)

        def _combine_ref_and_manifest_upstreams(
            node_obj: Any,
            t_lower: str,
            ref_map: Mapping[str, tuple[tuple[str, str], ...]],
        ) -> tuple[list[str], list[str], list[str]]:
            if t_lower not in ref_map:
                return _collect_manifest_upstreams(node_obj)
            file_refs = ref_map.get(t_lower, ())
            narrowed_dep_keys = _resolved_literal_source_dep_keys(file_refs)
            rem_gov, rem_cls, rem_rls = _collect_manifest_upstreams(
                node_obj, exclude_dep_keys=narrowed_dep_keys
            )
            exp_gov, exp_cls, exp_rls = _collect_explicit_ref_upstreams(
                node_obj, t_lower, intra_only=False
            )
            gov = list(dict.fromkeys([*exp_gov, *rem_gov]))
            cls = list(dict.fromkeys([*exp_cls, *rem_cls]))
            rls = list(dict.fromkeys([*exp_rls, *rem_rls]))
            return gov, cls, rls

        # Fixed-point transitive propagation across intermediate view and ungoverned/partially
        # governed materialized table hops (foundation -> SA view/incremental -> L1 -> L2).
        changed = True
        while changed:
            changed = False
            for p_node in products:
                mod_ref_map = parsed_refs.get(p_node.module_id, {})
                passthrough_tables: set[str] = set(views_by_module.get(p_node.module_id, ()))
                for u_tbl, _ in self.ungoverned_materialized_tables_by_module.get(
                    p_node.module_id, ()
                ):
                    passthrough_tables.add(u_tbl.lower())
                for p_tbl, _, _, _ in self.partial_materialized_tables_by_module.get(
                    p_node.module_id, ()
                ):
                    passthrough_tables.add(p_tbl.lower())
                if not passthrough_tables:
                    continue
                for pt_lower in sorted(passthrough_tables):
                    v_gov, v_cls, v_rls = _combine_ref_and_manifest_upstreams(
                        p_node, pt_lower, mod_ref_map
                    )
                    if not v_gov:
                        continue
                    v_aliases = self._expand_aliases(p_node.module_id, pt_lower, extra_aliases)
                    g_bucket = eff_gov.setdefault(p_node.module_id, set())
                    c_bucket = eff_cls.setdefault(p_node.module_id, set())
                    r_bucket = eff_rls.setdefault(p_node.module_id, set())
                    before_sizes = (len(g_bucket), len(c_bucket), len(r_bucket))
                    g_bucket.update(v_aliases)
                    if v_cls:
                        c_bucket.update(v_aliases)
                    if v_rls:
                        r_bucket.update(v_aliases)
                    if (len(g_bucket), len(c_bucket), len(r_bucket)) != before_sizes:
                        changed = True

        warnings: list[str] = []
        for p_node in products:
            ungoverned = self.ungoverned_materialized_tables_by_module.get(p_node.module_id, [])
            partial = self.partial_materialized_tables_by_module.get(p_node.module_id, [])
            if not ungoverned and not partial:
                continue

            mod_ref_map = parsed_refs.get(p_node.module_id, {})

            for table_name, mat_type in ungoverned:
                t_gov, _, _ = _combine_ref_and_manifest_upstreams(
                    p_node, table_name.lower(), mod_ref_map
                )
                if not t_gov:
                    continue
                upstream_desc = ", ".join(t_gov)
                msg = (
                    f"Downstream materialized table '{table_name}' "
                    f"(materializationType='{mat_type}') in product module '{p_node.module_id}' "
                    f"depends on governed upstream table(s) [{upstream_desc}] with active "
                    "Row- or Column-Level Security, but has no resolved CLS or RLS of its own. "
                    "BigQuery does not automatically propagate column policy tags or Row Access "
                    "Policies to downstream materialized tables."
                )
                logger.warning("%s", msg)
                warnings.append(msg)

            for table_name, mat_type, has_cls, has_rls in partial:
                _, t_cls, t_rls = _combine_ref_and_manifest_upstreams(
                    p_node, table_name.lower(), mod_ref_map
                )
                if not has_rls and t_rls:
                    rls_desc = ", ".join(t_rls)
                    msg = (
                        f"Downstream materialized table '{table_name}' "
                        f"(materializationType='{mat_type}') in product module "
                        f"'{p_node.module_id}' depends on RLS-governed upstream table(s) "
                        f"[{rls_desc}], but has no resolved Row-Level Security of its own. "
                        "BigQuery does not automatically propagate Row Access Policies to "
                        "downstream materialized tables."
                    )
                    logger.warning("%s", msg)
                    warnings.append(msg)
                if not has_cls and t_cls:
                    cls_desc = ", ".join(t_cls)
                    msg = (
                        f"Downstream materialized table '{table_name}' "
                        f"(materializationType='{mat_type}') in product module "
                        f"'{p_node.module_id}' depends on CLS-governed upstream table(s) "
                        f"[{cls_desc}], but has no resolved Column-Level Security of its own. "
                        "BigQuery does not automatically propagate column policy tags to "
                        "downstream materialized tables."
                    )
                    logger.warning("%s", msg)
                    warnings.append(msg)

        return warnings

    def validate_tier2_matches(self, global_config: GlobalConfig) -> None:
        """Validates Tier 2 policyTag aliases and fails when enabled rules match zero targets."""
        security = get_global_security(global_config)
        if security is None or not security.enabled:
            return

        zero_match_errors: list[str] = []

        for domain_rule in security.domain_rules:
            if not domain_rule.enabled:
                continue

            if not domain_rule.column_tags and not domain_rule.mandatory_row_filters:
                zero_match_errors.append(
                    f"Tier 2 domain security rule '{domain_rule.name}' declares neither "
                    "'columnTags' nor 'mandatoryRowFilters' and matched zero tables."
                )
                continue

            for tag_idx, tag_rule in enumerate(domain_rule.column_tags):
                if tag_rule.enabled:
                    resolve_policy_tag_uri(
                        tag_rule.policy_tag,
                        security,
                        context=f"domainRules['{domain_rule.name}'].columnTags[{tag_idx}]",
                    )

            has_enabled_children = any(t.enabled for t in domain_rule.column_tags) or any(
                rf.enabled for rf in domain_rule.mandatory_row_filters
            )
            if not has_enabled_children:
                continue

            if self.domain_rule_matches.get(domain_rule.name, 0) == 0:
                selectors_desc = []
                if domain_rule.module_paths:
                    selectors_desc.append(f"modulePaths={domain_rule.module_paths}")
                if domain_rule.module_ids:
                    selectors_desc.append(f"moduleIds={domain_rule.module_ids}")
                zero_match_errors.append(
                    f"Tier 2 domain security rule '{domain_rule.name}' "
                    f"({', '.join(selectors_desc)}) matched zero enabled materialized "
                    "tables across the build."
                )
                continue

            for tag_idx, tag_rule in enumerate(domain_rule.column_tags):
                if (
                    tag_rule.enabled
                    and self.column_tag_matches.get((domain_rule.name, tag_idx), 0) == 0
                ):
                    zero_match_errors.append(
                        f"Tier 2 columnTags rule #{tag_idx} (policyTag='{tag_rule.policy_tag}', "
                        f"matchExact={tag_rule.match_exact}, matchSuffix={tag_rule.match_suffix}) "
                        f"in domain rule '{domain_rule.name}' matched zero columns across enabled "
                        "materialized tables."
                    )

            for rf in domain_rule.mandatory_row_filters:
                if rf.enabled and self.row_filter_matches.get((domain_rule.name, rf.name), 0) == 0:
                    zero_match_errors.append(
                        f"Tier 2 mandatoryRowFilter '{rf.name}' "
                        f"(applyIfColumnsExist={rf.apply_if_columns_exist}) in domain rule "
                        f"'{domain_rule.name}' matched zero enabled materialized tables."
                    )

        if zero_match_errors:
            joined = "\n  - ".join(zero_match_errors)
            raise CortexConfigError(
                f"Enabled Tier 2 domain security rules matched zero targets:\n  - {joined}",
                hint=(
                    "Update 'modulePaths', 'moduleIds', 'matchExact'/'matchSuffix', or "
                    "'applyIfColumnsExist' selectors (or disable unused rules with "
                    "'enabled: false') so each enabled rule applies to a materialized table."
                ),
            )


def resolve_policy_tag_uri(
    tag_ref: str,
    global_security: GlobalSecurityConfig,
    *,
    context: str,
) -> str:
    """Resolves a policyTag alias or full Policy Tag resource URI."""
    normalized = tag_ref.strip()
    if POLICY_TAG_URI_RE.match(normalized):
        return normalized
    uri = global_security.policy_tags.get(normalized)
    if uri:
        return uri
    defined = sorted(global_security.policy_tags.keys())
    raise CortexConfigError(
        f"Undefined policyTag alias '{normalized}' in {context}.",
        hint=(
            f"Define '{normalized}' under 'data.security.policyTags' (defined aliases: {defined}) "
            "or specify a full Policy Tag URI "
            "('projects/<project>/locations/<location>/taxonomies/<taxonomy>/policyTags/<tag>')."
        ),
    )


def domain_rule_matches_module(
    rule: DomainSecurityRule,
    *,
    module_id: str,
    module_path: str,
) -> bool:
    """Returns True when ``rule`` targets ``(module_id, module_path)`` (AND-ed when both set)."""
    path_ok = (
        True
        if rule.module_paths is None
        else any(fnmatch.fnmatchcase(module_path, pat) for pat in rule.module_paths)
    )
    id_ok = True if rule.module_ids is None else (module_id in rule.module_ids)
    return path_ok and id_ok


def column_matches_tag_rule(column_name: str, tag_rule: ColumnTagRule) -> bool:
    """Returns True when ``column_name`` matches ``tag_rule`` exact or suffix selectors."""
    col_lower = column_name.lower()
    if any(col_lower == exact.lower() for exact in tag_rule.match_exact):
        return True
    return any(col_lower.endswith(suffix.lower()) for suffix in tag_rule.match_suffix)


@dataclasses.dataclass(frozen=True)
class ResolvedRowAccessPolicy:
    """Resolved Row Access Policy payload for BigQuery Dataform table generation."""

    name: str
    grantees: tuple[str, ...]
    filter_predicate: str


@dataclasses.dataclass(frozen=True)
class SecurityResolutionResult:
    """Typed result returned by ``resolve_table_security``."""

    enabled: bool = True
    column_tags: Mapping[str, str] = dataclasses.field(default_factory=dict)
    row_access_policies: tuple[ResolvedRowAccessPolicy, ...] = ()
    cleared_column_tags: tuple[str, ...] = ()
    dropped_row_access_policies: tuple[str, ...] = ()

    def to_table_config_dict(self) -> dict[str, Any] | None:
        """Serializes to the JSON-compatible ``tableConfig.security`` dict shape."""
        if not self.enabled:
            disabled_payload: dict[str, Any] = {"enabled": False}
            if self.cleared_column_tags:
                disabled_payload["clearedColumnTags"] = list(self.cleared_column_tags)
            return disabled_payload
        payload: dict[str, Any] = {}
        if self.column_tags:
            payload["columnTags"] = dict(self.column_tags)
        if self.row_access_policies:
            payload["rowAccessPolicies"] = [
                {
                    "name": pol.name,
                    "grantees": list(pol.grantees),
                    "filterPredicate": pol.filter_predicate,
                }
                for pol in self.row_access_policies
            ]
        if self.cleared_column_tags:
            payload["clearedColumnTags"] = list(self.cleared_column_tags)
        if self.dropped_row_access_policies:
            payload["droppedRowAccessPolicies"] = list(self.dropped_row_access_policies)
        return payload or None


def _normalize_pipeline_sa(raw_value: str, field_name: str) -> str:
    """Validates and normalizes a pipeline SA via ``normalize_service_account_email``."""
    try:
        return normalize_service_account_email(str(raw_value), field_name=field_name)
    except ValueError as exc:
        raise CortexConfigError(str(exc)) from exc


def resolve_pipeline_service_accounts(
    global_config: GlobalConfig,
) -> list[str]:
    """Resolves Dataform execution service account email(s) for RLS pipeline bypass grants.

    Per-enabled Dataform target precedence:
    1. ``targetSettings.serviceAccount``
    2. ``data.security.pipelineServiceAccount``
    """
    accounts: list[str] = []
    security = get_global_security(global_config)

    if global_config.deployment and global_config.deployment.targets:
        for target in global_config.deployment.targets:
            if not (target.enabled and target.type == DeploymentTargetType.DATAFORM):
                continue
            settings = target.target_settings
            explicit_sa = getattr(settings, "service_account", None)
            if explicit_sa:
                norm_sa = _normalize_pipeline_sa(explicit_sa, "targetSettings.serviceAccount")
                if norm_sa not in accounts:
                    accounts.append(norm_sa)
                continue

            if security and security.pipeline_service_account:
                norm_pipe = _normalize_pipeline_sa(
                    security.pipeline_service_account, "pipelineServiceAccount"
                )
                if norm_pipe not in accounts:
                    accounts.append(norm_pipe)
                continue

            repo_proj = getattr(settings, "repository_project_id", None) or "<project>"
            repo_region = getattr(settings, "repository_region", None) or "<region>"
            repo_name = getattr(settings, "repository_name", None) or "<repository>"
            raise CortexConfigError(
                "Cannot resolve Dataform execution service account for 'cortex_pipeline_sa_bypass' "
                f"on Dataform deployment target '{repo_proj}/{repo_region}/{repo_name}' while "
                "'data.security.autoGrantDataformServiceAccount' is enabled.",
                hint=(
                    "Set 'targetSettings.serviceAccount' on the Dataform deployment target, "
                    "set 'data.security.pipelineServiceAccount' in config.yaml, or set "
                    "'data.security.autoGrantDataformServiceAccount: false'."
                ),
            )

    if not accounts and security and security.pipeline_service_account:
        norm_fallback = _normalize_pipeline_sa(
            security.pipeline_service_account, "pipelineServiceAccount"
        )
        accounts.append(norm_fallback)

    return accounts


def _try_parse_ref_args(raw_args: str) -> tuple[tuple[str, ...] | None, str | None]:
    """Parses 2- or 3-argument identifier literals inside ``${ref(...)}``."""
    parts = raw_args.split(",")
    if len(parts) not in (2, 3):
        return (
            None,
            'expected 2 arguments ${ref("binding_or_dataset", "table")} or 3 arguments '
            '${ref("project", "dataset", "table")}.',
        )
    parsed: list[str] = []
    for part in parts:
        m = _REF_STRING_ARG_RE.match(part)
        if not m:
            return None, f"invalid argument {part.strip()!r}: expected quoted identifier literal."
        val = m.group(1) or m.group(2) or ""
        if not val or val != val.strip() or not _VALID_REF_ARG_RE.match(val):
            return None, f"invalid argument {val!r}: only [A-Za-z0-9_.:-] characters are allowed."
        parsed.append(val)
    return tuple(parsed), None


def _parse_ref_args(
    raw_args: str,
    *,
    policy_name: str,
    table_name: str,
    module_id: str,
) -> tuple[str, ...]:
    """Parses 2- or 3-arg literals inside ``${ref(...)}`` or raises ``CortexConfigError``."""
    parsed, err = _try_parse_ref_args(raw_args)
    if err is not None or parsed is None:
        raise CortexConfigError(
            f"Invalid ${{ref({raw_args})}} in Row Access Policy '{policy_name}' on table "
            f"'{table_name}' (module '{module_id}'): {err}",
            hint=(
                "All ${ref(...)} arguments must be quoted identifier literals, e.g. "
                '${ref("ds", "tbl")}.'
            ),
        )
    return parsed


def _product_item_is_view(
    p_mod: ResolvedProductModule,
    pub_name: str,
    item: ProductTableItem | None,
) -> bool:
    """Returns True if the resolved product table materializes as a BigQuery VIEW."""
    mat_map = getattr(p_mod, "table_materializations", None)
    if mat_map and pub_name in mat_map:
        return str(mat_map[pub_name]).lower() == MaterializationType.VIEW.value
    if item is not None:
        return item.materialization_type == MaterializationType.VIEW
    return False


def _match_product_table(
    p_mod: ResolvedProductModule,
    lookup_lower: str,
) -> tuple[bool, str | None, ProductTableItem | None, bool, bool]:
    """Matches ``lookup_lower`` against enabled/published tables on ``p_mod``.

    Returns ``(matched, canonical_table_name, table_item, is_view, has_known_tables)``.
    """
    if p_mod.effective_table_settings is not None:
        enabled_items = [
            (item.table_name or stem_key, item)
            for stem_key, item in p_mod.effective_table_settings.items()
            if item.enabled
        ]
    else:
        enabled_items = list(
            iter_enabled_product_table_items(p_mod.table_settings, version=p_mod.active_variant)
        )

    for pub_name, item in enabled_items:
        if pub_name.lower() == lookup_lower:
            return True, pub_name, item, _product_item_is_view(p_mod, pub_name, item), True

    if p_mod.published_tables:
        for pub_name in p_mod.published_tables:
            if pub_name.lower() == lookup_lower:
                return True, pub_name, None, _product_item_is_view(p_mod, pub_name, None), True

    has_known = (
        p_mod.effective_table_settings is not None
        or p_mod.published_tables is not None
        or bool(enabled_items)
    )
    return False, None, None, False, has_known


def _is_foundation_table_retained(
    f_node: Any,
    lookup_lower: str,
) -> bool:
    """Returns True when ``lookup_lower`` is retained in ``f_node``."""
    req = getattr(f_node, "required_tables", None)
    if req is None or lookup_lower in req:
        return True
    ts = getattr(f_node, "table_settings", None)
    if ts is None:
        return False
    active_ver = getattr(f_node, "active_variant", None)
    for f_item in extract_foundation_table_items(ts, version=active_ver):
        if getattr(f_item, "enabled", True) is False:
            continue
        match_names = getattr(f_item, "match_names", None)
        item_names = (
            {str(n).lower() for n in match_names if str(n)}
            if match_names is not None
            else {
                str(n).lower()
                for n in (
                    getattr(f_item, "resolved_target_table_name", None),
                    getattr(f_item, "resolved_source_table_name", None),
                )
                if isinstance(n, str) and n
            }
        )
        if (
            getattr(f_item, "deploy_always", False) or bool(item_names & req)
        ) and lookup_lower in item_names:
            return True
    return False


def _inspect_dag_target(
    project_id: str,
    dataset_id: str,
    lookup_table: str,
    global_config: GlobalConfig,
    *,
    policy_name: str,
    table_name: str,
    module_id: str,
    workspace: ResolvedWorkspace,
) -> tuple[bool, str]:
    """Checks whether ``(project_id, dataset_id, lookup_table)`` is built in the Dataform DAG.

    Raises ``CortexConfigError`` if the target resolves to a ``view``-materialized Cortex model
    or a foundation table pruned from ``required_tables``.
    Returns ``(is_in_dataform_dag, canonical_table_name)``.
    """
    del global_config
    lookup_lower = lookup_table.lower()

    for f_mod in workspace.foundations:
        if not f_mod.enabled or f_mod.external or f_mod.target_dataset is None:
            continue
        f_ds = f_mod.target_dataset
        if f_ds.project_id == project_id and f_ds.dataset_id == dataset_id:
            enabled_targets = f_mod.get_enabled_tables(
                lowercase=False,
                include_source_aliases=False,
            )
            for t_name in enabled_targets:
                if t_name.lower() == lookup_lower:
                    if not _is_foundation_table_retained(f_mod, lookup_lower):
                        raise CortexConfigError(
                            f"Table '{lookup_table}' in foundation '{f_mod.module_id}' referenced "
                            f"in Row Access Policy '{policy_name}' on table '{table_name}' "
                            f"(module '{module_id}') is pruned from 'required_tables' and will "
                            "not be built."
                        )
                    return True, t_name.lower()

    for p_mod in workspace.products:
        if not p_mod.enabled:
            continue
        p_ds = p_mod.target_dataset
        if p_ds.project_id == project_id and p_ds.dataset_id == dataset_id:
            matched, pub_name, _item, is_view, _has_known = _match_product_table(
                p_mod, lookup_lower
            )
            if matched and pub_name is not None:
                if is_view:
                    raise CortexConfigError(
                        f"Row Access Policy '{policy_name}' on table '{table_name}' "
                        f"(module '{module_id}') references view '{pub_name}' in product "
                        f"module '{p_mod.module_id}' via ${{ref(...)}}. BigQuery Row Access "
                        "Policy subqueries only support materialized tables.",
                        hint=(
                            f"Change '{pub_name}' to materializationType 'table' or "
                            "'incremental', or reference a materialized entitlements table."
                        ),
                    )
                return True, pub_name

    return False, lookup_table


@dataclasses.dataclass(frozen=True)
class ResolvedRefTarget:
    """Resolved coordinates and DAG membership for a ``${ref(...)}`` lookup table."""

    project_id: str
    dataset_id: str
    table_name: str
    is_external_to_dag: bool


def _validate_ref_syntax(
    predicate: str,
    *,
    policy_name: str,
    table_name: str,
    module_id: str,
) -> None:
    """Rejects unclosed or malformed ``${ref...`` expressions before substitution."""
    valid_spans = [m.span() for m in _REF_PLACEHOLDER_RE.finditer(predicate)]
    for call_match in _REF_CALL_PREFIX_RE.finditer(predicate):
        pos = call_match.start()
        if not any(start == pos for start, _ in valid_spans):
            raise CortexConfigError(
                f"Malformed ${{ref(...)}} expression in Row Access Policy '{policy_name}' on "
                f"table '{table_name}' (module '{module_id}'): {predicate!r}.",
                hint=(
                    "Ensure every ${ref(...)} placeholder is properly closed with matching "
                    "parentheses and braces, e.g. ${ref('binding_or_dataset', 'table')}."
                ),
            )


def resolve_predicate_refs(
    predicate: str,
    *,
    module_config: BaseModuleConfig,
    global_config: GlobalConfig,
    policy_name: str,
    table_name: str,
    workspace: ResolvedWorkspace | None = None,
    catalog_service: Any = None,
) -> tuple[str, list[ResolvedRefTarget]]:
    """Resolves ``${ref(...)}`` placeholders to canonical ``${ref("proj", "ds", "table")}``."""
    _validate_ref_syntax(
        predicate,
        policy_name=policy_name,
        table_name=table_name,
        module_id=module_config.module_id,
    )
    if not _REF_PLACEHOLDER_RE.search(predicate):
        return predicate, []

    if workspace is None:
        raise CortexConfigError(
            f"Row Access Policy '{policy_name}' on table '{table_name}' "
            f"(module '{module_config.module_id}') requires a resolved workspace to resolve "
            "${ref(...)} placeholders.",
            hint="Resolve the configuration via WorkspaceResolver.resolve(...) first.",
        )

    module_id = module_config.module_id
    dep_bindings = getattr(module_config, "dependency_bindings", None) or {}
    resolved_foundations = {m.module_id: m for m in workspace.foundations if m.enabled}
    resolved_products = {m.module_id: m for m in workspace.products if m.enabled}
    enabled_catalogs = {c.id: c.config for c in workspace.catalogs if c.enabled}
    datasets_by_id = dict(workspace.datasets)

    resolved_targets: list[ResolvedRefTarget] = []

    def _replace_ref(match: re.Match[str]) -> str:
        args = _parse_ref_args(
            match.group(1),
            policy_name=policy_name,
            table_name=table_name,
            module_id=module_id,
        )
        if len(args) == 3:
            proj, ds, raw_tbl = args
            in_dag, canon_tbl = _inspect_dag_target(
                proj,
                ds,
                raw_tbl,
                global_config,
                policy_name=policy_name,
                table_name=table_name,
                module_id=module_id,
                workspace=workspace,
            )
            resolved_targets.append(
                ResolvedRefTarget(
                    project_id=proj,
                    dataset_id=ds,
                    table_name=canon_tbl,
                    is_external_to_dag=not in_dag,
                )
            )
            return f'${{ref("{proj}", "{ds}", "{canon_tbl}")}}'

        key, raw_tbl = args
        lookup_lower = raw_tbl.lower()

        # Priority 1: Module dependencyBindings key
        if key in dep_bindings:
            bound_id = dep_bindings[key]
            if bound_id in resolved_foundations:
                f_node = resolved_foundations[bound_id]
                if f_node.external:
                    src_ds = f_node.source_dataset
                    resolved_targets.append(
                        ResolvedRefTarget(
                            project_id=src_ds.project_id,
                            dataset_id=src_ds.dataset_id,
                            table_name=raw_tbl,
                            is_external_to_dag=True,
                        )
                    )
                    return f'${{ref("{src_ds.project_id}", "{src_ds.dataset_id}", "{raw_tbl}")}}'

                if f_node.target_dataset is None:
                    raise CortexConfigError(
                        f"Foundation module '{bound_id}' bound via '{key}' has no dataTargetId."
                    )
                tgt_ds = f_node.target_dataset
                enabled_targets = f_node.get_enabled_tables(
                    lowercase=True,
                    include_source_aliases=False,
                )
                if enabled_targets and lookup_lower not in enabled_targets:
                    raise CortexConfigError(
                        f'Table \'{raw_tbl}\' referenced via ${{ref("{key}", "{raw_tbl}")}} in '
                        f"Row Access Policy '{policy_name}' on table '{table_name}' (module "
                        f"'{module_id}') is not an enabled target table in foundation '{bound_id}'."
                    )
                if not _is_foundation_table_retained(f_node, lookup_lower):
                    raise CortexConfigError(
                        f'Table \'{raw_tbl}\' referenced via ${{ref("{key}", "{raw_tbl}")}} in '
                        f"Row Access Policy '{policy_name}' on table '{table_name}' (module "
                        f"'{module_id}') is pruned from 'required_tables' in foundation "
                        f"'{bound_id}'."
                    )
                canon_tbl = lookup_lower
                resolved_targets.append(
                    ResolvedRefTarget(
                        project_id=tgt_ds.project_id,
                        dataset_id=tgt_ds.dataset_id,
                        table_name=canon_tbl,
                        is_external_to_dag=False,
                    )
                )
                return f'${{ref("{tgt_ds.project_id}", "{tgt_ds.dataset_id}", "{canon_tbl}")}}'

            if bound_id in resolved_products:
                p_node = resolved_products[bound_id]
                tgt_ds = p_node.target_dataset
                matched, matched_pub, _item, is_view, has_known = _match_product_table(
                    p_node, lookup_lower
                )
                if matched and matched_pub is not None:
                    if is_view:
                        raise CortexConfigError(
                            f"Row Access Policy '{policy_name}' on table '{table_name}' "
                            f"(module '{module_id}') references view '{matched_pub}' in product "
                            f"module '{bound_id}' via ${{ref(...)}}. BigQuery Row Access Policy "
                            "subqueries only support materialized tables.",
                            hint=(
                                f"Change '{matched_pub}' to materializationType 'table' or "
                                "'incremental', or reference a materialized entitlements table."
                            ),
                        )
                    canon_tbl = matched_pub
                elif has_known:
                    raise CortexConfigError(
                        f'Table \'{raw_tbl}\' referenced via ${{ref("{key}", "{raw_tbl}")}} '
                        f"in Row Access Policy '{policy_name}' on table '{table_name}' "
                        f"(module '{module_id}') is not an enabled table in product "
                        f"'{bound_id}'."
                    )
                else:
                    canon_tbl = raw_tbl

                resolved_targets.append(
                    ResolvedRefTarget(
                        project_id=tgt_ds.project_id,
                        dataset_id=tgt_ds.dataset_id,
                        table_name=canon_tbl,
                        is_external_to_dag=False,
                    )
                )
                return f'${{ref("{tgt_ds.project_id}", "{tgt_ds.dataset_id}", "{canon_tbl}")}}'

            cat_id = bound_id.split(".", 1)[0]
            if cat_id in enabled_catalogs:
                if catalog_service is None:
                    raise CortexConfigError(
                        f"Cannot resolve catalog binding '{bound_id}' referenced via "
                        f'${{ref("{key}", "{raw_tbl}")}} in Row Access Policy '
                        f"'{policy_name}' on table '{table_name}' (module '{module_id}') "
                        "without CatalogService."
                    )
                resolved_cat = catalog_service.resolve_catalog_schema(bound_id)
                if resolved_cat is None:
                    raise CortexConfigError(
                        f"Catalog binding '{bound_id}' referenced via "
                        f'${{ref("{key}", "{raw_tbl}")}} in Row Access Policy '
                        f"'{policy_name}' on table '{table_name}' (module '{module_id}') "
                        "was not found in CatalogService.",
                    )
                proj = resolved_cat.project_id
                ds = resolved_cat.physical_dataset_id
                sanitized_tbl = sanitize_bq_identifier(raw_tbl.lower())
                known_cat_tables = {
                    str(t).lower() for t in catalog_service.get_tables_for_module(bound_id)
                }
                if lookup_lower not in known_cat_tables and sanitized_tbl not in known_cat_tables:
                    raise CortexConfigError(
                        f'Table \'{raw_tbl}\' referenced via ${{ref("{key}", "{raw_tbl}")}} in '
                        f"Row Access Policy '{policy_name}' on table '{table_name}' (module "
                        f"'{module_id}') is not an enabled table in catalog binding '{bound_id}'."
                    )
                canon_tbl = sanitized_tbl if sanitized_tbl in known_cat_tables else lookup_lower
                resolved_targets.append(
                    ResolvedRefTarget(
                        project_id=proj,
                        dataset_id=ds,
                        table_name=canon_tbl,
                        is_external_to_dag=True,
                    )
                )
                return f'${{ref("{proj}", "{ds}", "{canon_tbl}")}}'

            raise CortexConfigError(
                f"Dependency binding '{key}' -> '{bound_id}' referenced in "
                f'${{ref("{key}", "{raw_tbl}")}} for Row Access Policy \'{policy_name}\' on '
                f"table '{table_name}' (module '{module_id}') does not point to an enabled module."
            )

        # Priority 2: Global data.datasets ID
        if key in datasets_by_id:
            ds_cfg = datasets_by_id[key]
            in_dag, canon_tbl = _inspect_dag_target(
                ds_cfg.project_id,
                ds_cfg.dataset_id,
                raw_tbl,
                global_config,
                policy_name=policy_name,
                table_name=table_name,
                module_id=module_id,
                workspace=workspace,
            )
            resolved_targets.append(
                ResolvedRefTarget(
                    project_id=ds_cfg.project_id,
                    dataset_id=ds_cfg.dataset_id,
                    table_name=canon_tbl,
                    is_external_to_dag=not in_dag,
                )
            )
            return f'${{ref("{ds_cfg.project_id}", "{ds_cfg.dataset_id}", "{canon_tbl}")}}'

        raise CortexConfigError(
            f'Unknown reference key \'{key}\' in ${{ref("{key}", "{raw_tbl}")}} for Row Access '
            f"Policy '{policy_name}' on table '{table_name}' (module '{module_id}').",
            hint=(
                f"'{key}' must match either a key in module '{module_id}' dependencyBindings "
                "or a dataset 'id' under 'data.datasets' in config.yaml."
            ),
        )

    rendered = _REF_PLACEHOLDER_RE.sub(_replace_ref, predicate)

    target_ds = None
    if module_id in resolved_foundations:
        f_self = resolved_foundations[module_id]
        target_ds = f_self.source_dataset if f_self.external else f_self.target_dataset
    elif module_id in resolved_products:
        target_ds = resolved_products[module_id].target_dataset
    else:
        raw_target_id = getattr(module_config, "data_target_id", None)
        if isinstance(raw_target_id, str) and raw_target_id in datasets_by_id:
            target_ds = datasets_by_id[raw_target_id]

    if target_ds is not None:
        for ref_target in resolved_targets:
            if (
                ref_target.project_id.lower() == target_ds.project_id.lower()
                and ref_target.dataset_id == target_ds.dataset_id
                and ref_target.table_name.lower() == table_name.lower()
            ):
                raise CortexConfigError(
                    f"Row Access Policy '{policy_name}' on table '{table_name}' (module "
                    f"'{module_id}') references the protected target table itself "
                    f"('{ref_target.project_id}.{ref_target.dataset_id}.{ref_target.table_name}') "
                    "via ${ref(...)}. BigQuery forbids Row Access Policy subqueries that "
                    "reference the protected table, and Dataform rejects self-referential "
                    "action dependencies.",
                    hint=(
                        f"Exclude entitlement table '{table_name}' by narrowing Tier 2 "
                        "'modulePaths'/'moduleIds' or 'applyIfColumnsExist', moving the "
                        "entitlement lookup table to a separate dataset/module, or opting out "
                        "the entitlement table via 'security: {enabled: false}' (when "
                        "'allowTableOverride: true')."
                    ),
                )

    return rendered, resolved_targets


def extract_raw_security_refs(sql_predicate: str | None) -> list[tuple[str, ...]]:
    """Extracts 2- or 3-arg string tuples from ``${ref(...)}`` placeholders without raising."""
    if not sql_predicate:
        return []
    refs: list[tuple[str, ...]] = []
    for match in _REF_PLACEHOLDER_RE.finditer(sql_predicate):
        parsed, err = _try_parse_ref_args(match.group(1))
        if err is None and parsed is not None:
            refs.append(parsed)
    return refs


def extract_raw_security_ref_pairs(sql_predicate: str | None) -> list[tuple[str, str]]:
    """Extracts ``(key, table)`` pairs from 2-arg ``${ref("key", "table")}`` without raising."""
    return [(r[0], r[1]) for r in extract_raw_security_refs(sql_predicate) if len(r) == 2]


def _resolve_table_cls(
    *,
    module_id: str,
    table_name: str,
    global_security: GlobalSecurityConfig,
    matching_domain_rules: Sequence[DomainSecurityRule],
    all_matching_domain_rules: Sequence[DomainSecurityRule] = (),
    resolved_columns: Sequence[str] | None,
    col_lookup: Mapping[str, str] | None,
    table_security: TableSecurityConfig | None,
    tracker: SecurityResolutionTracker | None,
) -> tuple[dict[str, str], tuple[str, ...]]:
    """Resolves 3-tier Column-Level Security policy tags enforcing ``allowTableOverride``."""
    # canon_col -> list[(rule_name, tag_idx, tag_uri, allow_table_override)]
    active_t2_cls: dict[str, list[tuple[str, int, str, bool]]] = {}
    disabled_t2_cols: list[str] = []

    candidate_cols: Sequence[str] = (
        resolved_columns
        if resolved_columns
        else (list(table_security.column_tags.keys()) if table_security is not None else ())
    )
    if candidate_cols:
        for d_rule in matching_domain_rules:
            if not d_rule.enabled:
                continue
            for tag_idx, tag_rule in enumerate(d_rule.column_tags):
                if not tag_rule.enabled:
                    continue
                tag_uri = resolve_policy_tag_uri(
                    tag_rule.policy_tag,
                    global_security,
                    context=(
                        f"domainRules['{d_rule.name}'].columnTags[{tag_idx}] "
                        f"(table '{table_name}', module '{module_id}')"
                    ),
                )
                matched_cols = [c for c in candidate_cols if column_matches_tag_rule(c, tag_rule)]
                for canon_col in matched_cols:
                    active_t2_cls.setdefault(canon_col, []).append(
                        (d_rule.name, tag_idx, tag_uri, tag_rule.allow_table_override)
                    )
                    if tracker is not None:
                        tracker.record_column_tag_match(d_rule.name, tag_idx)

        for d_rule in all_matching_domain_rules or matching_domain_rules:
            for tag_rule in d_rule.column_tags:
                if d_rule.enabled and tag_rule.enabled:
                    continue
                for canon_col in candidate_cols:
                    if column_matches_tag_rule(canon_col, tag_rule):
                        disabled_t2_cols.append(canon_col)

    t3_overrides: dict[str, str | None] = {}
    if table_security is not None:
        for raw_col, override in table_security.column_tags.items():
            if col_lookup is not None:
                if raw_col.lower() not in col_lookup:
                    available = sorted(resolved_columns or [])
                    raise CortexConfigError(
                        f"Column '{raw_col}' in security.columnTags does not exist on table "
                        f"'{table_name}' (module '{module_id}').",
                        hint=f"Available columns on '{table_name}': {available}.",
                    )
                canon_col = col_lookup[raw_col.lower()]
            else:
                canon_col = raw_col

            resolved_uri = (
                resolve_policy_tag_uri(
                    override.policy_tag,
                    global_security,
                    context=(
                        f"security.columnTags['{raw_col}'] on table '{table_name}' "
                        f"(module '{module_id}')"
                    ),
                )
                if override.policy_tag is not None
                else None
            )
            t3_overrides[canon_col] = resolved_uri

    final_column_tags: dict[str, str] = {}
    for canon_col, candidates in active_t2_cls.items():
        if canon_col in t3_overrides:
            override_uri = t3_overrides[canon_col]
            if override_uri is None:
                blocked = sorted({r_name for r_name, _, _, allow_ov in candidates if not allow_ov})
                if blocked:
                    raise CortexConfigError(
                        f"Table '{table_name}' in module '{module_id}' cannot opt out column "
                        f"'{canon_col}' via 'policyTag: null' because Tier 2 domain rule(s) "
                        f"{blocked} declare 'allowTableOverride: false'.",
                        hint=(
                            "Remove the 'policyTag: null' override or set "
                            "'allowTableOverride: true' on the Tier 2 columnTags rule."
                        ),
                    )
                continue

            suppressed = sorted(
                {
                    r_name
                    for r_name, _, t2_uri, allow_ov in candidates
                    if not allow_ov and t2_uri != override_uri
                }
            )
            if suppressed:
                raise CortexConfigError(
                    f"Table '{table_name}' in module '{module_id}' cannot override column "
                    f"'{canon_col}' with policyTag '{override_uri}' because Tier 2 domain rule(s) "
                    f"{suppressed} declare 'allowTableOverride: false'.",
                    hint=(
                        "Remove the conflicting 'security.columnTags' override or set "
                        "'allowTableOverride: true' on the Tier 2 columnTags rule."
                    ),
                )
            final_column_tags[canon_col] = override_uri
            continue

        distinct_uris = {uri for _, _, uri, _ in candidates}
        if len(distinct_uris) > 1:
            conflict_desc = ", ".join(f"{r_name} -> '{uri}'" for r_name, _, uri, _ in candidates)
            raise CortexConfigError(
                f"Conflicting Tier 2 columnTags rules matched column '{canon_col}' on table "
                f"'{table_name}' (module '{module_id}'): {conflict_desc}.",
                hint=(
                    f"Add an explicit Tier 3 'security.columnTags.{canon_col}' override on "
                    f"table '{table_name}' to disambiguate (when conflicting Tier 2 rules allow "
                    "'allowTableOverride: true'), or narrow your Tier 2 domainRules selectors."
                ),
            )
        final_column_tags[canon_col] = candidates[0][2]

    for canon_col, uri_or_none in t3_overrides.items():
        if canon_col not in active_t2_cls and uri_or_none is not None:
            final_column_tags[canon_col] = uri_or_none

    raw_cleared = [
        *disabled_t2_cols,
        *(col for col, uri_or_none in t3_overrides.items() if uri_or_none is None),
    ]
    cleared_set = {col for col in raw_cleared if col not in final_column_tags}

    if resolved_columns is not None:
        ordered_tags = {c: final_column_tags[c] for c in resolved_columns if c in final_column_tags}
        ordered_cleared = tuple(
            dict.fromkeys(
                [
                    *(c for c in resolved_columns if c in cleared_set),
                    *(c for c in raw_cleared if c in cleared_set),
                ]
            )
        )
        return ordered_tags, ordered_cleared

    return final_column_tags, tuple(dict.fromkeys(c for c in raw_cleared if c in cleared_set))


def _format_combined_t2_policy_name_from_names(names: Sequence[str]) -> str:
    """Returns a deterministic BigQuery policy name when conjoining multiple Tier 2 filter names."""
    if len(names) == 1:
        return names[0]
    joined = "_and_".join(names)
    if len(joined) <= 200:
        return joined
    import hashlib

    digest = hashlib.sha256(joined.encode("utf-8")).hexdigest()[:8]
    return f"{joined[:190]}_{digest}"


def _format_combined_t2_policy_name(
    filters: Sequence[tuple[str, MandatoryRowFilter, str]],
) -> str:
    """Returns a deterministic BigQuery policy name when conjoining multiple Tier 2 filters."""
    return _format_combined_t2_policy_name_from_names([rf.name for _, rf, _ in filters])


def _resolve_table_rls(
    *,
    module_id: str,
    module_config: BaseModuleConfig,
    global_config: GlobalConfig,
    workspace: ResolvedWorkspace | None = None,
    catalog_service: Any = None,
    global_security: GlobalSecurityConfig,
    table_name: str,
    matching_domain_rules: Sequence[DomainSecurityRule],
    all_matching_domain_rules: Sequence[DomainSecurityRule] = (),
    col_lookup: Mapping[str, str] | None,
    table_security: TableSecurityConfig | None,
    tracker: SecurityResolutionTracker | None,
    has_active_cls: bool = False,
) -> tuple[list[ResolvedRowAccessPolicy], list[ResolvedRefTarget], tuple[str, ...]]:
    """Resolves 3-tier Row-Level Security policies enforcing ``allowTableOverride``."""
    matched_t2_filters: list[tuple[str, MandatoryRowFilter]] = []
    disabled_t2_filter_names: list[str] = []
    all_applicable_t2_filters: list[MandatoryRowFilter] = []
    if col_lookup is not None:
        for d_rule in matching_domain_rules:
            if not d_rule.enabled:
                continue
            for rf in d_rule.mandatory_row_filters:
                if not rf.enabled or not rf.filter_predicate:
                    continue
                if not all(req_col.lower() in col_lookup for req_col in rf.apply_if_columns_exist):
                    continue
                matched_t2_filters.append((d_rule.name, rf))
                if tracker is not None:
                    tracker.record_row_filter_match(d_rule.name, rf.name)

    for d_rule in all_matching_domain_rules or matching_domain_rules:
        for rf in d_rule.mandatory_row_filters:
            cols_match = col_lookup is not None and all(
                req_col.lower() in col_lookup for req_col in rf.apply_if_columns_exist
            )
            if cols_match:
                all_applicable_t2_filters.append(rf)
            if d_rule.enabled and rf.enabled:
                continue
            if cols_match:
                disabled_t2_filter_names.append(rf.name)

    non_overridable_t2 = [(r, rf) for r, rf in matched_t2_filters if not rf.allow_table_override]
    overridable_t2 = [(r, rf) for r, rf in matched_t2_filters if rf.allow_table_override]

    active_t3_rls = (
        [p for p in table_security.row_access_policies if p.enabled]
        if table_security is not None
        else []
    )

    if col_lookup is None and active_t3_rls:
        inherited_t2_names = [
            f"{d_rule.name}.{rf.name}"
            for d_rule in matching_domain_rules
            if d_rule.enabled
            for rf in d_rule.mandatory_row_filters
            if rf.enabled and rf.filter_predicate
        ]
        if inherited_t2_names and any(p.inherit_domain_filter for p in active_t3_rls):
            raise CortexConfigError(
                f"Table '{table_name}' in module '{module_id}' has no column metadata, "
                f"so Tier 2 mandatoryRowFilters {inherited_t2_names} cannot be evaluated "
                "for 'inheritDomainFilter: true'.",
                hint=(
                    f"Add column metadata for table '{table_name}' or set "
                    "'inheritDomainFilter: false' (when 'allowTableOverride: true' is set)."
                ),
            )
        if any(not p.inherit_domain_filter for p in active_t3_rls):
            for d_rule in matching_domain_rules:
                if not d_rule.enabled:
                    continue
                for rf in d_rule.mandatory_row_filters:
                    if rf.enabled and rf.filter_predicate and rf.allow_table_override:
                        if tracker is not None:
                            tracker.record_row_filter_match(d_rule.name, rf.name)
                        if rf not in all_applicable_t2_filters:
                            all_applicable_t2_filters.append(rf)
                        if rf.name not in disabled_t2_filter_names:
                            disabled_t2_filter_names.append(rf.name)

    has_overridable_t2 = bool(overridable_t2) or (
        col_lookup is None
        and any(
            rf.enabled and rf.filter_predicate and rf.allow_table_override
            for d_rule in matching_domain_rules
            if d_rule.enabled
            for rf in d_rule.mandatory_row_filters
        )
    )
    if any(not p.inherit_domain_filter for p in active_t3_rls) and not has_overridable_t2:
        non_ov_names = [rf.name for _, rf in non_overridable_t2]
        detail = (
            f" only non-overridable Tier 2 filter(s) {non_ov_names} are in scope"
            if non_ov_names
            else " zero overridable Tier 2 mandatoryRowFilters matched this table"
        )
        raise CortexConfigError(
            f"Table '{table_name}' in module '{module_id}' sets 'inheritDomainFilter: false', "
            f"but{detail}.",
            hint=(
                "Remove 'inheritDomainFilter: false' or mark the targeted Tier 2 "
                "mandatoryRowFilter with 'allowTableOverride: true'."
            ),
        )

    need_overridable_t2 = (not active_t3_rls) or any(p.inherit_domain_filter for p in active_t3_rls)

    resolved_non_overridable: list[tuple[str, MandatoryRowFilter, str]] = []
    non_overridable_refs: list[ResolvedRefTarget] = []
    for r_name, rf in non_overridable_t2:
        assert rf.filter_predicate is not None
        pred_resolved, ref_targets = resolve_predicate_refs(
            rf.filter_predicate,
            module_config=module_config,
            global_config=global_config,
            workspace=workspace,
            catalog_service=catalog_service,
            policy_name=f"{r_name}.{rf.name}",
            table_name=table_name,
        )
        resolved_non_overridable.append((r_name, rf, pred_resolved))
        non_overridable_refs.extend(ref_targets)

    resolved_overridable: list[tuple[str, MandatoryRowFilter, str]] = []
    overridable_refs: list[ResolvedRefTarget] = []
    if need_overridable_t2:
        for r_name, rf in overridable_t2:
            assert rf.filter_predicate is not None
            pred_resolved, ref_targets = resolve_predicate_refs(
                rf.filter_predicate,
                module_config=module_config,
                global_config=global_config,
                workspace=workspace,
                catalog_service=catalog_service,
                policy_name=f"{r_name}.{rf.name}",
                table_name=table_name,
            )
            resolved_overridable.append((r_name, rf, pred_resolved))
            overridable_refs.extend(ref_targets)

    active_policies: list[ResolvedRowAccessPolicy] = []
    active_ref_targets: list[ResolvedRefTarget] = []

    if active_t3_rls:
        active_ref_targets.extend(non_overridable_refs)
        if any(p.inherit_domain_filter for p in active_t3_rls):
            active_ref_targets.extend(overridable_refs)
        for p in active_t3_rls:
            assert p.filter_predicate is not None
            pred_resolved, ref_targets = resolve_predicate_refs(
                p.filter_predicate,
                module_config=module_config,
                global_config=global_config,
                workspace=workspace,
                catalog_service=catalog_service,
                policy_name=p.name,
                table_name=table_name,
            )
            active_ref_targets.extend(ref_targets)

            clauses = [pred for _, _, pred in resolved_non_overridable]
            if p.inherit_domain_filter:
                clauses.extend(pred for _, _, pred in resolved_overridable)

            if clauses:
                composed = " AND ".join([*(f"({c})" for c in clauses), f"({pred_resolved})"])
            else:
                composed = pred_resolved

            active_policies.append(
                ResolvedRowAccessPolicy(
                    name=p.name,
                    grantees=tuple(p.grantees),
                    filter_predicate=composed,
                )
            )
    elif resolved_non_overridable or resolved_overridable:
        resolved_by_key: dict[tuple[str, int], tuple[str, MandatoryRowFilter, str]] = {
            (r_n, id(rf)): (r_n, rf, pred)
            for r_n, rf, pred in [*resolved_non_overridable, *resolved_overridable]
        }
        all_t2 = [
            resolved_by_key[(r_n, id(rf))]
            for r_n, rf in matched_t2_filters
            if (r_n, id(rf)) in resolved_by_key
        ]
        active_ref_targets.extend(non_overridable_refs)
        active_ref_targets.extend(overridable_refs)
        if len(all_t2) == 1:
            _, rf, t2_pred = all_t2[0]
            active_policies.append(
                ResolvedRowAccessPolicy(
                    name=rf.name,
                    grantees=tuple(rf.default_grantees),
                    filter_predicate=t2_pred,
                )
            )
        else:
            combined_pred = " AND ".join(f"({t2_pred})" for _, _, t2_pred in all_t2)
            first_grantees = all_t2[0][1].default_grantees
            other_grantee_keys = [
                {normalize_iam_grantee_key(g) for g in rf.default_grantees}
                for _, rf, _ in all_t2[1:]
            ]
            combined_grantees = tuple(
                dict.fromkeys(
                    g
                    for g in first_grantees
                    if all(normalize_iam_grantee_key(g) in gk for gk in other_grantee_keys)
                )
            )
            if not combined_grantees:
                filter_grantees_desc = ", ".join(
                    f"{r_n}.{rf.name}={list(rf.default_grantees)}" for r_n, rf, _ in all_t2
                )
                raise CortexConfigError(
                    f"Multiple Tier 2 mandatoryRowFilters matched table '{table_name}' "
                    f"(module '{module_id}') with disjoint 'defaultGrantees' "
                    f"({filter_grantees_desc}). Conjoining Tier 2 filters intersects "
                    "'defaultGrantees' to enforce least-privilege access and cannot emit a "
                    "Row Access Policy with zero grantees.",
                    hint=(
                        "Share at least one common IAM principal across matching Tier 2 "
                        "'defaultGrantees', or declare explicit per-persona Tier 3 "
                        f"'security.rowAccessPolicies' on table '{table_name}' (with "
                        "'inheritDomainFilter: true')."
                    ),
                )
            active_policies.append(
                ResolvedRowAccessPolicy(
                    name=_format_combined_t2_policy_name(all_t2),
                    grantees=combined_grantees,
                    filter_predicate=combined_pred,
                )
            )

    if active_policies and global_security.auto_grant_dataform_service_account:
        pipeline_sas = resolve_pipeline_service_accounts(global_config)
        if not pipeline_sas:
            raise CortexConfigError(
                f"Cannot resolve Dataform execution service account for "
                f"'cortex_pipeline_sa_bypass' on table '{table_name}' (module '{module_id}') "
                "while 'data.security.autoGrantDataformServiceAccount' is enabled.",
                hint=(
                    "Set 'data.security.pipelineServiceAccount' in config.yaml, configure "
                    "'targetSettings.serviceAccount' on an enabled Dataform deployment target, "
                    "or set 'data.security.autoGrantDataformServiceAccount: false'."
                ),
            )
        active_policies.append(
            ResolvedRowAccessPolicy(
                name="cortex_pipeline_sa_bypass",
                grantees=tuple(f"serviceAccount:{sa}" for sa in pipeline_sas),
                filter_predicate="TRUE",
            )
        )

    disabled_t3_policy_names = (
        [p.name for p in table_security.row_access_policies if not p.enabled]
        if table_security is not None
        else []
    )
    all_module_t2_names = list(
        dict.fromkeys(
            rf.name
            for d_rule in (all_matching_domain_rules or matching_domain_rules)
            for rf in d_rule.mandatory_row_filters
        )
    )
    missing_col_t2_names = (
        [
            rf.name
            for d_rule in (all_matching_domain_rules or matching_domain_rules)
            for rf in d_rule.mandatory_row_filters
            if col_lookup is not None
            and rf.apply_if_columns_exist
            and not all(req_col.lower() in col_lookup for req_col in rf.apply_if_columns_exist)
        ]
        if (active_policies or has_active_cls)
        else []
    )
    decl_matched_t2_names = [rf.name for _, rf in matched_t2_filters]
    ordered_matched_t2_names = [rf.name for _, rf in non_overridable_t2] + [
        rf.name for _, rf in overridable_t2
    ]
    decl_all_t2_names = [rf.name for rf in all_applicable_t2_filters]
    ordered_all_t2_names = [
        rf.name for rf in all_applicable_t2_filters if not rf.allow_table_override
    ] + [rf.name for rf in all_applicable_t2_filters if rf.allow_table_override]
    candidate_sequences: list[list[str]] = [decl_all_t2_names]
    if ordered_all_t2_names != decl_all_t2_names:
        candidate_sequences.append(ordered_all_t2_names)
    if (active_policies or has_active_cls) and all_module_t2_names not in candidate_sequences:
        candidate_sequences.append(all_module_t2_names)

    candidate_combined_t2_names: list[str] = []
    for seq in candidate_sequences:
        dedup_seq = list(dict.fromkeys(seq))
        if 2 <= len(dedup_seq) <= 8:
            for subset_size in range(2, len(dedup_seq) + 1):
                for subset in itertools.combinations(dedup_seq, subset_size):
                    candidate_combined_t2_names.append(
                        _format_combined_t2_policy_name_from_names(subset)
                    )
        elif len(dedup_seq) > 8:
            candidate_combined_t2_names.append(
                _format_combined_t2_policy_name_from_names(dedup_seq)
            )
    for fallback_seq in (decl_matched_t2_names, ordered_matched_t2_names):
        if len(fallback_seq) > 1:
            candidate_combined_t2_names.append(
                _format_combined_t2_policy_name_from_names(fallback_seq)
            )
    active_policy_names = {pol.name for pol in active_policies}
    dropped_policies = tuple(
        dict.fromkeys(
            name
            for name in [
                *decl_matched_t2_names,
                *disabled_t2_filter_names,
                *missing_col_t2_names,
                *candidate_combined_t2_names,
                *disabled_t3_policy_names,
            ]
            if name not in active_policy_names
        )
    )

    return active_policies, active_ref_targets, dropped_policies


def _find_non_overridable_opt_out_rules(
    *,
    matching_domain_rules: Sequence[DomainSecurityRule],
    col_lookup: Mapping[str, str] | None,
) -> list[str]:
    """Returns Tier 2 rule names that forbid table-level ``security.enabled: false``."""
    blocked_rules: list[str] = []
    for d_rule in matching_domain_rules:
        if not d_rule.enabled:
            continue
        blocks = False
        for tag_rule in d_rule.column_tags:
            if not tag_rule.enabled or tag_rule.allow_table_override:
                continue
            if col_lookup is None or any(
                column_matches_tag_rule(canon_col, tag_rule) for canon_col in col_lookup.values()
            ):
                blocks = True
                break
        if not blocks:
            for rf in d_rule.mandatory_row_filters:
                if not rf.enabled or not rf.filter_predicate or rf.allow_table_override:
                    continue
                if col_lookup is None or all(
                    req_col.lower() in col_lookup for req_col in rf.apply_if_columns_exist
                ):
                    blocks = True
                    break
        if blocks:
            blocked_rules.append(d_rule.name)
    return blocked_rules


def _record_tier2_selector_matches(
    *,
    matching_domain_rules: Sequence[DomainSecurityRule],
    resolved_columns: Sequence[str] | None,
    col_lookup: Mapping[str, str] | None,
    tracker: SecurityResolutionTracker,
) -> None:
    """Records Tier 2 selector matches on ``tracker`` for opt-out or unannotated tables."""
    for d_rule in matching_domain_rules:
        if not d_rule.enabled:
            continue
        for tag_idx, tag_rule in enumerate(d_rule.column_tags):
            if not tag_rule.enabled:
                continue
            if resolved_columns:
                for c in resolved_columns:
                    if column_matches_tag_rule(c, tag_rule):
                        tracker.record_column_tag_match(d_rule.name, tag_idx)
            else:
                tracker.record_column_tag_match(d_rule.name, tag_idx)
        for rf in d_rule.mandatory_row_filters:
            if not rf.enabled or not rf.filter_predicate:
                continue
            if col_lookup is None or all(
                req_col.lower() in col_lookup for req_col in rf.apply_if_columns_exist
            ):
                tracker.record_row_filter_match(d_rule.name, rf.name)


_JS_TARGET_DS_ALIAS_RE: Final[re.Pattern[str]] = re.compile(
    r"\b(?:const|let|var)\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*=\s*moduleConfig\.targetDatasetId\b"
)
_JS_SOURCES_ROOT_ALIAS_RE: Final[re.Pattern[str]] = re.compile(
    r"\b(?:const|let|var)\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*=\s*moduleConfig\.sources\s*(?:;|$|\n)"
)
_JS_VAR_ASSIGN_RE: Final[re.Pattern[str]] = re.compile(
    r"\b(?:const|let|var)\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*=\s*([^;\r\n]+)"
)
_JS_CTX_REF_CALL_RE: Final[re.Pattern[str]] = re.compile(
    r"\b[A-Za-z_$][A-Za-z0-9_$]*\.ref\s*\(([^)]+)\)"
)
_SQLX_REF_CALL_RE: Final[re.Pattern[str]] = re.compile(r"\$\{\s*ref\s*\(([^)]+)\)\s*\}")
_MEMBER_DEP_DS_RE: Final[re.Pattern[str]] = re.compile(
    r"^([A-Za-z_$][A-Za-z0-9_$.]*?)"
    r"(?:\.([A-Za-z_$][A-Za-z0-9_$]*)|\[\s*['\"]([^'\"]+)['\"]\s*\])\.datasetId$"
)
_MEMBER_DEP_OBJ_RE: Final[re.Pattern[str]] = re.compile(
    r"^([A-Za-z_$][A-Za-z0-9_$.]*?)"
    r"(?:\.([A-Za-z_$][A-Za-z0-9_$]*)|\[\s*['\"]([^'\"]+)['\"]\s*\])$"
)
_OBJ_DS_RE: Final[re.Pattern[str]] = re.compile(r"^([A-Za-z_$][A-Za-z0-9_$]*)\.datasetId$")
_QUOTED_STR_ARG_RE: Final[re.Pattern[str]] = re.compile(r"^(['\"])([^'\"]+)\1$")


def _strip_js_and_sql_comments(text: str) -> str:
    """Strips block, SQL line, and standalone JS line comments for ref scanning."""
    no_block = re.sub(r"/\*.*?\*/", " ", text, flags=re.DOTALL)
    no_js_line = re.sub(r"(?<!:)//[^\r\n]*", " ", no_block)
    return re.sub(r"--[^\r\n]*", " ", no_js_line)


def extract_definition_table_refs(
    source_text: str,
    *,
    target_dataset_id: str | None = None,
) -> tuple[tuple[str, str], ...]:
    """Extracts ``(scope, table_name)`` Dataform ``ref(...)`` edges from a JS/SQLX definition.

    Returned ``scope`` markers:
      - ``"self"``: same-module reference via ``moduleConfig.targetDatasetId``
      - ``"source:<dep_key>"``: literal cross-module ``sources.<dep_key>.datasetId`` reference
      - ``"source_dynamic:<dep_key>"``: dynamic table name on ``sources.<dep_key>.datasetId``
      - ``"dataset:<dataset_id>"``: literal dataset-qualified reference
      - ``"unqualified"``: single-argument ``ref("table")``
    """
    if not source_text:
        return ()
    cleaned = _strip_js_and_sql_comments(source_text)

    target_ds_vars: set[str] = {"moduleConfig.targetDatasetId"}
    for m_tgt in _JS_TARGET_DS_ALIAS_RE.finditer(cleaned):
        target_ds_vars.add(m_tgt.group(1))

    sources_roots: set[str] = {"moduleConfig.sources"}
    for m_root in _JS_SOURCES_ROOT_ALIAS_RE.finditer(cleaned):
        sources_roots.add(m_root.group(1))

    source_obj_vars: dict[str, str] = {}
    source_ds_vars: dict[str, str] = {}

    def _resolve_ds_expr_to_dep(expr: str) -> str | None:
        norm = " ".join(expr.split()).replace("?.", ".")
        if norm in source_ds_vars:
            return source_ds_vars[norm]
        m_dep_ds = _MEMBER_DEP_DS_RE.match(norm)
        if m_dep_ds and m_dep_ds.group(1) in sources_roots:
            return m_dep_ds.group(2) or m_dep_ds.group(3)
        m_obj_ds = _OBJ_DS_RE.match(norm)
        if m_obj_ds and m_obj_ds.group(1) in source_obj_vars:
            return source_obj_vars[m_obj_ds.group(1)]
        return None

    for m_assign in _JS_VAR_ASSIGN_RE.finditer(cleaned):
        var_name = m_assign.group(1)
        rhs = " ".join(m_assign.group(2).strip().split()).replace("?.", ".")
        if rhs in sources_roots:
            sources_roots.add(var_name)
            continue
        if rhs in target_ds_vars:
            target_ds_vars.add(var_name)
            continue
        if rhs in source_obj_vars:
            source_obj_vars[var_name] = source_obj_vars[rhs]
            continue
        dep_from_ds = _resolve_ds_expr_to_dep(rhs)
        if dep_from_ds:
            source_ds_vars[var_name] = dep_from_ds
            continue
        m_obj = _MEMBER_DEP_OBJ_RE.match(rhs)
        if m_obj and m_obj.group(1) in sources_roots:
            dk_obj = m_obj.group(2) or m_obj.group(3)
            if dk_obj and dk_obj != "datasetId":
                source_obj_vars[var_name] = dk_obj

    target_ds_lower = target_dataset_id.lower() if target_dataset_id else None
    results: list[tuple[str, str]] = []

    def _parse_call_args(raw_args: str) -> None:
        parts = [p.strip() for p in raw_args.split(",") if p.strip()]
        if not parts or len(parts) > 3:
            return
        tbl_m = _QUOTED_STR_ARG_RE.match(parts[-1])
        if not tbl_m:
            if len(parts) >= 2:
                dyn_dep = _resolve_ds_expr_to_dep(parts[-2])
                if dyn_dep:
                    results.append((f"source_dynamic:{dyn_dep}", "*"))
            return
        tbl_name = tbl_m.group(2).strip()
        if not tbl_name:
            return
        if len(parts) == 1:
            results.append(("unqualified", tbl_name))
            return
        ds_expr = " ".join(parts[-2].split()).replace("?.", ".")
        if ds_expr in target_ds_vars:
            results.append(("self", tbl_name))
            return
        resolved_dep = _resolve_ds_expr_to_dep(ds_expr)
        if resolved_dep:
            results.append((f"source:{resolved_dep}", tbl_name))
            return
        lit_ds_m = _QUOTED_STR_ARG_RE.match(ds_expr)
        if lit_ds_m:
            ds_lit = lit_ds_m.group(2).strip()
            if target_ds_lower and ds_lit.lower() == target_ds_lower:
                results.append(("self", tbl_name))
            elif ds_lit:
                results.append((f"dataset:{ds_lit}", tbl_name))

    for m_call in _JS_CTX_REF_CALL_RE.finditer(cleaned):
        _parse_call_args(m_call.group(1))
    for m_sqlx in _SQLX_REF_CALL_RE.finditer(cleaned):
        _parse_call_args(m_sqlx.group(1))

    return tuple(dict.fromkeys(results))


def resolve_table_security(
    *,
    module_id: str,
    module_config: BaseModuleConfig,
    global_config: GlobalConfig,
    workspace: ResolvedWorkspace | None = None,
    catalog_service: Any = None,
    table_name: str,
    definition_stem: str | None = None,
    columns: Sequence[str] | None = None,
    materialization_type: MaterializationType | str | None = MaterializationType.TABLE,
    table_security: TableSecurityConfig | None = None,
    sources_registry: set[Source] | None = None,
    tracker: SecurityResolutionTracker | None = None,
) -> SecurityResolutionResult | None:
    """Resolves 3-tier CLS & RLS rules for a single Foundation target or Product table.

    Offline Dataform SQL generation emits deterministic teardown DDL for tombstoned rules
    (``enabled: false`` and ``policyTag: null``), while ``SecuritySchemaReconciler`` additionally
    reconciles live BigQuery ``policyTags`` and ``rowAccessPolicies`` after Dataform execution when
    entries are removed/renamed or global ``data.security.enabled`` is set to ``false``.
    """
    if not isinstance(table_security, TableSecurityConfig):
        table_security = None

    if tracker is not None and definition_stem and definition_stem.lower() != table_name.lower():
        tracker.record_table_aliases(module_id, table_name, definition_stem)

    norm_mt = (
        materialization_type.value
        if isinstance(materialization_type, MaterializationType)
        else (str(materialization_type).lower() if materialization_type is not None else None)
    )
    if norm_mt == MaterializationType.VIEW.value:
        if table_security is not None and (
            not table_security.enabled
            or bool(table_security.column_tags)
            or bool(table_security.row_access_policies)
        ):
            raise CortexConfigError(
                f"Table '{table_name}' in module '{module_id}' has materializationType 'view' "
                "and cannot declare explicit Row- or Column-Level Security settings.",
                hint=(
                    "BigQuery views do not support direct Row Access Policies or column policy "
                    "tags. Apply security on the underlying materialized table(s) or change "
                    "'materializationType' to 'table' or 'incremental'."
                ),
            )
        if tracker is not None:
            view_names = (
                (table_name, definition_stem)
                if definition_stem and definition_stem.lower() != table_name.lower()
                else (table_name,)
            )
            tracker.record_view_table(module_id, *view_names)
        return None

    global_security = get_global_security(global_config)
    if global_security is None or not global_security.enabled:
        return None

    module_path = module_config.namespaced_type
    all_matching_domain_rules = [
        rule
        for rule in global_security.domain_rules
        if domain_rule_matches_module(rule, module_id=module_id, module_path=module_path)
    ]
    matching_domain_rules = [rule for rule in all_matching_domain_rules if rule.enabled]

    has_active_t2 = any(
        any(t.enabled for t in rule.column_tags)
        or any(rf.enabled and rf.filter_predicate for rf in rule.mandatory_row_filters)
        for rule in matching_domain_rules
    )
    has_active_t3 = table_security is not None and (
        not table_security.enabled
        or bool(table_security.column_tags)
        or any(p.enabled for p in table_security.row_access_policies)
    )
    if norm_mt is None and (has_active_t2 or has_active_t3):
        raise CortexConfigError(
            f"Materialization type for table '{table_name}' in module '{module_id}' is not "
            "declared in table settings while Row- or Column-Level Security is in scope.",
            hint=(
                f"Set 'materializationType' ('table', 'incremental', or 'view') for "
                f"'{table_name}' in 'table_settings.default.yaml' or 'inlineTableSettings'."
            ),
        )

    resolved_columns = list(columns) if columns else None
    col_lookup = {c.lower(): c for c in resolved_columns} if resolved_columns else None

    # Coarse table-level opt-out signals Wave 3 to drop/clear security on this table
    # when permitted by all active matching Tier 2 rules.
    if table_security is not None and not table_security.enabled:
        blocking_rules = _find_non_overridable_opt_out_rules(
            matching_domain_rules=matching_domain_rules,
            col_lookup=col_lookup,
        )
        if blocking_rules:
            raise CortexConfigError(
                f"Table '{table_name}' in module '{module_id}' cannot opt out via "
                f"'security.enabled: false' because active Tier 2 domain rule(s) "
                f"{blocking_rules} declare 'allowTableOverride: false'.",
                hint=(
                    "Remove 'security.enabled: false' from this table or set "
                    "'allowTableOverride: true' on the matching Tier 2 rule(s)."
                ),
            )
        if tracker is not None:
            if matching_domain_rules:
                _record_tier2_selector_matches(
                    matching_domain_rules=matching_domain_rules,
                    resolved_columns=resolved_columns,
                    col_lookup=col_lookup,
                    tracker=tracker,
                )
            if norm_mt in (
                MaterializationType.TABLE.value,
                MaterializationType.INCREMENTAL.value,
            ):
                tracker.record_ungoverned_materialized_table(module_id, table_name, norm_mt)
        explicit_tag_cols = (
            list(table_security.column_tags.keys()) if table_security.column_tags else []
        )
        seen_opt_out_cols: set[str] = set()
        merged_opt_out_cols: list[str] = []
        for raw_col in [*(resolved_columns or ()), *explicit_tag_cols]:
            if raw_col and raw_col.lower() not in seen_opt_out_cols:
                seen_opt_out_cols.add(raw_col.lower())
                merged_opt_out_cols.append(raw_col)
        return SecurityResolutionResult(
            enabled=False,
            cleared_column_tags=tuple(merged_opt_out_cols),
        )

    if col_lookup is None and matching_domain_rules:
        is_foundation = isinstance(module_config, DataFoundationModuleConfig)
        blocking_rules = (
            [
                rule.name
                for rule in matching_domain_rules
                if any(t.enabled for t in rule.column_tags)
                or any(rf.enabled and rf.filter_predicate for rf in rule.mandatory_row_filters)
            ]
            if is_foundation
            else _find_non_overridable_opt_out_rules(
                matching_domain_rules=matching_domain_rules,
                col_lookup=None,
            )
        )
        if blocking_rules:
            if is_foundation:
                raise CortexConfigError(
                    f"Table '{table_name}' in module '{module_id}' has no column metadata "
                    f"(columns={columns!r}), so active Tier 2 domain security rule(s) "
                    f"{blocking_rules} cannot be evaluated.",
                    hint=(
                        "Either override 'FoundationBuilder.get_table_columns(...)' "
                        f"(or supply a Mapping metadata provider for table '{table_name}') "
                        "or narrow the Tier 2 'modulePaths'/'moduleIds' selector."
                    ),
                )
            raise CortexConfigError(
                f"Table '{table_name}' in module '{module_id}' has no column metadata "
                f"(columns={columns!r}), so mandatory Tier 2 domain security rule(s) "
                f"{blocking_rules} ('allowTableOverride: false') cannot be evaluated.",
                hint=(
                    f"Either add column annotations for table '{table_name}' "
                    "(under 'annotations/'), narrow the Tier 2 'modulePaths'/'moduleIds' "
                    "selector, or set 'allowTableOverride: true' on the Tier 2 rule(s)."
                ),
            )
        active_rule_names = [
            rule.name
            for rule in matching_domain_rules
            if any(t.enabled for t in rule.column_tags)
            or any(rf.enabled and rf.filter_predicate for rf in rule.mandatory_row_filters)
        ]
        if active_rule_names:
            logger.warning(
                "Table '%s' in module '%s' has no column metadata (columns=%r); "
                "column-scoped Tier 2 domain security rules (%s) cannot match columns here.",
                table_name,
                module_id,
                columns,
                ", ".join(active_rule_names),
            )

    if not all_matching_domain_rules and table_security is None:
        if tracker is not None and norm_mt in (
            MaterializationType.TABLE.value,
            MaterializationType.INCREMENTAL.value,
        ):
            tracker.record_ungoverned_materialized_table(module_id, table_name, norm_mt)
        return None

    ordered_column_tags, cleared_column_tags = _resolve_table_cls(
        module_id=module_id,
        table_name=table_name,
        global_security=global_security,
        matching_domain_rules=matching_domain_rules,
        all_matching_domain_rules=all_matching_domain_rules,
        resolved_columns=resolved_columns,
        col_lookup=col_lookup,
        table_security=table_security,
        tracker=tracker,
    )

    active_policies, active_ref_targets, dropped_policies = _resolve_table_rls(
        module_id=module_id,
        module_config=module_config,
        global_config=global_config,
        workspace=workspace,
        catalog_service=catalog_service,
        global_security=global_security,
        table_name=table_name,
        matching_domain_rules=matching_domain_rules,
        all_matching_domain_rules=all_matching_domain_rules,
        col_lookup=col_lookup,
        table_security=table_security,
        tracker=tracker,
        has_active_cls=bool(ordered_column_tags),
    )

    if sources_registry is not None and active_ref_targets:
        for ref_t in active_ref_targets:
            if ref_t.is_external_to_dag:
                sources_registry.add(
                    Source(
                        project=ref_t.project_id,
                        dataset=ref_t.dataset_id,
                        table=ref_t.table_name,
                    )
                )

    if tracker is not None:
        has_cls = bool(ordered_column_tags)
        has_rls = bool(active_policies)
        is_mat = norm_mt in (
            MaterializationType.TABLE.value,
            MaterializationType.INCREMENTAL.value,
        )
        if has_cls or has_rls:
            gov_names = (
                (table_name, definition_stem)
                if definition_stem and definition_stem.lower() != table_name.lower()
                else (table_name,)
            )
            tracker.record_governed_table(
                module_id,
                *gov_names,
                has_cls=has_cls,
                has_rls=has_rls,
            )
            if not (has_cls and has_rls) and is_mat and norm_mt is not None:
                tracker.record_partial_materialized_table(
                    module_id,
                    table_name,
                    norm_mt,
                    has_cls=has_cls,
                    has_rls=has_rls,
                )
        elif is_mat and norm_mt is not None:
            tracker.record_ungoverned_materialized_table(module_id, table_name, norm_mt)

    if (
        not ordered_column_tags
        and not active_policies
        and not cleared_column_tags
        and not dropped_policies
    ):
        return None

    return SecurityResolutionResult(
        enabled=True,
        column_tags=ordered_column_tags,
        row_access_policies=tuple(active_policies),
        cleared_column_tags=cleared_column_tags,
        dropped_row_access_policies=dropped_policies,
    )


def _extend_refs_from_policies(
    refs: list[tuple[str, ...]],
    table_security: TableSecurityConfig | None,
) -> None:
    """Appends ``${ref(...)}`` tuples from enabled row access policies on ``table_security``."""
    if not table_security or not table_security.enabled:
        return
    for pol in table_security.row_access_policies:
        if pol.enabled and pol.filter_predicate:
            refs.extend(extract_raw_security_refs(pol.filter_predicate))


def collect_module_security_refs(
    global_config: GlobalConfig,
    *,
    module_id: str,
    module_path: str,
    table_settings: Any = None,
    effective_table_settings: Mapping[str, ProductTableItem] | None = None,
    active_variant: str | None = None,
    is_foundation: bool = False,
    retained_foundation_tables: Collection[str] | None = None,
) -> list[tuple[str, ...]]:
    """Extracts 2- or 3-arg ``${ref(...)}`` tuples from active Tier 2 & Tier 3 RLS policies."""
    sec = get_global_security(global_config)
    if sec is None or not sec.enabled:
        return []

    refs: list[tuple[str, ...]] = []
    for d_rule in sec.domain_rules:
        if not d_rule.enabled:
            continue
        if not domain_rule_matches_module(d_rule, module_id=module_id, module_path=module_path):
            continue
        for rf in d_rule.mandatory_row_filters:
            if rf.enabled and rf.filter_predicate:
                refs.extend(extract_raw_security_refs(rf.filter_predicate))

    if is_foundation:
        retained_lower = (
            {str(t).lower() for t in retained_foundation_tables}
            if retained_foundation_tables is not None
            else None
        )
        for f_item in extract_foundation_table_items(table_settings, version=active_variant):
            if getattr(f_item, "enabled", True) is False:
                continue
            if retained_lower is not None:
                match_names = getattr(f_item, "match_names", None)
                if match_names is not None:
                    if not ({str(n).lower() for n in match_names} & retained_lower):
                        continue
                else:
                    tgt_name = getattr(f_item, "resolved_target_table_name", None)
                    src_name = getattr(f_item, "resolved_source_table_name", None)
                    item_names = {
                        str(n).lower() for n in (tgt_name, src_name) if isinstance(n, str) and n
                    }
                    if not (item_names & retained_lower):
                        continue
            target = getattr(f_item, "target", None)
            t_sec = target.security if target is not None else None
            _extend_refs_from_policies(refs, t_sec)
    elif effective_table_settings is not None:
        for p_item in effective_table_settings.values():
            if p_item.enabled and p_item.materialization_type != MaterializationType.VIEW:
                _extend_refs_from_policies(refs, p_item.security)
    elif table_settings is not None:
        for _, p_item in iter_enabled_product_table_items(table_settings, version=active_variant):
            if p_item.materialization_type != MaterializationType.VIEW:
                _extend_refs_from_policies(refs, p_item.security)

    return refs


def match_security_refs_for_dataset(
    security_refs: Sequence[tuple[str, ...]],
    *,
    dep_key: str | None = None,
    target_dataset_id: str | None = None,
    target_project_id: str | None = None,
    target_physical_dataset_id: str | None = None,
) -> list[str]:
    """Filters ``security_refs`` to unique lowercase table names targeting a dependency dataset."""
    if not security_refs:
        return []

    matched: list[str] = []
    for ref in security_refs:
        if len(ref) == 2:
            key, tbl = ref
            if (dep_key and key == dep_key) or (target_dataset_id and key == target_dataset_id):
                matched.append(tbl.lower())
        elif len(ref) == 3 and target_project_id and target_physical_dataset_id:
            proj, ds, tbl = ref
            if proj == target_project_id and ds == target_physical_dataset_id:
                matched.append(tbl.lower())
    return list(dict.fromkeys(matched))

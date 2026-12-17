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

"""Reconciles BigQuery column policy tags and Row Access Policies via BigQuery APIs.

BigQuery SQL ``ALTER COLUMN ... SET OPTIONS`` does not accept Data Catalog ``policy_tags``,
Dataform skips ``setMetadata`` on ``operations`` actions, and Dataform ignores empty
``bigqueryPolicyTags: []`` arrays when clearing previously attached column policy tags.
This service patches ``TableFieldSchema.policyTags`` via ``client.update_table`` and cleans up
stale or disabled Cortex-managed Row Access Policies via ``rowAccessPolicies.list``.
"""

from __future__ import annotations

import dataclasses
import itertools
import logging
import pathlib
import re
import urllib.parse
from collections.abc import Collection, Mapping, Sequence
from typing import Any, Final, NoReturn

from google.api_core import exceptions as api_exceptions
from google.api_core import retry as api_retry
from google.auth import exceptions as auth_exceptions
from google.cloud import bigquery
from google.cloud.bigquery import retry as bq_retry
from requests import exceptions as requests_exceptions

from common.builders.foundation_table_filter import resolve_active_foundation_table_items
from common.builders.security_resolver import (
    column_matches_tag_rule,
    domain_rule_matches_module,
    get_global_security,
    resolve_table_security,
)
from common.clients.bq import bigquery as bq_client
from common.errors import CortexConfigError, CortexError, CortexGcpError
from common.schemas.config_schema import BaseModuleConfig, GlobalConfig
from common.schemas.enums import MaterializationType
from common.schemas.security_schema import (
    ColumnTagOverride,
    ColumnTagRule,
    DomainSecurityRule,
    GlobalSecurityConfig,
    TableSecurityConfig,
)
from common.schemas.table_settings_schema import iter_enabled_product_table_items
from common.schemas.workspace_schema import (
    ResolvedWorkspace,
    resolve_product_table_materialization,
)
from common.services.catalog_service import CatalogService

logger = logging.getLogger(__name__)


_SAFE_POLICY_ID_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_POLICY_TAG_RESOURCE_RE: Final[re.Pattern[str]] = re.compile(
    r"^projects/[^/]+/locations/[^/]+/taxonomies/[^/]+/policyTags/[^/]+$"
)
_PIPELINE_BYPASS_POLICY_ID: Final[str] = "cortex_pipeline_sa_bypass"
_ADC_REMEDIATION_HINT: Final[str] = (
    "Run 'gcloud auth application-default login' (or verify your service account credentials) "
    "and re-run 'cortex-apply-security'."
)
_AUTH_ERRORS: Final[tuple[type[Exception], ...]] = (
    auth_exceptions.GoogleAuthError,
    api_exceptions.Unauthorized,
)
_BQ_FALLBACK_ERRORS: Final[tuple[type[Exception], ...]] = (
    api_exceptions.GoogleAPIError,
    requests_exceptions.RequestException,
    TimeoutError,
)


@dataclasses.dataclass(frozen=True)
class _PolicyTagTableCandidate:
    """Target BigQuery table candidate for CLS ``policyTags`` and RLS reconciliation."""

    module_id: str
    module_config: BaseModuleConfig
    project_id: str
    dataset_id: str
    table_name: str
    materialization_type: str
    table_security: TableSecurityConfig | None
    matching_rules: tuple[DomainSecurityRule, ...] = ()
    is_foundation: bool = False
    has_active_cls_rules: bool = False
    has_active_rls_rules: bool = False
    reconcile_cls: bool = True
    reconcile_rls: bool = False


def has_workspace_security_candidates(workspace: ResolvedWorkspace) -> bool:
    """Returns ``True`` when the workspace has any table requiring security reconciliation."""
    return bool(_collect_policy_tag_candidates(workspace))


def _extract_override_policy_tag(val: Any) -> str | None:
    """Extracts the policyTag string (or None) from a ColumnTagOverride or raw string."""
    raw = val.policy_tag if isinstance(val, ColumnTagOverride) else val
    return str(raw).strip() if isinstance(raw, str) and raw.strip() else None


def _collect_managed_tag_uris(global_security: GlobalSecurityConfig) -> frozenset[str]:
    """Collects all Cortex-declared Data Catalog policy tag resource URIs from config."""
    uris: set[str] = {str(u) for u in global_security.policy_tags.values() if u}
    for rule in global_security.domain_rules:
        for tag_rule in rule.column_tags:
            raw = str(tag_rule.policy_tag or "").strip()
            if _POLICY_TAG_RESOURCE_RE.match(raw):
                uris.add(raw)
    return frozenset(uris)


def _collect_table_managed_tag_uris(
    base_uris: frozenset[str],
    table_security: TableSecurityConfig | None,
) -> frozenset[str]:
    """Extends global managed tag URIs with any raw tag URIs in table-level ``columnTags``."""
    if table_security is None or not table_security.column_tags:
        return base_uris
    extra = {
        raw_tag
        for val in table_security.column_tags.values()
        if (raw_tag := _extract_override_policy_tag(val)) is not None
        and _POLICY_TAG_RESOURCE_RE.match(raw_tag)
    }
    return base_uris | extra if extra else base_uris


def _collect_managed_rls_policy_names(
    cand: _PolicyTagTableCandidate,
    dropped_policy_names: Collection[str] = (),
) -> frozenset[str]:
    """Collects all known Cortex-managed Row Access Policy identifiers for a candidate table."""
    names: set[str] = {_PIPELINE_BYPASS_POLICY_ID}
    for d_name in dropped_policy_names:
        if d_name:
            names.add(str(d_name))
    if cand.table_security is not None:
        for t3_pol in cand.table_security.row_access_policies:
            if t3_pol.name:
                names.add(t3_pol.name)

    decl_t2: list[str] = []
    non_ov_t2: list[str] = []
    ov_t2: list[str] = []
    for rule in cand.matching_rules:
        for rf in rule.mandatory_row_filters:
            if not rf.name:
                continue
            names.add(rf.name)
            if rf.name not in decl_t2:
                decl_t2.append(rf.name)
            if rf.allow_table_override:
                if rf.name not in ov_t2:
                    ov_t2.append(rf.name)
            elif rf.name not in non_ov_t2:
                non_ov_t2.append(rf.name)

    split_t2 = [*non_ov_t2, *ov_t2]
    seqs: list[list[str]] = [decl_t2]
    if split_t2 != decl_t2:
        seqs.append(split_t2)
    for seq in seqs:
        if 2 <= len(seq) <= 8:
            for size in range(2, len(seq) + 1):
                for subset in itertools.combinations(seq, size):
                    joined = "_and_".join(subset)
                    if len(joined) <= 256:
                        names.add(joined)
        elif len(seq) > 8:
            joined = "_and_".join(seq)
            if len(joined) <= 256:
                names.add(joined)
    return frozenset(names)


def _collect_policy_tag_candidates(workspace: ResolvedWorkspace) -> list[_PolicyTagTableCandidate]:
    """Collects materialized foundation and product tables for security reconciliation."""
    global_cfg = getattr(workspace, "global_config", None)
    if not isinstance(global_cfg, GlobalConfig):
        return []
    global_security = get_global_security(global_cfg)
    if global_security is None:
        return []

    global_disabled = not global_security.enabled
    managed_uris = _collect_managed_tag_uris(global_security)
    has_managed_tag_catalog = bool(managed_uris)
    candidates: list[_PolicyTagTableCandidate] = []
    seen_targets: set[tuple[str, str, str]] = set()
    warned_legacy_assertion_dirs: set[pathlib.Path] = set()

    for f_node in getattr(workspace, "foundations", ()):
        if (
            not getattr(f_node, "enabled", True)
            or getattr(f_node, "external", False)
            or f_node.target_dataset is None
        ):
            continue
        matching_rules = tuple(
            rule
            for rule in global_security.domain_rules
            if domain_rule_matches_module(
                rule,
                module_id=f_node.module_id,
                module_path=f_node.module_path,
            )
        )
        has_domain_cls = any(bool(rule.column_tags) for rule in matching_rules)
        has_active_domain_cls = (not global_disabled) and any(
            rule.enabled and any(tr.enabled for tr in rule.column_tags) for rule in matching_rules
        )
        has_active_domain_rls = (not global_disabled) and any(
            rule.enabled and any(rf.enabled for rf in rule.mandatory_row_filters)
            for rule in matching_rules
        )
        raw_items = resolve_active_foundation_table_items(
            f_node,
            workspace=workspace,
            warned_legacy_dirs=warned_legacy_assertion_dirs,
        )

        for f_item in raw_items:
            if getattr(f_item, "enabled", True) is False:
                continue
            if not getattr(f_item, "resolved_source_table_name", None):
                continue
            target_name = getattr(f_item, "resolved_target_table_name", None)
            if not target_name:
                continue
            target_obj = getattr(f_item, "target", None)
            t_sec = target_obj.security if target_obj is not None else None
            if not isinstance(t_sec, TableSecurityConfig):
                t_sec = None
            has_table_cls = t_sec is not None and (not t_sec.enabled or bool(t_sec.column_tags))
            has_active_table_cls = (
                not global_disabled
                and t_sec is not None
                and t_sec.enabled
                and any(bool(_extract_override_policy_tag(v)) for v in t_sec.column_tags.values())
            )
            has_active_table_rls = (
                not global_disabled
                and t_sec is not None
                and t_sec.enabled
                and any(p.enabled for p in t_sec.row_access_policies)
            )
            reconcile_cls = has_domain_cls or has_table_cls or has_managed_tag_catalog
            reconcile_rls = True

            table_active_cls = (t_sec is None or t_sec.enabled) and (
                has_active_domain_cls or has_active_table_cls
            )
            table_active_rls = (t_sec is None or t_sec.enabled) and (
                has_active_domain_rls or has_active_table_rls
            )
            dedup_key = (
                f_node.target_dataset.project_id,
                f_node.target_dataset.dataset_id,
                str(target_name).lower(),
            )
            if dedup_key in seen_targets:
                continue
            seen_targets.add(dedup_key)
            candidates.append(
                _PolicyTagTableCandidate(
                    module_id=f_node.module_id,
                    module_config=f_node.config,
                    project_id=f_node.target_dataset.project_id,
                    dataset_id=f_node.target_dataset.dataset_id,
                    table_name=str(target_name),
                    materialization_type=MaterializationType.TABLE.value,
                    table_security=t_sec,
                    matching_rules=matching_rules,
                    is_foundation=True,
                    has_active_cls_rules=table_active_cls,
                    has_active_rls_rules=table_active_rls,
                    reconcile_cls=reconcile_cls,
                    reconcile_rls=reconcile_rls,
                )
            )

    for p_node in getattr(workspace, "products", ()):
        if not getattr(p_node, "enabled", True) or p_node.target_dataset is None:
            continue
        matching_rules = tuple(
            rule
            for rule in global_security.domain_rules
            if domain_rule_matches_module(
                rule,
                module_id=p_node.module_id,
                module_path=p_node.module_path,
            )
        )
        has_domain_cls = any(bool(rule.column_tags) for rule in matching_rules)
        has_active_domain_cls = (not global_disabled) and any(
            rule.enabled and any(tr.enabled for tr in rule.column_tags) for rule in matching_rules
        )
        has_active_domain_rls = (not global_disabled) and any(
            rule.enabled and any(rf.enabled for rf in rule.mandatory_row_filters)
            for rule in matching_rules
        )
        eff_settings = getattr(p_node, "effective_table_settings", None)
        if isinstance(eff_settings, Mapping) and eff_settings:
            product_items = [
                (str(stem), item)
                for stem, item in eff_settings.items()
                if getattr(item, "enabled", True)
            ]
        else:
            product_items = list(
                iter_enabled_product_table_items(
                    p_node.table_settings,
                    version=p_node.active_variant,
                )
            )

        for stem_name, p_item in product_items:
            pub_name = str(getattr(p_item, "table_name", None) or stem_name)
            norm_mt = resolve_product_table_materialization(p_node, pub_name, p_item)
            if norm_mt == MaterializationType.VIEW.value:
                continue
            t_sec = getattr(p_item, "security", None)
            if not isinstance(t_sec, TableSecurityConfig):
                t_sec = None
            has_table_cls = t_sec is not None and (not t_sec.enabled or bool(t_sec.column_tags))
            has_active_table_cls = (
                not global_disabled
                and t_sec is not None
                and t_sec.enabled
                and any(bool(_extract_override_policy_tag(v)) for v in t_sec.column_tags.values())
            )
            has_active_table_rls = (
                not global_disabled
                and t_sec is not None
                and t_sec.enabled
                and any(p.enabled for p in t_sec.row_access_policies)
            )
            reconcile_cls = has_domain_cls or has_table_cls or has_managed_tag_catalog
            reconcile_rls = True

            table_active_cls = (t_sec is None or t_sec.enabled) and (
                has_active_domain_cls or has_active_table_cls
            )
            table_active_rls = (t_sec is None or t_sec.enabled) and (
                has_active_domain_rls or has_active_table_rls
            )
            dedup_key = (
                p_node.target_dataset.project_id,
                p_node.target_dataset.dataset_id,
                pub_name.lower(),
            )
            if dedup_key in seen_targets:
                continue
            seen_targets.add(dedup_key)
            candidates.append(
                _PolicyTagTableCandidate(
                    module_id=p_node.module_id,
                    module_config=p_node.config,
                    project_id=p_node.target_dataset.project_id,
                    dataset_id=p_node.target_dataset.dataset_id,
                    table_name=pub_name,
                    materialization_type=norm_mt,
                    table_security=t_sec,
                    matching_rules=matching_rules,
                    is_foundation=False,
                    has_active_cls_rules=table_active_cls,
                    has_active_rls_rules=table_active_rls,
                    reconcile_cls=reconcile_cls,
                    reconcile_rls=reconcile_rls,
                )
            )

    return candidates


def _collect_schema_column_names(
    schema_fields: Sequence[Any],
    *,
    prefix: tuple[str, ...] = (),
) -> list[str]:
    """Collects top-level column names and dotted nested ``RECORD`` paths from a table schema."""
    names: list[str] = []
    for field in schema_fields:
        f_name = str(getattr(field, "name", "") or "")
        if not f_name:
            continue
        path = (*prefix, f_name)
        names.append(".".join(path))
        subfields = getattr(field, "fields", None)
        if subfields:
            names.extend(_collect_schema_column_names(subfields, prefix=path))
    return names


def _patch_field_repr(
    field_repr: dict[str, Any],
    *,
    prefix: tuple[str, ...],
    active_tags_lower: Mapping[str, str],
    cleared_lower: set[str],
    clear_all: bool,
    managed_tag_uris: frozenset[str] = frozenset(),
    active_domain_tag_rules: Sequence[ColumnTagRule] = (),
) -> tuple[dict[str, Any], bool]:
    """Recursively updates ``policyTags`` in a ``SchemaField`` API dictionary representation."""
    updated = dict(field_repr)
    changed = False
    field_name = str(updated.get("name") or "")
    path_parts = (*prefix, field_name) if field_name else prefix
    dotted_lower = ".".join(path_parts).lower()
    leaf_lower = field_name.lower() if not prefix else ""

    existing_names = tuple((updated.get("policyTags") or {}).get("names") or ())
    desired_names: tuple[str, ...] | None = None

    if clear_all:
        if existing_names:
            desired_names = ()
    elif dotted_lower and dotted_lower in active_tags_lower:
        desired_names = (active_tags_lower[dotted_lower],)
    elif leaf_lower and leaf_lower in active_tags_lower:
        desired_names = (active_tags_lower[leaf_lower],)
    elif (dotted_lower and dotted_lower in cleared_lower) or (
        leaf_lower and leaf_lower in cleared_lower
    ):
        desired_names = ()
    elif existing_names and managed_tag_uris:
        preserve_nested_match = bool(prefix) and (
            field_name.lower() in active_tags_lower
            or any(column_matches_tag_rule(field_name, rule) for rule in active_domain_tag_rules)
        )
        if not preserve_nested_match:
            retained = tuple(uri for uri in existing_names if uri not in managed_tag_uris)
            if retained != existing_names:
                desired_names = retained

    if desired_names is not None and existing_names != desired_names:
        updated["policyTags"] = {"names": list(desired_names)}
        changed = True

    raw_subfields = updated.get("fields")
    if isinstance(raw_subfields, list) and raw_subfields:
        new_subfields: list[dict[str, Any]] = []
        sub_changed = False
        for sub in raw_subfields:
            if isinstance(sub, dict):
                patched_sub, did_change = _patch_field_repr(
                    sub,
                    prefix=path_parts,
                    active_tags_lower=active_tags_lower,
                    cleared_lower=cleared_lower,
                    clear_all=clear_all,
                    managed_tag_uris=managed_tag_uris,
                    active_domain_tag_rules=active_domain_tag_rules,
                )
                new_subfields.append(patched_sub)
                if did_change:
                    sub_changed = True
            else:
                new_subfields.append(sub)
        if sub_changed:
            updated["fields"] = new_subfields
            changed = True

    return updated, changed


def apply_policy_tags_to_schema(
    schema_fields: Sequence[bigquery.SchemaField],
    *,
    column_tags: Mapping[str, str],
    cleared_columns: Sequence[str],
    clear_all: bool = False,
    managed_tag_uris: Collection[str] = (),
    active_domain_tag_rules: Sequence[ColumnTagRule] = (),
) -> tuple[list[bigquery.SchemaField], bool]:
    """Returns updated ``SchemaField`` list and ``True`` when any ``policyTags`` changed."""
    active_tags_lower = {str(k).lower(): str(v) for k, v in column_tags.items() if k and v}
    cleared_lower = {
        str(c).lower() for c in cleared_columns if c and str(c).lower() not in active_tags_lower
    }
    managed_frozen = frozenset(str(u) for u in managed_tag_uris if u)

    updated_fields: list[bigquery.SchemaField] = []
    any_changed = False
    for field in schema_fields:
        patched_repr, field_changed = _patch_field_repr(
            field.to_api_repr(),
            prefix=(),
            active_tags_lower=active_tags_lower,
            cleared_lower=cleared_lower,
            clear_all=clear_all,
            managed_tag_uris=managed_frozen,
            active_domain_tag_rules=active_domain_tag_rules,
        )
        if field_changed:
            any_changed = True
            updated_fields.append(bigquery.SchemaField.from_api_repr(patched_repr))
        else:
            updated_fields.append(field)

    return updated_fields, any_changed


def _list_live_row_access_policy_ids(
    client: Any,
    *,
    project_id: str,
    dataset_id: str,
    table_name: str,
    retry: api_retry.Retry = bq_retry.DEFAULT_RETRY,
) -> list[str]:
    """Lists existing BigQuery Row Access Policy IDs on a table via ``rowAccessPolicies.list``."""
    conn = getattr(client, "_connection", None)
    api_request = getattr(conn, "api_request", None) if conn is not None else None
    if not callable(api_request):
        return []
    enc_proj = urllib.parse.quote(project_id, safe="")
    enc_ds = urllib.parse.quote(dataset_id, safe="")
    enc_tbl = urllib.parse.quote(table_name, safe="")
    path = f"/projects/{enc_proj}/datasets/{enc_ds}/tables/{enc_tbl}/rowAccessPolicies"
    policy_ids: list[str] = []
    page_token: str | None = None
    while True:
        query_params: dict[str, Any] = {}
        if page_token:
            query_params["pageToken"] = page_token
        response = retry(api_request)(method="GET", path=path, query_params=query_params)
        if not isinstance(response, Mapping):
            break
        raw_items = response.get("rowAccessPolicies")
        if isinstance(raw_items, list):
            for item in raw_items:
                if not isinstance(item, Mapping):
                    continue
                ref = item.get("rowAccessPolicyReference")
                pol_id = ref.get("policyId") if isinstance(ref, Mapping) else None
                if isinstance(pol_id, str) and pol_id and pol_id not in policy_ids:
                    policy_ids.append(pol_id)
        next_token = response.get("nextPageToken")
        if isinstance(next_token, str) and next_token:
            page_token = next_token
        else:
            break
    return policy_ids


def _update_table_schema(client: Any, table: Any, *, table_ref: str) -> None:
    """Patches BigQuery table schema policy tags and wraps API failures in ``CortexGcpError``."""
    try:
        client.update_table(table, ["schema"])
    except _AUTH_ERRORS as exc:
        raise CortexGcpError(
            f"Authentication failed while updating column policy tags on '{table_ref}': {exc}",
            hint=_ADC_REMEDIATION_HINT,
        ) from exc
    except api_exceptions.NotFound as exc:
        raise CortexGcpError(
            f"BigQuery table '{table_ref}' was not found while updating column policy tags: {exc}",
            hint=(
                "Verify that the target table was not dropped or recreated concurrently, run your "
                "Dataform workflow if needed, and re-run 'cortex-apply-security'."
            ),
        ) from exc
    except api_exceptions.BadRequest as exc:
        raise CortexGcpError(
            f"Failed to update column policy tags on '{table_ref}': {exc}",
            hint=(
                "Verify that every configured Policy Tag belongs to the same Google Cloud "
                "organization and BigQuery location as the target dataset, and that referenced "
                "columns support column-level policy tags."
            ),
        ) from exc
    except api_exceptions.Forbidden as exc:
        raise CortexGcpError(
            f"Unable to update column policy tags on '{table_ref}' due to insufficient IAM "
            f"permissions: {exc}",
            hint=(
                "Grant 'bigquery.tables.update' and 'bigquery.tables.setCategory' (for example "
                "via 'roles/bigquery.dataOwner' or a custom role) on the target dataset/table, "
                "and 'roles/datacatalog.viewer' on the policy tag taxonomy project, before "
                "running 'cortex-apply-security'."
            ),
        ) from exc
    except _BQ_FALLBACK_ERRORS as exc:
        raise CortexGcpError(
            f"BigQuery API error while updating column policy tags on '{table_ref}': {exc}",
            hint=(
                "Verify BigQuery API availability, network connectivity, and permissions on the "
                "target dataset, then re-run 'cortex-apply-security'."
            ),
        ) from exc


def _run_ddl_query(
    client: Any,
    sql: str,
    *,
    location: str | None = None,
    table_ref: str | None = None,
) -> None:
    """Executes a BigQuery DDL statement, wrapping API failures in ``CortexGcpError``."""
    target_desc = f" on '{table_ref}'" if table_ref else ""
    try:
        job = client.query(sql, location=location) if location else client.query(sql)
        job.result()
    except _AUTH_ERRORS as exc:
        raise CortexGcpError(
            f"Authentication failed while reconciling Row Access Policies{target_desc}: {exc}",
            hint=_ADC_REMEDIATION_HINT,
        ) from exc
    except api_exceptions.NotFound as exc:
        raise CortexGcpError(
            f"BigQuery table{target_desc} was not found while reconciling Row Access Policies: "
            f"{exc}",
            hint=(
                "Verify that the target table was not dropped or recreated concurrently, run your "
                "Dataform workflow if needed, and re-run 'cortex-apply-security'."
            ),
        ) from exc
    except api_exceptions.Forbidden as exc:
        raise CortexGcpError(
            f"Unable to reconcile Row Access Policies{target_desc} due to insufficient IAM "
            f"permissions: {exc}",
            hint=(
                "Grant 'bigquery.rowAccessPolicies.delete' and "
                "'bigquery.rowAccessPolicies.setIamPolicy' (for example via "
                "'roles/bigquery.dataOwner' or a custom role) on the target dataset/table, and "
                "'roles/bigquery.jobUser' on the billing project, before running "
                "'cortex-apply-security'."
            ),
        ) from exc
    except api_exceptions.BadRequest as exc:
        raise CortexGcpError(
            f"Failed to reconcile Row Access Policies{target_desc}: {exc}",
            hint=(
                "Verify that the Row Access Policy names and BigQuery location are valid, then "
                "re-run 'cortex-apply-security'."
            ),
        ) from exc
    except _BQ_FALLBACK_ERRORS as exc:
        raise CortexGcpError(
            f"BigQuery API error while reconciling Row Access Policies{target_desc}: {exc}",
            hint=(
                "Verify BigQuery API availability, network connectivity, and permissions on the "
                "target dataset, then re-run 'cortex-apply-security'."
            ),
        ) from exc


def _reconcile_table_row_access_policies(
    client: Any,
    *,
    project_id: str,
    dataset_id: str,
    table_name: str,
    desired_policy_names: Collection[str],
    managed_policy_names: Collection[str],
    location: str | None = None,
    dry_run: bool = False,
) -> bool:
    """Drops removed, renamed, or disabled Cortex Row Access Policies without harming availability.

    - When ``desired_policy_names`` is empty: tables carrying ``cortex_pipeline_sa_bypass`` drop
      all Row Access Policies via ``DROP ALL ROW ACCESS POLICIES ON`` so deleted YAML policies and
      the pipeline bypass never remain active or cause lockouts; tables without
      ``cortex_pipeline_sa_bypass`` drop only explicitly known Cortex-managed policy IDs and leave
      out-of-band external customer Row Access Policies untouched.
    - When ``desired_policy_names`` is non-empty, stale policies are dropped only after **all**
      desired policies are already present on the live table (``desired_set.issubset(live_set)``)
      so accidental pre-workflow runs never drop an active business policy before Dataform creates
      its replacement.
    - When ``dry_run`` is ``True``, logs the exact policy teardown actions without executing DDL.
    """
    table_ref = f"{project_id}.{dataset_id}.{table_name}"
    try:
        live_ids = _list_live_row_access_policy_ids(
            client,
            project_id=project_id,
            dataset_id=dataset_id,
            table_name=table_name,
        )
    except api_exceptions.NotFound:
        return False
    except _AUTH_ERRORS as exc:
        raise CortexGcpError(
            f"Authentication failed while listing Row Access Policies on '{table_ref}': {exc}",
            hint=_ADC_REMEDIATION_HINT,
        ) from exc
    except api_exceptions.Forbidden as exc:
        raise CortexGcpError(
            f"Unable to list Row Access Policies on '{table_ref}' "
            f"due to insufficient IAM permissions: {exc}",
            hint=(
                "Grant 'bigquery.rowAccessPolicies.list' (for example via "
                "'roles/bigquery.dataOwner' or a custom role) on the target dataset/table "
                "before running 'cortex-apply-security'."
            ),
        ) from exc
    except _BQ_FALLBACK_ERRORS as exc:
        raise CortexGcpError(
            f"BigQuery API error while listing Row Access Policies on '{table_ref}': {exc}",
            hint=(
                "Verify BigQuery API availability, network connectivity, and permissions on the "
                "target dataset, then re-run 'cortex-apply-security'."
            ),
        ) from exc

    if not live_ids:
        return False

    qualified = f"`{project_id}.{dataset_id}.{table_name}`"
    desired_set = {str(n) for n in desired_policy_names if n}
    managed_set = {str(n) for n in managed_policy_names if n}

    if not desired_set:
        if _PIPELINE_BYPASS_POLICY_ID in live_ids:
            if dry_run:
                logger.info("[DRY-RUN] Would drop all Row Access Policies on %s.", qualified)
                return True
            _run_ddl_query(
                client,
                f"DROP ALL ROW ACCESS POLICIES ON {qualified};",
                location=location,
                table_ref=table_ref,
            )
            logger.info("Dropped all Row Access Policies on %s.", qualified)
            return True
        live_managed = [pid for pid in live_ids if pid in managed_set]
        live_external = [pid for pid in live_ids if pid not in managed_set]
        if live_external:
            logger.warning(
                "Preserving unrecognized Row Access Policies %s on %s because "
                "'autoGrantDataformServiceAccount' is false. If any of these policies were "
                "previously managed by Cortex and renamed or removed from YAML, keep the "
                "removed policy entry with 'enabled: false' so Cortex can drop it safely.",
                live_external,
                qualified,
            )
        if not live_managed:
            return False
        if not live_external:
            if dry_run:
                logger.info("[DRY-RUN] Would drop all Cortex Row Access Policies on %s.", qualified)
                return True
            _run_ddl_query(
                client,
                f"DROP ALL ROW ACCESS POLICIES ON {qualified};",
                location=location,
                table_ref=table_ref,
            )
            logger.info("Dropped all Cortex Row Access Policies on %s.", qualified)
            return True
        safe_managed: list[str] = []
        for pid in live_managed:
            if not _SAFE_POLICY_ID_RE.match(pid):
                logger.warning("Skipping unsafe live policy identifier '%s' on %s.", pid, qualified)
                continue
            safe_managed.append(pid)
        if not safe_managed:
            return False
        if dry_run:
            logger.info(
                "[DRY-RUN] Would drop Cortex Row Access Policies %s on %s "
                "(preserving external policies %s).",
                safe_managed,
                qualified,
                live_external,
            )
            return True
        for pid in safe_managed:
            _run_ddl_query(
                client,
                f"DROP ROW ACCESS POLICY IF EXISTS `{pid}` ON {qualified};",
                location=location,
                table_ref=table_ref,
            )
        logger.info(
            "Dropped Cortex Row Access Policies %s on %s (preserved external policies %s).",
            safe_managed,
            qualified,
            live_external,
        )
        return True

    live_set = set(live_ids)
    if not desired_set.issubset(live_set):
        missing_desired = sorted(desired_set - live_set)
        logger.warning(
            "Deferring stale Row Access Policy cleanup on %s because desired policies %s are "
            "not yet active in BigQuery. Execute your Dataform workflow first, then re-run "
            "'cortex-apply-security --config <config.yaml>'.",
            qualified,
            missing_desired,
        )
        return False

    owns_table_rls = _PIPELINE_BYPASS_POLICY_ID in desired_set or (
        _PIPELINE_BYPASS_POLICY_ID in live_set
    )
    if not owns_table_rls:
        unrecognized_live = [
            pid for pid in live_ids if pid not in desired_set and pid not in managed_set
        ]
        if unrecognized_live:
            logger.warning(
                "Preserving unrecognized Row Access Policies %s on %s because "
                "'autoGrantDataformServiceAccount' is false. If any of these policies were "
                "previously managed by Cortex and renamed or removed from YAML, keep the "
                "old policy entry with 'enabled: false' so Cortex can drop it safely.",
                unrecognized_live,
                qualified,
            )
    stale_ids = [
        pid for pid in live_ids if pid not in desired_set and (owns_table_rls or pid in managed_set)
    ]
    if not stale_ids:
        return False

    safe_stale: list[str] = []
    for stale_id in stale_ids:
        if not _SAFE_POLICY_ID_RE.match(stale_id):
            logger.warning(
                "Skipping unsafe live policy identifier '%s' on %s.", stale_id, qualified
            )
            continue
        safe_stale.append(stale_id)
    if not safe_stale:
        return False
    if dry_run:
        logger.info(
            "[DRY-RUN] Would drop stale Row Access Policies %s on %s.",
            safe_stale,
            qualified,
        )
        return True
    for stale_id in safe_stale:
        _run_ddl_query(
            client,
            f"DROP ROW ACCESS POLICY IF EXISTS `{stale_id}` ON {qualified};",
            location=location,
            table_ref=table_ref,
        )
    logger.info("Dropped stale Row Access Policies %s on %s.", safe_stale, qualified)
    return True


class SecuritySchemaReconciler:
    """Reconciles BigQuery ``policyTags`` and Cortex-managed ``rowAccessPolicies``."""

    def __init__(self, bq_manager: bq_client.BigQueryManager | None = None) -> None:
        self._bq_manager = bq_manager

    @property
    def bq_manager(self) -> bq_client.BigQueryManager:
        """Lazily initializes ``BigQueryManager`` only when candidate tables exist."""
        if self._bq_manager is None:
            self._bq_manager = bq_client.BigQueryManager()
        return self._bq_manager

    def reconcile_workspace_policy_tags(
        self,
        workspace: ResolvedWorkspace,
        *,
        dry_run: bool = False,
    ) -> int:
        """Reconciles column ``policyTags`` and Cortex-managed Row Access Policies in BigQuery.

        Args:
            workspace: Resolved Cortex workspace configuration.
            dry_run: When ``True``, computes and logs planned schema patches and Row Access
                Policy removals without mutating BigQuery tables or executing DDL.

        Returns:
            Number of BigQuery tables whose ``schema`` or Row Access Policies were updated
            (or would be updated when ``dry_run=True``).
        """
        candidates = _collect_policy_tag_candidates(workspace)
        if not candidates:
            return 0

        global_security = get_global_security(workspace.global_config)
        if global_security is None:
            return 0
        global_disabled = not global_security.enabled
        base_managed_uris = _collect_managed_tag_uris(global_security)
        raw_catalogs = getattr(workspace, "catalogs", None)
        catalog_service = CatalogService(raw_catalogs) if raw_catalogs else None

        succeeded_count = 0
        patched_count = 0
        missing_governed_tables: list[str] = []
        failed_tables: list[tuple[str, CortexGcpError, bool]] = []

        def _format_partial_note() -> str:
            if dry_run:
                action = "would be cleared" if global_disabled else "would be patched"
            else:
                action = "already cleared" if global_disabled else "already patched"
            return f" (CLS policy tags {action}; RLS reconciliation failed)"

        def _format_counts(partially_patched: int) -> str:
            patched_label = "would be patched" if dry_run else "patched"
            counts = f"{succeeded_count} succeeded, {patched_count} {patched_label}"
            if partially_patched:
                partial_label = "would be partially patched" if dry_run else "partially patched"
                counts += f", {partially_patched} {partial_label}"
            return counts

        def _format_failure_line(tbl_ref: str, err: CortexError, *, partial: bool) -> str:
            suffix = _format_partial_note() if partial else ""
            return f"  - {tbl_ref}: {err.message}{suffix}"

        def _raise_with_prior_failures(
            abort_table_ref: str,
            abort_exc: CortexConfigError | CortexGcpError,
            *,
            partial: bool = False,
        ) -> NoReturn:
            if not failed_tables:
                if not partial:
                    raise abort_exc
                msg = f"{abort_exc.message}{_format_partial_note()}"
                if isinstance(abort_exc, CortexConfigError):
                    raise CortexConfigError(msg, hint=abort_exc.hint) from abort_exc
                raise CortexGcpError(msg, hint=abort_exc.hint) from abort_exc
            all_failures: list[tuple[str, CortexError, bool]] = [
                *failed_tables,
                (abort_table_ref, abort_exc, partial),
            ]
            partially_patched = sum(1 for _, _, is_partial in all_failures if is_partial)
            failure_lines = "\n".join(
                _format_failure_line(tbl_ref, err, partial=is_partial)
                for tbl_ref, err, is_partial in all_failures
            )
            unique_hints = list(dict.fromkeys(err.hint for _, err, _ in all_failures if err.hint))
            combined_hint = (
                " ".join(unique_hints)
                if unique_hints
                else (
                    "Resolve the per-table BigQuery permission, authentication, or configuration "
                    "errors listed above, then re-run 'cortex-apply-security'."
                )
            )
            summary_msg = (
                f"Security reconciliation aborted on '{abort_table_ref}' after "
                f"{len(failed_tables)} prior failure(s) "
                f"({_format_counts(partially_patched)}):\n{failure_lines}"
            )
            if isinstance(abort_exc, CortexConfigError):
                raise CortexConfigError(summary_msg, hint=combined_hint) from abort_exc
            raise CortexGcpError(summary_msg, hint=combined_hint) from abort_exc

        for cand in candidates:
            table_ref = f"{cand.project_id}.{cand.dataset_id}.{cand.table_name}"

            try:
                client = self.bq_manager.get_client(cand.project_id)
                table = client.get_table(table_ref)
            except api_exceptions.NotFound:
                if cand.has_active_cls_rules or cand.has_active_rls_rules:
                    missing_governed_tables.append(table_ref)
                else:
                    logger.debug(
                        "Skipping security reconciliation for %s (table not yet created).",
                        table_ref,
                    )
                continue
            except _AUTH_ERRORS as exc:
                auth_err = CortexGcpError(
                    f"Authentication failed while inspecting BigQuery table '{table_ref}': {exc}",
                    hint=_ADC_REMEDIATION_HINT,
                )
                auth_err.__cause__ = exc
                _raise_with_prior_failures(table_ref, auth_err)
            except api_exceptions.Forbidden as exc:
                err = CortexGcpError(
                    f"Unable to inspect BigQuery table '{table_ref}' due to insufficient IAM "
                    f"permissions: {exc}",
                    hint=(
                        "Grant 'bigquery.tables.get' (for example via 'roles/bigquery.dataOwner' "
                        "or 'roles/bigquery.dataViewer') on the target dataset/table before "
                        "running 'cortex-apply-security'."
                    ),
                )
                err.__cause__ = exc
                logger.error("Failed to reconcile security on '%s': %s", table_ref, err.message)
                failed_tables.append((table_ref, err, False))
                continue
            except _BQ_FALLBACK_ERRORS as exc:
                err = CortexGcpError(
                    f"BigQuery API error while inspecting table '{table_ref}': {exc}",
                    hint=(
                        "Verify BigQuery API availability, network connectivity, and permissions "
                        "on the target dataset, then re-run 'cortex-apply-security'."
                    ),
                )
                err.__cause__ = exc
                logger.error("Failed to reconcile security on '%s': %s", table_ref, err.message)
                failed_tables.append((table_ref, err, False))
                continue
            except CortexGcpError as exc:
                if isinstance(exc.__cause__, _AUTH_ERRORS):
                    _raise_with_prior_failures(table_ref, exc)
                logger.error("Failed to reconcile security on '%s': %s", table_ref, exc.message)
                failed_tables.append((table_ref, exc, False))
                continue

            raw_table_type = getattr(table, "table_type", None)
            if isinstance(raw_table_type, str) and raw_table_type.upper() != "TABLE":
                logger.info(
                    "Skipping security reconciliation for %s (live object type is %s, not TABLE).",
                    table_ref,
                    raw_table_type,
                )
                continue

            raw_location = getattr(table, "location", None)
            table_location = (
                raw_location if isinstance(raw_location, str) and raw_location else None
            )
            table_managed_uris = _collect_table_managed_tag_uris(
                base_managed_uris, cand.table_security
            )
            explicit_null_cols = (
                tuple(
                    k
                    for k, v in cand.table_security.column_tags.items()
                    if _extract_override_policy_tag(v) is None
                )
                if cand.table_security is not None
                else ()
            )
            table_updated = False
            desired_rls: tuple[str, ...] = ()
            dropped_rls: tuple[str, ...] = ()

            try:
                if global_disabled:
                    if cand.reconcile_cls:
                        new_schema, changed = apply_policy_tags_to_schema(
                            table.schema,
                            column_tags={},
                            cleared_columns=explicit_null_cols,
                            clear_all=False,
                            managed_tag_uris=table_managed_uris,
                        )
                        if changed:
                            if dry_run:
                                logger.info(
                                    "[DRY-RUN] Would clear Cortex column policy tags on %s.",
                                    table_ref,
                                )
                            else:
                                table.schema = new_schema
                                _update_table_schema(client, table, table_ref=table_ref)
                                logger.info("Cleared Cortex column policy tags on %s.", table_ref)
                            table_updated = True
                else:
                    live_columns = _collect_schema_column_names(table.schema)
                    live_lower = {c.lower() for c in live_columns}
                    pending_t3_cols = (
                        list(cand.table_security.column_tags.keys())
                        if cand.table_security is not None
                        else []
                    )
                    missing_active_t3 = (
                        [
                            k
                            for k, v in cand.table_security.column_tags.items()
                            if _extract_override_policy_tag(v) is not None
                            and k.lower() not in live_lower
                        ]
                        if cand.table_security is not None and cand.table_security.enabled
                        else []
                    )
                    if missing_active_t3:
                        logger.warning(
                            "Column(s) %s declared in security.columnTags for %s do not yet exist "
                            "on the live BigQuery table. Execute your Dataform workflow first, "
                            "then re-run 'cortex-apply-security --config <config.yaml>'.",
                            missing_active_t3,
                            table_ref,
                        )
                    resolution_cols: list[str] = []
                    seen_lower: set[str] = set()
                    for col_name in (*live_columns, *pending_t3_cols):
                        cl = col_name.lower()
                        if cl not in seen_lower:
                            seen_lower.add(cl)
                            resolution_cols.append(col_name)

                    resolved = resolve_table_security(
                        module_id=cand.module_id,
                        module_config=cand.module_config,
                        global_config=workspace.global_config,
                        workspace=workspace,
                        catalog_service=catalog_service,
                        table_name=cand.table_name,
                        columns=resolution_cols,
                        materialization_type=cand.materialization_type,
                        table_security=cand.table_security,
                    )
                    active_tag_map = (
                        dict(resolved.column_tags)
                        if resolved is not None and resolved.enabled
                        else {}
                    )

                    if resolved is not None and resolved.enabled:
                        desired_rls = tuple(p.name for p in resolved.row_access_policies)
                        dropped_rls = resolved.dropped_row_access_policies
                    elif resolved is not None:
                        dropped_rls = resolved.dropped_row_access_policies

                    active_domain_tag_rules = (
                        tuple(
                            tr
                            for rule in cand.matching_rules
                            if rule.enabled
                            for tr in rule.column_tags
                            if tr.enabled
                        )
                        if (resolved is None or resolved.enabled)
                        else ()
                    )

                    if cand.reconcile_cls:
                        cleared_cols = (
                            resolved.cleared_column_tags
                            if resolved is not None
                            else explicit_null_cols
                        )
                        new_schema, changed = apply_policy_tags_to_schema(
                            table.schema,
                            column_tags=active_tag_map,
                            cleared_columns=cleared_cols,
                            clear_all=False,
                            managed_tag_uris=table_managed_uris,
                            active_domain_tag_rules=active_domain_tag_rules,
                        )
                        if changed:
                            if dry_run:
                                logger.info(
                                    "[DRY-RUN] Would patch column policy tags on %s.",
                                    table_ref,
                                )
                            else:
                                table.schema = new_schema
                                _update_table_schema(client, table, table_ref=table_ref)
                                logger.info("Patched column policy tags on %s.", table_ref)
                            table_updated = True

                if cand.reconcile_rls:
                    managed_rls = _collect_managed_rls_policy_names(cand, dropped_rls)
                    rls_changed = _reconcile_table_row_access_policies(
                        client,
                        project_id=cand.project_id,
                        dataset_id=cand.dataset_id,
                        table_name=cand.table_name,
                        desired_policy_names=desired_rls,
                        managed_policy_names=managed_rls,
                        location=table_location,
                        dry_run=dry_run,
                    )
                    if rls_changed:
                        table_updated = True
            except _AUTH_ERRORS as exc:
                auth_err = CortexGcpError(
                    f"Authentication failed while reconciling security on '{table_ref}': {exc}",
                    hint=_ADC_REMEDIATION_HINT,
                )
                auth_err.__cause__ = exc
                _raise_with_prior_failures(table_ref, auth_err, partial=table_updated)
            except CortexConfigError as exc:
                _raise_with_prior_failures(table_ref, exc, partial=table_updated)
            except CortexGcpError as exc:
                if isinstance(exc.__cause__, _AUTH_ERRORS):
                    _raise_with_prior_failures(table_ref, exc, partial=table_updated)
                partial_suffix = _format_partial_note() if table_updated else ""
                logger.error(
                    "Failed to reconcile security on '%s': %s%s",
                    table_ref,
                    exc.message,
                    partial_suffix,
                )
                failed_tables.append((table_ref, exc, table_updated))
                continue
            except _BQ_FALLBACK_ERRORS as exc:
                err = CortexGcpError(
                    f"BigQuery API error while reconciling security on '{table_ref}': {exc}",
                    hint=(
                        "Verify BigQuery API availability, network connectivity, and permissions "
                        "on the target dataset, then re-run 'cortex-apply-security'."
                    ),
                )
                err.__cause__ = exc
                partial_suffix = _format_partial_note() if table_updated else ""
                logger.error(
                    "Failed to reconcile security on '%s': %s%s",
                    table_ref,
                    err.message,
                    partial_suffix,
                )
                failed_tables.append((table_ref, err, table_updated))
                continue

            succeeded_count += 1
            if table_updated:
                patched_count += 1

        if missing_governed_tables:
            preview = ", ".join(missing_governed_tables[:5])
            suffix = (
                f" (and {len(missing_governed_tables) - 5} more)"
                if len(missing_governed_tables) > 5
                else ""
            )
            logger.warning(
                "Skipped security reconciliation for %d governed table(s) not yet materialized in "
                "BigQuery: %s%s. Execute your Dataform workflow first, then run "
                "'cortex-apply-security --config <config.yaml>'.",
                len(missing_governed_tables),
                preview,
                suffix,
            )

        if failed_tables:
            if len(failed_tables) == 1 and succeeded_count == 0 and not failed_tables[0][2]:
                raise failed_tables[0][1]

            partially_patched = sum(1 for _, _, is_partial in failed_tables if is_partial)
            failure_lines = "\n".join(
                _format_failure_line(tbl_ref, err, partial=is_partial)
                for tbl_ref, err, is_partial in failed_tables
            )
            unique_hints = list(dict.fromkeys(err.hint for _, err, _ in failed_tables if err.hint))
            combined_hint = (
                " ".join(unique_hints)
                if unique_hints
                else (
                    "Resolve the per-table BigQuery permission or API errors listed above, "
                    "then re-run 'cortex-apply-security'."
                )
            )
            first_cause = failed_tables[0][1].__cause__ or failed_tables[0][1]
            raise CortexGcpError(
                f"Security reconciliation failed for {len(failed_tables)} table(s) "
                f"({_format_counts(partially_patched)}):\n{failure_lines}",
                hint=combined_hint,
            ) from first_cause

        return patched_count

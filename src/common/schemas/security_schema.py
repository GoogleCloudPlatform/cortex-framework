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

"""Declarative 3-tier Row- and Column-Level Security (RCS) Pydantic schemas.

Precedence, ``enabled``, & Table-Override Semantics:
    1. ``GlobalSecurityConfig.enabled: false`` (Tier 1 master switch): Disables all Tier 2
       and Tier 3 CLS/RLS resolution across the entire workspace.
    2. ``DomainSecurityRule.enabled: false`` (Tier 2 rule switch): Skips the entire domain
       rule, including both its ``columnTags`` and ``mandatoryRowFilters``.
    3. ``ColumnTagRule.enabled: false`` / ``MandatoryRowFilter.enabled: false``: Skips that
       individual Tier 2 rule while allowing sibling rules in the same domain rule to apply.
    4. ``ColumnTagRule.allowTableOverride`` / ``MandatoryRowFilter.allowTableOverride``
       (default ``false``): Tier 2 rules are mandatory unless the rule itself grants
       ``allowTableOverride: true``:
       - ``TableSecurityConfig.enabled: false`` (Tier 3 coarse table opt-out): Suppresses
         Tier 3 rules and overridable Tier 2 rules (``allowTableOverride: true``), and signals
         security teardown; raises an error at resolution time if any non-overridable Tier 2
         rule (``allowTableOverride: false``) is in scope for that table. Rejected on BigQuery
         views.
       - ``ColumnTagOverride`` (``security.columnTags.<col>``): Assigning tags on columns not
         matched by a Tier 2 rule is always allowed. Clearing (``policyTag: null``) or
         replacing a policy tag applied by an active Tier 2 ``ColumnTagRule`` requires that
         matched rule to set ``allowTableOverride: true`` (otherwise raises an error at
         resolution time).
    5. ``RowAccessPolicyConfig.enabled: false``: Excludes that individual Tier 3 RLS policy.
       If no enabled Tier 3 ``rowAccessPolicies`` remain on the table (while
       ``TableSecurityConfig.enabled`` is ``true``), resolution falls back to emitting
       a policy carrying the ``AND`` conjunction of all active matching Tier 2
       ``mandatoryRowFilters`` and the intersection of their ``defaultGrantees`` (raising an
       error if matching Tier 2 filters declare disjoint ``defaultGrantees``).
    6. ``RowAccessPolicyConfig.inheritDomainFilter`` (default ``true``): Applies when at
       least one enabled Tier 3 RLS policy is present (which suppresses standalone Tier 2
       policy emission). Non-overridable Tier 2 filters (``allowTableOverride: false``) are
       always ``AND``-ed into every emitted Tier 3 policy on the table regardless of
       ``inheritDomainFilter``. When ``inheritDomainFilter: true``, all active matching Tier 2
       predicates are composed via ``AND`` with the Tier 3 predicate; when ``false``, only
       matching Tier 2 filters with ``allowTableOverride: true`` are dropped for that policy
       (and resolution raises an error if no overridable Tier 2 filter is in scope).
"""

import re
from collections.abc import Callable
from typing import Any, Final

import pydantic

from .base import (
    OptionalStrippedString,
    StrictCamelBaseModel,
    StrippedNonEmptyString,
)

__all__ = [
    "COLUMN_IDENTIFIER_RE",
    "IAM_GRANTEE_PREFIXES",
    "POLICY_TAG_URI_RE",
    "RESERVED_RLS_POLICY_NAMES",
    "RLS_POLICY_NAME_RE",
    "SERVICE_ACCOUNT_EMAIL_RE",
    "ColumnTagOverride",
    "ColumnTagRule",
    "DomainSecurityRule",
    "GlobalSecurityConfig",
    "MandatoryRowFilter",
    "RowAccessPolicyConfig",
    "TableSecurityConfig",
    "normalize_iam_grantee_key",
    "normalize_service_account_email",
    "validate_column_identifier",
    "validate_iam_grantee",
    "validate_policy_tag_reference",
    "validate_policy_tag_uri",
    "validate_rls_policy_name",
]

# Full Google Cloud Data Catalog Policy Tag resource URI:
# projects/<project>/locations/<location>/taxonomies/<taxonomy>/policyTags/<tag>
POLICY_TAG_URI_RE: Final[re.Pattern[str]] = re.compile(
    r"^projects/(?P<project>[a-zA-Z0-9._:-]+)/locations/(?P<location>[a-zA-Z0-9-]+)/"
    r"taxonomies/(?P<taxonomy>[a-zA-Z0-9_-]+)/policyTags/(?P<policy_tag>[a-zA-Z0-9_-]+)$"
)

# Valid BigQuery Row-Level Security GRANT TO principal prefixes (+ literal 'allAuthenticatedUsers').
IAM_GRANTEE_PREFIXES: Final[tuple[str, ...]] = (
    "user:",
    "group:",
    "serviceAccount:",
    "domain:",
    "principal://",
    "principalSet://",
)

# Google Cloud IAM email and domain prefixes whose principal identifiers are case-insensitive.
_CASE_INSENSITIVE_IAM_GRANTEE_PREFIXES: Final[tuple[str, ...]] = (
    "user:",
    "group:",
    "serviceAccount:",
    "domain:",
)

# BigQuery Row Access Policy names allow letters, digits, and underscores up to 256 characters.
RLS_POLICY_NAME_RE: Final[re.Pattern[str]] = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]{0,255}$")
RESERVED_RLS_POLICY_NAMES: Final[frozenset[str]] = frozenset({"cortex_pipeline_sa_bypass"})

# BigQuery column identifiers allow letters, digits, and underscores up to 300 characters.
COLUMN_IDENTIFIER_RE: Final[re.Pattern[str]] = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]{0,299}$")

# Service account email (`<local>@<domain>`, excluding whitespace and IAM prefix colons).
SERVICE_ACCOUNT_EMAIL_RE: Final[re.Pattern[str]] = re.compile(r"^[^@\s:]+@[^@\s:]+\.[^@\s:]+$")


def normalize_service_account_email(value: str, field_name: str = "serviceAccount") -> str:
    """Validates a service account parameter and strips an optional ``serviceAccount:`` prefix."""
    normalized = value.strip()
    if normalized.startswith("serviceAccount:"):
        candidate = normalized[len("serviceAccount:") :].strip()
    elif normalized.lower() == "allauthenticatedusers":
        raise ValueError(
            f"Invalid {field_name} '{value}'. Expected a service account email "
            "(optionally prefixed with 'serviceAccount:'), not 'allAuthenticatedUsers'."
        )
    elif ":" in normalized:
        bad_prefix = normalized.split(":", 1)[0]
        raise ValueError(
            f"Invalid {field_name} '{value}'. Expected a service account email "
            f"(optionally prefixed with 'serviceAccount:'), not '{bad_prefix}:'."
        )
    else:
        candidate = normalized

    if not candidate or not SERVICE_ACCOUNT_EMAIL_RE.match(candidate):
        raise ValueError(
            f"Invalid {field_name} '{value}'. Expected a valid service account email address "
            "(e.g., 'sa@project.iam.gserviceaccount.com' or "
            "'serviceAccount:sa@project.iam.gserviceaccount.com')."
        )
    return candidate


def validate_policy_tag_uri(value: str) -> str:
    """Validates a full Google Cloud Data Catalog Policy Tag resource URI."""
    normalized = value.strip()
    if not POLICY_TAG_URI_RE.match(normalized):
        raise ValueError(
            f"Invalid Policy Tag URI '{value}'. Expected format: "
            "'projects/<project>/locations/<location>/taxonomies/<taxonomy>/policyTags/<tag>'."
        )
    return normalized


def validate_policy_tag_reference(value: str) -> str:
    """Validates a Policy Tag reference as either a logical alias key or a full resource URI."""
    normalized = value.strip()
    if not normalized:
        raise ValueError("policyTag reference cannot be empty.")
    if normalized.startswith("projects/"):
        return validate_policy_tag_uri(normalized)
    return normalized


def validate_iam_grantee(value: str) -> str:
    """Validates a BigQuery Row Access Policy IAM grantee principal string."""
    normalized = value.strip()
    if normalized == "allAuthenticatedUsers":
        return normalized
    for prefix in IAM_GRANTEE_PREFIXES:
        if normalized.startswith(prefix):
            principal_id = normalized[len(prefix) :]
            if not principal_id or any(ch.isspace() for ch in principal_id):
                raise ValueError(
                    f"Invalid IAM grantee '{value}'. Principal after '{prefix}' must be "
                    "non-empty and contain no whitespace."
                )
            return normalized
    allowed_list = ", ".join((*IAM_GRANTEE_PREFIXES, "allAuthenticatedUsers"))
    raise ValueError(
        f"Invalid IAM grantee '{value}'. Expected a BigQuery RLS principal format ({allowed_list})."
    )


def normalize_iam_grantee_key(value: str) -> str:
    """Returns a canonical comparison key for a BigQuery RLS IAM grantee string.

    Email and domain IAM prefixes (``user:``, ``group:``, ``serviceAccount:``, ``domain:``) are
    normalized to ``<prefix><id.lower()>``, while Workforce/Workload Identity subjects
    (``principal://``, ``principalSet://``) remain case-sensitive.
    """
    normalized = value.strip()
    for prefix in _CASE_INSENSITIVE_IAM_GRANTEE_PREFIXES:
        if normalized.startswith(prefix):
            return f"{prefix}{normalized[len(prefix) :].lower()}"
    return normalized


def validate_rls_policy_name(value: str) -> str:
    """Validates a BigQuery Row Access Policy name and rejects framework-reserved names."""
    normalized = value.strip()
    if not RLS_POLICY_NAME_RE.match(normalized):
        raise ValueError(
            f"Invalid Row Access Policy name '{value}'. Must be 1-256 characters starting with a "
            "letter or underscore and containing only letters, digits, and underscores."
        )
    if normalized.lower() in RESERVED_RLS_POLICY_NAMES:
        raise ValueError(
            f"Row Access Policy name '{normalized}' is reserved for Cortex internal pipeline "
            "service account bypass management."
        )
    return normalized


def validate_column_identifier(value: str, context: str = "column identifier") -> str:
    """Validates a BigQuery column identifier."""
    normalized = value.strip()
    if not COLUMN_IDENTIFIER_RE.match(normalized):
        raise ValueError(
            f"Invalid {context} '{value}'. Must start with a letter or underscore and contain "
            "only letters, digits, and underscores (max 300 characters)."
        )
    return normalized


def _validate_unique_strings(
    values: list[str],
    field_label: str,
    *,
    case_insensitive: bool = False,
    key_fn: Callable[[str], str] | None = None,
) -> list[str]:
    """Ensures a list of strings contains no duplicate entries."""
    seen: set[str] = set()
    duplicates: list[str] = []
    for item in values:
        key = key_fn(item) if key_fn is not None else (item.lower() if case_insensitive else item)
        if key in seen and item not in duplicates:
            duplicates.append(item)
        seen.add(key)
    if duplicates:
        dup_str = ", ".join(duplicates)
        raise ValueError(f"Duplicate entries in '{field_label}': {dup_str}.")
    return values


class ColumnTagRule(StrictCamelBaseModel):
    """Tier 2 pattern-based Column-Level Security (CLS) tagging rule."""

    policy_tag: StrippedNonEmptyString
    enabled: bool = True
    allow_table_override: bool = False
    match_exact: list[str] = pydantic.Field(default_factory=list)
    match_suffix: list[StrippedNonEmptyString] = pydantic.Field(default_factory=list)

    @pydantic.field_validator("policy_tag")
    @classmethod
    def validate_policy_tag_field(cls, value: str) -> str:
        """Validates policyTag as an alias identifier or full Policy Tag resource URI."""
        return validate_policy_tag_reference(value)

    @pydantic.field_validator("match_exact")
    @classmethod
    def validate_match_exact_columns(cls, value: list[str]) -> list[str]:
        """Validates exact column names and rejects case-insensitive duplicates."""
        validated = [validate_column_identifier(col, "matchExact column") for col in value]
        return _validate_unique_strings(validated, "matchExact", case_insensitive=True)

    @pydantic.field_validator("match_suffix")
    @classmethod
    def validate_match_suffix_patterns(cls, value: list[str]) -> list[str]:
        """Rejects case-insensitive duplicate column suffix patterns."""
        return _validate_unique_strings(value, "matchSuffix", case_insensitive=True)

    @pydantic.model_validator(mode="after")
    def validate_matching_selectors_present(self) -> "ColumnTagRule":
        """Requires at least one exact column match or suffix selector."""
        if not self.match_exact and not self.match_suffix:
            raise ValueError(
                "ColumnTagRule must specify at least one column selector in 'matchExact' "
                "or 'matchSuffix'."
            )
        return self


class MandatoryRowFilter(StrictCamelBaseModel):
    """Tier 2 baseline Row-Level Security (RLS) filter applied across matching domain tables."""

    name: StrippedNonEmptyString
    enabled: bool = True
    allow_table_override: bool = False
    filter_predicate: OptionalStrippedString = None
    apply_if_columns_exist: list[str] = pydantic.Field(default_factory=list)
    default_grantees: list[StrippedNonEmptyString] = pydantic.Field(default_factory=list)

    @pydantic.field_validator("name")
    @classmethod
    def validate_name_field(cls, value: str) -> str:
        """Validates the mandatory row filter policy name."""
        return validate_rls_policy_name(value)

    @pydantic.field_validator("apply_if_columns_exist")
    @classmethod
    def validate_required_columns(cls, value: list[str]) -> list[str]:
        """Validates column identifiers in applyIfColumnsExist and rejects duplicates."""
        validated = [validate_column_identifier(col, "applyIfColumnsExist column") for col in value]
        return _validate_unique_strings(validated, "applyIfColumnsExist", case_insensitive=True)

    @pydantic.field_validator("default_grantees")
    @classmethod
    def validate_default_grantees_list(cls, value: list[str]) -> list[str]:
        """Validates IAM principal formats and rejects duplicate grantees in defaultGrantees."""
        validated = [validate_iam_grantee(grantee) for grantee in value]
        return _validate_unique_strings(
            validated, "defaultGrantees", key_fn=normalize_iam_grantee_key
        )

    @pydantic.model_validator(mode="after")
    def validate_filter_requirements(self) -> "MandatoryRowFilter":
        """Requires applyIfColumnsExist always, plus predicate and grantees when enabled."""
        if not self.apply_if_columns_exist:
            raise ValueError(
                f"MandatoryRowFilter '{self.name}' must specify at least one column in "
                "'applyIfColumnsExist'."
            )
        if self.enabled:
            if not self.filter_predicate:
                raise ValueError(
                    f"MandatoryRowFilter '{self.name}' must specify a non-empty "
                    "'filterPredicate' when enabled."
                )
            if not self.default_grantees:
                raise ValueError(
                    f"MandatoryRowFilter '{self.name}' must specify at least one grantee in "
                    "'defaultGrantees' when enabled."
                )
        return self


class DomainSecurityRule(StrictCamelBaseModel):
    """Tier 2 module/domain security rule scoping CLS column tags and baseline RLS filters."""

    name: StrippedNonEmptyString
    enabled: bool = True
    module_paths: list[StrippedNonEmptyString] | None = None
    module_ids: list[StrippedNonEmptyString] | None = None
    column_tags: list[ColumnTagRule] = pydantic.Field(default_factory=list)
    mandatory_row_filters: list[MandatoryRowFilter] = pydantic.Field(default_factory=list)

    @pydantic.field_validator("module_paths")
    @classmethod
    def validate_module_paths_list(cls, value: list[str] | None) -> list[str] | None:
        """Validates non-empty unique module path glob selectors when provided."""
        if value is None:
            return None
        if len(value) == 0:
            raise ValueError("modulePaths cannot be an empty list when specified.")
        return _validate_unique_strings(value, "modulePaths")

    @pydantic.field_validator("module_ids")
    @classmethod
    def validate_module_ids_list(cls, value: list[str] | None) -> list[str] | None:
        """Validates non-empty unique moduleId selectors when provided."""
        if value is None:
            return None
        if len(value) == 0:
            raise ValueError("moduleIds cannot be an empty list when specified.")
        return _validate_unique_strings(value, "moduleIds")

    @pydantic.model_validator(mode="after")
    def validate_targeting_and_unique_filters(self) -> "DomainSecurityRule":
        """Ensures module targeting is non-empty and mandatoryRowFilters names are unique."""
        if not self.module_paths and not self.module_ids:
            raise ValueError(
                f"DomainSecurityRule '{self.name}' must specify at least one of "
                "'modulePaths' or 'moduleIds'."
            )
        seen_filters: set[str] = set()
        for row_filter in self.mandatory_row_filters:
            lower_name = row_filter.name.lower()
            if lower_name in seen_filters:
                raise ValueError(
                    f"Duplicate mandatoryRowFilters name '{row_filter.name}' in domain rule "
                    f"'{self.name}'."
                )
            seen_filters.add(lower_name)
        return self


class GlobalSecurityConfig(StrictCamelBaseModel):
    """Tier 1 & Tier 2 workspace-level security configuration under `data.security`."""

    enabled: bool = True
    auto_grant_dataform_service_account: bool = True
    pipeline_service_account: OptionalStrippedString = None
    policy_tags: dict[str, str] = pydantic.Field(default_factory=dict)
    domain_rules: list[DomainSecurityRule] = pydantic.Field(default_factory=list)

    @pydantic.field_validator("pipeline_service_account")
    @classmethod
    def validate_pipeline_sa_email(cls, value: str | None) -> str | None:
        """Validates pipelineServiceAccount and strips an optional 'serviceAccount:' prefix."""
        if value is None:
            return None
        return normalize_service_account_email(value, field_name="pipelineServiceAccount")

    @pydantic.field_validator("policy_tags")
    @classmethod
    def validate_policy_tags_catalog(cls, value: dict[str, str]) -> dict[str, str]:
        """Validates policyTags alias keys and Google Cloud Policy Tag URI values."""
        validated: dict[str, str] = {}
        for alias, uri in value.items():
            norm_alias = alias.strip()
            if not norm_alias or norm_alias.startswith("projects/"):
                raise ValueError(
                    f"Invalid policyTags alias key '{alias}'. Alias keys must be non-empty and "
                    "cannot start with 'projects/'."
                )
            if norm_alias in validated:
                raise ValueError(f"Duplicate policyTags alias key '{norm_alias}'.")
            if not isinstance(uri, str):
                raise ValueError(f"Policy Tag URI for alias '{norm_alias}' must be a string.")
            validated[norm_alias] = validate_policy_tag_uri(uri)
        return validated

    @pydantic.model_validator(mode="after")
    def validate_unique_domain_rule_names(self) -> "GlobalSecurityConfig":
        """Rejects duplicate DomainSecurityRule names."""
        seen_names: set[str] = set()
        for rule in self.domain_rules:
            lower_name = rule.name.lower()
            if lower_name in seen_names:
                raise ValueError(f"Duplicate domainRules name '{rule.name}' under data.security.")
            seen_names.add(lower_name)
        return self

    @pydantic.model_validator(mode="after")
    def validate_domain_rule_policy_tag_aliases(self) -> "GlobalSecurityConfig":
        """Validates non-URI policyTag aliases on enabled domainRules against policyTags.

        Tier 3 ``TableSecurityConfig.columnTags`` live in module ``table_settings.yaml`` files
        and are validated against ``data.security.policyTags`` during security resolution.
        """
        if not self.enabled:
            return self
        for rule in self.domain_rules:
            if not rule.enabled:
                continue
            for idx, tag_rule in enumerate(rule.column_tags):
                if not tag_rule.enabled:
                    continue
                if (
                    not tag_rule.policy_tag.startswith("projects/")
                    and tag_rule.policy_tag not in self.policy_tags
                ):
                    raise ValueError(
                        f"Undefined policyTag alias '{tag_rule.policy_tag}' in "
                        f"domainRules['{rule.name}'].columnTags[{idx}] under data.security. "
                        "Declare it under 'data.security.policyTags' or use a full Policy Tag URI."
                    )
        return self


class ColumnTagOverride(StrictCamelBaseModel):
    """Tier 3 per-column CLS policy tag assignment or explicit null opt-out."""

    policy_tag: str | None

    @pydantic.field_validator("policy_tag", mode="before")
    @classmethod
    def reject_non_string_or_blank_policy_tag(cls, value: Any) -> Any:
        """Allows explicit None (tag clear) while rejecting blank strings."""
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("policyTag must be a string or null.")
        if not value.strip():
            raise ValueError(
                "policyTag cannot be an empty or whitespace-only string; use explicit null to "
                "clear a column policy tag."
            )
        return validate_policy_tag_reference(value)


class RowAccessPolicyConfig(StrictCamelBaseModel):
    """Tier 3 table-level BigQuery Row Access Policy definition."""

    name: StrippedNonEmptyString
    enabled: bool = True
    inherit_domain_filter: bool = True
    grantees: list[StrippedNonEmptyString] = pydantic.Field(default_factory=list)
    filter_predicate: OptionalStrippedString = None

    @pydantic.field_validator("name")
    @classmethod
    def validate_policy_name_field(cls, value: str) -> str:
        """Validates the BigQuery Row Access Policy name."""
        return validate_rls_policy_name(value)

    @pydantic.field_validator("grantees")
    @classmethod
    def validate_grantees_list(cls, value: list[str]) -> list[str]:
        """Validates IAM principal formats and rejects duplicate grantees."""
        validated = [validate_iam_grantee(grantee) for grantee in value]
        return _validate_unique_strings(validated, "grantees", key_fn=normalize_iam_grantee_key)

    @pydantic.model_validator(mode="after")
    def validate_enabled_policy_fields(self) -> "RowAccessPolicyConfig":
        """Requires non-empty grantees and filterPredicate when enabled."""
        if self.enabled:
            if not self.grantees:
                raise ValueError(
                    f"RowAccessPolicyConfig '{self.name}' must specify at least one IAM "
                    "principal in 'grantees' when enabled."
                )
            if not self.filter_predicate:
                raise ValueError(
                    f"RowAccessPolicyConfig '{self.name}' must specify a non-empty "
                    "'filterPredicate' when enabled."
                )
        return self


class TableSecurityConfig(StrictCamelBaseModel):
    """Tier 3 table-level security configuration for Foundation targets and Product tables."""

    enabled: bool = True
    column_tags: dict[str, ColumnTagOverride] = pydantic.Field(default_factory=dict)
    row_access_policies: list[RowAccessPolicyConfig] = pydantic.Field(default_factory=list)

    @pydantic.field_validator("column_tags")
    @classmethod
    def validate_column_tag_keys(
        cls, value: dict[str, ColumnTagOverride]
    ) -> dict[str, ColumnTagOverride]:
        """Validates all columnTags keys as unique (case-insensitive) BigQuery identifiers."""
        validated: dict[str, ColumnTagOverride] = {}
        seen_lower: set[str] = set()
        for col_name, override in value.items():
            norm_col = validate_column_identifier(col_name, "columnTags key")
            lower_col = norm_col.lower()
            if lower_col in seen_lower:
                raise ValueError(f"Duplicate columnTags column key '{norm_col}'.")
            seen_lower.add(lower_col)
            validated[norm_col] = override
        return validated

    @pydantic.model_validator(mode="after")
    def validate_unique_policy_names(self) -> "TableSecurityConfig":
        """Rejects duplicate Row Access Policy names on the same table."""
        seen_names: set[str] = set()
        for policy in self.row_access_policies:
            lower_name = policy.name.lower()
            if lower_name in seen_names:
                raise ValueError(
                    f"Duplicate rowAccessPolicies name '{policy.name}' on the same table."
                )
            seen_names.add(lower_name)
        return self

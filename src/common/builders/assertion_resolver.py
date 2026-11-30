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

"""Assertion resolution and template rendering helper for Cortex Dataform builders."""

import dataclasses
import pathlib
import re
from collections.abc import Iterator, Mapping, Sequence
from typing import Any

from common.errors import CortexConfigError
from common.schemas.assertion_schema import (
    MAX_ASSERTION_NAME_LENGTH,
    CustomRuleConfig,
    StandardRuleConfig,
    TableAssertionsConfig,
)
from common.schemas.config_schema import DataConfig
from common.schemas.enums import ConfigModuleCategory, ParityConversion, StandardRuleType
from common.schemas.errors import (
    AssertionErrorCode,
    raise_assertion_error,
)
from common.services.sql_rewriter import strip_sql_comments
from common.utils.deprecation import warn_deprecated

# Matches ${param_name} or {{ param_name }} identifiers,
# intentionally excluding function calls with parentheses like ${self()} or ${ref(...)}.
_PARAM_PATTERN = re.compile(
    r"\$\{([a-zA-Z_][a-zA-Z0-9_]*)\}|\{\{\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*\}\}"
)
_IDENTIFIER_RE = re.compile(r"^[a-zA-Z0-9_]+$")


@dataclasses.dataclass(frozen=True)
class SeverityPolicy:
    """The customer-defined assertion severity vocabulary and its default."""

    vocabulary: tuple[str, ...] = ()
    default: str | None = None

    @property
    def configured(self) -> bool:
        return bool(self.vocabulary)

    @classmethod
    def from_data_config(cls, data_config: DataConfig) -> "SeverityPolicy":
        """Builds a policy from the 'data' block of the global config."""
        if not data_config.assertion_severities:
            return cls()
        return cls(
            vocabulary=tuple(data_config.assertion_severities),
            default=data_config.default_assertion_severity,
        )

    def resolve(self, severity: str | None, rule_name: str, table_name: str) -> str | None:
        """Validates a rule's severity against the vocabulary and applies the default."""
        if not self.configured:
            if severity:
                raise CortexConfigError(
                    f"Assertion rule '{rule_name}' on table '{table_name}' declares "
                    f"severity '{severity}', but no severity vocabulary is configured.",
                    hint=(
                        "Set 'data.assertion_severities' and 'data.default_assertion_severity' "
                        "in your config, or remove 'severity' from the rule."
                    ),
                )
            return None

        resolved = severity or self.default
        if resolved not in self.vocabulary:
            raise CortexConfigError(
                f"Assertion rule '{rule_name}' on table '{table_name}' declares severity "
                f"'{resolved}', which is not in the configured vocabulary "
                f"{list(self.vocabulary)}.",
                hint=(
                    "Use one of the configured severities, or add this value to "
                    "'data.assertion_severities'."
                ),
            )
        return resolved


def escape_sql_string_literal(value: str) -> str:
    """Escapes a value for embedding inside a single-quoted BigQuery string literal."""
    return value.replace("\\", "\\\\").replace("'", "\\'").replace("\n", "\\n").replace("\r", "\\r")


def substitute_template_params(
    sql_text: str,
    params: Mapping[str, Any],
    rule_name: str,
    template_file: str,
) -> str:
    """Substitutes parameter placeholders in a SQL assertion template."""
    placeholders: set[str] = set()
    for match in _PARAM_PATTERN.finditer(sql_text):
        var_name = match.group(1) or match.group(2)
        if var_name:
            placeholders.add(var_name)

    missing_vars = placeholders - set(params.keys())
    if missing_vars:
        sorted_missing = sorted(missing_vars)
        raise CortexConfigError(
            f"Missing required parameter(s) {sorted_missing} for custom assertion rule "
            f"'{rule_name}' in template file '{template_file}'.",
            hint=f"Provide values for {sorted_missing} under 'params' in table_settings.yaml.",
        )

    def _format_value(val: Any) -> str:
        if isinstance(val, bool):
            return "TRUE" if val else "FALSE"
        if isinstance(val, (list, tuple)):
            return ", ".join(
                f"'{escape_sql_string_literal(item)}'" if isinstance(item, str) else str(item)
                for item in val
            )
        return str(val)

    def _replace_match(match: re.Match[str]) -> str:
        var_name = match.group(1) or match.group(2)
        if var_name and var_name in params:
            val = params[var_name]
            start, end = match.start(), match.end()
            before_char = sql_text[start - 1] if start > 0 else ""
            after_char = sql_text[end] if end < len(sql_text) else ""
            is_single_quoted = before_char == "'" and after_char == "'"
            is_double_quoted = before_char == '"' and after_char == '"'
            is_backticked = before_char == "`" and after_char == "`"
            if (
                (is_backticked or is_double_quoted)
                and isinstance(val, str)
                and not _IDENTIFIER_RE.match(val)
            ):
                raise CortexConfigError(
                    f"Invalid SQL identifier parameter '{var_name}' value '{val}' for custom "
                    f"assertion rule '{rule_name}' in template file '{template_file}'.",
                    hint=(
                        "Backticked or double-quoted identifier parameters must contain only "
                        "alphanumeric characters and underscores."
                    ),
                )
            if is_single_quoted and isinstance(val, str):
                return escape_sql_string_literal(val)
            return _format_value(val)
        return match.group(0)

    return _PARAM_PATTERN.sub(_replace_match, sql_text)


def _normalize_search_dirs(
    search_dirs: Sequence[pathlib.Path] | pathlib.Path | None,
) -> list[pathlib.Path]:
    if search_dirs is None:
        return [pathlib.Path.cwd()]
    if isinstance(search_dirs, pathlib.Path):
        return [search_dirs]
    return [d for d in search_dirs if d is not None]


def build_assertion_search_dirs(
    annotations_dir: pathlib.Path,
    table_settings_file: pathlib.Path | None = None,
    base_dir: pathlib.Path | None = None,
    *,
    config_dir: pathlib.Path | None = None,
    shared_assertion_dirs: Sequence[pathlib.Path] = (),
    namespace_root: pathlib.Path | None = None,
    namespace_roots: Sequence[pathlib.Path] = (),
    warned_legacy_dirs: set[pathlib.Path] | None = None,
) -> list[pathlib.Path]:
    """Builds the ordered list of candidate search directories for assertion SQL templates.

    Resolution order (highest to lowest precedence):
    1. Leaf module directory (``<module>/``) and its ``assertions/`` subdirectory.
    2. Custom ``table_settings.yaml`` directory and its ``assertions/`` subdirectory.
    3. Legacy 7.x non-empty intermediate ``<ns>/<seg>/assertions/`` directories (deprecated).
    4. Active module's PEP-420 namespace root tiers ``<namespace_root>/assertions/``.
    5. Builder-declared ``shared_assertion_dirs`` (for example ``get_shared_assertion_dirs()``).
    6. Configuration directory ``config_dir`` and workspace ``base_dir``.
    """
    module_dir = annotations_dir.parent
    active_warned = warned_legacy_dirs if warned_legacy_dirs is not None else set()

    raw_dirs: list[pathlib.Path] = [
        module_dir,
        module_dir / "assertions",
    ]

    if table_settings_file is not None:
        raw_dirs.append(table_settings_file.parent)
        raw_dirs.append(table_settings_file.parent / "assertions")

    if namespace_root is not None:
        resolved_ns = namespace_root.resolve()
        resolved_mod = module_dir.resolve()
        current = resolved_mod.parent
        while resolved_ns in current.parents:
            cand_assertions = current / "assertions"
            if cand_assertions.is_dir() and any(f.is_file() for f in cand_assertions.rglob("*")):
                resolved_cand = cand_assertions.resolve()
                if resolved_cand not in active_warned:
                    warn_deprecated(
                        f"Intermediate assertions directory '{resolved_cand}' is deprecated; "
                        f"move shared SQL assertion templates to '{resolved_ns / 'assertions'}' "
                        f"or module-private checks to '{resolved_mod / 'assertions'}'.",
                        removal_version="8.0",
                    )
                    active_warned.add(resolved_cand)
                raw_dirs.append(cand_assertions)
            current = current.parent

    effective_ns_roots: tuple[pathlib.Path, ...] = (
        tuple(namespace_roots)
        if namespace_roots
        else ((namespace_root,) if namespace_root is not None else ())
    )
    for ns_r in effective_ns_roots:
        raw_dirs.append(ns_r / "assertions")

    raw_dirs.extend(shared_assertion_dirs)

    if config_dir is not None:
        raw_dirs.append(config_dir)

    if base_dir is not None:
        raw_dirs.append(base_dir)

    seen: set[pathlib.Path] = set()
    ordered: list[pathlib.Path] = []
    for d in raw_dirs:
        resolved_d = d.resolve()
        if resolved_d not in seen:
            seen.add(resolved_d)
            ordered.append(d)
    return ordered


def resolve_custom_rule(
    rule: CustomRuleConfig,
    module_id: str,
    table_name: str,
    search_dirs: Sequence[pathlib.Path] | pathlib.Path | None,
    severity_policy: "SeverityPolicy",
) -> dict[str, Any]:
    """Resolves a single custom assertion rule into a Dataform JS-compatible dictionary."""
    if rule.template_file:
        template_file_path = pathlib.Path(rule.template_file)
        if template_file_path.is_absolute():
            candidate_paths = [template_file_path]
        else:
            dirs = _normalize_search_dirs(search_dirs)
            candidate_paths = [d / template_file_path for d in dirs]

        resolved_path = next((p for p in candidate_paths if p.is_file()), None)

        if not resolved_path:
            searched_str = "\n".join(f"  - {p}" for p in candidate_paths)
            raise CortexConfigError(
                f"Custom assertion template file '{rule.template_file}' for table '{table_name}' "
                f"was not found. Searched candidate paths:\n{searched_str}",
                hint=(
                    "Ensure the template file exists at one of the searched locations or update "
                    "'templateFile' in table_settings.yaml."
                ),
            )

        try:
            sql_content = resolved_path.read_text(encoding="utf-8")
        except OSError as e:
            raise CortexConfigError(
                f"Failed to read custom assertion template file at '{resolved_path}': {e}",
            ) from e

        sql_expression = substitute_template_params(
            sql_text=sql_content,
            params=rule.params,
            rule_name=rule.name,
            template_file=rule.template_file,
        )
    else:
        sql_expression = rule.sql_expression or ""

    resolved: dict[str, Any] = {
        "name": rule.name,
        "assertionName": get_assertion_action_name(module_id, table_name, rule.resolved_name),
        "sqlExpression": sql_expression,
        "blocking": rule.blocking,
    }
    severity = severity_policy.resolve(rule.severity, rule.resolved_name, table_name)
    if severity is not None:
        resolved["severity"] = severity
    if rule.tags:
        resolved["tags"] = rule.tags

    return resolved


def resolve_standard_rule(
    rule: StandardRuleConfig,
    module_id: str,
    table_name: str,
    severity_policy: "SeverityPolicy",
) -> dict[str, Any]:
    """Serializes a standard rule to a Dataform JS-compatible dictionary with camelCase keys."""
    resolved = rule.model_dump(by_alias=True, exclude_none=True, exclude={"enabled"})
    resolved["assertionName"] = get_assertion_action_name(module_id, table_name, rule.resolved_name)
    severity = severity_policy.resolve(rule.severity, rule.resolved_name, table_name)
    if severity is not None:
        resolved["severity"] = severity
    return resolved


def resolve_table_assertions(
    assertions_config: TableAssertionsConfig | None,
    module_id: str,
    table_name: str,
    search_dirs: Sequence[pathlib.Path] | pathlib.Path | None,
    severity_policy: "SeverityPolicy",
    *,
    assertions_enabled: bool = True,
) -> dict[str, Any] | None:
    """Resolves table assertions into a Dataform JS-compatible configuration dictionary."""
    if assertions_config is None:
        return None

    all_standard_rules = [
        resolve_standard_rule(rule, module_id, table_name, severity_policy)
        for rule in assertions_config.standard_rules
    ]
    all_custom_rules = [
        resolve_custom_rule(rule, module_id, table_name, search_dirs, severity_policy)
        for rule in assertions_config.custom_rules
    ]

    if not assertions_config.enabled or not assertions_enabled:
        return {"enabled": False}

    standard_rules = [
        resolved
        for rule, resolved in zip(assertions_config.standard_rules, all_standard_rules, strict=True)
        if rule.enabled
    ]
    custom_rules = [
        resolved
        for rule, resolved in zip(assertions_config.custom_rules, all_custom_rules, strict=True)
        if rule.enabled
    ]

    result: dict[str, Any] = {
        "enabled": assertions_config.enabled,
        "standardRules": standard_rules,
        "customRules": custom_rules,
    }

    if assertions_config.lookback_days is not None:
        result["lookbackDays"] = assertions_config.lookback_days

    return result


def blocking_assertion_names(resolved_assertions: Mapping[str, Any] | None) -> list[str]:
    """Returns the action names of the rules with ``blocking: true`` in a resolved config."""
    if not resolved_assertions or not resolved_assertions.get("enabled", True):
        return []
    names: list[str] = []
    for key in ("standardRules", "customRules"):
        for rule in resolved_assertions.get(key, []):
            if rule.get("blocking") and rule.get("enabled", True):
                names.append(rule["assertionName"])
    return names


@dataclasses.dataclass(frozen=True)
class BlockingAssertions:
    """The blocking assertion names of one table, as written to ``includes/config.js``."""

    category: ConfigModuleCategory
    module_id: str
    table_name: str
    assertion_names: tuple[str, ...]

    def to_json(self) -> dict[str, Any]:
        """Returns the record with the camelCase keys blocking_assertions.js reads."""
        return {
            "category": self.category.value,
            "moduleId": self.module_id,
            "tableName": self.table_name,
            "assertionNames": list(self.assertion_names),
        }


def record_blocking_assertions(
    records: list[BlockingAssertions] | None,
    category: ConfigModuleCategory,
    module_id: str,
    table_name: str,
    resolved_assertions: Mapping[str, Any] | None,
) -> None:
    """Appends a BlockingAssertions record for the table if it has blocking rules."""
    if not isinstance(category, ConfigModuleCategory):
        raise ValueError(
            f"Unknown module category {category!r}; expected one of "
            f"{tuple(c.value for c in ConfigModuleCategory)}."
        )
    if records is None:
        return
    names = blocking_assertion_names(resolved_assertions)
    if names:
        records.append(BlockingAssertions(category, module_id, table_name, tuple(names)))


def get_assertion_action_name(module_id: str, table_name: str, rule_name: str) -> str:
    """Returns the standardized Dataform assertion action name."""
    action_name = re.sub(r"[^a-zA-Z0-9_]", "_", f"{module_id}_{table_name}_assert_{rule_name}")
    if len(action_name) > MAX_ASSERTION_NAME_LENGTH:
        raise_assertion_error(
            AssertionErrorCode.ASSERTION_NAME_TOO_LONG,
            name=action_name,
            length=len(action_name),
            limit=MAX_ASSERTION_NAME_LENGTH,
        )
    return action_name


# Matches the table-name string literal (final argument) of ref(...) or ctx.ref(...) calls.
_REF_TABLE_PATTERN = re.compile(
    r"\b(?:ctx\.)?ref\(\s*(?:[^()]*?,\s*)?[\"']([a-zA-Z0-9_.-]+)[\"']\s*\)",
    re.DOTALL,
)


def extract_referenced_tables(content: str) -> list[str]:
    """Extracts upstream table names referenced via ref(...) or ctx.ref(...) in SQL/JS text."""
    if not content:
        return []
    cleaned = strip_sql_comments(content)
    seen: set[str] = set()
    tables: list[str] = []
    for match in _REF_TABLE_PATTERN.finditer(cleaned):
        table_name = match.group(1)
        if table_name and table_name not in seen:
            seen.add(table_name)
            tables.append(table_name)
    return tables


def _parity_conversion_tables(conversion_name: str) -> tuple[str, ...]:
    """Resolves auxiliary lookup table names required by a parity conversion identifier."""
    conv_lower = conversion_name.lower()
    for member in ParityConversion:
        if member.value == conv_lower:
            return member.required_tables
    return ()


def _iter_assertion_table_refs(
    resolved_assertions: Mapping[str, Any],
) -> Iterator[str]:
    """Yields raw referenced table names across enabled resolved assertions."""
    parent_ref_rule_types = {StandardRuleType.FOREIGN_KEY, StandardRuleType.CROSS_LAYER_PARITY}
    parent_ref_rules = [
        *(
            r
            for r in resolved_assertions.get("standardRules", [])
            if isinstance(r, dict) and str(r.get("ruleType", "")).lower() in parent_ref_rule_types
        ),
        *resolved_assertions.get("foreignKey", []),
    ]
    for rule in parent_ref_rules:
        if not isinstance(rule, dict):
            continue
        parent_table = str(rule.get("parentTable", "")).strip()
        if parent_table:
            yield parent_table
        if str(rule.get("ruleType", "")).lower() == StandardRuleType.CROSS_LAYER_PARITY:
            for metric in rule.get("metrics", []):
                if isinstance(metric, dict):
                    conv_val = str(metric.get("conversion", "")).strip()
                    if conv_val:
                        yield from _parity_conversion_tables(conv_val)

    for custom_rule in resolved_assertions.get("customRules", []):
        if not isinstance(custom_rule, dict):
            continue
        sql_expr = str(custom_rule.get("sqlExpression", ""))
        yield from extract_referenced_tables(sql_expr)


def collect_assertion_referenced_tables(
    resolved_assertions: Mapping[str, Any] | None,
) -> list[str]:
    """Returns deduplicated lowercase table names referenced by enabled resolved assertions."""
    if not resolved_assertions or resolved_assertions.get("enabled") is False:
        return []

    seen: set[str] = set()
    referenced_tables: list[str] = []
    for raw_name in _iter_assertion_table_refs(resolved_assertions):
        normalized = str(raw_name).strip().split(".")[-1].lower()
        if normalized and normalized not in seen:
            seen.add(normalized)
            referenced_tables.append(normalized)
    return referenced_tables


def extract_assertion_table_references(
    assertions_config: TableAssertionsConfig | None,
    *,
    search_dirs: Sequence[pathlib.Path] = (),
    unqualified_only: bool = False,
) -> list[str]:
    """Offline helper extracting referenced table names directly from ``TableAssertionsConfig``.

    Used by ``WorkspaceResolver`` Pass 2 and ``FoundationBuilder.filter_required_tables``
    without needing ``SeverityPolicy`` validation.
    """
    if assertions_config is None or not assertions_config.enabled:
        return []

    raw_refs: list[str] = []
    for rule in assertions_config.standard_rules:
        if not rule.enabled:
            continue
        if rule.parent_table and (not unqualified_only or "." not in rule.parent_table):
            raw_refs.append(rule.parent_table)
        if rule.rule_type == StandardRuleType.CROSS_LAYER_PARITY:
            for metric in rule.metrics or []:
                raw_refs.extend(_parity_conversion_tables(metric.conversion.value))

    dirs = _normalize_search_dirs(search_dirs) if search_dirs else []
    for custom_rule in assertions_config.custom_rules:
        if not custom_rule.enabled:
            continue
        sql_text = custom_rule.sql_expression or ""
        if not sql_text and custom_rule.template_file:
            tpl_path = pathlib.Path(custom_rule.template_file)
            candidates = [tpl_path] if tpl_path.is_absolute() else [d / tpl_path for d in dirs]
            resolved = next((p for p in candidates if p.is_file()), None)
            if resolved is not None:
                try:
                    raw_tpl = resolved.read_text(encoding="utf-8")
                    try:
                        sql_text = substitute_template_params(
                            sql_text=raw_tpl,
                            params=custom_rule.params,
                            rule_name=custom_rule.name,
                            template_file=custom_rule.template_file,
                        )
                    except CortexConfigError:
                        sql_text = raw_tpl
                except OSError:
                    sql_text = ""
        for ref_tbl in extract_referenced_tables(sql_text):
            if not unqualified_only or "." not in ref_tbl:
                raw_refs.append(ref_tbl)

    seen: set[str] = set()
    result: list[str] = []
    for raw_name in raw_refs:
        normalized = str(raw_name).strip().split(".")[-1].lower()
        if normalized and normalized not in seen:
            seen.add(normalized)
            result.append(normalized)
    return result

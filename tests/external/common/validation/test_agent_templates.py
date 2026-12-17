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

"""Content validation tests for pre-built Conversational Analytics templates in src/agents/."""

from __future__ import annotations

import pathlib
import re
from typing import Any

import pytest
import sqlglot
import yaml
from sqlglot import exp
from sqlglot.optimizer.qualify_columns import qualify_columns
from sqlglot.optimizer.scope import traverse_scope

from common.schemas import annotation_schema, workspace_schema
from common.schemas.agent_settings_schema import (
    GOLDEN_QUERY_PLACEHOLDER_RE,
    AgentSettingsModel,
)
from common.services.config_loader import ConfigLoader
from common.services.conversational_analytics.context_builder import AgentContextBuilder
from common.services.conversational_analytics.validator import build_dry_run_query_parameters

EXPECTED_TEMPLATE_PATHS = (
    "src/agents/cortex/sap_sfdc/sales_performance_revenue_forecast/agent_settings.yaml",
    "src/agents/cortex/sap_bdc/inbound_logistics_risk/agent_settings.yaml",
    "src/agents/cortex/sap/financial_analysis/agent_settings.yaml",
)

_SNAKE_CASE_RE = re.compile(r"^[a-z0-9_]+(\.[a-z0-9]+)*$")
# Currency key columns exposed by the shipped agent templates. Collapsing one of
# these with ANY_VALUE/MAX/MIN/FIRST_VALUE/LAST_VALUE/ARRAY_AGG(... LIMIT 1) while aggregating
# amounts hides multi-currency rows. `test_currency_key_registry_matches_exposed_annotations`
# keeps this registry in sync with the annotations in both directions.
_CURRENCY_KEY_COLUMN_NAMES = frozenset(
    {
        "billing_currency_waers",
        "company_currency",
        "corporate_currency_code",
        "currency_iso_code",
        "currency_key_waers",
        "currency_of_sales_figure_uwaer",
        "currency_waers",
        "document_currency",
        "document_currency_waerk",
        "local_currency_hwaer",
        "target_currency",
        "transaction_currency_twaer",
    }
)
# SAP CUKY-style suffixes and Salesforce currency code columns. Every exposed annotated column
# matching this pattern must be registered in `_CURRENCY_KEY_COLUMN_NAMES`.
_CURRENCY_KEY_NAME_RE = re.compile(
    r"(?:^|_)(?:waers|waerk|hwaer|twaer|uwaer|stwae)$|(?:^|_)currency_(?:code|iso_code)$"
)
# Org-wide Salesforce corporate currency: the only currency column allowed in an ungrouped,
# measure-free scalar lookup such as `SELECT MAX(corporate_currency_code) AS ... FROM accounts`.
_SCALAR_LOOKUP_CURRENCY_COLUMNS = frozenset({"corporate_currency_code"})
_COLLAPSE_AGG_TYPES: tuple[type[exp.Expression], ...] = (
    exp.AnyValue,
    exp.Max,
    exp.Min,
    exp.FirstValue,
    exp.LastValue,
    exp.ArgMax,
    exp.ArgMin,
    exp.NthValue,
)
# Wrappers whose result is (a transformation of) their `this` argument.
_VALUE_PASSTHROUGH_TYPES: tuple[type[exp.Expression], ...] = (
    exp.Paren,
    exp.Cast,
    exp.TryCast,
    exp.Trim,
    exp.Upper,
    exp.Lower,
    exp.Nullif,
    # Represents both `HAVING MAX` (max=True) and `HAVING MIN` (max=False) in sqlglot.
    exp.HavingMax,
    exp.IgnoreNulls,
    exp.RespectNulls,
    exp.Limit,
    exp.Order,
    exp.Alias,
)


def _discover_agent_templates(repo_root: pathlib.Path) -> list[pathlib.Path]:
    agents_root = repo_root / "src" / "agents"
    assert agents_root.is_dir(), f"Missing src/agents directory at {agents_root}"
    discovered = sorted(agents_root.rglob("agent_settings.yaml"))
    discovered_rel = {str(p.relative_to(repo_root)) for p in discovered}
    for expected in EXPECTED_TEMPLATE_PATHS:
        assert expected in discovered_rel, f"Missing expected agent template: {expected}"
    return discovered


def _apply_sap_version_to_example_config(raw_cfg: dict[str, Any], sap_version: str) -> None:
    """Configures SAP foundation and version-specific product bindings for 's4' or 'ecc'."""
    modules = raw_cfg["data"]["modules"]
    for fnd in modules.get("foundations", []):
        if fnd.get("moduleId") == "erp":
            fnd.setdefault("moduleSettings", {})["sapVersion"] = sap_version

    if sap_version != "ecc":
        return

    for prod in modules.get("products", []):
        mod_id = prod.get("moduleId")
        deps = prod.setdefault("dependencyBindings", {})
        if mod_id in ("sap_general_ledger_items", "sap_inventory_and_special_stocks"):
            prod["enabled"] = True
        elif mod_id == "sap_universal_journal":
            prod["enabled"] = False
        elif mod_id == "sap_accounts_receivable_insights":
            deps.pop("sapAccountsReceivableS4", None)
            deps["sapAccountsReceivableEcc"] = "sap_accounts_receivable"
        elif mod_id == "sap_financial_statements":
            deps.pop("sapUniversalJournal", None)
            deps["sapAccountingDocuments"] = "sap_accounting_documents"
            deps["sapGeneralLedgerItems"] = "sap_general_ledger_items"


def _enable_required_products_and_catalogs(
    raw_cfg: dict[str, Any],
    discovered_settings: list[pathlib.Path],
) -> None:
    """Dynamically enables every product and transitive dependency required by templates."""
    modules = raw_cfg["data"]["modules"]
    products: list[dict[str, Any]] = modules.get("products", [])
    foundations: list[dict[str, Any]] = modules.get("foundations", [])
    catalogs: list[dict[str, Any]] = modules.get("catalogs", [])

    products_by_id: dict[str, dict[str, Any]] = {
        str(p["moduleId"]): p for p in products if p.get("moduleId")
    }
    foundations_by_id: dict[str, dict[str, Any]] = {
        str(f["moduleId"]): f for f in foundations if f.get("moduleId")
    }
    catalogs_by_id: dict[str, dict[str, Any]] = {str(c["id"]): c for c in catalogs if c.get("id")}

    # Index canonical module_name -> non-v6 product entries so canonical IDs resolve cleanly
    products_by_canonical_name: dict[str, list[dict[str, Any]]] = {}
    for prod in products:
        mod_path = str(prod.get("modulePath", ""))
        if mod_path.startswith("cortex_v6_compatibility."):
            continue
        canonical_name = mod_path.rsplit(".", 1)[-1]
        if canonical_name:
            products_by_canonical_name.setdefault(canonical_name, []).append(prod)

    queue: list[str] = []
    for settings_path in discovered_settings:
        raw_settings = yaml.safe_load(settings_path.read_text(encoding="utf-8")) or {}
        model = AgentSettingsModel.model_validate(raw_settings)
        for dp_ref in model.data_products:
            if dp_ref.id in products_by_id:
                queue.append(dp_ref.id)
            else:
                candidates = products_by_canonical_name.get(dp_ref.id, [])
                assert len(candidates) == 1, (
                    f"Could not uniquely resolve dataProduct '{dp_ref.id}' from "
                    f"{settings_path} in config.yaml.example (matches={candidates})."
                )
                queue.append(str(candidates[0]["moduleId"]))

    visited_products: set[str] = set()
    while queue:
        mod_id = queue.pop()
        if mod_id in visited_products:
            continue
        visited_products.add(mod_id)

        prod_entry = products_by_id.get(mod_id)
        if prod_entry is None:
            continue
        prod_entry["enabled"] = True

        for target_ref in (prod_entry.get("dependencyBindings") or {}).values():
            target_str = str(target_ref)
            base_id = target_str.split(".", 1)[0]
            if target_str in products_by_id:
                queue.append(target_str)
            elif base_id in foundations_by_id:
                foundations_by_id[base_id]["enabled"] = True
            elif base_id in catalogs_by_id:
                cat_entry = catalogs_by_id[base_id]
                cat_entry["enabled"] = True
                conn = cat_entry.setdefault("connectionSettings", {})
                if conn.get("projectId", "").startswith("YOUR_"):
                    conn["projectId"] = "test-catalog-proj"
                if conn.get("datasetId", "").startswith("YOUR_"):
                    conn["datasetId"] = f"test_{base_id}_ds"
                if "listingId" in conn and "DATA_PROVIDER_PROJECT" in str(conn["listingId"]):
                    conn.pop("listingId", None)


def _load_workspace_with_all_agent_templates(
    repo_root: pathlib.Path,
    *,
    sap_version: str = "s4",
) -> tuple[
    workspace_schema.ResolvedWorkspace,
    AgentContextBuilder,
    dict[str, pathlib.Path],
]:
    discovered_settings = _discover_agent_templates(repo_root)
    example_cfg_path = repo_root / "config" / "config.yaml.example"
    raw_cfg = yaml.safe_load(example_cfg_path.read_text(encoding="utf-8"))
    raw_cfg["buildEnvironment"]["buildProjectId"] = "test-build-proj"

    for ds in raw_cfg["data"]["datasets"]:
        ds["projectId"] = "test-data-proj"

    for target in raw_cfg.get("deployment", {}).get("targets", []):
        ts = target.get("targetSettings", {})
        if str(ts.get("repositoryProjectId", "")).startswith("YOUR_"):
            ts["repositoryProjectId"] = "test-build-proj"

    _apply_sap_version_to_example_config(raw_cfg, sap_version)
    _enable_required_products_and_catalogs(raw_cfg, discovered_settings)

    agent_entries: list[dict[str, Any]] = []
    settings_by_agent_id: dict[str, pathlib.Path] = {}
    for idx, settings_path in enumerate(discovered_settings):
        rel_path = settings_path.relative_to(repo_root)
        slug = re.sub(r"[^a-z0-9-]+", "-", settings_path.parent.name.lower()).strip("-")
        agent_id = f"cortex-tpl-{idx}-{slug}"[:63].rstrip("-")
        agent_entries.append(
            {
                "agentId": agent_id,
                "enabled": True,
                "contextVersion": "published",
                "agentSettings": str(pathlib.Path("..") / rel_path),
            }
        )
        settings_by_agent_id[agent_id] = settings_path

    raw_cfg["conversationalAnalytics"] = {
        "enabled": True,
        "location": "global",
        "agents": agent_entries,
    }

    workspace, errors = ConfigLoader.load_and_resolve_dict(
        raw_cfg,
        config_dir=example_cfg_path.parent,
        check_online_catalogs=False,
    )
    assert not errors, (
        f"Pre-built agent templates failed ConfigLoader validation for sapVersion={sap_version}: "
        f"{errors}"
    )
    assert workspace is not None
    return workspace, AgentContextBuilder(workspace=workspace), settings_by_agent_id


def _annotation_to_sqlglot_columns(
    annotation: annotation_schema.TableAnnotation,
) -> dict[str, str]:
    """Builds a top-level column map (plus nested struct types) for sqlglot qualify_columns."""
    cols: dict[str, str] = {}
    for field in annotation.fields:
        if not field.name:
            continue
        top_name = field.name.split(".", 1)[0]
        if field.fields:
            sub_defs = ", ".join(f"{sf.name} STRING" for sf in field.fields if sf.name)
            cols[top_name] = f"ARRAY<STRUCT<{sub_defs}>>" if sub_defs else "JSON"
        else:
            cols.setdefault(top_name, "STRING")
    return cols


def _extract_query_parameters_from_ast(ast: Any) -> set[str]:
    """Extracts BigQuery @parameter names from a parsed sqlglot AST."""
    params: set[str] = set()
    for node in ast.find_all(exp.Parameter):
        inner = node.this
        name = inner.name if hasattr(inner, "name") else str(inner)
        if name:
            params.add(name)
    for ph in ast.find_all(exp.Placeholder):
        if ph.name:
            params.add(ph.name)
    return params


def _value_leaf_columns(node: exp.Expr | None) -> list[exp.Column]:
    """Returns the columns whose values can flow into `node`'s result.

    Walks value-preserving wrappers (COALESCE/IFNULL, CAST, TRIM, UPPER/LOWER, NULLIF, parens,
    `x HAVING MAX y`, `ARRAY_AGG(x ORDER BY ... LIMIT 1)`) and the value branches of IF/CASE. Filter
    conditions such as `IF(currency = 'USD', order_date, NULL)` do not contribute.
    """
    if node is None:
        return []
    if isinstance(node, exp.Column):
        return [node]
    if isinstance(node, _VALUE_PASSTHROUGH_TYPES):
        return _value_leaf_columns(node.this)
    if isinstance(node, exp.PropertyEQ):
        return _value_leaf_columns(node.expression)
    if isinstance(node, (exp.Struct, exp.Tuple, exp.Concat)):
        leaves: list[exp.Column] = []
        for arg in node.expressions:
            leaves.extend(_value_leaf_columns(arg))
        return leaves
    if isinstance(node, exp.Coalesce):
        leaves = _value_leaf_columns(node.this)
        for arg in node.expressions:
            leaves.extend(_value_leaf_columns(arg))
        return leaves
    if isinstance(node, exp.If):
        return _value_leaf_columns(node.args.get("true")) + _value_leaf_columns(
            node.args.get("false")
        )
    if isinstance(node, exp.Case):
        leaves = []
        for branch in node.args.get("ifs") or []:
            leaves.extend(_value_leaf_columns(branch.args.get("true")))
        leaves.extend(_value_leaf_columns(node.args.get("default")))
        return leaves
    if isinstance(node, exp.Distinct):
        leaves = []
        for arg in node.expressions:
            leaves.extend(_value_leaf_columns(arg))
        return leaves
    return []


def _is_single_or_unknown_limit(node: exp.Expr | None) -> bool:
    """True when `node` is a `LIMIT` that is not a literal integer > 1 (fails closed)."""
    if not isinstance(node, exp.Limit):
        return False
    limit_expr = node.expression
    while isinstance(limit_expr, exp.Paren):
        limit_expr = limit_expr.this
    if isinstance(limit_expr, exp.Literal) and not limit_expr.is_string:
        try:
            return int(limit_expr.this) <= 1
        except ValueError:
            return True
    return True


def _is_collapse_aggregate(node: exp.Expr) -> bool:
    """True for aggregates that keep one arbitrary/extreme value of their argument per group."""
    if isinstance(node, _COLLAPSE_AGG_TYPES):
        return True
    if isinstance(node, exp.GroupConcat):
        return _is_single_or_unknown_limit(node.this)
    if isinstance(node, exp.ArrayAgg):
        # ARRAY_AGG(x LIMIT 1), ARRAY_AGG(x LIMIT @n), or subscripted/ARRAY_FIRST/ARRAY_LAST
        # extracts a single value.
        if _is_single_or_unknown_limit(node.this):
            return True
        parent = node.parent
        while isinstance(parent, (exp.Paren, exp.IgnoreNulls, exp.RespectNulls)):
            parent = parent.parent
        return isinstance(parent, (exp.Bracket, exp.ArrayFirst, exp.ArrayLast))
    return False


def _currency_alias_lineage(ast: exp.Expr, currency_columns: frozenset[str]) -> set[str]:
    """Extends the currency column names with CTE/subquery aliases that carry a currency value."""
    names = {name.lower() for name in currency_columns}
    changed = True
    while changed:
        changed = False
        for alias in ast.find_all(exp.Alias):
            alias_name = (alias.alias or "").lower()
            if not alias_name or alias_name in names:
                continue
            if any(col.name.lower() in names for col in _value_leaf_columns(alias.this)):
                names.add(alias_name)
                changed = True
    return names


def _currency_array_alias_lineage(ast: exp.Expr, currency_names: set[str]) -> set[str]:
    """Tracks CTE/subquery aliases produced by `ARRAY_AGG` over a currency key column."""
    array_aliases: set[str] = set()
    changed = True
    while changed:
        changed = False
        for alias in ast.find_all(exp.Alias):
            alias_name = (alias.alias or "").lower()
            if not alias_name or alias_name in array_aliases:
                continue
            expr = alias.this
            while isinstance(expr, (exp.Paren, exp.IgnoreNulls, exp.RespectNulls)):
                expr = expr.this
            if isinstance(expr, exp.ArrayAgg):
                if any(
                    col.name.lower() in currency_names for col in _value_leaf_columns(expr.this)
                ):
                    array_aliases.add(alias_name)
                    changed = True
            elif any(col.name.lower() in array_aliases for col in _value_leaf_columns(expr)):
                array_aliases.add(alias_name)
                changed = True
    return array_aliases


def _is_scalar_corporate_currency_lookup(agg_node: exp.Expr, leaf_names: set[str]) -> bool:
    """True for an ungrouped, measure-free 1-row lookup of the org-wide corporate currency.

    Example: `SELECT MAX(corporate_currency_code) AS corporate_currency_code FROM accounts
    WHERE corporate_currency_code IS NOT NULL AND NOT COALESCE(is_deleted, FALSE)`.
    """
    if not leaf_names or not leaf_names <= _SCALAR_LOOKUP_CURRENCY_COLUMNS:
        return False
    if agg_node.find_ancestor(exp.Window) is not None:
        return False
    select = agg_node.find_ancestor(exp.Select)
    if select is None or select.args.get("group") is not None:
        return False
    for clause_name in ("having", "order"):
        clause = select.args.get(clause_name)
        if clause is not None and clause.find(exp.AggFunc) is not None:
            return False
    for projection in select.expressions:
        value = projection.this if isinstance(projection, exp.Alias) else projection
        if not _is_collapse_aggregate(value):
            return False
        names = {col.name.lower() for col in _value_leaf_columns(value.this)}
        all_cols = {col.name.lower() for col in value.find_all(exp.Column)}
        if not names or not all_cols <= _SCALAR_LOOKUP_CURRENCY_COLUMNS:
            return False
    return True


def _find_currency_collapse_violations(
    ast: exp.Expr, currency_columns: frozenset[str]
) -> list[str]:
    """Lists aggregates that collapse a currency key column (or its CTE alias) to one value."""
    names = _currency_alias_lineage(ast, currency_columns)
    array_aliases = _currency_array_alias_lineage(ast, names)
    violations: list[str] = []
    for node in ast.walk():
        if _is_collapse_aggregate(node):
            leaf_names = {col.name.lower() for col in _value_leaf_columns(node.this)} & names
            if not leaf_names or _is_scalar_corporate_currency_lookup(node, leaf_names):
                continue
            violations.append(f"`{node.sql(dialect='bigquery')}` ({', '.join(sorted(leaf_names))})")
        elif isinstance(node, (exp.Bracket, exp.ArrayFirst, exp.ArrayLast)):
            target_cols = {col.name.lower() for col in _value_leaf_columns(node.this)}
            matched = target_cols & array_aliases
            if matched:
                violations.append(
                    f"`{node.sql(dialect='bigquery')}` ({', '.join(sorted(matched))})"
                )
    return violations


def _validate_golden_sql_ast_and_schema(
    *,
    agent_id: str,
    gq_index: int,
    sql_text: str,
    declared_param_names: set[str],
    exposed_tables: set[tuple[str, str, str]],
    annotated_columns_by_fqn: dict[tuple[str, str, str], set[str]],
    sqlglot_schema: dict[str, Any],
    currency_columns: frozenset[str] = _CURRENCY_KEY_COLUMN_NAMES,
) -> None:
    """Validates BigQuery SQL syntax, @param parity, exposed tables, and base-table columns."""
    try:
        ast = sqlglot.parse_one(sql_text, read="bigquery")
    except sqlglot.errors.ParseError as exc:
        pytest.fail(f"Invalid BigQuery SQL syntax in {agent_id} golden query #{gq_index}: {exc}")

    ast_params = _extract_query_parameters_from_ast(ast)
    assert ast_params == declared_param_names, (
        f"Golden query #{gq_index} in '{agent_id}' has mismatched @parameters: "
        f"SQL uses {sorted(ast_params)}, YAML declares {sorted(declared_param_names)}."
    )

    # Forbid collapsing currency key columns into one value per group.
    violations = _find_currency_collapse_violations(ast, currency_columns)
    assert not violations, (
        f"Golden query #{gq_index} in '{agent_id}' collapses currency columns: "
        + "; ".join(violations)
        + ". Group by or filter the currency column directly instead."
    )

    # Verify all physical table references belong strictly to the agent's exposed includeTables
    cte_names = {cte.alias.lower() for cte in ast.find_all(exp.CTE) if cte.alias}
    physical_aliases_in_scope: list[tuple[Any, str, tuple[str, str, str]]] = []

    for scope in traverse_scope(ast):
        for alias_name, source in scope.sources.items():
            if not isinstance(source, exp.Table):
                continue
            if not source.db and not source.catalog and source.name.lower() in cte_names:
                continue
            fqn = (source.catalog, source.db, source.name)
            assert fqn in exposed_tables, (
                f"Golden query #{gq_index} in '{agent_id}' references table "
                f"`{source.catalog}.{source.db}.{source.name}`, which is not exposed in "
                f"dataProducts.includeTables ({sorted(exposed_tables)})."
            )
            physical_aliases_in_scope.append((scope, alias_name, fqn))

    # Qualify columns against the BigQuery annotation schema so unqualified single-table
    # column references are bound to their source alias, then check every base-table column.
    qualified_ast = qualify_columns(
        ast.copy(),
        schema=sqlglot_schema,
        dialect="bigquery",
        infer_schema=False,
        allow_partial_qualification=True,
    )
    for scope in traverse_scope(qualified_ast):
        alias_to_fqn: dict[str, tuple[str, str, str]] = {}
        has_non_base_source = False
        for alias_name, (_node, source) in scope.selected_sources.items():
            if isinstance(source, exp.Table) and (source.catalog or source.db):
                fqn = (source.catalog, source.db, source.name)
                if fqn in annotated_columns_by_fqn:
                    alias_to_fqn[alias_name] = fqn
                else:
                    has_non_base_source = True
            else:
                has_non_base_source = True

        select_aliases = {
            a.alias for a in scope.expression.expressions if isinstance(a, exp.Alias) and a.alias
        }

        for col in scope.columns:
            tbl_alias = col.table
            if not tbl_alias:
                if (
                    alias_to_fqn
                    and not has_non_base_source
                    and len(alias_to_fqn) == 1
                    and col.name not in select_aliases
                ):
                    sole_fqn = next(iter(alias_to_fqn.values()))
                    known_cols = annotated_columns_by_fqn[sole_fqn]
                    assert col.name in known_cols, (
                        f"Golden query #{gq_index} in '{agent_id}' references unknown unqualified "
                        f"column '{col.name}' on `{sole_fqn[0]}.{sole_fqn[1]}.{sole_fqn[2]}` "
                        f"(known columns: {sorted(known_cols)})."
                    )
                continue
            if tbl_alias not in alias_to_fqn:
                continue
            target_fqn = alias_to_fqn[tbl_alias]
            known_cols = annotated_columns_by_fqn[target_fqn]
            assert col.name in known_cols, (
                f"Golden query #{gq_index} in '{agent_id}' references unknown column "
                f"'{tbl_alias}.{col.name}' on `{target_fqn[0]}.{target_fqn[1]}.{target_fqn[2]}` "
                f"(known columns: {sorted(known_cols)})."
            )


def test_agent_templates_naming_and_pydantic_schema(repo_root: pathlib.Path) -> None:
    """Validates snake_case file/directory naming and strict Pydantic schema conformance."""
    agents_dir = repo_root / "src" / "agents"
    assert agents_dir.is_dir()

    naming_errors: list[str] = []
    for path in sorted(agents_dir.rglob("*")):
        if path.name.startswith(".") or "__" in path.name or path.parts[-2] == "__pycache__":
            continue
        if path.name == "README.md":
            continue
        if not _SNAKE_CASE_RE.match(path.name):
            rel = path.relative_to(repo_root)
            naming_errors.append(f"Invalid name '{path.name}' at '{rel}'. Must be snake_case.")
    assert not naming_errors, "Naming convention violations in src/agents/:\n" + "\n".join(
        naming_errors
    )

    for settings_path in _discover_agent_templates(repo_root):
        raw_data = yaml.safe_load(settings_path.read_text(encoding="utf-8")) or {}
        AgentSettingsModel.model_validate(raw_data)


@pytest.mark.parametrize("sap_version", ["ecc", "s4"])
def test_all_prebuilt_agent_templates_resolve_build_and_validate_sql_offline(
    repo_root: pathlib.Path,
    sap_version: str,
) -> None:
    """Validates DataAgent protobufs, annotations, relationships, and golden SQL ASTs."""
    workspace, builder, settings_by_agent_id = _load_workspace_with_all_agent_templates(
        repo_root,
        sap_version=sap_version,
    )
    assert len(workspace.agents) == len(settings_by_agent_id)

    for resolved_agent in workspace.agents:
        settings_path = settings_by_agent_id[resolved_agent.agent_id]
        readme_path = settings_path.parent / "README.md"
        assert readme_path.is_file(), f"Missing README.md in {settings_path.parent}"
        assert readme_path.read_text(encoding="utf-8").strip()

        data_agent = builder.build_data_agent(resolved_agent)
        assert data_agent.display_name
        assert 1 <= len(data_agent.description) <= 1024

        ctx = data_agent.data_analytics_agent.published_context
        sys_bytes = len(ctx.system_instruction.encode("utf-8"))
        assert 1 <= sys_bytes <= 250_000, (
            f"System instruction byte length out of bounds for {resolved_agent.agent_id}: "
            f"{sys_bytes}"
        )

        tbl_refs = list(ctx.datasource_references.bq.table_references)
        assert len(tbl_refs) >= 1
        for tbl_ref in tbl_refs:
            assert tbl_ref.schema.description, (
                f"Table '{tbl_ref.table_id}' in {resolved_agent.agent_id} ({sap_version}) "
                "is missing annotation description."
            )
            assert len(tbl_ref.schema.fields) >= 1, (
                f"Table '{tbl_ref.table_id}' in {resolved_agent.agent_id} ({sap_version}) "
                "has no annotated fields."
            )

        for term in ctx.glossary_terms:
            assert 1 <= len(term.display_name.encode("utf-8")) <= 256
            assert 1 <= len(term.description.encode("utf-8")) <= 5_000

        settings = resolved_agent.settings
        allowed_tables_by_product: dict[str, set[str]] = {}
        annotated_columns_by_product_table: dict[tuple[str, str], set[str]] = {}
        exposed_tables: set[tuple[str, str, str]] = set()
        annotated_columns_by_fqn: dict[tuple[str, str, str], set[str]] = {}
        sqlglot_schema: dict[str, Any] = {}

        for dp_ref in settings.data_products:
            prod = builder._resolve_product_module(dp_ref.id)
            default_tables = set(prod.get_enabled_tables(lowercase=False))
            resolved_tables = builder.resolve_product_tables(dp_ref)
            assert resolved_tables, f"No tables resolved for product '{dp_ref.id}'"

            for table_name in resolved_tables:
                assert table_name in default_tables, (
                    f"Agent '{resolved_agent.agent_id}' includes table '{table_name}' not enabled "
                    f"by default in '{dp_ref.id}' ({sap_version}: {sorted(default_tables)})."
                )
                annotation = prod.load_table_annotation(table_name)
                assert annotation is not None, (
                    f"Missing annotation YAML for '{dp_ref.id}.{table_name}' ({sap_version})"
                )
                col_names = {f.name.split(".", 1)[0] for f in annotation.fields if f.name}
                annotated_columns_by_product_table[(dp_ref.id, table_name)] = col_names

                fqn = (prod.target_dataset.project_id, prod.target_dataset.dataset_id, table_name)
                exposed_tables.add(fqn)
                annotated_columns_by_fqn[fqn] = col_names
                sqlglot_schema.setdefault(fqn[0], {}).setdefault(fqn[1], {})[fqn[2]] = (
                    _annotation_to_sqlglot_columns(annotation)
                )

            allowed_tables_by_product[dp_ref.id] = set(resolved_tables)

        for rel in settings.schema_relationships:
            for side_label, endpoint in (
                ("leftTable", rel.left_table),
                ("rightTable", rel.right_table),
            ):
                assert endpoint.data_product in allowed_tables_by_product, (
                    f"{side_label} product '{endpoint.data_product}' in "
                    f"'{resolved_agent.agent_id}' is not in dataProducts."
                )
                assert endpoint.table in allowed_tables_by_product[endpoint.data_product], (
                    f"{side_label} table '{endpoint.table}' in '{resolved_agent.agent_id}' "
                    f"is not exposed for product '{endpoint.data_product}'."
                )
                known_cols = annotated_columns_by_product_table[
                    (endpoint.data_product, endpoint.table)
                ]
                for col in endpoint.columns:
                    top_col = col.split(".", 1)[0]
                    assert top_col in known_cols, (
                        f"{side_label} column '{col}' on "
                        f"'{endpoint.data_product}.{endpoint.table}' "
                        f"in '{resolved_agent.agent_id}' ({sap_version}) does not exist in "
                        f"annotations: {sorted(known_cols)}"
                    )

        assert len(ctx.example_queries) >= 1
        exposed_currency_columns = _CURRENCY_KEY_COLUMN_NAMES | {
            col
            for cols in annotated_columns_by_fqn.values()
            for col in cols
            if _CURRENCY_KEY_NAME_RE.search(col)
        }
        for gq_idx, (ex_query, gq_cfg) in enumerate(
            zip(ctx.example_queries, settings.golden_queries, strict=True),
            start=1,
        ):
            assert 1 <= len(ex_query.natural_language_question.encode("utf-8")) <= 2_000
            sql_bytes = len(ex_query.sql_query.encode("utf-8"))
            assert 1 <= sql_bytes <= 50_000
            assert GOLDEN_QUERY_PLACEHOLDER_RE.search(ex_query.sql_query) is None, (
                f"Unrewritten placeholder in golden query #{gq_idx} for {resolved_agent.agent_id}"
            )
            dry_run_params = build_dry_run_query_parameters(gq_cfg.parameters)
            assert len(dry_run_params) == len(gq_cfg.parameters)

            _validate_golden_sql_ast_and_schema(
                agent_id=resolved_agent.agent_id,
                gq_index=gq_idx,
                sql_text=ex_query.sql_query,
                declared_param_names={p.name for p in gq_cfg.parameters},
                exposed_tables=exposed_tables,
                annotated_columns_by_fqn=annotated_columns_by_fqn,
                sqlglot_schema=sqlglot_schema,
                currency_columns=frozenset(exposed_currency_columns),
            )


@pytest.mark.parametrize("sap_version", ["ecc", "s4"])
def test_currency_key_registry_matches_exposed_annotations(
    repo_root: pathlib.Path,
    sap_version: str,
) -> None:
    """Keeps `_CURRENCY_KEY_COLUMN_NAMES` in sync with the agents' exposed table annotations."""
    workspace, builder, _ = _load_workspace_with_all_agent_templates(
        repo_root, sap_version=sap_version
    )
    exposed_columns: set[str] = set()
    for resolved_agent in workspace.agents:
        for dp_ref in resolved_agent.settings.data_products:
            prod = builder._resolve_product_module(dp_ref.id)
            for table_name in builder.resolve_product_tables(dp_ref):
                annotation = prod.load_table_annotation(table_name)
                assert annotation is not None
                exposed_columns.update(f.name.split(".", 1)[0] for f in annotation.fields if f.name)

    stale = sorted(_CURRENCY_KEY_COLUMN_NAMES - exposed_columns)
    assert not stale, f"Currency registry names not exposed by any agent table: {stale}"
    unregistered = sorted(
        col
        for col in exposed_columns
        if _CURRENCY_KEY_NAME_RE.search(col) and col not in _CURRENCY_KEY_COLUMN_NAMES
    )
    assert not unregistered, f"Exposed currency key columns missing from registry: {unregistered}"


def test_config_yaml_example_uncommented_ca_and_gemini_sections_validate_cleanly(
    repo_root: pathlib.Path,
    tmp_path: pathlib.Path,
) -> None:
    """Verifies uncommenting CA and Gemini sections in config.yaml.example validates cleanly.

    Also verifies section ordering, Gemini naming (without Enterprise/platform), template parity,
    and that every referenced agentSettings file (including disabled templates) exists on disk.
    """
    example_path = repo_root / "config" / "config.yaml.example"
    example_text = example_path.read_text(encoding="utf-8")
    lines = example_text.splitlines()

    # Verify conversationalAnalytics and gemini appear together at the end after
    # deployment, using "Gemini" naming without "Enterprise" or "platform".
    section_headers = [line for line in lines if line.startswith("# SECTION:")]
    assert len(section_headers) >= 3, f"Unexpected section headers: {section_headers}"
    trailing_sections = section_headers[-3:]
    assert (
        "deployment" in trailing_sections[0]
        and "conversationalAnalytics" in trailing_sections[1]
        and "# SECTION: gemini " in trailing_sections[2]
    ), (
        "Expected deployment -> conversationalAnalytics -> gemini at end of file, "
        f"got sections: {section_headers}"
    )
    lowered_text = example_text.lower()
    assert "gemini enterprise" not in lowered_text, (
        "Found legacy 'Gemini Enterprise' wording in config/config.yaml.example."
    )
    assert "gemini platform" not in lowered_text, (
        "Found legacy 'Gemini platform' wording in config/config.yaml.example."
    )
    assert "google gemini" not in lowered_text, (
        "Found legacy 'Google Gemini' prefix in config/config.yaml.example."
    )
    assert "geminienterprise" not in lowered_text, (
        "Found legacy 'geminiEnterprise' key in config/config.yaml.example."
    )
    assert "Gemini Application" in example_text, (
        "Expected 'Gemini Application' naming in config/config.yaml.example."
    )
    assert "cortex-register-gemini-agents" in example_text, (
        "Expected 'cortex-register-gemini-agents' CLI command in config/config.yaml.example."
    )

    uncommented_lines: list[str] = []
    in_commented_agent_section = False
    for line in lines:
        if line.startswith(("# conversationalAnalytics:", "# gemini:")):
            in_commented_agent_section = True
        elif in_commented_agent_section and line.startswith("# ===="):
            in_commented_agent_section = False

        if in_commented_agent_section and line.startswith("# "):
            uncommented_lines.append(line[2:])
        elif in_commented_agent_section and line == "#":
            uncommented_lines.append("")
        else:
            uncommented_lines.append(line)

    raw_cfg = yaml.safe_load("\n".join(uncommented_lines))
    raw_cfg["buildEnvironment"]["buildProjectId"] = "test-build-proj"
    for ds in raw_cfg["data"]["datasets"]:
        ds["projectId"] = "test-data-proj"
    for target in raw_cfg.get("deployment", {}).get("targets", []):
        ts = target.get("targetSettings", {})
        if str(ts.get("repositoryProjectId", "")).startswith("YOUR_"):
            ts["repositoryProjectId"] = "test-build-proj"

    # Strip any optional namespace path overrides so installed-package resolution is exercised
    # from an external tmp_path outside the source repository checkout.
    raw_cfg["data"]["namespaces"] = [{"name": ns["name"]} for ns in raw_cfg["data"]["namespaces"]]

    workspace, errors = ConfigLoader.load_and_resolve_dict(
        raw_cfg,
        config_dir=tmp_path,
        workspace_root=tmp_path,
        check_online_catalogs=False,
    )
    assert not errors, f"Uncommented config.yaml.example failed validation: {errors}"
    assert workspace is not None
    enabled_ids = [a.agent_id for a in workspace.agents]
    assert enabled_ids == ["cortex-sap-financial-analysis-agent"]

    expected_template_states = [
        ("cortex-sap-financial-analysis-agent", True),
        ("cortex-sales-revenue-forecast-assistant", False),
        ("cortex-sap-inbound-logistics-risk-analyst", False),
    ]
    ca_cfg = workspace.global_config.conversational_analytics
    assert ca_cfg is not None
    assert [(a.agent_id, a.enabled) for a in ca_cfg.agents] == expected_template_states

    # Verify every template entry (including disabled ones) points to an existing template YAML.
    resolved_template_rel_paths: set[str] = set()
    for agent_cfg in ca_cfg.agents:
        assert agent_cfg.agent_settings, (
            f"Template agent '{agent_cfg.agent_id}' in config.yaml.example "
            "is missing agentSettings."
        )
        resolved_path = (example_path.parent / agent_cfg.agent_settings).resolve()
        assert resolved_path.is_file(), (
            f"Template agent '{agent_cfg.agent_id}' references missing file: {resolved_path}"
        )
        resolved_template_rel_paths.add(str(resolved_path.relative_to(repo_root)))
    assert resolved_template_rel_paths == set(EXPECTED_TEMPLATE_PATHS)

    gemini_cfg = workspace.global_config.gemini
    assert gemini_cfg is not None
    assert [(a.agent_id, a.enabled) for a in gemini_cfg.agents] == expected_template_states

    # Verify commented displayName examples under `gemini.agents` match `conversationalAnalytics`.
    gemini_section_text = example_text.split("# SECTION: gemini ", maxsplit=1)[1]
    for ca_agent_cfg in ca_cfg.agents:
        assert ca_agent_cfg.display_name is not None
        assert f'# displayName: "{ca_agent_cfg.display_name}"' in gemini_section_text, (
            f"Expected gemini section example displayName for '{ca_agent_cfg.agent_id}' to match "
            f"conversationalAnalytics displayName '{ca_agent_cfg.display_name}'."
        )


def test_golden_sql_schema_validator_catches_bad_unqualified_column_in_later_cte() -> None:
    """Regression test: ensures unqualified base-table columns in CTE #2+ are validated."""
    exposed = {("proj", "ds", "t1"), ("proj", "ds", "t2")}
    annotated = {
        ("proj", "ds", "t1"): {"id", "amt"},
        ("proj", "ds", "t2"): {"id", "days_val"},
    }
    schema = {
        "proj": {
            "ds": {
                "t1": {"id": "STRING", "amt": "NUMERIC"},
                "t2": {"id": "STRING", "days_val": "NUMERIC"},
            }
        }
    }
    bad_sql = """
    WITH cte_first AS (
      SELECT id, SUM(amt) AS total_amt
      FROM `proj.ds.t1`
      GROUP BY 1
    ),
    cte_second AS (
      SELECT id, SUM(nonexistent_col) AS total_days
      FROM `proj.ds.t2`
      GROUP BY 1
    )
    SELECT f.id, f.total_amt, s.total_days
    FROM cte_first AS f
    LEFT JOIN cte_second AS s ON f.id = s.id
    """
    with pytest.raises(AssertionError, match="nonexistent_col"):
        _validate_golden_sql_ast_and_schema(
            agent_id="test-agent",
            gq_index=0,
            sql_text=bad_sql,
            declared_param_names=set(),
            exposed_tables=exposed,
            annotated_columns_by_fqn=annotated,
            sqlglot_schema=schema,
        )


def _currency_violations(sql_text: str) -> list[str]:
    return _find_currency_collapse_violations(
        sqlglot.parse_one(sql_text, read="bigquery"), _CURRENCY_KEY_COLUMN_NAMES
    )


@pytest.mark.parametrize(
    "sql_text",
    [
        pytest.param(
            "SELECT kunnr, ANY_VALUE(document_currency_waerk) AS ccy, SUM(netwr) AS v "
            "FROM sp GROUP BY 1",
            id="any_value_bare",
        ),
        pytest.param(
            "SELECT a.account_id, ANY_VALUE(COALESCE(a.corporate_currency_code, "
            "op.corporate_currency_code)) AS ccy, SUM(op.amount) AS v FROM a JOIN op "
            "ON a.account_id = op.account_id GROUP BY 1",
            id="any_value_coalesce",
        ),
        pytest.param(
            "SELECT kunnr, ANY_VALUE(TRIM(document_currency_waerk)) AS ccy FROM sp GROUP BY 1",
            id="any_value_trim",
        ),
        pytest.param(
            "SELECT kunnr, MAX(CAST(document_currency_waerk AS STRING)) AS ccy FROM sp GROUP BY 1",
            id="max_cast",
        ),
        pytest.param(
            "SELECT kunnr, MIN(SAFE_CAST(UPPER(billing_currency_waers) AS STRING)) AS ccy "
            "FROM bf GROUP BY 1",
            id="min_safe_cast_upper",
        ),
        pytest.param(
            "SELECT kunnr, ANY_VALUE((document_currency_waerk)) AS ccy FROM sp GROUP BY 1",
            id="any_value_paren",
        ),
        pytest.param(
            "SELECT kunnr, ANY_VALUE(NULLIF(document_currency_waerk, '')) AS ccy "
            "FROM sp GROUP BY 1",
            id="any_value_nullif",
        ),
        pytest.param(
            "SELECT kunnr, ANY_VALUE(document_currency_waerk HAVING MAX netwr) AS ccy "
            "FROM sp GROUP BY 1",
            id="any_value_having_max",
        ),
        pytest.param(
            "SELECT kunnr, ARRAY_AGG(document_currency_waerk LIMIT 1)[SAFE_OFFSET(0)] AS ccy "
            "FROM sp GROUP BY 1",
            id="array_agg_limit_1",
        ),
        pytest.param(
            "SELECT kunnr, ARRAY_AGG(document_currency_waerk ORDER BY netwr DESC)[OFFSET(0)] "
            "AS ccy FROM sp GROUP BY 1",
            id="array_agg_offset_0",
        ),
        pytest.param(
            "SELECT kunnr, FIRST_VALUE(document_currency_waerk) OVER (PARTITION BY kunnr "
            "ORDER BY erdat) AS ccy FROM sp",
            id="first_value_window",
        ),
        pytest.param(
            "SELECT kunnr, LAST_VALUE(currency_iso_code IGNORE NULLS) OVER (ORDER BY d) AS ccy "
            "FROM op",
            id="last_value_ignore_nulls",
        ),
        pytest.param(
            "SELECT kunnr, ANY_VALUE(IF(netwr > 0, document_currency_waerk, NULL)) AS ccy "
            "FROM sp GROUP BY 1",
            id="if_value_branch",
        ),
        pytest.param(
            "SELECT kunnr, MAX(CASE WHEN netwr > 0 THEN local_currency_hwaer END) AS ccy "
            "FROM pl GROUP BY 1",
            id="case_value_branch",
        ),
        pytest.param(
            "WITH s AS (SELECT sold_to_party_kunnr, document_currency_waerk AS ccy, netwr "
            "FROM sp) SELECT sold_to_party_kunnr, ANY_VALUE(ccy) AS ccy, SUM(netwr) AS v "
            "FROM s GROUP BY sold_to_party_kunnr",
            id="cte_alias_lineage",
        ),
        pytest.param(
            "SELECT MAX(corporate_currency_code) AS ccy, SUM(amount) AS v FROM accounts",
            id="scalar_lookup_with_measure",
        ),
        pytest.param(
            "SELECT account_id, MAX(corporate_currency_code) AS ccy FROM accounts GROUP BY 1",
            id="grouped_corporate_currency",
        ),
        pytest.param(
            "SELECT MAX(document_currency_waerk) AS ccy FROM sp",
            id="scalar_lookup_on_sap_currency",
        ),
        pytest.param(
            "SELECT kunnr, ARRAY_AGG(document_currency_waerk IGNORE NULLS)[SAFE_OFFSET(0)] AS ccy "
            "FROM sp GROUP BY 1",
            id="array_agg_ignore_nulls_safe_offset",
        ),
        pytest.param(
            "SELECT kunnr, ARRAY_AGG(STRUCT(document_currency_waerk AS ccy, netwr) "
            "ORDER BY netwr DESC LIMIT 1)[SAFE_OFFSET(0)].ccy AS ccy, SUM(netwr) AS v "
            "FROM sp GROUP BY 1",
            id="array_agg_struct_safe_offset",
        ),
        pytest.param(
            "SELECT kunnr, ANY_VALUE(STRUCT(document_currency_waerk AS ccy, netwr)).ccy AS ccy, "
            "SUM(netwr) AS v FROM sp GROUP BY 1",
            id="any_value_struct",
        ),
        pytest.param(
            "SELECT kunnr, MAX_BY(document_currency_waerk, netwr) AS ccy, SUM(netwr) AS v "
            "FROM sp GROUP BY 1",
            id="max_by_currency",
        ),
        pytest.param(
            "SELECT kunnr, MIN_BY(document_currency_waerk, netwr) AS ccy, SUM(netwr) AS v "
            "FROM sp GROUP BY 1",
            id="min_by_currency",
        ),
        pytest.param(
            "SELECT kunnr, NTH_VALUE(document_currency_waerk, 1) OVER ("
            "PARTITION BY kunnr ORDER BY netwr DESC) AS ccy FROM sp",
            id="nth_value_window",
        ),
        pytest.param(
            "SELECT kunnr, ANY_VALUE(document_currency_waerk HAVING MIN netwr) AS ccy "
            "FROM sp GROUP BY 1",
            id="any_value_having_min",
        ),
        pytest.param(
            "SELECT kunnr, (ARRAY_AGG(document_currency_waerk ORDER BY netwr DESC))"
            "[SAFE_OFFSET(0)] AS ccy FROM sp GROUP BY 1",
            id="parenthesized_array_agg_safe_offset",
        ),
        pytest.param(
            "SELECT MAX(corporate_currency_code) AS ccy FROM accounts HAVING SUM(amount) > 0",
            id="scalar_lookup_with_having_agg",
        ),
        pytest.param(
            "SELECT MAX(corporate_currency_code) AS ccy FROM accounts ORDER BY SUM(amount) DESC",
            id="scalar_lookup_with_order_by_agg",
        ),
        pytest.param(
            "SELECT MAX_BY(corporate_currency_code, amount) AS ccy FROM accounts",
            id="scalar_lookup_with_measure_order_key",
        ),
        pytest.param(
            "SELECT kunnr, STRING_AGG(document_currency_waerk, ',' ORDER BY netwr DESC LIMIT 1) "
            "AS ccy FROM sp GROUP BY 1",
            id="string_agg_limit_1",
        ),
        pytest.param(
            "SELECT kunnr, ARRAY_AGG(document_currency_waerk ORDER BY netwr DESC LIMIT 5)"
            "[SAFE_OFFSET(0)] AS ccy FROM sp GROUP BY 1",
            id="array_agg_limit_5_safe_offset",
        ),
        pytest.param(
            "SELECT kunnr, STRING_AGG(document_currency_waerk, ',' LIMIT @n) AS ccy "
            "FROM sp GROUP BY 1",
            id="string_agg_limit_param",
        ),
        pytest.param(
            "SELECT kunnr, ARRAY_FIRST(ARRAY_AGG(document_currency_waerk ORDER BY netwr DESC "
            "LIMIT 5)) AS ccy FROM sp GROUP BY 1",
            id="array_first_array_agg_limit_5",
        ),
        pytest.param(
            "WITH a AS (SELECT kunnr, ARRAY_AGG(document_currency_waerk ORDER BY netwr DESC "
            "LIMIT 5) AS ccys, SUM(netwr) AS amt FROM sp GROUP BY 1) "
            "SELECT kunnr, ccys[SAFE_OFFSET(0)] AS ccy, amt FROM a",
            id="array_agg_limit_5_cte_then_safe_offset",
        ),
        pytest.param(
            "WITH a AS (SELECT kunnr, ARRAY_AGG(document_currency_waerk ORDER BY netwr DESC "
            "LIMIT 5) AS ccys, SUM(netwr) AS amt FROM sp GROUP BY 1) "
            "SELECT kunnr, ARRAY_FIRST(ccys) AS ccy, amt FROM a",
            id="array_agg_limit_5_cte_then_array_first",
        ),
        pytest.param(
            "SELECT kunnr, ANY_VALUE(CONCAT(document_currency_waerk, '')) AS ccy "
            "FROM sp GROUP BY 1",
            id="any_value_concat",
        ),
    ],
)
def test_currency_collapse_guard_rejects_collapsed_currency(sql_text: str) -> None:
    """Wrapped, windowed, ARRAY_AGG and CTE-aliased currency collapses fail."""
    assert _currency_violations(sql_text)


@pytest.mark.parametrize(
    "sql_text",
    [
        pytest.param(
            "WITH corp AS (SELECT MAX(a.corporate_currency_code) AS corporate_currency_code "
            "FROM accounts AS a WHERE a.corporate_currency_code IS NOT NULL "
            "AND NOT COALESCE(a.is_deleted, FALSE)) "
            "SELECT sp.sold_to_party_kunnr, sp.document_currency_waerk, SUM(sp.netwr) AS v "
            "FROM sp CROSS JOIN corp WHERE sp.document_currency_waerk = "
            "corp.corporate_currency_code GROUP BY 1, 2",
            id="scalar_corporate_currency_lookup",
        ),
        pytest.param(
            "SELECT kunnr, document_currency_waerk, SUM(netwr) AS v FROM sp GROUP BY 1, 2",
            id="group_by_currency",
        ),
        pytest.param(
            "SELECT kunnr, MAX(IF(document_currency_waerk = 'USD', erdat, NULL)) AS last_usd "
            "FROM sp GROUP BY 1",
            id="currency_only_in_filter_condition",
        ),
        pytest.param(
            "SELECT kunnr, ANY_VALUE(customer_name_name1) AS name, SUM(netwr) AS v "
            "FROM sp WHERE document_currency_waerk = @target_currency GROUP BY 1",
            id="non_currency_any_value",
        ),
        pytest.param(
            "SELECT kunnr, ARRAY_AGG(material_number_matnr ORDER BY netwr DESC LIMIT 1)"
            "[SAFE_OFFSET(0)] AS top_material FROM sp GROUP BY 1",
            id="array_agg_non_currency",
        ),
        pytest.param(
            "SELECT kunnr, MAX_BY(netwr, document_currency_waerk) AS top_val FROM sp GROUP BY 1",
            id="max_by_non_currency_ordered_by_currency",
        ),
        pytest.param(
            "SELECT kunnr, STRING_AGG(DISTINCT document_currency_waerk, ',') AS currencies "
            "FROM sp GROUP BY 1",
            id="string_agg_distinct_all_currencies",
        ),
        pytest.param(
            "SELECT kunnr, STRING_AGG(document_currency_waerk, ',' ORDER BY netwr DESC LIMIT 5) "
            "AS currencies FROM sp GROUP BY 1",
            id="string_agg_limit_5",
        ),
        pytest.param(
            "SELECT kunnr, ARRAY_AGG(document_currency_waerk ORDER BY netwr DESC LIMIT 5) "
            "AS currencies FROM sp GROUP BY 1",
            id="array_agg_limit_5",
        ),
    ],
)
def test_currency_collapse_guard_allows_safe_patterns(sql_text: str) -> None:
    """Grouped/filtered currencies and the scalar corporate currency lookup pass."""
    assert not _currency_violations(sql_text)


def test_golden_sql_schema_validator_forbids_any_value_on_currency_columns() -> None:
    """The golden SQL validator fails on a collapsed currency column."""
    exposed = {("proj", "ds", "sales_performance")}
    annotated = {
        ("proj", "ds", "sales_performance"): {
            "sold_to_party_kunnr",
            "document_currency_waerk",
            "net_value_in_document_currency_netwr",
        }
    }
    schema = {
        "proj": {
            "ds": {
                "sales_performance": {
                    "sold_to_party_kunnr": "STRING",
                    "document_currency_waerk": "STRING",
                    "net_value_in_document_currency_netwr": "NUMERIC",
                }
            }
        }
    }
    bad_ccy_sql = """
    SELECT
      sold_to_party_kunnr,
      ANY_VALUE(TRIM(document_currency_waerk)) AS sap_currency,
      SUM(net_value_in_document_currency_netwr) AS total_val
    FROM `proj.ds.sales_performance`
    GROUP BY 1
    """
    with pytest.raises(AssertionError, match="document_currency_waerk"):
        _validate_golden_sql_ast_and_schema(
            agent_id="sales-agent",
            gq_index=1,
            sql_text=bad_ccy_sql,
            declared_param_names=set(),
            exposed_tables=exposed,
            annotated_columns_by_fqn=annotated,
            sqlglot_schema=schema,
        )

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

"""SQL query parsing, transformation, and AST-based CTE inlining using sqlglot."""

import logging
import re
from typing import Any

import sqlglot
from sqlglot import exp

logger = logging.getLogger(__name__)


def strip_sql_comments(sql: str | None) -> str:
    """Strips SQL comments from query text."""
    if not sql:
        return ""
    clean = re.sub(r"/\*.*?\*/", "", sql, flags=re.DOTALL)
    return re.sub(r"--[^\r\n]*", "", clean).strip()


def format_sql(query: str | None) -> str | None:
    """Formats BigQuery SQL query text for clean readability using sqlglot.

    If the input query is a procedural script (containing control-flow blocks like BEGIN,
    EXCEPTION, or multiple ALTER COLUMN statements), this function isolates and extracts
    the underlying declarative query before formatting to prevent SQLGlot fallback warnings.

    Args:
        query: Raw SQL query or script string.

    Returns:
        Formatted BigQuery SQL string, or original text if formatting is skipped/fails.
    """
    if not query:
        return None

    clean = strip_sql_comments(query)
    # If the query is a procedural script, extract the underlying executable query first
    if any(
        k in clean.upper() for k in ("BEGIN", "EXCEPTION", "ALTER TABLE", "ALTER COLUMN", "END;")
    ):
        target = extract_executable_query(clean) or clean
    else:
        target = clean

    try:
        transpiled = sqlglot.transpile(
            target.strip(), read="bigquery", write="bigquery", pretty=True
        )
        return ";\n\n".join(transpiled)
    except Exception as e:
        logger.debug("sqlglot query formatting skipped: %s", e)
        return target.strip()


def extract_underlying_select_ast(stmt: Any) -> exp.Expression | None:
    """Extracts the underlying SELECT/query expression from a parsed statement AST node.

    This function enables source-agnostic query and projection discovery across diverse
    data modeling patterns by inspecting top-level AST statement types:
      - CREATE TABLE / VIEW ... AS SELECT (exp.Create) -> stmt.expression or stmt.this
      - MERGE INTO ... USING (SELECT ...) | MERGE INTO ... USING table (exp.Merge) -> using subquery
      - INSERT INTO target SELECT ... (exp.Insert) -> stmt.expression
      - Standalone SELECT / UNION / WITH queries (exp.Select, exp.Union) -> stmt itself
      - Fallback search for any inner exp.Select node

    Args:
        stmt: Parsed sqlglot statement or expression AST node.

    Returns:
        The driving SELECT, UNION, or Table query AST node, or None.
    """
    if not stmt or not isinstance(stmt, exp.Expression):
        return None

    # 1. CTAS / CREATE VIEW
    if isinstance(stmt, exp.Create):
        if isinstance(stmt.expression, (exp.Select, exp.Union)):
            return stmt.expression
        if isinstance(stmt.this, (exp.Select, exp.Union)):
            return stmt.this

    # 2. MERGE INTO ... USING (subquery | table)
    elif isinstance(stmt, exp.Merge):
        using_node = stmt.args.get("using")
        if isinstance(using_node, exp.Table):
            return exp.Select().select("*").from_(using_node)
        if using_node is not None and hasattr(using_node, "this"):
            inner_expr = using_node.this
            if isinstance(inner_expr, (exp.Select, exp.Union)):
                return inner_expr
        if isinstance(using_node, (exp.Select, exp.Union)):
            return using_node

    # 3. INSERT INTO ... SELECT
    elif isinstance(stmt, exp.Insert):
        if isinstance(stmt.expression, (exp.Select, exp.Union)):
            return stmt.expression
        if isinstance(stmt.this, (exp.Select, exp.Union)):
            return stmt.this

    # 4. Standalone SELECT or UNION or WITH
    elif isinstance(stmt, (exp.Select, exp.Union)):
        return stmt

    # 5. Nested / Subquery Fallback search
    inner_select = stmt.find(exp.Select)
    if inner_select:
        return inner_select

    return None


def extract_executable_query(query: str | None) -> str | None:
    """Extracts an executable SELECT query from declarative or procedural SQL statements.

    In BigQuery/Dataform pipelines, foundation and transformation models may be written as:
      1. Pure declarative queries: SELECT ... / WITH ... SELECT ...
      2. DDL statements: CREATE TABLE/VIEW ... AS SELECT ...
      3. DML statements: MERGE INTO target USING (SELECT ...) ... / INSERT INTO ... SELECT ...
      4. Procedural blocks: BEGIN ... MERGE ... EXCEPTION ... CREATE TABLE ... END; ALTER TABLE ...

    For procedural scripts, this function isolates the primary DML/DDL statement before
    passing it to SQLGlot AST parsing. This prevents SQLGlot from emitting parser fallback
    warnings on unsupported BigQuery procedural control-flow keywords while reliably
    extracting the inner executable SELECT expression for CTE inlining, lineage, and dry runs.

    Args:
        query: Declarative query or multi-statement procedural script string.

    Returns:
        Executable SQL string (SELECT or WITH ... SELECT), or None.
    """
    if not query:
        return None

    clean = strip_sql_comments(query)
    target_sql = clean

    # If the script contains procedural or multi-statement blocks,
    # isolate the declarative statement first
    if any(
        k in clean.upper() for k in ("BEGIN", "EXCEPTION", "ALTER TABLE", "ALTER COLUMN", "END;")
    ):
        cold_start_insert_m = re.search(
            r"\bWHERE\s+FALSE\s*;.*?\bINSERT\s+INTO\s+[`\w.\-]+\s+(?:WITH\b|SELECT\b)(.*?);",
            clean,
            re.IGNORECASE | re.DOTALL,
        )
        temp_staging_m = (
            None
            if cold_start_insert_m
            else re.search(
                r"\bCREATE\s+(?:OR\s+REPLACE\s+)?TEMP(?:ORARY)?\s+TABLE\s+_cortex_refresh_staging\s+AS\s+(.*?);",
                clean,
                re.IGNORECASE | re.DOTALL,
            )
        )
        if cold_start_insert_m:
            full_match = cold_start_insert_m.group(0)
            ins_sel_m = re.search(
                r"\bINSERT\s+INTO\s+[`\w.\-]+\s+((?:WITH|SELECT)\b.*);$",
                full_match,
                re.IGNORECASE | re.DOTALL,
            )
            target_sql = ins_sel_m.group(1).strip() if ins_sel_m else clean
        elif temp_staging_m:
            target_sql = temp_staging_m.group(1).strip()
        else:
            for pattern in (
                r"(\bMERGE\s+[`\w.\-]+\s+(?:AS\s+)?\w+\s+USING\b.*?;)",
                r"(\bINSERT\s+INTO\b\s+[`\w.\-]+\s+(?:WITH|SELECT)\b.*?;)",
                r"(\bCREATE\s+(?:OR\s+REPLACE\s+)?(?:TABLE|VIEW)\b(?:(?!\bWHERE\s+FALSE\s*;).)*?AS\s+(?:SELECT|\(SELECT\b).*?;)",
                r"(\bINSERT\s+INTO\b.*?SELECT\b.*?;)",
                r"(\b(?:WITH|SELECT)\b.*?;)",
            ):
                m = re.search(pattern, clean, re.IGNORECASE | re.DOTALL)
                if m:
                    target_sql = m.group(1).rstrip(";").strip()
                    break

    try:
        parsed = sqlglot.parse_one(target_sql, read="bigquery")
        if parsed:
            extracted = extract_underlying_select_ast(parsed)
            if extracted:
                return extracted.sql(dialect="bigquery")
    except Exception as e:
        logger.debug("sqlglot AST parse failed for executable query extraction: %s", e)

    # Fallback to regex if AST parsing failed
    create_as_m = re.search(r"\bAS\s*\(\s*(SELECT\b.*)\)", clean, re.IGNORECASE | re.DOTALL)
    if create_as_m:
        return create_as_m.group(1).split(";")[0].strip()

    create_as_simple = re.search(r"\bAS\s+(SELECT\b.*)", clean, re.IGNORECASE | re.DOTALL)
    if create_as_simple:
        return create_as_simple.group(1).split(";")[0].strip()

    select_m = re.search(r"(\bSELECT\b.*)", clean, re.IGNORECASE | re.DOTALL)
    if select_m:
        return select_m.group(1).split(";")[0].strip()

    return target_sql


def _normalize_foundation_queries(
    upstream_foundation_queries: dict[Any, str],
) -> list[tuple[str, str, str, str]]:
    """Normalizes upstream compiled queries to ``(project_lower, dataset_lower, table_lower, sql)``.

    Keys may be a bare table name, a 2-tuple ``(dataset_id, table_name)``, or a 3-tuple
    ``(project_id, dataset_id, table_name)`` as produced by ``collect_foundation_queries``.
    """
    items: list[tuple[str, str, str, str]] = []
    for key, sql in upstream_foundation_queries.items():
        if isinstance(key, tuple):
            if len(key) == 3:
                proj, ds, tbl = key
            elif len(key) == 2:
                proj, (ds, tbl) = "", key
            else:
                proj, ds, tbl = "", "", key[0] if key else ""
        else:
            proj, ds, tbl = "", "", key
        items.append(((proj or "").lower(), (ds or "").lower(), str(tbl).lower(), sql))
    return items


def build_inlined_product_query(
    product_query: str,
    upstream_foundation_queries: dict[Any, str],
    foundation_dataset_names: set[str] | None = None,
) -> str:
    """Inlines upstream foundation/product queries transitively as CTEs into a product query.

    Args:
        product_query: Compiled product SQL.
        upstream_foundation_queries: Upstream compiled SQL keyed by table name,
            ``(dataset_id, table_name)``, or ``(project_id, dataset_id, table_name)``.
            A table reference is only inlined when its non-empty project/dataset qualifiers match
            and it is not an unqualified reference to a local ``WITH`` CTE.
        foundation_dataset_names: Extra upstream dataset ids whose qualifiers may be
            stripped in the string fallback. Derived from the dataset keys when omitted.

    Returns:
        The product query with upstream queries transitively inlined bottom-up, or the original SQL.
    """
    if not product_query or not upstream_foundation_queries:
        return product_query

    foundations = _normalize_foundation_queries(upstream_foundation_queries)
    ds_names = {d.lower() for d in (foundation_dataset_names or set())}
    ds_names |= {ds for _, ds, _, _ in foundations if ds}

    try:
        statements = [s for s in sqlglot.parse(product_query, read="bigquery") if s is not None]
        if not statements:
            return product_query
        parsed_prod = statements[-1]
        target_query = (
            parsed_prod.expression
            if isinstance(parsed_prod, exp.Create) and parsed_prod.expression is not None
            else parsed_prod
        )
        existing_with = target_query.args.get("with_")
        existing_ctes = list(existing_with.expressions) if existing_with else []
        root_local_ctes = {cte.alias_or_name.lower() for cte in existing_ctes if cte.alias_or_name}

        qualifiers_by_tbl: dict[str, set[tuple[str, str]]] = {}
        for proj, ds, tbl, _ in foundations:
            qualifiers_by_tbl.setdefault(tbl, set()).add((proj, ds))

        def _cte_name(proj: str, ds: str, tbl: str) -> str:
            quals = qualifiers_by_tbl.get(tbl, set())
            needs_disambig = len(quals) > 1 or tbl in root_local_ctes
            if not needs_disambig:
                return tbl
            same_ds_projs = {p for p, d in quals if d == ds and p}
            if proj and len(same_ds_projs) > 1:
                safe_proj = re.sub(r"[^a-zA-Z0-9_]", "_", proj)
                return f"{safe_proj}__{ds}__{tbl}" if ds else f"{safe_proj}__{tbl}"
            if ds:
                return f"{ds}__{tbl}"
            return f"__upstream_{tbl}" if tbl in root_local_ctes else tbl

        def _extract_part(node: exp.Table, arg_key: str) -> str:
            part = node.args.get(arg_key)
            if part is None:
                return ""
            raw = part.name if hasattr(part, "name") else str(part)
            return raw.strip('`"').lower()

        def _matches(
            node: exp.Table,
            proj: str,
            ds: str,
            tbl: str,
            skip_unqualified: set[str],
        ) -> bool:
            if node.name.lower() != tbl:
                return False
            node_ds = _extract_part(node, "db")
            node_proj = _extract_part(node, "catalog")
            if not node_ds and not node_proj and tbl in skip_unqualified:
                return False
            if ds and node_ds and node_ds != ds:
                return False
            return not (proj and node_proj and node_proj != proj)

        ordered_ctes: list[tuple[str, Any]] = []
        expanded_cte_names: dict[tuple[str, str, str], str] = {}
        emitted_cte_names: set[str] = set()
        visiting: set[tuple[str, str, str]] = set()

        def _col_part(col: exp.Column, arg_key: str) -> str:
            part = col.args.get(arg_key)
            if part is None:
                return ""
            raw = part.name if hasattr(part, "name") else str(part)
            return raw.strip('`"').lower()

        def _rewrite_ast_tables(ast_node: Any, local_ctes: set[str]) -> bool:
            def _find_scope_from(anc: Any, default_root: Any) -> Any:
                skip_owner: Any = None
                while anc is not None:
                    if isinstance(anc, exp.With):
                        skip_owner = anc.parent
                        anc = anc.parent
                        continue
                    if anc is skip_owner:
                        if anc is ast_node:
                            return default_root
                        anc = anc.parent
                        continue
                    if isinstance(anc, (exp.Select, exp.Merge)):
                        return anc
                    if isinstance(anc, (exp.Update, exp.Delete)) and not isinstance(
                        anc.parent, exp.When
                    ):
                        return anc
                    if anc is ast_node:
                        return ast_node
                    anc = anc.parent
                return default_root

            def _enclosing_scope(node: Any) -> Any:
                return _find_scope_from(node.parent, ast_node)

            def _parent_scope(scope_node: Any) -> Any:
                if scope_node is ast_node:
                    return None
                return _find_scope_from(scope_node.parent, None)

            rewrote_any = False
            table_nodes = [t for t in ast_node.find_all(exp.Table) if t.name]
            column_nodes = list(ast_node.find_all(exp.Column))
            skip_names = local_ctes | emitted_cte_names

            explicit_aliases_by_scope: dict[int, set[str]] = {}
            orig_tables_by_scope: dict[int, list[tuple[exp.Table, str, str, str, str]]] = {}
            unaliased_keys_by_scope: dict[int, dict[str, set[tuple[str, str, str]]]] = {}
            for t_node in table_nodes:
                sc_id = id(_enclosing_scope(t_node))
                if t_node.alias:
                    explicit_aliases_by_scope.setdefault(sc_id, set()).add(t_node.alias.lower())
                orig_tables_by_scope.setdefault(sc_id, []).append(
                    (
                        t_node,
                        _extract_part(t_node, "catalog"),
                        _extract_part(t_node, "db"),
                        t_node.name.lower(),
                        t_node.alias_or_name.lower(),
                    )
                )

            def _shadows_in_scope(
                scope_id: int,
                bound_node: exp.Table,
                col_proj: str,
                col_ds: str,
                col_tbl: str,
            ) -> bool:
                for (
                    t_other,
                    o_proj,
                    o_ds,
                    o_tbl,
                    o_alias,
                ) in orig_tables_by_scope.get(scope_id, ()):
                    if t_other is bound_node:
                        continue
                    if o_alias == col_tbl:
                        return True
                    if (
                        o_tbl == col_tbl
                        and (not col_ds or not o_ds or o_ds == col_ds)
                        and (not col_proj or not o_proj or o_proj == col_proj)
                    ):
                        return True
                return False

            for proj, ds, tbl, _ in foundations:
                key = (proj, ds, tbl)
                if key in visiting:
                    continue
                for t_node in table_nodes:
                    if not t_node.alias and _matches(t_node, proj, ds, tbl, skip_names):
                        sc_id = id(_enclosing_scope(t_node))
                        unaliased_keys_by_scope.setdefault(sc_id, {}).setdefault(tbl, set()).add(
                            key
                        )

            for proj, ds, tbl, f_raw_sql in foundations:
                key = (proj, ds, tbl)
                if key in visiting:
                    continue
                matched = [n for n in table_nodes if _matches(n, proj, ds, tbl, skip_names)]
                if not matched:
                    continue
                cte_name = _ensure_cte(proj, ds, tbl, f_raw_sql)
                if cte_name is None:
                    continue
                rewrote_any = True
                skip_names = local_ctes | emitted_cte_names
                for node in matched:
                    sc_id = id(_enclosing_scope(node))
                    orig_name = node.name
                    has_explicit_alias = bool(node.alias)
                    is_collided_unaliased = not has_explicit_alias and (
                        len(unaliased_keys_by_scope.get(sc_id, {}).get(tbl, set())) > 1
                        or tbl in explicit_aliases_by_scope.get(sc_id, set())
                    )
                    if not has_explicit_alias and not is_collided_unaliased:
                        node.set("alias", exp.TableAlias(this=exp.to_identifier(orig_name)))
                        target_col_table = orig_name
                    elif is_collided_unaliased:
                        target_col_table = cte_name
                    else:
                        target_col_table = node.alias

                    node.set("this", exp.to_identifier(cte_name))
                    node.set("db", None)
                    node.set("catalog", None)

                    for col in column_nodes:
                        col_tbl = _col_part(col, "table")
                        col_ds = _col_part(col, "db")
                        col_proj = _col_part(col, "catalog")
                        if col_tbl != tbl or (not col_ds and not col_proj):
                            continue
                        if ds and col_ds and col_ds != ds:
                            continue
                        if proj and col_proj and col_proj != proj:
                            continue

                        cur = _enclosing_scope(col)
                        matched_scope = False
                        while cur is not None:
                            cur_id = id(cur)
                            if cur_id == sc_id:
                                matched_scope = True
                                break
                            if _shadows_in_scope(cur_id, node, col_proj, col_ds, col_tbl):
                                break
                            cur = _parent_scope(cur)
                        if not matched_scope:
                            continue

                        col.set("table", exp.to_identifier(target_col_table))
                        col.set("db", None)
                        col.set("catalog", None)
            return rewrote_any

        def _ensure_cte(proj: str, ds: str, tbl: str, f_raw_sql: str) -> str | None:
            key = (proj, ds, tbl)
            if key in expanded_cte_names:
                return expanded_cte_names[key]
            f_exec = extract_executable_query(f_raw_sql)
            if not f_exec:
                return None
            f_ast = sqlglot.parse_one(f_exec, read="bigquery")
            f_query = f_ast.expression if isinstance(f_ast, exp.Create) else f_ast
            f_with = f_query.args.get("with_") if f_query is not None else None
            f_local_ctes = (
                {cte.alias_or_name.lower() for cte in f_with.expressions if cte.alias_or_name}
                if f_with
                else set()
            )
            visiting.add(key)
            try:
                _rewrite_ast_tables(f_query, f_local_ctes)
            finally:
                visiting.discard(key)
            cte_name = _cte_name(proj, ds, tbl)
            expanded_cte_names[key] = cte_name
            emitted_cte_names.add(cte_name.lower())
            ordered_ctes.append((cte_name, f_query))
            return cte_name

        _rewrite_ast_tables(target_query, root_local_ctes)

        if ordered_ctes:
            new_ctes = [
                exp.CTE(this=f_query, alias=exp.TableAlias(this=exp.to_identifier(name)))
                for name, f_query in ordered_ctes
            ]
            is_recursive = bool(existing_with and existing_with.args.get("recursive"))
            target_query.set(
                "with_",
                exp.With(expressions=new_ctes + existing_ctes, recursive=is_recursive),
            )
            if len(statements) > 1:
                return ";\n".join(s.sql(dialect="bigquery") for s in statements)
            return parsed_prod.sql(dialect="bigquery")

        # Parsed fine but nothing matched: do not fall back to name-only string replacement.
        return product_query

    except Exception as e:
        logger.debug("sqlglot CTE inlining failed, falling back to string replacement: %s", e)

    # String fallback (best effort, only strips qualifiers of known foundation datasets)
    clean_prod = strip_sql_comments(product_query)
    ctes: list[str] = []
    seen: set[str] = set()
    for _, _, tbl_name, f_raw_sql in foundations:
        if tbl_name in seen:
            continue
        f_exec_sql = extract_executable_query(f_raw_sql)
        if not f_exec_sql:
            continue
        if not re.search(r"\b" + re.escape(tbl_name) + r"\b", clean_prod, re.IGNORECASE):
            continue
        for ds in ds_names:
            pattern = re.compile(
                r"`?(?:[a-zA-Z0-9_.:\-]+`?\.`?)?"
                + re.escape(ds)
                + r"`?\.`?"
                + re.escape(tbl_name)
                + r"`?(?![a-zA-Z0-9_`])",
                re.IGNORECASE,
            )
            clean_prod = pattern.sub(tbl_name, clean_prod)
        seen.add(tbl_name)
        ctes.append(f"{tbl_name} AS (\n{f_exec_sql}\n)")

    if not ctes:
        return clean_prod

    inlined_ctes_str = ",\n".join(ctes)
    if re.match(r"^WITH\s+RECURSIVE\b", clean_prod, re.IGNORECASE):
        rest = re.sub(r"^WITH\s+RECURSIVE\b", "", clean_prod, count=1, flags=re.IGNORECASE).lstrip()
        return f"WITH RECURSIVE\n{inlined_ctes_str},\n{rest}"
    if clean_prod.upper().startswith("WITH"):
        return f"WITH\n{inlined_ctes_str},\n" + clean_prod[4:].lstrip()
    return f"WITH\n{inlined_ctes_str}\n" + clean_prod

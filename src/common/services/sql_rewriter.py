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
from collections.abc import Sequence
from typing import Any

import sqlglot
from sqlglot import exp

logger = logging.getLogger(__name__)


_SQL_COMMENT_OR_LITERAL_RE = re.compile(
    r"(?:"
    r"\"\"\"(?:\\.|(?!\"\"\")[\s\S])*\"\"\""
    r"|'''(?:\\.|(?!''')[\s\S])*'''"
    r"|'(?:\\.|''|[^'\\])*'"
    r"|\"(?:\\.|\"\"|[^\"\\])*\""
    r"|`(?:\\.|[^`\\])*`"
    r")|(/\*[\s\S]*?\*/|--[^\r\n]*)"
)

_STRING_LITERAL_RE = re.compile(
    r"\"\"\"(?:\\.|(?!\"\"\")[\s\S])*\"\"\""
    r"|'''(?:\\.|(?!''')[\s\S])*'''"
    r"|'(?:\\.|''|[^'\\])*'"
    r"|\"(?:\\.|\"\"|[^\"\\])*\""
)
_STMT_SPLIT_RE = re.compile(rf"{_SQL_COMMENT_OR_LITERAL_RE.pattern}|([();])")
_CTRL_THEN_RE = re.compile(
    rf"{_SQL_COMMENT_OR_LITERAL_RE.pattern}|([()])|\b(CASE|END|THEN)\b",
    re.IGNORECASE,
)
_WHERE_FALSE_END_RE = re.compile(r"\bWHERE\s+FALSE(?:\s*\))*\s*$", re.IGNORECASE)


def strip_sql_comments(sql: str | None) -> str:
    """Strips SQL comments while preserving comment-like tokens inside literals and backticks."""
    if not sql:
        return ""
    return _SQL_COMMENT_OR_LITERAL_RE.sub(
        lambda m: "" if m.group(1) is not None else m.group(0),
        sql,
    ).strip()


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

    while isinstance(stmt, exp.Subquery):
        stmt = stmt.this

    # 1. CTAS / CREATE VIEW
    if isinstance(stmt, exp.Create):
        for candidate in (stmt.expression, stmt.this):
            inner = candidate
            while isinstance(inner, exp.Subquery):
                inner = inner.this
            if isinstance(inner, (exp.Select, exp.Union)):
                return inner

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
        for candidate in (stmt.expression, stmt.this):
            inner = candidate
            while isinstance(inner, exp.Subquery):
                inner = inner.this
            if isinstance(inner, (exp.Select, exp.Union)):
                return inner

    # 4. Standalone SELECT or UNION or WITH
    elif isinstance(stmt, (exp.Select, exp.Union)):
        return stmt

    # 5. Nested / Subquery Fallback search
    inner_select = stmt.find(exp.Select)
    if inner_select:
        return inner_select

    return None


def _mask_string_literals(sql_text: str) -> str:
    """Replaces string literals with single spaces while keeping backtick identifiers intact."""
    return _STRING_LITERAL_RE.sub(" ", sql_text)


def _is_where_false_stmt(stmt: str) -> bool:
    """Returns True when a statement terminates with a schema-only ``WHERE FALSE`` filter."""
    masked = _mask_string_literals(stmt).rstrip().rstrip(";").rstrip()
    return bool(_WHERE_FALSE_END_RE.search(masked))


def _split_sql_statements(sql_text: str) -> list[str]:
    """Splits SQL on top-level semicolons outside literals, backticks, comments, and parens."""
    statements: list[str] = []
    start = 0
    paren_depth = 0
    for match in _STMT_SPLIT_RE.finditer(sql_text):
        delim = match.group(2)
        if delim is None:
            continue
        if delim == "(":
            paren_depth += 1
        elif delim == ")":
            paren_depth = max(0, paren_depth - 1)
        elif delim == ";" and paren_depth == 0:
            stmt = sql_text[start : match.start()].strip()
            if stmt:
                statements.append(stmt)
            start = match.end()
    tail = sql_text[start:].strip()
    if tail:
        statements.append(tail)
    return statements


def _unwrap_control_flow_prefix(stmt: str) -> str:
    """Strips leading BigQuery procedural prefixes (BEGIN, ELSE, IF...THEN, EXCEPTION...THEN)."""
    current = stmt.strip()
    while current:
        block_m = re.match(
            r"^(?:BEGIN(?!\s+TRANSACTION\b)|ELSE|LOOP)\b\s*",
            current,
            re.IGNORECASE,
        )
        if block_m:
            current = current[block_m.end() :].lstrip()
            continue
        cond_m = re.match(r"^(?:IF|ELSEIF|EXCEPTION|WHEN)\s+", current, re.IGNORECASE)
        if cond_m:
            paren_depth = 0
            case_depth = 0
            then_end: int | None = None
            for match in _CTRL_THEN_RE.finditer(current, cond_m.end()):
                delim = match.group(2)
                kw = match.group(3)
                if delim == "(":
                    paren_depth += 1
                elif delim == ")":
                    paren_depth = max(0, paren_depth - 1)
                elif kw and paren_depth == 0:
                    kw_upper = kw.upper()
                    if kw_upper == "CASE":
                        case_depth += 1
                    elif kw_upper == "END" and case_depth > 0:
                        case_depth -= 1
                    elif kw_upper == "THEN" and case_depth == 0:
                        then_end = match.end()
                        break
            if then_end is not None:
                current = current[then_end:].lstrip()
                continue
        break
    return current


def _select_target_statement(clean: str) -> tuple[str, list[str]]:
    """Selects the primary executable SQL statement and fallback candidates for a script."""
    stmts = [u for raw in _split_sql_statements(clean) if (u := _unwrap_control_flow_prefix(raw))]
    if len(stmts) <= 1 and not any(
        k in clean.upper() for k in ("BEGIN", "EXCEPTION", "ALTER TABLE", "ALTER COLUMN", "END;")
    ):
        single = stmts[0] if stmts else clean
        return single, ([] if _is_where_false_stmt(single) else [single])

    target_ident = r"[`\w.:\-]+"
    typed_insert_re = re.compile(
        rf"^\s*INSERT\s+INTO\s+{target_ident}(?:\s*\([^)]*\))?\s+(?:\(\s*)?(?:WITH|SELECT)\b",
        re.IGNORECASE | re.DOTALL,
    )
    temp_staging_re = re.compile(
        r"^\s*CREATE\s+(?:OR\s+REPLACE\s+)?TEMP(?:ORARY)?\s+TABLE\s+_cortex_refresh_staging\s+AS\s+(.+)$",
        re.IGNORECASE | re.DOTALL,
    )
    populated_ddl_or_merge_re = re.compile(
        r"^\s*(?:CREATE\s+(?:OR\s+REPLACE\s+)?(?:TEMP(?:ORARY)?\s+)?(?:TABLE|VIEW)|MERGE)\b",
        re.IGNORECASE,
    )

    non_cold_start: list[str] = []
    cold_start_insert: str | None = None
    saw_where_false = False
    saw_populated_ddl_or_merge = False
    for stmt in stmts:
        if _is_where_false_stmt(stmt):
            saw_where_false = True
            continue
        non_cold_start.append(stmt)
        if (
            saw_where_false
            and not saw_populated_ddl_or_merge
            and cold_start_insert is None
            and typed_insert_re.match(stmt)
        ):
            cold_start_insert = stmt
        elif not temp_staging_re.match(stmt) and populated_ddl_or_merge_re.match(stmt):
            saw_populated_ddl_or_merge = True

    if not non_cold_start:
        return clean, []

    if cold_start_insert is not None:
        return cold_start_insert, [cold_start_insert]

    for stmt in non_cold_start:
        temp_m = temp_staging_re.match(stmt)
        if temp_m:
            selected = temp_m.group(1).strip()
            return selected, [selected]

    fallback_patterns = (
        rf"^\s*MERGE\s+(?:INTO\s+)?{target_ident}\s+(?:(?:AS\s+)?\w+\s+)?USING\b",
        typed_insert_re.pattern,
        r"^\s*CREATE\s+(?:OR\s+REPLACE\s+)?(?:TEMP(?:ORARY)?\s+)?(?:TABLE|VIEW)\b.*?\bAS\s+(?:\(\s*)?(?:WITH|SELECT)\b",
        r"^\s*INSERT\s+INTO\b.*?\bSELECT\b",
        r"^\s*(?:\(\s*)*(?:WITH|SELECT)\b",
    )
    for pattern in fallback_patterns:
        compiled = re.compile(pattern, re.IGNORECASE | re.DOTALL)
        for stmt in non_cold_start:
            if compiled.match(_mask_string_literals(stmt)):
                rest = [s for s in non_cold_start if s != stmt]
                return stmt, [stmt, *rest]

    return clean, non_cold_start


def _extract_fallback_select(candidates: Sequence[str]) -> str | None:
    """Extracts a fallback SELECT/WITH clause from non-cold-start statements if AST parse fails."""
    for cand in candidates:
        if _is_where_false_stmt(cand):
            continue
        stripped = cand.strip()
        if re.match(r"^\s*CREATE\b", stripped, re.IGNORECASE):
            create_paren_m = re.search(
                r"\bAS\s*\(\s*((?:WITH|SELECT)\b.*)\)\s*$",
                stripped,
                re.IGNORECASE | re.DOTALL,
            )
            if create_paren_m:
                return create_paren_m.group(1).strip()
            create_simple_m = re.search(
                r"\bAS\s+((?:WITH|SELECT)\b.*)",
                stripped,
                re.IGNORECASE | re.DOTALL,
            )
            if create_simple_m:
                return create_simple_m.group(1).strip()
        elif re.match(r"^\s*INSERT\b", stripped, re.IGNORECASE):
            ins_m = re.search(
                r"^\s*INSERT\s+INTO\s+[`\w.:\-]+(?:\s*\([^)]*\))?\s*\(?\s*((?:WITH|SELECT)\b.*)",
                stripped,
                re.IGNORECASE | re.DOTALL,
            ) or re.search(r"\s((?:WITH|SELECT)\b.*)", stripped, re.IGNORECASE | re.DOTALL)
            if ins_m:
                extracted = ins_m.group(1).strip()
                if stripped.rstrip().endswith(")") and extracted.count(")") > extracted.count("("):
                    extracted = extracted[:-1].strip()
                return extracted
        elif re.match(r"^\s*MERGE\b", stripped, re.IGNORECASE):
            using_m = re.search(
                r"\bUSING\s*\(\s*((?:WITH|SELECT)\b.*)\)\s*(?:AS\s+)?\w+\s+ON\b",
                stripped,
                re.IGNORECASE | re.DOTALL,
            )
            if using_m:
                return using_m.group(1).strip()
        elif re.match(r"^\s*(?:\(\s*)*(?:WITH|SELECT)\b", stripped, re.IGNORECASE):
            if stripped.startswith("(") and stripped.endswith(")"):
                return stripped[1:-1].strip()
            return stripped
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
    target_sql, fallback_candidates = _select_target_statement(clean)

    try:
        parsed = sqlglot.parse_one(target_sql, read="bigquery")
        if parsed:
            extracted = extract_underlying_select_ast(parsed)
            if extracted:
                return extracted.sql(dialect="bigquery")
    except Exception as e:
        logger.debug("sqlglot AST parse failed for executable query extraction: %s", e)

    fallback = _extract_fallback_select(fallback_candidates)
    if fallback is not None:
        return fallback

    return target_sql


def _unwrap_merge_key_column(expr_node: Any) -> Any:
    """Extracts the base ``exp.Column`` node from a ``MERGE ... ON`` predicate operand."""
    return expr_node if isinstance(expr_node, exp.Column) else None


def _truncate_merge_to_on_stub(merge_sql: str) -> str:
    """Truncates a ``MERGE`` template at its top-level ``WHEN`` so format placeholders parse."""
    try:
        tokens = sqlglot.tokenize(merge_sql, read="bigquery")
    except sqlglot.errors.SqlglotError as e:
        logger.debug("sqlglot MERGE stub tokenization skipped: %s", e)
        return merge_sql

    depth = 0
    case_depth = 0
    for tok in tokens:
        if tok.token_type == sqlglot.TokenType.L_PAREN:
            depth += 1
        elif tok.token_type == sqlglot.TokenType.R_PAREN:
            depth = max(0, depth - 1)
        elif tok.token_type == sqlglot.TokenType.CASE:
            case_depth += 1
        elif tok.token_type == sqlglot.TokenType.END:
            case_depth = max(0, case_depth - 1)
        elif depth == 0 and case_depth == 0 and tok.token_type == sqlglot.TokenType.WHEN:
            return f"{merge_sql[: tok.start]}WHEN MATCHED THEN DELETE"
    return merge_sql


def _collect_merge_statements_from_text(
    sql_text: str,
    statements: list[str],
    *,
    depth: int = 0,
) -> None:
    """Recursively slices ``MERGE`` statements, unwrapping BigQuery ``BEGIN``/``EXECUTE`` tokens."""
    if depth > 8:
        return
    try:
        tokens = sqlglot.tokenize(sql_text, read="bigquery")
    except sqlglot.errors.SqlglotError as e:
        logger.debug("sqlglot tokenization skipped in MERGE statement collection: %s", e)
        return

    stmt_start: int | None = None
    prev_tok: Any = None
    in_exec_immediate = False
    boundary_types = {
        sqlglot.TokenType.SEMICOLON,
        sqlglot.TokenType.BEGIN,
        sqlglot.TokenType.THEN,
        sqlglot.TokenType.ELSE,
    }
    exec_stop_types = {
        sqlglot.TokenType.SEMICOLON,
        sqlglot.TokenType.END,
        sqlglot.TokenType.ELSE,
    }
    for tok in tokens:
        # sqlglot's BigQuery tokenizer folds the body after `EXECUTE` or `COMMAND` (`BEGIN`) into a
        # single STRING token up to the next `;` / block boundary. Unwrap those payloads so nested
        # `MERGE` statements (both static and inside `EXECUTE IMMEDIATE FORMAT(...)`) are parsed.
        if (
            prev_tok is not None
            and prev_tok.token_type == sqlglot.TokenType.COMMAND
            and tok.token_type == sqlglot.TokenType.STRING
            and prev_tok.text.upper() in {"BEGIN", "DECLARE", "EXCEPTION", "WHEN"}
        ):
            _collect_merge_statements_from_text(tok.text, statements, depth=depth + 1)
            prev_tok = tok
            continue

        if (
            prev_tok is not None
            and prev_tok.token_type == sqlglot.TokenType.EXECUTE
            and tok.token_type == sqlglot.TokenType.STRING
            and tok.text.lstrip().upper().startswith("IMMEDIATE")
        ):
            try:
                inner_tokens = sqlglot.tokenize(tok.text, read="bigquery")
            except sqlglot.errors.SqlglotError as e:
                logger.debug("sqlglot EXECUTE IMMEDIATE tokenization skipped: %s", e)
            else:
                for inner_tok in inner_tokens:
                    if (
                        inner_tok.token_type == sqlglot.TokenType.STRING
                        and inner_tok.text.lstrip().upper().startswith("MERGE")
                    ):
                        # Unescape BigQuery FORMAT '%%' literals before parsing the ON predicate.
                        statements.append(
                            _truncate_merge_to_on_stub(inner_tok.text.replace("%%", "%"))
                        )
        elif (
            prev_tok is not None
            and prev_tok.token_type == sqlglot.TokenType.EXECUTE
            and tok.token_type == sqlglot.TokenType.VAR
            and tok.text.upper() == "IMMEDIATE"
        ):
            in_exec_immediate = True
        elif in_exec_immediate:
            if tok.token_type in exec_stop_types:
                in_exec_immediate = False
            elif tok.token_type == sqlglot.TokenType.STRING:
                if tok.text.lstrip().upper().startswith("MERGE"):
                    statements.append(_truncate_merge_to_on_stub(tok.text.replace("%%", "%")))
                in_exec_immediate = False

        if (
            stmt_start is None
            and tok.token_type == sqlglot.TokenType.MERGE
            and (
                prev_tok is None
                or prev_tok.token_type in boundary_types
                or prev_tok.token_type == sqlglot.TokenType.END
                or str(prev_tok.text).upper() in {"BEGIN", "THEN", "ELSE", "END"}
            )
        ):
            stmt_start = tok.start
        elif stmt_start is not None and tok.token_type == sqlglot.TokenType.SEMICOLON:
            statements.append(sql_text[stmt_start : tok.end + 1])
            stmt_start = None
        prev_tok = tok
    if stmt_start is not None:
        statements.append(sql_text[stmt_start:])


def _extract_merge_statements_via_tokens(clean_query: str) -> list[str]:
    """Slices individual ``MERGE`` statements, including ``BEGIN`` and ``EXECUTE IMMEDIATE``."""
    statements: list[str] = []
    _collect_merge_statements_from_text(clean_query, statements)
    return statements


def extract_merge_on_keys_ast(
    clean_query: str,
    target_table: str | None = None,
) -> list[str]:
    """Extracts primary key names from ``MERGE ... ON`` predicates via ``sqlglot`` AST.

    Args:
        clean_query: Comment-stripped SQL query or script.
        target_table: Optional unqualified or qualified target table name used to restrict
            extraction when a script contains multiple ``MERGE`` statements.
    """
    expected_table = target_table.strip("`").split(".")[-1].lower() if target_table else None
    try:
        merge_statements = _extract_merge_statements_via_tokens(clean_query)
    except sqlglot.errors.SqlglotError as e:
        logger.debug("sqlglot MERGE tokenization skipped: %s", e)
        return []

    keys: list[str] = []
    seen_lower: set[str] = set()
    for merge_sql in merge_statements:
        try:
            parsed = sqlglot.parse_one(merge_sql, read="bigquery")
        except Exception as e:
            logger.debug("sqlglot MERGE AST parse skipped: %s", e)
            continue
        if not isinstance(parsed, exp.Merge):
            continue
        target_node = parsed.this
        if (
            expected_table
            and isinstance(target_node, exp.Table)
            and target_node.name
            and "%" not in target_node.name
            and target_node.name.lower() != expected_table
        ):
            continue
        on_expr = parsed.args.get("on")
        if on_expr is None:
            continue
        using_node = parsed.args.get("using")
        target_alias = (target_node.alias_or_name if target_node else "").lower()
        source_alias = (using_node.alias_or_name if using_node else "").lower()

        for eq_node in on_expr.find_all(exp.EQ, bfs=False):
            left_col = _unwrap_merge_key_column(eq_node.left)
            right_col = _unwrap_merge_key_column(eq_node.right)
            if left_col is None or right_col is None:
                continue
            left_name = left_col.name
            right_name = right_col.name
            if not left_name or left_name.lower() != right_name.lower():
                continue
            left_tbl = (left_col.table or "").lower()
            right_tbl = (right_col.table or "").lower()
            alias_pair = {left_tbl, right_tbl}
            if target_alias and source_alias and alias_pair != {target_alias, source_alias}:
                continue
            if left_name.lower() not in seen_lower:
                seen_lower.add(left_name.lower())
                keys.append(left_name)
    return keys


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

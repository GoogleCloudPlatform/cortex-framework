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

"""Unit tests for sql_rewriter service using sqlglot."""

import pytest
import sqlglot

from common.services.sql_rewriter import (
    build_inlined_product_query,
    extract_executable_query,
    extract_merge_on_keys_ast,
    format_sql,
    strip_sql_comments,
)


def test_strip_sql_comments() -> None:
    """Verify single and multi-line comments are stripped."""
    sql = """
    /* Multi-line
       Comment */
    SELECT 1 -- inline comment
    FROM table
    """
    cleaned = strip_sql_comments(sql)
    assert "/*" not in cleaned
    assert "--" not in cleaned
    assert "SELECT 1" in cleaned
    assert "FROM table" in cleaned

    quoted = "SELECT '--not-a-comment' AS a, \"/* also not */\" AS b, `--bt` AS c -- real comment"
    assert strip_sql_comments(quoted) == (
        "SELECT '--not-a-comment' AS a, \"/* also not */\" AS b, `--bt` AS c"
    )


def test_extract_executable_query_declarative() -> None:
    """Verify declarative queries are returned cleanly."""
    sql = "SELECT mandt, kunnr FROM `proj.ds.tbl` WHERE active = TRUE"
    assert extract_executable_query(sql) == sql


def test_extract_executable_query_procedural() -> None:
    """Verify procedural CREATE TABLE AS SELECT returns executable SELECT AST."""
    sql = """
    CREATE OR REPLACE TABLE `proj.ds.kna1` (
      mandt STRING,
      kunnr STRING
    )
    OPTIONS(description="Customer Master")
    AS SELECT
      kna1.mandt,
      kna1.kunnr
    FROM `proj.raw.kna1` AS kna1;

    ALTER TABLE `proj.ds.kna1` SET OPTIONS(description="Updated");
    """
    exec_sql = extract_executable_query(sql)
    assert exec_sql is not None
    assert exec_sql.startswith("SELECT")
    assert "kna1.mandt" in exec_sql
    assert "ALTER TABLE" not in exec_sql


def test_build_inlined_product_query_single_and_multi() -> None:
    """Verify build_inlined_product_query creates inlined CTEs and strips qualifiers."""
    prod_sql = """
    WITH date_dimension AS (
      SELECT dt AS date FROM UNNEST([CURRENT_DATE()]) AS dt
    )
    SELECT
      kna1.mandt AS client_mandt,
      kna1.kunnr AS customer_number,
      adrc.name1 AS customer_name
    FROM `cortex_foundations.kna1` AS kna1
    LEFT JOIN `cortex_foundations.adrc` AS adrc
      ON kna1.adrnr = adrc.addrnumber
    """

    foundation_sqls = {
        "kna1": "SELECT mandt, kunnr, adrnr FROM `raw.kna1`",
        "adrc": "SELECT addrnumber, name1 FROM `raw.adrc`",
        "unrelated": "SELECT 1",
    }

    inlined = build_inlined_product_query(prod_sql, foundation_sqls)
    assert inlined is not None
    assert "kna1 AS (" in inlined
    assert "adrc AS (" in inlined
    assert "unrelated AS (" not in inlined
    assert "`cortex_foundations.kna1`" not in inlined
    assert "`cortex_foundations.adrc`" not in inlined


def test_build_inlined_product_query_3tuple_disambiguation_and_colon_project() -> None:
    """Verify 3-tuple (project_id, dataset_id, table_name) disambiguates same-named tables
    across GCP projects including legacy ':' domain-scoped project IDs, while skipping
    unqualified local WITH CTEs of the same name.
    """
    prod_sql = """
    WITH orders AS (
      SELECT 'local' AS region, order_id FROM `raw_local.orders`
    )
    SELECT
      eu.order_id AS eu_order_id,
      us.order_id AS us_order_id,
      local_cte.order_id AS local_order_id
    FROM `example.com:eu-proj.sales_ds.orders` AS eu
    JOIN `us-proj.sales_ds.orders` AS us
      ON eu.order_id = us.order_id
    LEFT JOIN orders AS local_cte
      ON eu.order_id = local_cte.order_id
    """
    upstream = {
        ("example.com:eu-proj", "sales_ds", "orders"): (
            "SELECT order_id FROM `example.com:eu-proj.raw.orders`"
        ),
        ("us-proj", "sales_ds", "orders"): "SELECT order_id FROM `us-proj.raw.orders`",
    }
    inlined = build_inlined_product_query(prod_sql, upstream)
    assert "example_com_eu_proj__sales_ds__orders AS (" in inlined
    assert "us_proj__sales_ds__orders AS (" in inlined
    # Local WITH CTE 'orders' remains intact and is not overwritten by upstream 'orders'.
    assert "orders AS (" in inlined
    assert "LEFT JOIN orders AS local_cte" in inlined


def test_build_inlined_product_query_transitive_multi_hop_ordering() -> None:
    """Verify upstream CTEs are emitted bottom-up when a consumption product queries a
    source-aligned product that itself queries a foundation table.
    """
    consumption_sql = "SELECT c.customer_id, c.name FROM `prod_proj.crm_ds.customers` AS c"
    upstream = {
        ("prod_proj", "crm_ds", "customers"): (
            "SELECT a.id AS customer_id, a.name FROM `fnd_proj.fnd_ds.accounts` AS a"
        ),
        ("fnd_proj", "fnd_ds", "accounts"): "SELECT id, name FROM `raw_proj.raw_ds.Account`",
    }
    inlined = build_inlined_product_query(consumption_sql, upstream)
    accounts_pos = inlined.find("accounts AS (")
    customers_pos = inlined.find("customers AS (")
    assert accounts_pos != -1
    assert customers_pos != -1
    assert accounts_pos < customers_pos


def test_format_sql() -> None:
    """Verify format_sql formats and indents BigQuery queries cleanly."""
    raw = "SELECT a, b, CASE WHEN c = 1 THEN 'X' ELSE 'Y' END AS col FROM tbl WHERE active = TRUE"
    formatted = format_sql(raw)
    assert formatted is not None
    assert "\n" in formatted
    assert "SELECT" in formatted
    assert "CASE" in formatted
    assert "FROM tbl" in formatted


def test_extract_executable_query_create_view() -> None:
    """Verify CREATE VIEW AS SELECT extracts underlying SELECT query."""
    sql = "CREATE VIEW `proj.ds.v_customers` AS SELECT id, name FROM `proj.raw.cust`"
    exec_sql = extract_executable_query(sql)
    assert exec_sql is not None
    assert exec_sql.startswith("SELECT")
    assert "id, name" in exec_sql
    assert "CREATE VIEW" not in exec_sql


def test_extract_executable_query_merge_subquery() -> None:
    """Verify MERGE USING (SELECT ...) extracts inner SELECT subquery."""
    sql = """
    MERGE `foundations.accounts` T
    USING (
      SELECT id, name, annual_revenue FROM `raw.accounts`
      QUALIFY ROW_NUMBER() OVER(PARTITION BY id ORDER BY updated_at DESC) = 1
    ) S
    ON T.id = S.id
    WHEN MATCHED THEN UPDATE SET name = S.name
    WHEN NOT MATCHED THEN INSERT (id, name, annual_revenue) VALUES (S.id, S.name, S.annual_revenue);
    """
    exec_sql = extract_executable_query(sql)
    assert exec_sql is not None
    assert exec_sql.startswith("SELECT")
    assert "annual_revenue" in exec_sql
    assert "MERGE" not in exec_sql


def test_extract_executable_query_merge_table() -> None:
    """Verify MERGE USING raw_table converts to SELECT * FROM raw_table."""
    sql = "MERGE `fnd.tbl` T USING `raw.tbl` S ON T.id = S.id WHEN MATCHED THEN UPDATE SET x = S.x;"
    exec_sql = extract_executable_query(sql)
    assert exec_sql is not None
    assert "SELECT" in exec_sql
    assert "FROM `raw.tbl`" in exec_sql


def test_extract_executable_query_insert_into_select() -> None:
    """Verify INSERT INTO ... SELECT and RLS cold-start scripts extract the source SELECT."""
    sql = (
        "INSERT INTO `fnd.trips` (id, fare) "
        "SELECT trip_id, fare_amount FROM `raw.trips` WHERE fare > 0"
    )
    exec_sql = extract_executable_query(sql)
    assert exec_sql is not None
    assert exec_sql.startswith("SELECT")
    assert "trip_id, fare_amount" in exec_sql
    assert "INSERT INTO" not in exec_sql

    rls_cold_start_sql = """
    BEGIN
      CREATE TABLE `proj.cdc.vbpa`
      OPTIONS(description='test')
      AS SELECT `mandt`, `vbeln`, `posnr` FROM `proj.raw.vbpa` WHERE FALSE;

      INSERT INTO `proj.cdc.vbpa` (`mandt`, `vbeln`, `posnr`)
      SELECT
        COALESCE(`mandt`, '') AS `mandt`,
        COALESCE(`vbeln`, '') AS `vbeln`,
        COALESCE(`posnr`, '000000') AS `posnr`
      FROM `proj.raw.vbpa`;
    END;
    """
    rls_exec = extract_executable_query(rls_cold_start_sql)
    assert rls_exec is not None
    assert rls_exec.startswith("SELECT")
    assert "COALESCE(`posnr`, '000000') AS `posnr`" in rls_exec
    assert "INSERT INTO" not in rls_exec


@pytest.mark.parametrize(
    "project_id",
    ["proj", "corp.com:proj"],
)
def test_extract_executable_query_governed_non_cdc_cold_start_and_day2(
    project_id: str,
) -> None:
    """Verify governed non-CDC scripts extract populated SELECT rather than WHERE FALSE."""
    script = f"""
    BEGIN
      BEGIN TRANSACTION;
        DELETE FROM `{project_id}.cdc.vbpa` WHERE TRUE;
        INSERT INTO `{project_id}.cdc.vbpa` (`mandt`, `vbeln`)
        SELECT `mandt`, `vbeln` FROM `{project_id}.raw.vbpa`;
      COMMIT TRANSACTION;
    EXCEPTION WHEN ERROR THEN
      CREATE TABLE `{project_id}.cdc.vbpa`
      OPTIONS(description='test')
      AS SELECT * FROM (
        SELECT `mandt`, `vbeln` FROM `{project_id}.raw.vbpa`
      ) WHERE FALSE;

      ALTER TABLE `{project_id}.cdc.vbpa`
      ADD ROW ACCESS POLICY `pol` ON (`mandt`) GRANT TO ('allAuthenticatedUsers')
      FILTER USING (TRUE);

      INSERT INTO `{project_id}.cdc.vbpa` (`mandt`, `vbeln`)
      SELECT `mandt`, `vbeln` FROM `{project_id}.raw.vbpa`;
    END;
    """
    exec_sql = extract_executable_query(script)
    assert exec_sql is not None
    assert "WHERE FALSE" not in exec_sql
    assert "INSERT INTO" not in exec_sql
    assert f"`{project_id}.raw.vbpa`" in exec_sql
    assert exec_sql.startswith("SELECT")


@pytest.mark.parametrize(
    ("script", "expected_exact", "forbidden_substring"),
    [
        pytest.param(
            """
            BEGIN
              CREATE TABLE `corp.com:proj.fnd.vbpa`
              OPTIONS(description='cold start')
              AS SELECT * FROM `corp.com:proj.raw.vbpa` WHERE FALSE;

              CREATE OR REPLACE TABLE `corp.com:proj.fnd.vbpa`
              AS SELECT `vbeln`, `posnr` FROM `corp.com:proj.raw.vbpa`;
            END;
            """,
            "SELECT `vbeln`, `posnr` FROM `corp.com:proj.raw.vbpa`",
            None,
            id="create_fallback_skips_where_false",
        ),
        pytest.param(
            """
            BEGIN
              CREATE TABLE `corp.com:proj.fnd.orders`
              AS SELECT * FROM `corp.com:proj.raw.orders` WHERE FALSE;

              SELECT `order_id`, `amount` FROM `corp.com:proj.raw.orders`;
            END;
            """,
            "SELECT `order_id`, `amount` FROM `corp.com:proj.raw.orders`",
            None,
            id="select_fallback_skips_where_false",
        ),
        pytest.param(
            """
            BEGIN
              INSERT INTO `corp.com:proj.fnd.vbpa` (`vbeln`)
              SELECT `vbeln` FROM `corp.com:proj.raw.vbpa` WHERE FALSE;

              CREATE OR REPLACE TABLE `corp.com:proj.fnd.vbpa`
              AS SELECT `vbeln`, `posnr` FROM `corp.com:proj.raw.vbpa`;
            END;
            """,
            "SELECT `vbeln`, `posnr` FROM `corp.com:proj.raw.vbpa`",
            None,
            id="insert_where_false_skipped",
        ),
        pytest.param(
            """
            BEGIN
              CREATE TABLE `corp.com:proj.fnd.t`
              AS (SELECT `id` FROM `corp.com:proj.raw.t` WHERE FALSE);

              INSERT INTO `corp.com:proj.fnd.t` (`id`, `name`)
              SELECT `id`, `name` FROM `corp.com:proj.raw.t`;
            END;
            """,
            "SELECT `id`, `name` FROM `corp.com:proj.raw.t`",
            None,
            id="paren_cold_start_insert",
        ),
        pytest.param(
            """
            BEGIN
              CREATE TABLE `corp.com:proj.fnd.t`
              AS (SELECT `id` FROM `corp.com:proj.raw.t` WHERE FALSE);

              INSERT INTO `corp.com:proj.fnd.t` (`id`)
              SELECT `id` FROM `corp.com:proj.raw.t` WHERE FALSE;

              CREATE OR REPLACE TABLE `corp.com:proj.fnd.t`
              AS SELECT `id`, `name` FROM `corp.com:proj.raw.t`;
            END;
            """,
            "SELECT `id`, `name` FROM `corp.com:proj.raw.t`",
            None,
            id="double_where_false_before_populated_create",
        ),
        pytest.param(
            """
            BEGIN
              CREATE TABLE `corp.com:proj.fnd.vbpa`
              AS (SELECT * FROM `corp.com:proj.raw.vbpa` WHERE FALSE);

              CREATE OR REPLACE TABLE `corp.com:proj.fnd.vbpa`
              AS (
                SELECT `id` FROM `corp.com:proj.raw.a`
                UNION ALL
                SELECT `id` FROM `corp.com:proj.raw.b`
              );
            END;
            """,
            (
                "SELECT `id` FROM `corp.com:proj.raw.a` UNION ALL "
                "SELECT `id` FROM `corp.com:proj.raw.b`"
            ),
            None,
            id="paren_ctas_union_all",
        ),
        pytest.param(
            """
            BEGIN
              SET _cortex_target_type = (
                SELECT table_type FROM `corp.com:proj.fnd.INFORMATION_SCHEMA.TABLES`
              );
              CREATE TABLE `corp.com:proj.fnd.orders`
              AS (SELECT * FROM `corp.com:proj.raw.orders` WHERE FALSE);

              CREATE OR REPLACE TABLE `corp.com:proj.fnd.orders`
              AS WITH c AS (
                SELECT `order_id`, `amount` FROM `corp.com:proj.raw.orders`
              )
              SELECT `order_id`, `amount` FROM c;
            END;
            """,
            (
                "WITH c AS (SELECT `order_id`, `amount` FROM `corp.com:proj.raw.orders`) "
                "SELECT `order_id`, `amount` FROM c"
            ),
            "INFORMATION_SCHEMA",
            id="set_preamble_with_ctas",
        ),
        pytest.param(
            """
            BEGIN
              SET _cortex_target_type = (
                SELECT table_type FROM `corp.com:proj.fnd.INFORMATION_SCHEMA.TABLES`
              );
              CREATE TABLE `corp.com:proj.fnd.orders`
              AS (SELECT * FROM `corp.com:proj.raw.orders` WHERE FALSE);

              CREATE OR REPLACE TABLE `corp.com:proj.fnd.orders`
              AS (
                WITH c AS (
                  SELECT `order_id`, `amount` FROM `corp.com:proj.raw.orders`
                )
                SELECT `order_id`, `amount` FROM c
              );
            END;
            """,
            (
                "WITH c AS (SELECT `order_id`, `amount` FROM `corp.com:proj.raw.orders`) "
                "SELECT `order_id`, `amount` FROM c"
            ),
            "INFORMATION_SCHEMA",
            id="set_preamble_paren_with_ctas",
        ),
        pytest.param(
            """
            BEGIN
              SET _cortex_target_type = (
                SELECT table_type FROM `corp.com:proj.fnd.INFORMATION_SCHEMA.TABLES`
              );
              CREATE TABLE `corp.com:proj.fnd.orders`
              AS (SELECT * FROM `corp.com:proj.raw.orders` WHERE FALSE);

              SELECT `order_id`, `amount` FROM `corp.com:proj.raw.orders`;
            END;
            """,
            "SELECT `order_id`, `amount` FROM `corp.com:proj.raw.orders`",
            "INFORMATION_SCHEMA",
            id="set_preamble_trailing_select",
        ),
        pytest.param(
            """
            BEGIN
              CREATE TABLE IF NOT EXISTS `corp.com:proj.fnd.t`
              AS SELECT `id`, `b` FROM `corp.com:proj.raw.t` WHERE FALSE;

              CREATE OR REPLACE TABLE `corp.com:proj.fnd.t`
              AS SELECT `id`, REPLACE(`b`, ';', ',') AS `b` FROM `corp.com:proj.raw.t`;
            END;
            """,
            "SELECT `id`, REPLACE(`b`, ';', ',') AS `b` FROM `corp.com:proj.raw.t`",
            None,
            id="semicolon_literal_in_populated_ctas",
        ),
        pytest.param(
            """
            BEGIN
              CREATE TABLE IF NOT EXISTS `corp.com:proj.fnd.t`
              AS SELECT `id`, `b` FROM `corp.com:proj.raw.t` WHERE FALSE;

              CREATE OR REPLACE TABLE `corp.com:proj.fnd.t`
              AS SELECT `id`, REPLACE(`b`, ';', ',') AS `b` FROM `corp.com:proj.raw.t`
              WHERE 1 = 1 SYNTAX ERROR FALLBACK;
            END;
            """,
            (
                "SELECT `id`, REPLACE(`b`, ';', ',') AS `b` FROM `corp.com:proj.raw.t`\n"
                "              WHERE 1 = 1 SYNTAX ERROR FALLBACK"
            ),
            None,
            id="post_parse_fallback_skips_where_false_and_keeps_semicolon_literal",
        ),
    ],
)
def test_extract_executable_query_skips_where_false_in_create_and_select_fallbacks(
    script: str,
    expected_exact: str,
    forbidden_substring: str | None,
) -> None:
    """Verify procedural statement extraction skips cold-start WHERE FALSE and SET subqueries."""
    exec_sql = extract_executable_query(script)
    assert exec_sql == expected_exact
    assert "WHERE FALSE" not in exec_sql
    if forbidden_substring is not None:
        assert forbidden_substring not in exec_sql


def test_extract_merge_on_keys_ast_handles_unfolded_execute_immediate_after_else() -> None:
    """Verify EXECUTE IMMEDIATE FORMAT('MERGE ...') right after ELSE extracts ON keys."""
    script = (
        "BEGIN\n"
        "  IF TRUE THEN SELECT 1;\n"
        '  ELSE EXECUTE IMMEDIATE FORMAT("MERGE `p.ds.t` T USING _stg S '
        'ON T.`id` = S.`id` WHEN MATCHED THEN UPDATE SET %s", _u);\n'
        "  END IF;\n"
        "END;"
    )
    assert extract_merge_on_keys_ast(script) == ["id"]


def test_extract_executable_query_and_inline_domain_scoped_project_ids() -> None:
    """Verify domain-scoped colon project IDs work in MERGE, INSERT, and CTE inlining."""
    merge_script = """
    BEGIN
      MERGE INTO `corp.com:proj.cdc.vbpa` T
      USING (
        SELECT `mandt`, `vbeln` FROM `corp.com:proj.raw.vbpa`
      ) S
      ON T.`mandt` = S.`mandt` AND T.`vbeln` = S.`vbeln`
      WHEN MATCHED THEN UPDATE SET T.`vbeln` = S.`vbeln`;
    END;
    """
    merge_exec = extract_executable_query(merge_script)
    assert merge_exec is not None
    assert merge_exec.startswith("SELECT")
    assert "`corp.com:proj.raw.vbpa`" in merge_exec

    insert_compact_cols_script = """
    BEGIN
      INSERT INTO `corp.com:proj.cdc.vbpa`(`mandt`, `vbeln`)
      SELECT `mandt`, `vbeln` FROM `corp.com:proj.raw.vbpa`;
    END;
    """
    insert_exec = extract_executable_query(insert_compact_cols_script)
    assert insert_exec is not None
    assert insert_exec.startswith("SELECT")
    assert "`corp.com:proj.raw.vbpa`" in insert_exec

    inlined = build_inlined_product_query(
        "SELECT o.`vbeln` FROM `corp.com:proj.fnd.vbpa` AS o",
        {("corp.com:proj", "fnd", "vbpa"): merge_script},
    )
    assert "WITH vbpa AS" in inlined
    assert "corp.com:proj.fnd.vbpa" not in inlined
    assert "`corp.com:proj.raw.vbpa`" in inlined


def test_build_inlined_product_query_unaliased_colliding_table_names_and_scopes() -> None:
    """Covers [M-03] & [L-03]: joining identically named tables from distinct datasets
    without explicit SQL aliases omits duplicate AS <name> aliases and rewrites qualified
    column prefixes, while preserving mixed aliases, UNION ALL scopes, and TEMP UDF preambles.
    """
    import sqlglot
    from sqlglot import exp

    upstream = {
        ("proj", "ds1", "orders"): "SELECT 1 AS id, 10 AS amt",
        ("proj", "ds2", "orders"): "SELECT 1 AS id, 20 AS amt",
    }

    # 1. Both unaliased in same SELECT scope -> zero duplicate AS orders aliases
    q_unaliased = (
        "SELECT proj.ds1.orders.id, proj.ds2.orders.amt "
        "FROM proj.ds1.orders "
        "JOIN proj.ds2.orders ON proj.ds1.orders.id = proj.ds2.orders.id"
    )
    inlined_1 = build_inlined_product_query(q_unaliased, upstream)
    parsed_1 = sqlglot.parse_one(inlined_1, read="bigquery")
    main_tables_1 = [t for t in parsed_1.find_all(exp.Table) if t.find_ancestor(exp.CTE) is None]
    assert [t.name for t in main_tables_1] == ["ds1__orders", "ds2__orders"]
    assert all(not t.alias for t in main_tables_1)
    assert "ds1__orders.id" in inlined_1
    assert "ds2__orders.amt" in inlined_1

    # 2. Mixed aliased + unaliased -> o1 preserved, unaliased orders strips proj.ds2. from column
    q_mixed = (
        "SELECT o1.id, proj.ds2.orders.amt "
        "FROM proj.ds1.orders AS o1 "
        "JOIN proj.ds2.orders ON o1.id = proj.ds2.orders.id"
    )
    inlined_2 = build_inlined_product_query(q_mixed, upstream)
    parsed_2 = sqlglot.parse_one(inlined_2, read="bigquery")
    main_cols_2 = [c for c in parsed_2.find_all(exp.Column) if c.find_ancestor(exp.CTE) is None]
    assert all(c.args.get("db") is None and c.args.get("catalog") is None for c in main_cols_2)
    assert "orders.amt" in inlined_2

    # 3. UNION ALL branches have independent FROM scopes -> orders.id works in both branches
    q_union = (
        "SELECT orders.id FROM proj.ds1.orders UNION ALL SELECT orders.id FROM proj.ds2.orders"
    )
    inlined_3 = build_inlined_product_query(q_union, upstream)
    sqlglot.parse_one(inlined_3, read="bigquery")
    assert inlined_3.count("AS orders") == 2

    # 4. CREATE TEMP FUNCTION preamble + trailing SELECT keeps preamble before WITH CTE
    q_udf = (
        "CREATE TEMP FUNCTION dbl(x INT64) RETURNS INT64 AS (x * 2);\n"
        "SELECT dbl(o.amt) AS v FROM proj.ds1.orders AS o"
    )
    inlined_4 = build_inlined_product_query(q_udf, upstream)
    stmts_4 = [s for s in sqlglot.parse(inlined_4, read="bigquery") if s is not None]
    assert len(stmts_4) == 2
    assert inlined_4.index("CREATE TEMPORARY FUNCTION") < inlined_4.index("WITH ds1__orders AS")


def test_build_inlined_product_query_correlated_subqueries_shadowing_and_merge() -> None:
    """Covers Round 2 [M-01]: correlated EXISTS subqueries (single & collided),
    inner-scope shadowing, and MERGE ... WHEN MATCHED THEN UPDATE / INSERT.
    """
    import sqlglot
    from sqlglot import exp

    single_upstream = {
        ("proj", "ds1", "orders"): "SELECT 1 AS id, 10 AS amt",
    }
    collided_upstream = {
        ("proj", "ds1", "orders"): "SELECT 1 AS id, 10 AS amt",
        ("proj", "ds2", "orders"): "SELECT 1 AS id, 20 AS amt",
    }

    # 1. Correlated EXISTS referencing single outer foundation table
    q_corr_single = (
        "SELECT orders.id "
        "FROM `proj`.`ds1`.`orders` "
        "WHERE EXISTS ("
        "  SELECT 1 FROM `proj`.`raw`.`audit` AS a "
        "  WHERE a.id = `proj`.`ds1`.`orders`.id"
        ")"
    )
    inlined_corr_1 = build_inlined_product_query(q_corr_single, single_upstream)
    parsed_corr_1 = sqlglot.parse_one(inlined_corr_1, read="bigquery")
    exists_cols_1 = list(parsed_corr_1.find(exp.Exists).find_all(exp.Column))  # type: ignore[union-attr]
    assert all(c.args.get("db") is None and c.args.get("catalog") is None for c in exists_cols_1)
    assert {(c.table, c.name) for c in exists_cols_1} == {("a", "id"), ("orders", "id")}

    # 2. Correlated EXISTS referencing collided outer ds1__orders and ds2__orders
    q_corr_collided = (
        "SELECT `proj`.`ds1`.`orders`.id "
        "FROM `proj`.`ds1`.`orders` "
        "JOIN `proj`.`ds2`.`orders` ON `proj`.`ds1`.`orders`.id = `proj`.`ds2`.`orders`.id "
        "WHERE EXISTS ("
        "  SELECT 1 FROM `proj`.`raw`.`audit` AS a "
        "  WHERE a.id = `proj`.`ds1`.`orders`.id AND a.amt = `proj`.`ds2`.`orders`.amt"
        ")"
    )
    inlined_corr_2 = build_inlined_product_query(q_corr_collided, collided_upstream)
    parsed_corr_2 = sqlglot.parse_one(inlined_corr_2, read="bigquery")
    exists_cols_2 = list(parsed_corr_2.find(exp.Exists).find_all(exp.Column))  # type: ignore[union-attr]
    assert all(c.args.get("db") is None and c.args.get("catalog") is None for c in exists_cols_2)
    assert {(c.table, c.name) for c in exists_cols_2} == {
        ("a", "id"),
        ("ds1__orders", "id"),
        ("a", "amt"),
        ("ds2__orders", "amt"),
    }

    # 3a. Inner-scope shadowing: inner EXISTS binds its own proj.ds1.orders
    q_shadow_inner_tbl = (
        "SELECT `proj`.`ds1`.`orders`.id "
        "FROM `proj`.`ds1`.`orders` "
        "JOIN `proj`.`ds2`.`orders` ON `proj`.`ds1`.`orders`.id = `proj`.`ds2`.`orders`.id "
        "WHERE EXISTS ("
        "  SELECT 1 FROM `proj`.`ds1`.`orders` "
        "  WHERE `proj`.`ds1`.`orders`.id = 99"
        ")"
    )
    inlined_shadow_1 = build_inlined_product_query(q_shadow_inner_tbl, collided_upstream)
    parsed_shadow_1 = sqlglot.parse_one(inlined_shadow_1, read="bigquery")
    exists_cols_s1 = list(parsed_shadow_1.find(exp.Exists).find_all(exp.Column))  # type: ignore[union-attr]
    assert {(c.table, c.name) for c in exists_cols_s1} == {("orders", "id")}

    # 3b. Inner-scope shadowing: inner EXISTS binds alias `AS orders` (not captured)
    q_shadow_alias = (
        "SELECT orders.id "
        "FROM `proj`.`ds1`.`orders` "
        "WHERE EXISTS ("
        "  SELECT 1 FROM `proj`.`raw`.`audit` AS orders "
        "  WHERE orders.audit_id = 1 AND `proj`.`ds1`.`orders`.id = 2"
        ")"
    )
    inlined_shadow_2 = build_inlined_product_query(q_shadow_alias, single_upstream)
    parsed_shadow_2 = sqlglot.parse_one(inlined_shadow_2, read="bigquery")
    exists_cols_s2 = list(parsed_shadow_2.find(exp.Exists).find_all(exp.Column))  # type: ignore[union-attr]
    qualified_s2 = [c for c in exists_cols_s2 if c.name == "id"]
    assert len(qualified_s2) == 1
    assert qualified_s2[0].args.get("db") is not None

    # 4. MERGE INTO ... USING ... WHEN MATCHED THEN UPDATE SET ... WHEN NOT MATCHED THEN INSERT
    q_merge = (
        "MERGE INTO `proj`.`tgt`.`dest` AS d "
        "USING `proj`.`ds1`.`orders` "
        "ON d.id = `proj`.`ds1`.`orders`.id "
        "WHEN MATCHED THEN UPDATE SET d.amt = `proj`.`ds1`.`orders`.amt "
        "WHEN NOT MATCHED THEN INSERT (id, amt) "
        "VALUES (`proj`.`ds1`.`orders`.id, `proj`.`ds1`.`orders`.amt)"
    )
    inlined_merge = build_inlined_product_query(q_merge, single_upstream)
    parsed_merge = sqlglot.parse_one(inlined_merge, read="bigquery")
    merge_cols = [c for c in parsed_merge.find_all(exp.Column) if c.find_ancestor(exp.CTE) is None]
    assert all(c.args.get("db") is None and c.args.get("catalog") is None for c in merge_cols)
    upd_node = parsed_merge.find(exp.Update)
    assert upd_node is not None
    upd_cols = list(upd_node.find_all(exp.Column))
    assert {(c.table, c.name) for c in upd_cols} == {("d", "amt"), ("orders", "amt")}


def test_build_inlined_product_query_preserves_with_recursive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verifies WITH RECURSIVE is preserved in both sqlglot AST and regex fallback paths."""
    import common.services.sql_rewriter as sql_rewriter_mod

    recursive_query = """
    WITH RECURSIVE hierarchy AS (
      SELECT node_id, parent_id, 0 AS depth
      FROM `p.fnd.org_nodes`
      WHERE parent_id IS NULL
      UNION ALL
      SELECT c.node_id, c.parent_id, h.depth + 1 AS depth
      FROM `p.fnd.org_nodes` AS c
      INNER JOIN hierarchy AS h
        ON c.parent_id = h.node_id
    )
    SELECT * FROM hierarchy
    """
    upstream = {("p", "fnd", "org_nodes"): "SELECT node_id, parent_id FROM `p.raw.org_nodes`"}

    inlined_ast = build_inlined_product_query(recursive_query, upstream)
    assert inlined_ast.lstrip().upper().startswith("WITH RECURSIVE")
    parsed = sqlglot.parse_one(inlined_ast, read="bigquery")
    with_clause = parsed.args.get("with_")
    assert with_clause is not None
    assert with_clause.args.get("recursive") is True
    cte_names = [cte.alias_or_name for cte in with_clause.expressions]
    assert cte_names == ["org_nodes", "hierarchy"]
    assert "p.fnd.org_nodes" not in inlined_ast

    def _raise_parse(*args: object, **kwargs: object) -> None:
        raise RuntimeError("forced sqlglot failure for fallback test")

    monkeypatch.setattr(sql_rewriter_mod.sqlglot, "parse", _raise_parse)
    inlined_fallback = build_inlined_product_query(recursive_query, upstream)
    assert inlined_fallback.lstrip().upper().startswith("WITH RECURSIVE")
    parsed_fallback = sqlglot.parse_one(inlined_fallback, read="bigquery")
    fb_with = parsed_fallback.args.get("with_")
    assert fb_with is not None
    assert fb_with.args.get("recursive") is True
    assert [cte.alias_or_name for cte in fb_with.expressions] == ["org_nodes", "hierarchy"]


def test_build_inlined_product_query_unwraps_create_table_and_preserves_inner_with() -> None:
    """`CREATE OR REPLACE TABLE ... AS WITH ... SELECT ...` attaches CTEs to inner query."""
    ddl_query = (
        "CREATE OR REPLACE TABLE `p.rep.orders_summary` AS\n"
        "WITH local_filter AS (SELECT 'US' AS country)\n"
        "SELECT o.id, o.amount\n"
        "FROM `p.fnd.orders` AS o\n"
        "JOIN local_filter AS lf ON o.country = lf.country"
    )
    upstream = {
        ("p", "fnd", "orders"): "SELECT id, amount, country FROM `p.raw.orders_raw`",
    }

    inlined = build_inlined_product_query(ddl_query, upstream)
    parsed = sqlglot.parse_one(inlined, read="bigquery")
    assert isinstance(parsed, sqlglot.exp.Create)
    assert parsed.args.get("with_") is None
    inner_query = parsed.expression
    assert inner_query is not None
    inner_with = inner_query.args.get("with_")
    assert inner_with is not None
    assert [cte.alias_or_name for cte in inner_with.expressions] == ["orders", "local_filter"]
    assert "p.fnd.orders" not in inlined


def test_build_inlined_product_query_fallback_preserves_prefix_sharing_sibling_tables(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """String fallback rewrites `p.fnd.orders` without corrupting `p.fnd.orders_items`."""
    import common.services.sql_rewriter as sql_rewriter_mod

    def _raise_parse(*args: object, **kwargs: object) -> None:
        raise RuntimeError("forced sqlglot failure for fallback test")

    monkeypatch.setattr(sql_rewriter_mod.sqlglot, "parse", _raise_parse)

    query = (
        "SELECT o.id, i.item_id\n"
        "FROM `p.fnd.orders` AS o\n"
        "JOIN `p.fnd.orders_items` AS i ON o.id = i.order_id"
    )
    upstream = {
        ("p", "fnd", "orders"): "SELECT id FROM `p.raw.orders`",
    }

    inlined = build_inlined_product_query(query, upstream)
    assert "`p.fnd.orders_items`" in inlined
    assert "orders_items`" not in inlined.replace("`p.fnd.orders_items`", "")
    assert "FROM orders AS o" in inlined

# Universal Core Data Modeling Standards

## 1. Column Naming & Traceability
* **Casing:** All column names must be `snake_case`.
* **Traceability Suffix:** Maintain underlying source field names as suffixes whenever renaming to a business semantic name:
  - `company_code_bukrs` (from SAP `BUKRS`)
  - `sales_document_vbeln` (from SAP `VBELN`)
  - `opportunity_id` (from SFDC `Id`)
* **Standard Key Suffixes:**
  - Identifiers: `_id`
  - Codes: `_code`
  - Dates: `_date`
  - Timestamps: `_timestamp` or `_at`
  - Indicators / Booleans: `is_` or `has_`

---

## 2. Unique Keys & Business Entity Grain Integrity
In Cortex Dataform models, the `uniqueKeys` array passed to `publish_config.getPublishConfig(materializationType, tableConfig, moduleConfig, uniqueKeys)` establishes the entity identity contract and incremental merge behavior:

* **Driving Entity Identification:** Identify the base entity in the primary `FROM` clause and determine the intended grain (Master Data, Transaction Header, Line-Item Detail, Sub-Item / Schedule Line, Ledger Entry, Periodic Balance).
* **Grain-Appropriate Composition:**
  - **Header Models:** Uniquely identify the parent document / header entity.
  - **Line-Item Models:** MUST include parent document identifier + item/position number.
  - **Sub-Item / Schedule-Line Models:** MUST include parent identifiers + sub-position counter.
* **Join Multiplicity & Fanout Prevention:**
  - If a 1:N relationship is joined without aggregation (`GROUP BY`) or 1:1 filtering, the output grain expands to item-level. `uniqueKeys` MUST expand accordingly, or the joined table must be aggregated in a CTE.
  - Lookup / dimension / text table joins MUST include all composite qualifiers (e.g. language key, client/tenant ID, date validity intervals) to prevent Cartesian explosion and duplicate rows.
* **Incremental Invariants:** For incremental models (`materializationType === 'incremental'`), `uniqueKeys` MUST be non-empty and contain valid non-null identifying columns.
* **Null-Guarded Keys from `LEFT JOIN`s:** A `uniqueKeys` column that comes from a `LEFT JOIN`ed table (e.g. a text table's language key) MUST be projected as `COALESCE(<alias>.<col>, '') AS <key_alias>` (or `IFNULL`). A `NULL` key never matches in the incremental `MERGE`, so every run would insert duplicates; likewise, never leave a bare `NULLIF(...)` (outside `COALESCE`/`IFNULL`) in an incremental `uniqueKey`. Incremental models with outer-joined null-guarded keys MUST chain a post-operation that deletes the `''` placeholder row once the real child row arrives, so incremental results match a full refresh:
  ```javascript
  publisher.publish(name, publishConfig).query((ctx) => `...`).postOps((ctx) =>
    materializationType === "incremental" && ctx.incremental()
      ? [sql_helper.buildSentinelCleanupPostOp(ctx.self(), [<parent_key_cols>], [<left_joined_key_cols>])]
      : []
  );
  ```
  `buildSentinelCleanupPostOp` (`includes/sql_helper.js`) also accepts an options object (`clusterBoundColumns`, `childLookup`, `partitionDetails`, `bigqueryConfig`); see `src/dataform_includes/sql_helper.js` and `tests/dataform_includes/test_sql_helper.js`. For flattened hierarchies use `buildHierarchySentinelCleanupPostOp(ctx.self(), [<base_key_cols>], [<level_key_cols>])`. Do **not** attach `buildSentinelCleanupPostOp` to a `COALESCE`/`IFNULL` column sourced from the base `FROM` / `INNER JOIN` table (it would delete valid blank-key base rows); normalize nullable source keys upstream instead (for SAP sources, use `nullPrimaryKeyHandling` in `sap_patterns.md` only when the wrapped column is a DD03L primary key of the foundation table—check with `cortex-metadata show`; otherwise keep the base-table `COALESCE`/`IFNULL`).

---

## 3. Mandatory Audit Columns
Every Cortex data product and reporting view MUST project:
1. `source_last_updated_at`: the replicated source change timestamp (`recordstamp` for SAP, `SystemModstamp` for Salesforce; `GREATEST(...)` across sources when the grain depends on several).
2. `CURRENT_TIMESTAMP() AS bq_loaded_at`: High-watermark load timestamp in BigQuery.

---

## 4. Layer Boundary & Type Invariants
* **Layer Typing Contract:**
  - **Raw / Ingestion Layer:** Source-native primitives (often string-represented dates/amounts and sentinel values like `'00000000'`). Requires parsing and sanitization functions (`SAFE.PARSE_DATE`, `NULLIF(str, '00000000')`).
  - **Foundation / Conformed Layer:** Strongly typed (`DATE`, `TIMESTAMP`, `NUMERIC`). Sentinel values have already been normalized to `NULL` during foundation loading.
* **Prohibition on Cross-Type Operations:**
  - NEVER apply string parsing functions (`PARSE_DATE`, `FORMAT_DATE`) or string comparisons (`col = '00000000'`, `NULLIF(col, '00000000')`) to strongly-typed BigQuery `DATE` or `TIMESTAMP` columns. This causes runtime type casting failures (`Could not cast literal "00000000" to type DATE`).
  - Use typed date predicates (`IS NULL`, `IS NOT NULL`) and native date arithmetic (`DATE_ADD`, `DATE_DIFF`, `CURRENT_DATE()`).

---

## 5. CTE Projection Alignment
* **Scope Isolation Contract:** Each Common Table Expression (CTE) creates an isolated schema scope. Downstream CTEs and the outer query can ONLY reference columns and aliases explicitly exposed in upstream `SELECT` projections.
* **Immediate Renaming Discipline:** Once a raw column is aliased in an upstream extraction CTE (e.g. `src.drcrk AS debit_credit_indicator_drcrk`), all downstream CTEs, aggregations, window functions, and final projections MUST reference the new alias (`debit_credit_indicator_drcrk`), never the raw source identifier (`drcrk`).
* **Explicit Attribute Pass-Through:** If a downstream calculation requires an attribute for grouping, partitioning, or joining, that attribute MUST be explicitly projected through all intermediate CTEs.

---

## 6. SQL & Dataform Conventions
* **SQL Keywords:** MUST be uppercase (`SELECT`, `FROM`, `WHERE`, `LEFT JOIN`, `GROUP BY`).
* **CTEs & Aliases:** MUST be `snake_case`. CTEs should be preferred over nested subqueries.
* **Template Literals:** NEVER escape the dollar sign (`$`). Use `${ctx.ref(...)}` directly.
* **Dynamic WHERE:** Use `includes/sql_helper.js` (`buildDynamicWhere`) for incremental conditions.
* **Aggregate `ORDER BY` NULL placement:** Inside `ARRAY_AGG`, `STRING_AGG` and `ARRAY_CONCAT_AGG`, never write `ASC NULLS LAST` or `DESC NULLS FIRST`; BigQuery rejects them at runtime. Use `ORDER BY IF(<col> IS NULL, 1, 0) ASC, <col> ASC` for nulls last, and plain `DESC` (nulls already sort last). Window functions (`ROW_NUMBER() OVER (... ORDER BY ... NULLS LAST)`) and `QUALIFY` are allowed.
* **50-Dependency Ceiling:** Keep each action at or below 50 direct dependencies (counting both `ctx.ref(...)` targets and upstream `blocking: true` assertions attached via `includes/blocking_assertions.js`); split wide models into intermediate views or keep upstream assertions `blocking: false` (see [data_quality_assertions.md](../../create_data_product/references/data_quality_assertions.md#dependency-fan-in-and-the-50-dependency-limit) for source and failure behavior).
* **Definition file rules:** placeholders, `moduleConfig.sources`, `getPublishConfig` and `uniqueKeys` are covered by the [definition rules](../../create_data_product/assets/definitions_rules.md).

---

## 7. Files, Source Columns & Table Settings
* **File names:** `.js` and `.yaml` files MUST be `snake_case`. Keep acronyms together (`sap_erp`, not `sap_e_r_p`).
* **JavaScript:** functions in `.js` modules MUST be `camelCase`.
* **Source columns:** reference source columns exactly as the foundation exposes them: lowercase for SAP (`bseg.belnr`), Salesforce API names for Salesforce (`opp.StageName`).
* **Contract first:** never assume a column exists because another table or common knowledge suggests it. Check it with `cortex-metadata show` (see *Source Metadata: Authority Order* in `AGENTS.md`).
* **Tags:** follow the table-settings template of the product's builder (source, line of business, module, product category, data class, cadence).
* **Partitioning (`partitionDetails`)** for large tables, plus `clusterDetails` on frequent filter / join columns:
  - `partitionType: time`, `dataType: DATE`: `timeGrain` `DAY`, `MONTH` or `YEAR`.
  - `partitionType: time`, `dataType: DATETIME` or `TIMESTAMP`: `timeGrain` `HOUR`, `DAY`, `MONTH` or `YEAR`.
  - `partitionType: integer`: `rangeStart`, `rangeEnd` and `rangeInterval` instead of `timeGrain` and `dataType`.


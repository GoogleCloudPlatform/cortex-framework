# Definition File Rules (all product builders)

Every `definitions/<table_name>.js` file must follow these rules, whatever the builder or source. The builder templates hold complete, compilable files:
- [sap_product/definitions.js.md](sap_product/definitions.js.md): SAP ECC / S/4HANA.
- [flat_product/definitions.js.md](flat_product/definitions.js.md): Salesforce, BigLake/BDC, custom and multi-source products.

| # | Rule | Why |
|:--|:--|:--|
| 1 | Keep the `// ___MODULE_CONTEXT___` and `// ___TABLE_CONFIG___` placeholder lines at the very top. | The builder replaces them with `moduleContext` and `tableConfig`. |
| 2 | `require()` every helper you use: `incremental`, `publish_config`, `publisher` and `sql_helper` always; `date` when used. The SAP helpers (`currency`, `language`, `po_helper`) exist only when a `*.sap.*` module is enabled; the Salesforce helpers (`includes/sfdc_currency.js` required as `currency`, `includes/polymorphic_helper.js`) exist when a `*.sfdc.*` module is enabled. | Missing requires fail at compile time. |
| 3 | Publish with `publisher.publish(moduleContext.moduleId + "_" + tableConfig.tableName, publishConfig)` from `includes/publisher.js`, never with Dataform's bare `publish(...)`. | Matches core. The table name comes from the file name (`definitions/<table_name>.js`). The wrapper makes every `ctx.ref()` to a table that has blocking assertions also depend on those assertions; a bare `publish()` silently loses that. |
| 4 | Build the publish config with `publish_config.getPublishConfig(...)`. Do not hand-write the config object. | A hand-written object loses `name`, `description` and `columns` (annotations aren't applied), the merge of `labels` into BigQuery labels, and the assertions declared in `table_settings` (`getPublishConfig` creates them). |
| 5 | Inside the SQL template literal, comments must be `--` or `/* */`. **Never `//`.** | `//` inside SQL compiles fine in Dataform but fails at run time in BigQuery. |
| 6 | Never reference a column alias in the same `SELECT` list that defines it. Compute it in a CTE first. | BigQuery raises "Unrecognized name". |
| 7 | Always project `source_last_updated_at` (TIMESTAMP) and `CURRENT_TIMESTAMP() AS bq_loaded_at`. | `incremental.getFilter()` reads `MAX(source_last_updated_at)` from the target table. |
| 8 | Every alias used in `incremental.getFilter(ctx, [...])` must be declared with `AS <alias>` in the same `FROM`/`JOIN` scope where the filter is applied. | The filter is plain SQL over those aliases. |
| 9 | The strings in `uniqueKeys` must exactly match projected column aliases. | They drive the MERGE key and are the default columns of a `unique_key` assertion. |
| 10 | Aggregations (`GROUP BY`) default to `materializationType: table` (or `view`) and must not use `incremental.getFilter()`. `source_last_updated_at` is then `MAX(...)` of the grouped rows. For incremental `*_overview` cohort tables in consumption data products (`uniqueKeys: ["overview_id"]`), recompute touched creation-month partitions in full (`changed_months` + `active_cohorts`) and `FULL OUTER JOIN` against `existing_cohorts_in_changed_months` (`${ctx.self()}`) so vacated cohort buckets zero out (`COALESCE(active_cohorts.<measure>, 0)`), while 1:N child rollups inside a detail model keep `GROUP BY <parent>_id` and `MAX(<child>.source_last_updated_at)` across all child rows and exclude `is_deleted = TRUE` conditionally (`COUNTIF(NOT COALESCE(<child>.is_deleted, FALSE) ...)`). | An incremental MERGE of delta-only totals overwrites full totals with partial ones unless touched partitions or parent keys are recomputed in full. |
| 11 | Do not store "today"-relative values (days overdue, age, aging buckets) in an `incremental` table unless open records are explicitly included in the daily incremental refresh predicate (for consumption models, return `NULL` when a record is closed for current-state wall-clock duration metrics and include open active records in `changed_<entities>`; see the source guide, e.g. [salesforce_patterns.md](../../data_modeling_standards/references/source_patterns/salesforce_patterns.md)). | Unchanged rows are never re-merged unless explicitly selected by the incremental predicate. |
| 12 | Reference sources only through `ctx.ref(moduleConfig.sources.<dependency_key>.datasetId, "<table>")`, and list every referenced table under that key in `manifest.yaml`. | The key is the binding name from the manifest and `dependencyBindings`. Dataset names are never hard-coded. |

## `incremental.getFilter()` forms

| Call | Watermark expression |
|:--|:--|
| `incremental.getFilter(ctx, ["bseg", "bkpf"])` | Alias + default column for the source type (`sap` → `recordstamp`). |
| `incremental.getFilter(ctx, ["opp", "acc"], "sfdc")` | Alias + `SystemModstamp` (pass a qualified `"<alias>.CreatedDate"` for append-only SObjects—such as field-history `*History` tables like `CaseHistory`, `AccountHistory`, or `<Custom>__History`—that lack `SystemModstamp`). |
| `incremental.getFilter(ctx, ["a.updated_at", "b.recordstamp"])` | Fully qualified columns, used as is. Use this for **multi-source** joins where each source has its own timestamp column. |
| `incremental.getFilter(ctx, ["orders", "items"], { timestampColumn: "changed_at" })` | Alias + the given column, for sources other than SAP and Salesforce. An unknown source type is an error, so use this form or qualified columns for any other source; `timestampColumn` cannot be combined with `sourceType`. |
| `incremental.getFilter(ctx, ["bseg"], { targetColumn: "last_change_ts" })` | Compares against a target-table timestamp column other than `source_last_updated_at`. A string third argument is always a source type. |

Several columns are combined with `GREATEST(IFNULL(...), ...)`. Each column must be a `TIMESTAMP`; wrap `DATE`/`DATETIME` columns in `TIMESTAMP(...)` in both the projection and the filter.

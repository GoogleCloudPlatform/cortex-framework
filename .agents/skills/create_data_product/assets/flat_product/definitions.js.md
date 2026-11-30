# definitions.js Templates (`flat_product` builder)

This file holds **complete, compilable** definition files for Salesforce, BigLake/BDC, custom and multi-source products. Copy the closest example, then replace the `<placeholders>` with the values from the source guide (e.g. the Salesforce table in [salesforce.md](../../references/sources/salesforce.md)).

> [!IMPORTANT]
> Before writing a definition, read `.agents/skills/data_modeling_standards/SKILL.md` ([data_modeling_standards](../../../data_modeling_standards/SKILL.md)) with your file-read tool.
> Every file must follow the [definition file rules](../definitions_rules.md) (rules 1–12). For SAP ECC / S/4HANA products, use the [sap_product templates](../sap_product/definitions.js.md).

**`flat_product` specifics:**
- **Where files go:** a flat `definitions/<table_name>.js` folder (`.js` or `.sqlx`), with no version sub-folders. The file stem is the table name.
- **Source references:** `moduleConfig.sources.<dependency_key>`. There is one key per manifest dependency (see [manifest.yaml.md](manifest.yaml.md)).
- **Watermark:** pass fully qualified timestamp columns (`"src.<timestamp_column>"`) or use `incremental.getFilter(ctx, ["src", ...], "sfdc")` for Salesforce. This works for any source, and for sources with different timestamp columns in one query.
- **Row filters:** put mandatory domain predicates in `buildDynamicWhere([...])` or remove `"<row_filter>"` when none apply (empty strings are dropped). Source-aligned products pass through soft-deleted records unfiltered for in-place incremental `MERGE`, whereas consumption products exclude soft-deleted records in child rollups and cohort aggregations (see the source guide, e.g. [salesforce_patterns.md](../../../data_modeling_standards/references/source_patterns/salesforce_patterns.md)).

| Placeholder | Meaning | Salesforce example |
|:--|:--|:--|
| `<dependency_key>` | Manifest dependency key | `sfdcModule` |
| `<source_table>` | Foundation table name | `opportunity` |
| `<source_key_column>` → `<target_key_column>` | Business key | `Id` → `opportunity_id` |
| `<source_timestamp_column>` | Change timestamp (TIMESTAMP) | `SystemModstamp` |
| `<row_filter>` | Mandatory row filter, or `""` | `""` |

---

## Example A: single source, incremental

File: `definitions/<table_name>.js`. Table settings: `materializationType: incremental`.

```javascript
// ___MODULE_CONTEXT___
// ___TABLE_CONFIG___

const moduleConfig = config.product[moduleContext.moduleId];
const materializationType = tableConfig.materializationType || "incremental";
const incremental = require("includes/incremental.js");
const publish_config = require("includes/publish_config.js");
const publisher = require("includes/publisher.js");
const sql_helper = require("includes/sql_helper.js");

// uniqueKeys MUST exactly match projected column aliases; list every key column.
const publishConfig = publish_config.getPublishConfig(
  materializationType,
  tableConfig,
  moduleConfig,
  ["<target_key_column>"]
);

publisher.publish(moduleContext.moduleId + "_" + tableConfig.tableName, publishConfig).query(
  (ctx) => `
SELECT
  src.<source_key_column> AS <target_key_column>,
  src.<source_attribute_column> AS <target_attribute_column>,
  IFNULL(src.<source_timestamp_column>, TIMESTAMP('1900-01-01 00:00:00+00')) AS source_last_updated_at,
  CURRENT_TIMESTAMP() AS bq_loaded_at
FROM ${ctx.ref(moduleConfig.sources.<dependency_key>.datasetId, "<source_table>")} AS src
${sql_helper.buildDynamicWhere([
  "<row_filter>",
  incremental.getFilter(ctx, ["src.<source_timestamp_column>"])
])}
`
);
```

---

## Example B: two sources joined (multi-source), incremental

File: `definitions/<table_name>.js`. The grain is the driving table (`a`), and the second source (`b`) is a lookup that matches at most one row. Each source has its own dependency key and timestamp column, so the watermark and `source_last_updated_at` use `GREATEST` over both.

If the join can match several `b` rows, the grain changes: add `b`'s key columns to `uniqueKeys`, or aggregate `b` first in a CTE. If the query aggregates, use `materializationType: table` (rule 10). Any row-level join predicates on `b` belong in the `ON` clause (in `WHERE` they turn the `LEFT JOIN` into an inner join).

```javascript
// ___MODULE_CONTEXT___
// ___TABLE_CONFIG___

const moduleConfig = config.product[moduleContext.moduleId];
const materializationType = tableConfig.materializationType || "incremental";
const incremental = require("includes/incremental.js");
const publish_config = require("includes/publish_config.js");
const publisher = require("includes/publisher.js");
const sql_helper = require("includes/sql_helper.js");

const publishConfig = publish_config.getPublishConfig(
  materializationType,
  tableConfig,
  moduleConfig,
  ["<target_key_column>"]
);

publisher.publish(moduleContext.moduleId + "_" + tableConfig.tableName, publishConfig).query(
  (ctx) => `
SELECT
  a.<a_key_column> AS <target_key_column>,
  a.<a_attribute_column> AS <target_attribute_column_a>,
  b.<b_attribute_column> AS <target_attribute_column_b>,
  GREATEST(
    IFNULL(a.<a_timestamp_column>, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(b.<b_timestamp_column>, TIMESTAMP('1900-01-01 00:00:00+00'))
  ) AS source_last_updated_at,
  CURRENT_TIMESTAMP() AS bq_loaded_at
FROM ${ctx.ref(moduleConfig.sources.<dependency_key_a>.datasetId, "<a_table>")} AS a
LEFT JOIN ${ctx.ref(moduleConfig.sources.<dependency_key_b>.datasetId, "<b_table>")} AS b
  ON <join_condition>
${sql_helper.buildDynamicWhere([
  "<row_filter>",
  incremental.getFilter(ctx, ["a.<a_timestamp_column>", "b.<b_timestamp_column>"])
])}
`
);
```

> [!NOTE]
> **Cross-source keys:** keys from different systems rarely match directly (e.g. SAP `kunnr` vs a Salesforce `Account` custom field). Put the mapping in `<join_condition>` (normalize types and padding, e.g. `LTRIM(a.kunnr, '0') = b.SAP_Customer_Number__c`), and prefix target columns with the source (`sap_customer_kunnr`, `sfdc_account_id`). See [custom.md](../../references/sources/custom.md).

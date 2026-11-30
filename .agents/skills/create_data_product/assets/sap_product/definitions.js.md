# definitions.js Templates (`sap_product` builder)

This file holds **complete, compilable** definition files, not fragments. Copy the closest example, rename the table, and replace the columns. Both examples use the same vendor line item scenario (`bseg` + `bkpf`, `koart = 'K'`) so they can be read side by side.

> [!IMPORTANT]
> Before writing a definition, read `.agents/skills/data_modeling_standards/SKILL.md` ([data_modeling_standards](../../../data_modeling_standards/SKILL.md)) with your file-read tool.
> Every file must follow the [definition file rules](../definitions_rules.md) (rules 1–12; referenced by number below). For Salesforce, BigLake/BDC, custom and multi-source products, use the [flat_product templates](../flat_product/definitions.js.md) instead.

**SAP specifics (`sap_product`):**
- **Where files go:** `definitions/<table_name>.js` is shared by ECC and S/4. A file in `definitions/ecc/` or `definitions/s4/` applies only to that version. Use one only when the SQL really differs, e.g. S/4-only tables such as `acdoca`, or S/4-only columns such as `bseg.netdt`.
- **Source references:** the dependency key is `sapModule` (see [manifest.yaml.md](manifest.yaml.md)). List every referenced table, including `tcurx` and `t001`, under `dependencies.sapModule.tables`:
  ```sql
  ${ctx.ref(moduleConfig.sources.sapModule.datasetId, "bseg")} AS bseg
  ```
- **Watermark:** `incremental.getFilter(ctx, ["bseg", "bkpf"])` uses each alias's `recordstamp`.
- **SAP helpers:** `includes/currency.js` (decimal shift via `tcurx`), `includes/language.js`, `includes/po_helper.js`.

---

## Example A: incremental line-item table with currency shift and due dates

File: `definitions/vendor_line_items.js`. Table settings: `materializationType: incremental`.

```javascript
// ___MODULE_CONTEXT___
// ___TABLE_CONFIG___

const moduleConfig = config.product[moduleContext.moduleId];
const materializationType = tableConfig.materializationType || "incremental";
const incremental = require("includes/incremental.js");
const publish_config = require("includes/publish_config.js");
const publisher = require("includes/publisher.js");
const sql_helper = require("includes/sql_helper.js");
const currency = require("includes/currency.js");

// uniqueKeys MUST exactly match the projected column aliases below.
const publishConfig = publish_config.getPublishConfig(
  materializationType,
  tableConfig,
  moduleConfig,
  [
    "client_mandt",
    "company_code_bukrs",
    "fiscal_year_gjahr",
    "document_number_belnr",
    "line_item_buzei"
  ]
);

publisher.publish(moduleContext.moduleId + "_" + tableConfig.tableName, publishConfig).query(
  (ctx) => `
WITH currency_decimal AS (
  ${currency.currencyDecimalShift(ctx.ref(moduleConfig.sources.sapModule.datasetId, "tcurx"))}
),

-- Step 1: extract, rename and derive. The incremental filter lives here because
-- the aliases bseg and bkpf are declared in this scope.
line_items AS (
  SELECT
    bseg.mandt AS client_mandt,
    bseg.bukrs AS company_code_bukrs,
    bseg.gjahr AS fiscal_year_gjahr,
    bseg.belnr AS document_number_belnr,
    bseg.buzei AS line_item_buzei,
    bseg.lifnr AS vendor_lifnr,
    bseg.shkzg AS debit_credit_indicator_shkzg,
    bkpf.waers AS document_currency_waers,
    ${currency.amountWithDecimalShift("bseg.wrbtr", "currency_decimal_waers")} AS amount_in_document_currency_wrbtr,
    bkpf.bldat AS document_date_bldat,
    bkpf.budat AS posting_date_budat,
    bseg.zfbdt AS baseline_date_zfbdt,
    bseg.augdt AS clearing_date_augdt,
    -- Net due date, derived the same way on ECC and S/4 (ECC has no bseg.netdt).
    -- Payment-term days are 0 (not NULL) when unused, so COALESCE cannot pick the term.
    CASE
      WHEN bseg.zfbdt IS NULL THEN bkpf.bldat
      -- Vendor credit memo without invoice reference: due on the baseline date.
      WHEN bseg.shkzg = 'S' AND IFNULL(bseg.rebzg, '') = '' THEN bseg.zfbdt
      WHEN IFNULL(bseg.zbd3t, 0) > 0 THEN DATE_ADD(bseg.zfbdt, INTERVAL CAST(bseg.zbd3t AS INT64) DAY)
      WHEN IFNULL(bseg.zbd2t, 0) > 0 THEN DATE_ADD(bseg.zfbdt, INTERVAL CAST(bseg.zbd2t AS INT64) DAY)
      ELSE DATE_ADD(bseg.zfbdt, INTERVAL CAST(IFNULL(bseg.zbd1t, 0) AS INT64) DAY)
    END AS net_due_date,
    -- GREATEST protects against NULL recordstamps from the joined table.
    GREATEST(
      IFNULL(bseg.recordstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
      IFNULL(bkpf.recordstamp, TIMESTAMP('1900-01-01 00:00:00+00'))
    ) AS source_last_updated_at
  FROM ${ctx.ref(moduleConfig.sources.sapModule.datasetId, "bseg")} AS bseg
  INNER JOIN ${ctx.ref(moduleConfig.sources.sapModule.datasetId, "bkpf")} AS bkpf
    ON bseg.mandt = bkpf.mandt
    AND bseg.bukrs = bkpf.bukrs
    AND bseg.gjahr = bkpf.gjahr
    AND bseg.belnr = bkpf.belnr
  LEFT JOIN currency_decimal AS currency_decimal_waers
    ON bkpf.waers = currency_decimal_waers.currkey
  ${sql_helper.buildDynamicWhere([
    "bseg.koart = 'K'",
    incremental.getFilter(ctx, ["bseg", "bkpf"])
  ])}
)

-- Step 2: values that depend on derived columns (net_due_date) are computed here,
-- never in the SELECT list that defines them.
SELECT
  line_items.*,
  line_items.clearing_date_augdt IS NULL AS is_open_item,
  DATE_DIFF(line_items.net_due_date, line_items.document_date_bldat, DAY) AS days_document_to_net_due,
  CURRENT_TIMESTAMP() AS bq_loaded_at
FROM line_items
`
);
```

> [!NOTE]
> **S/4HANA only:** `bseg.netdt` stores the net due date. If you prefer it, put a copy of this file in `definitions/s4/` and use `COALESCE(bseg.netdt, <derived CASE>)`. Keep the derived `CASE` in the shared or `definitions/ecc/` file.

> [!WARNING]
> **Rule 11: do not store "today"-relative values** (`days_overdue`, aging buckets) in an `incremental` table. Unchanged rows are never re-merged, so the values go stale. Compute them in a `view`, or in a `table` that is rebuilt on each run, from the same CTE:
> ```sql
> IF(line_items.clearing_date_augdt IS NULL AND line_items.net_due_date < CURRENT_DATE(),
>    DATE_DIFF(CURRENT_DATE(), line_items.net_due_date, DAY), 0) AS days_overdue
> ```

---

## Example B: aggregation table (`GROUP BY`)

File: `definitions/vendor_open_balances.js`. Table settings: **`materializationType: table`**. There is no incremental filter (rule 10), and `source_last_updated_at` is `MAX(...)` of the grouped rows (rule 7).

```javascript
// ___MODULE_CONTEXT___
// ___TABLE_CONFIG___

const moduleConfig = config.product[moduleContext.moduleId];
const materializationType = tableConfig.materializationType || "table";
const publish_config = require("includes/publish_config.js");
const publisher = require("includes/publisher.js");
const sql_helper = require("includes/sql_helper.js");
const currency = require("includes/currency.js");

const publishConfig = publish_config.getPublishConfig(
  materializationType,
  tableConfig,
  moduleConfig,
  ["client_mandt", "company_code_bukrs", "vendor_lifnr"]
);

publisher.publish(moduleContext.moduleId + "_" + tableConfig.tableName, publishConfig).query(
  (ctx) => `
WITH currency_decimal AS (
  ${currency.currencyDecimalShift(ctx.ref(moduleConfig.sources.sapModule.datasetId, "tcurx"))}
),

-- Step 1: row level. Sign and shift each amount before aggregating.
open_items AS (
  SELECT
    bseg.mandt AS client_mandt,
    bseg.bukrs AS company_code_bukrs,
    bseg.lifnr AS vendor_lifnr,
    t001.waers AS local_currency_waers,
    -- BSEG amounts are unsigned: apply the debit/credit sign from shkzg.
    -- ACDOCA amounts are already signed: never multiply those by a sign.
    IF(bseg.shkzg = 'H', -1, 1)
      * ${currency.amountWithDecimalShift("bseg.dmbtr", "currency_decimal_waers")} AS signed_amount_local_currency,
    IFNULL(bseg.recordstamp, TIMESTAMP('1900-01-01 00:00:00+00')) AS recordstamp
  FROM ${ctx.ref(moduleConfig.sources.sapModule.datasetId, "bseg")} AS bseg
  INNER JOIN ${ctx.ref(moduleConfig.sources.sapModule.datasetId, "t001")} AS t001
    ON bseg.mandt = t001.mandt
    AND bseg.bukrs = t001.bukrs
  LEFT JOIN currency_decimal AS currency_decimal_waers
    ON t001.waers = currency_decimal_waers.currkey
  ${sql_helper.buildDynamicWhere([
    "bseg.koart = 'K'",
    "bseg.augdt IS NULL"
  ])}
)

-- Step 2: aggregate, referencing only the aliases exported by open_items.
SELECT
  open_items.client_mandt,
  open_items.company_code_bukrs,
  open_items.vendor_lifnr,
  open_items.local_currency_waers,
  SUM(open_items.signed_amount_local_currency) AS open_balance_local_currency,
  COUNT(*) AS open_item_count,
  MAX(open_items.recordstamp) AS source_last_updated_at,
  CURRENT_TIMESTAMP() AS bq_loaded_at
FROM open_items
GROUP BY
  open_items.client_mandt,
  open_items.company_code_bukrs,
  open_items.vendor_lifnr,
  open_items.local_currency_waers
`
);
```

---

## Add-on: date dimension join

Add `const date = require("includes/date.js");` to the requires. Then add the CTE and the join inside Example A's query:

```sql
WITH date_dimension AS (
  ${date.getDateDimension()}
),
-- ... other CTEs ...
SELECT
  line_items.*,
  posting_date.cal_year AS posting_calendar_year,
  posting_date.cal_quarter_str2 AS posting_calendar_quarter
FROM line_items
LEFT JOIN date_dimension AS posting_date
  ON line_items.posting_date_budat = posting_date.date
```

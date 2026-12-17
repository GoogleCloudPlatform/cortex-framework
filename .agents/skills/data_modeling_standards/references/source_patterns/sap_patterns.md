# Source Modeling Patterns: SAP ERP & S/4HANA

## 1. Unique Key & Entity Grain Composition
* **Mandatory Client Isolation:** In SAP models whose base tables have a client field, `client_mandt` MUST always be included in `uniqueKeys` to prevent cross-tenant collisions during multi-client consolidation. Client-independent tables (e.g. `TCURX`, `T006`, the `DD*` tables) have no client field; do not add one.
* **Header Grain:**
  - Sales Documents / Deliveries / Billing Documents: `[client_mandt, sales_document_vbeln]`
  - Financial Accounting: `[client_mandt, company_code_bukrs, accounting_document_number_belnr, fiscal_year_gjahr]`
* **Line-Item Grain:**
  - Sales Document Items: `[client_mandt, sales_document_vbeln, item_posnr]`
  - Purchasing Items: `[client_mandt, purchasing_document_ebeln, item_ebelp]`
* **Sub-Item / Schedule-Line Grain:**
  - Schedule Lines: `[client_mandt, sales_document_vbeln, item_posnr, schedule_line_etenr]`
  - Account Assignments: `[client_mandt, purchasing_document_ebeln, item_ebelp, account_assignment_zekkn]`
* **Multi-Ledger Accounting:** Include ledger qualifier (`rldnr`), company code (`bukrs`), and fiscal year (`gjahr`).
* **Client Joins:** Project `client_mandt` and join foundation tables on the client. The client field is usually `mandt`, but some tables name it differently; map each to `client_mandt`:
  - `rclnt`: `acdoca`, `acdocu`
  - `client`: `adr6`, `adrc`, `adrct`, `adrt`, `but000`, `but020`
  - Confirm the client field of any other table from its key fields with `cortex-metadata show`.
* **Text / Lookup Table Join Qualifiers:** When joining text tables (e.g. `MAKT`, `TVFKT`, `T005T`), join conditions MUST filter on language (e.g. `spras = 'E'`) and `client_mandt` to prevent row duplication.
* **1:N SAP Detail & Text Tables:** Any SAP detail, text, address, or warehouse-reference table whose composite primary key (verified via `cortex-metadata show`) extends beyond the driving join key can fan out rows on a `LEFT` or `INNER JOIN`—for example, shipped foundation tables such as `t156t` (movement-type texts keyed by `spras`, `sobkz`, `kzbew`, `kzzug`, `kzvbr`) and address tables (`adr6`, `adrct`). Apply the same check to any table you onboard to a foundation. Deduplicate to 1 row per driving join key in an upstream CTE (`ROW_NUMBER() OVER (PARTITION BY <join_keys> ...)` + `WHERE _rn = 1`, `QUALIFY`, or `GROUP BY <join_keys>` before joining—not just an outer `GROUP BY` that can double-count measures) or expand `uniqueKeys` to cover the full child grain.
* **Nullable / Compressed-Initial SAP DDIC Keys:** When raw replication delivers `NULL` in a DD03L primary-key column (verify with `cortex-metadata show`; non-PK columns are not affected), prefer configuring `nullPrimaryKeyHandling` under the SAP foundation's `moduleSettings` (default `"preserve"`; opt-in `"sap_initial_value"` or `{mode: "sap_initial_value", includeTables|excludeTables: [...]}` applying DD03L-aware `CHAR` → `''` and `NUMC(L)` → `'0' * L`) instead of ad-hoc `COALESCE` wrappers across every product model. Enabling `"sap_initial_value"` is rejected when `external: true`, a per-table `target.nullPrimaryKeyHandling` override takes precedence over module-level settings, and `includeTables` and `excludeTables` are mutually exclusive, must be non-empty, and require `mode: "sap_initial_value"`. Toggling the mode or default requires `--vars="cortex_full_refresh=true"` or a scoped table list `--vars='cortex_full_refresh=<table>;<table2>'` (single-quoted around `;`) plus a downstream incremental refresh.

---

## 2. Currency Decimal Shift (`tcurx`)
In SAP, currencies with non-standard decimal places (e.g. JPY, KWD, BHD) are stored without decimal points. Cortex requires applying the `tcurx` decimal shift factor to all monetary amounts:

```javascript
const currency = require("includes/currency.js");

// In Dataform query:
SELECT
  ${currency.amountWithDecimalShift("item.net_value_netwr", "curr_shift")} AS net_amount
FROM ...
LEFT JOIN (${currency.currencyDecimalShift(ctx.ref(moduleConfig.sources.sapModule.datasetId, "tcurx"))}) AS curr_shift
  ON item.currency_waerk = curr_shift.CURRKEY
```

---

## 3. 14-Digit Validity Timestamps
Parse SAP 14-digit integer/decimal validity timestamps (`YYYYMMDDHHMMSS`) using `sql_helper.js`:
* `sql_helper.parseValidityFromTimestamp("valid_from_timestamp")` -> Fallback: `1900-01-01 00:00:00+00`
* `sql_helper.parseValidityToTimestamp("valid_to_timestamp")` -> Fallback: `9999-12-31 23:59:59+00`

---

## 4. Date Handling & The Foundation Invariant
* **Foundation Dates are Native BigQuery `DATE`:** In Cortex Framework, all SAP Foundation models (`cortex.sap.foundations.sap`) ALREADY parse SAP raw `CHAR(8)` string dates (`YYYYMMDD`) into native BigQuery `DATE` types, converting initial `'00000000'` dates into `NULL`.
* **CRITICAL ANTI-PATTERN - Never compare `DATE` to `'00000000'`:** Writing `NULLIF(col, '00000000')` or `col = '00000000'` when `col` is a `DATE` causes a fatal BigQuery error: `Could not cast literal "00000000" to type DATE`.
* **Open / Unassigned Check:** Filter open or unassigned dates using `col IS NULL` or `col IS NOT NULL` (e.g. `WHERE acdoca.augdt IS NULL` for open items).
* **Date Arithmetic:** Because foundation dates are native `DATE`, perform arithmetic directly (e.g. `DATE_ADD(col, INTERVAL ... DAY)`, `DATE_DIFF(CURRENT_DATE(), col, DAY)`) without calling `PARSE_DATE`.
* **Date Dimensions:** Split business dates into calendar dimensions using `includes/date.js`.
* **Fiscal Year Period Keys:** `fiscal_year_period` (and `*_fiscal_year_period` variants) is the 7-character string `YYYYPPP` without a separator: fiscal year plus 3-digit posting period, e.g. `CONCAT(<alias>.fiscal_year_gjahr, <alias>.posting_period_poper)` → `'2026001'`. Never use a dot (`'2026.001'`) or a 2-digit period, so period keys join directly across `financial_statements`, `accounts_payable_insights` and `accounts_receivable_insights`.
* **Raw CDC Ingestion Only:** Only when querying raw unparsed tables where a date is still a `STRING` column should you use `SAFE.PARSE_DATE('%Y%m%d', NULLIF(raw_string, '00000000'))`.

---

## 5. Exclusion of `_dataaging`
* The SAP S/4HANA internal system field `_dataaging` MUST NOT be included in Dataform `.js` definitions or `annotations/*.yaml`.

---

## 6. Naming, Custom Fields & Audit
* Keep the SAP field name as suffix (`company_code_bukrs`, `fiscal_year_gjahr`).
* **Customer namespace (custom objects):**
  - **Fields appended to SAP tables** (append structures, customer includes `CI_*`) start with `ZZ` or `YY`. A single `Z` or `Y` does **not** mark a custom field: many SAP standard fields start with it (`ZTERM`, `ZUONR`, `ZFBDT`, `ZLSCH`).
  - **Customer tables, views and CDS views** start with `Z` or `Y` (e.g. `ZCUST`). All their fields are custom, whatever their names.
  - **Registered namespaces** `/XYZ/` (customer, partner or SAP industry solutions) prefix tables and fields (`/BIC/ZFOO`). BigQuery column names cannot contain `/`, so check the replicated name with `cortex-metadata show` (the metadata cache matches `/` as `_`).
  - Name custom fields with a `snake_case` business name plus the original field as suffix (`ZZCUSTOM_FIELD` -> `custom_field_zzcustom_field`).
* `source_last_updated_at` comes from the replication timestamp `recordstamp`.

---

## 7. Financial Modeling & KPI Invariants (FI/CO)
* **Contract-First Introspection for Financial Tables:**
  - Classic ERP / ECC models combine open/cleared line items (`BSIK` + `BSAK` for AP, `BSID` + `BSAD` for AR) joined with `BKPF`.
  - S/4HANA consolidates line items in `ACDOCA` (Universal Journal). Modeler must introspect physical columns rather than assuming traditional names (e.g. `rclnt` maps to `client_mandt`, `rbukrs` to `company_code_bukrs`, native `netdt` for due date, while header entry date `cpudt` resides on `BKPF`).
* **KPI & Metric Formulas:**
  - **Debit/Credit Sign Handling (convention: debit `+`, credit `-`):**
    - **Already signed - NEVER multiply:** `ACDOCA` amounts (`hsl`, `ksl`, `wsl`, `tsl`, `osl`, `msl`, ...), `FAGLFLEXA`, and totals tables (`FAGLFLEXT`, `ACDOCT`). `drcrk` is informational only; applying a multiplier double-negates credits.
    - **Unsigned amount + `SHKZG`** (`BSEG`, `BSID`/`BSAD`/`BSIK`/`BSAK`, `MSEG`/`MATDOC`, `EKBE`, `RSEG`, `RBCO`): `IF(shkzg = 'H', -1, 1) * amount`. `'S'` = debit (+), `'H'` = credit (-). For `MSEG`/`MATDOC`, `'H'` = goods issue (negative stock quantity).
    - **Same field name, different meaning:** `VBAP.shkzg`, `VBRP.shkzg`, `LIPS.shkzg` are **returns indicators** (`'X'`/blank), not debit/credit (core aliases them `returns_*_shkzg`). Never apply the sign rule to them.
    - **Pass-through by default:** Expose the raw indicator (`debit_credit_indicator_shkzg` / `debit_credit_indicator_drcrk`) and keep source amounts unchanged. Add a **separate** signed column (e.g. `signed_amount_in_local_currency`) only when required; never overwrite the source amount.
    - **P&L presentation sign** (e.g. revenue shown positive) belongs in reporting, not in the data product.
  - **Turnover Ratios & DPO/DSO:**
    - $\text{AP Turnover} = \text{Total Credit Purchases} / \text{Average Accounts Payable}$
    - $\text{DPO} = 365 / \text{AP Turnover}$
    - Always wrap divisors in `NULLIF(..., 0)` or use BigQuery `SAFE_DIVIDE` to prevent division-by-zero runtime exceptions.
  - **Aging Buckets:** Calculate overdue aging using `DATE_DIFF(CURRENT_DATE(), net_due_date, DAY)` strictly for open items (`clearing_date IS NULL`).

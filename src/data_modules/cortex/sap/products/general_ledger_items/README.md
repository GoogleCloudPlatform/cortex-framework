# General Ledger Items (SAP)

## 1. Overview & Business Value

*   **Business Purpose:** Provides a high-fidelity, source-aligned foundation for financial accounting (FI) in SAP ERP Central Component (ECC). It consolidates transaction-level general ledger actual line items (`FAGLFLEXA`), New General Ledger period summary totals (`FAGLFLEXT`), and Classic General Ledger account master transaction figures (`GLT0`) with standardized currency decimal shifting (`TCURX`) and company code local currency resolution (`T001`).
*   **Key Metrics & Use Cases:**
    *   **Line Item Posting & Document Splitting Analysis:** Detailed debit and credit postings, document splitting dimensions, posting keys, and user modifications across general ledger accounts, cost centers, and profit centers.
    *   **Carryforward & Period Balance Reporting:** Carryforward (`TSLVT`, `HSLVT`, `KSLVT`, `OSLVT`, `MSLVT`) and 16 fiscal period (`01`–`16`) total balances across New General Ledger (`FAGLFLEXT`) and Classic General Ledger (`GLT0`).
    *   **Multi-Currency & Segmental Reconciliation:** Transaction currency (`TSL*`) and company code local currency (`HSL*`) balance comparisons across company codes, business areas, segments, and functional areas.

---

## 2. Data Assets Catalog

| Data Asset Name | Materialization Type | Supported Versions | Description |
| :--- | :--- | :--- | :--- |
| `classic_general_ledger_totals` | `incremental` | `ECC` | This view is based on the SAP ECC Financial Accounting (FI) module in the Finance domain and provides Classic General Ledger Account Master Record Transaction Figures (GLT0) with period balances (TSLVT, TSL01-16, HSLVT, HSL01-16, KSLVT, KSL01-16) and decimal-shifted transaction and local currency amounts. The data is captured at the granularity of Client, Ledger, Record Type, Version, Company Code, Fiscal Year, Account Number, Business Area, Currency Key, Debit/Credit Indicator, and Period. |
| `general_ledger_line_items` | `incremental` | `ECC` | This view is based on SAP ECC Financial Accounting (FI) module in the Finance domain and provides General Ledger Actual Line Items The data is captured at the granularity of Client (System), Ledger, Company Code, Fiscal Year, Document Number, and Line Item, ensuring a unique audit trail for every record. |
| `new_general_ledger_totals` | `incremental` | `ECC` | This view is based on the SAP ECC Financial Accounting (FI) module in the Finance domain and provides New General Ledger Totals (FAGLFLEXT) with period balances across transaction, local, group, fourth, and quantity measures (TSLVT/01-16, HSLVT/01-16, KSLVT/01-16, OSLVT/01-16, MSLVT/01-16) and decimal-shifted transaction and local currency amounts. The data is captured at the granularity of Client, Fiscal Year, Object Numbers (OBJNR00-08), Debit/Credit Indicator, and Period. |

### Entity Relationship Diagram (ERD)

<!-- ERD_START -->
```mermaid
erDiagram
  CLASSIC_GENERAL_LEDGER_TOTALS {
    STRING client_rclnt PK "from glt0.rclnt"
    STRING ledger_rldnr PK "from glt0.rldnr"
    STRING record_type_rrcty PK "from glt0.rrcty"
    STRING version_rvers PK "from glt0.rvers"
    STRING company_code_bukrs PK "from glt0.bukrs"
    STRING fiscal_year_ryear PK "from glt0.ryear"
    STRING account_number_racct PK "from glt0.racct"
    STRING business_area_rbusa PK "from glt0.rbusa"
    STRING transaction_currency_rtcur PK "from glt0.rtcur"
    STRING debit_credit_indicator_drcrk PK "from glt0.drcrk"
    STRING period_rpmax PK "from glt0.rpmax"
  }
  GLT0 {
    STRING rrcty PK
    STRING rldnr PK
    STRING rpmax PK
    STRING drcrk PK
    STRING racct PK
    STRING rvers PK
    STRING bukrs PK
    STRING rclnt PK
    STRING rbusa PK
    STRING ryear PK
    STRING rtcur PK
  }
  T001 {
    STRING bukrs PK
    STRING mandt PK
    STRING waers FK
  }
  TCURX {
    STRING currkey PK
  }
  GENERAL_LEDGER_LINE_ITEMS {
    STRING client_rclnt PK "from faglflexa.rclnt"
    STRING fiscal_year_ryear PK "from faglflexa.ryear"
    STRING document_number_docnr PK "from faglflexa.docnr"
    STRING ledger_rldnr PK "from faglflexa.rldnr"
    STRING company_code_rbukrs PK "from faglflexa.rbukrs"
    STRING line_item_docln PK "from faglflexa.docln"
  }
  FAGLFLEXA {
    STRING ryear PK
    STRING docln PK
    STRING rldnr PK
    STRING rclnt PK
    STRING rbukrs PK
    STRING docnr PK
    STRING rtcur FK
    STRING rwcur FK
  }
  NEW_GENERAL_LEDGER_TOTALS {
    STRING client_rclnt PK "from faglflext.rclnt"
    STRING fiscal_year_ryear PK "from faglflext.ryear"
    INTEGER object_number_for_table_group_objnr00 PK "from faglflext.objnr00"
    INTEGER object_number_for_table_group_objnr01 PK "from faglflext.objnr01"
    INTEGER object_number_for_table_group_objnr02 PK "from faglflext.objnr02"
    INTEGER object_number_for_table_group_objnr03 PK "from faglflext.objnr03"
    INTEGER object_number_for_table_group_objnr04 PK "from faglflext.objnr04"
    INTEGER object_number_for_table_group_objnr05 PK "from faglflext.objnr05"
    INTEGER object_number_for_table_group_objnr06 PK "from faglflext.objnr06"
    INTEGER object_number_for_table_group_objnr07 PK "from faglflext.objnr07"
    INTEGER object_number_for_table_group_objnr08 PK "from faglflext.objnr08"
    STRING debit_credit_indicator_drcrk PK "from faglflext.drcrk"
    STRING period_rpmax PK "from faglflext.rpmax"
  }
  FAGLFLEXT {
    INTEGER objnr02 PK
    INTEGER objnr06 PK
    INTEGER objnr05 PK
    INTEGER objnr07 PK
    INTEGER objnr08 PK
    INTEGER objnr00 PK
    STRING drcrk PK
    INTEGER objnr04 PK
    INTEGER objnr03 PK
    STRING ryear PK
    STRING rpmax PK
    STRING rclnt PK
    INTEGER objnr01 PK
    STRING rbukrs FK
    STRING rtcur FK
  }
  GLT0 }o--o| T001 : "LEFT: rclnt=mandt AND bukrs=bukrs"
  GLT0 }o--o| TCURX : "LEFT: rtcur=currkey"
  T001 }o--o| TCURX : "LEFT: waers=currkey"
  GLT0 ||--|| CLASSIC_GENERAL_LEDGER_TOTALS : "grain: client_rclnt, ledger_rldnr, record_type_rrcty, version_rvers, company_code_bukrs, fiscal_year_ryear, account_number_racct, business_area_rbusa, transaction_currency_rtcur, debit_credit_indicator_drcrk, period_rpmax"
  FAGLFLEXA }o--o| T001 : "LEFT: rclnt=mandt AND rbukrs=bukrs"
  FAGLFLEXA }o--o| TCURX : "LEFT: rtcur=currkey"
  FAGLFLEXA }o--o| TCURX : "LEFT: rwcur=currkey"
  FAGLFLEXA ||--|| GENERAL_LEDGER_LINE_ITEMS : "grain: client_rclnt, fiscal_year_ryear, document_number_docnr, ledger_rldnr, company_code_rbukrs, line_item_docln"
  FAGLFLEXT }o--o| T001 : "LEFT: rclnt=mandt AND rbukrs=bukrs"
  FAGLFLEXT }o--o| TCURX : "LEFT: rtcur=currkey"
  FAGLFLEXT ||--|| NEW_GENERAL_LEDGER_TOTALS : "grain: client_rclnt, fiscal_year_ryear, object_number_for_table_group_objnr00, object_number_for_table_group_objnr01, object_number_for_table_group_objnr02, object_number_for_table_group_objnr03, object_number_for_table_group_objnr04, object_number_for_table_group_objnr05, object_number_for_table_group_objnr06, object_number_for_table_group_objnr07, object_number_for_table_group_objnr08, debit_credit_indicator_drcrk, period_rpmax"
```
<!-- ERD_END -->

---

## 3. Data Foundation & Source Tables
This data product relies on the following foundational tables from the `cortex.sap.foundations.sap` module. All five tables (`faglflexa`, `faglflext`, `glt0`, `t001`, and `tcurx`) are required raw and foundation tables in `manifest.yaml` when deploying `general_ledger_items`:

| Foundation Table | Supported Versions | Role in Data Product |
| :--- | :--- | :--- |
| `faglflexa` | `ECC` | Required primary transactional source for New General Ledger actual line items, providing split document amounts, account assignments, and posting dates (`general_ledger_line_items`). |
| `faglflext` | `ECC` | Required primary summary source for New General Ledger period totals across carryforward and 16 fiscal periods (`01`–`16`) for transaction, local, group, fourth, and quantity measures (`new_general_ledger_totals`). |
| `glt0` | `ECC` | Required primary summary source for Classic General Ledger account master record transaction figures across carryforward and 16 fiscal periods (`01`–`16`) for transaction, local, and group currency measures (`classic_general_ledger_totals`). |
| `t001` | `Common` | Required master data table for Company Codes, joined on client and company code (`rbukrs = bukrs` or `bukrs = bukrs`) to resolve the company code local currency key (`waers`). |
| `tcurx` | `Common` | Required reference configuration table for non-standard currency decimal places, used by `currency.currencyDecimalShift` to adjust raw SAP currency amounts. |

---

## 4. Transformations & Design Decisions

### A. Key Granularity & Deduplication
* **`general_ledger_line_items`**: Captures data at the individual split line item level from `faglflexa`. Uniqueness is enforced across 6 composite primary keys: `client_rclnt`, `fiscal_year_ryear`, `document_number_docnr`, `ledger_rldnr`, `company_code_rbukrs`, and `line_item_docln`.
* **`new_general_ledger_totals`**: Captures period summary totals from `faglflext`. Uniqueness is enforced across all 13 SAP DDIC primary keys: `client_rclnt`, `fiscal_year_ryear`, `object_number_for_table_group_objnr00` through `object_number_for_table_group_objnr08` (`objnr00`–`objnr08`), `debit_credit_indicator_drcrk`, and `period_rpmax`.
* **`classic_general_ledger_totals`**: Captures Classic GL period summary totals from `glt0`. Uniqueness is enforced across all 11 SAP DDIC primary keys: `client_rclnt`, `ledger_rldnr`, `record_type_rrcty`, `version_rvers`, `company_code_bukrs`, `fiscal_year_ryear`, `account_number_racct`, `business_area_rbusa`, `transaction_currency_rtcur`, `debit_credit_indicator_drcrk`, and `period_rpmax`.

### B. Joins, Filtering & Calculations
* **Currency Decimal Shifting (`TCURX` & `T001`)**: SAP stores currency amounts internally assuming two decimal places. Both totals views (`new_general_ledger_totals` and `classic_general_ledger_totals`) construct a `currency_decimal` CTE from `tcurx` via `currency.currencyDecimalShift` and perform two `LEFT JOIN` lookups:
  1. `currency_decimal_rtcur` joined on `rtcur = currency_decimal_rtcur.currkey` to shift the 17 transaction currency columns (`tslvt`, `tsl01`–`tsl16`).
  2. `currency_decimal_t001` joined via `t001.waers = currency_decimal_t001.currkey` (after joining `t001` on `rclnt = t001.mandt` and `rbukrs = t001.bukrs` or `bukrs = t001.bukrs`) to shift the 17 company code local currency columns (`hslvt`, `hsl01`–`hsl16`).
  3. Group currency (`kslvt`, `ksl01`–`ksl16`), fourth currency (`oslvt`, `osl01`–`osl16`), and quantity (`mslvt`, `msl01`–`msl16`) columns are projected directly without `TCURX` shifting because `FAGLFLEXT` and `GLT0` do not carry dedicated group or fourth currency key columns on the row (`T000.MWAER` is not in the SAP foundation layer).
* **Pre-Signed Period Amount Storage Contract (`DRCRK = 'S'` vs `'H'`)**: SAP stores signed amounts directly on `FAGLFLEXT`, `GLT0`, and `FAGLFLEXA` (`debit_credit_indicator_drcrk = 'H'` credit totals are stored as negative values in standard postings, while `debit_credit_indicator_drcrk = 'S'` debit totals are stored as positive values). The source-aligned views preserve these native signed values after `TCURX` decimal shifting, so downstream consumption models (such as `financial_statements`) aggregate `SUM(...)` directly without negating `DRCRK = 'H'` rows (after filtering to the target ledger `ledger_rldnr`, such as `'0L'`, `record_type_rrcty = '0'` for actuals, and the configured `version_rvers` so parallel ledgers or plan versions are not summed together).
* **Temporal Extractions (`general_ledger_line_items`)**: Extracts fiscal/calendar year, month, quarter, and week from `posting_date_budat` to facilitate time-series analysis on line items.

### C. Materialization & Performance
* **Materialization Strategy**: All three assets are materialized as `incremental` tables (`publish_config.getPublishConfig`) using composite `uniqueKeys` for idempotent Dataform `MERGE` operations.
* **Incremental Loading & Audit Columns**: All three assets filter incrementally on `<base_table>` (`faglflexa`, `faglflext`, or `glt0`) via `sql_helper.buildDynamicWhere([incremental.getFilter(ctx, ["<base_table>"])])` (assuming reference tables `t001` and `tcurx` are populated prior to or alongside the totals load), compute `source_last_updated_at` as `IFNULL(<base_table>.recordstamp, TIMESTAMP('1900-01-01 00:00:00+00'))`, and project `bq_loaded_at` (`CURRENT_TIMESTAMP()`). Because the SAP foundation CDC tables physically delete rows with `operation_flag = 'D'`, any physical hard deletes in `sap_foundation.{faglflexa,faglflext,glt0}` (such as `FAGLGVTR` carryforward re-runs or ledger reorganizations) are not automatically deleted from the incremental product tables without running a `--full-refresh`.

### D. Platform Harmonization (ECC vs S/4HANA)
* **ECC Scope**: This data product is specific to **SAP ECC**. In SAP ECC, general ledger line items and period totals are stored in `FAGLFLEXA`, `FAGLFLEXT` (New GL), and `GLT0` (Classic GL).
* **S/4HANA Equivalent**: In SAP S/4HANA, `FAGLFLEXA`, `FAGLFLEXT`, and `GLT0` are superseded by the Universal Journal (`ACDOCA`), which is provided by the **Universal Journal** (`universal_journal`) data product.

### E. Extensibility & Custom Configurations
* **Refresh Cadence & Tags**: In `table_settings.default.yaml`, `general_ledger_line_items` is tagged with `hourly` for near-real-time line item replication, while `new_general_ledger_totals` and `classic_general_ledger_totals` are tagged with `daily` for period summary reporting. Customers can override `materializationType`, `partitionDetails`, `clusterDetails`, `bigQueryLabels`, and `dataformTags` via their deployment configuration.

---

## 5. Change Log

| Release | Date | Author / Role | Change details |
| :--- | :--- | :--- | :--- |
| Initial Release | 2026-03-11 | Cortex Engineering | Initial creation and validation of the General Ledger Items SAP data product |
| 7.1 | 2026-10-30 | Cortex Engineering | Onboarded New General Ledger Totals (`new_general_ledger_totals` from `FAGLFLEXT`) and Classic General Ledger Totals (`classic_general_ledger_totals` from `GLT0`); requires `faglflext` and `glt0` in the SAP ECC Data Foundation |

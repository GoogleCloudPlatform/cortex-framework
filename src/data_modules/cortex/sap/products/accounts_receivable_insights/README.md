# Accounts Receivable Insights Data Product

This data product includes SAP accounts receivable KPIs from the Financial Accounting (FI) module in the Finance domain in SAP S/4HANA or SAP ECC. It combines customer line items with accounting documents, billing documents, customers, company codes, fiscal year variants, and currency conversion into a line-item details table, a key-date customer aging snapshot, and fiscal-period views for billing versus collections and DSO (Days Sales Outstanding).

## 1. Overview & Business Value

*   **Business Purpose:** Gives credit management, collections, and finance teams one consistent view of receivables: what is open, what is overdue and by how much, which customers are doubtful, how much was billed and collected in each fiscal period, and how long customers take to pay. `accounts_receivable_insights` is the **line-item details table** of the product; the other assets are rollups of it at the grain each KPI needs.

*   **Key Metrics & Use Cases:**
    *   **KPI 1 – Total Receivables:** open customer items at the reference date (`total_receivables_amount`).
    *   **KPI 2 – Total Overdue Receivables:** open items whose net due date is before the reference date (`overdue_receivables_amount`).
    *   **KPI 3 – Average Days Sales Outstanding:** collection-duration DSO (`avg_collection_dso_days`, `weighted_avg_collection_dso_days`) and SAP balance-to-sales DSO (`balance_to_sales_dso_days`), plus `accounts_receivable_turnover`.
    *   **KPI 4 – Total Doubtful Receivables:** open items more than `doubtful_days_threshold` days in arrears (`doubtful_receivables_amount`), shown next to items reclassified with special G/L indicator `D` and individual value adjustments (special G/L indicator `E`).
    *   **KPI 5 – Billing vs. Collections Trend:** net sales billing and incoming cash collections per fiscal period.
    *   **KPI 6 – Accounts Receivable by Company:** every asset is keyed by company code.
    *   **KPI 7 – Overdue Receivables by Days:** four pre-pivoted, configurable aging buckets (default `1-30`, `31-60`, `61-90`, `91+` days).
    *   **KPI 8 – Top Overdue Receivables by Sold-To Party:** every customer asset carries both the payer and the sold-to party of the SD billing document.

## 2. Data Assets Catalog

This data product exposes the following BigQuery data assets:

| Data Asset | Description | Source Systems |
| :--- | :--- | :--- |
| `accounts_receivable_aging_by_customer` | Key-date customer aging snapshot (`table`) per company code, payer, sold-to party, and target currency: KPIs 1, 2, 4, 6, 7, and 8, settlement timeliness, and the KPI 3 and KPI 5 metrics of the current and previous fiscal period. | `SAP S/4HANA`, `SAP ECC` |
| `accounts_receivable_insights` | **Line-item details table** (`table`): one row per customer FI line item and target currency (S/4HANA: leading ledger only, so the ledger is not part of the key), enriched with sold-to party, customer and company code master data, net due date, fiscal periods, target currency amounts, row-level state flags, and pre-classified additive KPI measures. S/4HANA reads the leading ledger (`0L`) journal entries, ECC the open and cleared customer items. | `SAP S/4HANA`, `SAP ECC` |
| `billing_and_collections_by_fiscal_period` | Fiscal-period view (`view`) for KPI 5: gross sales invoices, sales credit memos, net sales billing, and incoming cash collections per customer and posting fiscal period. | `SAP S/4HANA`, `SAP ECC` |
| `days_sales_outstanding_by_fiscal_period` | Fiscal-period view (`view`) for KPI 3: collection-duration DSO, balance-to-sales DSO, opening and closing receivables, and accounts receivable turnover per customer and fiscal period. | `SAP S/4HANA`, `SAP ECC` |
| `fiscal_periods_by_company_code` | Fiscal period spine (`table`): one row per company code and regular fiscal period of its fiscal year variant (T009/T009B), or calendar month when the variant has no maintained periods. Used by the line-item details table to resolve fiscal periods and by the DSO view to show periods without activity. | `SAP S/4HANA`, `SAP ECC` |

### Entity Relationship Diagram (ERD)

<!-- ERD_START -->
```mermaid
erDiagram
    accounts_receivable_aging_by_customer {
        string client_mandt PK
        string company_code_bukrs PK
        string customer_payer_kunnr PK
        string sold_to_party_kunag PK
        string target_currency PK
        string current_fiscal_year_period FK
        string previous_fiscal_year_period FK
    }
    accounts_receivable_insights {
        string client_mandt PK
        string company_code_bukrs PK
        string fiscal_year_gjahr PK
        string accounting_document_belnr PK
        string line_item_buzei PK
        string target_currency PK
        string customer_payer_kunnr FK
        string posting_fiscal_year_period FK
        string clearing_fiscal_year_period FK
        string settlement_fiscal_year_period FK
        string sold_to_party_kunag FK
    }
    billing_and_collections_by_fiscal_period {
        string client_mandt PK
        string company_code_bukrs PK
        string customer_payer_kunnr PK
        string sold_to_party_kunag PK
        string target_currency PK
        string fiscal_year_period PK
    }
    days_sales_outstanding_by_fiscal_period {
        string client_mandt PK
        string company_code_bukrs PK
        string customer_payer_kunnr PK
        string sold_to_party_kunag PK
        string target_currency PK
        string fiscal_year_period PK
    }
    fiscal_periods_by_company_code {
        string client_mandt PK
        string company_code_bukrs PK
        string fiscal_year_period PK
    }
    accounts_receivable_aging_by_customer |o--o| billing_and_collections_by_fiscal_period : "current and previous fiscal period"
    accounts_receivable_aging_by_customer |o--o| days_sales_outstanding_by_fiscal_period : "current and previous fiscal period"
    accounts_receivable_insights }o--|| accounts_receivable_aging_by_customer : "grain: company, payer, sold-to, currency"
    accounts_receivable_insights }o--|| billing_and_collections_by_fiscal_period : "grain: + posting_fiscal_year_period"
    accounts_receivable_insights }o--|| days_sales_outstanding_by_fiscal_period : "grain: + posting, clearing or settlement fiscal period"
    fiscal_periods_by_company_code ||--o{ accounts_receivable_insights : "posting, clearing and settlement periods"
    fiscal_periods_by_company_code ||--o{ days_sales_outstanding_by_fiscal_period : "fiscal period spine"
```
<!-- ERD_END -->

## 3. Data Foundation & Source Tables

The product reads curated SAP source-aligned data products, not the foundation tables:

| Source Table | Name / Description | System Source | Used by Asset(s) |
| :--- | :--- | :--- | :--- |
| `accounting_documents_header` | Accounting document headers from BKPF, for the reversal reference `STBLG` (`cortex.sap.products.accounting_documents`) | `Common` | `accounts_receivable_insights` |
| `accounting_documents_item` | Accounting document line items from BSEG, for `BSCHL`, `XUMSW`, `XZAHL`, `VBELN`, `UMSKZ`, `ZFBDT`, `ZTERM`, `ZBD1T`/`ZBD2T`/`ZBD3T`, and `REBZG`/`REBZJ`/`REBZZ`/`REBZT` (`cortex.sap.products.accounting_documents`) | `Common` | `accounts_receivable_insights` |
| `accounts_receivable` | Customer journal entry lines from ACDOCA, BKPF, and BSEG (`cortex.sap.products.accounts_receivable`) | `SAP S/4HANA` | `accounts_receivable_insights` |
| `accounts_receivable_insights` | Line-item details table of this product | `Common` | `accounts_receivable_aging_by_customer`, `billing_and_collections_by_fiscal_period`, `days_sales_outstanding_by_fiscal_period` |
| `billing_and_collections_by_fiscal_period` | Fiscal-period billing and collections view of this product | `Common` | `accounts_receivable_aging_by_customer` |
| `billing_document_headers` | Billing document headers from VBRK, for the sold-to party `KUNAG` (`cortex.sap.products.billing_documents`) | `Common` | `accounts_receivable_insights` |
| `company_codes` | Company codes from T001, for name, country, currency, and fiscal year variant (`cortex.sap.products.global_settings`) | `Common` | `accounts_receivable_insights`, `fiscal_periods_by_company_code` |
| `customer_cleared_items` | Cleared customer items from BSAD (`cortex.sap.products.accounts_receivable`) | `SAP ECC` | `accounts_receivable_insights` |
| `customer_open_items` | Open customer items from BSID (`cortex.sap.products.accounts_receivable`) | `SAP ECC` | `accounts_receivable_insights` |
| `customers` | Customer master data from KNA1 and ADRC (`cortex.sap.products.customers`) | `Common` | `accounts_receivable_insights` |
| `days_sales_outstanding_by_fiscal_period` | Fiscal-period Days Sales Outstanding view of this product | `Common` | `accounts_receivable_aging_by_customer` |
| `exchange_rates` | Daily exchange rates from TCURR and TCURF (`cortex.sap.products.currency_conversion`) | `Common` | `accounts_receivable_insights` |
| `fiscal_periods_by_company_code` | Fiscal period spine of this product | `Common` | `accounts_receivable_insights`, `days_sales_outstanding_by_fiscal_period` |
| `fiscal_year_variant_periods` | Fiscal year variant period end dates from T009B (`cortex.sap.products.fiscal_year_variants`) | `Common` | `fiscal_periods_by_company_code` |
| `fiscal_year_variants` | Fiscal year variants from T009 (`cortex.sap.products.fiscal_year_variants`) | `Common` | `fiscal_periods_by_company_code` |

## 4. Transformations & Design Decisions

### A. Granularity & Primary Keys

* `accounts_receivable_insights`: one row per customer FI line item and target currency: `client_mandt`, `company_code_bukrs`, `fiscal_year_gjahr`, `accounting_document_belnr`, `line_item_buzei`, `target_currency`. On S/4HANA, the ledger line items (`DOCLN`, document splitting) of the leading ledger are summed to the FI line item (`BUZEI`); journal entry lines without an FI line item (`BUZEI = '000'`, e.g. ledger-specific, valuation or migration postings) keep their `DOCLN` as `line_item_buzei`, so lines of different customers are not merged.
* `accounts_receivable_aging_by_customer`: one row per `client_mandt`, `company_code_bukrs`, `customer_payer_kunnr`, `sold_to_party_kunag`, `target_currency` as of the reference date.
* `billing_and_collections_by_fiscal_period`: one row per `client_mandt`, `company_code_bukrs`, `customer_payer_kunnr`, `sold_to_party_kunag`, `target_currency`, `fiscal_year_period` (`YYYYPPP`) with billing or collections.
* `days_sales_outstanding_by_fiscal_period`: same key, dense: one row for every fiscal period from the first activity of the customer to the reference period, so opening and closing receivables add up across customers in every period.
* `fiscal_periods_by_company_code`: one row per `client_mandt`, `company_code_bukrs`, `fiscal_year_period`.

### B. Joins & Relationship Logic

* Accounting document items (BSEG) are joined 1:1 on client, company code, fiscal year, document number, and line item for the sales-related indicator `XUMSW`, the payment indicator `XZAHL`, and the billing document `VBELN`.
* The billing document is the line item `VBELN`, else the BSEG `VBELN`, else (S/4HANA) the reference document `AWREF` when the reference procedure `AWTYP` is `VBRK`. Its header (VBRK) gives the sold-to party `KUNAG` (`is_sd_billed_receivable`). Items without a billing document (payments, residual items, direct FI postings such as FB70) take the sold-to party of the item they reference (`REBZG`/`REBZJ`/`REBZZ`), else of the clearing (`AUGBL`/`AUGDT` of the same payer) when all SD-billed items of that clearing have one sold-to party, else the payer. `sold_to_party_source` shows which rule applied (`BILLING_DOCUMENT`, `INVOICE_REFERENCE`, `CLEARING_DOCUMENT`, `PAYER`). Unapplied payments on account stay on the payer row.
* Customers are joined twice (payer and sold-to party), one row per customer: the standard address version (`NATION` blank) valid until `9999-12-31` is preferred, and customers without an address are kept.
* Company codes give the company name, country, city, the local currency (ECC), and the fiscal year variant. Fiscal periods come from `fiscal_periods_by_company_code`, built from the fiscal year variant (T009 and T009B): calendar-year variants use calendar months; other variants use the period end dates of T009B (mid-month ends, 4-4-5 calendars, any number of periods), per year or repeated every year, shifted by `RELJR`.
* Accounting document headers (BKPF) are joined for the document currency fallback (`WAERS`) and reversal reference `STBLG` (ECC and S/4HANA); S/4HANA also uses `ACDOCA-XREVERSED`/`XREVERSING`, and SD billing cancellations (`VBRK-FKSTO = 'X'` or `VBRK-SFAKN != ''`) are folded into `is_reversal_related`.
* The layer-2 assets read the layer-1 tables of this product: `accounts_receivable_insights` (the fiscal periods and their start and end dates of the posting, clearing, settlement, reference and previous period are columns of the line-item table) and, for the DSO view, `fiscal_periods_by_company_code`. The aging snapshot joins the two fiscal-period views 1:1 on the current period (the period of the reference date) and the previous period; additive current/previous period amounts and counts are `0` when the customer had no activity.

### C. Incremental Load Strategy

* All assets are fully rebuilt on every run: `fiscal_periods_by_company_code`, `accounts_receivable_insights` and `accounts_receivable_aging_by_customer` are tables, the fiscal-period assets are views. Open, overdue, and aging values depend on the reference date, so they change every day even when no source row changes. `accounts_receivable_insights` is clustered by `company_code_bukrs`, `customer_payer_kunnr`, `target_currency`, the columns all layer-2 assets group by.

### D. ERP Source System Differences (ECC vs. S/4HANA)

* **S/4HANA:** reads `accounts_receivable` filtered on the leading ledger (`filters.leading_ledger`, default `0L`), account type `D`, and blank document status `BSTAT`. Amounts are the signed company code (`HSL`) and document currency amounts; the local currency is `RHCUR`, and the document currency amount is paired with its currency: `WSL` in `RWCUR`, else `TSL` in `RTCUR` (else `WSL` with `BKPF-WAERS`). The debit/credit indicator of an FI line item comes from the sign of its summed ledger lines. The net due date stored by SAP (`NETDT`) is used for unreferenced items when present (after stripping initial `1900-01-01` values).
* **ECC:** reads `customer_open_items` and `customer_cleared_items` (BSID and BSAD) with blank `BSTAT`; if an item is replicated in both, the most recently replicated image wins (clearing and clearing reset with FBRA), BSAD on a tie. Open items in `customer_open_items` (`BSID`) project `NULL` for `clearing_document_augbl` and `clearing_date_augdt` so unpopulated ABAP `DATS`/`CHAR` initial values (`1900-01-01` / `0000000000`) are never misclassified as cleared. ECC line items have no `NETDT`, so the net due date is always calculated. Amounts (`DMBTR`, `WRBTR`) are signed with `SHKZG`; the local currency comes from the company code (T001-WAERS). ECC has no ledger, so `ledger_rldnr` is empty.
* Both versions apply identical downstream enrichment and KPI classification rules and produce identical schemas. The ECC/S/4HANA routing uses version-scoped dependencies (`supportedVersions`) in `manifest.yaml`.

### E. Field Conversions & Calculations

* **Reference date:** `filters.reference_date` (default `CURRENT_DATE()`, or a fixed `YYYY-MM-DD` date).
* **Net due date:** Items referencing an invoice via `REBZG` (excluding residual/payment-advice follow-on types `REBZT IN ('V', 'P', 'R')`) inherit the referenced invoice's net due date (`P_OpenAccountsReceivables2`). Unreferenced items use S/4HANA `NETDT` when present, otherwise SAP function module `DETERMINE_DUE_DATE`: baseline date `ZFBDT`, else document date `BLDAT`, else posting date `BUDAT`, plus `ZBD3T`, else `ZBD2T`, else `ZBD1T` days (customer credit items `SHKZG = 'H'` without `REBZG` are due on the baseline date). Cash discount dates 1 and 2 follow the same function module. SAP CHAR flags are compared trimmed (`COALESCE(TRIM(...), '')`), so blank, empty and NULL are the same.
* **Open and settled** (SAP CDS `P_OpenAccountsReceivables1`): open = posted on or before the reference date and not cleared, or cleared after the reference date; settled = cleared on or before the reference date.
* **KPI classification** (`target_currency` amounts, signed): total receivables (`open_receivables_amount_target_currency`) = open customer subledger items (`KOART = 'D'`) without individual value adjustment special G/L indicator `E` (keeping reclassified doubtful receivables `D` and other non-`E` customer subledger items in trade receivables while segregating `E` into `bad_debt_provision_amount_target_currency`); overdue = net due date before the reference date (`days_in_arrear > 0`); not yet due = otherwise; aging buckets split overdue items by `filters.aging_buckets` (default `[30, 60, 90]`); doubtful = debit items more than `filters.doubtful_days_threshold` (default `90`) days in arrears (unapplied credits and payments are not doubtful); reclassified doubtful = open items with special G/L indicator `D`; bad-debt provision = items with special G/L indicator `E` (individual value adjustment) posted on or before the reference date.
* **Billing vs. collections** (KPI 5): gross sales invoices = non-reversed/non-cancelled sales-related (`XUMSW = 'X'`, or standard sales posting keys `01`/`02`/`11`/`12` or SD billing reference `VBELN` when `XUMSW` is blank) debit items (`SHKZG = 'S'`); sales credit memos = non-reversed/non-cancelled sales-related credit items (`SHKZG = 'H'`), both without special G/L indicator, excluding residual spin-off items (`REBZT IN ('V', 'R')`), and outside `filters.collection_document_types`; net sales billing = gross invoices minus credit memos; cash collections = non-reversed/non-cancelled, non-sales-related credit items (`SHKZG = 'H'`) excluding residual spin-offs (`REBZT IN ('V', 'R')`) with `XZAHL = 'X'` (or payment posting keys `05`/`06`/`08`/`15`/`16`/`18` when `XZAHL` is blank) or a document type in `filters.collection_document_types` (default `DZ`, `ZP`), sign reversed so incoming payments are positive (residual spin-off debit items `SHKZG = 'S'` with `REBZT IN ('V', 'R')` remain open receivables).
* **Final settlement and residual clearing:** an item's `settlement_date` is its clearing date. When an invoice is cleared by residual clearing (F-28/F-32), the clearing document creates a residual item (`REBZT = 'V'`, `REBZG` = the invoice) for the unpaid rest; the invoice is finally settled when the last residual item of the chain is cleared (followed up to three levels), and `settlement_date` is that clearing date (`NULL` while a residual item is open). Other debit items that only reference an invoice (for example debit memos) are not residual items.
* **Settlement timeliness:** sales invoices (same criteria as gross sales invoices) finally settled on or before the reference date, split by settlement date on or before vs. after the net due date. Reversed FI documents (`BKPF-STBLG` / `ACDOCA-XREVERSED`/`XREVERSING`) and cancelled SD billing documents (`VBRK-FKSTO = 'X'` / `VBRK-SFAKN != ''`) are excluded (`is_reversal_related`), so reversals and billing cancellations do not count as near-0-day collections.
* **DSO** (KPI 3): collection days = settlement date minus posting date of the sales invoices finally settled in the period (`settlement_fiscal_year_period`); `avg_collection_dso_days` and the amount-weighted `weighted_avg_collection_dso_days` average them. `balance_to_sales_dso_days` = closing receivables x elapsed days of the fiscal period (up to the reference date, so the in-progress period is not inflated) / net sales billing (in line with SAP `C_DaysSalesOutstanding`, which uses 30 days per calendar month). The closing receivables of a period are rebuilt from flows across the fiscal periods of `fiscal_periods_by_company_code` plus any observed period not in the spine, such as special periods (items add their amount in the posting period and remove it in the clearing period), opening receivables are the previous closing balance, and `accounts_receivable_turnover` = net sales billing / average receivables.
* **Fiscal periods:** periods of the company's fiscal year variant from `fiscal_periods_by_company_code` (T009/T009B, including periods made of several T009B segments; each calendar day belongs to one period). The posting period is the period SAP posted (`GJAHR` + `MONAT` on ECC, `GJAHR` + `POPER` on S/4HANA, including special periods `013`–`016`, which take the dates of the period containing the posting date); clearing, settlement, reference, and previous periods are derived from the date. For dates outside the maintained calendar, periods fall back uniformly to the calendar month (`FORMAT_DATE('%Y0%m', ...)`). The spine covers 30 years before to one year after the current year. The first maintained T009B segment of a variant (for example the go-live year of a year-dependent variant) starts at the beginning of its month.
* **Currency conversion:** the local currency amount is converted to each of `filters.target_currencies` (default `USD`) with the exchange rate (`NUMERIC`) of `filters.exchange_rate_type` (default `M`) at the posting date from `exchange_rates`; the rate is `1` when the local currency equals the target currency, and falls back to the document currency amount (`WRBTR`/`WSL`) or document-currency exchange rate when local currency conversion is unavailable. Amounts of the source products are already decimal-shifted (`TCURX`), so no further shift is applied. When neither local nor document currency can be converted at the posting date, `signed_amount_in_target_currency` and all conditional target-currency KPI amount measures are `NULL` (`CAST(NULL AS NUMERIC)`) and `is_exchange_rate_missing` is `TRUE`; in the layer-2 views, a missing exchange rate makes only the measures `NULL` that the affected item contributes to (for example open receivables and aging buckets only for open items, billing only for billing items, collections only for collection items, settlement amounts only for settled invoices), and a DSO closing balance is `NULL` only while an item without rate is open at the end of the period, instead of silently understating sums.

## 5. Change Log

| Date | Type of change | Change details |
| :--- | :--- | :--- |
| 28.10.2026 | Release | Initial creation of the SAP Accounts Receivable Insights consumption data product |
| 05.11.2026 | Enhancement | Added the `fiscal_periods_by_company_code` fiscal period spine, posted (special) periods, residual clearing chains (`settlement_date`), measure-scoped missing exchange rates, S/4HANA `BUZEI = '000'` lines and `TSL`/`RTCUR` pairing, and functional assertions |

# SAP Accounts Payable Insights (`accounts_payable_insights`)

## 1. Overview & Business Value

The **SAP Accounts Payable Insights** (`cortex.sap.products.accounts_payable_insights`) consumption data product provides a unified, multi-currency financial analytics layer for Accounts Payable across SAP ECC and SAP S/4HANA systems. The primary base table **`accounts_payable_insights` is the line-item details table** of the product, harmonizing posted FI subledger vendor open and cleared items (`BSIK`/`BSAK`/`ACDOCA`/`BSEG`/`BKPF`) with unposted MM Logistics Invoice Verification parked invoices (`RBKP`/`RSEG`) at the line-item and target-currency grain. Built directly on top of `accounts_payable_insights`, four curated Layer 2 analytical tables and views deliver vendor-level overdue aging snapshots and fiscal-period KPI series for Accounts Payable Turnover, Days Payable Outstanding (DPO), and Cash Discount Utilization.

* **Target Personas, Key Business Questions & Analytical Measures**:

### Working Capital & Treasury Management
| Target Persona | Key Business Question | Measures & Fields Made Available (column: description) |
| :--- | :--- | :--- |
| **Chief Financial Officer (CFO) / Working Capital Director** | How efficiently are we managing supplier payment cycles (Days Payable Outstanding) and payable turnover across company codes and fiscal periods? | `days_payable_outstanding`: Amount-Weighted Days Payable Outstanding Across Settled Vendor Invoices in the Fiscal Period.<br>`accounts_payable_turnover_ratio`: Accounts Payable Turnover Ratio for the Fiscal Period.<br>`average_payable_balance_target_currency`: Average Accounts Payable Balance Across Opening and Closing Balances in Target Currency.<br>`current_period_days_payable_outstanding`: Current Fiscal Period Days Payable Outstanding.<br>`previous_period_days_payable_outstanding`: Previous Fiscal Period Days Payable Outstanding. |
| **Treasury & Cash Flow Manager** | What is our near-term cash outflow requirement over the next 14 days, and how much liability is currently overdue vs. not yet due? | `total_open_payable_amount_target_currency`: Total Open Accounts Payable Balance as of Reference Date in Target Currency.<br>`open_not_yet_due_amount_target_currency`: Open Balance Not Yet Due as of Reference Date in Target Currency.<br>`upcoming_due_payable_amount_target_currency`: Open Balance Falling Due Within Upcoming Window in Target Currency.<br>`total_overdue_payable_amount_target_currency`: Total Overdue Open Balance Past Net Due Date in Target Currency. |

### Accounts Payable Operations & Procurement Finance
| Target Persona | Key Business Question | Measures & Fields Made Available (column: description) |
| :--- | :--- | :--- |
| **Accounts Payable Manager** | Which vendors have the highest overdue balances across 1–30, 31–60, 61–90, and >90 day aging buckets, or doubtful payables exceeding the configured doubtful-days threshold? | `aging_bucket_1_amount_target_currency`: Overdue Balance in Aging Bucket 1 in Target Currency.<br>`aging_bucket_2_amount_target_currency`: Overdue Balance in Aging Bucket 2 in Target Currency.<br>`aging_bucket_3_amount_target_currency`: Overdue Balance in Aging Bucket 3 in Target Currency.<br>`aging_bucket_4_amount_target_currency`: Overdue Balance in Aging Bucket 4 in Target Currency.<br>`doubtful_payable_amount_target_currency`: Open Balance Overdue Beyond Configured Doubtful Days Threshold in Target Currency.<br>`max_days_past_due`: Maximum Days Past Net Due Date Across Open Items for the Vendor. |
| **Accounts Payable Operations Lead** | Where are invoice processing bottlenecks occurring across MM parked invoices (`RBKP`) and FI payment-blocked subledger items (`ZLSPR`)? | `parked_invoice_count`: Additive Count of Unposted Logistics Parked Invoices.<br>`parked_invoice_amount_target_currency`: Total Gross Amount of Unposted Logistics Parked Invoices in Target Currency.<br>`blocked_invoice_count`: Additive Count of Open FI Subledger Items Blocked for Payment.<br>`blocked_invoice_amount_target_currency`: Total Open Amount of Payment Blocked FI Items in Target Currency. |
| **Procurement Finance / Shared Services Director** | How much early-payment cash discount are we capturing vs. losing due to late settlement, and what is our on-time discount settlement rate by vendor? | `total_cash_discount_available_amount_target_currency`: Additive Sum of Maximum Available Cash Discount in Target Currency.<br>`total_cash_discount_taken_amount_target_currency`: Additive Sum of Realized Cash Discount Wskto in Target Currency.<br>`total_cash_discount_lost_amount_target_currency`: Additive Sum of Uncaptured Lost Cash Discount in Target Currency.<br>`cash_discount_utilization_percentage`: Cash Discount Utilization Efficiency Percentage Between 0 and 100.<br>`on_time_discount_settlement_percentage`: Percentage of Discount-Eligible Invoices Settled Within Discount Terms. |

---

## 2. Data Assets Catalog

| Data Asset | Materialization | Primary Keys | Granularity & Purpose | Supported Systems |
| :--- | :--- | :--- | :--- | :--- |
| `accounts_payable_aging_by_vendor` | `table` | `client_mandt`, `company_code_bukrs`, `vendor_lifnr`, `target_currency` | Key-date vendor aging and operational backlog snapshot table aggregating open balances, configurable overdue aging buckets, upcoming payments, parked invoices, blocked invoices, and 1:1 joined current and previous fiscal period turnover and Days Payable Outstanding metrics. | `SAP ECC`, `SAP S/4HANA` |
| `accounts_payable_insights` | `table` | `client_mandt`, `company_code_bukrs`, `accounting_document_belnr`, `fiscal_year_gjahr`, `line_item_buzei`, `record_source_type`, `target_currency` | Line-item details table for SAP Accounts Payable Insights combining posted Financial Accounting (FI) vendor subledger items and unposted Materials Management (MM) parked vendor invoice headers with dual currency conversion, payment terms due-date derivation, and pre-classified KPI measures. | `SAP ECC`, `SAP S/4HANA` |
| `accounts_payable_turnover_by_fiscal_period` | `view` | `client_mandt`, `company_code_bukrs`, `vendor_lifnr`, `target_currency`, `fiscal_year_period` | Fiscal-period view reporting net vendor credit purchases, reconstructed historical opening, closing, and average Accounts Payable balances, and Accounts Payable Turnover ratios by vendor and fiscal period. | `SAP ECC`, `SAP S/4HANA` |
| `cash_discount_utilization_by_fiscal_period` | `view` | `client_mandt`, `company_code_bukrs`, `vendor_lifnr`, `target_currency`, `fiscal_year_period` | Fiscal-period view reporting available, taken, and lost cash discounts alongside utilization and on-time settlement percentages across discount-eligible vendor credit invoices settled in each fiscal period. | `SAP ECC`, `SAP S/4HANA` |
| `days_payable_outstanding_by_fiscal_period` | `view` | `client_mandt`, `company_code_bukrs`, `vendor_lifnr`, `target_currency`, `fiscal_year_period` | Fiscal-period view reporting unweighted and amount-weighted Days Payable Outstanding alongside additive numerators and denominators across vendor credit invoices settled in each fiscal period. | `SAP ECC`, `SAP S/4HANA` |

### Pre-Aggregated KPI Measures (SQL Derivations)

| Category | Measure Column | SQL Expression | Description |
| :--- | :--- | :--- | :--- |
| **Line-Item Lifecycle (`accounts_payable_insights`)** | `is_open_as_of_reference_date` | `record_source_type = 'FI_SUBLEDGER' AND posting_date_budat <= reference_date AND (clearing_date_augdt IS NULL OR clearing_date_augdt > reference_date)` | Flag Indicating Item Is Open as of Reference Date |
| **Line-Item Lifecycle (`accounts_payable_insights`)** | `is_overdue_as_of_reference_date` | `is_open_as_of_reference_date AND net_due_date IS NOT NULL AND reference_date > net_due_date` | Flag Indicating Item Is Open and Past Net Due Date |
| **Line-Item Lifecycle (`accounts_payable_insights`)** | `is_blocked_invoice` | `record_source_type = 'FI_SUBLEDGER' AND is_open_as_of_reference_date AND COALESCE(TRIM(payment_block_key_zlspr), '') != ''` | Flag Indicating Open FI Subledger Item Blocked for Payment |
| **Line-Item Lifecycle (`accounts_payable_insights`)** | `days_past_due` | `CASE WHEN is_open_as_of_reference_date AND net_due_date IS NOT NULL THEN GREATEST(DATE_DIFF(reference_date, net_due_date, DAY), 0) ELSE 0 END` | Days Past Net Due Date as of Reference Date for Open Items |
| **Line-Item Lifecycle (`accounts_payable_insights`)** | `days_to_pay` | `CASE WHEN is_cleared_as_of_reference_date AND clearing_date_augdt >= posting_date_budat THEN DATE_DIFF(clearing_date_augdt, posting_date_budat, DAY) ELSE NULL END` | Days Elapsed from Posting Date to Clearing Date for Cleared Items |
| **Line-Item Amounts (`accounts_payable_insights`)** | `net_vendor_credit_purchases_amount_target_currency` | `CASE WHEN record_source_type = 'FI_SUBLEDGER' AND sales_related_xumsw = 'X' AND UPPER(COALESCE(TRIM(document_type_blart), '')) NOT IN ('ZP', 'KZ', 'ZV') THEN signed_amount_target_currency ELSE 0 END` | Net Sales-Related Vendor Credit Purchases Amount in Target Currency |
| **Line-Item Discounts (`accounts_payable_insights`)** | `cash_discount_available_amount_target_currency` | `GREATEST(ROUND(cash_discount_available_amount_document_currency * document_to_target_exchange_rate, 2), cash_discount_taken_amount_target_currency)` | Maximum Available Cash Discount Amount in Target Currency |
| **Line-Item Discounts (`accounts_payable_insights`)** | `cash_discount_lost_amount_target_currency` | `GREATEST(cash_discount_available_amount_target_currency - cash_discount_taken_amount_target_currency, 0)` | Uncaptured Lost Cash Discount Amount in Target Currency |
| **Vendor Aging (`accounts_payable_aging_by_vendor`)** | `aging_bucket_1_amount_target_currency` .. `aging_bucket_4_amount_target_currency` | `SUM(CASE WHEN is_overdue_as_of_reference_date AND days_past_due BETWEEN 1 AND 30 THEN overdue_payable_amount_target_currency ELSE 0 END)` (and `31..60`, `61..90`, `>90`) | Overdue Balance in Aging Bucket 1..4 in Target Currency |
| **AP Turnover (`accounts_payable_turnover_by_fiscal_period`)** | `accounts_payable_turnover_ratio` | `ROUND(SAFE_DIVIDE(net_vendor_credit_purchases_amount_target_currency, CASE WHEN (opening_payable_balance_target_currency + closing_payable_balance_target_currency) / 2 > 0 THEN (opening_payable_balance_target_currency + closing_payable_balance_target_currency) / 2 END), 4)` | Accounts Payable Turnover Ratio for the Fiscal Period |
| **DPO (`days_payable_outstanding_by_fiscal_period`)** | `days_payable_outstanding` | `ROUND(SAFE_DIVIDE(SUM(ABS(signed_amount_target_currency) * CAST(days_to_pay AS NUMERIC)), NULLIF(SUM(ABS(signed_amount_target_currency)), 0)), 2)` | Amount-Weighted Days Payable Outstanding Across Settled Vendor Invoices in the Fiscal Period |
| **Cash Discount (`cash_discount_utilization_by_fiscal_period`)** | `cash_discount_utilization_percentage` | `ROUND(SAFE_DIVIDE(SUM(cash_discount_taken_amount_target_currency), NULLIF(SUM(cash_discount_available_amount_target_currency), 0)) * 100, 2)` | Cash Discount Utilization Efficiency Percentage Between 0 and 100 |

### Entity Relationship Diagram (ERD)

<!-- ERD_START -->
```mermaid
erDiagram
    accounts_payable_aging_by_vendor {
        string client_mandt PK
        string company_code_bukrs PK
        string vendor_lifnr PK
        string target_currency PK
        string current_fiscal_year_period
        string previous_fiscal_year_period
        numeric total_open_payable_amount_target_currency
        numeric open_not_yet_due_amount_target_currency
        numeric total_overdue_payable_amount_target_currency
        numeric aging_bucket_1_amount_target_currency
        numeric aging_bucket_2_amount_target_currency
        numeric aging_bucket_3_amount_target_currency
        numeric aging_bucket_4_amount_target_currency
        numeric current_period_accounts_payable_turnover
        numeric current_period_days_payable_outstanding
    }

    accounts_payable_insights {
        string client_mandt PK
        string company_code_bukrs PK
        string accounting_document_belnr PK
        string fiscal_year_gjahr PK
        string line_item_buzei PK
        string record_source_type PK
        string target_currency PK
        string vendor_lifnr
        string fiscal_year_period
        string clearing_fiscal_year_period
        date posting_date_budat
        date clearing_date_augdt
        date net_due_date
        numeric signed_amount_target_currency
        numeric open_payable_amount_target_currency
        numeric overdue_payable_amount_target_currency
    }

    accounts_payable_turnover_by_fiscal_period {
        string client_mandt PK
        string company_code_bukrs PK
        string vendor_lifnr PK
        string target_currency PK
        string fiscal_year_period PK
        numeric net_vendor_credit_purchases_amount_target_currency
        numeric opening_payable_balance_target_currency
        numeric closing_payable_balance_target_currency
        numeric average_payable_balance_target_currency
        numeric accounts_payable_turnover_ratio
    }

    cash_discount_utilization_by_fiscal_period {
        string client_mandt PK
        string company_code_bukrs PK
        string vendor_lifnr PK
        string target_currency PK
        string fiscal_year_period PK
        int64 discount_eligible_settled_invoice_count
        numeric total_cash_discount_available_amount_target_currency
        numeric total_cash_discount_taken_amount_target_currency
        numeric total_cash_discount_lost_amount_target_currency
        numeric cash_discount_utilization_percentage
        numeric on_time_discount_settlement_percentage
    }

    days_payable_outstanding_by_fiscal_period {
        string client_mandt PK
        string company_code_bukrs PK
        string vendor_lifnr PK
        string target_currency PK
        string fiscal_year_period PK
        int64 settled_invoice_count
        numeric total_settled_invoice_amount_target_currency
        numeric total_days_to_pay
        numeric total_weighted_days_to_pay_amount_target_currency
        numeric average_days_to_pay
        numeric days_payable_outstanding
    }

    accounts_payable_insights ||--o{ accounts_payable_aging_by_vendor : "aggregates open/overdue/discount snapshot by vendor"
    accounts_payable_insights ||--o{ accounts_payable_turnover_by_fiscal_period : "aggregates purchases & period balances by posting fiscal period"
    accounts_payable_insights ||--o{ cash_discount_utilization_by_fiscal_period : "aggregates settled discount capture by clearing fiscal period"
    accounts_payable_insights ||--o{ days_payable_outstanding_by_fiscal_period : "aggregates settled invoice days-to-pay by clearing fiscal period"
    accounts_payable_turnover_by_fiscal_period ||--o| accounts_payable_aging_by_vendor : "enriches current/previous period turnover"
    days_payable_outstanding_by_fiscal_period ||--o| accounts_payable_aging_by_vendor : "enriches current/previous period DPO"
```
<!-- ERD_END -->

---

## 3. Data Foundation & Source Tables

This consumption data product composes 8 upstream SAP `source_aligned_product` modules (`dependency_depth == 1`):

| Upstream Module (`modulePath`) | Manifest Dependency Key | Referenced Tables | Raw SAP Tables | Role in `accounts_payable_insights` |
| :--- | :--- | :--- | :--- | :--- |
| `cortex.sap.products.accounting_documents` | `sapAccountingDocuments` | `accounting_documents_header`, `accounting_documents_item` | `BKPF`, `BSEG` | Document header currency (`HWAER`), reference object key (`AWKEY`), sales-related indicator (`XUMSW`), and S/4HANA `BSEG` cash discount fields (`SKFBT`, `WSKTO`). |
| `cortex.sap.products.accounts_payable` | `sapAccountsPayable` | `vendor_open_items` (`ecc`), `vendor_cleared_items` (`ecc`), `accounts_payable` (`s4`) | `BSIK`, `BSAK`, `ACDOCA`, `BSEG`, `BKPF`, `TCURX` | Primary FI subledger vendor open and cleared line items (`FI_SUBLEDGER`). |
| `cortex.sap.products.currency_conversion` | `sapCurrencyConversion` | `exchange_rates` | `TCURR`, `TCURF` | Dual FX conversion (`fx_local` from `HWAER` and `fx_doc` from `WAERS`) into each configured `target_currency`. |
| `cortex.sap.products.fiscal_year_variants` | `sapFiscalYearVariants` | `fiscal_year_variants`, `fiscal_year_variant_periods` | `T009`, `T009B` | Resolution of calendar posting/clearing dates into corporate `fiscal_year_period` (`YYYYPPP`). |
| `cortex.sap.products.global_settings` | `sapGlobalSettings` | `company_codes` | `T001` | Company code description (`company_text_butxt`), country (`country_land1`), local currency (`currency_code_waers`), and fiscal year variant (`fiscal_year_variant_periv`). |
| `cortex.sap.products.purchasing_documents` | `sapPurchasingDocuments` | `purchasing_documents_history` | `EKBE` | Goods-receipt (`VGABE = '1'`) material-document-to-PO lookup (`AWKEY` -> `EBELN`). |
| `cortex.sap.products.vendor_invoices` | `sapVendorInvoices` | `vendor_invoice_headers`, `vendor_invoice_items` | `RBKP`, `RSEG` | Unposted MM Logistics Invoice Verification parked invoices (`MM_PARKED_INVOICE`, `RBSTAT IN ('A', 'B')`) and MM invoice-to-PO linkage (`EBELN`). |
| `cortex.sap.products.vendors` | `sapVendors` | `vendors` | `LFA1`, `ADRC` | Vendor master attributes (`name1_name1`, `country_key_land1`, `vendor_account_group_ktokk`). |

---

## 4. Transformations & Design Decisions

### A. Granularity & Primary Keys

* `accounts_payable_insights` (`table`): One record per Client (`client_mandt`), Company Code (`company_code_bukrs`), Source System Record Origin (`record_source_type`), Accounting or Logistics Invoice Document Number (`accounting_document_belnr`), Fiscal Year (`fiscal_year_gjahr`), Document Line Item (`line_item_buzei`), and Target Reporting Currency (`target_currency`).
* `accounts_payable_aging_by_vendor` (`table`): One record per Client (`client_mandt`), Company Code (`company_code_bukrs`), Vendor Account (`vendor_lifnr`), and Target Reporting Currency (`target_currency`).
* `accounts_payable_turnover_by_fiscal_period`, `days_payable_outstanding_by_fiscal_period`, and `cash_discount_utilization_by_fiscal_period` (`view`s): One record per Client (`client_mandt`), Company Code (`company_code_bukrs`), Vendor Account (`vendor_lifnr`), Corporate Fiscal Year-Period (`fiscal_year_period`), and Target Reporting Currency (`target_currency`).

### B. Joins & Relationship Logic

* `accounts_payable_insights` composes upstream `source_aligned_product` tables (`accounts_payable`, `accounting_documents`, `vendor_invoices`, `purchasing_documents`, `vendors`, `global_settings`, `fiscal_year_variants`, `currency_conversion`), deduplicating MM invoice items (`RSEG`), GR material document history (`EKBE`), and exchange rates (`TCURR`/`TCURF`) before joining to prevent fan-out.
* `accounts_payable_aging_by_vendor` aggregates `accounts_payable_insights` to the vendor grain and left-joins `accounts_payable_turnover_by_fiscal_period` and `days_payable_outstanding_by_fiscal_period` 1:1 on `current_fiscal_year_period` and `previous_fiscal_year_period`.

### C. Incremental Load Strategy

* `accounts_payable_insights`: Full-refresh `table` partitioned by `posting_date_budat` (`MONTH`) and clustered by `company_code_bukrs, vendor_lifnr, target_currency, record_source_type` because open/cleared status, aging buckets, and overdue indicators depend on `CURRENT_DATE()`.
* `accounts_payable_aging_by_vendor`: Full-refresh `table` clustered by `company_code_bukrs, vendor_lifnr, target_currency`.
* `accounts_payable_turnover_by_fiscal_period`, `days_payable_outstanding_by_fiscal_period`, and `cash_discount_utilization_by_fiscal_period`: Lightweight `view`s reading directly from `accounts_payable_insights`.

### D. ERP Source System Differences (ECC vs. S/4HANA)

* In ECC, `accounts_payable_insights` unions `vendor_open_items` (`BSIK`) and `vendor_cleared_items` (`BSAK`), clears initial SAP `BSIK` and `BSAK` sentinel values before deduplicating overlapping transitions in favor of `BSAK`, and joins `accounting_documents_header` (`BKPF`) to exclude reversed and statistical documents (`BSTAT`, `XSTOV`, and `STBLG`).
* In S/4HANA, `accounts_payable_insights` filters `accounts_payable` (`ACDOCA`) by `COALESCE(ledger_rldnr, '0L') = filters.leading_ledger` and reversal or status flags (`BSTAT`, `XREVERSED`, and `XREVERSING`), joins `accounting_documents_header` (`BKPF`) to exclude reversed and statistical headers (`BSTAT`, `XSTOV`, and `STBLG`), aggregates document-splitting lines (`DOCLN`) to the FI subledger item grain (`client_rclnt`, `company_code_rbukrs`, `document_number_belnr`, `fiscal_year_gjahr`, and `line_item_buzei`) while disambiguating ledger-only `BUZEI = '000'` postings by `DOCLN`, derives `SHKZG` from `BSEG.SHKZG`, net `HSL` or `WSL` balance signs, or the `ACDOCA.DRCRK` tie-break fallback, and maps document currency from `RWCUR` and `WSL` with fallback to `RTCUR` and `TSL`.
* Across both ECC and S/4HANA subledger paths, the pipeline strips initial SAP date sentinels (`<= DATE '1900-01-01'`) and zero-filled document references (`'0000000000'`) to `NULL`, coalesces posting keys, special G/L indicators, payment terms, invoice references, purchasing documents, posting periods, and currency codes across FI subledger items and `BSEG` or `BKPF`, derives `sales_related_xumsw` from `BSEG.XUMSW` with a configurable posting-key (`filters.sales_related_posting_keys`) fallback when `BSEG.XUMSW` is blank or `NULL` and an `RMRP` or invoice-document-type (`filters.invoice_document_types`) fallback when `BSEG` and `BSCHL` are absent, and normalizes blank exchange-rate types (`KURST`) to `'M'`.
* Across both ECC and S/4HANA subledger paths, discount-bearing sales-related vendor credit invoices (`SHKZG = 'H'`, `XUMSW = 'X'`) with missing or zero `SKFBT` values and a `BSEG.XSKRL` flag other than `'X'` fall back to `ABS(WRBTR)` amounts for the `cash_discount_eligible_amount_document_currency_skfbt` base amount, and non-zero realized `WSKTO` amounts flow through the cash-discount metrics (`cash_discount_taken_amount_document_currency_wskto`, `cash_discount_taken_amount_target_currency`, `cash_discount_available_amount_target_currency`, `cash_discount_lost_amount_target_currency`, and `is_settled_within_cash_discount_terms` columns, and the `cash_discount_utilization_by_fiscal_period` view) on cleared vendor credit invoices.
* Both ECC and S/4HANA union unposted MM Logistics Invoice Verification parked documents (`RBKP` where `RBSTAT` is `'A'` or `'B'` and `STBLG` is empty) under `record_source_type = 'MM_PARKED_INVOICE'`.

### E. Field Conversions & Calculations

* **Sign Normalization**: Vendor liabilities (`SHKZG = 'H'`) are normalized to `+1` and vendor debits/credit memos (`SHKZG = 'S'`) to `-1` across both ECC (`BSIK`/`BSAK`, where raw `DMBTR`/`WRBTR` are unsigned) and S/4HANA (`ACDOCA`, where credit liabilities are negative `HSL`/`WSL` and multiplied by `-1`).
* **Dual FX Conversion Without Double Decimal Shift**: Upstream `source_aligned_product` tables already apply `TCURX` decimal shifts. `accounts_payable_insights` joins `exchange_rates` twice (`fx_local` for `HWAER -> target_currency` on FI subledger amounts; `fx_doc` for `WAERS -> target_currency` on MM parked invoices and document-currency cash discount amounts `SKFBT`/`WSKTO`) without re-applying `TCURX`.
* **Parked vs. Blocked Mutual Exclusivity**: `is_parked_invoice` (`record_source_type = 'MM_PARKED_INVOICE'`) and `is_blocked_invoice` (`record_source_type = 'FI_SUBLEDGER' AND is_open_as_of_reference_date = TRUE AND COALESCE(TRIM(payment_block_key_zlspr), '') != ''`) are mutually exclusive.

---

## 5. Change Log

| Date | Type of change | Change details |
| :--- | :--- | :--- |
| 29.10.2026 | Release | Initial creation and validation of the Accounts Payable Insights SAP data product. |
| 18.11.2026 | Bug fix | Normalized blank exchange-rate types, currency codes, and initial SAP date or zero-filled document sentinels across ECC and S/4HANA; added symmetric subledger fallbacks across FI items, `BSEG`, and `BKPF`; disambiguated ledger-only `ACDOCA` lines by `DOCLN` and derived S/4HANA `SHKZG` from `BSEG` and net balance signs; fixed immediate zero-day cash discount deadlines. |
| 20.11.2026 | Bug fix | Fall back to `ABS(WRBTR)` amounts on discount-bearing ECC and S/4HANA sales-related vendor credit invoices (`SHKZG = 'H'`, `XUMSW = 'X'`) with missing or zero `SKFBT` values when the `BSEG.XSKRL` flag is not `'X'`, prorate residual clearing-payment `WSKTO` amounts across unallocated invoices in mixed packets, and pass non-zero realized `WSKTO` amounts through cash-discount metrics. |
| 23.11.2026 | Bug fix | Standardized `fiscal_year_period` and `clearing_fiscal_year_period` across Accounts Payable Insights models and views to 7-character `YYYYPPP` format, validated S/4HANA `FISCYEARPER` against strict 7-digit format before fallback, and clamped special-period `clearing_fiscal_year_period` to `fiscal_year_period` when clearing is on or after the posting date. |
| 23.11.2026 | Bug fix | Updated `accounts_payable_insights` period resolution for `fiscal_year_period` and `clearing_fiscal_year_period` to use shared parameterized CTE builders in `fi_reporting_helper.js` with direct earliest-cutoff `T009`/`T009B` lookup (supporting contiguous cross-year `XJABH = 'X'` wraps within `<= 45` days for `>= 12`-period variants and `<= 95` days for fewer-period variants while rejecting unmaintained gaps, wrapping across current and next year for complete year-independent variants, and honoring configured `BUTAG` literally clamped to month-end), resolve clearing periods authoritatively from clearing-document `BKPF` (`AUGBL`, `AUGGJ`) headers ahead of `T009B`, emit `NULL` symmetrically for unresolved posting and clearing periods on configured non-calendar `T009` variants missing `T009B` rows, apply the universal clearing-period clamp (`clearing_fiscal_year_period < fiscal_year_period` when `clearing_date_augdt >= posting_date_budat`), and carry `is_cleared_as_of_reference_date` in `accounts_payable_turnover_by_fiscal_period` so cleared items with unresolvable clearing periods are excluded from open closing balances. |

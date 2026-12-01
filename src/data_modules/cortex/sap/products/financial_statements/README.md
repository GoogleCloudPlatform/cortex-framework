# Financial Statements Data Product

This data product includes SAP Financial Statements (`balance_sheet` and `profit_and_loss`) from the Financial Accounting (FI) and Controlling (CO) modules in the Finance domain in SAP S/4HANA or SAP ECC. It provides periodic and cumulative closing balances for the Balance Sheet (`balance_sheet`) and periodic and year-to-date (YTD) operational results by Cost Center, Profit Center, and Business Area for the Profit and Loss / Income Statement (`profit_and_loss`), mapped across the flattened Financial Statement Version (FSV) hierarchy (`financial_statement_version_hierarchy_flattened`) with dynamic contra-account balance-side routing (`effective_balance_side`, `group_balance_indicator_xverd`), compounded sign-inversion multipliers (`cumulative_sign_multiplier`), fiscal calendar period boundaries (`period_start_date`, `period_end_date`, `fiscal_quarter`), and multi-currency conversion (`period_end_exchange_rate_ukurs`, `average_exchange_rate_ukurs`, `max_exchange_rate_ukurs`).

## 1. Overview & Business Value

*   **Business Purpose:** Automates statutory and management Balance Sheet (`RFBILA00` / Fiori *Balance Sheet/Income Statement* `F0708`) and Profit and Loss (Income Statement) reporting in BigQuery by integrating General Ledger balances and Universal Journal postings with flattened Financial Statement Version (FSV) hierarchies, fiscal period calendars, and multi-rate foreign currency translation.
*   **Key Metrics & Use Cases:**
    *   **Balance Sheet Position & Cumulative Closing Balances (`balance_sheet`):** Tracks period net activity (`period_net_amount_in_local_currency`) and intra-year cumulative closing balances (`cumulative_amount_in_local_currency`, summing carry-forward period `'000'` through posting period `P`) across Assets, Liabilities, and Equity hierarchy nodes, translated at period-end closing exchange rates (`period_end_exchange_rate_ukurs`) as primary target currency metrics (`period_net_amount_in_target_currency`, `cumulative_amount_in_target_currency`) alongside IAS 21 / ASC 830 sensitivity columns (`cumulative_amount_in_target_currency_at_avg_rate`, `cumulative_amount_in_target_currency_at_max_rate`).
    *   **Profit and Loss Performance & Dimensional CO Slicing (`profit_and_loss`):** Tracks periodic and year-to-date (YTD) revenue and expense performance sliced by Cost Center (`cost_center_kostl`), Profit Center (`profit_center_prctr`), and Business Area (`business_area_gsber`), translated at period average exchange rates (`average_exchange_rate_ukurs`) as primary target currency metrics (`period_net_amount_in_target_currency`, `cumulative_amount_in_target_currency`) alongside closing-rate and maximum-rate comparative columns (`_at_closing_rate`, `_at_max_rate`).
    *   **Dynamic Contra-Account Switching & Sign-Adjusted Display Amounts:** Evaluates cumulative account balances (`company_account_cumulative_balance`) or grouped FSV leaf item balances (`ergsl_group_cumulative_balance` when `group_balance_indicator_xverd = 'X'`) against FSV contra-node indicators (`effective_balance_side IN ('S', 'H', 'B')`) so bank and clearing accounts dynamically route to the Asset (`'S'`) or Liability (`'H'`) branch of the FSV hierarchy, and projects both raw accounting-signed amounts and `cumulative_sign_multiplier`-adjusted display amounts (`display_*`).

## 2. Data Assets Catalog

This data product exposes the following BigQuery data assets:

| Data Asset | Description | Source Systems |
| :--- | :--- | :--- |
| `balance_sheet` | This table is based on SAP S/4HANA or SAP ECC Financial Accounting (FI) module in the Finance domain and provides periodic and cumulative Balance Sheet closing balances mapped across the flattened Financial Statement Version (FSV) hierarchy with multilingual descriptions, dynamic contra-account balance-side routing, compounded sign-inversion multipliers, fiscal calendar dates, and multi-currency conversion. The data is captured at the granularity of Client (Mandant), Company Code, Chart of Accounts, Financial Statement Version, Language Key, Ledger in General Ledger Accounting, Hierarchy Node, Leaf Financial Statement Item, G/L Account Number, Business Area, Fiscal Year, Posting Period, and Target Currency, ensuring a unique audit trail for every record. | `SAP ECC` / `SAP S/4HANA` |
| `profit_and_loss` | This table is based on SAP S/4HANA or SAP ECC Financial Accounting (FI) and Controlling (CO) modules in the Finance domain and provides periodic and year-to-date (YTD) Profit and Loss (Income Statement) amounts mapped across the flattened Financial Statement Version (FSV) hierarchy with Cost Center, Profit Center, and Business Area dimensions, dynamic contra-account balance-side routing, compounded sign-inversion multipliers, fiscal calendar dates, and multi-currency conversion. The data is captured at the granularity of Client (Mandant), Company Code, Chart of Accounts, Financial Statement Version, Language Key, Ledger in General Ledger Accounting, Hierarchy Node, Leaf Financial Statement Item, G/L Account Number, Cost Center, Profit Center, Business Area, Fiscal Year, Posting Period, and Target Currency, ensuring a unique audit trail for every record. | `SAP ECC` / `SAP S/4HANA` |

### Entity Relationship Diagram (ERD)

<!-- ERD_START -->
```mermaid
erDiagram
    company_codes {
        string client_mandt PK
        string company_code_bukrs PK
    }
    general_ledger_accounts {
        string client_mandt PK
        string chart_of_accounts_ktopl PK
        string gl_account_number_saknr PK
    }
    new_general_ledger_totals {
        string client_rclnt PK
        string ledger_rldnr PK
        string company_code_rbukrs PK
        string fiscal_year_ryear PK
        string account_number_racct PK
        string cost_center_rcntr PK
        string profit_center_prctr PK
        string business_area_rbusa PK
    }
    classic_general_ledger_totals {
        string client_rclnt PK
        string ledger_rldnr PK
        string company_code_bukrs PK
        string fiscal_year_ryear PK
        string account_number_racct PK
        string business_area_rbusa PK
    }
    accounting_documents_header {
        string client_mandt PK
        string company_code_bukrs PK
        string document_number_belnr PK
        string fiscal_year_gjahr PK
    }
    accounting_documents_item {
        string client_mandt PK
        string company_code_bukrs PK
        string document_number_belnr PK
        string fiscal_year_gjahr PK
        string line_item_buzei PK
    }
    universal_journal_entry_line_items {
        string client_rclnt PK
        string ledger_in_general_ledger_accounting_rldnr PK
        string company_code_rbukrs PK
        string fiscal_year_gjahr PK
        string accounting_document_number_belnr PK
        string ledger_gl_line_item_docln PK
    }
    financial_statement_version_hierarchy_flattened {
        string client_mandt PK
        string chart_of_accounts_ktopl PK
        string financial_statement_version_versn PK
        string language_key_spras PK
        string gl_account_number_saknr PK
        string leaf_financial_statement_item_ergsl PK
        string effective_balance_side PK
        string hierarchy_node PK
        string parent_node PK
    }
    fiscal_year_variants {
        string client_mandt PK
        string fiscal_year_variant_periv PK
    }
    fiscal_year_variant_periods {
        string client_mandt PK
        string fiscal_year_variant_periv PK
        string year_bdatj PK
        string posting_period_poper PK
    }
    exchange_rates {
        string client_mandt PK
        string exchange_rate_type_kurst PK
        string from_currency_fcurr PK
        string to_currency_tcurr PK
        date conv_date PK
    }
    balance_sheet {
        string client_mandt PK
        string company_code_bukrs PK
        string chart_of_accounts_ktopl PK
        string financial_statement_version_versn PK
        string language_key_spras PK
        string ledger_rldnr PK
        string hierarchy_node PK
        string leaf_financial_statement_item_ergsl PK
        string gl_account_number_saknr PK
        string business_area_gsber PK
        string fiscal_year_gjahr PK
        string posting_period_poper PK
        string target_currency PK
    }
    profit_and_loss {
        string client_mandt PK
        string company_code_bukrs PK
        string chart_of_accounts_ktopl PK
        string financial_statement_version_versn PK
        string language_key_spras PK
        string ledger_rldnr PK
        string hierarchy_node PK
        string leaf_financial_statement_item_ergsl PK
        string gl_account_number_saknr PK
        string cost_center_kostl PK
        string profit_center_prctr PK
        string business_area_gsber PK
        string fiscal_year_gjahr PK
        string posting_period_poper PK
        string target_currency PK
    }

    company_codes ||--o{ balance_sheet : "provides company chart of accounts, FYV, and local currency"
    company_codes ||--o{ profit_and_loss : "provides company chart of accounts, FYV, and local currency"
    general_ledger_accounts ||--o{ balance_sheet : "filters balance sheet accounts (xbilk = X)"
    general_ledger_accounts ||--o{ profit_and_loss : "filters P&L accounts and provides gvtyp"
    new_general_ledger_totals ||--o{ balance_sheet : "provides ECC New G/L period totals"
    classic_general_ledger_totals ||--o{ balance_sheet : "provides ECC Classic G/L fallback totals"
    new_general_ledger_totals ||--o{ profit_and_loss : "provides ECC New G/L period totals with CO objects"
    accounting_documents_header ||--o{ accounting_documents_item : "client_mandt, company_code_bukrs, document_number_belnr, fiscal_year_gjahr"
    accounting_documents_item ||--o{ profit_and_loss : "provides ECC Classic G/L fallback items with kostl and prctr"
    universal_journal_entry_line_items ||--o{ balance_sheet : "provides S/4HANA Universal Journal balance sheet postings"
    universal_journal_entry_line_items ||--o{ profit_and_loss : "provides S/4HANA Universal Journal P&L postings"
    financial_statement_version_hierarchy_flattened ||--o{ balance_sheet : "maps leaf G/L accounts across FSV ancestor nodes"
    financial_statement_version_hierarchy_flattened ||--o{ profit_and_loss : "maps leaf G/L accounts across FSV ancestor nodes"
    fiscal_year_variants ||--o{ balance_sheet : "resolves fiscal year calendar attributes"
    fiscal_year_variant_periods ||--o{ balance_sheet : "resolves period start and end calendar dates"
    fiscal_year_variants ||--o{ profit_and_loss : "resolves fiscal year calendar attributes"
    fiscal_year_variant_periods ||--o{ profit_and_loss : "resolves period start and end calendar dates"
    exchange_rates ||--o{ balance_sheet : "converts local currency balances to target currencies"
    exchange_rates ||--o{ profit_and_loss : "converts local currency amounts to target currencies"
```
<!-- ERD_END -->

## 3. Data Foundation & Source Tables

To build these assets, the following upstream L1 source-aligned data products must be available in the data foundation / L1 product layer:

| Source Table | Name / Description | System Source | Used by Asset(s) |
| :--- | :--- | :--- | :--- |
| `company_codes` | Company Codes (`T001` via `sap_global_settings`) | `Common` | `balance_sheet`, `profit_and_loss` |
| `general_ledger_accounts` | G/L Account Master (`SKA1` via `sap_general_ledger_accounts`) | `Common` | `balance_sheet`, `profit_and_loss` |
| `new_general_ledger_totals` | General Ledger: Totals (`FAGLFLEXT` via `sap_general_ledger_items`) | `ECC-only` | `balance_sheet` (ECC), `profit_and_loss` (ECC) |
| `classic_general_ledger_totals` | G/L Account Master Record Transaction Figures (`GLT0` via `sap_general_ledger_items`) | `ECC-only` | `balance_sheet` (ECC) |
| `accounting_documents_header` | Accounting Document Header (`BKPF` via `sap_accounting_documents`) | `ECC-only` | `profit_and_loss` (ECC Classic G/L fallback) |
| `accounting_documents_item` | Accounting Document Segment (`BSEG` via `sap_accounting_documents`) | `ECC-only` | `profit_and_loss` (ECC Classic G/L fallback) |
| `universal_journal_entry_line_items` | Universal Journal Entry Line Items (`ACDOCA` via `sap_universal_journal`) | `S4-only` | `balance_sheet` (S/4HANA), `profit_and_loss` (S/4HANA) |
| `financial_statement_version_hierarchy_flattened` | Flattened FSV Hierarchy (`sap_financial_statement_structure_versions`) | `Common` | `balance_sheet`, `profit_and_loss` |
| `fiscal_year_variants` | Fiscal Year Variants (`T009` via `sap_fiscal_year_variants`) | `Common` | `balance_sheet`, `profit_and_loss` |
| `fiscal_year_variant_periods` | Fiscal Year Variant Periods (`T009B` via `sap_fiscal_year_variants`) | `Common` | `balance_sheet`, `profit_and_loss` |
| `exchange_rates` | Daily Exchange Rates (`TCURR` / `TCURF` / `TCURX` via `sap_currency_conversion`) | `Common` | `balance_sheet`, `profit_and_loss` |

## 4. Transformations & Design Decisions

This section details the critical engineering and design decisions behind the transformations.

### A. Granularity & Primary Keys

*   **`balance_sheet` (13-column `uniqueKeys`)**: `client_mandt`, `company_code_bukrs`, `chart_of_accounts_ktopl`, `financial_statement_version_versn`, `language_key_spras`, `ledger_rldnr`, `hierarchy_node`, `leaf_financial_statement_item_ergsl`, `gl_account_number_saknr`, `business_area_gsber`, `fiscal_year_gjahr`, `posting_period_poper`, and `target_currency`.
*   **`profit_and_loss` (15-column `uniqueKeys`)**: Extends the `balance_sheet` primary key with Controlling dimensions `cost_center_kostl` and `profit_center_prctr` (`client_mandt`, `company_code_bukrs`, `chart_of_accounts_ktopl`, `financial_statement_version_versn`, `language_key_spras`, `ledger_rldnr`, `hierarchy_node`, `leaf_financial_statement_item_ergsl`, `gl_account_number_saknr`, `cost_center_kostl`, `profit_center_prctr`, `business_area_gsber`, `fiscal_year_gjahr`, `posting_period_poper`, and `target_currency`).
*   *Rationale for `leaf_financial_statement_item_ergsl` in `uniqueKeys`*: When an FSV assigns the same G/L account to multiple leaf items or contra branches that converge on a common ancestor folder (`hierarchy_node`), retaining `leaf_financial_statement_item_ergsl` prevents duplicate-key collisions at ancestor nodes while allowing BI dashboards to aggregate `SUM(cumulative_amount_in_target_currency)` or `SUM(display_cumulative_amount_in_target_currency)` at any `hierarchy_node`.

### B. Joins & Relationship Logic

*   **Pre-Aggregation Before FSV Hierarchy & Currency Fan-Out:** Both models share common CTE builders in `src/data_modules/cortex/includes/fi_reporting_helper.js` (`buildCompanyAndFsvVariantsCtes`, `buildActivePeriodsCtes`, `buildCalendarAndExchangeRatesCtes`, and `buildFsvContraEvaluationCtes`). They first aggregate G/L transactions (`FAGLFLEXT`/`GLT0`/`BKPF`+`BSEG` in ECC; `ACDOCA` in S/4HANA) to period totals (`gl_period_totals`) and compute intra-year cumulative window balances (`cumulative_balances_raw`) on a dense `(active_accounts x active_periods)` grid generated via `UNNEST(GENERATE_ARRAY(min_period, LEAST(max_normal_period_num, normal_periods_anzbp)))` across the ledger's fiscal-year period horizon (`ledger_year_period_horizon`) **before** joining the multi-level `financial_statement_version_hierarchy_flattened` hierarchy (`~5–10x` ancestor fan-out per language).
*   **Dynamic Contra-Account Balance-Side Switching (`active_leaf_balances`):** Evaluates each G/L account's cumulative closing balance (`company_account_cumulative_balance` across all CO sub-assignments) or paired FSV contra-item group balance (`ergsl_group_cumulative_balance` summed once per account across group-balanced accounts sharing the same `'S'`/`'H'` contra signature `fsv_account_contra_signatures` when account-level `account_xverd = 'X'`) at the leaf level (`fsv_leaf_assignments` where `is_leaf_node = TRUE`). Only the active leaf branch (`candidate_balance_side IN ('B', IF(eval_balance < 0, 'H', 'S'))`) is retained and joined to `financial_statement_version_hierarchy_flattened` (`ON alb.leaf_financial_statement_item_ergsl = fsv.leaf_financial_statement_item_ergsl AND alb.candidate_balance_side = fsv.effective_balance_side`), ensuring that paired (`'S'`/`'H'`) contra accounts route to their active branch without duplicate or dropped contra-group balances, while unpaired one-sided (`'S'`-only or `'H'`-only) leaf assignments emit only in periods where the evaluated balance matches the configured side.
*   **Fiscal Calendar Period Boundary Resolution (`period_calendar`):** Joins `fiscal_year_variants` (`T009`) and `fiscal_year_variant_periods` (`T009B`) for each `(client_mandt, fiscal_year_variant_periv, fiscal_year_gjahr, posting_period_poper)` to compute `fiscal_quarter` (`1..4`), `period_start_date`, and `period_end_date` using BigQuery `SAFE.DATE` and `LAST_DAY` (clamping special periods `013..016` to the final normal period's calendar month-end and mapping carry-forward period `000` to the opening day of period `001`), with deterministic fallback to standard calendar months (`K4`) when `T009B` rows are absent.
*   **Multi-Rate Currency Conversion (`period_exchange_rates`):** Joins pre-expanded daily `exchange_rates` (`conv_date <= period_end_date`, cast to `NUMERIC` via `SAFE_CAST(ROUND(fx.exchange_rate_ukurs, 9) AS NUMERIC)`) for each configured `target_currency` and `exchange_rate_type` (default `'M'`) to derive:
    *   `period_end_exchange_rate_ukurs`: Latest effective rate on or before `period_end_date` (`rn_closing = 1`).
    *   `average_exchange_rate_ukurs`: Arithmetic average of daily rates within `[period_start_date, period_end_date]` (`SAFE_CAST(ROUND(AVG(...), 9) AS NUMERIC)`), falling back to `period_end_exchange_rate_ukurs` if no rate quotation falls inside the period window.
    *   `max_exchange_rate_ukurs`: Maximum daily rate within `[period_start_date, period_end_date]`, falling back to `period_end_exchange_rate_ukurs`.

### C. Incremental Load Strategy & Materialization Tradeoffs

*   **Supported Materialization Types:** `table` | `view`
*   **Why `materializationType: table` is the Default OOTB Configuration:**
    1.  **Full-Year Cumulative Window & Contra-Node Dependencies:** Both `balance_sheet` and `profit_and_loss` compute intra-year cumulative balances (`SUM(...) OVER (PARTITION BY ..., fiscal_year_gjahr ORDER BY posting_period_poper)`) and dynamic contra-account routing (`XSOLL`/`XHABN`/`XVERD`) across all periods of a fiscal year, and depend on recursive FSV hierarchy paths (`financial_statement_version_hierarchy_flattened`). A naive `recordstamp` incremental merge on individual posting periods would fail to cascade prior-period adjustments, FSV structure edits, or retroactive exchange-rate updates into subsequent periods' cumulative balances and contra-branch assignments.
    2.  **BI Dashboard Latency & BigQuery Slot Economy:** Pre-materializing `balance_sheet` and `profit_and_loss` as physical BigQuery tables clustered by `client_mandt, company_code_bukrs, financial_statement_version_versn, fiscal_year_gjahr` avoids re-executing the `ACDOCA`/`FAGLFLEXT`/`BSEG` aggregation, window functions, 6-level FSV hierarchy expansion, and currency joins on every Looker, Power BI, or conversational BI query. Because the grain is summarized by period and account (rather than document line item), a full table refresh processes rapidly at low cost while delivering sub-second dashboard queries.
*   **Opt-In `materializationType: view` Override for Real-Time Zero-Storage Reporting:**
    *   Customers who require real-time read-through to `ACDOCA` or `FAGLFLEXT` without scheduled table refresh latency (and who accept higher per-query BigQuery slot consumption) can override `materializationType: view` in their deployment configuration YAML (`config/cortex/sap/products/financial_statements/table_settings.yaml`) without modifying any SQL or JavaScript definitions.

### D. ERP Source System Differences (ECC vs. S/4HANA)

*   **`balance_sheet`**:
    *   **ECC (`definitions/ecc/balance_sheet.js`)**: Filters Balance Sheet accounts via `general_ledger_accounts.balance_sheet_account_xbilk = 'X'`. Unpivots carry-forward `balance_carried_forward_in_local_currency_hslvt` (`posting_period_poper = '000'`) and period buckets `total_transactions_in_period_in_local_currency_hsl01`..`hsl16` (`'001'`..`'016'`) in a single table scan via `CROSS JOIN UNNEST([STRUCT(...)])` from `new_general_ledger_totals` (`FAGLFLEXT`) and/or `classic_general_ledger_totals` (`GLT0`), controlled by validated `filters.ecc_gl_mode` (`"auto"` default: uses `FAGLFLEXT` for `(client_mandt, company_code_bukrs, fiscal_year_gjahr)` combinations present in `FAGLFLEXT` and automatically falls back to `GLT0` for Classic G/L company codes or pre-migration fiscal years; `"new_gl"` / `"faglflext"`; or `"classic_gl"` / `"glt0"` / `"bseg"`). Preserves SAP's native signed amounts on `HSLVT`/`HSL01..16` (where debit is positive and credit is negative).
    *   **S/4HANA (`definitions/s4/balance_sheet.js`)**: Aggregates `universal_journal_entry_line_items` (`ACDOCA`) filtered by `ledger_in_general_ledger_accounting_rldnr IN (filters.ledgers)`, `document_status_bstat IN ('', 'C', 'J')` (including carry-forward postings in period `'000'` and closing postings), and `type_of_a_general_ledger_account_glaccount_type IN (filters.bs_gl_account_types)` (default `['X', 'C']`, with fallback to `general_ledger_accounts.balance_sheet_account_xbilk = 'X'` when `glaccount_type` is blank).
*   **`profit_and_loss`**:
    *   **ECC (`definitions/ecc/profit_and_loss.js`)**: Filters P&L accounts via `COALESCE(TRIM(general_ledger_accounts.balance_sheet_account_xbilk), '') = ''` and enriches `pl_statement_account_type_gvtyp` (`SKA1.GVTYP`) and `'P' AS gl_account_type`. Supports validated `filters.ecc_gl_mode`:
        *   **New G/L Path (`new_general_ledger_totals` / `FAGLFLEXT`)**: Unpivots `total_transactions_in_period_in_local_currency_hsl01`..`hsl16` (`'001'`..`'016'`, excluding carry-forward period `'000'`) in a single table scan via `CROSS JOIN UNNEST([STRUCT(...)])`, projecting `cost_center_rcntr AS cost_center_kostl`, `profit_center_prctr`, and `business_area_rbusa AS business_area_gsber`.
        *   **Classic G/L Fallback Path (`accounting_documents_header` `BKPF` + `accounting_documents_item` `BSEG`)**: Because `GLT0` does not store `KOSTL` or `PRCTR`, Classic G/L company-year combinations (in `"auto"` mode when `(client_mandt, company_code_bukrs, fiscal_year_gjahr)` is absent from `FAGLFLEXT`, or when `ecc_gl_mode` is `"classic_gl"` / `"glt0"` / `"bseg"`) aggregate posted line items from `BKPF` + `BSEG` (`document_status_bstat = ''`, `posting_period_monat != '000'`, joined on `document_number_belnr`), signing `amount_in_local_currency_dmbtr` via `debit_credit_indicator_shkzg` (`'S'` -> `+dmbtr`, `'H'` -> `-dmbtr`).
    *   **S/4HANA (`definitions/s4/profit_and_loss.js`)**: Aggregates `universal_journal_entry_line_items` (`ACDOCA`) filtered by `ledger_in_general_ledger_accounting_rldnr IN (filters.ledgers)`, `document_status_bstat = ''`, `posting_period_poper != '000'`, and `type_of_a_general_ledger_account_glaccount_type IN (filters.pnl_gl_account_types)` (default `['P', 'N']`, with fallback to `SKA1.XBILK = ''` when `glaccount_type` is blank), projecting `cost_center_rcntr AS cost_center_kostl`, `profit_center_prctr`, and `business_area_rbusa AS business_area_gsber`.

### E. Field Conversions & Calculations

*   **Multi-Year Carry-Forward & YTD Partitioning (`PARTITION BY ..., fiscal_year_gjahr`):**
    *   In `balance_sheet`, SAP stores the cumulative opening balance carried forward from all prior fiscal years in period `'000'` (`HSLVT` in `FAGLFLEXT`/`GLT0` or `POPER = '000'` in `ACDOCA`). Partitioning the cumulative window by `fiscal_year_gjahr` (`ORDER BY posting_period_poper ASC` starting at `'000'`) prevents double-counting prior years' balances when a company has multiple fiscal years of history. By default (`filters.include_carry_forward_period_000: false`), period `'000'` contributes to periods `'001'..'016'` and is filtered from the final output rows unless `include_carry_forward_period_000: true` is configured.
    *   In `profit_and_loss`, partitioning by `fiscal_year_gjahr` across a dense period spine (`'001'..'016'`) computes true Year-to-Date (YTD) cumulative P&L amounts that reset to zero at the start of each fiscal year and remain continuous across zero-activity intermediate periods.
*   **Accounting Sign vs. Display Sign (`cumulative_sign_multiplier`):**
    *   Raw amount columns (`period_net_amount_in_local_currency`, `cumulative_amount_in_local_currency`, `period_net_amount_in_target_currency`, `cumulative_amount_in_target_currency`) preserve SAP's accounting sign convention (debit positive `+`, credit negative `-`), so summing Assets (`+`) and Liabilities + Equity (`-`) nets to zero (`0.00`) when retained earnings / net income is included.
    *   Display amount columns (`display_period_net_amount_in_local_currency`, `display_cumulative_amount_in_local_currency`, `display_period_net_amount_in_target_currency`, `display_cumulative_amount_in_target_currency`) multiply the raw amount by `COALESCE(fsv.cumulative_sign_multiplier, 1)` (`+1` or `-1` from `FAGL_011PC.SIGN`), presenting credit-normal Liability, Equity, and Revenue items as positive numbers in executive dashboards when configured with `SIGN = '-'` in SAP.
*   **Primary Target Currency Rate Convention:**
    *   `balance_sheet` translates primary target currency columns (`period_net_amount_in_target_currency`, `cumulative_amount_in_target_currency`, and `display_*_in_target_currency`) at `period_end_exchange_rate_ukurs` (closing rate) and exposes `cumulative_amount_in_target_currency_at_avg_rate` and `cumulative_amount_in_target_currency_at_max_rate` for FX sensitivity analysis.
    *   `profit_and_loss` translates periodic target currency amounts (`period_net_amount_in_target_currency`) at each period's `average_exchange_rate_ukurs` and accumulates `cumulative_amount_in_target_currency` as the YTD running sum of those monthly average-rate translated periodic amounts (`SUM(ROUND(period_net_amount_in_local_currency * average_exchange_rate_ukurs, 2)) OVER (PARTITION BY ..., fiscal_year_gjahr, target_currency ORDER BY posting_period_poper ASC)`), ensuring IAS 21 / ASC 830 reconciliation where YTD target-currency P&L equals the sum of monthly target-currency P&L amounts, alongside comparative columns (`_at_closing_rate`, `_at_max_rate`).

## 5. Change Log

| Date | Type of change | Change details |
| :--- | :--- | :--- |
| 03.11.2026 | Initial Release | Added the `sap_financial_statements` consumption data product (`balance_sheet` and `profit_and_loss`) across SAP ECC and SAP S/4HANA. |
| 23.11.2026 | Bug fix | Standardized `fiscal_year_period` across Balance Sheet and Profit and Loss to 7-character `YYYYPPP` format. |

# Accounts Receivable Data Product

This data product includes information about SAP accounts receivable from the Financial Accounting (FI) module in the Finance domain in SAP S/4HANA or SAP ECC. It consolidates customer accounting transactions, open invoices, and cleared items into a standardized reporting layer. This empowers treasury teams and analytics platforms with insights into DSO (Days Sales Outstanding), aging analyses, and credit-risk modeling.

## 1. Overview & Business Value

*   **Business Purpose:** Consolidates customer accounting transactions, open invoices, and cleared items into a standardized reporting layer. This empowers treasury teams and analytics platforms with insights into DSO (Days Sales Outstanding), aging analyses, and credit-risk modeling.

*   **Key Metrics & Use Cases:**
    *   **Metric/Use Case 1:** Unified enterprise reporting and operational tracking.
    *   **Metric/Use Case 2:** High-fidelity analytics and AI-ready data ingestion.

## 2. Data Assets Catalog

This data product exposes the following BigQuery data assets:

| Data Asset | Description | Source Systems |
| :--- | :--- | :--- |
| `accounts_receivable` | This view is based on SAP S/4HANA Financial Accounting (FI) module in the Finance domain and provides a unified view of accounts receivable from the SAP S/4HANA universal ledger journal entries (ACDOCA, BKPF, BSEG), filtered by Customer account type to support DSO (Days Sales Outstanding) analysis, aging reporting, and credit-risk modeling. The data is captured at the granularity of Client (System), Company Code, Accounting Document Number, Fiscal Year, and Ledger G L Line Item, ensuring a unique audit trail for every record. | `SAP S/4HANA` |
| `customer_open_items` | This view is based on SAP ECC Financial Accounting (FI) module in the Finance domain and provides a detailed view of open customer transaction line items from SAP ECC (BSID) to support operational tracking and outstanding invoice analysis. The data is captured at the granularity of Client (System), Company Code, Fiscal Year, Accounting Document Number, and Document Line Item, ensuring a unique audit trail for every record. | `SAP ECC` |
| `customer_cleared_items` | This view is based on SAP ECC Financial Accounting (FI) module in the Finance domain and provides a detailed view of cleared customer transaction line items from SAP ECC (BSAD) to support historical reconciliation and customer payment auditing. The data is captured at the granularity of Client (System), Company Code, Fiscal Year, Accounting Document Number, and Document Line Item, ensuring a unique audit trail for every record. | `SAP ECC` |

### Entity Relationship Diagram (ERD)

```mermaid
erDiagram
    accounts_receivable {
        string client_mandt PK
        string company_code_bukrs PK
        string accounting_document_number_belnr PK
        integer fiscal_year_gjahr PK
        string ledger_g_l_line_item_docln PK
    }
    customer_cleared_items {
        string client_mandt PK
        string company_code_bukrs PK
        string fiscal_year_gjahr PK
        string document_number_belnr PK
        string line_item_buzei PK
    }
    customer_open_items {
        string client_mandt PK
        string company_code_bukrs PK
        string fiscal_year_gjahr PK
        string document_number_belnr PK
        string line_item_buzei PK
    }
```

## 3. Data Foundation & Source Tables

To build these assets, the following source tables must be available in the data foundation layer:

| Source Table | Name / Description | System Source | Used by Asset(s) |
| :--- | :--- | :--- | :--- |
| `bsid` | Operational source table. | `Common` | `customer_open_items` |
| `bsad` | Operational source table. | `Common` | `customer_cleared_items` |
| `acdoca` | Operational source table. | `Common` | `accounts_receivable` |
| `bkpf` | Operational source table. | `Common` | `accounts_receivable` |
| `bseg` | Operational source table. | `Common` | `accounts_receivable` |

## 4. Transformations & Design Decisions

This section details the critical engineering and design decisions behind the transformations.

### A. Granularity & Primary Keys

* `customer_open_items` (ECC): One record per open customer accounting document line item (`client_mandt`, `company_code_bukrs`, `fiscal_year_gjahr`, `document_number_belnr`, `line_item_buzei`). Nullable `BSID` secondary-index columns (`umsks`, `umskz`, `augdt`, `augbl`, `zuonr`) and the redundant `customer_kunnr` key are excluded from `uniqueKey` to align with the `BSEG` document key and prevent duplicate inserts on incremental merges.
* `customer_cleared_items` (ECC): One record per cleared customer accounting document line item (`client_mandt`, `company_code_bukrs`, `fiscal_year_gjahr`, `document_number_belnr`, `line_item_buzei`). Nullable `BSAD` secondary-index columns (`umsks`, `umskz`, `augdt`, `augbl`, `zuonr`) and the redundant `customer_kunnr` key are excluded from `uniqueKey` to align with the `BSEG` document key and prevent duplicate inserts on incremental merges.
* `accounts_receivable` (S4): One record per customer accounting entry line item (filtered by KOART = 'D' from ACDOCA joined to BKPF): `client_rclnt`, `ledger_rldnr`, `company_code_rbukrs`, `fiscal_year_gjahr`, `document_number_belnr`, `line_item_docln`.

### B. Joins & Relationship Logic

* `accounts_receivable` (S4): `acdoca` is joined to `bkpf` on client (`rclnt`/`mandt`), company code (`rbukrs`/`bukrs`), fiscal year (`gjahr`), and document number (`belnr`) to filter for customer entries. Additionally, `acdoca` is left joined to `bseg` on client (`rclnt`/`mandt`), company code (`rbukrs`/`bukrs`), fiscal year (`gjahr`), document number (`belnr`), and line item (`buzei`) to enrich with operational subledger fields.

### C. Incremental Load Strategy

*   **Supported Materialization Types:** `incremental` | `table` | `view`
*   **Incremental Logic:**
* `customer_open_items` (ECC): `incremental`
* `customer_cleared_items` (ECC): `incremental`
* `accounts_receivable` (S4): `incremental`
* `customer_open_items` (ECC): Filtered dynamically using `bsid.recordstamp` timestamp.
* `customer_cleared_items` (ECC): Filtered dynamically using `bsad.recordstamp` timestamp.
* `accounts_receivable` (S4): Filtered dynamically using `acdoca.recordstamp`, `bkpf.recordstamp`, or `bseg.recordstamp` timestamps.

### D. ERP Source System Differences (ECC vs. S/4HANA)

* `customer_open_items` (ECC) and `customer_cleared_items` (ECC) are legacy ECC transactional tables (`bsid`, `bsad`). In S4, they are combined into the unified journal table `acdoca`. We select customer specific entries (`koart = 'D'`) in S4 to represent similar accounts receivable records.
* **Field Selections:**
* `customer_open_items` (ECC): All operational fields from BSID.
* `customer_cleared_items` (ECC): All operational fields from BSAD.
* `accounts_receivable` (S4): All operational fields from ACDOCA joined to BKPF, and enriched with subledger-specific logistical fields (payment terms, blocks, dunning, etc.) from BSEG. Operating-concern-specific Profitability Analysis (CO-PA) characteristic columns (`acdoca.*_pa` fields generated into `APPEND_EEW_ACDOC_COPA` from the account-based CO-PA operating concerns of a given SAP system, e.g. `kmbrnd_pa`, `kmcatg_pa`, `kmkdgr_pa`, `kmland_pa`, `kmmakl_pa`, `kmvkbu_pa`, `beskz_pa`, `kmvtnr_pa`, `paph1_pa`, `paph2_pa`, `paph3_pa`, `vkbur_pa`) are excluded because they differ per system; the SAP-delivered placeholder `acdoc_copa_eew_dummy_pa` is kept. To add your own CO-PA characteristics, extend this product in a custom namespace (see the `extend_data_product` skill in `.agents/skills/extend_data_product` and the [Cortex Framework extensibility guide](https://docs.cloud.google.com/cortex/docs/extensibility-guide)); the SAP foundation `acdoca` table already passes through every physical `*_pa` column of your system.

### E. Field Conversions & Calculations

*   **Currency & Conversions:** Standardized using built-in currency shift logic for currencies with non-standard decimal formats (e.g. JPY, IDR).
*   **Field Selections:** Enriched with operational data and standard language text mappings where applicable.

## 5. Change Log

| Date | Type of change | Change details |
| :--- | :--- | :--- |
| 24.06.2026 | Release 7.0 | Release candidate validation completed. |
| 27.11.2026 | Release 7.1 | - Added `TCURX` currency decimal-shift support for ECC `customer_open_items`, `customer_cleared_items` (joining `BKPF`), and S/4HANA `accounts_receivable`.<br>- Restricted ECC `customer_open_items` and `customer_cleared_items` `uniqueKey` to the 5 non-null SAP FI keys (`client_mandt`, `company_code_bukrs`, `fiscal_year_gjahr`, `document_number_belnr`, `line_item_buzei`).<br>- Renamed 10 S/4HANA columns on `accounts_receivable` (`bus_transac_type_bttype`, `..._bdgt_account_company_code`, `..._coco_number`, `..._invoice_mov_categ`, and 6 `..._service_document_*` columns).<br>- Removed the 12 reference-system CO-PA characteristic columns from S/4HANA `accounts_receivable` (`brand_kmbrnd_pa`, `business_field_kmcatg_pa`, `customer_group_kmkdgr_pa`, `country_kmland_pa`, `material_group_kmmakl_pa`, `sales_office_kmvkbu_pa`, `procurement_type_beskz_pa`, `sales_employee_kmvtnr_pa`, `prod_hierarchy01_1_paph1_pa`, `prod_hierarchy01_2_paph2_pa`, `prod_hierarchy01_3_paph3_pa`, `sales_office_vkbur_pa`; sourced from `acdoca.*_pa`); they only exist on SAP systems whose operating concerns define these characteristics.<br>- **IMPORTANT:** Existing 7.0.x deployments require a one-time targeted `--full-refresh` on S/4HANA `accounts_receivable`, and on ECC `customer_open_items`/`customer_cleared_items` (mandatory when non-2-decimal currencies are posted, recommended otherwise; use `--vars='cortex_full_refresh=...'` if `data.security` is enabled). The one-time full refresh of S/4HANA `accounts_receivable` also removes the 12 CO-PA columns listed above. Dropping only these columns (`ALTER TABLE ... DROP COLUMN IF EXISTS`) is not a substitute: the 10 renamed columns would still abort governed incremental runs and historical amounts would stay without the `TCURX` decimal shift. Without the refresh the removed columns stay on upgraded tables (`onSchemaChange: EXTEND`: stale values on existing rows, `NULL` on new rows), and with `data.security` enabled the incremental run aborts with `Column removals are not allowed when onSchemaChange = 'EXTEND'`. |

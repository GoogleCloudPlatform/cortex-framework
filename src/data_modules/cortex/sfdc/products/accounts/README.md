# Accounts Data Product

This data product includes information about Salesforce accounts from the Sales Cloud module in the Sales domain in Salesforce. It provides a standardized catalog of customer, partner, prospect, and competitor business entities, parent-child account hierarchies, billing and shipping addresses with geocodes, firmographic metrics in both transaction and corporate currencies, and resolved owner attributes for enterprise analytics and CRM reporting.

## 1. Overview & Business Value

*   **Business Purpose:** Provides a single, consistent view of Salesforce account master data (`Account`), enabling downstream sales pipeline, service case management, marketing attribution, and customer 360 data products to analyze opportunities, contacts, cases, and activities by customer segment, industry, geography, and corporate hierarchy.
*   **Key Metrics & Use Cases:**
    *   **Customer Segmentation & Multi-Currency Firmographic Analysis:** Segment accounts by classification type (`type`), industry (`industry`), annual revenue in transaction (`annual_revenue`) and corporate (`annual_revenue_corporate_currency`) currencies, employee headcount (`number_of_employees`), and origination source (`account_source`).
    *   **Corporate Hierarchy & Territory Rollups:** Traverse parent-child corporate hierarchies (`parent_id`), analyze billing and shipping geographies (`billing_country`, `billing_state`, `shipping_country`, `shipping_state`), and track resolved account ownership (`owner_id`, `owner_name`, `owner_username`) and record type assignments (`record_type_id`).

## 2. Data Assets Catalog

This data product exposes the following BigQuery data assets:

| Data Asset | Description | Source Systems |
| :--- | :--- | :--- |
| `accounts` | This table is based on the Salesforce Sales Cloud module in the Sales domain and provides Accounts (`Account`) master data, including customer, partner, prospect, and competitor business entities, account hierarchy linkages, billing and shipping addresses with geocodes, industry and firmographic metrics in both transaction and corporate currencies, resolved account owner details, and audit metadata. The data is captured at the granularity of Account Identifier (`account_id`), ensuring a unique audit trail for every record. | `Salesforce` |

### Entity Relationship Diagram (ERD)

<!-- ERD_START -->
```mermaid
erDiagram
  accounts {
    string account_id PK "from account.id"
    string owner_id "from account.owner_id"
    string currency_iso_code "from account.currency_iso_code"
  }
  account {
    string id PK
    string owner_id FK
    string currency_iso_code FK
  }
  user {
    string id PK
  }
  currency_type {
    string iso_code PK
  }
  account ||--|| accounts : "grain: account_id"
  user ||--o{ account : "owns (owner_id)"
  currency_type ||--o{ account : "denominates (currency_iso_code)"
```
<!-- ERD_END -->

## 3. Data Foundation & Source Tables

To build these assets, the following source tables must be available in the data foundation layer:

| Source Table | Name / Description | System Source | Used by Asset(s) |
| :--- | :--- | :--- | :--- |
| `account` | Accounts (`Account`) | `Salesforce` | `accounts` |
| `user` | Users (`User`) | `Salesforce` | `accounts` |
| `currency_type` | Currency Types (`CurrencyType`) | `Salesforce` | `accounts` |

## 4. Transformations & Design Decisions

This section details the critical engineering and design decisions behind the transformations.

### A. Granularity & Primary Keys

*   **`accounts`**: Granularity is one row per Salesforce Account record (`account_id`), with soft-delete state tracked in-place via `is_deleted` (`account.IsDeleted`). Primary key is `account_id` (mapped from `account.Id`).

### B. Joins & Relationship Logic

*   **`accounts`**:
    *   Base table is the conformed Salesforce foundation table `account` (`cortex.sfdc.foundations.sfdc`), left-joined 1:1 to `user` (`owner_user.Id = account.OwnerId`) to resolve `owner_name` (`Name`) and `owner_username` (`Username`), and joined to `currency_type` (`source_currency.IsoCode = account.CurrencyIsoCode` and corporate `currency.corporateCurrencySubquery(...)` as `corporate_currency` filtered on `IsCorporate IS TRUE AND IsActive IS TRUE` and deduplicated via `ORDER BY SystemModstamp DESC LIMIT 1`) with zero row fan-out on `account_id`.
    *   *Soft-Delete State Propagation (`is_deleted`):* `accounts` projects `account.IsDeleted AS is_deleted` without a `WHERE account.IsDeleted IS FALSE` filter so that when an existing record is moved to or restored from the Salesforce Recycle Bin (`IsDeleted = TRUE` / `FALSE` with a newer `SystemModstamp`), Dataform's atomic `MERGE` updates `is_deleted` in-place on `account_id`. Downstream consumers and semantic views that require only active records can filter `WHERE NOT is_deleted`.
    *   *Excluded Custom & Package Columns:* Org-specific custom (`*__c`) columns are excluded to maintain a clean, org-agnostic first-party schema.

### C. Incremental Load Strategy

*   **Supported Materialization Types:** `incremental` | `table` | `view`
*   **Incremental Logic:**
    *   **`accounts`**: Delta updates track changes across all four joined foundation aliases (`["account", "owner_user", "source_currency", "corporate_currency"]`) via `incremental.getFilter(ctx, ["account", "owner_user", "source_currency", "corporate_currency"], "sfdc")`, projecting `GREATEST(...)` across those four `SystemModstamp` columns as `source_last_updated_at` so user display name updates and FX rate updates propagate automatically during incremental merges.
    *   **Merge Policy:** `EXTEND` on schema change to allow seamless field additions.

### D. Source System Differences

*   **`accounts`**: Single source (`builder: sfdc_product`). All 48 standard Salesforce `Account` attributes are mapped from `PascalCase` API names to `snake_case` alongside 4 resolved lookup/corporate currency fields (`annual_revenue_corporate_currency`, `corporate_currency_code`, `owner_name`, `owner_username`) and 2 audit timestamp columns (`54` total columns). Unlike SAP `CURR` fields, Salesforce exports `Account.AnnualRevenue` at true face value in transaction currency (`CurrencyIsoCode`), requiring static `CurrencyType` division rather than decimal exponent scaling.

### E. Field Conversions & Calculations

*   **Corporate Currency Conversion (`annual_revenue_corporate_currency`, `corporate_currency_code`):** Because Salesforce applies `DatedConversionRate` exclusively to dated `Opportunity` family objects while snapshot master metrics such as `Account.AnnualRevenue` convert using static org rates in `CurrencyType`, `currency.convertToCorporateCurrency("account.AnnualRevenue")` computes `ROUND(SAFE_DIVIDE(account.AnnualRevenue, source_currency.ConversionRate), corporate_currency.DecimalPlaces)` alongside `corporate_currency.IsoCode AS corporate_currency_code`.
*   **Audit Timestamps:** `GREATEST(...)` across `account`, `owner_user`, `source_currency`, and `corporate_currency` `SystemModstamp` values (defaulting nulls to `TIMESTAMP('1900-01-01 00:00:00+00')`) is projected as `source_last_updated_at`, and `CURRENT_TIMESTAMP()` is projected as `bq_loaded_at`.
*   **Soft-Delete State (`is_deleted`):** `account.IsDeleted` is projected as `is_deleted` and updated in-place via atomic `MERGE` on `account_id` without a `WHERE account.IsDeleted IS FALSE` filter, ensuring Recycle Bin deletions (`IsDeleted = TRUE`) and undeletions (`IsDeleted = FALSE`) are accurately reflected in incremental loads.

## 5. Change Log

| Date | Type of change | Change details |
| :--- | :--- | :--- |
| 12.10.2026 | Release | Initial creation and validation of the Accounts Salesforce data product |

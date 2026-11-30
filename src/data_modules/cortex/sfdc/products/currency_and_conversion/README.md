# Currency and Conversion Data Product

This data product includes information about Salesforce currency types and dated conversion rates from the Sales Cloud module in the Sales domain in Salesforce. It provides a standardized catalog of active and corporate ISO 4217 currency definitions, decimal precision settings, static conversion rates, and Advanced Currency Management date-effective exchange rate windows against the corporate currency for enterprise analytics and financial reporting.

## 1. Overview & Business Value

*   **Business Purpose:** Provides a single, consistent view of Salesforce organization currency definitions (`CurrencyType`) and Advanced Currency Management date-effective exchange rates (`DatedConversionRate`), enabling downstream sales, pipeline, and revenue data products to convert multi-currency opportunity, quote, and line-item amounts using either static org conversion rates or historical exchange rates active on the transaction close date.
*   **Key Metrics & Use Cases:**
    *   **Static & Time-Bound Multi-Currency Revenue Normalization:** Convert historical and forecasted transactional amounts into corporate or target reporting currencies using either static currency settings (`currency_types`) or by matching transaction dates (`CloseDate`) to the `[start_date, next_start_date)` effective rate window (`dated_conversion_rates`).
    *   **Currency & Exchange Rate Governance:** Track active vs. inactive currencies (`is_active`), corporate currency designation (`is_corporate`), decimal rounding precision (`decimal_places`), historical currency fluctuations (`conversion_rate`), active rate windows (`next_start_date = '9999-12-31'`), and user modification history (`created_by_id`, `last_modified_by_id`) across multi-currency Salesforce orgs.

## 2. Data Assets Catalog

This data product exposes the following BigQuery data assets:

| Data Asset | Description | Source Systems |
| :--- | :--- | :--- |
| `currency_types` | This table is based on the Salesforce Sales Cloud module in the Sales domain and provides Currency Types (`CurrencyType`) master data, including ISO 4217 currency codes, conversion rates against the corporate currency, decimal precision settings, and active and corporate status flags. The data is captured at the granularity of Currency Type Identifier (`currency_type_id`), ensuring a unique audit trail for every record. | `Salesforce` |
| `dated_conversion_rates` | This table is based on the Salesforce Sales Cloud module in the Sales domain and provides Dated Conversion Rates (`DatedConversionRate`) master data for Advanced Currency Management, including ISO 4217 currency codes, effective start dates, next effective start dates, and conversion rates against the corporate currency. The data is captured at the granularity of Dated Conversion Rate Identifier (`dated_conversion_rate_id`), ensuring a unique audit trail for every record. | `Salesforce` |

### Entity Relationship Diagram (ERD)

<!-- ERD_START -->
```mermaid
erDiagram
  currency_types {
    string currency_type_id PK "from currency_type.id"
  }
  currency_type {
    string id PK
  }
  dated_conversion_rates {
    string dated_conversion_rate_id PK "from dated_conversion_rate.id"
  }
  dated_conversion_rate {
    string id PK
  }
  currency_type ||--|| currency_types : "grain: currency_type_id"
  dated_conversion_rate ||--|| dated_conversion_rates : "grain: dated_conversion_rate_id"
```
<!-- ERD_END -->

## 3. Data Foundation & Source Tables

To build these assets, the following source tables must be available in the data foundation layer:

| Source Table | Name / Description | System Source | Used by Asset(s) |
| :--- | :--- | :--- | :--- |
| `currency_type` | Currency Types (`CurrencyType`) | `Salesforce` | `currency_types` |
| `dated_conversion_rate` | Dated Conversion Rates (`DatedConversionRate`) | `Salesforce` | `dated_conversion_rates` |

## 4. Transformations & Design Decisions

This section details the critical engineering and design decisions behind the transformations.

### A. Granularity & Primary Keys

*   **`currency_types`**: Granularity is one row per Salesforce Currency Type record. Primary key is `currency_type_id` (mapped from `currency_type.Id`).
*   **`dated_conversion_rates`**: Granularity is one row per Salesforce Dated Conversion Rate window record. Primary key is `dated_conversion_rate_id` (mapped from `dated_conversion_rate.Id`).

### B. Joins & Relationship Logic

*   **`currency_types`**:
    *   Direct projection from the conformed Salesforce foundation table `currency_type` (`cortex.sfdc.foundations.sfdc`).
    *   *Rationale:* `CurrencyType` is a self-contained master data SObject in Salesforce with no child or lookup fan-out at the currency definition grain.
    *   *Gotchas & Filters:* Unlike standard transactional SObjects (`Account`, `Opportunity`), the Salesforce `CurrencyType` object does not have an `IsDeleted` column (`IsActive` governs whether a currency is enabled).
*   **`dated_conversion_rates`**:
    *   Direct projection from the conformed Salesforce foundation table `dated_conversion_rate` (`cortex.sfdc.foundations.sfdc`).
    *   *Rationale:* `DatedConversionRate` is a self-contained master data SObject in Salesforce with no child or lookup fan-out at the date-effective rate window grain; `iso_code`, `created_by_id`, and `last_modified_by_id` are preserved as 1:1 foreign key attributes.
    *   *Gotchas & Filters:* Unlike standard transactional SObjects (`Account`, `Opportunity`), the Salesforce `DatedConversionRate` setup object has neither an `IsDeleted` soft-delete column nor an `IsActive` status flag, and physical deletions of unused or future dated rate rows in Salesforce Setup (or upstream raw/foundation table resets) do not propagate automatically under `incremental` materialization—synchronizing hard deletes requires a full refresh (`table` rebuild).

### C. Incremental Load Strategy

*   **Supported Materialization Types:** `incremental` | `table` | `view`
*   **Incremental Logic:**
    *   **`currency_types`**: Delta updates are performed using `currency_type.SystemModstamp` via `incremental.getFilter(ctx, ["currency_type"], "sfdc")`, projected as `source_last_updated_at` (`IFNULL(currency_type.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00'))`).
    *   **`dated_conversion_rates`**: Delta updates are performed using `dated_conversion_rate.SystemModstamp` via `incremental.getFilter(ctx, ["dated_conversion_rate"], "sfdc")`, projected as `source_last_updated_at` (`IFNULL(dated_conversion_rate.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00'))`).
    *   **Merge Policy:** `EXTEND` on schema change to allow seamless field additions.

### D. Source System Differences

*   **`currency_types`**: Single source (`builder: sfdc_product`). Standard Salesforce `CurrencyType` fields are mapped from `PascalCase` API names to `snake_case` (`Id` -> `currency_type_id`, `IsoCode` -> `iso_code`, `ConversionRate` -> `conversion_rate`, `DecimalPlaces` -> `decimal_places`, `IsActive` -> `is_active`, `IsCorporate` -> `is_corporate`, `CreatedDate` -> `created_date`, `CreatedById` -> `created_by_id`, `LastModifiedDate` -> `last_modified_date`, `LastModifiedById` -> `last_modified_by_id`).
*   **`dated_conversion_rates`**: Single source (`builder: sfdc_product`). Standard Salesforce `DatedConversionRate` fields are mapped from `PascalCase` API names to `snake_case` (`Id` -> `dated_conversion_rate_id`, `IsoCode` -> `iso_code`, `StartDate` -> `start_date`, `NextStartDate` -> `next_start_date`, `ConversionRate` -> `conversion_rate`, `CreatedDate` -> `created_date`, `CreatedById` -> `created_by_id`, `LastModifiedDate` -> `last_modified_date`, `LastModifiedById` -> `last_modified_by_id`).

### E. Field Conversions & Calculations

*   **Audit Timestamps:** Across both `currency_types` and `dated_conversion_rates`, `SystemModstamp` is wrapped with `IFNULL(..., TIMESTAMP('1900-01-01 00:00:00+00'))` for `source_last_updated_at`, and `CURRENT_TIMESTAMP()` is projected as `bq_loaded_at`.

## 5. Change Log

| Date | Type of change | Change details |
| :--- | :--- | :--- |
| 14.10.2026 | Release | Initial creation and validation of the Currency and Conversion Salesforce data product. |

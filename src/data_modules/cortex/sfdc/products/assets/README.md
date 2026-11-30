# Assets Data Product

This data product includes information about Salesforce installed customer assets (`Asset`) from the Sales Cloud module in the Sales domain in Salesforce. It provides a standardized catalog of customer-owned and installed products, serial numbers, parent and root asset hierarchies, lifecycle dates, purchase prices and recurring lifecycle amounts in both transaction and corporate currencies, physical site addresses, and resolved account, contact, product catalog, and owner attributes for enterprise installed-base and CRM reporting.

## 1. Overview & Business Value

*   **Business Purpose:** Provides a single, consistent view of Salesforce customer assets (`Asset`), enabling downstream installed-base management, subscription renewal, warranty and entitlement tracking, field service, and customer 360 data products to analyze deployed hardware, software licenses, and recurring revenue across accounts and global currencies.
*   **Key Metrics & Use Cases:**
    *   **Installed-Base Valuation & Recurring Revenue Analytics:** Analyze asset purchase value (`price`, `price_corporate_currency`), active Monthly Recurring Revenue (`current_mrr`, `current_mrr_corporate_currency`), current period billing (`current_amount`, `current_amount_corporate_currency`), and cumulative lifecycle value (`total_lifecycle_amount`, `total_lifecycle_amount_corporate_currency`) across product families (`product_family`), products (`product_name`, `product_code`, `stock_keeping_unit`), and customer accounts (`account_id`, `account_name`).
    *   **Asset Hierarchy, Warranty & Renewal Lifecycle Tracking:** Monitor multi-level asset configurations (`parent_id`, `root_asset_id`, `asset_level`), operational statuses (`status`), installation and expiration milestones (`purchase_date`, `install_date`, `usage_end_date`, `lifecycle_start_date`, `lifecycle_end_date`, `current_lifecycle_end_date`), competitor installations (`is_competitor_product`), physical site locations (`country`, `state`, `city`), and resolved ownership (`owner_id`, `owner_name`, `owner_username`).

## 2. Data Assets Catalog

This data product exposes the following BigQuery data assets:

| Data Asset | Description | Source Systems |
| :--- | :--- | :--- |
| `assets` | This table is based on the Salesforce Sales Cloud module in the Sales domain and provides Assets (`Asset`) master data, including customer-owned and installed products, serial numbers and stock keeping units (SKUs), parent and root asset hierarchies, purchase, installation, usage end, and subscription lifecycle dates, asset purchase prices and recurring lifecycle amounts in both transaction and corporate currencies, physical site addresses with geocodes, resolved account, contact, product catalog, and owner details, and audit metadata. The data is captured at the granularity of Asset Identifier (`asset_id`), ensuring a unique audit trail for every record. | `Salesforce` |

### Entity Relationship Diagram (ERD)

<!-- ERD_START -->
```mermaid
erDiagram
  assets {
    string asset_id PK "from asset.id"
    string account_id "from asset.account_id"
    string contact_id "from asset.contact_id"
    string currency_iso_code "from asset.currency_iso_code"
    string owner_id "from asset.owner_id"
    string product2_id "from asset.product2_id"
  }
  account {
    string id PK
  }
  asset {
    string id PK
    string account_id FK
    string contact_id FK
    string currency_iso_code FK
    string owner_id FK
    string product2_id FK
  }
  contact {
    string id PK
  }
  currency_type {
    string iso_code PK
  }
  product2 {
    string id PK
  }
  user {
    string id PK
  }
  asset ||--|| assets : "grain: asset_id"
  account ||--o{ asset : "owns (account_id)"
  contact ||--o{ asset : "associated with (contact_id)"
  currency_type ||--o{ asset : "denominates (currency_iso_code)"
  product2 ||--o{ asset : "defines (product2_id)"
  user ||--o{ asset : "manages (owner_id)"
```
<!-- ERD_END -->

## 3. Data Foundation & Source Tables

To build these assets, the following source tables must be available in the data foundation layer:

| Source Table | Name / Description | System Source | Used by Asset(s) |
| :--- | :--- | :--- | :--- |
| `account` | Accounts (`Account`) | `Salesforce` | `assets` |
| `asset` | Assets (`Asset`) | `Salesforce` | `assets` |
| `contact` | Contacts (`Contact`) | `Salesforce` | `assets` |
| `currency_type` | Currency Types (`CurrencyType`) | `Salesforce` | `assets` |
| `product2` | Products (`Product2`) | `Salesforce` | `assets` |
| `user` | Users (`User`) | `Salesforce` | `assets` |

## 4. Transformations & Design Decisions

This section details the critical engineering and design decisions behind the transformations.

### A. Granularity & Primary Keys

*   **`assets`**: Granularity is one row per Salesforce Asset record (`asset_id`), with soft-delete state tracked in-place via `is_deleted` (`asset.IsDeleted`). Primary key is `asset_id` (mapped from `asset.Id`).

### B. Joins & Relationship Logic

*   **`assets`**:
    *   Base table is the conformed Salesforce foundation table `asset` (`cortex.sfdc.foundations.sfdc`), left-joined 1:1 to:
        *   `contact` (`parent_contact.Id = asset.ContactId`) to resolve `contact_name` (`Name`) adjacent to `contact_id`.
        *   `account` (`parent_account.Id = asset.AccountId`) to resolve `account_name` (`Name`) adjacent to `account_id`.
        *   `product2` (`product2.Id = asset.Product2Id`) to resolve `product_name` (`Name`) and `product_family` (`Family`) adjacent to `product2_id`.
        *   `user` (`owner_user.Id = asset.OwnerId`) to resolve `owner_name` (`Name`) and `owner_username` (`Username`) adjacent to `owner_id`.
        *   `currency_type` (`source_currency.IsoCode = asset.CurrencyIsoCode`) and `(${currency.corporateCurrencySubquery(ctx.ref(datasetId, "currency_type"))})` (`corporate_currency`) on `TRUE` to convert `Price`, `CurrentMrr`, `CurrentAmount`, and `TotalLifecycleAmount` into corporate currency (`*_corporate_currency` alongside `corporate_currency_code`).
    *   *Rationale:* All lookup tables (`contact`, `account`, `product2`, `user`, `currency_type`) are joined on their unique primary keys (and `corporateCurrencySubquery` filters `IsCorporate IS TRUE AND IsActive IS TRUE` with `ORDER BY SystemModstamp DESC LIMIT 1`), guaranteeing zero row fan-out on `asset_id`. Self-referential asset hierarchy pointers (`ParentId` as `parent_id`, `RootAssetId` as `root_asset_id`, `AssetLevel` as `asset_level`) and secondary provider/servicer account links (`AssetProvidedById` as `asset_provided_by_id`, `AssetServicedById` as `asset_serviced_by_id`) are preserved as 1:1 foreign keys.
    *   *Soft-Delete State Propagation (`is_deleted`):* `assets` projects `asset.IsDeleted AS is_deleted` without a `WHERE asset.IsDeleted IS FALSE` filter so that when an existing record is moved to or restored from the Salesforce Recycle Bin (`IsDeleted = TRUE` / `FALSE` with a newer `SystemModstamp`), Dataform's atomic `MERGE` updates `is_deleted` in-place on `asset_id`. Downstream consumers and semantic views that require only active records can filter `WHERE NOT is_deleted`.
    *   *Excluded Custom & Package Columns:* Org-specific custom (`*__c`) columns are excluded to maintain a clean, org-agnostic first-party schema.

### C. Incremental Load Strategy

*   **Supported Materialization Types:** `incremental` | `table` | `view`
*   **Incremental Logic:**
    *   **`assets`**: Delta updates track changes across the base asset and all joined lookup tables (`["asset", "parent_contact", "parent_account", "product2", "owner_user", "source_currency", "corporate_currency"]`) via `incremental.getFilter(ctx, ["asset", "parent_contact", "parent_account", "product2", "owner_user", "source_currency", "corporate_currency"], "sfdc")`, projecting `GREATEST(...)` across all seven `SystemModstamp` columns as `source_last_updated_at` so account, contact, product catalog, owner, or exchange rate updates propagate automatically during incremental merges.
    *   **Merge Policy:** `EXTEND` on schema change to allow seamless field additions.

### D. Source System Differences

*   **`assets`**: Single source (`builder: sfdc_product`). All 47 non-watermark standard Salesforce `Asset` attributes are mapped from `PascalCase` API names to `snake_case` in exact foundation DDIC column order (with `is_deleted` placed immediately after `asset_id`) alongside 6 resolved lookup fields (`contact_name`, `account_name`, `product_name`, `product_family`, `owner_name`, `owner_username`), 5 corporate currency conversion columns (`corporate_currency_code`, `price_corporate_currency`, `current_mrr_corporate_currency`, `current_amount_corporate_currency`, `total_lifecycle_amount_corporate_currency`), and 2 audit timestamp columns (`60` total columns).

### E. Field Conversions & Calculations

*   **Static Corporate Currency Conversion (`includes/sfdc_currency.js`):** Standard Salesforce `Asset` currency fields do not use dated Opportunity exchange rates (`DatedConversionRate`); `Price`, `CurrentMrr`, `CurrentAmount`, and `TotalLifecycleAmount` are converted from `asset.CurrencyIsoCode` (`currency_iso_code`) to the active corporate currency (`corporate_currency_code`) via `ROUND(SAFE_DIVIDE(<amount>, source_currency.ConversionRate), corporate_currency.DecimalPlaces)` using `currency.convertToCorporateCurrency(...)`.
*   **Resolved Lookups (`contact_name`, `account_name`, `product_name`, `product_family`, `owner_name`, `owner_username`):** Display names and product catalog classifications from `contact`, `account`, `product2`, and `user` are resolved inline via 1:1 left joins so downstream semantic and BI queries do not require separate lookups on opaque 18-character Salesforce record identifiers.
*   **Audit Timestamps:** `GREATEST(...)` across `asset`, `parent_contact`, `parent_account`, `product2`, `owner_user`, `source_currency`, and `corporate_currency` `SystemModstamp` values (defaulting nulls to `TIMESTAMP('1900-01-01 00:00:00+00')`) is projected as `source_last_updated_at`, and `CURRENT_TIMESTAMP()` is projected as `bq_loaded_at`.
*   **Soft-Delete State (`is_deleted`):** `asset.IsDeleted` is projected as `is_deleted` and updated in-place via atomic `MERGE` on `asset_id` without a `WHERE asset.IsDeleted IS FALSE` filter, ensuring Recycle Bin deletions (`IsDeleted = TRUE`) and undeletions (`IsDeleted = FALSE`) are accurately reflected in incremental loads.

## 5. Change Log

| Date | Type of change | Change details |
| :--- | :--- | :--- |
| 15.10.2026 | Release | Initial creation and validation of the Assets Salesforce data product |

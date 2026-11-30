# Products and Pricing Data Product

This data product includes information about Salesforce products, price book headers, and price book entries from the Sales Cloud module in the Sales domain in Salesforce. It provides a standardized master data catalog of sellable products and services, product codes, stock keeping units (SKUs), product families, lifecycle availability and end-of-life dates, standard and custom price book headers, and multi-currency price book entries enriched with resolved price book names, standard price book indicators, product families, and corporate-currency converted list unit prices for enterprise analytics and revenue reporting.

## 1. Overview & Business Value

*   **Business Purpose:** Provides a single, consistent view of Salesforce product definitions (`Product2`), price book headers (`Pricebook2`), and price book entries (`PricebookEntry`), enabling downstream sales pipeline, opportunity line item, quoting, and revenue analytics data products to analyze product catalog structure, multi-currency list pricing, price book segmentation, and corporate-currency price standardization.
*   **Key Metrics & Use Cases:**
    *   **Product Catalog & Lifecycle Governance (`products`):** Analyze active, discontinued, and archived products (`is_active`, `is_archived`, `availability_date`, `discontinued_date`, `end_of_life_date`) across product families (`family`), product codes (`product_code`), stock keeping units (`stock_keeping_unit`), and base vs. bundle classifications (`type`, `configure_during_sale`, `is_assetizable`).
    *   **Price Book Segmentation (`price_book_headers`):** Distinguish the organization standard price book (`is_standard`) from regional, partner, and tier-specific custom price books (`name`, `description`, `currency_iso_code`, `is_active`).
    *   **Multi-Currency List Pricing & Corporate Currency Standardization (`price_book_entries`):** Compare product list prices in transaction currency (`unit_price`, `currency_iso_code`) alongside standardized corporate-currency list prices (`unit_price_corporate_currency`, `corporate_currency_code`), standard price inheritance flags (`use_standard_price`), and resolved parent catalog attributes (`pricebook_name`, `is_standard`, `product_family`).

## 2. Data Assets Catalog

This data product exposes the following BigQuery data assets:

| Data Asset | Description | Source Systems |
| :--- | :--- | :--- |
| `products` | This table is based on the Salesforce Sales Cloud module in the Sales domain and provides Products (`Product2`) master data, including product names, product codes, stock keeping units, product family groupings, units of measure, lifecycle availability and end-of-life dates, sale configuration attributes, active and archive status flags, and audit metadata. The data is captured at the granularity of Product Identifier (`product_id`), ensuring a unique audit trail for every record. | `Salesforce` |
| `price_book_headers` | This table is based on the Salesforce Sales Cloud module in the Sales domain and provides Price Book Headers (`Pricebook2`) master data, including price book display names, text descriptions, ISO 4217 currency codes, standard organization price book flags, active and archive status indicators, and audit metadata. The data is captured at the granularity of Price Book Header Identifier (`price_book_header_id`), ensuring a unique audit trail for every record. | `Salesforce` |
| `price_book_entries` | This table is based on the Salesforce Sales Cloud module in the Sales domain and provides Price Book Entries (`PricebookEntry`) master data, including product pricing within standard and custom price books, resolved price book name and standard price book flag, resolved product family, transaction currency list unit prices, corporate-currency converted unit prices, standard price inheritance flags, active and archive status indicators, and audit metadata. The data is captured at the granularity of Price Book Entry Identifier (`price_book_entry_id`), ensuring a unique audit trail for every record. | `Salesforce` |

### Entity Relationship Diagram (ERD)

<!-- ERD_START -->
```mermaid
erDiagram
  products {
    string product_id PK "from product2.id"
  }
  price_book_headers {
    string price_book_header_id PK "from pricebook2.id"
  }
  price_book_entries {
    string price_book_entry_id PK "from pricebook_entry.id"
    string price_book_header_id "from pricebook_entry.pricebook2_id"
    string product_id "from pricebook_entry.product2_id"
    string currency_iso_code "from pricebook_entry.currency_iso_code"
  }
  product2 {
    string id PK
  }
  pricebook2 {
    string id PK
  }
  pricebook_entry {
    string id PK
    string pricebook2_id FK
    string product2_id FK
    string currency_iso_code FK
  }
  currency_type {
    string id PK
    string iso_code
  }
  product2 ||--|| products : "grain: product_id"
  pricebook2 ||--|| price_book_headers : "grain: price_book_header_id"
  pricebook_entry ||--|| price_book_entries : "grain: price_book_entry_id"
  pricebook2 ||--o{ pricebook_entry : "pricebook_entry.pricebook2_id = pricebook2.id"
  product2 ||--o{ pricebook_entry : "pricebook_entry.product2_id = product2.id"
  currency_type ||--o{ pricebook_entry : "pricebook_entry.currency_iso_code = currency_type.iso_code"
```
<!-- ERD_END -->

## 3. Data Foundation & Source Tables

To build these assets, the following source tables must be available in the data foundation layer:

| Source Table | Name / Description | System Source | Used by Asset(s) |
| :--- | :--- | :--- | :--- |
| `product2` | Products (`Product2`) | `Salesforce` | `products`, `price_book_entries` |
| `pricebook2` | Price Book Headers (`Pricebook2`) | `Salesforce` | `price_book_headers`, `price_book_entries` |
| `pricebook_entry` | Price Book Entries (`PricebookEntry`) | `Salesforce` | `price_book_entries` |
| `currency_type` | Currency Types (`CurrencyType`) | `Salesforce` | `price_book_entries` |

## 4. Transformations & Design Decisions

This section details the critical engineering and design decisions behind the transformations.

### A. Granularity & Primary Keys

*   **`products`**: Granularity is one row per Salesforce Product record (`Product2`), with soft-delete state tracked in-place via `is_deleted` (`product2.IsDeleted`). Primary key is `product_id` (mapped from `product2.Id`).
*   **`price_book_headers`**: Granularity is one row per Salesforce Price Book Header record (`Pricebook2`), with soft-delete state tracked in-place via `is_deleted` (`pricebook2.IsDeleted`). Primary key is `price_book_header_id` (mapped from `pricebook2.Id`).
*   **`price_book_entries`**: Granularity is one row per Salesforce Price Book Entry record (`PricebookEntry`), with soft-delete state tracked in-place via `is_deleted` (`pricebook_entry.IsDeleted`). Primary key is `price_book_entry_id` (mapped from `pricebook_entry.Id`).

### B. Joins & Relationship Logic

*   **`products` & `price_book_headers`**:
    *   Direct 1:1 projections from the conformed Salesforce foundation tables `product2` and `pricebook2` (`cortex.sfdc.foundations.sfdc`).
    *   *Rationale:* `Product2` and `Pricebook2` are self-contained catalog master data SObjects with no child fan-out at the product or price book header grain; `based_on_id`, `external_data_source_id`, `created_by_id`, and `last_modified_by_id` are preserved as 1:1 foreign key attributes. Neither `Product2` nor `Pricebook2` contains monetary amount columns (`CurrencyIsoCode` is projected directly as `currency_iso_code` without currency conversion joins).
*   **`price_book_entries`**:
    *   Left-joins `pricebook_entry` to `pricebook2` (`ON pricebook_entry.Pricebook2Id = pricebook2.Id`) to resolve `pricebook2.Name AS pricebook_name` and `pricebook2.IsStandard AS is_standard`, left-joins to `product2` (`ON pricebook_entry.Product2Id = product2.Id`) to resolve `product2.Family AS product_family`, and left-joins to the `source_currency` CTE (`currency_type` deduplicated by `IsoCode` via `ROW_NUMBER() OVER (PARTITION BY IsoCode ORDER BY SystemModstamp DESC) = 1`, joined `ON pricebook_entry.CurrencyIsoCode = source_currency.IsoCode`) plus the active corporate currency subquery (`currency.corporateCurrencySubquery(...) AS corporate_currency` via `includes/sfdc_currency.js`) to compute `unit_price_corporate_currency` and `corporate_currency_code`.
    *   *Rationale:* `LEFT JOIN`s preserve every `PricebookEntry` row even if a referenced lookup or currency rate is absent, while `Pricebook2.Id` and `Product2.Id` are unique in the conformed foundation layer, the `source_currency` CTE deduplicates `currency_type` by `IsoCode` ordered by `SystemModstamp DESC`, and `corporateCurrencySubquery` enforces `LIMIT 1`, guaranteeing 1:1 join cardinality with zero row fan-out. Foreign keys `price_book_header_id` (aligned with `price_book_headers.price_book_header_id`) and `product_id` (aligned with `products.product_id`) are retained alongside the resolved lookup attributes (`pricebook_name`, `is_standard`, `product_family`).
*   **Soft-Delete State Propagation & Custom Columns Across All Three Assets**:
    *   *Soft-Delete State Propagation (`is_deleted`):* All three assets (`products`, `price_book_headers`, and `price_book_entries`) project `<table_alias>.IsDeleted AS is_deleted` without a `WHERE <table_alias>.IsDeleted IS FALSE` filter so that when an existing record is moved to or restored from the Salesforce Recycle Bin (`IsDeleted = TRUE` / `FALSE` with a newer `SystemModstamp`), Dataform's atomic `MERGE` updates `is_deleted` in-place by primary key (`product_id`, `price_book_header_id`, `price_book_entry_id`). Downstream consumers and semantic views that require only active records can filter `WHERE NOT is_deleted`.
    *   *Excluded Custom & Package Columns:* Org-specific custom (`*__c`) columns are excluded to maintain a clean, org-agnostic first-party schema.

### C. Incremental Load Strategy

*   **Supported Materialization Types:** `incremental` | `table` | `view`
*   **Incremental Logic:**
    *   **`products`**: Delta updates are performed using `product2.SystemModstamp` via `incremental.getFilter(ctx, ["product2"], "sfdc")`, projected as `source_last_updated_at` (`IFNULL(product2.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00'))`).
    *   **`price_book_headers`**: Delta updates are performed using `pricebook2.SystemModstamp` via `incremental.getFilter(ctx, ["pricebook2"], "sfdc")`, projected as `source_last_updated_at` (`IFNULL(pricebook2.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00'))`).
    *   **`price_book_entries`**: Delta updates track changes across all five joined aliases (`["pricebook_entry", "pricebook2", "product2", "source_currency", "corporate_currency"]`) via `incremental.getFilter(ctx, ["pricebook_entry", "pricebook2", "product2", "source_currency", "corporate_currency"], "sfdc")`, projecting `GREATEST(...)` across all five `SystemModstamp` columns as `source_last_updated_at` so price book name updates, product family reclassifications, and static currency conversion rate adjustments propagate during incremental runs.
    *   **Merge Policy:** `EXTEND` on schema change to allow seamless field additions.

### D. Source System Differences

*   **`products`**: Single source (`builder: sfdc_product`). All 31 non-watermark standard Salesforce `Product2` attributes are mapped from `PascalCase` API names to `snake_case` in foundation DDIC column order (with `is_deleted` placed immediately after `product_id`) alongside 2 audit timestamp columns (`33` total columns).
*   **`price_book_headers`**: Single source (`builder: sfdc_product`). All 14 non-watermark standard Salesforce `Pricebook2` attributes are mapped from `PascalCase` API names to `snake_case` in foundation DDIC column order alongside 2 audit timestamp columns (`16` total columns).
*   **`price_book_entries`**: Single source (`builder: sfdc_product`). All 16 non-watermark standard Salesforce `PricebookEntry` attributes are mapped from `PascalCase` API names to `snake_case` in foundation DDIC column order (with `is_deleted` placed immediately after `price_book_entry_id`, and `Pricebook2Id` / `Product2Id` aligned to `price_book_header_id` / `product_id`) alongside 3 resolved parent lookup fields (`pricebook_name`, `is_standard`, `product_family`), 2 corporate currency conversion columns (`unit_price_corporate_currency`, `corporate_currency_code`), and 2 audit timestamp columns (`23` total columns).

### E. Field Conversions & Calculations

*   **Corporate Currency Conversion (`unit_price_corporate_currency`, `corporate_currency_code` in `price_book_entries`):** Because `PricebookEntry` defines catalog list prices without a transaction close date, `unit_price_corporate_currency` is computed via `currency.convertToCorporateCurrency("pricebook_entry.UnitPrice")` (`ROUND(SAFE_DIVIDE(pricebook_entry.UnitPrice, source_currency.ConversionRate), corporate_currency.DecimalPlaces)`) using `includes/sfdc_currency.js` and `currency_type` (deduplicated by `IsoCode` ordered by `SystemModstamp DESC`), paired with `corporate_currency.IsoCode AS corporate_currency_code`.
*   **Parent Catalog Lookups (`pricebook_name`, `is_standard`, `product_family` in `price_book_entries`):** `pricebook2.Name`, `pricebook2.IsStandard`, and `product2.Family` are resolved inline via 1:1 `LEFT JOIN`s on `pricebook_entry.Pricebook2Id` (`price_book_header_id`) and `pricebook_entry.Product2Id` (`product_id`).
*   **Audit Timestamps:** Across `products` and `price_book_headers`, `SystemModstamp` is wrapped with `IFNULL(..., TIMESTAMP('1900-01-01 00:00:00+00'))` for `source_last_updated_at`; in `price_book_entries`, `GREATEST(...)` across all five joined `SystemModstamp` columns (defaulting nulls to `TIMESTAMP('1900-01-01 00:00:00+00')`) is projected as `source_last_updated_at`. All three tables project `CURRENT_TIMESTAMP()` as `bq_loaded_at`.
*   **Soft-Delete State (`is_deleted`):** `product2.IsDeleted`, `pricebook2.IsDeleted`, and `pricebook_entry.IsDeleted` are projected as `is_deleted` and updated in-place via atomic `MERGE` on `product_id`, `price_book_header_id`, and `price_book_entry_id` without a `WHERE <table_alias>.IsDeleted IS FALSE` filter, ensuring Recycle Bin deletions (`IsDeleted = TRUE`) and undeletions (`IsDeleted = FALSE`) are accurately reflected in incremental loads.

## 5. Change Log

| Date | Type of change | Change details |
| :--- | :--- | :--- |
| 14.10.2026 | Release | Initial creation and validation of the Products and Pricing Salesforce data product. |

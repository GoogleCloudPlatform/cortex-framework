# Sales Performance Data Product

This data product includes information about sales performance from the Sales and Distribution (SD) module in SAP S/4HANA or SAP ECC. This data product provides a comprehensive view of sales performance across the organization. It integrates data from various foundational SAP data products to enable strategic sales insights and performance analysis.

## 1. Overview & Business Value

*   **Business Purpose:** Consolidates sales document headers, items, statuses, customer details, product records, sales organization details, and delivery information to provide a single, unified analytical model for sales performance analysis. This helps sales operations and executives monitor sales volumes, check delivery fulfillment, and track overdue deliveries.
*   **Key Metrics & Use Cases:**
    *   **Sales Revenue & Performance:** Monitor net sales values by division, sales organization, or customer over time to evaluate sales performance and identify growth trends.
    *   **Fulfillment Tracking:** Analyze overall delivery status and identify order blockages to streamline fulfillment processes.
    *   **Overdue Deliveries:** Identify and track sales orders where delivery is overdue to resolve logistics bottlenecks and improve customer satisfaction.

## 2. Data Assets Catalog

This data product exposes the following BigQuery data assets:

| Data Asset | Description | Source Systems |
| :--- | :--- | :--- |
| `sales_performance` | This view is based on the SAP S/4HANA or SAP ECC Sales and Distribution (SD) module and provides detailed performance metrics across sales organizations, divisions, customers, and materials. The data is captured at the granularity of Client, Sales Document Number, and Sales Document Item Number. | `SAP ECC` / `SAP S/4HANA` |

<!-- ERD_START -->
### Entity Relationship Diagram (ERD)

```mermaid
erDiagram
    "sales_document_headers [Foundation]" {
        STRING client_mandt PK
        STRING document_number_vbeln PK
    }
    "sales_document_items [Foundation]" {
        STRING client_mandt PK
        STRING document_number_vbeln PK
        STRING item_number_posnr PK
    }
    "sales_document_header_statuses [Foundation]" {
        STRING client_mandt PK
        STRING sales_document_vbeln PK
    }
    "sales_document_item_statuses [Foundation]" {
        STRING client_mandt PK
        STRING sales_document_vbeln PK
        STRING sales_document_item_posnr PK
    }
    "customers [Foundation]" {
        STRING client_mandt PK
        STRING customer_number_kunnr PK
    }
    "materials [Foundation]" {
        STRING client_mandt PK
        STRING material_number_matnr PK
        STRING language_key_spras PK
    }
    "sales_organizations [Foundation]" {
        STRING client_mandt PK
        STRING sales_organization_vkorg PK
        STRING language_key_spras PK
    }
    "divisions [Foundation]" {
        STRING client_mandt PK
        STRING division_spart PK
        STRING language_key_spras PK
    }
    "delivery_document_items [Foundation]" {
        STRING client_mandt PK
        STRING document_number_vbeln PK
        STRING item_number_posnr PK
    }
    "sales_performance [Data Product]" {
        STRING client_mandt PK
        STRING sales_document_number_vbeln PK
        STRING sales_document_item_number_posnr PK
    }

    "sales_document_headers [Foundation]" ||--|| "sales_performance [Data Product]" : "joins via client_mandt and vbeln"
    "sales_document_items [Foundation]" ||--|| "sales_performance [Data Product]" : "projects and transforms"
    "sales_document_header_statuses [Foundation]" ||--o{ "sales_performance [Data Product]" : "joins via client_mandt and vbeln"
    "sales_document_item_statuses [Foundation]" ||--o{ "sales_performance [Data Product]" : "joins via client_mandt, vbeln, and posnr"
    "customers [Foundation]" ||--o{ "sales_performance [Data Product]" : "joins via client_mandt and kunnr"
    "materials [Foundation]" ||--o{ "sales_performance [Data Product]" : "joins via client_mandt and matnr"
    "sales_organizations [Foundation]" ||--o{ "sales_performance [Data Product]" : "joins via client_mandt and vkorg"
    "divisions [Foundation]" ||--o{ "sales_performance [Data Product]" : "joins via client_mandt and spart"
    "delivery_document_items [Foundation]" }o--o| "sales_performance [Data Product]" : "aggregates via client_mandt and vgbel/vgpos"
```
<!-- ERD_END -->

## 3. Data Foundation & Source Tables

To build this asset, the following upstream Cortex SAP data products and source assets must be available and enabled:

| Source Table | Name / Description | System Source | Used by Asset(s) |
| :--- | :--- | :--- | :--- |
| `sales_document_headers`, `sales_document_items`, `sales_document_header_statuses`, `sales_document_item_statuses` | Sales transactions headers, items, and statuses (`cortex.sap.products.sales_documents`) | `Common` | `sales_performance` |
| `customers` | Customer master data (`cortex.sap.products.customers`) | `Common` | `sales_performance` |
| `materials` | General material master (`cortex.sap.products.materials`) | `Common` | `sales_performance` |
| `sales_organizations`, `divisions` | Sales organizations and divisions (`cortex.sap.products.sales_organizational_structure`) | `Common` | `sales_performance` |
| `delivery_document_items` | Delivery document line items (`cortex.sap.products.delivery_documents`) | `Common` | `sales_performance` |

## 4. Transformations & Design Decisions

This section details the critical engineering and design decisions behind the transformations.

### A. Granularity & Primary Keys

*   **`sales_performance`**: Granularity is one row per sales document item line. Primary keys are `client_mandt`, `sales_document_number_vbeln`, and `sales_document_item_number_posnr`.

### B. Joins & Relationship Logic

*   **`sales_performance`**:
    *   Starts with `sales_document_items` (`item`) joined with `sales_document_headers` (`header`) on `(client_mandt, document_number_vbeln)` to extract core item-grain transactional records.
    *   JOINed with `sales_document_header_statuses` (`header_status`) and `sales_document_item_statuses` (`item_status`) to get delivery and overall order statuses.
    *   LEFT JOINed to `customers` (`customer`) strictly on `client_mandt` and `customer_number_kunnr` to resolve `customer_name_name1`; upstream `customers` is already unique on `(client_mandt, customer_number_kunnr)` with default current address filtering applied, and omitting `customer.language_key_spras` avoids filtering on `KNA1.SPRAS` (the customer's correspondence language) so customers with non-default correspondence languages or missing address rows retain `customer_name_name1`.
    *   LEFT JOINed to `materials` (`product`) on `client_mandt` and `matnr` (filtered by configurable language `filters.language`, default `'E'`) to resolve product descriptions.
    *   LEFT JOINed to `sales_organizations` (`salesorg`) on `client_mandt` and `vkorg` (filtered by configurable language `filters.language`, default `'E'`) to resolve sales organization names.
    *   LEFT JOINed to `divisions` (`division`) on `client_mandt` and `spart` (filtered by configurable language `filters.language`, default `'E'`) to resolve division names.
    *   LEFT JOINed to `delivery_document_items` via the `delivered_quantity` CTE, which joins `delivery_document_items` (`lips`) with `sales_document_items` (`ref_item`) and `sales_document_headers` (`ref_header`) on `(client_mandt, internal_reference_document_number_vgbel = document_number_vbeln, internal_reference_document_item_vgpos = item_number_posnr)`, groups strictly by `(client_mandt, internal_reference_document_number_vgbel, internal_reference_document_item_vgpos)`, conditionally sums `actual_quantity_delivered_in_sales_units_lfimg` for non-return delivery items (`returns_item_shkzg = ''`) with blank or matching preceding document category (`sd_document_category_vgtyp = document_category_vbtyp`) and matching `sales_unit_vrkme` (`IS NOT DISTINCT FROM`), and takes `MAX(source_last_updated_at)` unconditionally across all referencing delivery items so incremental runs observe delivery predicate exits, keeping `delivered_quantity_lfimg` independent of `filters.deliverable_document_categories`.

### C. Incremental Load Strategy

*   **Supported Materialization Types:** `incremental`
*   **Incremental Logic:**
    *   **`sales_performance`**: Delta updates evaluate `GREATEST(...)` over `source_last_updated_at` across all 9 joined upstream sources (`header`, `item`, `header_status`, `item_status`, `customer`, `product`, `salesorg`, `division`, and `delivered_quantity` aggregated from `delivery_document_items`) combined with symmetric incremental state-transition disjuncts against the primary-key-grouped `existing_state` CTE over the target table (`is_delivery_overdue` and `delivered_quantity_lfimg`), so wall-clock overdue entries (`FALSE -> TRUE`), overdue exits (`TRUE -> FALSE` from out-of-order syncs or filter narrowing), and deleted or late outbound delivery lines reconcile on incremental runs with zero steady-state re-merges.
    *   **Merge Policy:** `EXTEND` on schema change to allow seamless field additions, paired with an idempotent incremental `preOps` (`ALTER TABLE ... ADD COLUMN IF NOT EXISTS delivered_quantity_lfimg NUMERIC`) so existing 29-column Release 7.0 deployments resolve `existing_state.delivered_quantity_lfimg` cleanly before `EXTEND` runs.

### D. ERP Source System Differences (ECC vs. S/4HANA)

*   **`sales_performance`**:
    *   *Comparison:* Consumes conformed upstream `cortex.sap.products.*` assets; a single shared definition (`definitions/sales_performance.js`) applies to both SAP ECC and SAP S/4HANA.

### E. Field Conversions & Calculations

*   **Rejected Item Indicator (`is_rejected`):** Evaluates `COALESCE(TRIM(item.rejection_reason_abgru), '') != ''` so both blank and space-padded SAP rejection reasons are treated as unrejected (`FALSE`), while non-empty codes resolve to `TRUE`.
*   **Signed Net Value (`signed_net_value_in_document_currency`):** Preserves raw `net_value_in_document_currency_netwr` while exposing a category-signed metric aligned with SAP SD conventions: evaluates to `0` for statistical items (`statistical_values_kowrr != ''`) or non-commercial document categories (`document_category_vbtyp` in `filters.non_commercial_document_categories`, default `['0', 'A', 'B', 'D', 'G']`), negates the value (`-1 * net_value_of_the_sales_document_item_in_document_currency_netwr`) for negative-value document categories (`document_category_vbtyp` in `filters.negative_value_document_categories`, default `['H', 'K']`), and retains the native SAP item sign otherwise (preserving pre-signed negative return items inside standard orders and positive debit lines inside invoice correction requests).
*   **Outbound Delivered Quantity (`delivered_quantity_lfimg`):** Aggregates outbound (non-return) delivery item quantities (where both sales document item and delivery document item `returns_item_shkzg` are blank) in matching `sales_unit_vrkme` where the preceding document category is blank or matches `document_category_vbtyp`; evaluates to `0` for return items (`returns_item_shkzg` is non-blank).
*   **Overdue Delivery Indicator (`is_delivery_overdue`):** Evaluates `TRUE` only when header `requested_delivery_date_vdatu` is non-null and earlier than `CURRENT_DATE()`, `document_category_vbtyp` belongs to `filters.deliverable_document_categories` (default `['C', 'I']`, covering discrete standard orders and free-of-charge orders while excluding rolling scheduling agreements `'E'` and `'F'` whose due dates reside on schedule lines), the item is neither rejected (`rejection_reason_abgru` is blank) nor a return item (`returns_item_shkzg` is blank), `overall_item_delivery_status_lfgsa` belongs to `filters.open_delivery_statuses` (default `['A', 'B']`), and open item quantity remains (`COALESCE(delivered_quantity_lfimg, 0) < cumulative_order_quantity_kwmeng`).
*   **Configurable Filters (`table_settings.default.yaml`):** Supports `language` (`'E'`), `deliverable_document_categories` (`['C', 'I']`), `non_commercial_document_categories` (`['0', 'A', 'B', 'D', 'G']`), `negative_value_document_categories` (`['H', 'K']`), and `open_delivery_statuses` (`['A', 'B']`). Setting a category or status list to `[]` explicitly disables that predicate (`FALSE`); non-array values raise a compile-time validation error.
*   **Calendar Enrichments:** Joins `date_dimension` on `document_date_audat` and `requested_delivery_date_vdatu` to project `cal_year`, `cal_month`, and `cal_quarter`.

## 5. Change Log

| Date | Type of change | Change details |
| :--- | :--- | :--- |
| 14.07.2026 | Release | Initial release candidate validation completed. |
| 29.07.2026 | Bug Fix | Updated primary key to (client_mandt, sales_document_number_vbeln, sales_document_item_number_posnr) and added configurable language & address version filters. |
| 13.11.2026 | Enhancement | Exposed document category, document type, rejection reason, returns indicator, statistical indicator, order/delivered quantities, sales unit, and signed net value; updated overdue delivery behavior for existing consumers so `is_delivery_overdue` returns `FALSE` for rejected items, non-deliverable document categories, completed or non-relevant item delivery statuses, fulfilled quantities, and `NULL` requested delivery dates, while refreshing open past-due items on incremental runs; decoupled outbound delivered quantity aggregation from category filters; and simplified `customers` join to primary key matching. Existing 7.0 incremental deployments must run a one-time full refresh (`--full-refresh`) of `sales_performance` so historical rows are recomputed with the updated `is_delivery_overdue` semantics and populated new columns. |


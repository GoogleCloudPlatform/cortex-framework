# Sales Performance Data Product

This data product provides a comprehensive reporting view of sales performance from the Sales and Distribution (SD) module in SAP Business Data Cloud (SAP BDC). It integrates SAP S/4HANA sales order header and item data with customer details and calendar date dimensions to evaluate sales order value, rejection and return classifications, delivery fulfillment, and overdue delivery tracking. By unifying operational sales metrics and time dimensions into a single view, this product accelerates enterprise analytics, executive dashboards, and AI-driven sales forecasting.

## 1. Overview & Business Value

*   **Business Purpose:** Delivers a consolidated, reporting-ready data asset to track sales order execution, analyze signed item net amounts (`signed_net_amount`) and commercial revenue (filtering `is_rejected = FALSE`), monitor fulfillment timelines, and identify overdue deliveries across sales organizations.
*   **Key Metrics & Use Cases:**
    *   **Sales Performance & Revenue Analysis:** Evaluate sales order volume (`order_quantity`) and item-level signed net amounts (`signed_net_amount`, zeroed for statistical items while preserving pre-signed negative return items and rejected items so non-statistical items conserve header `total_net_amount`—filter `is_rejected = FALSE` for non-rejected commercial revenue and avoid summing header-repeated `total_net_amount`) segmented by sales organization, division, and distribution channel.
    *   **Classification, Rejections & Returns Tracking:** Segment orders by processing type (`sales_order_processing_type`), item category (`sales_order_item_category`), item type (`sales_order_item_type`), rejection status (`sales_document_rjcn_reason`, `is_rejected`), return indicator (`is_returns_item`), and statistical control (`statistical_value_control`).
    *   **Fulfillment & Overdue Tracking:** Monitor item and header delivery statuses (`delivery_status`, `total_delivery_status`, `overall_total_delivery_status`) and identify overdue deliveries (`is_delivery_overdue`) for unrejected, non-return items with positive order quantities whose requested delivery date has passed while remaining open.
    *   **Time-Based Reporting:** Analyze sales performance trends across document and delivery years, quarters, and months (`year_of_sales_document`, `month_of_requested_delivery`, etc.).

## 2. Data Assets Catalog

This data product exposes the following BigQuery data assets:

| Data Asset | Description | Source Systems |
| :--- | :--- | :--- |
| `sales_performance` | Sales performance reporting view for SAP BDC providing insights into sales orders, items, rejection and delivery statuses, return and statistical indicators, signed item net amounts, customer and product dimensions, and overdue delivery tracking. | `SAP BDC` (`SAP S/4HANA`) |

### Entity Relationship Diagram (ERD)

<!-- ERD_START -->
```mermaid
erDiagram
    "customer [Foundation]" {
        STRING Customer PK
    }
    "salesorder [Foundation]" {
        STRING SalesOrder PK
    }
    "salesorderitem [Foundation]" {
        STRING SalesOrder PK
        STRING SalesOrderItem PK
    }
    "sales_performance [Data Product]" {
        STRING sales_order PK
        STRING sales_order_item PK
    }
    "customer [Foundation]" |o--o{ "sales_performance [Data Product]" : "joins via SoldToParty"
    "salesorder [Foundation]" ||--o{ "sales_performance [Data Product]" : "joined with"
    "salesorderitem [Foundation]" ||--|| "sales_performance [Data Product]" : "projects and transforms"
```
<!-- ERD_END -->

## 3. Data Foundation & Source Tables

To build these assets, the following source tables must be available in the external catalog / data foundation layer:

| Source Table | Name / Description | System Source | Used by Asset(s) |
| :--- | :--- | :--- | :--- |
| `customer` | Customer Master Data | `SAP BDC` (`SAP S/4HANA`) | `sales_performance` |
| `salesorder` | Sales Order Header Data | `SAP BDC` (`SAP S/4HANA`) | `sales_performance` |
| `salesorderitem` | Sales Order Item Data | `SAP BDC` (`SAP S/4HANA`) | `sales_performance` |

## 4. Transformations & Design Decisions

This section details the critical engineering and design decisions behind the transformations.

### A. Granularity & Primary Keys

*   **`sales_performance`**: The grain of this asset is one row per sales order item (`sales_order` + `sales_order_item`). Row uniqueness is validated on `sales_order` and `sales_order_item`. Because `total_net_amount` (`header.TotalNetAmount`) is a header-level attribute repeated across every child line item and is denominated in the header transaction currency (which this view does not expose, and which on rare header/item snapshot currency skews can differ from item `transaction_currency`), use item-grain `signed_net_amount` grouped by `transaction_currency` for revenue reporting, and use `ANY_VALUE(total_net_amount)` per `sales_order` only for single-order header inspection.

### B. Joins & Relationship Logic

*   **`sales_performance`**:
    *   Joined `salesorder` (`header`) with `salesorderitem` (`item`) on `header.SalesOrder = item.SalesOrder`.
    *   Left joined `customer` on `header.SoldToParty = customer.Customer`.
    *   Left joined `date_dimension` twice: once on `header.SalesOrderDate = dimensional_document_date.date` for document creation calendar metrics, and once on `header.RequestedDeliveryDate = dimensional_delivery_date.date` for requested delivery calendar metrics.
    *   *Rationale:* `INNER JOIN` between header and item projects complete line-item records. `LEFT JOIN` to `customer` ensures sales order line items are preserved even when matching customer master rows are absent.
    *   *Overdue Status & Outbound Delivery Scope:* `is_delivery_overdue` does **not** gate on `item.ItemIsDeliveryRelevant` (`VBAP.LFREL`) because standard S/4HANA stock order items govern delivery relevance at schedule-line level (`TVEP.LFREL`), leaving `ItemIsDeliveryRelevant = FALSE` on standard deliverable stock lines such as item category `TAN`. Standard SAP BDC `sap-s4com-SalesOrder-v1` exposes `salesorder` and `salesorderitem` without an Outbound Delivery (`LIKP`/`LIPS`) share, so `delivered_quantity` is intentionally omitted rather than substituting available-to-promise (ATP) confirmed order quantities (`ConfdDelivQtyInOrderQtyUnit`).

### C. Incremental Load Strategy

*   **Supported Materialization Types:** `view`
*   **Incremental Logic:**
    *   **`sales_performance`**: Deployed as a Dataform `view` over BigLake Delta Sharing source tables, computing `is_delivery_overdue` against `CURRENT_DATE()` dynamically at query time without stale snapshot state.

### D. Source System Differences

*   **`sales_performance`**:
    *   *Comparison:* SAP BDC `sap-s4com-SalesOrder-v1` exposes SAP S/4HANA Virtual Data Model (VDM) Core Data Services (CDS) entities (`I_SalesOrder`, `I_SalesOrderItem`, `I_Customer`) with PascalCase attributes and S/4HANA inline item status columns (`TotalDeliveryStatus`, `DeliveryStatus`) pre-filtered upstream to `SDDocumentCategory = 'C'` (Sales Orders). SAP ECC customers should use `cortex_samples.sap.products.sales_performance`. Header-level columns (`SalesOrderType`, `SalesOrderDate`, `RequestedDeliveryDate`) are projected from `header` for consistent cross-item evaluation even when header and item Delta Share extractions differ.

### E. Field Conversions & Calculations

*   **Rejected Item Indicator (`is_rejected`):** Evaluates `COALESCE(TRIM(item.SalesDocumentRjcnReason), '') != ''` so both blank and space-padded rejection codes resolve to `FALSE`, while any non-empty code resolves to `TRUE` regardless of lag in `SDDocumentRejectionStatus`.
*   **Returns Indicator (`is_returns_item`):** Wraps `item.IsReturnsItem` in `COALESCE(item.IsReturnsItem, FALSE)` to guarantee a non-null boolean flag.
*   **Signed Net Amount (`signed_net_amount`):** Computes the item-grain signed sales order net amount that conserves `header.TotalNetAmount`: evaluates to `CAST(0 AS NUMERIC)` (implicitly widened to `BIGNUMERIC` in BigQuery alongside `item.NetAmount`) for statistical items (`COALESCE(TRIM(item.StatisticalValueControl), '') != ''`), and `item.NetAmount` otherwise—retaining SAP SD pricing's pre-signed negative `NetAmount` on `IsReturnsItem = TRUE` lines inside category `'C'` orders as well as rejected item values. Unlike SAP's narrower `I_SalesDocumentItemAnalytics.IncomingSalesOrdersNetAmount` KPI, `signed_net_amount` retains return items and non-billing/non-delivery lines so non-statistical items sum to `header.TotalNetAmount`; consumers should filter `is_rejected = FALSE` for non-rejected commercial revenue. All SAP BDC monetary amounts are already decimal-scaled.
*   **Overdue Delivery Indicator (`is_delivery_overdue`):** Evaluates `TRUE` only when `header.RequestedDeliveryDate IS NOT NULL`, `CURRENT_DATE() > header.RequestedDeliveryDate`, `COALESCE(TRIM(item.SalesDocumentRjcnReason), '') = ''`, `NOT COALESCE(item.IsReturnsItem, FALSE)`, `COALESCE(item.OrderQuantity, CAST(0 AS NUMERIC)) > CAST(0 AS NUMERIC)`, and `UPPER(COALESCE(TRIM(item.TotalDeliveryStatus), ''))` belongs to `filters.open_delivery_statuses` (default `['A', 'B']`). Setting `open_delivery_statuses` to `[]` compiles safely to `FALSE`; non-array values raise a compile-time error.
*   **Release 7.0 Migration (`delivery_status_complete` -> `open_delivery_statuses`):** Replacing `filters.delivery_status_complete` with `filters.open_delivery_statuses: ['A', 'B']` fixes false overdue flags on rejected (`DeliveryStatus = 'A'`, `TotalDeliveryStatus = 'C'`) and blank non-delivery-relevant (`TotalDeliveryStatus = ''`) items. Existing overrides that copied the legacy `delivery_status_complete: ['C']` default verbatim (without specifying `open_delivery_statuses`) upgrade seamlessly to `['A', 'B']`, whereas customized or non-array `delivery_status_complete` overrides raise a compile-time migration error guiding callers to `filters.open_delivery_statuses`.
*   **Date Dimension Enrichments:** Joins `date_dimension` on `header.SalesOrderDate` and `header.RequestedDeliveryDate` to project `cal_year`, `cal_month`, and `cal_quarter`.

## 5. Change Log

| Version | Type of change | Change details |
| :--- | :--- | :--- |
| 7.0.0 | Feature | Initial release of the SAP BDC Sales Performance Data Product view. |
| 7.1.0 | Bug Fix / Enhancement | Added missing `includes/date.js` require, updated publish name to `moduleContext.moduleId + "_" + tableConfig.tableName`, exposed 8 additive BDC columns (`sales_order_processing_type`, `sales_order_item_category`, `sales_order_item_type`, `sales_document_rjcn_reason`, `is_rejected`, `is_returns_item`, `statistical_value_control`, `signed_net_amount`) for signed item net amounts and SD classification, hardened `is_delivery_overdue` (`RequestedDeliveryDate IS NOT NULL`, unrejected, non-return, positive `OrderQuantity`, `TotalDeliveryStatus` in `filters.open_delivery_statuses`), handled `filters.delivery_status_complete` migration (upgrading verbatim `['C']` defaults cleanly to `['A', 'B']` while raising a compile-time error on customized overrides), enabled 3 non-blocking assertions (`unique_key`, `non_null`, `overdue_delivery_invariants.sql`), and updated ERD and source documentation for SAP S/4HANA BDC. |

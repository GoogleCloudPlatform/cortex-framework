# Order Master Data Data Product

This data product includes information about SAP order master data from the Production Planning (PP), Controlling (CO) module in the Manufacturing, Finance domain in SAP S/4HANA or SAP ECC. The Order Master Data data product provides structured analytical datasets for order-level master data records in SAP systems. It exposes conformed master data details, facilitating operational reporting and tracking order attributes across SAP ECC and S/4HANA systems.

## 1. Overview & Business Value

*   **Business Purpose:** Enriches and normalizes the central order header status, class, hierarchy, and currency-adjusted planning parameters.
*   **Key Metrics & Use Cases:**
    *   **Order Master Reporting:** Evaluating entered dates, changing user activities, responsible cost centers, and associated profit centers.
    *   **Cost & Variant Profiling:** Reviewing estimated costs (`user4`) and tracking variations/classes.

## 2. Data Assets Catalog

This data product exposes the following BigQuery data assets:

| Data Asset | Description | Source Systems |
| :--- | :--- | :--- |
| `order_master_data` | This view is based on SAP S/4HANA or SAP ECC Production Planning (PP), Controlling (CO) module in the Manufacturing, Finance domain and provides Enriched master records for all SAP system orders The data is captured at the granularity of Client (System) and Order Number, ensuring a unique audit trail for every record. | `SAP ECC` / `SAP S/4HANA` |

### Entity Relationship Diagram (ERD)

```mermaid
erDiagram
    aufk {
        string mandt PK
        string aufnr PK
    }
    order_master_data {
        string client_mandt PK
        string order_number_aufnr PK
    }

    aufk ||--|| order_master_data : "projects to"
```

## 3. Data Foundation & Source Tables

To build this asset, the following source tables must be available in the data foundation layer:

| Source Table | Name / Description | System Source | Used by Asset(s) |
| :--- | :--- | :--- | :--- |
| `aufk` | Order Master Data | `Common` | `order_master_data` |
| `tcurx` | Decimal Places for Currency Codes | `Common` | `order_master_data` |

## 4. Transformations & Design Decisions

### A. Granularity & Primary Keys

*   **`order_master_data`**: The grain of this asset is one row per order. Key fields: `client_mandt`, `order_number_aufnr`.

### B. Joins & Relationship Logic

*   **`order_master_data`**:
    *   `LEFT JOIN`s `aufk` to `currency_decimal` (`tcurx` via `currency.currencyDecimalShift`) on `aufk.waers = currency_decimal_waers.currkey` to resolve decimal scaling factors for order currency fields while preserving orders without currency keys.
    *   `LEFT JOIN`s `aufk` to `date_dimension` (`date.getDateDimension()`) on `aufk.erdat = dimensional_date_erdat.date` to enrich order creation calendar attributes (`cal_year`, `cal_month`, `cal_quarter`, `cal_week`).

### C. Incremental Load Strategy

*   **Supported Materialization Types:** `incremental`
*   **Incremental Logic:**
    *   Delta updates are performed using the `recordstamp` column of the underlying foundation table (`aufk`).
    *   **Merge Policy:** `EXTEND` on schema change to allow seamless field additions.

### D. ERP Source System Differences (ECC vs. S/4HANA)

*   **`order_master_data`**:
    *   *Comparison:* No schema differences between SAP ECC and SAP S/4HANA; a single shared definition (`definitions/order_master_data.js`) is deployed for both flavors via `table_settings.default.yaml`.

### E. Field Conversions & Calculations

*   **Decimal Shifts (Currency):** Uses `currency.amountWithDecimalShift` joined to `tcurx` to adjust decimal representation of estimated costs (`aufk.user4` -> `estimated_costs_user4`).
*   **Audit Watermark:** Projects `IFNULL(aufk.recordstamp, TIMESTAMP('1900-01-01 00:00:00+00'))` as `source_last_updated_at`.

## 5. Change Log

| Date | Type of change | Change details |
| :--- | :--- | :--- |
| 29.06.2026 | Feature | Initial creation of the Order Master Data data product. |

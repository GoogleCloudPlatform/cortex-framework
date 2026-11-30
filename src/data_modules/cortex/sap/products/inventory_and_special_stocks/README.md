# Inventory & Special Stocks Data Product

This data product includes information about SAP inventory and special stocks from the Materials Management (MM), Sales and Distribution (SD) module in the Supply Chain, Sales domain in SAP ECC. The Inventory & Special Stocks data product provides detailed insights into specialized stock types and customer/vendor allocations within the supply chain. It consolidates storage location stock, sales order stock, customer-consigned/special stocks, and vendor-managed special stocks.

## 1. Overview & Business Value

*   **Business Purpose:** Solves the visibility challenge of non-standard and special stocks across storage locations, plants, and vendor/customer locations.
*   **Key Metrics & Use Cases:**
    *   **Storage Location Stock:** Unrestricted-use, quality inspection, restricted-use, blocked, returns and in-transfer stock per material, plant and storage location (`materials_by_storage_location`).
    *   **Sales Order Stock Visibility:** Tracks material inventory dedicated to specific sales orders.
    *   **Consignment Tracking:** Monitors vendor-consigned inventory (`special_stocks_from_vendor` and `special_stocks_with_vendor`) and customer-consigned inventory (`special_stocks_with_customer`).

## 2. Data Assets Catalog

This data product exposes the following BigQuery data assets:

| Data Asset | Description | Source Systems |
| :--- | :--- | :--- |
| `materials_by_storage_location` | This view is based on SAP ECC Materials Management (MM) module in the Supply Chain domain and provides physical stock balances per storage location (unrestricted-use, quality inspection, restricted-use, blocked, returns and stock in transfer for the current and previous period) from SAP MARD, enriched with multilingual material descriptions (MAKT), plant names (T001W) and storage location names (T001L). In SAP S/4HANA, MARD stock quantities are no longer persisted (MARD is read through the compatibility view NSDM_E_MARD on top of MATDOC); use the S/4HANA material_documents asset of the materials_movement data product instead. The data is captured at the granularity of Client (System), Material Number, Language Key, Plant, and Storage Location, ensuring a unique audit trail for every record. | `SAP ECC` |
| `sales_order_stock` | This view is based on SAP ECC Materials Management (MM), Sales and Distribution (SD) module in the Supply Chain, Sales domain and provides Material stock allocated to specific sales orders. The data is captured at the granularity of Client (System), Material, Plant, Storage Location, Batch, Special Stock Indicator, Sales Document, and Sales Document Item, ensuring a unique audit trail for every record. | `SAP ECC` |
| `sales_order_stock_with_vendor` | This view is based on SAP ECC Materials Management (MM), Sales and Distribution (SD) module in the Supply Chain, Sales domain and provides Sales order stock specifically allocated with vendor information. The data is captured at the granularity of Client (System), Material, Plant, Batch, Special Stock Indicator, Vendor, Sales Document, and Sales Document Item, ensuring a unique audit trail for every record. | `SAP ECC` |
| `special_stocks_from_vendor` | This view is based on SAP ECC Materials Management (MM), Sales and Distribution (SD) module in the Supply Chain, Sales domain and provides Special stock owned/consigned by vendors. The data is captured at the granularity of Client (System), Material, Plant, Storage Location, Batch, Special Stock Indicator, and Vendor, ensuring a unique audit trail for every record. | `SAP ECC` |
| `special_stocks_with_vendor` | This view is based on SAP ECC Materials Management (MM), Sales and Distribution (SD) module in the Supply Chain, Sales domain and provides Vendor special stocks with descriptive indicator labels. The data is captured at the granularity of Client (System), Material, Plant, Batch, Special Stock Indicator, Vendor, and Language Key, ensuring a unique audit trail for every record. | `SAP ECC` |
| `special_stocks_with_customer` | This view is based on SAP ECC Materials Management (MM), Sales and Distribution (SD) module in the Supply Chain, Sales domain and provides Special stock consigned or placed at customer sites. The data is captured at the granularity of Client (System), Material, Plant, Batch, Special Stock Indicator, and Customer, ensuring a unique audit trail for every record. | `SAP ECC` |

### Entity Relationship Diagram (ERD)

<!-- ERD_START -->
```mermaid
erDiagram
    materials_by_storage_location {
        string client_mandt PK
        string material_number_matnr PK
        string plant_werks PK
        string storage_location_lgort PK
        string language_key_spras PK
    }
    sales_order_stock {
        string client_mandt PK
        string material_matnr PK
        string plant_werks PK
        string storage_location_lgort PK
        string batch_charg PK
        string special_stock_indicator_sobkz PK
        string sales_document_vbeln PK
        string sales_document_item_posnr PK
    }
    sales_order_stock_with_vendor {
        string client_mandt PK
        string material_matnr PK
        string plant_werks PK
        string batch_charg PK
        string special_stock_indicator_sobkz PK
        string vendor_lifnr PK
        string sales_document_vbeln PK
        string sales_document_item_posnr PK
    }
    special_stocks_from_vendor {
        string client_mandt PK
        string material_matnr PK
        string plant_werks PK
        string storage_location_lgort PK
        string batch_charg PK
        string special_stock_indicator_sobkz PK
        string vendor_lifnr PK
    }
    special_stocks_with_vendor {
        string client_mandt PK
        string material_matnr PK
        string plant_werks PK
        string batch_charg PK
        string special_stock_indicator_sobkz PK
        string vendor_lifnr PK
        string language_key_spras PK
    }
    special_stocks_with_customer {
        string client_mandt PK
        string material_matnr PK
        string plant_werks PK
        string batch_charg PK
        string special_stock_indicator_sobkz PK
        string customer_kunnr PK
    }
```
<!-- ERD_END -->

## 3. Data Foundation & Source Tables

To build these assets, the following source tables must be available in the data foundation layer:

| Source Table | Name / Description | System Source | Used by Asset(s) |
| :--- | :--- | :--- | :--- |
| `mard` | Storage Location Data for Material | `ECC-only` | `materials_by_storage_location` |
| `makt` | Material Descriptions | `ECC-only` | `materials_by_storage_location` |
| `t001w` | Plants/Branches | `ECC-only` | `materials_by_storage_location` |
| `t001l` | Storage Locations | `ECC-only` | `materials_by_storage_location` |
| `mska` | Sales Order Stock | `ECC-only` | `sales_order_stock` |
| `msfd` | Sales Order Stock with Vendor | `ECC-only` | `sales_order_stock_with_vendor` |
| `mkol` | Special Stocks from Vendor | `ECC-only` | `special_stocks_from_vendor` |
| `mslb` | Special Stocks with Vendor | `ECC-only` | `special_stocks_with_vendor` |
| `t148t` | Special Stock Descriptions | `ECC-only` | `special_stocks_with_vendor` |
| `msku` | Special Stocks with Customer | `ECC-only` | `special_stocks_with_customer` |

## 4. Transformations & Design Decisions

### A. Granularity & Primary Keys

*   **`materials_by_storage_location`**: Grain is one row per Client, Material, Plant, Storage Location, and Language Key (the MARD key `MANDT`, `MATNR`, `WERKS`, `LGORT` plus the MAKT language). Keys: `client_mandt`, `material_number_matnr`, `plant_werks`, `storage_location_lgort`, `language_key_spras`. Column names are unchanged from the former `materials.materials_by_storage_location` asset. Because `makt` is LEFT JOINed, `language_key_spras` is projected as `IFNULL(makt.spras, '')` so materials without a description row keep a non-NULL key for the incremental MERGE.
*   **`sales_order_stock`**: Grain is one row per Client, Material, Plant, Storage Location, Batch, Special Stock indicator, Sales Document, and Sales Document Item. Row uniqueness is enforced on `client_mandt`, `material_matnr`, `plant_werks`, `storage_location_lgort`, `batch_charg`, `special_stock_indicator_sobkz`, `sales_document_vbeln`, `sales_document_item_posnr`.
*   **`sales_order_stock_with_vendor`**: Grain is one row per Client, Material, Plant, Batch, Special Stock, Vendor, Sales Document, and Sales Document Item. Keys: `client_mandt`, `material_matnr`, `plant_werks`, `batch_charg`, `special_stock_indicator_sobkz`, `vendor_lifnr`, `sales_document_vbeln`, `sales_document_item_posnr`.
*   **`special_stocks_from_vendor`**: Grain is one row per Client, Material, Plant, Storage Location, Batch, Special Stock, and Vendor. Keys: `client_mandt`, `material_matnr`, `plant_werks`, `storage_location_lgort`, `batch_charg`, `special_stock_indicator_sobkz`, `vendor_lifnr`.
*   **`special_stocks_with_vendor`**: Grain is one row per Client, Material, Plant, Batch, Special Stock, Vendor, and Language Key. Keys: `client_mandt`, `material_matnr`, `plant_werks`, `batch_charg`, `special_stock_indicator_sobkz`, `vendor_lifnr`, `language_key_spras`.
*   **`special_stocks_with_customer`**: Grain is one row per Client, Material, Plant, Batch, Special Stock, and Customer. Keys: `client_mandt`, `material_matnr`, `plant_werks`, `batch_charg`, `special_stock_indicator_sobkz`, `customer_kunnr`.

### B. Joins & Relationship Logic

*   **`materials_by_storage_location`**:
    *   `mard` is LEFT JOINed to `makt` on `mandt` and `matnr` (material descriptions), to `t001w` on `mandt` and `werks` (plant names), and to `t001l` on `mandt`, `werks` and `lgort` (storage location names).
    *   *Note:* The text join to `makt` returns one row per maintained language.
*   **`special_stocks_with_vendor`**:
    *   Joined `mslb` with `t148t` on `mandt` and `sobkz` using `LEFT JOIN`.
    *   *Rationale:* Retains all special stock records from `mslb` even if corresponding descriptions are not maintained in `t148t`.

### C. Incremental Load Strategy

*   **Supported Materialization Types:** `incremental`
*   **Incremental Logic:**
    *   Delta updates are performed using `recordstamp` columns. For joined views (e.g. `special_stocks_with_vendor`), a `GREATEST` comparison on `recordstamp` fields of all joined tables is used to ensure new updates are detected accurately.

### D. ERP Source System Differences (ECC vs. S/4HANA)

*   This data product is ECC-only. No S/4HANA definitions are provided.
*   **SAP S/4HANA:** The physical stock tables `MARD`, `MSKA`, `MSFD`, `MKOL`, `MSLB` and `MSKU` are replaced by `MATDOC`. In S/4HANA they remain in the ABAP Dictionary only as compatibility objects (replacement views `NSDM_V_MARD`, `NSDM_V_MSKA`, ...; e.g. `NSDM_E_MARD` reads master data from `MARD` but all stock quantities from `MATDOC` aggregates), so the replicated tables do not carry current stock quantities. Use the S/4HANA `material_documents` asset of the `materials_movement` data product instead. Reconstructing the six ECC tables from `material_documents` requires partitioning by `special_stock_indicator_sobkz` and pivoting by `stock_type_stock_identifier_lbbsa_sid` (`01` unrestricted-use, `02` quality inspection, `03` returns, `04` stock transfer (storage location), `05` stock transfer (plant), `07` blocked, `08` restricted-use), summing `stock_quantity_stock_qty` (value: `amount_in_local_currency_with_sign_of_stock_quantity_dmbtr_stock`) per key, exactly as the SAP compatibility aggregation views do (verified in S/4HANA): **MARD** (`NSDM_E_MARD_AGG`): `special_stock_indicator_sobkz = ''` (or NULL after replication) with `storage_location_stock_identifier_lgort_sid <> ''`, `lbbsa` `01`/`02`/`03`/`04`/`07`/`08` (the MARD consignment columns `klabs`/`kinsm`/`kspem`/`keinm` come from `sobkz = 'K'`, `lbbsa` `01`/`02`/`07`/`08`), keyed by `stock_material_matbf`, `plant_werks`, `storage_location_stock_identifier_lgort_sid`; **MSKA** (`NSDM_E_MSKA_AGG`): `sobkz = 'E'` (`lbbsa` `01`/`02`/`07`/`08`) or `sobkz = 'T'` (`lbbsa` `07`) with `valuated_sales_order_stock_sales_order_mat_kdauf <> ''`, keyed additionally by `batch_stock_identifier_charg_sid`, `valuated_sales_order_stock_sales_order_mat_kdauf` and `valuated_sales_order_stock_sales_order_item_mat_kdpos`; **MSFD** (`NSDM_E_MSFD_AGG`): `sobkz = 'F'` (`lbbsa` `01`/`02`/`08`) with `supplier_for_special_stock_lifnr_sid <> ''` and a sales order item, keyed by batch, supplier, sales order and item (no storage location); **MKOL** (`NSDM_E_MKOL_AGG`): `sobkz IN ('K', 'M')` (`lbbsa` `01`/`02`/`07`/`08`) with `supplier_for_special_stock_lifnr_sid <> ''`, keyed by storage location, batch and supplier; **MSLB** (`NSDM_E_MSLB_AGG`): `sobkz = 'O'` (`lbbsa` `01`/`02`/`05`/`08`) with a supplier, keyed by batch and supplier (no storage location); **MSKU** (`NSDM_E_MSKU_AGG`): `sobkz = 'W'` (`lbbsa` `01`/`02`/`05`/`08`) or `sobkz = 'V'` (`lbbsa` `01`/`02`/`08`) with `customer_for_special_stock_kunnr_sid <> ''`, keyed by batch and customer. Summing across all rows without these filters mixes storage location stock with special stocks.

### E. Field Conversions & Calculations

*   **Quantity Projections & Audit Watermarks:** Stock quantity fields across `mard`, `mska`, `msfd`, `msku`, `mkol`, and `mslb` are projected without currency decimal shifts; `source_last_updated_at` defaults null `recordstamp` values via `IFNULL(..., TIMESTAMP('1900-01-01 00:00:00+00'))` (and `GREATEST(mslb.recordstamp, t148t.recordstamp)` for `special_stocks_with_vendor`, `GREATEST` over `mard`, `makt`, `t001l` and `t001w` for `materials_by_storage_location`).

## 5. Change Log

| Date | Type of change | Change details |
| :--- | :--- | :--- |
| 02.07.2026 | Feature | Initial release of Inventory & Special Stocks data product. |
| 28.10.2026 | Breaking change | Moved data asset `materials_by_storage_location` (SAP `MARD`) from the `materials` data product into this product (ECC only), next to the other physical stock balance tables. The published table is now `inventory_and_special_stocks_materials_by_storage_location`; columns are unchanged. Documented the S/4HANA replacement by `MATDOC`. |
| 12.11.2026 | Bugfix | Removed non-core SAP add-on (`fsh_*`) fields from `sales_order_stock` (`mska`), `special_stocks_from_vendor` (`mkol`), and `special_stocks_with_customer` (`msku`) definitions and annotations. Existing 7.0 incremental deployments should run a one-time full refresh (`--full-refresh`) to drop the removed columns from the target schema. |
| 17.11.2026 | Bug Fix | Guarded nullable `LEFT JOIN` unique key `language_key_spras` in `special_stocks_with_vendor` with `COALESCE(t148t.spras, '')` and added incremental empty-sentinel cleanup; existing incremental deployments should run a one-time `--full-refresh` to purge legacy NULL-key rows. |

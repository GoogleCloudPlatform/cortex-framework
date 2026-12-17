# Materials Movement Data Product

This data product includes information about SAP materials movement from the Materials Management (MM) module in the Supply Chain domain in SAP S/4HANA or SAP ECC. It logs historical material document headers and items representing all physical and logical inventory transfers. It facilitates real-time inventory velocity analyses, shrinkage auditing, and warehouse flow optimization.

## 1. Overview & Business Value

*   **Business Purpose:** Logs historical material document headers and items representing all physical and logical inventory transfers. It facilitates real-time inventory velocity analyses, shrinkage auditing, and warehouse flow optimization.

*   **Key Metrics & Use Cases:**
    *   **Metric/Use Case 1:** Unified enterprise reporting and operational tracking.
    *   **Metric/Use Case 2:** High-fidelity analytics and AI-ready data ingestion.

## 2. Data Assets Catalog

This data product exposes the following BigQuery data assets:

| Data Asset | Description | Source Systems |
| :--- | :--- | :--- |
| `material_documents` | This data asset is based on SAP S/4HANA or SAP ECC Materials Management (MM) module in the Supply Chain domain and provides SAP operational goods movements, tracking receipts, issues, plant-to-plant transfers, and inventory adjustments from transactional logs MSEG (ECC) and MATDOC (S/4HANA, including all record types needed to derive stock balances). In SAP ECC the data is captured at the granularity of Client (System), Material Document Number, Material Document Year, and Material Document Item; in SAP S/4HANA it is captured at the physical MATDOC primary key granularity of Client (System) and Split GUID Parts 1 through 6 (KEY1 through KEY6), ensuring a unique audit trail for every record. | `SAP ECC` / `SAP S/4HANA` |
| `material_movement_types` | This data asset is based on SAP S/4HANA or SAP ECC Materials Management (MM) module in the Supply Chain domain and provides a system-wide dictionary of SAP material movement type keys from T156 enriched with multilingual description texts from T156T. The data is captured at the granularity of Client (System), Language Key, Movement Type, Special Stock Indicator, Movement Indicator, Receipt Indicator, and Consumption-Related Movement Type, ensuring a unique audit trail for every record. | `SAP ECC` / `SAP S/4HANA` |

### Entity Relationship Diagram (ERD)

<!-- ERD_START -->
```mermaid
erDiagram
    "material_documents (ECC)" {
        string client_mandt PK
        string document_number_mblnr PK
        string document_year_mjahr PK
        string document_item_zeile PK
        string movement_type_bwart FK
    }
    "material_documents (S/4HANA)" {
        string client_mandt PK
        string split_guid_part_1_key1 PK
        string split_guid_part_2_key2 PK
        string split_guid_part_3_key3 PK
        string split_guid_part_4_key4 PK
        string split_guid_part_5_key5 PK
        string split_guid_part_6_key6 PK
        string document_number_mblnr
        string document_year_mjahr
        string document_item_zeile
        string material_document_record_type
        string movement_type_bwart FK
    }
    material_movement_types {
        string client_mandt PK
        string language_key_spras PK
        string movement_type_bwart PK
        string special_stock_sobkz PK
        string movement_indicator_kzbew PK
        string receipt_indicator_kzzug PK
        string consumption_related_movement_type_kzvbr PK
    }
```
<!-- ERD_END -->

## 3. Data Foundation & Source Tables

To build these assets, the following source tables must be available in the data foundation layer:

| Source Table | Name / Description | System Source | Used by Asset(s) |
| :--- | :--- | :--- | :--- |
| `mseg` | Operational source table. | `ECC` | `material_documents` |
| `matdoc` | Operational source table. | `S/4HANA` | `material_documents` |
| `t156` | Operational source table. | `Common` | `material_movement_types` |
| `t156t` | Operational source table. | `Common` | `material_movement_types` |

## 4. Transformations & Design Decisions

This section details the critical engineering and design decisions behind the transformations.

### A. Granularity & Primary Keys

* **material_documents:**
  * **SAP ECC (`mseg`):** Client (`client_mandt`), Material Document Number (`document_number_mblnr`), Material Document Year (`document_year_mjahr`), and Material Document Item (`document_item_zeile`).
  * **SAP S/4HANA (`matdoc`):** Physical `MATDOC` primary key consisting of Client (`client_mandt`) and Split GUID Parts 1 through 6 (`split_guid_part_1_key1` through `split_guid_part_6_key6`, projected bare from SAP `RAW(4/4/5/1/1/1)` columns `key1` through `key6`, supporting both BigQuery `STRING` hex and `BYTES` replication). `document_number_mblnr`, `document_year_mjahr`, `document_item_zeile`, and `material_document_record_type` (`IFNULL(record_type, '')`) remain projected as non-key attributes because `MATDOC` is not unique on those columns: non-`MDOC` rows (such as `MIG_DELTA`, `ARC_DELTA`, `PER_DELTA`, and `MDOC_CP`) can leave document fields blank/`NULL` or share `(mandt, mblnr, mjahr, zeile, record_type)` across distinct `key1` through `key6` rows. SAP DDIC primary-key null normalization and deduplication belong in the Data Foundation layer rather than the product query: `material_documents` avoids a full-table `QUALIFY ROW_NUMBER()` shuffle over `MATDOC` and relies on upstream `matdoc` uniqueness and non-null physical keys. Deployments whose replicator emits `NULL` values on `key1` through `key6` require `nullPrimaryKeyHandling: sap_initial_value` (once Foundation support for DDIC `RAW` primary keys is enabled) or upstream cleanup when `external: true`, because `preserve` mode does not suppress `NULL`s for downstream incremental `MERGE` (`T.k = S.k`). Rows of all record types are kept because the stock quantity/value columns of `MDOC_CP` and other non-`MDOC` record types are needed to derive stock balances; filter `material_document_record_type IN ('MDOC', '')` for the classic material document item (`MSEG`) view, matching SAP's compatibility view `NSDM_E_MSEG`.
* **material_movement_types:** Client (`client_mandt`), Language Key (`language_key_spras`), Movement Type (`movement_type_bwart`), Special Stock Indicator (`special_stock_sobkz`), Movement Indicator (`movement_indicator_kzbew`), Receipt Indicator (`receipt_indicator_kzzug`), and Consumption-Related Movement Type (`consumption_related_movement_type_kzvbr`).

### B. Joins & Relationship Logic

* **material_documents:** No joins required for core records.
* **material_movement_types:** `t156` is LEFT JOINed to `t156t` on `mandt` and `bwart` to resolve localized movement descriptions and extended `T156T` key indicators (`spras`, `sobkz`, `kzbew`, `kzzug`, `kzvbr`), defaulting missing child key attributes via `COALESCE(..., '')`.
* *Note on text joins:* Joining with text tables can multiply rows if multiple languages are active, or result in blank fields if texts are missing for certain language keys.

### C. Incremental Load Strategy

*   **Supported Materialization Types:** `incremental` | `table` | `view`
*   **Incremental Logic:**
* **material_documents:** Direct delta load based on record-level timestamps of `mseg` (ECC) or `matdoc` (S4).
* **material_movement_types:** Uses the `GREATEST` recordstamp of `t156` and `t156t` source tables.

### D. ERP Source System Differences (ECC vs. S/4HANA)

* **material_documents:** Major architectural differences exist. ECC retrieves data from the legacy `mseg` table, whereas S/4HANA uses the unified `matdoc` table. Totally separate script files are maintained under `ecc` and `s4` definition folders to manage these diverging schemas.
* **Stock balances in S/4HANA:** In SAP S/4HANA, `MATDOC` is the single source of truth for both goods movements and stock balances. The former physical stock tables `MARD`, `MSKA`, `MSFD`, `MKOL`, `MSLB` and `MSKU` only exist as compatibility views on top of `MATDOC` (e.g. `NSDM_E_MARD`) and are exposed for ECC only by the `inventory_and_special_stocks` data product. The S/4HANA `material_documents` asset therefore also projects the `MATDOC` stock identifier fields: `material_document_record_type` (`record_type`), `stock_material_matbf`, `storage_location_stock_identifier_lgort_sid`, `batch_stock_identifier_charg_sid`, `supplier_for_special_stock_lifnr_sid`, `customer_for_special_stock_kunnr_sid`, `valuated_sales_order_stock_sales_order_mat_kdauf`, `valuated_sales_order_stock_sales_order_item_mat_kdpos`, `stock_characteristics_bstaus_sg`, `stock_category_bsttyp_sg`, `stock_type_stock_identifier_lbbsa_sid`, `stock_quantity_stock_qty` (signed) and `amount_in_local_currency_with_sign_of_stock_quantity_dmbtr_stock` (signed, decimal-shifted like `dmbtr`). Reconstructing the six ECC tables from `material_documents` requires partitioning by `special_stock_indicator_sobkz` and pivoting by `stock_type_stock_identifier_lbbsa_sid` (`01` unrestricted-use, `02` quality inspection, `03` returns, `04` stock transfer (storage location), `05` stock transfer (plant), `07` blocked, `08` restricted-use), summing `stock_quantity_stock_qty` (value: `amount_in_local_currency_with_sign_of_stock_quantity_dmbtr_stock`) per key, exactly as the SAP compatibility aggregation views do (verified in S/4HANA): **MARD** (`NSDM_E_MARD_AGG`): `special_stock_indicator_sobkz = ''` (or NULL after replication) with `storage_location_stock_identifier_lgort_sid <> ''`, `lbbsa` `01`/`02`/`03`/`04`/`07`/`08` (the MARD consignment columns `klabs`/`kinsm`/`kspem`/`keinm` come from `sobkz = 'K'`, `lbbsa` `01`/`02`/`07`/`08`), keyed by `stock_material_matbf`, `plant_werks`, `storage_location_stock_identifier_lgort_sid`; **MSKA** (`NSDM_E_MSKA_AGG`): `sobkz = 'E'` (`lbbsa` `01`/`02`/`07`/`08`) or `sobkz = 'T'` (`lbbsa` `07`) with `valuated_sales_order_stock_sales_order_mat_kdauf <> ''`, keyed additionally by `batch_stock_identifier_charg_sid`, `valuated_sales_order_stock_sales_order_mat_kdauf` and `valuated_sales_order_stock_sales_order_item_mat_kdpos`; **MSFD** (`NSDM_E_MSFD_AGG`): `sobkz = 'F'` (`lbbsa` `01`/`02`/`08`) with `supplier_for_special_stock_lifnr_sid <> ''` and a sales order item, keyed by batch, supplier, sales order and item (no storage location); **MKOL** (`NSDM_E_MKOL_AGG`): `sobkz IN ('K', 'M')` (`lbbsa` `01`/`02`/`07`/`08`) with `supplier_for_special_stock_lifnr_sid <> ''`, keyed by storage location, batch and supplier; **MSLB** (`NSDM_E_MSLB_AGG`): `sobkz = 'O'` (`lbbsa` `01`/`02`/`05`/`08`) with a supplier, keyed by batch and supplier (no storage location); **MSKU** (`NSDM_E_MSKU_AGG`): `sobkz = 'W'` (`lbbsa` `01`/`02`/`05`/`08`) or `sobkz = 'V'` (`lbbsa` `01`/`02`/`08`) with `customer_for_special_stock_kunnr_sid <> ''`, keyed by batch and customer. Summing across all rows without these filters mixes storage location stock with special stocks.
* **material_movement_types:** No schema differences. Both versions share structure-compatible definitions of `t156` and `t156t`.
* **Field Selections:**
  * **material_documents:** Builds on the business columns defined in Cortex 6 `MaterialsMovementDP.sql` views to preserve backward compatibility, and adds the 13 S/4HANA `MATDOC` stock columns and 6 physical split-GUID key columns (`split_guid_part_1_key1` through `split_guid_part_6_key6`) on S/4HANA.
  * **material_movement_types:** Follows the exact column selection pattern present in the Cortex 6 reference view `MaterialMovementTypesDP.sql` to standardize code lookups.

### E. Field Conversions & Calculations

*   **Currency & Conversions:** Standardized using built-in currency shift logic for currencies with non-standard decimal formats (e.g. JPY, IDR).
*   **Field Selections:** Enriched with operational data and standard language text mappings where applicable.

## 5. Change Log

| Date | Type of change | Change details |
| :--- | :--- | :--- |
| 24.06.2026 | Release 7.0 | Release candidate validation completed. |
| 27.11.2026 | Release 7.1 | - Added 13 S/4HANA `MATDOC` stock columns to `material_documents` and expanded `uniqueKey` with `material_document_record_type`.<br>- Guarded 5 nullable `LEFT JOIN` unique keys in `material_movement_types` with `COALESCE(..., '')` and incremental sentinel cleanup.<br>- **IMPORTANT:** Existing 7.0.x deployments require a one-time targeted `--full-refresh` on S/4HANA `material_documents` before the first 7.1 run to avoid duplicate `MERGE` inserts (and recommended on `material_movement_types`). |
| 15.12.2026 | Bug Fix | - Added the 6 physical `MATDOC` split-GUID key columns (`split_guid_part_1_key1` through `split_guid_part_6_key6`, projected bare to support both `STRING` and `BYTES` replication) to S/4HANA `material_documents` and updated its incremental `uniqueKey` to `(client_mandt, split_guid_part_1_key1..split_guid_part_6_key6)` so multi-row `MDOC_CP`/`MIG_DELTA` postings sharing `(mblnr, mjahr, zeile, record_type)` and non-`MDOC` rows with blank/`NULL` document fields merge without collisions or duplicates. Existing `document_number_mblnr`, `document_year_mjahr`, `document_item_zeile`, and `material_document_record_type` columns remain projected as non-key attributes.<br>- Corrected drifted `material_documents` column names and ECC vs. S/4HANA grain/source labels in this README.<br>- **IMPORTANT:** Existing S/4HANA 7.0.x and 7.1 deployments require a one-time targeted full refresh on `material_documents` before the next incremental run (do not pass these flags to `cortex-deploy`): run `dataform run --actions <actionName> --full-refresh` for ungoverned deployments (where `<actionName>` is the compiled Dataform action for `<tableName>`, defaulting to `material_documents`), or pass **both** `--full-refresh` and `--vars='cortex_full_refresh=<tableName>'` when `data.security` is enabled anywhere in your config. Because incremental runs automatically append newly added columns as `NULL` on existing rows (Dataform `onSchemaChange: EXTEND`), skipping the full refresh leaves the 6 new key columns `NULL` on pre-existing rows and causes incremental `MERGE` (`T.k = S.k`) to insert duplicate rows for re-delivered records. |

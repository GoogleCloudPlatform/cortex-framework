# Material Batches Data Product

This data product includes information about SAP material batches from the Materials Management (MM) module in the Supply Chain domain in SAP S/4HANA or SAP ECC. The `material_batches` data product serves as the consolidated repository for all SAP material batch management and inventory stock levels. It provides comprehensive visibility into batch master records at both the cross-plant (client) and plant levels, alongside real-time batch stock quantities at specific storage locations.

## 1. Overview & Business Value

The `material_batches` data product serves as the consolidated repository for all SAP material batch management and inventory stock levels. It provides comprehensive visibility into batch master records at both the cross-plant (client) and plant levels, alongside real-time batch stock quantities at specific storage locations.

## 2. Data Assets Catalog

This data product exposes the following BigQuery data assets:

| Data Asset | Description | Source Systems |
| :--- | :--- | :--- |
| `material_cross_plant_batches` | This view is based on SAP S/4HANA or SAP ECC Materials Management (MM) module in the Supply Chain domain and provides Central cross-plant registry for SAP material batches from MCH1, tracking universal batch details such as manufacturing and expiration dates, shelf life properties, supplier references, and batch status. The data is captured at the granularity of Client (System), Material Number, Batch Number, and Language Key, ensuring a unique audit trail for every record. | `SAP ECC` / `SAP S/4HANA` |
| `material_plant_batches` | This view is based on SAP S/4HANA or SAP ECC Materials Management (MM) module in the Supply Chain domain and provides plant-level batch definitions and valuation settings from SAP MCHA, tracking plant-specific batch assignments, status keys, and manufacturing parameters. The data is captured at the granularity of Client (System), Material Number, Plant, Batch Number, and Language Key, ensuring a unique audit trail for every record. | `SAP ECC` / `SAP S/4HANA` |
| `material_batch_stocks` | This view is based on SAP S/4HANA or SAP ECC Materials Management (MM) module in the Supply Chain domain and provides physical batch stock quantities per plant and storage location from SAP MCHB, including unrestricted, blocked, in-transit, restricted, and returns stock volumes. The data is captured at the granularity of Client (System), Material Number, Plant, Storage Location, Batch Number, and Language Key, ensuring a unique audit trail for every record. | `SAP ECC` / `SAP S/4HANA` |

### Entity Relationship Diagram (ERD)

```mermaid
erDiagram
    makt {
        string client_mandt PK
        string material_number_matnr PK
        string language_key_spras PK
    }
    material_batch_stocks {
        string client_mandt PK
        string material_number_matnr PK
        string plant_werks PK
        string storage_location_lgort PK
        string batch_number_charg PK
        string language_key_spras PK
    }
    material_cross_plant_batches {
        string client_mandt PK
        string material_number_matnr PK
        string batch_number_charg PK
        string language_key_spras PK
    }
    material_plant_batches {
        string client_mandt PK
        string material_number_matnr PK
        string plant_werks PK
        string batch_number_charg PK
        string language_key_spras PK
    }
    mch1 {
        string client_mandt PK
        string material_number_matnr PK
        string batch_number_charg PK
    }
    mcha {
        string client_mandt PK
        string material_number_matnr PK
        string plant_werks PK
        string batch_number_charg PK
    }
    mchb {
        string client_mandt PK
        string material_number_matnr PK
        string plant_werks PK
        string storage_location_lgort PK
        string batch_number_charg PK
    }
    t001w {
        string client_mandt PK
        string plant_werks PK
    }

    material_cross_plant_batches ||--o{ material_plant_batches : "client, material, batch, language"
    material_plant_batches ||--o{ material_batch_stocks : "client, material, plant, batch, language"
    mch1 ||--|| material_cross_plant_batches : "source"
    mcha ||--|| material_plant_batches : "source"
    mchb ||--|| material_batch_stocks : "source"
    makt ||--o{ material_cross_plant_batches : "joins description on material/language"
    makt ||--o{ material_plant_batches : "joins description on material/language"
    makt ||--o{ material_batch_stocks : "joins description on material/language"
    t001w ||--o{ material_plant_batches : "joins plant name"
    t001w ||--o{ material_batch_stocks : "joins plant name"
```

## 3. Data Foundation & Source Tables

To build these assets, the following source tables must be available in the data foundation layer:

| Source Table | Name / Description | System Source | Used by Asset(s) |
| :--- | :--- | :--- | :--- |
| `mch1` | Operational source table for cross-plant batches. | `Common` | `material_cross_plant_batches` |
| `mcha` | Operational source table for plant batches. | `Common` | `material_plant_batches` |
| `mchb` | Operational source table for batch stocks. | `Common` | `material_batch_stocks` |
| `makt` | Operational source table for material descriptions. | `Common` | `material_cross_plant_batches`, `material_plant_batches`, `material_batch_stocks` |
| `t001w` | Operational source table for plants. | `Common` | `material_plant_batches`, `material_batch_stocks` |

## 4. Transformations & Design Decisions

This section details the critical engineering and design decisions behind the transformations.

### A. Granularity & Primary Keys

* **material_cross_plant_batches:** Client (`client_mandt`), Material (`material_number_matnr`), Batch (`batch_number_charg`), and Language (`language_key_spras`).
* **material_plant_batches:** Client (`client_mandt`), Material (`material_number_matnr`), Plant (`plant_werks`), Batch (`batch_number_charg`), and Language (`language_key_spras`).
* **material_batch_stocks:** Client (`client_mandt`), Material (`material_number_matnr`), Plant (`plant_werks`), Storage Location (`storage_location_lgort`), Batch (`batch_number_charg`), and Language (`language_key_spras`).

### B. Joins & Relationship Logic

* **material_cross_plant_batches:** Joins left with `makt` on `mandt` and `matnr` to resolve material descriptions across available languages (defaulting missing language keys via `COALESCE(makt.spras, '')`).
* **material_plant_batches:** Joins left with `makt` on `mandt` and `matnr` to resolve material descriptions (defaulting missing language keys via `COALESCE(makt.spras, '')`), and left with `t001w` on `mandt` and `werks` to resolve plant name.
* **material_batch_stocks:** Joins left with `makt` on `mandt` and `matnr` to resolve material descriptions (defaulting missing language keys via `COALESCE(makt.spras, '')`), and left with `t001w` on `mandt` and `werks` to resolve plant name.

### C. Incremental Load Strategy

*   **Supported Materialization Types:** `incremental`
*   **Incremental Logic:**
* **material_cross_plant_batches:** Incremental updates are tracked using the `GREATEST` recordstamp across `mch1` and `makt`.
* **material_plant_batches:** Incremental updates are tracked using the `GREATEST` recordstamp across `mcha`, `makt`, and `t001w`.
* **material_batch_stocks:** Incremental updates are tracked using the `GREATEST` recordstamp across `mchb`, `makt`, and `t001w`.

### D. ERP Source System Differences (ECC vs. S/4HANA)

* **material_cross_plant_batches:** S/4HANA includes extended fields like global unique `batch_id` and single unit batch indicators. Separate definitions are maintained under `ecc` and `s4` folders.
* **material_plant_batches:** S/4HANA includes extended fields. Separate definitions are maintained under `ecc` and `s4` folders.
* **material_batch_stocks:** Unified model, no structural differences.

### E. Field Conversions & Calculations

*   **Currency & Conversions:** Standardized using built-in currency shift logic for currencies with non-standard decimal formats (e.g. JPY, IDR).
*   **Field Selections:** Enriched with operational data and standard language text mappings where applicable.

## 5. Change Log

| Date | Type of change | Change details |
| :--- | :--- | :--- |
| 24.06.2026 | Release | Release candidate validation completed. |
| 17.11.2026 | Bug Fix | Guarded nullable `LEFT JOIN` unique key `language_key_spras` with `COALESCE(makt.spras, '')` and added incremental empty-sentinel cleanup across `material_cross_plant_batches`, `material_plant_batches`, and `material_batch_stocks`; existing incremental deployments should run a one-time `--full-refresh` to purge legacy NULL-key rows. |

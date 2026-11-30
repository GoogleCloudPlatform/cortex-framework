# Addresses Data Product

This data product includes information about SAP addresses from the Financial Accounting (FI), Sales and Distribution (SD), Materials Management (MM) module in the Cross-Functional domain in SAP S/4HANA or SAP ECC. It offers a centralized and globally consistent view of geographical and communication addresses for business partners, customers, and organizational units. It enables geospatial analytics, supply-chain routing optimization, and high-fidelity customer master data consolidation.

## 1. Overview & Business Value

*   **Business Purpose:** Offers a centralized and globally consistent view of geographical and communication addresses for business partners, customers, and organizational units. It enables geospatial analytics, supply-chain routing optimization, and high-fidelity customer master data consolidation.

*   **Key Metrics & Use Cases:**
    *   **Metric/Use Case 1:** Unified enterprise reporting and operational tracking.
    *   **Metric/Use Case 2:** High-fidelity analytics and AI-ready data ingestion.

## 2. Data Assets Catalog

This data product exposes the following BigQuery data assets:

| Data Asset | Description | Source Systems |
| :--- | :--- | :--- |
| `addresses` | This view is based on SAP S/4HANA or SAP ECC Financial Accounting (FI), Sales and Distribution (SD), Materials Management (MM) module in the Cross-Functional domain and provides a centralized, globally consistent master data view of geographical and communication addresses for business partners, customers, vendors, and organizational units (from ADRC, default organization-level ADR6, and ADRCT; excluding contact-person workplace emails) to support geospatial analytics and supply-chain routing. The data is captured at the granularity of Client, Address Number, Valid From Date, and Version Id for International Addresses, ensuring a unique master data record for every address version. | `SAP ECC` / `SAP S/4HANA` |

<!-- ERD_START -->
### Entity Relationship Diagram (ERD)

```mermaid
erDiagram
    addresses {
        string client_client PK
        string address_number_addrnumber PK
        date valid_from_date_date_from PK
        string version_id_for_international_addresses_nation PK
        string person_number_persnumber
        string sequence_number_consnumber
    }
```
<!-- ERD_END -->

## 3. Data Foundation & Source Tables

To build these assets, the following source tables must be available in the data foundation layer:

| Source Table | Name / Description | System Source | Used by Asset(s) |
| :--- | :--- | :--- | :--- |
| `adrc` | Operational source table. | `Common` | `addresses` |
| `adr6` | Operational source table. | `Common` | `addresses` |
| `adrct` | Operational source table. | `Common` | `addresses` |

## 4. Transformations & Design Decisions

This section details the critical engineering and design decisions behind the transformations.

### A. Granularity & Primary Keys

* **addresses:** Client (`client_client`), Address Number (`address_number_addrnumber`), Valid From Date (`valid_from_date_date_from`), and Version ID for International Addresses (`version_id_for_international_addresses_nation`).

### B. Joins & Relationship Logic

* **addresses:**
* `adrc` (Addresses) is pre-deduplicated in `ranked_adrc` / `dedup_adrc` on `(client, addrnumber, date_from, TRIM(COALESCE(nation, '')))`, preferring exact `nation = ''` and latest `recordstamp` while preserving partition `MAX(recordstamp)`.
* `adr6` (E-Mail Addresses) is pre-deduplicated in `ranked_adr6` / `default_adr6` (filtered to organization-level emails where `persnumber` is empty — excluding contact-person workplace emails where `persnumber != ''` — partitioned by `(client, addrnumber)`, prioritizing active usable `flg_nouse = ''`, then `flgdefault = 'X'`, then `date_from DESC`, then lowest `consnumber`, and preserving partition `MAX(recordstamp)`) and `LEFT OUTER JOIN`ed on `(client, addrnumber)` to retrieve the organization email without fanning out rows.
* `adrct` (Address Texts) is pre-deduplicated in `ranked_adrct` / `dedup_adrct` (preserving partition `MAX(recordstamp)`) and `LEFT OUTER JOIN`ed on `(client, addrnumber, langu, date_from)` and normalized `nation` (`TRIM(COALESCE(..., ''))`) to retrieve remarks/notes for addresses.
* *Note on text joins:* Joining `adrct` matches on `adrc.langu = adrct.langu` and normalized `nation` to match the language and version defined in the address record.

### C. Incremental Load Strategy

*   **Supported Materialization Types:** `incremental` | `table` | `view`
*   **Incremental Logic:**
* **addresses:** Materialized as `incremental` table by default.
* **addresses:** Delta filter applied using the greatest of `recordstamp` columns across `adrc`, `adr6`, and `adrct`.

### D. ERP Source System Differences (ECC vs. S/4HANA)

* **addresses:** Unified version-agnostic model. Although some S4 live table columns like `_DATAAGING`, `DUNS`, and `DUNSP4` exist in the backend, they are excluded from the V7 target model to maintain schema parity since they are not present in the unified V7 data foundation annotations for `adrc.yaml`.
* Field Selections:**
* **addresses:** Maps all fields defined in the data foundation annotations for `adrc`, `adr6`, and `adrct` in their original live SAP system column ordering.

### E. Field Conversions & Calculations

*   **Currency & Conversions:** Standardized using built-in currency shift logic for currencies with non-standard decimal formats (e.g. JPY, IDR).
*   **Field Selections:** Enriched with operational data and standard language text mappings where applicable.

## 5. Change Log

| Date | Type of change | Change details |
| :--- | :--- | :--- |
| 24.06.2026 | Release 7.0 | Release candidate validation completed. |
| 27.11.2026 | Release 7.1 | - Restricted `uniqueKey` to the 4 non-null `ADRC` natural keys and pre-deduplicated `adrc`/`adrct` and organization-level `adr6` (`persnumber = ''`).<br>- Renamed `flag_x400flagcomm8` to `flag_x400_flagcomm8`.<br>- **IMPORTANT:** Existing 7.0.x deployments require a one-time targeted `--full-refresh` on `addresses` to align schemas and clear pre-existing duplicates. |

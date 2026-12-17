# Purchasing Documents Data Product

This data product includes information about SAP purchasing documents from the Materials Management (MM) module in the Supply Chain domain in SAP S/4HANA or SAP ECC. It tracks enterprise procurement activity spanning purchase orders, scheduling agreements, and contract frameworks. It yields critical insights into supplier lead-time compliance, spending analytics, and automated procurement workflow efficiency.

## 1. Overview & Business Value

*   **Business Purpose:** Tracks enterprise procurement activity spanning purchase orders, scheduling agreements, and contract frameworks. It yields critical insights into supplier lead-time compliance, spending analytics, and automated procurement workflow efficiency.

*   **Key Metrics & Use Cases:**
    *   **Metric/Use Case 1:** Unified enterprise reporting and operational tracking.
    *   **Metric/Use Case 2:** High-fidelity analytics and AI-ready data ingestion.

## 2. Data Assets Catalog

This data product exposes the following BigQuery data assets:

| Data Asset | Description | Source Systems |
| :--- | :--- | :--- |
| `purchasing_document_headers` | This view is based on SAP S/4HANA or SAP ECC Materials Management (MM) module in the Supply Chain domain and provides administrative and commercial terms of SAP purchase orders, scheduling agreements, and contracts from EKKO, maintaining transaction dates, vendors, currencies, and payment terms. The data is captured at the granularity of Client (System) and Purchasing Document Number, ensuring a unique audit trail for every record. | `SAP ECC` / `SAP S/4HANA` |
| `purchasing_document_items` | This view is based on SAP S/4HANA or SAP ECC Materials Management (MM) module in the Supply Chain domain and provides Manages detailed transactional item lines from SAP EKPO, representing ordered materials, quantities, pricing components, plants, and account assignment references. The data is captured at the granularity of Client (System), Purchasing Document Number, and Item Number Of Purchasing Document, ensuring a unique audit trail for every record. | `SAP ECC` / `SAP S/4HANA` |
| `purchasing_document_schedule_lines` | This view is based on SAP S/4HANA or SAP ECC Materials Management (MM) module in the Supply Chain domain and provides logistical delivery schedules from SAP EKET, specifying delivery dates, scheduled quantities, and received/issued quantities for each item line. The data is captured at the granularity of Client (System), Purchasing Document Number, Item Number Of Purchasing Document, and Schedule Line Number, ensuring a unique audit trail for every record. | `SAP ECC` / `SAP S/4HANA` |
| `purchasing_documents_history` | This view is based on SAP S/4HANA or SAP ECC Materials Management (MM) module in the Supply Chain domain and provides the historical transactions and updates for purchasing documents from EKBE. The data is captured at the granularity of Client (System), Purchasing Document, Item, Seq No Of Account Assgt, Trans Event Type, Material Doc Year, Material Document, and Material Doc Item, ensuring a unique audit trail for every record. | `SAP ECC` / `SAP S/4HANA` |
| `purchasing_document_vendor_confirmations` | This view is based on SAP S/4HANA or SAP ECC Materials Management (MM) module in the Supply Chain domain and provides Manages vendor confirmation details from EKES. The data is captured at the granularity of Client (System), Purchasing Document, Item, and Sequential Number, ensuring a unique audit trail for every record. | `SAP ECC` / `SAP S/4HANA` |
| `purchasing_document_account_assignments` | This view is based on SAP S/4HANA or SAP ECC Materials Management (MM) module in the Supply Chain domain and provides the account assignments for purchasing document items from EKKN. The data is captured at the granularity of Client (System), Purchasing Document, Item, and Sequence Number Of Account Assgt, ensuring a unique audit trail for every record. | `SAP ECC` / `SAP S/4HANA` |
| `purchasing_document_types` | This view is based on SAP S/4HANA or SAP ECC Materials Management (MM) module in the Supply Chain domain and provides the configuration of purchasing document types and their descriptions from T161 and T161T. The data is captured at the granularity of Client (System), Purchasing Document Category, Purchasing Document Type, and Language Key, ensuring a unique audit trail for every record. | `SAP ECC` / `SAP S/4HANA` |

### Entity Relationship Diagram (ERD)

<!-- ERD_START -->
```mermaid
erDiagram
    purchasing_document_headers {
        string client_mandt PK
        string purchasing_document_number_ebeln PK
    }
    purchasing_document_items {
        string client_mandt PK
        string purchasing_document_number_ebeln PK
        string item_number_of_purchasing_document_ebelp PK
    }
    purchasing_document_schedule_lines {
        string client_mandt PK
        string purchasing_document_number_ebeln PK
        string item_number_of_purchasing_document_ebelp PK
        string delivery_schedule_line_counter_etenr PK
    }
    purchasing_documents_history {
        string client_mandt PK
        string purchasing_document_ebeln PK
        string item_ebelp PK
        string seq_no_of_account_assgt_zekkn PK
        string trans_event_type_vgabe PK
        string material_doc_year_gjahr PK
        string material_document_belnr PK
        string material_doc_item_buzei PK
    }
    purchasing_document_vendor_confirmations {
        string client_mandt PK
        string purchasing_document_ebeln PK
        string item_ebelp PK
        string sequential_number_etens PK
    }
    purchasing_document_account_assignments {
        string client_mandt PK
        string purchasing_document_ebeln PK
        string item_ebelp PK
        string sequence_number_of_account_assgt_zekkn PK
    }
    purchasing_document_types {
        string client_mandt PK
        string purch_document_category_bstyp PK
        string purchasing_document_type_bsart PK
        string language_key_spras PK
    }

    purchasing_document_headers ||--o{ purchasing_document_items : "joins"
    purchasing_document_items ||--o{ purchasing_document_schedule_lines : "scheduled by"
    purchasing_document_items ||--o{ purchasing_documents_history : "has history"
    purchasing_document_items ||--o{ purchasing_document_vendor_confirmations : "confirmed by"
    purchasing_document_items ||--o{ purchasing_document_account_assignments : "assigned to"
```
<!-- ERD_END -->

## 3. Data Foundation & Source Tables

To build these assets, the following source tables must be available in the data foundation layer:

| Source Table | Name / Description | System Source | Used by Asset(s) |
| :--- | :--- | :--- | :--- |
| `ekko` | Purchasing Document Header | `Common` | `purchasing_document_headers`, `purchasing_document_items`, `purchasing_document_schedule_lines`, `purchasing_document_account_assignments` |
| `ekpo` | Purchasing Document Item | `Common` | `purchasing_document_items`, `purchasing_document_schedule_lines` |
| `eket` | Scheduling Agreement Schedule Lines | `Common` | `purchasing_document_schedule_lines` |
| `ekbe` | History per Purchasing Document | `Common` | `purchasing_documents_history` |
| `ekes` | Vendor Confirmations | `Common` | `purchasing_document_vendor_confirmations` |
| `ekkn` | Account Assignment in Purchasing Document | `Common` | `purchasing_document_account_assignments` |
| `t161` | Purchasing Document Types | `Common` | `purchasing_document_types` |
| `t161t` | Texts for Purchasing Document Types | `Common` | `purchasing_document_types` |

## 4. Transformations & Design Decisions

This section details the critical engineering and design decisions behind the transformations.

### A. Granularity & Primary Keys

* **purchasing_document_headers:** Client (`client_mandt`) and Purchasing Document Number (`purchasing_document_number_ebeln`).
* **purchasing_document_items:** Client (`client_mandt`), Purchasing Document Number (`purchasing_document_number_ebeln`), and Item Number (`item_number_of_purchasing_document_ebelp`).
* **purchasing_document_schedule_lines:** Client (`client_mandt`), Purchasing Document Number (`purchasing_document_number_ebeln`), Item Number (`item_number_of_purchasing_document_ebelp`), and Schedule Line Delivery Serial Number (`delivery_schedule_line_counter_etenr`).
* **purchasing_documents_history:** Client (`client_mandt`), Purchasing Document (`purchasing_document_ebeln`), Item (`item_ebelp`), Account Assignment Sequence (`seq_no_of_account_assgt_zekkn`), Transaction Type (`trans_event_type_vgabe`), Year (`material_doc_year_gjahr`), Material Document (`material_document_belnr`), and Material Doc Item (`material_doc_item_buzei`).
* **purchasing_document_vendor_confirmations:** Client (`client_mandt`), Purchasing Document (`purchasing_document_ebeln`), Item (`item_ebelp`), and Sequential Number (`sequential_number_etens`).
* **purchasing_document_account_assignments:** Client (`client_mandt`), Purchasing Document (`purchasing_document_ebeln`), Item (`item_ebelp`), and Account Assignment Sequence (`sequence_number_of_account_assgt_zekkn`).
* **purchasing_document_types:** Client (`client_mandt`), Document Category (`purchasing_document_category_bstyp`), Document Type (`purchasing_document_type_bsart`), and Language (`language_key_spras`).

### B. Joins & Relationship Logic

* **purchasing_document_headers:**
    * `ekko` is LEFT JOINed to the `date_dimension` table on `aedat` (change date) and `bedat` (purchasing document date) to resolve detailed calendar metrics.
* **purchasing_document_items:**
    * `ekpo` is INNER JOINed to `ekko` on `mandt` and `ebeln` to retrieve the active currency key (`waers`) and document categories.
    * `ekko` document currency keys are matched against the `currency_decimal` CTE (sourced from `tcurx`) to apply proper decimal shifting.
* **purchasing_document_schedule_lines:**
    * `eket` is INNER JOINed to `ekpo` on `ebeln`, `ebelp`, and `mandt`, and INNER JOINed to `ekko` on `ebeln` and `mandt` to retrieve item units, net prices, price units, UoM conversions, deletion/statistical indicators, and the header document currency (`waers`).
    * `eket` (`eindt`, `slfdt`) and `ekko` (`aedat`, `bedat`) dates are LEFT JOINed to `date_dim`, and `ekko.waers` is LEFT JOINed to `currency_decimal` (`tcurx`) for decimal shifting.
* **purchasing_document_account_assignments:**
    * `ekkn` is LEFT JOINed to `ekko` on `mandt` and `ebeln` to retrieve the currency key (`waers`) for decimal shifting.
* **purchasing_document_types:**
    * `t161` is LEFT JOINed to `t161t` on `mandt`, `bstyp`, and `bsart` to retrieve the localized document type descriptions (`batxt`).

### C. Incremental Load Strategy

*   **Supported Materialization Types:** `incremental` | `table` | `view`
*   **Incremental Logic:**
    * **purchasing_document_headers:** Driven by `ekko.recordstamp`.
    * **purchasing_document_items:** Driven by `GREATEST(ekpo.recordstamp, ekko.recordstamp)`.
    * **purchasing_document_schedule_lines:** Driven by `GREATEST(eket.recordstamp, ekpo.recordstamp, ekko.recordstamp)`. Physical `EKET` schedule-line deletions are not propagated by timestamp watermarks and require a `--full-refresh` to remove orphaned rows.
    * **purchasing_documents_history:** Driven by `ekbe.recordstamp`.
    * **purchasing_document_vendor_confirmations:** Driven by `ekes.recordstamp`.
    * **purchasing_document_account_assignments:** Driven by `GREATEST(ekkn.recordstamp, ekko.recordstamp)`.
    * **purchasing_document_types:** Driven by `GREATEST(t161.recordstamp, t161t.recordstamp)`.

### D. ERP Source System Differences (ECC vs. S/4HANA)

* No structural differences for the newly added assets. Shared unified code structure.

### E. Field Conversions & Calculations

*   **Currency & Conversions:** Standardized using built-in currency shift logic for currencies with non-standard decimal formats (e.g. JPY, IDR) via `tcurx`.
*   **Schedule Line Open Quantity (`open_quantity`):** Computed via `po_helper.getOpenQuantity` as `GREATEST(COALESCE(eket.menge, 0) - COALESCE(eket.wemng, 0), 0)`, zeroed when delivery is completed (`ekpo.elikz = 'X'`), when the purchasing document item (`ekpo.loekz`) or header (`ekko.loekz`) has a non-blank deletion/blocking flag, or when the item is statistical (`ekpo.stapo` is non-blank). Represents goods-receipt-based open schedule quantity, leaving returns items (`ekpo.retpo`) positive.
*   **Schedule Line Open Amount (`open_quantity_amount`):** Computed by valuing `open_quantity` at the `tcurx`-shifted `ekpo.netpr` divided by `ekpo.peinh` (falling back to `1` when `peinh` is null or non-positive), multiplied by `ekpo.bpumz / ekpo.bpumn` when order price unit (`ekpo.bprme`) and order unit (`ekpo.meins`) are distinct non-blank units with positive conversion factors. Returned as BigQuery `NUMERIC` (scale 9) without currency-decimal rounding; zeroed cleanly when `open_quantity = 0`.

## 5. Change Log

| Date | Type of change | Change details |
| :--- | :--- | :--- |
| 03.07.2026 | Release 7.0 | Release candidate validation completed and expanded with `purchasing_documents_history`, `purchasing_document_vendor_confirmations`, `purchasing_document_account_assignments`, and `purchasing_document_types` assets. |
| 27.11.2026 | Release 7.1 | - Added `TCURX` currency decimal-shift support to `purchasing_document_headers`.<br>- Updated `purchasing_document_schedule_lines` to expose `currency_key_waers`, normalize `open_quantity_amount` by price unit (`peinh`) and order-price-unit conversion (`bpumz`/`bpumn` when `bprme != meins`), and zero `open_quantity` and `open_quantity_amount` on deleted/blocked (`ekpo.loekz`, `ekko.loekz`) and statistical (`ekpo.stapo`) items.<br>- Removed non-core SAP Fashion (`fsh_*`) columns from `purchasing_document_types`, `purchasing_document_vendor_confirmations`, and `purchasing_documents_history`, and guarded nullable `language_key_spras` on `purchasing_document_types`.<br>- Renamed columns on `purchasing_document_headers` (6), `purchasing_document_items` (2), S/4HANA `purchasing_document_account_assignments` (3), and `purchasing_documents_history` (1 ECC / 2 S/4HANA).<br>- **IMPORTANT:** Existing 7.0.x deployments require a one-time targeted `--full-refresh` across these affected tables (including `purchasing_document_schedule_lines` and any downstream incremental consumers such as `supplier_spend_analysis`). |

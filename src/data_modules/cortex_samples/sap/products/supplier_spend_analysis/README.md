# Supplier Spend Analysis Data Product

This data product includes information about supplier spend analysis from the Materials Management (MM) module in the Supply Chain domain in SAP S/4HANA or SAP ECC. This data product provides a comprehensive view of supplier spend across the organization. It integrates data from various SAP modules to enable strategic procurement insights and supplier performance analysis.

## 1. Overview & Business Value

*   **Business Purpose:** Consolidates purchasing document items, headers, vendor records, materials, and organization details to provide a single, unified analytical model for spend analysis. This helps procurement teams identify cost-saving opportunities, evaluate vendor concentration risk, and track open and overdue commitments.
*   **Key Metrics & Use Cases:**
    *   **Spend Visibility & Sourcing:** Analyze purchasing patterns by vendor, material group, or geography to optimize procurement pricing and negotiate volume discounts.
    *   **Operational Commitment Tracking:** Track open PO amounts and overdue deliveries to prevent inventory stockouts and manage working capital.

## 2. Data Assets Catalog

This data product exposes the following BigQuery data assets:

| Data Asset | Description | Source Systems |
| :--- | :--- | :--- |
| `supplier_spend_analysis` | This view is based on SAP S/4HANA or SAP ECC Materials Management (MM) module in the Supply Chain domain and provides instant visibility into the supplier spend position across materials, vendors, and purchasing organizations to maximize procurement value. The data is captured at the granularity of Client (System), Purchasing Document Number, and Item Number Of Purchasing Document, ensuring a unique audit trail for every record. | `SAP ECC` / `SAP S/4HANA` |

<!-- ERD_START -->
### Entity Relationship Diagram (ERD)

```mermaid
erDiagram
    "purchasing_document_items [Foundation]" {
        STRING client_mandt PK
        STRING purchasing_document_number_ebeln PK
        STRING item_number_of_purchasing_document_ebelp PK
    }
    "purchasing_document_headers [Foundation]" {
        STRING client_mandt PK
        STRING purchasing_document_number_ebeln PK
    }
    "vendors [Foundation]" {
        STRING client_mandt PK
        STRING account_number_of_vendor_or_creditor_lifnr PK
        STRING address_adrnr
        DATE valid_from_date_date_from
        STRING version_id_for_international_addresses_nation
    }
    "materials [Foundation]" {
        STRING client_mandt PK
        STRING material_number_matnr PK
        STRING language_key_spras PK
    }
    "purchasing_organizations [Foundation]" {
        STRING client_mandt PK
        STRING purchasing_organization_ekorg PK
    }
    "purchasing_document_schedule_lines [Foundation]" {
        STRING client_mandt PK
        STRING purchasing_document_number_ebeln PK
        STRING item_number_of_purchasing_document_ebelp PK
        STRING schedule_line_number_etenr PK
    }
    "supplier_spend_analysis [Data Product]" {
        STRING client_mandt PK
        STRING purchasing_document_number_ebeln PK
        STRING item_number_of_purchasing_document_ebelp PK
    }

    "purchasing_document_items [Foundation]" ||--|| "supplier_spend_analysis [Data Product]" : "projects and transforms"
    "purchasing_document_headers [Foundation]" ||--o{ "supplier_spend_analysis [Data Product]" : "joins via ebeln"
    "vendors [Foundation]" ||--o{ "supplier_spend_analysis [Data Product]" : "joins via lifnr"
    "materials [Foundation]" ||--o{ "supplier_spend_analysis [Data Product]" : "joins via matnr"
    "purchasing_organizations [Foundation]" ||--o{ "supplier_spend_analysis [Data Product]" : "joins via ekorg"
    "purchasing_document_schedule_lines [Foundation]" ||--o{ "supplier_spend_analysis [Data Product]" : "joins via ebeln and ebelp"
```
<!-- ERD_END -->

## 3. Data Foundation & Source Tables

To build this asset, the following upstream Cortex SAP data products and source assets must be available and enabled:

| Source Table | Name / Description | System Source | Used by Asset(s) |
| :--- | :--- | :--- | :--- |
| `purchasing_document_items`, `purchasing_document_headers`, `purchasing_document_schedule_lines` | Procurement transactions headers, items, and schedule lines (`cortex.sap.products.purchasing_documents`) | `Common` | `supplier_spend_analysis` |
| `vendors` | Vendor master catalog (`cortex.sap.products.vendors`) | `Common` | `supplier_spend_analysis` |
| `materials` | General material master (`cortex.sap.products.materials`) | `Common` | `supplier_spend_analysis` |
| `purchasing_organizations` | Purchasing organizations master data (`cortex.sap.products.purchasing_organizational_structure`) | `Common` | `supplier_spend_analysis` |

## 4. Transformations & Design Decisions

This section details the critical engineering and design decisions behind the transformations.

### A. Granularity & Primary Keys

*   **`supplier_spend_analysis`**: Granularity is one row per purchasing document item line. Primary keys are `client_mandt`, `purchasing_document_number_ebeln`, and `item_number_of_purchasing_document_ebelp`.

### B. Joins & Relationship Logic

*   **`supplier_spend_analysis`**:
    *   Starts with `purchasing_document_items` (`i`).
    *   LEFT JOINed to `purchasing_document_headers` (`h`) on `client_mandt` and `ebeln` to get purchasing document date and vendor details.
    *   LEFT JOINed to `vendors` (`v`) on `client_mandt` and `lifnr` to resolve vendor names, deletion flags, and locations (relying on the upstream `vendors` model's `(client_mandt, account_number_of_vendor_or_creditor_lifnr)` granularity so vendors without an `adrc` row are preserved).
    *   LEFT JOINed to `materials` (`m`) on `client_mandt` and `matnr` to enrich material description and categorization. Filtered on language key (configurable via `filters.language`, default `'E'`) to ensure 1 material description per item.
    *   LEFT JOINed to `purchasing_organizations` (`o`) on `client_mandt` and `ekorg` to resolve purchasing organization text.
    *   LEFT JOINed to `purchasing_document_schedule_lines` (`oq`) grouped by item to calculate open net amounts for purchase order quantities.

### C. Incremental Load Strategy

*   **Supported Materialization Types:** `incremental`
*   **Incremental Logic:**
    *   **`supplier_spend_analysis`**: Delta updates evaluate `GREATEST(...)` over `source_last_updated_at` across all joined upstream CTEs (`i`, `h`, `v`, `m`, `o`, `oq`).
    *   **Merge Policy:** `EXTEND` on schema change to allow seamless field additions.

### D. ERP Source System Differences (ECC vs. S/4HANA)

*   **`supplier_spend_analysis`**:
    *   *Comparison:* Consumes conformed upstream `cortex.sap.products.*` assets; a single shared definition (`definitions/supplier_spend_analysis.js`) applies to both SAP ECC and SAP S/4HANA.

### E. Field Conversions & Calculations

*   **Derived Metrics & Indicators:** Computes `active_vendor_indicator` (`loevm != 'X'`), `open_purchasing_document_net_amount` (`COALESCE(oq.open_po_net_amount, 0)`), `is_overdue` (`elikz != 'X' AND order_date_bedat < DATE_SUB(CURRENT_DATE(), INTERVAL 30 DAY)`), `average_spend_per_unit` (`SAFE_DIVIDE(netwr, menge)`), `gross_net_variance` (`brtwr - netwr`), and header-partitioned `line_item_count`.

## 5. Change Log

| Date | Type of change | Change details |
| :--- | :--- | :--- |
| 13.07.2026 | Release | Initial release candidate validation completed. |
| 28.07.2026 | Bug Fix | Added configurable language and address version filters to material and vendor joins to prevent row duplication. |
| 13.11.2026 | Bug Fix | Removed redundant `valid_to_date_date_to` and `version_id_for_international_addresses_nation` filters on `vendor_data` (and unused `filters.address_version_nation`) so vendors without an `adrc` row are preserved. Existing 7.0 incremental deployments should run a one-time `--full-refresh` on `supplier_spend_analysis` (in dependency order after `--full-refresh` on `vendors`) so unchanged historical purchasing items for addressless or delimited-address vendors are backfilled. |


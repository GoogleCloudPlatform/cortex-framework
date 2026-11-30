<!-- Agent instruction (do not copy into the README): after the README and the unit tests are written, read `.agents/skills/validate_data_product/SKILL.md` and run its gate script (`scripts/run_validation_gate.py`) before writing any Completion Report; the report embeds the generated `validation_ledger.md` verbatim. -->
# <Data Product Name> Data Product

<A concise paragraph (2-3 sentences) summarizing the Data Product, the business domains it covers, and the overall benefit it provides to enterprise analytics and AI-ready use cases.>

## 1. Overview & Business Value

*   **Business Purpose:** <Describe the core business problem solved by this data product. E.g., "Provides a single, comprehensive, and consistent view of customer master records across the business." (Refer to business value or key stakeholders).>
*   **Key Metrics & Use Cases:**
    *   **<Metric/Use Case 1>:** <E.g., Customer relationship management, master data auditing, geo-analytics, or demand forecasting.>
    *   **<Metric/Use Case 2>:** <E.g., High-fidelity reporting and dashboard integration.>

## 2. Data Assets Catalog

This data product exposes the following BigQuery data assets:

| Data Asset | Description | Source Systems |
| :--- | :--- | :--- |
| `<Asset Name>` | <One-line description> | <e.g. `SAP ECC` / `SAP S/4HANA`, `Salesforce`> |
| ... | ... | ... |


## 3. Data Foundation & Source Tables

To build these assets, the following source tables must be available in the data foundation layer:

| Source Table | Name / Description | System Source | Used by Asset(s) |
| :--- | :--- | :--- | :--- |
| `<table_name>` (e.g., `kna1`, `account`) | <E.g., Customer Master General Data> | SAP: `Common` / `ECC-only` / `S4-only`; other sources: the source name | `<Asset Name>` |
| ... | ... | ... | ... |


## 4. Transformations & Design Decisions

This section details the critical engineering and design decisions behind the transformations.

### A. Granularity & Primary Keys

*   **`<Asset Name>`**: The grain of this asset is `<describe grain, e.g., one row per vendor>`. Row uniqueness is strictly enforced on `<primary key columns>`.

### B. Joins & Relationship Logic

*   **`<Asset Name>`**:
    *   Joined `<table>` with `<table>` on `<join condition>`.
    *   *Rationale:* <E.g., "A LEFT JOIN is used to retain all records from the base table even if address records are missing.">
    *   *Gotchas & Filters:* <E.g., "Filtered by `date_to = '9999-12-31'` to ensure only active addresses are matched, avoiding row multiplication." or "Joined text tables require language key filtering to prevent duplication.">

### C. Incremental Load Strategy

*   **Materialization:** `incremental` for row-level assets; `table` or `view` for aggregations (never incremental).
*   **Incremental Logic:**
    *   **`<Asset Name>`**: Delta updates use `<recordstamp (SAP) / SystemModstamp (Salesforce), or GREATEST(...) over the joined tables>`, projected as `source_last_updated_at`.
    *   **Merge Policy:** `EXTEND` on schema change to allow seamless field additions.

### D. Source Variants

<Keep the block that matches the source and delete the others.>

*   **SAP (ECC vs. S/4HANA) - `<Asset Name>`:** <E.g., "No differences; one shared definition" OR "S/4HANA stores the status in the main table, so `definitions/ecc/` and `definitions/s4/` hold separate files.">
*   **Salesforce - `<Asset Name>`:** <Custom fields (`__c`) used or excluded, 1:1 foreign-key display name lookups, record types, corporate currency conversion (`includes/sfdc_currency.js`), and soft-delete handling (source-aligned products pass through `IsDeleted AS is_deleted` unfiltered and describe the asset without "active" qualifiers, whereas consumption products conditionally exclude `is_deleted = TRUE` in 1:N child rollups and `*_overview` cohorts; document full-refresh requirements for physical deletions on setup SObjects lacking `IsDeleted` and standalone child soft-deletes on append-only `CreatedDate` SObjects such as `CaseHistory`).>
*   **Other / single source:** <"Single source, no variants.">

### E. Field Conversions & Calculations

*   **Decimal Shifts (Currency):** <E.g., "Uses helper `currencyDecimalShift` joined to `tcurx` to adjust decimal representations of currency fields.">
*   **Fallbacks & Logic:** <E.g., "Postal code uses kna1.pstlz as a primary source and adrc.post_code1 as a fallback if kna1.pstlz is not maintained (using COALESCE(...))">


## 5. Entity Relationship Diagram (ERD)

<!-- Generated with: uv run cortex-metadata erd --config <config_path> --module-id <product_module_id> --format markdown -->
<!-- Replace this whole section with the command output. Example shape: -->

```mermaid
erDiagram
  TARGET_PRODUCT {
    STRING client_mandt PK "from source_table_1.mandt"
    STRING document_number PK "from source_table_1.docnr"
  }
  SOURCE_TABLE_1 {
    STRING mandt PK
    STRING docnr PK
    STRING partner_id FK
  }
  SOURCE_TABLE_2 {
    STRING mandt PK
    STRING partner_id PK
  }
  SOURCE_TABLE_1 }o--o| SOURCE_TABLE_2 : "LEFT: mandt=mandt AND partner_id=partner_id"
  SOURCE_TABLE_1 ||--|| TARGET_PRODUCT : "grain: client_mandt, document_number"
```

| From | To | Join | Condition | Cardinality | Key coverage | Evidence |
|:---|:---|:---|:---|:---|:---|:---|
| `SOURCE_TABLE_1` | `SOURCE_TABLE_2` | LEFT | `mandt` = `mandt` AND `partner_id` = `partner_id` | many : 0..one | 2/2 | <product_module_id>.<table> |


## 6. Unit Testing & Validation

Each data product includes dedicated unit tests to validate schema correctness, filters, and transformations.

*   **Test File:** `tests/unit/<custom_namespace>/test_<data_product_name>.py`
*   **Key Validation Points:**
    1.  **Join keys integrity:** Ensures joins do not lead to row multiplication.
    2.  **Edge cases & Null values:** Validates `COALESCE` fallbacks and date default values.
    3.  **Target columns check:** Ensures every source variant (e.g. ECC and S/4HANA) compiles to the same target schema.
*   **How to Run Tests:**
    ```shell
    uv run pytest tests/unit/<custom_namespace>/test_<data_product_name>.py
    ```
*   **Data Quality Assertions:** `<rules per table (ruleType / custom rule name, blocking or audit), or "none">`. Assertion views are written to the `data.defaultAssertionDataset` dataset (default `dataform_assertions`).
*   **Row- and Column-Level Security:** `<Tier 2 rules / Tier 3 overrides configured in <config_path>, or "none">`.


## 7. Change Log

| Date | Type of change | Change details |
| :--- | :--- | :--- |
| <YYYY-MM-DD> | Initial Creation | Initial scaffolding and validation of the data product. |

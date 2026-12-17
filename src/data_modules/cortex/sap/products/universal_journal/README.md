# Universal Journal Data Product

This data product includes information about SAP universal journal from the Financial Accounting (FI), Controlling (CO) module in the Finance domain in SAP S/4HANA. It exposes the unified, high-fidelity financial ledger for balance sheet and P&L reporting. It constitutes the definitive source of truth for corporate fiscal consolidation, cost center controlling, and AI-driven variance analyses.

## 1. Overview & Business Value

*   **Business Purpose:** Exposes the unified, high-fidelity financial ledger for balance sheet and P&L reporting. It constitutes the definitive source of truth for corporate fiscal consolidation, cost center controlling, and AI-driven variance analyses.

*   **Key Metrics & Use Cases:**
    *   **Metric/Use Case 1:** Unified enterprise reporting and operational tracking.
    *   **Metric/Use Case 2:** High-fidelity analytics and AI-ready data ingestion.

## 2. Data Assets Catalog

This data product exposes the following BigQuery data assets:

| Data Asset | Description | Source Systems |
| :--- | :--- | :--- |
| `consolidation_versions` | This view is based on SAP S/4HANA Financial Accounting (FI), Controlling (CO) module in the Finance domain and provides a master list of consolidation versions defined in S/4HANA from TF200, enriched with multi-lingual text descriptions from TF201 and reference version group currencies from FINCS_REF_VERS_R. The data is captured at the granularity of Client (System), Consolidation Version, and Language Key, ensuring a unique audit trail for every record. | `SAP S/4HANA` |
| `group_journal_entries` | This view is based on SAP S/4HANA Financial Accounting (FI), Controlling (CO) module in the Finance domain and provides group-level consolidation journal entries from S/4HANA's ACDOCU table, supporting corporate financial consolidation reporting. The data is captured at the granularity of Client (System), Ledger, Dimension Rdimen, Fiscal Year, Document Number, and Line Item, ensuring a unique audit trail for every record. Localized consolidation version descriptions are provided in consolidation_versions. | `SAP S/4HANA` |
| `universal_journal_entry_ledgers` | This view is based on SAP S/4HANA Financial Accounting (FI), Controlling (CO) module in the Finance domain and provides a master list of ledgers defined in S/4HANA from FINSC_LEDGER, enriched with multi-lingual text descriptions from FINSC_LEDGER_T. The data is captured at the granularity of Client (System), Ledger, and Language, ensuring a unique audit trail for every record. | `SAP S/4HANA` |
| `universal_journal_entry_line_items` | This view is based on SAP S/4HANA Financial Accounting (FI), Controlling (CO) module in the Finance domain and provides complete journal entry details from S/4HANA's unified finance ledger (ACDOCA), supporting balance sheet, P&L, and variance analysis reporting. The data is captured at the granularity of Client (System), Ledger, Company Code, Fiscal Year, Accounting Document Number, and Ledger G L Line Item, ensuring a unique audit trail for every record. | `SAP S/4HANA` |

### Entity Relationship Diagram (ERD)

```mermaid
erDiagram
    consolidation_versions {
        string client_mandt PK
        string version_rvers PK
        string language_key_langu PK
    }
    group_journal_entries {
        string client_rclnt PK
        string ledger_rldnr PK
        string dimension_rdimen PK
        string fiscal_year_ryear PK
        string document_number_docnr PK
        string line_item_docln PK
    }
    universal_journal_entry_ledgers {
        string client_mandt PK
        string ledger_rldnr PK
        string language_langu PK
    }
    universal_journal_entry_line_items {
        string client_mandt PK
        string ledger_rldnr PK
        string company_code_rbukrs PK
        integer fiscal_year_gjahr PK
        string accounting_document_number_belnr PK
        string ledger_g_l_line_item_docln PK
    }

    consolidation_versions }o--o{ group_journal_entries : "defines version for (zero or more rows per language_key_langu)"
    universal_journal_entry_ledgers ||--o{ universal_journal_entry_line_items : "defines ledger for"
    universal_journal_entry_ledgers ||--o{ group_journal_entries : "defines ledger for"
```

## 3. Data Foundation & Source Tables

To build these assets, the following source tables must be available in the data foundation layer:

| Source Table | Name / Description | System Source | Used by Asset(s) |
| :--- | :--- | :--- | :--- |
| `acdoca` | Universal Journal Entry Line Items | `S4-only` | `universal_journal_entry_line_items` |
| `finsc_ledger` | Real Ledgers | `S4-only` | `universal_journal_entry_ledgers` |
| `finsc_ledger_t` | Ledger Descriptions | `S4-only` | `universal_journal_entry_ledgers` |
| `acdocu` | Universal Journal Group Consolidation | `S4-only` | `group_journal_entries` |
| `tf200` | Consolidation Version | `S4-only` | `consolidation_versions`, `group_journal_entries` |
| `tf201` | Consolidation Version Descriptions | `S4-only` | `consolidation_versions` |
| `fincs_ref_vers_r` | Reference Versions for Consolidation | `S4-only` | `consolidation_versions`, `group_journal_entries` |
| `tcurx` | Decimal Places for Currencies | `Common` | `universal_journal_entry_line_items`, `group_journal_entries` |

## 4. Transformations & Design Decisions

This section details the critical engineering and design decisions behind the transformations.

### A. Granularity & Primary Keys

* **consolidation_versions:** Client (`client_mandt`), Consolidation Version (`version_rvers`), and Language Key (`language_key_langu`).
* **group_journal_entries:** Client (`client_rclnt`), Ledger (`ledger_rldnr`), Dimension (`dimension_rdimen`), Fiscal Year (`fiscal_year_ryear`), Document Number (`document_number_docnr`), and Line Item (`line_item_docln`).
* **universal_journal_entry_ledgers:** Client (`client_mandt`), Ledger (`ledger_rldnr`), and Language (`language_langu`).
* **universal_journal_entry_line_items:** Client (`client_mandt`), Ledger (`ledger_rldnr`), Company Code (`company_code_rbukrs`), Fiscal Year (`fiscal_year_gjahr`), Document Number (`accounting_document_number_belnr`), and Line Item (`ledger_g_l_line_item_docln`).

### B. Joins & Relationship Logic

* **consolidation_versions:** `tf200` is LEFT JOINed to `tf201` on Client (`mandt`) and Version (`rvers`) for localized version descriptions (defaulting missing language keys via `COALESCE(tf201.langu, '')` with incremental empty-sentinel cleanup when overridden to `incremental`), and LEFT JOINed to `fincs_ref_vers_r` on `mandt`, `ref_version` (`version`), and `rvers` (`versionelement`) for reference version group currencies.
* **group_journal_entries:** LEFT JOINed to `tcurx` three times (matching `rtcur`, `rhcur`, and `rkcur` currencies) to shift respective transaction, local, and group amount fields, LEFT JOINed to `date_dimension` (`budat`) to resolve posting dates, LEFT JOINed to `tf200` on `mandt` and `rvers` for N:1 version attributes, and LEFT JOINed to `fincs_ref_vers_r` on `mandt`, `ref_version`, and `rvers` for N:1 reference version group currencies. Language-keyed `tf201` descriptions are isolated in `consolidation_versions` to preserve strict 1:1 `acdocu` measure additivity.
* **universal_journal_entry_ledgers:** `finsc_ledger` is LEFT JOINed to `finsc_ledger_t` on Client (`mandt`) and Ledger (`rldnr`) to resolve localized descriptions (defaulting missing language keys via `COALESCE(finsc_ledger_t.langu, '')` with incremental empty-sentinel cleanup when overridden to `incremental`).
* **universal_journal_entry_line_items:** LEFT JOINed to `tcurx` to shift currency values for multiple transaction/local/group currency fields, and LEFT JOINed to `date_dimension` (`budat`) to resolve posting dates.
* *Note on text joins:* Joining `finsc_ledger` with `finsc_ledger_t` (or `tf200` with `tf201`) can multiply rows per language key if multiple languages are active. When enriching `group_journal_entries` with localized version descriptions from `consolidation_versions`, place the language filter inside the `LEFT JOIN ... ON` clause (never in `WHERE`) so lines with untranslated or missing version master records are preserved:

```sql
SELECT
  gje.*,
  cv.version_description_txt
FROM `<project>.<dataset>.group_journal_entries` AS gje
LEFT JOIN `<project>.<dataset>.consolidation_versions` AS cv
  ON gje.client_rclnt = cv.client_mandt
  AND gje.version_rvers = cv.version_rvers
  AND cv.language_key_langu = 'E'
```

### C. Incremental Load Strategy

*   **Supported Materialization Types:** `incremental` | `table` | `view`
*   **Incremental Logic:**
* **consolidation_versions:** Default materialization is `table` (full load). When overridden to `incremental`, delta filters apply using the `GREATEST` recordstamp comparison across `tf200`, `tf201`, and `fincs_ref_vers_r`, followed by post-merge sentinel cleanup.
* **group_journal_entries:** Unclustered by default; customers needing clustering on new deployments may configure `clusterDetails: { columns: [fiscal_year_ryear, document_number_docnr] }` in `tableSettings` (enabling custom clustering on an existing unclustered table requires dropping the table first or running `bq update --clustering_fields=...` **before** running the Dataform refresh, because BigQuery rejects changing clustering via `CREATE OR REPLACE TABLE` and governed `DELETE+INSERT` refreshes do not re-cluster existing tables). Delta filter applied using the `GREATEST` recordstamp comparison across `acdocu`, `tf200`, and `fincs_ref_vers_r`. Default assertions enable a non-blocking `unique_key` rule (`blocking: false`) on the 6-column `ACDOCU` grain.
* **universal_journal_entry_ledgers:** Default materialization is `table` (full load). When overridden to `incremental`, delta filters apply using the `GREATEST` recordstamp comparison across `finsc_ledger` and `finsc_ledger_t`, followed by post-merge sentinel cleanup.
* **universal_journal_entry_line_items:** Delta filter applied using `recordstamp` column on `acdoca`.

### D. ERP Source System Differences (ECC vs. S/4HANA)

* **consolidation_versions:** Tables `tf200`, `tf201`, and `fincs_ref_vers_r` are specific to S/4HANA group reporting consolidation.
* **group_journal_entries:** Table `acdocu` is specific to S/4HANA group reporting consolidation.
* **universal_journal_entry_ledgers:** Table `finsc_ledger` is specific to S/4HANA ledger architecture.
* **universal_journal_entry_line_items:** Table `acdoca` is specific to S/4HANA (Universal Journal architecture). ECC does not support this data product (ECC relies on split GL tables like `bseg`/`faglflexa`).
* **Field Selections:**
* **consolidation_versions:** Exposes `tf200` version configuration attributes, localized `tf201` version descriptions (`version_description_txt`), and `fincs_ref_vers_r` reference version group currencies.
* **group_journal_entries:** Retrieves consolidation keys (consolidation unit, group, version, chart of accounts), `tf200` and `fincs_ref_vers_r` version attributes, and financial figures with appropriate currency shifts.
* **universal_journal_entry_ledgers:** Selected fields cover ledger type classifications, extension properties, application owner references, and accounting principles.
* **universal_journal_entry_line_items:** Includes nearly all attributes from `acdoca` (with BigQuery-compatible naming like replacing `_dataaging` with `dataaging`), excluding freely defined currencies. Operating-concern-specific Profitability Analysis (CO-PA) characteristic columns (`acdoca.*_pa` fields generated into `APPEND_EEW_ACDOC_COPA` from the account-based CO-PA operating concerns of a given SAP system, e.g. `kmbrnd_pa`, `kmcatg_pa`, `kmkdgr_pa`, `kmland_pa`, `kmmakl_pa`, `kmvkbu_pa`, `beskz_pa`, `kmvtnr_pa`, `paph1_pa`, `paph2_pa`, `paph3_pa`, `vkbur_pa`) are excluded because they differ per system; the SAP-delivered placeholder `acdoc_copa_eew_dummy_pa` is kept. To add your own CO-PA characteristics, extend this product in a custom namespace (see the `extend_data_product` skill in `.agents/skills/extend_data_product` and the [Cortex Framework extensibility guide](https://docs.cloud.google.com/cortex/docs/extensibility-guide)); the SAP foundation `acdoca` table already passes through every physical `*_pa` column of your system.

### E. Field Conversions & Calculations

*   **Currency & Conversions:** Standardized using built-in currency shift logic for currencies with non-standard decimal formats (e.g. JPY, IDR).
*   **Field Selections:** Enriched with operational data and standard language text mappings where applicable.

## 5. Change Log

| Date | Type of change | Change details |
| :--- | :--- | :--- |
| 24.06.2026 | Release 7.0 | Release candidate validation completed. |
| 27.11.2026 | Release 7.1 | - Renamed 4 S/4HANA columns on `universal_journal_entry_line_items` (`business_transaction_type_bttype`, `account_assignment_type_accasty`, `partner_account_assignment_type_paccasty`, `custom_business_transaction_type_not_used_yet_cbttype`).<br>- Guarded nullable `language_langu` on `universal_journal_entry_ledgers` with `COALESCE(finsc_ledger_t.langu, '')` so untranslated ledgers emit `''` instead of `NULL` (update downstream `IS NULL` filters to `= ''`).<br>- Decoupled `tf201` multi-language consolidation version descriptions into the new `consolidation_versions` masterdata table (`tf200` + `tf201` + `fincs_ref_vers_r`), removed `language_key_langu` and `version_description_txt` from `group_journal_entries` so `group_journal_entries` keeps strictly the 6 `ACDOCU` `uniqueKeys` (preventing multi-language measure multiplication; historical 7.0 queries that omitted a `language_key_langu` filter multiplied amounts by the number of active `TF201` languages), added a non-blocking `unique_key` assertion on `group_journal_entries`, and migrated consumer enrichment to `LEFT JOIN ... consolidation_versions AS cv ON gje.client_rclnt = cv.client_mandt AND gje.version_rvers = cv.version_rvers AND cv.language_key_langu = '<lang>'`.<br>- Removed the 12 reference-system CO-PA characteristic columns from S/4HANA `universal_journal_entry_line_items` (`brand_kmbrnd_pa`, `business_field_kmcatg_pa`, `customer_group_kmkdgr_pa`, `country_key_kmland_pa`, `material_group_kmmakl_pa`, `sales_office_kmvkbu_pa`, `procurement_type_beskz_pa`, `sales_employee_kmvtnr_pa`, `product_hierarchy_level_1_paph1_pa`, `product_hierarchy_level_2_paph2_pa`, `prodhierarchy013_paph3_pa`, `sales_office_vkbur_pa`; sourced from `acdoca.*_pa`); they only exist on SAP systems whose operating concerns define these characteristics.<br>- **IMPORTANT (`universal_journal_entry_line_items`):** Existing 7.0.x deployments require a one-time targeted `--full-refresh` on `universal_journal_entry_line_items` (use `--vars='cortex_full_refresh=universal_journal_entry_line_items'` if `data.security` is enabled), or sequential `ALTER TABLE RENAME COLUMN` plus `ALTER TABLE ... DROP COLUMN IF EXISTS` for each of the 12 removed columns listed above (published BigQuery names) if raw history is archived. Incremental runs use `onSchemaChange: EXTEND`: without a refresh the removed `*_pa` columns stay on upgraded tables (stale values on existing rows, `NULL` on new rows), and with `data.security` enabled the run aborts with `Column removals are not allowed when onSchemaChange = 'EXTEND'`. If the table has row access policies, BigQuery rejects `RENAME COLUMN` while any row access policy exists on the table and rejects `DROP COLUMN` on columns referenced by a policy: drop the policies first (`DROP ALL ROW ACCESS POLICIES ON <table>`), run the `ALTER TABLE` statements, then re-run the Dataform workflow (recreates Cortex-managed row access policies) and `uv run cortex-apply-security`.<br>- **IMPORTANT (`group_journal_entries`):** Existing 7.0.x deployments require a one-time targeted full refresh via `dataform run` to drop `language_key_langu` and `version_description_txt` and deduplicate historical multi-language rows; see [Upgrading from 7.0.x](#upgrading-from-70x) below. |

### Upgrading from 7.0.x

Incremental runs of `group_journal_entries` compile with `onSchemaChange: 'EXTEND'`: without a one-time targeted full refresh, `language_key_langu` and `version_description_txt` remain on ungoverned upgraded tables (stale values on existing and updated rows, `NULL` on newly inserted rows), historical multi-language duplicates remain flagged by the non-blocking `unique_key` assertion (`blocking: false`), and `data.security`-governed runs abort with `Column removals are not allowed when onSchemaChange = 'EXTEND'`.

1. **Update downstream queries:** Join `consolidation_versions` with the language filter inside the `LEFT JOIN ... ON` clause (see §4.B).
2. **Clean up Column-Level Security (CLS) tags (when `data.security` is enabled):** Remove or update any CLS `columnTags` referencing `language_key_langu` or `version_description_txt` in `<config_path>` (`data.security.domainRules` for domain-level rules) and in custom `tableSettings` files (`tableSettings.security` for per-table overrides). An enabled `data.security.domainRules` `columnTags` rule matching only those two columns requires at least one enabled materialized table in scope retaining them (such as `consolidation_versions`), or `uv run cortex-build` fails domain-rule zero-match validation.
3. **Update or drop affected Row-Level Security (RLS) policies (when `data.security` is enabled):** For RLS rules referencing those two columns (in `data.security.domainRules` `mandatoryRowFilters` or per-table `tableSettings.security` `rowAccessPolicies`), either update the policy predicate in place while governance remains active on `<tableName>` (keeping an enabled `mandatoryRowFilter` with `applyIfColumnsExist` referencing those columns requires another enabled materialized table in scope retaining them, such as `consolidation_versions`, or `uv run cortex-build` fails domain-rule zero-match validation), or drop the obsolete policies in BigQuery before refreshing:
   - When **zero active RLS policies remain** on `<tableName>` (for example, deleting or disabling the sole per-table policy, or removing or leaving a domain-level `mandatoryRowFilter` with no other RLS policies attached), run ``DROP ALL ROW ACCESS POLICIES ON `<project>.<dataset>.<tableName>`;`` (this also clears the auto-granted `cortex_pipeline_sa_bypass` policy).
   - When **another active RLS policy stays attached** to `<tableName>` (for example, deleting one of multiple combined `data.security.domainRules` filters from YAML instead of setting `enabled: false`), run ``DROP ROW ACCESS POLICY IF EXISTS <policy_or_combined_domain_policy> ON `<project>.<dataset>.<tableName>`;``.
4. **Run a one-time targeted full refresh via `dataform run` (or Dataform workflow invocation config — do not pass these flags to `cortex-deploy`):**
   - Ungoverned deployments: `dataform run --actions <actionName> --full-refresh` (where `<actionName>` is the compiled Dataform action for `<tableName>`, defaulting to `group_journal_entries`).
   - Governed deployments (`data.security` enabled anywhere in `<config_path>`): pass **both** `--full-refresh` and `--vars='cortex_full_refresh=<tableName>'` (for example, `dataform run --actions <actionName> --full-refresh --vars='cortex_full_refresh=<tableName>'`).
5. **Re-apply security policies (when `data.security` is enabled):** Run `uv run cortex-apply-security`.

**Optional custom clustering note:** Both 7.0.x and 7.1 keep `group_journal_entries` unclustered by default, so a single-step full refresh completes cleanly. If you opt into custom `clusterDetails` on an existing unclustered table, drop the table first or run `bq update --clustering_fields=...` **before** running the Dataform refresh (running it after a governed `--vars='cortex_full_refresh=...'` refresh updates only table metadata without re-clustering existing rows, and running `--full-refresh` first on an ungoverned table fails on clustering specification mismatch).

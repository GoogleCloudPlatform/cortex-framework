# Financial Statement Structure & Versions Data Product

This data product includes information about SAP Financial Statement Structure Versions (FSVs) from the Financial Accounting (FI) module in the Finance domain in SAP S/4HANA or SAP ECC. It provides raw FSV structure items, multilingual item texts, G/L account interval assignments, and a pre-flattened leaf-to-root hierarchy table (`financial_statement_version_hierarchy_flattened`) with contra-account balance-side routing (`XSOLL`, `XHABN`, `BALIND`, `effective_balance_side`), group balance keys (`XVERD`), and compounded sign-inversion multipliers (`SIGN`, `cumulative_sign_multiplier`) for downstream Balance Sheet and Profit and Loss reporting.

## 1. Overview & Business Value

*   **Business Purpose:** Structures Balance Sheet and Profit and Loss (P&L) statement reporting hierarchies by extracting Financial Statement Version definitions (`FAGL_011PC`, `HRRP_DIRECTORY`, `HRRP_NODE`), multilingual item descriptions (`FAGL_011QT`, `HRRP_NODET`), and G/L account assignments (`FAGL_011ZC`, `SKA1`, `SKAT`), and flattening leaf G/L account assignments bottom-up across all ancestor FSV folders.
*   **Key Metrics & Use Cases:**
    *   **Flattened Financial Statement Hierarchy:** Maps each assigned G/L account from its leaf FSV statement item (`level = 0`, `is_leaf_node = TRUE`) up to the root hierarchy node (`is_leaf_node = FALSE`), preserving both bottom-up `level` (`0..N`) and top-down `hierarchy_level_stufe` (`1..N`).
    *   **Contra-Account & Group Balance Routing:** Preserves `leaf_financial_statement_item_ergsl`, `effective_balance_side` (`'S'` Debit, `'H'` Credit, `'B'` Both), and `group_balance_indicator_xverd` across every ancestor row so contra-switched bank/clearing accounts converging on a shared root node never collide and group balance switching (`XVERD = 'X'`) can be evaluated in a single pass.
    *   **Sign Reversal Compounding:** Normalizes SAP `FAGL_011PC.SIGN` (`'X'` checkbox in SAP DDIC or `'-'`) into `change_sign_indicator_sign` (`'-'` or `NULL`) for node-local display sign evaluation (`IF(change_sign_indicator_sign = '-', -1, 1)`) and compounds it across ancestor levels into `cumulative_sign_multiplier` (`+1` or `-1`).

## 2. Data Assets Catalog

This data product exposes the following BigQuery data assets:

| Data Asset | Description | Source Systems |
| :--- | :--- | :--- |
| `financial_statement_structure_items` | This view is based on SAP S/4HANA or SAP ECC Financial Accounting (FI) module in the Finance domain and provides hierarchical node items and structure layouts for Financial Statement Versions from SAP `FAGL_011PC` to automate balance sheet and P&L hierarchy generation. The data is captured at the granularity of Client (System), Financial Statement Version, and Node Id, ensuring a unique audit trail for every record. | `SAP ECC` / `SAP S/4HANA` |
| `financial_statement_structure_texts` | This view is based on SAP S/4HANA or SAP ECC Financial Accounting (FI) module in the Finance domain and provides language-dependent text descriptions for Financial Statement Items from SAP `FAGL_011QT` to support financial reporting hierarchies. The data is captured at the granularity of Client (System), Financial Statement Version, Language Key, Financial Statement Item, Text Type, and Line Number, ensuring a unique audit trail for every record. | `SAP ECC` / `SAP S/4HANA` |
| `financial_statement_version_assignments` | This view is based on SAP S/4HANA or SAP ECC Financial Accounting (FI) module in the Finance domain and maps and assigns Financial Statement Items to General Ledger (G/L) accounts from SAP `FAGL_011ZC`, verifying chart of accounts assignments and reporting node structures. The data is captured at the granularity of Client (System), Financial Statement Version, Financial Statement Item, Chart Of Accounts, and Gl Account From, ensuring a unique audit trail for every record. | `SAP ECC` / `SAP S/4HANA` |
| `financial_statement_version_hierarchy_flattened` | This table is based on SAP S/4HANA or SAP ECC Financial Accounting (FI) module in the Finance domain and provides a flattened Financial Statement Version (FSV) hierarchy mapping each General Ledger (G/L) account from leaf FSV items up to root hierarchy nodes with multilingual descriptions, contra-account balance-side indicators, group balance keys, and compounded sign-inversion multipliers. The data is captured at the granularity of Client (Mandant), Chart of Accounts, Financial Statement Version, Language Key, G/L Account Number, Leaf Financial Statement Item, Effective Balance Side, Hierarchy Node, and Parent Node, ensuring a unique audit trail for every record. | `SAP ECC` / `SAP S/4HANA` |

### Entity Relationship Diagram (ERD)

<!-- ERD_START -->
```mermaid
erDiagram
    fagl_011pc {
        string mandt PK
        string versn PK
        string id PK
    }
    fagl_011qt {
        string mandt PK
        string versn PK
        string spras PK
        string ergsl PK
        string txtyp PK
        string zeile PK
    }
    fagl_011zc {
        string mandt PK
        string versn PK
        string ergsl PK
        string ktopl PK
        string vonkt PK
    }
    hrrp_directory {
        string mandt PK
        string hryid PK
        string hryver PK
        date hryvalto PK
    }
    hrrp_node {
        string mandt PK
        string hryid PK
        string hryver PK
        string nodecls PK
        string hrynode PK
        string parnode PK
        date hryvalto PK
    }
    hrrp_nodet {
        string mandt PK
        string spras PK
        string hryid PK
        string hryver PK
        string nodecls PK
        string hrynode PK
        string parnode PK
        date hryvalto PK
    }
    ska1 {
        string mandt PK
        string ktopl PK
        string saknr PK
    }
    skat {
        string mandt PK
        string spras PK
        string ktopl PK
        string saknr PK
    }
    t002 {
        string spras PK
    }
    financial_statement_structure_items {
        string client_mandt PK
        string financial_statement_version_versn PK
        string node_id_id PK
    }
    financial_statement_structure_texts {
        string client_mandt PK
        string financial_statement_version_versn PK
        string language_key_spras PK
        string financial_statement_item_ergsl PK
        string text_type_txtyp PK
        string line_number_zeile PK
    }
    financial_statement_version_assignments {
        string client_mandt PK
        string financial_statement_version_versn PK
        string financial_statement_item_ergsl PK
        string chart_of_accounts_ktopl PK
        string gl_account_from_vonkt PK
    }
    financial_statement_version_hierarchy_flattened {
        string client_mandt PK
        string chart_of_accounts_ktopl PK
        string financial_statement_version_versn PK
        string language_key_spras PK
        string gl_account_number_saknr PK
        string leaf_financial_statement_item_ergsl PK
        string effective_balance_side PK
        string hierarchy_node PK
        string parent_node PK
    }

    fagl_011pc ||--|| financial_statement_structure_items : "mandt, versn, id"
    fagl_011qt ||--|| financial_statement_structure_texts : "mandt, versn, spras, ergsl, txtyp, zeile"
    fagl_011zc ||--|| financial_statement_version_assignments : "mandt, versn, ergsl, ktopl, vonkt"
    fagl_011pc ||--o{ financial_statement_version_hierarchy_flattened : "provides structure nodes and sign"
    fagl_011zc ||--o{ financial_statement_version_hierarchy_flattened : "expands account intervals and contra flags"
    fagl_011qt ||--o{ financial_statement_version_hierarchy_flattened : "provides FSV node texts"
    hrrp_directory ||--o{ financial_statement_version_hierarchy_flattened : "provides S/4 active hierarchy versions"
    hrrp_node ||--o{ financial_statement_version_hierarchy_flattened : "provides S/4 runtime hierarchy nodes"
    hrrp_nodet ||--o{ financial_statement_version_hierarchy_flattened : "provides S/4 runtime node texts"
    ska1 ||--o{ financial_statement_version_hierarchy_flattened : "expands G/L accounts in intervals"
    skat ||--o{ financial_statement_version_hierarchy_flattened : "provides G/L account descriptions"
    t002 ||--o{ financial_statement_version_hierarchy_flattened : "filters active reporting languages"
```
<!-- ERD_END -->

## 3. Data Foundation & Source Tables

To build these assets, the following source tables must be available in the data foundation layer:

| Source Table | Name / Description | System Source | Used by Asset(s) |
| :--- | :--- | :--- | :--- |
| `fagl_011pc` | Fin. Statement Version: Items in Financial Statement Version | `Common` | `financial_statement_structure_items`, `financial_statement_version_hierarchy_flattened` |
| `fagl_011qt` | Fin. Statement Structure: Text for Financial Statement Items | `Common` | `financial_statement_structure_texts`, `financial_statement_version_hierarchy_flattened` |
| `fagl_011zc` | Fin. Statement Version: Assignment of FS Items to G/L Accounts | `Common` | `financial_statement_version_assignments`, `financial_statement_version_hierarchy_flattened` |
| `hrrp_directory` | Hierarchy Directory | `S4-only` | `financial_statement_version_hierarchy_flattened` (S/4HANA) |
| `hrrp_node` | Hierarchy Node | `S4-only` | `financial_statement_version_hierarchy_flattened` (S/4HANA) |
| `hrrp_nodet` | Hierarchy Node Text | `S4-only` | `financial_statement_version_hierarchy_flattened` (S/4HANA) |
| `ska1` | G/L Account Master (Chart of Accounts) | `Common` | `financial_statement_version_hierarchy_flattened` |
| `skat` | G/L Account Master Record (Chart of Accounts: Description) | `Common` | `financial_statement_version_hierarchy_flattened` |
| `t002` | Language Keys | `Common` | `financial_statement_version_hierarchy_flattened` |

## 4. Transformations & Design Decisions

This section details the critical engineering and design decisions behind the transformations.

### A. Granularity & Primary Keys

*   **`financial_statement_structure_items`**: Granularity is `client_mandt`, `financial_statement_version_versn`, and `node_id_id`.
*   **`financial_statement_structure_texts`**: Granularity is `client_mandt`, `financial_statement_version_versn`, `language_key_spras`, `financial_statement_item_ergsl`, `text_type_txtyp`, and `line_number_zeile`.
*   **`financial_statement_version_assignments`**: Granularity is `client_mandt`, `financial_statement_version_versn`, `financial_statement_item_ergsl`, `chart_of_accounts_ktopl`, and `gl_account_from_vonkt`.
*   **`financial_statement_version_hierarchy_flattened`**: Granularity is one row per leaf G/L account assignment (`gl_account_number_saknr`, `leaf_financial_statement_item_ergsl`, `effective_balance_side`) and ancestor hierarchy step (`hierarchy_node`, `parent_node`) per language (`language_key_spras`). Composite 9-column `uniqueKeys`: `client_mandt`, `chart_of_accounts_ktopl`, `financial_statement_version_versn`, `language_key_spras`, `gl_account_number_saknr`, `leaf_financial_statement_item_ergsl`, `effective_balance_side`, `hierarchy_node`, and `parent_node`.
    *   *Rationale for `leaf_financial_statement_item_ergsl` and `effective_balance_side` in `uniqueKeys`*: When a contra-switched G/L account (for example, a bank clearing account) is assigned to both an Asset leaf item (`debit_balance_indicator_xsoll = 'X'`, `effective_balance_side = 'S'`) and a Liability leaf item (`credit_balance_indicator_xhabn = 'X'`, `effective_balance_side = 'H'`), both branches ascend and converge on the same root Balance Sheet folder. Retaining `leaf_financial_statement_item_ergsl` and `effective_balance_side` in `uniqueKeys` preserves both paths at shared ancestor nodes and enables single-pass `group_balance_indicator_xverd = 'X'` group balance evaluation across all hierarchy levels.

### B. Joins & Relationship Logic

*   **`financial_statement_structure_items`, `financial_statement_structure_texts`, `financial_statement_version_assignments`**: Direct 1:1 projections of `fagl_011pc`, `fagl_011qt`, and `fagl_011zc`.
*   **`financial_statement_version_hierarchy_flattened`**:
    *   **Cross-SAP `ALPHA` Padding Helper (`includes/alpha.js`) & Self-Contained Version Definitions**: Uses the shared `includes/alpha.js` helper (`normalizeAlpha10` for 10-character `CONVERSION_EXIT_ALPHA_INPUT` account padding across SAP account numbers and hierarchy leaf values), while `definitions/ecc/financial_statement_version_hierarchy_flattened.js` and `definitions/s4/financial_statement_version_hierarchy_flattened.js` are self-contained Dataform definitions that directly own their `uniqueKeys`, `tableConfig.filters` resolution, version-tailored CTE pipelines (`OB58` in ECC; `HRRP_DIRECTORY`/`HRRP_NODE` + `OB58` fallback in S/4HANA), bottom-up `WITH RECURSIVE` hierarchy traversal (`resolved_leaf_nodes`, `hierarchy`, `hierarchy_with_roots`), text enrichment `LEFT JOIN`s, and final 29-column `SELECT` projection.
    *   **Surrogate Key Graph Traversal & Explicit Root Detection (`is_root`)**: Separates internal surrogate node identifiers (`fagl_011pc.id` / `parent` in `OB58` and `hrrp_node.hrynode` / `parnode` in S/4HANA) from external financial statement item codes (`ergsl` and `nodevalue`). Parent-child resolution and recursive `WITH RECURSIVE` traversal join strictly on internal node IDs (`raw_parent` to `raw_id` and `parent_raw_id` to `raw_id`), while tracking an explicit `is_root` flag from the source root marker so orphaned non-root subtrees terminate recursion cleanly without being promoted to root nodes (`node_type_nodetype = 'R'`).
    *   **Bottom-Up `WITH RECURSIVE` Traversal**: Starts at each leaf G/L account assignment (`level = 0`, `is_leaf_node = TRUE`, `hierarchy_node = leaf_financial_statement_item_ergsl`) and walks up `parent_raw_id = raw_id` to the root (`level = child.level + 1`, `is_leaf_node = FALSE`, bounded by `level < 25` and `visited_raw_ids` / `visited_nodes` cycle prevention), matching `cost_center_hierarchy_flattened` and `profit_center_hierarchy_flattened` while also projecting top-down `hierarchy_level_stufe` (`1..N`).
    *   **Multilingual Text Deduplication (`fagl_011qt`, `hrrp_nodet`, `skat`)**: Cross-joins active languages from `t002` (`includes/language.js`, configured via `filters.languages`), deduplicates `fagl_011qt` (`NULLIF(TRIM(txt45), '')`) to 1 row per `(mandt, versn, spras, ergsl)` using `ROW_NUMBER()` prioritizing non-blank `txt45`, `filters.fsv_text_type` (default `"K"`), `zeile ASC`, and `recordstamp DESC`, deduplicates `hrrp_nodet` per `(mandt, spras, hryid, hryver, hrynode)` prioritizing non-blank `nodetxt` and empty `nodecls` before validity dates and `recordstamp`, and left-joins `skat` (`COALESCE(txt50, txt20)`) on `(mandt, ktopl, saknr, spras)`.

### C. Incremental Load Strategy

*   **Supported Materialization Types:** `view` | `table` | `incremental`
*   **Materialization Design:**
    *   **Source-Aligned Wrapper Assets (`financial_statement_structure_items`, `financial_statement_structure_texts`, `financial_statement_version_assignments`)**: Configured as `materializationType: incremental` by default in `table_settings.default.yaml` (using `recordstamp` delta filtering).
    *   **Flattened Hierarchy (`financial_statement_version_hierarchy_flattened`)**: Configured as `materializationType: table` clustered by `client_mandt`, `chart_of_accounts_ktopl`, and `financial_statement_version_versn`. Because moving a single parent-child pointer or `SIGN` flag in an FSV cascades across all descendant paths and `cumulative_sign_multiplier` values, rebuilding the small master-data hierarchy table from scratch guarantees path and sign consistency.

### D. ERP Source System Differences (ECC vs. S/4HANA)

*   **ECC (`definitions/ecc/financial_statement_version_hierarchy_flattened.js`)**: Resolves FSV trees from `fagl_011pc`, expands account intervals `[vonkt, biskt]` in `fagl_011zc` against `ska1`, resolves branch-specific `hierarchy_name_text` per top-level root (`is_root = TRUE`, e.g., `'BS'` vs. `'PL'`), and enriches texts from `fagl_011qt` and `skat`. Projects `'FSVN'` as `hierarchy_type_hrytyp`, `'000'` as `hierarchy_version_hryver`, and `1900-01-01` / `9999-12-31` as validity dates so the 29-column schema is 100% identical to S/4HANA.
*   **S/4HANA (`definitions/s4/financial_statement_version_hierarchy_flattened.js`)**:
    *   Supports `filters.hierarchy_source_mode` (`"auto"`, `"hrrp"`, `"ob58"`, default `"auto"`) and `filters.hierarchy_types` (default `["FSVN", "0109"]`).
    *   In `"auto"` mode, extracts active runtime hierarchies from `hrrp_directory` + `hrrp_node` (`hryvalto = DATE '9999-12-31'`, ordering `hryver` numerically first via `COALESCE(SAFE_CAST(TRIM(hryver) AS INT64), -1) DESC` with string tie-breaking and verifying via `EXISTS` that the directory entry has at least one leaf account node (`nodetype = 'L'`) or one parented structural child (`nodetype IN ('N', 'O', 'M', 'K', 'A')` with a non-blank `parnode`), so header- or root-only `HRRP` replications do not suppress fallback), enriched via `LEFT JOIN` to `fagl_011pc` (`SIGN`) and `fagl_011zc` (`XVERD`, `XSOLL`, `XHABN`), and **automatically falls back to classic `OB58` (`fagl_011pc` + `fagl_011zc` + `fagl_011qt`)** for any `(mandt, versn)` without an active `hrrp_node`-backed directory entry.
    *   Excludes `hrrp_node` closure shortcut rows (`nodetype = 'D'`), retains all structural FSV parent node types (`nodetype IN ('R', 'N', 'O', 'M', 'K', 'A')`), projects clean FSV item keys (`COALESCE(NULLIF(TRIM(nodevalue), ''), TRIM(hrynode))`) as `hierarchy_node` and `parent_node` while joining `hrrp_nodet` on raw `hrynode`, prioritizes branch-level root descriptions (`COALESCE(root_nodet.nodetxt, root_qt.txt45, dir_nodet.nodetxt, h.versn)`) for `hierarchy_name_text`, extracts leaf G/L accounts from `nodetype = 'L'` via 10-character `ALPHA`-padded `nodevalue`, and anchors `level = 0` at the leaf FSV statement item (`leaf_acct.parnode`).

### E. Field Conversions & Calculations

*   **10-Character `CONVERSION_EXIT_ALPHA_INPUT` Account Padding (`normalizeAlpha10`)**: Applies `CASE WHEN REGEXP_CONTAINS(TRIM(col), r'^[0-9]+$') THEN LPAD(TRIM(col), 10, '0') ELSE TRIM(col) END` to `ska1.saknr`, `skat.saknr`, `fagl_011zc.vonkt`, `fagl_011zc.biskt`, and `hrrp_node.nodevalue` before evaluating `BETWEEN` ranges or joining texts.
*   **Path-Level `00NOTASSGND` Unassigned Subtree Pruning**: Controlled via `filters.include_unassigned` (default `false`). Retains unassigned nodes during structural resolution and recursive traversal so multi-level subtrees and zero-prefixed S/4HANA unassigned nodes (`000NOTASSGND`) trace their full ancestry, then computes `path_has_unassigned` across each leaf-to-root path in `hierarchy_with_roots` and prunes the entire unassigned path in the final `SELECT` `WHERE` clause unless `include_unassigned` is enabled.
*   **`effective_balance_side`, `change_sign_indicator_sign` & `cumulative_sign_multiplier`**: Normalizes `balance_indicator_balind`, `debit_balance_indicator_xsoll`, and `credit_balance_indicator_xhabn` into non-null `effective_balance_side` (`'S'`, `'H'`, or `'B'`). Normalizes `fagl_011pc.sign` (`'X'` checkbox in SAP DDIC or `'-'`) to `'-'` in `change_sign_indicator_sign` and compounds `change_sign_indicator_sign = '-'` bottom-up into `cumulative_sign_multiplier` (`+1` or `-1` path product of `SIGN` flags). Consumers requiring node-local `RFBILA00` / `S_ALR_87012284` display sign semantics at a given node should evaluate `IF(change_sign_indicator_sign = '-', -1, 1)` directly on that node rather than summing `cumulative_sign_multiplier` across sibling subtrees.

## 5. Change Log

| Date | Type of change | Change details |
| :--- | :--- | :--- |
| 30.10.2026 | Feature | Added the `financial_statement_version_hierarchy_flattened` table across SAP ECC and SAP S/4HANA. |
| 24.06.2026 | Release | Release candidate validation completed. |

# Product Hierarchies Data Product

This data product includes information about SAP product hierarchies from the Sales and Distribution (SD), Materials Management (MM) module in the Sales, Supply Chain domain in SAP S/4HANA or SAP ECC. This data product provides master data and a flattened view of the product hierarchies configured in SAP.

---

## 1. Overview & Business Value

*   **Business Purpose:** Product hierarchies in SAP are used to classify materials into a hierarchical structure for sales, marketing, and analysis. This data product makes it easy to:
    1.  Retrieve hierarchy nodes with their text descriptions in multiple languages.
    2.  Slice and dice transactional data (e.g., Sales, Deliveries, Billing) using a flattened 6-level hierarchy view.
*   **Key Metrics & Use Cases:**
    *   **Master Data Auditing:** Verification of product hierarchy structures and descriptions.
    *   **Sales and Margin Analysis:** Slicing and dicing sales revenue, volumes, and margins by different levels of the product hierarchy.
    *   **Inventory Reporting:** Analyzing stock levels and movements grouped by product hierarchy levels.

---

## 2. Data Assets Catalog

This data product exposes the following BigQuery data assets:

| Data Asset | Description | Source Systems |
| :--- | :--- | :--- |
| `product_hierarchies` | This view is based on SAP S/4HANA or SAP ECC Sales and Distribution (SD), Materials Management (MM) module in the Sales, Supply Chain domain and provides Master data for product hierarchies, including node codes, levels, and descriptions. The data is captured at the granularity of Client (System), Language Key, and Product Hierarchy, ensuring a unique audit trail for every record. | `SAP ECC` / `SAP S/4HANA` |
| `flattened_product_hierarchies` | This view is based on SAP S/4HANA or SAP ECC Sales and Distribution (SD), Materials Management (MM) module in the Sales, Supply Chain domain and provides Flattened representation of the product hierarchy up to 6 levels, showing codes and descriptions for each level. The data is captured at the granularity of Client (System), Language Key, Product Hierarchy L1 Prodh1, Product Hierarchy L2 Prodh2, Product Hierarchy L3 Prodh3, Product Hierarchy L4 Prodh4, Product Hierarchy L5 Prodh5, and Product Hierarchy L6 Prodh6, ensuring a unique audit trail for every record. | `SAP ECC` / `SAP S/4HANA` |

### Entity Relationship Diagram (ERD)

```mermaid
erDiagram
    t179 ||--o{ T179T : "Texts (1:N on MANDT, PRODH)"
    t179 {
        string mandt PK
        string prodh PK
        string stufe
    }
    t179t {
        string mandt PK
        string spras PK
        string prodh PK
        string vtext
    }
    product_hierarchies {
        string client_mandt PK
        string language_key_spras PK
        string product_hierarchy_prodh PK
        string level_number_stufe
        string description_vtext
    }
    flattened_product_hierarchies {
        string client_mandt PK
        string language_key_spras PK
        string product_hierarchy_l1_prodh1 PK
        string description_l1_vtext
        string product_hierarchy_l2_prodh2 PK
        string description_l2_vtext
        string product_hierarchy_l3_prodh3 PK
        string description_l3_vtext
        string product_hierarchy_l4_prodh4 PK
        string description_l4_vtext
        string product_hierarchy_l5_prodh5 PK
        string description_l5_vtext
        string product_hierarchy_l6_prodh6 PK
        string description_l6_vtext
    }
```

---

## 3. Data Foundation & Source Tables

To build these assets, the following source tables must be available in the data foundation layer:

| Source Table | Name / Description | System Source | Used by Asset(s) |
| :--- | :--- | :--- | :--- |
| `t179` | Materials: Product Hierarchies | `Common` | `product_hierarchies`, `flattened_product_hierarchies` |
| `t179t` | Materials: Product Hierarchies: Texts | `Common` | `product_hierarchies`, `flattened_product_hierarchies` |

---

## 4. Transformations & Design Decisions

This section details the critical engineering and design decisions behind the transformations.

### A. Granularity & Primary Keys

*   **`product_hierarchies`**: The grain of this asset is one row per Client, Language, and Product Hierarchy Node. Row uniqueness is strictly enforced on `client_mandt`, `language_key_spras`, and `product_hierarchy_prodh`.
*   **`flattened_product_hierarchies`**: Full-refresh `table` asset at the grain of one row per Client, Language, and complete hierarchy path (levels 1-6). Row uniqueness is strictly enforced on `client_mandt`, `language_key_spras`, and all level code fields (`product_hierarchy_l1_prodh1` through `product_hierarchy_l6_prodh6`).

### B. Joins & Relationship Logic

*   **`product_hierarchies`**:
    *   Joined `t179` with `t179t` on `mandt` and `prodh` using an `INNER JOIN`.
    *   *Rationale:* A node must have a text description to be meaningful in this master data view.
*   **`flattened_product_hierarchies`**:
    *   **Why 6 Levels?** Standard SAP product hierarchies typically use a 3-level structure (5/5/8 character split). However, SAP allows customizing the structure (defined via the `PRODHS` ABAP Data Dictionary (DDIC) structure) to support up to 9 levels (totaling 18 characters). Typical SAP systems have **6 levels**.
    *   **What happens when there are fewer levels?** By default (zero-config), the flattener anchors each node (`stufe = '2'` to `'6'`) to its immediate longest-prefix parent (`parent_prodh`) at `level - 1` (`LENGTH(parent.prodh) < LENGTH(child.prodh)` and `STARTS_WITH(child.prodh, parent.prodh)`, ranked by longest strict prefix match `LENGTH(parent.prodh) DESC`), then performs progressive `LEFT JOIN`s from Level 1 (`h1`) through Level 6 (`h6`) on `client_mandt` and `parent_prodh = parent.product_hierarchy_l{k-1}_prodh{k-1}`. Anchoring to `parent_prodh` prevents variable-length or space-padded sibling codes at the same level from fanning out joins or hiding standalone leaf nodes.
        *Optional exact `PRODHS` positional anchoring:* To prevent transient orphan adoption onto a shorter non-parent ancestor when a true parent row is absent during replication lag (and to skip the self-join + window ranking), set `filters.prodhs_cumulative_lengths` in custom `table_settings.yaml` (or `inlineTableSettings`) to the strictly increasing cumulative character offsets of your SAP DDIC `PRODHS` structure (`2` to `9` integers, each `<= 18`; for example `[5, 10, 18]` for standard `5/5/8`, or `[1, 3, 5, 6, 8, 10]` for `1/2/2/1/2/2`). When configured, each level `k` (`2..6`, up to the configured depth) computes `parent_prodh = RTRIM(SUBSTR(prodh, 1, L_{k-1}), ' ')` (requiring a non-blank character past offset `L_{k-1}`) and matches it against `RTRIM` of the level `k - 1` node's `prodh`. **Note:** Levels beyond the configured list length (or beyond level `6`) are excluded, and specifying offsets that do not match the system's `PRODHS` structure silently drops non-matching deeper nodes. Example override under `s4:` (or `ecc:`):

        ```yaml
        flattened_product_hierarchies:
          filters:
            prodhs_cumulative_lengths: [5, 10, 18]
        ```
        If a system only uses fewer levels (e.g., the standard 3 levels), the CTEs for levels 4, 5, and 6 will return no rows. Because we use `LEFT JOIN`, the description columns for these unpopulated deeper levels (`description_l4_vtext`, `description_l5_vtext`, `description_l6_vtext`) remain `NULL`, while the primary key columns (`product_hierarchy_l2_prodh2` through `product_hierarchy_l6_prodh6`) default to `''` in the outer `SELECT` via `COALESCE(..., '')` without affecting parent-anchored joins or filtering out valid shallower hierarchy paths.
    *   **Structure vs. Texts:** The hierarchy paths are built from the language-independent `t179` alone (single `t179_nodes` scan, `t179_parent_ranked` longest-prefix anchoring, and level CTEs `h1` through `h6` joined on `client_mandt` and `parent_prodh`), matching the SAP Virtual Data Model (VDM), where `I_ProductHierarchyNode` selects from `T179` only and has an optional `[0..*]` text association to `T179T`.
    *   **Text Joins:** Each structural path is published once per language maintained in `t179t` for the client (`languages` CTE, `INNER JOIN`). A client therefore needs at least one `t179t` row before its paths are published. The description of every level is resolved with a `LEFT JOIN` to `t179t` on `mandt`, `spras`, and `prodh`, so all descriptions in a row are in the same language and a missing translation of one node (for example, an intermediate level that is only maintained in English) leaves only that `description_lN_vtext` `NULL` instead of truncating the path. Hierarchy nodes without any text in a language are still published in that language.

### C. Incremental Load Strategy

*   **Supported Materialization Types:**
    *   **`product_hierarchies`**: `incremental` (default), `table`, `view`
    *   **`flattened_product_hierarchies`**: `table` (default), `view` (`incremental` is rejected at Dataform compilation to prevent stale re-anchored edges, shallow stubs, or deleted `V/76` nodes from accumulating in a `MERGE` target)
*   **Incremental Logic:**
    *   **`product_hierarchies`**: Uses `incremental` materialization with delta updates performed using `GREATEST` of the `recordstamp` from both `t179` and `t179t` (`EXTEND` on schema change). Physical deletions in SAP (`V/76`) require a `--full-refresh` for this incremental asset.
    *   **`flattened_product_hierarchies`**:
        *   **Design Decision: Table Materialization**: Uses `table` materialization (rebuilt from scratch on each run), matching `cost_center_hierarchy_flattened` and `profit_center_hierarchy_flattened`.
        *   *Rationale*: `t179` is small master data and the longest-prefix parent resolution (`t179_nodes` / `t179_parent_ranked`) already scans the full hierarchy to resolve parent-child edges. Rebuilding the table avoids multiple incremental target scans and ordered `DELETE` post-operations, automatically reflects parent re-anchoring and physical SAP `V/76` deletions without manual `--full-refresh`, and keeps shallow-path transitions consistent.
        *   *Upgrade Note (7.0 -> 7.1)*: Deployments inheriting the default `table_settings.default.yaml` switch cleanly to `table` on the next run. Deployments with a custom `table_settings.yaml` that explicitly pins `flattened_product_hierarchies` to `materializationType: incremental` must remove that override (or set `table`/`view`) before compiling.

### D. ERP Source System Differences (ECC vs. S/4HANA)

*   **`product_hierarchies` and `flattened_product_hierarchies`**:
    *   *Comparison:* There are no schema or logic differences for these tables between ECC and S/4HANA. The data product is version-agnostic and resolves the source dataset dynamically.

### E. Field Conversions & Calculations

*   No decimal shifts or complex field conversions are required. Fields are mapped directly from `t179` and `t179t`.

---

## 5. Change Log

| Date | Type of change | Change details |
| :--- | :--- | :--- |
| 26.06.2026 | Feature | Initial creation of the `product_hierarchies` and `flattened_product_hierarchies` assets with support for up to 6 levels and multilingual descriptions. |
| 17.11.2026 | Bug Fix | Guarded nullable `LEFT JOIN` unique keys (`product_hierarchy_l2_prodh2` through `product_hierarchy_l6_prodh6`) in `flattened_product_hierarchies` outer projection with `COALESCE(..., '')` and added incremental shallower-stub cleanup; existing incremental deployments should run a one-time `--full-refresh` to purge legacy NULL-key rows. |
| 18.11.2026 | Bug Fix | `flattened_product_hierarchies` builds the hierarchy paths from `t179` only and `LEFT JOIN`s `t179t` per level and language, so missing intermediate translations no longer truncate paths. Existing incremental deployments should run a one-time `--full-refresh` to remove previously truncated rows. |
| 11.12.2026 | Bug Fix | Anchored each `t179` child node (`stufe = '2'..'6'`) to its immediate parent (`parent_prodh`) at `level - 1` before progressive `LEFT JOIN`s (zero-config longest-prefix by default, or exact positional `PRODHS` offset anchoring via optional `filters.prodhs_cumulative_lengths`), preventing variable-length sibling codes from fanning out paths or hiding standalone leaves, and switched `flattened_product_hierarchies` default `materializationType` to `table` (matching `cost_center_hierarchy_flattened` and `profit_center_hierarchy_flattened`) so parent re-anchoring, shallow-path transitions, and SAP `V/76` deletions rebuild cleanly on every run. **Upgrade note:** deployments with a custom 7.0 `table_settings.yaml` explicitly pinning `flattened_product_hierarchies` to `materializationType: incremental` must remove that override (incremental compilation now fails closed). |

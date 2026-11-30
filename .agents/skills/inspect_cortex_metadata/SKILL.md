---
name: inspect_cortex_metadata
description: Looks up columns, types, keys and descriptions of source, foundation and product tables (SAP incl. DDIC definitions, Salesforce, BigLake BDC, custom) with the cortex-metadata CLI, searches fields, and fetches, lists or clears the metadata cache. Use when you need a table's columns, keys or SAP field semantics (ABAP types, texts, check tables, foreign keys, domain values), need to refresh the cache after a change, or want to find where a field exists.
---

# Inspect Cortex Metadata

## Overview
This skill provides automated workflows for interacting with the Cortex Metadata engine (`cortex-metadata` CLI). It enables extracting table schemas from BigQuery, querying cached column definitions, searching schemas, tracing DAG lineage, and drawing ER diagrams.

---

## Step 0: Check for Custom Organizational Overrides (MANDATORY)

Read every file in `.agents/skills/inspect_cortex_metadata/custom/` except `.keep` and apply it (instruction files are merged into this workflow; custom scripts are used as they specify). **Custom instructions and scripts take precedence** over this skill. If the folder only holds `.keep`, continue with the steps below. See *Skill Customization & Extensibility* in `AGENTS.md`.

---

## Command Reference & Workflows

### 1. Displaying Table Schema Details by Architecture Layer (Primary Workflow)
Display column names, types, descriptions, and primary keys. Always use the named flags `--module-id <module_id> --table <table_name>` (the CLI also accepts positional arguments and `-m` / `-t`, but skills use the flags only). The cached schema is the column contract; see *Source Metadata: Authority Order* in `AGENTS.md`.

> [!NOTE]
> Module IDs in the examples below (`erp`, `sap_bdc_catalog`, `sap_customers`, `sales_orders`, `sap_raw`) are illustrations. Always use the `moduleId`s from `<config_path>`.

> [!TIP]
> **Automatic On-Demand Fetching:** You do not need to pre-fetch schemas beforehand. By default, `cortex-metadata show` inspects the local cache; if the requested table or module is not cached, it automatically fetches and caches metadata directly from the source system and displays it immediately.
>
> To bypass auto-fetch and fail fast if not in cache, pass `--no-auto-fetch` (or `--no-fetch`).

- **Output size:** Default to `--format markdown` (compact; includes the SAP DDIC section). Use `--format yaml` only when you need per-field labels or nested RECORD subfields. For a wide SAP table, markdown (columns plus data element, domain, ABAP type, check table, domain values and DDIC foreign keys) is about a third of the size of `yaml`.
- **Look up each table once, then read the cache file:** the first look at a table uses `show --format markdown`. The cache already keeps one YAML file per table at `.cortex/cache/<raw|foundations|products|catalogs>/<module_id>/<table>.yaml` (lowercase names; `cortex-metadata list` prints the cache directory, which `--cache-dir` can move). For later lookups, `grep` or read that file instead of running `show` again or saving extra copies; it survives context compaction:
  ```bash
  grep -n -i -A3 "kunnr" .cortex/cache/foundations/erp/vbak.yaml
  ```
  Never run a separate `fetch` for a table that is already cached; fetch again only when its source changed (e.g. after editing a product). `uv run cortex-metadata list --config <config_path> --module-id <module_id> --table <table>` shows whether it is cached without fetching, and `show --no-auto-fetch` fails instead of fetching.
- **Product table names:** products are cached under their published table name: `tableName` from the table settings when set, otherwise the definition file stem.
- **Nested columns:** `STRUCT` / `ARRAY<STRUCT>` product columns are cached as `RECORD` columns with their subfields (and subfield descriptions from the nested `fields:` of the annotation file) under `fields`. Use `--format yaml` or `json` to see the subfields; `markdown` lists only top-level columns.

```bash
# 1. Conformed Foundation Layer (for source-aligned products)
uv run cortex-metadata show --config <config_path> --module-id erp --table VBAK --format markdown
uv run cortex-metadata show --config <config_path> --module-id erp --table ACDOCA --format markdown

# 2. Lakehouse / Delta Sharing Catalogs (for catalog data products)
uv run cortex-metadata show --config <config_path> --module-id sap_bdc_catalog --table customer --format markdown

# 3. Upstream Data Products (for consumption products & marts)
uv run cortex-metadata show --config <config_path> --module-id sap_customers --table customers --format markdown

# 4. Bypass auto-fetch (fail fast if not cached)
uv run cortex-metadata show --config <config_path> --module-id erp --table VBAK --no-auto-fetch

# 5. Details only: per-field labels or nested RECORD subfields
uv run cortex-metadata show --config <config_path> --module-id sap_customers --table customers --format yaml
```

### 2. Listing Cached Schemas
List all cached tables and datasets:
```bash
# List all cached modules
uv run cortex-metadata list --config <config_path>

# Filter by category or module
uv run cortex-metadata list --config <config_path> --category foundations
uv run cortex-metadata list --config <config_path> --category products
uv run cortex-metadata list --config <config_path> --category catalogs
uv run cortex-metadata list --config <config_path> --module-id erp
```

### 3. Bulk Fetching Metadata to Local Cache (Optional Offline Utility)
> [!NOTE]
> Bulk fetching all modules via `fetch --config <config_path>` is an optional utility for bulk offline cache warming. It is **not recommended** for regular development or single data product workflows, as `cortex-metadata show` fetches required schemas on-demand automatically.

```bash
# Optional: Bulk fetch all configured modules in <config_path>
uv run cortex-metadata fetch --config <config_path>

# Fetch specific module or table using explicit flags
uv run cortex-metadata fetch --module-id erp --table VBAK --config <config_path>
uv run cortex-metadata fetch --module-id sap_bdc_catalog --config <config_path>

# Filter by category
uv run cortex-metadata fetch --category foundations --config <config_path>
uv run cortex-metadata fetch --category products --config <config_path>
```

### 3b. SAP DDIC Enrichment (raw SAP tables)
When a raw table of the SAP foundation's data source (`dataSourceId`) is fetched, directly or through a foundation fetch, the CLI also reads the replicated SAP DDIC tables in that raw dataset and stores the SAP definition in the cache: `tableProperties.sap` (SAP name, table class) and `columns[].sap` (ABAP type, length, data element, domain, check table, conversion exit, labels, domain values). Keys and descriptions from DDIC are used only when BigQuery has none. Foundation tables inherit the descriptions and keys (a `source.keys` override in the foundation's table settings replaces the DDIC keys; see the reference). Details, the list of DDIC tables and the cached fields: [references/sap_ddic.md](references/sap_ddic.md).

```bash
uv run cortex-metadata fetch --config <config_path> --module-id <sap_data_source_id> --table <raw_table> --strict
```

- `--strict` (single raw SAP table): exits non-zero if `DD03L` is missing or the table is in neither BigQuery nor DDIC. Module, foundation and product fetches never fail because of DDIC; they print `[WARN]`/`[ERROR]` lines instead.
- A table found only in DDIC is cached as `tableType: DDIC_ONLY` (`sourceType: sap_ddic`) with a `[WARN]`.
- Missing optional DDIC tables give one `[WARN]` naming the lost metadata.
- `--no-ddic` skips the DDIC lookup (BigQuery schema only).

### 4. Searching Schemas & Columns
Search across all cached tables and descriptions for a business term:
```bash
# Full text search across all modules
uv run cortex-metadata search --config <config_path> "customer" --format markdown

# Search columns within conformed foundation layer
uv run cortex-metadata search --config <config_path> "amount" --module-id erp --columns-only --format markdown

# Search table names and descriptions across catalogs
uv run cortex-metadata search --config <config_path> "supplier" --module-id sap_bdc_catalog --tables-only --format yaml
```
Column search also matches nested `RECORD` subfields and reports them by their dotted path (e.g. `case_comments.comment_body`).

### 5. Lineage & Dependency Tracing
Trace table-level DAGs and column-level transformations:
```bash
# Generate Mermaid flowchart for a data product
uv run cortex-metadata lineage --config <config_path> --module-id sales_orders --format mermaid

# Trace specific column upstream lineage (tree format)
uv run cortex-metadata lineage --config <config_path> --module-id sales_orders --table sales_orders --column net_amount --format tree

# Trace column lineage in JSON format
uv run cortex-metadata lineage --config <config_path> --module-id sales_orders --column net_amount --format json
```

### 5b. ER Diagrams (relationships, keys, grain)
`lineage` answers *where does this data come from* (provenance). `erd` answers *how are the tables related* (keys, joins, cardinality, grain). Both read only the local cache.
```bash
# ER diagram of one product table or of all tables of a product module (Mermaid erDiagram)
uv run cortex-metadata erd --config <config_path> --module-id sales_orders
uv run cortex-metadata erd --config <config_path> --module-id sales_orders --table sales_orders --format markdown   # diagram + relationship table
uv run cortex-metadata erd --config <config_path> --module-id sales_orders --format json                    # machine-readable, incl. warnings
uv run cortex-metadata erd --config <config_path> --module-id sales_orders --format dot --output docs/sales_orders.dot

# Foundation / raw / catalog tables: relationships = joins used by the cached data products
uv run cortex-metadata erd --config <config_path> --module-id erp --tables vbak,vbap,kna1

```
- Refresh a product after editing it (`cortex-metadata fetch --config <config_path> --module-id <module_id>`); `erd` only fetches when the target is missing, and `--no-auto-fetch` disables that.
- `--all-columns` shows every column (default: key and join columns).
- `warnings`: possible fan-out joins not covered by the product grain, tables missing from the cache. `notes`: informational.

### 6. Invalidation & Cache Clearing
Clear cached schema files:
```bash
# Clear all cached schemas
uv run cortex-metadata clear --config <config_path>

# Clear specific module cache
uv run cortex-metadata clear --config <config_path> --module-id sap_raw

# Clear specific table cache
uv run cortex-metadata clear --config <config_path> --module-id sap_raw --table VBAK
```


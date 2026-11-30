# Foundation Source Reference: SAP (S/4HANA & ECC)

## Overview
SAP Foundation modules (`cortex.sap.foundations.sap`) provide conformed, deduplicated ingestion of physical SAP ERP tables into Google Cloud BigQuery. Tables in the SAP Foundation are managed via table settings configuration and schema annotations, and automatically rendered into Dataform `.js` operational merge/CDC actions (`publisher.operate()`) by `SapDataFoundationBuilder`.

---

## 1. Schema & DDIC Discovery
Before adding an SAP table to the foundation, discover its raw presence, primary keys, and field descriptions:
* **Verify Raw Presence and Inspect DDIC Metadata:** (`<sap_data_source_id>` is the SAP foundation's `dataSourceId` in `<config_path>`)
  ```bash
  uv run cortex-metadata fetch --config <config_path> --module-id <sap_data_source_id> --table <raw_table> --strict
  uv run cortex-metadata show --config <config_path> --module-id <sap_data_source_id> --table <raw_table> --format yaml
  ```
  - **Raw Presence:** `tableProperties.tableType: DDIC_ONLY` means the table exists in SAP but is not replicated to the raw dataset yet.
  - **Primary Keys:** `tableProperties.primaryKeys` (DDIC key fields in field order, always including `MANDT` / `RCLNT`).
  - **Field Descriptions:** `columns[].description` (DDIC texts, English first) for the annotation file.
  - **Table Classification:** Determine if the table is master data, transactional, configuration/text, or multi-ledger accounting.

---

## 2. Table Settings Configuration
SAP foundation tables are registered under the active SAP version (`s4:` or `ecc:`):

```yaml
s4:
  - source:
      tableName: proj                 # Physical table name in raw BigQuery dataset
      sapTableName: proj              # Optional: Canonical SAP table name in DD03L & annotations (defaults to tableName)
    target:
      tableName: proj                 # Optional: Defaults to sapTableName or tableName
      bigQueryLabels:
        - key: line_of_business
          value: project_systems
        - key: sap_module
          value: sap_ps
      dataformTags: [sap, foundation, daily]
      clusterDetails:
        columns: [mandt, pspnr]
      # Optional: partitionDetails if a reliable event or timestamp column exists
      # partitionDetails:
      #   column: aedat
      #   partitionType: time         # `time` for DATE/DATETIME/TIMESTAMP columns (optional `dataType` fallback); `integer` for integer ranges. Validated against the column's type at build time
      #   timeGrain: month            # day | month | year (hour for TIMESTAMP and DATETIME columns only)
```

> [!TIP]
> **Decoupling Physical Ingestion Names from SAP Tables:**
> If replication prefixes tables (e.g. `raw_bkpf` or `s4_bkpf`), set `tableName: raw_bkpf` and `sapTableName: bkpf`. The framework queries BigQuery columns from `raw_bkpf`, resolves keys from `DD03L` via `BKPF`, loads annotations from `bkpf.yaml`, and generates `bkpf.js`.

### Key Composition Rules
* **Mandatory Client Isolation:** In SAP, `mandt` (or `rclnt`) MUST always be the first clustering column.
* **Primary Key Clustering:** Combine client with primary business document keys (e.g. `[mandt, pspnr]` or `[rclnt, rbukrs]`).
* **_dataaging Exclusion:** The S/4HANA internal system field `_dataaging` MUST NOT be configured or projected.

---

## 3. Annotations (`annotations/<table_name>.yaml`)
Create the annotation file in the custom foundation module's `annotations/` directory. For the shipped foundation, the builder only reads `src/data_modules/cortex/sap/foundations/sap/annotations/<table_name>.yaml`; creating it there is an exception the user must approve in the plan (see the SKILL, Step 5):

```yaml
description: "Project definition master data"
fields:
  - name: "mandt"
    description: "Client"
  - name: "pspnr"
    description: "Project definition internal object number"
  - name: "pspid"
    description: "Project Definition external identifier"
  - name: "post1"
    description: "Project short text description"
  - name: "vbukr"
    description: "Responsible Company Code"
  - name: "prctr"
    description: "Profit Center"
```

---

## 4. Operational Model Generation (`cortex-build`)
When `uv run cortex-build --config <config_path>` runs:
1. `SapDataFoundationBuilder` uses the SAP metadata provider (`src/data_modules/cortex/metadata/sap_metadata_provider.py`) to retrieve the BigQuery table schema and the primary keys (`DD03L`, or `source.keys` when set).
2. It generates `dist/.../<table_name>.js`, a `publisher.operate()` action that runs `sap_cdc.generateIncrementalMergeScript()`.
3. The generated script deduplicates CDC rows per key by `recordstamp`, applies `operation_flag = 'D'` deletes, keeps rows whose composite key has `NULL` values (null-safe `MERGE` key match; non-null keys are enforced only through assertions), and applies partitioning (integer ranges as `RANGE_BUCKET`) and clustering. Non-CDC tables (`isCdc: false`) are reloaded in full, deduplicated on the keys, or copied as is when no keys are known. Column types are taken from the raw table as replicated; the build does not convert SAP `DATS` strings.

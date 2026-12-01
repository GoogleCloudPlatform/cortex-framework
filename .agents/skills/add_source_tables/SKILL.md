---
name: add_source_tables
description: Makes new source tables available to data products, behind a plan approval and the validate_data_product gate. SAP S/4HANA & ECC and Salesforce raw tables become foundation tables via project table settings and annotations; BigLake / Delta Sharing and Analytics Hub tables are registered as catalog sources. Use when a data product needs a source table that is not available yet.
---

# Add Source Tables

## Overview
This skill adds new or custom tables to a foundation module in Cortex Framework V7: discovery, a plan the user approves, table settings, annotations, build and the quality gate. Foundation tables are the clean, deduplicated and typed base layer that data products depend on.

Supported source systems:
* **SAP (S/4HANA & ECC):** physical tables and CDS views compiled by `SapDataFoundationBuilder`.
* **Salesforce CRM:** standard and custom SObjects (`__c`) with soft-delete tracking and change timestamps.
* **BigLake Lakehouse & Delta Sharing:** external zero-copy catalogs and shares.
* **Google Cloud Analytics Hub:** subscribed linked datasets and external shared tables.

Modeling rules (keys, client isolation, audit columns, source quirks) come from [data_modeling_standards](../data_modeling_standards/SKILL.md), in particular `sap_patterns`, `salesforce_patterns` and `bdc_patterns`.

---

## Step 0: Check for Custom Organizational Overrides (MANDATORY)

Read every file in `.agents/skills/add_source_tables/custom/` except `.keep` and apply it (instruction files are merged into this workflow; custom scripts are used as they specify). **Custom instructions and scripts take precedence** over this skill. If the folder only holds `.keep`, continue with the steps below. See *Skill Customization & Extensibility* in `AGENTS.md`.

---

## End-to-End Workflow

```mermaid
flowchart TD
    A["User Request: Add table to foundation"] --> B["Step 1: Gather Inputs"]
    B --> C["Step 2: Discover Raw Metadata"]
    C --> D{"Step 3: Plan approved by user?"}
    D -- "No / changes" --> B
    D -- "Yes" --> E["Step 4: Configure Table Settings"]
    E --> F["Step 5: Annotations"]
    F --> G["Step 6: Build"]
    G --> H["Step 7: validate_data_product Gate"]
    H --> I["Step 8: Completion Report"]
```

---

## Step 1: Gather Inputs (Slot Filling)

Resolve every slot before discovery. Read what you can from `<config_path>` (see *Active Config File* in `AGENTS.md`); ask the user for the rest. Do not guess.

| Slot | How to resolve |
| :--- | :--- |
| `<config_path>` | Active config file. Ask if more than one exists. |
| **Source system** | SAP, Salesforce, BigLake / Delta Sharing or Analytics Hub. |
| **SAP version** (SAP only) | `moduleSettings.sapVersion` (`s4` or `ecc`) of the target foundation in `<config_path>`. It selects the `s4:` or `ecc:` key in table settings. |
| **Target foundation** | The `moduleId` in `data.modules.foundations`. Either a **shipped foundation** (`modulePath` starts with `cortex.`): tables are added via project `tableSettings` only. Or an existing **custom-namespace foundation module** under `src/data_modules/<custom_namespace>/...`: its own files may be edited. Creating a new foundation module is out of scope; ask the user. |
| **Raw table(s)** | Physical table name(s) in the foundation's `dataSourceId` dataset, and the canonical SAP name if the raw name has a prefix (`sapTableName`). |
| **Load type** | CDC (default) or static configuration / text table (`isCdc: false`). |

Source guides:
* **SAP:** [sap.md](references/sources/sap.md)
* **Salesforce:** [salesforce.md](references/sources/salesforce.md)
* **BigLake / Delta Sharing:** [biglake_bdc.md](references/sources/biglake_bdc.md)
* **Analytics Hub:** [analytics_hub.md](references/sources/analytics_hub.md)

---

## Step 2: Discover Raw Metadata

* **SAP:** fetch the raw table; the cache holds the BigQuery raw schema plus the SAP DDIC definition (see `.agents/skills/inspect_cortex_metadata/references/sap_ddic.md`):
  ```bash
  uv run cortex-metadata fetch --config <config_path> --module-id <sap_data_source_id> --table <raw_table> --strict
  uv run cortex-metadata show --config <config_path> --module-id <sap_data_source_id> --table <raw_table> --format yaml
  ```
  `<sap_data_source_id>` is the SAP foundation's `dataSourceId` in `<config_path>`. Take primary keys from `tableProperties.primaryKeys`, technical types from `columns[].sap` and descriptions from `columns[].description`. If the table is not replicated yet, it is cached from DDIC only (`tableType: DDIC_ONLY`) with a `[WARN]`: the keys and fields are known, but the table must be replicated before the foundation can read it.
* **Salesforce:** inspect the raw schema (auto-fetches on cache miss):
  ```bash
  uv run cortex-metadata show --config <config_path> --module-id <raw_dataset> --table <table_name>
  ```
* **Analytics Hub / BigLake:** list and inspect catalog schemas:
  ```bash
  uv run cortex-metadata list --config <config_path> --category catalogs
  uv run cortex-metadata show --config <config_path> --module-id <catalog_id> --table <table_name>
  ```

If the raw table does not exist, stop and tell the user. A foundation table cannot be built without it.

---

## Step 3: Implementation Plan & Confirmation Gate (MANDATORY)

> [!IMPORTANT]
> **STOP. Do not create or edit any file before the user approves the plan.**

Present a short plan with:
1. **Target foundation** (`moduleId`, shipped or custom namespace) and the **table settings file** that will be edited:
   * Shipped foundation: the project table settings file referenced by `tableSettings` in `<config_path>`. If none exists yet, it is created next to `<config_path>` as a **copy** of the module's `table_settings.default.yaml`, and the foundation entry gets `tableSettings: <file name>`. A project file **replaces** the default list, so it must keep every existing table.
   * Custom-namespace foundation: that module's own `table_settings.default.yaml`.
2. **Table settings entry** per table: version key (`s4` / `ecc` for SAP), `source.tableName`, `sapTableName` if needed, `target.tableName`, `isCdc`, `clusterDetails` (SAP: client first), `partitionDetails` if any, `dataformTags`, `bigQueryLabels`, and optional `target.security` (column policy tags / row access policies) or `target.assertions` if the user asks for them.
3. **Annotations location** (see Step 5). For a shipped foundation, list the annotation file under the shipped module as an **explicit exception** for the user to approve, or state that the table is added without column descriptions.
4. **Downstream impact:** products that will use the table, if known.

Wait for explicit approval. If the user asks for changes, update the plan and ask again.

---

## Step 4: Configure Foundation Table Settings

Refer to [table_settings_guide.md](references/table_settings_guide.md) and apply the approved entry using [table_settings.yaml.md](assets/table_settings.yaml.md):
* `source.tableName`: raw table name (plus `sapTableName` for prefixed SAP tables).
* `target.tableName`: lowercase target table name.
* `clusterDetails.columns`: primary clustering keys (e.g. `[mandt, <primary_key>]` for SAP; `[Id]` for Salesforce, whose columns keep their PascalCase API names). At most 4 columns, each listed once; a column of a type BigQuery cannot cluster by (`FLOAT64`, `BYTES`, `JSON`, `TIME`, `INTERVAL`, `STRUCT`/`RECORD`, `ARRAY`) fails the build.
* `dataformTags`: orchestration tags (e.g. `[sap, foundation, daily]`; Salesforce: `[salesforce, sales, sales_cloud, foundation, masterdata, daily]`).
* `bigQueryLabels`: tracking labels (SAP: `line_of_business`, `sap_module`; Salesforce: optional `line_of_business` `sales` | `service`, the shipped entries set none).
* `security` (optional, under `target:` only): Tier 3 column policy tags and row access policies for the foundation table. Placing `security` (or `columnTags` / `rowAccessPolicies`) at the item root or under `source:` is rejected. See [table_settings_guide.md](references/table_settings_guide.md).

`clusterDetails`, `partitionDetails` and `bigQueryLabels` reject unknown keys, so a misspelt key fails validation instead of being ignored.

> [!CAUTION]
> Never edit `table_settings.default.yaml` of a shipped `cortex` foundation. Edit only the project table settings file referenced from `<config_path>`, or the file of a custom-namespace foundation module.

---

## Step 5: Annotations

Create or update `annotations/<table_name>.yaml` following [annotations.yaml.md](assets/annotations.yaml.md), with English descriptions for every column:
* **SAP:** from `columns[].description` (`DD04T` with `DD03T` fallback).
* **Salesforce:** from the data dictionary or raw schema documentation. File name is the snake_case SObject name (`CampaignMember` → `campaign_member.yaml`); `fields[].name` keeps the PascalCase API name.
* **Analytics Hub / BigLake:** from the provider catalog schema.

The annotation schema is strict: only `description` and `fields` at the top level, and only `name`, `description` and nested `fields` (alias `subfields`, for `RECORD` / `ARRAY<STRUCT>` columns) per field. Unknown keys, an empty `name` or exact duplicate names make the whole file invalid: the build still succeeds, but logs `Failed to load or validate annotations from <file>` (or `Invalid annotation format in <file>` for a file that is not a mapping) and the table gets **no** descriptions. Treat that warning in the `cortex-build` output as a failure and fix the file. A case-variant duplicate is ignored with a warning.

Location:
* **Custom-namespace foundation:** the module's own `annotations/` directory.
* **Shipped foundation:** the foundation builder reads annotations only from the shipped module's `annotations/` directory (e.g. `src/data_modules/cortex/sap/foundations/sap/annotations/`); there is no project-level override. Only create the file there if the user approved this exception in Step 3. Record it in the report: a framework upgrade may overwrite or conflict with it. Without the file, the table builds without column descriptions. Follow the conventions the framework tests (`uv run pytest`) enforce on shipped annotation files:
  * **SAP:** a CDC table (`isCdc: true`) also describes `operation_flag`, `is_deleted` and `recordstamp` (enforced for the tables in the shipped default settings).
  * **Salesforce:** annotations and definitions under `src/data_modules/cortex/sfdc/` must not name custom or managed-package fields (any name containing `__`, e.g. `Region__c`); the full test suite fails otherwise. Leave custom fields out of a shipped-module annotation file; they still reach the foundation table, without a description.

---

## Step 6: Build Dataform Operational Models

Run the distribution build (no `--create-datasets`; dataset creation is a gated deployment action in `build_and_deploy_data_product`):
```bash
uv run cortex-build --config <config_path>
```
Check the output for any `Failed to load or validate annotations`, `Invalid annotation format`, or `ERROR` lines.

* **SAP:** `SapDataFoundationBuilder` generates `<target_name>.js` under `dist/` (a `publisher.operate()` action running `sap_cdc.generateIncrementalMergeScript()`): CDC deduplication on the keys by `recordstamp`, `operation_flag = 'D'` deletes, partitioning and clustering.
* **Salesforce:** `SfdcFoundationBuilder` generates `<target_name>.js` under `dist/` (`publisher.publish()` with `sfdc_cdc.generateFoundationQuery()`): latest row per key (default `Id`) by the watermark column (`SystemModstamp`, else `LastModifiedDate`, else `CreatedDate`) with a 10-minute incremental lookback. A CDC table with none of these columns fails the build; set `isCdc: false` for it. Soft-deleted rows (`IsDeleted = true`) are kept.
* **Analytics Hub:** `AnalyticsHubCatalogBuilder` registers external Dataform sources in the sources registry.
* **BigLake / Lakehouse:** `LakehouseCatalogBuilder` registers external Delta Lake table sources in the sources registry.

> [!IMPORTANT]
> **Only required foundation tables are generated.** When enabled products depend on the foundation, the build keeps only the tables those products require (their `manifest.yaml` dependency `tables`), the parent tables referenced by the assertions of kept tables, and items with `deployAlways: true`. A new table that no enabled product uses yet produces no `.js` file and is not deployed. If it must be deployed before a product uses it, set `deployAlways: true` on the table settings item (next to `source:` and `target:`) and list it in the Step 3 plan. A foundation that no enabled product depends on is built in full.

---

## Step 7: Verification & Quality Gates

> [!CAUTION]
> **MANDATORY QUALITY GATE. DO NOT SKIP.** Before reporting completion, you MUST run the full `validate_data_product` gate and show its ledger. Skipping, shortening or reordering steps, or reporting success while any step fails, counts as a failed task. If a step cannot run (e.g. no GCP access), stop and report it as **BLOCKED**. Never report it as passed.

1. Run [validate_data_product](../validate_data_product/SKILL.md) (every step) against `<config_path>`, in foundation mode (Steps 2 and 7 are `N/A` unless a product was changed too; Step 6 dry-runs all configured products).
2. **Verify conformed foundation metadata in cache:** confirm that the new table is recognized:
   ```bash
   uv run cortex-metadata show --config <config_path> --module-id <foundation_module_id> --table <target_table_name> --format markdown
   ```
   Include the `cortex-metadata show` summary in a separate section below the pasted validation ledger (never edit the generated ledger rows by hand).

---

## Step 8: Present Completion Report

Present a structured completion report to the user following [foundation_report_template.md](assets/foundation_report_template.md) detailing:
* Source table and target foundation table name.
* Configured clustering columns and partition settings.
* Paths to the edited table settings file and `annotations/<table_name>.yaml`.
* Any approved exception (annotation file in a shipped module).
* If `target.security` was configured: the column policy tags and row access policies take effect only after deployment, when the Dataform workflow has run and `uv run cortex-apply-security --config <config_path>` has been executed (see [build_and_deploy_data_product](../build_and_deploy_data_product/SKILL.md)).
* The full `validate_data_product` ledger.

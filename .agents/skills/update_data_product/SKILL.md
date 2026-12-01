---
name: update_data_product
description: Performs downstream impact analysis (lineage, BigQuery views, Looker) and applies approved, validated in-place updates to an existing custom-namespace data product. Use when the user wants to change columns, joins, keys or settings of a custom data product; use extend_data_product for shipped cortex products.
---

# Update Cortex Data Product

## Overview
This skill provides the workflow for evolving and modifying existing custom data products. It enforces a strict **Downstream Impact Analysis** phase and a **Mandatory Update Implementation Plan** before making any file modifications.

---

## Step 0: Check for Custom Organizational Overrides (MANDATORY)

Read every file in `.agents/skills/update_data_product/custom/` except `.keep` and apply it (instruction files are merged into this workflow; custom scripts are used as they specify). **Custom instructions and scripts take precedence** over this skill. If the folder only holds `.keep`, continue with the steps below. See *Skill Customization & Extensibility* in `AGENTS.md`.

---

## Inputs & Scope Guard (MANDATORY)

* `<config_path>`: the active config file (see *Active Config File* in `AGENTS.md`). Ask if more than one exists.
* `<product_module_id>`: the product's `moduleId` in `data.modules.products` of `<config_path>`. Resolve its `modulePath` there.

> [!CAUTION]
> **Scope guard.** This skill only edits products in a **custom namespace** (`src/data_modules/<custom_namespace>/...`). If the product's `modulePath` starts with `cortex.` (files under `src/data_modules/cortex/...`), STOP: shipped products are never edited in place. Use [extend_data_product](../extend_data_product/SKILL.md) to clone it into a custom namespace. If the product is not registered in `<config_path>`, ask the user before continuing.

---

## Phase 1: Downstream Impact Analysis & Schema Inspection (MANDATORY)

Before modifying any code or configurations, you MUST assess downstream impacts and verify physical source schemas: Default to `--format markdown` (compact; includes the SAP DDIC section). Use `--format yaml` only when you need per-field labels or nested RECORD subfields. (The raw DDIC `show` below keeps `--format yaml` because it reads `columns[].sap` details such as `decimals`.)
1. **Inspect Current Target Product Schema:**
   Inspect existing projected columns, data types, and primary keys before modifying:
   ```bash
   uv run cortex-metadata show --config <config_path> --module-id <product_module_id> --table <table_name> --format markdown
   ```

2. **Trace Model DAG & Column Lineage:**
   ```bash
   # Trace table dependencies
   uv run cortex-metadata lineage --config <config_path> --module-id <product_module_id> --format tree
   
   # Trace column-level upstream sources
   uv run cortex-metadata lineage --config <config_path> --module-id <product_module_id> --table <table_name> --column <column_name> --format tree
   ```

3. **Inspect Upstream Foundation & Candidate Source Tables:**
   Inspect conformed upstream schemas for new or modified fields (auto-fetches from source on cache miss):
   ```bash
   uv run cortex-metadata show --config <config_path> --module-id <upstream_module_id> --table <table_name> --format markdown
   ```
   Or search for candidate fields across upstream modules:
   ```bash
   uv run cortex-metadata search --config <config_path> "<term>" --module-id <upstream_module_id> --format markdown
   ```

4. **Inspect Live BigQuery & Looker Assets:**
   - **BigQuery views (read-only):** find views that reference each changed table, in every project that may consume it (at least the product's target project):
     ```bash
     bq query --use_legacy_sql=false --location=<bigQueryLocation> 'SELECT table_schema, table_name FROM `<project>`.`region-<bigQueryLocation>`.INFORMATION_SCHEMA.VIEWS WHERE view_definition LIKE "%<table_name>%"'
     ```
     Use the lowercase location in the region qualifier (e.g. `region-us`, `region-europe-west1`). If the query cannot run (no access), record "Not inspected: <reason>".
   - **Looker:** inspect LookML views, explores and dashboards only if Looker tools are available in this session. Otherwise record "Not inspected" and ask the user whether Looker content uses the changed columns.

5. **Inspect Source Schema via DDIC or Salesforce Metadata:**
   - **If SAP (MANDATORY FOR SAP):**
     - Read `.agents/skills/inspect_cortex_metadata/references/sap_ddic.md`.
     - Execute DDIC inspection for the affected SAP source tables:
       ```bash
       uv run cortex-metadata fetch --config <config_path> --module-id <sap_data_source_id> --table <raw_table> --strict
       uv run cortex-metadata show --config <config_path> --module-id <sap_data_source_id> --table <raw_table> --format yaml
       ```
       (`<sap_data_source_id>` is the SAP foundation's `dataSourceId` in `<config_path>`.)
     - Confirm exact field names, data types (`columns[].sap`), primary keys (`tableProperties.primaryKeys`), and descriptions.
   - **If Salesforce (`sfdc`):**
     - Read [Salesforce](../create_data_product/references/sources/salesforce.md) and [salesforce_patterns](../data_modeling_standards/references/source_patterns/salesforce_patterns.md).
     - Inspect every referenced SObject table in the Salesforce foundation (`uv run cortex-metadata show --config <config_path> --module-id <sfdc_foundation_module_id> --table <table_name> --format markdown`) to confirm exact PascalCase API column names, watermark column (`SystemModstamp` vs. `CreatedDate` on append-only SObjects such as `*History` tables like `CaseHistory` that lack `SystemModstamp`), and any newly joined lookup or currency (`currency_type`, `dated_conversion_rate`) foundation tables.

6. **Inspect Data Quality Assertions & Security Governance:**
   - **Assertions:** read the `assertions:` block of each changed table (the product's `table_settings.default.yaml`, and any override in its `inlineTableSettings` / `tableSettings` entry in `<config_path>`, which replaces the blueprint block for that table). List rules that reference renamed, removed or re-keyed columns (`columns`, `parentColumns`, custom SQL); a `unique_key` rule without `columns` follows `uniqueKeys` automatically.
   - **Security:** if `data.security` exists in `<config_path>`, list the Tier 2 `domainRules` whose `modulePaths` / `moduleIds` match the product and the Tier 3 `security:` blocks on its tables. A renamed or removed column can silently drop a `columnTags` match (`matchExact` / `matchSuffix`), stop a `mandatoryRowFilters` rule from applying (`applyIfColumnsExist`), break a Tier 3 `columnTags` key or `filterPredicate`, or leave an enabled Tier 2 rule matching zero tables (build error). A new column may newly match a Tier 2 tag. See [row_and_column_security.md](../create_data_product/references/row_and_column_security.md).

7. **Present Mandatory Impact Report:**
   You MUST read [impact_report_template.md](assets/impact_report_template.md) and present the complete impact report covering:
   - Target Data Product Details
   - Downstream Dependency Mapping
   - BigQuery & Looker BI Asset Impact
   - Foundation & Source Schema Alignment (with DDIC or Salesforce SObject inspection results)
   - Data Quality & Security Impact
   - Potential Breaking Changes & Risks


---

## Phase 2: Mandatory Update Implementation Plan Proposal

Before making any file edits, you MUST present an implementation plan following [implementation_plan_template.md](assets/implementation_plan_template.md):
1. **Proposed Code & Definition Changes:** Specific annotations and Dataform `.js` files to be updated.
2. **Field Mappings & Logic Reasoning:** Source-to-target mapping delta with business reasoning.
3. **Verification & Quality Gate Plan:** Path of updated unit test file and quality gate commands.

> [!CAUTION]
> Do NOT create or modify any code files until you have presented this structured plan and received explicit confirmation from the user.

---

## Phase 3: In-Place Implementation
1. **Update Annotations:** Modify `annotations/*.yaml` to reflect new or modified fields.
2. **Update Dataform Models:** Update `definitions/*.js` adhering to [Data Modeling Standards](../data_modeling_standards/SKILL.md). For Salesforce updates, ensure strict 1:1 `snake_case` SObject column naming is preserved, newly joined lookup/currency foundation tables are added to `manifest.yaml` `dependencies` + `GREATEST(...) AS source_last_updated_at` + `incremental.getFilter(ctx, [...], "sfdc")`, the `IsDeleted` architectural boundary is maintained (source-aligned products project `<alias>.IsDeleted AS is_deleted` unfiltered without `WHERE <alias>.IsDeleted IS FALSE`, while consumption products exclude `is_deleted = TRUE` conditionally in 1:N child rollups and filter `WHERE NOT COALESCE(<detail>.is_deleted, FALSE)` in `*_overview` cohorts), and `const currency = require("includes/sfdc_currency.js");` (top-level `WITH source_currency AS (...)` CTE), `includes/polymorphic_helper.js`, and `date.getDateDimension()` are applied where appropriate.
3. **Update Table Settings:** Adjust the product's `table_settings.default.yaml` if partitioning, clustering, or tags change (for Salesforce, use canonical `salesforce` `dataformTags`, keep schedule cadence uniform across all tables in the product, and configure `MONTH` partitioning on `<entity>_created_date` + `clusterDetails` for consumption tables). Time partitions need `partitionType: time` plus `dataType` (`DATE` | `DATETIME` | `TIMESTAMP`); without `dataType` the table is left unpartitioned. `clusterDetails` takes at most 4 unique columns.
   > [!WARNING]
   > **Full refresh required** for incremental tables when `uniqueKeys`, partitioning or clustering change. Record it in the plan and the report; the user selects **Run with full refresh** when executing (see `build_and_deploy_data_product`, Stage 3).
4. **Update Assertions & Security (when affected, per Phase 1.6):** update the `assertions:` rules of changed tables (and add rules for new columns if the user asked), following [data_quality_assertions.md](../create_data_product/references/data_quality_assertions.md). Security changes go only into `<config_path>` (`data.security` or the product's `inlineTableSettings` / `tableSettings`), never into `table_settings.default.yaml`; to retire a policy or tag set `enabled: false` (or `policyTag: null`) instead of deleting it. When governed columns are added or security changes, the deployment must run `uv run cortex-apply-security --config <config_path>` after the Dataform workflow (see [row_and_column_security.md](../create_data_product/references/row_and_column_security.md)).
5. **Update Unit Tests:** update `tests/unit/<custom_namespace>/test_<data_product_name>.py` for new or changed columns, joins, filters and keys, following [create_python_tests](../create_python_tests/SKILL.md).
6. **Update README.md:** reflect the change in the column and logic sections, and add a row to the *Change Log* table (`<YYYY-MM-DD> | Update | <change details>`).
7. **Refresh the ER Diagram (when joins, sources or `uniqueKeys` changed):**
   ```bash
   # The cache holds the compiled SQL, so refresh it after every change to the product
   uv run cortex-metadata fetch --config <config_path> --module-id <product_module_id>
   uv run cortex-metadata erd --config <config_path> --module-id <product_module_id> --format markdown --no-auto-fetch
   ```
   Replace the diagram in the README's ERD section (`## 5. Entity Relationship Diagram (ERD)` in create's template; `### Entity Relationship Diagram (ERD)` under `## 2. Data Assets Catalog` in a README cloned from a shipped product) with the output and resolve every **Warnings** line.

---

## Phase 4: Automated Quality Gate
> [!CAUTION]
> **MANDATORY QUALITY GATE. DO NOT SKIP.** Before reporting completion, you MUST run the full `validate_data_product` gate and show its ledger. Skipping, shortening or reordering steps, or reporting success while any step fails, counts as a failed task. If a step cannot run (e.g. no GCP access), stop and report it as **BLOCKED**. Never report it as passed.

Read and execute [validate_data_product](../validate_data_product/SKILL.md) every step exactly as written (structure → targeted pytest → full pytest → `cortex-build` → `cortex-compile` → BigQuery dry run → grain → source quirks → ledger) against `<config_path>`. After any fix, re-run the gate from Step 1 until every ledger row is PASS, then present the ledger to the user.

---

## Phase 5: Final Completion Report (MANDATORY)

Present a structured completion report titled `# 📋 Completion Report` following create's [completion_report_template.md](../create_data_product/assets/completion_report_template.md). Set **Skill** to `update_data_product`, mark each asset as Updated or Unchanged, and state under *Sources & Materialization* whether a full refresh is required. The report MUST contain:
1. **Deliverables Summary:** updated files, README change-log row, ER diagram and unit tests.
2. **Quality Gate Verification:** the full `validate_data_product` ledger.
3. **Next Steps:** deployment with `build_and_deploy_data_product` (including the full-refresh note and, when security is affected, `cortex-apply-security` after the workflow execution), downstream assets from the impact report to update, open items.

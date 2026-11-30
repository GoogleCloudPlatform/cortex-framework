---
name: extend_data_product
description: Clones a shipped Cortex baseline data product into a custom namespace, adds custom fields (SAP ZZ*/YY* or customer Z*/Y* tables, Salesforce __c) and registers the clone next to or instead of the baseline. Use when the user wants to extend a standard cortex product without editing shipped files.
---

# Extend Cortex Data Product

## Overview
This skill guides extending standard baseline Cortex data products into custom namespaces without modifying standard files under `src/data_modules/cortex/`.

---

## Step 0: Check for Custom Organizational Overrides (MANDATORY)

Read every file in `.agents/skills/extend_data_product/custom/` except `.keep` and apply it (instruction files are merged into this workflow; custom scripts are used as they specify). **Custom instructions and scripts take precedence** over this skill. If the folder only holds `.keep`, continue with the steps below. See *Skill Customization & Extensibility* in `AGENTS.md`.

---

## Interactive Requirements & Slot Filling
1. **Target Baseline Product:** Identify the core Cortex data product to extend.
2. **Target SAP Version (if SAP):** Confirm `ECC`, `S/4HANA`, or `Both`.
3. **Custom Namespace (MANDATORY):** Obtain the exact custom namespace from the user (e.g. `custom_test`).
   > [!IMPORTANT]
   > You MUST use the exact custom namespace string provided by the user across all directory paths (`src/data_modules/<custom_namespace>/...`).
4. **Replace or run side by side:** Ask whether the clone **replaces** the baseline (the baseline entry gets `enabled: false`) or runs **side by side** with it (both enabled). See Step 3b for the naming consequences.
5. **Custom fields and their source:** SAP customer-namespace fields (`ZZ*`/`YY*` append fields, fields of customer `Z*`/`Y*` tables, registered `/namespace/` fields; see *Customer namespace* in [sap_patterns](../data_modeling_standards/references/source_patterns/sap_patterns.md)) or Salesforce `__c` fields, and the table each comes from.
6. **Data quality and security (optional):** Ask whether the new fields need assertions (e.g. `non_null`, `accepted_values`) and whether the baseline is governed by Row- or Column-Level Security in `<config_path>` (`data.security` rules matching the baseline, or a `security:` block in the baseline's `inlineTableSettings` / `tableSettings`). See Step 3d.

---

## Extension Workflow

### Step 1: Baseline Product & Upstream Schema Inspection (MANDATORY)
Before drafting your plan or authoring any extension SQL, you MUST inspect the baseline product schema and upstream conformed tables using `cortex-metadata`: Default to `--format markdown` (compact; includes the SAP DDIC section). Use `--format yaml` only when you need per-field labels or nested RECORD subfields. (The raw DDIC `show` below keeps `--format yaml` because it reads `columns[].sap` details such as `decimals`.)

1. **Inspect Baseline Data Product Schema:**
   Inspect currently projected columns, types, descriptions, and unique keys:
   ```bash
   uv run cortex-metadata show --config <config_path> --module-id <baseline_product_module_id> --table <table_name> --format markdown
   ```

2. **Trace Baseline Dependency Lineage:**
   Trace upstream foundation tables and column-level origins:
   ```bash
   uv run cortex-metadata lineage --config <config_path> --module-id <baseline_product_module_id> --format tree
   ```

3. **Inspect Upstream Foundation & Extension Tables:**
   Inspect conformed source tables from which new fields will be projected (auto-fetches on cache miss):
   ```bash
   uv run cortex-metadata show --config <config_path> --module-id <foundation_module_id> --table <table_name> --format markdown
   ```
   Or search for candidate fields across foundation modules:
   ```bash
   uv run cortex-metadata search --config <config_path> "<term>" --module-id <foundation_module_id> --format markdown
   ```

4. **SAP DDIC Inspection (MANDATORY FOR SAP):**
   If extending an SAP data product or injecting custom SAP attributes (`ZZ*`/`YY*`, customer `Z*`/`Y*` tables, `/namespace/`):
   - Read `.agents/skills/inspect_cortex_metadata/references/sap_ddic.md`.
   - Execute DDIC inspection for affected SAP source and extension tables:
     ```bash
     uv run cortex-metadata fetch --config <config_path> --module-id <sap_data_source_id> --table <raw_table> --strict
     uv run cortex-metadata show --config <config_path> --module-id <sap_data_source_id> --table <raw_table> --format yaml
     ```
     (`<sap_data_source_id>` is the SAP foundation's `dataSourceId` in `<config_path>`.)
   - Verify that custom or standard fields exist in the active SAP schema, their exact technical types (`columns[].sap.abapType`, `length`, `decimals`) and primary key status (`tableProperties.primaryKeys`).

5. **Source Rules:**
   Read the source guide for every source you touch (keys, timestamp column, row filters, quirks): [SAP S/4HANA](../create_data_product/references/sources/sap_s4.md), [SAP ECC](../create_data_product/references/sources/sap_ecc.md), [Salesforce](../create_data_product/references/sources/salesforce.md), [BigLake / SAP BDC](../create_data_product/references/sources/biglake_bdc.md), [custom / multi-source](../create_data_product/references/sources/custom.md).

### Step 2: Mandatory Implementation Plan Proposal
Before authoring or modifying any files, present a structured implementation plan following create's [plan_template.md](../create_data_product/assets/plan_template.md), with these 4 required sections:
1. **Goals & Requirements:** Baseline product to extend, target version, and custom namespace.
2. **Proposed Changes:** Cloned paths under `src/data_modules/<custom_namespace>/...`, injected custom fields (`ZZ*`, `__c`), and the `<config_path>` change: new product entry, and `enabled: false` on the baseline (replace) or the collision-free naming (side by side), plus the assertions and security carried over or added (Step 3d).
3. **Field Mappings & Reasoning:** New field delta mappings and join logic.
4. **Verification Plan:** Unit test file path and the full `validate_data_product` gate.

> [!CAUTION]
> Even if extension parameters seem completely specified, you MUST ALWAYS present this 4-section implementation plan and obtain user confirmation before making any file changes.


### Step 3: Clone Baseline to Custom Namespace
**3a. Copy the files.** Clone the baseline product into `src/data_modules/<custom_namespace>/<source>/products/<data_product_name>/`. Never edit the baseline under `src/data_modules/cortex/`. When cloning a shipped `cortex` Salesforce product (`builder: sfdc_product`) into `<custom_namespace>`, rewrite `builder: sfdc_product` → `builder: flat_product` in the cloned `manifest.yaml` (and ensure every table in `table_settings.default.yaml` has an explicit `materializationType`), because `sfdc_product` is scoped to the `cortex` namespace (cross-namespace `builder:` references such as `cortex.sfdc_product` are rejected); for SAP baselines, keep `builder: sap_product`. Never use the deprecated builder aliases (`generic_product`, `sap_bdc_product`, `composite_product`, `generic_composite_product`, `sfdc`) or a blueprint-local `builder.py` in the clone.

**3b. Register the clone in `<config_path>`** (as in create's Step 4c; see [config.yaml.md](../create_data_product/assets/config.yaml.md)): register `<custom_namespace>` under `data.namespaces` if needed, and add a `data.modules.products` entry with its **own** `moduleId`, the same `dependencyBindings` as the baseline and a `dataTargetId`.
* **Replace:** set `enabled: false` on the baseline's entry. Before that, check that no other enabled product depends on the baseline (`dependencyBindings` pointing to its `moduleId`); if one does, list it in the plan and ask the user.
* **Side by side:** the table name is the definition file stem. Two enabled products that write the same table name to the same dataset collide. Either use a different `dataTargetId` for the clone, or rename the clone's definition files (and their table settings and annotation entries).

**3c. Update the README** following create's [readme.md.md](../create_data_product/assets/readme.md.md): describe the added fields, record the **baseline** (`modulePath`, framework version from `pyproject.toml`, and the git commit if available: `git log -1 --format=%h -- src/data_modules/cortex/<baseline_path>`) so the clone can be compared on upgrades, and add a change-log row `| <YYYY-MM-DD> | Extension | Added custom extended fields and updated mappings. |`. A cloned shipped README uses the canonical 5-section layout (ERD under `## 2. Data Assets Catalog` → `### Entity Relationship Diagram (ERD)`, change log in `## 5. Change Log`); keep that layout and update those sections in place.

**3d. Carry over assertions and security.**
* **Assertions:** the cloned `table_settings.default.yaml` keeps the baseline's `assertions:` blocks; keep them (action names are built from the clone's own `moduleId`, so they never collide with the baseline's). Copy the baseline's `assertions/` folder with the product; if a `templateFile` is not in it (e.g. a shared template under `src/data_modules/cortex/assertions/`), copy that template into the clone's `assertions/` folder, otherwise the build reports *Custom assertion template file ... was not found*. `foreign_key` / `cross_layer_parity` `parentTable` names must resolve through the clone's manifest dependencies. Add rules for the new fields if requested, following [data_quality_assertions.md](../create_data_product/references/data_quality_assertions.md).
* **Security:** governance is not inherited by the clone. Tier 2 `data.security.domainRules` match by `modulePaths` / `moduleIds` (e.g. `cortex.sap.*` does not match `<custom_namespace>.sap.products.<name>`), and a Tier 3 `security:` block on the baseline's config entry does not apply to the clone's entry. If the baseline is governed, propose (in the plan) adding the clone's `modulePath` / `moduleId` to the matching rules or copying the Tier 3 block to the clone's `inlineTableSettings`, following [row_and_column_security.md](../create_data_product/references/row_and_column_security.md). Never put `security` in the cloned `table_settings.default.yaml`. In **replace** mode, an ungoverned clone would silently drop the baseline's protection: get the user's explicit decision.

### Step 4: Inject Custom Fields & Joins
Add custom attributes (SAP customer-namespace fields, `__c` for Salesforce) into annotations and `.js` definitions.
* **SAP:** confirm the fields in DDIC (Step 1.4) and that the foundation table exposes them; if the foundation does not have them yet, extend it first with [add_source_tables](../add_source_tables/SKILL.md).
* **Salesforce:** confirm the `__c` fields with `cortex-metadata show` on the foundation table (Step 1.3). Custom objects and fields come from the Salesforce foundation; if a field is missing there, extend the foundation first with [add_source_tables](../add_source_tables/SKILL.md). Alias custom fields as `snake_case__c` (e.g. `Discount_Rate__c` -> `discount_rate__c`), include any newly joined lookup foundation tables in `manifest.yaml` `dependencies`, `GREATEST(...) AS source_last_updated_at`, and `incremental.getFilter(ctx, [...], "sfdc")`, and respect the `IsDeleted` architectural boundary (source-aligned baselines pass through `IsDeleted AS is_deleted` unfiltered so incremental `MERGE` updates soft-deleted rows in place, while custom consumption extensions can filter `is_deleted` as needed), following [salesforce_patterns](../data_modeling_standards/references/source_patterns/salesforce_patterns.md).
 Use `builder: sap_product` for SAP clones and `builder: flat_product` for Salesforce, BigLake/BDC, custom, or multi-source clones (rewriting `builder: sfdc_product` → `builder: flat_product` when cloning a shipped `cortex` Salesforce baseline into `<custom_namespace>`), and follow the shared [definition rules](../create_data_product/assets/definitions_rules.md) and the builder templates ([sap_product](../create_data_product/assets/sap_product/definitions.js.md), [flat_product](../create_data_product/assets/flat_product/definitions.js.md)). A new source (e.g. adding Salesforce fields to an SAP product) needs a new manifest dependency and a `dependencyBindings` entry. `sap_product` accepts extra non-SAP dependencies (at least one dependency must resolve to an SAP version), so the builder can stay. See [custom.md](../create_data_product/references/sources/custom.md) for cross-source keys and naming.

### Step 5: Generate Updated ER Diagram (MANDATORY)
Regenerate the diagram of the extended product (new joins and keys must show up):
```bash
# The cache holds the compiled SQL, so refresh it after every change to the product
uv run cortex-metadata fetch --config <config_path> --module-id <product_module_id>
uv run cortex-metadata erd --config <config_path> --module-id <product_module_id> --format markdown --no-auto-fetch
```
- Paste the output into the README's ERD section, replacing the previous diagram (`### Entity Relationship Diagram (ERD)` under `## 2. Data Assets Catalog` in a cloned shipped README; `## 5. Entity Relationship Diagram (ERD)` in a README created from create's template).
- Every line under **Warnings** is a finding. *Possible fan-out* means a join matches several rows and the missing key columns are not in `uniqueKeys`: fix the join, the filters or `uniqueKeys`. *Not in the metadata cache* means a dependency must be fetched first (`cortex-metadata fetch --config <config_path> --module-id <module_id>`).
- See [generate_er_diagram](../generate_er_diagram/SKILL.md) for other formats (`mermaid`, `json`, `dot`).

### Step 6: Author Custom Unit Tests
> [!CAUTION]
> **NEVER MODIFY FRAMEWORK TEST FILES OR TEST CONFIGS!** These ship with the framework under `tests/` (e.g. `tests/config.unittest.yaml`, `tests/conftest.py`, `tests/common/`, `tests/external/`).
> All configuration belongs strictly in `<config_path>`.
> Add unit tests under `tests/unit/<custom_namespace>/test_<data_product_name>.py` adhering to [test_template.py.md](../create_python_tests/assets/test_template.py.md).


### Step 7: Verification Quality Gate & Active Remediation Loop
> [!CAUTION]
> **MANDATORY QUALITY GATE. DO NOT SKIP.** Before reporting completion, you MUST run the full `validate_data_product` gate and show its ledger. Skipping, shortening or reordering steps, or reporting success while any step fails, counts as a failed task. If a step cannot run (e.g. no GCP access), stop and report it as **BLOCKED**. Never report it as passed.

Read and execute [validate_data_product](../validate_data_product/SKILL.md) every step exactly as written (structure → targeted pytest → full pytest → `cortex-build` → `cortex-compile` → BigQuery dry run → grain → source quirks → ledger). Do not pass `--create-datasets`; dataset creation belongs to `build_and_deploy_data_product`. After any fix, re-run the gate from Step 1 until every ledger row is PASS.

### Step 8: Final Completion Report (MANDATORY)
You MUST present a structured completion report titled `# 📋 Completion Report` adhering strictly to create's [completion_report_template.md](../create_data_product/assets/completion_report_template.md) (set **Skill** to `extend_data_product` and add the baseline module and version under *Sources & Materialization*). Your report MUST contain these exact section headers:
1. **Deliverables Summary:** Table listing modified/extended data product files, README.md, ER diagram, and unit tests.
2. **Quality Gate Verification:** The full `validate_data_product` ledger (one row per step: command, PASS/FAIL/BLOCKED, evidence).
3. **Next Steps:** Guidance for deployment (`build_and_deploy_data_product`) and consuming downstream.



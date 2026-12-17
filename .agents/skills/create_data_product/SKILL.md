---
name: create_data_product
description: Plans, scaffolds, models, tests and registers a net-new Cortex data product in a custom namespace (SAP, Salesforce, BigLake BDC or multi-source), behind a plan approval and the validate_data_product gate. Use when the user wants a new data product that does not exist yet; use extend_data_product to change a shipped cortex product.
---

# Create Cortex Data Product

## Overview
This skill guides the creation of net-new (greenfield) Cortex Framework V7 data products in custom namespaces, generating Dataform definitions, schema annotations, table settings, ER diagrams, unit tests, and verifying with `cortex-compile`, `cortex-build`, and `pytest`.

---

## Step 0: Check for Custom Organizational Overrides (MANDATORY)

Read every file in `.agents/skills/create_data_product/custom/` except `.keep` and apply it (instruction files are merged into this workflow; custom scripts are used as they specify). **Custom instructions and scripts take precedence** over this skill. If the folder only holds `.keep`, continue with the steps below. See *Skill Customization & Extensibility* in `AGENTS.md`.

---

## Non-Skippable Steps (re-read after any context compaction)

1. Before writing any `definitions/*.js` / `.sqlx`, read `.agents/skills/data_modeling_standards/SKILL.md` with your file-read tool (Step 4d).
2. Before reporting completion, read `.agents/skills/validate_data_product/SKILL.md` with your file-read tool and run its gate script (Step 8); the Completion Report embeds the generated `logs/validation/<product_module_id>/validation_ledger.md` verbatim. Never write the ledger by hand.
3. The plan (Step 3) and the Completion Report (Step 9) each contain the *Standards & Gate Evidence* block; a report without it is incomplete and must not be presented.
4. Keep tool output compact: use `pytest -q` (never `-v`) and `cortex-metadata show --format markdown`; `run_validation_gate.py` writes build/compile/test logs to files automatically. Wait for a command once instead of polling logs or looping on `sleep`.

---

## Interactive Requirements & Slot Filling

Before writing any files, interactively confirm all required parameters with the user. Ask these as questions and wait for the answers before presenting the plan. Never fill a slot with an assumed value (e.g. namespace `custom`, or a made-up grantee or principal).
1. **Source System & Tables:** Identify the underlying source system (SAP S/4HANA, SAP ECC, Salesforce CRM, BigLake BDC) and table names.
2. **Target SAP Version (if SAP):** Explicitly confirm whether the target is `ECC`, `S/4HANA`, or `Both`.
3. **Custom Namespace (MANDATORY):** Obtain the exact custom namespace from the user (e.g. `custom_test`, `acme_analytics`).
   > [!IMPORTANT]
   > You MUST use the exact custom namespace string provided by the user across all directory paths and configurations. NEVER substitute or default to `custom` if the user gave a specific name (e.g. `custom_test`).
4. **Data Quality Assertions (optional):** Ask whether the product should get Dataform assertions. Offer the baseline (`unique_key` on the model's `uniqueKeys` + `non_null` on the key columns, non-blocking) plus any business invariants, and whether a failure should block downstream tables (`blocking` — keep `false` by default because each `blocking: true` rule adds a downstream dependency edge). Check `data.assertionsEnabled` in `<config_path>` (default `true`; `false` switches every assertion off). See [data_quality_assertions.md](references/data_quality_assertions.md).
5. **Row- and Column-Level Security (optional):** Ask whether any table needs Row Access Policies (RLS) or Policy Tags (CLS). If yes, collect the predicates, grantees, Policy Tags and the tier (Tier 2 domain rule or Tier 3 table override), and check whether `data.security` already exists in `<config_path>`. See [row_and_column_security.md](references/row_and_column_security.md).

---

## Modular Source System Guides

Consult the corresponding source guide in `references/sources/` for the builder to use, the source-specific template values (dependency key, keys, timestamp column, row filters) and the source quirks. The file templates themselves are per builder (Step 4d):
* [SAP S/4HANA Guide](references/sources/sap_s4.md)
* [SAP ECC Guide](references/sources/sap_ecc.md)
* [Salesforce CRM Guide](references/sources/salesforce.md)
* [BigLake / SAP BDC Guide](references/sources/biglake_bdc.md)
* [Custom / Multi-Source Guide](references/sources/custom.md)

---

## Development & Verification Workflow

### Step 1: Baseline Health Check
Before starting new modifications, establish that the baseline workspace is healthy (and record any pre-existing failures for Step 8):
```bash
uv run python .agents/skills/validate_data_product/scripts/run_validation_gate.py --write-baseline logs/pytest_baseline.log
```
Record any pre-existing failures (if any fail, pass `--baseline-log logs/pytest_baseline.log` to the gate in Step 8); do not run the full suite again before the gate.

### Step 2: Contract-First Source Schema & DDIC Inspection (MANDATORY)
Before drafting your plan or authoring any SQL logic, you MUST inspect the physical source table definitions and data types directly from the conformed upstream layer using `cortex-metadata show` (which automatically fetches from source on demand if missing from local cache; full workspace bulk pre-fetching is NOT recommended):

1. **Inspect Upstream Layer by Architecture & Dependency Binding:**
   * **Conformed Foundation Layer (SAP / Salesforce products):**
     * Products depend on a foundation module in `data.modules.foundations` (read its `moduleId` from `<config_path>`).
     * Inspect conformed typed schema (auto-fetches on cache miss):
       ```bash
       uv run cortex-metadata show --config <config_path> --module-id <foundation_module_id> --table <table_name> --format markdown
       ```
       Default to `--format markdown` (compact; includes the SAP DDIC section). Use `--format yaml` only when you need per-field labels or nested RECORD subfields.
     * ⛔ **NEVER** model product SQL from the raw dataset's schema (uncast ingestion strings, no conformed typing). A raw-source call is only allowed for the SAP DDIC lookup in item 2 (keys and semantics only).
   * **Lakehouse / Delta Sharing Catalogs (BigLake BDC / Analytics Hub):**
     * Products depend on a catalog in `data.modules.catalogs` (read its `moduleId` from `<config_path>`).
     * Inspect catalog schema:
       ```bash
       uv run cortex-metadata show --config <config_path> --module-id <catalog_id> --table <share_or_table_name> --format markdown
       ```
   * **Upstream Data Products (Consumption Products & Reporting Marts):**
     * Products depend on upstream products in `data.modules.products` (read their `moduleId`s from `<config_path>`).
     * Inspect upstream product schema:
       ```bash
       uv run cortex-metadata show --config <config_path> --module-id <upstream_product_module_id> --table <table_name> --format markdown
       ```

2. **SAP DDIC Inspection (MANDATORY if SAP):**
   - Read `.agents/skills/inspect_cortex_metadata/references/sap_ddic.md`.
   - `cortex-metadata show --module-id <foundation_module_id>` (item 1) already merges DDIC from the foundation's raw `dataSourceId`: check the primary keys and the DDIC column details in the output (`tableProperties.primaryKeys` / `columns[].sap` in yaml; the key line and DDIC section in markdown: ABAP type and length, check table, field texts) for every referenced table and use them for keys and semantics.
   - Only when those DDIC details are missing (e.g. the table is not in the foundation yet), run the raw DDIC lookup:
     ```bash
     uv run cortex-metadata fetch --config <config_path> --module-id <sap_data_source_id> --table <raw_table> --strict
     uv run cortex-metadata show --config <config_path> --module-id <sap_data_source_id> --table <raw_table> --format markdown
     ```
     (`<sap_data_source_id>` is the SAP foundation's `dataSourceId` in `<config_path>`.)

3. **Authority order:** the cached schema is the column contract, DDIC gives SAP keys and semantics, annotations give descriptions only (see *Source Metadata: Authority Order* in `AGENTS.md`).

4. **Layer Boundary Invariant:** Remember that Foundation tables are strongly typed. Never assume string dates or string dummy comparisons (`'00000000'`).

5. **Inspect each table once, then read the cache:** the first look at a table is one `show --format markdown` (it fetches on a cache miss). The cache already stores one YAML file per table at `.cortex/cache/<layer>/<module_id>/<table_name>.yaml` (`<layer>` = `foundations`, `raw`, `products` or `catalogs`, with `<module_id>` and `<table_name>` lowercased; `cortex-metadata list` prints the cache path). For later lookups, search or read that file directly instead of re-running `show` or saving extra copies:
   ```bash
   grep -n -i -A3 '<column_name>' .cortex/cache/foundations/<module_id>/<table_name>.yaml
   ```
   Never run a separate `fetch` for a table that is already cached (check with `uv run cortex-metadata list --config <config_path> --module-id <module_id> --table <table_name>` or `show --no-auto-fetch`).

*(Note: Bulk pre-fetching via `uv run cortex-metadata fetch --config <config_path>` is available for offline cache warming, but is not recommended or required.)*


### Step 3: Mandatory Implementation Plan Proposal
Present a structured implementation plan adhering strictly to [plan_template.md](assets/plan_template.md). Your plan MUST contain these 4 explicit section headers in your message to the user (plus the *Standards & Gate Evidence* block from the template):
1. **Goals & Requirements:** Custom namespace (`<custom_namespace>`), target SAP version, and requirements.
2. **Proposed Changes:** Scaffolding paths (`src/data_modules/<custom_namespace>/<source>/products/<data_product_name>/`), annotations, and `README.md`, plus the chosen assertions per table and any `<config_path>` security entries (or "none requested").
3. **Field Mappings & Reasoning:** Source-to-target field mapping table with transformation logic.
4. **Verification Plan:** Path of proposed unit test (`tests/unit/<custom_namespace>/test_<data_product_name>.py`), SQL quality gate audit, local verification (`cortex-compile`, `cortex-build`, `pytest`), and gated Dataform deployment/execution.

> [!CAUTION]
> Even if the user's initial prompt provides complete specifications, table names, or requirements, you MUST ALWAYS present this 4-section implementation plan and wait for the user's confirmation before creating or modifying any workspace files. Never bypass plan presentation.

### Step 4: Scaffolding Directory Structure
> [!CAUTION]
> **NEVER MODIFY FRAMEWORK TEST FILES OR TEST CONFIGS!** These ship with the framework under `tests/` (e.g. `tests/config.unittest.yaml`, `tests/conftest.py`, `tests/common/`, `tests/external/`).
> All configuration for custom namespaces and data products belongs strictly in `<config_path>` (or [assets/config.yaml.md](assets/config.yaml.md)).
> Custom tests only add new files under `tests/unit/<custom_namespace>/`.

Scaffold files strictly within the user's custom namespace. The layout depends on the `builder` declared in `manifest.yaml` (see the source guide). Never add `__init__.py` files anywhere under the namespace; shared Dataform JS helpers belong only in `src/data_modules/<custom_namespace>/includes/` and shared SQL assertion templates only in `src/data_modules/<custom_namespace>/assertions/` (or the product's own `assertions/` folder), never in intermediate `<namespace>/<segment>/` folders.

**4a. `builder: sap_product` (SAP ECC / S/4HANA)**
```
src/data_modules/<custom_namespace>/sap/products/<data_product_name>/
├── annotations/
│   ├── <table_name>.yaml          # shared annotation (fallback)
│   ├── ecc/<table_name>.yaml      # optional ECC-specific override
│   └── s4/<table_name>.yaml       # optional S/4-specific override
├── definitions/
│   ├── <table_name>.js            # shared definition (used for both versions)
│   ├── ecc/<table_name>.js        # ECC-only / ECC override (same file name wins)
│   └── s4/<table_name>.js         # S/4-only / S/4 override
├── manifest.yaml
├── table_settings.default.yaml    # keys: common / ecc / s4
└── README.md
```
* One definition file per output table; the file stem **is** the table name, and the annotation file must use the same stem.
* The builder reads `definitions/*.js` and then `definitions/<sap_version>/*.js` (a version file with the same name replaces the shared one). Annotations are looked up in `annotations/<sap_version>/` first, then `annotations/`.
* Only create `ecc/` / `s4/` folders when the logic actually differs between versions.

**4b. `builder: flat_product` (Salesforce, BigLake/BDC, custom, multi-source)**
```
src/data_modules/<custom_namespace>/<source>/products/<data_product_name>/
├── annotations/<table_name>.yaml
├── definitions/<table_name>.js    # flat - no version sub-folders
├── manifest.yaml
├── table_settings.default.yaml    # flat: <table_name>: {...}
└── README.md
```

**4c. Register the namespace and product in `<config_path>` (MANDATORY)**
A product that is not registered is silently ignored by `cortex-build` / `cortex-compile`. Using [assets/config.yaml.md](assets/config.yaml.md):
1. Add the namespace under `data.namespaces` (`path: ../src/data_modules/<custom_namespace>`) if it is not already there.
2. Add the product under `data.modules.products` with `moduleId`, `modulePath` (`<custom_namespace>.<source>.products.<data_product_name>`), `dataTargetId` and `dependencyBindings`.
3. Every key in the manifest `dependencies:` block must have a matching `dependencyBindings` entry pointing at an existing foundation/product `moduleId`, and `dataTargetId` must exist under `data.datasets`.
4. Show the user the config diff as part of the plan; do not edit any other module entries.

**4d. Author the files from the templates**
> [!IMPORTANT]
> Before writing any `definitions/*.js` or `.sqlx` file, read `.agents/skills/data_modeling_standards/SKILL.md` ([data_modeling_standards](../data_modeling_standards/SKILL.md)) with your file-read tool, plus the source pattern it links for your source. Do not rely on memory or on the summary in this skill.

Pick the template folder by **builder**, then fill in the source-specific values from the source guide (see "Modular Source System Guides" above). Every definition follows the shared [definition rules](assets/definitions_rules.md).

| File | `sap_product` | `flat_product` (Salesforce, BigLake/BDC, custom, multi-source) |
|:---|:---|:---|
| `manifest.yaml` | [sap_product/manifest.yaml.md](assets/sap_product/manifest.yaml.md) | [flat_product/manifest.yaml.md](assets/flat_product/manifest.yaml.md) |
| `table_settings.default.yaml` | [sap_product/table_settings.yaml.md](assets/sap_product/table_settings.yaml.md) | [flat_product/table_settings.yaml.md](assets/flat_product/table_settings.yaml.md) |
| `definitions/<table_name>.js` | [sap_product/definitions.js.md](assets/sap_product/definitions.js.md) | [flat_product/definitions.js.md](assets/flat_product/definitions.js.md) |
| `annotations/<table_name>.yaml` | [annotations.yaml.md](assets/annotations.yaml.md) | [annotations.yaml.md](assets/annotations.yaml.md) |
| `README.md` | [readme.md.md](assets/readme.md.md) | [readme.md.md](assets/readme.md.md) |

BigLake / SAP BDC (Delta Share views): use `builder: flat_product` with `materializationType: view` — see [biglake_bdc.md](references/sources/biglake_bdc.md).

**4e. Row- and Column-Level Security Boundary (when security governance is requested)**
Follow [row_and_column_security.md](references/row_and_column_security.md) for the YAML, the build rules and the deploy order.
- **Never** write `security` blocks, Policy Tag URIs, or IAM principals (`user:`, `group:`, `serviceAccount:`, `domain:`) into `manifest.yaml` or reusable `table_settings.default.yaml` blueprints.
- Configure Tier 1/Tier 2 workspace and domain rules under `data.security` in `<config_path>`, and Tier 3 table overrides via `inlineTableSettings` or a custom `tableSettings` file referenced from `<config_path>` (`target.security` on foundations; `<table_name>.security` on materialized `table` or `incremental` products).
- Never declare explicit `security` on `materializationType: view` models (or target views inside `${ref(...)}` RLS subqueries), and keep `annotations/<table_name>.yaml` complete so Tier 2 column selectors (`matchExact`, `matchSuffix`, `applyIfColumnsExist`) evaluate offline during `cortex-build`.
- If `data.security` already governs the upstream tables, a new materialized table without its own CLS/RLS triggers a `cortex-build` warning (BigQuery does not propagate tags or policies downstream). Cover the new product with a Tier 2 match or Tier 3 override, or record the user's decision to leave it ungoverned.

**4f. Data Quality Assertions (when requested)**
Add an `assertions:` block to each table in `table_settings.default.yaml` (baseline: `unique_key` without columns + `non_null` on the key columns, `blocking: false`), plus the agreed business rules; see [data_quality_assertions.md](references/data_quality_assertions.md#dependency-fan-in-and-the-50-dependency-limit) before enabling `blocking: true` to check dependency fan-in. Custom SQL templates go in the product's `assertions/` folder (or `src/data_modules/<custom_namespace>/assertions/` when shared). Do not change `data.assertionsEnabled` or the severity keys in `<config_path>` unless the user asks.

### Step 5: SQL Modeling Quality Gate Audit (MANDATORY)
After drafting the Dataform `.js` definition, you **MUST** open [data_modeling_standards](../data_modeling_standards/SKILL.md) and conduct a rigorous adversarial audit against the complete [Data Modeling Quality Gate Checklist](../data_modeling_standards/SKILL.md#quality-gate-checklist) before proceeding to tests or builds.

> [!IMPORTANT]
> This quality gate is **MANDATORY**. You must be deeply critical and skeptical of your own work to eliminate confirmation bias, catch silent logic bugs, and ensure full adherence to standards before compilation or testing.

1. **Perform Adversarial Audit:**
   Rigorously evaluate all authored models against every checkpoint in the [Data Modeling Quality Gate Checklist](../data_modeling_standards/SKILL.md#quality-gate-checklist). Do not assume correctness or accept loose approximations—scrutinize the physical source schemas, unique keys, CTE projections, table aliases, and type invariants.

2. **Remediate Findings:**
   If any defects, naming inconsistencies, alias mismatches, or missing filters/invariants are detected, fix them immediately in the code before proceeding to Step 6.

### Step 6: Generate Entity Relationship Diagram (MANDATORY)
Generate the ER diagram (entities, keys, joins, cardinality and grain) from the compiled SQL with `cortex-metadata erd`:
```bash
# The cache holds the compiled SQL, so refresh it after every change to the product
uv run cortex-metadata fetch --config <config_path> --module-id <product_module_id>
uv run cortex-metadata erd --config <config_path> --module-id <product_module_id> --format markdown --no-auto-fetch
```
- Paste the output into `README.md` §5 (`## 5. Entity Relationship Diagram (ERD)`), replacing the previous diagram.
- Every line under **Warnings** is a finding. *Possible fan-out* means a join matches several rows and the missing key columns are not in `uniqueKeys`: fix the join, the filters or `uniqueKeys`. *Not in the metadata cache* means a dependency must be fetched first (`cortex-metadata fetch --config <config_path> --module-id <module_id>`).
- See [generate_er_diagram](../generate_er_diagram/SKILL.md) for other formats (`mermaid`, `json`, `dot`).

### Step 7: Author Custom Python Unit Tests
Create modular unit tests adhering to [test_template.py.md](../create_python_tests/assets/test_template.py.md) under `tests/unit/<custom_namespace>/test_<data_product_name>.py`.

### Step 8: Verification Quality Gate & Active Remediation Loop
> [!CAUTION]
> **MANDATORY QUALITY GATE. DO NOT SKIP.** Before reporting completion, you MUST run the full `validate_data_product` gate and show its ledger. Skipping, shortening or reordering steps, or reporting success while any step fails, counts as a failed task. If a step cannot run (e.g. no GCP access), stop and report it as **BLOCKED**. Never report it as passed.

Read `.agents/skills/validate_data_product/SKILL.md` with your file-read tool, do its Step 1 (structure) and Step 8 (source quirks) reviews, then run its gate script once from the project root:
```bash
uv run python .agents/skills/validate_data_product/scripts/run_validation_gate.py --config <config_path> --module-id <product_module_id> --test-path tests/unit/<custom_namespace>/test_<data_product_name>.py --step1 PASS|FAIL --step1-evidence "<files checked>" --step8 PASS|FAIL --step8-evidence "<checks applied>"
```
If Step 1 had pre-existing test failures, add `--baseline-log <baseline_log>` pointing to the baseline `pytest -q` log taken before your change so pre-existing failures do not fail gate Step 3.
The script runs gate Steps 2-7 (targeted and full `pytest -q`, `cortex-build`, `cortex-compile`, BigQuery dry run `fetch --strict`, ERD grain check) with all logs in files, prints only the ledger (plus the tail of a failing step) and writes it to `logs/validation/<product_module_id>/validation_ledger.md`. Exit code: 0 PASSED, 1 FAILED, 2 BLOCKED, 3 INCOMPLETE. The ledger in the Completion Report is that file, embedded verbatim; never write or edit ledger rows by hand. Do not pass `--create-datasets`; dataset creation belongs to `build_and_deploy_data_product`.

Common failure causes and fixes:
- *Alias mismatch in `incremental.getFilter`*: every alias in `incremental.getFilter(ctx, ["tbl1", "tbl2"])` must exist in the SQL (`FROM ${ctx.ref(...)} AS tbl1`).
- *Unique key mismatch*: `uniqueKeys` passed to `getPublishConfig` must exactly match projected column aliases (e.g. `client_mandt`, `customer_number_kunnr`).
- *Missing audit columns*: project `source_last_updated_at` and `bq_loaded_at`.
- *Missing documentation / ERD*: `README.md` and the ER diagram must exist.
- *Product not built*: the product is missing from `data.modules.products` in the config (Step 4c).
- *Assertion errors*: a rule declares `severity` but `data.assertionSeverities` / `data.defaultAssertionSeverity` are not set; a `unique_key` rule has no `columns` and the model no `uniqueKeys`; an unknown key in a rule (assertion blocks reject unknown keys).
- *Security errors*: explicit `security` on a `view`; an enabled Tier 2 rule matches zero materialized tables; a Tier 3 override of a Tier 2 rule without `allowTableOverride: true`; a `${ref(...)}` RLS lookup that points to a view or a disabled table; no Dataform service account (`targetSettings.serviceAccount` / `data.security.pipelineServiceAccount`) while `autoGrantDataformServiceAccount` is `true`.

After any fix, re-run the gate script until it exits 0 (every ledger row PASS).

### Step 9: Final Completion Report (MANDATORY)
You MUST present a structured completion report titled `# 📋 Completion Report` adhering strictly to [completion_report_template.md](assets/completion_report_template.md). Your report MUST contain these exact section headers:
1. **Deliverables Summary:** Table listing created data product files, config registration, README.md, ER diagram, and unit tests.
2. **Quality Gate Verification:** The contents of `logs/validation/<product_module_id>/validation_ledger.md` written by the gate script, embedded verbatim, with the script's exit code and the *Standards & Gate Evidence* block (Quality Gate Checklist items 1-12 from `data_modeling_standards`, each applied / N/A with evidence). A report without this block is incomplete and must not be presented.
3. **Next Steps:** Guidance for deployment (`build_and_deploy_data_product`) and consuming downstream. If security was configured, include running `uv run cortex-apply-security --config <config_path>` after the first Dataform workflow execution, before granting end users read access.

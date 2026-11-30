---
name: validate_data_product
description: Runs the single, mandatory Cortex quality gate (structure, pytest, cortex-build, cortex-compile, BigQuery dry run, grain and source-quirk audit) for a data product and produces the validation ledger. Use after creating, extending or updating a data product or foundation, and before any deployment.
---

# Validate Cortex Data Product

## Overview
This skill is the **single source of truth** for the Cortex quality gate. Every other skill (create, extend, update, add_source_tables, build_and_deploy) calls this gate instead of defining its own. It uses only side-effect-free commands: local builds and tests plus BigQuery **dry runs** (no data is written, no bytes are billed). It never creates BigQuery datasets and never executes Dataform against BigQuery.

> [!CAUTION]
> **MANDATORY QUALITY GATE. DO NOT SKIP.** Before reporting completion, you MUST run the full `validate_data_product` gate and show its ledger. Skipping, shortening or reordering steps, or reporting success while any step fails, counts as a failed task. If a step cannot run (e.g. no GCP access), stop and report it as **BLOCKED**. Never report it as passed.

---

## Step 0: Check for Custom Organizational Overrides (MANDATORY)

Read every file in `.agents/skills/validate_data_product/custom/` except `.keep` and apply it (instruction files are merged into this workflow; custom scripts are used as they specify). **Custom instructions and scripts take precedence** over this skill. If the folder only holds `.keep`, continue with the steps below. See *Skill Customization & Extensibility* in `AGENTS.md`.

---

## Inputs
* `<config_path>`: the active config file (see AGENTS.md "Active Config File"). Ask the user if more than one config exists.
* `<custom_namespace>`, `<data_product_name>` (or foundation module) under validation.
* **Foundation mode:** when only foundation tables changed (`add_source_tables`), Step 2 (targeted product test) and Step 7 (product grain) are recorded as `N/A` with the reason. Step 6 runs across all configured products (see Step 6). Every other step is still required.

---

## Quality Gate Sequence

Run every step in order. Record each result (command, PASS / FAIL / BLOCKED, evidence) for the ledger in Step 9. On FAIL: fix the root cause, then **restart the gate from Step 1**.

**Run the gate with its script.** Review Steps 1 and 8 yourself, then run Steps 2-7 and write the ledger with one foreground command from the project root:
```bash
uv run python .agents/skills/validate_data_product/scripts/run_validation_gate.py --config <config_path> --module-id <product_module_id> --test-path tests/unit/<custom_namespace>/test_<data_product_name>.py --step1 PASS --step1-evidence "<files checked>" --step8 PASS --step8-evidence "<checks applied>"
```
* Pass `FAIL` instead of `PASS` for a review step that failed. In foundation mode, use `--foundation` and drop `--test-path`. If you accept the Step 7 fan-out warnings, add `--fanout-justification "<reason>"`.
* If the repository already failed tests before your change, pass the `pytest -q` log taken before the change (via `--write-baseline logs/pytest_baseline.log`): `--baseline-log logs/pytest_baseline.log`. Step 3 then fails only on failures that are not in that log, and the ledger notes the pre-existing ones. Never use a baseline taken after your change.
* The script runs the Step 2-7 commands below and stops at the first step that does not pass. It writes every command's output to `logs/validation/<module_id>/step<N>.log` and the ledger to `logs/validation/<module_id>/validation_ledger.md`. Stdout shows only the ledger, the `cortex-build` warnings (review them under Step 1) and the last 40 lines of the failing step's log. Exit code: `0` PASSED, `1` FAILED, `2` BLOCKED (or a usage error, shown on stderr), `3` INCOMPLETE (a review step was not recorded).
* Wait for it once; do not poll its logs or loop on `sleep`. Open a step's log only for the lines you need (e.g. in `logs/validation/<module_id>/step3.log`).
* To rerun a single step while fixing it, run the step command directly (always use `pytest -q`, never `-v`), then rerun the whole gate script.

### Step 1: Structure & Static Review
- `manifest.yaml`, `table_settings.default.yaml` and `annotations/*.yaml` parse and match the builder layout (`sap_product`: `common`/`ecc`/`s4` keys, optional `definitions/{ecc,s4}/`; `flat_product`: flat keys sorted alphabetically with explicit `materializationType`, flat `definitions/`).
- Only schema keys are used. Unknown keys fail the build in `manifest.yaml` (top level: `category`, `builder`, `dependencies`, `displayName`, `description`, `documentation`, `labels`; per dependency: `modulePath`, `supportedVersions`, `tables`) and inside `partitionDetails`, `clusterDetails`, `bigQueryLabels` and `assertions`. A misspelled top-level key of a table entry (e.g. `clusterDetail`) is silently ignored, so check those names by eye.
- Each definition file stem has a matching table settings entry and annotation file; annotation descriptions are filled in. Annotation files use only `description` and `fields` (`name`, `description`, nested `fields`); every `STRUCT` / `ARRAY<STRUCT>` column lists its subfields under nested `fields:` with descriptions; sibling names are unique (case-insensitively); no description ends with `, PK`. An annotation file that fails validation only logs `Failed to load or validate annotations from ...` (or `Invalid annotation format in ...` when the file is not a mapping) and its descriptions are dropped, so treat either warning in the `cortex-build` output as a FAIL.
- `README.md` exists in the product directory with an embedded Mermaid `erDiagram` block (`## 5. Entity Relationship Diagram (ERD)` followed by `## 6. Unit Testing & Validation` and `## 7. Change Log` at the end for custom-namespace products created from create's template; a README cloned from a shipped product by `extend_data_product` keeps the canonical 5-section layout with the ERD under `## 2. Data Assets Catalog` and `## 5. Change Log` last).
- The product is registered in `<config_path>` (`data.modules.products`), and every manifest dependency key has a `dependencyBindings` entry. If `<config_path>` has a `data.namespaces` list, the product's namespace is in it (local custom namespaces with `path`, relative to the `config/` directory); only listed namespaces are indexed.
- Files, columns, CTEs and aliases are `snake_case`; JS helpers are `camelCase`; SQL keywords are UPPERCASE.
- No hardcoded project/dataset IDs: sources come from `moduleContext` / `ctx.ref(...)`, targets from `getPublishConfig`.
- Tables are published through `publisher.publish(...)` with `const publisher = require("includes/publisher.js");`, never Dataform's bare `publish(...)` (a bare call loses the dependency on upstream blocking assertions). Operations likewise use `publisher.operate(...)`, never a bare `operate(...)`.
- Data quality assertions (if the table settings declare `assertions:`): rule names are unique per table, any `severity` is one of `data.assertionSeverities` (a rule with `severity` fails the build when no severities are configured), and every table a rule references (`parentTable`, `${ref(...)}` in custom SQL) is deployed by the foundation or declared in the manifest dependencies.
- `manifest.yaml` and `table_settings.default.yaml` contain **no** customer IAM principals (`user:`, `group:`, `serviceAccount:`, `domain:`, `principal://`, `principalSet://`, `allAuthenticatedUsers`) or project-specific Policy Tag URIs (`projects/.../taxonomies/.../policyTags/...`); any Row- or Column-Level Security settings live in `<config_path>` (`data.security` / `inlineTableSettings` / custom `tableSettings`), target only materialized `table` or `incremental` models (never `view`), reference valid annotated columns, and use materialized tables in `${ref(...)}` RLS subqueries.
- Row- and Column-Level Security (only when `<config_path>` declares `data.security`, see [row_and_column_security.md](../create_data_product/references/row_and_column_security.md)): `cortex-build` (Step 4) fails on a misplaced or misspelled `security` key (product `<table>.security` at the item root, foundation `target.security`), an undefined `policyTag` alias, `security` on a `view`, a `${ref(...)}` RLS lookup on a view, an override of a Tier 2 rule without `allowTableOverride: true`, or an enabled Tier 2 rule that matches zero materialized tables or columns. Treat the build warning that an ungoverned materialized product table reads a governed upstream table as a finding: resolve it or record it as the user's decision. When the product's tables already exist, `uv run cortex-apply-security --config <config_path> --dry-run` (never with `--enable-apis`) previews the Policy Tag and Row Access Policy changes without mutating anything.
- No unresolved placeholders (`<...>` slots or to-do / fix-me notes) in shipped files.

### Step 2: Targeted Unit Tests
```bash
uv run pytest -q tests/unit/<custom_namespace>/test_<data_product_name>.py
```

### Step 3: Full Regression Suite
```bash
uv run pytest -q
```
All custom **and** framework tests must pass. Never edit framework tests or `tests/config.unittest.yaml` to make them pass.

### Step 4: Distribution Build
```bash
uv run cortex-build --config <config_path>
```
> [!IMPORTANT]
> Do **not** add `--create-datasets` here. Dataset creation is a deployment action and is gated in `build_and_deploy_data_product`.

### Step 5: Dataform Compilation
```bash
uv run cortex-compile --config <config_path> --module-id <product_module_id>
```
`--module-id` only shortens the printed summary to the product's actions; the whole workspace is still compiled (omit it in foundation mode). This step also compiles the data quality assertion actions: an assertion that references a table missing from the Dataform graph fails here, not in Step 4.

### Step 6: BigQuery Dry Run (MANDATORY)
Dry-run every model of the product against BigQuery. The fetch first refreshes the product's upstream foundations and data products, and their SQL is inlined as CTEs, so the check works before anything is deployed, including upstream data products that are new in this change. This catches errors that `cortex-compile` cannot see: unknown columns or tables, type mismatches and invalid SQL.
```bash
uv run cortex-metadata fetch --config <config_path> --module-id <product_module_id> --strict
```
* **Foundation mode:** omit `--module-id` so every configured product is dry-run against the changed foundation SQL.
* **PASS:** exit code 0 and no `[WARN] BigQuery dry run failed` lines.
* **FAIL:** a non-zero exit code, or any `[WARN] BigQuery dry run failed for <module>.<table>: <reason>` line. Fix the model and restart the gate from Step 1. Errors such as `Unrecognized name` or `Name XXX not found inside YYY` point to a column that does not exist upstream: check it with `cortex-metadata show --config <config_path> --module-id <module> --table <table>`.
* **BLOCKED:** no GCP access (e.g. `BigQuery client unavailable` or authentication errors). Also BLOCKED: the only failures are `Not found: Table` for a raw source table that does not exist in BigQuery yet (e.g. replication not set up). Record the missing table in the evidence. A `[WARN]` line for an upstream data product's table is a FAIL of that product: fix it first.

### Step 7: Unique Key & Entity Grain
- `uniqueKeys` passed to `getPublishConfig` match the projected column aliases and the true business grain (header vs item vs sub-item).
- Tenant isolation is part of the key (`client_mandt` for SAP; the business `Id` for Salesforce; primary business keys for custom sources).
- 1:N joins do not fan out the grain without a matching `uniqueKeys` expansion or a CTE aggregation.
- Key columns that come from a `LEFT JOIN`ed table are null-guarded (`COALESCE(<col>, '')`), and incremental models with such keys chain the `sql_helper.buildSentinelCleanupPostOp` post-operation (see *Unique Keys* in [core_standards.md](../data_modeling_standards/references/core_standards.md)).
- **Evidence:** run the relationship check on the cache refreshed in Step 6:
  ```bash
  uv run cortex-metadata erd --config <config_path> --module-id <product_module_id> --format json --no-auto-fetch
  ```
  Step 7 FAILS if `warnings` contains any *Possible fan-out* entry that is not fixed or explicitly justified in the ledger, or any non-fan-out `warnings` entry (such as unresolved dependencies or SQL parse errors). Entries in `notes` (fan-out already covered by the grain, derived key columns) are informational. If Step 6 was BLOCKED, record Step 7 as BLOCKED.
- See [Universal Core Standards](../data_modeling_standards/references/core_standards.md).

### Step 8: Source-System Quirks & Audit Columns
- **All:** `source_last_updated_at` and `bq_loaded_at` are projected; every alias passed to `incremental.getFilter` exists in the SQL; no `ARRAY_AGG` / `STRING_AGG` / `ARRAY_CONCAT_AGG` `ORDER BY` uses `ASC NULLS LAST` or `DESC NULLS FIRST` (BigQuery rejects them at runtime).
- **SAP:** `_dataaging` is excluded; amounts are shifted with `tcurx`; dates use `IS NOT NULL` (never `'00000000'`); the debit/credit sign rule from `sap_patterns` is applied; table settings use `common` / `ecc` / `s4` correctly.
- **Salesforce:** `SystemModstamp` (or a qualified `"<alias>.CreatedDate"` on append-only SObjects lacking `SystemModstamp`, e.g. `CaseHistory`) drives `source_last_updated_at`; `incremental.getFilter(ctx, [...], "sfdc")` includes all 1:1 lookup join aliases; `const currency = require("includes/sfdc_currency.js");` uses a top-level `WITH source_currency AS (...)` deduplication CTE; the `IsDeleted` architectural boundary is respected (source-aligned products project `<alias>.IsDeleted AS is_deleted` unfiltered without `WHERE <alias>.IsDeleted IS FALSE` and avoid `"active"` wording in `README.md`/`.yaml` top-level descriptions, whereas consumption products exclude `is_deleted = TRUE` conditionally in 1:N child rollups and filter `WHERE NOT COALESCE(<detail>.is_deleted, FALSE)` in `*_overview` cohorts); and `table_settings.default.yaml` uses canonical `salesforce` `dataformTags` with uniform intra-product schedule cadence.
- **BigLake BDC:** `materializationType: view`.

### Step 9: Validation Ledger & Report (MANDATORY)
Produce the report using [validation_report_template.md](assets/validation_report_template.md). The ledger has **one row per step above** with the exact command, the status and the evidence (test counts, error excerpt, or reason for BLOCKED). The gate passes only if every row is PASS. The ledger is the `validation_ledger.md` written by the gate script: paste it verbatim and never write or edit ledger rows by hand. After any fix, run the script again so the ledger reflects the final state.

> [!NOTE]
> Executing Dataform against BigQuery (`cortex-deploy`, workflow execution) is **not** part of validation. It happens only in `build_and_deploy_data_product`, behind its explicit user approval gates.

---
name: build_and_deploy_data_product
description: Gated promotion pipeline for Cortex data products - validation gate, user-approved dataset creation and Dataform deployment, user-run Console execution and verification, then user-approved Row- and Column-Level Security reconciliation (cortex-apply-security). Use when the user wants to deploy or run a validated data product.
---

# Build and Deploy Cortex Data Product

## Overview
This skill executes the promotion pipeline for Cortex Framework V7 data products: `validate_data_product` gate (includes `cortex-build` and `cortex-compile`) -> user-approved `cortex-build` + `cortex-deploy --create-datasets` -> workflow execution started by the user in the Dataform Console, then verified by the agent -> user-approved `cortex-apply-security` (only when `<config_path>` declares `data.security`) -> optional Knowledge Catalog and Conversational Analytics publishing.

---

## Step 0: Check for Custom Organizational Overrides (MANDATORY)

Read every file in `.agents/skills/build_and_deploy_data_product/custom/` except `.keep` and apply it (instruction files are merged into this workflow; custom scripts are used as they specify). **Custom instructions and scripts take precedence** over this skill. If the folder only holds `.keep`, continue with the steps below. See *Skill Customization & Extensibility* in `AGENTS.md`.

---

## Prerequisites

- **Config:** use `<config_path>` (see *Active Config File* in `AGENTS.md`). If no config exists yet, run `configure_cortex` first.
- **Environment:** on a fresh checkout, or on dependency / import errors, run `uv sync` first.

---

## Pipeline Execution Stages

### Stage 1: Validation Gate (MANDATORY)
> [!CAUTION]
> **MANDATORY QUALITY GATE. DO NOT SKIP.** Before reporting completion, you MUST run the full `validate_data_product` gate and show its ledger. Skipping, shortening or reordering steps, or reporting success while any step fails, counts as a failed task. If a step cannot run (e.g. no GCP access), stop and report it as **BLOCKED**. Never report it as passed.

Run [validate_data_product](../validate_data_product/SKILL.md) (every step) against `<config_path>`, using its gate script `run_validation_gate.py`; the report embeds the ledger file the script writes (`logs/validation/<module_id>/validation_ledger.md`). This includes `cortex-build`, `cortex-compile` and the BigQuery dry run (`cortex-metadata fetch --strict`), all without side effects. Do not continue to Stage 2 unless the script exits `0` (every ledger row is PASS). Errors such as `Name XXX not found inside YYY` mean a referenced column or table does not exist: fix it through `validate_data_product` and check the schema with `cortex-metadata show`.

### Stage 2: Dataset Creation & Remote Dataform Deployment (USER CONFIRMATION REQUIRED)
> [!IMPORTANT]
> **GATE 1: Deployment Permission:** You MUST ask explicit user confirmation before creating BigQuery datasets or deploying files to the target Dataform workspace. Tell the user which datasets and which Dataform repository/workspace will be touched. The datasets include `data.defaultAssertionDataset` (default `dataform_assertions`) in every target project; without `--create-datasets` a missing dataset makes a non-interactive deploy fail. The deploy also deletes remote workspace files and folders the build did not generate, except under `targetSettings.ignoredPaths` (default `definitions/custom`).

Once confirmed, rebuild `dist/`, create any missing target datasets, and deploy:
```bash
uv run cortex-build --config <config_path>
uv run cortex-deploy --config <config_path> --create-datasets
```
`uv run cortex-build-and-deploy --config <config_path> --create-datasets` runs both in one step. It needs the same Gate 1 confirmation.

* **Output:** run each command in the foreground and wait for it once (do not poll logs or loop on `sleep`). Check the exit code and look for `Dataform Workspace URL` in the output.
* **Prompts:** do not add `-y` / `--yes`. It auto-approves the Git deployer's branch-creation and obsolete-file-deletion prompts; pass it only when the user has approved exactly those changes.
* **Security preflight:** when `<config_path>` declares `data.security`, `cortex-deploy` (Dataform targets) also checks that every Policy Tag exists, lives in `data.bigQueryLocation` and belongs to a taxonomy with fine-grained access control enforced. A failure stops the deployment: fix the Policy Tag or `data.security` and redeploy. After a successful deployment it warns that column `policyTags` stay unattached until `cortex-apply-security` runs (Stage 4).

### Stage 3: Execution in the Dataform Console (USER ACTION)
> [!CAUTION]
> **GATE 2: Execution Permission.** Executing the workflow uses billable BigQuery slots and writes to physical tables. The **user** starts the execution in the Google Cloud Console. Do NOT start it yourself: no Dataform API calls, no `dataform run`, no custom scripts. A Console execution appears in the repository's execution history and runs with the credentials selected there.

1. **Give the workspace link.** Build it from `deployment.targets[].targetSettings` in `<config_path>` (`cortex-deploy` also logs it as `Dataform Workspace URL`):
   `https://console.cloud.google.com/bigquery/dataform/locations/<repositoryRegion>/repositories/<repositoryName>/workspaces/<workspaceName>?project=<repositoryProjectId>`
2. **Say exactly what to select** under **Start execution**:
   * **Actions:** the product's actions with **Include dependencies** (first run, or when upstream foundations changed), or **All actions** for a full refresh of the workspace.
   * **Run with full refresh:** required when `uniqueKeys`, partitioning or clustering of an incremental table changed, or when a deployed product's `README.md` asks for a full refresh after a framework upgrade; otherwise leave it off.
   * **Authentication:** the service account in `targetSettings.serviceAccount` if it is set; otherwise the user's own credentials.
3. **Wait for the user** to report the result. On failure, ask for the failed action's name and error message (execution details in the Console), fix it through `validate_data_product`, and redeploy through Stage 2.
4. **Verify materialization** (read-only) for each deployed table in the product's target dataset:
   ```bash
   bq show --schema --format=prettyjson <target_project>:<target_dataset>.<table>
   bq query --use_legacy_sql=false --location=<bigQueryLocation> 'SELECT COUNT(*) AS row_count FROM `<target_project>.<target_dataset>.<table>`'
   ```
   Compare the schema with the projected columns. A row count of 0 is a warning to raise with the user, not a failure.
5. **Check data quality assertions** (skip when `data.assertionsEnabled: false`, which removes all assertion actions). Assertion rules from the table settings run as Dataform actions named `<module_id>_<table>_assert_<rule>` with the tags `data_quality`, `assertion`, `blocking_assertion` or `non_blocking_audit`, and `severity_<value>` when severities are configured. Ask the user for the result of every assertion action of the product. A failed **blocking** assertion also stops the tables that depend on it; a failed non-blocking one does not. Each assertion is a view in `data.defaultAssertionDataset` (default `dataform_assertions`) of the module's target project, and its rows are the violating rows:
   ```bash
   bq query --use_legacy_sql=false --location=<bigQueryLocation> 'SELECT * FROM `<target_project>.<defaultAssertionDataset>.<assertion_name>` LIMIT 20'
   ```
   Report each failure with its blocking flag and a sample of the violating rows. Fix data-logic failures through `validate_data_product` and redeploy through Stage 2. Never disable or delete a rule just to make the execution pass.

### Stage 4: Row- and Column-Level Security Reconciliation (USER CONFIRMATION REQUIRED)
> [!IMPORTANT]
> **GATE 3: Security Change Permission.** You MUST ask explicit user confirmation before running `cortex-apply-security` without `--dry-run`: it patches table schemas and drops Row Access Policies. Show the user the tables from the preview first.

Run this stage only when `<config_path>` declares `data.security`. Without it, `cortex-apply-security` only logs that there is nothing to apply. Dataform creates the Row Access Policies during the execution. `cortex-apply-security` attaches the column Policy Tags (`policyTags`) to the materialized tables and drops stale or disabled Cortex Row Access Policies.

1. **Preview (read-only):**
   ```bash
   uv run cortex-apply-security --config <config_path> --dry-run
   ```
   It runs the API and Policy Tag preflight and logs the planned changes plus `[DRY-RUN] Security reconciliation check completed (N table(s) would be updated).` Do not combine `--dry-run` with `--enable-apis`; the CLI rejects it.
2. **Apply** after Gate 3 confirmation. Add `--enable-apis` only if the user approves enabling the missing APIs that the preflight reported.
   ```bash
   uv run cortex-apply-security --config <config_path>
   ```
   Success logs `Security reconciliation completed successfully (N table(s) updated).`; any error exits with code 1.
3. **Order:** run it after every execution that materializes new governed tables or columns, and after Day-2 security changes (`enabled: false`, `policyTag: null`). The warning `Skipped security reconciliation for N governed table(s) not yet materialized` means the execution has not created those tables yet: execute the workflow (Stage 3) first, then run this stage again. On an initial deployment, advise the user to grant end users read access to the datasets only after this stage has tagged the columns.
4. **Verify** (read-only): `policyTags` appear on the governed columns in `bq show --schema --format=prettyjson <target_project>:<target_dataset>.<table>`, and the Row Access Policies are listed by:
   ```bash
   bq query --use_legacy_sql=false --location=<bigQueryLocation> 'SELECT table_name, row_access_policy_name, filter_predicate FROM `<target_project>.<target_dataset>.INFORMATION_SCHEMA.ROW_ACCESS_POLICIES`'
   ```

### Stage 5: Optional Post-Execution Publishing (USER CONFIRMATION REQUIRED)
Offer these only after the tables exist (Stage 3). Each one creates or updates GCP resources, so ask before running it without `--dry-run`.
* **Knowledge Catalog data products:** registers every enabled product with `syncToKc: true` (default) as a Knowledge Catalog (Dataplex) data product. It needs the BigQuery and Dataplex APIs. `--kc-project-id` defaults to each product's target project. `cortex-kc-sync` is a kept alias.
  ```bash
  uv run cortex-create-kc-data-products --config <config_path> --owner-email <email> [--kc-project-id <project>] --dry-run
  uv run cortex-create-kc-data-products --config <config_path> --owner-email <email> [--kc-project-id <project>]
  ```
* **Conversational Analytics agents and Gemini registration** (`cortex-create-ca-agents`, `cortex-register-gemini-agents`) on the executed products: follow [deploy_conversational_agents](../deploy_conversational_agents/SKILL.md).

---

## Post-Deployment Verification & Report (MANDATORY)

After every deployment attempt, successful or not, you MUST save a deployment report as a markdown artifact following [deployment_report_template.md](assets/deployment_report_template.md). Fill every placeholder, including optional sections such as seeding. Set **Status** truthfully: deployment alone is not execution. The report covers:
* Target GCP Project, Region, and Dataform Repository
* The `validate_data_product` ledger from Stage 1
* Modules, tables and target datasets deployed
* **Workflow Execution:** the Console workspace link, the selection to run (actions, full refresh, authentication), and after execution the result, schema check and row counts; or `Pending (user)` if not run yet
* **Data Quality Assertions:** result of each assertion action (blocking or not) and sample violating rows; or `Disabled (data.assertionsEnabled: false)` / `None configured`
* **Security Reconciliation:** dry-run and apply results of `cortex-apply-security`, Gate 3 approval and the verification; or `N/A (no data.security)` / `Pending`

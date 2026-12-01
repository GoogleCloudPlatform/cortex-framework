---
name: configure_cortex
description: Creates, fills in and validates a Cortex Framework config file (any YAML under config/, default config/config.yaml; build project, BigQuery location, datasets, namespaces, foundation settings, data quality and security switches, Dataform deployment target). Use when setting up a new workspace, when the active config file is missing or has placeholders, when the user wants to change projects, datasets or SAP version. For upgrading an existing installation to a newer release use upgrade_cortex.
---

# Configure Cortex

## Overview
This skill sets up and validates the active config file (`<config_path>`, see AGENTS.md "Active Config File") for Cortex Framework V7. The schema is defined by `config/config.yaml.example` (fully commented reference) and validated by the framework's own config loader. Run all commands from the project root (the folder that contains `config/` and `src/`). Existing installation / version upgrade (e.g. 7.0.x to 7.1.0): use `upgrade_cortex`.

---

## Step 0: Check for Custom Organizational Overrides (MANDATORY)

Read every file in `.agents/skills/configure_cortex/custom/` except `.keep` and apply it (instruction files are merged into this workflow; custom scripts are used as they specify). **Custom instructions and scripts take precedence** over this skill. If the folder only holds `.keep`, continue with the steps below. See *Skill Customization & Extensibility* in `AGENTS.md`.

---

## Interactive Setup Workflow

### Step 1: Discover Active Configuration
- Determine `<config_path>` first: use the file the user named; otherwise list the Cortex config files in `config/` (excluding `config.yaml.example`) and ask which one to use. When creating a new file, ask for the name (default `config/config.yaml`; e.g. `config/dev.yaml` for a second environment).
- Pass `--config <config_path>` to **every** `configure_cortex.py` call below. Without it the script uses `config/config.yaml`.
- If `<config_path>` exists, run `validate` to find what is missing, and read only the sections you need from the file (`configure_cortex.py show` prints the whole file, which is long when it lists every module).
- If the user is moving an existing installation to a newer release (e.g. 7.0.x to 7.1.0), use `upgrade_cortex` instead of filling slots.
- If it does not exist, create it from the example (this keeps all modules from `config/config.yaml.example`):
  ```bash
  uv run python .agents/skills/configure_cortex/scripts/configure_cortex.py --config <config_path> init
  ```
  > [!NOTE]
  > The script rewrites the file with a YAML dumper, so comments from `config/config.yaml.example` are not kept. Keep `config/config.yaml.example` as the commented reference.

### Step 2: Slot-Filling Configuration Parameters
Confirm with the user, in chat, every value below. Never invent project IDs.

| # | Slot | Config key |
|:--|:--|:--|
| 1 | Build project | `buildEnvironment.buildProjectId` |
| 2 | BigQuery location (`US`, `EU` or a region) | `data.bigQueryLocation` |
| 3 | For **each** dataset used by an enabled module: project and dataset name (e.g. `sap_raw`, `sap_foundation`, `sfdc_raw`, `sfdc_foundation`, `product_target`) | `data.datasets[] (id / projectId / datasetId)` |
| 4 | Which source systems are in scope (SAP, Salesforce, …). Disable foundations/products that are not (`enabled: false`) | `data.modules.*[].enabled` |
| 5 | SAP only: SAP version (`ecc` / `s4`) and client (`mandt`) per SAP foundation | `data.modules.foundations[].moduleSettings` |
| 6 | Is CDC managed outside Cortex? If yes: `external: true` and **remove** `dataTargetId` | `data.modules.foundations[].external` |
| 7 | Active namespaces (`path` omitted for installed packages like `cortex`, `cortex_samples`, `cortex_v6_compatibility`; set `path: ../src/data_modules/<name>` for local custom namespaces). The list is a strict allowlist: every enabled module's namespace must be listed; omitting the key auto-discovers installed packages only; `namespaces: []` is a valid empty allowlist, but a `namespaces:` key without a value (e.g. every entry commented out) is rejected; names must be valid Python identifiers that are not reserved (`common`, `tools`, `data_modules`, `dataform_includes`, `tests`, stdlib or installed package names) | `data.namespaces[] (name / optional path)` |
| 8 | Dataform repository project, region, repository name, workspace, optional service account (email, an optional `serviceAccount:` prefix is stripped), optional `ignoredPaths` (default `["definitions/custom"]`: workspace paths that deploy never deletes). A `type: git` target can push the build to a Git repository instead (see `config/config.yaml.example`) | `deployment.targets[0].targetSettings` |
| 9 | Data quality: keep all Dataform assertions on (default `true`) or switch them off; assertion dataset (default `dataform_assertions`, created in every project that hosts a target dataset); optional severity vocabulary (`assertionSeverities` and `defaultAssertionSeverity` are set together or not at all) | `data.assertionsEnabled`, `data.defaultAssertionDataset`, `data.assertionSeverities`, `data.defaultAssertionSeverity` |
| 10 | Row- and Column-Level Security: off unless the user opts in. If yes: master switch, Policy Tag aliases, Tier 2 domain rules, and a pipeline service account when `autoGrantDataformServiceAccount` is `true` (default) and slot 8 has no service account. Per-table (Tier 3) rules are product work, see [row_and_column_security.md](../create_data_product/references/row_and_column_security.md) | `data.security` |
| 11 | Conversational Analytics agents and Gemini registration: optional; configure them with `deploy_conversational_agents` | `conversationalAnalytics`, `gemini` |

### Step 3: Write the Values
Use the non-interactive actions (one call per value):
```bash
uv run python .agents/skills/configure_cortex/scripts/configure_cortex.py --config <config_path> set buildEnvironment.buildProjectId <build_project>
uv run python .agents/skills/configure_cortex/scripts/configure_cortex.py --config <config_path> set data.bigQueryLocation <location>
uv run python .agents/skills/configure_cortex/scripts/configure_cortex.py --config <config_path> set-dataset sap_raw --project <project> --dataset <dataset>
uv run python .agents/skills/configure_cortex/scripts/configure_cortex.py --config <config_path> set-module erp moduleSettings.sapVersion s4
uv run python .agents/skills/configure_cortex/scripts/configure_cortex.py --config <config_path> set-module erp moduleSettings.mandt 100
uv run python .agents/skills/configure_cortex/scripts/configure_cortex.py --config <config_path> set-module sfdc enabled false
uv run python .agents/skills/configure_cortex/scripts/configure_cortex.py --config <config_path> set deployment.targets.0.targetSettings.repositoryProjectId <repo_project>
uv run python .agents/skills/configure_cortex/scripts/configure_cortex.py --config <config_path> set data.assertionsEnabled false
```
All actions take `--config <config_path>` (before or after the action; the script default is `config/config.yaml`, so always pass it). A human user can instead run the interactive `wizard` action in their own terminal. `set` writes one scalar per call (list items by index, e.g. `data.assertionSeverities.0`); copy nested blocks (`data.security`, `conversationalAnalytics`, `gemini`, a `git` target) from the commented examples in `config/config.yaml.example` into `<config_path>` and edit them there.

### Step 4: Validate Configuration
```bash
uv run python .agents/skills/configure_cortex/scripts/configure_cortex.py --config <config_path> validate
```
This runs the framework's config loader (module paths, dataset references, SAP version support, external-foundation rules, the namespace allowlist, assertion severities, `data.security` rules, `conversationalAnalytics` / `gemini` agent references) plus placeholder and ID-format checks. Unknown keys are errors in 7.1.0. Fix every `[ERROR]` line and re-run until the result is `[PASS]`. Review `[WARN]` lines with the user. An error about a `generic` deployment target or a namespace `path` warning means the file still has 7.0.x content: use `upgrade_cortex`.

### Step 5: Configuration Summary Report (MANDATORY)
Present a summary following [config_report_template.md](assets/config_report_template.md): environment, one row per dataset, namespaces, foundations, data quality / security / agent settings, deployment target and the validation output.

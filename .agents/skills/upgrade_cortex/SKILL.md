---
name: upgrade_cortex
description: Upgrades an existing Cortex Framework installation (config files, custom namespaces, custom table settings, deployed Dataform workspace) to a newer release with a reviewed upgrade ledger of current state vs target - 7.0.0 / 7.0.1 / 7.0.2 to 7.1.0 through a verified migration map and upgrade_config.py, other version pairs and downgrades derived from git history. Use when the user wants to upgrade (or downgrade) Cortex, migrate an older config.yaml, or check what a new release changes in their Dataform pipeline.
---

# Upgrade Cortex

## Overview
Use this workflow when the user has an installation (config files, custom namespaces, custom table settings, a deployed Dataform workspace) and wants a newer release. For 7.0.0, 7.0.1 or 7.0.2 to 7.1.0 (the fast path) the three 7.0 releases share one config schema, so one verified migration map applies: [config_upgrade_7_0_to_7_1.md](references/config_upgrade_7_0_to_7_1.md). For any other pair of versions, derive the migration from git history as described in [upgrade_any_version.md](references/upgrade_any_version.md) and combine it with the map where they overlap. The result is an upgrade ledger of current state vs the target version that the user approves row by row. Do not modify existing files, datasets or the Dataform workspace before that approval (`upgrade_config.py apply --output <new_config_path>` writes a separate draft copy and never touches `<config_path>`). Run commands in the foreground and wait for each one once; do not poll a background log or loop on `sleep`. Run all commands from the project root (the folder that contains `config/` and `src/`) and pass `--config <config_path>` (see AGENTS.md "Active Config File") to every call. The final check hands back to `configure_cortex` (`configure_cortex.py validate`).

---

## Step 0: Check for Custom Organizational Overrides (MANDATORY)

Read every file in `.agents/skills/upgrade_cortex/custom/` except `.keep` and apply it (instruction files are merged into this workflow; custom scripts are used as they specify). **Custom instructions and scripts take precedence** over this skill. If the folder only holds `.keep`, continue with the steps below. See *Skill Customization & Extensibility* in `AGENTS.md`.

---

## Upgrade Workflow

### U1: Establish the Starting Point
- **Versions and path:** detect the source and target versions, resolve both to git refs and choose the fast path or the git-derived path ([upgrade_any_version.md](references/upgrade_any_version.md) sections 1 to 3). Both source and target must be Cortex 7 (`>= 7.0.0`): if either is below `7.0.0`, stop and tell the user that pre-7.0 versions are outside this upgrade workflow. A target older than the source (within `>= 7.0.0`) is a downgrade: warn and follow section 6 of that reference. State the detected source → target versions and the chosen path in your first reply and in the ledger header. The installed code version is `version` in `pyproject.toml` at the project root. The 7.1.0 code must be installed the way the user installed 7.0.x (keeping `config/`, custom namespaces and custom table settings files), followed by `uv sync`, before the core checks below are meaningful. Ask the user to commit or back up the project first.
- **Inventory:** every Cortex config file in `config/`, the local custom namespaces (`data.namespaces` entries with `path`, and folders under `src/data_modules/` other than `cortex`, `cortex_samples`, `cortex_v6_compatibility`), every `tableSettings` file, and the deployment targets.

### U2: Plan the Config Upgrade
```bash
uv run python .agents/skills/upgrade_cortex/scripts/upgrade_config.py --config <config_path> plan
```
`plan` is read-only. Show its ledger table to the user in your reply (it is the input for the U3 gate). It prints a ledger table (area, key, current, 7.1.0, action, automatic or not, risk, approval) and runs the core config loader on the migrated copy (which emits `WorkspaceResolver` `WARNING` logs for stale `table`/`view` → `incremental` overrides, verbatim full-copy product overrides, and dropped foundation assertions). It covers the config keys of section 2 of the migration map and scans the local custom namespaces and table settings files for the checked items of sections 3 and 4 (manifest `type:` and unknown keys, legacy builder aliases, local `builder.py` / `common.registry`, `__init__.py`, `getFilter` third arguments, legacy `partitionType`). Review the remaining rows of sections 3 to 5 by hand, in particular trimming copied product table settings files to sparse overrides and removing stale `materializationType: incremental` overrides on `sales_document_flow` (which fails Dataform compilation in 7.1.0 without `uniqueKeys`). Outside the fast path, add the git-derived rows ([upgrade_any_version.md](references/upgrade_any_version.md) sections 4 and 5) to the same ledger; without git history, say so in the ledger (section 7).

### U3: Write Draft Copy & Approve Changes (GATE)
`apply` writes a separate draft copy (e.g. `config/config.7_1.yaml`, in the same folder so relative paths still resolve) with every `Auto: yes` change and never edits `<config_path>` (it refuses an `--output` that is the `--config` file, even with `--force`):
```bash
uv run python .agents/skills/upgrade_cortex/scripts/upgrade_config.py --config <config_path> apply --output <new_config_path>
```
You may run `apply --output <new_config_path>` (a new file, never `<config_path>`) alongside `plan` to produce a validated draft copy (`configure_cortex.py validate`). Never pass `<config_path>` as `--output` and never use `--force` to replace it; `apply` refuses to overwrite another existing file unless `--force` is passed.

Show the `plan` ledger (and `<new_config_path>`) and ask the user to approve every row marked `Approval needed: yes` that changes the config or custom files (namespace allowlist, assertions default, table settings rewrites, builder ports). **Stop here and wait for the user's answer before editing any existing files** (custom `tableSettings`, custom namespaces, or replacing `<config_path>`). If the user rejected any `Auto: yes` row at U3, revert that change in `<new_config_path>` after approval. Then make the approved manual changes in `<new_config_path>`, in custom table settings files and in custom namespaces, and validate `<new_config_path>` with `configure_cortex` (`configure_cortex.py validate`, its Step 4) until it passes. Comments are not kept (the script rewrites the file with a YAML dumper). The user decides when the migrated copy replaces `<config_path>`.

### U4: Inspect the Deployed Pipeline
Build the migrated config and compare the output with the deployed Dataform workspace:
```bash
uv run cortex-build --config <new_config_path>
uv run python .agents/skills/upgrade_cortex/scripts/upgrade_config.py --config <new_config_path> inspect-dataform --output-dir dist
```
`inspect-dataform` is read-only. For every enabled `dataform` target it reports whether the workspace was built by 7.0.x or 7.1.x and prints a summary table counting the files that `cortex-deploy` would upload, overwrite, **delete** and keep (`ignoredPaths`), followed by the full list of files it would delete. Add these rows to the ledger, plus the new `dataform_assertions` dataset per target project (`bq ls --project_id <target_project>` shows whether it exists) and the custom products to re-check with the `validate_data_product` gate.

### U5: Ledger Approval Before Deployment (GATE)
Present the complete ledger following [upgrade_ledger_template.md](assets/upgrade_ledger_template.md). Ask the user to approve the remaining `Approval needed: yes` rows (files deleted from the Dataform workspace, new datasets, full refreshes of changed tables — including `--vars='cortex_full_refresh=...'` when `data.security` is enabled). Move or protect every hand-written workspace file the user wants to keep before deploying.

### U6: Hand Over
Deploy only through `build_and_deploy_data_product` (its gates cover dataset creation, including `dataform_assertions`, and the deployment). Afterwards: `cortex-apply-security` when `data.security` is configured, and Conversational Analytics agents with `deploy_conversational_agents`. Before handing over, run the final check of the migrated config with `configure_cortex`:
```bash
uv run python .agents/skills/configure_cortex/scripts/configure_cortex.py --config <new_config_path> validate
```
Finish with the completed upgrade ledger as the report.

---
name: using_cortex_skills
description: Discovers and invokes Cortex agent skills. Use when starting a session or when you need to discover which skill applies to the current task.
---

# Using Cortex Skills

## Overview

Cortex Agent Skills is a collection of engineering workflow skills designed specifically for configuring, building, validating, and deploying data products in Cortex Framework V7. This meta-skill helps you discover and apply the right skill for your current task.

---

## Step 0: Check for Custom Organizational Overrides (MANDATORY)

Read every file in `.agents/skills/using_cortex_skills/custom/` except `.keep` and apply it (instruction files are merged into this workflow; custom scripts are used as they specify). **Custom instructions and scripts take precedence** over this skill. If the folder only holds `.keep`, continue with the steps below. See *Skill Customization & Extensibility* in `AGENTS.md`.

---

## Skill Discovery

When a task arrives, identify the development phase and apply the corresponding skill (skill folder names in `.agents/skills/`):

```
Task arrives
    │
    ├── Setup / change / validate the active config file (projects, datasets, SAP version)? ─→ configure_cortex
    │
    ├── Upgrade a config / Dataform pipeline to a newer release? ───────────────→ upgrade_cortex
    │
    ├── Look up table schemas, columns, lineage, or search metadata? ───────────→ inspect_cortex_metadata
    │
    ├── Inspect SAP dictionary (DDIC) fields, keys, check tables? ──────────────→ inspect_cortex_metadata
    │
    ├── Add or change a foundation table (SAP, Salesforce, BigLake, AH)? ───────→ add_source_tables
    │
    ├── Data product work? ── see "create vs extend vs update" below ──────────→ create_data_product
    │                                                                             extend_data_product
    │                                                                             update_data_product
    │
    ├── Validate / test / audit a product or foundation (quality gate)? ────────→ validate_data_product
    │
    ├── Write Python unit tests for a product? ─────────────────────────────────→ create_python_tests
    │
    ├── Deploy to Dataform / run the pipeline? ─────────────────────────────────→ build_and_deploy_data_product
    │
    ├── Conversational Analytics agent / register agents in Gemini? ────────────→ deploy_conversational_agents
    │
    ├── Report / dashboard / visualization on Cortex data (Data Studio only)? ─→ create_bi_report
    │
    ├── ER diagram / data model graph? ─────────────────────────────────────────→ generate_er_diagram
    │
    ├── Review a model against modeling standards? ─────────────────────────────→ data_modeling_standards
    │
    └── Create a new skill or custom override rules? ───────────────────────────→ create_skill
```

### Create vs extend vs update

| Situation | Skill |
|:---|:---|
| Brand-new product that does not exist yet (any source) | `create_data_product` |
| Add fields/logic to a **standard `cortex` product** (e.g. `cortex.sap.products.customers`) | `extend_data_product` — clones it into the custom namespace; **never** edit files under `src/data_modules/cortex/` |
| Change an **existing custom-namespace product** (fields, logic, settings) | `update_data_product` — starts with downstream impact analysis |
| Unsure whether the product exists | Check `data.modules.products` in `<config_path>` and `uv run cortex-metadata show --config <config_path> --module-id <module_id>` first |

> [!IMPORTANT]
> Every create / extend / update / add_source_tables task ends with the **mandatory** `validate_data_product` gate. Deployment (`build_and_deploy_data_product`) only starts after that gate has passed.
> Before writing any data product SQL (definitions/*.js or .sqlx), read .agents/skills/data_modeling_standards/SKILL.md; never report completion without the validate_data_product ledger.

Global switches live in `<config_path>` (`configure_cortex`): `data.assertionsEnabled` for all data quality assertions and `data.security` for Row- and Column-Level Security; per-table assertions and security overrides are part of the product work. Conversational Analytics agents (`deploy_conversational_agents`) need the referenced data products deployed **and executed** first.

Reports and dashboards on Cortex data are built **only** in Data Studio with `create_bi_report`: route there directly, never ask the user to choose a deliverable type and never offer custom web dashboards, LookML or other BI tools.

---

## Core Operating Behaviors

These behaviors apply at all times, across all skills. They are non-negotiable.

### 1. Surface Assumptions

Before implementing any changes, explicitly state your assumptions:

```
ASSUMPTIONS I'M MAKING:
1. [assumption about requirements]
2. [assumption about data foundation / tables]
3. [assumption about target environment / configuration]
→ Correct me now or I'll proceed with these.
```

Don't silently fill in ambiguous requirements. Surface uncertainty early — it's cheaper than rework.

### 2. Manage Confusion Actively

When you encounter inconsistencies, conflicting requirements, or unclear specifications:

1. **STOP.** Do not proceed with a guess.
2. Name the specific confusion.
3. Present the tradeoff or ask the clarifying question.
4. Wait for resolution before continuing.

**Bad:** Silently picking one interpretation and hoping it's right.
**Good:** "I see X in the spec but Y in the existing code. Which takes precedence?"

### 3. AI Development & Research Rules

*   **Working Directory & Skill Paths:** Run all commands from the project root (the folder containing `config/` and `.agents/`). Skills live in `.agents/skills/`; run skill scripts with `uv run python .agents/skills/<skill>/scripts/<script>.py`. Never write project artifacts (data modules, config, tests) into `.agents/`.
*   **Active Config File:** Before the first tool call, determine `<config_path>` (the config file the user works with, which may differ from the tools' default file) as described in `AGENTS.md` "Active Config File", and pass `--config <config_path>` to every `cortex-*` command and skill script.
*   **No Hallucination:** Do not hallucinate business logic or SAP table fields.
*   **SAP Target Version & Live System Inspection:** When implementing (authoring) SAP-related data models (`create_data_product`, `extend_data_product`, `update_data_product`, `add_source_tables`):
    - You **MUST** establish whether the data product targets **ECC**, **S/4HANA**, or **Both**. Read it from `<config_path>` first (`moduleSettings.sapVersion` of the enabled SAP foundations) and confirm it in one line; ask an open question only when the config has no SAP foundation version, the enabled SAP foundations differ, or the product must support both. Proper implementation is impossible without the target version.
    - Do **not** raise the SAP version for work that does not author SAP models (for example reports with `create_bi_report`, Salesforce-only or BDC-only work, metadata lookups).
    - You **MUST** retrieve the exact field schemas, data types, key flags, and check table relations for **all** involved SAP tables directly from the replicated SAP Data Dictionary (DDIC) tables in BigQuery using `inspect_cortex_metadata` (`.agents/skills/inspect_cortex_metadata/references/sap_ddic.md`; via `uv run cortex-metadata fetch --config <config_path> --module-id <sap_data_source_id> --table <raw_table> --strict`, then `show` with the same flags and `--format yaml`).
    - You **MUST** explicitly identify and document any structural, field name, or data type differences between ECC and S/4HANA, and handle these differences explicitly in your plan and code (e.g., using version-specific directories like `annotations/ecc/` and `annotations/s4/`, or conditional SQL logic).
*   **Extensibility & Namespace:** Custom development **MUST** prefer custom namespaces (e.g., `custom`, `myorg`). If the user has not explicitly specified a namespace, you **MUST** ask for a custom namespace before proposing a plan or writing code. Proceed with the standard `cortex` namespace **ONLY** after explicitly warning the user of overwrite/upgrade conflicts and getting their explicit confirmation.
*   **Verify Foundations:** NEVER assume a field exists in the foundation. You **MUST** verify all required tables are enabled in the foundation's table settings (the custom `tableSettings` file referenced in `<config_path>`, or else `src/data_modules/cortex/<source>/foundations/<source>/table_settings.default.yaml`) and that the columns exist, using `uv run cortex-metadata show --config <config_path> --module-id <foundation_module_id> --table <table_name>`.
*   **Python Environment & Dependencies:** If running python tools or scripts fails due to missing packages or env errors, you **MUST** run `uv sync` in the project root first, and then run the script again with `uv run python ...` (never call `.venv/bin/python` or `python3` directly).

### 4. Code Structure & File Formats

*   **Language & Engine:** Cortex V7 uses Dataform. All data models must be written as Dataform `.js` files.
*   **Target Paths:**
    *   Data Product code goes under `src/data_modules/<namespace>/<source>/products/<type>/` (layout depends on the builder; see `create_data_product` Step 4).
    *   Data Products are registered in `<config_path>` (`data.namespaces` + `data.modules.products`). There is no per-product config folder; optional table-settings overrides are files referenced via the module's `tableSettings` key, relative to the config file.
    *   Data Foundation elements belong under `src/data_modules/<namespace>/<source>/foundations/<source>/`

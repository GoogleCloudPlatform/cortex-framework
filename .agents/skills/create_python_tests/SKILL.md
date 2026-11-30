---
name: create_python_tests
description: Authors and runs pytest unit tests that compile the Dataform project and assert keys, joins, filters and projected columns of a data product. Use when a data product needs new or updated unit tests, or when the validate_data_product gate asks for them.
---

# Create Python Unit Tests for Cortex Data Products

## Overview
This skill guides authoring automated Python unit tests using `pytest` and `sqlglot` to verify Dataform SQL models offline without connecting to live BigQuery.

---

## Step 0: Check for Custom Organizational Overrides (MANDATORY)

Read every file in `.agents/skills/create_python_tests/custom/` except `.keep` and apply it (instruction files are merged into this workflow; custom scripts are used as they specify). **Custom instructions and scripts take precedence** over this skill. If the folder only holds `.keep`, continue with the steps below. See *Skill Customization & Extensibility* in `AGENTS.md`.

---

## Test Execution & Authoring Sequence

### Step 1: Baseline Verification
Always start by verifying that the existing test baseline is healthy:
```bash
uv run python .agents/skills/validate_data_product/scripts/run_validation_gate.py --write-baseline logs/pytest_baseline.log
```

> [!TIP]
> Always use `pytest -q` (never `-v`). If a command runs in the background, wait for it once; do not poll its log repeatedly or loop on `sleep`.

### Step 2: Follow Modular Test Template
> [!CAUTION]
> **NEVER MODIFY FRAMEWORK TEST FILES OR TEST CONFIGS!** These ship with the framework under `tests/` (e.g. `tests/conftest.py`, `tests/common/`, `tests/dataform_includes/`, `tests/external/`, `tests/tools/`).
> All configuration for custom namespaces and data products belongs strictly in `<config_path>`.
> Unit tests must adhere to [test_template.py.md](assets/test_template.py.md) which independently resolves `<config_path>` (`ConfigLoader.load_and_resolve`), builds it with `DataformWorkspaceBuilder` in an ephemeral workspace (foundation metadata providers stubbed, so no BigQuery access is needed) and compiles it with `DataformCompiler`.

When creating a unit test file under `tests/unit/<custom_namespace>/test_<data_product_name>.py`, you MUST adhere to [test_template.py.md](assets/test_template.py.md):
- Set `CONFIG_FILE_PATH` to the configuration file path decided with the user (defaulting to `<config_path>`).
- Set `SOURCE` (`sap`, `sfdc`, `bdc` or `custom`), `EXPECTED_TYPE` (`incremental`, `table` or `view`) and `EXPECTED_UNIQUE_KEY` (the `uniqueKeys` passed to `getPublishConfig`, in order). The checks read `type` and `uniqueKey` from the **compiled** Dataform action, not from text matching. Keep the logical type when `data.security` (RLS/CLS) governs the table: Cortex then compiles the `table` / `incremental` model as a Dataform `operation`, and the template accepts that automatically (checking the key columns in the MERGE script instead of `uniqueKey`).
- Implement the 5 modular test functions:
  1. `test_target_model_compiled()` – The model compiles with the expected action `type` (BDC: `view`).
  2. `test_projected_schema_columns()` – Business and mandatory audit columns exist (`source_last_updated_at`, `bq_loaded_at`).
  3. `test_unique_key_grain_and_client_isolation()` – The compiled `uniqueKey` equals `EXPECTED_UNIQUE_KEY`, every key column is projected, and for SAP the client column (`client_mandt` / `client_rclnt`) is part of the key.
  4. `test_source_joins_and_filters()` – Source tables are read (via the action's dependencies); SAP excludes `_dataaging`.
  5. `test_documentation_and_erd_diagram_exist()` – Verifies product `README.md` and ER diagram (`.mmd` or embedded mermaid) exist.




### Step 3: Execute Targeted & Full Quality Gate & Active Remediation
```bash
# 1. Run the newly created data product test
uv run pytest -q tests/unit/<custom_namespace>/test_<data_product_name>.py

# 2. Once the new test passes, run the full regression suite once
uv run pytest -q
```

> [!IMPORTANT]
> **ZERO-FAILURE QUALITY GATE & AUTOMATIC REMEDIATION LOOP:**
> You MUST NOT conclude your work while any tests are failing.
> If ANY test fails during `pytest`:
> 1. Read the exact failure traceback from the pytest output.
> 2. Fix the corresponding `.js`, `.yaml`, or test files.
> 3. Re-run only the failing tests (`uv run pytest -q <test_file>::<test_name>`), then the full suite once more, until **100% of tests PASS with 0 failures**.


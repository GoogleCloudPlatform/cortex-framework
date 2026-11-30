# Data Product Validation Report

> [!IMPORTANT]
> **Validation Target:**
> *   **Module ID:** `[MODULE_ID]`
> *   **Active Config File:** `[CONFIG_FILE_PATH]`
> *   **Build Project ID:** `[BUILD_PROJECT_ID]`
> *   **Target Dataset:** `[TARGET_DATASET_ID]`

**Gate result:** `[PASSED / FAILED / BLOCKED]`

---

## 📋 Validation Ledger

One row per `validate_data_product` step. Status is `PASS`, `FAIL` or `BLOCKED` (`N/A` only for Steps 2 and 7 in foundation mode) — never leave a row empty and never mark a step PASS that did not run.

Paste `logs/validation/<module_id>/validation_ledger.md`, written by `run_validation_gate.py`, here verbatim (gate result line plus table); the rows below only show its shape. A `NOT RUN` or `PENDING` row means the gate is incomplete.

| Step | Check | Command / Method | Status | Evidence |
| :--- | :--- | :--- | :--- | :--- |
| **1** | Structure & static review | manual review + config check | `[PASS/FAIL/BLOCKED]` | `[files checked, issues fixed]` |
| **2** | Targeted unit tests | `uv run pytest -q tests/unit/<ns>/test_<product>.py` | `[PASS/FAIL/BLOCKED]` | `[X passed / Y failed]` |
| **3** | Full regression suite | `uv run pytest -q` | `[PASS/FAIL/BLOCKED]` | `[X passed / Y failed]` |
| **4** | Distribution build | `uv run cortex-build --config <config>` | `[PASS/FAIL/BLOCKED]` | `[summary or error excerpt]` |
| **5** | Dataform compilation | `uv run cortex-compile --config <config> --module-id <product>` | `[PASS/FAIL/BLOCKED]` | `[summary or error excerpt]` |
| **6** | BigQuery dry run | `uv run cortex-metadata fetch --config <config> --module-id <product> --strict` | `[PASS/FAIL/BLOCKED]` | `[models dry-run, failures or reason]` |
| **7** | Unique key & grain | `uniqueKeys` review + `cortex-metadata erd --format json` | `[PASS/FAIL/BLOCKED]` | `[grain statement, fan-out warnings]` |
| **8** | Source quirks & audit columns | review against Step 8 checklist | `[PASS/FAIL/BLOCKED]` | `[checks applied]` |

> [!CAUTION]
> If any row is **FAIL**, fix the root cause and re-run the gate from Step 1. If any row is **BLOCKED**, stop and tell the user what is needed (e.g. GCP access) — do not report the gate as passed.

---

## 📊 Logs

### Tests
```
[Pytest summary lines; for a failure, the failing test's excerpt from logs/validation/<module_id>/step2.log or step3.log]
```

### Build, Compile & Dry Run
```
[cortex-build warnings printed by the gate script; for a failure, the tail of the failing step's log]
```

---

## 🚀 Next Steps
*   **Gate PASSED:** propose deployment with the `build_and_deploy_data_product` skill (it has its own user approval gates).
*   **Gate FAILED / BLOCKED:** list the remaining fixes or the missing prerequisite.

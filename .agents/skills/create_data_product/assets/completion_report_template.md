# 📋 Completion Report

**Status:** `[✅ Complete: every gate row PASS / ❌ Incomplete: gate FAILED at Step N / ⛔ Blocked: <reason>]`

> [!IMPORTANT]
> **Data Product Metadata:**
> *   **Skill:** `[create_data_product / extend_data_product / update_data_product]`
> *   **Module ID:** `[DATA_PRODUCT_ID]`
> *   **Module Type:** `[MODULE_TYPE]` *(e.g., my_company.purchasing_organizations)*
> *   **Target Namespace:** `[NAMESPACE]` *(custom namespace, never `cortex`)*
> *   **Builder:** `[BUILDER]` *(sap_product or flat_product)*
> *   **Dependencies:** `[DEPENDENCY_BINDINGS]` *(binding → module, e.g. sapModule → erp, sfdcModule → sfdc)*
> *   **Source Variants:** `[SOURCE_VARIANTS]` *(SAP: ecc, s4 or both; otherwise "single variant")*
> *   **Active Config File:** `[CONFIG_PATH]`

---

## 1. Deliverables Summary

| Asset / File | Path | Change | Description |
| :--- | :--- | :--- | :--- |
| **Manifest File** | [manifest.yaml](file:///[MANIFEST_PATH]) | `[Created / Updated / Unchanged]` | Module metadata and dependencies |
| **JS Definitions** | [[DEFINITIONS_FILE_NAME]](file:///[DEFINITIONS_PATH]) | `[Created / Updated]` | Dataform query logic and materialization |
| **Table Settings** | [table_settings.default.yaml](file:///[TABLE_SETTINGS_PATH]) | `[Created / Updated / Unchanged]` | Materialization, clustering, partitioning and assertions |
| **Annotations File** | [[ANNOTATIONS_FILE_NAME]](file:///[ANNOTATIONS_PATH]) | `[Created / Updated]` | Column-level documentation |
| **Config Registration** | [[CONFIG_FILE_NAME]](file:///[CONFIG_PATH]) | `[Added / Updated / Unchanged]` | `data.modules.products` entry and `dependencyBindings` |
| **Readme Document** | [README.md](file:///[README_PATH]) | `[Created / Updated]` | Product documentation and change log |
| **Python Test File** | [[TEST_FILE_NAME]](file:///[TEST_PATH]) | `[Created / Updated]` | Unit tests for keys, filters and projected fields |
| **ER Diagram** | [[ER_DIAGRAM_FILE_NAME]](file:///[ER_DIAGRAM_PATH]) | `[Created / Updated]` | Entity-relationship diagram and grain |

### Sources & Materialization
*   **Source Tables Referenced:** `[each table with its dependency key, e.g. sapModule: kna1 (Customers), sfdcModule: account (Accounts)]`
*   **Target Dataset:** `[TARGET_DATA_PRODUCT_DATASET]`
*   **Materialization:** `[table / view / incremental]` *(note if a full refresh is required at the next execution, and why)*
*   **Data Quality Assertions:** `[rules per table and blocking flag, or "none"]`
*   **Row- and Column-Level Security:** `[Tier 2 rules / Tier 3 overrides in <config_path>, or "none"]`

---

## 2. Quality Gate Verification (`validate_data_product` ledger)

Embed the ledger file written by the `validate_data_product` gate script (`logs/validation/[DATA_PRODUCT_ID]/validation_ledger.md`) verbatim. Never write or edit ledger rows by hand. Every row must be PASS (script exit code 0) before **Status** may say "Complete"; a BLOCKED row means the task is not complete.

*   **Gate command:** `uv run python .agents/skills/validate_data_product/scripts/run_validation_gate.py --config [CONFIG_PATH] --module-id [DATA_PRODUCT_ID] ...`
*   **Exit code:** `[0 PASSED / 1 FAILED / 2 BLOCKED / 3 INCOMPLETE]`

`[CONTENTS OF logs/validation/[DATA_PRODUCT_ID]/validation_ledger.md]`

### Standards & Gate Evidence (REQUIRED; a report without this block is incomplete and must not be presented)

*   **Skills read with the file-read tool:** `data_modeling_standards/SKILL.md` `[yes/no]`, `validate_data_product/SKILL.md` `[yes/no]`
*   **Quality Gate Checklist** ([data_modeling_standards](../../data_modeling_standards/SKILL.md#quality-gate-checklist)):

| # | Item | Applied / N/A | Evidence (file:line, command output) |
| :--- | :--- | :--- | :--- |
| 1-12 | `[one row per checklist item]` | `[Applied / N/A]` | `[evidence]` |

---

## 3. Next Steps

1.  **Deploy:** use the `build_and_deploy_data_product` skill. It runs the validation gate, asks for approval before creating datasets and deploying, then guides the workflow execution in the Dataform Console. To deploy manually instead, run from the project root:
    ```bash
    uv run cortex-build --config [CONFIG_PATH]
    uv run cortex-deploy --config [CONFIG_PATH] --create-datasets
    ```
    Then start the workflow execution in the Dataform Console. If Row- or Column-Level Security is configured, run `uv run cortex-apply-security --config [CONFIG_PATH]` after the workflow execution to attach the column Policy Tags, before granting end users read access. Always write commands in full (`uv run`, `--config` with the actual config path); never shorten them to bare CLI names.
2.  **Consume downstream:** `[e.g. BI dashboards, dependent data products, Looker explores to update]`
3.  **Open items:** `[remaining fixes, BLOCKED prerequisites, or "none"]`

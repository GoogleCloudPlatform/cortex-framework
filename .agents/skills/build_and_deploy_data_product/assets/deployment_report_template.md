# Data Product Deployment Report

**Status:** `[✅ Deployed and executed / ✅ Deployed, execution pending (user) / ❌ Failed at [STAGE] / ⛔ Blocked: [REASON]]`

> [!IMPORTANT]
> **Active Target Environment:**
> *   **Active Config File:** `[CONFIG_PATH]`
> *   **GCP Project:** `[GCP_PROJECT_ID]`
> *   **BigQuery Location:** `[BIGQUERY_LOCATION]`
> *   **Dataform Repository:** `[REPOSITORY_NAME]` (`[DATAFORM_REGION]`)
> *   **Dataform Workspace:** `[WORKSPACE_NAME]`
> *   **Execution Service Account:** `[SERVICE_ACCOUNT_OR_USER_CREDENTIALS]`

---

## 1. Validation Gate (`validate_data_product` ledger)

Paste `logs/validation/<module_id>/validation_ledger.md`, written by `run_validation_gate.py`, verbatim; never fill the rows by hand. The rows below only show its shape.

**Gate result:** `[PASSED / FAILED / BLOCKED]`

| Step | Check | Status | Evidence |
| :--- | :--- | :--- | :--- |
| **1** | Structure & static review | `[PASS/FAIL/BLOCKED]` | `[files checked]` |
| **2** | Targeted unit tests | `[PASS/FAIL/BLOCKED]` | `[X passed / Y failed]` |
| **3** | Full regression suite | `[PASS/FAIL/BLOCKED]` | `[X passed / Y failed]` |
| **4** | Distribution build | `[PASS/FAIL/BLOCKED]` | `[summary]` |
| **5** | Dataform compilation | `[PASS/FAIL/BLOCKED]` | `[summary]` |
| **6** | BigQuery dry run | `[PASS/FAIL/BLOCKED]` | `[models dry-run, failures]` |
| **7** | Unique key & grain | `[PASS/FAIL/BLOCKED]` | `[grain statement]` |
| **8** | Source quirks & audit columns | `[PASS/FAIL/BLOCKED]` | `[checks applied]` |

---

## 2. Environment Setup & Data Seeding (Optional)
*   **Action:** `[Describe sample seeding or API setup, e.g. seeded mock raw tables into [SOURCE_DATASET]; or "Skipped"]`
*   **Status:** `[Completed / Skipped / Custom Setup]`
*   **Details:** `[Tables seeded or APIs enabled]`

---

## 3. Dataset Creation & Deployment (Gate 1)
*   **User approval:** `[Approved at <time> / Not approved]`
*   **Commands:** `uv run cortex-build --config [CONFIG_PATH]` and `uv run cortex-deploy --config [CONFIG_PATH] --create-datasets` (or `cortex-build-and-deploy`)
*   **Datasets created:** `[list, or "none (all existed)"]`
*   **Deploy status:** `[Passed / Failed: error excerpt]`
*   **Modules and tables deployed:** `[module_id: table, table, ...]`

---

## 4. Workflow Execution (Gate 2, run by the user)

> [!TIP]
> **[👉 Open Workspace in Google Cloud Console](https://console.cloud.google.com/bigquery/dataform/locations/[DATAFORM_REGION]/repositories/[REPOSITORY_NAME]/workspaces/[WORKSPACE_NAME]?project=[GCP_PROJECT_ID])**

**How to run:** click **Start execution**, then select:
*   **Actions:** `[the product's actions + Include dependencies / All actions]`
*   **Run with full refresh:** `[Yes: <reason, e.g. uniqueKeys changed> / No]`
*   **Authentication:** `[service account <email> / user credentials]`

| Table | Execution | Schema check | Row count |
| :--- | :--- | :--- | :--- |
| `[TARGET_DATASET].[TABLE]` | `[Succeeded / Failed / Pending (user)]` | `[Matches / Differs: details / Not checked]` | `[N / Not checked]` |

*   **Failure details (if any):** `[failed action, error message, fix applied]`

### Data Quality Assertions
`[Disabled (data.assertionsEnabled: false) / None configured / see table]`

| Assertion action | Blocking | Result | Violating rows (sample) |
| :--- | :--- | :--- | :--- |
| `[MODULE_ID]_[TABLE]_assert_[RULE]` | `[Yes / No]` | `[Passed / Failed / Pending (user)]` | `[N rows: sample / -]` |

---

## 5. Security Reconciliation (Gate 3, `cortex-apply-security`)
*   **Applies:** `[Yes (data.security declared) / N/A (no data.security)]`
*   **Dry run:** `uv run cortex-apply-security --config [CONFIG_PATH] --dry-run` → `[N table(s) would be updated / error excerpt]`
*   **User approval:** `[Approved at <time> / Not approved / N/A]`
*   **Apply:** `uv run cortex-apply-security --config [CONFIG_PATH]` → `[N table(s) updated / Failed: error excerpt / Pending]`
*   **Verification:** `[policyTags on governed columns; Row Access Policies from INFORMATION_SCHEMA.ROW_ACCESS_POLICIES / Not checked]`

---

## 6. Next Steps
*   `[e.g. user to start execution with the selection above; re-run after fix; fix failed assertions; run cortex-apply-security after execution]`
*   `[Optional: Knowledge Catalog data products (cortex-create-kc-data-products); Conversational Analytics agents and Gemini registration (deploy_conversational_agents)]`

# BI Report Summary

**Status:** `[✅ Link created and opened by the user / ⏸ Link created, awaiting user check / ↪ Handed off to [SKILL] (data product missing) / ⛔ Blocked: [REASON]]`

> [!IMPORTANT]
> **Active Target Environment:**
> *   **Active Config File:** `[CONFIG_PATH]`
> *   **Reporting Tool:** `[data_studio]`
> *   **Billing Project:** `[BILLING_PROJECT or "table project"]`

---

## 1. Reporting Need

*   **Question / audience:** `[...]`
*   **KPIs:** `[...]`
*   **Dimensions / time:** `[...]`
*   **Rules (currency, language, scope):** `[...]`

---

## 2. Data Product

| `moduleId` | Category | Table | BigQuery table | Grain | Why chosen | Gaps |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `[MODULE_ID]` | `[consumption_product / source_aligned_product]` | `[TABLE]` | `[project.dataset.table]` | `[...]` | `[...]` | `[... or none]` |

*   **Domain guardrails:** `[target currency, is_leaf_node, language, open items, ...]`
*   **BI-ready table or view checkpoint:** `[Not needed / Proposed -> approved (table or view <moduleId>.<table>, built via create/validate/build_and_deploy) / Proposed -> declined (existing tables used)]`
*   **Alternatives considered / hand-offs:** `[e.g. none / create_data_product proposed for ...]`

---

## 3. Link

*   **Options:** `[report name, data source name, billing project]`
*   **Automatic vs manual:** `[what the link sets up; manual steps for more tables / pages, if any]`
*   **Command:** `[uv run python .agents/skills/create_bi_report/scripts/build_link.py --project ... --dataset ... --table ...]`
*   **Warnings:** `[... or none]`
*   **Link:** [Open report]([URL])

---

## 4. Validation

### Metadata checks performed

| Check (command) | Why | Result |
| :--- | :--- | :--- |
| `[cortex-metadata show --module-id ... --table ...]` | `[e.g. confirm deployment and AR aging columns]` | `[e.g. deployed; one row per customer + key date; target_currency only]` |

### Link checks

| Check | Result |
| :--- | :--- |
| Parameters confirmed by the user | `[Yes / No]` |
| Schema and target location (`cortex-metadata show`) | `[PASS / FAIL]` |
| Table deployed and executed (`bq show`) | `[PASS / FAIL / UNVERIFIED]` |
| User opened the link, data source loads | `[Yes / No / pending]` |

---

## 5. Build the Report

*   **Chosen route:** `[Data Studio AI / Manual]`
*   **Starter prompt or manual steps:**
    ```
    [PROMPT OR STEPS]
    ```

---

## 6. Next Steps
*   **Share or move a finished dashboard:** send the saved report URL and the data source aliases, and the agent builds a one-click copy link.
*   **Validate the built dashboard:** paste the saved report link (plus screenshots of each page) and the agent checks format and numbers.
*   `[e.g. save the report; share with the AP team (BigQuery access needed); build consumption product X for the next iteration]`

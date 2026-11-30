# 📋 Completion Report: Foundation Table Extension

**Status:** `[✅ Complete: every gate row PASS / ❌ Incomplete: gate FAILED at Step N / ⛔ Blocked: <reason>]`

> [!IMPORTANT]
> **Foundation Table Metadata:**
> * **Source System:** `[SOURCE_SYSTEM_SAP_SALESFORCE_ANALYTICS_HUB_BIGLAKE]`
> * **Foundation Module:** `[FOUNDATION_MODULE_PATH]`
> * **Source Table:** `[RAW_SOURCE_TABLE]` (`[RAW_DATASET_ID]`)
> * **Target Foundation Table:** `[TARGET_TABLE_NAME]` (`[FOUNDATION_DATASET_ID]`)
> * **Primary Clustering Keys:** `[CLUSTERING_KEYS]`
> * **Partitioning:** `[PARTITION_COLUMN_AND_GRANULARITY_OR_NONE]`

---

## 📂 Registered Assets & Configurations

The following files and configurations were created or updated:

| Asset / File | Path | Description |
| :--- | :--- | :--- |
| **Table Settings** | `[TABLE_SETTINGS_PATH]` | Registered table configuration with labels, Dataform tags, and clustering keys. |
| **Annotation File** | `[ANNOTATIONS_FILE_PATH]` | Schema descriptions and field semantics documentation. |
| **Operational Model** | `[GENERATED_JS_PATH]` | Generated Dataform definition (`<target_table>.js`) with CDC deduplication. |

*   **Approved exceptions:** `[e.g. annotation file added under the shipped module src/data_modules/cortex/... (approved in the plan; may be overwritten by framework upgrades) / none]`

---

## ✅ Quality Gate Ledger (`validate_data_product`, foundation mode)

| Step | Check | Command / Method | Status | Evidence |
| :--- | :--- | :--- | :--- | :--- |
| **1** | Structure & static review | table settings + annotations review | `[PASS/FAIL/BLOCKED]` | `[files checked]` |
| **2** | Targeted unit tests | — | `N/A` | Foundation-only change |
| **3** | Full regression suite | `uv run pytest` | `[PASS/FAIL/BLOCKED]` | `[X passed / Y failed]` |
| **4** | Distribution build | `uv run cortex-build --config [CONFIG_PATH]` | `[PASS/FAIL/BLOCKED]` | `[generated .js definition under dist/]` |
| **5** | Dataform compilation | `uv run cortex-compile --config [CONFIG_PATH]` | `[PASS/FAIL/BLOCKED]` | `[summary or error excerpt]` |
| **6** | BigQuery dry run (all products) | `uv run cortex-metadata fetch --config [CONFIG_PATH] --strict` | `[PASS/FAIL/BLOCKED]` | `[products dry-run, failures or reason]` |
| **7** | Unique key & grain | — | `N/A` | Foundation-only change |
| **8** | Source quirks | review against gate Step 8 | `[PASS/FAIL/BLOCKED]` | `[checks applied]` |

* **Metadata cache check (`uv run cortex-metadata show --config <config_path> --module-id [MODULE_ID] --table [TARGET_TABLE_NAME] --format markdown`):** `[columns found]`

---

## 🚀 Next Steps
1. **Downstream Data Products:** You can now declare dependencies on this foundation table in custom or standard data products via `manifest.yaml`:
   ```yaml
   dependencies:
     sapModule:                              # Binding key; must match dependencyBindings in <config_path>
       modulePath: [FOUNDATION_MODULE_PATH]  # e.g. cortex.sap.foundations.sap
       tables:
         common:                             # or ecc: / s4: for version-specific tables
           - [TARGET_TABLE_NAME]             # Foundation target table name (lowercase), not the raw name
   ```
2. **Deploy to Cloud Dataform:** use the `build_and_deploy_data_product` skill (it asks for approval before creating datasets and deploying, then guides the execution in the Dataform Console).

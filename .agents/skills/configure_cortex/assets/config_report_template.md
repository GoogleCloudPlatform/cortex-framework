# Cortex Framework Configuration Setup Report

> [!NOTE]
> Active configuration file: [`[CONFIG_FILE_PATH]`](file:///[CONFIG_FILE_ABSOLUTE_PATH])

---

## 🛠️ Environment

| Setting | Value |
| :--- | :--- |
| **Build Project ID** (`buildEnvironment.buildProjectId`) | `[BUILD_PROJECT_ID]` |
| **BigQuery Location** (`data.bigQueryLocation`) | `[LOCATION]` |

## 🗂️ Datasets (`data.datasets`)

One row per entry in the config.

| id | projectId | datasetId | Used by |
| :--- | :--- | :--- | :--- |
| `[DATASET_ID_KEY]` | `[PROJECT_ID]` | `[BQ_DATASET_ID]` | `[moduleId(s) and role: source / target]` |

## 📁 Namespaces (`data.namespaces`)

Strict allowlist of active namespaces (`path` is omitted for installed packages such as `cortex`, and set relative to the config directory for local custom namespaces).

| name | path |
| :--- | :--- |
| `[NAMESPACE]` | `[(installed package) or ../src/data_modules/NAMESPACE]` |

## 🧱 Foundations & Catalogs

| moduleId | modulePath | dataSourceId → dataTargetId | Settings |
| :--- | :--- | :--- | :--- |
| `[MODULE_ID]` | `[MODULE_PATH]` | `[SOURCE_ID] → [TARGET_ID or "external"]` | `[e.g. sapVersion: s4, mandt: 100]` |

**Enabled products:** `[count]` (`[list or "all from config/config.yaml.example"]`)

## 🧪 Data Quality, Security & Agents

| Setting | Value |
| :--- | :--- |
| **Assertions** (`data.assertionsEnabled`) | `[true (default) / false]` |
| **Assertion dataset** (`data.defaultAssertionDataset`) | `[dataform_assertions (default) / name]` |
| **Severities** (`data.assertionSeverities` / `data.defaultAssertionSeverity`) | `[e.g. P0, P1, P2 / P1, or "disabled"]` |
| **Row- and Column-Level Security** (`data.security`) | `[not configured / enabled: N domain rules, M policy tag aliases]` |
| **Conversational Analytics / Gemini** (`conversationalAnalytics`, `gemini`) | `[not configured / N agents, Gemini app ID]` |

## 🚚 Deployment Target (`deployment.targets`)

| Setting | Value |
| :--- | :--- |
| **Type** | `[dataform / git]` |
| **Repository Project** | `[REPOSITORY_PROJECT_ID]` |
| **Region** | `[REPOSITORY_REGION]` |
| **Repository Name** | `[REPOSITORY_NAME]` |
| **Workspace** | `[WORKSPACE_NAME]` |
| **Service Account** *(optional)* | `[SERVICE_ACCOUNT_OR_DEFAULT]` |
| **Ignored Paths** (`ignoredPaths`) | `[definitions/custom (default) / list]` |

---

## ✅ Validation Status

*   **Command:** `uv run python .agents/skills/configure_cortex/scripts/configure_cortex.py validate --config [CONFIG_FILE_PATH]`
*   **Result:** **[PASS / FAIL]**

```
[Validator output, including any [ERROR] / [WARN] lines]
```

---

## 🚀 Next Steps

1.  **Inspect source schemas:** use `inspect_cortex_metadata` (`uv run cortex-metadata show --config <config_path> --module-id <module_id> --table <table>`) and, for SAP, the same `show` on the SAP raw data source (DDIC keys and field definitions, see `.agents/skills/inspect_cortex_metadata/references/sap_ddic.md`) to confirm the raw/foundation tables exist with the expected columns.
2.  **Build locally:** run the `validate_data_product` gate for any product you create or change.
3.  **Deploy:** use `build_and_deploy_data_product` (it asks for approval before creating datasets, deploying or executing).

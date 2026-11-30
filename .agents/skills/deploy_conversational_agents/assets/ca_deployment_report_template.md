# Conversational Analytics Deployment Report

**Status:** `[✅ Agents deployed / ✅ Agents deployed and registered in Gemini / ⏸ Dry run only (awaiting approval) / ❌ Failed at [STEP] / ⛔ Blocked: [REASON]]`

> [!IMPORTANT]
> **Active Target Environment:**
> *   **Active Config File:** `[CONFIG_PATH]`
> *   **Build Project (`buildEnvironment.buildProjectId`):** `[BUILD_PROJECT_ID]`
> *   **CA Location:** `[CA_LOCATION]` (`conversationalAnalytics.location` or `data.bigQueryLocation`)
> *   **Gemini App / Location:** `[APP_ID]` / `[GEMINI_LOCATION]` (or `Not in scope`)

---

## 1. Agents in Scope

| `agentId` | Source (template path / custom file / inline) | `contextVersion` | Data products (tables) | Gemini |
| :--- | :--- | :--- | :--- | :--- |
| `[AGENT_ID]` | `[AGENT_SETTINGS]` | `[published/staging]` | `[product: table, ...]` | `[Yes/No]` |

*   **Config changes:** `[YAML added or changed in CONFIG_PATH, or "none"]`
*   **Offline validation (`configure_cortex.py validate`):** `[PASS / FAIL: errors]`

---

## 2. CA Agents (`cortex-create-ca-agents`)

| Run | Command | Result |
| :--- | :--- | :--- |
| Dry run | `uv run cortex-create-ca-agents --config [CONFIG_PATH] --dry-run` | `[per agent: NEEDS_CREATION / NEEDS_UPDATE / NO_CHANGE / NOT_MANAGED; failures]` |
| Approval | | `[Approved at <time> / Not approved]` |
| Real run | `uv run cortex-create-ca-agents --config [CONFIG_PATH] [--enable-apis]` | `[Created / Updated / Up to date / Skipped per agent; failures]` |
| Verification dry run | `uv run cortex-create-ca-agents --config [CONFIG_PATH] --dry-run` | `[NO_CHANGE for all / differences]` |

---

## 3. Gemini Registration (`cortex-register-gemini-agents`)

| Run | Command | Result |
| :--- | :--- | :--- |
| Dry run | `uv run cortex-register-gemini-agents --config [CONFIG_PATH] --dry-run [--create-app]` | `[App and per-agent actions; failures]` |
| Approval | | `[Approved at <time> (incl. --create-app: yes/no; sharing ALL_USERS acknowledged) / Not approved / Not in scope]` |
| Real run | `uv run cortex-register-gemini-agents --config [CONFIG_PATH] [--create-app]` | `[Registered / Updated / Up to date per agent; failures]` |
| Verification dry run | `uv run cortex-register-gemini-agents --config [CONFIG_PATH] --dry-run` | `[NO_CHANGE for all / differences]` |

---

## 4. Next Steps
*   `[e.g. user to test a golden-query question in BigQuery / Gemini; enable missing APIs; deploy missing data products; remove disabled agents in the Console]`

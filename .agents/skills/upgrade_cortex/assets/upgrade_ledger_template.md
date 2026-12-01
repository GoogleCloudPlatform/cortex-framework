# Cortex Upgrade Ledger: [SOURCE_VERSION] → [TARGET_VERSION]

> [!NOTE]
> Active configuration file: [`[CONFIG_FILE_PATH]`](file:///[CONFIG_FILE_ABSOLUTE_PATH]) → migrated copy: [`[NEW_CONFIG_FILE_PATH]`](file:///[NEW_CONFIG_FILE_ABSOLUTE_PATH])

---

## 🔎 Current State

| Item | Current | Target |
| :--- | :--- | :--- |
| **Installed code** (`pyproject.toml` version) | `[SOURCE_VERSION]` | `[TARGET_VERSION]` |
| **Git refs** (`<from_ref>` → `<to_ref>`) | `[ref or "no git history"]` | `[ref]` |
| **Upgrade path** | `[fast path (7.0.0-7.0.2 → 7.1.0 map) / git-derived / map + git-derived / downgrade]` | — |
| **Deployed Dataform workspace** (`inspect-dataform`) | `[project/region/repository/workspace]`, built by `[7.0.x / 7.1.x / not deployed]` | — |
| **Custom namespaces** | `[names and paths]` | listed in `data.namespaces` with `path` |
| **Custom table settings files** | `[files]` | `[target rule, e.g. 7.1.0: merged onto defaults (products) / replace defaults (foundations)]` |
| **Target projects** | `[projects]` | `dataform_assertions` dataset in each |

## 📒 Upgrade Ledger

One row per finding of `upgrade_config.py plan`, the git-derived delta (commit hash or evidence: `example diff`, `release notes`, `validator`), the custom-module review and `inspect-dataform`. `Auto` = applied by `upgrade_config.py apply`.

| # | Area | Key / object | Current | Target | Action | Auto | Risk | Approval needed | Approved |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| 1 | `[Namespaces / Data quality / Security / Deployment / Table settings / Custom modules / Dataform workspace / CLI]` | `[key or file]` | `[value]` | `[target value or rule]` | `[what to do]` | `[yes/no]` | `[low/medium/high]` | `[yes/no]` | `[yes/no/pending]` |

## 🗂️ Dataform Workspace Impact (`inspect-dataform`)

| Group | Files | Effect of `cortex-deploy` |
| :--- | :--- | :--- |
| Only in new build | `[n]` | uploaded |
| In both | `[n]` | overwritten when content differs |
| Only in workspace | `[n]` | **deleted** |
| Under `ignoredPaths` | `[n]` | kept |

Files that would be deleted and how each is handled (moved under `ignoredPaths`, moved into a custom namespace, accepted): `[list]`

---

## ✅ Validation Status

*   **Migrated config:** `uv run python .agents/skills/configure_cortex/scripts/configure_cortex.py --config [NEW_CONFIG_FILE_PATH] validate` → **[PASS / FAIL]**
*   **Custom products:** `validate_data_product` gate → **[PASS / FAIL / not run]** per product

```
[Validator output, including any [ERROR] / [WARN] lines]
```

---

## 🚀 Next Steps

1.  **Switch the active config:** the user replaces `[CONFIG_FILE_PATH]` with the migrated copy (or keeps working with `[NEW_CONFIG_FILE_PATH]`).
2.  **Deploy:** `build_and_deploy_data_product` (approval gates for dataset creation, including `dataform_assertions`, and for the deployment).
3.  **Optional:** `cortex-apply-security` after the Dataform run when `data.security` is configured; Conversational Analytics agents with `deploy_conversational_agents`.

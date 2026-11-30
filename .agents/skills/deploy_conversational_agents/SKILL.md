---
name: deploy_conversational_agents
description: Configures, deploys and registers BigQuery Conversational Analytics (CA) Data Agents grounded on deployed Cortex data products - the pre-built Finance, Sales and Inbound Logistics templates or custom agents (agentSettings / inlineAgentSettings with system instruction, golden queries, glossary, join paths) - via cortex-create-ca-agents, then optionally registers them in a Gemini App via cortex-register-gemini-agents, behind dry runs and user approval. Use when the user wants a conversational / natural-language agent on Cortex data, to deploy or update a CA agent, author a custom CA agent, or make agents available in Gemini.
---

# Deploy Conversational Analytics Agents

## Overview
This skill turns deployed Cortex data products into BigQuery Conversational Analytics Data Agents and, optionally, registers them in a Gemini App. Agents are declared in `<config_path>` (`conversationalAnalytics` and `gemini` sections) and synchronized by two CLIs: `cortex-create-ca-agents` (create / update Data Agents) and `cortex-register-gemini-agents` (register the agents in a Gemini App, optionally creating the App). Both are idempotent: they create what is missing, update in place what differs and skip what is up to date.

**CRITICAL OPERATIONAL RULE:** Both CLIs create or change shared GCP resources. Always run `--dry-run` first, show the planned actions to the user and wait for explicit approval before the real run. Never pass `--enable-apis` or `--create-app` without approval. Document and configure only what the CLIs support (see *Limits*); do not promise features they lack.

---

## Step 0: Check for Custom Organizational Overrides (MANDATORY)

Read every file in `.agents/skills/deploy_conversational_agents/custom/` except `.keep` and apply it (instruction files are merged into this workflow; custom scripts are used as they specify). **Custom instructions and scripts take precedence** over this skill. If the folder only holds `.keep`, continue with the steps below. See *Skill Customization & Extensibility* in `AGENTS.md`.

---

## Prerequisites

- **Config:** use `<config_path>` (see *Active Config File* in `AGENTS.md`). If no config exists yet, run `configure_cortex` first. `buildEnvironment.buildProjectId` must be set: agents and the Gemini App are created there.
- **Environment:** on a fresh checkout, or on dependency / import errors, run `uv sync` first.
- **Deployed and executed data products:** every data product an agent references must be enabled in `data.modules.products`, deployed and **executed** (tables / views exist in BigQuery). The pre-flight check fails on missing datasets or tables. If they are not deployed yet, run `build_and_deploy_data_product` first.
- **APIs on `buildProjectId`:** `geminidataanalytics.googleapis.com`, `cloudaicompanion.googleapis.com`, `bigquery.googleapis.com` (CA agents); `discoveryengine.googleapis.com`, `geminidataanalytics.googleapis.com` (Gemini). Missing APIs make the CLI fail with a `gcloud services enable ...` hint (an agent shell is non-interactive, so the enable prompt is skipped). Enable them only with user approval: `--enable-apis` or the printed `gcloud` command.
- **Permissions of the caller:** create / update Data Agents (Gemini Data Analytics API) and run BigQuery dry-run query jobs in `buildProjectId`; read the target datasets; for Gemini, manage Discovery Engine Apps and Agents in `buildProjectId`. Gemini also needs an active Gemini license in the App location (the CLI adds a hint to set `gemini.app.location: global` if the license is allocated there).
- **End users:** registered agents call BigQuery with the end user's own OAuth credentials, so the user's BigQuery IAM and any row- / column-level security on the product tables apply to every answer.

---

## Workflow Steps

### Step 1: Scope the Agents (USER CONFIRMATION REQUIRED)

1. Read `conversationalAnalytics` and `gemini` in `<config_path>` (both optional; `config/config.yaml.example` has commented reference sections).
2. Ask which agents the user wants:
   - **Pre-built templates** (shipped in `src/agents/cortex/`; never edit them):

     | Template (`agentSettings`) | Suggested `agentId` | Required enabled data products |
     |:---|:---|:---|
     | `../src/agents/cortex/sap/financial_analysis/agent_settings.yaml` | `cortex-sap-financial-analysis-agent` | `financial_statements`, `accounts_payable_insights`, `accounts_receivable_insights`, `cost_and_profit_centers`, `budget_allocations` |
     | `../src/agents/cortex/sap_sfdc/sales_performance_revenue_forecast/agent_settings.yaml` | `cortex-sales-revenue-forecast-assistant` | `sap_sales_performance` (module `sales_performance`, `cortex_samples`), `sales_documents`, `customers`, `materials`, and Salesforce `opportunity_pipeline`, `sales_activities`, `leads_capture_conversions`, `case_management`, `accounts` |
     | `../src/agents/cortex/sap_bdc/inbound_logistics_risk/agent_settings.yaml` | `cortex-sap-inbound-logistics-risk-analyst` | `supplier_plant_weather_risk_insights`, `supplier_inbound_delivery_weather_risk_insights` (`cortex_samples`, with their BDC / WeatherNext / D&B catalogs) |

     Read the template's `README.md` for its tables and customization notes (e.g. the `@target_currency` parameter of the Finance golden queries). The product names above are module names (last segment of `modulePath`), which the templates reference. In `config/config.yaml.example` the matching `moduleId`s are `sap_<name>` / `sfdc_<name>` (e.g. `sap_financial_statements`, `sfdc_accounts`); the two weather-risk samples use the name as `moduleId`.
   - **Custom agent:** follow Step 2.
3. Check that every referenced data product is enabled. Templates reference products by module name (e.g. `customers`); if two enabled products share that name (for example a shipped product and its clone from `extend_data_product`), the reference is ambiguous and validation fails. Then copy the template into a custom agent and reference the `moduleId` instead.
4. Ask whether the agents should also be registered in Gemini (Step 5), and in which location agents should live (`conversationalAnalytics.location`; `global` surfaces them in the BigQuery Agents Hub; default `data.bigQueryLocation`).

### Step 2: Author a Custom Agent (only for custom agents)

Agent settings live either in an external YAML file (`agentSettings`) or inline in `<config_path>` (`inlineAgentSettings`). Use an external file for anything beyond a small test agent; keep it outside `src/agents/cortex/` (for example `config/agents/<agent_name>/agent_settings.yaml`, referenced relative to `config/`). Start from [agent_settings_template.yaml](assets/agent_settings_template.yaml) and follow [agent_settings_reference.md](references/agent_settings_reference.md) for every key, constraint and default.

1. **Data products and tables:** list each product in `dataProducts` (`id` = `moduleId` or an unambiguous module name). Use `includeTables` to expose only the tables the agent needs; each must be an enabled table of that product. Without `includeTables`, all enabled tables of the product are exposed.
2. **Table and column context:** the CLI copies table and column descriptions from the product's `annotations/` into the agent. Check them with `uv run cortex-metadata show --config <config_path> --module-id <module_id> --table <table_name>`; improve annotations through `update_data_product`, not in the agent.
3. **System instruction:** `systemInstruction` (file path relative to the settings file) or `inlineSystemInstruction`. Describe the persona, the business rules (grain, currency, language filters, fiscal calendars) and what the agent must not do.
4. **Join paths:** `schemaRelationships` with `leftTable` / `rightTable` (`dataProduct`, `table`, `columns`) and `confidenceScore`. Take join keys only from cached primary keys or the compiled SQL (`generate_er_diagram`); never infer them from column names.
5. **Golden queries:** `goldenQueries` with `question` and either `sql` (file relative to the settings file) or `inlineSql`. Reference tables as `` `{<product>.project_id}.{<product>.dataset_id}.<table>` ``; the CLI replaces the placeholders with the physical names, and the product must be listed in the agent's `dataProducts`. Declare each `@param` under `parameters` (`name`, `dataType`, `description`). Golden-query questions become the starter prompts in Gemini.
6. **Glossary and options:** `glossaryTerms` for KPIs and business terms; `options.enablePythonAnalysis` (default `false`) and `options.maxBilledBytes` (default 10 GiB).
7. Add the agent entry under `conversationalAnalytics.agents` (Step 3).

> [!IMPORTANT]
> Golden SQL must be correct for the data: aggregate amounts per currency (group by the currency column), never pick one currency with `ANY_VALUE` / `MAX` across mixed-currency rows, and filter text tables to one language. Columns must exist in the product tables (check with `cortex-metadata show`).

### Step 3: Configure `<config_path>` (USER CONFIRMATION REQUIRED)

Show the exact YAML to add, then edit `<config_path>` after approval. Keep everything else in the file unchanged.

```yaml
conversationalAnalytics:
  enabled: true
  location: global                                  # optional; default data.bigQueryLocation
  agents:
    - agentId: cortex-sap-financial-analysis-agent  # 1-63 chars, lowercase letters/digits/hyphens, starts with a letter
      enabled: true
      displayName: "Financial Analysis Agent"       # optional if the settings file has displayName
      contextVersion: published                     # published (default) or staging
      agentSettings: "../src/agents/cortex/sap/financial_analysis/agent_settings.yaml"
```

For Gemini registration, also add (every `gemini.agents[].agentId` must be an enabled `conversationalAnalytics` agent with `contextVersion: published`):

```yaml
gemini:
  enabled: true
  app:
    appId: cortex-gemini-assistant
    displayName: "Cortex Gemini Assistant"          # required with --create-app
    # location: global                              # optional; default data.bigQueryLocation (lowercased)
    companyName: "Example Corp"                     # optional
  agents:
    - agentId: cortex-sap-financial-analysis-agent
      enabled: true
      # displayName: "..."                          # optional; default the CA agent display name
```

Validate offline (schema, file paths, product / table / placeholder references, Gemini cross-references):

```bash
uv run python .agents/skills/configure_cortex/scripts/configure_cortex.py --config <config_path> validate
```

> [!NOTE]
> Releases up to 7.0.2 have no CA or Gemini support; both sections are new in 7.1.0.

### Step 4: Deploy the CA Agents (USER CONFIRMATION REQUIRED)

1. **Dry run:** checks APIs, the CA location, the referenced datasets and tables, and runs a zero-cost BigQuery dry run of every golden query (also against `options.maxBilledBytes`):
   ```bash
   uv run cortex-create-ca-agents --config <config_path> --dry-run
   ```
   Show the per-agent action: `NEEDS_CREATION`, `NEEDS_UPDATE`, `NO_CHANGE` or `NOT_MANAGED` (an agent with that ID exists but was not created by Cortex; it is skipped and never overwritten). Fix every failure before going on.
2. **Gate:** tell the user the project, location and agents that will be created or updated, and wait for approval.
3. **Run:**
   ```bash
   uv run cortex-create-ca-agents --config <config_path>
   ```
   Add `--enable-apis` only if the user approved enabling missing APIs. `--dry-run` and `--enable-apis` cannot be combined.
4. **Verify:** run the dry run again; every agent should report `NO_CHANGE`. Ask the user to try one golden-query question on the agent in the BigQuery Console.

### Step 5: Register in Gemini (optional, USER CONFIRMATION REQUIRED)

Registration reads the **live** CA agents, so run Step 4 first, and again after every agent change.

1. **Dry run:**
   ```bash
   uv run cortex-register-gemini-agents --config <config_path> --dry-run
   ```
   Without `--create-app`, the App `gemini.app.appId` must already exist. Add `--create-app` to the dry run when the user wants the CLI to create (or update the display name / company name of) the App.
2. **Gate:** tell the user the App, location and agents, and that newly registered agents are initially shared with **all users** of the App (`ALL_USERS` on creation; subsequent updates preserve any sharing rules customized in the Cloud Console). Wait for approval, including explicit approval for `--create-app`.
3. **Run:**
   ```bash
   uv run cortex-register-gemini-agents --config <config_path>
   uv run cortex-register-gemini-agents --config <config_path> --create-app
   ```
   Use the second form only if approved. An existing agent in the App with the same ID that does not point to the same CA agent is reported as `NOT_MANAGED`, is not overwritten, and makes the run fail; ask the user to pick another `agentId` or remove the other agent in the Console.
4. **Verify:** re-run the dry run; the App (with `--create-app`) and every agent should report `NO_CHANGE`. On first use in Gemini, each end user grants OAuth consent for BigQuery access.

### Step 6: Report (MANDATORY)

Save a report as a markdown artifact following [ca_deployment_report_template.md](assets/ca_deployment_report_template.md): config entries, dry-run results, approvals, real-run results, verification and open items.

---

## Limits (what the CLIs do not do)

- **No deletion.** Setting `enabled: false` or removing an entry only stops syncing; the Data Agent, registered agent or App stays in GCP. Delete them in the Console if the user wants.
- **BigQuery tables of enabled Cortex data products only.** No other data sources, no tables outside the referenced products.
- **Gemini registration** requires `contextVersion: published`; sharing is set to `ALL_USERS` on initial creation (`NEEDS_CREATION`) and preserved on subsequent updates (`NEEDS_UPDATE`); description and starter prompts come from the CA agent (`description`, golden-query questions).
- **Unmanaged resources are never changed:** CA agents without the Cortex management label, and registered agents that target a different CA agent.
- Telemetry can be turned off with `--disable-telemetry` on both CLIs.

---

## References & Assets

- [agent_settings_reference.md](references/agent_settings_reference.md): every `conversationalAnalytics`, `gemini` and agent-settings key, constraint and default, plus validation and sync behavior.
- [agent_settings_template.yaml](assets/agent_settings_template.yaml): starting point for a custom agent settings file.
- [ca_deployment_report_template.md](assets/ca_deployment_report_template.md): report template.
- Related skills: [build_and_deploy_data_product](../build_and_deploy_data_product/SKILL.md) (deploy the data products first), [update_data_product](../update_data_product/SKILL.md) (improve annotations), [generate_er_diagram](../generate_er_diagram/SKILL.md) (join keys).

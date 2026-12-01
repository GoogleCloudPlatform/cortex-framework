# Conversational Analytics & Gemini Configuration Reference

Every key below is validated by the framework's config loader; unknown keys are rejected. `config/config.yaml.example` contains commented reference sections for `conversationalAnalytics` and `gemini`.

---

## 1. `conversationalAnalytics` (global config)

| Key | Type / Default | Rules |
|:---|:---|:---|
| `enabled` | bool, `true` | Master switch. When `false`, `cortex-create-ca-agents` syncs nothing. |
| `location` | string, optional | CA agent location (`global`, `us`, `eu`, `us-east4`, `europe-west2`, ...); lowercased. Default: `data.bigQueryLocation`. `global` surfaces agents in the BigQuery Agents Hub UI. The pre-flight check verifies the location against the API. |
| `agents[]` | list, `[]` | One entry per Data Agent. `agentId` must be unique. |

### `conversationalAnalytics.agents[]`

| Key | Type / Default | Rules |
|:---|:---|:---|
| `agentId` | string, required | GCP Data Agent ID: 1-63 chars, lowercase letters, digits and hyphens, starts with a letter, does not end with a hyphen. |
| `enabled` | bool, `true` | Effective only when `conversationalAnalytics.enabled` is also `true`. |
| `displayName` | string (1-256), optional | Overrides `displayName` from the settings. Required here if the settings do not define one. |
| `contextVersion` | `published` (default) or `staging` | Which agent context is written. Gemini registration requires `published`. |
| `agentSettings` | string | Path to an agent settings YAML file. Resolved relative to the `config/` folder, then the project root, then the installed `cortex` package `agents/` folder (for paths containing `agents/`). |
| `inlineAgentSettings` | object | Agent settings embedded in the config (same schema as section 3). |

Exactly one of `agentSettings` or `inlineAgentSettings` is required.

`buildEnvironment.buildProjectId` is required when any agent is enabled; agents are created in that project.

---

## 2. `gemini` (global config)

Registers CA agents as A2A agents in a Gemini App (Discovery Engine `Engine`).

| Key | Type / Default | Rules |
|:---|:---|:---|
| `enabled` | bool, `true` | When `false`, `cortex-register-gemini-agents` does nothing. |
| `app` | object | Required when `enabled: true`. |
| `app.appId` | string, required | 1-63 chars: lowercase letters, digits, `-`, `_`; starts with a letter or digit; does not end with `-`. |
| `app.displayName` | string (1-256), optional | Required with `--create-app`. |
| `app.location` | string, optional | Discovery Engine location (`global`, `us`, `eu`); lowercased. Default: `data.bigQueryLocation` lowercased. The pre-flight check verifies it against the API. |
| `app.companyName` | string, optional | Set on the App with `--create-app`; when omitted, an existing value is kept. |
| `agents[]` | list, `[]` | Agents to register; `agentId` unique. |
| `agents[].agentId` | string, required | Must match an **enabled** `conversationalAnalytics.agents[].agentId` with `contextVersion: published`, and `conversationalAnalytics.enabled` must be `true`. |
| `agents[].displayName` | string (1-256), optional | Default: the CA agent's effective display name. |
| `agents[].enabled` | bool, `true` | Disabled entries are skipped. |

`buildEnvironment.buildProjectId` is required when Gemini is enabled; the App and registered agents live in that project.

---

## 3. Agent Settings (`agentSettings` file or `inlineAgentSettings`)

Keys are camelCase; unknown keys are rejected. File paths inside a settings file (`systemInstruction`, `goldenQueries[].sql`) are relative to the settings file (for inline settings, relative to the directory containing `<config_path>`).

| Key | Type / Default | Rules |
|:---|:---|:---|
| `displayName` | string (1-256), optional | Default display name. |
| `description` | string (1-1024), required | Agent description; also used as the Gemini agent description. |
| `labels` | map, `{}` | Max 63 pairs. Keys: start with a lowercase letter, then lowercase letters, digits, `_`, `-` (max 63). Values: lowercase letters, digits, `_`, `-` (max 63). The CLI adds the Cortex management label `cortex-framework-version`. |
| `dataProducts[]` | list, min 1 | `id`: product `moduleId`, or a module name (last segment of `modulePath`) that matches exactly one product. `includeTables` (optional, non-empty if set): tables to expose; each must be an enabled table of the product. Without it, all enabled tables are exposed. The product must be enabled. |
| `systemInstruction` | string (path), optional | Text file with the system instruction. |
| `inlineSystemInstruction` | string, optional | Inline system instruction. Mutually exclusive with `systemInstruction`. |
| `schemaRelationships[]` | list, `[]` | `leftTable` / `rightTable`: `dataProduct`, `table`, `columns` (min 1; both sides the same number of columns). `confidenceScore` 0.0-1.0, default `1.0`. Both products must be in `dataProducts`, and the tables in their `includeTables` (if set). |
| `glossaryTerms[]` | list, `[]` | `displayName` and `description` (required), `labels` (list of strings). |
| `goldenQueries[]` | list, `[]` | `question` (required); exactly one of `sql` (path) or `inlineSql`; `parameters[]`. |
| `goldenQueries[].parameters[]` | list, `[]` | `name`: identifier without leading `@`; `dataType`: `STRING`, `INT64`, `FLOAT64`, `NUMERIC`, `BIGNUMERIC`, `BOOL`, `DATE`, `DATETIME`, `TIME`, `TIMESTAMP`, `BYTES`, `GEOGRAPHY`, `JSON` (`INTEGER`, `FLOAT`, `BOOLEAN` are normalized); `description`. |
| `options.enablePythonAnalysis` | bool, `false` | Enables Python analysis in the agent. |
| `options.maxBilledBytes` | int, `10737418240` (10 GiB) | Per-query BigQuery billing cap, 1 to 500,000,000,000 (500 GB API limit). Golden queries whose dry-run estimate exceeds it fail the pre-flight check. |

### Golden query placeholders

Write table references as `` `{<product>.project_id}.{<product>.dataset_id}.<table>` `` (`projectId` / `datasetId` also work). `<product>` is a `moduleId` or unambiguous module name; it must be enabled and listed in the agent's `dataProducts`. The CLI replaces placeholders with the product's target project and dataset before the dry run and before writing the agent. Use `@<name>` for parameters and declare each under `parameters`.

### Shipped-template conventions (recommended for custom agents)

The core test suite enforces these for the shipped templates in `src/agents/`: snake_case file and folder names, a `README.md` per template, system instruction 1-250,000 bytes, glossary `displayName` up to 256 bytes and `description` up to 5,000 bytes, every exposed table annotated with a description and at least one field, golden SQL that only references annotated columns of included tables, and no `ANY_VALUE` / single-value pick on currency columns next to summed amounts.

---

## 4. What the CLIs Do

### `cortex-create-ca-agents`

Flags: `--config` (`-c`), `--dry-run`, `--enable-apis`, `--disable-telemetry`. `--dry-run` and `--enable-apis` cannot be combined.

1. Loads and validates `<config_path>` (schema, agent settings files, product / table / placeholder references).
2. Pre-flight (also in `--dry-run`): APIs `geminidataanalytics`, `cloudaicompanion`, `bigquery` on `buildProjectId`; CA location; referenced datasets and tables exist; every golden query passes a BigQuery dry run (in `data.bigQueryLocation`, with type-appropriate dummy parameter values) within `options.maxBilledBytes`.
3. Builds each Data Agent: table references with annotation descriptions (nested fields included), join paths, golden queries, glossary, options; writes the `published` or `staging` context.
4. Per agent: `NEEDS_CREATION` -> create, `NEEDS_UPDATE` -> update in place (existing non-Cortex labels are kept), `NO_CHANGE` -> skip, `NOT_MANAGED` (agent exists without the Cortex label) -> warning, skipped. Errors on one agent do not stop the others; the run fails at the end if any agent failed.

### `cortex-register-gemini-agents`

Flags: `--config` (`-c`), `--dry-run`, `--enable-apis`, `--create-app`, `--disable-telemetry`. `--dry-run` and `--enable-apis` cannot be combined.

1. Loads and validates `<config_path>` (including the Gemini cross-references above).
2. Pre-flight: APIs `discoveryengine`, `geminidataanalytics` on `buildProjectId`; Gemini location; without `--create-app`, the App exists with a compatible type (search or generative chat); every referenced CA agent exists in GCP with a published context.
3. With `--create-app`: creates the App if missing (search App, generic vertical, intranet, Search + Assistant subscription tier) or updates `displayName` / `companyName`. An existing incompatible App fails the run.
4. Per agent: builds the registration from the **live** CA agent (A2A agent card from the CA API, description, golden-query questions as starter prompts, Google-managed OAuth authorization for BigQuery, initial sharing `ALL_USERS`), then creates, updates in place or skips. An existing agent with the same ID that targets a different CA agent is `NOT_MANAGED` and fails the run. Both `sharingConfig` and `authorizationConfig` settings customized in the Console are preserved on subsequent updates (`NEEDS_UPDATE`).

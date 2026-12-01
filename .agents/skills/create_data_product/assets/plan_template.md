## Plan Template

- Goals & Requirements:
  - Custom Namespace: <Specify the custom namespace selected (e.g. `custom`), or warning obtained for `cortex` namespace>
  - Requirements: from the user, other tools, and target goals
  - Use of legacy specifications or models or not
  - List your planned use of other tools (e.g., `cortex-metadata show` for source schemas, `cortex-metadata fetch`/`show` on the SAP raw data source for SAP DDIC details (`.agents/skills/inspect_cortex_metadata/references/sap_ddic.md`), `cortex-metadata erd` for the ER diagram)

- Proposed Changes:
  - Missing Foundations (if applicable): List any source tables missing from the active foundation(s) and detail the proposed sub-plan to scaffold and implement them first (`add_source_tables`).
  - Configuration: Detail the config files that will be updated
  - Data Product Scaffolding: Detail the directory structure and files to be created.
    - Annotations (per SAP version if relevant): Detail the fields and their descriptions.
  - Data Quality Assertions (if requested): Rules per table (`ruleType`/custom SQL, columns, `blocking`) in `table_settings.default.yaml` ([data_quality_assertions.md](../references/data_quality_assertions.md)).
  - Row- and Column-Level Security (if requested): Tier 2 `data.security.domainRules` and/or Tier 3 `security` entries in `<config_path>`, with predicates, grantees and Policy Tags ([row_and_column_security.md](../references/row_and_column_security.md)).
  - Documentation:
    - Create or update the `README.md` file inside the data product directory (`src/data_modules/<namespace>/<source>/products/<data_product_name>/README.md`) using the template: [readme.md.md](readme.md.md). If the file already exists, do **NOT** overwrite it; instead, append/update the existing content with your new additions and decisions.


- Field Mappings & Reasoning:
  - Detail the mapping between data foundation and data product fields with reasoning.
  | Source Table | Source Field | Target Table | Target Field | Reasoning / Logic |
  |---|---|---|---|---|
  | | | | | |

- Verification Plan:
  - Custom Python Unit Tests: Detail the path of the proposed `pytest` unit test file (`tests/unit/<namespace>/test_<data_product_name>.py`) and the specific assertions you plan to write to verify table settings, annotations, and key projected fields.
  - SQL Quality Gate Audit: Mandatory adversarial audit of the authored Dataform SQL definition against the complete [Data Modeling Quality Gate Checklist](../../data_modeling_standards/SKILL.md#quality-gate-checklist).
  - Local Build & Compilation: Execute `uv run cortex-build --config <config_path>` and `uv run cortex-compile --config <config_path>` to validate JS evaluation, AST generation, and DAG dependencies.
  - Quality Gate (numbered plan step, REQUIRED): run `uv run python .agents/skills/validate_data_product/scripts/run_validation_gate.py --config <config_path> --module-id <product_module_id> --test-path tests/unit/<namespace>/test_<data_product_name>.py --step1 ... --step8 ...` (plus `--baseline-log <baseline_log>` if Step 1 had pre-existing failures) and embed `logs/validation/<product_module_id>/validation_ledger.md` in the Completion Report.
  - Deployment & Execution: Detail the gated workspace deployment (`cortex-deploy`) and user-confirmed workflow execution steps.

- Standards & Gate Evidence (REQUIRED):
  - `data_modeling_standards/SKILL.md` read before planning SQL: yes (file-read step) / no.
  - Quality Gate Checklist items (1-12 in [data_modeling_standards](../../data_modeling_standards/SKILL.md#quality-gate-checklist)) that the design relies on, by number, with one line each on how the plan satisfies them (e.g. `2 Grain: uniqueKeys [client_mandt, delivery_vbeln, item_posnr]`).

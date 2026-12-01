## Implementation Plan (Data Product Update)

> [!IMPORTANT]
> You MUST obtain explicit user approval on this plan BEFORE proceeding with any file changes.

### 1. Proposed Code & Definition Changes
- **Annotations**:
  * `<file_path>`: Add fields `<list of fields>`
- **Dataform SQL Definitions (`.js`)**:
  * `<file_path>`: Detail the logical transformations, joins, or filters to be added/modified (e.g., SAP currency decimal shifts or Salesforce corporate currency conversion via `includes/sfdc_currency.js`, polymorphic resolution via `includes/polymorphic_helper.js`, 1:1 foreign-key display name lookups, date dimension joins, audit columns, or incremental filtering adhering to [Data Modeling Standards](../../data_modeling_standards/SKILL.md)).
- **Configuration**:
  * Update the product's `manifest.yaml` (if new foundation table dependencies are joined), `table_settings.default.yaml`, or its entry in the active config (`<config_path>`)
- **Assertions & Security** (if affected):
  * `assertions:` rules to add, change or disable per table; Row/Column-Level Security changes in `<config_path>` only (`enabled: false` to retire a policy or tag)

### 2. Field Mappings & Logic Reasoning
| Source Foundation Table | Source Field | Target Product Table | Target Field | Transformation Logic / Business Reasoning |
|:---|:---|:---|:---|:---|
| | | | | |

### 3. Verification & Quality Gate Plan
- **Unit tests**: `tests/unit/<custom_namespace>/test_<data_product_name>.py`: tests to add or change.
- **README**: sections to update and the *Change Log* row (`Update`).
- **Quality gate**: the full [validate_data_product](../../validate_data_product/SKILL.md) gate (structure → pytest → `cortex-build` → `cortex-compile` → BigQuery dry run → grain → source quirks → ledger).
- **`cortex-apply-security` after the workflow execution**: (No | Yes: governed columns added or security changed)
- **Full refresh at next execution**: (No | Yes: `uniqueKeys` / partitioning / clustering changed on `<table>`)

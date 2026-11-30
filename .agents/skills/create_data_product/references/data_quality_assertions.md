# Data Quality Assertions (Optional)

Use this guide when the user wants data quality checks on a data product. Assertions are declared per table under `assertions:` in the table settings; `cortex-build` resolves them and `getPublishConfig(...)` turns them into Dataform assertion actions. Nothing is generated for a table without an `assertions:` block.

## Global switches (`data` in `<config_path>`)

| Key | Default | Effect |
|:--|:--|:--|
| `assertionsEnabled` | `true` | Global kill switch for every assertion in foundations and products: `false` removes all assertion actions, the blocking dependencies on them and the in-transaction CDC checks, without editing any table settings. |
| `defaultAssertionDataset` | `dataform_assertions` | The single dataset all assertion views are written to (created during environment setup in each project that hosts a target dataset; no per-module or per-table override). Renaming it later does not move or drop the existing assertion views. |
| `assertionSeverities` + `defaultAssertionSeverity` | not set | Optional severity vocabulary (e.g. `["P0", "P1", "P2"]` + `"P1"`). Both keys are required together, and the default must be in the list. Without them, no severity tag is emitted and any rule that declares `severity` fails the build. |

Severity is only a label (Dataform tag `severity_<value>`, selectable with `dataform run --tags severity_P0`). Whether a failure stops the pipeline is decided by `blocking` on each rule.

## Where to declare them

- **In the product blueprint (default):** `assertions:` on each table in the product's own `table_settings.default.yaml` (flat: `<table_name>.assertions`; `sap_product`: under `ecc:` / `s4:` / `common:`). Unlike security, assertions contain no environment-specific values and belong to the blueprint.
- **Per environment:** `assertions:` on the table in the product's `inlineTableSettings` or custom `tableSettings` file in `<config_path>`. Explicit settings are merged per table field over `table_settings.default.yaml`, so this block **replaces** the blueprint's `assertions` block for that table.
- Switch off one table with `assertions: { enabled: false }`, one rule with `enabled: false` on the rule.

## Recommended defaults for a new product

Shipped products that declare assertions (e.g. SAP `customers`, `vendors`) use this baseline; propose it unless the user wants something else:

```yaml
<table_name>:
  materializationType: incremental
  # ... labels, tags, partitioning ...
  assertions:
    enabled: true
    standardRules:
      - ruleType: unique_key        # no columns: checks the uniqueKeys passed to getPublishConfig
        blocking: false
      - ruleType: non_null
        columns: [<key_column_1>, <key_column_2>]
        blocking: false
```

Add `foreign_key`, `accepted_values`, `range` or custom rules where the business logic has an invariant worth checking (e.g. every line has a header, a status is in a known list, an amount is non-negative).

## Standard rules (`standardRules[]`)

| `ruleType` | Required keys | Notes |
|:--|:--|:--|
| `unique_key` | none | `columns` defaults to the model's `uniqueKeys`; if both are empty `cortex-compile` fails. |
| `non_null` | `columns` | One or more columns. |
| `range` | `columns` (exactly one), `minValue` and/or `maxValue` | `minValue` ≤ `maxValue`. |
| `accepted_values` | `columns`, `allowedValues` | Values are strings, integers or finite floats. |
| `foreign_key` | `columns`, `parentTable` | `parentColumns` (positional, same count) default to `columns`. `parentTable` is a table name (resolved through the manifest dependencies; qualify as `<dependency_key>.<table>` when the name exists in several sources) or `dataset.table` / `project.dataset.table`. |
| `cross_layer_parity` | `columns`, `parentTable`, `metrics[]` (`column`, `parentColumn`, optional `conversion: sap_currency_decimal_shift`) | Compares metrics against the parent per join key (`tolerance`, `compareRowCounts`, `parentFilter`/`childFilter`). Cannot be `blocking` or use `prunePartition`. A metric with `conversion: sap_currency_decimal_shift` must set exactly one of `parentCurrencyColumn` (preferred) or `currencyColumn` and needs the `tcurx` table; a currency column without the conversion is an error. |

Common optional keys: `name` (action-name suffix; default derived from rule type and columns), `enabled`, `blocking` (default `false`), `severity`, `prunePartition` + `lookbackDays` (only check the last N days of the partition column from `partitionDetails`; default 3 days, table-level `assertions.lookbackDays` applies to all rules). Rule names must be unique per table. Unknown keys fail validation.

## Custom rules (`customRules[]`)

```yaml
    customRules:
      - name: valid_customer_country        # letters, digits, underscores
        sqlExpression: "SELECT * FROM ${self()} WHERE COALESCE(TRIM(country_key_land1), '') = ''"
        blocking: false
      - name: overdue_delivery_invariants
        templateFile: overdue_delivery_invariants.sql   # instead of sqlExpression (exactly one of the two)
        params: { max_days: 30 }                        # fills ${max_days} or {{ max_days }} in the template
        blocking: false
```

- The query must return the **violating rows**; zero rows means the assertion passes.
- `${self()}` is the asserted table; `${ref("<table>")}` or `${ref("<dependency_key>", "<table>")}` reference upstream tables.
- `templateFile` is looked up in the product folder and its `assertions/` subfolder, next to a custom `tableSettings` file, in `src/data_modules/<custom_namespace>/assertions/` (shared templates), then in the config and workspace directories. Do not create intermediate `<ns>/<segment>/assertions/` folders (deprecated).
- Optional `tags` are added to the assertion's Dataform tags.

## Blocking vs. non-blocking

- `blocking: true`: tables that read this table through `ctx.ref(...)` wait for the assertion, so a failure stops them (this only works when the definition publishes through `publisher.publish(...)`, rule 3 in [definitions_rules.md](../assets/definitions_rules.md)). Tag `blocking_assertion`.
- `blocking: false` (default): audit only; the run continues. Tag `non_blocking_audit`.
- Every assertion also carries the table's `dataformTags` plus `data_quality` and `assertion`.

Assertion action names are `<moduleId>_<table_name>_assert_<rule_name>`, so a clone with its own `moduleId` never collides with the baseline's assertions.

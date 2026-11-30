# table_settings.default.yaml Template (`flat_product` builder)

The file is **flat**: `<table_name>: {...}`, with no `ecc:`/`s4:`/`common:` keys. Each table name must match a `definitions/<table_name>.js` file.

- Always add an entry for every definition with an explicit `materializationType` (`incremental`, `table`, or `view`); `flat_product` does not inject an implicit default `table` materialization. Set `enabled: false` to skip a table.
- `dataformTags`: `[<source>, <line_of_business>, source_aligned_product|consumption_product, masterdata|transactional|reporting, daily|hourly]` (plus any source-specific domain/module tags from the source guide), keeping the schedule cadence uniform across all tables in a product. For multi-source products, list every source (e.g. `[sap, salesforce, sales, ...]`).
- `bigQueryLabels`: `line_of_business` and `data_class` (`masterdata` or `transactional` for source-aligned products; `reporting` for consumption products), plus any source-specific label from the source guide.
- `materializationType`: `incremental` for row-level tables (and partition-recomputed `*_overview` consumption tables); `table` (or `view`) for full-table aggregations. For `consumption_product` tables, configure `partitionDetails`, `clusterDetails`, and any configurable business threshold/picklist `filters`. See rule 10 in [definitions_rules.md](../definitions_rules.md).
- `tableName` (optional) overrides the published BigQuery table name; the settings key stays the definition file stem.
- Table-level key names are **not** validated strictly: a typo (e.g. `clusterDetail`) is silently ignored. Copy the keys exactly. The nested `partitionDetails`, `clusterDetails` (at most 4 unique columns) and `assertions` blocks reject unknown keys, and a misspelled `security` key fails validation.

```yaml
<table_name_1>:
  materializationType: incremental
  bigQueryLabels:
  - key: line_of_business
    value: <line_of_business>
  - key: data_class
    value: <data_class>  # masterdata | transactional | reporting
  dataformTags: [<source>, <line_of_business>, source_aligned_product|consumption_product, <data_class>, daily]
  # Optional BigQuery settings (use projected column aliases):
  clusterDetails:
    columns: [<ClusterColumn1>]
  partitionDetails:
    column: <PartitionDateOrTimestampColumn>
    partitionType: time        # time (+ dataType) | integer (+ rangeStart/rangeEnd/rangeInterval)
    dataType: DATE             # DATE | DATETIME | TIMESTAMP (required when partitionType is time; without it the table is left unpartitioned)
    timeGrain: MONTH           # DAY | MONTH | YEAR (HOUR for TIMESTAMP/DATETIME)
  # Optional data quality assertions (see references/data_quality_assertions.md):
  assertions:
    enabled: true
    standardRules:
      - ruleType: unique_key   # no columns: uses the model's uniqueKeys
        blocking: false
      - ruleType: non_null
        columns: [<KeyColumn1>]
        blocking: false
  # Never add `security` here; Row/Column-Level Security belongs in <config_path>.
```

## Source-Specific Conventions

### Salesforce (`flat_product`)
- **`dataformTags`:** Use `salesforce` as `<source>` and include the cloud/domain tags (e.g. `[salesforce, sales, sales_cloud, source_aligned_product, masterdata|transactional, daily|hourly]` for source-aligned products or `[salesforce, sales, sales_cloud, consumption_product, reporting, daily]` for consumption products).
- **Source-aligned vs. consumption settings:** Keep `source_aligned_product` entries minimal without default partition or cluster clauses; for `consumption_product` tables, configure `partitionDetails` (`column: <entity>_created_date`, `partitionType: time`, `dataType: DATE`, `timeGrain: MONTH`), `clusterDetails`, and configurable company-norm `filters`.

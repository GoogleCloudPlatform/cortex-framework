# table_settings.default.yaml Template (`sap_product` builder)

Top-level keys are `ecc:` and `s4:` (use `common:` for settings shared by both versions). Each table name must match a `definitions/<table_name>.js` file.

For `flat_product` (Salesforce, BigLake/BDC, custom, multi-source), use [flat_product/table_settings.yaml.md](../flat_product/table_settings.yaml.md) (flat, no version keys).

Conventions (match the core products):
- `dataformTags`: `[sap, <line_of_business>, <sap_module>, source_aligned_product, masterdata|transactional, daily]`, identical for ECC and S/4.
- `bigQueryLabels`: `line_of_business`, `sap_module` and `data_class` (`masterdata` or `transactional`).
- `materializationType`: `incremental` for row-level tables; `table` (or `view`) for aggregations (`GROUP BY`). See rule 10 in [definitions_rules.md](../definitions_rules.md).
- Table-level key names are **not** validated strictly: a typo (e.g. `clusterDetail`) is silently ignored. Copy the keys exactly. The nested `partitionDetails`, `clusterDetails` (at most 4 unique columns) and `assertions` blocks reject unknown keys, and a misspelled `security` key fails validation.
- `assertions` (optional, per version like every other key): see [data_quality_assertions.md](../../references/data_quality_assertions.md). Never add `security` here; Row- and Column-Level Security belongs in `<config_path>` ([row_and_column_security.md](../../references/row_and_column_security.md)).

```yaml
ecc:
  <table_name_1>:
    materializationType: incremental
    bigQueryLabels:
    - key: line_of_business
      value: <line_of_business>
    - key: sap_module
      value: <sap_module>
    - key: data_class
      value: <data_class>  # masterdata | transactional
    dataformTags: [sap, <line_of_business>, <sap_module>, source_aligned_product, <data_class>, daily]
    # Optional BigQuery settings (use projected column aliases):
    clusterDetails:
      columns: [<ClusterColumn1>, <ClusterColumn2>]
    partitionDetails:
      column: <PartitionDateColumn>
      partitionType: time
      dataType: DATE
      timeGrain: MONTH
    # Optional data quality assertions (see references/data_quality_assertions.md):
    assertions:
      enabled: true
      standardRules:
        - ruleType: unique_key   # no columns: uses the model's uniqueKeys
          blocking: false
        - ruleType: non_null
          columns: [client_mandt, <KeyColumn1>]
          blocking: false
s4:
  <table_name_1>:
    materializationType: incremental
    bigQueryLabels:
    - key: line_of_business
      value: <line_of_business>
    - key: sap_module
      value: <sap_module>
    - key: data_class
      value: <data_class>  # masterdata | transactional
    dataformTags: [sap, <line_of_business>, <sap_module>, source_aligned_product, <data_class>, daily]
    # Optional BigQuery settings (use projected column aliases):
    clusterDetails:
      columns: [<ClusterColumn1>, <ClusterColumn2>]
    partitionDetails:
      column: <PartitionDateColumn>
      partitionType: time
      dataType: DATE
      timeGrain: MONTH
    # Optional data quality assertions (see references/data_quality_assertions.md):
    assertions:
      enabled: true
      standardRules:
        - ruleType: unique_key   # no columns: uses the model's uniqueKeys
          blocking: false
        - ruleType: non_null
          columns: [client_mandt, <KeyColumn1>]
          blocking: false
```

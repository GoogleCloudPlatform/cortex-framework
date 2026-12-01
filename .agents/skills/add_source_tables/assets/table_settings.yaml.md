# Template: Foundation Table Settings Snippets

Use the appropriate template snippet based on the target source system:

---

## 1a. SAP Physical Foundation Table Snippet
Add the item to the list under the matching version key in `table_settings.default.yaml` or a project custom `table_settings.yaml`: `s4:`, `ecc:`, or `common:` (both versions).

```yaml
s4:  # or ecc: / common:
  - source:
      tableName: [RAW_TABLE_NAME] # Physical table in the raw BigQuery dataset
      # sapTableName: [CANONICAL_SAP_TABLE] # Optional: set if the raw table has a prefix (e.g. raw_bkpf -> bkpf)
      isCdc: true # Set to false for static text/configuration tables
    target:
      tableName: [TARGET_TABLE_NAME_LOWERCASE] # Optional: defaults to sapTableName or tableName
      bigQueryLabels:
        - key: line_of_business
          value: [LINE_OF_BUSINESS]
        - key: sap_module
          value: [SAP_MODULE] # e.g. sap_fi, sap_sd
      dataformTags: [sap, foundation, daily] # cadence: daily | hourly
      clusterDetails:
        columns: [mandt, pspnr] # Client (mandt/rclnt) first, then the main business key
      # Optional partitioning:
      # partitionDetails:
      #   column: [DATE_OR_TIMESTAMP_COLUMN] # e.g. aedat
      #   partitionType: time                # time (optional dataType: DATE | DATETIME | TIMESTAMP fallback) | integer (+ rangeStart/rangeEnd/rangeInterval, no timeGrain). Validated against the column's type at build time
      #   timeGrain: month                   # day | month | year (hour for TIMESTAMP and DATETIME columns only)
      # Optional Tier 3 security (only under target:): security: {columnTags: ..., rowAccessPolicies: [...]}; see references/table_settings_guide.md
```

## 1b. Salesforce Physical Foundation Table Snippet
Salesforce table settings are a **flat list** (no `s4:`/`ecc:`/`common:` key). Columns keep their Salesforce API (PascalCase) names.

```yaml
- source:
    tableName: [RAW_SOBJECT_TABLE] # e.g. Account (PascalCase)
    # sfdcTableName: [CANONICAL_SOBJECT] # Optional: set if the raw table name differs from the SObject name
    # keys: [Id]                         # Optional: defaults to Id
    isCdc: true # false = full rebuild (`table`) each run: required without a SystemModstamp / LastModifiedDate / CreatedDate column; shipped for small setup SObjects without IsDeleted (CurrencyType, Organization, RecordType) so physical deletes propagate
  target:
    # tableName: [TARGET_TABLE_NAME] # Optional: defaults to snake_case of the SObject name
    # bigQueryLabels:                # Optional: shipped entries set none
    #   - key: line_of_business
    #     value: [LINE_OF_BUSINESS]  # sales | service
    dataformTags: [salesforce, sales, sales_cloud, foundation, masterdata, daily] # salesforce, <sales|service>, <sales_cloud|service_cloud>, foundation, <masterdata|transactional>, <daily|hourly>
    # Optional clustering:
    # clusterDetails:
    #   columns: [Id]
    # Optional partitioning:
    # partitionDetails:
    #   column: SystemModstamp
    #   partitionType: time      # The detected column type decides the partition expression at build time
    #   dataType: TIMESTAMP      # Used until the source table exists
    #   timeGrain: month         # day | month | year (hour for TIMESTAMP and DATETIME columns only)
```

---

## 2. Analytics Hub Catalog Whitelist Snippet
Use this snippet under `catalogs:` in `<config_path>` when whitelisting tables from an Analytics Hub linked dataset:

```yaml
catalogs:
  - id: [CATALOG_ALIAS_ID]
    type: analytics_hub
    bindsNamespaces: [[TARGET_NAMESPACE_PREFIX]] # e.g. cortex.external.dnb; must prefix the modulePath that consuming manifests declare
    enabled: true
    connectionSettings:
      projectId: [LINKED_DATASET_PROJECT_ID]
      datasetId: [LINKED_DATASET_ID]
      location: [BIGQUERY_LOCATION]
    inlineTableSettings:
      tables:
        - [TABLE_NAME_1]
        - [TABLE_NAME_2]
      # variants:          # Optional: variant-specific table lists, e.g. s4: [...]
```

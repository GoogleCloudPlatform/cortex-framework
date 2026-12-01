# Foundation Source Reference: Salesforce CRM

## Overview
Salesforce Foundation modules provide standardized ingestion and deduplication for Salesforce standard and custom SObjects (e.g. `Account`, `Contact`, `Opportunity`, `CustomObject__c`).

---

## 1. Schema & SObject Discovery
* **Verify Raw Extraction:** Confirm raw tables exist in the Salesforce raw source dataset (`sfdc_raw` or configured `dataSourceId`).
* **Inspect Metadata:**
  ```bash
  uv run cortex-metadata show --config <config_path> --module-id sfdc_raw --table Account
  ```
  *(Note: Auto-fetches and caches from BigQuery raw source on cache miss.)*
* **Required System Fields:**
  - **`Id`:** Primary key of the SObject (18-character case-insensitive or 15-character string).
  - **`SystemModstamp`:** System modification timestamp used for incremental change tracking and watermarking.
  - **`IsDeleted`:** Boolean soft-delete indicator.

---

## 2. Table Settings Configuration
Salesforce foundation table settings are a **flat list** (no version or `salesforce:` wrapper). Add the SObject to a **project custom** table settings file placed next to `<config_path>` (for example, copy `src/data_modules/cortex/sfdc/foundations/sfdc/table_settings.default.yaml` next to `<config_path>` and reference it via `tableSettings` on the `cortex.sfdc.foundations.sfdc` foundation module in `<config_path>`; the shipped example config names it `moduleId: sfdc`). **Important:** Custom foundation `tableSettings` **replaces** `table_settings.default.yaml` completely (no merge — unlike product `tableSettings`, which merges per table and field), so copied foundation files must be reconciled against `table_settings.default.yaml` on Cortex upgrades to pick up new tables, assertions, and cadence tags. Never edit the shipped default file.

```yaml
- source:
    tableName: Account                # Raw SObject table name (PascalCase)
    # sfdcTableName: Account          # Optional: canonical SObject name if the raw table name differs
    # keys: [Id]                      # Optional: defaults to Id
    isCdc: true                       # false = full rebuild (`table`) each run: required without a SystemModstamp / LastModifiedDate / CreatedDate column; shipped for small setup SObjects without IsDeleted (CurrencyType, Organization, RecordType) so physical deletes propagate
  target:
    # tableName: account              # Optional: defaults to snake_case of the SObject name
    bigQueryLabels:                   # Optional: shipped entries set none
      - key: line_of_business
        value: sales                  # sales | service
    dataformTags: [salesforce, sales, sales_cloud, foundation, masterdata, daily]  # shipped pattern: salesforce, <sales|service>, <sales_cloud|service_cloud>, foundation, <masterdata|transactional>, <daily|hourly>
    clusterDetails:                   # Optional
      columns: [Id]
    partitionDetails:                 # Optional
      column: SystemModstamp
      partitionType: time             # The detected column type decides the partition expression at build time
      dataType: TIMESTAMP             # Used until the source table exists
      timeGrain: month                # day | month | year (hour for TIMESTAMP and DATETIME columns only)
```

---

## 3. Ingestion & CDC Invariants
* **Column Naming:** Foundation columns keep their **Salesforce API names** (PascalCase, e.g. `Id`, `AccountId`, `SystemModstamp`, `IsDeleted`, `Region__c`). Only the target **table** name is converted to snake_case (`CampaignMember` → `campaign_member`).
* **Soft Delete Handling:** The foundation keeps every row, including soft-deleted ones (`IsDeleted = true`); downstream data products decide how to filter them (see [salesforce_patterns](../../../data_modeling_standards/references/source_patterns/salesforce_patterns.md)). The former `removeIsDeleted` setting is retired and now fails validation.
* **Watermark:** Incremental processing uses `SystemModstamp` (falls back to `LastModifiedDate`, then `CreatedDate`) and re-reads a 10-minute lookback window. A CDC table (`isCdc: true`, the default) without any of these columns fails the build; set `isCdc: false` to rebuild it in full on every run (a `table` instead of an `incremental` action), deduplicated on `keys` (default `Id` when present). The shipped defaults also use `isCdc: false` for small setup SObjects without `IsDeleted` (`CurrencyType`, `Organization`, `RecordType`), so that records deleted in Salesforce disappear from the foundation.
* **Clustering:** Cluster primarily on `Id`.

---

## 4. Annotations (`annotations/<snake_case_sobject>.yaml`)
Create `annotations/<snake_case_sobject>.yaml` (e.g. `campaign_member.yaml` for `CampaignMember`; the builder also accepts the lowercase SObject or raw table name) detailing SObject and field descriptions. Field names keep the PascalCase API names. In the shipped `cortex.sfdc.foundations.sfdc` module, do not annotate custom or managed-package fields (names containing `__`, such as `Region__c`): the framework tests reject them there.

```yaml
description: "Salesforce Account business entity"
fields:
  - name: "Id"
    description: "Unique 18-character Salesforce record identifier"
  - name: "Name"
    description: "Primary Account Name"
  - name: "Type"
    description: "Account classification type (e.g. Customer - Direct, Prospect)"
  - name: "SystemModstamp"
    description: "System timestamp representing the last modification date and time"
  - name: "IsDeleted"
    description: "Indicates whether the record has been moved to the Recycle Bin (true) or not (false)"
```

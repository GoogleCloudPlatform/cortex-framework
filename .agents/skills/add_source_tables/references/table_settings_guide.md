# Foundation Table Settings Reference Guide

## Overview
Table settings govern how foundation tables are discovered, physically materialized, clustered, partitioned, and labeled in BigQuery. 

In Cortex Framework V7, table configuration strategies depend on the **nature of the source**:
1. **Physical Ingestion Foundations (SAP & Salesforce):** Ingest raw CDC data into clean foundation tables via `FoundationTableSettings` (`source:` and `target:` mappings).
2. **Google Cloud Analytics Hub:** Whitelist tables from subscribed linked datasets via `CatalogTableSettings` (`inlineTableSettings.tables: [...]`).
3. **BigLake Lakehouse (Delta Sharing):** Expose zero-copy remote catalogs via `connectionSettings.shares: [...]` with downstream `materializationType: view`.

---

## 1. Where Table Settings Live

* **Module Default Settings:** Located in `table_settings.default.yaml` inside the foundation module (shipped `cortex` namespace). **Never edit this file.**
* **Project Custom Settings (Recommended for custom tables):** Place a custom table settings file next to `<config_path>` (for example, copying `table_settings.default.yaml` next to `<config_path>`) or embed entries under `inlineTableSettings`. **Important:** Custom foundation `tableSettings` / `inlineTableSettings` **replaces** `table_settings.default.yaml` completely (no merge — unlike product `tableSettings`, which merges per table and field onto defaults), so you own the full table list (including assertions and tags) and must reconcile copied files against `table_settings.default.yaml` on Cortex upgrades. Reference the custom file in `<config_path>`:
  ```yaml
  foundations:
    - moduleId: erp
      modulePath: cortex.sap.foundations.sap
      dataSourceId: sap_raw
      dataTargetId: sap_foundation
      tableSettings: "custom_table_settings.yaml"
  ```

---

## 2. Source-by-Source Configuration Patterns

### Pattern A: SAP ERP (S/4HANA & ECC)
SAP uses version-specific top-level keys (`s4:` or `ecc:`). Tables are automatically processed by `SapDataFoundationBuilder`.

```yaml
s4:
  - source:
      tableName: raw_proj             # Required: Physical raw table name in dataSourceId BigQuery dataset
      sapTableName: proj              # Optional (default: tableName): Canonical SAP table name in DD03L & annotations
      isCdc: true                     # Optional (default: true). Set false for static config/text tables
      # keys: [mandt, pspnr]          # Optional: primary keys, overriding DD03L (needed for CDC tables DD03L does not describe)
    target:
      tableName: proj                 # Optional (default: sapTableName): Target table name in foundation dataset
      bigQueryLabels:
        - key: line_of_business
          value: project_systems
        - key: sap_module
          value: sap_ps
      dataformTags: [sap, foundation, daily]
      clusterDetails:
        columns: [mandt, pspnr]       # Client (mandt/rclnt) MUST always be the first key
      partitionDetails:               # Optional event or timestamp partitioning
        column: aedat
        partitionType: time           # `time` (optional `dataType: DATE | DATETIME | TIMESTAMP` fallback) or `integer` (+ rangeStart/rangeEnd/rangeInterval)
        timeGrain: month              # day | month | year (hour for TIMESTAMP and DATETIME columns only). Actual column type is detected at build time.
```

> [!IMPORTANT]
> **`partitionDetails` is validated twice.** When the table settings are loaded, settings that no column could satisfy are rejected, for every table (enabled or not):
> * an integer partition lacks `rangeStart`, `rangeEnd` or `rangeInterval`, has `rangeStart` not below `rangeEnd`, has `rangeInterval` not above 0, or sets `timeGrain` or `dataType`;
> * a time partition sets `rangeStart`, `rangeEnd` or `rangeInterval`;
> * `timeGrain` is not `hour`, `day`, `month` or `year`.
>
> At build time (SAP and Salesforce) the settings are checked against the partition column's actual BigQuery type, whenever the source table has the column. The build fails with an error naming the table, the column and its type if:
> * the column is not `DATE`, `DATETIME`, `TIMESTAMP` or `INT64` (for example a date held in a `STRING` column cannot be partitioned on);
> * `partitionType: integer` is declared for a column that is not `INT64`, or an `INT64` column is declared with `partitionType: time`;
> * `timeGrain` is `hour` for a `DATE` column.
>
> Fix `partitionDetails` to match the column or remove it. When the source table has the column, its physical BigQuery type decides the partition expression; a `dataType` that differs from it is ignored with a warning. If the source table or the column does not exist yet, the build logs a warning and uses `dataType` (`DATE`, `DATETIME`, or `TIMESTAMP`) as the column's type. Without `dataType` it assumes a `DATE` column (`TIMESTAMP` for `timeGrain: hour`): BigQuery rejects the table if the column turns out to be another type, and the next build after the source table exists uses the real type. Set `dataType` for a column that is not a `DATE`.

> [!TIP]
> **When to use `sapTableName`:**
> Replicated BigQuery tables often have ingestion prefixes (e.g., `raw_bkpf`, `s4_vbak`, `cdc_kna1`). Set `tableName: raw_bkpf` and `sapTableName: bkpf`. The builder will:
> 1. Query physical columns from `raw_bkpf` in BigQuery.
> 2. Query primary keys from `DD03L` using `BKPF`.
> 3. Load descriptions from `annotations/bkpf.yaml` (an optional per-version override `annotations/<sap_version>/bkpf.yaml` is checked first).
> 4. Default the target table and its generated Dataform definition to `bkpf` (`bkpf.js`, a `publisher.operate()` action).

### Pattern B: Salesforce CRM
Salesforce foundation table settings are a **flat list** (no `s4:`/`ecc:`/`common:` wrapper). Column names keep their **Salesforce API (PascalCase) names** (`Id`, `SystemModstamp`, `IsDeleted`); only the target **table** name is converted to snake_case (`CampaignMember` → `campaign_member`). The shipped entries set only `source.tableName` (plus `isCdc: false` for `CurrencyType`, `Organization` and `RecordType`) and `dataformTags`; clustering on `Id` and partitioning on `SystemModstamp` are optional.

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
    dataformTags: [salesforce, sales, sales_cloud, foundation, masterdata, daily]
    clusterDetails:
      columns: [Id]                   # SObject unique identifier
    partitionDetails:
      column: SystemModstamp          # Incremental change timestamp
      partitionType: time             # The detected column type decides the partition expression at build time
      dataType: TIMESTAMP             # Used until the source table exists
      timeGrain: month                # day | month | year (hour for TIMESTAMP and DATETIME columns only)
```

> [!WARNING]
> `removeIsDeleted` / `remove_is_deleted` is retired: table settings that contain it fail validation. Soft-deleted rows stay in the foundation with `IsDeleted = true`, and data products decide how to filter them.

### Optional: Security and Assertions on a Foundation Table (SAP & Salesforce)
Both foundation builders accept two optional keys under `target:`:
* **`security`** (Tier 3 of the row- and column-level security model in `data.security` of `<config_path>`): `enabled`, `columnTags` (column → `policyTag`, an alias from `data.security.policyTags` or a full Policy Tag URI; `null` clears an overridable Tier 2 tag) and `rowAccessPolicies` (`name`, `enabled`, `grantees`, `filterPredicate`, `inheritDomainFilter`). It must sit under `target:`; at the item root or under `source:` it is rejected. Policy names must be unique per table.
* **`assertions`** (also accepted at the item root): `enabled`, `lookbackDays`, `standardRules`, `customRules`.
  * **Dependency fan-in caution:** Every `blocking: true` rule on a foundation table adds a Dataform dependency edge to every downstream action published via `publisher.publish(...)` or `publisher.operate(...)` that calls `ctx.ref(...)` on that table. Keep foundation assertions `blocking: false` by default and see [data_quality_assertions.md](../../create_data_product/references/data_quality_assertions.md#dependency-fan-in-and-the-50-dependency-limit) for the Dataform 50-dependency limit.

```yaml
  target:
    tableName: acdoca
    security:
      columnTags:
        pernr:
          policyTag: pii_strict
      rowAccessPolicies:
        - name: acdoca_company_code_rls
          grantees:
            - "group:sap-gl-emea@example.com"
          filterPredicate: "rbukrs IN ('1000', '2000')"
```

The tags and policies are applied after the Dataform workflow has run, by `uv run cortex-apply-security --config <config_path>`. The full commented reference is the `BEGIN_SECURITY_FOUNDATION_TIER3_EXAMPLE` block in `config/config.yaml.example`.

### Pattern C: Google Cloud Analytics Hub
Analytics Hub tables reside in a subscribed BigQuery linked dataset. They do **not** use `source:` and `target:` mappings; instead, they use `inlineTableSettings.tables` inside `<config_path>`:

```yaml
catalogs:
  - id: ah_dnb_catalog
    type: analytics_hub
    bindsNamespaces: [cortex.external.dnb]  # Must prefix the modulePath that consuming manifests declare for this dependency
    enabled: true
    connectionSettings:
      projectId: your-gcp-project-id
      datasetId: dnb_linked_dataset
      location: US
    inlineTableSettings:              # Whitelist of external tables to expose as sources
      tables:
        - dnb_company_profiles
        - dnb_contact_authority
      # variants:                     # Optional: variant-specific lists (e.g. s4: [...]); 'tables' or 'variants' needs at least one table
      #   s4:
      #     - acdoca
```

### Pattern D: BigLake Lakehouse (Delta Sharing)
Delta Sharing tables do not use table settings for ingestion. They are registered via `shares:` under `catalogs:` in `<config_path>`. Downstream data products querying them must specify `materializationType: view` in `table_settings.default.yaml`:

```yaml
# In <config_path>:
catalogs:
  - id: sap_bdc_catalog
    type: lakehouse_delta_share
    connectionSettings:
      catalogId: sap_bdc_catalog
      projectId: your-project-id
      location: europe-west3
      shares:
        - shareId: product_v1_share

# In downstream data product table_settings.default.yaml (flat_product: flat, no ecc:/s4: key):
product_reporting_view:
  materializationType: view           # Mandatory zero-copy constraint
```

---

## 3. Comparison Matrix Across Source Types

| Property | SAP (S/4 & ECC) | Salesforce CRM | Analytics Hub | BigLake / Delta Share |
| :--- | :--- | :--- | :--- | :--- |
| **Config Location** | `table_settings.yaml` | `table_settings.yaml` | `<config_path>` (`inlineTableSettings`) | `<config_path>` (`shares:`) |
| **Schema Model** | `FoundationTableSettings` | `FoundationTableSettings` | `CatalogTableSettings` | `CatalogConfig` |
| **Mapping Style** | `source:` $\rightarrow$ `target:` | `source:` $\rightarrow$ `target:` | `tables: [list]` | `shares: [list]` |
| **Clustering Standard** | `[mandt, <primary_key>]` | `[Id]` | Managed by provider | Managed by remote catalog |
| **Partitioning Standard** | Date column (`aedat`, `erdat`) | `SystemModstamp` | Managed by provider | Managed by remote catalog |
| **CDC Handling** | `sap_cdc.js` | `sfdc_cdc.js`; soft-deleted rows kept with `IsDeleted` | Zero-copy external view | Zero-copy external view |

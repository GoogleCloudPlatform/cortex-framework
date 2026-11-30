# Source System Reference: Salesforce CRM (salesforce)

## 1. Overview & Architecture
Salesforce data products build analytical reporting models from replicated standard and custom Salesforce SObjects (e.g., `Account`, `Opportunity`, `Contact`, `Lead`, `User`, `Case`, `<Custom>__c`).

---

## 2. Ingestion & Foundations
- Ingested into a raw dataset via BigQuery Data Transfer Service (DTS) or another replication tool, then conformed by the Salesforce foundation module **`cortex.sfdc.foundations.sfdc`**.
- Find the foundation's `moduleId` (typically `sfdc`), `dataSourceId` and `dataTargetId` under `data.modules.foundations` in `<config_path>`. Never hard-code dataset names.
- **Foundation table names** are the snake_case form of the SObject name (`Opportunity` → `opportunity`, `CampaignMember` → `campaign_member`). **Columns keep their Salesforce API names** (PascalCase: `Id`, `AccountId`, `StageName`, `SystemModstamp`, `IsDeleted`, `Region__c`).
- **Product builder:** `builder: flat_product` (`sfdc_product` is scoped to the shipped `cortex` namespace; custom-namespace Salesforce products use `flat_product`).

---

## 3. Discovery & Metadata Tooling
- **Metadata CLI:** `uv run cortex-metadata show --config <config_path> --module-id <sfdc_foundation_module_id> --table <table_name>` (e.g. `uv run cortex-metadata show --config <config_path> --module-id sfdc --table opportunity`). Missing tables are auto-fetched from BigQuery on demand.
- **Search:** `uv run cortex-metadata search --config <config_path> "<term>" --module-id <sfdc_foundation_module_id>`.

---

## 4. Modeling Standards
Modeling rules are defined once in [salesforce_patterns](../../../data_modeling_standards/references/source_patterns/salesforce_patterns.md) and [data_modeling_standards](../../../data_modeling_standards/SKILL.md):
- **Strict 1:1 `snake_case` naming:** Map `Id` to `<object>_id` and PascalCase fields to strict 1:1 `snake_case` without SAP DDIC abbreviation expansions (`Org` -> `org`, `Doc` -> `doc`, e.g., `default_account_access`, `may_edit`) and custom fields ending in `__c` to `snake_case__c`.
- **1:1 foreign-key display name lookups:** `LEFT JOIN` lookup SObjects on `Id` to project human-readable display names adjacent to foreign key `*_id` columns (`account_name`, `contact_name`, `owner_name`, `owner_username`, `campaign_name`, `pricebook_name`, `case_number`, `opportunity_name`, `product_name`, `product_family`), and align cross-asset foreign keys (`price_book_header_id`, `pricebook_name`, `is_standard`, `product_id`).
- **Corporate currency conversion (`includes/sfdc_currency.js`):** Require `const currency = require("includes/sfdc_currency.js");`, declare `WITH source_currency AS (...)` as a top-level deduplication CTE (`ROW_NUMBER() OVER (PARTITION BY IsoCode ORDER BY SystemModstamp DESC) AS _rn WHERE _rn = 1`) ahead of `SELECT`, join `(${currency.corporateCurrencySubquery(ctx.ref(datasetId, "currency_type"))}) AS corporate_currency ON TRUE`, and use `currency.convertToCorporateCurrency(...)` (joining `dated_conversion_rate` on `Opportunity.CloseDate` / `parent_opportunity.CloseDate` for ACM models).
- **Polymorphic `WhoId` / `WhatId` resolution (`includes/polymorphic_helper.js`):** Use `includes/polymorphic_helper.js` on `Task` (`tasks`) and `Event` (`events`) to resolve polymorphic `WhoId` (`Contact`/`Lead`) and `WhatId` (`Account`/`Opportunity`/`Case`/`Campaign`).
- **Date dimensions & watermarks:** Join `WITH date_dimension AS ( ${date.getDateDimension()} )` (`year_of_`, `month_of_`, `quarter_of_`, `week_of_`) on source-aligned transactional/funnel products (`leads`, `opportunities`, `cases`; reused directly without re-joining `date_dimension` in downstream consumption products), derive `source_last_updated_at` from `SystemModstamp` (or a qualified `"<alias>.CreatedDate"` on append-only SObjects such as `*History` tables like `CaseHistory` that lack `SystemModstamp`), and alias reserved SQL keywords (`case` -> `AS case_record`, `group` -> `AS group_record`).
- **Soft-delete (`IsDeleted`) boundary & consumption SQL patterns:** **Source-aligned data products** (`category: source_aligned_product`) project `<alias>.IsDeleted AS is_deleted` unfiltered (no `WHERE <alias>.IsDeleted IS FALSE` or `filters.remove_is_deleted`, and `COALESCE(<history>.IsDeleted, FALSE) OR COALESCE(<parent>.IsDeleted, FALSE) AS is_deleted` on immutable `CreatedDate` child audit history tables such as `cases_history.js`) so incremental `MERGE` updates `is_deleted = TRUE` in place on `uniqueKeys` and downstream consumers can choose how to filter. **Consumption data products** (`category: consumption_product`) retain `<base>.is_deleted AS is_deleted` on the detail model, exclude `is_deleted = TRUE` conditionally inside 1:N child rollups (`COUNTIF(NOT COALESCE(<child>.is_deleted, FALSE) ...)`, `SUM(IF(NOT COALESCE(<child>.is_deleted, FALSE), ...))`, `ARRAY_AGG(IF(NOT COALESCE(<child>.is_deleted, FALSE), STRUCT(...), NULL) IGNORE NULLS ...)`) while keeping `GROUP BY <parent>_id` and `MAX(<child>.source_last_updated_at)` across all child rows, filter `WHERE NOT COALESCE(<detail>.is_deleted, FALSE)` in `*_overview` cohort aggregations, use `ctx.when(ctx.incremental(), ...)` `UNION DISTINCT` branches in `changed_<entities>` for incremental pruning, key `*_overview` by surrogate `overview_id` over outcome-invariant monthly cohort dimensions with `materializationType: table` and additive `total_*` numerators, and configure `MONTH` partitioning on `<entity>_created_date` + `clusterDetails`. See [salesforce_patterns](../../../data_modeling_standards/references/source_patterns/salesforce_patterns.md) Sections 5 and 6.

---

## 5. Builder & Templates
- **Builder:** `builder: flat_product` with an explicit `materializationType` per table in `table_settings.default.yaml`. Use the templates in `create_data_product/assets/flat_product/`: [manifest](../../assets/flat_product/manifest.yaml.md), [table settings](../../assets/flat_product/table_settings.yaml.md), [definitions](../../assets/flat_product/definitions.js.md), and the shared [definition rules](../../assets/definitions_rules.md).
- **Folder:** `src/data_modules/<custom_namespace>/sfdc/products/<data_product_name>/`, flat `definitions/`.
- **Salesforce values for the template placeholders:**

| Placeholder | Salesforce value |
|:--|:--|
| `<dependency_key>` | `sfdcModule` (any name works; it must match `dependencyBindings`) |
| `<module_path_a>` (manifest) | `cortex.sfdc.foundations.sfdc` |
| `<table_a_*>` / `<source_table>` | Foundation table names in snake_case: `opportunity`, `account`, `user`, `campaign_member` |
| `<source_key_column>` → `<target_key_column>` | `Id` → `<object>_id` (e.g. `opportunity_id`) |
| `<source_timestamp_column>` | `SystemModstamp` (or a qualified `<alias>.CreatedDate` on append-only SObjects lacking `SystemModstamp`, e.g. `case_history.CreatedDate` on `CaseHistory`) |
| `<row_filter>` | `""` (or domain predicate such as `"email_message.ParentId IS NOT NULL"` when scoping `EmailMessage` to Cases; source-aligned products never filter `IsDeleted IS FALSE`) |
| `<source>` (tags) | `salesforce`, e.g. `[salesforce, sales, sales_cloud, source_aligned_product, transactional, daily]` for source-aligned products or `[salesforce, sales, sales_cloud, consumption_product, reporting, daily]` for consumption products (keep schedule cadence uniform across all tables in a product: `hourly` for `cases`/`activities`, `daily` otherwise) |
| Binding in `<config_path>` | `dependencyBindings: {sfdcModule: <sfdc_foundation_module_id>}` (typically `sfdc`) |
| Manifest `labels` | `labels: {line_of_business: sales, salesforce_module: sales_cloud}` (both values may be lists for multi-cloud products, e.g. `line_of_business: [sales, service]`, `salesforce_module: [sales_cloud, service_cloud]`; used as Knowledge Catalog labels) |

- **Consumption products on top of shipped Salesforce products:** declare one dependency key per upstream product (e.g. `sfdcAccounts` → `cortex.sfdc.products.accounts`, `sfdcOpportunities` → `cortex.sfdc.products.opportunities`, `sfdcCurrencyAndConversion` → `cortex.sfdc.products.currency_and_conversion`) with the product table names (`accounts`, `opportunities`, `currency_types`), bind each key to the product's `moduleId` (`sfdc_accounts`, `sfdc_opportunities`, ...) in `dependencyBindings`, and read them with `ctx.ref(moduleConfig.sources.<key>.datasetId, "<product_table>")`. See `cortex.sfdc.products.opportunity_pipeline` and its config entry in `<config_path>.example`.
- `flat_product` does not reject the retired `filters.remove_is_deleted` setting (only the shipped `sfdc_product` builder does); never copy it from old examples.
- **Watermark:** `incremental.getFilter(ctx, ["src.SystemModstamp"])`. The shorthand `incremental.getFilter(ctx, ["opp", "acc"], "sfdc")` is equivalent: it appends `SystemModstamp` to each alias (pass a qualified `"<alias>.CreatedDate"` for append-only SObjects lacking `SystemModstamp`, e.g. `"case_history.CreatedDate"` on `CaseHistory`).
- **Lookups:** join lookup SObjects on their `Id` (e.g. `opp.AccountId = acc.Id`, `opp.OwnerId = usr.Id`). Add each joined SObject's `SystemModstamp` to `GREATEST(...)`, to `incremental.getFilter(ctx, [...], "sfdc")`, and to `manifest.yaml` `dependencies` (Example B).

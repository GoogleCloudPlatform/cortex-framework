---
name: data_modeling_standards
description: Universal data modeling standards for unique keys and entity grain, column naming, currency decimal shifts, audit columns, and SAP, Salesforce and BDC source patterns. Use when writing or reviewing data product SQL, or when another skill asks you to apply the standards.
---

# Cortex Data Modeling Standards

## Overview
This skill provides universal data modeling conventions, unique key entity grain validation, column naming rules, currency shifts, audit timestamps, and source-specific patterns for designing and auditing Cortex Framework data products.

---

## Step 0: Check for Custom Organizational Overrides (MANDATORY)

Read every file in `.agents/skills/data_modeling_standards/custom/` except `.keep` and apply it (instruction files are merged into this workflow; custom scripts are used as they specify). **Custom instructions and scripts take precedence** over this skill. If the folder only holds `.keep`, continue with the steps below. See *Skill Customization & Extensibility* in `AGENTS.md`.


---

## Universal Core Standards

All Cortex data products must adhere to the universal core standards:
- **Column Naming & Traceability:** All columns in `snake_case` with underlying source names preserved as suffixes (e.g. `company_code_bukrs`, `opportunity_id`).
- **Unique Keys & Business Entity Grain:** `uniqueKeys` in `publish_config.getPublishConfig` must strictly match the true business entity grain (Header vs. Line Item vs. Sub-Item), prevent 1:N join fanouts, and include tenant/client isolation keys (e.g. `client_mandt` for SAP).
- **Layer Boundary & Type Invariants:** Raw string primitives vs strongly-typed foundation tables. Never apply `PARSE_DATE` or string comparisons (`col = '00000000'`) to strongly-typed `DATE`/`TIMESTAMP` fields.
- **CTE Projection Alignment:** Strict scope isolation. Downstream CTEs must only reference exported column aliases, maintaining explicit attribute pass-through.
- **Audit Columns:** Every model must project `source_last_updated_at` and `CURRENT_TIMESTAMP() AS bq_loaded_at`.
- **SQL & Dataform Rules:** Uppercase SQL keywords, `snake_case` CTEs, direct `${ctx.ref(...)}` template literals without escaping `$`.

For complete details, refer to:
- [Universal Core Standards](references/core_standards.md) (includes file naming, source column casing and partitioning)

These standards are the single source of truth for modeling rules. The source guides in `create_data_product/references/sources/` cover only build mechanics (module IDs, builder, config) and link here.

---

## Modular Source System Patterns

When building or auditing models for specific source systems, refer to the dedicated source pattern guides:
* [SAP S/4HANA & ECC Patterns](references/source_patterns/sap_patterns.md): Unique key grain composition, mandatory `client_mandt` isolation, contract-first schema discovery (e.g. `rclnt`/`rbukrs` on `acdoca`), text table language join qualifiers (`SPRAS = 'E'`), `tcurx` currency decimal shifts, 14-digit validity timestamps, native BigQuery `DATE` types and `NULL` handling (never compare `DATE` to `'00000000'`), and mandatory `_dataaging` exclusion.
* [Salesforce CRM Patterns](references/source_patterns/salesforce_patterns.md): SObject unique key grain, strict 1:1 `snake_case` naming, 1:1 foreign-key display name lookups, corporate currency conversion (`includes/sfdc_currency.js`), polymorphic `WhoId`/`WhatId` resolution (`includes/polymorphic_helper.js`), `SystemModstamp` (or `<alias>.CreatedDate` on append-only SObjects lacking `SystemModstamp`) audit tracking, `IsDeleted` architectural boundary (unfiltered `IsDeleted AS is_deleted` pass-through in source-aligned products vs. conditional `is_deleted` exclusion in 1:N child rollups and `*_overview` cohorts in consumption products), consumption SQL/YAML patterns, and `__c` custom field mapping.
* [Google Cloud BigLake / SAP BDC Patterns](references/source_patterns/bdc_patterns.md): `materializationType: view` constraint, zero-copy Delta Share querying, semantic unique keys, and catalog schemas.

---

## Quality Gate Checklist

When reviewing or authoring any Dataform model:
1. [ ] **Contract-First Schema Verification:** All referenced columns and primary keys verified against physical metadata or DDIC (no assumed naming or header/item field locations).
2. [ ] **Entity Grain & Unique Keys:** `uniqueKeys` array accurately reflects the true business grain (header, item, sub-item) and includes tenant isolation (`client_mandt` for SAP; org/tenant ID or primary business keys for Salesforce/custom).
3. [ ] **CTE Projection Alignment:** Downstream CTEs strictly reference exported aliases from upstream CTEs with no unprojected raw column leakage.
4. [ ] **Layer & Type Invariants:** Foundation `DATE`/`TIMESTAMP` fields are treated as native types (no `PARSE_DATE`, no `'00000000'` comparisons).
5. [ ] **Fanout Prevention:** All 1:N joins (any detail/text table whose composite key extends beyond the driving join key—see [SAP patterns](references/source_patterns/sap_patterns.md) for common examples) are guarded by aggregation/filtering to the driving key (upstream CTE dedup or child rollup) or `uniqueKeys` expanded to item level. Text table joins include language qualifier (`SPRAS = 'E'`).
6. [ ] **Incremental & Dependency Invariant:** For incremental models, `uniqueKeys` is non-empty with valid non-null identifying columns (no bare `NULLIF` or unguarded outer-joined keys); outer-joined key columns are `COALESCE`/`IFNULL`-guarded and cleaned up with `sql_helper.buildSentinelCleanupPostOp` (for base `FROM`/`INNER JOIN` keys, never add sentinel cleanup—for SAP sources, use `nullPrimaryKeyHandling` only when the wrapped column is a DD03L primary key of the foundation table; otherwise keep the base-table `COALESCE`/`IFNULL`); and keep direct Dataform dependencies (including upstream `blocking: true` assertions) within the per-action limit (see [core standards](references/core_standards.md)).
7. [ ] **Column Naming:** All columns are `snake_case` with source traceability suffixes.
8. [ ] **Audit Columns:** Mandatory audit columns (`source_last_updated_at`, `bq_loaded_at`) are present.
9. [ ] **If SAP:** Currency shifts applied via `currencyDecimalShift()`, `_dataaging` strictly excluded.
10. [ ] **If Salesforce:** `SystemModstamp` (or a qualified `"<alias>.CreatedDate"` on append-only SObjects lacking `SystemModstamp`, e.g. `CaseHistory`) feeds `source_last_updated_at` across all joined lookup tables; corporate currency conversion uses `const currency = require("includes/sfdc_currency.js");` with a top-level `WITH source_currency AS (...)` deduplication CTE; and the `IsDeleted` architectural boundary is respected (source-aligned products project `<alias>.IsDeleted AS is_deleted` unfiltered without `WHERE <alias>.IsDeleted IS FALSE`, while consumption products exclude `is_deleted = TRUE` conditionally inside 1:N child rollups and filter `WHERE NOT COALESCE(<detail>.is_deleted, FALSE)` in `*_overview` cohorts).
11. [ ] **If BDC:** `materializationType: view` is configured.
12. [ ] **Unit Tests:** the product's tests (`tests/unit/<custom_namespace>/test_<data_product_name>.py`) assert column presence, calculation accuracy, and unique key grain.

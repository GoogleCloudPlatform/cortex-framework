# Cortex Shared Functional Assertion Reference Templates

This directory (`src/data_modules/cortex/assertions/`) contains out-of-the-box, parameterized SQL assertion templates shared across SAP (`ecc`, `s4`, `sap_bdc`) and Salesforce (`sfdc`) foundation models and data products in the `cortex` namespace.

## Two-Boundary Resolution & Customer Customization

All `ModuleBuilder` plugins (`SapDataFoundationBuilder`, `SapProductBuilder`, `SfdcFoundationBuilder`, `SfdcProductBuilder`, `VersionedProductBuilder`, `FlatProductBuilder`) automatically search for `templateFile` paths in the following precedence order:
1. Leaf module directory (`<module>/<template>.sql` and `<module>/assertions/<template>.sql`)
2. Custom `table_settings.yaml` directory (`config/.../<template>.sql` and `config/.../assertions/<template>.sql`)
3. Active module's namespace root directory (`src/data_modules/<namespace>/assertions/<template>.sql`)
4. Builder-inherited shared namespace assertion directories (`src/data_modules/cortex/assertions/<template>.sql` via `ModuleBuilder.get_shared_assertion_dirs()`)
5. Workspace configuration directory and workspace root

Customers can reference any template directly by filename (e.g., `templateFile: iso_domain_compliance.sql` or `templateFile: acm_currency_conversion_check.sql`) and pass table-specific parameters under `params:`. To customize or override a shared template, place a file in `<customer_namespace>/assertions/` (for namespace-wide sharing) or `<module>/assertions/` (for a single data product).

> **Important:** Any upstream table referenced by an enabled assertion (`parentTable` in `foreign_key` / `cross_layer_parity` or `${ref("...")}` in custom SQL) **must** be deployed in the foundation or declared in the Data Product's `manifest.yaml` dependencies. `cortex-build` validates all enabled assertion table references at build time and raises a `CortexConfigError` if an enabled assertion references an undeployed table.
>
> **Global kill-switch & severity labels:** Set `data.assertionsEnabled: false` in `config.yaml` to disable all assertion actions, blocking dependencies, and in-transaction CDC checks globally without modifying `table_settings.yaml`. Rules may optionally declare `severity` (e.g., `severity: P1`) when `data.assertionSeverities` and `data.defaultAssertionSeverity` are configured in `config.yaml`.

---

## What Lives Here vs. Leaf `<module>/assertions/`

`src/data_modules/cortex/assertions/` only holds parameterized SQL templates that serve **multiple** tables across modules with configurable column/table parameters. A check coupled to a single data product table's schema lives in that leaf product's own `<module>/assertions/` folder, with its column names hardcoded and only business thresholds exposed as `params`:

| Connector | Leaf Rule | Location | Target Table |
|---|---|---|---|
| SAP | `document_flow_split_validation.sql` | [`../sap/products/sales_documents/assertions/`](../sap/products/sales_documents/assertions/document_flow_split_validation.sql) | `sales_document_flow` (ECC, S/4) |
| SAP | `zero_balance_ledger_parity.sql` | [`../sap/products/universal_journal/assertions/`](../sap/products/universal_journal/assertions/zero_balance_ledger_parity.sql) | `universal_journal_entry_line_items` (S/4) |
| SAP | `fsv_account_assignment_check.sql` | [`../sap/products/universal_journal/assertions/`](../sap/products/universal_journal/assertions/fsv_account_assignment_check.sql) | `universal_journal_entry_line_items` (S/4) |
| SAP | `hierarchy_completeness.sql` / `hierarchy_fsv_node_uniqueness.sql` | [`../sap/products/financial_statements/assertions/`](../sap/products/financial_statements/assertions/) | `financial_statements` (ECC, S/4) |
| SFDC | Consumption grain & rollup rules | `../sfdc/products/{case_management,leads_capture_conversions,opportunity_pipeline,sales_activities}/assertions/` | SFDC consumption overview & detail tables |

> **Note:** Even when a rule has `enabled: false`, `cortex-build` still validates template resolution and placeholder parameters at build time before omitting the disabled rule from the generated Dataform output. Table reference validation runs when a rule is enabled.

---

## Part 1: SAP Functional Assertion Reference Templates (`ecc` / `s4`)

### Shipped SAP Default Examples (`table_settings.default.yaml`)

The following out-of-the-box assertions are enabled by default (`blocking: false`) across the SAP foundation and data products:

| Module | Table | Shipped Rules |
|---|---|---|
| `sap/foundations/sap` | `makt` | `unique_key` on `[mandt, matnr, spras]` (multi-language fan-out check) |
| `sap/foundations/sap` | `vbak` | `unique_key` (`prunePartition: true`, `lookbackDays: 7`), `non_null` on `[mandt, vbeln]`, `accepted_values` on `vbtyp`, custom `sqlExpression` (`non_negative_netwr`) |
| `sap/products/customers` | `customers` (ECC, S/4) | `unique_key`, `non_null` on `[client_mandt, customer_number_kunnr]`, composite `foreign_key` (`[client_mandt, address_adrnr]` $\rightarrow$ `adrc` `[client, addrnumber]`), custom `sqlExpression` (`valid_customer_country`) |
| `sap/products/sales_documents` | `sales_document_items` (ECC, S/4) | `cross_layer_parity` against `vbap` (`netwr` with `sap_currency_decimal_shift` via `parentCurrencyColumn: waerk`, and `kwmeng`) |
| `sap/products/purchasing_documents` | `purchasing_document_items` (ECC, S/4) | `cross_layer_parity` against `ekpo` (`netwr` with `sap_currency_decimal_shift` via `currencyColumn: currency_key_waers`, and `menge`) |
| `sap/products/universal_journal` | `universal_journal_entry_line_items` (S/4) | `non_null` and `range` (`1900..2100`) on `year_of_posting_date_budat` (`prunePartition: true`, `lookbackDays: 3`), plus optional disabled `zero_balance_documents` and `fsv_account_assignment` custom rules |

### SAP Cross-Layer Metric & Quantity Parity: built-in `cross_layer_parity` standard rule
Cross-layer parity is a built-in standard rule supporting any number of join-key columns and metrics while scanning each table once.
* **SAP T-Code Reference**: `ME2N` (`EKPO` + `TCURX`), `VA05` (`VBAP` + `TCURX`), `FBL5N` (`ACDOCA` + `TCURX`)
* **Target Models**: any data product table whose rows can be traced back to one foundation table
* **What it checks**: For each key (after filters), it sums every metric on both sides and reports:
  * `missing_in_child` / `missing_in_parent`: the key exists on only one side
  * `row_count_mismatch`: the key has a different number of rows on each side (fan-out or dropped rows)
  * `value_mismatch`: a metric differs by more than `tolerance`. NULL sums count as 0.
* **Example `table_settings.yaml` (`sales_documents` — parent-side currency column)**:
```yaml
s4:
  sales_document_items:
    assertions:
      enabled: true
      standardRules:
        - ruleType: cross_layer_parity
          parentTable: vbap
          columns: [client_mandt, document_number_vbeln, item_number_posnr]
          parentColumns: [mandt, vbeln, posnr]
          tolerance: 0.01
          metrics:
            - name: net_value
              column: net_value_of_the_sales_document_item_in_document_currency_netwr
              parentColumn: netwr
              conversion: sap_currency_decimal_shift
              parentCurrencyColumn: waerk   # shift applied to the foundation value
            - column: cumulative_order_quantity_kwmeng
              parentColumn: kwmeng          # conversion defaults to none
```
* **Example `table_settings.yaml` (`purchasing_documents` — child-side currency column when parent `ekpo` has no currency)**:
```yaml
s4:
  purchasing_document_items:
    assertions:
      enabled: true
      standardRules:
        - ruleType: cross_layer_parity
          parentTable: ekpo
          columns:
          - client_mandt
          - purchasing_document_number_ebeln
          - item_number_of_purchasing_document_ebelp
          parentColumns: [mandt, ebeln, ebelp]
          tolerance: 0.01
          metrics:
            - name: net_order_value
              column: net_order_value_in_po_currency_netwr
              parentColumn: netwr
              conversion: sap_currency_decimal_shift
              currencyColumn: currency_key_waers  # un-shifts the product value (WAERS comes from EKKO)
            - column: po_quantity_menge
              parentColumn: menge
```
* **Options**:
  * `parentColumns`: parent-side join keys, matched to `columns` by position. Defaults to `columns`.
  * `metrics[].conversion`: `none` (default) or `sap_currency_decimal_shift`.
    * `sap_currency_decimal_shift` applies the TCURX decimal shift, using the same formula as `currency.js` (SAP tables only; requires `tcurx` deployed or declared and either `parentCurrencyColumn` or `currencyColumn`).
    * `none` has no SAP dependency and works for any source.
  * `parentFilter` / `childFilter`: structured row scoping (`column: [allowed values]`, ANDed).
  * `compareRowCounts` (default `true`): set to `false` when the data product aggregates to a coarser grain than the parent.
  * `tolerance` (default `0`): absolute difference allowed per key and metric.
* **Constraints**:
  * `blocking: true` and `prunePartition: true` are rejected on `cross_layer_parity`.
  * Key columns must have matching types on both sides (`'000010'` never matches `10`).
  * Two parity rules against the same parent need explicit `name`s.

### Multi-Language (`SPRAS`) Fan-Out Prevention: built-in `unique_key` standard rule
Use the built-in `unique_key` rule on the text table's full key (client, entity key, language) so duplicate text rows never fan out downstream joins.
* **SAP Reference**: text tables such as `MAKT`, `TVKOT`, `T001T`, `T023T`
* **Example (`makt` in the SAP foundation `table_settings.default.yaml`)**:
```yaml
- source:
    tableName: makt
  target:
    assertions:
      enabled: true
      standardRules:
        - ruleType: unique_key
          columns: [mandt, matnr, spras]
          blocking: false
```

### SAP Template 1 & 2: Master Data Completeness & ISO Standard Domain Compliance
* **Files**:
  * [iso_domain_compliance.sql](./iso_domain_compliance.sql)
  * [master_text_coverage.sql](./master_text_coverage.sql)
* **SAP T-Code Reference**: `OY01` (`T005`), `OY03` (`TCURC`), `CUNI` (`T006`), `MM60` (`MAKT`)
* **Target Models**: `materials`, `customers`, `vendors` (`iso_domain_compliance.sql`); `materials` (`master_text_coverage.sql`)
* **Example `table_settings.yaml` (`materials`)**:
```yaml
s4:
  materials:
    assertions:
      enabled: true
      customRules:
        - name: material_uom_iso_compliance
          blocking: false
          templateFile: iso_domain_compliance.sql
          params:
            reference_table: t006
            client_col: client_mandt
            entity_key_col: material_number_matnr
            domain_col: base_unit_of_measure_meins
            ref_client_col: mandt
            ref_key_col: msehi
            ref_iso_col: isocode
        - name: material_text_coverage_99pct
          blocking: false
          templateFile: master_text_coverage.sql
          params:
            text_table: makt
            client_col: client_mandt
            entity_key_col: material_number_matnr
            deletion_flag_col: flag_material_for_deletion_at_client_level_lvorm
            text_client_col: mandt
            text_key_col: matnr
            language_col: spras
            description_col: maktx
            reporting_language: E
            min_coverage_ratio: 0.99
```

### SAP Template 3: Temporal Boundary & SAP Special Fiscal Period Continuity (`013–016`)
* **File**: [fiscal_period_boundary_continuity.sql](./fiscal_period_boundary_continuity.sql)
* **SAP T-Code Reference**: `OB29` (`T009`, `T009B`), `OB52`
* **Target Models**: `universal_journal_entry_line_items`, `accounts_receivable`, `accounts_payable`
* **Example `table_settings.yaml` (`universal_journal`)**:
```yaml
s4:
  universal_journal_entry_line_items:
    assertions:
      enabled: true
      customRules:
        - name: fiscal_period_boundary_continuity
          blocking: false
          templateFile: fiscal_period_boundary_continuity.sql
          params:
            company_code_table: t001
            fiscal_variant_table: t009
            client_col: client_rclnt
            company_code_col: company_code_rbukrs
            document_number_col: accounting_document_number_belnr
            fiscal_year_col: fiscal_year_gjahr
            posting_period_col: posting_period_poper
            posting_date_col: posting_date_in_the_document_budat
            cc_client_col: mandt
            cc_company_code_col: bukrs
            cc_variant_col: periv
            fv_client_col: mandt
            fv_variant_col: periv
            fv_normal_periods_col: anzbp
            fv_special_periods_col: anzsp
            min_valid_date: "1990-01-01"
            max_future_days: 365
```

---

## Part 2: Salesforce (`sfdc`) Functional Assertion Reference Templates

> **Important (SFDC Layer Scope & Foundation Dependencies):**
> * **`acm_currency_conversion_check.sql` and `polymorphic_owner_integrity.sql`** reference Foundation SObject tables directly (`${ref("currency_type")}`, `${ref("dated_conversion_rate")}`, `${ref("user")}`) using PascalCase columns (`IsoCode`, `DecimalPlaces`, `Id`, `Name`, `Username`), so they target **Source-Aligned Data Products** (bound to `sfdc/foundations/sfdc`).
> * **`lead_conversion_completeness.sql`** is self-contained on `${ctx.self()}` and works across **Foundation (`lead`), Source-Aligned (`leads`), and Consumption (`leads_capture_conversions`)** layers.

### Soft-Delete (`is_deleted`) Scope Boundary Across SFDC Layers

Salesforce CDC tables in the Foundation and Source-Aligned Data Product layers preserve all records in-place via atomic Dataform `MERGE` on `Id` / `<entity>_id`, exposing `IsDeleted` (Foundation) and `is_deleted` (Source-Aligned) without filtering out soft-deleted rows. Soft-deleted records are excluded only in Consumption Data Products (`opportunity_pipeline_overview`, `leads_capture_conversions_overview`, `sales_activities_overview`, `case_management_overview`, and 1:N child rollups / `ARRAY_AGG` arrays on base consumption detail tables).

Because Foundation and Source-Aligned tables maintain 1:1 unfiltered row parity:
* Built-in `cross_layer_parity` and `foreign_key` standard rules between Foundation CDC tables and Source-Aligned Data Product tables require **no** `IsDeleted = FALSE` filter.
* Standard `unique_key` rules validate that incremental CDC `MERGE` operations never duplicate primary keys across initial and delta loads.

### SFDC Cross-Layer Metric & Row Count Parity: built-in `cross_layer_parity` standard rule
* **Target Models**: all 27 SFDC source-aligned data product tables (against their Foundation SObject tables) and base consumption detail tables (`opportunity_pipeline`, `leads_capture_conversions`, `case_management`).
* **Example `table_settings.yaml` (`opportunities`)**:
```yaml
opportunities:
  assertions:
    enabled: true
    standardRules:
      - ruleType: cross_layer_parity
        parentTable: opportunity
        columns: [opportunity_id]
        parentColumns: [Id]
        tolerance: 0.01
        metrics:
          - name: amount
            column: amount
            parentColumn: Amount
```

### SFDC Template 1: Advanced Currency Management (ACM) Conversion Accuracy
* **File**: [acm_currency_conversion_check.sql](./acm_currency_conversion_check.sql)
* **Salesforce Reference**: `DatedConversionRate` (`StartDate <= CloseDate < NextStartDate`) with `CurrencyType` fallback and corporate currency `DecimalPlaces` rounding.
* **Target Models**: `opportunities`, `opportunities_history` (Source-Aligned Data Products).
  * **Multi-Currency / ACM Prerequisite**: Requires `currency_type` and `dated_conversion_rate` deployed in `sfdc/foundations/sfdc`; single-currency or non-ACM orgs without those tables deployed must leave this rule disabled.
  * **`opportunities_history.prev_amount` Note**: `opportunities_history.js` converts `PrevAmount` using `CloseDate` (`close_date`), so pass `effective_date_col: close_date` (not `prev_close_date`) when asserting `prev_amount_corporate_currency`.
* **Example `table_settings.yaml` (`opportunities`)**:
```yaml
opportunities:
  assertions:
    enabled: true
    customRules:
      - name: acm_amount_corporate_currency_check
        enabled: false
        blocking: false
        templateFile: acm_currency_conversion_check.sql
        params:
          entity_key_col: opportunity_id
          currency_col: currency_iso_code
          effective_date_col: close_date
          amount_col: amount
          converted_amount_col: amount_corporate_currency
          tolerance: 0.01
```

### SFDC Template 2: Polymorphic Owner Integrity (User `005` vs. Queue `00G`)
* **File**: [polymorphic_owner_integrity.sql](./polymorphic_owner_integrity.sql)
* **Salesforce Reference**: Polymorphic `OwnerId` resolution across `User` (`005%`) and `Group` / Queue (`00G%`).
* **Target Models**: `cases`, `leads`, `tasks` (Source-Aligned Data Products for Queue-capable SObjects, requiring `user` deployed in `sfdc/foundations/sfdc`).
  * **User-Only & Calendar SObjects**: Standard User-only SObjects (`accounts`, `contacts`, `opportunities`, `campaigns`, `assets`) cannot be owned by Queues (`00G`) and should use a standard `foreign_key` rule to `user` (`parentColumns: [Id]`). `Event.OwnerId` (`events`) is polymorphic over `User` (`005`) and Public/Resource `Calendar` (`023`), not `Queue` (`00G`).
* **Example `table_settings.yaml` (`cases`)**:
```yaml
cases:
  assertions:
    enabled: true
    customRules:
      - name: polymorphic_owner_integrity
        enabled: false
        blocking: false
        templateFile: polymorphic_owner_integrity.sql
        params:
          entity_key_col: case_id
          owner_id_col: owner_id
          owner_name_col: owner_name
          owner_username_col: owner_username
```

### SFDC Template 3: Lead Conversion Lifecycle Completeness
* **File**: [lead_conversion_completeness.sql](./lead_conversion_completeness.sql)
* **Salesforce Reference**: `Lead` conversion state invariants (`IsConverted`, `ConvertedDate`, `ConvertedAccountId`, `ConvertedContactId`).
* **Target Models**: `lead` (Foundation), `leads` (Source-Aligned), `leads_capture_conversions` (Consumption).
  * **Post-Conversion Hard-Delete Note**: In Salesforce, `Lead.ConvertedAccountId` and `Lead.ConvertedContactId` are nullable lookup fields (`nillable: true`). If a converted Account or Contact is later hard-deleted without merge (e.g., GDPR/CCPA erasure), Salesforce clears `ConvertedAccountId` / `ConvertedContactId` to `NULL` while `IsConverted` remains `TRUE`. Keep `blocking: false` in orgs that hard-delete Accounts or Contacts after lead conversion.
* **Example `table_settings.yaml` (`leads`)**:
```yaml
leads:
  assertions:
    enabled: true
    customRules:
      - name: lead_conversion_completeness
        enabled: false
        blocking: false
        templateFile: lead_conversion_completeness.sql
        params:
          entity_key_col: lead_id
          is_converted_col: is_converted
          converted_date_col: converted_date
          converted_account_id_col: converted_account_id
          converted_contact_id_col: converted_contact_id
```

# Source System Reference: Custom & Multi-Source Mashups (custom)

## 1. Overview & Architecture
Custom data products combine data from one or more foundations or upstream products (e.g. SAP customers joined with Salesforce accounts), or model an internal source that has no dedicated guide.

- **Builder:** `builder: flat_product`. Use the templates in `create_data_product/assets/flat_product/`: [manifest](../../assets/flat_product/manifest.yaml.md), [table settings](../../assets/flat_product/table_settings.yaml.md), [definitions](../../assets/flat_product/definitions.js.md) (Example B is the multi-source file), and the shared [definition rules](../../assets/definitions_rules.md).
- Use `sap_product` instead when the product is SAP-driven and needs ECC/S4-specific files ([sap_s4.md](sap_s4.md)). It also accepts extra non-SAP dependencies, as long as at least one dependency resolves to an SAP version.

---

## 2. Namespace & Scaffolding Rules
- Custom modules MUST be created under a custom namespace folder: `src/data_modules/<custom_namespace>/<source>/products/<product_type>/`. For multi-source products, use the driving source or a neutral folder name (e.g. `cross_domain`).
- The namespace must be mapped in `<config_path>` under `data.namespaces` (alongside `cortex` when depending on `cortex.*` foundations or products):
  ```yaml
  data:
    namespaces:
      - name: cortex
      - name: acme_analytics
        path: ../src/data_modules/acme_analytics  # Relative to the config/ folder
  ```
- Modules in the namespace are then referenced by dotted `modulePath` (e.g. `acme_analytics.cross_domain.products.customer_360`) under `data.modules.products` in `<config_path>`.

---

## 3. Dependencies
- One manifest dependency key per source. Each key is bound in `<config_path>` under `dependencyBindings` to a module id from `data.modules.foundations`, `data.modules.products` or a catalog. The build fails on an unbound key.
- The manifest `modulePath` of a dependency must equal the bound module's `modulePath` (e.g. `cortex.sap.foundations.sap`, `cortex.sfdc.foundations.sfdc`, or `cortex.sap.products.customers` for an upstream product).
- `moduleConfig.sources.<key>.datasetId` resolves to:

| Bound module | Dataset |
|:--|:--|
| Foundation | Its `dataTargetId` dataset (its `dataSourceId` when `external: true`) |
| Data product | Its `dataTargetId` dataset |
| Catalog (Analytics Hub, lakehouse) | The linked or physical dataset |

- **Helpers:** `includes/currency.js` and the other SAP helpers exist only when a `*.sap.*` module is enabled in the config; `includes/sfdc_currency.js` and `includes/polymorphic_helper.js` exist when a `*.sfdc.*` module is enabled.
- **Metadata:** inspect every source with `uv run cortex-metadata show --config <config_path> --module-id <module_id> --table <table_name>`.

---

## 4. Cross-Source Naming & Harmonization
- **Traceability prefixes:** when blending entities, prefix columns with the source system (e.g. `sap_customer_kunnr`, `sfdc_account_id`).
- **Key mapping:** cross-system keys rarely match directly. Normalize type, case and padding in the join (e.g. `LTRIM(kna1.kunnr, '0') = acc.SAP_Customer_Number__c`), and check for fan-out with `cortex-metadata erd`.
- **Timestamps:** each source has its own change column (`recordstamp` for SAP, `SystemModstamp` for Salesforce). Combine them with `GREATEST(...)` for `source_last_updated_at`, and pass fully qualified columns to `incremental.getFilter(...)`.
- **Source rules still apply:** SAP client (`mandt`) and currency shift, Salesforce corporate currency conversion (`includes/sfdc_currency.js`), etc. See each source guide.
- Audit columns, naming and grain follow [data_modeling_standards](../../../data_modeling_standards/SKILL.md).

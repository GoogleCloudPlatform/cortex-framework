# manifest.yaml Template (`flat_product` builder)

Use for Salesforce, BigLake/BDC, custom and multi-source products. The per-source values (module path, table names, dependency key) are in the source guide, e.g. [salesforce.md](../../references/sources/salesforce.md) or [custom.md](../../references/sources/custom.md).

- Every key under `dependencies` is a **binding name** (free-form, e.g. `sfdcModule`, `sapModule`, `customersProduct`). It must match a key under `dependencyBindings` in `<config_path>`, and `moduleConfig.sources.<key>` in the definitions. The build fails if a key is not bound.
- Allowed top-level keys: `displayName`, `description`, `documentation`, `category`, `dependencies`, `builder`, `labels`. Any other key fails validation (a legacy `type:` is ignored with a deprecation warning; remove it). Optional `labels` (lowercase values, scalar or list) become Knowledge Catalog labels, e.g. `{line_of_business: sales, salesforce_module: sales_cloud}`.
- Dependency shapes:

| Depends on | Shape | Notes |
|:--|:--|:--|
| A non-SAP foundation (e.g. Salesforce) | `modulePath` + flat `tables: [...]` | `tables` must not be empty. |
| The SAP foundation | `modulePath` + `supportedVersions` + `tables.common/ecc/s4` | Same as [sap_product](../sap_product/manifest.yaml.md). A flat `tables` list also works if the product doesn't care about the SAP version. |
| Another data product | `modulePath` of the product; `tables` optional | Reads the other product's target dataset. |

```yaml
displayName: <DisplayName>
description: <Description of the data product>
category: source_aligned_product # or consumption_product
dependencies:
  <dependency_key_a>:          # e.g. sfdcModule
    modulePath: <module_path_a> # e.g. cortex.sfdc.foundations.sfdc
    tables:
      - <table_a_1>
      - <table_a_2>
  # Multi-source products add one key per source:
  # <dependency_key_b>:
  #   modulePath: <module_path_b>
  #   tables:
  #     - <table_b_1>
builder: flat_product
```

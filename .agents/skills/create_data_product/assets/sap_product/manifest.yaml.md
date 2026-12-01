# manifest.yaml Template (`sap_product` builder)

- The dependency key (`sapModule`) is a **binding name**. It must match the key under `dependencyBindings` in `<config_path>` and `moduleConfig.sources.<key>` in the definitions.
- `tables` lists the **foundation (target) table names** in lowercase, including helper tables such as `tcurx` and `t001`: `common` for both versions, `ecc`/`s4` for version-only tables. A version key needs that version in `supportedVersions`.
- Allowed top-level keys: `displayName`, `description`, `documentation`, `category`, `dependencies`, `builder`, `labels`; any other key fails validation (a legacy `type:` is ignored with a deprecation warning; remove it). Shipped SAP products set `labels: {line_of_business: <line_of_business>, sap_module: <sap_module>}` (scalar or list), which become Knowledge Catalog labels.
- For `flat_product` (Salesforce, BigLake/BDC, custom, multi-source), use [flat_product/manifest.yaml.md](../flat_product/manifest.yaml.md).

```yaml
displayName: <DisplayName>
description: <Description of the data product>
category: source_aligned_product # or consumption_product
dependencies:
  sapModule:
    modulePath: cortex.sap.foundations.sap
    supportedVersions:
      - ecc
      - s4
    tables:
      common:
        - <table_name_1>
        - <table_name_2>
      # s4:          # Optional: tables that exist only in S/4HANA (e.g. acdoca)
      #   - acdoca
builder: sap_product
```

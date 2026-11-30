# Main Configuration Template

Add only the entries your product needs to `<config_path>`. Do not remove or reorder existing entries.
The authoritative, fully commented reference is `<config_path>.example`.

```yaml
data:
  # assertionsEnabled: true                  # global data quality switch (default true); see references/data_quality_assertions.md
  # security: {...}                          # optional Row/Column-Level Security (Tier 1/2); see references/row_and_column_security.md
  namespaces:
    - name: cortex
    - name: <namespace>                      # your custom namespace (exact string from the user)
      path: ../src/data_modules/<namespace>

  datasets:                                  # only add ids that do not already exist
    - id: product_target
      projectId: <target_project_id>
      datasetId: <target_dataset>

  modules:
    foundations:                             # usually already present - reference, do not duplicate
      - moduleId: erp                        # SAP foundation
        modulePath: cortex.sap.foundations.sap
        dataSourceId: sap_raw
        dataTargetId: sap_foundation
        moduleSettings:
          sapVersion: s4                     # ecc | s4
          mandt: "100"
      - moduleId: sfdc                       # Salesforce foundation
        modulePath: cortex.sfdc.foundations.sfdc
        dataSourceId: sfdc_raw
        dataTargetId: sfdc_foundation        # omit when external: true

    products:
      # ...
      - moduleId: <unique_module_id>
        modulePath: <namespace>.<source>.products.<data_product_name>
        dependencyBindings:
          <dependency_key>: <foundation_or_product_module_id>   # e.g. sapModule: erp | sfdcModule: sfdc
        dataTargetId: <target_id>            # must match an id in data.datasets
        # inlineTableSettings:               # optional per-environment overrides (or tableSettings: "<file>.yaml", relative to the config dir);
        #   <table_name>:                    # merged per table onto table_settings.default.yaml (sap_product: under ecc:/s4:/common:)
        #     security: {...}                # Tier 3 Row/Column-Level Security lives only here, never in the blueprint
```

**Rules**
* Every key under `dependencies:` in the product `manifest.yaml` must appear in `dependencyBindings`.
* `modulePath` must match the folder path under `src/data_modules/` (dots instead of slashes).
* A foundation with `external: true` must not have a `dataTargetId`; products then read its `dataSourceId` directly.
* `tableSettings` and `inlineTableSettings` are mutually exclusive on one module.

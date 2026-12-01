# Source System Reference: Google Cloud BigLake / SAP BDC Catalogs (biglake_bdc)

## 1. Overview & Architecture
Google Cloud BigLake Lakehouse Catalogs enable zero-copy querying of external data lake assets and SAP Business Data Cloud (BDC) data products shared via Delta Sharing (`lakehouse_delta_share`).

---

## 2. Configuration in the active config (`<config_path>`)
Lakehouse catalogs are declared in the `data.modules.catalogs` section:
```yaml
catalogs:
  - id: sap_bdc_catalog
    type: lakehouse_delta_share
    bindsNamespaces: [sap_bdc]
    connectionSettings:
      catalogId: sap_bdc_catalog
      projectId: YOUR_PROJECT_ID
      location: europe-west3
      shares:
        - shareId: sap_bdc_prod_share
```

---

## 3. Builder & Modeling Constraints
- **Builder:** `FlatProductBuilder` (`builder: flat_product`).
- **Materialization Constraint (CRITICAL):** SAP BDC data products query external Delta Shares directly. They MUST be materialized as views:
  ```yaml
  materializationType: view
  ```
  Physical tables, incremental loading, and partitioning are NOT supported on direct Delta Share catalog references.
- **Table settings:** flat, using the [flat_product table settings](../../assets/flat_product/table_settings.yaml.md) (`<table_name>: {materializationType: view, ...}`, no `ecc:`/`s4:` keys). Definitions still follow the shared [definition rules](../../assets/definitions_rules.md), except the incremental ones (views have no watermark).

---

## 4. Discovery & Metadata Tooling
- **Inspect Schema:** `uv run cortex-metadata show --config <config_path> --module-id sap_bdc_catalog --table <table_name>` (auto-fetches and caches from Delta Share catalog if not cached).
- **Fetch Schema:** `uv run cortex-metadata fetch --config <config_path> --module-id sap_bdc_catalog`.
- **List Catalog Tables:** `uv run cortex-metadata list --config <config_path> --category catalogs`.

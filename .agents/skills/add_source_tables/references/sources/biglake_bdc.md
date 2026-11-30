# Foundation Source Reference: BigLake Lakehouse & Delta Sharing

## Overview
Cortex Framework connects to external data lakes and SAP Datasphere via **BigLake Lakehouse Delta Sharing** catalogs. Rather than replicating data through physical ETL/ELT pipelines, external lakehouse tables are exposed directly as zero-copy BigLake external tables or views.

---

## 1. Lakehouse Catalog Configuration (`<config_path>`)
External catalogs are registered under `data.modules.catalogs`:

```yaml
catalogs:
  - id: sap_bdc_catalog
    type: lakehouse_delta_share
    bindsNamespaces: [sap_bdc]
    enabled: true
    connectionSettings:
      catalogId: sap_bdc_catalog
      projectId: your-gcp-project
      location: us-central1
      shares:
        - shareId: product_v1_demodata
        - shareId: customer_v1_demodata
```

---

## 2. Registering New Shares & Tables
When a new external share or table is made available in the lakehouse:
1. **Add Share ID:** Append the new share identifier to `shares:` list under the appropriate catalog in `<config_path>`.
2. **Namespace Binding:** Verify that `bindsNamespaces` includes the target namespace prefix (e.g. `sap_bdc`).
3. **Manifest Binding:** Downstream data products reference external shares via `dependencyBindings`:
   ```yaml
   dependencyBindings:
     sapBdcProduct: sap_bdc_catalog.product
   ```

---

## 3. Modeling Constraints
* **Zero-Copy External Querying:** Delta Sharing tables are external tables; they do not require CDC merge logic.
* **View Constraint:** Downstream data product models built on Delta Sharing tables must specify `materializationType: view` in `table_settings.default.yaml` to avoid unauthorized physical materialization if cross-region or storage policies restrict data replication.

---

## 4. Metadata Discovery
- **List Catalog Tables:** `uv run cortex-metadata list --config <config_path> --category catalogs`
- **Inspect Table Schema:** `uv run cortex-metadata show --config <config_path> --module-id sap_bdc_catalog --table <share_or_table_name>` (auto-fetches directly from Delta Share catalog on cache miss)

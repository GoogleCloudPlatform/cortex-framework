# Source Modeling Patterns: Google Cloud BigLake / SAP BDC Catalogs

## 1. View Materialization Constraint (CRITICAL)
SAP Business Data Cloud (BDC) data products query external Delta Shares directly via BigLake Lakehouse Catalogs.
* They MUST be materialized as views:
  ```yaml
  materializationType: view
  ```
* Physical tables, incremental partitioning, and clustering are NOT supported on direct Delta Share catalog references.

---

## 2. Unique Key & Entity Grain Composition
* In BDC consumption models, `uniqueKeys` represent the semantic identity of the shared business object (e.g. `[sales_order]`, `[product]`). BDC entity keys carry no identifier suffix (`_id`, `_number`): keep the shared column names as they are and do not add one.

---

## 3. Metadata & Catalog Reflection
* Schema metadata is discovered via `uv run cortex-metadata fetch --config <config_path> --module-id <catalog_id>` without copying physical tables to BigQuery.

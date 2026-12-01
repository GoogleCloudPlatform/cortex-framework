# Foundation Source Reference: Google Cloud Analytics Hub

## Overview
Google Cloud **Analytics Hub** allows organizations to securely share and consume data across project and enterprise boundaries. In Cortex Framework V7, subscribed Analytics Hub listings are integrated as external catalog sources via the native `analytics_hub` catalog builder.

This enables zero-copy consumption of external, public, or cross-project datasets (e.g. Dun & Bradstreet, Google Trends, ESG benchmarks, weather data, or central corporate master data) directly within Dataform data products.

---

## 1. Subscribing to an Analytics Hub Listing
Before registering the catalog in Cortex Framework:
1. Locate the listing in Google Cloud Console: **BigQuery** -> **Analytics Hub**.
2. Click **Subscribe** to create a linked dataset in your target GCP project.
3. Note the subscribed project ID, linked dataset ID, location, and the listing ID:
   - `projectId`: GCP Project where the linked dataset resides.
   - `datasetId`: Name of the BigQuery linked dataset.
   - `location`: BigQuery region (e.g. `US`, `EU`, `us-central1`).
   - `listingId` *(Optional)*: Full resource name `projects/[PROJECT]/locations/[LOCATION]/dataExchanges/[EXCHANGE]/listings/[LISTING]`.

---

## 2. Catalog Configuration in `<config_path>`
Register the Analytics Hub linked dataset under `data.modules.catalogs`:

```yaml
catalogs:
  - id: ah_dnb_catalog
    type: analytics_hub
    bindsNamespaces: [cortex.external.dnb]
    enabled: true
    connectionSettings:
      projectId: your-gcp-project-id
      datasetId: dnb_global_contact_authority_sample
      location: US
      listingId: projects/data_provider/locations/US/dataExchanges/dnb_exchange/listings/dnb_listing
    inlineTableSettings:
      tables:
        - dnb_mdm_p_bgd_us_gca_v3_sample_shared
        - company_profiles
```

### Key Configuration Properties
* **`id`:** Internal logical identifier for referencing this catalog.
* **`type: analytics_hub`:** Activates `AnalyticsHubCatalogBuilder` in Cortex Framework.
* **`bindsNamespaces`:** Logical namespace prefixes provided by this catalog (e.g. `cortex.external.dnb`). When set, a product bound to the catalog must declare that dependency in its `manifest.yaml` with a `modulePath` equal to or under one of them; otherwise config validation fails.
* **`inlineTableSettings`:** **Mandatory for Analytics Hub.** Explicit whitelist of tables from the linked dataset to declare as Dataform sources: `tables` (all variants) and/or `variants` (variant-specific lists, e.g. `s4: [acdoca]`). At least one table is required.

---

## 3. Builder & Compilation Behavior (`cortex-build`)
When `cortex-build` executes:
1. `AnalyticsHubCatalogBuilder` queries the metadata for all tables specified in `inlineTableSettings.tables`.
2. It automatically registers Dataform external sources for each table in the sources registry.
3. No physical data is copied or transformed; queries reference the live linked dataset in BigQuery.

---

## 4. Binding Dependencies in Downstream Data Products
The product's `manifest.yaml` declares the dependency under a `modulePath` covered by `bindsNamespaces`:

```yaml
dependencies:
  dnbCompany:
    modulePath: cortex.external.dnb
```

The product entry in `<config_path>` binds that key to the catalog:

```yaml
products:
  - moduleId: customer_enrichment
    modulePath: custom.crm.products.customer_enrichment
    dataTargetId: product_target
    dependencyBindings:
      # Option A: 1-part catalog ID
      # dnbCompany: ah_dnb_catalog
      # Option B: 2-part catalog ID with table name
      dnbCompany: ah_dnb_catalog.company_profiles
```

In the Dataform `.js` definition, reference the linked dataset with its project, because it usually lives in another project than the product:
```javascript
SELECT
  cust.client_mandt,
  cust.customer_id_kunnr,
  dnb.duns_number,
  dnb.employee_count,
  dnb.annual_revenue
FROM
  ${ctx.ref(moduleConfig.sources.sapModule.datasetId, "kna1")} AS cust
LEFT JOIN
  ${ctx.ref(moduleConfig.sources.dnbCompany.projectId, moduleConfig.sources.dnbCompany.datasetId, "company_profiles")} AS dnb
  ON cust.tax_number_stcd1 = dnb.tax_id
```

---

## 5. Metadata Discovery
- **List Catalog Tables:** `uv run cortex-metadata list --config <config_path> --category catalogs`
- **Inspect Table Schema:** `uv run cortex-metadata show --config <config_path> --module-id ah_dnb_catalog --table <table_name>` (auto-fetches directly from BigQuery linked dataset on cache miss)

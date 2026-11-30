## Impact Analysis Report

### 1. Target Data Product Details
- **Data Product Name**: `<type>`
- **Active Namespace**: `<custom_namespace>` (must not be `cortex`; see the scope guard)
- **Current State**: (Working | Broken | New Field Request)

### 2. Downstream Dependency Mapping
Detail any other models, views, or configurations that reference the tables/columns being changed.
| Downstream File/Model | Columns Referenced | Potential Impact / Risk | Mitigation Strategy |
|:---|:---|:---|:---|
| | | | |

### 3. GCP & BI Deployed Assets Impact (BigQuery, Data Catalog & Looker)
*Always fill this section. BigQuery views come from the `INFORMATION_SCHEMA.VIEWS` query in Phase 1. Looker is inspected only when Looker tools are available. Write "Not inspected: <reason>" for any part that could not be checked.*
- **Target GCP Project**: `<buildProjectId>`
- **Target Datasets Inspected**: `<foundationTarget.datasetId>` / `<productTarget.datasetId>`
- **GCP Inspect Results**:
  * List any external GCP views, scheduled queries, or downstream GCP resources found referencing these tables/columns:
  | GCP Resource Path | Column(s) Referenced | Impact / Action Required |
  |:---|:---|:---|
  | | | |
- **Looker BI Inspect Results**:
  * List any Looker views, LookML explores, dimensions/measures, or active dashboards found referencing these tables/columns:
  | LookML File / Explore | Field(s) Referenced | Impact / Action Required |
  |:---|:---|:---|
  | | | |

### 4. Foundation & Source Schema Alignment
Verify if raw source tables and foundation columns exist to support the new change.
- **New Foundation Tables Needed**: (None | Yes, specify SAP tables or Salesforce SObjects such as lookup/currency tables)
- **New Foundation Fields Needed**: (None | Yes, specify fields & SAP version ECC/S4HANA or Salesforce SObject API names)
- **Field Existence in Foundation config**: (Verified | Missing - action required)

### 5. Data Quality & Security Impact
- **Assertions affected**: (None | rules on `<table>` referencing changed columns, and the planned fix)
- **Security governance**: (No `data.security` | Tier 2 rules / Tier 3 blocks matching the product, and how the change affects their column and row matches)

### 6. Potential Risks & Breaking Changes
- **Backward Compatibility**: (Fully Compatible | Breaking Change, specify)
- **Incremental Merge Strategy Impact**: (No impact | Key changes require full refresh, specify)

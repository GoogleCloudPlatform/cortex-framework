# Sales Performance & Revenue Forecast Assistant

Pre-built BigQuery Conversational Analytics Data Agent template combining **SAP Sales & Distribution (`sap_sd`)** actuals and order backlog with **Salesforce Sales Cloud & Service Cloud** pipeline, rep activity, lead velocity, and support escalation signals.

## Required Cortex Data Products

Ensure the following Data Products are enabled under `data.modules.products` in `config.yaml` before running `cortex-create-ca-agents`:

### SAP Data Products
- `sales_performance` (`cortex_samples.sap.products.sales_performance` — `sales_performance`)
- `sales_documents` (`cortex.sap.products.sales_documents` — `sales_document_flow`)
- `customers` (`cortex.sap.products.customers` — `customers`)
- `materials` (`cortex.sap.products.materials` — `materials`, `material_groups`)

### Salesforce Data Products
- `opportunity_pipeline` (`cortex.sfdc.products.opportunity_pipeline` — `opportunity_pipeline`, `opportunity_pipeline_overview`)
- `sales_activities` (`cortex.sfdc.products.sales_activities` — `sales_activities`, `sales_activities_overview`)
- `leads_capture_conversions` (`cortex.sfdc.products.leads_capture_conversions` — `leads_capture_conversions`, `leads_capture_conversions_overview`)
- `case_management` (`cortex.sfdc.products.case_management` — `case_management`, `case_management_overview`)
- `accounts` (`cortex.sfdc.products.accounts` — `accounts`)

## Example `config.yaml` Usage

```yaml
conversationalAnalytics:
  enabled: true
  agents:
    - agentId: cortex-sales-revenue-forecast-assistant
      enabled: true
      contextVersion: published
      agentSettings: "../src/agents/cortex/sap_sfdc/sales_performance_revenue_forecast/agent_settings.yaml"
```

## Customization Notes
- **Optional Support Signal (`case_management`)**: If Salesforce Service Cloud (`case_management`) is not deployed in your environment, remove the `case_management` entry from `dataProducts` and `schemaRelationships` in a local copy of `agent_settings.yaml`.
- **ERP Account Bridge**: Out-of-the-box cross-system account matching resolves `accounts.source_system_identifier` and `accounts.account_number` against SAP `customers.customer_number_kunnr` (Tier 1), `customers.account_number_of_vendor_or_creditor_lifnr` (Tier 2), and normalized account name fallback (Tier 3).

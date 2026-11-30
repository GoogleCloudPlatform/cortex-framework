# SAP Inbound Logistics Risk Agent

Pre-built BigQuery Conversational Analytics Data Agent template for Supply Chain Control Tower leads, Inbound Logistics Risk managers, Procurement analysts, and Plant Materials planners. Synthesizes **SAP Business Data Cloud (BDC)** inbound delivery and PO schedule execution with **Google WeatherNext 3** ensemble forecasts, **U.S. NGA World Port Index** harbor restrictions, and optional **Dun & Bradstreet (D&B) Global Shipping Insights**.

## Required Cortex Data Products

Ensure the following Data Products in `cortex_samples` are enabled under `data.modules.products` in `config.yaml` before running `cortex-create-ca-agents`:

- `supplier_plant_weather_risk_insights` (`cortex_samples.sap_bdc.products.supplier_plant_weather_risk_insights` — `inbound_delivery_insights`, `supplier_plant_weather_risk_insights`, `world_city_directory`)
- `supplier_inbound_delivery_weather_risk_insights` (`cortex_samples.sap_bdc.products.supplier_inbound_delivery_weather_risk_insights` — `supplier_inbound_delivery_weather_risk_insights`, `world_port_index_directory`)

## Example `config.yaml` Usage

```yaml
conversationalAnalytics:
  enabled: true
  agents:
    - agentId: cortex-sap-inbound-logistics-risk-analyst
      enabled: true
      contextVersion: published
      agentSettings: "../src/agents/cortex/sap_bdc/inbound_logistics_risk/agent_settings.yaml"
```

## Customization Notes (Core Zero-D&B Mode)
If your environment deploys **only** `supplier_plant_weather_risk_insights` (SAP BDC + Google WeatherNext 3 without the optional D&B Global Shipping Insights subscription):
1. Copy this template folder to a custom path (e.g., `config/agents/inbound_logistics_risk_core/`).
2. Remove `supplier_inbound_delivery_weather_risk_insights` from `dataProducts`, remove schema relationships #2–#5, update `labels.source_system` to `"sap_bdc-weathernext"`, and keep golden queries #1–#4 (`plant_critical_material_shortage_exposure.sql`, `aged_past_due_open_inbound_deliveries.sql`, `terrestrial_corridor_weather_exposure.sql`, `supplier_otif_and_lead_time_variance_90d.sql`).

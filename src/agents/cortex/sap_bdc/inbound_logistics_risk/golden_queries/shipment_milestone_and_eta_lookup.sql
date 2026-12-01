-- Copyright 2026 Google LLC
--
-- Licensed under the Apache License, Version 2.0 (the "License");
-- you may not use this file except in compliance with the License.
-- You may obtain a copy of the License at
--
--     http://www.apache.org/licenses/LICENSE-2.0
--
-- Unless required by applicable law or agreed to in writing, software
-- distributed under the License is distributed on an "AS IS" BASIS,
-- WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
-- See the License for the specific language governing permissions and
-- limitations under the License.

-- Looks up SAP execution milestone, D&B maritime milestone, carrier reliability, port dwell,
-- WeatherNext 3 confidence, and P50-P90 ETA window for Bill of Lading BOL-HAM-SAV-001 or Inbound Delivery 0180000001.
SELECT
  r.delivery_document,
  r.delivery_document_item,
  r.bill_of_lading_bolnr,
  r.dnb_join_method,
  idi.sap_execution_milestone_status,
  r.dnb_observed_milestone_status,
  r.delivery_status,
  r.logistics_carrier_name,
  ROUND(COALESCE(r.carrier_reliability_score, 0), 2) AS carrier_reliability_score,
  ROUND(COALESCE(r.dnb_port_dwell_time_days, 0), 1) AS dnb_port_dwell_time_days,
  ROUND(COALESCE(r.dnb_historical_transit_days, 0), 1) AS dnb_historical_transit_days,
  r.purchase_order,
  r.purchase_order_item,
  r.material,
  r.material_description,
  r.supplier,
  r.supplier_location_name,
  idi.origin_location_type,
  idi.ordering_supplier,
  r.departure_port_unlocode,
  r.departure_port_city_name,
  r.destination_port_unlocode,
  r.destination_port_city_name,
  r.target_location AS receiving_plant,
  r.plant_location_name,
  r.composite_weather_exposure_tier,
  r.primary_weather_disruption_driver,
  r.weather_forecast_confidence_level,
  r.committed_schedule_line_date,
  r.dynamic_arrival_expected_p50,
  r.route_delay_variance_days_p50,
  r.dynamic_arrival_conservative_p90,
  r.route_delay_variance_days_p90,
  r.inbound_delivery_delay_tier,
  r.document_currency,
  ROUND(COALESCE(r.delivery_proportional_net_amount, 0), 2) AS delivery_proportional_net_amount,
  ROUND(COALESCE(r.open_delivery_spend_past_scheduled_date, 0), 2) AS open_delivery_spend_at_risk,
  r.suggested_review_action
FROM `{supplier_inbound_delivery_weather_risk_insights.project_id}.{supplier_inbound_delivery_weather_risk_insights.dataset_id}.supplier_inbound_delivery_weather_risk_insights` AS r
LEFT JOIN `{supplier_plant_weather_risk_insights.project_id}.{supplier_plant_weather_risk_insights.dataset_id}.inbound_delivery_insights` AS idi
  ON r.delivery_document = idi.delivery_document
  AND r.delivery_document_item = idi.delivery_document_item
WHERE r.bill_of_lading_bolnr = 'BOL-HAM-SAV-001'
  OR r.delivery_document = '0180000001'
ORDER BY r.delivery_document, r.delivery_document_item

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

-- Identifies open ocean/multimodal inbound deliveries projected to miss their committed
-- schedule line date due to port dwell or route weather, with P50-P90 ETA window and spend at risk.
SELECT
  delivery_document,
  delivery_document_item,
  bill_of_lading_bolnr,
  dnb_join_method,
  dnb_observed_milestone_status,
  logistics_carrier_name,
  purchase_order,
  purchase_order_item,
  material,
  material_description,
  supplier,
  supplier_location_name,
  departure_port_unlocode,
  departure_port_city_name,
  destination_port_unlocode,
  destination_port_city_name,
  port_to_port_trade_lane,
  target_location AS receiving_plant,
  plant_location_name,
  ROUND(COALESCE(dnb_port_dwell_time_days, 0), 1) AS dnb_port_dwell_time_days,
  composite_weather_exposure_tier,
  destination_port_weather_exposure_tier,
  primary_weather_disruption_driver,
  weather_forecast_confidence_level,
  committed_schedule_line_date,
  dynamic_arrival_expected_p50,
  route_delay_variance_days_p50,
  dynamic_arrival_conservative_p90,
  route_delay_variance_days_p90,
  inbound_delivery_delay_tier,
  document_currency,
  ROUND(COALESCE(delivery_proportional_net_amount, 0), 2) AS delivery_proportional_net_amount,
  ROUND(COALESCE(open_delivery_spend_past_scheduled_date, 0), 2) AS open_delivery_spend_at_risk,
  suggested_review_action
FROM `{supplier_inbound_delivery_weather_risk_insights.project_id}.{supplier_inbound_delivery_weather_risk_insights.dataset_id}.supplier_inbound_delivery_weather_risk_insights`
WHERE NOT COALESCE(is_po_completely_delivered, FALSE)
  AND COALESCE(delivery_status, '') != 'DELIVERED'
  AND (
    departure_port_unlocode IS NOT NULL
    OR destination_port_unlocode IS NOT NULL
    OR UPPER(COALESCE(mode_of_transport, '')) LIKE '%SEA%'
    OR UPPER(COALESCE(mode_of_transport, '')) LIKE '%OCEAN%'
  )
  AND COALESCE(route_delay_variance_days_p90, 0) > 0
ORDER BY open_delivery_spend_at_risk DESC, route_delay_variance_days_p90 DESC

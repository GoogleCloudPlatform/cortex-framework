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

-- Lists open inbound deliveries exposed to elevated or moderate terrestrial corridor weather
-- between physical supplier origin and receiving plant, with P50-P90 ETA window and spend at risk.
SELECT
  delivery_document,
  delivery_document_item,
  purchase_order,
  purchase_order_item,
  material,
  material_description,
  material_type,
  supplier,
  supplier_location_name,
  supplier_city,
  supplier_country,
  origin_location_type,
  ordering_supplier,
  target_location AS receiving_plant,
  plant_location_name,
  plant_city,
  plant_country,
  facility_to_facility_corridor,
  composite_weather_exposure_tier,
  supplier_weather_exposure_tier,
  plant_weather_exposure_tier,
  primary_weather_disruption_driver,
  weather_forecast_confidence_level,
  ROUND(COALESCE(max_forecast_wind_speed_mps, 0), 2) AS max_forecast_wind_speed_mps,
  ROUND(COALESCE(total_forecast_precipitation_mm, 0), 2) AS total_forecast_precipitation_mm,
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
FROM `{supplier_plant_weather_risk_insights.project_id}.{supplier_plant_weather_risk_insights.dataset_id}.supplier_plant_weather_risk_insights`
WHERE NOT COALESCE(is_po_completely_delivered, FALSE)
  AND COALESCE(delivery_status, '') != 'DELIVERED'
  AND composite_weather_exposure_tier IN (
    'POTENTIAL_ELEVATED_EXPOSURE',
    'MODERATE_WEATHER_ADVISORY'
  )
ORDER BY
  CASE composite_weather_exposure_tier
    WHEN 'POTENTIAL_ELEVATED_EXPOSURE' THEN 1
    WHEN 'MODERATE_WEATHER_ADVISORY' THEN 2
    ELSE 3
  END,
  open_delivery_spend_at_risk DESC,
  delivery_proportional_net_amount DESC

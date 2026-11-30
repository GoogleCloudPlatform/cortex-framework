-- Copyright 2026 Google LLC
--
-- Licensed under the Apache License, Version 2.0 (the "License");
-- you may not use this file except in compliance with the License.
-- You may obtain a copy of the License at
--
--     https://www.apache.org/licenses/LICENSE-2.0
--
-- D&B + WeatherNext 3 ETA P90 >= P50 and Spend-at-Risk Consistency
-- Target view: supplier_inbound_delivery_weather_risk_insights
--
-- Verifies that:
--   1. Conservative P90 transit duration and arrival date are never earlier than median P50.
--   2. Open delivery spend past scheduled date is never negative and is strictly 0 when
--      delivery_status = 'DELIVERED' or route_delay_variance_days_p90 <= 0.

SELECT
  delivery_document,
  delivery_document_item,
  delivery_status,
  dnb_join_method,
  dynamic_transit_days_p50,
  dynamic_transit_days_p90,
  dynamic_arrival_expected_p50,
  dynamic_arrival_conservative_p90,
  route_delay_variance_days_p90,
  open_delivery_spend_past_scheduled_date
FROM ${self()}
WHERE dynamic_transit_days_p90 < dynamic_transit_days_p50
  OR dynamic_arrival_conservative_p90 < dynamic_arrival_expected_p50
  OR open_delivery_spend_past_scheduled_date < 0
  OR (
    (delivery_status = 'DELIVERED' OR COALESCE(route_delay_variance_days_p90, 0) <= 0)
    AND open_delivery_spend_past_scheduled_date > 0
  )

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

-- Identifies manufacturing plants with active inbound deliveries at risk of critical material
-- shortages, deduplicating PO item backlog before aggregating in-transit vs. remaining PO spend.
WITH at_risk_deliveries AS (
  SELECT
    target_location,
    plant_location_name,
    plant_city,
    plant_country,
    document_currency,
    purchase_order,
    purchase_order_item,
    delivery_document,
    delivery_document_item,
    material,
    material_description,
    material_type,
    delivery_quantity,
    delivery_proportional_net_amount,
    open_delivery_spend_past_scheduled_date,
    po_open_quantity,
    open_po_net_amount,
    po_total_ordered_quantity,
    route_delay_variance_days_p50,
    route_delay_variance_days_p90,
    inbound_delivery_delay_tier,
    composite_weather_exposure_tier,
    suggested_review_action
  FROM `{supplier_plant_weather_risk_insights.project_id}.{supplier_plant_weather_risk_insights.dataset_id}.supplier_plant_weather_risk_insights`
  WHERE NOT COALESCE(is_po_completely_delivered, FALSE)
    AND COALESCE(delivery_status, '') != 'DELIVERED'
    AND (
      suggested_review_action = 'REVIEW_CRITICAL_MATERIAL_SCHEDULE'
      OR (
        material_type IN ('ROH', 'RAW', 'HALB')
        AND (
          COALESCE(route_delay_variance_days_p90, 0) > 0
          OR past_due_or_open_items = 'PastDue'
          OR delivery_status = 'DELAYED'
        )
      )
    )
),
po_item_backlog_dedup AS (
  -- Deduplicate PO-level open quantity and open net amount at (purchase_order, purchase_order_item) grain
  SELECT
    target_location,
    document_currency,
    purchase_order,
    purchase_order_item,
    MAX(COALESCE(po_total_ordered_quantity, 0)) AS po_total_ordered_quantity,
    MAX(COALESCE(po_open_quantity, 0)) AS po_open_quantity,
    MAX(COALESCE(open_po_net_amount, 0)) AS open_po_net_amount
  FROM at_risk_deliveries
  GROUP BY 1, 2, 3, 4
),
plant_po_summary AS (
  SELECT
    target_location,
    document_currency,
    COUNT(*) AS impacted_po_item_count,
    ROUND(SUM(po_total_ordered_quantity), 2) AS total_po_ordered_quantity,
    ROUND(SUM(po_open_quantity), 2) AS remaining_open_po_quantity,
    ROUND(SUM(open_po_net_amount), 2) AS remaining_open_po_spend
  FROM po_item_backlog_dedup
  GROUP BY 1, 2
),
plant_delivery_summary AS (
  SELECT
    target_location,
    ANY_VALUE(plant_location_name) AS plant_location_name,
    ANY_VALUE(plant_city) AS plant_city,
    ANY_VALUE(plant_country) AS plant_country,
    document_currency,
    COUNT(*) AS at_risk_delivery_item_count,
    COUNT(DISTINCT material) AS critical_material_count,
    ROUND(SUM(COALESCE(delivery_quantity, 0)), 2) AS in_transit_delivery_quantity,
    ROUND(SUM(COALESCE(delivery_proportional_net_amount, 0)), 2) AS in_transit_prorated_spend,
    ROUND(SUM(COALESCE(open_delivery_spend_past_scheduled_date, 0)), 2) AS open_delivery_spend_at_risk,
    ROUND(AVG(COALESCE(route_delay_variance_days_p50, 0)), 1) AS avg_projected_delay_days_p50,
    ROUND(MAX(COALESCE(route_delay_variance_days_p90, 0)), 1) AS max_projected_delay_days_p90
  FROM at_risk_deliveries
  GROUP BY 1, 5
)
SELECT
  d.target_location AS plant_code,
  d.plant_location_name,
  d.plant_city,
  d.plant_country,
  d.document_currency,
  d.at_risk_delivery_item_count,
  p.impacted_po_item_count,
  d.critical_material_count,
  d.avg_projected_delay_days_p50,
  d.max_projected_delay_days_p90,
  d.in_transit_delivery_quantity,
  p.remaining_open_po_quantity,
  p.total_po_ordered_quantity,
  d.in_transit_prorated_spend,
  p.remaining_open_po_spend,
  d.open_delivery_spend_at_risk
FROM plant_delivery_summary AS d
INNER JOIN plant_po_summary AS p
  ON d.target_location = p.target_location
  AND d.document_currency = p.document_currency
ORDER BY d.open_delivery_spend_at_risk DESC, d.in_transit_prorated_spend DESC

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

-- Aggregates aged past-due open inbound deliveries by plant and currency, deduplicating parent PO
-- open backlog separately from prorated past-due inbound delivery value.
WITH past_due_items AS (
  SELECT
    target_location,
    plant_location_name,
    plant_city,
    plant_country,
    company_code,
    company_code_name,
    document_currency,
    purchase_order,
    purchase_order_item,
    delivery_document,
    delivery_document_item,
    committed_schedule_line_date,
    DATE_DIFF(CURRENT_DATE(), committed_schedule_line_date, DAY) AS days_past_committed_schedule,
    delivery_proportional_net_amount,
    open_delivery_spend_past_scheduled_date,
    open_po_net_amount,
    po_open_quantity
  FROM `{supplier_plant_weather_risk_insights.project_id}.{supplier_plant_weather_risk_insights.dataset_id}.supplier_plant_weather_risk_insights`
  WHERE NOT COALESCE(is_po_completely_delivered, FALSE)
    AND COALESCE(delivery_status, '') != 'DELIVERED'
    AND (
      past_due_or_open_items = 'PastDue'
      OR delivery_status = 'DELAYED'
      OR committed_schedule_line_date < CURRENT_DATE()
    )
),
dedup_po_backlog AS (
  SELECT
    target_location,
    document_currency,
    purchase_order,
    purchase_order_item,
    MAX(COALESCE(open_po_net_amount, 0)) AS open_po_net_amount,
    MAX(COALESCE(po_open_quantity, 0)) AS po_open_quantity
  FROM past_due_items
  GROUP BY 1, 2, 3, 4
),
po_rollup AS (
  SELECT
    target_location,
    document_currency,
    COUNT(*) AS past_due_po_item_count,
    ROUND(SUM(po_open_quantity), 2) AS tied_up_open_po_quantity,
    ROUND(SUM(open_po_net_amount), 2) AS tied_up_open_po_backlog_value
  FROM dedup_po_backlog
  GROUP BY 1, 2
)
SELECT
  i.target_location AS plant_code,
  ANY_VALUE(i.plant_location_name) AS plant_location_name,
  ANY_VALUE(i.plant_city) AS plant_city,
  ANY_VALUE(i.plant_country) AS plant_country,
  ANY_VALUE(i.company_code) AS company_code,
  ANY_VALUE(i.company_code_name) AS company_code_name,
  i.document_currency,
  COUNT(*) AS past_due_delivery_item_count,
  p.past_due_po_item_count,
  MAX(i.days_past_committed_schedule) AS max_days_past_committed_date,
  ROUND(AVG(i.days_past_committed_schedule), 1) AS avg_days_past_committed_date,
  ROUND(SUM(COALESCE(i.delivery_proportional_net_amount, 0)), 2) AS past_due_delivery_prorated_value,
  ROUND(SUM(COALESCE(i.open_delivery_spend_past_scheduled_date, 0)), 2) AS open_delivery_spend_at_risk,
  p.tied_up_open_po_quantity,
  p.tied_up_open_po_backlog_value
FROM past_due_items AS i
INNER JOIN po_rollup AS p
  ON i.target_location = p.target_location
  AND i.document_currency = p.document_currency
GROUP BY
  i.target_location,
  i.document_currency,
  p.past_due_po_item_count,
  p.tied_up_open_po_quantity,
  p.tied_up_open_po_backlog_value
ORDER BY past_due_delivery_prorated_value DESC

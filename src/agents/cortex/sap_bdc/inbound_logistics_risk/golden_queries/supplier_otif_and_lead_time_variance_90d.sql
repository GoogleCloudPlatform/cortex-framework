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

-- Evaluates supplier On-Time In-Full (OTIF) rate and average lead-time variance on completed
-- deliveries over the past 90 days alongside current deduplicated open PO backlog per supplier
-- and document currency.
WITH completed_90d AS (
  SELECT
    supplier,
    ANY_VALUE(supplier_name) AS supplier_name,
    ANY_VALUE(origin_country) AS supplier_country,
    ANY_VALUE(origin_city) AS supplier_city,
    COUNT(*) AS completed_delivery_items_90d,
    COUNTIF(is_otif_delivery IS NOT NULL) AS evaluable_otif_items_90d,
    COUNTIF(COALESCE(is_on_time_delivery, FALSE)) AS on_time_items_90d,
    COUNTIF(COALESCE(is_in_full_delivery, FALSE)) AS in_full_items_90d,
    COUNTIF(COALESCE(is_otif_delivery, FALSE)) AS otif_items_90d,
    ROUND(
      SAFE_DIVIDE(
        COUNTIF(is_otif_delivery),
        NULLIF(COUNTIF(is_otif_delivery IS NOT NULL), 0)
      ) * 100.0,
      2
    ) AS otif_rate_pct_90d,
    ROUND(AVG(lead_time_variance_days), 1) AS avg_lead_time_variance_days_90d,
    ROUND(AVG(delivery_schedule_variance_days), 1) AS avg_schedule_variance_days_90d,
    ROUND(AVG(sap_supplier_reliability_score), 2) AS sap_supplier_reliability_score
  FROM `{supplier_plant_weather_risk_insights.project_id}.{supplier_plant_weather_risk_insights.dataset_id}.inbound_delivery_insights`
  WHERE (COALESCE(is_po_completely_delivered, FALSE) OR delivery_status = 'DELIVERED')
    AND COALESCE(actual_delivery_date, purchase_order_date) >= DATE_SUB(CURRENT_DATE(), INTERVAL 90 DAY)
  GROUP BY 1
),
open_po_dedup AS (
  SELECT
    supplier,
    ANY_VALUE(supplier_name) AS supplier_name,
    ANY_VALUE(origin_country) AS supplier_country,
    document_currency,
    purchase_order,
    purchase_order_item,
    MAX(COALESCE(po_open_quantity, 0)) AS po_open_quantity,
    MAX(COALESCE(open_po_net_amount, 0)) AS open_po_net_amount
  FROM `{supplier_plant_weather_risk_insights.project_id}.{supplier_plant_weather_risk_insights.dataset_id}.inbound_delivery_insights`
  WHERE NOT COALESCE(is_po_completely_delivered, FALSE)
  GROUP BY 1, 4, 5, 6
),
supplier_open_backlog AS (
  SELECT
    supplier,
    document_currency,
    ANY_VALUE(supplier_name) AS supplier_name,
    ANY_VALUE(supplier_country) AS supplier_country,
    COUNT(*) AS open_po_item_count,
    ROUND(SUM(po_open_quantity), 2) AS current_open_po_quantity,
    ROUND(SUM(open_po_net_amount), 2) AS current_open_po_backlog_amount
  FROM open_po_dedup
  GROUP BY 1, 2
)
SELECT
  COALESCE(c.supplier, b.supplier) AS supplier_id,
  COALESCE(c.supplier_name, b.supplier_name) AS supplier_name,
  COALESCE(c.supplier_country, b.supplier_country) AS supplier_country,
  COALESCE(c.completed_delivery_items_90d, 0) AS completed_delivery_items_90d,
  COALESCE(c.evaluable_otif_items_90d, 0) AS evaluable_otif_items_90d,
  c.otif_rate_pct_90d,
  c.avg_lead_time_variance_days_90d,
  c.avg_schedule_variance_days_90d,
  c.sap_supplier_reliability_score,
  b.document_currency AS open_po_currency,
  COALESCE(b.open_po_item_count, 0) AS open_po_item_count,
  COALESCE(b.current_open_po_quantity, 0) AS current_open_po_quantity,
  COALESCE(b.current_open_po_backlog_amount, 0) AS current_open_po_backlog_amount
FROM completed_90d AS c
FULL OUTER JOIN supplier_open_backlog AS b
  ON c.supplier = b.supplier
ORDER BY
  COALESCE(c.otif_rate_pct_90d, 101.0) ASC,
  COALESCE(c.avg_lead_time_variance_days_90d, -999.0) DESC,
  current_open_po_backlog_amount DESC

-- Copyright 2026 Google LLC
--
-- Licensed under the Apache License, Version 2.0 (the "License");
-- you may not use this file except in compliance with the License.
-- You may obtain a copy of the License at
--
--     https://www.apache.org/licenses/LICENSE-2.0
--
-- Split Delivery Net Amount Reconciliation
-- Target table: inbound_delivery_insights (supplier_plant_weather_risk_insights data product)
--
-- Verifies that across split deliveries for a purchase order item (purchase_order,
-- purchase_order_item), the sum of delivery_proportional_net_amount is never negative and
-- never exceeds total_po_item_net_amount scaled by the bounded delivery ratio
-- LEAST(GREATEST(po_cumulative_delivered_quantity / po_total_ordered_quantity, 1.0), 2.0)
-- for same-UoM items (or the 2.0x over-delivery ceiling when priced via cross-UoM
-- order_price_unit) plus per-line rounding tolerance (0.01 * delivery_line_count), catching
-- UoM over-proration while accommodating legitimate over-deliveries within tolerance.

WITH po_item_delivery_totals AS (
  SELECT
    purchase_order,
    purchase_order_item,
    COUNT(*) AS delivery_line_count,
    MAX(po_total_ordered_quantity) AS po_total_ordered_quantity,
    MAX(po_cumulative_delivered_quantity) AS po_cumulative_delivered_quantity,
    MAX(total_po_item_net_amount) AS total_po_item_net_amount,
    (
      LOGICAL_AND(quantity_fill_rate_pct IS NOT NULL)
      AND LOGICAL_AND(
        delivery_proportional_net_amount IS NULL
        OR COALESCE(po_total_ordered_quantity, 0.0) <= 0.0
        OR COALESCE(total_po_item_net_amount, 0.0) <= 0.0
        OR ABS(
          CAST(delivery_proportional_net_amount AS FLOAT64)
          - SAFE_DIVIDE(COALESCE(delivery_quantity, 0.0), po_total_ordered_quantity) * CAST(total_po_item_net_amount AS FLOAT64)
        ) <= 0.02
      )
    ) AS all_same_uom,
    SUM(delivery_proportional_net_amount) AS sum_delivery_proportional_net_amount,
    MIN(delivery_proportional_net_amount) AS min_delivery_proportional_net_amount
  FROM ${self()}
  WHERE purchase_order IS NOT NULL
    AND purchase_order_item IS NOT NULL
  GROUP BY
    purchase_order,
    purchase_order_item
)
SELECT
  purchase_order,
  purchase_order_item,
  delivery_line_count,
  po_total_ordered_quantity,
  po_cumulative_delivered_quantity,
  total_po_item_net_amount,
  sum_delivery_proportional_net_amount,
  min_delivery_proportional_net_amount
FROM po_item_delivery_totals
WHERE min_delivery_proportional_net_amount < 0
  OR (
    total_po_item_net_amount >= 0
    AND sum_delivery_proportional_net_amount > (
      total_po_item_net_amount
      * IF(
          all_same_uom,
          LEAST(
            GREATEST(COALESCE(SAFE_DIVIDE(po_cumulative_delivered_quantity, NULLIF(po_total_ordered_quantity, 0.0)), 1.0), 1.0),
            2.0
          ),
          2.0
        )
      * 1.0001
    ) + (0.01 * delivery_line_count)
  )

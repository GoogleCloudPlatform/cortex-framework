-- Copyright 2026 Google LLC
--
-- Licensed under the Apache License, Version 2.0 (the "License");
-- you may not use this file except in compliance with the License.
-- You may obtain a copy of the License at
--
--     https://www.apache.org/licenses/LICENSE-2.0
--
-- Sales Document Flow: Delivery and Billing Split Validation
-- Target table: sales_document_flow (sales_documents data product, ECC and S/4)
-- SAP Reference: T-Code VF04 (Billing Due List) / VL06O (Outbound Delivery Monitor) / VBFA
--
-- For each sales order item, adds up the delivered and billed quantities across all
-- delivery and billing splits and reports:
--   overdelivered            - delivered quantity exceeds the ordered quantity plus the
--                              overdelivery tolerance (VBAP-UEBTO). Skipped when
--                              unlimited overdelivery (VBAP-UEBTK) is set or the item
--                              is rejected (VBAP-ABGRU).
--   billed_exceeds_delivered - billed quantity exceeds delivered quantity.
--
-- Units: VBFA-RFMNG is in the base unit of measure (reference field VBFA-MEINS), while
-- VBAP-KWMENG is in the sales unit (VBAP-VRKME). The ordered quantity is converted to
-- the base unit with VBAP-UMVKZ / VBAP-UMVKN before comparing. Items without a valid
-- conversion factor are skipped for the overdelivery check.
--
-- Limitations:
--   - Return deliveries (LIKP-VBTYP = 'T') and cancelled or credit-memo billing
--     documents (VBRK-FKSTO = 'X' or VBRK-VBTYP IN ('N', 'O', 'S')) are excluded via
--     LEFT JOINs to LIKP and VBRK. Partial credit memos against an active invoice are
--     not netted unless the original invoice itself is marked cancelled (VBRK-FKSTO = 'X').
--   - Order-related billing items without a delivery document are excluded from
--     sales_document_flow (which scopes SO.vbtyp_n to delivery categories).
--   - Order items missing from VBAP are dropped by the join. Use a foreign_key rule to
--     catch those.
--
-- Parameters:
--   tolerance: Rounding tolerance in the base unit of measure (e.g. 0.001)

WITH delivery_items AS (
  -- One row per delivery item. delivered_qty_rfmng repeats on every billing row of the
  -- same delivery item, so it is taken once; billed quantities add up.
  SELECT
    f.client_mandt,
    f.sales_order_vbelv,
    f.sales_order_item_posnv,
    f.delivery_vbelv,
    f.delivery_item_posnv,
    MAX(
      IF(
        COALESCE(TRIM(likp.vbtyp), 'J') != 'T',
        COALESCE(CAST(f.delivered_qty_rfmng AS NUMERIC), 0),
        0
      )
    ) AS delivered_qty,
    SUM(
      IF(
        COALESCE(TRIM(vbrk.fksto), '') != 'X'
          AND COALESCE(TRIM(vbrk.vbtyp), 'M') NOT IN ('N', 'O', 'S'),
        COALESCE(CAST(f.billed_qty_rfmng AS NUMERIC), 0),
        0
      )
    ) AS billed_qty
  FROM ${self()} AS f
  LEFT JOIN ${ref("likp")} AS likp
    ON f.client_mandt = likp.mandt
    AND f.delivery_vbelv = likp.vbeln
  LEFT JOIN ${ref("vbrk")} AS vbrk
    ON f.client_mandt = vbrk.mandt
    AND f.billing_vbeln = vbrk.vbeln
  GROUP BY
    f.client_mandt,
    f.sales_order_vbelv,
    f.sales_order_item_posnv,
    f.delivery_vbelv,
    f.delivery_item_posnv
),
order_item_flow AS (
  SELECT
    client_mandt,
    sales_order_vbelv,
    sales_order_item_posnv,
    SUM(delivered_qty) AS total_delivered_qty,
    SUM(billed_qty) AS total_billed_qty
  FROM delivery_items
  GROUP BY
    client_mandt,
    sales_order_vbelv,
    sales_order_item_posnv
),
order_items AS (
  SELECT
    vbap.mandt,
    vbap.vbeln,
    vbap.posnr,
    CAST(vbap.kwmeng AS NUMERIC)
      * NULLIF(CAST(vbap.umvkz AS NUMERIC), 0)
      / NULLIF(CAST(vbap.umvkn AS NUMERIC), 0) AS ordered_qty_base_uom,
    COALESCE(CAST(vbap.uebto AS NUMERIC), 0) AS overdelivery_tolerance_pct,
    COALESCE(TRIM(vbap.uebtk), '') = 'X' OR COALESCE(TRIM(vbap.abgru), '') != '' AS skip_overdelivery_check
  FROM ${ref("vbap")} AS vbap
),
checked AS (
  SELECT
    f.client_mandt,
    f.sales_order_vbelv,
    f.sales_order_item_posnv,
    o.ordered_qty_base_uom,
    o.overdelivery_tolerance_pct,
    f.total_delivered_qty,
    f.total_billed_qty,
    COALESCE(
      NOT o.skip_overdelivery_check
      AND f.total_delivered_qty
        > o.ordered_qty_base_uom * (1 + o.overdelivery_tolerance_pct / 100) + CAST(${tolerance} AS NUMERIC),
      FALSE
    ) AS is_overdelivered,
    f.total_billed_qty > f.total_delivered_qty + CAST(${tolerance} AS NUMERIC) AS is_overbilled
  FROM order_item_flow AS f
  INNER JOIN order_items AS o
    ON f.client_mandt = o.mandt
    AND f.sales_order_vbelv = o.vbeln
    -- Item numbers are compared as INT64: replication can store POSNR/POSNV as a
    -- zero-padded STRING ('000010') or as INT64 (10). In the Cortex demo foundation,
    -- VBFA-POSNV is INT64 while VBAP-POSNR is STRING.
    AND SAFE_CAST(f.sales_order_item_posnv AS INT64) = SAFE_CAST(o.posnr AS INT64)
)
SELECT
  client_mandt,
  sales_order_vbelv,
  sales_order_item_posnv,
  CASE
    WHEN is_overdelivered AND is_overbilled THEN 'overdelivered_and_billed_exceeds_delivered'
    WHEN is_overdelivered THEN 'overdelivered'
    ELSE 'billed_exceeds_delivered'
  END AS defect_type,
  ordered_qty_base_uom,
  overdelivery_tolerance_pct,
  total_delivered_qty,
  total_billed_qty
FROM checked
WHERE is_overdelivered OR is_overbilled

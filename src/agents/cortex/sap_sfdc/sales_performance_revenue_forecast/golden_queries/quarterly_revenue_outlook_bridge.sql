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

-- Combines cohort-attributed realized SAP billed revenue, remaining unbilled open SAP delivery
-- backlog (LFGSA IN ('A', 'B')), and probability-weighted open Salesforce pipeline in
-- @target_currency for the current (or latest populated correlated) calendar quarter.
WITH latest_period_candidate AS (
  SELECT
    ARRAY_AGG(
      STRUCT(
        year_of_sales_document AS target_year,
        quarter_of_sales_document AS target_quarter
      )
      ORDER BY
        IF(
          year_of_sales_document = EXTRACT(YEAR FROM CURRENT_DATE())
            AND quarter_of_sales_document = EXTRACT(QUARTER FROM CURRENT_DATE()),
          0,
          1
        ) ASC,
        year_of_sales_document DESC,
        quarter_of_sales_document DESC
      LIMIT 1
    )[SAFE_OFFSET(0)] AS p
  FROM `{sales_performance.project_id}.{sales_performance.dataset_id}.sales_performance`
  WHERE document_currency_waerk = @target_currency
    AND year_of_sales_document IS NOT NULL
    AND quarter_of_sales_document IS NOT NULL
),
latest_period AS (
  SELECT
    COALESCE(p.target_year, EXTRACT(YEAR FROM CURRENT_DATE())) AS target_year,
    COALESCE(p.target_quarter, EXTRACT(QUARTER FROM CURRENT_DATE())) AS target_quarter
  FROM latest_period_candidate
),
sap_billing_by_item AS (
  -- Pre-aggregate sales_document_flow to sales order item grain to prevent 1:N invoice fan-out
  SELECT
    client_mandt,
    sales_order_vbelv,
    SAFE_CAST(sales_order_item_posnv AS INT64) AS item_posnv_int,
    SUM(COALESCE(billed_value_rfwrt, 0)) AS billed_revenue_amount
  FROM `{sales_documents.project_id}.{sales_documents.dataset_id}.sales_document_flow`
  WHERE billing_currency_waers = @target_currency
    AND SAFE_CAST(sales_order_item_posnv AS INT64) IS NOT NULL
  GROUP BY 1, 2, 3
),
sap_quarterly AS (
  SELECT
    lp.target_year,
    lp.target_quarter,
    ROUND(SUM(COALESCE(bf.billed_revenue_amount, 0)), 2) AS sap_realized_billed_revenue,
    ROUND(
      SUM(
        IF(
          sp.overall_item_delivery_status_lfgsa IN ('A', 'B'),
          GREATEST(
            COALESCE(sp.net_value_in_document_currency_netwr, 0)
            - COALESCE(bf.billed_revenue_amount, 0),
            0
          ),
          0
        )
      ),
      2
    ) AS sap_open_order_backlog,
    ROUND(
      SUM(
        IF(
          sp.overall_item_delivery_status_lfgsa IN ('A', 'B')
            AND COALESCE(sp.is_delivery_overdue, FALSE),
          GREATEST(
            COALESCE(sp.net_value_in_document_currency_netwr, 0)
            - COALESCE(bf.billed_revenue_amount, 0),
            0
          ),
          0
        )
      ),
      2
    ) AS sap_overdue_backorder_value,
    COUNT(DISTINCT sp.sales_document_number_vbeln) AS sap_sales_order_count
  FROM `{sales_performance.project_id}.{sales_performance.dataset_id}.sales_performance` AS sp
  CROSS JOIN latest_period AS lp
  LEFT JOIN sap_billing_by_item AS bf
    ON sp.client_mandt = bf.client_mandt
    AND sp.sales_document_number_vbeln = bf.sales_order_vbelv
    AND SAFE_CAST(sp.sales_document_item_number_posnr AS INT64) = bf.item_posnv_int
  WHERE sp.document_currency_waerk = @target_currency
    AND sp.year_of_sales_document = lp.target_year
    AND sp.quarter_of_sales_document = lp.target_quarter
  GROUP BY 1, 2
),
sfdc_quarterly AS (
  SELECT
    lp.target_year,
    lp.target_quarter,
    op.corporate_currency_code AS sfdc_corporate_currency,
    COUNTIF(NOT COALESCE(op.is_opportunity_closed, FALSE)) AS open_opportunity_count,
    ROUND(
      SUM(
        IF(
          NOT COALESCE(op.is_opportunity_closed, FALSE),
          COALESCE(op.total_sale_amount_corporate_currency, 0),
          0
        )
      ),
      2
    ) AS sfdc_unweighted_open_pipeline,
    ROUND(
      SUM(
        IF(
          NOT COALESCE(op.is_opportunity_closed, FALSE),
          COALESCE(op.opportunity_expected_value_corporate_currency, 0),
          0
        )
      ),
      2
    ) AS sfdc_weighted_open_pipeline
  FROM `{opportunity_pipeline.project_id}.{opportunity_pipeline.dataset_id}.opportunity_pipeline` AS op
  CROSS JOIN latest_period AS lp
  WHERE NOT COALESCE(op.is_deleted, FALSE)
    AND op.corporate_currency_code = @target_currency
    AND op.opportunity_closed_year = lp.target_year
    AND op.opportunity_closed_quarter = lp.target_quarter
  GROUP BY 1, 2, 3
)
SELECT
  lp.target_year AS calendar_year,
  lp.target_quarter AS calendar_quarter,
  @target_currency AS reporting_currency,
  sf.sfdc_corporate_currency,
  COALESCE(sq.sap_sales_order_count, 0) AS sap_sales_order_count,
  COALESCE(sq.sap_realized_billed_revenue, 0) AS sap_realized_billed_revenue,
  COALESCE(sq.sap_open_order_backlog, 0) AS sap_open_order_backlog,
  COALESCE(sq.sap_overdue_backorder_value, 0) AS sap_overdue_backorder_value,
  COALESCE(sf.open_opportunity_count, 0) AS sfdc_open_opportunity_count,
  COALESCE(sf.sfdc_unweighted_open_pipeline, 0) AS sfdc_unweighted_open_pipeline,
  COALESCE(sf.sfdc_weighted_open_pipeline, 0) AS sfdc_weighted_open_pipeline,
  ROUND(
    COALESCE(sq.sap_realized_billed_revenue, 0)
    + COALESCE(sq.sap_open_order_backlog, 0)
    + COALESCE(sf.sfdc_weighted_open_pipeline, 0),
    2
  ) AS total_quarterly_revenue_outlook
FROM latest_period AS lp
LEFT JOIN sap_quarterly AS sq
  ON lp.target_year = sq.target_year
  AND lp.target_quarter = sq.target_quarter
LEFT JOIN sfdc_quarterly AS sf
  ON lp.target_year = sf.target_year
  AND lp.target_quarter = sf.target_quarter

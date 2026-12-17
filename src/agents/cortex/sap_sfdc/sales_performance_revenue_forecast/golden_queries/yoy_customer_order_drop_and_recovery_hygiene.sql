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

-- Identifies the top 5 SAP customers in @target_currency with the largest same-period YTD YoY
-- drop in sales order value, bridges them 1:1 to Salesforce accounts via prioritized 3-tier
-- matching, and checks open recovery deals for neglect (>7d inactive) and escalated support cases.
-- Salesforce recovery pipeline is restricted to @target_currency opportunities (like the sibling
-- golden queries); the account's corporate_currency_code stays visible next to it.
WITH active_year AS (
  SELECT
    COALESCE(
      MAX(
        IF(
          year_of_sales_document = EXTRACT(YEAR FROM CURRENT_DATE()),
          year_of_sales_document,
          NULL
        )
      ),
      MAX(year_of_sales_document),
      EXTRACT(YEAR FROM CURRENT_DATE())
    ) AS current_year
  FROM `{sales_performance.project_id}.{sales_performance.dataset_id}.sales_performance`
  WHERE document_currency_waerk = @target_currency
),
year_bounds AS (
  SELECT
    ay.current_year,
    ay.current_year - 1 AS prior_year,
    COALESCE(
      (
        SELECT MAX(sp_m.month_of_sales_document)
        FROM `{sales_performance.project_id}.{sales_performance.dataset_id}.sales_performance` AS sp_m
        WHERE sp_m.document_currency_waerk = @target_currency
          AND sp_m.year_of_sales_document = ay.current_year
      ),
      12
    ) AS ytd_cutoff_month
  FROM active_year AS ay
),
sap_customer_yoy AS (
  SELECT
    sp.client_mandt,
    sp.sold_to_party_kunnr,
    ANY_VALUE(COALESCE(c.name1_name1, sp.customer_name_name1)) AS sap_customer_name,
    ANY_VALUE(NULLIF(LTRIM(TRIM(sp.sold_to_party_kunnr), '0'), '')) AS norm_kunnr,
    ANY_VALUE(NULLIF(LTRIM(TRIM(c.account_number_of_vendor_or_creditor_lifnr), '0'), '')) AS norm_lifnr,
    sp.document_currency_waerk AS sap_currency,
    yb.ytd_cutoff_month,
    ROUND(
      SUM(
        IF(
          sp.year_of_sales_document = yb.prior_year,
          COALESCE(sp.net_value_in_document_currency_netwr, 0),
          0
        )
      ),
      2
    ) AS prior_year_ytd_order_value,
    ROUND(
      SUM(
        IF(
          sp.year_of_sales_document = yb.current_year,
          COALESCE(sp.net_value_in_document_currency_netwr, 0),
          0
        )
      ),
      2
    ) AS current_year_ytd_order_value
  FROM `{sales_performance.project_id}.{sales_performance.dataset_id}.sales_performance` AS sp
  CROSS JOIN year_bounds AS yb
  LEFT JOIN `{customers.project_id}.{customers.dataset_id}.customers` AS c
    ON sp.client_mandt = c.client_mandt
    AND sp.sold_to_party_kunnr = c.customer_number_kunnr
  WHERE sp.document_currency_waerk = @target_currency
    AND sp.year_of_sales_document IN (yb.prior_year, yb.current_year)
    AND sp.month_of_sales_document <= yb.ytd_cutoff_month
  GROUP BY 1, 2, 6, 7
),
top_declining_sap_customers AS (
  SELECT
    *,
    ROUND(current_year_ytd_order_value - prior_year_ytd_order_value, 2) AS yoy_order_value_change,
    ROUND(
      SAFE_DIVIDE(
        current_year_ytd_order_value - prior_year_ytd_order_value,
        NULLIF(prior_year_ytd_order_value, 0)
      ) * 100.0,
      2
    ) AS yoy_order_change_pct
  FROM sap_customer_yoy
  WHERE current_year_ytd_order_value < prior_year_ytd_order_value
  ORDER BY yoy_order_value_change ASC
  LIMIT 5
),
sfdc_account_pipeline AS (
  SELECT
    a.account_id,
    a.name AS sfdc_account_name,
    COALESCE(NULLIF(LTRIM(TRIM(a.source_system_identifier), '0'), ''), NULLIF(LTRIM(TRIM(a.account_number), '0'), '')) AS norm_erp_id,
    a.corporate_currency_code,
    COUNTIF(
      op.opportunity_id IS NOT NULL
      AND NOT COALESCE(op.is_opportunity_closed, FALSE)
      AND NOT COALESCE(op.is_deleted, FALSE)
    ) AS open_recovery_opp_count,
    ROUND(
      SUM(
        IF(
          NOT COALESCE(op.is_opportunity_closed, FALSE) AND NOT COALESCE(op.is_deleted, FALSE),
          COALESCE(op.total_sale_amount_corporate_currency, 0),
          0
        )
      ),
      2
    ) AS open_recovery_pipeline_value,
    ROUND(
      SUM(
        IF(
          NOT COALESCE(op.is_opportunity_closed, FALSE) AND NOT COALESCE(op.is_deleted, FALSE),
          COALESCE(op.opportunity_expected_value_corporate_currency, 0),
          0
        )
      ),
      2
    ) AS weighted_recovery_pipeline_value,
    COUNTIF(
      op.opportunity_id IS NOT NULL
      AND NOT COALESCE(op.is_opportunity_closed, FALSE)
      AND NOT COALESCE(op.is_deleted, FALSE)
      AND (
        COALESCE(op.days_since_last_activity, 999) > 7
        OR COALESCE(op.is_stalled_opportunity, FALSE)
      )
    ) AS neglected_recovery_opp_count
  FROM `{accounts.project_id}.{accounts.dataset_id}.accounts` AS a
  LEFT JOIN `{opportunity_pipeline.project_id}.{opportunity_pipeline.dataset_id}.opportunity_pipeline` AS op
    ON a.account_id = op.account_id
    AND op.corporate_currency_code = @target_currency
    AND NOT COALESCE(op.is_deleted, FALSE)
  WHERE NOT COALESCE(a.is_deleted, FALSE)
  -- Account-level columns only, so sfdc_account_pipeline is 1:1 on account_id.
  GROUP BY 1, 2, 3, 4
),
sfdc_account_cases AS (
  SELECT
    account_id,
    COUNTIF(NOT COALESCE(is_case_closed, FALSE) AND COALESCE(is_case_escalated, FALSE)) AS open_escalated_case_count,
    COUNTIF(NOT COALESCE(is_case_closed, FALSE) AND COALESCE(is_high_priority_case, FALSE)) AS open_high_priority_case_count
  FROM `{case_management.project_id}.{case_management.dataset_id}.case_management`
  WHERE NOT COALESCE(is_deleted, FALSE)
    AND account_id IS NOT NULL
  GROUP BY 1
),
prioritized_customer_bridge AS (
  -- Deduplicate 3-tier candidate matches by tier priority (1 = KUNNR, 2 = LIFNR, 3 = Name)
  -- so multiple matching Salesforce accounts never duplicate top-5 SAP customer rows.
  SELECT
    sap.client_mandt,
    sap.sold_to_party_kunnr,
    sap.sap_currency,
    sf.account_id,
    sf.sfdc_account_name,
    sf.corporate_currency_code,
    sf.open_recovery_opp_count,
    sf.open_recovery_pipeline_value,
    sf.weighted_recovery_pipeline_value,
    sf.neglected_recovery_opp_count
  FROM top_declining_sap_customers AS sap
  INNER JOIN sfdc_account_pipeline AS sf
    ON (
      (sap.norm_kunnr IS NOT NULL AND sf.norm_erp_id = sap.norm_kunnr)
      OR (sap.norm_lifnr IS NOT NULL AND sf.norm_erp_id = sap.norm_lifnr)
      OR UPPER(TRIM(sf.sfdc_account_name)) = UPPER(TRIM(sap.sap_customer_name))
    )
  QUALIFY ROW_NUMBER() OVER (
    PARTITION BY sap.client_mandt, sap.sold_to_party_kunnr, sap.sap_currency
    ORDER BY
      CASE
        WHEN sap.norm_kunnr IS NOT NULL AND sf.norm_erp_id = sap.norm_kunnr THEN 1
        WHEN sap.norm_lifnr IS NOT NULL AND sf.norm_erp_id = sap.norm_lifnr THEN 2
        ELSE 3
      END ASC,
      sf.open_recovery_pipeline_value DESC,
      sf.account_id ASC
  ) = 1
)
SELECT
  sap.sold_to_party_kunnr AS sap_customer_number,
  sap.sap_customer_name,
  sap.sap_currency,
  sap.ytd_cutoff_month,
  sap.prior_year_ytd_order_value,
  sap.current_year_ytd_order_value,
  sap.yoy_order_value_change,
  sap.yoy_order_change_pct,
  sf.account_id AS sfdc_account_id,
  sf.sfdc_account_name,
  sf.corporate_currency_code,
  COALESCE(sf.open_recovery_opp_count, 0) AS open_recovery_opportunity_count,
  COALESCE(sf.open_recovery_pipeline_value, 0) AS open_recovery_pipeline_value,
  COALESCE(sf.weighted_recovery_pipeline_value, 0) AS weighted_recovery_pipeline_value,
  COALESCE(sf.neglected_recovery_opp_count, 0) AS neglected_recovery_opportunity_count,
  COALESCE(cm.open_escalated_case_count, 0) AS open_escalated_support_cases,
  COALESCE(cm.open_high_priority_case_count, 0) AS open_high_priority_support_cases
FROM top_declining_sap_customers AS sap
LEFT JOIN prioritized_customer_bridge AS sf
  ON sap.client_mandt = sf.client_mandt
  AND sap.sold_to_party_kunnr = sf.sold_to_party_kunnr
  AND sap.sap_currency = sf.sap_currency
LEFT JOIN sfdc_account_cases AS cm
  ON sf.account_id = cm.account_id
ORDER BY sap.yoy_order_value_change ASC

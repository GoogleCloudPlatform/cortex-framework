/**
 * Copyright 2026 Google LLC
 *
 * Licensed under the Apache License, Version 2.0 (the "License");
 * you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at
 *
 *     http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS,
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 */

// ___MODULE_CONTEXT___
// ___TABLE_CONFIG___

const moduleConfig = config.product[moduleContext.moduleId];
const materializationType = tableConfig.materializationType || "view";
const publish_config = require("includes/publish_config.js");
const publisher = require("includes/publisher.js");

const publishConfig = publish_config.getPublishConfig(
  materializationType,
  tableConfig,
  moduleConfig,
  [
    "client_mandt",
    "company_code_bukrs",
    "vendor_lifnr",
    "target_currency",
    "fiscal_year_period"
  ]
);

publisher.publish(moduleContext.moduleId + "_" + tableConfig.tableName, publishConfig).query(
  (ctx) => `
WITH
  fi_lines AS (
    SELECT
      base.client_mandt,
      base.company_code_bukrs,
      base.vendor_lifnr,
      base.target_currency,
      base.company_text_butxt,
      base.vendor_name_1,
      base.fiscal_year_period,
      base.clearing_fiscal_year_period,
      base.posting_fiscal_year,
      base.posting_fiscal_period,
      base.clearing_fiscal_year,
      base.clearing_fiscal_period,
      base.posting_date_budat,
      base.clearing_date_augdt,
      base.is_cleared_as_of_reference_date,
      base.signed_amount_target_currency,
      base.net_vendor_credit_purchases_amount_target_currency,
      base.source_last_updated_at
    FROM ${ctx.ref(moduleConfig.targetDatasetId, "accounts_payable_insights")} AS base
    WHERE base.record_source_type = 'FI_SUBLEDGER'
      AND base.vendor_lifnr IS NOT NULL
      AND base.fiscal_year_period IS NOT NULL
  ),

  company_periods AS (
    SELECT
      raw_cp.client_mandt,
      raw_cp.company_code_bukrs,
      raw_cp.target_currency,
      raw_cp.fiscal_year_period,
      ANY_VALUE(raw_cp.fiscal_year) AS fiscal_year,
      ANY_VALUE(raw_cp.fiscal_period) AS fiscal_period,
      ANY_VALUE(raw_cp.company_text_butxt) AS company_text_butxt
    FROM (
      SELECT
        fl.client_mandt,
        fl.company_code_bukrs,
        fl.target_currency,
        fl.fiscal_year_period,
        fl.posting_fiscal_year AS fiscal_year,
        fl.posting_fiscal_period AS fiscal_period,
        fl.company_text_butxt
      FROM fi_lines AS fl
      WHERE fl.fiscal_year_period IS NOT NULL
      UNION ALL
      SELECT
        fl.client_mandt,
        fl.company_code_bukrs,
        fl.target_currency,
        fl.clearing_fiscal_year_period AS fiscal_year_period,
        fl.clearing_fiscal_year AS fiscal_year,
        fl.clearing_fiscal_period AS fiscal_period,
        fl.company_text_butxt
      FROM fi_lines AS fl
      WHERE fl.clearing_fiscal_year_period IS NOT NULL
    ) AS raw_cp
    GROUP BY
      raw_cp.client_mandt,
      raw_cp.company_code_bukrs,
      raw_cp.target_currency,
      raw_cp.fiscal_year_period
  ),

  vendor_cohorts AS (
    SELECT
      fl.client_mandt,
      fl.company_code_bukrs,
      fl.vendor_lifnr,
      fl.target_currency,
      ANY_VALUE(fl.vendor_name_1) AS vendor_name_1,
      MIN(fl.fiscal_year_period) AS first_fiscal_year_period
    FROM fi_lines AS fl
    GROUP BY
      fl.client_mandt,
      fl.company_code_bukrs,
      fl.vendor_lifnr,
      fl.target_currency
  ),

  vendor_period_grid AS (
    SELECT
      cp.client_mandt,
      cp.company_code_bukrs,
      vc.vendor_lifnr,
      cp.target_currency,
      cp.fiscal_year_period,
      cp.fiscal_year,
      cp.fiscal_period,
      cp.company_text_butxt,
      vc.vendor_name_1
    FROM company_periods AS cp
    INNER JOIN vendor_cohorts AS vc
      ON cp.client_mandt = vc.client_mandt
      AND cp.company_code_bukrs = vc.company_code_bukrs
      AND cp.target_currency = vc.target_currency
      AND vc.first_fiscal_year_period <= cp.fiscal_year_period
  ),

  vendor_period_activity AS (
    SELECT
      fl.client_mandt,
      fl.company_code_bukrs,
      fl.vendor_lifnr,
      fl.target_currency,
      fl.fiscal_year_period,
      fl.clearing_fiscal_year_period,
      fl.is_cleared_as_of_reference_date,
      SUM(fl.signed_amount_target_currency) AS total_signed_amount_target_currency,
      SUM(fl.net_vendor_credit_purchases_amount_target_currency) AS total_net_purchases_amount_target_currency,
      MAX(fl.source_last_updated_at) AS source_last_updated_at
    FROM fi_lines AS fl
    GROUP BY
      fl.client_mandt,
      fl.company_code_bukrs,
      fl.vendor_lifnr,
      fl.target_currency,
      fl.fiscal_year_period,
      fl.clearing_fiscal_year_period,
      fl.is_cleared_as_of_reference_date
  ),

  period_balances AS (
    SELECT
      vpg.client_mandt,
      vpg.company_code_bukrs,
      vpg.vendor_lifnr,
      vpg.target_currency,
      vpg.fiscal_year_period,
      vpg.fiscal_year,
      vpg.fiscal_period,
      vpg.company_text_butxt,
      vpg.vendor_name_1,
      COALESCE(
        SUM(
          CASE
            WHEN vpa.fiscal_year_period = vpg.fiscal_year_period
              THEN vpa.total_net_purchases_amount_target_currency
            ELSE 0
          END
        ),
        0
      ) AS net_vendor_credit_purchases_amount_target_currency,
      COALESCE(
        SUM(
          CASE
            WHEN vpa.fiscal_year_period <= vpg.fiscal_year_period
              AND (
                (NOT vpa.is_cleared_as_of_reference_date AND vpa.clearing_fiscal_year_period IS NULL)
                OR vpa.clearing_fiscal_year_period > vpg.fiscal_year_period
              )
              THEN vpa.total_signed_amount_target_currency
            ELSE 0
          END
        ),
        0
      ) AS closing_payable_balance_target_currency,
      MAX(vpa.source_last_updated_at) AS source_last_updated_at
    FROM vendor_period_grid AS vpg
    LEFT JOIN vendor_period_activity AS vpa
      ON vpg.client_mandt = vpa.client_mandt
      AND vpg.company_code_bukrs = vpa.company_code_bukrs
      AND vpg.vendor_lifnr = vpa.vendor_lifnr
      AND vpg.target_currency = vpa.target_currency
    GROUP BY
      vpg.client_mandt,
      vpg.company_code_bukrs,
      vpg.vendor_lifnr,
      vpg.target_currency,
      vpg.fiscal_year_period,
      vpg.fiscal_year,
      vpg.fiscal_period,
      vpg.company_text_butxt,
      vpg.vendor_name_1
  ),

  continuous_period_balances AS (
    SELECT
      pb.client_mandt,
      pb.company_code_bukrs,
      pb.vendor_lifnr,
      pb.target_currency,
      pb.fiscal_year_period,
      pb.fiscal_year,
      pb.fiscal_period,
      pb.company_text_butxt,
      pb.vendor_name_1,
      pb.net_vendor_credit_purchases_amount_target_currency,
      COALESCE(
        LAG(pb.closing_payable_balance_target_currency) OVER (
          PARTITION BY pb.client_mandt, pb.company_code_bukrs, pb.vendor_lifnr, pb.target_currency
          ORDER BY pb.fiscal_year_period
        ),
        CAST(0 AS NUMERIC)
      ) AS opening_payable_balance_target_currency,
      pb.closing_payable_balance_target_currency,
      pb.source_last_updated_at
    FROM period_balances AS pb
  )

SELECT
  cpb.client_mandt,
  cpb.company_code_bukrs,
  cpb.vendor_lifnr,
  cpb.target_currency,
  cpb.fiscal_year_period,
  cpb.fiscal_year,
  cpb.fiscal_period,
  cpb.company_text_butxt,
  cpb.vendor_name_1,
  cpb.net_vendor_credit_purchases_amount_target_currency,
  cpb.opening_payable_balance_target_currency,
  cpb.closing_payable_balance_target_currency,
  ROUND((cpb.opening_payable_balance_target_currency + cpb.closing_payable_balance_target_currency) / 2, 2) AS average_payable_balance_target_currency,
  ROUND(
    SAFE_DIVIDE(
      cpb.net_vendor_credit_purchases_amount_target_currency,
      CASE
        WHEN (cpb.opening_payable_balance_target_currency + cpb.closing_payable_balance_target_currency) / 2 > 0
          THEN (cpb.opening_payable_balance_target_currency + cpb.closing_payable_balance_target_currency) / 2
      END
    ),
    4
  ) AS accounts_payable_turnover_ratio,
  cpb.source_last_updated_at,
  CURRENT_TIMESTAMP() AS bq_loaded_at
FROM continuous_period_balances AS cpb
`
);

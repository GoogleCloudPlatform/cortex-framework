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
const materializationType = tableConfig.materializationType || "table";
const publish_config = require("includes/publish_config.js");
const publisher = require("includes/publisher.js");
const sql_helper = require("includes/sql_helper.js");

const filters = tableConfig.filters || {};
const b1Max = sql_helper.resolveFiniteNumber(filters.aging_bucket_1_max_days, 30);
const b2Max = sql_helper.resolveFiniteNumber(filters.aging_bucket_2_max_days, 60);
const b3Max = sql_helper.resolveFiniteNumber(filters.aging_bucket_3_max_days, 90);

const publishConfig = publish_config.getPublishConfig(
  materializationType,
  tableConfig,
  moduleConfig,
  [
    "client_mandt",
    "company_code_bukrs",
    "vendor_lifnr",
    "target_currency"
  ]
);

publisher.publish(moduleContext.moduleId + "_" + tableConfig.tableName, publishConfig).query(
  (ctx) => `
WITH
  vendor_periods AS (
    SELECT DISTINCT
      base.client_mandt,
      base.company_code_bukrs,
      base.vendor_lifnr,
      base.target_currency,
      base.fiscal_year_period
    FROM ${ctx.ref(moduleConfig.targetDatasetId, "accounts_payable_insights")} AS base
    WHERE base.vendor_lifnr IS NOT NULL
      AND base.fiscal_year_period IS NOT NULL
    UNION DISTINCT
    SELECT DISTINCT
      base.client_mandt,
      base.company_code_bukrs,
      base.vendor_lifnr,
      base.target_currency,
      base.clearing_fiscal_year_period AS fiscal_year_period
    FROM ${ctx.ref(moduleConfig.targetDatasetId, "accounts_payable_insights")} AS base
    WHERE base.vendor_lifnr IS NOT NULL
      AND base.clearing_fiscal_year_period IS NOT NULL
  ),

  latest_two_periods_per_vendor AS (
    SELECT
      vp.client_mandt,
      vp.company_code_bukrs,
      vp.vendor_lifnr,
      vp.target_currency,
      MAX(CASE WHEN vp.period_rank = 1 THEN vp.fiscal_year_period END) AS current_fiscal_year_period,
      MAX(CASE WHEN vp.period_rank = 2 THEN vp.fiscal_year_period END) AS previous_fiscal_year_period
    FROM (
      SELECT
        vendor_periods.*,
        ROW_NUMBER() OVER (
          PARTITION BY
            vendor_periods.client_mandt,
            vendor_periods.company_code_bukrs,
            vendor_periods.vendor_lifnr,
            vendor_periods.target_currency
          ORDER BY vendor_periods.fiscal_year_period DESC
        ) AS period_rank
      FROM vendor_periods
    ) AS vp
    WHERE vp.period_rank <= 2
    GROUP BY
      vp.client_mandt,
      vp.company_code_bukrs,
      vp.vendor_lifnr,
      vp.target_currency
  ),

  vendor_snapshot AS (
    SELECT
      base.client_mandt,
      base.company_code_bukrs,
      base.vendor_lifnr,
      base.target_currency,
      ANY_VALUE(base.company_text_butxt) AS company_text_butxt,
      ANY_VALUE(base.company_country_land1) AS company_country_land1,
      ANY_VALUE(base.fiscal_year_variant_periv) AS fiscal_year_variant_periv,
      ANY_VALUE(base.vendor_name_1) AS vendor_name_1,
      ANY_VALUE(base.vendor_country_land1) AS vendor_country_land1,
      ANY_VALUE(base.vendor_account_group_ktokk) AS vendor_account_group_ktokk,
      MAX(base.reference_date) AS reference_date,
      COUNTIF(base.is_open_as_of_reference_date) AS open_item_count,
      COUNTIF(base.is_overdue_as_of_reference_date) AS overdue_item_count,
      COUNTIF(base.is_blocked_invoice) AS blocked_invoice_count,
      COUNTIF(base.is_parked_invoice) AS parked_invoice_count,
      COUNTIF(base.is_doubtful_payable) AS doubtful_item_count,
      COALESCE(SUM(base.open_payable_amount_target_currency), 0) AS total_open_payable_amount_target_currency,
      COALESCE(SUM(base.future_payable_amount_target_currency), 0) AS open_not_yet_due_amount_target_currency,
      COALESCE(SUM(base.overdue_payable_amount_target_currency), 0) AS total_overdue_payable_amount_target_currency,
      COALESCE(
        SUM(
          CASE
            WHEN base.is_overdue_as_of_reference_date AND base.days_past_due BETWEEN 1 AND ${b1Max}
              THEN base.overdue_payable_amount_target_currency
            ELSE 0
          END
        ),
        0
      ) AS aging_bucket_1_amount_target_currency,
      COALESCE(
        SUM(
          CASE
            WHEN base.is_overdue_as_of_reference_date AND base.days_past_due BETWEEN ${b1Max + 1} AND ${b2Max}
              THEN base.overdue_payable_amount_target_currency
            ELSE 0
          END
        ),
        0
      ) AS aging_bucket_2_amount_target_currency,
      COALESCE(
        SUM(
          CASE
            WHEN base.is_overdue_as_of_reference_date AND base.days_past_due BETWEEN ${b2Max + 1} AND ${b3Max}
              THEN base.overdue_payable_amount_target_currency
            ELSE 0
          END
        ),
        0
      ) AS aging_bucket_3_amount_target_currency,
      COALESCE(
        SUM(
          CASE
            WHEN base.is_overdue_as_of_reference_date AND base.days_past_due > ${b3Max}
              THEN base.overdue_payable_amount_target_currency
            ELSE 0
          END
        ),
        0
      ) AS aging_bucket_4_amount_target_currency,
      COALESCE(SUM(base.upcoming_due_payable_amount_target_currency), 0) AS upcoming_due_payable_amount_target_currency,
      COALESCE(SUM(base.doubtful_payable_amount_target_currency), 0) AS doubtful_payable_amount_target_currency,
      COALESCE(SUM(base.blocked_invoice_amount_target_currency), 0) AS blocked_invoice_amount_target_currency,
      COALESCE(SUM(base.parked_invoice_amount_target_currency), 0) AS parked_invoice_amount_target_currency,
      COALESCE(MAX(CASE WHEN base.is_open_as_of_reference_date THEN base.days_past_due END), 0) AS max_days_past_due,
      AVG(CASE WHEN base.is_overdue_as_of_reference_date THEN CAST(base.days_past_due AS NUMERIC) END) AS average_days_past_due,
      COALESCE(SUM(base.cash_discount_available_amount_target_currency), 0) AS total_cash_discount_available_amount_target_currency,
      COALESCE(SUM(base.cash_discount_taken_amount_target_currency), 0) AS total_cash_discount_taken_amount_target_currency,
      COALESCE(SUM(base.cash_discount_lost_amount_target_currency), 0) AS total_cash_discount_lost_amount_target_currency,
      ROUND(
        SAFE_DIVIDE(
          SUM(base.cash_discount_taken_amount_target_currency),
          SUM(base.cash_discount_available_amount_target_currency)
        ) * 100,
        2
      ) AS cash_discount_utilization_percentage,
      MAX(base.source_last_updated_at) AS source_last_updated_at
    FROM ${ctx.ref(moduleConfig.targetDatasetId, "accounts_payable_insights")} AS base
    WHERE base.vendor_lifnr IS NOT NULL
    GROUP BY
      base.client_mandt,
      base.company_code_bukrs,
      base.vendor_lifnr,
      base.target_currency
  )

SELECT
  vs.client_mandt,
  vs.company_code_bukrs,
  vs.vendor_lifnr,
  vs.target_currency,
  vs.company_text_butxt,
  vs.company_country_land1,
  vs.fiscal_year_variant_periv,
  vs.vendor_name_1,
  vs.vendor_country_land1,
  vs.vendor_account_group_ktokk,
  vs.reference_date,
  lp.current_fiscal_year_period,
  lp.previous_fiscal_year_period,
  vs.open_item_count,
  vs.overdue_item_count,
  vs.blocked_invoice_count,
  vs.parked_invoice_count,
  vs.doubtful_item_count,
  vs.total_open_payable_amount_target_currency,
  vs.open_not_yet_due_amount_target_currency,
  vs.total_overdue_payable_amount_target_currency,
  vs.aging_bucket_1_amount_target_currency,
  vs.aging_bucket_2_amount_target_currency,
  vs.aging_bucket_3_amount_target_currency,
  vs.aging_bucket_4_amount_target_currency,
  vs.upcoming_due_payable_amount_target_currency,
  vs.doubtful_payable_amount_target_currency,
  vs.blocked_invoice_amount_target_currency,
  vs.parked_invoice_amount_target_currency,
  vs.max_days_past_due,
  vs.average_days_past_due,
  vs.total_cash_discount_available_amount_target_currency,
  vs.total_cash_discount_taken_amount_target_currency,
  vs.total_cash_discount_lost_amount_target_currency,
  vs.cash_discount_utilization_percentage,
  curr_t.accounts_payable_turnover_ratio AS current_period_accounts_payable_turnover,
  prev_t.accounts_payable_turnover_ratio AS previous_period_accounts_payable_turnover,
  curr_dpo.days_payable_outstanding AS current_period_days_payable_outstanding,
  prev_dpo.days_payable_outstanding AS previous_period_days_payable_outstanding,
  vs.source_last_updated_at,
  CURRENT_TIMESTAMP() AS bq_loaded_at
FROM vendor_snapshot AS vs
LEFT JOIN latest_two_periods_per_vendor AS lp
  ON vs.client_mandt = lp.client_mandt
  AND vs.company_code_bukrs = lp.company_code_bukrs
  AND vs.vendor_lifnr = lp.vendor_lifnr
  AND vs.target_currency = lp.target_currency
LEFT JOIN ${ctx.ref(moduleConfig.targetDatasetId, "accounts_payable_turnover_by_fiscal_period")} AS curr_t
  ON vs.client_mandt = curr_t.client_mandt
  AND vs.company_code_bukrs = curr_t.company_code_bukrs
  AND vs.vendor_lifnr = curr_t.vendor_lifnr
  AND vs.target_currency = curr_t.target_currency
  AND lp.current_fiscal_year_period = curr_t.fiscal_year_period
LEFT JOIN ${ctx.ref(moduleConfig.targetDatasetId, "accounts_payable_turnover_by_fiscal_period")} AS prev_t
  ON vs.client_mandt = prev_t.client_mandt
  AND vs.company_code_bukrs = prev_t.company_code_bukrs
  AND vs.vendor_lifnr = prev_t.vendor_lifnr
  AND vs.target_currency = prev_t.target_currency
  AND lp.previous_fiscal_year_period = prev_t.fiscal_year_period
LEFT JOIN ${ctx.ref(moduleConfig.targetDatasetId, "days_payable_outstanding_by_fiscal_period")} AS curr_dpo
  ON vs.client_mandt = curr_dpo.client_mandt
  AND vs.company_code_bukrs = curr_dpo.company_code_bukrs
  AND vs.vendor_lifnr = curr_dpo.vendor_lifnr
  AND vs.target_currency = curr_dpo.target_currency
  AND lp.current_fiscal_year_period = curr_dpo.fiscal_year_period
LEFT JOIN ${ctx.ref(moduleConfig.targetDatasetId, "days_payable_outstanding_by_fiscal_period")} AS prev_dpo
  ON vs.client_mandt = prev_dpo.client_mandt
  AND vs.company_code_bukrs = prev_dpo.company_code_bukrs
  AND vs.vendor_lifnr = prev_dpo.vendor_lifnr
  AND vs.target_currency = prev_dpo.target_currency
  AND lp.previous_fiscal_year_period = prev_dpo.fiscal_year_period
`
);

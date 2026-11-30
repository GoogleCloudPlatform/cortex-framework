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
const sql_helper = require("includes/sql_helper.js");

const filters = tableConfig.filters || {};
const lookbackMonths = sql_helper.resolveFiniteNumber(filters.lookback_months, 12);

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
SELECT
  base.client_mandt,
  base.company_code_bukrs,
  base.vendor_lifnr,
  base.target_currency,
  base.clearing_fiscal_year_period AS fiscal_year_period,
  ANY_VALUE(base.clearing_fiscal_year) AS fiscal_year,
  ANY_VALUE(base.clearing_fiscal_period) AS fiscal_period,
  ANY_VALUE(base.company_text_butxt) AS company_text_butxt,
  ANY_VALUE(base.vendor_name_1) AS vendor_name_1,
  COUNT(1) AS discount_eligible_settled_invoice_count,
  COUNTIF(base.is_settled_within_cash_discount_terms) AS settled_within_discount_terms_count,
  COUNTIF(NOT base.is_settled_within_cash_discount_terms) AS settled_after_discount_terms_count,
  COALESCE(SUM(base.signed_amount_target_currency), 0) AS total_settled_invoice_amount_target_currency,
  COALESCE(SUM(base.cash_discount_eligible_amount_target_currency), 0) AS total_cash_discount_eligible_amount_target_currency,
  COALESCE(SUM(base.cash_discount_available_amount_target_currency), 0) AS total_cash_discount_available_amount_target_currency,
  COALESCE(SUM(base.cash_discount_taken_amount_target_currency), 0) AS total_cash_discount_taken_amount_target_currency,
  COALESCE(SUM(base.cash_discount_lost_amount_target_currency), 0) AS total_cash_discount_lost_amount_target_currency,
  ROUND(
    SAFE_DIVIDE(
      SUM(base.cash_discount_taken_amount_target_currency),
      NULLIF(SUM(base.cash_discount_available_amount_target_currency), 0)
    ) * 100,
    2
  ) AS cash_discount_utilization_percentage,
  ROUND(
    SAFE_DIVIDE(
      COUNTIF(base.is_settled_within_cash_discount_terms),
      NULLIF(COUNT(1), 0)
    ) * 100,
    2
  ) AS on_time_discount_settlement_percentage,
  MAX(base.source_last_updated_at) AS source_last_updated_at,
  CURRENT_TIMESTAMP() AS bq_loaded_at
FROM ${ctx.ref(moduleConfig.targetDatasetId, "accounts_payable_insights")} AS base
WHERE base.record_source_type = 'FI_SUBLEDGER'
  AND base.vendor_lifnr IS NOT NULL
  AND base.debit_credit_indicator_shkzg = 'H'
  AND base.sales_related_xumsw = 'X'
  AND base.is_cleared_as_of_reference_date
  AND base.clearing_date_augdt >= DATE_TRUNC(DATE_SUB(base.reference_date, INTERVAL ${lookbackMonths} MONTH), MONTH)
  AND (
    (
      base.cash_discount_eligible_amount_target_currency > 0
      AND (
        COALESCE(base.cash_discount_percentage_1_zbd1p, 0) > 0
        OR COALESCE(base.cash_discount_percentage_2_zbd2p, 0) > 0
      )
    )
    OR base.cash_discount_taken_amount_target_currency > 0
  )
  AND base.clearing_fiscal_year_period IS NOT NULL
GROUP BY
  base.client_mandt,
  base.company_code_bukrs,
  base.vendor_lifnr,
  base.target_currency,
  base.clearing_fiscal_year_period
`
);

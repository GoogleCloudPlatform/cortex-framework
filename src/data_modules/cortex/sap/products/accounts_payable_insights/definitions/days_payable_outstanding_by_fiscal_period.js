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
  COUNT(1) AS settled_invoice_count,
  COALESCE(SUM(ABS(base.signed_amount_target_currency)), 0) AS total_settled_invoice_amount_target_currency,
  COALESCE(SUM(CAST(base.days_to_pay AS NUMERIC)), 0) AS total_days_to_pay,
  COALESCE(SUM(ABS(base.signed_amount_target_currency) * CAST(base.days_to_pay AS NUMERIC)), 0) AS total_weighted_days_to_pay_amount_target_currency,
  ROUND(SAFE_DIVIDE(SUM(CAST(base.days_to_pay AS NUMERIC)), COUNT(1)), 2) AS average_days_to_pay,
  ROUND(
    SAFE_DIVIDE(
      SUM(ABS(base.signed_amount_target_currency) * CAST(base.days_to_pay AS NUMERIC)),
      NULLIF(SUM(ABS(base.signed_amount_target_currency)), 0)
    ),
    2
  ) AS days_payable_outstanding,
  MAX(base.source_last_updated_at) AS source_last_updated_at,
  CURRENT_TIMESTAMP() AS bq_loaded_at
FROM ${ctx.ref(moduleConfig.targetDatasetId, "accounts_payable_insights")} AS base
WHERE base.record_source_type = 'FI_SUBLEDGER'
  AND base.vendor_lifnr IS NOT NULL
  AND base.debit_credit_indicator_shkzg = 'H'
  AND base.sales_related_xumsw = 'X'
  AND base.is_cleared_as_of_reference_date
  AND base.days_to_pay IS NOT NULL
  AND base.clearing_fiscal_year_period IS NOT NULL
GROUP BY
  base.client_mandt,
  base.company_code_bukrs,
  base.vendor_lifnr,
  base.target_currency,
  base.clearing_fiscal_year_period
`
);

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

// KPI 5 (Billing vs. Collections Trend) of the SAP Accounts Receivable Insights data
// product: net sales billing and incoming cash collections per customer and posting
// fiscal period, read from the accounts_receivable_insights line-item details table.
// A missing exchange rate makes only the measures NULL that the affected item contributes to.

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
    "customer_payer_kunnr",
    "sold_to_party_kunag",
    "target_currency",
    "fiscal_year_period"
  ]
);

publisher.publish(moduleContext.moduleId + "_" + tableConfig.tableName, publishConfig).query(
  (ctx) => `
WITH
  period_items AS (
    SELECT
      items.client_mandt,
      items.company_code_bukrs,
      items.company_name_butxt,
      items.customer_payer_kunnr,
      items.customer_payer_name_name1,
      items.sold_to_party_kunag,
      items.sold_to_party_name_name1,
      items.target_currency,
      items.posting_fiscal_year_period,
      items.posting_period_start_date,
      items.posting_period_end_date,
      items.is_exchange_rate_missing,
      items.is_sales_billing_item,
      items.is_sales_credit_memo_item,
      items.is_cash_collection_item,
      items.gross_sales_invoice_amount_target_currency,
      items.sales_credit_memo_amount_target_currency,
      items.sales_billing_amount_target_currency,
      items.cash_collection_amount_target_currency
    FROM ${ctx.ref(moduleConfig.targetDatasetId, "accounts_receivable_insights")} AS items
    WHERE items.posting_date_budat <= items.reference_date
      AND (
        items.is_sales_billing_item
        OR items.is_sales_credit_memo_item
        OR items.is_cash_collection_item
      )
  )
SELECT
  period_items.client_mandt AS client_mandt,
  period_items.company_code_bukrs AS company_code_bukrs,
  ANY_VALUE(period_items.company_name_butxt) AS company_name_butxt,
  period_items.customer_payer_kunnr AS customer_payer_kunnr,
  ANY_VALUE(period_items.customer_payer_name_name1) AS customer_payer_name_name1,
  period_items.sold_to_party_kunag AS sold_to_party_kunag,
  ANY_VALUE(period_items.sold_to_party_name_name1) AS sold_to_party_name_name1,
  period_items.target_currency AS target_currency,
  period_items.posting_fiscal_year_period AS fiscal_year_period,
  MIN(period_items.posting_period_start_date) AS period_start_date,
  MAX(period_items.posting_period_end_date) AS period_end_date,
  IF(
    LOGICAL_OR(period_items.is_exchange_rate_missing AND period_items.is_sales_billing_item),
    CAST(NULL AS NUMERIC),
    COALESCE(SUM(period_items.gross_sales_invoice_amount_target_currency), CAST(0 AS NUMERIC))
  ) AS gross_sales_invoice_amount_target_currency,
  IF(
    LOGICAL_OR(period_items.is_exchange_rate_missing AND period_items.is_sales_credit_memo_item),
    CAST(NULL AS NUMERIC),
    COALESCE(SUM(period_items.sales_credit_memo_amount_target_currency), CAST(0 AS NUMERIC))
  ) AS sales_credit_memo_amount_target_currency,
  IF(
    LOGICAL_OR(
      period_items.is_exchange_rate_missing
        AND (period_items.is_sales_billing_item OR period_items.is_sales_credit_memo_item)
    ),
    CAST(NULL AS NUMERIC),
    COALESCE(SUM(period_items.sales_billing_amount_target_currency), CAST(0 AS NUMERIC))
  ) AS sales_billing_amount_target_currency,
  IF(
    LOGICAL_OR(period_items.is_exchange_rate_missing AND period_items.is_cash_collection_item),
    CAST(NULL AS NUMERIC),
    COALESCE(SUM(period_items.cash_collection_amount_target_currency), CAST(0 AS NUMERIC))
  ) AS cash_collection_amount_target_currency,
  IF(
    LOGICAL_OR(
      period_items.is_exchange_rate_missing
        AND (
          period_items.is_sales_billing_item
          OR period_items.is_sales_credit_memo_item
          OR period_items.is_cash_collection_item
        )
    ),
    CAST(NULL AS NUMERIC),
    COALESCE(SUM(period_items.sales_billing_amount_target_currency), CAST(0 AS NUMERIC))
      - COALESCE(SUM(period_items.cash_collection_amount_target_currency), CAST(0 AS NUMERIC))
  ) AS net_billing_minus_collection_amount_target_currency
FROM period_items
GROUP BY
  period_items.client_mandt,
  period_items.company_code_bukrs,
  period_items.customer_payer_kunnr,
  period_items.sold_to_party_kunag,
  period_items.target_currency,
  period_items.posting_fiscal_year_period
`
);

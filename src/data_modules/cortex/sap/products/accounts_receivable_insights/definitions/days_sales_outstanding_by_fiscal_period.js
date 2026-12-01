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

// KPI 3 (Days Sales Outstanding) of the SAP Accounts Receivable Insights data product,
// per customer and fiscal period, read from the accounts_receivable_insights line-item
// details table and the fiscal_periods_by_company_code period spine. Exposes both
//   - collection-duration DSO: days from posting to final settlement of the customer sales
//     invoices settled in the period (unweighted and amount weighted), and
//   - balance-to-sales DSO: closing open receivables * elapsed days of the period (up to
//     the reference date) / net sales billing of the period (SAP C_DaysSalesOutstanding:
//     30 * receivables / revenue, revenue = sales-related (XUMSW) items by posting date),
// plus accounts receivable turnover and all additive numerators and denominators.
//
// The closing balance is reconstructed from flows: every open-relevant item adds its
// amount in its posting period and removes it in its clearing period, so the running
// sum over periods equals the items open at each period end. Every customer gets one row
// per fiscal period from its first activity up to the reference date (including special
// periods of the reference year). The periods come
// from the company code's fiscal year variant (T009/T009B) via fiscal_periods_by_company_code,
// plus any observed period that the spine does not contain (special periods 013-016, or
// postings outside the spine's calendar window), so closing balances are additive across
// customers in every period.
//
// Missing exchange rates are scoped to the measure they affect: a period's billing,
// collection and balance-change totals are NULL only if one of their own contributing items
// has no rate, and a closing balance is NULL only while such an item is still open at the
// end of the period.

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

const customerPartition = `
          spine.client_mandt,
          spine.company_code_bukrs,
          spine.customer_payer_kunnr,
          spine.sold_to_party_kunag,
          spine.target_currency`;

publisher.publish(moduleContext.moduleId + "_" + tableConfig.tableName, publishConfig).query(
  (ctx) => `
WITH
  all_items AS (
    SELECT *
    FROM ${ctx.ref(moduleConfig.targetDatasetId, "accounts_receivable_insights")}
  ),
  items AS (
    SELECT *
    FROM all_items
    WHERE posting_date_budat <= reference_date
  ),
  company_reference_dates AS (
    SELECT
      client_mandt,
      company_code_bukrs,
      ANY_VALUE(reference_date) AS reference_date
    FROM all_items
    GROUP BY client_mandt, company_code_bukrs
  ),
  spine_periods AS (
    -- Fiscal periods of the company code's fiscal year variant up to the reference date.
    SELECT
      spine.client_mandt,
      spine.company_code_bukrs,
      spine.fiscal_year_period,
      spine.period_start_date,
      spine.period_end_date,
      company_reference_dates.reference_date
    FROM ${ctx.ref(moduleConfig.targetDatasetId, "fiscal_periods_by_company_code")} AS spine
    INNER JOIN company_reference_dates
      ON spine.client_mandt = company_reference_dates.client_mandt
        AND spine.company_code_bukrs = company_reference_dates.company_code_bukrs
    WHERE spine.period_start_date <= company_reference_dates.reference_date
  ),
  observed_company_periods AS (
    -- One row per company code and observed fiscal period ID (posting, clearing, settlement,
    -- reference and previous periods).
    SELECT
      client_mandt,
      company_code_bukrs,
      fiscal_year_period,
      MIN(period_start_date) AS period_start_date,
      MAX(period_end_date) AS period_end_date,
      ANY_VALUE(reference_date) AS reference_date
    FROM (
      SELECT client_mandt, company_code_bukrs, posting_fiscal_year_period AS fiscal_year_period,
        posting_period_start_date AS period_start_date, posting_period_end_date AS period_end_date,
        reference_date
      FROM all_items
      UNION ALL
      SELECT client_mandt, company_code_bukrs, clearing_fiscal_year_period,
        clearing_period_start_date, clearing_period_end_date, reference_date
      FROM all_items
      WHERE clearing_fiscal_year_period IS NOT NULL
      UNION ALL
      SELECT client_mandt, company_code_bukrs, settlement_fiscal_year_period,
        settlement_period_start_date, settlement_period_end_date, reference_date
      FROM all_items
      WHERE settlement_fiscal_year_period IS NOT NULL
      UNION ALL
      SELECT client_mandt, company_code_bukrs, reference_fiscal_year_period,
        reference_period_start_date, reference_period_end_date, reference_date
      FROM all_items
      UNION ALL
      SELECT client_mandt, company_code_bukrs, previous_fiscal_year_period,
        previous_period_start_date, previous_period_end_date, reference_date
      FROM all_items
    )
    WHERE period_start_date <= reference_date
    GROUP BY client_mandt, company_code_bukrs, fiscal_year_period
  ),
  company_periods AS (
    SELECT
      client_mandt,
      company_code_bukrs,
      fiscal_year_period,
      period_start_date,
      period_end_date,
      reference_date
    FROM spine_periods
    UNION ALL
    SELECT
      observed.client_mandt,
      observed.company_code_bukrs,
      observed.fiscal_year_period,
      observed.period_start_date,
      observed.period_end_date,
      observed.reference_date
    FROM observed_company_periods AS observed
    LEFT JOIN spine_periods
      ON observed.client_mandt = spine_periods.client_mandt
        AND observed.company_code_bukrs = spine_periods.company_code_bukrs
        AND observed.fiscal_year_period = spine_periods.fiscal_year_period
    WHERE spine_periods.fiscal_year_period IS NULL
  ),
  period_activity AS (
    -- Posting period: receivable balance increases, net sales billing.
    SELECT
      client_mandt,
      company_code_bukrs,
      customer_payer_kunnr,
      sold_to_party_kunag,
      target_currency,
      posting_fiscal_year_period AS fiscal_year_period,
      is_exchange_rate_missing AND COALESCE(TRIM(special_gl_indicator_umskz), '') != 'E'
        AS is_balance_rate_missing,
      is_exchange_rate_missing AND (is_sales_billing_item OR is_sales_credit_memo_item)
        AS is_billing_rate_missing,
      FALSE AS is_settlement_rate_missing,
      IF(
        is_exchange_rate_missing AND COALESCE(TRIM(special_gl_indicator_umskz), '') != 'E',
        1,
        0
      ) AS missing_rate_open_item_change,
      IF(
        COALESCE(TRIM(special_gl_indicator_umskz), '') != 'E',
        signed_amount_in_target_currency,
        CAST(0 AS NUMERIC)
      ) AS receivable_balance_change,
      sales_billing_amount_target_currency AS sales_billing_amount,
      0 AS cleared_invoice_count,
      0 AS total_collection_days,
      CAST(0 AS NUMERIC) AS cleared_invoice_amount,
      CAST(0 AS NUMERIC) AS amount_weighted_collection_days
    FROM items
    UNION ALL
    -- Clearing period: receivable balance decreases.
    SELECT
      client_mandt,
      company_code_bukrs,
      customer_payer_kunnr,
      sold_to_party_kunag,
      target_currency,
      clearing_fiscal_year_period AS fiscal_year_period,
      is_exchange_rate_missing AND COALESCE(TRIM(special_gl_indicator_umskz), '') != 'E'
        AS is_balance_rate_missing,
      FALSE AS is_billing_rate_missing,
      FALSE AS is_settlement_rate_missing,
      IF(
        is_exchange_rate_missing AND COALESCE(TRIM(special_gl_indicator_umskz), '') != 'E',
        -1,
        0
      ) AS missing_rate_open_item_change,
      IF(
        COALESCE(TRIM(special_gl_indicator_umskz), '') != 'E',
        -signed_amount_in_target_currency,
        CAST(0 AS NUMERIC)
      ) AS receivable_balance_change,
      CAST(0 AS NUMERIC) AS sales_billing_amount,
      0 AS cleared_invoice_count,
      0 AS total_collection_days,
      CAST(0 AS NUMERIC) AS cleared_invoice_amount,
      CAST(0 AS NUMERIC) AS amount_weighted_collection_days
    FROM items
    WHERE is_settled_as_of_reference_date
    UNION ALL
    -- Settlement period: collection duration of the sales invoices finally settled (cleared,
    -- or for residual clearing the clearing of the last residual item).
    SELECT
      client_mandt,
      company_code_bukrs,
      customer_payer_kunnr,
      sold_to_party_kunag,
      target_currency,
      settlement_fiscal_year_period AS fiscal_year_period,
      FALSE AS is_balance_rate_missing,
      FALSE AS is_billing_rate_missing,
      is_exchange_rate_missing AS is_settlement_rate_missing,
      0 AS missing_rate_open_item_change,
      CAST(0 AS NUMERIC) AS receivable_balance_change,
      CAST(0 AS NUMERIC) AS sales_billing_amount,
      1 AS cleared_invoice_count,
      collection_days AS total_collection_days,
      signed_amount_in_target_currency AS cleared_invoice_amount,
      signed_amount_in_target_currency * collection_days AS amount_weighted_collection_days
    FROM items
    WHERE is_dso_eligible_cleared_invoice
  ),
  period_totals AS (
    SELECT
      client_mandt,
      company_code_bukrs,
      customer_payer_kunnr,
      sold_to_party_kunag,
      target_currency,
      fiscal_year_period,
      SUM(missing_rate_open_item_change) AS missing_rate_open_item_change,
      IF(
        LOGICAL_OR(is_balance_rate_missing),
        CAST(NULL AS NUMERIC),
        COALESCE(SUM(receivable_balance_change), CAST(0 AS NUMERIC))
      ) AS receivable_balance_change,
      SUM(IF(is_balance_rate_missing, CAST(0 AS NUMERIC), receivable_balance_change))
        AS receivable_balance_change_of_converted_items,
      IF(
        LOGICAL_OR(is_billing_rate_missing),
        CAST(NULL AS NUMERIC),
        COALESCE(SUM(sales_billing_amount), CAST(0 AS NUMERIC))
      ) AS sales_billing_amount,
      SUM(cleared_invoice_count) AS cleared_invoice_count,
      SUM(total_collection_days) AS total_collection_days,
      IF(
        LOGICAL_OR(is_settlement_rate_missing),
        CAST(NULL AS NUMERIC),
        COALESCE(SUM(cleared_invoice_amount), CAST(0 AS NUMERIC))
      ) AS cleared_invoice_amount,
      IF(
        LOGICAL_OR(is_settlement_rate_missing),
        CAST(NULL AS NUMERIC),
        COALESCE(SUM(amount_weighted_collection_days), CAST(0 AS NUMERIC))
      ) AS amount_weighted_collection_days
    FROM period_activity
    GROUP BY
      client_mandt,
      company_code_bukrs,
      customer_payer_kunnr,
      sold_to_party_kunag,
      target_currency,
      fiscal_year_period
  ),
  customer_groups AS (
    SELECT
      items.client_mandt,
      items.company_code_bukrs,
      ANY_VALUE(items.company_name_butxt) AS company_name_butxt,
      items.customer_payer_kunnr,
      ANY_VALUE(items.customer_payer_name_name1) AS customer_payer_name_name1,
      items.sold_to_party_kunag,
      ANY_VALUE(items.sold_to_party_name_name1) AS sold_to_party_name_name1,
      items.target_currency,
      LEAST(
        MIN(items.posting_fiscal_year_period),
        COALESCE(
          MIN(IF(items.is_settled_as_of_reference_date, items.clearing_fiscal_year_period, NULL)),
          MIN(items.posting_fiscal_year_period)
        )
      ) AS first_fiscal_year_period
    FROM items
    GROUP BY
      items.client_mandt,
      items.company_code_bukrs,
      items.customer_payer_kunnr,
      items.sold_to_party_kunag,
      items.target_currency
  ),
  customer_period_spine AS (
    SELECT
      customer_groups.*,
      company_periods.fiscal_year_period,
      company_periods.period_start_date,
      company_periods.period_end_date,
      company_periods.reference_date
    FROM customer_groups
    INNER JOIN company_periods
      ON customer_groups.client_mandt = company_periods.client_mandt
        AND customer_groups.company_code_bukrs = company_periods.company_code_bukrs
        AND company_periods.fiscal_year_period >= customer_groups.first_fiscal_year_period
        -- company_periods only holds periods starting on or before the reference date, so
        -- special periods (013-016) of the reference year are kept at year-end.
        AND company_periods.period_start_date <= company_periods.reference_date
  ),
  period_balances AS (
    SELECT
      spine.*,
      COALESCE(
        totals.sales_billing_amount,
        IF(totals.fiscal_year_period IS NULL, CAST(0 AS NUMERIC), NULL)
      ) AS sales_billing_amount,
      COALESCE(totals.cleared_invoice_count, 0) AS cleared_invoice_count,
      COALESCE(totals.total_collection_days, 0) AS total_collection_days,
      COALESCE(
        totals.cleared_invoice_amount,
        IF(totals.fiscal_year_period IS NULL, CAST(0 AS NUMERIC), NULL)
      ) AS cleared_invoice_amount,
      COALESCE(
        totals.amount_weighted_collection_days,
        IF(totals.fiscal_year_period IS NULL, CAST(0 AS NUMERIC), NULL)
      ) AS amount_weighted_collection_days,
      -- Number of items without exchange rate that are still open at the end of the period.
      SUM(COALESCE(totals.missing_rate_open_item_change, 0)) OVER (
        PARTITION BY ${customerPartition}
        ORDER BY spine.period_start_date, spine.fiscal_year_period
        ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
      ) AS open_items_missing_exchange_rate,
      -- Running balance of the converted items; items without rate add and remove nothing.
      SUM(COALESCE(totals.receivable_balance_change_of_converted_items, CAST(0 AS NUMERIC))) OVER (
        PARTITION BY ${customerPartition}
        ORDER BY spine.period_start_date, spine.fiscal_year_period
        ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
      ) AS converted_closing_accounts_receivable
    FROM customer_period_spine AS spine
    LEFT JOIN period_totals AS totals
      ON spine.client_mandt = totals.client_mandt
        AND spine.company_code_bukrs = totals.company_code_bukrs
        AND spine.customer_payer_kunnr = totals.customer_payer_kunnr
        AND spine.sold_to_party_kunag = totals.sold_to_party_kunag
        AND spine.target_currency = totals.target_currency
        AND spine.fiscal_year_period = totals.fiscal_year_period
  ),
  period_closing AS (
    SELECT
      balances.*,
      IF(
        balances.open_items_missing_exchange_rate > 0,
        CAST(NULL AS NUMERIC),
        balances.converted_closing_accounts_receivable
      ) AS closing_accounts_receivable
    FROM period_balances AS balances
  ),
  period_metrics AS (
    SELECT
      closing.*,
      CASE
        WHEN LAG(closing.fiscal_year_period) OVER (
          PARTITION BY
            closing.client_mandt,
            closing.company_code_bukrs,
            closing.customer_payer_kunnr,
            closing.sold_to_party_kunag,
            closing.target_currency
          ORDER BY closing.period_start_date, closing.fiscal_year_period
        ) IS NULL THEN CAST(0 AS NUMERIC)
        ELSE LAG(closing.closing_accounts_receivable) OVER (
          PARTITION BY
            closing.client_mandt,
            closing.company_code_bukrs,
            closing.customer_payer_kunnr,
            closing.sold_to_party_kunag,
            closing.target_currency
          ORDER BY closing.period_start_date, closing.fiscal_year_period
        )
      END AS opening_accounts_receivable,
      GREATEST(DATE_DIFF(closing.period_end_date, closing.period_start_date, DAY) + 1, 0)
        AS days_in_fiscal_period,
      GREATEST(
        DATE_DIFF(
          LEAST(closing.period_end_date, closing.reference_date),
          closing.period_start_date,
          DAY
        ) + 1,
        0
      ) AS elapsed_days_in_fiscal_period
    FROM period_closing AS closing
  )
SELECT
  client_mandt AS client_mandt,
  company_code_bukrs AS company_code_bukrs,
  company_name_butxt AS company_name_butxt,
  customer_payer_kunnr AS customer_payer_kunnr,
  customer_payer_name_name1 AS customer_payer_name_name1,
  sold_to_party_kunag AS sold_to_party_kunag,
  sold_to_party_name_name1 AS sold_to_party_name_name1,
  target_currency AS target_currency,
  fiscal_year_period AS fiscal_year_period,
  period_start_date AS period_start_date,
  period_end_date AS period_end_date,
  days_in_fiscal_period AS days_in_fiscal_period,
  elapsed_days_in_fiscal_period AS elapsed_days_in_fiscal_period,
  sales_billing_amount AS sales_billing_amount_target_currency,
  opening_accounts_receivable AS opening_accounts_receivable_target_currency,
  closing_accounts_receivable AS closing_accounts_receivable_target_currency,
  (opening_accounts_receivable + closing_accounts_receivable) / 2
    AS average_accounts_receivable_target_currency,
  cleared_invoice_count AS cleared_invoice_count,
  total_collection_days AS total_collection_days,
  cleared_invoice_amount AS cleared_invoice_amount_target_currency,
  amount_weighted_collection_days AS amount_weighted_collection_days_target_currency,
  SAFE_DIVIDE(total_collection_days, cleared_invoice_count) AS avg_collection_dso_days,
  SAFE_DIVIDE(amount_weighted_collection_days, cleared_invoice_amount)
    AS weighted_avg_collection_dso_days,
  SAFE_DIVIDE(
    closing_accounts_receivable * elapsed_days_in_fiscal_period,
    CASE WHEN sales_billing_amount > 0 THEN sales_billing_amount END
  ) AS balance_to_sales_dso_days,
  SAFE_DIVIDE(
    sales_billing_amount,
    CASE
      WHEN (opening_accounts_receivable + closing_accounts_receivable) / 2 > 0
        THEN (opening_accounts_receivable + closing_accounts_receivable) / 2
    END
  ) AS accounts_receivable_turnover
FROM period_metrics
`
);

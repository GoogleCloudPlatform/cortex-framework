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

-- Trends Days Payable Outstanding (DPO) and Days Sales Outstanding (DSO) across the latest 12
-- fiscal periods in @target_currency alongside current parked and payment-blocked AP exposure.
-- Joins AP and AR period views directly on standardized 7-character 'YYYYPPP' fiscal_year_period.
WITH dpo_by_period AS (
  SELECT
    TRIM(fiscal_year_period) AS period_key,
    ROUND(
      COALESCE(
        SAFE_DIVIDE(
          SUM(COALESCE(total_weighted_days_to_pay_amount_target_currency, 0)),
          NULLIF(SUM(COALESCE(total_settled_invoice_amount_target_currency, 0)), 0)
        ),
        SAFE_DIVIDE(
          SUM(COALESCE(total_days_to_pay, 0)),
          NULLIF(SUM(COALESCE(settled_invoice_count, 0)), 0)
        )
      ),
      2
    ) AS weighted_dpo_days,
    ROUND(SUM(COALESCE(total_settled_invoice_amount_target_currency, 0)), 2) AS settled_ap_amount
  FROM `{accounts_payable_insights.project_id}.{accounts_payable_insights.dataset_id}.days_payable_outstanding_by_fiscal_period`
  WHERE target_currency = @target_currency
    AND fiscal_year_period IS NOT NULL
  GROUP BY 1
),
dso_by_period AS (
  SELECT
    TRIM(fiscal_year_period) AS period_key,
    ROUND(
      SAFE_DIVIDE(
        SUM(COALESCE(amount_weighted_collection_days_target_currency, 0)),
        NULLIF(SUM(COALESCE(cleared_invoice_amount_target_currency, 0)), 0)
      ),
      2
    ) AS weighted_collection_dso_days,
    ROUND(
      SAFE_DIVIDE(
        SUM(
          COALESCE(closing_accounts_receivable_target_currency, 0)
          * COALESCE(elapsed_days_in_fiscal_period, 0)
        ),
        CASE
          WHEN SUM(COALESCE(sales_billing_amount_target_currency, 0)) > 0
            THEN SUM(COALESCE(sales_billing_amount_target_currency, 0))
        END
      ),
      2
    ) AS weighted_balance_to_sales_dso_days,
    ROUND(
      SAFE_DIVIDE(
        SUM(COALESCE(sales_billing_amount_target_currency, 0)),
        CASE
          WHEN SUM(COALESCE(average_accounts_receivable_target_currency, 0)) > 0
            THEN SUM(COALESCE(average_accounts_receivable_target_currency, 0))
        END
      ),
      2
    ) AS weighted_ar_turnover,
    ROUND(SUM(COALESCE(sales_billing_amount_target_currency, 0)), 2) AS period_sales_billing_amount
  FROM `{accounts_receivable_insights.project_id}.{accounts_receivable_insights.dataset_id}.days_sales_outstanding_by_fiscal_period`
  WHERE target_currency = @target_currency
    AND fiscal_year_period IS NOT NULL
  GROUP BY 1
),
ap_bottleneck_snapshot AS (
  SELECT
    COUNT(
      DISTINCT IF(
        COALESCE(is_blocked_invoice, FALSE),
        CONCAT(
          COALESCE(client_mandt, ''),
          '|',
          COALESCE(company_code_bukrs, ''),
          '|',
          COALESCE(fiscal_year_gjahr, ''),
          '|',
          COALESCE(NULLIF(accounting_document_belnr, ''), invoice_document_number_belnr, '')
        ),
        NULL
      )
    ) AS blocked_ap_invoice_count,
    ROUND(SUM(COALESCE(blocked_invoice_amount_target_currency, 0)), 2) AS blocked_ap_working_capital,
    COUNT(
      DISTINCT IF(
        COALESCE(is_parked_invoice, FALSE),
        CONCAT(
          COALESCE(client_mandt, ''),
          '|',
          COALESCE(company_code_bukrs, ''),
          '|',
          COALESCE(fiscal_year_gjahr, ''),
          '|',
          COALESCE(NULLIF(invoice_document_number_belnr, ''), accounting_document_belnr, '')
        ),
        NULL
      )
    ) AS parked_ap_invoice_count,
    ROUND(SUM(COALESCE(parked_invoice_amount_target_currency, 0)), 2) AS parked_ap_working_capital
  FROM `{accounts_payable_insights.project_id}.{accounts_payable_insights.dataset_id}.accounts_payable_insights`
  WHERE target_currency = @target_currency
    AND (COALESCE(is_open_as_of_reference_date, FALSE) OR COALESCE(is_parked_invoice, FALSE))
),
latest_12_periods AS (
  SELECT
    COALESCE(dpo.period_key, dso.period_key) AS period_key,
    dpo.weighted_dpo_days,
    dpo.settled_ap_amount,
    dso.weighted_collection_dso_days,
    dso.weighted_balance_to_sales_dso_days,
    dso.weighted_ar_turnover,
    dso.period_sales_billing_amount
  FROM dpo_by_period AS dpo
  FULL OUTER JOIN dso_by_period AS dso
    ON dpo.period_key = dso.period_key
  ORDER BY period_key DESC
  LIMIT 12
)
SELECT
  p.period_key AS fiscal_year_period,
  @target_currency AS target_currency,
  p.weighted_dpo_days,
  p.weighted_collection_dso_days,
  p.weighted_balance_to_sales_dso_days,
  p.weighted_ar_turnover,
  COALESCE(p.settled_ap_amount, 0) AS settled_ap_amount,
  COALESCE(p.period_sales_billing_amount, 0) AS period_sales_billing_amount,
  b.blocked_ap_invoice_count,
  b.blocked_ap_working_capital,
  b.parked_ap_invoice_count,
  b.parked_ap_working_capital,
  ROUND(COALESCE(b.blocked_ap_working_capital, 0) + COALESCE(b.parked_ap_working_capital, 0), 2) AS total_blocked_or_parked_ap_capital
FROM latest_12_periods AS p
CROSS JOIN ap_bottleneck_snapshot AS b
ORDER BY p.period_key ASC

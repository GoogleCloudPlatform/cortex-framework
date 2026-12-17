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

-- Asserts the DSO balance roll-forward per customer and target currency: the opening
-- receivables of a fiscal period equal the closing receivables of the preceding period
-- (0 for the first period), the average receivables are the mean of opening and closing,
-- and the balance-to-sales DSO is closing receivables * elapsed days / net sales billing.
WITH
  periods AS (
    SELECT
      *,
      ROW_NUMBER() OVER customer_periods AS period_number,
      LAG(closing_accounts_receivable_target_currency) OVER customer_periods
        AS previous_closing_accounts_receivable
    FROM ${self()}
    WINDOW customer_periods AS (
      PARTITION BY
        client_mandt,
        company_code_bukrs,
        customer_payer_kunnr,
        sold_to_party_kunag,
        target_currency
      ORDER BY period_start_date, fiscal_year_period
    )
  )
SELECT
  client_mandt,
  company_code_bukrs,
  customer_payer_kunnr,
  sold_to_party_kunag,
  target_currency,
  fiscal_year_period,
  opening_accounts_receivable_target_currency,
  previous_closing_accounts_receivable,
  closing_accounts_receivable_target_currency,
  balance_to_sales_dso_days
FROM periods
WHERE
  (
    period_number = 1
    AND (
      opening_accounts_receivable_target_currency IS NULL
      OR opening_accounts_receivable_target_currency != 0
    )
  )
  OR (
    period_number > 1
    AND (
      (
        opening_accounts_receivable_target_currency IS NULL
        AND previous_closing_accounts_receivable IS NOT NULL
      )
      OR (
        opening_accounts_receivable_target_currency IS NOT NULL
        AND previous_closing_accounts_receivable IS NULL
      )
      OR ABS(
        opening_accounts_receivable_target_currency
          - previous_closing_accounts_receivable
      ) > CAST(0.01 AS NUMERIC)
    )
  )
  OR (
    (
      opening_accounts_receivable_target_currency IS NULL
      OR closing_accounts_receivable_target_currency IS NULL
    )
    AND average_accounts_receivable_target_currency IS NOT NULL
  )
  OR (
    opening_accounts_receivable_target_currency IS NOT NULL
    AND closing_accounts_receivable_target_currency IS NOT NULL
    AND (
      average_accounts_receivable_target_currency IS NULL
      OR ABS(
        average_accounts_receivable_target_currency
          - (opening_accounts_receivable_target_currency + closing_accounts_receivable_target_currency) / 2
      ) > CAST(0.01 AS NUMERIC)
    )
  )
  OR (
    (
      sales_billing_amount_target_currency IS NULL
      OR sales_billing_amount_target_currency <= 0
    )
    AND balance_to_sales_dso_days IS NOT NULL
  )
  OR (
    sales_billing_amount_target_currency > 0
    AND (
      (
        (
          closing_accounts_receivable_target_currency IS NULL
          OR elapsed_days_in_fiscal_period IS NULL
        )
        AND balance_to_sales_dso_days IS NOT NULL
      )
      OR (
        closing_accounts_receivable_target_currency IS NOT NULL
        AND elapsed_days_in_fiscal_period IS NOT NULL
        AND (
          balance_to_sales_dso_days IS NULL
          OR ABS(
            balance_to_sales_dso_days
              - SAFE_DIVIDE(
                closing_accounts_receivable_target_currency * elapsed_days_in_fiscal_period,
                sales_billing_amount_target_currency
              )
          ) > CAST(0.01 AS NUMERIC)
        )
      )
    )
  )

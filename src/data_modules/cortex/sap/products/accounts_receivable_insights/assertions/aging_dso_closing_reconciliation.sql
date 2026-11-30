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

-- Asserts that each customer's total receivables in the aging snapshot equal the closing
-- receivables of the customer's last DSO period up to the reference date (including special
-- periods of the reference year), with NULL parity when an open item has no exchange rate.
-- Customers without any DSO row must have zero total receivables.
WITH
  last_dso_periods AS (
    SELECT * EXCEPT (_rn)
    FROM (
      SELECT
        client_mandt,
        company_code_bukrs,
        customer_payer_kunnr,
        sold_to_party_kunag,
        target_currency,
        fiscal_year_period,
        closing_accounts_receivable_target_currency,
        ROW_NUMBER() OVER (
          PARTITION BY
            client_mandt,
            company_code_bukrs,
            customer_payer_kunnr,
            sold_to_party_kunag,
            target_currency
          ORDER BY period_start_date DESC, fiscal_year_period DESC
        ) AS _rn
      FROM ${ref("days_sales_outstanding_by_fiscal_period")}
    )
    WHERE _rn = 1
  )
SELECT
  aging.client_mandt,
  aging.company_code_bukrs,
  aging.customer_payer_kunnr,
  aging.sold_to_party_kunag,
  aging.target_currency,
  aging.total_receivables_amount,
  dso.fiscal_year_period AS last_dso_fiscal_year_period,
  dso.closing_accounts_receivable_target_currency
FROM ${self()} AS aging
LEFT JOIN last_dso_periods AS dso
  ON aging.client_mandt = dso.client_mandt
    AND aging.company_code_bukrs = dso.company_code_bukrs
    AND aging.customer_payer_kunnr = dso.customer_payer_kunnr
    AND aging.sold_to_party_kunag = dso.sold_to_party_kunag
    AND aging.target_currency = dso.target_currency
WHERE
  CASE
    WHEN dso.client_mandt IS NULL THEN COALESCE(aging.total_receivables_amount, 0) != 0
    WHEN aging.total_receivables_amount IS NULL
      OR dso.closing_accounts_receivable_target_currency IS NULL
      THEN (aging.total_receivables_amount IS NULL)
        != (dso.closing_accounts_receivable_target_currency IS NULL)
    ELSE ABS(aging.total_receivables_amount - dso.closing_accounts_receivable_target_currency)
      > CAST(0.01 AS NUMERIC)
  END

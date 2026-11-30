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

WITH
  leaf_rows AS (
    SELECT
      t.client_mandt,
      t.company_code_bukrs,
      t.chart_of_accounts_ktopl,
      t.financial_statement_version_versn,
      t.language_key_spras,
      t.ledger_rldnr,
      t.hierarchy_node,
      t.leaf_financial_statement_item_ergsl,
      t.gl_account_number_saknr,
      t.business_area_gsber,
      t.fiscal_year_gjahr,
      t.posting_period_poper,
      t.target_currency,
      t.effective_balance_side,
      t.period_net_amount_in_local_currency,
      t.cumulative_amount_in_local_currency,
      t.cumulative_sign_multiplier,
      t.display_cumulative_amount_in_local_currency,
      t.cumulative_amount_in_target_currency,
      t.display_cumulative_amount_in_target_currency
    FROM ${self()} AS t
    WHERE t.is_leaf_node = TRUE
  ),

  account_period_summary AS (
    SELECT
      client_mandt,
      company_code_bukrs,
      chart_of_accounts_ktopl,
      financial_statement_version_versn,
      language_key_spras,
      ledger_rldnr,
      gl_account_number_saknr,
      fiscal_year_gjahr,
      posting_period_poper,
      target_currency,
      COUNT(DISTINCT CASE WHEN effective_balance_side IN ('S', 'H') THEN effective_balance_side END) AS active_contra_side_count,
      COUNT(DISTINCT leaf_financial_statement_item_ergsl) AS active_leaf_item_count,
      SUM(period_net_amount_in_local_currency) AS total_period_net_local,
      SUM(cumulative_amount_in_local_currency) AS total_cumulative_local
    FROM leaf_rows
    GROUP BY
      client_mandt,
      company_code_bukrs,
      chart_of_accounts_ktopl,
      financial_statement_version_versn,
      language_key_spras,
      ledger_rldnr,
      gl_account_number_saknr,
      fiscal_year_gjahr,
      posting_period_poper,
      target_currency
  ),

  account_period_reconciliation AS (
    SELECT
      aps.*,
      LAG(aps.posting_period_poper) OVER (
        PARTITION BY
          aps.client_mandt,
          aps.company_code_bukrs,
          aps.chart_of_accounts_ktopl,
          aps.financial_statement_version_versn,
          aps.language_key_spras,
          aps.ledger_rldnr,
          aps.gl_account_number_saknr,
          aps.fiscal_year_gjahr,
          aps.target_currency
        ORDER BY aps.posting_period_poper ASC
      ) AS prev_posting_period_poper,
      LAG(aps.active_leaf_item_count) OVER (
        PARTITION BY
          aps.client_mandt,
          aps.company_code_bukrs,
          aps.chart_of_accounts_ktopl,
          aps.financial_statement_version_versn,
          aps.language_key_spras,
          aps.ledger_rldnr,
          aps.gl_account_number_saknr,
          aps.fiscal_year_gjahr,
          aps.target_currency
        ORDER BY aps.posting_period_poper ASC
      ) AS prev_active_leaf_item_count,
      LAG(aps.total_cumulative_local) OVER (
        PARTITION BY
          aps.client_mandt,
          aps.company_code_bukrs,
          aps.chart_of_accounts_ktopl,
          aps.financial_statement_version_versn,
          aps.language_key_spras,
          aps.ledger_rldnr,
          aps.gl_account_number_saknr,
          aps.fiscal_year_gjahr,
          aps.target_currency
        ORDER BY aps.posting_period_poper ASC
      ) AS prev_cumulative_local
    FROM account_period_summary AS aps
  )

SELECT
  r.client_mandt,
  r.company_code_bukrs,
  r.chart_of_accounts_ktopl,
  r.financial_statement_version_versn,
  r.language_key_spras,
  r.ledger_rldnr,
  r.hierarchy_node,
  r.leaf_financial_statement_item_ergsl,
  r.gl_account_number_saknr,
  r.business_area_gsber,
  r.fiscal_year_gjahr,
  r.posting_period_poper,
  r.target_currency,
  r.cumulative_amount_in_local_currency,
  r.cumulative_sign_multiplier,
  r.display_cumulative_amount_in_local_currency,
  r.cumulative_amount_in_target_currency,
  r.display_cumulative_amount_in_target_currency
FROM ${self()} AS r
LEFT JOIN account_period_reconciliation AS apr
  ON r.client_mandt = apr.client_mandt
  AND r.company_code_bukrs = apr.company_code_bukrs
  AND r.chart_of_accounts_ktopl = apr.chart_of_accounts_ktopl
  AND r.financial_statement_version_versn = apr.financial_statement_version_versn
  AND r.language_key_spras = apr.language_key_spras
  AND r.ledger_rldnr = apr.ledger_rldnr
  AND r.gl_account_number_saknr = apr.gl_account_number_saknr
  AND r.fiscal_year_gjahr = apr.fiscal_year_gjahr
  AND r.posting_period_poper = apr.posting_period_poper
  AND r.target_currency = apr.target_currency
  AND r.is_leaf_node = TRUE
WHERE (
    r.cumulative_sign_multiplier IS NULL
    OR r.cumulative_sign_multiplier NOT IN (1, -1)
  )
  OR (
    r.cumulative_amount_in_local_currency IS NOT NULL
    AND r.display_cumulative_amount_in_local_currency IS NOT NULL
    AND ABS(
      r.display_cumulative_amount_in_local_currency
      - (r.cumulative_amount_in_local_currency * r.cumulative_sign_multiplier)
    ) > 0.0001
  )
  OR (
    r.cumulative_amount_in_target_currency IS NOT NULL
    AND r.display_cumulative_amount_in_target_currency IS NOT NULL
    AND ABS(
      r.display_cumulative_amount_in_target_currency
      - (r.cumulative_amount_in_target_currency * r.cumulative_sign_multiplier)
    ) > 0.0001
  )
  OR (
    apr.active_contra_side_count > 1
  )
  OR (
    apr.prev_cumulative_local IS NOT NULL
    AND SAFE_CAST(apr.posting_period_poper AS INT64) - SAFE_CAST(apr.prev_posting_period_poper AS INT64) = 1
    AND apr.active_leaf_item_count = apr.prev_active_leaf_item_count
    AND ABS(
      (apr.total_cumulative_local - apr.prev_cumulative_local)
      - apr.total_period_net_local
    ) > 0.0001
  )

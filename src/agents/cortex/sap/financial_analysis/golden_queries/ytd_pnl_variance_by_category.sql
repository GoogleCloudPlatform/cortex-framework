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

-- Compares Year-to-Date (YTD) Profit & Loss vs. Prior-Year Same-Period YTD by major FSV
-- financial category in @target_currency (leaf nodes only), surfacing the top GL variance driver.
WITH active_fsv_period AS (
  SELECT
    ARRAY_AGG(financial_statement_version_versn ORDER BY financial_statement_version_versn LIMIT 1)[SAFE_OFFSET(0)] AS primary_fsv,
    ARRAY_AGG(ledger_rldnr ORDER BY ledger_rldnr LIMIT 1)[SAFE_OFFSET(0)] AS primary_ledger,
    MAX(fiscal_year_gjahr) AS current_fy,
    CAST(SAFE_CAST(MAX(fiscal_year_gjahr) AS INT64) - 1 AS STRING) AS prior_fy
  FROM `{financial_statements.project_id}.{financial_statements.dataset_id}.profit_and_loss`
  WHERE target_currency = @target_currency
    AND language_key_spras = 'E'
    AND is_leaf_node = TRUE
),
max_ytd_cutoff AS (
  SELECT
    afp.primary_fsv,
    afp.primary_ledger,
    afp.current_fy,
    afp.prior_fy,
    MAX(pl.posting_period_poper) AS max_posting_period
  FROM `{financial_statements.project_id}.{financial_statements.dataset_id}.profit_and_loss` AS pl
  INNER JOIN active_fsv_period AS afp
    ON pl.financial_statement_version_versn = afp.primary_fsv
    AND COALESCE(pl.ledger_rldnr, '') = COALESCE(afp.primary_ledger, '')
    AND pl.fiscal_year_gjahr = afp.current_fy
  WHERE pl.target_currency = @target_currency
    AND pl.language_key_spras = 'E'
    AND pl.is_leaf_node = TRUE
  GROUP BY 1, 2, 3, 4
),
gl_category_ytd AS (
  SELECT
    c.current_fy,
    c.prior_fy,
    c.max_posting_period,
    COALESCE(
      NULLIF(TRIM(pl.hierarchy_node_text), ''),
      NULLIF(TRIM(pl.parent_node_text), ''),
      pl.hierarchy_node
    ) AS financial_category,
    pl.gl_account_number_saknr,
    COALESCE(pl.gl_account_text, pl.gl_account_number_saknr) AS gl_account_text,
    SUM(
      IF(
        pl.fiscal_year_gjahr = c.current_fy,
        COALESCE(pl.display_period_net_amount_in_target_currency, 0),
        0
      )
    ) AS current_ytd_target_currency,
    SUM(
      IF(
        pl.fiscal_year_gjahr = c.prior_fy,
        COALESCE(pl.display_period_net_amount_in_target_currency, 0),
        0
      )
    ) AS prior_ytd_target_currency
  FROM `{financial_statements.project_id}.{financial_statements.dataset_id}.profit_and_loss` AS pl
  INNER JOIN max_ytd_cutoff AS c
    ON pl.financial_statement_version_versn = c.primary_fsv
    AND COALESCE(pl.ledger_rldnr, '') = COALESCE(c.primary_ledger, '')
  WHERE pl.target_currency = @target_currency
    AND pl.language_key_spras = 'E'
    AND pl.is_leaf_node = TRUE
    AND pl.fiscal_year_gjahr IN (c.current_fy, c.prior_fy)
    AND pl.posting_period_poper <= c.max_posting_period
  GROUP BY 1, 2, 3, 4, 5, 6
)
SELECT
  current_fy AS current_fiscal_year,
  prior_fy AS prior_fiscal_year,
  max_posting_period AS ytd_through_period,
  @target_currency AS target_currency,
  financial_category,
  ROUND(SUM(current_ytd_target_currency), 2) AS current_ytd_amount_target_currency,
  ROUND(SUM(prior_ytd_target_currency), 2) AS prior_ytd_amount_target_currency,
  ROUND(SUM(current_ytd_target_currency - prior_ytd_target_currency), 2) AS yoy_variance_target_currency,
  ROUND(
    SAFE_DIVIDE(
      SUM(current_ytd_target_currency - prior_ytd_target_currency),
      NULLIF(ABS(SUM(prior_ytd_target_currency)), 0)
    ) * 100.0,
    2
  ) AS yoy_variance_pct,
  ARRAY_AGG(
    STRUCT(
      gl_account_number_saknr AS gl_account,
      gl_account_text,
      ROUND(current_ytd_target_currency - prior_ytd_target_currency, 2) AS gl_yoy_variance_target_currency
    )
    ORDER BY ABS(current_ytd_target_currency - prior_ytd_target_currency) DESC
    LIMIT 1
  )[SAFE_OFFSET(0)] AS top_gl_variance_driver
FROM gl_category_ytd
GROUP BY 1, 2, 3, 4, 5
ORDER BY ABS(yoy_variance_target_currency) DESC

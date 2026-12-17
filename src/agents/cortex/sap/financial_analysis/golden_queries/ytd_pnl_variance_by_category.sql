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
WITH active_fsv AS (
  SELECT
    client_mandt AS primary_client,
    financial_statement_version_versn AS primary_fsv,
    ledger_rldnr AS primary_ledger
  FROM `{financial_statements.project_id}.{financial_statements.dataset_id}.profit_and_loss`
  WHERE target_currency = @target_currency
    AND language_key_spras = 'E'
    AND is_leaf_node = TRUE
  ORDER BY
    IF(COALESCE(period_net_amount_in_local_currency, 0) != 0, 0, 1),
    IF(
      ledger_rldnr IN ('0L', '00'),
      0,
      IF(NULLIF(TRIM(ledger_rldnr), '') IS NOT NULL, 1, 2)
    ),
    fiscal_year_gjahr DESC,
    IF(ledger_rldnr = '0L', 0, IF(ledger_rldnr = '00', 1, 2)),
    COALESCE(ledger_rldnr, ''),
    financial_statement_version_versn,
    client_mandt
  LIMIT 1
),
company_fy_ledger_agg AS (
  -- Single scan of profit_and_loss at the (FSV, client, company, PERIV, FY, ledger) grain
  -- to resolve the active leading ledger ('0L'/'00' continuous series or locked non-standard
  -- ledger), per-PERIV fiscal year bounds, and YTD posting period cutoffs.
  SELECT
    af.primary_fsv,
    pl.client_mandt,
    pl.company_code_bukrs,
    COALESCE(NULLIF(TRIM(pl.fiscal_year_variant_periv), ''), '') AS fiscal_year_variant_periv,
    pl.fiscal_year_gjahr,
    pl.ledger_rldnr,
    LOGICAL_OR(COALESCE(pl.period_net_amount_in_local_currency, 0) != 0) AS has_nonzero,
    MAX(
      IF(
        COALESCE(pl.period_net_amount_in_local_currency, 0) != 0,
        pl.posting_period_poper,
        NULL
      )
    ) AS max_nonzero_poper,
    MAX(pl.posting_period_poper) AS max_poper,
    MAX(
      IF(
        COALESCE(pl.period_net_amount_in_local_currency, 0) != 0,
        pl.period_end_date,
        NULL
      )
    ) AS max_nonzero_period_end_date,
    MAX(pl.period_end_date) AS max_period_end_date,
    MAX(
      IF(
        COALESCE(pl.period_net_amount_in_local_currency, 0) != 0
          AND pl.period_end_date IS NOT NULL
          AND SAFE_CAST(pl.posting_period_poper AS INT64) IS NOT NULL,
        EXTRACT(YEAR FROM pl.period_end_date) * 12
          + EXTRACT(MONTH FROM pl.period_end_date)
          + (12 - LEAST(GREATEST(SAFE_CAST(pl.posting_period_poper AS INT64), 1), 12)),
        NULL
      )
    ) AS max_nonzero_fy_end_ym,
    MAX(
      IF(
        pl.period_end_date IS NOT NULL
          AND SAFE_CAST(pl.posting_period_poper AS INT64) IS NOT NULL,
        EXTRACT(YEAR FROM pl.period_end_date) * 12
          + EXTRACT(MONTH FROM pl.period_end_date)
          + (12 - LEAST(GREATEST(SAFE_CAST(pl.posting_period_poper AS INT64), 1), 12)),
        NULL
      )
    ) AS max_fy_end_ym
  FROM `{financial_statements.project_id}.{financial_statements.dataset_id}.profit_and_loss` AS pl
  INNER JOIN active_fsv AS af
    ON pl.financial_statement_version_versn = af.primary_fsv
    AND pl.client_mandt = af.primary_client
    AND (
      (af.primary_ledger IN ('0L', '00') AND pl.ledger_rldnr IN ('0L', '00'))
      OR (
        COALESCE(af.primary_ledger, '') NOT IN ('0L', '00')
        AND COALESCE(pl.ledger_rldnr, '') = COALESCE(af.primary_ledger, '')
      )
    )
  WHERE pl.target_currency = @target_currency
    AND pl.language_key_spras = 'E'
    AND pl.is_leaf_node = TRUE
  GROUP BY 1, 2, 3, 4, 5, 6
),
company_fy_ledger AS (
  -- Within the leading-ledger series ('0L'/'00'), resolve the active ledger per
  -- (client, company, fiscal_year) within the selected primary client so ECC New G/L ('0L')
  -- and Classic G/L fallback ('00') stay continuous across migrations and mixed company
  -- landscapes without mixing parallel ledgers (e.g., '2L'). Non-standard primary ledgers
  -- remain strictly locked.
  SELECT
    primary_fsv,
    client_mandt,
    company_code_bukrs,
    fiscal_year_variant_periv,
    fiscal_year_gjahr,
    ledger_rldnr AS effective_ledger,
    has_nonzero,
    max_nonzero_poper,
    max_poper,
    max_nonzero_period_end_date,
    max_period_end_date,
    max_nonzero_fy_end_ym,
    max_fy_end_ym
  FROM company_fy_ledger_agg
  WHERE TRUE
  QUALIFY ROW_NUMBER() OVER (
    PARTITION BY primary_fsv, client_mandt, company_code_bukrs, fiscal_year_gjahr
    ORDER BY
      IF(has_nonzero, 0, 1),
      IF(ledger_rldnr = '0L', 0, 1),
      COALESCE(ledger_rldnr, ''),
      fiscal_year_variant_periv
  ) = 1
),
periv_fy_candidates AS (
  SELECT
    primary_fsv,
    client_mandt,
    fiscal_year_variant_periv,
    fiscal_year_gjahr AS current_fy,
    LOGICAL_OR(has_nonzero) AS periv_has_nonzero,
    MAX(max_nonzero_period_end_date) AS periv_max_nonzero_end_date,
    MAX(max_period_end_date) AS periv_max_end_date,
    MAX(max_nonzero_fy_end_ym) AS periv_nonzero_fy_end_ym,
    MAX(max_fy_end_ym) AS periv_any_fy_end_ym,
    MAX(max_nonzero_poper) AS periv_max_nonzero_poper,
    MAX(max_poper) AS periv_max_poper
  FROM company_fy_ledger
  GROUP BY 1, 2, 3, 4
),
periv_fy_raw AS (
  -- Resolve each fiscal year variant's active current_fy first so date and period projections
  -- belong strictly to current_fy rather than leaking older fiscal-year dates.
  SELECT
    primary_fsv,
    client_mandt,
    fiscal_year_variant_periv,
    current_fy,
    periv_has_nonzero,
    periv_max_nonzero_end_date,
    periv_max_end_date,
    periv_nonzero_fy_end_ym,
    periv_any_fy_end_ym,
    periv_max_nonzero_poper,
    periv_max_poper
  FROM periv_fy_candidates
  WHERE TRUE
  QUALIFY ROW_NUMBER() OVER (
    PARTITION BY primary_fsv, client_mandt, fiscal_year_variant_periv
    ORDER BY
      IF(periv_has_nonzero, 0, 1),
      current_fy DESC
  ) = 1
),
periv_fy_bounds AS (
  -- Keep a fiscal year variant active only when its current_fy projected end month (from
  -- paired period_end_date and posting_period_poper) still contains the group's latest active
  -- calendar month (anchoring group_asof_date from variants within group_max_fy - 1 so
  -- multi-year stale variants < group_max_fy - 1 cannot self-anchor an undated active group).
  -- Evaluate the 1-year fiscal-year fallback per row only when dates are unavailable so one
  -- undated variant never relaxes dated stale sole-variant subsidiaries.
  SELECT
    primary_fsv,
    client_mandt,
    fiscal_year_variant_periv,
    current_fy,
    CAST(SAFE_CAST(current_fy AS INT64) - 1 AS STRING) AS prior_fy,
    periv_max_nonzero_poper,
    periv_max_poper
  FROM (
    SELECT
      primary_fsv,
      client_mandt,
      fiscal_year_variant_periv,
      current_fy,
      periv_has_nonzero,
      periv_nonzero_fy_end_ym,
      periv_any_fy_end_ym,
      periv_max_nonzero_poper,
      periv_max_poper,
      group_has_nonzero,
      group_max_fy,
      IF(
        group_has_nonzero = 1,
        MAX(
          IF(
            periv_has_nonzero AND SAFE_CAST(current_fy AS INT64) >= group_max_fy - 1,
            periv_max_nonzero_end_date,
            NULL
          )
        ) OVER (PARTITION BY primary_fsv, client_mandt),
        MAX(
          IF(
            SAFE_CAST(current_fy AS INT64) >= group_max_fy - 1,
            periv_max_end_date,
            NULL
          )
        ) OVER (PARTITION BY primary_fsv, client_mandt)
      ) AS group_asof_date
    FROM (
      SELECT
        primary_fsv,
        client_mandt,
        fiscal_year_variant_periv,
        current_fy,
        periv_has_nonzero,
        periv_max_nonzero_end_date,
        periv_max_end_date,
        periv_nonzero_fy_end_ym,
        periv_any_fy_end_ym,
        periv_max_nonzero_poper,
        periv_max_poper,
        MAX(IF(periv_has_nonzero, 1, 0)) OVER (
          PARTITION BY primary_fsv, client_mandt
        ) AS group_has_nonzero,
        COALESCE(
          MAX(IF(periv_has_nonzero, SAFE_CAST(current_fy AS INT64), NULL)) OVER (
            PARTITION BY primary_fsv, client_mandt
          ),
          MAX(SAFE_CAST(current_fy AS INT64)) OVER (PARTITION BY primary_fsv, client_mandt)
        ) AS group_max_fy
      FROM periv_fy_raw
    )
  )
  WHERE
    (group_has_nonzero = 0 OR periv_has_nonzero)
    AND (
      CASE
        WHEN group_asof_date IS NOT NULL
          AND IF(group_has_nonzero = 1, periv_nonzero_fy_end_ym, periv_any_fy_end_ym) IS NOT NULL
          THEN IF(group_has_nonzero = 1, periv_nonzero_fy_end_ym, periv_any_fy_end_ym)
            >= (
              EXTRACT(YEAR FROM group_asof_date) * 12
              + EXTRACT(MONTH FROM group_asof_date)
            )
        ELSE SAFE_CAST(current_fy AS INT64) >= group_max_fy - 1
      END
    )
),
company_periv AS (
  SELECT
    primary_fsv,
    client_mandt,
    company_code_bukrs,
    fiscal_year_variant_periv
  FROM company_fy_ledger
  WHERE TRUE
  QUALIFY ROW_NUMBER() OVER (
    PARTITION BY primary_fsv, client_mandt, company_code_bukrs
    ORDER BY
      IF(has_nonzero, 0, 1),
      fiscal_year_gjahr DESC,
      fiscal_year_variant_periv
  ) = 1
),
max_ytd_cutoff AS (
  SELECT
    cp.primary_fsv,
    cp.client_mandt,
    cp.company_code_bukrs,
    pfb.current_fy,
    pfb.prior_fy,
    COALESCE(
      cfl_cur.max_nonzero_poper,
      pfb.periv_max_nonzero_poper,
      cfl_cur.max_poper,
      pfb.periv_max_poper
    ) AS max_posting_period
  FROM company_periv AS cp
  INNER JOIN periv_fy_bounds AS pfb
    ON cp.primary_fsv = pfb.primary_fsv
    AND cp.client_mandt = pfb.client_mandt
    AND cp.fiscal_year_variant_periv = pfb.fiscal_year_variant_periv
  LEFT JOIN company_fy_ledger AS cfl_cur
    ON cp.primary_fsv = cfl_cur.primary_fsv
    AND cp.client_mandt = cfl_cur.client_mandt
    AND cp.company_code_bukrs = cfl_cur.company_code_bukrs
    AND cfl_cur.fiscal_year_gjahr = pfb.current_fy
),
gl_category_ytd AS (
  SELECT
    COALESCE(
      NULLIF(TRIM(pl.hierarchy_node_text), ''),
      NULLIF(TRIM(pl.parent_node_text), ''),
      pl.hierarchy_node
    ) AS financial_category,
    pl.chart_of_accounts_ktopl,
    pl.gl_account_number_saknr,
    ANY_VALUE(COALESCE(pl.gl_account_text, pl.gl_account_number_saknr)) AS gl_account_text,
    MIN(c.current_fy) AS min_current_fy,
    MAX(c.current_fy) AS max_current_fy,
    MIN(c.prior_fy) AS min_prior_fy,
    MAX(c.prior_fy) AS max_prior_fy,
    MIN(c.max_posting_period) AS min_posting_period,
    MAX(c.max_posting_period) AS max_posting_period,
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
    AND pl.client_mandt = c.client_mandt
    AND pl.company_code_bukrs = c.company_code_bukrs
  INNER JOIN company_fy_ledger AS cfl
    ON pl.financial_statement_version_versn = cfl.primary_fsv
    AND pl.client_mandt = cfl.client_mandt
    AND pl.company_code_bukrs = cfl.company_code_bukrs
    AND pl.fiscal_year_gjahr = cfl.fiscal_year_gjahr
    AND COALESCE(pl.ledger_rldnr, '') = COALESCE(cfl.effective_ledger, '')
  WHERE pl.target_currency = @target_currency
    AND pl.language_key_spras = 'E'
    AND pl.is_leaf_node = TRUE
    AND pl.fiscal_year_gjahr IN (c.current_fy, c.prior_fy)
    AND pl.posting_period_poper <= c.max_posting_period
  GROUP BY financial_category, pl.chart_of_accounts_ktopl, pl.gl_account_number_saknr
)
SELECT
  IF(
    MIN(min_current_fy) = MAX(max_current_fy),
    MAX(max_current_fy),
    CONCAT(MIN(min_current_fy), '-', MAX(max_current_fy))
  ) AS current_fiscal_year,
  IF(
    MIN(min_prior_fy) = MAX(max_prior_fy),
    MAX(max_prior_fy),
    CONCAT(MIN(min_prior_fy), '-', MAX(max_prior_fy))
  ) AS prior_fiscal_year,
  IF(
    MIN(min_posting_period) = MAX(max_posting_period),
    MAX(max_posting_period),
    CONCAT(MIN(min_posting_period), '-', MAX(max_posting_period))
  ) AS ytd_through_period,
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
GROUP BY 4, 5
ORDER BY ABS(yoy_variance_target_currency) DESC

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

-- Identifies cost centers with the largest YTD expense overrun in @target_currency against
-- YTD-prorated SAP budget allocations (falling back to Prior-Year Same-Period YTD actual spend when
-- formal budget rows are absent), along with responsible owner and primary GL expense account driver.
WITH active_fsv AS (
  SELECT
    ARRAY_AGG(financial_statement_version_versn ORDER BY financial_statement_version_versn LIMIT 1)[SAFE_OFFSET(0)] AS primary_fsv,
    ARRAY_AGG(ledger_rldnr ORDER BY ledger_rldnr LIMIT 1)[SAFE_OFFSET(0)] AS primary_ledger
  FROM `{financial_statements.project_id}.{financial_statements.dataset_id}.profit_and_loss`
  WHERE target_currency = @target_currency
    AND language_key_spras = 'E'
    AND is_leaf_node = TRUE
),
company_fy_bounds AS (
  SELECT
    af.primary_fsv,
    af.primary_ledger,
    pl.client_mandt,
    pl.company_code_bukrs,
    COALESCE(
      MAX(
        IF(
          COALESCE(pl.period_net_amount_in_local_currency, 0) != 0,
          pl.fiscal_year_gjahr,
          NULL
        )
      ),
      MAX(pl.fiscal_year_gjahr)
    ) AS current_fy,
    CAST(
      SAFE_CAST(
        COALESCE(
          MAX(
            IF(
              COALESCE(pl.period_net_amount_in_local_currency, 0) != 0,
              pl.fiscal_year_gjahr,
              NULL
            )
          ),
          MAX(pl.fiscal_year_gjahr)
        ) AS INT64
      ) - 1 AS STRING
    ) AS prior_fy
  FROM `{financial_statements.project_id}.{financial_statements.dataset_id}.profit_and_loss` AS pl
  INNER JOIN active_fsv AS af
    ON pl.financial_statement_version_versn = af.primary_fsv
    AND COALESCE(pl.ledger_rldnr, '') = COALESCE(af.primary_ledger, '')
  WHERE pl.target_currency = @target_currency
    AND pl.language_key_spras = 'E'
    AND pl.is_leaf_node = TRUE
  GROUP BY 1, 2, 3, 4
),
max_ytd_cutoff AS (
  SELECT
    cfb.primary_fsv,
    cfb.primary_ledger,
    cfb.client_mandt,
    cfb.company_code_bukrs,
    cfb.current_fy,
    cfb.prior_fy,
    COALESCE(
      MAX(
        IF(
          COALESCE(pl.period_net_amount_in_local_currency, 0) != 0,
          pl.posting_period_poper,
          NULL
        )
      ),
      MAX(pl.posting_period_poper)
    ) AS max_posting_period
  FROM `{financial_statements.project_id}.{financial_statements.dataset_id}.profit_and_loss` AS pl
  INNER JOIN company_fy_bounds AS cfb
    ON pl.financial_statement_version_versn = cfb.primary_fsv
    AND COALESCE(pl.ledger_rldnr, '') = COALESCE(cfb.primary_ledger, '')
    AND pl.client_mandt = cfb.client_mandt
    AND pl.company_code_bukrs = cfb.company_code_bukrs
    AND pl.fiscal_year_gjahr = cfb.current_fy
  WHERE pl.target_currency = @target_currency
    AND pl.language_key_spras = 'E'
    AND pl.is_leaf_node = TRUE
  GROUP BY 1, 2, 3, 4, 5, 6
),
cost_centers_dedup AS (
  SELECT
    client_mandt,
    company_code_bukrs,
    cost_center_kostl,
    controlling_area_kokrs,
    object_number_objnr,
    general_name_ktext AS cost_center_name,
    person_responsible_verak,
    department_abtei
  FROM `{cost_and_profit_centers.project_id}.{cost_and_profit_centers.dataset_id}.cost_centers`
  WHERE language_spras = 'E'
    AND valid_to_datbi >= CURRENT_DATE()
  QUALIFY ROW_NUMBER() OVER (
    PARTITION BY client_mandt, company_code_bukrs, cost_center_kostl
    ORDER BY valid_to_datbi DESC
  ) = 1
),
budget_by_objnr AS (
  -- In SAP BPJA (version '000'), sum value_type_wrttp = '41' current budget transactions
  -- (original KBUD + supplements KBN0 + returns KBR0 + transfers KBUE/KBUS, excluding KBFR
  -- releases), falling back to '01'/'KBPP' planning slice only when no '41' budget exists.
  SELECT
    client_mandt,
    object_number_objnr,
    fiscal_year_gjahr,
    COALESCE(
      SUM(
        IF(
          COALESCE(TRIM(value_type_wrttp), '') = '41'
            AND COALESCE(TRIM(budget_type_vorga), '') IN (
              'KBUD', 'KBN0', 'KBR0', 'KBUE', 'KBUS', ''
            ),
          COALESCE(annual_value_local_currency_wljhr, total_value_local_currency_wlges, 0),
          NULL
        )
      ),
      SUM(
        IF(
          COALESCE(TRIM(value_type_wrttp), '') = '01'
            AND COALESCE(TRIM(budget_type_vorga), '') IN ('KBPP', ''),
          COALESCE(annual_value_local_currency_wljhr, total_value_local_currency_wlges, 0),
          NULL
        )
      )
    ) AS annual_budget_local_currency
  FROM `{budget_allocations.project_id}.{budget_allocations.dataset_id}.budget_balances`
  WHERE COALESCE(TRIM(version_versn), '000') IN ('000', '0', '')
  GROUP BY 1, 2, 3
),
pl_classified_leaves AS (
  SELECT
    base.*,
    (
      NOT (
        (
          base.leaf_txt = 'SALES'
          OR REGEXP_CONTAINS(
            base.leaf_txt,
            r'\b(REVENUES?|TURNOVER|EARNINGS|SALES\s+(RETURNS|DEDUCTIONS|DISCOUNTS|ALLOWANCES)|NET\s+SALES|GROSS\s+SALES|RE-?INVOIC\w*|REIMBURS\w*|RECOVER(Y|IES)|RECHARG\w*)\b'
          )
          OR (
            REGEXP_CONTAINS(base.leaf_txt, r'\bGAINS?\b')
            AND NOT REGEXP_CONTAINS(base.leaf_txt, r'\bLOSS(ES)?\b')
          )
          OR (
            REGEXP_CONTAINS(base.leaf_txt, r'\bINCOME\b')
            AND NOT REGEXP_CONTAINS(
              base.leaf_txt,
              r'\b(INCOME\s+(TAX(ES)?|STATEMENT|LOSS)|TAX(ES)?\s+ON\s+INCOME|LOSS\s+AND\s+INCOME|BEFORE\s+INCOME\s+TAX(ES)?|INCOME\s*(AND|&|/)\s*EXPENSES?|EXPENSES?\s*(AND|&|/)\s*INCOME)\b'
            )
          )
        )
        AND NOT REGEXP_CONTAINS(
          base.leaf_txt,
          r'^(COGS\b|(DIRECT\s+|MANUFACTURING\s+|PRODUCTION\s+)?COSTS?\s+OF\s+(GOODS(\s+SOLD|\s+MANUFACTURED)?|SALES|REVENUES?|TURNOVER|SERVICES?)(\s*[-:/(].*)?$)'
        )
      )
    )
    AND (
      REGEXP_CONTAINS(
        base.leaf_txt,
        r'^(COGS\b|(DIRECT\s+|MANUFACTURING\s+|PRODUCTION\s+)?COSTS?\s+OF\s+(GOODS(\s+SOLD|\s+MANUFACTURED)?|SALES|REVENUES?|TURNOVER|SERVICES?)(\s*[-:/(].*)?$)'
      )
      OR (
        REGEXP_CONTAINS(
          base.leaf_txt,
          r'\b(EXPENSES?|EXPENDITURES?|COSTS?|DEPRECIATION|AMORTI[SZ]ATION|WAGES?|SALARIES|PERSONNEL|PURCHASES?|TAX(ES)?|LOSS(ES)?|WRITE-?OFFS?)\b'
        )
        AND base.parent_txt != 'SALES'
        AND NOT REGEXP_CONTAINS(
          base.parent_txt,
          r'\b(REVENUES?|TURNOVER|NET\s+SALES|GROSS\s+SALES)\b'
        )
      )
      OR NOT (
        (
          base.parent_txt = 'SALES'
          OR REGEXP_CONTAINS(
            base.parent_txt,
            r'\b(REVENUES?|TURNOVER|EARNINGS|SALES\s+(RETURNS|DEDUCTIONS|DISCOUNTS|ALLOWANCES)|NET\s+SALES|GROSS\s+SALES)\b'
          )
          OR (
            REGEXP_CONTAINS(base.parent_txt, r'\bGAINS?\b')
            AND NOT REGEXP_CONTAINS(base.parent_txt, r'\bLOSS(ES)?\b')
          )
          OR (
            REGEXP_CONTAINS(base.parent_txt, r'\bINCOME\b')
            AND NOT REGEXP_CONTAINS(
              base.parent_txt,
              r'\b(INCOME\s+(TAX(ES)?|STATEMENT|LOSS)|TAX(ES)?\s+ON\s+INCOME|LOSS\s+AND\s+INCOME|INCOME\s+(BEFORE|AFTER)\s+TAX(ES)?|BEFORE\s+INCOME\s+TAX(ES)?|INCOME\s*(AND|&|/)\s*EXPENSES?|EXPENSES?\s*(AND|&|/)\s*INCOME|(ANNUAL\s+)?NET\s+INCOME)\b|\bINCOME\s*\(\s*LOSS(ES)?\s*\)'
            )
          )
        )
        AND NOT REGEXP_CONTAINS(
          base.parent_txt,
          r'^(COGS\b|(DIRECT\s+|MANUFACTURING\s+|PRODUCTION\s+)?COSTS?\s+OF\s+(GOODS(\s+SOLD|\s+MANUFACTURED)?|SALES|REVENUES?|TURNOVER|SERVICES?)(\s*[-:/(].*)?$)'
        )
      )
    ) AS is_expense_leaf
  FROM (
    SELECT
      pl.client_mandt,
      pl.company_code_bukrs,
      pl.company_text_butxt AS company_name,
      pl.local_currency_hwaer,
      pl.cost_center_kostl,
      pl.gl_account_number_saknr,
      COALESCE(pl.gl_account_text, pl.gl_account_number_saknr) AS gl_account_text,
      pl.fiscal_year_gjahr,
      pl.posting_period_poper,
      pl.average_exchange_rate_ukurs,
      pl.period_net_amount_in_target_currency,
      pl.period_net_amount_in_local_currency,
      c.current_fy,
      c.prior_fy,
      c.max_posting_period,
      UPPER(TRIM(COALESCE(pl.hierarchy_node_text, ''))) AS leaf_txt,
      UPPER(TRIM(COALESCE(pl.parent_node_text, ''))) AS parent_txt
    FROM `{financial_statements.project_id}.{financial_statements.dataset_id}.profit_and_loss` AS pl
    INNER JOIN max_ytd_cutoff AS c
      ON pl.financial_statement_version_versn = c.primary_fsv
      AND COALESCE(pl.ledger_rldnr, '') = COALESCE(c.primary_ledger, '')
      AND pl.client_mandt = c.client_mandt
      AND pl.company_code_bukrs = c.company_code_bukrs
    WHERE pl.target_currency = @target_currency
      AND pl.language_key_spras = 'E'
      AND pl.is_leaf_node = TRUE
      AND COALESCE(pl.gl_account_type, 'P') IN ('P', 'S', '')
      AND pl.cost_center_kostl IS NOT NULL
      AND TRIM(pl.cost_center_kostl) != ''
      AND pl.fiscal_year_gjahr IN (c.current_fy, c.prior_fy)
      AND pl.posting_period_poper <= c.max_posting_period
  ) AS base
),
cc_gl_yearly_spend AS (
  -- Evaluate pure expense vs. contra-switched classification per fiscal year so accrual
  -- reversals and credit/debit flips net cleanly within each year while excluding pure revenue.
  SELECT
    client_mandt,
    company_code_bukrs,
    ANY_VALUE(company_name) AS company_name,
    local_currency_hwaer,
    cost_center_kostl,
    gl_account_number_saknr,
    ANY_VALUE(gl_account_text) AS gl_account_text,
    current_fy,
    prior_fy,
    max_posting_period,
    fiscal_year_gjahr,
    AVG(
      IF(
        fiscal_year_gjahr = current_fy AND average_exchange_rate_ukurs > 0,
        CAST(average_exchange_rate_ukurs AS NUMERIC),
        NULL
      )
    ) AS avg_fx_rate_to_target,
    SUM(COALESCE(period_net_amount_in_target_currency, 0)) AS signed_ytd_target_currency,
    SUM(COALESCE(period_net_amount_in_local_currency, 0)) AS signed_ytd_local
  FROM pl_classified_leaves
  GROUP BY
    client_mandt,
    company_code_bukrs,
    local_currency_hwaer,
    cost_center_kostl,
    gl_account_number_saknr,
    current_fy,
    prior_fy,
    max_posting_period,
    fiscal_year_gjahr
  HAVING
    LOGICAL_AND(is_expense_leaf)
    OR (
      LOGICAL_OR(is_expense_leaf)
      AND SUM(COALESCE(period_net_amount_in_local_currency, 0)) > 0
      AND SUM(COALESCE(period_net_amount_in_target_currency, 0)) > 0
    )
),
cc_gl_signed_spend AS (
  SELECT
    client_mandt,
    company_code_bukrs,
    ANY_VALUE(company_name) AS company_name,
    local_currency_hwaer,
    cost_center_kostl,
    gl_account_number_saknr,
    ANY_VALUE(gl_account_text) AS gl_account_text,
    current_fy,
    max_posting_period,
    AVG(IF(fiscal_year_gjahr = current_fy, avg_fx_rate_to_target, NULL)) AS avg_fx_rate_to_target,
    SUM(IF(fiscal_year_gjahr = current_fy, signed_ytd_target_currency, 0)) AS signed_current_ytd_target_currency,
    SUM(IF(fiscal_year_gjahr = prior_fy, signed_ytd_target_currency, 0)) AS signed_prior_ytd_target_currency,
    SUM(IF(fiscal_year_gjahr = current_fy, signed_ytd_local, 0)) AS signed_current_ytd_local
  FROM cc_gl_yearly_spend
  GROUP BY
    client_mandt,
    company_code_bukrs,
    local_currency_hwaer,
    cost_center_kostl,
    gl_account_number_saknr,
    current_fy,
    max_posting_period
),
cc_summary AS (
  SELECT
    s.client_mandt,
    s.company_code_bukrs,
    ANY_VALUE(s.company_name) AS company_name,
    s.local_currency_hwaer,
    s.cost_center_kostl,
    s.current_fy,
    s.max_posting_period,
    COALESCE(
      AVG(s.avg_fx_rate_to_target),
      IF(s.local_currency_hwaer = @target_currency, CAST(1 AS NUMERIC), NULL)
    ) AS avg_fx_rate_to_target,
    SUM(s.signed_current_ytd_target_currency) AS current_ytd_expense_target_currency,
    SUM(s.signed_prior_ytd_target_currency) AS prior_ytd_expense_target_currency,
    SUM(s.signed_current_ytd_local) AS current_ytd_expense_local,
    ARRAY_AGG(
      IF(
        s.signed_current_ytd_target_currency > 0,
        STRUCT(
          s.gl_account_number_saknr AS gl_account,
          s.gl_account_text,
          ROUND(s.signed_current_ytd_target_currency, 2) AS gl_ytd_expense_target_currency,
          ROUND(
            s.signed_current_ytd_target_currency - s.signed_prior_ytd_target_currency,
            2
          ) AS gl_yoy_delta_target_currency
        ),
        NULL
      ) IGNORE NULLS
      ORDER BY
        (s.signed_current_ytd_target_currency - s.signed_prior_ytd_target_currency) DESC,
        s.signed_current_ytd_target_currency DESC
      LIMIT 1
    )[SAFE_OFFSET(0)] AS primary_gl_expense_driver
  FROM cc_gl_signed_spend AS s
  GROUP BY 1, 2, 4, 5, 6, 7
  HAVING SUM(s.signed_current_ytd_target_currency) > 0
),
cc_benchmarked AS (
  SELECT
    cs.company_code_bukrs,
    cs.company_name,
    cs.cost_center_kostl,
    cc.cost_center_name,
    cc.person_responsible_verak,
    cc.department_abtei,
    cs.current_fy,
    cs.max_posting_period,
    cs.local_currency_hwaer,
    cs.current_ytd_expense_target_currency,
    cs.prior_ytd_expense_target_currency,
    b.annual_budget_local_currency,
    IF(
      COALESCE(b.annual_budget_local_currency, 0) > 0 AND cs.avg_fx_rate_to_target IS NOT NULL,
      CAST(b.annual_budget_local_currency AS NUMERIC)
      * cs.avg_fx_rate_to_target
      * CAST(
        LEAST(GREATEST(COALESCE(SAFE_CAST(cs.max_posting_period AS INT64), 12), 1), 12) AS NUMERIC
      )
      / NUMERIC '12',
      CAST(cs.prior_ytd_expense_target_currency AS NUMERIC)
    ) AS raw_benchmark_target_currency,
    IF(
      COALESCE(b.annual_budget_local_currency, 0) > 0 AND cs.avg_fx_rate_to_target IS NOT NULL,
      'SAP_YTD_PRORATED_BUDGET_CONVERTED',
      'PRIOR_YEAR_SAME_PERIOD_YTD'
    ) AS benchmark_basis,
    cs.primary_gl_expense_driver
  FROM cc_summary AS cs
  LEFT JOIN cost_centers_dedup AS cc
    ON cs.client_mandt = cc.client_mandt
    AND cs.company_code_bukrs = cc.company_code_bukrs
    AND cs.cost_center_kostl = cc.cost_center_kostl
  LEFT JOIN budget_by_objnr AS b
    ON cc.client_mandt = b.client_mandt
    AND cc.object_number_objnr = b.object_number_objnr
    AND cs.current_fy = b.fiscal_year_gjahr
)
SELECT
  company_code_bukrs,
  company_name,
  cost_center_kostl,
  cost_center_name,
  person_responsible_verak,
  department_abtei,
  current_fy AS fiscal_year,
  max_posting_period AS ytd_through_period,
  @target_currency AS target_currency,
  local_currency_hwaer,
  ROUND(current_ytd_expense_target_currency, 2) AS current_ytd_expense_target_currency,
  ROUND(prior_ytd_expense_target_currency, 2) AS prior_ytd_expense_target_currency,
  ROUND(annual_budget_local_currency, 2) AS annual_budget_local_currency,
  ROUND(raw_benchmark_target_currency, 2) AS benchmark_budget_or_prior_ytd_target_currency,
  benchmark_basis,
  ROUND(current_ytd_expense_target_currency - raw_benchmark_target_currency, 2) AS overrun_variance_target_currency,
  primary_gl_expense_driver
FROM cc_benchmarked
ORDER BY overrun_variance_target_currency DESC, current_ytd_expense_target_currency DESC
LIMIT 10

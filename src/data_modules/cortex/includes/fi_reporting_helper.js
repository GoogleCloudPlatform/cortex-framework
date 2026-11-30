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

/**
 * Shared SAP Finance (FI) reporting CTE builders for `financial_statements`
 * (`balance_sheet` and `profit_and_loss` across SAP ECC and SAP S/4HANA).
 */

const alpha = require("includes/alpha.js");

const VALID_ECC_GL_MODES = ["auto", "new_gl", "classic_gl", "faglflext", "glt0", "bseg"];

function validateEccGlMode(rawEccGlMode) {
  const eccGlMode = String(rawEccGlMode ?? "auto").trim().toLowerCase();
  if (!VALID_ECC_GL_MODES.includes(eccGlMode)) {
    throw new Error(
      `Invalid ecc_gl_mode "${eccGlMode}". Expected one of: ${VALID_ECC_GL_MODES.join(", ")}.`
    );
  }
  return eccGlMode;
}

function buildCompanyAndFsvVariantsCtes(ctx, moduleConfig) {
  return `company_master AS (
    SELECT
      client_mandt, company_code_bukrs, TRIM(chart_of_accounts_ktopl) AS chart_of_accounts_ktopl,
      company_text_butxt, TRIM(fiscal_year_variant_periv) AS fiscal_year_variant_periv,
      currency_code_waers AS local_currency_hwaer,
      IFNULL(source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')) AS source_last_updated_at
    FROM ${ctx.ref(moduleConfig.sources.sapGlobalSettings.datasetId, "company_codes")}
    WHERE COALESCE(TRIM(company_code_bukrs), '') != ''
  ),
  fsv_variants AS (
    SELECT
      client_mandt, TRIM(fiscal_year_variant_periv) AS fiscal_year_variant_periv,
      MAX(COALESCE(TRIM(calendar_year_xkale), '')) AS calendar_year_xkale,
      MAX(COALESCE(TRIM(year_dependent_xjabh), '')) AS year_dependent_xjabh,
      MAX(COALESCE(NULLIF(SAFE_CAST(number_of_posting_periods_anzbp AS INT64), 0), 12)) AS normal_periods_anzbp,
      MAX(IFNULL(source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00'))) AS fyv_source_last_updated_at
    FROM ${ctx.ref(moduleConfig.sources.sapFiscalYearVariants.datasetId, "fiscal_year_variants")}
    GROUP BY client_mandt, TRIM(fiscal_year_variant_periv)
  )`;
}

function buildActivePeriodsCtes(minNormalPeriod) {
  return `ledger_year_period_horizon AS (
    SELECT
      gpt.client_mandt, gpt.ledger_rldnr, gpt.fiscal_year_gjahr,
      GREATEST(
        MAX(CASE
          WHEN SAFE_CAST(gpt.posting_period_poper AS INT64) <= COALESCE(fv.normal_periods_anzbp, 12)
            THEN SAFE_CAST(gpt.posting_period_poper AS INT64)
          ELSE COALESCE(fv.normal_periods_anzbp, 12)
        END),
        1
      ) AS max_normal_period_num
    FROM gl_period_totals AS gpt
    LEFT JOIN fsv_variants AS fv
      ON gpt.client_mandt = fv.client_mandt AND gpt.fiscal_year_variant_periv = fv.fiscal_year_variant_periv
    GROUP BY gpt.client_mandt, gpt.ledger_rldnr, gpt.fiscal_year_gjahr
  ),
  company_year_bounds AS (
    SELECT DISTINCT
      gpt.client_mandt, gpt.company_code_bukrs, gpt.ledger_rldnr, gpt.fiscal_year_gjahr,
      COALESCE(fv.normal_periods_anzbp, 12) AS normal_periods_anzbp
    FROM gl_period_totals AS gpt
    LEFT JOIN fsv_variants AS fv
      ON gpt.client_mandt = fv.client_mandt AND gpt.fiscal_year_variant_periv = fv.fiscal_year_variant_periv
  ),
  active_periods AS (
    SELECT
      cy.client_mandt, cy.company_code_bukrs, cy.ledger_rldnr, cy.fiscal_year_gjahr,
      LPAD(CAST(period_num AS STRING), 3, '0') AS posting_period_poper
    FROM company_year_bounds AS cy
    INNER JOIN ledger_year_period_horizon AS h
      ON cy.client_mandt = h.client_mandt AND cy.ledger_rldnr = h.ledger_rldnr AND cy.fiscal_year_gjahr = h.fiscal_year_gjahr
    CROSS JOIN UNNEST(GENERATE_ARRAY(${minNormalPeriod}, LEAST(h.max_normal_period_num, cy.normal_periods_anzbp))) AS period_num
    UNION DISTINCT
    SELECT DISTINCT client_mandt, company_code_bukrs, ledger_rldnr, fiscal_year_gjahr, posting_period_poper
    FROM gl_period_totals
  )`;
}

function buildCalendarAndExchangeRatesCtes(ctx, moduleConfig, sourceBalancesCteName, exchangeRateType) {
  return `t009b_periods AS (
    SELECT
      p.client_mandt, TRIM(p.fiscal_year_variant_periv) AS fiscal_year_variant_periv,
      LPAD(TRIM(COALESCE(CAST(p.year_bdatj AS STRING), '')), 4, '0') AS year_bdatj,
      LPAD(TRIM(COALESCE(CAST(p.posting_period_poper AS STRING), '')), 3, '0') AS posting_period_poper,
      SAFE_CAST(p.calendar_month_bumon AS INT64) AS cal_month, SAFE_CAST(p.calendar_day_butag AS INT64) AS cal_day,
      COALESCE(SAFE_CAST(p.year_shift_reljr AS INT64), 0) AS year_shift_reljr,
      IFNULL(p.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')) AS t009b_source_last_updated_at
    FROM ${ctx.ref(moduleConfig.sources.sapFiscalYearVariants.datasetId, "fiscal_year_variant_periods")} AS p
    WHERE SAFE_CAST(p.calendar_month_bumon AS INT64) BETWEEN 1 AND 12
      AND SAFE_CAST(p.calendar_day_butag AS INT64) BETWEEN 1 AND 31
  ),
  source_period_currency_keys AS (
    SELECT DISTINCT
      client_mandt, fiscal_year_variant_periv, fiscal_year_gjahr, posting_period_poper, local_currency_hwaer
    FROM ${sourceBalancesCteName}
  ),
  distinct_variant_periods AS (
    SELECT DISTINCT client_mandt, fiscal_year_variant_periv, fiscal_year_gjahr, posting_period_poper
    FROM source_period_currency_keys
    UNION DISTINCT
    SELECT DISTINCT
      cb.client_mandt, cb.fiscal_year_variant_periv, cb.fiscal_year_gjahr,
      LPAD(CAST(SAFE_CAST(cb.posting_period_poper AS INT64) - 1 AS STRING), 3, '0') AS posting_period_poper
    FROM source_period_currency_keys AS cb
    LEFT JOIN fsv_variants AS fv
      ON cb.client_mandt = fv.client_mandt AND cb.fiscal_year_variant_periv = fv.fiscal_year_variant_periv
    WHERE SAFE_CAST(cb.posting_period_poper AS INT64) BETWEEN 2 AND COALESCE(fv.normal_periods_anzbp, 12)
    UNION DISTINCT
    SELECT DISTINCT
      cb.client_mandt, cb.fiscal_year_variant_periv,
      LPAD(CAST(SAFE_CAST(cb.fiscal_year_gjahr AS INT64) - 1 AS STRING), 4, '0') AS fiscal_year_gjahr,
      LPAD(CAST(COALESCE(fv.normal_periods_anzbp, 12) AS STRING), 3, '0') AS posting_period_poper
    FROM source_period_currency_keys AS cb
    LEFT JOIN fsv_variants AS fv
      ON cb.client_mandt = fv.client_mandt AND cb.fiscal_year_variant_periv = fv.fiscal_year_variant_periv
    WHERE cb.posting_period_poper IN ('000', '001')
  ),
  resolved_period_calendar_raw AS (
    SELECT
      dvp.client_mandt, dvp.fiscal_year_variant_periv, dvp.fiscal_year_gjahr, dvp.posting_period_poper,
      COALESCE(fv.normal_periods_anzbp, 12) AS normal_periods_anzbp, (tb.cal_month IS NOT NULL) AS has_t009b_match,
      COALESCE(
        CASE WHEN fv.year_dependent_xjabh = 'X' THEN SAFE_CAST(tb.year_bdatj AS INT64)
             WHEN tb.cal_month IS NOT NULL THEN SAFE_CAST(dvp.fiscal_year_gjahr AS INT64) - tb.year_shift_reljr END,
        SAFE_CAST(dvp.fiscal_year_gjahr AS INT64)
      ) AS resolved_cal_year,
      COALESCE(
        tb.cal_month,
        CASE WHEN SAFE_CAST(dvp.posting_period_poper AS INT64) <= 0 THEN 1
             WHEN SAFE_CAST(dvp.posting_period_poper AS INT64) > 12 THEN 12
             ELSE SAFE_CAST(dvp.posting_period_poper AS INT64) END
      ) AS resolved_cal_month,
      COALESCE(tb.cal_day, 31) AS raw_cal_day,
      GREATEST(
        IFNULL(fv.fyv_source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')),
        IFNULL(tb.t009b_source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00'))
      ) AS calendar_source_last_updated_at,
      ROW_NUMBER() OVER (
        PARTITION BY dvp.client_mandt, dvp.fiscal_year_variant_periv, dvp.fiscal_year_gjahr, dvp.posting_period_poper
        ORDER BY
          IF(tb.cal_month IS NULL, 1, 0) ASC,
          COALESCE(
            CASE WHEN fv.year_dependent_xjabh = 'X' THEN SAFE_CAST(tb.year_bdatj AS INT64)
                 WHEN tb.cal_month IS NOT NULL THEN SAFE_CAST(dvp.fiscal_year_gjahr AS INT64) - tb.year_shift_reljr END,
            SAFE_CAST(dvp.fiscal_year_gjahr AS INT64)
          ) DESC,
          tb.cal_month DESC, tb.cal_day DESC
      ) AS rn
    FROM distinct_variant_periods AS dvp
    LEFT JOIN fsv_variants AS fv
      ON dvp.client_mandt = fv.client_mandt AND dvp.fiscal_year_variant_periv = fv.fiscal_year_variant_periv
    LEFT JOIN t009b_periods AS tb
      ON dvp.client_mandt = tb.client_mandt AND dvp.fiscal_year_variant_periv = tb.fiscal_year_variant_periv
      AND (
        CASE WHEN dvp.posting_period_poper = '000' THEN '001'
             WHEN SAFE_CAST(dvp.posting_period_poper AS INT64) > COALESCE(fv.normal_periods_anzbp, 12)
               THEN LPAD(CAST(COALESCE(fv.normal_periods_anzbp, 12) AS STRING), 3, '0')
             ELSE dvp.posting_period_poper END
      ) = tb.posting_period_poper
      AND (
        (COALESCE(fv.year_dependent_xjabh, '') = 'X'
          AND SAFE_CAST(tb.year_bdatj AS INT64) + tb.year_shift_reljr = SAFE_CAST(dvp.fiscal_year_gjahr AS INT64))
        OR (COALESCE(fv.year_dependent_xjabh, '') != 'X' AND tb.year_bdatj IN ('0000', ''))
      )
  ),
  period_calendar_bounds AS (
    SELECT
      client_mandt, fiscal_year_variant_periv, fiscal_year_gjahr, posting_period_poper,
      normal_periods_anzbp, has_t009b_match,
      SAFE.DATE(resolved_cal_year, resolved_cal_month, 1) AS default_period_start_date,
      CASE
        WHEN posting_period_poper = '000' THEN SAFE.DATE(resolved_cal_year, resolved_cal_month, 1)
        ELSE COALESCE(
          SAFE.DATE(resolved_cal_year, resolved_cal_month, raw_cal_day),
          LAST_DAY(SAFE.DATE(resolved_cal_year, resolved_cal_month, 1))
        )
      END AS calculated_period_end_date,
      calendar_source_last_updated_at
    FROM resolved_period_calendar_raw
    WHERE rn = 1
  ),
  period_calendar AS (
    SELECT
      pcb.client_mandt, pcb.fiscal_year_variant_periv, pcb.fiscal_year_gjahr, pcb.posting_period_poper,
      CASE
        WHEN SAFE_CAST(pcb.posting_period_poper AS INT64) <= 0 THEN 1
        ELSE LEAST(4, GREATEST(1, CAST(CEIL(SAFE_DIVIDE(LEAST(SAFE_CAST(pcb.posting_period_poper AS INT64), pcb.normal_periods_anzbp) * 4.0, pcb.normal_periods_anzbp)) AS INT64)))
      END AS fiscal_quarter,
      CASE
        WHEN prev_pcb.calculated_period_end_date IS NOT NULL
          AND DATE_ADD(prev_pcb.calculated_period_end_date, INTERVAL 1 DAY) <= pcb.calculated_period_end_date
          THEN DATE_ADD(prev_pcb.calculated_period_end_date, INTERVAL 1 DAY)
        ELSE pcb.default_period_start_date
      END AS period_start_date,
      pcb.calculated_period_end_date AS period_end_date, pcb.calendar_source_last_updated_at
    FROM period_calendar_bounds AS pcb
    LEFT JOIN period_calendar_bounds AS prev_pcb
      ON pcb.client_mandt = prev_pcb.client_mandt AND pcb.fiscal_year_variant_periv = prev_pcb.fiscal_year_variant_periv
      AND pcb.has_t009b_match = TRUE AND prev_pcb.has_t009b_match = TRUE
      AND (
        (SAFE_CAST(pcb.posting_period_poper AS INT64) BETWEEN 2 AND pcb.normal_periods_anzbp
          AND pcb.fiscal_year_gjahr = prev_pcb.fiscal_year_gjahr
          AND prev_pcb.posting_period_poper = LPAD(CAST(SAFE_CAST(pcb.posting_period_poper AS INT64) - 1 AS STRING), 3, '0'))
        OR (pcb.posting_period_poper IN ('000', '001')
          AND prev_pcb.fiscal_year_gjahr = LPAD(CAST(SAFE_CAST(pcb.fiscal_year_gjahr AS INT64) - 1 AS STRING), 4, '0')
          AND prev_pcb.posting_period_poper = LPAD(CAST(pcb.normal_periods_anzbp AS STRING), 3, '0'))
      )
  ),
  period_currency_pairs AS (
    SELECT DISTINCT
      cb.client_mandt, cb.fiscal_year_variant_periv, cb.fiscal_year_gjahr, cb.posting_period_poper,
      cb.local_currency_hwaer, tc.target_currency, pc.fiscal_quarter, pc.period_start_date,
      pc.period_end_date, pc.calendar_source_last_updated_at
    FROM source_period_currency_keys AS cb
    INNER JOIN period_calendar AS pc
      ON cb.client_mandt = pc.client_mandt AND cb.fiscal_year_variant_periv = pc.fiscal_year_variant_periv
      AND cb.fiscal_year_gjahr = pc.fiscal_year_gjahr AND cb.posting_period_poper = pc.posting_period_poper
    CROSS JOIN target_currencies AS tc
  ),
  fx_candidates AS (
    SELECT
      pcp.client_mandt, pcp.fiscal_year_variant_periv, pcp.fiscal_year_gjahr, pcp.posting_period_poper,
      pcp.local_currency_hwaer, pcp.target_currency, pcp.fiscal_quarter, pcp.period_start_date,
      pcp.period_end_date, pcp.calendar_source_last_updated_at,
      SAFE_CAST(ROUND(fx.exchange_rate_ukurs, 9) AS NUMERIC) AS exchange_rate_ukurs, fx.conv_date,
      IFNULL(fx.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')) AS fx_source_last_updated_at,
      ROW_NUMBER() OVER (
        PARTITION BY pcp.client_mandt, pcp.fiscal_year_variant_periv, pcp.fiscal_year_gjahr, pcp.posting_period_poper, pcp.local_currency_hwaer, pcp.target_currency
        ORDER BY fx.conv_date DESC
      ) AS rn_closing
    FROM period_currency_pairs AS pcp
    LEFT JOIN ${ctx.ref(moduleConfig.sources.sapCurrencyConversion.datasetId, "exchange_rates")} AS fx
      ON pcp.client_mandt = fx.client_mandt AND fx.exchange_rate_type_kurst = '${exchangeRateType}'
      AND pcp.local_currency_hwaer = fx.from_currency_fcurr AND pcp.target_currency = fx.to_currency_tcurr
      AND fx.conv_date <= pcp.period_end_date AND pcp.local_currency_hwaer != pcp.target_currency
  ),
  period_exchange_rates AS (
    SELECT
      client_mandt, fiscal_year_variant_periv, fiscal_year_gjahr, posting_period_poper,
      local_currency_hwaer, target_currency,
      MAX(fiscal_quarter) AS fiscal_quarter, MAX(period_start_date) AS period_start_date, MAX(period_end_date) AS period_end_date,
      CASE WHEN local_currency_hwaer = target_currency THEN CAST(1 AS NUMERIC)
           ELSE MAX(CASE WHEN rn_closing = 1 THEN exchange_rate_ukurs END) END AS period_end_exchange_rate_ukurs,
      CASE WHEN local_currency_hwaer = target_currency THEN CAST(1 AS NUMERIC)
           ELSE COALESCE(
             SAFE_CAST(ROUND(AVG(CASE WHEN conv_date >= period_start_date THEN exchange_rate_ukurs END), 9) AS NUMERIC),
             MAX(CASE WHEN rn_closing = 1 THEN exchange_rate_ukurs END)
           ) END AS average_exchange_rate_ukurs,
      CASE WHEN local_currency_hwaer = target_currency THEN CAST(1 AS NUMERIC)
           ELSE COALESCE(
             MAX(CASE WHEN conv_date >= period_start_date THEN exchange_rate_ukurs END),
             MAX(CASE WHEN rn_closing = 1 THEN exchange_rate_ukurs END)
           ) END AS max_exchange_rate_ukurs,
      MAX(GREATEST(calendar_source_last_updated_at, fx_source_last_updated_at)) AS fx_cal_source_last_updated_at
    FROM fx_candidates
    GROUP BY client_mandt, fiscal_year_variant_periv, fiscal_year_gjahr, posting_period_poper, local_currency_hwaer, target_currency
  )`;
}

function buildFsvContraEvaluationCtes(ctx, moduleConfig, options = {}) {
  const targetPart = options.partitionByTargetCurrency === true ? ", cb.target_currency" : "";
  return `fsv_raw_leaves AS (
    SELECT
      client_mandt, TRIM(chart_of_accounts_ktopl) AS chart_of_accounts_ktopl,
      financial_statement_version_versn, leaf_financial_statement_item_ergsl,
      ${alpha.normalizeAlpha10("gl_account_number_saknr")} AS gl_account_number_saknr,
      effective_balance_side, MAX(COALESCE(group_balance_indicator_xverd, '')) AS group_balance_indicator_xverd
    FROM ${ctx.ref(moduleConfig.sources.sapFinancialStatementStructureVersions.datasetId, "financial_statement_version_hierarchy_flattened")}
    WHERE is_leaf_node = TRUE
    GROUP BY
      client_mandt, TRIM(chart_of_accounts_ktopl), financial_statement_version_versn,
      leaf_financial_statement_item_ergsl, ${alpha.normalizeAlpha10("gl_account_number_saknr")}, effective_balance_side
  ),
  fsv_account_contra_signatures AS (
    SELECT
      client_mandt,
      chart_of_accounts_ktopl,
      financial_statement_version_versn,
      gl_account_number_saknr,
      CONCAT(
        'S:',
        COALESCE(STRING_AGG(CASE WHEN effective_balance_side = 'S' THEN leaf_financial_statement_item_ergsl END, ',' ORDER BY leaf_financial_statement_item_ergsl), ''),
        '|H:',
        COALESCE(STRING_AGG(CASE WHEN effective_balance_side = 'H' THEN leaf_financial_statement_item_ergsl END, ',' ORDER BY leaf_financial_statement_item_ergsl), '')
      ) AS contra_group_key
    FROM fsv_raw_leaves
    WHERE effective_balance_side IN ('S', 'H')
    GROUP BY client_mandt, chart_of_accounts_ktopl, financial_statement_version_versn, gl_account_number_saknr
  ),
  fsv_leaf_assignments AS (
    SELECT
      r.client_mandt, r.chart_of_accounts_ktopl, r.financial_statement_version_versn,
      r.leaf_financial_statement_item_ergsl, r.gl_account_number_saknr,
      r.effective_balance_side, r.group_balance_indicator_xverd,
      MAX(CASE WHEN r.effective_balance_side IN ('S', 'H') THEN r.group_balance_indicator_xverd ELSE '' END) OVER (
        PARTITION BY r.client_mandt, r.chart_of_accounts_ktopl, r.financial_statement_version_versn, r.gl_account_number_saknr
      ) AS account_xverd,
      COALESCE(cs.contra_group_key, r.leaf_financial_statement_item_ergsl) AS contra_group_key,
      ROW_NUMBER() OVER (
        PARTITION BY r.client_mandt, r.chart_of_accounts_ktopl, r.financial_statement_version_versn, COALESCE(cs.contra_group_key, r.leaf_financial_statement_item_ergsl), r.gl_account_number_saknr
        ORDER BY r.effective_balance_side ASC, r.leaf_financial_statement_item_ergsl ASC
      ) AS contra_group_account_rn
    FROM fsv_raw_leaves AS r
    LEFT JOIN fsv_account_contra_signatures AS cs
      ON r.client_mandt = cs.client_mandt AND r.chart_of_accounts_ktopl = cs.chart_of_accounts_ktopl
      AND r.financial_statement_version_versn = cs.financial_statement_version_versn
      AND r.gl_account_number_saknr = cs.gl_account_number_saknr
      AND r.effective_balance_side IN ('S', 'H')
  ),
  leaf_balance_evaluated AS (
    SELECT
      cb.*, la.financial_statement_version_versn, la.leaf_financial_statement_item_ergsl,
      la.effective_balance_side AS candidate_balance_side, la.account_xverd AS leaf_xverd,
      SUM(CASE WHEN la.contra_group_account_rn = 1 AND la.account_xverd = 'X' THEN cb.cumulative_amount_in_local_currency ELSE CAST(0 AS NUMERIC) END) OVER (
        PARTITION BY cb.client_mandt, cb.company_code_bukrs, cb.chart_of_accounts_ktopl, la.financial_statement_version_versn, cb.ledger_rldnr, cb.fiscal_year_gjahr, cb.posting_period_poper${targetPart}, la.contra_group_key
      ) AS ergsl_group_cumulative_balance
    FROM cumulative_balances AS cb
    INNER JOIN fsv_leaf_assignments AS la
      ON cb.client_mandt = la.client_mandt AND cb.chart_of_accounts_ktopl = la.chart_of_accounts_ktopl
      AND cb.gl_account_number_saknr = la.gl_account_number_saknr
  ),
  active_leaf_balances AS (
    SELECT lbe.*
    FROM leaf_balance_evaluated AS lbe
    WHERE lbe.candidate_balance_side IN (
      'B',
      CASE
        WHEN (CASE WHEN lbe.leaf_xverd = 'X' THEN lbe.ergsl_group_cumulative_balance ELSE lbe.company_account_cumulative_balance END) < 0 THEN 'H'
        ELSE 'S'
      END
    )
  )`;
}

module.exports = {
  VALID_ECC_GL_MODES,
  validateEccGlMode,
  buildCompanyAndFsvVariantsCtes,
  buildActivePeriodsCtes,
  buildCalendarAndExchangeRatesCtes,
  buildFsvContraEvaluationCtes,
};

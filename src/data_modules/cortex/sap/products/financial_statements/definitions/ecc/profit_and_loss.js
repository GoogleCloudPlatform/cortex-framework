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

const moduleConfig = config.product[moduleContext.moduleId];
const materializationType = tableConfig.materializationType || "table";
const alpha = require("includes/alpha.js");
const fi_reporting = require("includes/fi_reporting_helper.js");
const publish_config = require("includes/publish_config.js");
const publisher = require("includes/publisher.js");
const sql_helper = require("includes/sql_helper.js");

const uniqueKeys = [
  "client_mandt",
  "company_code_bukrs",
  "chart_of_accounts_ktopl",
  "financial_statement_version_versn",
  "language_key_spras",
  "ledger_rldnr",
  "hierarchy_node",
  "leaf_financial_statement_item_ergsl",
  "gl_account_number_saknr",
  "cost_center_kostl",
  "profit_center_prctr",
  "business_area_gsber",
  "fiscal_year_gjahr",
  "posting_period_poper",
  "target_currency"
];

const publishConfig = publish_config.getPublishConfig(
  materializationType,
  tableConfig,
  moduleConfig,
  uniqueKeys
);

const filters = tableConfig.filters || {};
const eccGlMode = fi_reporting.validateEccGlMode(filters.ecc_gl_mode);
const exchangeRateType = sql_helper.escapeSqlStringLiteral(filters.exchange_rate_type ?? "M");
const rawLedgers =
  Array.isArray(filters.ledgers) && filters.ledgers.length > 0 ? filters.ledgers : ["0L", "00"];
const ledgersSql = sql_helper.formatFilterArray(rawLedgers);
const rawTargetCurrencies =
  Array.isArray(filters.target_currencies) && filters.target_currencies.length > 0
    ? filters.target_currencies
    : ["USD", "EUR"];
const targetCurrenciesCteSql = rawTargetCurrencies
  .map((c) => `SELECT '${sql_helper.escapeSqlStringLiteral(c)}' AS target_currency`)
  .join("\n    UNION ALL\n    ");

const periodSpecs = Array.from({ length: 16 }, (_, idx) => {
  const p2 = String(idx + 1).padStart(2, "0");
  const p3 = String(idx + 1).padStart(3, "0");
  return {
    period: p3,
    col: `total_transactions_in_period_in_local_currency_hsl${p2}`
  };
});

const unpivotStructElementsSql = periodSpecs
  .map(
    (s) =>
      `STRUCT('${s.period}' AS posting_period_poper, COALESCE(${s.col}, CAST(0 AS NUMERIC)) AS amount_in_local_currency)`
  )
  .join(",\n        ");

publisher
  .publish(moduleContext.moduleId + "_" + tableConfig.tableName, publishConfig)
  .query(
    (ctx) => `
WITH
  target_currencies AS (
    ${targetCurrenciesCteSql}
  ),

  ${fi_reporting.buildCompanyAndFsvVariantsCtes(ctx, moduleConfig)},

  pnl_gl_accounts AS (
    SELECT
      client_mandt,
      TRIM(chart_of_accounts_ktopl) AS chart_of_accounts_ktopl,
      ${alpha.normalizeAlpha10("gl_account_number_saknr")} AS gl_account_number_saknr,
      MAX(COALESCE(TRIM(pl_statement_account_type_gvtyp), '')) AS pl_statement_account_type_gvtyp,
      'P' AS gl_account_type,
      MAX(IFNULL(source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00'))) AS source_last_updated_at
    FROM ${ctx.ref(moduleConfig.sources.sapGeneralLedgerAccounts.datasetId, "general_ledger_accounts")}
    WHERE COALESCE(TRIM(balance_sheet_account_xbilk), '') = ''
    GROUP BY
      client_mandt,
      TRIM(chart_of_accounts_ktopl),
      ${alpha.normalizeAlpha10("gl_account_number_saknr")}
  ),

  faglflext_filtered AS (
    SELECT
      t.*
    FROM ${ctx.ref(moduleConfig.sources.sapGeneralLedgerItems.datasetId, "new_general_ledger_totals")} AS t
    WHERE COALESCE(TRIM(t.record_type_rrcty), '0') = '0'
      AND COALESCE(TRIM(t.version_rvers), '') IN ('', '000', '001')
      AND t.ledger_rldnr IN (${ledgersSql})
  ),

  new_gl_companies AS (
    SELECT DISTINCT
      client_rclnt AS client_mandt,
      company_code_rbukrs AS company_code_bukrs,
      fiscal_year_ryear AS fiscal_year_gjahr
    FROM faglflext_filtered
  ),

  classic_gl_rows AS (
    SELECT
      bkpf.client_mandt,
      bkpf.company_code_bukrs,
      COALESCE(NULLIF(TRIM(bkpf.ledger_rldnr), ''), '00') AS ledger_rldnr,
      bkpf.fiscal_year_gjahr,
      LPAD(TRIM(bkpf.posting_period_monat), 3, '0') AS posting_period_poper,
      ${alpha.normalizeAlpha10("bseg.gl_account_hkont")} AS gl_account_number_saknr,
      COALESCE(TRIM(bseg.cost_center_kostl), '') AS cost_center_kostl,
      COALESCE(TRIM(bseg.profit_center_prctr), '') AS profit_center_prctr,
      COALESCE(TRIM(bseg.business_area_gsber), '') AS business_area_gsber,
      CASE
        WHEN bseg.debit_credit_indicator_shkzg = 'S' THEN COALESCE(bseg.amount_in_local_currency_dmbtr, CAST(0 AS NUMERIC))
        WHEN bseg.debit_credit_indicator_shkzg = 'H' THEN -COALESCE(bseg.amount_in_local_currency_dmbtr, CAST(0 AS NUMERIC))
        ELSE CAST(0 AS NUMERIC)
      END AS amount_in_local_currency,
      GREATEST(
        IFNULL(bkpf.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')),
        IFNULL(bseg.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00'))
      ) AS source_last_updated_at
    FROM ${ctx.ref(moduleConfig.sources.sapAccountingDocuments.datasetId, "accounting_documents_header")} AS bkpf
    INNER JOIN ${ctx.ref(moduleConfig.sources.sapAccountingDocuments.datasetId, "accounting_documents_item")} AS bseg
      ON bkpf.client_mandt = bseg.client_mandt
      AND bkpf.company_code_bukrs = bseg.company_code_bukrs
      AND bkpf.document_number_belnr = bseg.document_number_belnr
      AND bkpf.fiscal_year_gjahr = bseg.fiscal_year_gjahr
    WHERE COALESCE(TRIM(bkpf.document_status_bstat), '') = ''
      AND COALESCE(NULLIF(TRIM(bkpf.ledger_rldnr), ''), '00') IN (${ledgersSql})
      AND LPAD(TRIM(bkpf.posting_period_monat), 3, '0') != '000'
  ),

  unpivoted_gl_rows AS (
    SELECT
      client_rclnt AS client_mandt,
      company_code_rbukrs AS company_code_bukrs,
      ledger_rldnr,
      fiscal_year_ryear AS fiscal_year_gjahr,
      unpivoted.posting_period_poper,
      ${alpha.normalizeAlpha10("account_number_racct")} AS gl_account_number_saknr,
      COALESCE(TRIM(cost_center_rcntr), '') AS cost_center_kostl,
      COALESCE(TRIM(profit_center_prctr), '') AS profit_center_prctr,
      COALESCE(TRIM(business_area_rbusa), '') AS business_area_gsber,
      unpivoted.amount_in_local_currency,
      source_last_updated_at
    FROM faglflext_filtered
    CROSS JOIN UNNEST([
      ${unpivotStructElementsSql}
    ]) AS unpivoted
    WHERE '${eccGlMode}' IN ('auto', 'new_gl', 'faglflext')
    UNION ALL
    SELECT
      c.*
    FROM classic_gl_rows AS c
    LEFT JOIN new_gl_companies AS ngc
      ON c.client_mandt = ngc.client_mandt
      AND c.company_code_bukrs = ngc.company_code_bukrs
      AND c.fiscal_year_gjahr = ngc.fiscal_year_gjahr
    WHERE '${eccGlMode}' IN ('classic_gl', 'glt0', 'bseg')
      OR ('${eccGlMode}' = 'auto' AND ngc.company_code_bukrs IS NULL)
  ),

  gl_period_totals AS (
    SELECT
      u.client_mandt,
      u.company_code_bukrs,
      cm.chart_of_accounts_ktopl,
      cm.company_text_butxt,
      cm.fiscal_year_variant_periv,
      cm.local_currency_hwaer,
      u.ledger_rldnr,
      u.fiscal_year_gjahr,
      u.posting_period_poper,
      u.gl_account_number_saknr,
      pga.pl_statement_account_type_gvtyp,
      pga.gl_account_type,
      u.cost_center_kostl,
      u.profit_center_prctr,
      u.business_area_gsber,
      SUM(u.amount_in_local_currency) AS period_net_amount_in_local_currency,
      MAX(
        GREATEST(
          IFNULL(u.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')),
          cm.source_last_updated_at,
          pga.source_last_updated_at
        )
      ) AS gl_source_last_updated_at
    FROM unpivoted_gl_rows AS u
    INNER JOIN company_master AS cm
      ON u.client_mandt = cm.client_mandt
      AND u.company_code_bukrs = cm.company_code_bukrs
    INNER JOIN pnl_gl_accounts AS pga
      ON u.client_mandt = pga.client_mandt
      AND cm.chart_of_accounts_ktopl = pga.chart_of_accounts_ktopl
      AND u.gl_account_number_saknr = pga.gl_account_number_saknr
    GROUP BY
      u.client_mandt,
      u.company_code_bukrs,
      cm.chart_of_accounts_ktopl,
      cm.company_text_butxt,
      cm.fiscal_year_variant_periv,
      cm.local_currency_hwaer,
      u.ledger_rldnr,
      u.fiscal_year_gjahr,
      u.posting_period_poper,
      u.gl_account_number_saknr,
      pga.pl_statement_account_type_gvtyp,
      pga.gl_account_type,
      u.cost_center_kostl,
      u.profit_center_prctr,
      u.business_area_gsber
    HAVING SUM(ABS(u.amount_in_local_currency)) > 0
  ),

  ${fi_reporting.buildActivePeriodsCtes(1)},

  active_accounts AS (
    SELECT
      client_mandt,
      company_code_bukrs,
      chart_of_accounts_ktopl,
      company_text_butxt,
      fiscal_year_variant_periv,
      local_currency_hwaer,
      ledger_rldnr,
      fiscal_year_gjahr,
      gl_account_number_saknr,
      MAX(pl_statement_account_type_gvtyp) AS pl_statement_account_type_gvtyp,
      MAX(gl_account_type) AS gl_account_type,
      cost_center_kostl,
      profit_center_prctr,
      business_area_gsber,
      MAX(gl_source_last_updated_at) AS account_source_last_updated_at
    FROM gl_period_totals
    GROUP BY
      client_mandt,
      company_code_bukrs,
      chart_of_accounts_ktopl,
      company_text_butxt,
      fiscal_year_variant_periv,
      local_currency_hwaer,
      ledger_rldnr,
      fiscal_year_gjahr,
      gl_account_number_saknr,
      cost_center_kostl,
      profit_center_prctr,
      business_area_gsber
  ),

  cumulative_balances_raw AS (
    SELECT
      aa.client_mandt,
      aa.company_code_bukrs,
      aa.chart_of_accounts_ktopl,
      aa.company_text_butxt,
      aa.fiscal_year_variant_periv,
      aa.local_currency_hwaer,
      aa.ledger_rldnr,
      aa.fiscal_year_gjahr,
      ap.posting_period_poper,
      aa.gl_account_number_saknr,
      aa.pl_statement_account_type_gvtyp,
      aa.gl_account_type,
      aa.cost_center_kostl,
      aa.profit_center_prctr,
      aa.business_area_gsber,
      COALESCE(gpt.period_net_amount_in_local_currency, CAST(0 AS NUMERIC)) AS period_net_amount_in_local_currency,
      SUM(COALESCE(gpt.period_net_amount_in_local_currency, CAST(0 AS NUMERIC))) OVER (
        PARTITION BY
          aa.client_mandt,
          aa.company_code_bukrs,
          aa.ledger_rldnr,
          aa.cost_center_kostl,
          aa.profit_center_prctr,
          aa.business_area_gsber,
          aa.gl_account_number_saknr,
          aa.fiscal_year_gjahr
        ORDER BY ap.posting_period_poper ASC
        ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
      ) AS cumulative_amount_in_local_currency,
      COALESCE(gpt.gl_source_last_updated_at, aa.account_source_last_updated_at) AS gl_source_last_updated_at
    FROM active_accounts AS aa
    INNER JOIN active_periods AS ap
      ON aa.client_mandt = ap.client_mandt
      AND aa.company_code_bukrs = ap.company_code_bukrs
      AND aa.ledger_rldnr = ap.ledger_rldnr
      AND aa.fiscal_year_gjahr = ap.fiscal_year_gjahr
    LEFT JOIN gl_period_totals AS gpt
      ON aa.client_mandt = gpt.client_mandt
      AND aa.company_code_bukrs = gpt.company_code_bukrs
      AND aa.ledger_rldnr = gpt.ledger_rldnr
      AND aa.fiscal_year_gjahr = gpt.fiscal_year_gjahr
      AND ap.posting_period_poper = gpt.posting_period_poper
      AND aa.gl_account_number_saknr = gpt.gl_account_number_saknr
      AND aa.cost_center_kostl = gpt.cost_center_kostl
      AND aa.profit_center_prctr = gpt.profit_center_prctr
      AND aa.business_area_gsber = gpt.business_area_gsber
  ),

  ${fi_reporting.buildCalendarAndExchangeRatesCtes(ctx, moduleConfig, "cumulative_balances_raw", exchangeRateType)},

  cumulative_balances AS (
    SELECT
      cbr.*,
      per.target_currency,
      per.fiscal_quarter,
      per.period_start_date,
      per.period_end_date,
      per.period_end_exchange_rate_ukurs,
      per.average_exchange_rate_ukurs,
      per.max_exchange_rate_ukurs,
      per.fx_cal_source_last_updated_at,
      ROUND(cbr.period_net_amount_in_local_currency * CAST(per.average_exchange_rate_ukurs AS NUMERIC), 2) AS period_net_amount_in_target_currency,
      CASE
        WHEN SUM(CASE WHEN per.average_exchange_rate_ukurs IS NULL THEN 1 ELSE 0 END) OVER (
          PARTITION BY
            cbr.client_mandt,
            cbr.company_code_bukrs,
            cbr.ledger_rldnr,
            cbr.cost_center_kostl,
            cbr.profit_center_prctr,
            cbr.business_area_gsber,
            cbr.gl_account_number_saknr,
            cbr.fiscal_year_gjahr,
            per.target_currency
          ORDER BY cbr.posting_period_poper ASC
          ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
        ) > 0
          THEN CAST(NULL AS NUMERIC)
        ELSE SUM(ROUND(cbr.period_net_amount_in_local_currency * CAST(per.average_exchange_rate_ukurs AS NUMERIC), 2)) OVER (
          PARTITION BY
            cbr.client_mandt,
            cbr.company_code_bukrs,
            cbr.ledger_rldnr,
            cbr.cost_center_kostl,
            cbr.profit_center_prctr,
            cbr.business_area_gsber,
            cbr.gl_account_number_saknr,
            cbr.fiscal_year_gjahr,
            per.target_currency
          ORDER BY cbr.posting_period_poper ASC
          ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
        )
      END AS cumulative_amount_in_target_currency,
      SUM(cbr.cumulative_amount_in_local_currency) OVER (
        PARTITION BY
          cbr.client_mandt,
          cbr.company_code_bukrs,
          cbr.ledger_rldnr,
          cbr.fiscal_year_gjahr,
          cbr.posting_period_poper,
          cbr.gl_account_number_saknr,
          per.target_currency
      ) AS company_account_cumulative_balance
    FROM cumulative_balances_raw AS cbr
    INNER JOIN period_exchange_rates AS per
      ON cbr.client_mandt = per.client_mandt
      AND cbr.fiscal_year_variant_periv = per.fiscal_year_variant_periv
      AND cbr.fiscal_year_gjahr = per.fiscal_year_gjahr
      AND cbr.posting_period_poper = per.posting_period_poper
      AND cbr.local_currency_hwaer = per.local_currency_hwaer
    WHERE cbr.posting_period_poper != '000'
  ),

  ${fi_reporting.buildFsvContraEvaluationCtes(ctx, moduleConfig, { partitionByTargetCurrency: true })}

SELECT
  alb.client_mandt AS client_mandt,
  alb.company_code_bukrs AS company_code_bukrs,
  alb.chart_of_accounts_ktopl AS chart_of_accounts_ktopl,
  fsv.financial_statement_version_versn AS financial_statement_version_versn,
  fsv.language_key_spras AS language_key_spras,
  alb.ledger_rldnr AS ledger_rldnr,
  fsv.hierarchy_node AS hierarchy_node,
  fsv.leaf_financial_statement_item_ergsl AS leaf_financial_statement_item_ergsl,
  alb.gl_account_number_saknr AS gl_account_number_saknr,
  alb.cost_center_kostl AS cost_center_kostl,
  alb.profit_center_prctr AS profit_center_prctr,
  alb.business_area_gsber AS business_area_gsber,
  alb.fiscal_year_gjahr AS fiscal_year_gjahr,
  alb.posting_period_poper AS posting_period_poper,
  alb.target_currency AS target_currency,
  alb.company_text_butxt AS company_text_butxt,
  alb.fiscal_year_variant_periv AS fiscal_year_variant_periv,
  fsv.parent_node AS parent_node,
  fsv.hierarchy_name_text AS hierarchy_name_text,
  fsv.hierarchy_node_text AS hierarchy_node_text,
  fsv.parent_node_text AS parent_node_text,
  fsv.gl_account_text AS gl_account_text,
  alb.pl_statement_account_type_gvtyp AS pl_statement_account_type_gvtyp,
  alb.gl_account_type AS gl_account_type,
  fsv.level AS level,
  fsv.hierarchy_level_stufe AS hierarchy_level_stufe,
  fsv.is_leaf_node AS is_leaf_node,
  fsv.node_type_nodetype AS node_type_nodetype,
  fsv.effective_balance_side AS effective_balance_side,
  fsv.group_balance_indicator_xverd AS group_balance_indicator_xverd,
  fsv.change_sign_indicator_sign AS change_sign_indicator_sign,
  COALESCE(fsv.cumulative_sign_multiplier, 1) AS cumulative_sign_multiplier,
  CONCAT(alb.fiscal_year_gjahr, alb.posting_period_poper) AS fiscal_year_period,
  alb.fiscal_quarter AS fiscal_quarter,
  alb.period_start_date AS period_start_date,
  alb.period_end_date AS period_end_date,
  alb.local_currency_hwaer AS local_currency_hwaer,
  '${exchangeRateType}' AS exchange_rate_type_kurst,
  alb.period_end_exchange_rate_ukurs AS period_end_exchange_rate_ukurs,
  alb.average_exchange_rate_ukurs AS average_exchange_rate_ukurs,
  alb.max_exchange_rate_ukurs AS max_exchange_rate_ukurs,
  alb.period_net_amount_in_local_currency AS period_net_amount_in_local_currency,
  alb.cumulative_amount_in_local_currency AS cumulative_amount_in_local_currency,
  alb.period_net_amount_in_local_currency * COALESCE(fsv.cumulative_sign_multiplier, 1) AS display_period_net_amount_in_local_currency,
  alb.cumulative_amount_in_local_currency * COALESCE(fsv.cumulative_sign_multiplier, 1) AS display_cumulative_amount_in_local_currency,
  alb.period_net_amount_in_target_currency AS period_net_amount_in_target_currency,
  alb.cumulative_amount_in_target_currency AS cumulative_amount_in_target_currency,
  alb.period_net_amount_in_target_currency * COALESCE(fsv.cumulative_sign_multiplier, 1) AS display_period_net_amount_in_target_currency,
  alb.cumulative_amount_in_target_currency * COALESCE(fsv.cumulative_sign_multiplier, 1) AS display_cumulative_amount_in_target_currency,
  ROUND(alb.period_net_amount_in_local_currency * alb.period_end_exchange_rate_ukurs, 2) AS period_net_amount_in_target_currency_at_closing_rate,
  ROUND(alb.cumulative_amount_in_local_currency * alb.period_end_exchange_rate_ukurs, 2) AS cumulative_amount_in_target_currency_at_closing_rate,
  ROUND(alb.period_net_amount_in_local_currency * alb.max_exchange_rate_ukurs, 2) AS period_net_amount_in_target_currency_at_max_rate,
  ROUND(alb.cumulative_amount_in_local_currency * alb.max_exchange_rate_ukurs, 2) AS cumulative_amount_in_target_currency_at_max_rate,
  GREATEST(
    alb.gl_source_last_updated_at,
    IFNULL(fsv.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')),
    alb.fx_cal_source_last_updated_at
  ) AS source_last_updated_at,
  CURRENT_TIMESTAMP() AS bq_loaded_at
FROM active_leaf_balances AS alb
INNER JOIN ${ctx.ref(moduleConfig.sources.sapFinancialStatementStructureVersions.datasetId, "financial_statement_version_hierarchy_flattened")} AS fsv
  ON alb.client_mandt = fsv.client_mandt
  AND alb.chart_of_accounts_ktopl = TRIM(fsv.chart_of_accounts_ktopl)
  AND alb.financial_statement_version_versn = fsv.financial_statement_version_versn
  AND alb.leaf_financial_statement_item_ergsl = fsv.leaf_financial_statement_item_ergsl
  AND alb.gl_account_number_saknr = ${alpha.normalizeAlpha10("fsv.gl_account_number_saknr")}
  AND alb.candidate_balance_side = fsv.effective_balance_side
`
  );

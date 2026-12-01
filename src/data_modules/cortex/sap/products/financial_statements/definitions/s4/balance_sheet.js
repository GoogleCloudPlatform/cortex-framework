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
const rawBsAccountTypes =
  Array.isArray(filters.bs_gl_account_types) && filters.bs_gl_account_types.length > 0
    ? filters.bs_gl_account_types
    : ["X", "C"];
const bsGlAccountTypesSql = sql_helper.formatFilterArray(rawBsAccountTypes);
const exchangeRateType = sql_helper.escapeSqlStringLiteral(filters.exchange_rate_type ?? "M");
const includeCarryForwardPeriod000 = filters.include_carry_forward_period_000 === true;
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

publisher
  .publish(moduleContext.moduleId + "_" + tableConfig.tableName, publishConfig)
  .query(
    (ctx) => `
WITH
  target_currencies AS (
    ${targetCurrenciesCteSql}
  ),

  ${fi_reporting.buildCompanyAndFsvVariantsCtes(ctx, moduleConfig)},

  bs_gl_accounts AS (
    SELECT
      client_mandt,
      TRIM(chart_of_accounts_ktopl) AS chart_of_accounts_ktopl,
      ${alpha.normalizeAlpha10("gl_account_number_saknr")} AS gl_account_number_saknr,
      MAX(COALESCE(TRIM(balance_sheet_account_xbilk), '')) AS balance_sheet_account_xbilk,
      MAX(IFNULL(source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00'))) AS source_last_updated_at
    FROM ${ctx.ref(moduleConfig.sources.sapGeneralLedgerAccounts.datasetId, "general_ledger_accounts")}
    GROUP BY
      client_mandt,
      TRIM(chart_of_accounts_ktopl),
      ${alpha.normalizeAlpha10("gl_account_number_saknr")}
  ),

  gl_period_totals AS (
    SELECT
      acdoca.client_rclnt AS client_mandt,
      acdoca.company_code_rbukrs AS company_code_bukrs,
      COALESCE(NULLIF(TRIM(acdoca.chart_of_accounts_ktopl), ''), cm.chart_of_accounts_ktopl) AS chart_of_accounts_ktopl,
      cm.company_text_butxt,
      COALESCE(NULLIF(TRIM(acdoca.fiscal_year_variant_periv), ''), cm.fiscal_year_variant_periv) AS fiscal_year_variant_periv,
      COALESCE(NULLIF(TRIM(acdoca.company_code_currency_rhcur), ''), cm.local_currency_hwaer) AS local_currency_hwaer,
      acdoca.ledger_in_general_ledger_accounting_rldnr AS ledger_rldnr,
      acdoca.fiscal_year_gjahr AS fiscal_year_gjahr,
      LPAD(TRIM(acdoca.posting_period_poper), 3, '0') AS posting_period_poper,
      ${alpha.normalizeAlpha10("acdoca.account_number_racct")} AS gl_account_number_saknr,
      COALESCE(TRIM(acdoca.business_area_rbusa), '') AS business_area_gsber,
      SUM(COALESCE(acdoca.amount_in_company_code_currency_hsl, CAST(0 AS NUMERIC))) AS period_net_amount_in_local_currency,
      MAX(
        GREATEST(
          IFNULL(acdoca.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')),
          cm.source_last_updated_at,
          IFNULL(bsa.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00'))
        )
      ) AS gl_source_last_updated_at
    FROM ${ctx.ref(moduleConfig.sources.sapUniversalJournal.datasetId, "universal_journal_entry_line_items")} AS acdoca
    INNER JOIN company_master AS cm
      ON acdoca.client_rclnt = cm.client_mandt
      AND acdoca.company_code_rbukrs = cm.company_code_bukrs
    LEFT JOIN bs_gl_accounts AS bsa
      ON acdoca.client_rclnt = bsa.client_mandt
      AND COALESCE(NULLIF(TRIM(acdoca.chart_of_accounts_ktopl), ''), cm.chart_of_accounts_ktopl) = bsa.chart_of_accounts_ktopl
      AND ${alpha.normalizeAlpha10("acdoca.account_number_racct")} = bsa.gl_account_number_saknr
    WHERE acdoca.ledger_in_general_ledger_accounting_rldnr IN (${ledgersSql})
      AND COALESCE(TRIM(acdoca.document_status_bstat), '') IN ('', 'C', 'J')
      AND (
        TRIM(COALESCE(acdoca.type_of_a_general_ledger_account_glaccount_type, '')) IN (${bsGlAccountTypesSql})
        OR (
          TRIM(COALESCE(acdoca.type_of_a_general_ledger_account_glaccount_type, '')) = ''
          AND COALESCE(bsa.balance_sheet_account_xbilk, '') = 'X'
        )
      )
    GROUP BY
      acdoca.client_rclnt,
      acdoca.company_code_rbukrs,
      COALESCE(NULLIF(TRIM(acdoca.chart_of_accounts_ktopl), ''), cm.chart_of_accounts_ktopl),
      cm.company_text_butxt,
      COALESCE(NULLIF(TRIM(acdoca.fiscal_year_variant_periv), ''), cm.fiscal_year_variant_periv),
      COALESCE(NULLIF(TRIM(acdoca.company_code_currency_rhcur), ''), cm.local_currency_hwaer),
      acdoca.ledger_in_general_ledger_accounting_rldnr,
      acdoca.fiscal_year_gjahr,
      LPAD(TRIM(acdoca.posting_period_poper), 3, '0'),
      ${alpha.normalizeAlpha10("acdoca.account_number_racct")},
      COALESCE(TRIM(acdoca.business_area_rbusa), '')
    HAVING SUM(ABS(COALESCE(acdoca.amount_in_company_code_currency_hsl, CAST(0 AS NUMERIC)))) > 0
  ),

  ${fi_reporting.buildActivePeriodsCtes(0)},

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
      aa.business_area_gsber,
      COALESCE(gpt.period_net_amount_in_local_currency, CAST(0 AS NUMERIC)) AS period_net_amount_in_local_currency,
      SUM(COALESCE(gpt.period_net_amount_in_local_currency, CAST(0 AS NUMERIC))) OVER (
        PARTITION BY
          aa.client_mandt,
          aa.company_code_bukrs,
          aa.ledger_rldnr,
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
      AND aa.business_area_gsber = gpt.business_area_gsber
  ),

  cumulative_balances AS (
    SELECT
      cbr.*,
      SUM(cbr.cumulative_amount_in_local_currency) OVER (
        PARTITION BY
          cbr.client_mandt,
          cbr.company_code_bukrs,
          cbr.ledger_rldnr,
          cbr.fiscal_year_gjahr,
          cbr.posting_period_poper,
          cbr.gl_account_number_saknr
      ) AS company_account_cumulative_balance
    FROM cumulative_balances_raw AS cbr
    WHERE ${includeCarryForwardPeriod000 ? "TRUE" : "cbr.posting_period_poper != '000'"}
  ),

  ${fi_reporting.buildFsvContraEvaluationCtes(ctx, moduleConfig)},

  ${fi_reporting.buildCalendarAndExchangeRatesCtes(ctx, moduleConfig, "cumulative_balances", exchangeRateType)}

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
  alb.business_area_gsber AS business_area_gsber,
  alb.fiscal_year_gjahr AS fiscal_year_gjahr,
  alb.posting_period_poper AS posting_period_poper,
  per.target_currency AS target_currency,
  alb.company_text_butxt AS company_text_butxt,
  alb.fiscal_year_variant_periv AS fiscal_year_variant_periv,
  fsv.parent_node AS parent_node,
  fsv.hierarchy_name_text AS hierarchy_name_text,
  fsv.hierarchy_node_text AS hierarchy_node_text,
  fsv.parent_node_text AS parent_node_text,
  fsv.gl_account_text AS gl_account_text,
  fsv.level AS level,
  fsv.hierarchy_level_stufe AS hierarchy_level_stufe,
  fsv.is_leaf_node AS is_leaf_node,
  fsv.node_type_nodetype AS node_type_nodetype,
  fsv.effective_balance_side AS effective_balance_side,
  fsv.group_balance_indicator_xverd AS group_balance_indicator_xverd,
  fsv.change_sign_indicator_sign AS change_sign_indicator_sign,
  COALESCE(fsv.cumulative_sign_multiplier, 1) AS cumulative_sign_multiplier,
  CONCAT(alb.fiscal_year_gjahr, alb.posting_period_poper) AS fiscal_year_period,
  per.fiscal_quarter AS fiscal_quarter,
  per.period_start_date AS period_start_date,
  per.period_end_date AS period_end_date,
  alb.local_currency_hwaer AS local_currency_hwaer,
  '${exchangeRateType}' AS exchange_rate_type_kurst,
  per.period_end_exchange_rate_ukurs AS period_end_exchange_rate_ukurs,
  per.average_exchange_rate_ukurs AS average_exchange_rate_ukurs,
  per.max_exchange_rate_ukurs AS max_exchange_rate_ukurs,
  alb.period_net_amount_in_local_currency AS period_net_amount_in_local_currency,
  alb.cumulative_amount_in_local_currency AS cumulative_amount_in_local_currency,
  alb.period_net_amount_in_local_currency * COALESCE(fsv.cumulative_sign_multiplier, 1) AS display_period_net_amount_in_local_currency,
  alb.cumulative_amount_in_local_currency * COALESCE(fsv.cumulative_sign_multiplier, 1) AS display_cumulative_amount_in_local_currency,
  ROUND(alb.period_net_amount_in_local_currency * CAST(per.period_end_exchange_rate_ukurs AS NUMERIC), 2) AS period_net_amount_in_target_currency,
  ROUND(alb.cumulative_amount_in_local_currency * CAST(per.period_end_exchange_rate_ukurs AS NUMERIC), 2) AS cumulative_amount_in_target_currency,
  ROUND(alb.period_net_amount_in_local_currency * CAST(per.period_end_exchange_rate_ukurs AS NUMERIC), 2) * COALESCE(fsv.cumulative_sign_multiplier, 1) AS display_period_net_amount_in_target_currency,
  ROUND(alb.cumulative_amount_in_local_currency * CAST(per.period_end_exchange_rate_ukurs AS NUMERIC), 2) * COALESCE(fsv.cumulative_sign_multiplier, 1) AS display_cumulative_amount_in_target_currency,
  ROUND(alb.cumulative_amount_in_local_currency * CAST(per.average_exchange_rate_ukurs AS NUMERIC), 2) AS cumulative_amount_in_target_currency_at_avg_rate,
  ROUND(alb.cumulative_amount_in_local_currency * CAST(per.max_exchange_rate_ukurs AS NUMERIC), 2) AS cumulative_amount_in_target_currency_at_max_rate,
  GREATEST(
    alb.gl_source_last_updated_at,
    IFNULL(fsv.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')),
    per.fx_cal_source_last_updated_at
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
INNER JOIN period_exchange_rates AS per
  ON alb.client_mandt = per.client_mandt
  AND alb.fiscal_year_variant_periv = per.fiscal_year_variant_periv
  AND alb.fiscal_year_gjahr = per.fiscal_year_gjahr
  AND alb.posting_period_poper = per.posting_period_poper
  AND alb.local_currency_hwaer = per.local_currency_hwaer
`
  );

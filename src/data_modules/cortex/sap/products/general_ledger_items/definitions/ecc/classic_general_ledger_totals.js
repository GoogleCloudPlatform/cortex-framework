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
const materializationType = tableConfig.materializationType || "incremental";
const currency = require("includes/currency.js");
const incremental = require("includes/incremental.js");
const publish_config = require("includes/publish_config.js");
const publisher = require("includes/publisher.js");
const sql_helper = require("includes/sql_helper.js");

const publishConfig = publish_config.getPublishConfig(
  materializationType,
  tableConfig,
  moduleConfig,
  [
    "client_rclnt",
    "ledger_rldnr",
    "record_type_rrcty",
    "version_rvers",
    "company_code_bukrs",
    "fiscal_year_ryear",
    "account_number_racct",
    "business_area_rbusa",
    "transaction_currency_rtcur",
    "debit_credit_indicator_drcrk",
    "period_rpmax"
  ]
);

publisher.publish(moduleContext.moduleId + "_" + tableConfig.tableName, publishConfig).query((ctx) => `
WITH currency_decimal AS (
  ${currency.currencyDecimalShift(ctx.ref(moduleConfig.sources.sapModule.datasetId, "tcurx"))}
)

SELECT
  glt0.rclnt AS client_rclnt,
  glt0.rldnr AS ledger_rldnr,
  glt0.rrcty AS record_type_rrcty,
  glt0.rvers AS version_rvers,
  glt0.bukrs AS company_code_bukrs,
  glt0.ryear AS fiscal_year_ryear,
  glt0.racct AS account_number_racct,
  glt0.rbusa AS business_area_rbusa,
  glt0.rtcur AS transaction_currency_rtcur,
  glt0.drcrk AS debit_credit_indicator_drcrk,
  glt0.rpmax AS period_rpmax,
  ${currency.amountWithDecimalShift("glt0.tslvt", "currency_decimal_rtcur")} AS balance_carried_forward_in_transaction_currency_tslvt,
  ${currency.amountWithDecimalShift("glt0.tsl01", "currency_decimal_rtcur")} AS total_transactions_in_period_in_transaction_currency_tsl01,
  ${currency.amountWithDecimalShift("glt0.tsl02", "currency_decimal_rtcur")} AS total_transactions_in_period_in_transaction_currency_tsl02,
  ${currency.amountWithDecimalShift("glt0.tsl03", "currency_decimal_rtcur")} AS total_transactions_in_period_in_transaction_currency_tsl03,
  ${currency.amountWithDecimalShift("glt0.tsl04", "currency_decimal_rtcur")} AS total_transactions_in_period_in_transaction_currency_tsl04,
  ${currency.amountWithDecimalShift("glt0.tsl05", "currency_decimal_rtcur")} AS total_transactions_in_period_in_transaction_currency_tsl05,
  ${currency.amountWithDecimalShift("glt0.tsl06", "currency_decimal_rtcur")} AS total_transactions_in_period_in_transaction_currency_tsl06,
  ${currency.amountWithDecimalShift("glt0.tsl07", "currency_decimal_rtcur")} AS total_transactions_in_period_in_transaction_currency_tsl07,
  ${currency.amountWithDecimalShift("glt0.tsl08", "currency_decimal_rtcur")} AS total_transactions_in_period_in_transaction_currency_tsl08,
  ${currency.amountWithDecimalShift("glt0.tsl09", "currency_decimal_rtcur")} AS total_transactions_in_period_in_transaction_currency_tsl09,
  ${currency.amountWithDecimalShift("glt0.tsl10", "currency_decimal_rtcur")} AS total_transactions_in_period_in_transaction_currency_tsl10,
  ${currency.amountWithDecimalShift("glt0.tsl11", "currency_decimal_rtcur")} AS total_transactions_in_period_in_transaction_currency_tsl11,
  ${currency.amountWithDecimalShift("glt0.tsl12", "currency_decimal_rtcur")} AS total_transactions_in_period_in_transaction_currency_tsl12,
  ${currency.amountWithDecimalShift("glt0.tsl13", "currency_decimal_rtcur")} AS total_transactions_in_period_in_transaction_currency_tsl13,
  ${currency.amountWithDecimalShift("glt0.tsl14", "currency_decimal_rtcur")} AS total_transactions_in_period_in_transaction_currency_tsl14,
  ${currency.amountWithDecimalShift("glt0.tsl15", "currency_decimal_rtcur")} AS total_transactions_in_period_in_transaction_currency_tsl15,
  ${currency.amountWithDecimalShift("glt0.tsl16", "currency_decimal_rtcur")} AS total_transactions_in_period_in_transaction_currency_tsl16,
  ${currency.amountWithDecimalShift("glt0.hslvt", "currency_decimal_t001")} AS balance_carried_forward_in_local_currency_hslvt,
  ${currency.amountWithDecimalShift("glt0.hsl01", "currency_decimal_t001")} AS total_transactions_in_period_in_local_currency_hsl01,
  ${currency.amountWithDecimalShift("glt0.hsl02", "currency_decimal_t001")} AS total_transactions_in_period_in_local_currency_hsl02,
  ${currency.amountWithDecimalShift("glt0.hsl03", "currency_decimal_t001")} AS total_transactions_in_period_in_local_currency_hsl03,
  ${currency.amountWithDecimalShift("glt0.hsl04", "currency_decimal_t001")} AS total_transactions_in_period_in_local_currency_hsl04,
  ${currency.amountWithDecimalShift("glt0.hsl05", "currency_decimal_t001")} AS total_transactions_in_period_in_local_currency_hsl05,
  ${currency.amountWithDecimalShift("glt0.hsl06", "currency_decimal_t001")} AS total_transactions_in_period_in_local_currency_hsl06,
  ${currency.amountWithDecimalShift("glt0.hsl07", "currency_decimal_t001")} AS total_transactions_in_period_in_local_currency_hsl07,
  ${currency.amountWithDecimalShift("glt0.hsl08", "currency_decimal_t001")} AS total_transactions_in_period_in_local_currency_hsl08,
  ${currency.amountWithDecimalShift("glt0.hsl09", "currency_decimal_t001")} AS total_transactions_in_period_in_local_currency_hsl09,
  ${currency.amountWithDecimalShift("glt0.hsl10", "currency_decimal_t001")} AS total_transactions_in_period_in_local_currency_hsl10,
  ${currency.amountWithDecimalShift("glt0.hsl11", "currency_decimal_t001")} AS total_transactions_in_period_in_local_currency_hsl11,
  ${currency.amountWithDecimalShift("glt0.hsl12", "currency_decimal_t001")} AS total_transactions_in_period_in_local_currency_hsl12,
  ${currency.amountWithDecimalShift("glt0.hsl13", "currency_decimal_t001")} AS total_transactions_in_period_in_local_currency_hsl13,
  ${currency.amountWithDecimalShift("glt0.hsl14", "currency_decimal_t001")} AS total_transactions_in_period_in_local_currency_hsl14,
  ${currency.amountWithDecimalShift("glt0.hsl15", "currency_decimal_t001")} AS total_transactions_in_period_in_local_currency_hsl15,
  ${currency.amountWithDecimalShift("glt0.hsl16", "currency_decimal_t001")} AS total_transactions_in_period_in_local_currency_hsl16,
  glt0.cspred AS distribution_key_currency_cspred,
  glt0.kslvt AS balance_carried_forward_in_group_currency_kslvt,
  glt0.ksl01 AS total_transactions_in_period_in_group_currency_ksl01,
  glt0.ksl02 AS total_transactions_in_period_in_group_currency_ksl02,
  glt0.ksl03 AS total_transactions_in_period_in_group_currency_ksl03,
  glt0.ksl04 AS total_transactions_in_period_in_group_currency_ksl04,
  glt0.ksl05 AS total_transactions_in_period_in_group_currency_ksl05,
  glt0.ksl06 AS total_transactions_in_period_in_group_currency_ksl06,
  glt0.ksl07 AS total_transactions_in_period_in_group_currency_ksl07,
  glt0.ksl08 AS total_transactions_in_period_in_group_currency_ksl08,
  glt0.ksl09 AS total_transactions_in_period_in_group_currency_ksl09,
  glt0.ksl10 AS total_transactions_in_period_in_group_currency_ksl10,
  glt0.ksl11 AS total_transactions_in_period_in_group_currency_ksl11,
  glt0.ksl12 AS total_transactions_in_period_in_group_currency_ksl12,
  glt0.ksl13 AS total_transactions_in_period_in_group_currency_ksl13,
  glt0.ksl14 AS total_transactions_in_period_in_group_currency_ksl14,
  glt0.ksl15 AS total_transactions_in_period_in_group_currency_ksl15,
  glt0.ksl16 AS total_transactions_in_period_in_group_currency_ksl16,
  IFNULL(
    glt0.recordstamp,
    TIMESTAMP('1900-01-01 00:00:00+00')
  ) AS source_last_updated_at,
  CURRENT_TIMESTAMP() AS bq_loaded_at
FROM
  ${ctx.ref(moduleConfig.sources.sapModule.datasetId, "glt0")} AS glt0
LEFT JOIN
  ${ctx.ref(moduleConfig.sources.sapModule.datasetId, "t001")} AS t001
  ON glt0.rclnt = t001.mandt
  AND glt0.bukrs = t001.bukrs
LEFT JOIN
  currency_decimal AS currency_decimal_rtcur
  ON glt0.rtcur = currency_decimal_rtcur.currkey
LEFT JOIN
  currency_decimal AS currency_decimal_t001
  ON t001.waers = currency_decimal_t001.currkey
${sql_helper.buildDynamicWhere([
  incremental.getFilter(ctx, ["glt0"])
])}
`);

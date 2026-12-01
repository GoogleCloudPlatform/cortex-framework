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
    "fiscal_year_ryear",
    "object_number_for_table_group_objnr00",
    "object_number_for_table_group_objnr01",
    "object_number_for_table_group_objnr02",
    "object_number_for_table_group_objnr03",
    "object_number_for_table_group_objnr04",
    "object_number_for_table_group_objnr05",
    "object_number_for_table_group_objnr06",
    "object_number_for_table_group_objnr07",
    "object_number_for_table_group_objnr08",
    "debit_credit_indicator_drcrk",
    "period_rpmax"
  ]
);

publisher.publish(moduleContext.moduleId + "_" + tableConfig.tableName, publishConfig).query((ctx) => `
WITH currency_decimal AS (
  ${currency.currencyDecimalShift(ctx.ref(moduleConfig.sources.sapModule.datasetId, "tcurx"))}
)

SELECT
  faglflext.rclnt AS client_rclnt,
  faglflext.ryear AS fiscal_year_ryear,
  faglflext.objnr00 AS object_number_for_table_group_objnr00,
  faglflext.objnr01 AS object_number_for_table_group_objnr01,
  faglflext.objnr02 AS object_number_for_table_group_objnr02,
  faglflext.objnr03 AS object_number_for_table_group_objnr03,
  faglflext.objnr04 AS object_number_for_table_group_objnr04,
  faglflext.objnr05 AS object_number_for_table_group_objnr05,
  faglflext.objnr06 AS object_number_for_table_group_objnr06,
  faglflext.objnr07 AS object_number_for_table_group_objnr07,
  faglflext.objnr08 AS object_number_for_table_group_objnr08,
  faglflext.drcrk AS debit_credit_indicator_drcrk,
  faglflext.rpmax AS period_rpmax,
  faglflext.activ AS transaction_activ,
  faglflext.rmvct AS transaction_type_rmvct,
  faglflext.rtcur AS transaction_currency_rtcur,
  faglflext.runit AS base_unit_of_measure_runit,
  faglflext.awtyp AS reference_procedure_awtyp,
  faglflext.rldnr AS ledger_rldnr,
  faglflext.rrcty AS record_type_rrcty,
  faglflext.rvers AS version_rvers,
  faglflext.logsys AS logical_system_logsys,
  faglflext.racct AS account_number_racct,
  faglflext.cost_elem AS cost_element_cost_elem,
  faglflext.rbukrs AS company_code_rbukrs,
  faglflext.rcntr AS cost_center_rcntr,
  faglflext.prctr AS profit_center_prctr,
  faglflext.rfarea AS functional_area_rfarea,
  faglflext.rbusa AS business_area_rbusa,
  faglflext.kokrs AS controlling_area_kokrs,
  faglflext.segment AS segment_segment,
  faglflext.scntr AS sender_cost_center_scntr,
  faglflext.pprctr AS partner_profit_ctr_pprctr,
  faglflext.sfarea AS partner_func_area_sfarea,
  faglflext.sbusa AS trading_part_ba_sbusa,
  faglflext.rassc AS trading_partner_rassc,
  faglflext.psegment AS partner_segment_psegment,
  ${currency.amountWithDecimalShift("faglflext.tslvt", "currency_decimal_rtcur")} AS balance_carried_forward_in_transaction_currency_tslvt,
  ${currency.amountWithDecimalShift("faglflext.tsl01", "currency_decimal_rtcur")} AS total_transactions_in_period_in_transaction_currency_tsl01,
  ${currency.amountWithDecimalShift("faglflext.tsl02", "currency_decimal_rtcur")} AS total_transactions_in_period_in_transaction_currency_tsl02,
  ${currency.amountWithDecimalShift("faglflext.tsl03", "currency_decimal_rtcur")} AS total_transactions_in_period_in_transaction_currency_tsl03,
  ${currency.amountWithDecimalShift("faglflext.tsl04", "currency_decimal_rtcur")} AS total_transactions_in_period_in_transaction_currency_tsl04,
  ${currency.amountWithDecimalShift("faglflext.tsl05", "currency_decimal_rtcur")} AS total_transactions_in_period_in_transaction_currency_tsl05,
  ${currency.amountWithDecimalShift("faglflext.tsl06", "currency_decimal_rtcur")} AS total_transactions_in_period_in_transaction_currency_tsl06,
  ${currency.amountWithDecimalShift("faglflext.tsl07", "currency_decimal_rtcur")} AS total_transactions_in_period_in_transaction_currency_tsl07,
  ${currency.amountWithDecimalShift("faglflext.tsl08", "currency_decimal_rtcur")} AS total_transactions_in_period_in_transaction_currency_tsl08,
  ${currency.amountWithDecimalShift("faglflext.tsl09", "currency_decimal_rtcur")} AS total_transactions_in_period_in_transaction_currency_tsl09,
  ${currency.amountWithDecimalShift("faglflext.tsl10", "currency_decimal_rtcur")} AS total_transactions_in_period_in_transaction_currency_tsl10,
  ${currency.amountWithDecimalShift("faglflext.tsl11", "currency_decimal_rtcur")} AS total_transactions_in_period_in_transaction_currency_tsl11,
  ${currency.amountWithDecimalShift("faglflext.tsl12", "currency_decimal_rtcur")} AS total_transactions_in_period_in_transaction_currency_tsl12,
  ${currency.amountWithDecimalShift("faglflext.tsl13", "currency_decimal_rtcur")} AS total_transactions_in_period_in_transaction_currency_tsl13,
  ${currency.amountWithDecimalShift("faglflext.tsl14", "currency_decimal_rtcur")} AS total_transactions_in_period_in_transaction_currency_tsl14,
  ${currency.amountWithDecimalShift("faglflext.tsl15", "currency_decimal_rtcur")} AS total_transactions_in_period_in_transaction_currency_tsl15,
  ${currency.amountWithDecimalShift("faglflext.tsl16", "currency_decimal_rtcur")} AS total_transactions_in_period_in_transaction_currency_tsl16,
  ${currency.amountWithDecimalShift("faglflext.hslvt", "currency_decimal_t001")} AS balance_carried_forward_in_local_currency_hslvt,
  ${currency.amountWithDecimalShift("faglflext.hsl01", "currency_decimal_t001")} AS total_transactions_in_period_in_local_currency_hsl01,
  ${currency.amountWithDecimalShift("faglflext.hsl02", "currency_decimal_t001")} AS total_transactions_in_period_in_local_currency_hsl02,
  ${currency.amountWithDecimalShift("faglflext.hsl03", "currency_decimal_t001")} AS total_transactions_in_period_in_local_currency_hsl03,
  ${currency.amountWithDecimalShift("faglflext.hsl04", "currency_decimal_t001")} AS total_transactions_in_period_in_local_currency_hsl04,
  ${currency.amountWithDecimalShift("faglflext.hsl05", "currency_decimal_t001")} AS total_transactions_in_period_in_local_currency_hsl05,
  ${currency.amountWithDecimalShift("faglflext.hsl06", "currency_decimal_t001")} AS total_transactions_in_period_in_local_currency_hsl06,
  ${currency.amountWithDecimalShift("faglflext.hsl07", "currency_decimal_t001")} AS total_transactions_in_period_in_local_currency_hsl07,
  ${currency.amountWithDecimalShift("faglflext.hsl08", "currency_decimal_t001")} AS total_transactions_in_period_in_local_currency_hsl08,
  ${currency.amountWithDecimalShift("faglflext.hsl09", "currency_decimal_t001")} AS total_transactions_in_period_in_local_currency_hsl09,
  ${currency.amountWithDecimalShift("faglflext.hsl10", "currency_decimal_t001")} AS total_transactions_in_period_in_local_currency_hsl10,
  ${currency.amountWithDecimalShift("faglflext.hsl11", "currency_decimal_t001")} AS total_transactions_in_period_in_local_currency_hsl11,
  ${currency.amountWithDecimalShift("faglflext.hsl12", "currency_decimal_t001")} AS total_transactions_in_period_in_local_currency_hsl12,
  ${currency.amountWithDecimalShift("faglflext.hsl13", "currency_decimal_t001")} AS total_transactions_in_period_in_local_currency_hsl13,
  ${currency.amountWithDecimalShift("faglflext.hsl14", "currency_decimal_t001")} AS total_transactions_in_period_in_local_currency_hsl14,
  ${currency.amountWithDecimalShift("faglflext.hsl15", "currency_decimal_t001")} AS total_transactions_in_period_in_local_currency_hsl15,
  ${currency.amountWithDecimalShift("faglflext.hsl16", "currency_decimal_t001")} AS total_transactions_in_period_in_local_currency_hsl16,
  faglflext.kslvt AS balance_carried_forward_in_group_currency_kslvt,
  faglflext.ksl01 AS total_transactions_in_period_in_group_currency_ksl01,
  faglflext.ksl02 AS total_transactions_in_period_in_group_currency_ksl02,
  faglflext.ksl03 AS total_transactions_in_period_in_group_currency_ksl03,
  faglflext.ksl04 AS total_transactions_in_period_in_group_currency_ksl04,
  faglflext.ksl05 AS total_transactions_in_period_in_group_currency_ksl05,
  faglflext.ksl06 AS total_transactions_in_period_in_group_currency_ksl06,
  faglflext.ksl07 AS total_transactions_in_period_in_group_currency_ksl07,
  faglflext.ksl08 AS total_transactions_in_period_in_group_currency_ksl08,
  faglflext.ksl09 AS total_transactions_in_period_in_group_currency_ksl09,
  faglflext.ksl10 AS total_transactions_in_period_in_group_currency_ksl10,
  faglflext.ksl11 AS total_transactions_in_period_in_group_currency_ksl11,
  faglflext.ksl12 AS total_transactions_in_period_in_group_currency_ksl12,
  faglflext.ksl13 AS total_transactions_in_period_in_group_currency_ksl13,
  faglflext.ksl14 AS total_transactions_in_period_in_group_currency_ksl14,
  faglflext.ksl15 AS total_transactions_in_period_in_group_currency_ksl15,
  faglflext.ksl16 AS total_transactions_in_period_in_group_currency_ksl16,
  faglflext.oslvt AS balance_carried_forward_in_fourth_currency_oslvt,
  faglflext.osl01 AS total_transactions_in_period_in_fourth_currency_osl01,
  faglflext.osl02 AS total_transactions_in_period_in_fourth_currency_osl02,
  faglflext.osl03 AS total_transactions_in_period_in_fourth_currency_osl03,
  faglflext.osl04 AS total_transactions_in_period_in_fourth_currency_osl04,
  faglflext.osl05 AS total_transactions_in_period_in_fourth_currency_osl05,
  faglflext.osl06 AS total_transactions_in_period_in_fourth_currency_osl06,
  faglflext.osl07 AS total_transactions_in_period_in_fourth_currency_osl07,
  faglflext.osl08 AS total_transactions_in_period_in_fourth_currency_osl08,
  faglflext.osl09 AS total_transactions_in_period_in_fourth_currency_osl09,
  faglflext.osl10 AS total_transactions_in_period_in_fourth_currency_osl10,
  faglflext.osl11 AS total_transactions_in_period_in_fourth_currency_osl11,
  faglflext.osl12 AS total_transactions_in_period_in_fourth_currency_osl12,
  faglflext.osl13 AS total_transactions_in_period_in_fourth_currency_osl13,
  faglflext.osl14 AS total_transactions_in_period_in_fourth_currency_osl14,
  faglflext.osl15 AS total_transactions_in_period_in_fourth_currency_osl15,
  faglflext.osl16 AS total_transactions_in_period_in_fourth_currency_osl16,
  faglflext.mslvt AS quantity_carried_forward_mslvt,
  faglflext.msl01 AS total_quantities_in_period_msl01,
  faglflext.msl02 AS total_quantities_in_period_msl02,
  faglflext.msl03 AS total_quantities_in_period_msl03,
  faglflext.msl04 AS total_quantities_in_period_msl04,
  faglflext.msl05 AS total_quantities_in_period_msl05,
  faglflext.msl06 AS total_quantities_in_period_msl06,
  faglflext.msl07 AS total_quantities_in_period_msl07,
  faglflext.msl08 AS total_quantities_in_period_msl08,
  faglflext.msl09 AS total_quantities_in_period_msl09,
  faglflext.msl10 AS total_quantities_in_period_msl10,
  faglflext.msl11 AS total_quantities_in_period_msl11,
  faglflext.msl12 AS total_quantities_in_period_msl12,
  faglflext.msl13 AS total_quantities_in_period_msl13,
  faglflext.msl14 AS total_quantities_in_period_msl14,
  faglflext.msl15 AS total_quantities_in_period_msl15,
  faglflext.msl16 AS total_quantities_in_period_msl16,
  faglflext.timestamp AS timestamp_timestamp,
  IFNULL(
    faglflext.recordstamp,
    TIMESTAMP('1900-01-01 00:00:00+00')
  ) AS source_last_updated_at,
  CURRENT_TIMESTAMP() AS bq_loaded_at
FROM
  ${ctx.ref(moduleConfig.sources.sapModule.datasetId, "faglflext")} AS faglflext
LEFT JOIN
  ${ctx.ref(moduleConfig.sources.sapModule.datasetId, "t001")} AS t001
  ON faglflext.rclnt = t001.mandt
  AND faglflext.rbukrs = t001.bukrs
LEFT JOIN
  currency_decimal AS currency_decimal_rtcur
  ON faglflext.rtcur = currency_decimal_rtcur.currkey
LEFT JOIN
  currency_decimal AS currency_decimal_t001
  ON t001.waers = currency_decimal_t001.currkey
${sql_helper.buildDynamicWhere([
  incremental.getFilter(ctx, ["faglflext"])
])}
`);

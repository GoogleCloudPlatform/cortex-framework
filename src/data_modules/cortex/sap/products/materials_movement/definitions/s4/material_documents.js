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
const date = require("includes/date.js");
const incremental = require("includes/incremental.js");
const sql_helper = require("includes/sql_helper.js");
const publish_config = require("includes/publish_config.js");
const publisher = require("includes/publisher.js");

const publishConfig = publish_config.getPublishConfig(
  materializationType,
  tableConfig,
  moduleConfig,
  [
    "client_mandt",
    "split_guid_part_1_key1",
    "split_guid_part_2_key2",
    "split_guid_part_3_key3",
    "split_guid_part_4_key4",
    "split_guid_part_5_key5",
    "split_guid_part_6_key6"
  ]
);

publisher.publish(moduleContext.moduleId + "_" + tableConfig.tableName, publishConfig).query(
  (ctx) => `
WITH date_dimension AS (
  ${date.getDateDimension()}
),
currency_decimal AS (
  ${currency.currencyDecimalShift(ctx.ref(moduleConfig.sources.sapModule.datasetId, "tcurx"))}
)
SELECT
  matdoc.mandt AS client_mandt,
  matdoc.key1 AS split_guid_part_1_key1,
  matdoc.key2 AS split_guid_part_2_key2,
  matdoc.key3 AS split_guid_part_3_key3,
  matdoc.key4 AS split_guid_part_4_key4,
  matdoc.key5 AS split_guid_part_5_key5,
  matdoc.key6 AS split_guid_part_6_key6,
  matdoc.mblnr AS document_number_mblnr,
  matdoc.mjahr AS document_year_mjahr,
  matdoc.zeile AS document_item_zeile,
  matdoc.matnr AS material_number_matnr,
  matdoc.charg AS batch_number_charg,
  matdoc.werks AS plant_werks,
  matdoc.lgort AS storage_location_lgort,
  matdoc.bwart AS movement_type_bwart,
  matdoc.insmk AS stock_type_insmk,
  matdoc.shkzg AS debit_credit_indicator_shkzg,
  matdoc.menge AS quantity_menge,
  matdoc.meins AS base_unit_of_measure_meins,
  matdoc.waers AS currency_key_waers,
  ${currency.amountWithDecimalShift("matdoc.dmbtr", "currency_decimal")} AS amount_in_local_currency_dmbtr,
  matdoc.ebeln AS purchase_order_number_ebeln,
  matdoc.lifnr AS vendors_account_number_lifnr,
  matdoc.kdauf AS sales_order_number_kdauf,
  matdoc.kunnr AS account_number_of_customer_kunnr,
  matdoc.ummat AS receiving_issuing_material_ummat,
  matdoc.umcha AS receiving_issuing_batch_umcha,
  matdoc.ebelp AS item_number_of_purchasing_document_ebelp,
  matdoc.lfbnr AS document_number_of_a_reference_document_lfbnr,
  matdoc.lfpos AS item_of_a_reference_document_lfpos,
  matdoc.aufnr AS order_number_aufnr,
  matdoc.bukrs AS company_code_bukrs,
  matdoc.umwrk AS receiving_plant_umwrk,
  matdoc.umlgo AS receiving_issuing_storage_location_umlgo,
  matdoc.lgnum AS warehouse_number_lgnum,
  matdoc.bwlvs AS movement_type_for_warehouse_management_bwlvs,
  matdoc.xblvs AS indicator_posting_in_warehouse_management_system_xblvs,
  matdoc.bestq AS stock_category_in_the_warehouse_management_system_bestq,
  matdoc.sobkz AS special_stock_indicator_sobkz,
  matdoc.kzbew AS movement_indicator_kzbew,
  matdoc.grund AS reason_for_movement_grund,
  matdoc.weunb AS goods_receipt_non_valuated_weunb,
  matdoc.lgtyp AS storage_type_lgtyp,
  matdoc.equnr AS equipment_number_equnr,
  matdoc.gsber AS business_area_gsber,
  matdoc.kostl AS cost_center_kostl,
  matdoc.prctr AS profit_center_prctr,
  matdoc.ps_psp_pnr AS work_breakdown_structure_element_ps_psp_pnr,
  matdoc.sakto AS gl_account_number_sakto,
  matdoc.shkum AS debit_credit_indicator_in_revaluation_shkum,
  matdoc.bwtar AS valuation_type_bwtar,
  matdoc.kzzug AS receipt_indicator_kzzug,
  IFNULL(matdoc.record_type, '') AS material_document_record_type,
  matdoc.matbf AS stock_material_matbf,
  matdoc.lgort_sid AS storage_location_stock_identifier_lgort_sid,
  matdoc.charg_sid AS batch_stock_identifier_charg_sid,
  matdoc.lifnr_sid AS supplier_for_special_stock_lifnr_sid,
  matdoc.kunnr_sid AS customer_for_special_stock_kunnr_sid,
  matdoc.mat_kdauf AS valuated_sales_order_stock_sales_order_mat_kdauf,
  matdoc.mat_kdpos AS valuated_sales_order_stock_sales_order_item_mat_kdpos,
  matdoc.bstaus_sg AS stock_characteristics_bstaus_sg,
  matdoc.bsttyp_sg AS stock_category_bsttyp_sg,
  matdoc.lbbsa_sid AS stock_type_stock_identifier_lbbsa_sid,
  matdoc.stock_qty AS stock_quantity_stock_qty,
  ${currency.amountWithDecimalShift("matdoc.dmbtr_stock", "currency_decimal")} AS amount_in_local_currency_with_sign_of_stock_quantity_dmbtr_stock,
  matdoc.budat AS posting_date_budat,
  dimensional_date_budat.cal_year AS year_of_posting_date_budat,
  dimensional_date_budat.cal_month AS month_of_posting_date_budat,
  dimensional_date_budat.cal_quarter AS quarter_of_posting_date_budat,
  dimensional_date_budat.cal_week AS week_of_posting_date_budat,
  IFNULL(
    matdoc.recordstamp,
    TIMESTAMP('1900-01-01 00:00:00+00')
  ) AS source_last_updated_at,
  CURRENT_TIMESTAMP() AS bq_loaded_at
FROM
  ${ctx.ref(moduleConfig.sources.sapModule.datasetId, "matdoc")} AS matdoc
LEFT JOIN currency_decimal
  ON matdoc.waers = currency_decimal.currkey
LEFT JOIN date_dimension AS dimensional_date_budat
  ON matdoc.budat = dimensional_date_budat.date
${sql_helper.buildDynamicWhere([
  incremental.getFilter(ctx, ["matdoc"])
])}
`
);

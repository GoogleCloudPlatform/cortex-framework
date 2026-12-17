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
const incremental = require("includes/incremental.js");
const publish_config = require("includes/publish_config.js");
const publisher = require("includes/publisher.js");
const sql_helper = require("includes/sql_helper.js");

const publishConfig = publish_config.getPublishConfig(
  materializationType,
  tableConfig,
  moduleConfig,
  [
    "client_mandt",
    "version_rvers",
    "language_key_langu"
  ]
);

publisher.publish(moduleContext.moduleId + "_" + tableConfig.tableName, publishConfig).query(
  (ctx) => `
SELECT
  tf200.mandt AS client_mandt,
  tf200.rvers AS version_rvers,
  COALESCE(tf201.langu, '') AS language_key_langu,
  tf201.txt AS version_description_txt,
  tf200.strvs AS structure_version_strvs,
  tf200.inpvs AS data_entry_version_inpvs,
  tf200.ctrvs AS translation_method_version_ctrvs,
  tf200.curvs AS exchange_rate_version_curvs,
  tf200.ldrvs AS ledger_version_ldrvs,
  tf200.fixvs AS fix_version_fixvs,
  tf200.taxvs AS tax_rate_version_taxvs,
  tf200.coivs AS consolidation_of_investments_version_coivs,
  tf200.invvs AS invest_version_invvs,
  tf200.equvs AS equity_change_version_equvs,
  tf200.gwavs AS goodwill_version_gwavs,
  tf200.hirvs AS hidden_reserves_version_hirvs,
  tf200.rhrvs AS hidden_reserves_reversal_version_rhrvs,
  tf200.assvs AS equity_holding_version_assvs,
  tf200.rclvs AS reclassification_version_rclvs,
  tf200.ipivs AS ipi_version_ipivs,
  tf200.atrvs AS attribute_version_atrvs,
  tf200.rrlvs AS report_rule_version_rrlvs,
  tf200.impvs AS fs_item_mapping_version_impvs,
  tf200.iatvs AS fs_item_attribute_version_iatvs,
  tf200.dbsvs AS base_version_dbsvs,
  tf200.bcfind AS carry_forward_version_bcfind,
  tf200.cpyrd AS copy_version_cpyrd,
  tf200.cpyce AS copy_consolidation_entries_version_cpyce,
  tf200.ovrrd AS overwrite_version_ovrrd,
  tf200.ovrce AS overwrite_consolidation_entries_version_ovrce,
  tf200.planvers AS plan_version_planvers,
  tf200.category_src AS source_category_category_src,
  tf200.rldnr_src AS source_ledger_rldnr_src,
  tf200.periv AS fiscal_year_variant_periv,
  tf200.ref_version AS reference_version_ref_version,
  tf200.ext_version_type AS external_version_type_ext_version_type,
  tf200.exec_mode AS execution_mode_exec_mode,
  tf200.group_curr AS version_group_currency_group_curr,
  tf200.rldnr_source AS source_ledger_rldnr_source,
  tf200.rldnr_cons AS consolidation_ledger_rldnr_cons,
  tf200.cuavs AS consolidation_unit_attributes_cuavs,
  fincs_ref_vers_r.group_curr AS reference_version_group_currency_group_curr,
  GREATEST(
    IFNULL(tf200.recordstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(tf201.recordstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(fincs_ref_vers_r.recordstamp, TIMESTAMP('1900-01-01 00:00:00+00'))
  ) AS source_last_updated_at,
  CURRENT_TIMESTAMP() AS bq_loaded_at
FROM
  ${ctx.ref(moduleConfig.sources.sapModule.datasetId, "tf200")} AS tf200
LEFT JOIN
  ${ctx.ref(moduleConfig.sources.sapModule.datasetId, "tf201")} AS tf201
  ON tf200.mandt = tf201.mandt
  AND tf200.rvers = tf201.rvers
LEFT JOIN
  ${ctx.ref(moduleConfig.sources.sapModule.datasetId, "fincs_ref_vers_r")} AS fincs_ref_vers_r
  ON tf200.mandt = fincs_ref_vers_r.mandt
  AND tf200.ref_version = fincs_ref_vers_r.version
  AND tf200.rvers = fincs_ref_vers_r.versionelement
${sql_helper.buildDynamicWhere([
  materializationType === "incremental"
    ? incremental.getFilter(ctx, ["tf200", "tf201", "fincs_ref_vers_r"])
    : "",
])}
`
).postOps((ctx) =>
  materializationType === "incremental" && ctx.incremental()
    ? [
        sql_helper.buildSentinelCleanupPostOp(
          ctx.self(),
          ["client_mandt", "version_rvers"],
          ["language_key_langu"]
        ),
      ]
    : []
);

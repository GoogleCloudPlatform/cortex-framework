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
    "company_code_bukrs",
    "asset_number_anln1",
    "asset_subnumber_anln2",
    "depreciation_area_afabe",
    "fiscal_year_gjahr"
  ]
);

publisher.publish(moduleContext.moduleId + "_" + tableConfig.tableName, publishConfig).query(
  (ctx) => `
${ctx.when(ctx.incremental(), `
WITH updated_assets AS (
  SELECT DISTINCT
    mandt, bukrs, anln1, anln2, afabe, gjahr
  FROM ${ctx.ref(moduleConfig.sources.sapModule.datasetId, "anlc")} AS anlc
  ${sql_helper.buildDynamicWhere([
    incremental.getFilter(ctx, ["anlc"])
  ])}
)
`)}
SELECT
  anlc.mandt AS client_mandt,
  anlc.bukrs AS company_code_bukrs,
  anlc.anln1 AS asset_number_anln1,
  anlc.anln2 AS asset_subnumber_anln2,
  anlc.afabe AS depreciation_area_afabe,
  anlc.gjahr AS fiscal_year_gjahr,
  IF(
    COUNTIF(
      COALESCE(NULLIF(TRIM(anlc.zujhr), ''), '0000') = '0000'
        AND COALESCE(NULLIF(TRIM(anlc.zucod), ''), '0000') = '0000'
    ) > 0,
    MAX(IF(
      COALESCE(NULLIF(TRIM(anlc.zujhr), ''), '0000') = '0000'
        AND COALESCE(NULLIF(TRIM(anlc.zucod), ''), '0000') = '0000',
      anlc.ndabj,
      NULL
    )),
    MAX(anlc.ndabj)
  ) AS expired_useful_life_ndabj,
  IF(
    COUNTIF(
      COALESCE(NULLIF(TRIM(anlc.zujhr), ''), '0000') = '0000'
        AND COALESCE(NULLIF(TRIM(anlc.zucod), ''), '0000') = '0000'
    ) > 0,
    MAX(IF(
      COALESCE(NULLIF(TRIM(anlc.zujhr), ''), '0000') = '0000'
        AND COALESCE(NULLIF(TRIM(anlc.zucod), ''), '0000') = '0000',
      anlc.ndabp,
      NULL
    )),
    MAX(anlc.ndabp)
  ) AS expired_ul_periods_ndabp,
  SUM(anlc.kansw) AS cum_acq_production_costs_kansw,
  SUM(anlc.knafa) AS cum_ordinary_depreciation_knafa,
  SUM(anlc.ksafa) AS cum_special_depreciation_ksafa,
  SUM(anlc.kaafa) AS cum_unplanned_depreciation_kaafa,
  MAX(IFNULL(anlc.recordstamp, TIMESTAMP('1900-01-01 00:00:00+00'))) AS source_last_updated_at,
  CURRENT_TIMESTAMP() AS bq_loaded_at
FROM ${ctx.ref(moduleConfig.sources.sapModule.datasetId, "anlc")} AS anlc
${ctx.when(ctx.incremental(), `
INNER JOIN updated_assets AS ua
  ON anlc.mandt = ua.mandt
  AND anlc.bukrs = ua.bukrs
  AND anlc.anln1 = ua.anln1
  AND anlc.anln2 = ua.anln2
  AND anlc.afabe = ua.afabe
  AND anlc.gjahr = ua.gjahr
`)}
GROUP BY
  anlc.mandt, anlc.bukrs, anlc.anln1, anlc.anln2, anlc.afabe, anlc.gjahr
`
);

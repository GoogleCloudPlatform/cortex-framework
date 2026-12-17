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

// Limitations:
// 1. Triangulation (via reference currency) is not supported.
// 2. Alternative exchange rate types (fallback) are not supported.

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
    "exchange_rate_type_kurst",
    "from_currency_fcurr",
    "to_currency_tcurr",
    "conv_date"
  ]
);

publisher.publish(moduleContext.moduleId + "_" + tableConfig.tableName, publishConfig).query(
  (ctx) => `
WITH
  TCURR_PARSED AS (
    SELECT
      tcurr.mandt,
      tcurr.kurst,
      tcurr.fcurr,
      tcurr.tcurr,
      IF(tcurr.ukurs < 0, SAFE_DIVIDE(1, ABS(tcurr.ukurs)), tcurr.ukurs) AS ukurs,
      SAFE.PARSE_DATE("%Y%m%d", CAST(99999999 - SAFE_CAST(NULLIF(TRIM(CAST(tcurr.gdatu AS STRING)), '') AS INT64) AS STRING)) AS start_date,
      tcurr.recordstamp
    FROM
      ${ctx.ref(moduleConfig.sources.sapModule.datasetId, "tcurr")} AS tcurr
  ),
  TCURR AS (
    SELECT
      tcurr.mandt,
      tcurr.kurst,
      tcurr.fcurr,
      tcurr.tcurr,
      tcurr.ukurs,
      tcurr.start_date,
      IF(
        LEAD(tcurr.start_date) OVER (
          PARTITION BY tcurr.mandt, tcurr.kurst, tcurr.fcurr, tcurr.tcurr
          ORDER BY tcurr.start_date ASC) IS NULL,
        DATE("9999-12-31"),
        DATE_SUB(
          LEAD(tcurr.start_date) OVER (
            PARTITION BY tcurr.mandt, tcurr.kurst, tcurr.fcurr, tcurr.tcurr
            ORDER BY tcurr.start_date ASC),
          INTERVAL 1 DAY)
      ) AS end_date,
      tcurr.recordstamp
    FROM
      TCURR_PARSED AS tcurr
    WHERE tcurr.start_date IS NOT NULL
  ),
  TCURF_PARSED AS (
    SELECT
      tcurf.mandt,
      tcurf.kurst,
      tcurf.fcurr,
      tcurf.tcurr,
      SAFE.PARSE_DATE("%Y%m%d", CAST(99999999 - SAFE_CAST(NULLIF(TRIM(CAST(tcurf.gdatu AS STRING)), '') AS INT64) AS STRING)) AS start_date,
      COALESCE(NULLIF(tcurf.ffact, 0), 1) AS ffact,
      COALESCE(NULLIF(tcurf.tfact, 0), 1) AS tfact,
      tcurf.recordstamp
    FROM
      ${ctx.ref(moduleConfig.sources.sapModule.datasetId, "tcurf")} AS tcurf
  ),
  TCURF AS (
    SELECT
      tcurf.mandt,
      tcurf.kurst,
      tcurf.fcurr,
      tcurf.tcurr,
      tcurf.start_date,
      IF(
        LEAD(tcurf.start_date) OVER (
          PARTITION BY tcurf.mandt, tcurf.kurst, tcurf.fcurr, tcurf.tcurr
          ORDER BY tcurf.start_date ASC) IS NULL,
        DATE("9999-12-31"),
        DATE_SUB(
          LEAD(tcurf.start_date) OVER (
            PARTITION BY tcurf.mandt, tcurf.kurst, tcurf.fcurr, tcurf.tcurr
            ORDER BY tcurf.start_date ASC),
          INTERVAL 1 DAY)
      ) AS end_date,
      tcurf.ffact,
      tcurf.tfact,
      tcurf.recordstamp
    FROM
      TCURF_PARSED AS tcurf
    WHERE tcurf.start_date IS NOT NULL
  ),
  CurrencyConversion AS (
    SELECT
      tcurr.mandt,
      tcurr.kurst,
      tcurr.fcurr,
      tcurr.tcurr,
      tcurr.ukurs * SAFE_DIVIDE(tcurf.tfact, tcurf.ffact) AS ukurs,
      GREATEST(tcurr.start_date, tcurf.start_date) AS start_date,
      LEAST(tcurr.end_date, tcurf.end_date) AS end_date,
      GREATEST(
        IFNULL(tcurr.recordstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
        IFNULL(tcurf.recordstamp, TIMESTAMP('1900-01-01 00:00:00+00'))
      ) AS recordstamp
    FROM
      TCURR AS tcurr
    INNER JOIN
      TCURF AS tcurf
      ON tcurr.mandt = tcurf.mandt
        AND tcurr.kurst = tcurf.kurst
        AND tcurr.fcurr = tcurf.fcurr
        AND tcurr.tcurr = tcurf.tcurr
    WHERE tcurr.start_date <= tcurf.end_date
      AND tcurr.end_date >= tcurf.start_date
    UNION ALL
    SELECT
      tcurr_src.mandt,
      tcurr_src.kurst,
      tcurr_src.fcurr,
      tcurr_src.fcurr AS tcurr,
      1 AS ukurs,
      DATE_SUB(CURRENT_DATE(), INTERVAL 10 YEAR) AS start_date,
      DATE("9999-12-31") AS end_date,
      MAX(tcurr_src.recordstamp) AS recordstamp
    FROM
      ${ctx.ref(moduleConfig.sources.sapModule.datasetId, "tcurr")} AS tcurr_src
    WHERE NOT EXISTS (
      -- Check if SAP already maintains this exact same-to-same pair
      SELECT 1 
      FROM ${ctx.ref(moduleConfig.sources.sapModule.datasetId, "tcurr")} AS existing
      WHERE existing.mandt = tcurr_src.mandt
        AND existing.kurst = tcurr_src.kurst
        AND existing.fcurr = tcurr_src.fcurr
        AND existing.tcurr = tcurr_src.fcurr
    )
    GROUP BY
      tcurr_src.mandt,
      tcurr_src.kurst,
      tcurr_src.fcurr
  )
SELECT
  mandt as client_mandt,
  kurst as exchange_rate_type_kurst,
  fcurr as from_currency_fcurr,
  tcurr as to_currency_tcurr,
  ukurs as exchange_rate_ukurs,
  start_date,
  end_date,
  conv_date,
  IFNULL(recordstamp, TIMESTAMP('1900-01-01 00:00:00+00')) AS source_last_updated_at,
  CURRENT_TIMESTAMP() AS bq_loaded_at
FROM
  CurrencyConversion,
  UNNEST(
    GENERATE_DATE_ARRAY(
      start_date,
      LEAST(end_date, DATE_ADD(CURRENT_DATE(), INTERVAL 6 MONTH))
  )) AS conv_date
${sql_helper.buildDynamicWhere([
  `conv_date BETWEEN DATE_SUB(CURRENT_DATE(), INTERVAL 10 YEAR) AND DATE_ADD(CURRENT_DATE(), INTERVAL 6 MONTH)`,
  incremental.getFilter(ctx, ["CurrencyConversion"])
])}
`
);

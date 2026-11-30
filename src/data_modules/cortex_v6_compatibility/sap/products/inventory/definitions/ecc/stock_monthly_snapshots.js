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
const publish_config = require("includes/publish_config.js");
const publisher = require("includes/publisher.js");
const stockSnapshots = require("includes/cortex_v6_compatibility_stock_snapshots.js");

const materializationType = tableConfig.materializationType || "incremental";

const publishConfig = publish_config.getPublishConfig(
  materializationType,
  tableConfig,
  moduleConfig,
  ["mandt", "werks", "matnr", "charg", "lgort", "bukrs", "stock_characteristic", "sobkz", "bwart", "shkzg", "insmk", "meins", "waers", "month_end_date"]
);

// Incremental runs rebuild every month touched by newly replicated source rows, see
// includes/cortex_v6_compatibility_stock_snapshots.js.
publisher
  .publish("stock_monthly_snapshots", publishConfig)
  .preOps((ctx) =>
    stockSnapshots.rebuildPreOps(ctx, {
      sourceTable: ctx.ref(moduleConfig.sources.sapModule.datasetId, "mseg"),
      postingDate: "budat_mkpf",
      granularity: "MONTH",
      periodColumn: "month_end_date",
    })
  )
  .postOps((ctx) => stockSnapshots.watermarkPostOps(ctx, "month_end_date"))
  .query(
  (ctx) => `
WITH
  LastSnapshots AS (
    ${ctx.when(ctx.incremental(),
      stockSnapshots.lastSnapshotsQuery(ctx, {
        stockKeys: ["mandt", "werks", "matnr", "charg", "lgort", "bukrs", "sobkz", "bwart", "shkzg", "insmk", "meins", "waers", "stock_characteristic"],
        periodColumn: "month_end_date",
        calendarColumn: "cal_month",
        grain: "monthly",
      }),
      
      `SELECT
        NULL AS mandt, NULL AS werks, NULL AS matnr, NULL AS charg, NULL AS lgort, NULL AS bukrs, NULL AS sobkz, NULL AS bwart, NULL AS shkzg, NULL AS insmk, NULL AS meins, NULL AS waers, NULL AS stock_characteristic,
        0 AS cal_year, 0 AS cal_month,
        CAST(NULL AS DATE) AS month_end_date,
        0 AS total_monthly_movement_quantity,
        0 AS total_monthly_movement_amount,
        0.0 AS start_quantity,
        0.0 AS start_amount
       LIMIT 0`
    )}
  ),

  NewMovements AS (
    SELECT
      src.mandt,
      COALESCE(src.werks,'') as werks,
      COALESCE(src.matnr,'') as matnr,
      COALESCE(src.charg,'') as charg,
      COALESCE(src.lgort,'') as lgort,
      COALESCE(src.bukrs,'') as bukrs,
      COALESCE(src.meins,'') as meins,
      COALESCE(src.waers,'') as waers,
      COALESCE(src.sobkz,'') as sobkz,
      COALESCE(src.bwart,'') as bwart,
      COALESCE(src.shkzg,'') as shkzg,
      COALESCE(src.insmk,'') as insmk,
      COALESCE(StockCharacteristicsConfig.StockCharacteristic,'') AS stock_characteristic,
      EXTRACT(YEAR FROM ${stockSnapshots.periodEnd("src.budat_mkpf", "MONTH")}) AS cal_year,
      EXTRACT(MONTH FROM ${stockSnapshots.periodEnd("src.budat_mkpf", "MONTH")}) AS cal_month,
      ${stockSnapshots.periodEnd("src.budat_mkpf", "MONTH")} AS month_end_date,
      SUM(IF(src.shkzg = 'H', (src.dmbtr * -1), src.dmbtr)) AS total_monthly_movement_amount,
      SUM(IF(src.shkzg = 'H', (src.menge * -1), src.menge)) AS total_monthly_movement_quantity,
      MAX(${stockSnapshots.sourceTimestamp("src.recordstamp")}) AS source_last_updated_at
    FROM
      ${ctx.ref(moduleConfig.sources.sapModule.datasetId, 'mseg')} AS src
    LEFT JOIN
      ${ctx.ref('StockCharacteristicsConfig')} AS StockCharacteristicsConfig
      ON src.mandt = StockCharacteristicsConfig.Client_MANDT
        AND IFNULL(src.sobkz,'') = StockCharacteristicsConfig.SpecialStockIndicator_SOBKZ
        AND IFNULL(src.bwart,'') = StockCharacteristicsConfig.MovementType_BWART
        AND IFNULL(src.shkzg,'') = StockCharacteristicsConfig.Debit_CreditIndicator_SHKZG
        AND IFNULL(src.insmk,'') = StockCharacteristicsConfig.StockType_INSMK
    WHERE
      1 = 1
      ${stockSnapshots.newPeriodsFilter(ctx, "src.budat_mkpf", "MONTH", "month_end_date")}
    GROUP BY
      -- Group by the same COALESCE expressions that are projected so NULL and
      -- blank source values do not produce duplicate snapshot keys.
      src.mandt,
      COALESCE(src.werks,''),
      COALESCE(src.matnr,''),
      COALESCE(src.charg,''),
      COALESCE(src.meins,''),
      COALESCE(src.waers,''),
      COALESCE(src.lgort,''),
      COALESCE(src.bukrs,''),
      COALESCE(src.sobkz,''),
      COALESCE(src.bwart,''),
      COALESCE(src.shkzg,''),
      COALESCE(src.insmk,''),
      COALESCE(StockCharacteristicsConfig.StockCharacteristic,''),
      cal_year,
      cal_month,
      month_end_date
  ),

  CombinedData AS (
    SELECT
      mandt, werks, matnr, charg, lgort, bukrs, sobkz, bwart, shkzg, insmk, meins, waers, stock_characteristic,
      cal_year, cal_month, month_end_date,
      total_monthly_movement_quantity,
      total_monthly_movement_amount,
      0 AS start_quantity,
      0 AS start_amount,
      source_last_updated_at
    FROM
      NewMovements

    ${ctx.when(ctx.incremental(), `
    UNION ALL
    SELECT
      mandt, werks, matnr, charg, lgort, bukrs, sobkz, bwart, shkzg, insmk, meins, waers, stock_characteristic,
      cal_year, cal_month, month_end_date,
      total_monthly_movement_quantity,
      total_monthly_movement_amount,
      start_quantity,
      start_amount,
      CAST(NULL AS TIMESTAMP) AS source_last_updated_at
    FROM
      LastSnapshots
    `)}
  ),

  CumulativeTotals AS (
    SELECT
      mandt,
      werks,
      matnr,
      charg,
      lgort,
      bukrs,
      sobkz,
      bwart,
      shkzg,
      insmk,
      cal_year,
      cal_month,
      meins,
      waers,
      stock_characteristic,
      month_end_date,
      total_monthly_movement_quantity,
      total_monthly_movement_amount,
      SUM(start_quantity + total_monthly_movement_quantity) OVER (
        PARTITION BY mandt, werks, matnr, charg, lgort, bukrs, stock_characteristic, sobkz, bwart, shkzg, insmk, meins, waers
        ORDER BY month_end_date ASC
        ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
      ) AS quantity_monthly_cumulative,
      SUM(start_amount + total_monthly_movement_amount) OVER (
        PARTITION BY mandt, werks, matnr, charg, lgort, bukrs, stock_characteristic, sobkz, bwart, shkzg, insmk, meins, waers
        ORDER BY month_end_date ASC
        ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
      ) AS amount_monthly_cumulative,
      source_last_updated_at
    FROM
      CombinedData
  )

SELECT
  *
FROM
  CumulativeTotals
WHERE
  1 = 1
  ${ctx.when(ctx.incremental(), `AND month_end_date > (SELECT COALESCE(MAX(month_end_date), DATE '0001-01-01') FROM ${ctx.self()})`)}
`
);

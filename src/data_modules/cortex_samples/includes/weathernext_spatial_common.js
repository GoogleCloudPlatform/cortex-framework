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
 * Shared meteorological CASE builders and Google WeatherNext 3 ensemble spatial join CTEs
 * for cross-source supply chain weather risk data products:
 *   - cortex_samples.sap_bdc.products.supplier_plant_weather_risk_insights (No D&B required)
 *   - cortex_samples.sap_bdc.products.supplier_inbound_delivery_weather_risk_insights (With D&B)
 */

const config_common = require("./weathernext_config_common.js");
const directory_common = require("./weathernext_directory_common.js");

const { CONSTANTS } = config_common;

/**
 * Generates the SQL boolean expression testing whether a shipment's active transit
 * window overlaps the active WeatherNext forecast horizon window
 * `[DATE(init_time), DATE_ADD(DATE(init_time), INTERVAL CEIL(forecastHorizonHours / 24) DAY)]`.
 * Open/unreceived deliveries (`actualDeliveryDateExpr IS NULL`) dispatched on or before the
 * horizon end—including overdue (`DELAYED`) open deliveries—remain active within the window.
 */
function buildForecastHorizonOverlapSql(
  dispatchDateExpr,
  actualDeliveryDateExpr,
  initTimeExpr,
  cfg
) {
  const horizonDaysExpr = `CAST(CEIL(${cfg.forecastHorizonHours} / 24.0) AS INT64)`;
  return `(
    ${initTimeExpr} IS NOT NULL
    AND ${dispatchDateExpr} IS NOT NULL
    AND ${dispatchDateExpr} <= DATE_ADD(DATE(${initTimeExpr}), INTERVAL ${horizonDaysExpr} DAY)
    AND (${actualDeliveryDateExpr} IS NULL OR ${actualDeliveryDateExpr} >= DATE(${initTimeExpr}))
  )`;
}

/**
 * Evaluates the forecast horizon overlap predicate on concrete ISO date strings (`YYYY-MM-DD`)
 * for unit verification parity with `buildForecastHorizonOverlapSql`.
 */
function evaluateForecastHorizonOverlap({
  dispatchDate,
  actualDeliveryDate = null,
  initDate,
  forecastHorizonHours = 72,
}) {
  if (!initDate || !dispatchDate) {
    return false;
  }
  const horizonDays = Math.ceil(forecastHorizonHours / 24.0);
  const initMs = Date.parse(`${initDate}T00:00:00Z`);
  const dispatchMs = Date.parse(`${dispatchDate}T00:00:00Z`);
  if (Number.isNaN(initMs) || Number.isNaN(dispatchMs)) {
    return false;
  }
  const horizonEndMs = initMs + horizonDays * 86400000;
  if (dispatchMs > horizonEndMs) {
    return false;
  }
  if (actualDeliveryDate === null || actualDeliveryDate === undefined) {
    return true;
  }
  const actualMs = Date.parse(`${actualDeliveryDate}T00:00:00Z`);
  return !Number.isNaN(actualMs) && actualMs >= initMs;
}

function buildFacilityWeatherExposureTierSql(exprs, cfg) {
  const C = CONSTANTS.NODE_EXPOSURE_TIER;
  const max1hrExpr = exprs.p90Max1hrPrecipExpr
    ? `GREATEST(COALESCE(${exprs.max1hrPrecipExpr}, 0), COALESCE(${exprs.p90Max1hrPrecipExpr}, 0))`
    : `COALESCE(${exprs.max1hrPrecipExpr}, 0)`;
  const deliveredBranch = exprs.deliveredExpr
    ? `\n      WHEN ${exprs.deliveredExpr} THEN '${C.NOMINAL}'`
    : "";
  const inactiveBranch = exprs.activeHorizonExpr
    ? `\n      WHEN NOT (${exprs.activeHorizonExpr}) THEN '${C.NOMINAL}'`
    : "";
  return `CASE${deliveredBranch}
      WHEN ${exprs.maxWindExpr} IS NULL AND ${exprs.p90WindExpr} IS NULL AND ${exprs.minTempExpr} IS NULL THEN '${C.NO_FORECAST_DATA}'${inactiveBranch}
      WHEN GREATEST(COALESCE(${exprs.maxWindExpr}, 0), COALESCE(${exprs.p90WindExpr}, 0)) >= ${cfg.galeShutdownCutoff} THEN '${C.FACILITY_GALE_SHUTDOWN_EXPOSURE}'
      WHEN GREATEST(COALESCE(${exprs.maxWindExpr}, 0), COALESCE(${exprs.p90WindExpr}, 0)) >= ${cfg.highWindCutoff} THEN '${C.HIGH_SUSTAINED_WIND_ADVISORY}'
      WHEN ${max1hrExpr} >= ${cfg.severe1hrPrecipCutoff} OR COALESCE(${exprs.totalPrecipExpr}, 0) >= ${cfg.severeCumulativePrecipCutoff} THEN '${C.HEAVY_PRECIPITATION_ADVISORY}'
      WHEN LEAST(COALESCE(${exprs.minTempExpr}, 15.0), COALESCE(${exprs.p10TempExpr}, 15.0)) <= ${cfg.freezingTempCutoff} AND COALESCE(${exprs.totalPrecipExpr}, 0) >= ${cfg.freezingPrecipMinMm} THEN '${C.FREEZING_SURFACE_ADVISORY}'
      WHEN GREATEST(COALESCE(${exprs.maxWindExpr}, 0), COALESCE(${exprs.p90WindExpr}, 0)) >= ${cfg.moderateWindCutoff} THEN '${C.MODERATE_WIND_ADVISORY}'
      WHEN ${max1hrExpr} >= ${cfg.moderate1hrPrecipCutoff} OR COALESCE(${exprs.totalPrecipExpr}, 0) >= ${cfg.moderateCumulativePrecipCutoff} THEN '${C.MODERATE_PRECIPITATION_ADVISORY}'
      ELSE '${C.NOMINAL}'
    END`;
}

function buildPortWeatherExposureTierSql(exprs, cfg) {
  const C = CONSTANTS.NODE_EXPOSURE_TIER;
  const S = CONSTANTS.HARBOR_SHELTER;
  const max1hrExpr = exprs.p90Max1hrPrecipExpr
    ? `GREATEST(COALESCE(${exprs.max1hrPrecipExpr}, 0), COALESCE(${exprs.p90Max1hrPrecipExpr}, 0))`
    : `COALESCE(${exprs.max1hrPrecipExpr}, 0)`;
  const deliveredBranch = exprs.deliveredExpr
    ? `\n      WHEN ${exprs.deliveredExpr} THEN '${C.NOMINAL}'`
    : "";
  const inactiveBranch = exprs.activeHorizonExpr
    ? `\n      WHEN NOT (${exprs.activeHorizonExpr}) THEN '${C.NOMINAL}'`
    : "";
  return `CASE${deliveredBranch}
      WHEN ${exprs.maxWindExpr} IS NULL AND ${exprs.p90WindExpr} IS NULL THEN '${C.NO_FORECAST_DATA}'${inactiveBranch}
      WHEN GREATEST(COALESCE(${exprs.maxWindExpr}, 0), COALESCE(${exprs.p90WindExpr}, 0)) >= ${cfg.galeShutdownCutoff} THEN '${C.PORT_TIEDOWN_SHUTDOWN_EXPOSURE}'
      WHEN GREATEST(COALESCE(${exprs.maxWindExpr}, 0), COALESCE(${exprs.p90WindExpr}, 0)) >= ${cfg.highWindCutoff} THEN '${C.HIGH_WIND_EXPOSURE}'
      WHEN ${max1hrExpr} >= ${cfg.severe1hrPrecipCutoff} OR COALESCE(${exprs.totalPrecipExpr}, 0) >= ${cfg.severeCumulativePrecipCutoff} THEN '${C.HEAVY_STORM_EXPOSURE}'
      WHEN GREATEST(COALESCE(${exprs.maxWindExpr}, 0), COALESCE(${exprs.p90WindExpr}, 0)) >= ${cfg.swellWindCutoff} AND (COALESCE(${exprs.swellRestrictionExpr}, FALSE) OR ${exprs.shelterAffordedExpr} IN ('${S.POOR}', '${S.NONE}')) THEN '${C.HARBOR_SWELL_ADVISORY}'
      WHEN GREATEST(COALESCE(${exprs.maxWindExpr}, 0), COALESCE(${exprs.p90WindExpr}, 0)) >= ${cfg.moderateWindCutoff} THEN '${C.MODERATE_WIND_ADVISORY}'
      WHEN ${max1hrExpr} >= ${cfg.moderate1hrPrecipCutoff} OR COALESCE(${exprs.totalPrecipExpr}, 0) >= ${cfg.moderateCumulativePrecipCutoff} THEN '${C.MODERATE_RAIN_ADVISORY}'
      ELSE '${C.NOMINAL}'
    END`;
}

function buildCompositeWeatherExposureTierSql(driverExpr) {
  const D = CONSTANTS.DISRUPTION_DRIVER;
  const T = CONSTANTS.COMPOSITE_EXPOSURE_TIER;
  return `CASE
      WHEN ${driverExpr} IN (
        '${D.PORT_BERTH_TIEDOWN_GALE_SHUTDOWN}',
        '${D.PORT_CRANE_HIGH_WIND_SHUTDOWN}',
        '${D.FACILITY_GALE_OPERATIONS_SHUTDOWN}',
        '${D.SUPPLIER_HIGH_SUSTAINED_WIND_RISK}',
        '${D.PLANT_HIGH_SUSTAINED_WIND_RISK}',
        '${D.HEAVY_CONVECTIVE_STORM_FLOOD_RISK}'
      )
        THEN '${T.POTENTIAL_ELEVATED_EXPOSURE}'
      WHEN ${driverExpr} IN (
        '${D.PORT_HARBOR_SWELL_AND_SHELTER_ADVISORY}',
        '${D.MODERATE_MARITIME_WIND_ADVISORY}',
        '${D.MODERATE_FACILITY_WIND_ADVISORY}',
        '${D.FREEZING_PRECIPITATION_ICING_ADVISORY}',
        '${D.MODERATE_HEAVY_RAIN_ADVISORY}'
      )
        THEN '${T.MODERATE_WEATHER_ADVISORY}'
      ELSE '${T.LOW_EXPOSURE}'
    END`;
}

function buildWeatherForecastConfidenceSql(windSpreadExpr, tempSpreadExpr, precipSpreadExpr, cfg) {
  const F = CONSTANTS.FORECAST_CONFIDENCE;
  return `CASE
      WHEN ${windSpreadExpr} IS NULL AND ${tempSpreadExpr} IS NULL
        THEN '${F.NO_FORECAST_DATA}'
      WHEN COALESCE(${windSpreadExpr}, 0) >= ${cfg.highWindSpreadCutoff}
        OR COALESCE(${tempSpreadExpr}, 0) >= ${cfg.highTempSpreadCutoff}
        OR COALESCE(${precipSpreadExpr}, 0) >= ${cfg.highPrecipSpreadCutoff}
        THEN '${F.HIGH_VOLATILITY}'
      WHEN COALESCE(${windSpreadExpr}, 0) >= ${cfg.moderateWindSpreadCutoff}
        OR COALESCE(${tempSpreadExpr}, 0) >= ${cfg.moderateTempSpreadCutoff}
        OR COALESCE(${precipSpreadExpr}, 0) >= ${cfg.moderatePrecipSpreadCutoff}
        THEN '${F.MODERATE_UNCERTAINTY}'
      ELSE '${F.HIGH_CONFIDENCE}'
    END`;
}

function buildInboundDeliveryDelayTierSql(p90VarianceExpr, cfg) {
  const DT = CONSTANTS.DELAY_TIER;
  return `CASE
    WHEN ${p90VarianceExpr} >= ${cfg.criticalVarianceDays} THEN '${DT.CRITICAL_VARIANCE}'
    WHEN ${p90VarianceExpr} >= ${cfg.moderateVarianceDays} THEN '${DT.MODERATE_VARIANCE}'
    WHEN ${p90VarianceExpr} >= ${cfg.minorVarianceDays} THEN '${DT.MINOR_VARIANCE}'
    ELSE '${DT.ON_TIME}'
  END`;
}

/**
 * Generates the partition- and cluster-optimized Google WeatherNext 3 spatial join
 * and 72-hour hourly ensemble aggregation CTEs (`latest_weather_init`,
 * `node_matched_weather_grid`, `node_weather_unnested`, `node_weather_summary`).
 */
function getWeatherNextNodeForecastCtes(weatherNextRefSql, distinctNodesCteName, cfg) {
  const initLookbackWhereClause =
    cfg.forecastInitLookbackDays !== null &&
    cfg.forecastInitLookbackDays !== undefined &&
    cfg.forecastInitLookbackDays > 0
      ? `\n  WHERE\n    w.init_time >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL ${cfg.forecastInitLookbackDays} DAY)`
      : "";
  const initLookbackAndClause =
    cfg.forecastInitLookbackDays !== null &&
    cfg.forecastInitLookbackDays !== undefined &&
    cfg.forecastInitLookbackDays > 0
      ? `\n     AND w.init_time >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL ${cfg.forecastInitLookbackDays} DAY)`
      : "";
  return `-- Latest populated WeatherNext 3 initialization timestamp across active nodes in ${distinctNodesCteName}
latest_weather_init AS (
  SELECT
    MAX(w.init_time) AS max_init_time
  FROM
    ${weatherNextRefSql} AS w
  INNER JOIN (
    SELECT
      node_geom
    FROM
      ${distinctNodesCteName}
    WHERE
      node_geom IS NOT NULL
  ) AS active_nodes
    ON ST_DWITHIN(w.geography, active_nodes.node_geom, ${cfg.spatialRadiusMeters})${initLookbackWhereClause}
),

-- Cluster- and partition-optimized spatial join following WeatherNext 3 BigQuery best practices
node_matched_weather_grid AS (
  SELECT
    node_lat,
    node_lon,
    weather_forecast_init_time,
    forecast_latitude,
    forecast_longitude,
    forecast_grid_lat,
    forecast_grid_lon,
    forecast
  FROM (
    SELECT
      n.node_lat,
      n.node_lon,
      w.init_time AS weather_forecast_init_time,
      ROUND(CAST(ST_Y(w.geography) AS NUMERIC), 4) AS forecast_latitude,
      ROUND(CAST(ST_X(w.geography) AS NUMERIC), 4) AS forecast_longitude,
      ROUND(ST_Y(w.geography), 4) AS forecast_grid_lat,
      ROUND(ST_X(w.geography), 4) AS forecast_grid_lon,
      w.forecast,
      ROW_NUMBER() OVER (
        PARTITION BY CAST(n.node_lat AS STRING), CAST(n.node_lon AS STRING)
        ORDER BY ST_DISTANCE(n.node_geom, w.geography) ASC
      ) AS _rn
    FROM
      ${distinctNodesCteName} AS n
    INNER JOIN
      latest_weather_init AS li
      ON TRUE
    INNER JOIN
      ${weatherNextRefSql} AS w
      ON w.init_time = li.max_init_time
     AND ST_DWITHIN(w.geography, n.node_geom, ${cfg.spatialRadiusMeters})${initLookbackAndClause}
  )
  WHERE
    _rn = 1
),

-- Unnest WeatherNext 3 short-term (1 to 72 hours) hourly surface ensemble telemetry
node_weather_unnested AS (
  SELECT
    m.node_lat,
    m.node_lon,
    m.weather_forecast_init_time,
    m.forecast_latitude,
    m.forecast_longitude,
    m.forecast_grid_lat,
    m.forecast_grid_lon,
    e.element.hours AS forecast_hour,
    ROUND(CAST(e.element.wind_speed_10m_mean AS NUMERIC), 2) AS wind_speed_mean_mps,
    ROUND(CAST(e.element.wind_speed_10m_p10 AS NUMERIC), 2) AS wind_speed_p10_mps,
    ROUND(CAST(e.element.wind_speed_10m_p50 AS NUMERIC), 2) AS wind_speed_p50_mps,
    ROUND(CAST(e.element.wind_speed_10m_p90 AS NUMERIC), 2) AS wind_speed_p90_mps,
    ROUND(CAST(GREATEST(0.0, e.element.wind_speed_10m_p90 - e.element.wind_speed_10m_p10) AS NUMERIC), 2) AS wind_speed_spread_mps,
    ROUND(CAST(e.element.temperature_2m_mean - 273.15 AS NUMERIC), 1) AS temperature_mean_celsius,
    ROUND(CAST(e.element.temperature_2m_p10 - 273.15 AS NUMERIC), 1) AS temperature_p10_celsius,
    ROUND(CAST(e.element.temperature_2m_p50 - 273.15 AS NUMERIC), 1) AS temperature_p50_celsius,
    ROUND(CAST(e.element.temperature_2m_p90 - 273.15 AS NUMERIC), 1) AS temperature_p90_celsius,
    ROUND(CAST(GREATEST(0.0, e.element.temperature_2m_p90 - e.element.temperature_2m_p10) AS NUMERIC), 2) AS temperature_spread_celsius,
    ROUND(CAST(COALESCE(e.element.total_precipitation_1hr_mean, 0.0) * 1000.0 AS NUMERIC), 2) AS precip_1hr_mean_mm,
    ROUND(CAST(COALESCE(e.element.total_precipitation_1hr_p50, 0.0) * 1000.0 AS NUMERIC), 2) AS precip_1hr_p50_mm,
    ROUND(CAST(COALESCE(e.element.total_precipitation_1hr_p90, 0.0) * 1000.0 AS NUMERIC), 2) AS precip_1hr_p90_mm,
    ROUND(CAST(COALESCE(e.element.mean_sea_level_pressure_mean, 101325.0) / 100.0 AS NUMERIC), 1) AS pressure_hpa
  FROM
    node_matched_weather_grid AS m
  CROSS JOIN
    UNNEST(m.forecast.list) AS e
  WHERE
    e.element.hours BETWEEN 1 AND ${cfg.forecastHorizonHours}
),

node_weather_summary AS (
  SELECT
    u.node_lat,
    u.node_lon,
    ANY_VALUE(u.weather_forecast_init_time) AS weather_forecast_init_time,
    COUNT(u.forecast_hour) AS forecast_horizon_hours,
    ANY_VALUE(u.forecast_latitude) AS forecast_latitude,
    ANY_VALUE(u.forecast_longitude) AS forecast_longitude,
    ANY_VALUE(u.forecast_grid_lat) AS forecast_grid_lat,
    ANY_VALUE(u.forecast_grid_lon) AS forecast_grid_lon,
    ROUND(CAST(AVG(u.wind_speed_mean_mps) AS NUMERIC), 2) AS avg_forecast_wind_speed_mps,
    ROUND(CAST(MAX(u.wind_speed_mean_mps) AS NUMERIC), 2) AS max_forecast_wind_speed_mps,
    ROUND(CAST(MAX(u.wind_speed_p50_mps) AS NUMERIC), 2) AS p50_forecast_wind_speed_mps,
    ROUND(CAST(MAX(u.wind_speed_p90_mps) AS NUMERIC), 2) AS p90_forecast_wind_speed_mps,
    ROUND(CAST(AVG(u.wind_speed_spread_mps) AS NUMERIC), 2) AS ensemble_wind_spread_sigma,
    ROUND(CAST(MAX(u.wind_speed_spread_mps) AS NUMERIC), 2) AS max_wind_spread_mps,
    ROUND(CAST(AVG(u.temperature_mean_celsius) AS NUMERIC), 1) AS avg_forecast_temperature_celsius,
    ROUND(CAST(MIN(u.temperature_mean_celsius) AS NUMERIC), 1) AS min_forecast_temperature_celsius,
    ROUND(CAST(MAX(u.temperature_mean_celsius) AS NUMERIC), 1) AS max_forecast_temperature_celsius,
    ROUND(CAST(MIN(u.temperature_p10_celsius) AS NUMERIC), 1) AS p10_forecast_temperature_celsius,
    ROUND(CAST(MAX(u.temperature_p90_celsius) AS NUMERIC), 1) AS p90_forecast_temperature_celsius,
    ROUND(CAST(AVG(u.temperature_spread_celsius) AS NUMERIC), 2) AS ensemble_temp_spread_sigma,
    ROUND(CAST(SUM(u.precip_1hr_mean_mm) AS NUMERIC), 2) AS total_forecast_precipitation_mm,
    ROUND(CAST(MAX(u.precip_1hr_mean_mm) AS NUMERIC), 2) AS max_1hr_precipitation_mm,
    ROUND(CAST(MAX(u.precip_1hr_p90_mm) AS NUMERIC), 2) AS p90_forecast_precipitation_mm,
    ROUND(CAST(MAX(u.precip_1hr_p90_mm) AS NUMERIC), 2) AS max_1hr_p90_precipitation_mm,
    ROUND(CAST(MAX(GREATEST(0.0, u.precip_1hr_p90_mm - u.precip_1hr_mean_mm)) AS NUMERIC), 2) AS precip_p90_spread_mm,
    ROUND(CAST(AVG(u.pressure_hpa) AS NUMERIC), 1) AS avg_forecast_pressure_hpa
  FROM
    node_weather_unnested AS u
  GROUP BY
    u.node_lat,
    u.node_lon
)`;
}

module.exports = {
  ...config_common,
  ...directory_common,
  buildForecastHorizonOverlapSql,
  evaluateForecastHorizonOverlap,
  buildFacilityWeatherExposureTierSql,
  buildPortWeatherExposureTierSql,
  buildCompositeWeatherExposureTierSql,
  buildWeatherForecastConfidenceSql,
  buildInboundDeliveryDelayTierSql,
  getWeatherNextNodeForecastCtes,
};

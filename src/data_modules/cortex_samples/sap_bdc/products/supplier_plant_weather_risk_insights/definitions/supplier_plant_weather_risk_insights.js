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
const materializationType = tableConfig.materializationType || "view";
const publish_config = require("includes/publish_config.js");
const publisher = require("includes/publisher.js");
const wxCommon = require("includes/weathernext_spatial_common.js");

// Default filters from table_settings.default.yaml:
// spatial_radius_meters, forecast_init_lookback_days, critical_material_types, schedule_variance_thresholds, weather_thresholds
const cfg = wxCommon.getWeatherAndScheduleConfig(moduleConfig, tableConfig);
const C = wxCommon.CONSTANTS;

const publishConfig = publish_config.getPublishConfig(
  materializationType,
  tableConfig,
  moduleConfig,
  [
    "delivery_document",
    "delivery_document_item",
  ]
);

publisher.publish(moduleContext.moduleId + "_" + tableConfig.tableName, publishConfig).query(
  (ctx) => `
WITH ${wxCommon.getCityDirectoryCtes(
  ctx.ref(moduleConfig.targetDatasetId, cfg.cityDirectoryTable)
)},

-- Geocode Both Node 1 (Supplier Dispatch Facility) and Node 2 (Receiving SAP Plant)
-- directly from the materialized pure-SAP base table (inbound_delivery_insights)
facility_routes_geocoded AS (
  SELECT
    idi.delivery_document,
    idi.delivery_document_item,
    idi.bill_of_lading_bolnr,
    idi.purchase_order,
    idi.purchase_order_item,
    idi.purchase_order_date,
    idi.material,
    idi.material_description,
    idi.material_group,
    idi.material_type,
    idi.product_group,
    idi.base_unit,
    idi.origin_location_type,
    idi.ordering_supplier,
    idi.supplying_supplier,
    idi.supplying_plant,
    idi.supplier,
    COALESCE(idi.supplier_name, idi.supplier, 'Origin Dispatch Facility') AS supplier_location_name,
    idi.origin_country AS supplier_country,
    idi.origin_region AS supplier_region,
    COALESCE(idi.origin_city, sup_reg_hub.hub_city_name, sup_hub.hub_city_name) AS supplier_city,
    idi.origin_postal_code AS supplier_postal_code,
    idi.target_location,
    idi.storage_location,
    idi.target_location_name AS plant_location_name,
    idi.target_location_country AS plant_country,
    idi.target_location_region AS plant_region,
    COALESCE(idi.target_location_city, pl_reg_hub.hub_city_name, pl_hub.hub_city_name) AS plant_city,
    idi.target_location_postal_code AS plant_postal_code,
    idi.shipping_point,
    idi.route_id,
    idi.mode_of_transport,
    idi.incoterms_classification,
    idi.purchasing_organization,
    idi.company_code,
    idi.company_code_name,
    idi.company_currency,
    idi.document_currency,
    idi.delivery_quantity,
    idi.po_total_ordered_quantity,
    idi.po_cumulative_delivered_quantity,
    idi.po_open_quantity,
    idi.is_po_completely_delivered,
    idi.quantity_fill_rate_pct,
    idi.total_po_item_net_amount,
    idi.delivery_proportional_net_amount,
    idi.open_po_net_amount,
    idi.delivery_status,
    idi.sap_execution_milestone_status,
    idi.planned_delivery_date,
    idi.committed_schedule_line_date,
    idi.actual_delivery_date,
    idi.shipment_dispatch_base_date,
    idi.delivery_schedule_variance_days,
    idi.planned_lead_time_days,
    idi.actual_lead_time_days,
    idi.lead_time_variance_days,
    idi.vendor_average_lead_time_days,
    idi.sap_historical_lead_time_days,
    idi.sap_supplier_reliability_score,
    idi.sap_lead_time_volatility_index,
    idi.is_on_time_delivery,
    idi.is_in_full_delivery,
    idi.is_otif_delivery,
    idi.vendor_on_time_delivery,
    idi.vendor_in_full_delivery,
    idi.vendor_on_time_in_full_delivery,
    idi.past_due_or_open_items,

    -- Node 1: Supplier / Dispatch Facility Coordinates (Region+City -> Country+City -> Region Primary City Hub -> Country Primary City Hub)
    ROUND(CAST(COALESCE(sup_city_reg.city_lat, sup_city_cnt.city_lat, sup_reg_hub.hub_lat, sup_hub.hub_lat) AS NUMERIC), 4) AS supplier_latitude,
    ROUND(CAST(COALESCE(sup_city_reg.city_lon, sup_city_cnt.city_lon, sup_reg_hub.hub_lon, sup_hub.hub_lon) AS NUMERIC), 4) AS supplier_longitude,

    -- Node 2: Receiving SAP Plant Coordinates (Region+City -> Country+City -> Region Primary City Hub -> Country Primary City Hub)
    ROUND(CAST(COALESCE(pl_city_reg.city_lat, pl_city_cnt.city_lat, pl_reg_hub.hub_lat, pl_hub.hub_lat) AS NUMERIC), 4) AS plant_latitude,
    ROUND(CAST(COALESCE(pl_city_reg.city_lon, pl_city_cnt.city_lon, pl_reg_hub.hub_lon, pl_hub.hub_lon) AS NUMERIC), 4) AS plant_longitude
  FROM
    ${ctx.ref(moduleConfig.targetDatasetId, "inbound_delivery_insights")} AS idi
  LEFT JOIN
    city_coordinate_directory_by_region AS sup_city_reg
    ON idi.origin_country = sup_city_reg.country_iso
   AND UPPER(TRIM(COALESCE(idi.origin_region, ''))) = sup_city_reg.region_code
   AND LOWER(TRIM(COALESCE(idi.origin_city, ''))) = sup_city_reg.city_key
  LEFT JOIN
    city_coordinate_directory_by_country AS sup_city_cnt
    ON sup_city_reg.city_lat IS NULL
   AND idi.origin_country = sup_city_cnt.country_iso
   AND LOWER(TRIM(COALESCE(idi.origin_city, ''))) = sup_city_cnt.city_key
  LEFT JOIN
    city_region_hub AS sup_reg_hub
    ON idi.origin_country = sup_reg_hub.country_iso
   AND UPPER(TRIM(COALESCE(idi.origin_region, ''))) = sup_reg_hub.region_code
  LEFT JOIN
    city_country_primary_hub AS sup_hub
    ON idi.origin_country = sup_hub.country_iso
  LEFT JOIN
    city_coordinate_directory_by_region AS pl_city_reg
    ON idi.target_location_country = pl_city_reg.country_iso
   AND UPPER(TRIM(COALESCE(idi.target_location_region, ''))) = pl_city_reg.region_code
   AND LOWER(TRIM(COALESCE(idi.target_location_city, ''))) = pl_city_reg.city_key
  LEFT JOIN
    city_coordinate_directory_by_country AS pl_city_cnt
    ON pl_city_reg.city_lat IS NULL
   AND idi.target_location_country = pl_city_cnt.country_iso
   AND LOWER(TRIM(COALESCE(idi.target_location_city, ''))) = pl_city_cnt.city_key
  LEFT JOIN
    city_region_hub AS pl_reg_hub
    ON idi.target_location_country = pl_reg_hub.country_iso
   AND UPPER(TRIM(COALESCE(idi.target_location_region, ''))) = pl_reg_hub.region_code
  LEFT JOIN
    city_country_primary_hub AS pl_hub
    ON idi.target_location_country = pl_hub.country_iso
),

-- Deduplicate active facility coordinates (Supplier Origins + Receiving Plants) for WeatherNext 3 spatial join
distinct_facility_nodes AS (
  SELECT
    node_lat,
    node_lon,
    ST_GEOGPOINT(CAST(node_lon AS FLOAT64), CAST(node_lat AS FLOAT64)) AS node_geom
  FROM (
    SELECT supplier_latitude AS node_lat, supplier_longitude AS node_lon
    FROM facility_routes_geocoded
    WHERE COALESCE(delivery_status, '') != '${C.DELIVERY_STATUS.DELIVERED}'
    UNION DISTINCT
    SELECT plant_latitude AS node_lat, plant_longitude AS node_lon
    FROM facility_routes_geocoded
    WHERE COALESCE(delivery_status, '') != '${C.DELIVERY_STATUS.DELIVERED}'
  )
  WHERE node_lat IS NOT NULL AND node_lon IS NOT NULL
),

${wxCommon.getWeatherNextNodeForecastCtes(
  ctx.ref(moduleConfig.sources.weatherNext.projectId, moduleConfig.sources.weatherNext.datasetId, cfg.weatherNextTable),
  "distinct_facility_nodes",
  cfg
)},

facility_routes_with_weather AS (
  SELECT
    r.*,
    COALESCE(wx_plant.weather_forecast_init_time, wx_sup.weather_forecast_init_time) AS weather_forecast_init_time,
    COALESCE(wx_plant.forecast_horizon_hours, wx_sup.forecast_horizon_hours, ${cfg.forecastHorizonHours}) AS forecast_horizon_hours,
    COALESCE(wx_plant.forecast_latitude, wx_sup.forecast_latitude, r.plant_latitude) AS forecast_latitude,
    COALESCE(wx_plant.forecast_longitude, wx_sup.forecast_longitude, r.plant_longitude) AS forecast_longitude,

    -- Node-Specific Weather Metrics (Supplier Dispatch Facility vs. Receiving SAP Plant)
    CAST(wx_sup.max_forecast_wind_speed_mps AS FLOAT64) AS supplier_max_wind_speed_mps,
    CAST(wx_sup.p90_forecast_wind_speed_mps AS FLOAT64) AS supplier_p90_wind_speed_mps,
    CAST(wx_sup.min_forecast_temperature_celsius AS FLOAT64) AS supplier_min_temp_celsius,
    CAST(wx_sup.p10_forecast_temperature_celsius AS FLOAT64) AS supplier_p10_temp_celsius,
    CAST(wx_sup.total_forecast_precipitation_mm AS FLOAT64) AS supplier_total_precip_mm,
    CAST(wx_sup.max_1hr_precipitation_mm AS FLOAT64) AS supplier_max_1hr_precip_mm,
    CAST(wx_sup.max_1hr_p90_precipitation_mm AS FLOAT64) AS supplier_p90_max_1hr_precip_mm,

    CAST(wx_plant.max_forecast_wind_speed_mps AS FLOAT64) AS plant_max_wind_speed_mps,
    CAST(wx_plant.p90_forecast_wind_speed_mps AS FLOAT64) AS plant_p90_wind_speed_mps,
    CAST(wx_plant.min_forecast_temperature_celsius AS FLOAT64) AS plant_min_temp_celsius,
    CAST(wx_plant.p10_forecast_temperature_celsius AS FLOAT64) AS plant_p10_temp_celsius,
    CAST(wx_plant.total_forecast_precipitation_mm AS FLOAT64) AS plant_total_precip_mm,
    CAST(wx_plant.max_1hr_precipitation_mm AS FLOAT64) AS plant_max_1hr_precip_mm,
    CAST(wx_plant.max_1hr_p90_precipitation_mm AS FLOAT64) AS plant_p90_max_1hr_precip_mm,

    -- Worst-Case Route-Wide WeatherNext 3 Ensemble Metrics across Supplier & Plant Nodes
    -- Preserves NULL when neither Supplier nor Plant has matching WeatherNext 3 forecast rows
    ROUND(CAST(GREATEST(COALESCE(wx_sup.avg_forecast_wind_speed_mps, wx_plant.avg_forecast_wind_speed_mps), COALESCE(wx_plant.avg_forecast_wind_speed_mps, wx_sup.avg_forecast_wind_speed_mps)) AS FLOAT64), 2) AS avg_forecast_wind_speed_mps,
    ROUND(CAST(GREATEST(COALESCE(wx_sup.max_forecast_wind_speed_mps, wx_plant.max_forecast_wind_speed_mps), COALESCE(wx_plant.max_forecast_wind_speed_mps, wx_sup.max_forecast_wind_speed_mps)) AS FLOAT64), 2) AS max_forecast_wind_speed_mps,
    ROUND(CAST(GREATEST(COALESCE(wx_sup.p50_forecast_wind_speed_mps, wx_plant.p50_forecast_wind_speed_mps), COALESCE(wx_plant.p50_forecast_wind_speed_mps, wx_sup.p50_forecast_wind_speed_mps)) AS FLOAT64), 2) AS p50_forecast_wind_speed_mps,
    ROUND(CAST(GREATEST(COALESCE(wx_sup.p90_forecast_wind_speed_mps, wx_plant.p90_forecast_wind_speed_mps), COALESCE(wx_plant.p90_forecast_wind_speed_mps, wx_sup.p90_forecast_wind_speed_mps)) AS FLOAT64), 2) AS p90_forecast_wind_speed_mps,
    ROUND(CAST(COALESCE(wx_plant.avg_forecast_temperature_celsius, wx_sup.avg_forecast_temperature_celsius) AS FLOAT64), 2) AS avg_forecast_temperature_celsius,
    ROUND(CAST(LEAST(COALESCE(wx_sup.min_forecast_temperature_celsius, wx_plant.min_forecast_temperature_celsius), COALESCE(wx_plant.min_forecast_temperature_celsius, wx_sup.min_forecast_temperature_celsius)) AS FLOAT64), 2) AS min_forecast_temperature_celsius,
    ROUND(CAST(GREATEST(COALESCE(wx_sup.max_forecast_temperature_celsius, wx_plant.max_forecast_temperature_celsius), COALESCE(wx_plant.max_forecast_temperature_celsius, wx_sup.max_forecast_temperature_celsius)) AS FLOAT64), 2) AS max_forecast_temperature_celsius,
    ROUND(CAST(LEAST(COALESCE(wx_sup.p10_forecast_temperature_celsius, wx_plant.p10_forecast_temperature_celsius), COALESCE(wx_plant.p10_forecast_temperature_celsius, wx_sup.p10_forecast_temperature_celsius)) AS FLOAT64), 2) AS p10_forecast_temperature_celsius,
    ROUND(CAST(GREATEST(COALESCE(wx_sup.p90_forecast_temperature_celsius, wx_plant.p90_forecast_temperature_celsius), COALESCE(wx_plant.p90_forecast_temperature_celsius, wx_sup.p90_forecast_temperature_celsius)) AS FLOAT64), 2) AS p90_forecast_temperature_celsius,
    ROUND(CAST(GREATEST(COALESCE(wx_sup.total_forecast_precipitation_mm, wx_plant.total_forecast_precipitation_mm), COALESCE(wx_plant.total_forecast_precipitation_mm, wx_sup.total_forecast_precipitation_mm)) AS FLOAT64), 2) AS total_forecast_precipitation_mm,
    ROUND(CAST(GREATEST(COALESCE(wx_sup.p90_forecast_precipitation_mm, wx_plant.p90_forecast_precipitation_mm), COALESCE(wx_plant.p90_forecast_precipitation_mm, wx_sup.p90_forecast_precipitation_mm)) AS FLOAT64), 2) AS p90_forecast_precipitation_mm,
    ROUND(CAST(GREATEST(COALESCE(wx_sup.ensemble_wind_spread_sigma, wx_plant.ensemble_wind_spread_sigma), COALESCE(wx_plant.ensemble_wind_spread_sigma, wx_sup.ensemble_wind_spread_sigma)) AS FLOAT64), 2) AS ensemble_wind_spread_sigma,
    ROUND(CAST(GREATEST(COALESCE(wx_sup.ensemble_temp_spread_sigma, wx_plant.ensemble_temp_spread_sigma), COALESCE(wx_plant.ensemble_temp_spread_sigma, wx_sup.ensemble_temp_spread_sigma)) AS FLOAT64), 2) AS ensemble_temp_spread_sigma,
    CAST(GREATEST(COALESCE(wx_sup.max_wind_spread_mps, wx_plant.max_wind_spread_mps), COALESCE(wx_plant.max_wind_spread_mps, wx_sup.max_wind_spread_mps)) AS FLOAT64) AS route_wind_spread_mps,
    CAST(GREATEST(COALESCE(wx_sup.ensemble_temp_spread_sigma, wx_plant.ensemble_temp_spread_sigma), COALESCE(wx_plant.ensemble_temp_spread_sigma, wx_sup.ensemble_temp_spread_sigma)) AS FLOAT64) AS route_temp_spread_c,
    CAST(GREATEST(COALESCE(wx_sup.precip_p90_spread_mm, wx_plant.precip_p90_spread_mm), COALESCE(wx_plant.precip_p90_spread_mm, wx_sup.precip_p90_spread_mm)) AS FLOAT64) AS route_precip_spread_mm,

    -- Primary Facility Weather Disruption Driver (Evaluated Across Supplier Facility & Receiving Plant)
    CASE
      WHEN COALESCE(r.delivery_status, '') = '${C.DELIVERY_STATUS.DELIVERED}'
        THEN '${C.DISRUPTION_DRIVER.FAVORABLE_CALM_WEATHER_CONDITIONS}'
      WHEN wx_sup.avg_forecast_wind_speed_mps IS NULL AND wx_plant.avg_forecast_wind_speed_mps IS NULL
        THEN '${C.DISRUPTION_DRIVER.NO_ACTIVE_FORECAST_COVERAGE}'
      WHEN NOT ${wxCommon.buildForecastHorizonOverlapSql(
          "r.shipment_dispatch_base_date",
          "r.actual_delivery_date",
          "COALESCE(wx_plant.weather_forecast_init_time, wx_sup.weather_forecast_init_time)",
          cfg
        )}
        THEN '${C.DISRUPTION_DRIVER.FAVORABLE_CALM_WEATHER_CONDITIONS}'
      WHEN GREATEST(
        COALESCE(wx_sup.max_forecast_wind_speed_mps, 0), COALESCE(wx_sup.p90_forecast_wind_speed_mps, 0),
        COALESCE(wx_plant.max_forecast_wind_speed_mps, 0), COALESCE(wx_plant.p90_forecast_wind_speed_mps, 0)
      ) >= ${cfg.galeShutdownCutoff}
        THEN '${C.DISRUPTION_DRIVER.FACILITY_GALE_OPERATIONS_SHUTDOWN}'
      WHEN GREATEST(COALESCE(wx_sup.max_forecast_wind_speed_mps, 0), COALESCE(wx_sup.p90_forecast_wind_speed_mps, 0)) >= ${cfg.highWindCutoff}
        THEN '${C.DISRUPTION_DRIVER.SUPPLIER_HIGH_SUSTAINED_WIND_RISK}'
      WHEN GREATEST(COALESCE(wx_plant.max_forecast_wind_speed_mps, 0), COALESCE(wx_plant.p90_forecast_wind_speed_mps, 0)) >= ${cfg.highWindCutoff}
        THEN '${C.DISRUPTION_DRIVER.PLANT_HIGH_SUSTAINED_WIND_RISK}'
      WHEN GREATEST(
        COALESCE(wx_sup.max_1hr_precipitation_mm, 0), COALESCE(wx_sup.max_1hr_p90_precipitation_mm, 0),
        COALESCE(wx_plant.max_1hr_precipitation_mm, 0), COALESCE(wx_plant.max_1hr_p90_precipitation_mm, 0)
      ) >= ${cfg.severe1hrPrecipCutoff}
        OR GREATEST(
          COALESCE(wx_sup.total_forecast_precipitation_mm, 0),
          COALESCE(wx_plant.total_forecast_precipitation_mm, 0)
        ) >= ${cfg.severeCumulativePrecipCutoff}
        THEN '${C.DISRUPTION_DRIVER.HEAVY_CONVECTIVE_STORM_FLOOD_RISK}'
      WHEN GREATEST(
        COALESCE(wx_sup.max_forecast_wind_speed_mps, 0), COALESCE(wx_sup.p90_forecast_wind_speed_mps, 0),
        COALESCE(wx_plant.max_forecast_wind_speed_mps, 0), COALESCE(wx_plant.p90_forecast_wind_speed_mps, 0)
      ) >= ${cfg.moderateWindCutoff}
        THEN '${C.DISRUPTION_DRIVER.MODERATE_FACILITY_WIND_ADVISORY}'
      WHEN (
        LEAST(COALESCE(wx_sup.min_forecast_temperature_celsius, 15.0), COALESCE(wx_sup.p10_forecast_temperature_celsius, 15.0)) <= ${cfg.freezingTempCutoff}
        AND COALESCE(wx_sup.total_forecast_precipitation_mm, 0) >= ${cfg.freezingPrecipMinMm}
      ) OR (
        LEAST(COALESCE(wx_plant.min_forecast_temperature_celsius, 15.0), COALESCE(wx_plant.p10_forecast_temperature_celsius, 15.0)) <= ${cfg.freezingTempCutoff}
        AND COALESCE(wx_plant.total_forecast_precipitation_mm, 0) >= ${cfg.freezingPrecipMinMm}
      )
        THEN '${C.DISRUPTION_DRIVER.FREEZING_PRECIPITATION_ICING_ADVISORY}'
      WHEN GREATEST(
        COALESCE(wx_sup.max_1hr_precipitation_mm, 0), COALESCE(wx_sup.max_1hr_p90_precipitation_mm, 0),
        COALESCE(wx_plant.max_1hr_precipitation_mm, 0), COALESCE(wx_plant.max_1hr_p90_precipitation_mm, 0)
      ) >= ${cfg.moderate1hrPrecipCutoff}
        OR GREATEST(
          COALESCE(wx_sup.total_forecast_precipitation_mm, 0),
          COALESCE(wx_plant.total_forecast_precipitation_mm, 0)
        ) >= ${cfg.moderateCumulativePrecipCutoff}
        THEN '${C.DISRUPTION_DRIVER.MODERATE_HEAVY_RAIN_ADVISORY}'
      WHEN LEAST(COALESCE(wx_sup.min_forecast_temperature_celsius, 15.0), COALESCE(wx_plant.min_forecast_temperature_celsius, 15.0)) <= ${cfg.freezingTempCutoff}
        THEN '${C.DISRUPTION_DRIVER.COLD_DRY_WINTER_CONDITIONS_NORMAL}'
      WHEN GREATEST(COALESCE(wx_sup.total_forecast_precipitation_mm, 0), COALESCE(wx_plant.total_forecast_precipitation_mm, 0)) >= ${cfg.seasonalRainMinMm}
        THEN '${C.DISRUPTION_DRIVER.SEASONAL_RAIN_WITHIN_OPERATING_LIMITS}'
      WHEN GREATEST(COALESCE(wx_sup.max_forecast_wind_speed_mps, 0), COALESCE(wx_plant.max_forecast_wind_speed_mps, 0)) >= ${cfg.moderateBreezeCutoff}
        THEN '${C.DISRUPTION_DRIVER.MODERATE_BREEZE_WITHIN_OPERATING_LIMITS}'
      ELSE '${C.DISRUPTION_DRIVER.FAVORABLE_CALM_WEATHER_CONDITIONS}'
    END AS primary_weather_disruption_driver
  FROM
    facility_routes_geocoded AS r
  LEFT JOIN
    node_weather_summary AS wx_sup
    ON COALESCE(r.delivery_status, '') != '${C.DELIVERY_STATUS.DELIVERED}'
   AND r.supplier_latitude = wx_sup.node_lat
   AND r.supplier_longitude = wx_sup.node_lon
  LEFT JOIN
    node_weather_summary AS wx_plant
    ON COALESCE(r.delivery_status, '') != '${C.DELIVERY_STATUS.DELIVERED}'
   AND r.plant_latitude = wx_plant.node_lat
   AND r.plant_longitude = wx_plant.node_lon
),

facility_routes_scored AS (
  SELECT
    r.*,
    ST_GEOGPOINT(CAST(r.supplier_longitude AS FLOAT64), CAST(r.supplier_latitude AS FLOAT64)) AS supplier_geom,
    ST_GEOGPOINT(CAST(r.plant_longitude AS FLOAT64), CAST(r.plant_latitude AS FLOAT64)) AS plant_geom,
    CONCAT(r.supplier_country, ':', COALESCE(r.supplier_city, r.supplier), '->', r.plant_country, ':', COALESCE(r.plant_city, r.target_location)) AS facility_to_facility_corridor,
    CONCAT(r.supplier_country, '->', r.plant_country) AS country_trade_lane,
    CASE WHEN r.supplier_country != r.plant_country THEN TRUE ELSE FALSE END AS is_cross_border_shipment,

    -- Node 1: Supplier / Dispatch Facility Weather Exposure Tier
    ${wxCommon.buildFacilityWeatherExposureTierSql(
      {
        maxWindExpr: "r.supplier_max_wind_speed_mps",
        p90WindExpr: "r.supplier_p90_wind_speed_mps",
        max1hrPrecipExpr: "r.supplier_max_1hr_precip_mm",
        p90Max1hrPrecipExpr: "r.supplier_p90_max_1hr_precip_mm",
        totalPrecipExpr: "r.supplier_total_precip_mm",
        minTempExpr: "r.supplier_min_temp_celsius",
        p10TempExpr: "r.supplier_p10_temp_celsius",
        deliveredExpr: `COALESCE(r.delivery_status, '') = '${C.DELIVERY_STATUS.DELIVERED}'`,
        activeHorizonExpr: wxCommon.buildForecastHorizonOverlapSql("r.shipment_dispatch_base_date", "r.actual_delivery_date", "r.weather_forecast_init_time", cfg),
      },
      cfg
    )} AS supplier_weather_exposure_tier,

    -- Node 2: Receiving SAP Plant Weather Exposure Tier
    ${wxCommon.buildFacilityWeatherExposureTierSql(
      {
        maxWindExpr: "r.plant_max_wind_speed_mps",
        p90WindExpr: "r.plant_p90_wind_speed_mps",
        max1hrPrecipExpr: "r.plant_max_1hr_precip_mm",
        p90Max1hrPrecipExpr: "r.plant_p90_max_1hr_precip_mm",
        totalPrecipExpr: "r.plant_total_precip_mm",
        minTempExpr: "r.plant_min_temp_celsius",
        p10TempExpr: "r.plant_p10_temp_celsius",
        deliveredExpr: `COALESCE(r.delivery_status, '') = '${C.DELIVERY_STATUS.DELIVERED}'`,
        activeHorizonExpr: wxCommon.buildForecastHorizonOverlapSql("r.shipment_dispatch_base_date", "r.actual_delivery_date", "r.weather_forecast_init_time", cfg),
      },
      cfg
    )} AS plant_weather_exposure_tier,

    -- Composite Weather Exposure Tier
    ${wxCommon.buildCompositeWeatherExposureTierSql("r.primary_weather_disruption_driver")} AS composite_weather_exposure_tier,

    -- WeatherNext 3 Ensemble Uncertainty Confidence Level
    ${wxCommon.buildWeatherForecastConfidenceSql(
      "r.route_wind_spread_mps",
      "r.route_temp_spread_c",
      "r.route_precip_spread_mm",
      cfg
    )} AS weather_forecast_confidence_level,

    CASE
      WHEN (COALESCE(r.delivery_status, '') = '${C.DELIVERY_STATUS.DELIVERED}' OR r.actual_delivery_date IS NOT NULL)
        AND r.actual_delivery_date IS NOT NULL
        AND r.shipment_dispatch_base_date IS NOT NULL
        AND DATE_DIFF(r.actual_delivery_date, r.shipment_dispatch_base_date, DAY) BETWEEN 0 AND 365
        THEN ROUND(CAST(DATE_DIFF(r.actual_delivery_date, r.shipment_dispatch_base_date, DAY) AS FLOAT64), 1)
      ELSE ROUND(r.sap_historical_lead_time_days, 1)
    END AS dynamic_transit_days_p50,
    ${wxCommon.buildForecastHorizonOverlapSql(
      "r.shipment_dispatch_base_date",
      "r.actual_delivery_date",
      "r.weather_forecast_init_time",
      cfg
    )} AS _is_within_forecast_horizon,
    CASE
      WHEN COALESCE(r.delivery_status, '') = '${C.DELIVERY_STATUS.DELIVERED}' OR r.actual_delivery_date IS NOT NULL
        THEN CASE
          WHEN r.actual_delivery_date IS NOT NULL
            AND r.shipment_dispatch_base_date IS NOT NULL
            AND DATE_DIFF(r.actual_delivery_date, r.shipment_dispatch_base_date, DAY) BETWEEN 0 AND 365
            THEN ROUND(CAST(DATE_DIFF(r.actual_delivery_date, r.shipment_dispatch_base_date, DAY) AS FLOAT64), 1)
          ELSE ROUND(r.sap_historical_lead_time_days, 1)
        END
      ELSE ROUND(
        r.sap_historical_lead_time_days +
        CASE
          WHEN NOT ${wxCommon.buildForecastHorizonOverlapSql(
            "r.shipment_dispatch_base_date",
            "r.actual_delivery_date",
            "r.weather_forecast_init_time",
            cfg
          )} THEN 0.0
          WHEN ${wxCommon.buildCompositeWeatherExposureTierSql("r.primary_weather_disruption_driver")} = '${C.COMPOSITE_EXPOSURE_TIER.POTENTIAL_ELEVATED_EXPOSURE}'
            THEN ${cfg.elevatedWeatherP90BufferDays}
          WHEN ${wxCommon.buildCompositeWeatherExposureTierSql("r.primary_weather_disruption_driver")} = '${C.COMPOSITE_EXPOSURE_TIER.MODERATE_WEATHER_ADVISORY}'
            THEN ${cfg.moderateWeatherP90BufferDays}
          ELSE 0.0
        END,
        1
      )
    END AS dynamic_transit_days_p90
  FROM
    facility_routes_with_weather AS r
),

facility_routes_with_eta AS (
  SELECT
    s.*,
    CASE
      WHEN COALESCE(s.delivery_status, '') != '${C.DELIVERY_STATUS.DELIVERED}' AND s.actual_delivery_date IS NULL
        THEN GREATEST(DATE_ADD(COALESCE(s.shipment_dispatch_base_date, s.planned_delivery_date, CURRENT_DATE()), INTERVAL CAST(ROUND(s.dynamic_transit_days_p50) AS INT64) DAY), CURRENT_DATE())
      ELSE COALESCE(s.actual_delivery_date, DATE_ADD(s.shipment_dispatch_base_date, INTERVAL CAST(ROUND(s.dynamic_transit_days_p50) AS INT64) DAY))
    END AS dynamic_arrival_expected_p50,
    CASE
      WHEN COALESCE(s.delivery_status, '') != '${C.DELIVERY_STATUS.DELIVERED}' AND s.actual_delivery_date IS NULL
        THEN GREATEST(DATE_ADD(COALESCE(s.shipment_dispatch_base_date, s.planned_delivery_date, CURRENT_DATE()), INTERVAL CAST(ROUND(s.dynamic_transit_days_p90) AS INT64) DAY), CURRENT_DATE())
      ELSE COALESCE(s.actual_delivery_date, DATE_ADD(s.shipment_dispatch_base_date, INTERVAL CAST(ROUND(s.dynamic_transit_days_p90) AS INT64) DAY))
    END AS dynamic_arrival_conservative_p90,
    DATE_DIFF(
      CASE
        WHEN COALESCE(s.delivery_status, '') != '${C.DELIVERY_STATUS.DELIVERED}' AND s.actual_delivery_date IS NULL
          THEN GREATEST(DATE_ADD(COALESCE(s.shipment_dispatch_base_date, s.planned_delivery_date, CURRENT_DATE()), INTERVAL CAST(ROUND(s.dynamic_transit_days_p50) AS INT64) DAY), CURRENT_DATE())
        ELSE COALESCE(s.actual_delivery_date, DATE_ADD(s.shipment_dispatch_base_date, INTERVAL CAST(ROUND(s.dynamic_transit_days_p50) AS INT64) DAY))
      END,
      COALESCE(s.committed_schedule_line_date, s.planned_delivery_date),
      DAY
    ) AS route_delay_variance_days_p50,
    DATE_DIFF(
      CASE
        WHEN COALESCE(s.delivery_status, '') != '${C.DELIVERY_STATUS.DELIVERED}' AND s.actual_delivery_date IS NULL
          THEN GREATEST(DATE_ADD(COALESCE(s.shipment_dispatch_base_date, s.planned_delivery_date, CURRENT_DATE()), INTERVAL CAST(ROUND(s.dynamic_transit_days_p90) AS INT64) DAY), CURRENT_DATE())
        ELSE COALESCE(s.actual_delivery_date, DATE_ADD(s.shipment_dispatch_base_date, INTERVAL CAST(ROUND(s.dynamic_transit_days_p90) AS INT64) DAY))
      END,
      COALESCE(s.committed_schedule_line_date, s.planned_delivery_date),
      DAY
    ) AS route_delay_variance_days_p90
  FROM
    facility_routes_scored AS s
)

SELECT
  -- 1. Delivery & Purchase Order Grain Keys
  s.delivery_document AS delivery_document,
  s.delivery_document_item AS delivery_document_item,
  s.bill_of_lading_bolnr AS bill_of_lading_bolnr,
  s.purchase_order AS purchase_order,
  s.purchase_order_item AS purchase_order_item,
  s.purchase_order_date AS purchase_order_date,
  s.material AS material,
  s.material_description AS material_description,
  s.material_group AS material_group,
  s.material_type AS material_type,
  s.product_group AS product_group,
  s.base_unit AS base_unit,

  -- 2. Node 1: Physical Origin Facility (4-Step SAP Waterfall)
  s.origin_location_type AS origin_location_type,
  s.ordering_supplier AS ordering_supplier,
  s.supplying_supplier AS supplying_supplier,
  s.supplying_plant AS supplying_plant,
  s.supplier AS supplier,
  s.supplier_location_name AS supplier_location_name,
  s.supplier_country AS supplier_country,
  s.supplier_region AS supplier_region,
  s.supplier_city AS supplier_city,
  s.supplier_postal_code AS supplier_postal_code,
  s.supplier_latitude AS supplier_latitude,
  s.supplier_longitude AS supplier_longitude,
  s.supplier_geom AS supplier_geom,

  -- 3. Node 2: Receiving SAP Plant & Storage Location
  s.target_location AS target_location,
  s.storage_location AS storage_location,
  s.plant_location_name AS plant_location_name,
  s.plant_country AS plant_country,
  s.plant_region AS plant_region,
  s.plant_city AS plant_city,
  s.plant_postal_code AS plant_postal_code,
  s.plant_latitude AS plant_latitude,
  s.plant_longitude AS plant_longitude,
  s.plant_geom AS plant_geom,

  -- 4. Corridor, Transport Mode & Company Context
  s.shipping_point AS shipping_point,
  s.route_id AS route_id,
  s.mode_of_transport AS mode_of_transport,
  s.incoterms_classification AS incoterms_classification,
  s.facility_to_facility_corridor AS facility_to_facility_corridor,
  s.country_trade_lane AS country_trade_lane,
  s.is_cross_border_shipment AS is_cross_border_shipment,
  s.purchasing_organization AS purchasing_organization,
  s.company_code AS company_code,
  s.company_code_name AS company_code_name,
  s.company_currency AS company_currency,
  s.document_currency AS document_currency,

  -- 5. Quantities, Financial Value & SAP Execution Status
  s.delivery_quantity AS delivery_quantity,
  s.po_total_ordered_quantity AS po_total_ordered_quantity,
  s.po_cumulative_delivered_quantity AS po_cumulative_delivered_quantity,
  s.po_open_quantity AS po_open_quantity,
  s.is_po_completely_delivered AS is_po_completely_delivered,
  s.quantity_fill_rate_pct AS quantity_fill_rate_pct,
  s.total_po_item_net_amount AS total_po_item_net_amount,
  s.delivery_proportional_net_amount AS delivery_proportional_net_amount,
  s.open_po_net_amount AS open_po_net_amount,
  s.delivery_status AS delivery_status,
  s.sap_execution_milestone_status AS sap_execution_milestone_status,

  -- 6. SAP-Native Lead-Time, OTIF & Reliability Benchmarks (Zero D&B Dependency)
  s.planned_delivery_date AS planned_delivery_date,
  s.committed_schedule_line_date AS committed_schedule_line_date,
  s.actual_delivery_date AS actual_delivery_date,
  s.shipment_dispatch_base_date AS shipment_dispatch_base_date,
  s.delivery_schedule_variance_days AS delivery_schedule_variance_days,
  s.planned_lead_time_days AS planned_lead_time_days,
  s.actual_lead_time_days AS actual_lead_time_days,
  s.lead_time_variance_days AS lead_time_variance_days,
  s.vendor_average_lead_time_days AS vendor_average_lead_time_days,
  s.sap_historical_lead_time_days AS sap_historical_lead_time_days,
  s.sap_supplier_reliability_score AS sap_supplier_reliability_score,
  s.sap_lead_time_volatility_index AS sap_lead_time_volatility_index,
  s.is_on_time_delivery AS is_on_time_delivery,
  s.is_in_full_delivery AS is_in_full_delivery,
  s.is_otif_delivery AS is_otif_delivery,
  s.vendor_on_time_delivery AS vendor_on_time_delivery,
  s.vendor_in_full_delivery AS vendor_in_full_delivery,
  s.vendor_on_time_in_full_delivery AS vendor_on_time_in_full_delivery,
  s.past_due_or_open_items AS past_due_or_open_items,

  -- 7. Google WeatherNext 3 (0.1 deg) 72h Facility Ensemble Telemetry
  s.weather_forecast_init_time AS weather_forecast_init_time,
  s.forecast_horizon_hours AS forecast_horizon_hours,
  s.forecast_latitude AS forecast_latitude,
  s.forecast_longitude AS forecast_longitude,
  s.supplier_max_wind_speed_mps AS supplier_max_wind_speed_mps,
  s.supplier_p90_wind_speed_mps AS supplier_p90_wind_speed_mps,
  s.supplier_min_temp_celsius AS supplier_min_temp_celsius,
  s.supplier_total_precip_mm AS supplier_total_precip_mm,
  s.plant_max_wind_speed_mps AS plant_max_wind_speed_mps,
  s.plant_p90_wind_speed_mps AS plant_p90_wind_speed_mps,
  s.plant_min_temp_celsius AS plant_min_temp_celsius,
  s.plant_total_precip_mm AS plant_total_precip_mm,
  s.avg_forecast_wind_speed_mps AS avg_forecast_wind_speed_mps,
  s.max_forecast_wind_speed_mps AS max_forecast_wind_speed_mps,
  s.p50_forecast_wind_speed_mps AS p50_forecast_wind_speed_mps,
  s.p90_forecast_wind_speed_mps AS p90_forecast_wind_speed_mps,
  s.avg_forecast_temperature_celsius AS avg_forecast_temperature_celsius,
  s.min_forecast_temperature_celsius AS min_forecast_temperature_celsius,
  s.max_forecast_temperature_celsius AS max_forecast_temperature_celsius,
  s.p10_forecast_temperature_celsius AS p10_forecast_temperature_celsius,
  s.p90_forecast_temperature_celsius AS p90_forecast_temperature_celsius,
  s.total_forecast_precipitation_mm AS total_forecast_precipitation_mm,
  s.p90_forecast_precipitation_mm AS p90_forecast_precipitation_mm,
  s.ensemble_wind_spread_sigma AS ensemble_wind_spread_sigma,
  s.ensemble_temp_spread_sigma AS ensemble_temp_spread_sigma,

  -- 8. Facility Weather Exposure Tiers, Confidence & Dynamic P50/P90 ETA
  s.primary_weather_disruption_driver AS primary_weather_disruption_driver,
  s.supplier_weather_exposure_tier AS supplier_weather_exposure_tier,
  s.plant_weather_exposure_tier AS plant_weather_exposure_tier,
  s.composite_weather_exposure_tier AS composite_weather_exposure_tier,
  s.weather_forecast_confidence_level AS weather_forecast_confidence_level,
  s.dynamic_transit_days_p50 AS dynamic_transit_days_p50,
  s.dynamic_arrival_expected_p50 AS dynamic_arrival_expected_p50,
  s.dynamic_transit_days_p90 AS dynamic_transit_days_p90,
  s.dynamic_arrival_conservative_p90 AS dynamic_arrival_conservative_p90,
  s.route_delay_variance_days_p50 AS route_delay_variance_days_p50,
  s.route_delay_variance_days_p90 AS route_delay_variance_days_p90,

  ${wxCommon.buildInboundDeliveryDelayTierSql("s.route_delay_variance_days_p90", cfg)} AS inbound_delivery_delay_tier,

  ROUND(
    CAST(
      CASE
        WHEN NOT COALESCE(s.is_po_completely_delivered, FALSE)
         AND COALESCE(s.sap_execution_milestone_status, '') != '${C.SAP_MILESTONE.GOODS_RECEIPT_POSTED}'
         AND s.route_delay_variance_days_p90 > 0
          THEN s.delivery_proportional_net_amount
        ELSE 0.0
      END AS NUMERIC
    ),
    2
  ) AS open_delivery_spend_past_scheduled_date,

  CASE
    WHEN COALESCE(s.is_po_completely_delivered, FALSE)
      OR COALESCE(s.sap_execution_milestone_status, '') = '${C.SAP_MILESTONE.GOODS_RECEIPT_POSTED}'
      THEN '${C.REVIEW_ACTION.STANDARD_MONITORING}'
    WHEN s._is_within_forecast_horizon
      AND s.supplier_weather_exposure_tier IN (
        '${C.NODE_EXPOSURE_TIER.FACILITY_GALE_SHUTDOWN_EXPOSURE}',
        '${C.NODE_EXPOSURE_TIER.HIGH_SUSTAINED_WIND_ADVISORY}',
        '${C.NODE_EXPOSURE_TIER.HEAVY_PRECIPITATION_ADVISORY}',
        '${C.NODE_EXPOSURE_TIER.FREEZING_SURFACE_ADVISORY}'
      ) AND s.sap_execution_milestone_status = '${C.SAP_MILESTONE.SCHEDULED_PRE_DISPATCH}'
      THEN '${C.REVIEW_ACTION.MONITOR_SUPPLIER_DISPATCH_CONDITIONS}'
    WHEN s._is_within_forecast_horizon
      AND s.plant_weather_exposure_tier IN (
        '${C.NODE_EXPOSURE_TIER.FACILITY_GALE_SHUTDOWN_EXPOSURE}',
        '${C.NODE_EXPOSURE_TIER.HIGH_SUSTAINED_WIND_ADVISORY}',
        '${C.NODE_EXPOSURE_TIER.HEAVY_PRECIPITATION_ADVISORY}',
        '${C.NODE_EXPOSURE_TIER.FREEZING_SURFACE_ADVISORY}'
      )
      THEN '${C.REVIEW_ACTION.ASSESS_PLANT_RECEIVING_CONDITIONS}'
    WHEN s.material_type IN (${cfg.criticalMaterialTypesSql})
         AND s.route_delay_variance_days_p90 >= ${cfg.moderateVarianceDays}
      THEN '${C.REVIEW_ACTION.REVIEW_CRITICAL_MATERIAL_SCHEDULE}'
    WHEN s._is_within_forecast_horizon
      AND s.supplier_weather_exposure_tier IN (
        '${C.NODE_EXPOSURE_TIER.FACILITY_GALE_SHUTDOWN_EXPOSURE}',
        '${C.NODE_EXPOSURE_TIER.HIGH_SUSTAINED_WIND_ADVISORY}',
        '${C.NODE_EXPOSURE_TIER.HEAVY_PRECIPITATION_ADVISORY}'
      )
      THEN '${C.REVIEW_ACTION.MONITOR_SUPPLIER_CORRIDOR_WEATHER}'
    ELSE '${C.REVIEW_ACTION.STANDARD_MONITORING}'
  END AS suggested_review_action
FROM
  facility_routes_with_eta AS s
`
);

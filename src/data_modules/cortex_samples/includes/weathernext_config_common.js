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
 * Shared frozen string constants, customer-configurable filter/threshold extraction,
 * and country ISO mapping helpers for cross-source supply chain weather risk data products:
 *   - cortex_samples.sap_bdc.products.supplier_plant_weather_risk_insights (No D&B required)
 *   - cortex_samples.sap_bdc.products.supplier_inbound_delivery_weather_risk_insights (With D&B)
 */

const sql_helper = require("./sql_helper.js");

const CONSTANTS = Object.freeze({
  ORIGIN_TYPE: Object.freeze({
    MANUAL_PO_ADDRESS_OVERRIDE: "MANUAL_PO_ADDRESS_OVERRIDE",
    GOODS_SUPPLIER_PARTNER_LLIEF: "GOODS_SUPPLIER_PARTNER_LLIEF",
    INTERNAL_SUPPLYING_PLANT_STO: "INTERNAL_SUPPLYING_PLANT_STO",
    ORDERING_SUPPLIER_MASTER: "ORDERING_SUPPLIER_MASTER",
  }),
  TRANSPORT_MODE: Object.freeze({
    AIR: "Air",
    RAIL: "Rail",
    ROAD: "Road",
    OCEAN: "Ocean",
    INTERMODAL: "Intermodal",
    OCEAN_INTERMODAL: "Ocean/Intermodal",
  }),
  DELIVERY_STATUS: Object.freeze({
    DELAYED: "DELAYED",
    DELIVERED: "DELIVERED",
    IN_TRANSIT: "IN_TRANSIT",
  }),
  SAP_MILESTONE: Object.freeze({
    GOODS_RECEIPT_POSTED: "GOODS_RECEIPT_POSTED",
    DISPATCHED_IN_TRANSIT: "DISPATCHED_IN_TRANSIT",
    SCHEDULED_PRE_DISPATCH: "SCHEDULED_PRE_DISPATCH",
  }),
  DNB_MILESTONE: Object.freeze({
    CONTAINER_GATED_OUT: "CONTAINER_GATED_OUT",
    DISCHARGED_AT_PORT: "DISCHARGED_AT_PORT",
    VESSEL_ARRIVED: "VESSEL_ARRIVED",
    IN_TRANSIT_AT_SEA: "IN_TRANSIT_AT_SEA",
    BOOKED_PRE_DEPARTURE: "BOOKED_PRE_DEPARTURE",
  }),
  DNB_JOIN_METHOD: Object.freeze({
    BOL_DIRECT_MATCH: "BOL_DIRECT_MATCH",
    SUPPLIER_HISTORICAL_FALLBACK: "SUPPLIER_HISTORICAL_FALLBACK",
    TRADE_LANE_CORRIDOR_BENCHMARK: "TRADE_LANE_CORRIDOR_BENCHMARK",
    SAP_HISTORICAL_FALLBACK: "SAP_HISTORICAL_FALLBACK",
  }),
  OTIF_STATUS: Object.freeze({
    NOT_APPLICABLE: "NotApplicable",
    NOT_DELAYED: "NotDelayed",
    DELAYED: "Delayed",
    DELIVERED_IN_FULL: "DeliveredInFull",
    NOT_DELIVERED_IN_FULL: "NotDeliveredInFull",
    OTIF: "OTIF",
    NOT_OTIF: "NotOTIF",
    PAST_DUE: "PastDue",
    OPEN: "Open",
  }),
  HARBOR_SIZE: Object.freeze({
    LARGE: "Large",
    MEDIUM: "Medium",
    SMALL: "Small",
  }),
  HARBOR_SHELTER: Object.freeze({
    POOR: "Poor",
    NONE: "None",
  }),
  DISRUPTION_DRIVER: Object.freeze({
    NO_ACTIVE_FORECAST_COVERAGE: "NO_ACTIVE_FORECAST_COVERAGE",
    FACILITY_GALE_OPERATIONS_SHUTDOWN: "FACILITY_GALE_OPERATIONS_SHUTDOWN",
    PORT_BERTH_TIEDOWN_GALE_SHUTDOWN: "PORT_BERTH_TIEDOWN_GALE_SHUTDOWN",
    PORT_CRANE_HIGH_WIND_SHUTDOWN: "PORT_CRANE_HIGH_WIND_SHUTDOWN",
    SUPPLIER_HIGH_SUSTAINED_WIND_RISK: "SUPPLIER_HIGH_SUSTAINED_WIND_RISK",
    PLANT_HIGH_SUSTAINED_WIND_RISK: "PLANT_HIGH_SUSTAINED_WIND_RISK",
    HEAVY_CONVECTIVE_STORM_FLOOD_RISK: "HEAVY_CONVECTIVE_STORM_FLOOD_RISK",
    PORT_HARBOR_SWELL_AND_SHELTER_ADVISORY: "PORT_HARBOR_SWELL_AND_SHELTER_ADVISORY",
    MODERATE_MARITIME_WIND_ADVISORY: "MODERATE_MARITIME_WIND_ADVISORY",
    MODERATE_FACILITY_WIND_ADVISORY: "MODERATE_FACILITY_WIND_ADVISORY",
    FREEZING_PRECIPITATION_ICING_ADVISORY: "FREEZING_PRECIPITATION_ICING_ADVISORY",
    MODERATE_HEAVY_RAIN_ADVISORY: "MODERATE_HEAVY_RAIN_ADVISORY",
    COLD_DRY_WINTER_CONDITIONS_NORMAL: "COLD_DRY_WINTER_CONDITIONS_NORMAL",
    SEASONAL_RAIN_WITHIN_OPERATING_LIMITS: "SEASONAL_RAIN_WITHIN_OPERATING_LIMITS",
    MODERATE_BREEZE_WITHIN_OPERATING_LIMITS: "MODERATE_BREEZE_WITHIN_OPERATING_LIMITS",
    FAVORABLE_CALM_WEATHER_CONDITIONS: "FAVORABLE_CALM_WEATHER_CONDITIONS",
  }),
  NODE_EXPOSURE_TIER: Object.freeze({
    NO_FORECAST_DATA: "NO_FORECAST_DATA",
    FACILITY_GALE_SHUTDOWN_EXPOSURE: "FACILITY_GALE_SHUTDOWN_EXPOSURE",
    PORT_TIEDOWN_SHUTDOWN_EXPOSURE: "PORT_TIEDOWN_SHUTDOWN_EXPOSURE",
    HIGH_SUSTAINED_WIND_ADVISORY: "HIGH_SUSTAINED_WIND_ADVISORY",
    HIGH_WIND_EXPOSURE: "HIGH_WIND_EXPOSURE",
    HEAVY_PRECIPITATION_ADVISORY: "HEAVY_PRECIPITATION_ADVISORY",
    HEAVY_STORM_EXPOSURE: "HEAVY_STORM_EXPOSURE",
    HARBOR_SWELL_ADVISORY: "HARBOR_SWELL_ADVISORY",
    FREEZING_SURFACE_ADVISORY: "FREEZING_SURFACE_ADVISORY",
    MODERATE_WIND_ADVISORY: "MODERATE_WIND_ADVISORY",
    MODERATE_PRECIPITATION_ADVISORY: "MODERATE_PRECIPITATION_ADVISORY",
    MODERATE_RAIN_ADVISORY: "MODERATE_RAIN_ADVISORY",
    NOMINAL: "NOMINAL",
  }),
  COMPOSITE_EXPOSURE_TIER: Object.freeze({
    POTENTIAL_ELEVATED_EXPOSURE: "POTENTIAL_ELEVATED_EXPOSURE",
    MODERATE_WEATHER_ADVISORY: "MODERATE_WEATHER_ADVISORY",
    LOW_EXPOSURE: "LOW_EXPOSURE",
  }),
  FORECAST_CONFIDENCE: Object.freeze({
    NO_FORECAST_DATA: "NO_FORECAST_DATA",
    HIGH_VOLATILITY: "HIGH_VOLATILITY",
    MODERATE_UNCERTAINTY: "MODERATE_UNCERTAINTY",
    HIGH_CONFIDENCE: "HIGH_CONFIDENCE",
  }),
  DELAY_TIER: Object.freeze({
    CRITICAL_VARIANCE: "CRITICAL_VARIANCE",
    MODERATE_VARIANCE: "MODERATE_VARIANCE",
    MINOR_VARIANCE: "MINOR_VARIANCE",
    ON_TIME: "ON_TIME",
  }),
  REVIEW_ACTION: Object.freeze({
    STANDARD_MONITORING: "STANDARD_MONITORING",
    MONITOR_DESTINATION_PORT: "MONITOR_DESTINATION_PORT",
    MONITOR_ORIGIN_PORT_LOADING: "MONITOR_ORIGIN_PORT_LOADING",
    ASSESS_EXTENDED_PORT_DWELL: "ASSESS_EXTENDED_PORT_DWELL",
    MONITOR_SUPPLIER_DISPATCH_CONDITIONS: "MONITOR_SUPPLIER_DISPATCH_CONDITIONS",
    ASSESS_PLANT_RECEIVING_CONDITIONS: "ASSESS_PLANT_RECEIVING_CONDITIONS",
    MONITOR_SUPPLIER_CORRIDOR_WEATHER: "MONITOR_SUPPLIER_CORRIDOR_WEATHER",
    REVIEW_CRITICAL_MATERIAL_SCHEDULE: "REVIEW_CRITICAL_MATERIAL_SCHEDULE",
  }),
  GATEWAY_PORT_UNLOCODES: Object.freeze([
    "CNSHA", "CNNGB", "CNSHK", "CNYTN", "CNGGZ", "CNQIN", "CNTXG", "SGSIN", "NLRTM", "DEHAM", "DEBRE", "BEANR",
    "USLAX", "USLGB", "USNYC", "USSAV", "USHOU", "USSEA", "USOAK", "USCHS", "USORF", "USMSY", "USBAL", "USJAX",
    "BRSSZ", "ESVLC", "ESBCN", "ESALG", "JPYOK", "JPTYO", "JPOSA", "KRPUS", "TWKHH",
    "MYPKG", "THLCH", "VNSGN", "VNHPH", "IDJKT", "IDSUB", "INNSA", "INMAA", "AEJEA", "GBFXT", "GBSOU",
    "FRLEH", "FRMRS", "ITGOA", "PLGDN", "SEGOT", "MXZLO", "MXVER", "CLSAI",
    "COBUN", "COCTG", "PECLL", "ARBUE", "ZADUR", "ZACPT", "AUMEL", "AUSYD", "AUBNE",
    "AUFRE", "CAVAN", "CAMTR", "CAHAL",
  ]),
});

const DEFAULT_COUNTRY_NAME_ISO_MAP = Object.freeze({
  "UNITED STATES": "US", "USA": "US", "GERMANY": "DE", "ITALY": "IT", "BRAZIL": "BR",
  "JAPAN": "JP", "SINGAPORE": "SG", "CHINA": "CN", "TAIWAN": "TW", "NETHERLANDS": "NL",
  "UNITED KINGDOM": "GB", "FRANCE": "FR", "AUSTRALIA": "AU", "CANADA": "CA", "INDIA": "IN",
  "MEXICO": "MX", "SPAIN": "ES", "BELGIUM": "BE", "KOREA, SOUTH": "KR",
  "KOREA, REPUBLIC OF": "KR", "SOUTH KOREA": "KR", "HONG KONG": "HK", "SWITZERLAND": "CH",
  "AUSTRIA": "AT", "SWEDEN": "SE", "POLAND": "PL", "CZECHIA": "CZ", "CZECH REPUBLIC": "CZ",
  "DENMARK": "DK", "NORWAY": "NO", "FINLAND": "FI", "IRELAND": "IE", "PORTUGAL": "PT",
  "GREECE": "GR", "TURKEY": "TR", "TÜRKIYE": "TR", "VIETNAM": "VN", "VIET NAM": "VN",
  "THAILAND": "TH", "MALAYSIA": "MY", "INDONESIA": "ID", "PHILIPPINES": "PH",
  "UNITED ARAB EMIRATES": "AE", "SAUDI ARABIA": "SA", "SOUTH AFRICA": "ZA", "EGYPT": "EG",
  "MOROCCO": "MA", "CHILE": "CL", "COLOMBIA": "CO", "ARGENTINA": "AR", "PERU": "PE",
  "NEW ZEALAND": "NZ", "ISRAEL": "IL", "HUNGARY": "HU", "SLOVAKIA": "SK", "ROMANIA": "RO",
  "MOZAMBIQUE": "MZ",
});

function validateTableIdentifier(tableId, label) {
  const normalized = String(tableId ?? "").trim();
  if (!/^[A-Za-z0-9_.-]+$/.test(normalized)) {
    throw new Error(
      `Invalid table identifier for ${label} ("${normalized}"): must contain only alphanumeric characters, underscores, hyphens, or dots.`
    );
  }
  return normalized;
}

function resolveSourceTable(moduleConfig, depKey, explicitTable, defaultTable) {
  if (explicitTable) {
    return validateTableIdentifier(explicitTable, depKey);
  }
  const tables = moduleConfig?.sources?.[depKey]?.tables;
  if (Array.isArray(tables) && tables.length === 1 && tables[0] && tables[0] !== "dummy_table") {
    return validateTableIdentifier(tables[0], depKey);
  }
  return validateTableIdentifier(defaultTable, depKey);
}

function getWeatherAndScheduleConfig(moduleConfig, tableConfig = {}) {
  const filters = tableConfig?.filters || {};
  const ms = moduleConfig?.moduleSettings || {};
  const sourceTables = { ...(ms.source_tables || {}), ...(filters.source_tables || {}) };
  const varianceThresholds = {
    ...(ms.schedule_variance_thresholds || {}),
    ...(filters.schedule_variance_thresholds || {}),
  };
  const materialFilters = { ...(ms.material_filters || {}), ...(filters.material_filters || {}) };
  const sapFilters = { ...(ms.sap_filters || {}), ...(filters.sap_filters || {}) };
  const weatherThresholds = {
    ...(ms.weather_thresholds || {}),
    ...(filters.weather_thresholds || {}),
  };
  const countryNameIsoOverrides = {
    ...(ms.country_name_iso_overrides || {}),
    ...(filters.country_name_iso_overrides || {}),
  };

  const criticalMaterialTypes =
    filters.critical_material_types ??
    materialFilters.critical_material_types ??
    sapFilters.critical_material_types ??
    ["ROH", "RAW", "HALB"];
  const criticalMaterialTypesSql = sql_helper.formatFilterArray(criticalMaterialTypes);

  const configuredSapClient =
    filters.sap_client !== undefined
      ? filters.sap_client
      : sapFilters.sap_client !== undefined
        ? sapFilters.sap_client
        : ms.sap_client !== undefined
          ? ms.sap_client
          : "100";
  let sapClient = null;
  if (configuredSapClient !== null && String(configuredSapClient).trim() !== "") {
    const rawSapClient = String(configuredSapClient).trim();
    if (!/^[A-Za-z0-9_-]+$/.test(rawSapClient)) {
      throw new Error(
        `Invalid sap_client filter "${rawSapClient}": must contain only alphanumeric characters, underscores, or hyphens.`
      );
    }
    sapClient = rawSapClient;
  }

  const inboundDeliveryCategoriesVbtyp =
    filters.inbound_delivery_categories_vbtyp ??
    sapFilters.inbound_delivery_categories_vbtyp ??
    materialFilters.inbound_delivery_categories_vbtyp ??
    ["7", "E", "V"];
  const inboundDeliveryCategoriesVbtypSql = sql_helper.formatFilterArray(
    inboundDeliveryCategoriesVbtyp
  );

  const oceanIncoterms =
    filters.ocean_incoterms ??
    sapFilters.ocean_incoterms ??
    materialFilters.ocean_incoterms ??
    ["FAS", "FOB", "CFR", "CIF"];
  const oceanIncotermsSql = sql_helper.formatFilterArray(oceanIncoterms);

  const rfn = sql_helper.resolveFiniteNumber;
  const severeCumulativePrecipCutoff = rfn(weatherThresholds.severe_3day_precip_mm, 60.0);
  const moderateCumulativePrecipCutoff = Math.min(
    rfn(
      weatherThresholds.moderate_3day_precip_mm,
      Math.min(25.0, severeCumulativePrecipCutoff * 0.5)
    ),
    severeCumulativePrecipCutoff
  );
  return {
    dnbShippingTable: resolveSourceTable(
      moduleConfig, "dnbShipping", sourceTables.dnb_shipping_table, "shipping_insights"
    ),
    weatherNextTable: resolveSourceTable(
      moduleConfig, "weatherNext", sourceTables.weathernext_table, "weathernext_3_0_0"
    ),
    cityDirectoryTable: validateTableIdentifier(
      sourceTables.city_directory_table || "world_city_directory",
      "city_directory_table"
    ),
    portDirectoryTable: validateTableIdentifier(
      sourceTables.port_directory_table || "world_port_index_directory",
      "port_directory_table"
    ),
    bdcDeliveryHeaderTable: resolveSourceTable(
      moduleConfig, "sapBdcDeliveryHeader", sourceTables.bdc_delivery_header_table, "delivery_header"
    ),
    bdcDeliveryItemTable: resolveSourceTable(
      moduleConfig, "sapBdcDeliveryItem", sourceTables.bdc_delivery_item_table, "delivery_item"
    ),
    minorVarianceDays: rfn(varianceThresholds.minor_variance_days, 1),
    moderateVarianceDays: rfn(varianceThresholds.moderate_variance_days, 3),
    criticalVarianceDays: rfn(varianceThresholds.critical_variance_days, 7),
    moderateWeatherP90BufferDays: rfn(varianceThresholds.moderate_weather_p90_buffer_days, 2.0),
    elevatedWeatherP90BufferDays: rfn(varianceThresholds.elevated_weather_p90_buffer_days, 4.0),
    extendedPortDwellThresholdDays: rfn(varianceThresholds.extended_port_dwell_threshold_days, 4.0),
    criticalMaterialTypes,
    criticalMaterialTypesSql,
    sapClient,
    inboundDeliveryCategoriesVbtyp,
    inboundDeliveryCategoriesVbtypSql,
    oceanIncoterms,
    oceanIncotermsSql,
    gatewayPortUnlocodesSql: sql_helper.formatFilterArray(CONSTANTS.GATEWAY_PORT_UNLOCODES),
    countryNameIsoOverrides,
    forecastHorizonHours: rfn(weatherThresholds.forecast_horizon_hours, 72),
    forecastInitLookbackDays: (() => {
      if (weatherThresholds.forecast_init_lookback_days === null) {
        return null;
      }
      const days = Math.trunc(rfn(weatherThresholds.forecast_init_lookback_days, 7));
      return days > 0 ? days : null;
    })(),
    spatialRadiusMeters: rfn(weatherThresholds.spatial_radius_meters, 25000),
    galeShutdownCutoff: rfn(weatherThresholds.gale_shutdown_wind_mps, 18.0),
    highWindCutoff: rfn(weatherThresholds.high_wind_cutoff_mps, 14.0),
    moderateWindCutoff: rfn(weatherThresholds.moderate_wind_cutoff_mps, 10.5),
    swellWindCutoff: rfn(weatherThresholds.swell_wind_cutoff_mps, 8.5),
    moderateBreezeCutoff: rfn(weatherThresholds.moderate_breeze_wind_mps, 5.5),
    severe1hrPrecipCutoff: rfn(weatherThresholds.severe_1hr_precip_mm, 5.0),
    moderate1hrPrecipCutoff: rfn(weatherThresholds.moderate_1hr_precip_mm, 2.0),
    severeCumulativePrecipCutoff,
    moderateCumulativePrecipCutoff,
    freezingPrecipMinMm: rfn(weatherThresholds.freezing_precip_min_mm, 2.0),
    seasonalRainMinMm: rfn(weatherThresholds.seasonal_rain_min_mm, 3.0),
    freezingTempCutoff: rfn(weatherThresholds.freezing_temp_c, 0.0),
    highWindSpreadCutoff: rfn(weatherThresholds.high_wind_spread_mps, 3.0),
    moderateWindSpreadCutoff: rfn(weatherThresholds.moderate_wind_spread_mps, 2.0),
    highTempSpreadCutoff: rfn(weatherThresholds.high_temp_spread_c, 3.0),
    moderateTempSpreadCutoff: rfn(weatherThresholds.moderate_temp_spread_c, 2.2),
    highPrecipSpreadCutoff: rfn(weatherThresholds.high_precip_spread_mm, 5.0),
    moderatePrecipSpreadCutoff: rfn(weatherThresholds.moderate_precip_spread_mm, 2.0),
  };
}

function buildCountryNameIsoCaseSql(countryNameExpr, customOverrides = {}) {
  const merged = { ...DEFAULT_COUNTRY_NAME_ISO_MAP };
  for (const [k, v] of Object.entries(customOverrides || {})) {
    if (k && v) {
      merged[String(k).toUpperCase().trim()] = String(v).toUpperCase().trim();
    }
  }
  const whenClauses = Object.entries(merged)
    .map(
      ([name, iso]) =>
        `        WHEN '${sql_helper.escapeSqlStringLiteral(name)}' THEN '${sql_helper.escapeSqlStringLiteral(iso)}'`
    )
    .join("\n");
  return `CASE UPPER(TRIM(${countryNameExpr}))\n${whenClauses}\n        ELSE NULL\n      END`;
}

module.exports = {
  CONSTANTS,
  DEFAULT_COUNTRY_NAME_ISO_MAP,
  resolveSourceTable,
  getWeatherAndScheduleConfig,
  buildCountryNameIsoCaseSql,
};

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
const baseProductSource = moduleConfig.sources.supplierPlantWeatherRiskInsights;

const nonTerrestrialMaritimeScopeSql = `idi.mode_of_transport IN (
  '${C.TRANSPORT_MODE.OCEAN}',
  '${C.TRANSPORT_MODE.INTERMODAL}',
  '${C.TRANSPORT_MODE.OCEAN_INTERMODAL}'
) AND idi.origin_country IS DISTINCT FROM idi.target_location_country`;

const maritimeBenchmarkFallbackScopeSql = `(
  dnb_bol.bill_of_lading_nbr IS NOT NULL
  OR (${nonTerrestrialMaritimeScopeSql})
)`;

const resolvedTransitDaysSql = `COALESCE(
  dnb_bol.dnb_historical_transit_days,
  dnb_shipper.dnb_historical_transit_days,
  dnb_lane.dnb_historical_transit_days,
  IF(idi.vendor_average_lead_time_days IS NOT NULL, idi.sap_historical_lead_time_days, NULL),
  IF(${maritimeBenchmarkFallbackScopeSql}, dnb_overall.overall_dnb_transit_days, NULL),
  idi.sap_historical_lead_time_days
)`;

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
WITH ${wxCommon.getPortDirectoryCtes(
  ctx.ref(moduleConfig.targetDatasetId, cfg.portDirectoryTable)
)},

${wxCommon.getCityDirectoryCtes(
  ctx.ref(baseProductSource.projectId, baseProductSource.datasetId, cfg.cityDirectoryTable)
)},

-- Region-to-Nearest-Commercial-Seaport Lookup (maps (country_iso, region_code) to the nearest commercial seaport in the same country)
region_nearest_commercial_port AS (
  SELECT
    country_iso,
    region_code,
    region_port_unlocode
  FROM (
    SELECT
      rh.country_iso,
      rh.region_code,
      p.unlocode AS region_port_unlocode,
      ROW_NUMBER() OVER (
        PARTITION BY rh.country_iso, rh.region_code
        ORDER BY
          -- Priority 0: Regional gateway seaports (e.g. 'CNGGZ', 'CNTXG', 'IDJKT', 'INNSA') within 300 km
          CASE
            WHEN p.unlocode IN (${cfg.gatewayPortUnlocodesSql})
              AND ST_DWITHIN(ST_GEOGPOINT(rh.hub_lon, rh.hub_lat), ST_GEOGPOINT(p.lon, p.lat), 300000)
              THEN 0
            WHEN p.unlocode NOT IN (${cfg.gatewayPortUnlocodesSql})
              AND (
                COALESCE(p.harbor_type, '') = 'Open Roadstead'
                OR p.unlocode IN ('BRTUB', 'ESLPA', 'IDCXP', 'SGJUR')
                OR REGEXP_CONTAINS(LOWER(COALESCE(p.port_city, '')), r'terminal|offshore|oil\b|lng\b|lpg\b|mooring|canaport|hound point|valdez|tubarao|jurong')
              )
              THEN 5
            WHEN p.harbor_size IN ('${C.HARBOR_SIZE.LARGE}', '${C.HARBOR_SIZE.MEDIUM}')
              AND ST_DWITHIN(ST_GEOGPOINT(rh.hub_lon, rh.hub_lat), ST_GEOGPOINT(p.lon, p.lat), 300000)
              THEN 1
            WHEN ST_DWITHIN(ST_GEOGPOINT(rh.hub_lon, rh.hub_lat), ST_GEOGPOINT(p.lon, p.lat), 75000)
              THEN 2
            WHEN p.unlocode IN (${cfg.gatewayPortUnlocodesSql})
              THEN 3
            ELSE 4
          END ASC,
          ST_DISTANCE(ST_GEOGPOINT(rh.hub_lon, rh.hub_lat), ST_GEOGPOINT(p.lon, p.lat)) ASC,
          p.unlocode ASC
      ) AS _rn
    FROM
      city_region_hub AS rh
    INNER JOIN
      unlocode_port_directory AS p
      ON rh.country_iso = p.country_iso
    WHERE
      COALESCE(p.cargo_pier_depth_m, 0.0) > 0.0
      AND rh.hub_lat IS NOT NULL
      AND rh.hub_lon IS NOT NULL
      AND p.lat IS NOT NULL
      AND p.lon IS NOT NULL
  )
  WHERE
    _rn = 1
),

-- D&B base shipment telemetry with NGA World Port Index country resolution and empirical transit/port dwell calculations
dnb_base AS (
  SELECT
    NULLIF(TRIM(CAST(dnb_raw.BOL_NBR AS STRING)), '') AS bill_of_lading_nbr,
    NULLIF(TRIM(CAST(dnb_raw.SHIPPER_DUNS AS STRING)), '') AS shipper_duns,
    NULLIF(TRIM(dnb_raw.SHIPPER_NME), '') AS shipper_name,
    NULLIF(LOWER(TRIM(dnb_raw.SHIPPER_NME)), '') AS shipper_name_key,
    NULLIF(TRIM(dnb_raw.SHIPPER_CITY_NME), '') AS shipper_city,
    NULLIF(TRIM(dnb_raw.SHIPPER_COUNTRY_NME), '') AS shipper_country_name,
    NULLIF(TRIM(dnb_raw.SHIPPER_POSTAL_CODE), '') AS shipper_postal_code,
    NULLIF(TRIM(dnb_raw.CONSIGNEE_NME), '') AS consignee_name,
    NULLIF(TRIM(dnb_raw.CONSIGNEE_CITY_NME), '') AS consignee_city,
    NULLIF(TRIM(dnb_raw.CARRIER_NME), '') AS carrier_name,
    NULLIF(TRIM(dnb_raw.VESSEL_NME), '') AS vessel_name,
    NULLIF(TRIM(dnb_raw.MOVE_TYPE), '') AS move_type,
    NULLIF(TRIM(dnb_raw.DEPARTURE_PORT_UNLOCODE), '') AS departure_port_unlocode,
    NULLIF(TRIM(dnb_raw.DEPARTURE_PORT_CITY_NME), '') AS departure_port_city_name,
    NULLIF(TRIM(dnb_raw.DEPARTURE_PORT_COUNTRY_NME), '') AS departure_port_country_name,
    NULLIF(TRIM(dnb_raw.DESTINATION_PORT_UNLOCODE), '') AS destination_port_unlocode,
    NULLIF(TRIM(dnb_raw.DESTINATION_PORT_CITY_NME), '') AS destination_port_city_name,
    NULLIF(TRIM(dnb_raw.DESTINATION_PORT_COUNTRY_NME), '') AS destination_port_country_name,
    dnb_raw.VESSEL_DEPARTURE_TME AS vessel_departure_time,
    dnb_raw.VESSEL_ARRIVAL_TME AS vessel_arrival_time,
    dnb_raw.VESSEL_UNLOAD_TME AS vessel_unload_time,
    dnb_raw.CONTAINER_GATED_OUT_TME AS container_gated_out_time,
    COALESCE(
      wpi_dest.country_iso,
      SUBSTR(NULLIF(TRIM(dnb_raw.DESTINATION_PORT_UNLOCODE), ''), 1, 2),
      ${wxCommon.buildCountryNameIsoCaseSql("dnb_raw.DESTINATION_PORT_COUNTRY_NME", cfg.countryNameIsoOverrides)}
    ) AS dest_country_iso,
    COALESCE(
      wpi_dep.country_iso,
      SUBSTR(NULLIF(TRIM(dnb_raw.DEPARTURE_PORT_UNLOCODE), ''), 1, 2),
      ${wxCommon.buildCountryNameIsoCaseSql("dnb_raw.DEPARTURE_PORT_COUNTRY_NME", cfg.countryNameIsoOverrides)}
    ) AS dep_country_iso,
    COALESCE(
      ${wxCommon.buildCountryNameIsoCaseSql("dnb_raw.SHIPPER_COUNTRY_NME", cfg.countryNameIsoOverrides)},
      wpi_dep.country_iso,
      SUBSTR(NULLIF(TRIM(dnb_raw.DEPARTURE_PORT_UNLOCODE), ''), 1, 2),
      ${wxCommon.buildCountryNameIsoCaseSql("dnb_raw.DEPARTURE_PORT_COUNTRY_NME", cfg.countryNameIsoOverrides)}
    ) AS shipper_country_iso,
    CASE
      WHEN TIMESTAMP_DIFF(
             COALESCE(dnb_raw.VESSEL_ARRIVAL_TME, dnb_raw.EST_ARRIVAL_TME),
             COALESCE(dnb_raw.VESSEL_DEPARTURE_TME, dnb_raw.EST_DEPARTURE_TME),
             HOUR
           ) BETWEEN 12 AND 2880
        THEN ROUND(
          TIMESTAMP_DIFF(
            COALESCE(dnb_raw.VESSEL_ARRIVAL_TME, dnb_raw.EST_ARRIVAL_TME),
            COALESCE(dnb_raw.VESSEL_DEPARTURE_TME, dnb_raw.EST_DEPARTURE_TME),
            HOUR
          ) / 24.0,
          2
        )
      ELSE NULL
    END AS empirical_transit_days,
    CASE
      WHEN TIMESTAMP_DIFF(dnb_raw.CONTAINER_GATED_OUT_TME, dnb_raw.VESSEL_UNLOAD_TME, HOUR) BETWEEN 1 AND 720
        THEN ROUND(TIMESTAMP_DIFF(dnb_raw.CONTAINER_GATED_OUT_TME, dnb_raw.VESSEL_UNLOAD_TME, HOUR) / 24.0, 2)
      ELSE NULL
    END AS empirical_port_dwell_days,
    CASE
      WHEN dnb_raw.VESSEL_ARRIVAL_TME IS NOT NULL AND dnb_raw.EST_ARRIVAL_TME IS NOT NULL
        THEN CASE WHEN TIMESTAMP_DIFF(dnb_raw.VESSEL_ARRIVAL_TME, dnb_raw.EST_ARRIVAL_TME, HOUR) <= 24 THEN 100.0 ELSE 0.0 END
      ELSE NULL
    END AS is_on_time_arrival_score,
    COALESCE(CAST(dnb_raw.TRANSSHIPMENT_CNT AS FLOAT64), 0.0) AS transshipment_count
  FROM
    ${ctx.ref(moduleConfig.sources.dnbShipping.projectId, moduleConfig.sources.dnbShipping.datasetId, cfg.dnbShippingTable)} AS dnb_raw
  LEFT JOIN
    unlocode_port_directory AS wpi_dest
    ON NULLIF(TRIM(dnb_raw.DESTINATION_PORT_UNLOCODE), '') = wpi_dest.unlocode
  LEFT JOIN
    unlocode_port_directory AS wpi_dep
    ON NULLIF(TRIM(dnb_raw.DEPARTURE_PORT_UNLOCODE), '') = wpi_dep.unlocode
),

-- 1:1 Bill of Lading lookup (strictly 1 row per BOL_NBR)
dnb_by_bol AS (
  SELECT
    s.bill_of_lading_nbr,
    s.rep.shipper_duns AS shipper_duns,
    s.rep.shipper_name AS shipper_name,
    s.rep.shipper_name_key AS shipper_name_key,
    s.rep.shipper_city AS shipper_city,
    s.rep.shipper_country_iso AS shipper_country_iso,
    s.rep.dep_country_iso AS dep_country_iso,
    s.rep.dest_country_iso AS dest_country_iso,
    s.rep.shipper_postal_code AS shipper_postal_code,
    s.rep.consignee_name AS consignee_name,
    s.rep.consignee_city AS consignee_city,
    s.rep.carrier_name AS carrier_name,
    s.rep.move_type AS move_type,
    s.rep.departure_port_unlocode AS departure_port_unlocode,
    s.rep.departure_port_city_name AS departure_port_city_name,
    s.rep.destination_port_unlocode AS destination_port_unlocode,
    s.rep.destination_port_city_name AS destination_port_city_name,
    s.vessel_departure_time,
    s.vessel_arrival_time,
    s.vessel_unload_time,
    s.container_gated_out_time,
    s.dnb_historical_transit_days,
    s.dnb_port_dwell_time_days,
    s.carrier_reliability_score,
    s.trade_lane_risk_index
  FROM (
    SELECT
      b.bill_of_lading_nbr,
      ARRAY_AGG(
        STRUCT(
          b.shipper_duns,
          b.shipper_name,
          b.shipper_name_key,
          b.shipper_city,
          b.shipper_country_iso,
          b.dep_country_iso,
          b.dest_country_iso,
          b.shipper_postal_code,
          b.consignee_name,
          b.consignee_city,
          b.carrier_name,
          b.move_type,
          b.departure_port_unlocode,
          b.departure_port_city_name,
          b.destination_port_unlocode,
          b.destination_port_city_name
        )
        ORDER BY
          CASE
            WHEN b.departure_port_unlocode IS NOT NULL AND b.destination_port_unlocode IS NOT NULL THEN 0
            ELSE 1
          END ASC,
          b.vessel_departure_time DESC NULLS LAST,
          b.vessel_arrival_time DESC NULLS LAST,
          IF(b.carrier_name IS NULL, 1, 0) ASC,
          b.carrier_name ASC
        LIMIT 1
      )[SAFE_OFFSET(0)] AS rep,
      MAX(b.vessel_departure_time) AS vessel_departure_time,
      MAX(b.vessel_arrival_time) AS vessel_arrival_time,
      MAX(b.vessel_unload_time) AS vessel_unload_time,
      MAX(b.container_gated_out_time) AS container_gated_out_time,
      ROUND(AVG(b.empirical_transit_days), 2) AS dnb_historical_transit_days,
      ROUND(AVG(b.empirical_port_dwell_days), 2) AS dnb_port_dwell_time_days,
      ROUND(AVG(b.is_on_time_arrival_score), 1) AS carrier_reliability_score,
      ROUND(LEAST(100.0, GREATEST(5.0, COALESCE(AVG(b.empirical_port_dwell_days), 0.0) * 4.0 + COALESCE(AVG(b.transshipment_count), 0.0) * 10.0)), 1) AS trade_lane_risk_index
    FROM
      dnb_base AS b
    WHERE
      b.bill_of_lading_nbr IS NOT NULL
    GROUP BY
      b.bill_of_lading_nbr
  ) AS s
),

-- 1:1 D&B port city and country metadata lookup per UN/LOCODE
dnb_port_metadata AS (
  SELECT
    port_unlocode,
    APPROX_TOP_COUNT(port_city_name, 1)[SAFE_OFFSET(0)].value AS port_city_name,
    APPROX_TOP_COUNT(port_country_iso, 1)[SAFE_OFFSET(0)].value AS port_country_iso
  FROM (
    SELECT
      departure_port_unlocode AS port_unlocode,
      departure_port_city_name AS port_city_name,
      dep_country_iso AS port_country_iso
    FROM
      dnb_base
    WHERE
      departure_port_unlocode IS NOT NULL
    UNION ALL
    SELECT
      destination_port_unlocode AS port_unlocode,
      destination_port_city_name AS port_city_name,
      dest_country_iso AS port_country_iso
    FROM
      dnb_base
    WHERE
      destination_port_unlocode IS NOT NULL
  )
  GROUP BY
    port_unlocode
),

-- 1:1 Shipper historical lookup per (shipper_name_key, dest_country_iso) aggregated at BOL grain with modal port-pair resolution
dnb_by_shipper AS (
  SELECT
    s.shipper_name_key,
    s.dest_country_iso,
    s.rep.shipper_duns AS shipper_duns,
    s.rep.shipper_name AS shipper_name,
    s.rep.shipper_city AS shipper_city,
    s.rep.shipper_country_iso AS shipper_country_iso,
    s.rep.shipper_postal_code AS shipper_postal_code,
    s.rep.consignee_name AS consignee_name,
    s.rep.consignee_city AS consignee_city,
    s.rep.carrier_name AS carrier_name,
    s.rep.move_type AS move_type,
    s.rep.departure_port_unlocode AS departure_port_unlocode,
    COALESCE(dep_meta.port_city_name, s.rep.fallback_dep_city_name) AS departure_port_city_name,
    s.rep.destination_port_unlocode AS destination_port_unlocode,
    COALESCE(dest_meta.port_city_name, s.rep.fallback_dest_city_name) AS destination_port_city_name,
    s.dnb_historical_transit_days,
    s.dnb_port_dwell_time_days,
    s.carrier_reliability_score,
    s.trade_lane_risk_index
  FROM (
    SELECT
      b.shipper_name_key,
      b.dest_country_iso,
      ARRAY_AGG(
        STRUCT(
          b.shipper_duns,
          b.shipper_name,
          b.shipper_city,
          b.shipper_country_iso,
          b.shipper_postal_code,
          b.consignee_name,
          b.consignee_city,
          b.carrier_name,
          b.move_type,
          b.departure_port_unlocode,
          b.departure_port_city_name AS fallback_dep_city_name,
          b.destination_port_unlocode,
          b.destination_port_city_name AS fallback_dest_city_name
        )
        ORDER BY
          CASE
            WHEN b.departure_port_unlocode IS NOT NULL AND b.destination_port_unlocode IS NOT NULL THEN 0
            WHEN b.departure_port_unlocode IS NOT NULL OR b.destination_port_unlocode IS NOT NULL THEN 1
            ELSE 2
          END ASC,
          b._port_pair_bol_cnt DESC,
          b.vessel_departure_time DESC NULLS LAST,
          b.bill_of_lading_nbr ASC
        LIMIT 1
      )[SAFE_OFFSET(0)] AS rep,
      ROUND(AVG(b.dnb_historical_transit_days), 2) AS dnb_historical_transit_days,
      ROUND(AVG(b.dnb_port_dwell_time_days), 2) AS dnb_port_dwell_time_days,
      ROUND(AVG(b.carrier_reliability_score), 1) AS carrier_reliability_score,
      ROUND(LEAST(100.0, GREATEST(5.0, COALESCE(STDDEV(b.dnb_historical_transit_days), 0.0) * 2.5 + COALESCE(AVG(b.dnb_port_dwell_time_days), 0.0) * 3.0)), 1) AS trade_lane_risk_index
    FROM (
      SELECT
        bol.*,
        COUNT(*) OVER (
          PARTITION BY
            bol.shipper_name_key,
            bol.dest_country_iso,
            bol.departure_port_unlocode,
            bol.destination_port_unlocode
        ) AS _port_pair_bol_cnt
      FROM
        dnb_by_bol AS bol
      WHERE
        bol.shipper_name_key IS NOT NULL
        AND bol.dest_country_iso IS NOT NULL
    ) AS b
    GROUP BY
      b.shipper_name_key,
      b.dest_country_iso
  ) AS s
  LEFT JOIN
    dnb_port_metadata AS dep_meta
    ON s.rep.departure_port_unlocode = dep_meta.port_unlocode
  LEFT JOIN
    dnb_port_metadata AS dest_meta
    ON s.rep.destination_port_unlocode = dest_meta.port_unlocode
),

-- 1:1 Trade-lane origin-to-destination country corridor benchmark (strictly 1 row per (dep_country_iso, dest_country_iso)) aggregated at BOL grain with modal port-pair resolution
dnb_by_dest_country AS (
  SELECT
    c.dep_country_iso,
    c.dest_country_iso,
    c.rep.carrier_name AS carrier_name,
    c.rep.move_type AS move_type,
    c.rep.departure_port_unlocode AS departure_port_unlocode,
    COALESCE(dep_meta.port_city_name, c.rep.fallback_dep_city_name) AS departure_port_city_name,
    COALESCE(dep_meta.port_country_iso, SUBSTR(c.rep.departure_port_unlocode, 1, 2), c.dep_country_iso) AS departure_country_iso,
    c.rep.destination_port_unlocode AS destination_port_unlocode,
    COALESCE(dest_meta.port_city_name, c.rep.fallback_dest_city_name) AS destination_port_city_name,
    c.dnb_historical_transit_days,
    c.dnb_port_dwell_time_days,
    c.carrier_reliability_score,
    c.trade_lane_risk_index
  FROM (
    SELECT
      b.dep_country_iso,
      b.dest_country_iso,
      ARRAY_AGG(
        STRUCT(
          b.carrier_name,
          b.move_type,
          b.departure_port_unlocode,
          b.departure_port_city_name AS fallback_dep_city_name,
          b.destination_port_unlocode,
          b.destination_port_city_name AS fallback_dest_city_name
        )
        ORDER BY
          CASE
            WHEN b.departure_port_unlocode IS NOT NULL AND b.destination_port_unlocode IS NOT NULL THEN 0
            WHEN b.departure_port_unlocode IS NOT NULL OR b.destination_port_unlocode IS NOT NULL THEN 1
            ELSE 2
          END ASC,
          b._port_pair_bol_cnt DESC,
          b.vessel_departure_time DESC NULLS LAST,
          b.bill_of_lading_nbr ASC
        LIMIT 1
      )[SAFE_OFFSET(0)] AS rep,
      ROUND(AVG(b.dnb_historical_transit_days), 2) AS dnb_historical_transit_days,
      ROUND(AVG(b.dnb_port_dwell_time_days), 2) AS dnb_port_dwell_time_days,
      ROUND(AVG(b.carrier_reliability_score), 1) AS carrier_reliability_score,
      ROUND(LEAST(100.0, GREATEST(5.0, COALESCE(STDDEV(b.dnb_historical_transit_days), 0.0) * 2.5 + COALESCE(AVG(b.dnb_port_dwell_time_days), 0.0) * 3.0)), 1) AS trade_lane_risk_index
    FROM (
      SELECT
        bol.*,
        COUNT(*) OVER (
          PARTITION BY
            bol.dep_country_iso,
            bol.dest_country_iso,
            bol.departure_port_unlocode,
            bol.destination_port_unlocode
        ) AS _port_pair_bol_cnt
      FROM
        dnb_by_bol AS bol
      WHERE
        bol.dep_country_iso IS NOT NULL
        AND bol.dest_country_iso IS NOT NULL
        AND bol.departure_port_unlocode IS NOT NULL
        AND bol.destination_port_unlocode IS NOT NULL
    ) AS b
    GROUP BY
      b.dep_country_iso,
      b.dest_country_iso
  ) AS c
  LEFT JOIN
    dnb_port_metadata AS dep_meta
    ON c.rep.departure_port_unlocode = dep_meta.port_unlocode
  LEFT JOIN
    dnb_port_metadata AS dest_meta
    ON c.rep.destination_port_unlocode = dest_meta.port_unlocode
),

-- Dataset-wide empirical D&B shipping benchmarks (strictly 1 row) aggregated at BOL grain
dnb_overall_benchmarks AS (
  SELECT
    ROUND(AVG(b.dnb_historical_transit_days), 2) AS overall_dnb_transit_days,
    ROUND(AVG(b.dnb_port_dwell_time_days), 2) AS overall_dnb_port_dwell_days,
    ROUND(AVG(b.carrier_reliability_score), 1) AS overall_dnb_reliability_score,
    ROUND(LEAST(100.0, GREATEST(5.0, COALESCE(STDDEV(b.dnb_historical_transit_days), 0.0) * 2.5 + COALESCE(AVG(b.dnb_port_dwell_time_days), 0.0) * 3.0)), 1) AS overall_dnb_risk_index
  FROM
    dnb_by_bol AS b
),

-- Base delivery spine sourced directly from the materialized pure-SAP base table (inbound_delivery_insights)
-- enriched at 1:1 grain with the 4-tier D&B Global Shipping Insights waterfall
delivery_routes_base AS (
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
    idi.purchasing_organization,
    idi.company_code,
    idi.company_code_name,
    idi.company_currency,
    idi.document_currency,
    idi.delivery_quantity,
    idi.delivery_base_unit,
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
    idi.delivery_schedule_variance_days,
    idi.planned_lead_time_days,
    idi.actual_lead_time_days,
    idi.lead_time_variance_days,
    idi.vendor_average_lead_time_days,
    idi.is_on_time_delivery,
    idi.is_in_full_delivery,
    idi.is_otif_delivery,
    idi.vendor_on_time_delivery,
    idi.vendor_in_full_delivery,
    idi.vendor_on_time_in_full_delivery,
    idi.past_due_or_open_items,
    idi.shipping_point,
    idi.route_id,

    -- 4-Tier D&B Carrier & Maritime Shipment Telemetry
    COALESCE(
      dnb_bol.carrier_name,
      dnb_shipper.carrier_name,
      dnb_lane.carrier_name,
      CASE
        WHEN dnb_bol.bill_of_lading_nbr IS NULL
          AND idi.mode_of_transport IN (
            '${C.TRANSPORT_MODE.ROAD}',
            '${C.TRANSPORT_MODE.RAIL}',
            '${C.TRANSPORT_MODE.AIR}'
          )
          THEN 'Standard Freight Carrier'
        ELSE 'Standard Ocean Carrier'
      END
    ) AS logistics_carrier_name,
    COALESCE(dnb_bol.move_type, dnb_shipper.move_type, dnb_lane.move_type, 'CY/CY') AS move_type,
    CASE
      WHEN dnb_bol.bill_of_lading_nbr IS NOT NULL THEN '${C.TRANSPORT_MODE.OCEAN}'
      WHEN idi.mode_of_transport IN (
        '${C.TRANSPORT_MODE.AIR}',
        '${C.TRANSPORT_MODE.RAIL}',
        '${C.TRANSPORT_MODE.ROAD}',
        '${C.TRANSPORT_MODE.OCEAN}'
      ) THEN idi.mode_of_transport
      ELSE '${C.TRANSPORT_MODE.OCEAN_INTERMODAL}'
    END AS mode_of_transport,
    ${resolvedTransitDaysSql} AS dnb_historical_transit_days,
    COALESCE(
      dnb_bol.dnb_port_dwell_time_days,
      dnb_shipper.dnb_port_dwell_time_days,
      dnb_lane.dnb_port_dwell_time_days,
      IF(${maritimeBenchmarkFallbackScopeSql}, dnb_overall.overall_dnb_port_dwell_days, 0.0),
      0.0
    ) AS dnb_port_dwell_time_days,
    COALESCE(
      dnb_bol.carrier_reliability_score,
      dnb_shipper.carrier_reliability_score,
      dnb_lane.carrier_reliability_score,
      IF(idi.vendor_average_lead_time_days IS NOT NULL, idi.sap_supplier_reliability_score, NULL),
      IF(${maritimeBenchmarkFallbackScopeSql}, dnb_overall.overall_dnb_reliability_score, NULL),
      idi.sap_supplier_reliability_score
    ) AS carrier_reliability_score,
    COALESCE(
      dnb_bol.trade_lane_risk_index,
      dnb_shipper.trade_lane_risk_index,
      dnb_lane.trade_lane_risk_index,
      IF(idi.vendor_average_lead_time_days IS NOT NULL, idi.sap_lead_time_volatility_index, NULL),
      IF(${maritimeBenchmarkFallbackScopeSql}, dnb_overall.overall_dnb_risk_index, NULL),
      idi.sap_lead_time_volatility_index
    ) AS trade_lane_risk_index,
    dnb_bol.vessel_departure_time AS vessel_departure_time,
    dnb_bol.vessel_arrival_time AS vessel_arrival_time,
    dnb_bol.vessel_unload_time AS vessel_unload_time,
    dnb_bol.container_gated_out_time AS container_gated_out_time,
    CASE
      WHEN dnb_bol.container_gated_out_time IS NOT NULL
        OR idi.actual_goods_movement_date_wadat_ist IS NOT NULL
        OR idi.proof_of_delivery_date_podat IS NOT NULL
        OR idi.delivery_status = '${C.DELIVERY_STATUS.DELIVERED}'
        THEN '${C.DNB_MILESTONE.CONTAINER_GATED_OUT}'
      WHEN dnb_bol.vessel_unload_time IS NOT NULL THEN '${C.DNB_MILESTONE.DISCHARGED_AT_PORT}'
      WHEN dnb_bol.vessel_arrival_time IS NOT NULL THEN '${C.DNB_MILESTONE.VESSEL_ARRIVED}'
      WHEN dnb_bol.vessel_departure_time IS NOT NULL
        OR (
          dnb_bol.bill_of_lading_nbr IS NULL
          AND idi.sap_execution_milestone_status = '${C.SAP_MILESTONE.DISPATCHED_IN_TRANSIT}'
        )
        THEN '${C.DNB_MILESTONE.IN_TRANSIT_AT_SEA}'
      ELSE '${C.DNB_MILESTONE.BOOKED_PRE_DEPARTURE}'
    END AS dnb_observed_milestone_status,
    COALESCE(
      DATE(dnb_bol.vessel_departure_time),
      idi.loading_date_lddat,
      idi.planned_goods_movement_date_wadat,
      DATE_SUB(
        COALESCE(idi.committed_schedule_line_date, idi.planned_delivery_date),
        INTERVAL CAST(ROUND(
          COALESCE(${resolvedTransitDaysSql}, 0.0) +
          COALESCE(
            dnb_bol.dnb_port_dwell_time_days,
            dnb_shipper.dnb_port_dwell_time_days,
            dnb_lane.dnb_port_dwell_time_days,
            IF(${maritimeBenchmarkFallbackScopeSql}, dnb_overall.overall_dnb_port_dwell_days, 0.0),
            0.0
          )
        ) AS INT64) DAY
      ),
      idi.shipment_dispatch_base_date,
      idi.purchase_order_date
    ) AS shipment_dispatch_base_date,
    CASE
      WHEN dnb_bol.bill_of_lading_nbr IS NOT NULL THEN '${C.DNB_JOIN_METHOD.BOL_DIRECT_MATCH}'
      WHEN dnb_shipper.shipper_name_key IS NOT NULL THEN '${C.DNB_JOIN_METHOD.SUPPLIER_HISTORICAL_FALLBACK}'
      WHEN dnb_lane.dest_country_iso IS NOT NULL THEN '${C.DNB_JOIN_METHOD.TRADE_LANE_CORRIDOR_BENCHMARK}'
      ELSE '${C.DNB_JOIN_METHOD.SAP_HISTORICAL_FALLBACK}'
    END AS dnb_join_method,

    -- Point 1: Supplier Location (Origin Facility with D&B fallback)
    idi.supplier,
    COALESCE(
      idi.supplier_name,
      dnb_bol.shipper_name,
      dnb_shipper.shipper_name,
      idi.supplier,
      'Origin Dispatch Facility'
    ) AS supplier_location_name,
    COALESCE(
      idi.origin_country,
      dnb_bol.shipper_country_iso,
      dnb_shipper.shipper_country_iso,
      dnb_lane.departure_country_iso
    ) AS supplier_country,
    idi.origin_region AS raw_supplier_region,
    COALESCE(
      idi.origin_city,
      dnb_bol.shipper_city,
      dnb_shipper.shipper_city,
      dnb_lane.departure_port_city_name
    ) AS supplier_city,
    COALESCE(
      idi.origin_postal_code,
      dnb_bol.shipper_postal_code,
      dnb_shipper.shipper_postal_code
    ) AS supplier_postal_code,

    -- Point 2: Departure Port (UN/LOCODE + City from D&B)
    COALESCE(dnb_bol.departure_port_unlocode, dnb_shipper.departure_port_unlocode, dnb_lane.departure_port_unlocode) AS raw_departure_port_unlocode,
    COALESCE(dnb_bol.departure_port_city_name, dnb_shipper.departure_port_city_name, dnb_lane.departure_port_city_name) AS raw_departure_port_city_name,

    -- Point 3: Destination Port (UN/LOCODE + City from D&B)
    COALESCE(dnb_bol.destination_port_unlocode, dnb_shipper.destination_port_unlocode, dnb_lane.destination_port_unlocode) AS raw_destination_port_unlocode,
    COALESCE(dnb_bol.destination_port_city_name, dnb_shipper.destination_port_city_name, dnb_lane.destination_port_city_name) AS raw_destination_port_city_name,

    -- Point 4: Destination Facility (Receiving SAP Plant + SAP BDC OrganizationAddress)
    idi.target_location,
    COALESCE(idi.target_location_name, idi.target_location, 'Receiving Manufacturing Plant') AS plant_location_name,
    idi.target_location_country AS plant_country,
    idi.target_location_city AS raw_plant_city,
    idi.target_location_postal_code AS plant_postal_code,
    idi.target_location_region AS plant_region,
    COALESCE(dnb_bol.consignee_city, dnb_shipper.consignee_city, idi.target_location_city, dnb_bol.destination_port_city_name, dnb_shipper.destination_port_city_name, dnb_lane.destination_port_city_name) AS dnb_consignee_city
  FROM
    ${ctx.ref(baseProductSource.projectId, baseProductSource.datasetId, "inbound_delivery_insights")} AS idi
  CROSS JOIN
    dnb_overall_benchmarks AS dnb_overall
  LEFT JOIN
    dnb_by_bol AS dnb_bol
    ON idi.bill_of_lading_bolnr IS NOT NULL
   AND TRIM(idi.bill_of_lading_bolnr) = dnb_bol.bill_of_lading_nbr
   AND (
     idi.mode_of_transport IN ('${C.TRANSPORT_MODE.OCEAN}', '${C.TRANSPORT_MODE.INTERMODAL}', '${C.TRANSPORT_MODE.OCEAN_INTERMODAL}')
     OR idi.incoterms_classification IN (${cfg.oceanIncotermsSql})
   )
  LEFT JOIN
    dnb_by_shipper AS dnb_shipper
    ON idi.supplier_name IS NOT NULL
   AND LOWER(TRIM(idi.supplier_name)) = dnb_shipper.shipper_name_key
   AND idi.target_location_country = dnb_shipper.dest_country_iso
   AND ${nonTerrestrialMaritimeScopeSql}
  LEFT JOIN
    dnb_by_dest_country AS dnb_lane
    ON idi.origin_country = dnb_lane.dep_country_iso
   AND idi.target_location_country = dnb_lane.dest_country_iso
   AND ${nonTerrestrialMaritimeScopeSql}
),

-- Resolve coordinates and NGA World Port Index metadata for Departure Port, Destination Port, and Receiving Plant
delivery_routes_geocoded AS (
  SELECT
    rb.* EXCEPT(raw_supplier_region, supplier_city, raw_plant_city),
    COALESCE(
      rb.supplier_city,
      sup_region_hub.hub_city_name,
      sup_country_hub.hub_city_name,
      dep_port.port_city,
      dep_wpi_country.wpi_default_port_city
    ) AS supplier_city,
    COALESCE(
      dep_port.unlocode,
      dep_wpi_country.wpi_default_port_unlocode,
      rb.raw_departure_port_unlocode
    ) AS departure_port_unlocode,
    COALESCE(
      rb.raw_departure_port_city_name,
      dep_port.port_city,
      dep_wpi_country.wpi_default_port_city
    ) AS departure_port_city_name,
    ROUND(CAST(COALESCE(dep_port.lat, dep_wpi_country.wpi_port_lat) AS NUMERIC), 4) AS departure_port_latitude,
    ROUND(CAST(COALESCE(dep_port.lon, dep_wpi_country.wpi_port_lon) AS NUMERIC), 4) AS departure_port_longitude,
    COALESCE(dep_port.harbor_size, dep_wpi_country.harbor_size) AS departure_port_harbor_size,
    COALESCE(dep_port.shelter_afforded, dep_wpi_country.shelter_afforded) AS departure_port_shelter_afforded,
    COALESCE(dep_port.entrance_restriction_swell, dep_wpi_country.entrance_restriction_swell) AS departure_port_swell_restriction,
    COALESCE(dep_port.entrance_restriction_ice, dep_wpi_country.entrance_restriction_ice) AS departure_port_ice_restriction,
    COALESCE(dep_port.entrance_restriction_tide, dep_wpi_country.entrance_restriction_tide) AS departure_port_tide_restriction,
    COALESCE(dep_port.channel_depth_m, dep_wpi_country.channel_depth_m) AS departure_port_channel_depth_m,
    COALESCE(dep_port.cargo_pier_depth_m, dep_wpi_country.cargo_pier_depth_m) AS departure_port_cargo_pier_depth_m,

    COALESCE(
      dest_port.unlocode,
      dest_wpi_country.wpi_default_port_unlocode,
      rb.raw_destination_port_unlocode
    ) AS destination_port_unlocode,
    COALESCE(
      rb.raw_destination_port_city_name,
      dest_port.port_city,
      dest_wpi_country.wpi_default_port_city
    ) AS destination_port_city_name,
    ROUND(CAST(COALESCE(dest_port.lat, dest_wpi_country.wpi_port_lat) AS NUMERIC), 4) AS destination_port_latitude,
    ROUND(CAST(COALESCE(dest_port.lon, dest_wpi_country.wpi_port_lon) AS NUMERIC), 4) AS destination_port_longitude,
    COALESCE(dest_port.harbor_size, dest_wpi_country.harbor_size) AS destination_port_harbor_size,
    COALESCE(dest_port.shelter_afforded, dest_wpi_country.shelter_afforded) AS destination_port_shelter_afforded,
    COALESCE(dest_port.entrance_restriction_swell, dest_wpi_country.entrance_restriction_swell) AS destination_port_swell_restriction,
    COALESCE(dest_port.entrance_restriction_ice, dest_wpi_country.entrance_restriction_ice) AS destination_port_ice_restriction,
    COALESCE(dest_port.entrance_restriction_tide, dest_wpi_country.entrance_restriction_tide) AS destination_port_tide_restriction,
    COALESCE(dest_port.channel_depth_m, dest_wpi_country.channel_depth_m) AS destination_port_channel_depth_m,
    COALESCE(dest_port.cargo_pier_depth_m, dest_wpi_country.cargo_pier_depth_m) AS destination_port_cargo_pier_depth_m,

    COALESCE(
      rb.raw_plant_city,
      rb.dnb_consignee_city,
      plant_region_hub.hub_city_name,
      plant_country_hub.hub_city_name,
      dest_port.port_city,
      dest_wpi_country.wpi_default_port_city
    ) AS plant_city,
    COALESCE(
      rb.dnb_consignee_city,
      rb.raw_plant_city,
      plant_region_hub.hub_city_name,
      plant_country_hub.hub_city_name,
      dest_port.port_city,
      dest_wpi_country.wpi_default_port_city
    ) AS destination_consignee_city,
    ROUND(
      CAST(
        COALESCE(
          plant_city_reg.city_lat,
          plant_city_coord.city_lat,
          plant_wpi_city.wpi_city_lat,
          plant_region_hub.hub_lat,
          plant_country_hub.hub_lat,
          dest_port.lat,
          dest_wpi_country.wpi_port_lat
        ) AS NUMERIC
      ),
      4
    ) AS plant_latitude,
    ROUND(
      CAST(
        COALESCE(
          plant_city_reg.city_lon,
          plant_city_coord.city_lon,
          plant_wpi_city.wpi_city_lon,
          plant_region_hub.hub_lon,
          plant_country_hub.hub_lon,
          dest_port.lon,
          dest_wpi_country.wpi_port_lon
        ) AS NUMERIC
      ),
      4
    ) AS plant_longitude,
    IF(
      COALESCE(dep_port.lat, dep_wpi_country.wpi_port_lat) IS NULL,
      ROUND(
        CAST(
          COALESCE(
            sup_city_reg.city_lat,
            sup_city_cnt.city_lat,
            sup_region_hub.hub_lat,
            sup_country_hub.hub_lat
          ) AS NUMERIC
        ),
        4
      ),
      NULL
    ) AS _supplier_latitude,
    IF(
      COALESCE(dep_port.lat, dep_wpi_country.wpi_port_lat) IS NULL,
      ROUND(
        CAST(
          COALESCE(
            sup_city_reg.city_lon,
            sup_city_cnt.city_lon,
            sup_region_hub.hub_lon,
            sup_country_hub.hub_lon
          ) AS NUMERIC
        ),
        4
      ),
      NULL
    ) AS _supplier_longitude
  FROM
    delivery_routes_base AS rb
  LEFT JOIN
    region_nearest_commercial_port AS sup_region_port
    ON rb.supplier_country = sup_region_port.country_iso
   AND UPPER(TRIM(COALESCE(rb.raw_supplier_region, ''))) = sup_region_port.region_code
  LEFT JOIN
    wpi_country_primary_port AS dep_wpi_country
    ON rb.supplier_country = dep_wpi_country.country_iso
   AND (
     rb.mode_of_transport IN ('${C.TRANSPORT_MODE.OCEAN}', '${C.TRANSPORT_MODE.INTERMODAL}', '${C.TRANSPORT_MODE.OCEAN_INTERMODAL}')
     OR rb.raw_departure_port_unlocode IS NOT NULL
   )
   AND rb.supplier_country IS DISTINCT FROM rb.plant_country
  LEFT JOIN
    unlocode_port_directory AS dep_port
    ON COALESCE(
      rb.raw_departure_port_unlocode,
      IF(dep_wpi_country.wpi_default_port_unlocode IS NOT NULL, COALESCE(sup_region_port.region_port_unlocode, dep_wpi_country.wpi_default_port_unlocode), NULL)
    ) = dep_port.unlocode
  LEFT JOIN
    region_nearest_commercial_port AS plant_region_port
    ON rb.plant_country = plant_region_port.country_iso
   AND UPPER(TRIM(COALESCE(rb.plant_region, ''))) = plant_region_port.region_code
  LEFT JOIN
    wpi_country_primary_port AS dest_wpi_country
    ON rb.plant_country = dest_wpi_country.country_iso
   AND (
     rb.mode_of_transport IN ('${C.TRANSPORT_MODE.OCEAN}', '${C.TRANSPORT_MODE.INTERMODAL}', '${C.TRANSPORT_MODE.OCEAN_INTERMODAL}')
     OR rb.raw_destination_port_unlocode IS NOT NULL
   )
   AND rb.supplier_country IS DISTINCT FROM rb.plant_country
  LEFT JOIN
    unlocode_port_directory AS dest_port
    ON COALESCE(
      rb.raw_destination_port_unlocode,
      IF(dest_wpi_country.wpi_default_port_unlocode IS NOT NULL, COALESCE(plant_region_port.region_port_unlocode, dest_wpi_country.wpi_default_port_unlocode), NULL)
    ) = dest_port.unlocode
  LEFT JOIN
    city_coordinate_directory_by_region AS sup_city_reg
    ON rb.supplier_country = sup_city_reg.country_iso
   AND UPPER(TRIM(COALESCE(rb.raw_supplier_region, ''))) = sup_city_reg.region_code
   AND LOWER(TRIM(COALESCE(rb.supplier_city, ''))) = sup_city_reg.city_key
  LEFT JOIN
    city_coordinate_directory_by_country AS sup_city_cnt
    ON sup_city_reg.city_lat IS NULL
   AND rb.supplier_country = sup_city_cnt.country_iso
   AND LOWER(TRIM(COALESCE(rb.supplier_city, ''))) = sup_city_cnt.city_key
  LEFT JOIN
    city_region_hub AS sup_region_hub
    ON rb.supplier_country = sup_region_hub.country_iso
   AND UPPER(TRIM(COALESCE(rb.raw_supplier_region, ''))) = sup_region_hub.region_code
  LEFT JOIN
    city_country_primary_hub AS sup_country_hub
    ON rb.supplier_country = sup_country_hub.country_iso
  LEFT JOIN
    city_coordinate_directory_by_region AS plant_city_reg
    ON rb.plant_country = plant_city_reg.country_iso
   AND UPPER(TRIM(rb.plant_region)) = plant_city_reg.region_code
   AND LOWER(TRIM(COALESCE(rb.raw_plant_city, rb.dnb_consignee_city))) = plant_city_reg.city_key
  LEFT JOIN
    city_coordinate_directory_by_country AS plant_city_coord
    ON rb.plant_country = plant_city_coord.country_iso
   AND LOWER(TRIM(COALESCE(rb.raw_plant_city, rb.dnb_consignee_city))) = plant_city_coord.city_key
  LEFT JOIN
    wpi_city_coordinates AS plant_wpi_city
    ON rb.plant_country = plant_wpi_city.country_iso
   AND LOWER(TRIM(COALESCE(rb.raw_plant_city, rb.dnb_consignee_city))) = plant_wpi_city.city_key
  LEFT JOIN
    city_region_hub AS plant_region_hub
    ON rb.plant_country = plant_region_hub.country_iso
   AND UPPER(TRIM(COALESCE(rb.plant_region, ''))) = plant_region_hub.region_code
  LEFT JOIN
    city_country_primary_hub AS plant_country_hub
    ON rb.plant_country = plant_country_hub.country_iso
),

-- Extract distinct active route coordinate triplets and distinct active geographic nodes once
distinct_route_triplets AS (
  SELECT DISTINCT
    departure_port_latitude,
    departure_port_longitude,
    destination_port_latitude,
    destination_port_longitude,
    plant_latitude,
    plant_longitude,
    _supplier_latitude,
    _supplier_longitude
  FROM
    delivery_routes_geocoded
  WHERE
    COALESCE(delivery_status, '') != '${C.DELIVERY_STATUS.DELIVERED}'
),

distinct_active_nodes AS (
  SELECT
    coords.node_lat,
    coords.node_lon,
    ST_GEOGPOINT(CAST(coords.node_lon AS FLOAT64), CAST(coords.node_lat AS FLOAT64)) AS node_geom
  FROM (
    SELECT DISTINCT
      pt.node_lat,
      pt.node_lon
    FROM
      distinct_route_triplets AS t,
      UNNEST([
        STRUCT(t.departure_port_latitude AS node_lat, t.departure_port_longitude AS node_lon),
        STRUCT(t.destination_port_latitude AS node_lat, t.destination_port_longitude AS node_lon),
        STRUCT(t.plant_latitude AS node_lat, t.plant_longitude AS node_lon),
        STRUCT(t._supplier_latitude AS node_lat, t._supplier_longitude AS node_lon)
      ]) AS pt
    WHERE
      pt.node_lat IS NOT NULL AND pt.node_lon IS NOT NULL
  ) AS coords
),

${wxCommon.getWeatherNextNodeForecastCtes(
  ctx.ref(moduleConfig.sources.weatherNext.projectId, moduleConfig.sources.weatherNext.datasetId, cfg.weatherNextTable),
  "distinct_active_nodes",
  cfg
)},

-- Single-pass join of node_weather_summary to distinct route triplets so BigQuery scans WeatherNext 3 only once
route_triplet_weather AS (
  SELECT
    t.departure_port_latitude,
    t.departure_port_longitude,
    t.destination_port_latitude,
    t.destination_port_longitude,
    t.plant_latitude,
    t.plant_longitude,
    t._supplier_latitude,
    t._supplier_longitude,
    ANY_VALUE(IF(pt.role = 'DEP' AND wx.node_lat IS NOT NULL, wx, NULL)) AS wx_dep,
    ANY_VALUE(IF(pt.role = 'SUP' AND wx.node_lat IS NOT NULL, wx, NULL)) AS wx_sup,
    IF(
      t.departure_port_latitude IS NOT NULL,
      ANY_VALUE(IF(pt.role = 'DEP' AND wx.node_lat IS NOT NULL, wx, NULL)),
      ANY_VALUE(IF(pt.role = 'SUP' AND wx.node_lat IS NOT NULL, wx, NULL))
    ) AS wx_orig,
    ANY_VALUE(IF(pt.role = 'DEST' AND wx.node_lat IS NOT NULL, wx, NULL)) AS wx_dest,
    ANY_VALUE(IF(pt.role = 'PLANT' AND wx.node_lat IS NOT NULL, wx, NULL)) AS wx_plant
  FROM
    distinct_route_triplets AS t
  CROSS JOIN
    UNNEST([
      STRUCT('DEP' AS role, t.departure_port_latitude AS node_lat, t.departure_port_longitude AS node_lon),
      STRUCT('SUP' AS role, t._supplier_latitude AS node_lat, t._supplier_longitude AS node_lon),
      STRUCT('DEST' AS role, t.destination_port_latitude AS node_lat, t.destination_port_longitude AS node_lon),
      STRUCT('PLANT' AS role, t.plant_latitude AS node_lat, t.plant_longitude AS node_lon)
    ]) AS pt
  LEFT JOIN
    node_weather_summary AS wx
    ON pt.node_lat = wx.node_lat
   AND pt.node_lon = wx.node_lon
  GROUP BY
    1, 2, 3, 4, 5, 6, 7, 8
),

delivery_routes_enriched AS (
  SELECT
    g.delivery_document,
    g.delivery_document_item,
    g.bill_of_lading_bolnr,
    g.purchase_order,
    g.purchase_order_item,
    g.purchase_order_date,
    g.material,
    g.material_description,
    g.material_group,
    g.material_type,
    g.product_group,
    g.base_unit,
    g.purchasing_organization,
    g.company_code,
    g.company_code_name,
    g.company_currency,
    g.document_currency,

    -- Quantities, Backlog & Prorated Value
    g.delivery_quantity,
    g.delivery_base_unit,
    g.po_total_ordered_quantity,
    g.po_cumulative_delivered_quantity,
    g.po_open_quantity,
    g.is_po_completely_delivered,
    g.quantity_fill_rate_pct,
    g.total_po_item_net_amount,
    g.delivery_proportional_net_amount,
    g.open_po_net_amount,
    g.delivery_status,
    g.sap_execution_milestone_status,

    -- Schedule, Lead Times & OTIF KPIs
    g.planned_delivery_date,
    g.committed_schedule_line_date,
    g.actual_delivery_date,
    g.shipment_dispatch_base_date,
    g.delivery_schedule_variance_days,
    g.planned_lead_time_days,
    g.actual_lead_time_days,
    g.lead_time_variance_days,
    g.vendor_average_lead_time_days,
    g.is_on_time_delivery,
    g.is_in_full_delivery,
    g.is_otif_delivery,
    g.vendor_on_time_delivery,
    g.vendor_in_full_delivery,
    g.vendor_on_time_in_full_delivery,
    g.past_due_or_open_items,
    g.shipping_point,
    g.route_id,

    -- Carrier Intelligence
    g.logistics_carrier_name,
    g.move_type,
    g.mode_of_transport,
    g.dnb_historical_transit_days,
    g.dnb_port_dwell_time_days,
    g.carrier_reliability_score,
    g.trade_lane_risk_index,
    g.vessel_departure_time,
    g.vessel_arrival_time,
    g.vessel_unload_time,
    g.container_gated_out_time,
    g.dnb_observed_milestone_status,
    g.dnb_join_method,

    -- 4-Point Route Journey: Origin, Departure Port, Destination Port, Own Plant
    g.supplier,
    g.supplier_location_name,
    g.supplier_country,
    g.supplier_city,
    g.supplier_postal_code,

    g.departure_port_unlocode,
    g.departure_port_city_name,
    g.departure_port_latitude,
    g.departure_port_longitude,
    g.departure_port_harbor_size,
    g.departure_port_shelter_afforded,
    g.departure_port_swell_restriction,
    g.departure_port_ice_restriction,
    g.departure_port_tide_restriction,
    g.departure_port_channel_depth_m,
    g.departure_port_cargo_pier_depth_m,

    g.destination_port_unlocode,
    g.destination_port_city_name,
    g.destination_port_latitude,
    g.destination_port_longitude,
    g.destination_port_harbor_size,
    g.destination_port_shelter_afforded,
    g.destination_port_swell_restriction,
    g.destination_port_ice_restriction,
    g.destination_port_tide_restriction,
    g.destination_port_channel_depth_m,
    g.destination_port_cargo_pier_depth_m,

    g.target_location,
    g.plant_location_name,
    g.plant_country,
    g.plant_city,
    g.plant_postal_code,
    g.plant_region,
    g.destination_consignee_city,
    g.plant_latitude,
    g.plant_longitude,

    -- Worst-Case Route-Wide WeatherNext 3 Ensemble Telemetry across Origin Node (Departure Port or Terrestrial Supplier Fallback), Destination Port, and Receiving Plant
    -- Preserves NULL when all three nodes are NULL (including completed DELIVERED shipments)
    COALESCE(
      rtw.wx_dest.weather_forecast_init_time,
      rtw.wx_orig.weather_forecast_init_time,
      rtw.wx_plant.weather_forecast_init_time
    ) AS weather_forecast_init_time,
    COALESCE(rtw.wx_dest.forecast_latitude, rtw.wx_plant.forecast_latitude, rtw.wx_orig.forecast_latitude) AS forecast_latitude,
    COALESCE(rtw.wx_dest.forecast_longitude, rtw.wx_plant.forecast_longitude, rtw.wx_orig.forecast_longitude) AS forecast_longitude,
    ROUND(CAST(GREATEST(
      COALESCE(rtw.wx_orig.avg_forecast_wind_speed_mps, rtw.wx_dest.avg_forecast_wind_speed_mps, rtw.wx_plant.avg_forecast_wind_speed_mps),
      COALESCE(rtw.wx_dest.avg_forecast_wind_speed_mps, rtw.wx_plant.avg_forecast_wind_speed_mps, rtw.wx_orig.avg_forecast_wind_speed_mps),
      COALESCE(rtw.wx_plant.avg_forecast_wind_speed_mps, rtw.wx_dest.avg_forecast_wind_speed_mps, rtw.wx_orig.avg_forecast_wind_speed_mps)
    ) AS FLOAT64), 2) AS avg_forecast_wind_speed_mps,
    ROUND(CAST(GREATEST(
      COALESCE(rtw.wx_orig.max_forecast_wind_speed_mps, rtw.wx_dest.max_forecast_wind_speed_mps, rtw.wx_plant.max_forecast_wind_speed_mps),
      COALESCE(rtw.wx_dest.max_forecast_wind_speed_mps, rtw.wx_plant.max_forecast_wind_speed_mps, rtw.wx_orig.max_forecast_wind_speed_mps),
      COALESCE(rtw.wx_plant.max_forecast_wind_speed_mps, rtw.wx_dest.max_forecast_wind_speed_mps, rtw.wx_orig.max_forecast_wind_speed_mps)
    ) AS FLOAT64), 2) AS max_forecast_wind_speed_mps,
    ROUND(CAST(GREATEST(
      COALESCE(rtw.wx_orig.p50_forecast_wind_speed_mps, rtw.wx_dest.p50_forecast_wind_speed_mps, rtw.wx_plant.p50_forecast_wind_speed_mps),
      COALESCE(rtw.wx_dest.p50_forecast_wind_speed_mps, rtw.wx_plant.p50_forecast_wind_speed_mps, rtw.wx_orig.p50_forecast_wind_speed_mps),
      COALESCE(rtw.wx_plant.p50_forecast_wind_speed_mps, rtw.wx_dest.p50_forecast_wind_speed_mps, rtw.wx_orig.p50_forecast_wind_speed_mps)
    ) AS FLOAT64), 2) AS p50_forecast_wind_speed_mps,
    ROUND(CAST(GREATEST(
      COALESCE(rtw.wx_orig.p90_forecast_wind_speed_mps, rtw.wx_dest.p90_forecast_wind_speed_mps, rtw.wx_plant.p90_forecast_wind_speed_mps),
      COALESCE(rtw.wx_dest.p90_forecast_wind_speed_mps, rtw.wx_plant.p90_forecast_wind_speed_mps, rtw.wx_orig.p90_forecast_wind_speed_mps),
      COALESCE(rtw.wx_plant.p90_forecast_wind_speed_mps, rtw.wx_dest.p90_forecast_wind_speed_mps, rtw.wx_orig.p90_forecast_wind_speed_mps)
    ) AS FLOAT64), 2) AS p90_forecast_wind_speed_mps,
    ROUND(CAST(COALESCE(rtw.wx_dest.avg_forecast_temperature_celsius, rtw.wx_plant.avg_forecast_temperature_celsius, rtw.wx_orig.avg_forecast_temperature_celsius) AS FLOAT64), 2) AS avg_forecast_temperature_celsius,
    ROUND(CAST(LEAST(
      COALESCE(rtw.wx_plant.min_forecast_temperature_celsius, rtw.wx_dest.min_forecast_temperature_celsius, rtw.wx_orig.min_forecast_temperature_celsius),
      COALESCE(rtw.wx_dest.min_forecast_temperature_celsius, rtw.wx_plant.min_forecast_temperature_celsius, rtw.wx_orig.min_forecast_temperature_celsius),
      COALESCE(rtw.wx_orig.min_forecast_temperature_celsius, rtw.wx_dest.min_forecast_temperature_celsius, rtw.wx_plant.min_forecast_temperature_celsius)
    ) AS FLOAT64), 2) AS min_forecast_temperature_celsius,
    ROUND(CAST(GREATEST(
      COALESCE(rtw.wx_plant.max_forecast_temperature_celsius, rtw.wx_dest.max_forecast_temperature_celsius, rtw.wx_orig.max_forecast_temperature_celsius),
      COALESCE(rtw.wx_dest.max_forecast_temperature_celsius, rtw.wx_plant.max_forecast_temperature_celsius, rtw.wx_orig.max_forecast_temperature_celsius),
      COALESCE(rtw.wx_orig.max_forecast_temperature_celsius, rtw.wx_dest.max_forecast_temperature_celsius, rtw.wx_plant.max_forecast_temperature_celsius)
    ) AS FLOAT64), 2) AS max_forecast_temperature_celsius,
    ROUND(CAST(LEAST(
      COALESCE(rtw.wx_plant.p10_forecast_temperature_celsius, rtw.wx_dest.p10_forecast_temperature_celsius, rtw.wx_orig.p10_forecast_temperature_celsius),
      COALESCE(rtw.wx_dest.p10_forecast_temperature_celsius, rtw.wx_plant.p10_forecast_temperature_celsius, rtw.wx_orig.p10_forecast_temperature_celsius),
      COALESCE(rtw.wx_orig.p10_forecast_temperature_celsius, rtw.wx_dest.p10_forecast_temperature_celsius, rtw.wx_plant.p10_forecast_temperature_celsius)
    ) AS FLOAT64), 2) AS p10_forecast_temperature_celsius,
    ROUND(CAST(GREATEST(
      COALESCE(rtw.wx_plant.p90_forecast_temperature_celsius, rtw.wx_dest.p90_forecast_temperature_celsius, rtw.wx_orig.p90_forecast_temperature_celsius),
      COALESCE(rtw.wx_dest.p90_forecast_temperature_celsius, rtw.wx_plant.p90_forecast_temperature_celsius, rtw.wx_orig.p90_forecast_temperature_celsius),
      COALESCE(rtw.wx_orig.p90_forecast_temperature_celsius, rtw.wx_dest.p90_forecast_temperature_celsius, rtw.wx_plant.p90_forecast_temperature_celsius)
    ) AS FLOAT64), 2) AS p90_forecast_temperature_celsius,
    ROUND(CAST(GREATEST(
      COALESCE(rtw.wx_orig.total_forecast_precipitation_mm, rtw.wx_dest.total_forecast_precipitation_mm, rtw.wx_plant.total_forecast_precipitation_mm),
      COALESCE(rtw.wx_dest.total_forecast_precipitation_mm, rtw.wx_plant.total_forecast_precipitation_mm, rtw.wx_orig.total_forecast_precipitation_mm),
      COALESCE(rtw.wx_plant.total_forecast_precipitation_mm, rtw.wx_dest.total_forecast_precipitation_mm, rtw.wx_orig.total_forecast_precipitation_mm)
    ) AS FLOAT64), 2) AS total_forecast_precipitation_mm,
    ROUND(CAST(GREATEST(
      COALESCE(rtw.wx_orig.p90_forecast_precipitation_mm, rtw.wx_dest.p90_forecast_precipitation_mm, rtw.wx_plant.p90_forecast_precipitation_mm),
      COALESCE(rtw.wx_dest.p90_forecast_precipitation_mm, rtw.wx_plant.p90_forecast_precipitation_mm, rtw.wx_orig.p90_forecast_precipitation_mm),
      COALESCE(rtw.wx_plant.p90_forecast_precipitation_mm, rtw.wx_dest.p90_forecast_precipitation_mm, rtw.wx_orig.p90_forecast_precipitation_mm)
    ) AS FLOAT64), 2) AS p90_forecast_precipitation_mm,
    ROUND(CAST(GREATEST(
      COALESCE(rtw.wx_orig.ensemble_wind_spread_sigma, rtw.wx_dest.ensemble_wind_spread_sigma, rtw.wx_plant.ensemble_wind_spread_sigma),
      COALESCE(rtw.wx_dest.ensemble_wind_spread_sigma, rtw.wx_plant.ensemble_wind_spread_sigma, rtw.wx_orig.ensemble_wind_spread_sigma),
      COALESCE(rtw.wx_plant.ensemble_wind_spread_sigma, rtw.wx_dest.ensemble_wind_spread_sigma, rtw.wx_orig.ensemble_wind_spread_sigma)
    ) AS FLOAT64), 2) AS ensemble_wind_spread_sigma,
    ROUND(CAST(GREATEST(
      COALESCE(rtw.wx_plant.ensemble_temp_spread_sigma, rtw.wx_dest.ensemble_temp_spread_sigma, rtw.wx_orig.ensemble_temp_spread_sigma),
      COALESCE(rtw.wx_dest.ensemble_temp_spread_sigma, rtw.wx_plant.ensemble_temp_spread_sigma, rtw.wx_orig.ensemble_temp_spread_sigma),
      COALESCE(rtw.wx_orig.ensemble_temp_spread_sigma, rtw.wx_dest.ensemble_temp_spread_sigma, rtw.wx_plant.ensemble_temp_spread_sigma)
    ) AS FLOAT64), 2) AS ensemble_temp_spread_sigma,

    -- Separate Node-Specific WeatherNext 3 Metrics for Origin Port, Destination Port, and Receiving Plant
    rtw.wx_dep.max_forecast_wind_speed_mps AS dep_port_max_wind_mps,
    rtw.wx_dep.p90_forecast_wind_speed_mps AS dep_port_p90_wind_mps,
    rtw.wx_dep.total_forecast_precipitation_mm AS dep_port_total_precip_mm,
    rtw.wx_dep.max_1hr_precipitation_mm AS dep_port_max_1hr_precip_mm,
    rtw.wx_dep.max_1hr_p90_precipitation_mm AS dep_port_p90_max_1hr_precip_mm,
    rtw.wx_dest.max_forecast_wind_speed_mps AS dest_port_max_wind_mps,
    rtw.wx_dest.p90_forecast_wind_speed_mps AS dest_port_p90_wind_mps,
    rtw.wx_dest.total_forecast_precipitation_mm AS dest_port_total_precip_mm,
    rtw.wx_dest.max_1hr_precipitation_mm AS dest_port_max_1hr_precip_mm,
    rtw.wx_dest.max_1hr_p90_precipitation_mm AS dest_port_p90_max_1hr_precip_mm,
    rtw.wx_plant.max_forecast_wind_speed_mps AS plant_max_wind_mps,
    rtw.wx_plant.p90_forecast_wind_speed_mps AS plant_p90_wind_mps,
    rtw.wx_plant.min_forecast_temperature_celsius AS plant_min_temp_c,
    rtw.wx_plant.p10_forecast_temperature_celsius AS plant_p10_temp_c,
    rtw.wx_plant.max_forecast_temperature_celsius AS plant_max_temp_c,
    rtw.wx_plant.p90_forecast_temperature_celsius AS plant_p90_temp_c,
    rtw.wx_plant.total_forecast_precipitation_mm AS plant_total_precip_mm,
    rtw.wx_plant.max_1hr_precipitation_mm AS plant_max_1hr_precip_mm,
    rtw.wx_plant.max_1hr_p90_precipitation_mm AS plant_p90_max_1hr_precip_mm,
    rtw.wx_sup.max_forecast_wind_speed_mps AS _sup_max_wind_mps,
    rtw.wx_sup.p90_forecast_wind_speed_mps AS _sup_p90_wind_mps,
    rtw.wx_sup.min_forecast_temperature_celsius AS _sup_min_temp_c,
    rtw.wx_sup.p10_forecast_temperature_celsius AS _sup_p10_temp_c,
    rtw.wx_sup.total_forecast_precipitation_mm AS _sup_total_precip_mm,
    rtw.wx_sup.max_1hr_precipitation_mm AS _sup_max_1hr_precip_mm,
    rtw.wx_sup.max_1hr_p90_precipitation_mm AS _sup_p90_max_1hr_precip_mm,
    CAST(GREATEST(
      COALESCE(rtw.wx_orig.max_wind_spread_mps, rtw.wx_dest.max_wind_spread_mps, rtw.wx_plant.max_wind_spread_mps),
      COALESCE(rtw.wx_dest.max_wind_spread_mps, rtw.wx_plant.max_wind_spread_mps, rtw.wx_orig.max_wind_spread_mps),
      COALESCE(rtw.wx_plant.max_wind_spread_mps, rtw.wx_dest.max_wind_spread_mps, rtw.wx_orig.max_wind_spread_mps)
    ) AS FLOAT64) AS route_wind_spread_mps,
    CAST(GREATEST(
      COALESCE(rtw.wx_plant.ensemble_temp_spread_sigma, rtw.wx_dest.ensemble_temp_spread_sigma, rtw.wx_orig.ensemble_temp_spread_sigma),
      COALESCE(rtw.wx_dest.ensemble_temp_spread_sigma, rtw.wx_plant.ensemble_temp_spread_sigma, rtw.wx_orig.ensemble_temp_spread_sigma),
      COALESCE(rtw.wx_orig.ensemble_temp_spread_sigma, rtw.wx_dest.ensemble_temp_spread_sigma, rtw.wx_plant.ensemble_temp_spread_sigma)
    ) AS FLOAT64) AS route_temp_spread_c,
    CAST(GREATEST(
      COALESCE(rtw.wx_orig.precip_p90_spread_mm, rtw.wx_dest.precip_p90_spread_mm, rtw.wx_plant.precip_p90_spread_mm),
      COALESCE(rtw.wx_dest.precip_p90_spread_mm, rtw.wx_plant.precip_p90_spread_mm, rtw.wx_orig.precip_p90_spread_mm),
      COALESCE(rtw.wx_plant.precip_p90_spread_mm, rtw.wx_dest.precip_p90_spread_mm, rtw.wx_orig.precip_p90_spread_mm)
    ) AS FLOAT64) AS route_precip_spread_mm,

    -- Primary Projected Weather Disruption Driver across Route Nodes (Origin Port or Terrestrial Supplier Fallback, Destination Port, Receiving Plant) & NGA WPI Harbor Restrictions
    CASE
      WHEN COALESCE(g.delivery_status, '') = '${C.DELIVERY_STATUS.DELIVERED}'
        THEN '${C.DISRUPTION_DRIVER.FAVORABLE_CALM_WEATHER_CONDITIONS}'
      WHEN rtw.wx_orig.weather_forecast_init_time IS NULL
       AND rtw.wx_dest.weather_forecast_init_time IS NULL
       AND rtw.wx_plant.weather_forecast_init_time IS NULL
        THEN '${C.DISRUPTION_DRIVER.NO_ACTIVE_FORECAST_COVERAGE}'
      WHEN NOT ${wxCommon.buildForecastHorizonOverlapSql(
          "g.shipment_dispatch_base_date",
          "g.actual_delivery_date",
          "COALESCE(rtw.wx_dest.weather_forecast_init_time, rtw.wx_orig.weather_forecast_init_time, rtw.wx_plant.weather_forecast_init_time)",
          cfg
        )}
        THEN '${C.DISRUPTION_DRIVER.FAVORABLE_CALM_WEATHER_CONDITIONS}'
      WHEN GREATEST(
        COALESCE(rtw.wx_dep.max_forecast_wind_speed_mps, 0),
        COALESCE(rtw.wx_dest.max_forecast_wind_speed_mps, 0),
        COALESCE(rtw.wx_dep.p90_forecast_wind_speed_mps, 0),
        COALESCE(rtw.wx_dest.p90_forecast_wind_speed_mps, 0)
      ) >= ${cfg.galeShutdownCutoff}
        THEN '${C.DISRUPTION_DRIVER.PORT_BERTH_TIEDOWN_GALE_SHUTDOWN}'
      WHEN g.departure_port_latitude IS NULL
       AND GREATEST(
         COALESCE(rtw.wx_sup.max_forecast_wind_speed_mps, 0),
         COALESCE(rtw.wx_sup.p90_forecast_wind_speed_mps, 0),
         COALESCE(rtw.wx_plant.max_forecast_wind_speed_mps, 0),
         COALESCE(rtw.wx_plant.p90_forecast_wind_speed_mps, 0)
       ) >= ${cfg.galeShutdownCutoff}
        THEN '${C.DISRUPTION_DRIVER.FACILITY_GALE_OPERATIONS_SHUTDOWN}'
      WHEN GREATEST(
        COALESCE(rtw.wx_dep.max_forecast_wind_speed_mps, 0),
        COALESCE(rtw.wx_dest.max_forecast_wind_speed_mps, 0),
        COALESCE(rtw.wx_dep.p90_forecast_wind_speed_mps, 0),
        COALESCE(rtw.wx_dest.p90_forecast_wind_speed_mps, 0)
      ) >= ${cfg.highWindCutoff}
        THEN '${C.DISRUPTION_DRIVER.PORT_CRANE_HIGH_WIND_SHUTDOWN}'
      WHEN GREATEST(
        COALESCE(rtw.wx_sup.max_forecast_wind_speed_mps, 0),
        COALESCE(rtw.wx_sup.p90_forecast_wind_speed_mps, 0)
      ) >= ${cfg.highWindCutoff}
        THEN '${C.DISRUPTION_DRIVER.SUPPLIER_HIGH_SUSTAINED_WIND_RISK}'
      WHEN GREATEST(COALESCE(rtw.wx_plant.max_forecast_wind_speed_mps, 0), COALESCE(rtw.wx_plant.p90_forecast_wind_speed_mps, 0)) >= ${cfg.highWindCutoff}
        THEN '${C.DISRUPTION_DRIVER.PLANT_HIGH_SUSTAINED_WIND_RISK}'
      WHEN GREATEST(
        COALESCE(rtw.wx_orig.max_1hr_precipitation_mm, 0),
        COALESCE(rtw.wx_dest.max_1hr_precipitation_mm, 0),
        COALESCE(rtw.wx_plant.max_1hr_precipitation_mm, 0),
        COALESCE(rtw.wx_orig.max_1hr_p90_precipitation_mm, 0),
        COALESCE(rtw.wx_dest.max_1hr_p90_precipitation_mm, 0),
        COALESCE(rtw.wx_plant.max_1hr_p90_precipitation_mm, 0)
      ) >= ${cfg.severe1hrPrecipCutoff}
        OR GREATEST(COALESCE(rtw.wx_orig.total_forecast_precipitation_mm, 0), COALESCE(rtw.wx_dest.total_forecast_precipitation_mm, 0), COALESCE(rtw.wx_plant.total_forecast_precipitation_mm, 0)) >= ${cfg.severeCumulativePrecipCutoff}
        THEN '${C.DISRUPTION_DRIVER.HEAVY_CONVECTIVE_STORM_FLOOD_RISK}'
      WHEN (
        (GREATEST(COALESCE(rtw.wx_dep.max_forecast_wind_speed_mps, 0), COALESCE(rtw.wx_dep.p90_forecast_wind_speed_mps, 0)) >= ${cfg.swellWindCutoff} AND (COALESCE(g.departure_port_swell_restriction, FALSE) OR g.departure_port_shelter_afforded IN ('${C.HARBOR_SHELTER.POOR}', '${C.HARBOR_SHELTER.NONE}')))
        OR (GREATEST(COALESCE(rtw.wx_dest.max_forecast_wind_speed_mps, 0), COALESCE(rtw.wx_dest.p90_forecast_wind_speed_mps, 0)) >= ${cfg.swellWindCutoff} AND (COALESCE(g.destination_port_swell_restriction, FALSE) OR g.destination_port_shelter_afforded IN ('${C.HARBOR_SHELTER.POOR}', '${C.HARBOR_SHELTER.NONE}')))
      )
        THEN '${C.DISRUPTION_DRIVER.PORT_HARBOR_SWELL_AND_SHELTER_ADVISORY}'
      WHEN GREATEST(
        COALESCE(rtw.wx_dep.max_forecast_wind_speed_mps, 0),
        COALESCE(rtw.wx_dest.max_forecast_wind_speed_mps, 0),
        COALESCE(rtw.wx_dep.p90_forecast_wind_speed_mps, 0),
        COALESCE(rtw.wx_dest.p90_forecast_wind_speed_mps, 0)
      ) >= ${cfg.moderateWindCutoff}
        THEN '${C.DISRUPTION_DRIVER.MODERATE_MARITIME_WIND_ADVISORY}'
      WHEN g.departure_port_latitude IS NULL
       AND GREATEST(
         COALESCE(rtw.wx_sup.max_forecast_wind_speed_mps, 0),
         COALESCE(rtw.wx_sup.p90_forecast_wind_speed_mps, 0),
         COALESCE(rtw.wx_plant.max_forecast_wind_speed_mps, 0),
         COALESCE(rtw.wx_plant.p90_forecast_wind_speed_mps, 0)
       ) >= ${cfg.moderateWindCutoff}
        THEN '${C.DISRUPTION_DRIVER.MODERATE_FACILITY_WIND_ADVISORY}'
      WHEN (
        (LEAST(COALESCE(rtw.wx_plant.min_forecast_temperature_celsius, 15.0), COALESCE(rtw.wx_plant.p10_forecast_temperature_celsius, 15.0)) <= ${cfg.freezingTempCutoff} AND COALESCE(rtw.wx_plant.total_forecast_precipitation_mm, 0) >= ${cfg.freezingPrecipMinMm})
        OR (LEAST(COALESCE(rtw.wx_dest.min_forecast_temperature_celsius, 15.0), COALESCE(rtw.wx_dest.p10_forecast_temperature_celsius, 15.0)) <= ${cfg.freezingTempCutoff} AND COALESCE(rtw.wx_dest.total_forecast_precipitation_mm, 0) >= ${cfg.freezingPrecipMinMm})
        OR (LEAST(COALESCE(rtw.wx_orig.min_forecast_temperature_celsius, 15.0), COALESCE(rtw.wx_orig.p10_forecast_temperature_celsius, 15.0)) <= ${cfg.freezingTempCutoff} AND COALESCE(rtw.wx_orig.total_forecast_precipitation_mm, 0) >= ${cfg.freezingPrecipMinMm})
      )
        THEN '${C.DISRUPTION_DRIVER.FREEZING_PRECIPITATION_ICING_ADVISORY}'
      WHEN GREATEST(
        COALESCE(rtw.wx_orig.max_1hr_precipitation_mm, 0),
        COALESCE(rtw.wx_dest.max_1hr_precipitation_mm, 0),
        COALESCE(rtw.wx_plant.max_1hr_precipitation_mm, 0),
        COALESCE(rtw.wx_orig.max_1hr_p90_precipitation_mm, 0),
        COALESCE(rtw.wx_dest.max_1hr_p90_precipitation_mm, 0),
        COALESCE(rtw.wx_plant.max_1hr_p90_precipitation_mm, 0)
      ) >= ${cfg.moderate1hrPrecipCutoff}
        OR GREATEST(COALESCE(rtw.wx_orig.total_forecast_precipitation_mm, 0), COALESCE(rtw.wx_dest.total_forecast_precipitation_mm, 0), COALESCE(rtw.wx_plant.total_forecast_precipitation_mm, 0)) >= ${cfg.moderateCumulativePrecipCutoff}
        THEN '${C.DISRUPTION_DRIVER.MODERATE_HEAVY_RAIN_ADVISORY}'
      WHEN LEAST(COALESCE(rtw.wx_plant.min_forecast_temperature_celsius, 15.0), COALESCE(rtw.wx_dest.min_forecast_temperature_celsius, 15.0), COALESCE(rtw.wx_orig.min_forecast_temperature_celsius, 15.0)) <= ${cfg.freezingTempCutoff}
        THEN '${C.DISRUPTION_DRIVER.COLD_DRY_WINTER_CONDITIONS_NORMAL}'
      WHEN GREATEST(COALESCE(rtw.wx_orig.total_forecast_precipitation_mm, 0), COALESCE(rtw.wx_dest.total_forecast_precipitation_mm, 0), COALESCE(rtw.wx_plant.total_forecast_precipitation_mm, 0)) >= ${cfg.seasonalRainMinMm}
        THEN '${C.DISRUPTION_DRIVER.SEASONAL_RAIN_WITHIN_OPERATING_LIMITS}'
      WHEN GREATEST(COALESCE(rtw.wx_orig.max_forecast_wind_speed_mps, 0), COALESCE(rtw.wx_dest.max_forecast_wind_speed_mps, 0), COALESCE(rtw.wx_plant.max_forecast_wind_speed_mps, 0)) >= ${cfg.moderateBreezeCutoff}
        THEN '${C.DISRUPTION_DRIVER.MODERATE_BREEZE_WITHIN_OPERATING_LIMITS}'
      ELSE '${C.DISRUPTION_DRIVER.FAVORABLE_CALM_WEATHER_CONDITIONS}'
    END AS primary_weather_disruption_driver
  FROM
    delivery_routes_geocoded AS g
  LEFT JOIN
    route_triplet_weather AS rtw
    ON COALESCE(g.delivery_status, '') != '${C.DELIVERY_STATUS.DELIVERED}'
   AND g.departure_port_latitude IS NOT DISTINCT FROM rtw.departure_port_latitude
   AND g.departure_port_longitude IS NOT DISTINCT FROM rtw.departure_port_longitude
   AND g.destination_port_latitude IS NOT DISTINCT FROM rtw.destination_port_latitude
   AND g.destination_port_longitude IS NOT DISTINCT FROM rtw.destination_port_longitude
   AND g.plant_latitude IS NOT DISTINCT FROM rtw.plant_latitude
   AND g.plant_longitude IS NOT DISTINCT FROM rtw.plant_longitude
   AND g._supplier_latitude IS NOT DISTINCT FROM rtw._supplier_latitude
   AND g._supplier_longitude IS NOT DISTINCT FROM rtw._supplier_longitude
),

routes_with_spatial_and_cutoffs AS (
  SELECT
    r.* EXCEPT(
      _sup_max_wind_mps,
      _sup_p90_wind_mps,
      _sup_min_temp_c,
      _sup_p10_temp_c,
      _sup_total_precip_mm,
      _sup_max_1hr_precip_mm,
      _sup_p90_max_1hr_precip_mm,
      dep_port_max_wind_mps,
      dep_port_p90_wind_mps,
      dep_port_total_precip_mm,
      dep_port_max_1hr_precip_mm,
      dep_port_p90_max_1hr_precip_mm,
      dest_port_max_wind_mps,
      dest_port_p90_wind_mps,
      dest_port_total_precip_mm,
      dest_port_max_1hr_precip_mm,
      dest_port_p90_max_1hr_precip_mm,
      plant_max_wind_mps,
      plant_p90_wind_mps,
      plant_min_temp_c,
      plant_p10_temp_c,
      plant_max_temp_c,
      plant_p90_temp_c,
      plant_total_precip_mm,
      plant_max_1hr_precip_mm,
      plant_p90_max_1hr_precip_mm,
      route_wind_spread_mps,
      route_temp_spread_c,
      route_precip_spread_mm
    ),

    -- Spatial Geometries: Port of Lading & Port of Entry
    ST_GEOGPOINT(r.departure_port_longitude, r.departure_port_latitude) AS departure_port_geom,
    ST_GEOGPOINT(r.destination_port_longitude, r.destination_port_latitude) AS destination_port_geom,
    CONCAT(r.departure_port_unlocode, '->', r.destination_port_unlocode) AS port_to_port_trade_lane,
    CONCAT(r.supplier_country, '->', r.plant_country) AS country_trade_lane,
    CASE WHEN r.supplier_country != r.plant_country THEN TRUE ELSE FALSE END AS is_cross_border_shipment,

    -- Departure Port Weather Exposure
    ${wxCommon.buildPortWeatherExposureTierSql(
      {
        maxWindExpr: "r.dep_port_max_wind_mps",
        p90WindExpr: "r.dep_port_p90_wind_mps",
        max1hrPrecipExpr: "r.dep_port_max_1hr_precip_mm",
        p90Max1hrPrecipExpr: "r.dep_port_p90_max_1hr_precip_mm",
        totalPrecipExpr: "r.dep_port_total_precip_mm",
        swellRestrictionExpr: "r.departure_port_swell_restriction",
        shelterAffordedExpr: "r.departure_port_shelter_afforded",
        deliveredExpr: `COALESCE(r.delivery_status, '') = '${C.DELIVERY_STATUS.DELIVERED}'`,
        activeHorizonExpr: wxCommon.buildForecastHorizonOverlapSql("r.shipment_dispatch_base_date", "r.actual_delivery_date", "r.weather_forecast_init_time", cfg),
      },
      cfg
    )} AS departure_port_weather_exposure_tier,

    -- Terrestrial Supplier Origin Weather Exposure (internal tier when departure port is NULL)
    CASE
      WHEN r.departure_port_latitude IS NULL
        THEN ${wxCommon.buildFacilityWeatherExposureTierSql(
          {
            maxWindExpr: "r._sup_max_wind_mps",
            p90WindExpr: "r._sup_p90_wind_mps",
            max1hrPrecipExpr: "r._sup_max_1hr_precip_mm",
            p90Max1hrPrecipExpr: "r._sup_p90_max_1hr_precip_mm",
            totalPrecipExpr: "r._sup_total_precip_mm",
            minTempExpr: "r._sup_min_temp_c",
            p10TempExpr: "r._sup_p10_temp_c",
            deliveredExpr: `COALESCE(r.delivery_status, '') = '${C.DELIVERY_STATUS.DELIVERED}'`,
            activeHorizonExpr: wxCommon.buildForecastHorizonOverlapSql("r.shipment_dispatch_base_date", "r.actual_delivery_date", "r.weather_forecast_init_time", cfg),
          },
          cfg
        )}
      ELSE '${C.NODE_EXPOSURE_TIER.NO_FORECAST_DATA}'
    END AS _supplier_weather_exposure_tier,

    -- Destination Port Weather Exposure
    ${wxCommon.buildPortWeatherExposureTierSql(
      {
        maxWindExpr: "r.dest_port_max_wind_mps",
        p90WindExpr: "r.dest_port_p90_wind_mps",
        max1hrPrecipExpr: "r.dest_port_max_1hr_precip_mm",
        p90Max1hrPrecipExpr: "r.dest_port_p90_max_1hr_precip_mm",
        totalPrecipExpr: "r.dest_port_total_precip_mm",
        swellRestrictionExpr: "r.destination_port_swell_restriction",
        shelterAffordedExpr: "r.destination_port_shelter_afforded",
        deliveredExpr: `COALESCE(r.delivery_status, '') = '${C.DELIVERY_STATUS.DELIVERED}'`,
        activeHorizonExpr: wxCommon.buildForecastHorizonOverlapSql("r.shipment_dispatch_base_date", "r.actual_delivery_date", "r.weather_forecast_init_time", cfg),
      },
      cfg
    )} AS destination_port_weather_exposure_tier,

    -- Plant Receiving Yard Weather Exposure (unified across both views)
    ${wxCommon.buildFacilityWeatherExposureTierSql(
      {
        maxWindExpr: "r.plant_max_wind_mps",
        p90WindExpr: "r.plant_p90_wind_mps",
        max1hrPrecipExpr: "r.plant_max_1hr_precip_mm",
        p90Max1hrPrecipExpr: "r.plant_p90_max_1hr_precip_mm",
        totalPrecipExpr: "r.plant_total_precip_mm",
        minTempExpr: "r.plant_min_temp_c",
        p10TempExpr: "r.plant_p10_temp_c",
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

    -- Active 72-Hour Forecast Horizon Overlap Gate
    ${wxCommon.buildForecastHorizonOverlapSql(
      "r.shipment_dispatch_base_date",
      "r.actual_delivery_date",
      "r.weather_forecast_init_time",
      cfg
    )} AS _is_within_forecast_horizon
  FROM
    delivery_routes_enriched AS r
),

-- Compute Dispatch-Anchored Dynamic Transit Windows (P50 & P90) and Schedule Variances once
routes_with_dynamic_eta AS (
  SELECT
    s.*,
    CASE
      WHEN (COALESCE(s.delivery_status, '') = '${C.DELIVERY_STATUS.DELIVERED}' OR s.actual_delivery_date IS NOT NULL)
        AND s.actual_delivery_date IS NOT NULL
        AND s.shipment_dispatch_base_date IS NOT NULL
        AND DATE_DIFF(s.actual_delivery_date, s.shipment_dispatch_base_date, DAY) BETWEEN 0 AND 365
        THEN ROUND(CAST(DATE_DIFF(s.actual_delivery_date, s.shipment_dispatch_base_date, DAY) AS FLOAT64), 2)
      ELSE ROUND(COALESCE(s.dnb_historical_transit_days, 0.0) + COALESCE(s.dnb_port_dwell_time_days, 0.0), 2)
    END AS dynamic_transit_days_p50,
    CASE
      WHEN COALESCE(s.delivery_status, '') != '${C.DELIVERY_STATUS.DELIVERED}' AND s.actual_delivery_date IS NULL
        THEN GREATEST(
          DATE_ADD(
            COALESCE(s.shipment_dispatch_base_date, s.planned_delivery_date, CURRENT_DATE()),
            INTERVAL CAST(ROUND(COALESCE(s.dnb_historical_transit_days, 0.0) + COALESCE(s.dnb_port_dwell_time_days, 0.0)) AS INT64) DAY
          ),
          CURRENT_DATE()
        )
      ELSE COALESCE(
        s.actual_delivery_date,
        DATE_ADD(
          s.shipment_dispatch_base_date,
          INTERVAL CAST(ROUND(COALESCE(s.dnb_historical_transit_days, 0.0) + COALESCE(s.dnb_port_dwell_time_days, 0.0)) AS INT64) DAY
        )
      )
    END AS dynamic_arrival_expected_p50,
    CASE
      WHEN COALESCE(s.delivery_status, '') = '${C.DELIVERY_STATUS.DELIVERED}' OR s.actual_delivery_date IS NOT NULL
        THEN CASE
          WHEN s.actual_delivery_date IS NOT NULL
            AND s.shipment_dispatch_base_date IS NOT NULL
            AND DATE_DIFF(s.actual_delivery_date, s.shipment_dispatch_base_date, DAY) BETWEEN 0 AND 365
            THEN ROUND(CAST(DATE_DIFF(s.actual_delivery_date, s.shipment_dispatch_base_date, DAY) AS FLOAT64), 2)
          ELSE ROUND(COALESCE(s.dnb_historical_transit_days, 0.0) + COALESCE(s.dnb_port_dwell_time_days, 0.0), 2)
        END
      ELSE ROUND(
        COALESCE(s.dnb_historical_transit_days, 0.0) + COALESCE(s.dnb_port_dwell_time_days, 0.0) +
        CASE
          WHEN NOT s._is_within_forecast_horizon THEN 0.0
          WHEN s.composite_weather_exposure_tier = '${C.COMPOSITE_EXPOSURE_TIER.POTENTIAL_ELEVATED_EXPOSURE}' THEN ${cfg.elevatedWeatherP90BufferDays}
          WHEN s.composite_weather_exposure_tier = '${C.COMPOSITE_EXPOSURE_TIER.MODERATE_WEATHER_ADVISORY}' THEN ${cfg.moderateWeatherP90BufferDays}
          ELSE 0.0
        END,
        2
      )
    END AS dynamic_transit_days_p90,
    CASE
      WHEN COALESCE(s.delivery_status, '') != '${C.DELIVERY_STATUS.DELIVERED}' AND s.actual_delivery_date IS NULL
        THEN GREATEST(
          DATE_ADD(
            COALESCE(s.shipment_dispatch_base_date, s.planned_delivery_date, CURRENT_DATE()),
            INTERVAL CAST(ROUND(
              COALESCE(s.dnb_historical_transit_days, 0.0) + COALESCE(s.dnb_port_dwell_time_days, 0.0) +
              CASE
                WHEN NOT s._is_within_forecast_horizon THEN 0.0
                WHEN s.composite_weather_exposure_tier = '${C.COMPOSITE_EXPOSURE_TIER.POTENTIAL_ELEVATED_EXPOSURE}' THEN ${cfg.elevatedWeatherP90BufferDays}
                WHEN s.composite_weather_exposure_tier = '${C.COMPOSITE_EXPOSURE_TIER.MODERATE_WEATHER_ADVISORY}' THEN ${cfg.moderateWeatherP90BufferDays}
                ELSE 0.0
              END
            ) AS INT64) DAY
          ),
          CURRENT_DATE()
        )
      ELSE COALESCE(
        s.actual_delivery_date,
        DATE_ADD(
          s.shipment_dispatch_base_date,
          INTERVAL CAST(ROUND(
            COALESCE(s.dnb_historical_transit_days, 0.0) + COALESCE(s.dnb_port_dwell_time_days, 0.0)
          ) AS INT64) DAY
        )
      )
    END AS dynamic_arrival_conservative_p90,
    DATE_DIFF(
      CASE
        WHEN COALESCE(s.delivery_status, '') != '${C.DELIVERY_STATUS.DELIVERED}' AND s.actual_delivery_date IS NULL
          THEN GREATEST(
            DATE_ADD(
              COALESCE(s.shipment_dispatch_base_date, s.planned_delivery_date, CURRENT_DATE()),
              INTERVAL CAST(ROUND(COALESCE(s.dnb_historical_transit_days, 0.0) + COALESCE(s.dnb_port_dwell_time_days, 0.0)) AS INT64) DAY
            ),
            CURRENT_DATE()
          )
        ELSE COALESCE(
          s.actual_delivery_date,
          DATE_ADD(
            s.shipment_dispatch_base_date,
            INTERVAL CAST(ROUND(COALESCE(s.dnb_historical_transit_days, 0.0) + COALESCE(s.dnb_port_dwell_time_days, 0.0)) AS INT64) DAY
          )
        )
      END,
      COALESCE(s.committed_schedule_line_date, s.planned_delivery_date),
      DAY
    ) AS route_delay_variance_days_p50,
    DATE_DIFF(
      CASE
        WHEN COALESCE(s.delivery_status, '') != '${C.DELIVERY_STATUS.DELIVERED}' AND s.actual_delivery_date IS NULL
          THEN GREATEST(
            DATE_ADD(
              COALESCE(s.shipment_dispatch_base_date, s.planned_delivery_date, CURRENT_DATE()),
              INTERVAL CAST(ROUND(
                COALESCE(s.dnb_historical_transit_days, 0.0) + COALESCE(s.dnb_port_dwell_time_days, 0.0) +
                CASE
                  WHEN NOT s._is_within_forecast_horizon THEN 0.0
                  WHEN s.composite_weather_exposure_tier = '${C.COMPOSITE_EXPOSURE_TIER.POTENTIAL_ELEVATED_EXPOSURE}' THEN ${cfg.elevatedWeatherP90BufferDays}
                  WHEN s.composite_weather_exposure_tier = '${C.COMPOSITE_EXPOSURE_TIER.MODERATE_WEATHER_ADVISORY}' THEN ${cfg.moderateWeatherP90BufferDays}
                  ELSE 0.0
                END
              ) AS INT64) DAY
            ),
            CURRENT_DATE()
          )
        ELSE COALESCE(
          s.actual_delivery_date,
          DATE_ADD(
            s.shipment_dispatch_base_date,
            INTERVAL CAST(ROUND(
              COALESCE(s.dnb_historical_transit_days, 0.0) + COALESCE(s.dnb_port_dwell_time_days, 0.0)
            ) AS INT64) DAY
          )
        )
      END,
      COALESCE(s.committed_schedule_line_date, s.planned_delivery_date),
      DAY
    ) AS route_delay_variance_days_p90
  FROM
    routes_with_spatial_and_cutoffs AS s
)

SELECT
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
  s.purchasing_organization AS purchasing_organization,
  s.company_code AS company_code,
  s.company_code_name AS company_code_name,
  s.company_currency AS company_currency,
  s.document_currency AS document_currency,
  s.delivery_quantity AS delivery_quantity,
  s.delivery_base_unit AS delivery_base_unit,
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
  s.planned_delivery_date AS planned_delivery_date,
  s.committed_schedule_line_date AS committed_schedule_line_date,
  s.actual_delivery_date AS actual_delivery_date,
  s.shipment_dispatch_base_date AS shipment_dispatch_base_date,
  s.delivery_schedule_variance_days AS delivery_schedule_variance_days,
  s.planned_lead_time_days AS planned_lead_time_days,
  s.actual_lead_time_days AS actual_lead_time_days,
  s.lead_time_variance_days AS lead_time_variance_days,
  s.vendor_average_lead_time_days AS vendor_average_lead_time_days,
  s.is_on_time_delivery AS is_on_time_delivery,
  s.is_in_full_delivery AS is_in_full_delivery,
  s.is_otif_delivery AS is_otif_delivery,
  s.vendor_on_time_delivery AS vendor_on_time_delivery,
  s.vendor_in_full_delivery AS vendor_in_full_delivery,
  s.vendor_on_time_in_full_delivery AS vendor_on_time_in_full_delivery,
  s.past_due_or_open_items AS past_due_or_open_items,
  s.shipping_point AS shipping_point,
  s.route_id AS route_id,
  s.logistics_carrier_name AS logistics_carrier_name,
  s.move_type AS move_type,
  s.mode_of_transport AS mode_of_transport,
  s.dnb_historical_transit_days AS dnb_historical_transit_days,
  s.dnb_port_dwell_time_days AS dnb_port_dwell_time_days,
  s.carrier_reliability_score AS carrier_reliability_score,
  s.trade_lane_risk_index AS trade_lane_risk_index,
  s.vessel_departure_time AS vessel_departure_time,
  s.vessel_arrival_time AS vessel_arrival_time,
  s.vessel_unload_time AS vessel_unload_time,
  s.container_gated_out_time AS container_gated_out_time,
  s.dnb_observed_milestone_status AS dnb_observed_milestone_status,
  s.dnb_join_method AS dnb_join_method,
  s.supplier AS supplier,
  s.supplier_location_name AS supplier_location_name,
  s.supplier_country AS supplier_country,
  s.supplier_city AS supplier_city,
  s.supplier_postal_code AS supplier_postal_code,
  s.departure_port_unlocode AS departure_port_unlocode,
  s.departure_port_city_name AS departure_port_city_name,
  s.departure_port_latitude AS departure_port_latitude,
  s.departure_port_longitude AS departure_port_longitude,
  s.departure_port_harbor_size AS departure_port_harbor_size,
  s.departure_port_shelter_afforded AS departure_port_shelter_afforded,
  s.departure_port_swell_restriction AS departure_port_swell_restriction,
  s.departure_port_ice_restriction AS departure_port_ice_restriction,
  s.departure_port_tide_restriction AS departure_port_tide_restriction,
  s.departure_port_channel_depth_m AS departure_port_channel_depth_m,
  s.departure_port_cargo_pier_depth_m AS departure_port_cargo_pier_depth_m,
  s.destination_port_unlocode AS destination_port_unlocode,
  s.destination_port_city_name AS destination_port_city_name,
  s.destination_port_latitude AS destination_port_latitude,
  s.destination_port_longitude AS destination_port_longitude,
  s.destination_port_harbor_size AS destination_port_harbor_size,
  s.destination_port_shelter_afforded AS destination_port_shelter_afforded,
  s.destination_port_swell_restriction AS destination_port_swell_restriction,
  s.destination_port_ice_restriction AS destination_port_ice_restriction,
  s.destination_port_tide_restriction AS destination_port_tide_restriction,
  s.destination_port_channel_depth_m AS destination_port_channel_depth_m,
  s.destination_port_cargo_pier_depth_m AS destination_port_cargo_pier_depth_m,
  s.target_location AS target_location,
  s.plant_location_name AS plant_location_name,
  s.plant_country AS plant_country,
  s.plant_city AS plant_city,
  s.plant_postal_code AS plant_postal_code,
  s.plant_region AS plant_region,
  s.destination_consignee_city AS destination_consignee_city,
  s.plant_latitude AS plant_latitude,
  s.plant_longitude AS plant_longitude,
  s.forecast_latitude AS forecast_latitude,
  s.forecast_longitude AS forecast_longitude,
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
  s.primary_weather_disruption_driver AS primary_weather_disruption_driver,
  s.departure_port_geom AS departure_port_geom,
  s.destination_port_geom AS destination_port_geom,
  s.port_to_port_trade_lane AS port_to_port_trade_lane,
  s.country_trade_lane AS country_trade_lane,
  s.is_cross_border_shipment AS is_cross_border_shipment,
  s.departure_port_weather_exposure_tier AS departure_port_weather_exposure_tier,
  s.destination_port_weather_exposure_tier AS destination_port_weather_exposure_tier,
  s.plant_weather_exposure_tier AS plant_weather_exposure_tier,
  s.composite_weather_exposure_tier AS composite_weather_exposure_tier,
  s.weather_forecast_confidence_level AS weather_forecast_confidence_level,
  s.dynamic_transit_days_p50 AS dynamic_transit_days_p50,
  s.dynamic_arrival_expected_p50 AS dynamic_arrival_expected_p50,
  s.dynamic_transit_days_p90 AS dynamic_transit_days_p90,
  s.dynamic_arrival_conservative_p90 AS dynamic_arrival_conservative_p90,
  s.route_delay_variance_days_p50 AS route_delay_variance_days_p50,
  s.route_delay_variance_days_p90 AS route_delay_variance_days_p90,

  -- Re-anchored Inbound Delivery Schedule Variance Tier
  ${wxCommon.buildInboundDeliveryDelayTierSql("s.route_delay_variance_days_p90", cfg)} AS inbound_delivery_delay_tier,

  -- Open Delivery Value at Risk Past Scheduled Delivery (strictly 0.00 for already-completed/delivered shipments)
  ROUND(
    CAST(
      CASE
        WHEN NOT COALESCE(s.is_po_completely_delivered, FALSE)
         AND COALESCE(s.delivery_status, '') != '${C.DELIVERY_STATUS.DELIVERED}'
         AND COALESCE(s.dnb_observed_milestone_status, '') != '${C.DNB_MILESTONE.CONTAINER_GATED_OUT}'
         AND s.route_delay_variance_days_p90 > 0
          THEN s.delivery_proportional_net_amount
        ELSE 0.0
      END AS NUMERIC
    ),
    2
  ) AS open_delivery_spend_past_scheduled_date,

  -- Cautious, Customer-Owned Operational Attention Flag (evaluated for active/in-transit shipments)
  CASE
    WHEN COALESCE(s.is_po_completely_delivered, FALSE)
      OR COALESCE(s.delivery_status, '') = '${C.DELIVERY_STATUS.DELIVERED}'
      OR COALESCE(s.dnb_observed_milestone_status, '') = '${C.DNB_MILESTONE.CONTAINER_GATED_OUT}'
      THEN '${C.REVIEW_ACTION.STANDARD_MONITORING}'
    WHEN s._is_within_forecast_horizon
      AND s.destination_port_weather_exposure_tier IN (
        '${C.NODE_EXPOSURE_TIER.PORT_TIEDOWN_SHUTDOWN_EXPOSURE}',
        '${C.NODE_EXPOSURE_TIER.HIGH_WIND_EXPOSURE}',
        '${C.NODE_EXPOSURE_TIER.HEAVY_STORM_EXPOSURE}'
      ) AND s.dnb_observed_milestone_status IN (
        '${C.DNB_MILESTONE.IN_TRANSIT_AT_SEA}',
        '${C.DNB_MILESTONE.VESSEL_ARRIVED}',
        '${C.DNB_MILESTONE.BOOKED_PRE_DEPARTURE}'
      )
      THEN '${C.REVIEW_ACTION.MONITOR_DESTINATION_PORT}'
    WHEN s._is_within_forecast_horizon
      AND s.departure_port_weather_exposure_tier IN (
        '${C.NODE_EXPOSURE_TIER.PORT_TIEDOWN_SHUTDOWN_EXPOSURE}',
        '${C.NODE_EXPOSURE_TIER.HIGH_WIND_EXPOSURE}',
        '${C.NODE_EXPOSURE_TIER.HEAVY_STORM_EXPOSURE}'
      ) AND s.dnb_observed_milestone_status = '${C.DNB_MILESTONE.BOOKED_PRE_DEPARTURE}'
      THEN '${C.REVIEW_ACTION.MONITOR_ORIGIN_PORT_LOADING}'
    WHEN s._is_within_forecast_horizon
      AND s.departure_port_latitude IS NULL
      AND s._supplier_weather_exposure_tier IN (
        '${C.NODE_EXPOSURE_TIER.FACILITY_GALE_SHUTDOWN_EXPOSURE}',
        '${C.NODE_EXPOSURE_TIER.HIGH_SUSTAINED_WIND_ADVISORY}',
        '${C.NODE_EXPOSURE_TIER.HEAVY_PRECIPITATION_ADVISORY}',
        '${C.NODE_EXPOSURE_TIER.FREEZING_SURFACE_ADVISORY}'
      )
      AND s.sap_execution_milestone_status = '${C.SAP_MILESTONE.SCHEDULED_PRE_DISPATCH}'
      THEN '${C.REVIEW_ACTION.MONITOR_SUPPLIER_DISPATCH_CONDITIONS}'
    WHEN s.dnb_port_dwell_time_days > ${cfg.extendedPortDwellThresholdDays}
         AND s.dnb_observed_milestone_status IN (
           '${C.DNB_MILESTONE.DISCHARGED_AT_PORT}',
           '${C.DNB_MILESTONE.IN_TRANSIT_AT_SEA}'
         )
      THEN '${C.REVIEW_ACTION.ASSESS_EXTENDED_PORT_DWELL}'
    WHEN s._is_within_forecast_horizon
      AND s.plant_weather_exposure_tier IN (
        '${C.NODE_EXPOSURE_TIER.FACILITY_GALE_SHUTDOWN_EXPOSURE}',
        '${C.NODE_EXPOSURE_TIER.FREEZING_SURFACE_ADVISORY}',
        '${C.NODE_EXPOSURE_TIER.HEAVY_PRECIPITATION_ADVISORY}',
        '${C.NODE_EXPOSURE_TIER.HIGH_SUSTAINED_WIND_ADVISORY}'
      )
      THEN '${C.REVIEW_ACTION.ASSESS_PLANT_RECEIVING_CONDITIONS}'
    WHEN s.material_type IN (${cfg.criticalMaterialTypesSql})
         AND s.route_delay_variance_days_p90 >= ${cfg.moderateVarianceDays}
      THEN '${C.REVIEW_ACTION.REVIEW_CRITICAL_MATERIAL_SCHEDULE}'
    ELSE '${C.REVIEW_ACTION.STANDARD_MONITORING}'
  END AS suggested_review_action

FROM
  routes_with_dynamic_eta AS s
`
);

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
 * Shared public-domain geospatial directory CTE builders (World City Directory &
 * U.S. NGA World Port Index Pub 150) for cross-source supply chain weather risk data products.
 */

const { CONSTANTS } = require("./weathernext_config_common.js");

/**
 * Generates the Public Domain World City Directory lookup CTEs
 * (`city_directory_base`, `city_coordinate_directory_by_region`,
 * `city_coordinate_directory_by_country`, `city_region_hub`, `city_country_primary_hub`).
 *
 * @param {string} cityDirectoryRefSql Resolved Dataform `ctx.ref(...)` expression for `world_city_directory`.
 * @returns {string} SQL CTE definitions.
 */
function getCityDirectoryCtes(cityDirectoryRefSql) {
  return `-- Standards-based Public Domain Global & U.S. City Coordinate Directory (world_city_directory)
city_directory_base AS (
  SELECT
    cd.city_id,
    cd.country_iso,
    cd.region_code,
    cd.city_name,
    cd.city_name_local,
    cd.city_name_ascii,
    cd.latitude,
    cd.longitude,
    cd.population
  FROM
    ${cityDirectoryRefSql} AS cd
  WHERE
    cd.country_iso IS NOT NULL
    AND cd.latitude IS NOT NULL
    AND cd.longitude IS NOT NULL
),

-- Tier 1A: Exact (country_iso, region_code, city_key) match across English, Local-Script, and ASCII names
city_coordinate_directory_by_region AS (
  SELECT
    country_iso,
    region_code,
    city_key,
    city_lat,
    city_lon
  FROM (
    SELECT
      cd.country_iso,
      UPPER(TRIM(cd.region_code)) AS region_code,
      city_key,
      CAST(cd.latitude AS FLOAT64) AS city_lat,
      CAST(cd.longitude AS FLOAT64) AS city_lon,
      ROW_NUMBER() OVER (
        PARTITION BY cd.country_iso, UPPER(TRIM(cd.region_code)), city_key
        ORDER BY COALESCE(cd.population, 0) DESC, cd.city_id ASC
      ) AS _rn
    FROM
      city_directory_base AS cd,
      UNNEST([
        LOWER(TRIM(cd.city_name)),
        LOWER(TRIM(cd.city_name_local)),
        LOWER(TRIM(cd.city_name_ascii))
      ]) AS city_key
    WHERE
      cd.region_code IS NOT NULL
      AND city_key IS NOT NULL
      AND city_key != ''
  )
  WHERE
    _rn = 1
),

-- Tier 1B: Country-level (country_iso, city_key) match disambiguated by highest official population
city_coordinate_directory_by_country AS (
  SELECT
    country_iso,
    city_key,
    city_lat,
    city_lon
  FROM (
    SELECT
      cd.country_iso,
      city_key,
      CAST(cd.latitude AS FLOAT64) AS city_lat,
      CAST(cd.longitude AS FLOAT64) AS city_lon,
      ROW_NUMBER() OVER (
        PARTITION BY cd.country_iso, city_key
        ORDER BY COALESCE(cd.population, 0) DESC, cd.city_id ASC
      ) AS _rn
    FROM
      city_directory_base AS cd,
      UNNEST([
        LOWER(TRIM(cd.city_name)),
        LOWER(TRIM(cd.city_name_local)),
        LOWER(TRIM(cd.city_name_ascii))
      ]) AS city_key
    WHERE
      city_key IS NOT NULL
      AND city_key != ''
  )
  WHERE
    _rn = 1
),

-- Tier 1C: Region-level (country_iso, region_code) primary city fallback derived from world_city_directory by highest population
city_region_hub AS (
  SELECT
    country_iso,
    region_code,
    hub_city_name,
    hub_lat,
    hub_lon
  FROM (
    SELECT
      cd.country_iso,
      UPPER(TRIM(cd.region_code)) AS region_code,
      cd.city_name AS hub_city_name,
      CAST(cd.latitude AS FLOAT64) AS hub_lat,
      CAST(cd.longitude AS FLOAT64) AS hub_lon,
      ROW_NUMBER() OVER (
        PARTITION BY cd.country_iso, UPPER(TRIM(cd.region_code))
        ORDER BY COALESCE(cd.population, 0) DESC, cd.city_id ASC
      ) AS _rn
    FROM
      city_directory_base AS cd
    WHERE
      cd.region_code IS NOT NULL
      AND TRIM(cd.region_code) != ''
  )
  WHERE
    _rn = 1
),

-- Tier 1D: Country-level primary city fallback derived from world_city_directory by highest population
city_country_primary_hub AS (
  SELECT
    country_iso,
    hub_city_name,
    hub_lat,
    hub_lon
  FROM (
    SELECT
      cd.country_iso,
      cd.city_name AS hub_city_name,
      CAST(cd.latitude AS FLOAT64) AS hub_lat,
      CAST(cd.longitude AS FLOAT64) AS hub_lon,
      ROW_NUMBER() OVER (
        PARTITION BY cd.country_iso
        ORDER BY COALESCE(cd.population, 0) DESC, cd.city_id ASC
      ) AS _rn
    FROM
      city_directory_base AS cd
  )
  WHERE
    _rn = 1
)`;
}

/**
 * Generates the U.S. NGA World Port Index (Pub 150) lookup CTEs
 * (`unlocode_port_directory`, `wpi_country_primary_port`, `wpi_city_coordinates`).
 *
 * @param {string} portDirectoryRefSql Resolved Dataform `ctx.ref(...)` expression for `world_port_index_directory`.
 * @returns {string} SQL CTE definitions.
 */
function getPortDirectoryCtes(portDirectoryRefSql) {
  const HS = CONSTANTS.HARBOR_SIZE;
  return `-- Standards-based UN/LOCODE Global Seaport Coordinate Directory (NGA World Port Index Pub 150)
unlocode_port_directory AS (
  SELECT
    unlocode,
    wpi_number,
    port_city,
    country_iso,
    lat,
    lon,
    harbor_size,
    harbor_type,
    shelter_afforded,
    entrance_restriction_tide,
    entrance_restriction_swell,
    entrance_restriction_ice,
    channel_depth_m,
    cargo_pier_depth_m,
    tidal_range_m
  FROM (
    SELECT
      wpi.unlocode,
      wpi.wpi_number,
      wpi.port_name AS port_city,
      wpi.country_iso,
      CAST(wpi.latitude AS FLOAT64) AS lat,
      CAST(wpi.longitude AS FLOAT64) AS lon,
      wpi.harbor_size,
      wpi.harbor_type,
      wpi.shelter_afforded,
      wpi.entrance_restriction_tide,
      wpi.entrance_restriction_swell,
      wpi.entrance_restriction_ice,
      wpi.channel_depth_m,
      wpi.cargo_pier_depth_m,
      wpi.tidal_range_m,
      ROW_NUMBER() OVER (
        PARTITION BY wpi.unlocode
        ORDER BY wpi.wpi_number ASC
      ) AS _rn
    FROM
      ${portDirectoryRefSql} AS wpi
    WHERE
      wpi.unlocode IS NOT NULL
  )
  WHERE
    _rn = 1
),

-- Dynamic Country-Level Primary Seaport Fallback derived from NGA World Port Index (Pub 150)
wpi_country_primary_port AS (
  SELECT
    country_iso,
    wpi_default_port_unlocode,
    wpi_default_port_city,
    wpi_port_lat,
    wpi_port_lon,
    harbor_size,
    shelter_afforded,
    entrance_restriction_swell,
    entrance_restriction_ice,
    entrance_restriction_tide,
    channel_depth_m,
    cargo_pier_depth_m
  FROM (
    SELECT
      p.country_iso,
      p.unlocode AS wpi_default_port_unlocode,
      p.port_city AS wpi_default_port_city,
      p.lat AS wpi_port_lat,
      p.lon AS wpi_port_lon,
      p.harbor_size,
      p.shelter_afforded,
      p.entrance_restriction_swell,
      p.entrance_restriction_ice,
      p.entrance_restriction_tide,
      p.channel_depth_m,
      p.cargo_pier_depth_m,
      ROW_NUMBER() OVER (
        PARTITION BY p.country_iso
        ORDER BY
          CASE
            WHEN p.unlocode IN (
              'CNSHA', 'SGSIN', 'NLRTM', 'DEHAM', 'BEANR', 'USLAX', 'USSAV', 'USNYC',
              'BRSSZ', 'ESVLC', 'ESBCN', 'JPYOK', 'KRPUS', 'TWKHH', 'MYPKG', 'THLCH',
              'VNSGN', 'IDJKT', 'INNSA', 'AEJEA', 'GBFXT', 'FRLEH', 'ITGOA', 'PLGDN', 'SEGOT',
              'MXZLO', 'CLSAI', 'COBUN', 'PECLL', 'ARBUE', 'ZADUR', 'AUMEL', 'CAVAN'
            ) THEN 0
            WHEN COALESCE(p.harbor_type, '') = 'Open Roadstead'
              OR p.unlocode IN ('BRTUB', 'ESLPA', 'IDCXP', 'SGJUR')
              OR REGEXP_CONTAINS(LOWER(COALESCE(p.port_city, '')), r'terminal|offshore|oil\b|lng\b|lpg\b|mooring|canaport|hound point|valdez|tubarao|jurong')
              THEN 2
            ELSE 1
          END ASC,
          CASE p.harbor_size
            WHEN '${HS.LARGE}' THEN 1
            WHEN '${HS.MEDIUM}' THEN 2
            WHEN '${HS.SMALL}' THEN 3
            ELSE 4
          END ASC,
          COALESCE(p.cargo_pier_depth_m, 0.0) DESC,
          COALESCE(p.channel_depth_m, 0.0) DESC,
          p.unlocode ASC
      ) AS _rn
    FROM
      unlocode_port_directory AS p
    WHERE
      p.country_iso IS NOT NULL
      AND COALESCE(p.cargo_pier_depth_m, 0.0) > 0.0
  )
  WHERE
    _rn = 1
),

-- City-level coordinate lookup derived from NGA World Port Index (Pub 150) port cities
wpi_city_coordinates AS (
  SELECT
    country_iso,
    city_key,
    wpi_city_lat,
    wpi_city_lon
  FROM (
    SELECT
      p.country_iso,
      LOWER(TRIM(p.port_city)) AS city_key,
      p.lat AS wpi_city_lat,
      p.lon AS wpi_city_lon,
      ROW_NUMBER() OVER (
        PARTITION BY p.country_iso, LOWER(TRIM(p.port_city))
        ORDER BY
          CASE p.harbor_size
            WHEN '${HS.LARGE}' THEN 1
            WHEN '${HS.MEDIUM}' THEN 2
            WHEN '${HS.SMALL}' THEN 3
            ELSE 4
          END ASC,
          p.unlocode ASC
      ) AS _rn
    FROM
      unlocode_port_directory AS p
    WHERE
      p.country_iso IS NOT NULL
      AND p.port_city IS NOT NULL
  )
  WHERE
    _rn = 1
)`;
}

module.exports = {
  getCityDirectoryCtes,
  getPortDirectoryCtes,
};

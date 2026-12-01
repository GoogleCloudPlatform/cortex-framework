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
const publish_config = require("includes/publish_config.js");
const publisher = require("includes/publisher.js");
const seed = require("includes/world_port_index_seed.js");

const publishConfig = publish_config.getPublishConfig(
  materializationType,
  tableConfig,
  moduleConfig,
  [
    "unlocode",
  ]
);

publisher.publish(moduleContext.moduleId + "_" + tableConfig.tableName, publishConfig).query(
  (ctx) => `
WITH deduplicated_ports AS (
  SELECT
    raw.unlocode,
    raw.wpi_number,
    raw.port_name,
    raw.country_iso,
    raw.latitude,
    raw.longitude,
    raw.harbor_size,
    raw.harbor_type,
    raw.shelter_afforded,
    raw.entrance_restriction_tide,
    raw.entrance_restriction_swell,
    raw.entrance_restriction_ice,
    raw.channel_depth_m,
    raw.cargo_pier_depth_m,
    raw.tidal_range_m,
    ROW_NUMBER() OVER (PARTITION BY raw.unlocode ORDER BY raw.wpi_number ASC) AS _rn
  FROM (
    ${seed.getRawPortsSql()}
  ) AS raw
  WHERE
    raw.unlocode IS NOT NULL
)
SELECT
  raw.unlocode AS unlocode,
  CAST(raw.wpi_number AS INT64) AS wpi_number,
  raw.port_name AS port_name,
  raw.country_iso AS country_iso,
  CAST(raw.latitude AS NUMERIC) AS latitude,
  CAST(raw.longitude AS NUMERIC) AS longitude,
  ST_GEOGPOINT(CAST(raw.longitude AS FLOAT64), CAST(raw.latitude AS FLOAT64)) AS port_geom,
  raw.harbor_size AS harbor_size,
  raw.harbor_type AS harbor_type,
  raw.shelter_afforded AS shelter_afforded,
  CAST(raw.entrance_restriction_tide AS BOOL) AS entrance_restriction_tide,
  CAST(raw.entrance_restriction_swell AS BOOL) AS entrance_restriction_swell,
  CAST(raw.entrance_restriction_ice AS BOOL) AS entrance_restriction_ice,
  CAST(raw.channel_depth_m AS NUMERIC) AS channel_depth_m,
  CAST(raw.cargo_pier_depth_m AS NUMERIC) AS cargo_pier_depth_m,
  CAST(raw.tidal_range_m AS NUMERIC) AS tidal_range_m
FROM
  deduplicated_ports AS raw
WHERE
  raw._rn = 1
`
);

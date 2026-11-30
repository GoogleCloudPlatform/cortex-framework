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
const seed = require("includes/world_city_directory_seed.js");

const publishConfig = publish_config.getPublishConfig(
  materializationType,
  tableConfig,
  moduleConfig,
  [
    "city_id",
  ]
);

publisher.publish(moduleContext.moduleId + "_" + tableConfig.tableName, publishConfig).query(
  (ctx) => `
WITH deduplicated_cities AS (
  SELECT
    c.city_id,
    c.wikidata_id,
    c.country_iso,
    c.region_code,
    c.city_name,
    c.city_name_local,
    c.city_name_ascii,
    c.latitude,
    c.longitude,
    c.population,
    c.data_source,
    ROW_NUMBER() OVER (
      PARTITION BY c.city_id
      ORDER BY c.population DESC
    ) AS _rn
  FROM (
    ${seed.getRawCitiesSql()}
  ) AS c
  WHERE
    c.city_id IS NOT NULL
    AND c.country_iso IS NOT NULL
    AND c.city_name IS NOT NULL
)
SELECT
  c.city_id AS city_id,
  NULLIF(c.wikidata_id, '') AS wikidata_id,
  c.country_iso AS country_iso,
  NULLIF(c.region_code, '') AS region_code,
  c.city_name AS city_name,
  c.city_name_local AS city_name_local,
  c.city_name_ascii AS city_name_ascii,
  ROUND(CAST(c.latitude AS NUMERIC), 4) AS latitude,
  ROUND(CAST(c.longitude AS NUMERIC), 4) AS longitude,
  ST_GEOGPOINT(CAST(c.longitude AS FLOAT64), CAST(c.latitude AS FLOAT64)) AS city_geom,
  CAST(c.population AS INT64) AS population,
  c.data_source AS data_source
FROM
  deduplicated_cities AS c
WHERE
  c._rn = 1
`
);

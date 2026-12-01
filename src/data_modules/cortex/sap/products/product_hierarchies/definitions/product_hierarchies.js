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
    "product_hierarchy_prodh",
    "language_key_spras",
  ]
);

publisher.publish(moduleContext.moduleId + "_" + tableConfig.tableName, publishConfig).query(
  (ctx) => `
SELECT
  t179.mandt AS client_mandt,
  t179.prodh AS product_hierarchy_prodh,
  t179t.spras AS language_key_spras,
  t179.stufe AS level_number_stufe,
  t179t.vtext AS description_vtext,
  GREATEST(
    IFNULL(t179.recordstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(t179t.recordstamp, TIMESTAMP('1900-01-01 00:00:00+00'))
  ) AS source_last_updated_at,
  CURRENT_TIMESTAMP() AS bq_loaded_at
FROM
  ${ctx.ref(moduleConfig.sources.sapModule.datasetId, 't179')} AS t179
INNER JOIN
  ${ctx.ref(moduleConfig.sources.sapModule.datasetId, 't179t')} AS t179t
  ON t179.mandt = t179t.mandt
  AND t179.prodh = t179t.prodh
${sql_helper.buildDynamicWhere([
  incremental.getFilter(ctx, ["t179", "t179t"])
])}
`
);

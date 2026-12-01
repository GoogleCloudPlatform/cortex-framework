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
    "language_key_spras",
    "product_hierarchy_l1_prodh1",
    "product_hierarchy_l2_prodh2",
    "product_hierarchy_l3_prodh3",
    "product_hierarchy_l4_prodh4",
    "product_hierarchy_l5_prodh5",
    "product_hierarchy_l6_prodh6",
  ]
);

// The hierarchy structure (paths L1..L6) comes from the language-independent T179 only.
// T179T is an optional [0..*] text table of T179 (SAP VDM: I_ProductHierarchyNode -> _Text),
// so it is LEFT JOINed per level and language for the descriptions. A missing translation of
// an intermediate node therefore blanks only that node's description instead of truncating
// the path.
publisher.publish(moduleContext.moduleId + "_" + tableConfig.tableName, publishConfig).query(
  (ctx) => `
WITH languages AS (
  -- Languages maintained in T179T per client; every structural path is published once per
  -- language.
  SELECT DISTINCT
    t179t.mandt,
    t179t.spras
  FROM ${ctx.ref(moduleConfig.sources.sapModule.datasetId, 't179t')} AS t179t
),
${ctx.when(ctx.incremental(), `existing_languages AS (
  -- (client, language) pairs already published. A pair that is not in the target yet (new
  -- language or newly replicated client) publishes all of its paths regardless of the
  -- source timestamps, because T179 and T179T replicate independently.
  SELECT DISTINCT
    client_mandt,
    language_key_spras
  FROM ${ctx.self()}
),`, "")}
h1 AS (
  SELECT
    t179.mandt AS client_mandt,
    t179.prodh AS product_hierarchy_l1_prodh1,
    t179.recordstamp
  FROM ${ctx.ref(moduleConfig.sources.sapModule.datasetId, 't179')} AS t179
  WHERE t179.stufe = '1'
),

h2 AS (
  SELECT
    t179.mandt AS client_mandt,
    t179.prodh AS product_hierarchy_l2_prodh2,
    t179.recordstamp
  FROM ${ctx.ref(moduleConfig.sources.sapModule.datasetId, 't179')} AS t179
  WHERE t179.stufe = '2'
),

h3 AS (
  SELECT
    t179.mandt AS client_mandt,
    t179.prodh AS product_hierarchy_l3_prodh3,
    t179.recordstamp
  FROM ${ctx.ref(moduleConfig.sources.sapModule.datasetId, 't179')} AS t179
  WHERE t179.stufe = '3'
),

h4 AS (
  SELECT
    t179.mandt AS client_mandt,
    t179.prodh AS product_hierarchy_l4_prodh4,
    t179.recordstamp
  FROM ${ctx.ref(moduleConfig.sources.sapModule.datasetId, 't179')} AS t179
  WHERE t179.stufe = '4'
),

h5 AS (
  SELECT
    t179.mandt AS client_mandt,
    t179.prodh AS product_hierarchy_l5_prodh5,
    t179.recordstamp
  FROM ${ctx.ref(moduleConfig.sources.sapModule.datasetId, 't179')} AS t179
  WHERE t179.stufe = '5'
),

h6 AS (
  SELECT
    t179.mandt AS client_mandt,
    t179.prodh AS product_hierarchy_l6_prodh6,
    t179.recordstamp
  FROM ${ctx.ref(moduleConfig.sources.sapModule.datasetId, 't179')} AS t179
  WHERE t179.stufe = '6'
)

SELECT
  h1.client_mandt AS client_mandt,
  languages.spras AS language_key_spras,
  h1.product_hierarchy_l1_prodh1 AS product_hierarchy_l1_prodh1,
  t1.vtext AS description_l1_vtext,
  COALESCE(h2.product_hierarchy_l2_prodh2, '') AS product_hierarchy_l2_prodh2,
  t2.vtext AS description_l2_vtext,
  COALESCE(h3.product_hierarchy_l3_prodh3, '') AS product_hierarchy_l3_prodh3,
  t3.vtext AS description_l3_vtext,
  COALESCE(h4.product_hierarchy_l4_prodh4, '') AS product_hierarchy_l4_prodh4,
  t4.vtext AS description_l4_vtext,
  COALESCE(h5.product_hierarchy_l5_prodh5, '') AS product_hierarchy_l5_prodh5,
  t5.vtext AS description_l5_vtext,
  COALESCE(h6.product_hierarchy_l6_prodh6, '') AS product_hierarchy_l6_prodh6,
  t6.vtext AS description_l6_vtext,
  GREATEST(
    IFNULL(h1.recordstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(h2.recordstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(h3.recordstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(h4.recordstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(h5.recordstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(h6.recordstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(t1.recordstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(t2.recordstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(t3.recordstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(t4.recordstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(t5.recordstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(t6.recordstamp, TIMESTAMP('1900-01-01 00:00:00+00'))
  ) AS source_last_updated_at,
  CURRENT_TIMESTAMP() AS bq_loaded_at
FROM h1
LEFT JOIN h2
  ON h1.client_mandt = h2.client_mandt
  AND STARTS_WITH(h2.product_hierarchy_l2_prodh2, h1.product_hierarchy_l1_prodh1)
LEFT JOIN h3
  ON h2.client_mandt = h3.client_mandt
  AND STARTS_WITH(h3.product_hierarchy_l3_prodh3, h2.product_hierarchy_l2_prodh2)
LEFT JOIN h4
  ON h3.client_mandt = h4.client_mandt
  AND STARTS_WITH(h4.product_hierarchy_l4_prodh4, h3.product_hierarchy_l3_prodh3)
LEFT JOIN h5
  ON h4.client_mandt = h5.client_mandt
  AND STARTS_WITH(h5.product_hierarchy_l5_prodh5, h4.product_hierarchy_l4_prodh4)
LEFT JOIN h6
  ON h5.client_mandt = h6.client_mandt
  AND STARTS_WITH(h6.product_hierarchy_l6_prodh6, h5.product_hierarchy_l5_prodh5)
INNER JOIN languages
  ON h1.client_mandt = languages.mandt
${ctx.when(ctx.incremental(), `LEFT JOIN existing_languages
  ON languages.mandt = existing_languages.client_mandt
  AND languages.spras = existing_languages.language_key_spras`, "")}
LEFT JOIN ${ctx.ref(moduleConfig.sources.sapModule.datasetId, 't179t')} AS t1
  ON h1.client_mandt = t1.mandt
  AND languages.spras = t1.spras
  AND h1.product_hierarchy_l1_prodh1 = t1.prodh
LEFT JOIN ${ctx.ref(moduleConfig.sources.sapModule.datasetId, 't179t')} AS t2
  ON h1.client_mandt = t2.mandt
  AND languages.spras = t2.spras
  AND h2.product_hierarchy_l2_prodh2 = t2.prodh
LEFT JOIN ${ctx.ref(moduleConfig.sources.sapModule.datasetId, 't179t')} AS t3
  ON h1.client_mandt = t3.mandt
  AND languages.spras = t3.spras
  AND h3.product_hierarchy_l3_prodh3 = t3.prodh
LEFT JOIN ${ctx.ref(moduleConfig.sources.sapModule.datasetId, 't179t')} AS t4
  ON h1.client_mandt = t4.mandt
  AND languages.spras = t4.spras
  AND h4.product_hierarchy_l4_prodh4 = t4.prodh
LEFT JOIN ${ctx.ref(moduleConfig.sources.sapModule.datasetId, 't179t')} AS t5
  ON h1.client_mandt = t5.mandt
  AND languages.spras = t5.spras
  AND h5.product_hierarchy_l5_prodh5 = t5.prodh
LEFT JOIN ${ctx.ref(moduleConfig.sources.sapModule.datasetId, 't179t')} AS t6
  ON h1.client_mandt = t6.mandt
  AND languages.spras = t6.spras
  AND h6.product_hierarchy_l6_prodh6 = t6.prodh
${sql_helper.buildDynamicWhere([
  ctx.when(
    ctx.incremental(),
    `(
      existing_languages.language_key_spras IS NULL
      OR ${incremental.getFilter(ctx, [
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "t1",
        "t2",
        "t3",
        "t4",
        "t5",
        "t6",
      ])}
    )`,
    ""
  ),
])}
`
).postOps((ctx) =>
  materializationType === "incremental" && ctx.incremental()
    ? [
        sql_helper.buildHierarchySentinelCleanupPostOp(
          ctx.self(),
          ["client_mandt", "language_key_spras", "product_hierarchy_l1_prodh1"],
          [
            "product_hierarchy_l2_prodh2",
            "product_hierarchy_l3_prodh3",
            "product_hierarchy_l4_prodh4",
            "product_hierarchy_l5_prodh5",
            "product_hierarchy_l6_prodh6",
          ]
        ),
      ]
    : []
);

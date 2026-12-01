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
const clientHelper = require("includes/cortex_v6_compatibility_client.js");
const mandt = clientHelper.getSapClient(moduleConfig);
const publish_config = require("includes/publish_config.js");
const publisher = require("includes/publisher.js");
const profitCenterHierarchySubclass = moduleConfig.moduleSettings?.profitCenterHierarchySubclass || 'A000';

const materializationType = tableConfig.materializationType || "view";

const publishConfig = publish_config.getPublishConfig(
  materializationType,
  tableConfig,
  moduleConfig,
  []
);

publisher.publish("profit_centers", publishConfig).query(
  (ctx) => `
-- SETHANAHIER0106 (S/4HANA), key MANDT, SETCLASS, SUBCLASS, HIERBASE, SUCC, stores hierarchy
-- nodes with SUCC < 0, SETNAME and HLEVEL = depth (root: SUCC = -1, HLEVEL = 0) and value rows with
-- SUCC > 0, HLEVEL = 0, an empty SETNAME and VALUE_FROM/VALUE_TO. PRED is the SUCC of the parent
-- node. The root node is not output: its children (nodes and centers) have parent = NULL.
-- A center gets level = parent node level + 1; the ancestor walk follows PRED -> SUCC.
WITH RECURSIVE hierarchy_nodes AS (
  SELECT
    child.mandt,
    child.setclass,
    child.subclass,
    child.hierbase AS hiername,
    child.succ,
    parent.succ AS parent_succ,
    child.setname AS node,
    parent.setname AS parent,
    child.hlevel AS level
  FROM
    ${ctx.ref(moduleConfig.sources.sapModule.datasetId, 'sethanahier0106')} AS child
  LEFT JOIN
    ${ctx.ref(moduleConfig.sources.sapModule.datasetId, 'sethanahier0106')} AS parent
    ON child.mandt = parent.mandt
    AND child.setclass = parent.setclass
    AND child.subclass = parent.subclass
    AND child.hierbase = parent.hierbase
    AND child.pred = parent.succ
    AND parent.hlevel != 0
  WHERE
    child.mandt = '${mandt}'
    AND child.setclass = '0106'
    AND child.subclass = '${profitCenterHierarchySubclass}'
    AND child.hlevel != 0
),

hierarchy_leaves AS (
  SELECT DISTINCT
    value_row.mandt,
    value_row.setclass,
    value_row.subclass,
    value_row.hierbase AS hiername,
    IF(parent.hlevel = 0, CAST(NULL AS INT64), parent.succ) AS parent_succ,
    c.prctr AS node,
    IF(parent.hlevel = 0, CAST(NULL AS STRING), parent.setname) AS parent,
    parent.hlevel + 1 AS level
  FROM
    ${ctx.ref(moduleConfig.sources.sapModule.datasetId, 'sethanahier0106')} AS value_row
  INNER JOIN
    ${ctx.ref(moduleConfig.sources.sapModule.datasetId, 'sethanahier0106')} AS parent
    ON value_row.mandt = parent.mandt
    AND value_row.setclass = parent.setclass
    AND value_row.subclass = parent.subclass
    AND value_row.hierbase = parent.hierbase
    AND value_row.pred = parent.succ
  INNER JOIN
    ${ctx.ref(moduleConfig.sources.sapModule.datasetId, 'cepc')} AS c
    ON value_row.mandt = c.mandt
    AND value_row.subclass = c.kokrs
    -- SAP stores initial CHAR values as blanks; a blank VALUE_TO means a single value.
    AND c.prctr BETWEEN TRIM(value_row.value_from)
      AND COALESCE(NULLIF(TRIM(value_row.value_to), ''), TRIM(value_row.value_from))
  WHERE
    value_row.mandt = '${mandt}'
    AND value_row.setclass = '0106'
    AND value_row.subclass = '${profitCenterHierarchySubclass}'
    AND value_row.hlevel = 0
    AND value_row.succ > 0
    AND COALESCE(TRIM(value_row.value_from), '') != ''
    AND c.datbi >= '9999-12-31'
),

profit_center_parents AS (
  SELECT
    mandt,
    setclass,
    subclass,
    hiername,
    parent_succ,
    parent,
    node,
    node AS profitcenter,
    level,
    TRUE AS isleafnode
  FROM
    hierarchy_leaves

  UNION ALL

  SELECT
    h.mandt,
    h.setclass,
    h.subclass,
    h.hiername,
    p.parent_succ,
    p.parent,
    p.node,
    h.profitcenter,
    p.level,
    FALSE AS isleafnode
  FROM
    profit_center_parents AS h
  INNER JOIN
    hierarchy_nodes AS p
    ON
      h.mandt = p.mandt
      AND h.setclass = p.setclass
      AND h.subclass = p.subclass
      AND h.hiername = p.hiername
      AND h.parent_succ = p.succ
)

SELECT DISTINCT
  mandt,
  setclass,
  subclass,
  hiername,
  parent,
  node,
  profitcenter,
  level,
  isleafnode
FROM
  profit_center_parents
`
);

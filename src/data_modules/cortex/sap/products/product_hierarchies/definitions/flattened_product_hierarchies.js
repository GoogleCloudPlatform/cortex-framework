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
if (materializationType === "incremental") {
  throw new Error(
    `Table '${tableConfig.tableName}' does not support 'incremental' materialization because ` +
      "parent re-anchoring, shallow-path transitions, and SAP V/76 deletions require a full " +
      "hierarchy rebuild. Remove 'materializationType: incremental' from custom tableSettings " +
      "to inherit the default 'table' materialization, or set 'materializationType' to " +
      "'table' or 'view'."
  );
}
const publish_config = require("includes/publish_config.js");
const publisher = require("includes/publisher.js");

const PRODUCT_NAME = tableConfig.tableName || "flattened_product_hierarchies";
const MAX_FLATTENED_LEVELS = 6;
const MAX_PRODHS_LEVELS = 9;
const MAX_PRODHS_LENGTH = 18;

/**
 * Resolves optional `filters.prodhs_cumulative_lengths` (cumulative character lengths of the
 * SAP DDIC `PRODHS` levels, e.g. `[5, 10, 18]` for standard 5/5/8 or `[1, 3, 5, 6, 8, 10]` for
 * 1/2/2/1/2/2). When provided, level `k` (`2..6`, up to the configured depth) anchors directly
 * to `RTRIM(SUBSTR(child.prodh, 1, L_{k-1}))` when `LENGTH(child.prodh) > L_{k-1}` instead of
 * longest-prefix `STARTS_WITH`, avoiding transient orphan adoption onto shorter non-parent
 * ancestors during replication lag (and dropping unconfigured levels beyond the list length).
 *
 * @param {*} value Raw `tableConfig.filters.prodhs_cumulative_lengths` value.
 * @return {?Array<number>} Validated strictly increasing cumulative lengths, or null when unset.
 */
function resolveProdhsCumulativeLengths(value) {
  if (value === undefined || value === null || typeof value === "function") {
    return null;
  }
  if (
    !Array.isArray(value) ||
    value.length < 2 ||
    value.length > MAX_PRODHS_LEVELS
  ) {
    throw new Error(
      `${PRODUCT_NAME}: filters.prodhs_cumulative_lengths must be a list of 2 to ` +
        `${MAX_PRODHS_LEVELS} strictly increasing positive integers (<= ${MAX_PRODHS_LENGTH}), ` +
        `got ${JSON.stringify(value)}.`
    );
  }
  const lengths = [];
  let prev = 0;
  for (const entry of value) {
    if (
      typeof entry !== "number" ||
      !Number.isInteger(entry) ||
      entry <= prev ||
      entry > MAX_PRODHS_LENGTH
    ) {
      throw new Error(
        `${PRODUCT_NAME}: filters.prodhs_cumulative_lengths must be strictly increasing positive ` +
          `integers (<= ${MAX_PRODHS_LENGTH}) matching SAP PRODHS cumulative offsets, got ` +
          `${JSON.stringify(value)}.`
      );
    }
    lengths.push(entry);
    prev = entry;
  }
  return lengths;
}

function buildParentRankedCte(cumulativeLengths) {
  if (cumulativeLengths === null) {
    return `t179_parent_ranked AS (
  SELECT
    child.client_mandt,
    child.prodh,
    child.level_num,
    child.recordstamp,
    parent.prodh AS parent_prodh,
    ROW_NUMBER() OVER (
      PARTITION BY child.client_mandt, child.prodh
      -- Equal-length prefixes of the same child are identical under T179 PK (mandt, prodh).
      ORDER BY LENGTH(parent.prodh) DESC
    ) AS _parent_rn
  FROM t179_nodes AS child
  INNER JOIN t179_nodes AS parent
    ON child.client_mandt = parent.client_mandt
    AND parent.level_num = child.level_num - 1
    AND LENGTH(parent.prodh) < LENGTH(child.prodh)
    AND STARTS_WITH(child.prodh, parent.prodh)
  WHERE child.level_num BETWEEN 2 AND ${MAX_FLATTENED_LEVELS}
),`;
  }
  const maxAnchoredLevel = Math.min(cumulativeLengths.length, MAX_FLATTENED_LEVELS);
  const parentLengthWhenClauses = cumulativeLengths
    .slice(0, maxAnchoredLevel - 1)
    .map(
      (len, idx) =>
        `WHEN ${idx + 2} THEN IF(LENGTH(child.prodh) > ${len} AND LENGTH(RTRIM(SUBSTR(child.prodh, ${len} + 1), ' ')) > 0, NULLIF(RTRIM(SUBSTR(child.prodh, 1, ${len}), ' '), ''), NULL)`
    )
    .join("\n      ");
  return `t179_parent_ranked AS (
  SELECT
    child.client_mandt,
    child.prodh,
    child.level_num,
    child.recordstamp,
    CASE child.level_num
      ${parentLengthWhenClauses}
    END AS parent_prodh,
    1 AS _parent_rn
  FROM t179_nodes AS child
  WHERE child.level_num BETWEEN 2 AND ${maxAnchoredLevel}
),`;
}

const filters =
  tableConfig.filters && typeof tableConfig.filters === "object" ? tableConfig.filters : {};
const prodhsCumulativeLengths = resolveProdhsCumulativeLengths(
  filters.prodhs_cumulative_lengths
);
const parentRankedCteSql = buildParentRankedCte(prodhsCumulativeLengths);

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
// When `filters.prodhs_cumulative_lengths` is configured (cumulative SAP DDIC `PRODHS` segment
// lengths, e.g. `[5, 10, 18]` or `[1, 3, 5, 6, 8, 10]`), each node at level 2..6 anchors by
// exact positional prefix `RTRIM(SUBSTR(prodh, 1, L_{k-1}))`, preventing transient orphan
// adoption onto shorter non-parent ancestors when the true parent is absent.
// When omitted (zero-config default), each node at level 2..6 is anchored to its immediate
// longest-prefix parent at level - 1 (`parent_prodh`), preventing variable-length or
// space-padded sibling codes from fanning out joins or hiding standalone leaves.
// T179T is an optional [0..*] text table of T179 (SAP VDM: I_ProductHierarchyNode -> _Text),
// so it is LEFT JOINed per level and language for the descriptions. A missing translation of
// an intermediate node therefore blanks only that node's description instead of truncating
// the path.
// Rebuilt as a full `table` (matching cost_center_hierarchy_flattened and
// profit_center_hierarchy_flattened) so parent re-anchoring and SAP V/76 deletions stay
// consistent without incremental target re-scans or ordered post-operation DELETEs.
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

t179_nodes AS (
  SELECT
    t179.mandt AS client_mandt,
    t179.prodh,
    CASE t179.stufe
      WHEN '1' THEN 1
      WHEN '2' THEN 2
      WHEN '3' THEN 3
      WHEN '4' THEN 4
      WHEN '5' THEN 5
      WHEN '6' THEN 6
    END AS level_num,
    t179.recordstamp
  FROM ${ctx.ref(moduleConfig.sources.sapModule.datasetId, 't179')} AS t179
  WHERE t179.stufe IN ('1', '2', '3', '4', '5', '6')
),

${parentRankedCteSql}

h1 AS (
  SELECT
    client_mandt,
    prodh AS product_hierarchy_l1_prodh1,
    recordstamp
  FROM t179_nodes
  WHERE level_num = 1
),

h2 AS (
  SELECT
    client_mandt,
    parent_prodh,
    prodh AS product_hierarchy_l2_prodh2,
    recordstamp
  FROM t179_parent_ranked
  WHERE level_num = 2
    AND _parent_rn = 1
),

h3 AS (
  SELECT
    client_mandt,
    parent_prodh,
    prodh AS product_hierarchy_l3_prodh3,
    recordstamp
  FROM t179_parent_ranked
  WHERE level_num = 3
    AND _parent_rn = 1
),

h4 AS (
  SELECT
    client_mandt,
    parent_prodh,
    prodh AS product_hierarchy_l4_prodh4,
    recordstamp
  FROM t179_parent_ranked
  WHERE level_num = 4
    AND _parent_rn = 1
),

h5 AS (
  SELECT
    client_mandt,
    parent_prodh,
    prodh AS product_hierarchy_l5_prodh5,
    recordstamp
  FROM t179_parent_ranked
  WHERE level_num = 5
    AND _parent_rn = 1
),

h6 AS (
  SELECT
    client_mandt,
    parent_prodh,
    prodh AS product_hierarchy_l6_prodh6,
    recordstamp
  FROM t179_parent_ranked
  WHERE level_num = 6
    AND _parent_rn = 1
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
  AND h2.parent_prodh = ${prodhsCumulativeLengths !== null ? "RTRIM(h1.product_hierarchy_l1_prodh1, ' ')" : "h1.product_hierarchy_l1_prodh1"}
LEFT JOIN h3
  ON h2.client_mandt = h3.client_mandt
  AND h3.parent_prodh = ${prodhsCumulativeLengths !== null ? "RTRIM(h2.product_hierarchy_l2_prodh2, ' ')" : "h2.product_hierarchy_l2_prodh2"}
LEFT JOIN h4
  ON h3.client_mandt = h4.client_mandt
  AND h4.parent_prodh = ${prodhsCumulativeLengths !== null ? "RTRIM(h3.product_hierarchy_l3_prodh3, ' ')" : "h3.product_hierarchy_l3_prodh3"}
LEFT JOIN h5
  ON h4.client_mandt = h5.client_mandt
  AND h5.parent_prodh = ${prodhsCumulativeLengths !== null ? "RTRIM(h4.product_hierarchy_l4_prodh4, ' ')" : "h4.product_hierarchy_l4_prodh4"}
LEFT JOIN h6
  ON h5.client_mandt = h6.client_mandt
  AND h6.parent_prodh = ${prodhsCumulativeLengths !== null ? "RTRIM(h5.product_hierarchy_l5_prodh5, ' ')" : "h5.product_hierarchy_l5_prodh5"}
INNER JOIN languages
  ON h1.client_mandt = languages.mandt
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
`
);

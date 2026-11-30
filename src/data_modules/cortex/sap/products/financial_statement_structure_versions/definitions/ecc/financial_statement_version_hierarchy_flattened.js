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
const sql_helper = require("includes/sql_helper.js");
const language = require("includes/language.js");
const alpha = require("includes/alpha.js");

const datasetId = moduleConfig.sources.sapModule.datasetId;
const tableName = tableConfig.tableName || "financial_statement_version_hierarchy_flattened";

const filters = tableConfig.filters || {};
const languages =
  Array.isArray(filters.languages) && filters.languages.length > 0
    ? filters.languages
    : [filters.fallback_language || "E"];
const fsvTextType = sql_helper.escapeSqlStringLiteral(filters.fsv_text_type || "K");
const includeUnassigned = Boolean(filters.include_unassigned);

const uniqueKeys = [
  "client_mandt",
  "chart_of_accounts_ktopl",
  "financial_statement_version_versn",
  "language_key_spras",
  "gl_account_number_saknr",
  "leaf_financial_statement_item_ergsl",
  "effective_balance_side",
  "hierarchy_node",
  "parent_node"
];

const publishConfig = publish_config.getPublishConfig(
  materializationType,
  tableConfig,
  moduleConfig,
  uniqueKeys
);

publisher
  .publish(moduleContext.moduleId + "_" + tableName, publishConfig)
  .query((ctx) => `
WITH RECURSIVE
  language_key AS (
    ${language.getLanguageKeys(ctx.ref(datasetId, "t002"), languages)}
  ),

  gl_accounts AS (
    SELECT
      mandt,
      ktopl,
      saknr,
      recordstamp
    FROM (
      SELECT
        mandt,
        TRIM(ktopl) AS ktopl,
        ${alpha.normalizeAlpha10("saknr")} AS saknr,
        IFNULL(recordstamp, TIMESTAMP('1900-01-01 00:00:00+00')) AS recordstamp,
        ROW_NUMBER() OVER (
          PARTITION BY mandt, TRIM(ktopl), ${alpha.normalizeAlpha10("saknr")}
          ORDER BY IFNULL(recordstamp, TIMESTAMP('1900-01-01 00:00:00+00')) DESC
        ) AS rn
      FROM
        ${ctx.ref(datasetId, "ska1")}
      WHERE
        COALESCE(TRIM(saknr), '') != ''
    )
    WHERE
      rn = 1
  ),

  gl_account_texts AS (
    SELECT
      mandt,
      ktopl,
      saknr,
      spras,
      gl_account_text,
      recordstamp
    FROM (
      SELECT
        mandt,
        TRIM(ktopl) AS ktopl,
        ${alpha.normalizeAlpha10("saknr")} AS saknr,
        spras,
        COALESCE(NULLIF(TRIM(txt50), ''), NULLIF(TRIM(txt20), '')) AS gl_account_text,
        IFNULL(recordstamp, TIMESTAMP('1900-01-01 00:00:00+00')) AS recordstamp,
        ROW_NUMBER() OVER (
          PARTITION BY mandt, TRIM(ktopl), ${alpha.normalizeAlpha10("saknr")}, spras
          ORDER BY IFNULL(recordstamp, TIMESTAMP('1900-01-01 00:00:00+00')) DESC
        ) AS rn
      FROM
        ${ctx.ref(datasetId, "skat")}
    )
    WHERE
      rn = 1
  ),

  fsv_texts AS (
    SELECT
      mandt,
      versn,
      spras,
      ergsl,
      txt45,
      recordstamp
    FROM (
      SELECT
        mandt,
        TRIM(versn) AS versn,
        spras,
        TRIM(ergsl) AS ergsl,
        NULLIF(TRIM(txt45), '') AS txt45,
        IFNULL(recordstamp, TIMESTAMP('1900-01-01 00:00:00+00')) AS recordstamp,
        ROW_NUMBER() OVER (
          PARTITION BY mandt, TRIM(versn), spras, TRIM(ergsl)
          ORDER BY
            IF(COALESCE(TRIM(txt45), '') = '', 1, 0) ASC,
            CASE WHEN TRIM(txtyp) = '${fsvTextType}' THEN 0 ELSE 1 END,
            TRIM(zeile) ASC,
            IFNULL(recordstamp, TIMESTAMP('1900-01-01 00:00:00+00')) DESC
        ) AS rn
      FROM
        ${ctx.ref(datasetId, "fagl_011qt")}
    )
    WHERE
      rn = 1
  ),

  ob58_raw_nodes AS (
    SELECT
      mandt,
      versn,
      raw_id,
      ergsl,
      raw_parent,
      stufe,
      sign,
      recordstamp
    FROM (
      SELECT
        mandt,
        TRIM(versn) AS versn,
        TRIM(id) AS raw_id,
        COALESCE(NULLIF(TRIM(ergsl), ''), TRIM(id)) AS ergsl,
        TRIM(COALESCE(parent, '')) AS raw_parent,
        SAFE_CAST(stufe AS INT64) AS stufe,
        TRIM(COALESCE(sign, '')) AS sign,
        IFNULL(recordstamp, TIMESTAMP('1900-01-01 00:00:00+00')) AS recordstamp,
        ROW_NUMBER() OVER (
          PARTITION BY mandt, TRIM(versn), TRIM(id)
          ORDER BY IFNULL(recordstamp, TIMESTAMP('1900-01-01 00:00:00+00')) DESC
        ) AS rn
      FROM
        ${ctx.ref(datasetId, "fagl_011pc")}
      WHERE
        COALESCE(TRIM(id), '') != ''
    )
    WHERE
      rn = 1
  ),

  structural_nodes AS (
    SELECT
      n.mandt,
      n.versn,
      n.raw_id,
      n.ergsl AS hierarchy_node,
      CASE
        WHEN n.raw_parent IN ('', '000000') OR n.raw_parent = n.raw_id THEN ''
        ELSE COALESCE(p_id.ergsl, n.raw_parent)
      END AS parent_node,
      CASE
        WHEN n.raw_parent IN ('', '000000') OR n.raw_parent = n.raw_id THEN ''
        ELSE COALESCE(p_id.raw_id, n.raw_parent)
      END AS parent_raw_id,
      (n.raw_parent IN ('', '000000') OR n.raw_parent = n.raw_id) AS is_root,
      n.stufe AS hierarchy_level_stufe,
      IF(n.sign IN ('-', 'X'), '-', CAST(NULL AS STRING)) AS change_sign_indicator_sign,
      GREATEST(
        n.recordstamp,
        IFNULL(p_id.recordstamp, TIMESTAMP('1900-01-01 00:00:00+00'))
      ) AS recordstamp
    FROM
      ob58_raw_nodes AS n
    LEFT JOIN
      ob58_raw_nodes AS p_id
      ON n.mandt = p_id.mandt
      AND n.versn = p_id.versn
      AND n.raw_parent = p_id.raw_id
  ),

  ob58_zc_intervals AS (
    SELECT
      mandt,
      TRIM(versn) AS versn,
      TRIM(ergsl) AS ergsl,
      TRIM(ktopl) AS ktopl,
      ${alpha.normalizeAlpha10("vonkt")} AS padded_vonkt,
      ${alpha.normalizeAlpha10("biskt")} AS padded_biskt,
      IF(TRIM(COALESCE(xsoll, '')) = 'X', 'X', CAST(NULL AS STRING)) AS debit_balance_indicator_xsoll,
      IF(TRIM(COALESCE(xhabn, '')) = 'X', 'X', CAST(NULL AS STRING)) AS credit_balance_indicator_xhabn,
      IF(TRIM(COALESCE(xverd, '')) = 'X', 'X', CAST(NULL AS STRING)) AS group_balance_indicator_xverd,
      IFNULL(recordstamp, TIMESTAMP('1900-01-01 00:00:00+00')) AS recordstamp
    FROM
      ${ctx.ref(datasetId, "fagl_011zc")}
  ),

  leaf_assignments AS (
    SELECT
      mandt,
      ktopl,
      versn,
      leaf_financial_statement_item_ergsl,
      gl_account_number_saknr,
      debit_balance_indicator_xsoll,
      credit_balance_indicator_xhabn,
      balance_indicator_balind,
      effective_balance_side,
      group_balance_indicator_xverd,
      recordstamp
    FROM (
      SELECT
        zc.mandt,
        zc.ktopl,
        zc.versn,
        zc.ergsl AS leaf_financial_statement_item_ergsl,
        ska1.saknr AS gl_account_number_saknr,
        zc.debit_balance_indicator_xsoll,
        zc.credit_balance_indicator_xhabn,
        CASE
          WHEN zc.debit_balance_indicator_xsoll = 'X' AND COALESCE(zc.credit_balance_indicator_xhabn, '') != 'X' THEN 'S'
          WHEN zc.credit_balance_indicator_xhabn = 'X' AND COALESCE(zc.debit_balance_indicator_xsoll, '') != 'X' THEN 'H'
          ELSE ''
        END AS balance_indicator_balind,
        CASE
          WHEN zc.debit_balance_indicator_xsoll = 'X' AND COALESCE(zc.credit_balance_indicator_xhabn, '') != 'X' THEN 'S'
          WHEN zc.credit_balance_indicator_xhabn = 'X' AND COALESCE(zc.debit_balance_indicator_xsoll, '') != 'X' THEN 'H'
          ELSE 'B'
        END AS effective_balance_side,
        zc.group_balance_indicator_xverd,
        GREATEST(
          zc.recordstamp,
          ska1.recordstamp
        ) AS recordstamp,
        ROW_NUMBER() OVER (
          PARTITION BY
            zc.mandt,
            zc.ktopl,
            zc.versn,
            zc.ergsl,
            ska1.saknr,
            CASE
              WHEN zc.debit_balance_indicator_xsoll = 'X' AND COALESCE(zc.credit_balance_indicator_xhabn, '') != 'X' THEN 'S'
              WHEN zc.credit_balance_indicator_xhabn = 'X' AND COALESCE(zc.debit_balance_indicator_xsoll, '') != 'X' THEN 'H'
              ELSE 'B'
            END
          ORDER BY zc.padded_vonkt DESC, zc.padded_biskt ASC
        ) AS rn
      FROM
        ob58_zc_intervals AS zc
      INNER JOIN
        gl_accounts AS ska1
        ON zc.mandt = ska1.mandt
        AND zc.ktopl = ska1.ktopl
        AND ska1.saknr BETWEEN zc.padded_vonkt AND zc.padded_biskt
    )
    WHERE
      rn = 1
  ),

  resolved_leaf_nodes AS (
    SELECT
      mandt,
      ktopl,
      versn,
      gl_account_number_saknr,
      leaf_financial_statement_item_ergsl,
      effective_balance_side,
      hierarchy_node,
      parent_node,
      node_raw_id,
      parent_raw_id,
      is_root,
      hierarchy_level_stufe,
      debit_balance_indicator_xsoll,
      credit_balance_indicator_xhabn,
      balance_indicator_balind,
      group_balance_indicator_xverd,
      change_sign_indicator_sign,
      recordstamp
    FROM (
      SELECT
        leaf.mandt,
        leaf.ktopl,
        leaf.versn,
        leaf.gl_account_number_saknr,
        leaf.leaf_financial_statement_item_ergsl,
        leaf.effective_balance_side,
        node.hierarchy_node,
        node.parent_node,
        node.raw_id AS node_raw_id,
        node.parent_raw_id,
        node.is_root,
        node.hierarchy_level_stufe,
        leaf.debit_balance_indicator_xsoll,
        leaf.credit_balance_indicator_xhabn,
        leaf.balance_indicator_balind,
        leaf.group_balance_indicator_xverd,
        node.change_sign_indicator_sign,
        GREATEST(
          leaf.recordstamp,
          node.recordstamp
        ) AS recordstamp,
        ROW_NUMBER() OVER (
          PARTITION BY
            leaf.mandt,
            leaf.ktopl,
            leaf.versn,
            leaf.gl_account_number_saknr,
            leaf.leaf_financial_statement_item_ergsl,
            leaf.effective_balance_side
          ORDER BY
            node.raw_id ASC
        ) AS rn
      FROM
        leaf_assignments AS leaf
      INNER JOIN
        structural_nodes AS node
        ON leaf.mandt = node.mandt
        AND leaf.versn = node.versn
        AND leaf.leaf_financial_statement_item_ergsl = node.hierarchy_node
    )
    WHERE
      rn = 1
  ),

  hierarchy AS (
    SELECT
      leaf.mandt,
      leaf.ktopl,
      leaf.versn,
      leaf.gl_account_number_saknr,
      leaf.leaf_financial_statement_item_ergsl,
      leaf.effective_balance_side,
      leaf.hierarchy_node,
      leaf.parent_node,
      leaf.node_raw_id,
      leaf.parent_raw_id,
      leaf.is_root,
      0 AS level,
      leaf.hierarchy_level_stufe,
      TRUE AS is_leaf_node,
      CASE
        WHEN leaf.is_root THEN 'R'
        WHEN leaf.effective_balance_side IN ('S', 'H') THEN 'O'
        ELSE 'N'
      END AS node_type_nodetype,
      leaf.debit_balance_indicator_xsoll,
      leaf.credit_balance_indicator_xhabn,
      leaf.balance_indicator_balind,
      leaf.group_balance_indicator_xverd,
      leaf.change_sign_indicator_sign,
      IF(leaf.change_sign_indicator_sign = '-', -1, 1) AS cumulative_sign_multiplier,
      [leaf.node_raw_id] AS visited_raw_ids,
      [leaf.hierarchy_node] AS visited_nodes,
      leaf.recordstamp
    FROM
      resolved_leaf_nodes AS leaf

    UNION ALL

    SELECT
      child.mandt,
      child.ktopl,
      child.versn,
      child.gl_account_number_saknr,
      child.leaf_financial_statement_item_ergsl,
      child.effective_balance_side,
      parent.hierarchy_node,
      parent.parent_node,
      parent.raw_id AS node_raw_id,
      parent.parent_raw_id,
      parent.is_root,
      child.level + 1 AS level,
      parent.hierarchy_level_stufe,
      FALSE AS is_leaf_node,
      CASE
        WHEN parent.is_root THEN 'R'
        ELSE 'N'
      END AS node_type_nodetype,
      child.debit_balance_indicator_xsoll,
      child.credit_balance_indicator_xhabn,
      child.balance_indicator_balind,
      child.group_balance_indicator_xverd,
      parent.change_sign_indicator_sign,
      child.cumulative_sign_multiplier * IF(parent.change_sign_indicator_sign = '-', -1, 1) AS cumulative_sign_multiplier,
      ARRAY_CONCAT(child.visited_raw_ids, [parent.raw_id]) AS visited_raw_ids,
      ARRAY_CONCAT(child.visited_nodes, [parent.hierarchy_node]) AS visited_nodes,
      GREATEST(
        child.recordstamp,
        parent.recordstamp
      ) AS recordstamp
    FROM
      hierarchy AS child
    INNER JOIN
      structural_nodes AS parent
      ON child.mandt = parent.mandt
      AND child.versn = parent.versn
      AND child.parent_raw_id = parent.raw_id
    WHERE
      NOT child.is_root
      AND child.parent_raw_id != ''
      AND parent.raw_id NOT IN UNNEST(child.visited_raw_ids)
      AND parent.hierarchy_node NOT IN UNNEST(child.visited_nodes)
      AND child.level < 25
  ),

  hierarchy_with_roots AS (
    SELECT
      h.mandt,
      h.ktopl,
      h.versn,
      h.gl_account_number_saknr,
      h.leaf_financial_statement_item_ergsl,
      h.effective_balance_side,
      h.hierarchy_node,
      h.parent_node,
      h.node_raw_id,
      h.parent_raw_id,
      h.is_root,
      h.level,
      h.hierarchy_level_stufe,
      h.is_leaf_node,
      h.node_type_nodetype,
      h.debit_balance_indicator_xsoll,
      h.credit_balance_indicator_xhabn,
      h.balance_indicator_balind,
      h.group_balance_indicator_xverd,
      h.change_sign_indicator_sign,
      h.cumulative_sign_multiplier,
      h.recordstamp,
      h.visited_raw_ids,
      h.visited_nodes,
      MAX(
        CASE
          WHEN h.hierarchy_node = '00NOTASSGND'
            OR h.parent_node = '00NOTASSGND'
            OR h.leaf_financial_statement_item_ergsl = '00NOTASSGND'
            OR COALESCE(NULLIF(LTRIM(h.hierarchy_node, '0'), ''), '0') = 'NOTASSGND'
            OR COALESCE(NULLIF(LTRIM(h.parent_node, '0'), ''), '0') = 'NOTASSGND'
            OR COALESCE(NULLIF(LTRIM(h.node_raw_id, '0'), ''), '0') = 'NOTASSGND'
            OR COALESCE(NULLIF(LTRIM(h.parent_raw_id, '0'), ''), '0') = 'NOTASSGND'
            OR COALESCE(NULLIF(LTRIM(h.leaf_financial_statement_item_ergsl, '0'), ''), '0') = 'NOTASSGND'
          THEN 1
          ELSE 0
        END
      ) OVER (
        PARTITION BY
          h.mandt,
          h.ktopl,
          h.versn,
          h.gl_account_number_saknr,
          h.leaf_financial_statement_item_ergsl,
          h.effective_balance_side
      ) AS path_has_unassigned,
      MAX(IF(h.is_root, h.hierarchy_node, NULL)) OVER (
        PARTITION BY
          h.mandt,
          h.ktopl,
          h.versn,
          h.gl_account_number_saknr,
          h.leaf_financial_statement_item_ergsl,
          h.effective_balance_side
      ) AS path_root_node
    FROM
      hierarchy AS h
  )

SELECT
  h.mandt AS client_mandt,
  h.ktopl AS chart_of_accounts_ktopl,
  h.versn AS financial_statement_version_versn,
  language_key.language_key_spras AS language_key_spras,
  h.gl_account_number_saknr AS gl_account_number_saknr,
  h.leaf_financial_statement_item_ergsl AS leaf_financial_statement_item_ergsl,
  h.effective_balance_side AS effective_balance_side,
  h.hierarchy_node AS hierarchy_node,
  h.parent_node AS parent_node,
  'FSVN' AS hierarchy_type_hrytyp,
  '000' AS hierarchy_version_hryver,
  COALESCE(root_qt.txt45, h.versn) AS hierarchy_name_text,
  node_qt.txt45 AS hierarchy_node_text,
  parent_qt.txt45 AS parent_node_text,
  gl_text.gl_account_text AS gl_account_text,
  h.level AS level,
  h.hierarchy_level_stufe AS hierarchy_level_stufe,
  h.is_leaf_node AS is_leaf_node,
  h.node_type_nodetype AS node_type_nodetype,
  h.debit_balance_indicator_xsoll AS debit_balance_indicator_xsoll,
  h.credit_balance_indicator_xhabn AS credit_balance_indicator_xhabn,
  h.balance_indicator_balind AS balance_indicator_balind,
  h.group_balance_indicator_xverd AS group_balance_indicator_xverd,
  h.change_sign_indicator_sign AS change_sign_indicator_sign,
  h.cumulative_sign_multiplier AS cumulative_sign_multiplier,
  DATE('1900-01-01') AS valid_from_date_hryvalfrom,
  DATE('9999-12-31') AS valid_to_date_hryvalto,
  GREATEST(
    IFNULL(h.recordstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(root_qt.recordstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(node_qt.recordstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(parent_qt.recordstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(gl_text.recordstamp, TIMESTAMP('1900-01-01 00:00:00+00'))
  ) AS source_last_updated_at,
  CURRENT_TIMESTAMP() AS bq_loaded_at
FROM
  hierarchy_with_roots AS h
CROSS JOIN
  language_key
LEFT JOIN
  fsv_texts AS root_qt
  ON h.mandt = root_qt.mandt
  AND h.versn = root_qt.versn
  AND language_key.language_key_spras = root_qt.spras
  AND h.path_root_node = root_qt.ergsl
LEFT JOIN
  fsv_texts AS node_qt
  ON h.mandt = node_qt.mandt
  AND h.versn = node_qt.versn
  AND language_key.language_key_spras = node_qt.spras
  AND h.hierarchy_node = node_qt.ergsl
LEFT JOIN
  fsv_texts AS parent_qt
  ON h.mandt = parent_qt.mandt
  AND h.versn = parent_qt.versn
  AND language_key.language_key_spras = parent_qt.spras
  AND h.parent_node != ''
  AND h.parent_node = parent_qt.ergsl
LEFT JOIN
  gl_account_texts AS gl_text
  ON h.mandt = gl_text.mandt
  AND h.ktopl = gl_text.ktopl
  AND h.gl_account_number_saknr = gl_text.saknr
  AND language_key.language_key_spras = gl_text.spras
WHERE
  ${includeUnassigned ? "TRUE" : "h.path_has_unassigned = 0"}
`);

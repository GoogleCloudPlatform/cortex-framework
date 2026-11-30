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
const hierarchySourceMode = sql_helper.escapeSqlStringLiteral(
  String(filters.hierarchy_source_mode || "auto").toLowerCase()
);
const hierarchyTypes =
  Array.isArray(filters.hierarchy_types) && filters.hierarchy_types.length > 0
    ? filters.hierarchy_types
    : ["FSVN", "0109"];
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

  hrrp_texts AS (
    SELECT
      mandt,
      spras,
      hryid,
      hryver,
      hrynode,
      nodetxt,
      recordstamp
    FROM (
      SELECT
        mandt,
        spras,
        TRIM(hryid) AS hryid,
        TRIM(hryver) AS hryver,
        TRIM(hrynode) AS hrynode,
        NULLIF(TRIM(nodetxt), '') AS nodetxt,
        IFNULL(recordstamp, TIMESTAMP('1900-01-01 00:00:00+00')) AS recordstamp,
        ROW_NUMBER() OVER (
          PARTITION BY mandt, spras, TRIM(hryid), TRIM(hryver), TRIM(hrynode)
          ORDER BY
            IF(COALESCE(TRIM(nodetxt), '') = '', 1, 0) ASC,
            COALESCE(TRIM(nodecls), '') ASC,
            SAFE_CAST(hryvalto AS DATE) DESC,
            SAFE_CAST(hryvalfrom AS DATE) DESC,
            IFNULL(recordstamp, TIMESTAMP('1900-01-01 00:00:00+00')) DESC
        ) AS rn
      FROM
        ${ctx.ref(datasetId, "hrrp_nodet")}
    )
    WHERE
      rn = 1
  ),

  active_hrrp_directory AS (
    SELECT
      mandt,
      hryid,
      hryver,
      hrytyp,
      hryvalfrom,
      hryvalto,
      recordstamp
    FROM (
      SELECT
        d.mandt,
        TRIM(d.hryid) AS hryid,
        TRIM(d.hryver) AS hryver,
        TRIM(d.hrytyp) AS hrytyp,
        COALESCE(SAFE_CAST(d.hryvalfrom AS DATE), DATE('1900-01-01')) AS hryvalfrom,
        COALESCE(SAFE_CAST(d.hryvalto AS DATE), DATE('9999-12-31')) AS hryvalto,
        IFNULL(d.recordstamp, TIMESTAMP('1900-01-01 00:00:00+00')) AS recordstamp,
        ROW_NUMBER() OVER (
          PARTITION BY d.mandt, TRIM(d.hryid)
          ORDER BY
            COALESCE(SAFE_CAST(TRIM(d.hryver) AS INT64), -1) DESC,
            TRIM(d.hryver) DESC,
            COALESCE(SAFE_CAST(d.hryvalfrom AS DATE), DATE('1900-01-01')) DESC
        ) AS rn
      FROM
        ${ctx.ref(datasetId, "hrrp_directory")} AS d
      WHERE
        '${hierarchySourceMode}' IN ('auto', 'hrrp')
        AND TRIM(d.hrytyp) IN (${sql_helper.formatFilterArray(hierarchyTypes)})
        AND COALESCE(SAFE_CAST(d.hryvalto AS DATE), DATE('9999-12-31')) = DATE('9999-12-31')
        AND EXISTS (
          SELECT 1
          FROM ${ctx.ref(datasetId, "hrrp_node")} AS n
          WHERE n.mandt = d.mandt
            AND TRIM(n.hryid) = TRIM(d.hryid)
            AND TRIM(n.hryver) = TRIM(d.hryver)
            AND COALESCE(SAFE_CAST(n.hryvalto AS DATE), DATE('9999-12-31')) = COALESCE(SAFE_CAST(d.hryvalto AS DATE), DATE('9999-12-31'))
            AND (
              TRIM(n.nodetype) = 'L'
              OR (
                TRIM(n.nodetype) IN ('N', 'O', 'M', 'K', 'A')
                AND COALESCE(NULLIF(LTRIM(TRIM(n.parnode), '0'), ''), '') != ''
              )
            )
        )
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

  ob58_structural_nodes AS (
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

  ob58_sign_lookup AS (
    SELECT
      mandt,
      versn,
      hierarchy_node,
      change_sign_indicator_sign,
      recordstamp
    FROM (
      SELECT
        mandt,
        versn,
        hierarchy_node,
        change_sign_indicator_sign,
        recordstamp,
        ROW_NUMBER() OVER (
          PARTITION BY mandt, versn, hierarchy_node
          ORDER BY raw_id ASC
        ) AS rn
      FROM
        ob58_structural_nodes
    )
    WHERE
      rn = 1
  ),

  hrrp_raw_nodes AS (
    SELECT
      mandt,
      versn,
      hryver,
      hrytyp,
      hryvalfrom,
      hryvalto,
      raw_id,
      hierarchy_node,
      raw_parnode,
      is_root,
      hierarchy_level_stufe,
      raw_nodetype,
      recordstamp
    FROM (
      SELECT
        n.mandt,
        d.hryid AS versn,
        d.hryver,
        d.hrytyp,
        d.hryvalfrom,
        d.hryvalto,
        TRIM(n.hrynode) AS raw_id,
        COALESCE(NULLIF(TRIM(n.nodevalue), ''), TRIM(n.hrynode)) AS hierarchy_node,
        CASE
          WHEN TRIM(n.nodetype) = 'R' OR COALESCE(NULLIF(LTRIM(TRIM(n.parnode), '0'), ''), '') = '' THEN ''
          ELSE COALESCE(TRIM(n.parnode), '')
        END AS raw_parnode,
        (TRIM(n.nodetype) = 'R' OR COALESCE(NULLIF(LTRIM(TRIM(n.parnode), '0'), ''), '') = '') AS is_root,
        SAFE_CAST(TRIM(CAST(n.hrylevel AS STRING)) AS INT64) AS hierarchy_level_stufe,
        TRIM(n.nodetype) AS raw_nodetype,
        GREATEST(
          d.recordstamp,
          IFNULL(n.recordstamp, TIMESTAMP('1900-01-01 00:00:00+00'))
        ) AS recordstamp,
        ROW_NUMBER() OVER (
          PARTITION BY n.mandt, d.hryid, d.hryver, TRIM(n.hrynode)
          ORDER BY SAFE_CAST(TRIM(CAST(n.hryseqnbr AS STRING)) AS INT64) ASC, TRIM(n.hrynode) ASC
        ) AS rn
      FROM
        ${ctx.ref(datasetId, "hrrp_node")} AS n
      INNER JOIN
        active_hrrp_directory AS d
        ON n.mandt = d.mandt
        AND TRIM(n.hryid) = d.hryid
        AND TRIM(n.hryver) = d.hryver
        AND COALESCE(SAFE_CAST(n.hryvalto AS DATE), DATE('9999-12-31')) = d.hryvalto
      WHERE
        TRIM(n.nodetype) != 'D'
        AND TRIM(n.nodetype) IN ('R', 'N', 'O', 'M', 'K', 'A')
    )
    WHERE
      rn = 1
  ),

  hrrp_structural_nodes AS (
    SELECT
      mandt,
      versn,
      hryver,
      hrytyp,
      hryvalfrom,
      hryvalto,
      raw_id,
      hierarchy_node,
      parent_node,
      parent_raw_id,
      is_root,
      hierarchy_level_stufe,
      raw_nodetype,
      change_sign_indicator_sign,
      recordstamp
    FROM (
      SELECT
        n.mandt,
        n.versn,
        n.hryver,
        n.hrytyp,
        n.hryvalfrom,
        n.hryvalto,
        n.raw_id,
        n.hierarchy_node,
        CASE
          WHEN n.is_root THEN ''
          ELSE COALESCE(parent_n.hierarchy_node, n.raw_parnode)
        END AS parent_node,
        CASE
          WHEN n.is_root THEN ''
          ELSE COALESCE(parent_n.raw_id, n.raw_parnode)
        END AS parent_raw_id,
        n.is_root,
        n.hierarchy_level_stufe,
        n.raw_nodetype,
        sign_lkp.change_sign_indicator_sign,
        GREATEST(
          n.recordstamp,
          IFNULL(sign_lkp.recordstamp, TIMESTAMP('1900-01-01 00:00:00+00'))
        ) AS recordstamp,
        ROW_NUMBER() OVER (
          PARTITION BY n.mandt, n.versn, n.hryver, n.raw_id
          ORDER BY
            CASE
              WHEN n.raw_parnode = parent_n.raw_id THEN 0
              ELSE 1
            END,
            parent_n.raw_id ASC
        ) AS rn
      FROM
        hrrp_raw_nodes AS n
      LEFT JOIN
        hrrp_raw_nodes AS parent_n
        ON n.mandt = parent_n.mandt
        AND n.versn = parent_n.versn
        AND n.hryver = parent_n.hryver
        AND NOT n.is_root
        AND n.raw_parnode = parent_n.raw_id
      LEFT JOIN
        ob58_sign_lookup AS sign_lkp
        ON n.mandt = sign_lkp.mandt
        AND n.versn = sign_lkp.versn
        AND n.hierarchy_node = sign_lkp.hierarchy_node
    )
    WHERE
      rn = 1
  ),

  structural_nodes AS (
    SELECT
      mandt,
      versn,
      hryver,
      hrytyp,
      hryvalfrom,
      hryvalto,
      raw_id,
      hierarchy_node,
      parent_node,
      parent_raw_id,
      is_root,
      hierarchy_level_stufe,
      raw_nodetype,
      change_sign_indicator_sign,
      recordstamp
    FROM
      hrrp_structural_nodes

    UNION ALL

    SELECT
      pc.mandt,
      pc.versn,
      '000' AS hryver,
      'FSVN' AS hrytyp,
      DATE('1900-01-01') AS hryvalfrom,
      DATE('9999-12-31') AS hryvalto,
      pc.raw_id,
      pc.hierarchy_node,
      pc.parent_node,
      pc.parent_raw_id,
      pc.is_root,
      pc.hierarchy_level_stufe,
      CAST(NULL AS STRING) AS raw_nodetype,
      pc.change_sign_indicator_sign,
      pc.recordstamp
    FROM
      ob58_structural_nodes AS pc
    LEFT JOIN
      active_hrrp_directory AS d
      ON pc.mandt = d.mandt
      AND pc.versn = d.hryid
    WHERE
      '${hierarchySourceMode}' IN ('auto', 'ob58')
      AND ('${hierarchySourceMode}' = 'ob58' OR d.hryid IS NULL)
  ),

  hrrp_leaf_assignments AS (
    SELECT
      mandt,
      ktopl,
      versn,
      hryver,
      leaf_node_raw_id,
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
        leaf_acct.mandt,
        TRIM(leaf_acct.nodecls) AS ktopl,
        d.hryid AS versn,
        d.hryver,
        COALESCE(parent_item.raw_id, TRIM(leaf_acct.parnode)) AS leaf_node_raw_id,
        COALESCE(parent_item.hierarchy_node, TRIM(leaf_acct.parnode)) AS leaf_financial_statement_item_ergsl,
        ${alpha.normalizeAlpha10("leaf_acct.nodevalue")} AS gl_account_number_saknr,
        CASE
          WHEN TRIM(COALESCE(leaf_acct.balind, '')) = 'S' THEN 'X'
          WHEN TRIM(COALESCE(leaf_acct.balind, '')) = 'H' THEN CAST(NULL AS STRING)
          ELSE zc.debit_balance_indicator_xsoll
        END AS debit_balance_indicator_xsoll,
        CASE
          WHEN TRIM(COALESCE(leaf_acct.balind, '')) = 'H' THEN 'X'
          WHEN TRIM(COALESCE(leaf_acct.balind, '')) = 'S' THEN CAST(NULL AS STRING)
          ELSE zc.credit_balance_indicator_xhabn
        END AS credit_balance_indicator_xhabn,
        CASE
          WHEN TRIM(COALESCE(leaf_acct.balind, '')) IN ('S', 'H') THEN TRIM(leaf_acct.balind)
          WHEN zc.debit_balance_indicator_xsoll = 'X' AND COALESCE(zc.credit_balance_indicator_xhabn, '') != 'X' THEN 'S'
          WHEN zc.credit_balance_indicator_xhabn = 'X' AND COALESCE(zc.debit_balance_indicator_xsoll, '') != 'X' THEN 'H'
          ELSE ''
        END AS balance_indicator_balind,
        CASE
          WHEN TRIM(COALESCE(leaf_acct.balind, '')) IN ('S', 'H') THEN TRIM(leaf_acct.balind)
          WHEN zc.debit_balance_indicator_xsoll = 'X' AND COALESCE(zc.credit_balance_indicator_xhabn, '') != 'X' THEN 'S'
          WHEN zc.credit_balance_indicator_xhabn = 'X' AND COALESCE(zc.debit_balance_indicator_xsoll, '') != 'X' THEN 'H'
          ELSE 'B'
        END AS effective_balance_side,
        zc.group_balance_indicator_xverd,
        GREATEST(
          d.recordstamp,
          IFNULL(leaf_acct.recordstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
          IFNULL(parent_item.recordstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
          IFNULL(zc.recordstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
          IFNULL(ska1.recordstamp, TIMESTAMP('1900-01-01 00:00:00+00'))
        ) AS recordstamp,
        ROW_NUMBER() OVER (
          PARTITION BY
            leaf_acct.mandt,
            TRIM(leaf_acct.nodecls),
            d.hryid,
            d.hryver,
            COALESCE(parent_item.raw_id, TRIM(leaf_acct.parnode)),
            ${alpha.normalizeAlpha10("leaf_acct.nodevalue")},
            CASE
              WHEN TRIM(COALESCE(leaf_acct.balind, '')) IN ('S', 'H') THEN TRIM(leaf_acct.balind)
              WHEN zc.debit_balance_indicator_xsoll = 'X' AND COALESCE(zc.credit_balance_indicator_xhabn, '') != 'X' THEN 'S'
              WHEN zc.credit_balance_indicator_xhabn = 'X' AND COALESCE(zc.debit_balance_indicator_xsoll, '') != 'X' THEN 'H'
              ELSE 'B'
            END
          ORDER BY
            CASE
              WHEN TRIM(leaf_acct.parnode) = parent_item.raw_id THEN 0
              ELSE 1
            END,
            CASE
              WHEN TRIM(COALESCE(leaf_acct.balind, '')) = 'S' AND zc.debit_balance_indicator_xsoll = 'X' THEN 0
              WHEN TRIM(COALESCE(leaf_acct.balind, '')) = 'H' AND zc.credit_balance_indicator_xhabn = 'X' THEN 0
              ELSE 1
            END,
            zc.padded_vonkt DESC,
            zc.padded_biskt ASC
        ) AS rn
      FROM
        ${ctx.ref(datasetId, "hrrp_node")} AS leaf_acct
      INNER JOIN
        active_hrrp_directory AS d
        ON leaf_acct.mandt = d.mandt
        AND TRIM(leaf_acct.hryid) = d.hryid
        AND TRIM(leaf_acct.hryver) = d.hryver
        AND COALESCE(SAFE_CAST(leaf_acct.hryvalto AS DATE), DATE('9999-12-31')) = d.hryvalto
      LEFT JOIN
        hrrp_structural_nodes AS parent_item
        ON leaf_acct.mandt = parent_item.mandt
        AND d.hryid = parent_item.versn
        AND d.hryver = parent_item.hryver
        AND TRIM(leaf_acct.parnode) = parent_item.raw_id
      LEFT JOIN
        ob58_zc_intervals AS zc
        ON leaf_acct.mandt = zc.mandt
        AND d.hryid = zc.versn
        AND TRIM(leaf_acct.nodecls) = zc.ktopl
        AND COALESCE(parent_item.hierarchy_node, TRIM(leaf_acct.parnode)) = zc.ergsl
        AND (${alpha.normalizeAlpha10("leaf_acct.nodevalue")}) BETWEEN zc.padded_vonkt AND zc.padded_biskt
      LEFT JOIN
        gl_accounts AS ska1
        ON leaf_acct.mandt = ska1.mandt
        AND TRIM(leaf_acct.nodecls) = ska1.ktopl
        AND (${alpha.normalizeAlpha10("leaf_acct.nodevalue")}) = ska1.saknr
      WHERE
        TRIM(leaf_acct.nodetype) = 'L'
        AND COALESCE(TRIM(leaf_acct.nodecls), '') != ''
        AND COALESCE(TRIM(leaf_acct.nodevalue), '') != ''
    )
    WHERE
      rn = 1
  ),

  ob58_fallback_leaf_assignments AS (
    SELECT
      mandt,
      ktopl,
      versn,
      '000' AS hryver,
      CAST(NULL AS STRING) AS leaf_node_raw_id,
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
      LEFT JOIN
        active_hrrp_directory AS d
        ON zc.mandt = d.mandt
        AND zc.versn = d.hryid
      WHERE
        '${hierarchySourceMode}' IN ('auto', 'ob58')
        AND ('${hierarchySourceMode}' = 'ob58' OR d.hryid IS NULL)
    )
    WHERE
      rn = 1
  ),

  leaf_assignments AS (
    SELECT * FROM hrrp_leaf_assignments
    UNION ALL
    SELECT * FROM ob58_fallback_leaf_assignments
  ),

  resolved_leaf_nodes AS (
    SELECT
      mandt,
      ktopl,
      versn,
      hryver,
      hrytyp,
      hryvalfrom,
      hryvalto,
      gl_account_number_saknr,
      leaf_financial_statement_item_ergsl,
      effective_balance_side,
      hierarchy_node,
      parent_node,
      node_raw_id,
      parent_raw_id,
      is_root,
      hierarchy_level_stufe,
      raw_nodetype,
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
        node.hryver,
        node.hrytyp,
        node.hryvalfrom,
        node.hryvalto,
        leaf.gl_account_number_saknr,
        node.hierarchy_node AS leaf_financial_statement_item_ergsl,
        leaf.effective_balance_side,
        node.hierarchy_node,
        node.parent_node,
        node.raw_id AS node_raw_id,
        node.parent_raw_id,
        node.is_root,
        node.hierarchy_level_stufe,
        node.raw_nodetype,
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
            node.hryver,
            leaf.gl_account_number_saknr,
            COALESCE(leaf.leaf_node_raw_id, leaf.leaf_financial_statement_item_ergsl),
            leaf.effective_balance_side
          ORDER BY
            CASE
              WHEN leaf.leaf_node_raw_id IS NOT NULL AND leaf.leaf_node_raw_id = node.raw_id THEN 0
              WHEN leaf.leaf_financial_statement_item_ergsl = node.hierarchy_node THEN 1
              ELSE 2
            END,
            node.raw_id ASC
        ) AS rn
      FROM
        leaf_assignments AS leaf
      INNER JOIN
        structural_nodes AS node
        ON leaf.mandt = node.mandt
        AND leaf.versn = node.versn
        AND leaf.hryver = node.hryver
        AND (
          (leaf.leaf_node_raw_id IS NOT NULL AND leaf.leaf_node_raw_id = node.raw_id)
          OR (
            leaf.leaf_node_raw_id IS NULL
            AND leaf.leaf_financial_statement_item_ergsl = node.hierarchy_node
          )
        )
    )
    WHERE
      rn = 1
  ),

  hierarchy AS (
    SELECT
      leaf.mandt,
      leaf.ktopl,
      leaf.versn,
      leaf.hryver,
      leaf.hrytyp,
      leaf.hryvalfrom,
      leaf.hryvalto,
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
      COALESCE(
        leaf.raw_nodetype,
        CASE
          WHEN leaf.is_root THEN 'R'
          WHEN leaf.effective_balance_side IN ('S', 'H') THEN 'O'
          ELSE 'N'
        END
      ) AS node_type_nodetype,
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
      child.hryver,
      child.hrytyp,
      child.hryvalfrom,
      child.hryvalto,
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
      COALESCE(
        parent.raw_nodetype,
        CASE
          WHEN parent.is_root THEN 'R'
          ELSE 'N'
        END
      ) AS node_type_nodetype,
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
      AND child.hryver = parent.hryver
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
      h.hryver,
      h.hrytyp,
      h.hryvalfrom,
      h.hryvalto,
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
          h.hryver,
          h.gl_account_number_saknr,
          h.leaf_financial_statement_item_ergsl,
          h.effective_balance_side
      ) AS path_has_unassigned,
      MAX(IF(h.is_root, h.hierarchy_node, NULL)) OVER (
        PARTITION BY
          h.mandt,
          h.ktopl,
          h.versn,
          h.hryver,
          h.gl_account_number_saknr,
          h.leaf_financial_statement_item_ergsl,
          h.effective_balance_side
      ) AS path_root_node,
      MAX(IF(h.is_root, h.node_raw_id, NULL)) OVER (
        PARTITION BY
          h.mandt,
          h.ktopl,
          h.versn,
          h.hryver,
          h.gl_account_number_saknr,
          h.leaf_financial_statement_item_ergsl,
          h.effective_balance_side
      ) AS path_root_raw_id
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
  h.hrytyp AS hierarchy_type_hrytyp,
  h.hryver AS hierarchy_version_hryver,
  COALESCE(root_nodet.nodetxt, root_qt.txt45, dir_nodet.nodetxt, h.versn) AS hierarchy_name_text,
  COALESCE(node_nodet.nodetxt, node_qt.txt45) AS hierarchy_node_text,
  COALESCE(parent_nodet.nodetxt, parent_qt.txt45) AS parent_node_text,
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
  h.hryvalfrom AS valid_from_date_hryvalfrom,
  h.hryvalto AS valid_to_date_hryvalto,
  GREATEST(
    IFNULL(h.recordstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(dir_nodet.recordstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(root_nodet.recordstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(root_qt.recordstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(node_nodet.recordstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(node_qt.recordstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(parent_nodet.recordstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(parent_qt.recordstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(gl_text.recordstamp, TIMESTAMP('1900-01-01 00:00:00+00'))
  ) AS source_last_updated_at,
  CURRENT_TIMESTAMP() AS bq_loaded_at
FROM
  hierarchy_with_roots AS h
CROSS JOIN
  language_key
LEFT JOIN
  hrrp_texts AS dir_nodet
  ON h.mandt = dir_nodet.mandt
  AND h.versn = dir_nodet.hryid
  AND h.hryver = dir_nodet.hryver
  AND language_key.language_key_spras = dir_nodet.spras
  AND h.versn = dir_nodet.hrynode
LEFT JOIN
  hrrp_texts AS root_nodet
  ON h.mandt = root_nodet.mandt
  AND h.versn = root_nodet.hryid
  AND h.hryver = root_nodet.hryver
  AND language_key.language_key_spras = root_nodet.spras
  AND h.path_root_raw_id = root_nodet.hrynode
LEFT JOIN
  hrrp_texts AS node_nodet
  ON h.mandt = node_nodet.mandt
  AND h.versn = node_nodet.hryid
  AND h.hryver = node_nodet.hryver
  AND language_key.language_key_spras = node_nodet.spras
  AND h.node_raw_id = node_nodet.hrynode
LEFT JOIN
  hrrp_texts AS parent_nodet
  ON h.mandt = parent_nodet.mandt
  AND h.versn = parent_nodet.hryid
  AND h.hryver = parent_nodet.hryver
  AND language_key.language_key_spras = parent_nodet.spras
  AND h.parent_node != ''
  AND h.parent_raw_id = parent_nodet.hrynode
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

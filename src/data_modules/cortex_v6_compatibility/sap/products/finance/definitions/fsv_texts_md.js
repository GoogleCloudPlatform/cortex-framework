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
const publish_config = require("includes/publish_config.js");
const publisher = require("includes/publisher.js");

const materializationType = tableConfig.materializationType || "view";

const publishConfig = publish_config.getPublishConfig(
  materializationType,
  tableConfig,
  moduleConfig,
  []
);

publisher.publish("fsv_texts_md", publishConfig).query(
  (ctx) => `
-- One text per FS item and language. SAP's standard item text
-- (I_FinancialStatementItemText) is FAGL_011QT with TXTYP = 'K' and ZEILE = '1';
-- blank lines are skipped, start (A) and end (E) texts are only used when an item has no
-- item text. VERSN / ERGSL are trimmed like the FSV nodes in fsv_glaccounts.
SELECT
  MANDT AS Client_MANDT,
  VERSN AS HierarchyID_HRYID,
  CAST(NULL AS STRING) AS HierarchyVersion_HRYVER,
  ERGSL AS HierarchyNode_HRYNODE,
  SPRAS AS LanguageKey_SPRAS,
  TXT45 AS HierarchyNodeDescription_NODETXT
FROM (
  SELECT
    MANDT,
    TRIM(VERSN) AS VERSN,
    TRIM(ERGSL) AS ERGSL,
    SPRAS,
    NULLIF(TRIM(TXT45), '') AS TXT45,
    ROW_NUMBER() OVER (
      PARTITION BY MANDT, TRIM(VERSN), SPRAS, TRIM(ERGSL)
      ORDER BY
        IF(COALESCE(TRIM(TXT45), '') = '', 1, 0) ASC,
        IF(COALESCE(TRIM(TXTYP), '') = 'K', 0, 1) ASC,
        ZEILE ASC,
        TXTYP ASC
    ) AS text_rank
  FROM
    ${ctx.ref(moduleConfig.sources.sapModule.datasetId, 'fagl_011qt')}
)
WHERE
  text_rank = 1
`
);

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
const finance = require("includes/finance.js");

const materializationType = tableConfig.materializationType || "view";

const publishConfig = publish_config.getPublishConfig(
  materializationType,
  tableConfig,
  moduleConfig,
  []
);

publisher.publish("fsv_glaccounts", publishConfig).query(
  (ctx) => `
-- One row per G/L account and FSV node: the FS item the account is assigned to
-- (isleafnode = TRUE) and every ancestor item up to the root node (isleafnode = FALSE).
-- Nodes are FS item keys (FAGL_011PC-ERGSL), see includes/finance.js getFsvAccountNodesCtes.
WITH RECURSIVE
${finance.getFsvAccountNodesCtes(ctx, moduleConfig.sources.sapModule.datasetId)}

SELECT
  fsv_account_nodes.mandt AS mandt,
  fsv_account_nodes.ktopl AS chartofaccounts,
  fsv_account_nodes.versn AS hiername,
  fsv_account_nodes.saknr AS glaccount,
  fsv_account_nodes.node AS node,
  fsv_account_nodes.parent AS parent,
  fsv_account_nodes.level AS level,
  fsv_account_nodes.isleafnode AS isleafnode,
  CAST(NULL AS STRING) AS HierarchyVersion
FROM
  fsv_account_nodes
`
);

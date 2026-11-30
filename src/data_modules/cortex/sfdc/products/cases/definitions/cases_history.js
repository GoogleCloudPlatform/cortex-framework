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
const datasetId = moduleConfig.sources.sfdcModule.datasetId;

const publishConfig = publish_config.getPublishConfig(
  materializationType,
  tableConfig,
  moduleConfig,
  [
    "case_history_id"
  ]
);

publisher.publish(moduleContext.moduleId + "_" + tableConfig.tableName, publishConfig).query(
  (ctx) => `
SELECT
  case_history.Id AS case_history_id,
  COALESCE(case_history.IsDeleted, FALSE) OR COALESCE(parent_case.IsDeleted, FALSE) AS is_deleted,
  case_history.CaseId AS case_id,
  parent_case.CaseNumber AS case_number,
  case_history.CreatedById AS created_by_id,
  case_history.CreatedDate AS created_date,
  case_history.Field AS field,
  case_history.DataType AS data_type,
  case_history.OldValue AS old_value,
  case_history.NewValue AS new_value,
  GREATEST(
    IFNULL(case_history.CreatedDate, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(parent_case.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00'))
  ) AS source_last_updated_at,
  CURRENT_TIMESTAMP() AS bq_loaded_at
FROM
  ${ctx.ref(datasetId, "case_history")} AS case_history
LEFT JOIN
  ${ctx.ref(datasetId, "case")} AS parent_case
  ON case_history.CaseId = parent_case.Id
${sql_helper.buildDynamicWhere([
  incremental.getFilter(
    ctx,
    ["case_history.CreatedDate", "parent_case"],
    "sfdc"
  )
])}
`
);

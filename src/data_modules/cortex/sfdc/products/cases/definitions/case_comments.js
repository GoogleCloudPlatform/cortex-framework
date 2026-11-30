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
    "case_comment_id"
  ]
);

publisher.publish(moduleContext.moduleId + "_" + tableConfig.tableName, publishConfig).query(
  (ctx) => `
SELECT
  case_comment.Id AS case_comment_id,
  case_comment.IsDeleted AS is_deleted,
  case_comment.ParentId AS parent_id,
  parent_case.CaseNumber AS case_number,
  case_comment.IsPublished AS is_published,
  case_comment.CommentBody AS comment_body,
  case_comment.CommentBodyRichtext AS comment_body_richtext,
  case_comment.CreatedById AS created_by_id,
  case_comment.CreatedDate AS created_date,
  case_comment.LastModifiedDate AS last_modified_date,
  case_comment.LastModifiedById AS last_modified_by_id,
  GREATEST(
    IFNULL(case_comment.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(parent_case.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00'))
  ) AS source_last_updated_at,
  CURRENT_TIMESTAMP() AS bq_loaded_at
FROM
  ${ctx.ref(datasetId, "case_comment")} AS case_comment
LEFT JOIN
  ${ctx.ref(datasetId, "case")} AS parent_case
  ON case_comment.ParentId = parent_case.Id
${sql_helper.buildDynamicWhere([
  incremental.getFilter(
    ctx,
    ["case_comment", "parent_case"],
    "sfdc"
  )
])}
`
);

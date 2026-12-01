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
    "group_id"
  ]
);

publisher.publish(moduleContext.moduleId + "_" + tableConfig.tableName, publishConfig).query(
  (ctx) => `
SELECT
  group_record.Id AS group_id,
  group_record.Name AS name,
  group_record.DeveloperName AS developer_name,
  group_record.RelatedId AS related_id,
  group_record.Type AS type,
  group_record.Email AS email,
  group_record.OwnerId AS owner_id,
  group_record.DoesSendEmailToMembers AS does_send_email_to_members,
  group_record.DoesIncludeBosses AS does_include_bosses,
  group_record.CreatedDate AS created_date,
  group_record.CreatedById AS created_by_id,
  group_record.LastModifiedDate AS last_modified_date,
  group_record.LastModifiedById AS last_modified_by_id,
  group_record.Description AS description,
  IFNULL(group_record.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')) AS source_last_updated_at,
  CURRENT_TIMESTAMP() AS bq_loaded_at
FROM
  ${ctx.ref(moduleConfig.sources.sfdcModule.datasetId, "group")} AS group_record
${sql_helper.buildDynamicWhere([
  incremental.getFilter(ctx, ["group_record"], "sfdc")
])}
`
);

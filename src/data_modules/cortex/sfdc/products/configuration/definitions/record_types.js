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
    "record_type_id"
  ]
);

publisher.publish(moduleContext.moduleId + "_" + tableConfig.tableName, publishConfig).query(
  (ctx) => `
SELECT
  record_type.Id AS record_type_id,
  record_type.Name AS name,
  record_type.DeveloperName AS developer_name,
  record_type.NamespacePrefix AS namespace_prefix,
  record_type.Description AS description,
  record_type.BusinessProcessId AS business_process_id,
  record_type.SobjectType AS sobject_type,
  record_type.IsActive AS is_active,
  record_type.CreatedById AS created_by_id,
  record_type.CreatedDate AS created_date,
  record_type.LastModifiedById AS last_modified_by_id,
  record_type.LastModifiedDate AS last_modified_date,
  IFNULL(record_type.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')) AS source_last_updated_at,
  CURRENT_TIMESTAMP() AS bq_loaded_at
FROM
  ${ctx.ref(moduleConfig.sources.sfdcModule.datasetId, "record_type")} AS record_type
${sql_helper.buildDynamicWhere([
  incremental.getFilter(ctx, ["record_type"], "sfdc")
])}
`
);

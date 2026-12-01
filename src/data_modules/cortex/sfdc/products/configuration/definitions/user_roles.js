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
    "user_role_id"
  ]
);

publisher.publish(moduleContext.moduleId + "_" + tableConfig.tableName, publishConfig).query(
  (ctx) => `
SELECT
  user_role.Id AS user_role_id,
  user_role.Name AS name,
  user_role.ParentRoleId AS parent_role_id,
  user_role.RollupDescription AS rollup_description,
  user_role.OpportunityAccessForAccountOwner AS opportunity_access_for_account_owner,
  user_role.CaseAccessForAccountOwner AS case_access_for_account_owner,
  user_role.ContactAccessForAccountOwner AS contact_access_for_account_owner,
  user_role.ForecastUserId AS forecast_user_id,
  user_role.MayForecastManagerShare AS may_forecast_manager_share,
  user_role.LastModifiedDate AS last_modified_date,
  user_role.LastModifiedById AS last_modified_by_id,
  user_role.DeveloperName AS developer_name,
  user_role.PortalAccountId AS portal_account_id,
  user_role.PortalType AS portal_type,
  user_role.PortalAccountOwnerId AS portal_account_owner_id,
  IFNULL(user_role.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')) AS source_last_updated_at,
  CURRENT_TIMESTAMP() AS bq_loaded_at
FROM
  ${ctx.ref(moduleConfig.sources.sfdcModule.datasetId, "user_role")} AS user_role
${sql_helper.buildDynamicWhere([
  incremental.getFilter(ctx, ["user_role"], "sfdc")
])}
`
);

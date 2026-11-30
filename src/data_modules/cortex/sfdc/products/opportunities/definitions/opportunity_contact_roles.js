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
    "opportunity_contact_role_id"
  ]
);

publisher.publish(moduleContext.moduleId + "_" + tableConfig.tableName, publishConfig).query(
  (ctx) => `
SELECT
  opportunity_contact_role.Id AS opportunity_contact_role_id,
  opportunity_contact_role.IsDeleted AS is_deleted,
  opportunity_contact_role.OpportunityId AS opportunity_id,
  parent_opportunity.Name AS opportunity_name,
  opportunity_contact_role.ContactId AS contact_id,
  contact.Name AS contact_name,
  opportunity_contact_role.Role AS role,
  opportunity_contact_role.IsPrimary AS is_primary,
  opportunity_contact_role.CreatedDate AS created_date,
  opportunity_contact_role.CreatedById AS created_by_id,
  opportunity_contact_role.LastModifiedDate AS last_modified_date,
  opportunity_contact_role.LastModifiedById AS last_modified_by_id,
  opportunity_contact_role.CurrencyIsoCode AS currency_iso_code,
  GREATEST(
    IFNULL(opportunity_contact_role.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(parent_opportunity.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(contact.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00'))
  ) AS source_last_updated_at,
  CURRENT_TIMESTAMP() AS bq_loaded_at
FROM
  ${ctx.ref(datasetId, "opportunity_contact_role")} AS opportunity_contact_role
LEFT JOIN
  ${ctx.ref(datasetId, "opportunity")} AS parent_opportunity
  ON opportunity_contact_role.OpportunityId = parent_opportunity.Id
LEFT JOIN
  ${ctx.ref(datasetId, "contact")} AS contact
  ON opportunity_contact_role.ContactId = contact.Id
${sql_helper.buildDynamicWhere([
  incremental.getFilter(
    ctx,
    [
      "opportunity_contact_role",
      "parent_opportunity",
      "contact"
    ],
    "sfdc"
  )
])}
`
);

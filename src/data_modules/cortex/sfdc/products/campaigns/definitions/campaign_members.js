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
    "campaign_member_id"
  ]
);

publisher.publish(moduleContext.moduleId + "_" + tableConfig.tableName, publishConfig).query(
  (ctx) => `
SELECT
  campaign_member.Id AS campaign_member_id,
  campaign_member.IsDeleted AS is_deleted,
  campaign_member.CampaignId AS campaign_id,
  parent_campaign.Name AS campaign_name,
  campaign_member.LeadId AS lead_id,
  campaign_member.ContactId AS contact_id,
  campaign_member.Status AS status,
  campaign_member.HasResponded AS has_responded,
  campaign_member.CreatedDate AS created_date,
  campaign_member.CreatedById AS created_by_id,
  campaign_member.LastModifiedDate AS last_modified_date,
  campaign_member.LastModifiedById AS last_modified_by_id,
  campaign_member.FirstRespondedDate AS first_responded_date,
  campaign_member.CurrencyIsoCode AS currency_iso_code,
  campaign_member.Salutation AS salutation,
  campaign_member.Name AS name,
  campaign_member.FirstName AS first_name,
  campaign_member.LastName AS last_name,
  campaign_member.Title AS title,
  campaign_member.Street AS street,
  campaign_member.City AS city,
  campaign_member.State AS state,
  campaign_member.PostalCode AS postal_code,
  campaign_member.Country AS country,
  campaign_member.Email AS email,
  campaign_member.Phone AS phone,
  campaign_member.Fax AS fax,
  campaign_member.MobilePhone AS mobile_phone,
  campaign_member.Description AS description,
  campaign_member.DoNotCall AS do_not_call,
  campaign_member.HasOptedOutOfEmail AS has_opted_out_of_email,
  campaign_member.HasOptedOutOfFax AS has_opted_out_of_fax,
  campaign_member.LeadSource AS lead_source,
  campaign_member.CompanyOrAccount AS company_or_account,
  campaign_member.Type AS type,
  campaign_member.LeadOrContactId AS lead_or_contact_id,
  campaign_member.LeadOrContactOwnerId AS lead_or_contact_owner_id,
  GREATEST(
    IFNULL(campaign_member.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(parent_campaign.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00'))
  ) AS source_last_updated_at,
  CURRENT_TIMESTAMP() AS bq_loaded_at
FROM
  ${ctx.ref(datasetId, "campaign_member")} AS campaign_member
LEFT JOIN
  ${ctx.ref(datasetId, "campaign")} AS parent_campaign
  ON campaign_member.CampaignId = parent_campaign.Id
${sql_helper.buildDynamicWhere([
  incremental.getFilter(
    ctx,
    ["campaign_member", "parent_campaign"],
    "sfdc"
  )
])}
`
);

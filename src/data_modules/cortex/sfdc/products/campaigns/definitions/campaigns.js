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
const currency = require("includes/sfdc_currency.js");
const sql_helper = require("includes/sql_helper.js");
const datasetId = moduleConfig.sources.sfdcModule.datasetId;

const publishConfig = publish_config.getPublishConfig(
  materializationType,
  tableConfig,
  moduleConfig,
  [
    "campaign_id"
  ]
);

publisher.publish(moduleContext.moduleId + "_" + tableConfig.tableName, publishConfig).query(
  (ctx) => `
SELECT
  campaign.Id AS campaign_id,
  campaign.IsDeleted AS is_deleted,
  campaign.Name AS name,
  campaign.ParentId AS parent_id,
  campaign.Type AS type,
  campaign.RecordTypeId AS record_type_id,
  campaign.Status AS status,
  campaign.StartDate AS start_date,
  campaign.EndDate AS end_date,
  campaign.CurrencyIsoCode AS currency_iso_code,
  corporate_currency.IsoCode AS corporate_currency_code,
  campaign.ExpectedRevenue AS expected_revenue,
  ${currency.convertToCorporateCurrency("campaign.ExpectedRevenue")} AS expected_revenue_corporate_currency,
  campaign.BudgetedCost AS budgeted_cost,
  ${currency.convertToCorporateCurrency("campaign.BudgetedCost")} AS budgeted_cost_corporate_currency,
  campaign.ActualCost AS actual_cost,
  ${currency.convertToCorporateCurrency("campaign.ActualCost")} AS actual_cost_corporate_currency,
  campaign.ExpectedResponse AS expected_response,
  campaign.NumberSent AS number_sent,
  campaign.IsActive AS is_active,
  campaign.Description AS description,
  campaign.NumberOfLeads AS number_of_leads,
  campaign.NumberOfConvertedLeads AS number_of_converted_leads,
  campaign.NumberOfContacts AS number_of_contacts,
  campaign.NumberOfResponses AS number_of_responses,
  campaign.NumberOfOpportunities AS number_of_opportunities,
  campaign.NumberOfWonOpportunities AS number_of_won_opportunities,
  campaign.AmountAllOpportunities AS amount_all_opportunities,
  ${currency.convertToCorporateCurrency("campaign.AmountAllOpportunities")} AS amount_all_opportunities_corporate_currency,
  campaign.AmountWonOpportunities AS amount_won_opportunities,
  ${currency.convertToCorporateCurrency("campaign.AmountWonOpportunities")} AS amount_won_opportunities_corporate_currency,
  campaign.OwnerId AS owner_id,
  owner_user.Name AS owner_name,
  owner_user.Username AS owner_username,
  campaign.CreatedDate AS created_date,
  campaign.CreatedById AS created_by_id,
  campaign.LastModifiedDate AS last_modified_date,
  campaign.LastModifiedById AS last_modified_by_id,
  campaign.LastActivityDate AS last_activity_date,
  campaign.LastViewedDate AS last_viewed_date,
  campaign.LastReferencedDate AS last_referenced_date,
  campaign.CampaignMemberRecordTypeId AS campaign_member_record_type_id,
  GREATEST(
    IFNULL(campaign.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(owner_user.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(source_currency.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(corporate_currency.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00'))
  ) AS source_last_updated_at,
  CURRENT_TIMESTAMP() AS bq_loaded_at
FROM
  ${ctx.ref(datasetId, "campaign")} AS campaign
LEFT JOIN
  ${ctx.ref(datasetId, "user")} AS owner_user
  ON campaign.OwnerId = owner_user.Id
LEFT JOIN
  ${ctx.ref(datasetId, "currency_type")} AS source_currency
  ON campaign.CurrencyIsoCode = source_currency.IsoCode
LEFT JOIN (
  ${currency.corporateCurrencySubquery(ctx.ref(datasetId, "currency_type"))}
) AS corporate_currency
  ON TRUE
${sql_helper.buildDynamicWhere([
  incremental.getFilter(
    ctx,
    ["campaign", "owner_user", "source_currency", "corporate_currency"],
    "sfdc"
  )
])}
`
);

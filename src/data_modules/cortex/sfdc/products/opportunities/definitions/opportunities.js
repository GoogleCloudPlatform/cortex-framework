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
const date = require("includes/date.js");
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
    "opportunity_id"
  ]
);

publisher.publish(moduleContext.moduleId + "_" + tableConfig.tableName, publishConfig).query(
  (ctx) => `
WITH date_dimension AS (
  ${date.getDateDimension()}
)
SELECT
  opportunity.Id AS opportunity_id,
  opportunity.IsDeleted AS is_deleted,
  opportunity.AccountId AS account_id,
  parent_account.Name AS account_name,
  opportunity.RecordTypeId AS record_type_id,
  opportunity.Name AS name,
  opportunity.Description AS description,
  opportunity.StageName AS stage_name,
  opportunity.Amount AS amount,
  opportunity.CurrencyIsoCode AS currency_iso_code,
  ${currency.convertToCorporateCurrency("opportunity.Amount", { datedAlias: "dated_conversion_rate" })} AS amount_corporate_currency,
  corporate_currency.IsoCode AS corporate_currency_code,
  opportunity.Probability AS probability,
  opportunity.CloseDate AS close_date,
  opportunity.Type AS type,
  opportunity.NextStep AS next_step,
  opportunity.LeadSource AS lead_source,
  opportunity.IsClosed AS is_closed,
  opportunity.IsWon AS is_won,
  opportunity.ForecastCategory AS forecast_category,
  opportunity.ForecastCategoryName AS forecast_category_name,
  opportunity.CampaignId AS campaign_id,
  campaign.Name AS campaign_name,
  opportunity.HasOpportunityLineItem AS has_opportunity_line_item,
  opportunity.Pricebook2Id AS pricebook2_id,
  pricebook2.Name AS pricebook_name,
  opportunity.OwnerId AS owner_id,
  owner_user.Name AS owner_name,
  owner_user.Username AS owner_username,
  opportunity.CreatedDate AS created_date,
  opportunity.CreatedById AS created_by_id,
  opportunity.LastModifiedDate AS last_modified_date,
  opportunity.LastModifiedById AS last_modified_by_id,
  opportunity.LastActivityDate AS last_activity_date,
  opportunity.PushCount AS push_count,
  opportunity.LastStageChangeDate AS last_stage_change_date,
  opportunity.FiscalQuarter AS fiscal_quarter,
  opportunity.FiscalYear AS fiscal_year,
  opportunity.Fiscal AS fiscal,
  opportunity.ContactId AS contact_id,
  contact.Name AS contact_name,
  opportunity.LastViewedDate AS last_viewed_date,
  opportunity.LastReferencedDate AS last_referenced_date,
  opportunity.SyncedQuoteId AS synced_quote_id,
  opportunity.HasOpenActivity AS has_open_activity,
  opportunity.HasOverdueTask AS has_overdue_task,
  opportunity.LastAmountChangedHistoryId AS last_amount_changed_history_id,
  opportunity.LastCloseDateChangedHistoryId AS last_close_date_changed_history_id,
  dimensional_date_created_date.cal_year AS year_of_created_date,
  dimensional_date_created_date.cal_month AS month_of_created_date,
  dimensional_date_created_date.cal_quarter AS quarter_of_created_date,
  dimensional_date_created_date.cal_week AS week_of_created_date,
  dimensional_date_last_stage_change_date.cal_year AS year_of_last_stage_change_date,
  dimensional_date_last_stage_change_date.cal_month AS month_of_last_stage_change_date,
  dimensional_date_last_stage_change_date.cal_quarter AS quarter_of_last_stage_change_date,
  dimensional_date_last_stage_change_date.cal_week AS week_of_last_stage_change_date,
  dimensional_date_close_date.cal_year AS year_of_close_date,
  dimensional_date_close_date.cal_month AS month_of_close_date,
  dimensional_date_close_date.cal_quarter AS quarter_of_close_date,
  dimensional_date_close_date.cal_week AS week_of_close_date,
  GREATEST(
    IFNULL(opportunity.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(parent_account.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(campaign.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(pricebook2.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(owner_user.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(contact.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(dated_conversion_rate.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(source_currency.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(corporate_currency.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00'))
  ) AS source_last_updated_at,
  CURRENT_TIMESTAMP() AS bq_loaded_at
FROM
  ${ctx.ref(datasetId, "opportunity")} AS opportunity
LEFT JOIN
  ${ctx.ref(datasetId, "account")} AS parent_account
  ON opportunity.AccountId = parent_account.Id
LEFT JOIN
  ${ctx.ref(datasetId, "campaign")} AS campaign
  ON opportunity.CampaignId = campaign.Id
LEFT JOIN
  ${ctx.ref(datasetId, "pricebook2")} AS pricebook2
  ON opportunity.Pricebook2Id = pricebook2.Id
LEFT JOIN
  ${ctx.ref(datasetId, "user")} AS owner_user
  ON opportunity.OwnerId = owner_user.Id
LEFT JOIN
  ${ctx.ref(datasetId, "contact")} AS contact
  ON opportunity.ContactId = contact.Id
LEFT JOIN
  ${ctx.ref(datasetId, "dated_conversion_rate")} AS dated_conversion_rate
  ON opportunity.CurrencyIsoCode = dated_conversion_rate.IsoCode
  AND opportunity.CloseDate >= dated_conversion_rate.StartDate
  AND opportunity.CloseDate < dated_conversion_rate.NextStartDate
LEFT JOIN
  ${ctx.ref(datasetId, "currency_type")} AS source_currency
  ON opportunity.CurrencyIsoCode = source_currency.IsoCode
LEFT JOIN (
  ${currency.corporateCurrencySubquery(ctx.ref(datasetId, "currency_type"))}
) AS corporate_currency
  ON TRUE
LEFT JOIN
  date_dimension AS dimensional_date_created_date
  ON DATE(opportunity.CreatedDate) = dimensional_date_created_date.date
LEFT JOIN
  date_dimension AS dimensional_date_last_stage_change_date
  ON DATE(opportunity.LastStageChangeDate) = dimensional_date_last_stage_change_date.date
LEFT JOIN
  date_dimension AS dimensional_date_close_date
  ON opportunity.CloseDate = dimensional_date_close_date.date
${sql_helper.buildDynamicWhere([
  incremental.getFilter(
    ctx,
    [
      "opportunity",
      "parent_account",
      "campaign",
      "pricebook2",
      "owner_user",
      "contact",
      "dated_conversion_rate",
      "source_currency",
      "corporate_currency"
    ],
    "sfdc"
  )
])}
`
);

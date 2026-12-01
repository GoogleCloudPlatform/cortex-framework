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
    "lead_id"
  ]
);

publisher.publish(moduleContext.moduleId + "_" + tableConfig.tableName, publishConfig).query(
  (ctx) => `
WITH date_dimension AS (
  ${date.getDateDimension()}
)
SELECT
  lead.Id AS lead_id,
  lead.IsDeleted AS is_deleted,
  lead.MasterRecordId AS master_record_id,
  lead.LastName AS last_name,
  lead.FirstName AS first_name,
  lead.Salutation AS salutation,
  lead.Name AS name,
  lead.RecordTypeId AS record_type_id,
  lead.Title AS title,
  lead.Company AS company,
  lead.Street AS street,
  lead.City AS city,
  lead.State AS state,
  lead.PostalCode AS postal_code,
  lead.Country AS country,
  lead.Latitude AS latitude,
  lead.Longitude AS longitude,
  lead.GeocodeAccuracy AS geocode_accuracy,
  lead.Phone AS phone,
  lead.Email AS email,
  lead.Website AS website,
  lead.PhotoUrl AS photo_url,
  lead.Description AS description,
  lead.LeadSource AS lead_source,
  lead.Status AS status,
  lead.Industry AS industry,
  lead.Rating AS rating,
  lead.CurrencyIsoCode AS currency_iso_code,
  lead.AnnualRevenue AS annual_revenue,
  ${currency.convertToCorporateCurrency("lead.AnnualRevenue")} AS annual_revenue_corporate_currency,
  corporate_currency.IsoCode AS corporate_currency_code,
  lead.NumberOfEmployees AS number_of_employees,
  lead.OwnerId AS owner_id,
  owner_user.Name AS owner_name,
  owner_user.Username AS owner_username,
  lead.IsConverted AS is_converted,
  lead.ConvertedDate AS converted_date,
  lead.ConvertedAccountId AS converted_account_id,
  converted_account.Name AS converted_account_name,
  lead.ConvertedContactId AS converted_contact_id,
  converted_contact.Name AS converted_contact_name,
  lead.ConvertedOpportunityId AS converted_opportunity_id,
  converted_opportunity.Name AS converted_opportunity_name,
  lead.IsUnreadByOwner AS is_unread_by_owner,
  lead.CreatedDate AS created_date,
  lead.CreatedById AS created_by_id,
  lead.LastModifiedDate AS last_modified_date,
  lead.LastModifiedById AS last_modified_by_id,
  lead.LastActivityDate AS last_activity_date,
  lead.LastViewedDate AS last_viewed_date,
  lead.LastReferencedDate AS last_referenced_date,
  lead.Jigsaw AS jigsaw,
  lead.JigsawContactId AS jigsaw_contact_id,
  lead.EmailBouncedReason AS email_bounced_reason,
  lead.EmailBouncedDate AS email_bounced_date,
  lead.IndividualId AS individual_id,
  lead.HasPrivacyHold AS has_privacy_hold,
  lead.IsPriorityRecord AS is_priority_record,
  dimensional_date_created_date.cal_year AS year_of_created_date,
  dimensional_date_created_date.cal_month AS month_of_created_date,
  dimensional_date_created_date.cal_quarter AS quarter_of_created_date,
  dimensional_date_created_date.cal_week AS week_of_created_date,
  dimensional_date_converted_date.cal_year AS year_of_converted_date,
  dimensional_date_converted_date.cal_month AS month_of_converted_date,
  dimensional_date_converted_date.cal_quarter AS quarter_of_converted_date,
  dimensional_date_converted_date.cal_week AS week_of_converted_date,
  GREATEST(
    IFNULL(lead.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(owner_user.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(converted_account.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(converted_contact.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(converted_opportunity.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(source_currency.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(corporate_currency.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00'))
  ) AS source_last_updated_at,
  CURRENT_TIMESTAMP() AS bq_loaded_at
FROM
  ${ctx.ref(datasetId, "lead")} AS lead
LEFT JOIN
  ${ctx.ref(datasetId, "user")} AS owner_user
  ON lead.OwnerId = owner_user.Id
LEFT JOIN
  ${ctx.ref(datasetId, "account")} AS converted_account
  ON lead.ConvertedAccountId = converted_account.Id
LEFT JOIN
  ${ctx.ref(datasetId, "contact")} AS converted_contact
  ON lead.ConvertedContactId = converted_contact.Id
LEFT JOIN
  ${ctx.ref(datasetId, "opportunity")} AS converted_opportunity
  ON lead.ConvertedOpportunityId = converted_opportunity.Id
LEFT JOIN
  ${ctx.ref(datasetId, "currency_type")} AS source_currency
  ON lead.CurrencyIsoCode = source_currency.IsoCode
LEFT JOIN (
  ${currency.corporateCurrencySubquery(ctx.ref(datasetId, "currency_type"))}
) AS corporate_currency
  ON TRUE
LEFT JOIN
  date_dimension AS dimensional_date_created_date
  ON DATE(lead.CreatedDate) = dimensional_date_created_date.date
LEFT JOIN
  date_dimension AS dimensional_date_converted_date
  ON lead.ConvertedDate = dimensional_date_converted_date.date
${sql_helper.buildDynamicWhere([
  incremental.getFilter(
    ctx,
    [
      "lead",
      "owner_user",
      "converted_account",
      "converted_contact",
      "converted_opportunity",
      "source_currency",
      "corporate_currency"
    ],
    "sfdc"
  )
])}
`
);

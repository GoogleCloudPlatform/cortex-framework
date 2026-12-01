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
    "contact_id"
  ]
);

publisher.publish(moduleContext.moduleId + "_" + tableConfig.tableName, publishConfig).query(
  (ctx) => `
SELECT
  contact.Id AS contact_id,
  contact.IsDeleted AS is_deleted,
  contact.MasterRecordId AS master_record_id,
  contact.AccountId AS account_id,
  parent_account.Name AS account_name,
  contact.LastName AS last_name,
  contact.FirstName AS first_name,
  contact.Salutation AS salutation,
  contact.Name AS name,
  contact.RecordTypeId AS record_type_id,
  contact.OtherStreet AS other_street,
  contact.OtherCity AS other_city,
  contact.OtherState AS other_state,
  contact.OtherPostalCode AS other_postal_code,
  contact.OtherCountry AS other_country,
  contact.OtherLatitude AS other_latitude,
  contact.OtherLongitude AS other_longitude,
  contact.OtherGeocodeAccuracy AS other_geocode_accuracy,
  contact.MailingStreet AS mailing_street,
  contact.MailingCity AS mailing_city,
  contact.MailingState AS mailing_state,
  contact.MailingPostalCode AS mailing_postal_code,
  contact.MailingCountry AS mailing_country,
  contact.MailingLatitude AS mailing_latitude,
  contact.MailingLongitude AS mailing_longitude,
  contact.MailingGeocodeAccuracy AS mailing_geocode_accuracy,
  contact.Phone AS phone,
  contact.Fax AS fax,
  contact.MobilePhone AS mobile_phone,
  contact.HomePhone AS home_phone,
  contact.OtherPhone AS other_phone,
  contact.AssistantPhone AS assistant_phone,
  contact.ReportsToId AS reports_to_id,
  contact.Email AS email,
  contact.Title AS title,
  contact.Department AS department,
  contact.AssistantName AS assistant_name,
  contact.LeadSource AS lead_source,
  contact.Birthdate AS birthdate,
  contact.Description AS description,
  contact.CurrencyIsoCode AS currency_iso_code,
  contact.OwnerId AS owner_id,
  owner_user.Name AS owner_name,
  owner_user.Username AS owner_username,
  contact.CreatedDate AS created_date,
  contact.CreatedById AS created_by_id,
  contact.LastModifiedDate AS last_modified_date,
  contact.LastModifiedById AS last_modified_by_id,
  contact.LastActivityDate AS last_activity_date,
  contact.LastCURequestDate AS last_cu_request_date,
  contact.LastCUUpdateDate AS last_cu_update_date,
  contact.LastViewedDate AS last_viewed_date,
  contact.LastReferencedDate AS last_referenced_date,
  contact.EmailBouncedReason AS email_bounced_reason,
  contact.EmailBouncedDate AS email_bounced_date,
  contact.IsEmailBounced AS is_email_bounced,
  contact.PhotoUrl AS photo_url,
  contact.Jigsaw AS jigsaw,
  contact.JigsawContactId AS jigsaw_contact_id,
  contact.IndividualId AS individual_id,
  contact.HasPrivacyHold AS has_privacy_hold,
  contact.IsPriorityRecord AS is_priority_record,
  contact.ContactSource AS contact_source,
  contact.TitleType AS title_type,
  contact.DepartmentGroup AS department_group,
  contact.BuyerAttributes AS buyer_attributes,
  GREATEST(
    IFNULL(contact.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(parent_account.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(owner_user.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00'))
  ) AS source_last_updated_at,
  CURRENT_TIMESTAMP() AS bq_loaded_at
FROM
  ${ctx.ref(datasetId, "contact")} AS contact
LEFT JOIN
  ${ctx.ref(datasetId, "account")} AS parent_account
  ON contact.AccountId = parent_account.Id
LEFT JOIN
  ${ctx.ref(datasetId, "user")} AS owner_user
  ON contact.OwnerId = owner_user.Id
${sql_helper.buildDynamicWhere([
  incremental.getFilter(
    ctx,
    ["contact", "parent_account", "owner_user"],
    "sfdc"
  )
])}
`
);

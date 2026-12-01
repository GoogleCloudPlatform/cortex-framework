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
const sql_helper = require("includes/sql_helper.js");
const datasetId = moduleConfig.sources.sfdcModule.datasetId;

const publishConfig = publish_config.getPublishConfig(
  materializationType,
  tableConfig,
  moduleConfig,
  [
    "case_id"
  ]
);

publisher.publish(moduleContext.moduleId + "_" + tableConfig.tableName, publishConfig).query(
  (ctx) => `
WITH date_dimension AS (
  ${date.getDateDimension()}
)
SELECT
  case_record.Id AS case_id,
  case_record.IsDeleted AS is_deleted,
  case_record.MasterRecordId AS master_record_id,
  case_record.CaseNumber AS case_number,
  case_record.ContactId AS contact_id,
  parent_contact.Name AS contact_name,
  case_record.AccountId AS account_id,
  parent_account.Name AS account_name,
  case_record.EntitlementId AS entitlement_id,
  case_record.ParentId AS parent_id,
  case_record.SuppliedName AS supplied_name,
  case_record.SuppliedEmail AS supplied_email,
  case_record.SuppliedPhone AS supplied_phone,
  case_record.SuppliedCompany AS supplied_company,
  case_record.Type AS type,
  case_record.RecordTypeId AS record_type_id,
  case_record.Status AS status,
  case_record.Reason AS reason,
  case_record.Origin AS origin,
  case_record.Language AS language,
  case_record.Subject AS subject,
  case_record.Priority AS priority,
  case_record.Description AS description,
  case_record.IsClosed AS is_closed,
  case_record.ClosedDate AS closed_date,
  case_record.IsEscalated AS is_escalated,
  case_record.CurrencyIsoCode AS currency_iso_code,
  case_record.OwnerId AS owner_id,
  owner_user.Name AS owner_name,
  owner_user.Username AS owner_username,
  case_record.CreatedDate AS created_date,
  case_record.CreatedById AS created_by_id,
  case_record.LastModifiedDate AS last_modified_date,
  case_record.LastModifiedById AS last_modified_by_id,
  case_record.ContactPhone AS contact_phone,
  case_record.ContactMobile AS contact_mobile,
  case_record.ContactEmail AS contact_email,
  case_record.ContactFax AS contact_fax,
  case_record.Comments AS comments,
  case_record.LastViewedDate AS last_viewed_date,
  case_record.LastReferencedDate AS last_referenced_date,
  dimensional_date_created_date.cal_year AS year_of_created_date,
  dimensional_date_created_date.cal_month AS month_of_created_date,
  dimensional_date_created_date.cal_quarter AS quarter_of_created_date,
  dimensional_date_created_date.cal_week AS week_of_created_date,
  dimensional_date_closed_date.cal_year AS year_of_closed_date,
  dimensional_date_closed_date.cal_month AS month_of_closed_date,
  dimensional_date_closed_date.cal_quarter AS quarter_of_closed_date,
  dimensional_date_closed_date.cal_week AS week_of_closed_date,
  GREATEST(
    IFNULL(case_record.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(parent_contact.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(parent_account.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(owner_user.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00'))
  ) AS source_last_updated_at,
  CURRENT_TIMESTAMP() AS bq_loaded_at
FROM
  ${ctx.ref(datasetId, "case")} AS case_record
LEFT JOIN
  ${ctx.ref(datasetId, "contact")} AS parent_contact
  ON case_record.ContactId = parent_contact.Id
LEFT JOIN
  ${ctx.ref(datasetId, "account")} AS parent_account
  ON case_record.AccountId = parent_account.Id
LEFT JOIN
  ${ctx.ref(datasetId, "user")} AS owner_user
  ON case_record.OwnerId = owner_user.Id
LEFT JOIN
  date_dimension AS dimensional_date_created_date
  ON DATE(case_record.CreatedDate) = dimensional_date_created_date.date
LEFT JOIN
  date_dimension AS dimensional_date_closed_date
  ON DATE(case_record.ClosedDate) = dimensional_date_closed_date.date
${sql_helper.buildDynamicWhere([
  incremental.getFilter(
    ctx,
    ["case_record", "parent_contact", "parent_account", "owner_user"],
    "sfdc"
  )
])}
`
);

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
    "account_id"
  ]
);

publisher.publish(moduleContext.moduleId + "_" + tableConfig.tableName, publishConfig).query(
  (ctx) => `
SELECT
  account.Id AS account_id,
  account.IsDeleted AS is_deleted,
  account.MasterRecordId AS master_record_id,
  account.Name AS name,
  account.Type AS type,
  account.RecordTypeId AS record_type_id,
  account.ParentId AS parent_id,
  account.BillingStreet AS billing_street,
  account.BillingCity AS billing_city,
  account.BillingState AS billing_state,
  account.BillingPostalCode AS billing_postal_code,
  account.BillingCountry AS billing_country,
  account.BillingLatitude AS billing_latitude,
  account.BillingLongitude AS billing_longitude,
  account.BillingGeocodeAccuracy AS billing_geocode_accuracy,
  account.ShippingStreet AS shipping_street,
  account.ShippingCity AS shipping_city,
  account.ShippingState AS shipping_state,
  account.ShippingPostalCode AS shipping_postal_code,
  account.ShippingCountry AS shipping_country,
  account.ShippingLatitude AS shipping_latitude,
  account.ShippingLongitude AS shipping_longitude,
  account.ShippingGeocodeAccuracy AS shipping_geocode_accuracy,
  account.Phone AS phone,
  account.Fax AS fax,
  account.AccountNumber AS account_number,
  account.Website AS website,
  account.PhotoUrl AS photo_url,
  account.Industry AS industry,
  account.AnnualRevenue AS annual_revenue,
  account.CurrencyIsoCode AS currency_iso_code,
  ${currency.convertToCorporateCurrency("account.AnnualRevenue")} AS annual_revenue_corporate_currency,
  corporate_currency.IsoCode AS corporate_currency_code,
  account.NumberOfEmployees AS number_of_employees,
  account.Description AS description,
  account.OwnerId AS owner_id,
  owner_user.Name AS owner_name,
  owner_user.Username AS owner_username,
  account.CreatedDate AS created_date,
  account.CreatedById AS created_by_id,
  account.LastModifiedDate AS last_modified_date,
  account.LastModifiedById AS last_modified_by_id,
  account.LastActivityDate AS last_activity_date,
  account.LastViewedDate AS last_viewed_date,
  account.LastReferencedDate AS last_referenced_date,
  account.SourceSystemIdentifier AS source_system_identifier,
  account.Jigsaw AS jigsaw,
  account.JigsawCompanyId AS jigsaw_company_id,
  account.AccountSource AS account_source,
  account.SicDesc AS sic_desc,
  account.HasPrivacyHold AS has_privacy_hold,
  account.IsPriorityRecord AS is_priority_record,
  GREATEST(
    IFNULL(account.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(owner_user.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(source_currency.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(corporate_currency.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00'))
  ) AS source_last_updated_at,
  CURRENT_TIMESTAMP() AS bq_loaded_at
FROM
  ${ctx.ref(datasetId, "account")} AS account
LEFT JOIN
  ${ctx.ref(datasetId, "user")} AS owner_user
  ON account.OwnerId = owner_user.Id
LEFT JOIN
  ${ctx.ref(datasetId, "currency_type")} AS source_currency
  ON account.CurrencyIsoCode = source_currency.IsoCode
LEFT JOIN (
  ${currency.corporateCurrencySubquery(ctx.ref(datasetId, "currency_type"))}
) AS corporate_currency
  ON TRUE
${sql_helper.buildDynamicWhere([
  incremental.getFilter(
    ctx,
    ["account", "owner_user", "source_currency", "corporate_currency"],
    "sfdc"
  )
])}
`
);

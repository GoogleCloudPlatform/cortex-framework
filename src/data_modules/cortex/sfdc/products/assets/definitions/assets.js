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
    "asset_id"
  ]
);

publisher.publish(moduleContext.moduleId + "_" + tableConfig.tableName, publishConfig).query(
  (ctx) => `
SELECT
  asset.Id AS asset_id,
  asset.IsDeleted AS is_deleted,
  asset.ContactId AS contact_id,
  parent_contact.Name AS contact_name,
  asset.AccountId AS account_id,
  parent_account.Name AS account_name,
  asset.ParentId AS parent_id,
  asset.RootAssetId AS root_asset_id,
  asset.Product2Id AS product2_id,
  product2.Name AS product_name,
  product2.Family AS product_family,
  asset.ProductCode AS product_code,
  asset.IsCompetitorProduct AS is_competitor_product,
  asset.CreatedDate AS created_date,
  asset.CreatedById AS created_by_id,
  asset.LastModifiedDate AS last_modified_date,
  asset.LastModifiedById AS last_modified_by_id,
  asset.CurrencyIsoCode AS currency_iso_code,
  corporate_currency.IsoCode AS corporate_currency_code,
  asset.Name AS name,
  asset.SerialNumber AS serial_number,
  asset.InstallDate AS install_date,
  asset.PurchaseDate AS purchase_date,
  asset.UsageEndDate AS usage_end_date,
  asset.LifecycleStartDate AS lifecycle_start_date,
  asset.LifecycleEndDate AS lifecycle_end_date,
  asset.Status AS status,
  asset.Price AS price,
  ${currency.convertToCorporateCurrency("asset.Price")} AS price_corporate_currency,
  asset.Quantity AS quantity,
  asset.Description AS description,
  asset.OwnerId AS owner_id,
  owner_user.Name AS owner_name,
  owner_user.Username AS owner_username,
  asset.AssetProvidedById AS asset_provided_by_id,
  asset.AssetServicedById AS asset_serviced_by_id,
  asset.IsInternal AS is_internal,
  asset.AssetLevel AS asset_level,
  asset.StockKeepingUnit AS stock_keeping_unit,
  asset.HasLifecycleManagement AS has_lifecycle_management,
  asset.CurrentMrr AS current_mrr,
  ${currency.convertToCorporateCurrency("asset.CurrentMrr")} AS current_mrr_corporate_currency,
  asset.CurrentLifecycleEndDate AS current_lifecycle_end_date,
  asset.CurrentQuantity AS current_quantity,
  asset.CurrentAmount AS current_amount,
  ${currency.convertToCorporateCurrency("asset.CurrentAmount")} AS current_amount_corporate_currency,
  asset.TotalLifecycleAmount AS total_lifecycle_amount,
  ${currency.convertToCorporateCurrency("asset.TotalLifecycleAmount")} AS total_lifecycle_amount_corporate_currency,
  asset.Street AS street,
  asset.City AS city,
  asset.State AS state,
  asset.PostalCode AS postal_code,
  asset.Country AS country,
  asset.Latitude AS latitude,
  asset.Longitude AS longitude,
  asset.GeocodeAccuracy AS geocode_accuracy,
  asset.LastViewedDate AS last_viewed_date,
  asset.LastReferencedDate AS last_referenced_date,
  GREATEST(
    IFNULL(asset.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(parent_contact.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(parent_account.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(product2.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(owner_user.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(source_currency.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(corporate_currency.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00'))
  ) AS source_last_updated_at,
  CURRENT_TIMESTAMP() AS bq_loaded_at
FROM
  ${ctx.ref(datasetId, "asset")} AS asset
LEFT JOIN
  ${ctx.ref(datasetId, "contact")} AS parent_contact
  ON asset.ContactId = parent_contact.Id
LEFT JOIN
  ${ctx.ref(datasetId, "account")} AS parent_account
  ON asset.AccountId = parent_account.Id
LEFT JOIN
  ${ctx.ref(datasetId, "product2")} AS product2
  ON asset.Product2Id = product2.Id
LEFT JOIN
  ${ctx.ref(datasetId, "user")} AS owner_user
  ON asset.OwnerId = owner_user.Id
LEFT JOIN
  ${ctx.ref(datasetId, "currency_type")} AS source_currency
  ON asset.CurrencyIsoCode = source_currency.IsoCode
LEFT JOIN (
  ${currency.corporateCurrencySubquery(ctx.ref(datasetId, "currency_type"))}
) AS corporate_currency
  ON TRUE
${sql_helper.buildDynamicWhere([
  incremental.getFilter(
    ctx,
    [
      "asset",
      "parent_contact",
      "parent_account",
      "product2",
      "owner_user",
      "source_currency",
      "corporate_currency"
    ],
    "sfdc"
  )
])}
`
);

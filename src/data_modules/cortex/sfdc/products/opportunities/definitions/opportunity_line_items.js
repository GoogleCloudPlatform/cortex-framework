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
    "opportunity_line_item_id"
  ]
);

publisher.publish(moduleContext.moduleId + "_" + tableConfig.tableName, publishConfig).query(
  (ctx) => `
SELECT
  opportunity_line_item.Id AS opportunity_line_item_id,
  opportunity_line_item.IsDeleted AS is_deleted,
  opportunity_line_item.OpportunityId AS opportunity_id,
  parent_opportunity.Name AS opportunity_name,
  opportunity_line_item.SortOrder AS sort_order,
  opportunity_line_item.PricebookEntryId AS pricebook_entry_id,
  opportunity_line_item.Product2Id AS product2_id,
  product2.Name AS product_name,
  product2.Family AS product_family,
  opportunity_line_item.ProductCode AS product_code,
  opportunity_line_item.Name AS name,
  opportunity_line_item.CurrencyIsoCode AS currency_iso_code,
  corporate_currency.IsoCode AS corporate_currency_code,
  opportunity_line_item.Quantity AS quantity,
  opportunity_line_item.TotalPrice AS total_price,
  ${currency.convertToCorporateCurrency("opportunity_line_item.TotalPrice", { datedAlias: "dated_conversion_rate" })} AS total_price_corporate_currency,
  opportunity_line_item.UnitPrice AS unit_price,
  ${currency.convertToCorporateCurrency("opportunity_line_item.UnitPrice", { datedAlias: "dated_conversion_rate" })} AS unit_price_corporate_currency,
  opportunity_line_item.ListPrice AS list_price,
  ${currency.convertToCorporateCurrency("opportunity_line_item.ListPrice", { datedAlias: "dated_conversion_rate" })} AS list_price_corporate_currency,
  opportunity_line_item.ServiceDate AS service_date,
  opportunity_line_item.Description AS description,
  opportunity_line_item.CreatedDate AS created_date,
  opportunity_line_item.CreatedById AS created_by_id,
  opportunity_line_item.LastModifiedDate AS last_modified_date,
  opportunity_line_item.LastModifiedById AS last_modified_by_id,
  opportunity_line_item.LastViewedDate AS last_viewed_date,
  opportunity_line_item.LastReferencedDate AS last_referenced_date,
  GREATEST(
    IFNULL(opportunity_line_item.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(parent_opportunity.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(product2.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(dated_conversion_rate.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(source_currency.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(corporate_currency.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00'))
  ) AS source_last_updated_at,
  CURRENT_TIMESTAMP() AS bq_loaded_at
FROM
  ${ctx.ref(datasetId, "opportunity_line_item")} AS opportunity_line_item
LEFT JOIN
  ${ctx.ref(datasetId, "opportunity")} AS parent_opportunity
  ON opportunity_line_item.OpportunityId = parent_opportunity.Id
LEFT JOIN
  ${ctx.ref(datasetId, "product2")} AS product2
  ON opportunity_line_item.Product2Id = product2.Id
LEFT JOIN
  ${ctx.ref(datasetId, "dated_conversion_rate")} AS dated_conversion_rate
  ON opportunity_line_item.CurrencyIsoCode = dated_conversion_rate.IsoCode
  AND parent_opportunity.CloseDate >= dated_conversion_rate.StartDate
  AND parent_opportunity.CloseDate < dated_conversion_rate.NextStartDate
LEFT JOIN
  ${ctx.ref(datasetId, "currency_type")} AS source_currency
  ON opportunity_line_item.CurrencyIsoCode = source_currency.IsoCode
LEFT JOIN (
  ${currency.corporateCurrencySubquery(ctx.ref(datasetId, "currency_type"))}
) AS corporate_currency
  ON TRUE
${sql_helper.buildDynamicWhere([
  incremental.getFilter(
    ctx,
    [
      "opportunity_line_item",
      "parent_opportunity",
      "product2",
      "dated_conversion_rate",
      "source_currency",
      "corporate_currency"
    ],
    "sfdc"
  )
])}
`
);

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
    "price_book_entry_id"
  ]
);

publisher.publish(moduleContext.moduleId + "_" + tableConfig.tableName, publishConfig).query(
  (ctx) => `
WITH source_currency AS (
  SELECT
    IsoCode,
    ConversionRate,
    SystemModstamp
  FROM (
    SELECT
      IsoCode,
      ConversionRate,
      SystemModstamp,
      ROW_NUMBER() OVER (
        PARTITION BY IsoCode
        ORDER BY SystemModstamp DESC
      ) AS _rn
    FROM
      ${ctx.ref(datasetId, "currency_type")}
  )
  WHERE
    _rn = 1
)
SELECT
  pricebook_entry.Id AS price_book_entry_id,
  pricebook_entry.IsDeleted AS is_deleted,
  pricebook_entry.Name AS name,
  pricebook_entry.Pricebook2Id AS price_book_header_id,
  pricebook2.Name AS pricebook_name,
  pricebook2.IsStandard AS is_standard,
  pricebook_entry.Product2Id AS product_id,
  product2.Family AS product_family,
  pricebook_entry.CurrencyIsoCode AS currency_iso_code,
  pricebook_entry.UnitPrice AS unit_price,
  ${currency.convertToCorporateCurrency("pricebook_entry.UnitPrice")} AS unit_price_corporate_currency,
  corporate_currency.IsoCode AS corporate_currency_code,
  pricebook_entry.IsActive AS is_active,
  pricebook_entry.UseStandardPrice AS use_standard_price,
  pricebook_entry.CreatedDate AS created_date,
  pricebook_entry.CreatedById AS created_by_id,
  pricebook_entry.LastModifiedDate AS last_modified_date,
  pricebook_entry.LastModifiedById AS last_modified_by_id,
  pricebook_entry.ProductCode AS product_code,
  pricebook_entry.IsArchived AS is_archived,
  pricebook_entry.ProductSellingModelId AS product_selling_model_id,
  GREATEST(
    IFNULL(pricebook_entry.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(pricebook2.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(product2.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(source_currency.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(corporate_currency.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00'))
  ) AS source_last_updated_at,
  CURRENT_TIMESTAMP() AS bq_loaded_at
FROM
  ${ctx.ref(datasetId, "pricebook_entry")} AS pricebook_entry
LEFT JOIN
  ${ctx.ref(datasetId, "pricebook2")} AS pricebook2
  ON pricebook_entry.Pricebook2Id = pricebook2.Id
LEFT JOIN
  ${ctx.ref(datasetId, "product2")} AS product2
  ON pricebook_entry.Product2Id = product2.Id
LEFT JOIN
  source_currency
  ON pricebook_entry.CurrencyIsoCode = source_currency.IsoCode
LEFT JOIN (
  ${currency.corporateCurrencySubquery(ctx.ref(datasetId, "currency_type"))}
) AS corporate_currency
  ON TRUE
${sql_helper.buildDynamicWhere([
  incremental.getFilter(
    ctx,
    ["pricebook_entry", "pricebook2", "product2", "source_currency", "corporate_currency"],
    "sfdc"
  )
])}
`
);

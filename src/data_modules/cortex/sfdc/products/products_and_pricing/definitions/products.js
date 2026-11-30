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
    "product_id"
  ]
);

publisher.publish(moduleContext.moduleId + "_" + tableConfig.tableName, publishConfig).query(
  (ctx) => `
SELECT
  product2.Id AS product_id,
  product2.IsDeleted AS is_deleted,
  product2.Name AS name,
  product2.ProductCode AS product_code,
  product2.Description AS description,
  product2.IsActive AS is_active,
  product2.CreatedDate AS created_date,
  product2.CreatedById AS created_by_id,
  product2.LastModifiedDate AS last_modified_date,
  product2.LastModifiedById AS last_modified_by_id,
  product2.Family AS family,
  product2.CurrencyIsoCode AS currency_iso_code,
  product2.ExternalDataSourceId AS external_data_source_id,
  product2.ExternalId AS external_id,
  product2.DisplayUrl AS display_url,
  product2.QuantityUnitOfMeasure AS quantity_unit_of_measure,
  product2.IsArchived AS is_archived,
  product2.LastViewedDate AS last_viewed_date,
  product2.LastReferencedDate AS last_referenced_date,
  product2.StockKeepingUnit AS stock_keeping_unit,
  product2.Type AS type,
  product2.AvailabilityDate AS availability_date,
  product2.DiscontinuedDate AS discontinued_date,
  product2.BasedOnId AS based_on_id,
  product2.EndOfLifeDate AS end_of_life_date,
  product2.HelpText AS help_text,
  product2.IsAssetizable AS is_assetizable,
  product2.ConfigureDuringSale AS configure_during_sale,
  product2.IsSoldOnlyWithOtherProds AS is_sold_only_with_other_prods,
  product2.SpecificationType AS specification_type,
  product2.UsedFor AS used_for,
  IFNULL(product2.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')) AS source_last_updated_at,
  CURRENT_TIMESTAMP() AS bq_loaded_at
FROM
  ${ctx.ref(datasetId, "product2")} AS product2
${sql_helper.buildDynamicWhere([
  incremental.getFilter(ctx, ["product2"], "sfdc")
])}
`
);

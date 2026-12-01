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
    "price_book_header_id"
  ]
);

publisher.publish(moduleContext.moduleId + "_" + tableConfig.tableName, publishConfig).query(
  (ctx) => `
SELECT
  pricebook2.Id AS price_book_header_id,
  pricebook2.IsDeleted AS is_deleted,
  pricebook2.Name AS name,
  pricebook2.CurrencyIsoCode AS currency_iso_code,
  pricebook2.CreatedDate AS created_date,
  pricebook2.CreatedById AS created_by_id,
  pricebook2.LastModifiedDate AS last_modified_date,
  pricebook2.LastModifiedById AS last_modified_by_id,
  pricebook2.LastViewedDate AS last_viewed_date,
  pricebook2.LastReferencedDate AS last_referenced_date,
  pricebook2.IsActive AS is_active,
  pricebook2.IsArchived AS is_archived,
  pricebook2.Description AS description,
  pricebook2.IsStandard AS is_standard,
  IFNULL(pricebook2.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')) AS source_last_updated_at,
  CURRENT_TIMESTAMP() AS bq_loaded_at
FROM
  ${ctx.ref(datasetId, "pricebook2")} AS pricebook2
${sql_helper.buildDynamicWhere([
  incremental.getFilter(ctx, ["pricebook2"], "sfdc")
])}
`
);

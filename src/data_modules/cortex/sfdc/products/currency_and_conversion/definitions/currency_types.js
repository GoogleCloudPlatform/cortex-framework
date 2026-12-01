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

const publishConfig = publish_config.getPublishConfig(
  materializationType,
  tableConfig,
  moduleConfig,
  [
    "currency_type_id"
  ]
);

publisher.publish(moduleContext.moduleId + "_" + tableConfig.tableName, publishConfig).query(
  (ctx) => `
SELECT
  currency_type.Id AS currency_type_id,
  currency_type.IsoCode AS iso_code,
  currency_type.ConversionRate AS conversion_rate,
  currency_type.DecimalPlaces AS decimal_places,
  currency_type.IsActive AS is_active,
  currency_type.IsCorporate AS is_corporate,
  currency_type.CreatedDate AS created_date,
  currency_type.CreatedById AS created_by_id,
  currency_type.LastModifiedDate AS last_modified_date,
  currency_type.LastModifiedById AS last_modified_by_id,
  IFNULL(currency_type.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')) AS source_last_updated_at,
  CURRENT_TIMESTAMP() AS bq_loaded_at
FROM
  ${ctx.ref(moduleConfig.sources.sfdcModule.datasetId, "currency_type")} AS currency_type
${sql_helper.buildDynamicWhere([
  incremental.getFilter(ctx, ["currency_type"], "sfdc")
])}
`
);

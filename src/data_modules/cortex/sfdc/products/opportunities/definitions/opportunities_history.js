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
    "opportunity_history_id"
  ]
);

publisher.publish(moduleContext.moduleId + "_" + tableConfig.tableName, publishConfig).query(
  (ctx) => `
SELECT
  opportunity_history.Id AS opportunity_history_id,
  opportunity_history.IsDeleted AS is_deleted,
  opportunity_history.OpportunityId AS opportunity_id,
  parent_opportunity.Name AS opportunity_name,
  opportunity_history.CreatedById AS created_by_id,
  opportunity_history.CreatedDate AS created_date,
  opportunity_history.StageName AS stage_name,
  opportunity_history.Amount AS amount,
  opportunity_history.CurrencyIsoCode AS currency_iso_code,
  ${currency.convertToCorporateCurrency("opportunity_history.Amount", { datedAlias: "dated_conversion_rate" })} AS amount_corporate_currency,
  corporate_currency.IsoCode AS corporate_currency_code,
  opportunity_history.ExpectedRevenue AS expected_revenue,
  ${currency.convertToCorporateCurrency("opportunity_history.ExpectedRevenue", { datedAlias: "dated_conversion_rate" })} AS expected_revenue_corporate_currency,
  opportunity_history.CloseDate AS close_date,
  opportunity_history.Probability AS probability,
  opportunity_history.ForecastCategory AS forecast_category,
  opportunity_history.PrevAmount AS prev_amount,
  ${currency.convertToCorporateCurrency("opportunity_history.PrevAmount", { datedAlias: "dated_conversion_rate" })} AS prev_amount_corporate_currency,
  opportunity_history.PrevCloseDate AS prev_close_date,
  GREATEST(
    IFNULL(opportunity_history.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(parent_opportunity.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(dated_conversion_rate.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(source_currency.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(corporate_currency.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00'))
  ) AS source_last_updated_at,
  CURRENT_TIMESTAMP() AS bq_loaded_at
FROM
  ${ctx.ref(datasetId, "opportunity_history")} AS opportunity_history
LEFT JOIN
  ${ctx.ref(datasetId, "opportunity")} AS parent_opportunity
  ON opportunity_history.OpportunityId = parent_opportunity.Id
LEFT JOIN
  ${ctx.ref(datasetId, "dated_conversion_rate")} AS dated_conversion_rate
  ON opportunity_history.CurrencyIsoCode = dated_conversion_rate.IsoCode
  AND opportunity_history.CloseDate >= dated_conversion_rate.StartDate
  AND opportunity_history.CloseDate < dated_conversion_rate.NextStartDate
LEFT JOIN
  ${ctx.ref(datasetId, "currency_type")} AS source_currency
  ON opportunity_history.CurrencyIsoCode = source_currency.IsoCode
LEFT JOIN (
  ${currency.corporateCurrencySubquery(ctx.ref(datasetId, "currency_type"))}
) AS corporate_currency
  ON TRUE
${sql_helper.buildDynamicWhere([
  incremental.getFilter(
    ctx,
    [
      "opportunity_history",
      "parent_opportunity",
      "dated_conversion_rate",
      "source_currency",
      "corporate_currency"
    ],
    "sfdc"
  )
])}
`
);

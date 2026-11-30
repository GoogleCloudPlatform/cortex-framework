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
const materializationType = tableConfig.materializationType || "table";
const publish_config = require("includes/publish_config.js");
const publisher = require("includes/publisher.js");

const publishConfig = publish_config.getPublishConfig(
  materializationType,
  tableConfig,
  moduleConfig,
  [
    "overview_id"
  ]
);

publisher.publish(moduleContext.moduleId + "_" + tableConfig.tableName, publishConfig).query(
  (ctx) => `
SELECT
  TO_HEX(
    SHA256(
      TO_JSON_STRING(
        STRUCT(
          opportunity_pipeline.account_type AS account_type,
          opportunity_pipeline.account_industry AS account_industry,
          opportunity_pipeline.account_billing_country AS account_billing_country,
          opportunity_pipeline.opportunity_record_type_name AS opportunity_record_type_name,
          opportunity_pipeline.opportunity_type AS opportunity_type,
          opportunity_pipeline.lead_source AS lead_source,
          opportunity_pipeline.primary_product_family AS primary_product_family,
          opportunity_pipeline.fiscal_year AS fiscal_year,
          opportunity_pipeline.fiscal_quarter AS fiscal_quarter,
          DATE_TRUNC(opportunity_pipeline.opportunity_created_date, MONTH) AS opportunity_created_date,
          opportunity_pipeline.opportunity_created_year AS opportunity_created_year,
          opportunity_pipeline.opportunity_created_quarter AS opportunity_created_quarter,
          opportunity_pipeline.opportunity_created_month AS opportunity_created_month,
          DATE_TRUNC(opportunity_pipeline.opportunity_close_date, MONTH) AS opportunity_close_date,
          opportunity_pipeline.opportunity_closed_year AS opportunity_closed_year,
          opportunity_pipeline.opportunity_closed_quarter AS opportunity_closed_quarter,
          opportunity_pipeline.opportunity_closed_month AS opportunity_closed_month,
          opportunity_pipeline.currency_iso_code AS currency_iso_code,
          opportunity_pipeline.corporate_currency_code AS corporate_currency_code
        )
      )
    )
  ) AS overview_id,
  opportunity_pipeline.account_type AS account_type,
  opportunity_pipeline.account_industry AS account_industry,
  opportunity_pipeline.account_billing_country AS account_billing_country,
  opportunity_pipeline.opportunity_record_type_name AS opportunity_record_type_name,
  opportunity_pipeline.opportunity_type AS opportunity_type,
  opportunity_pipeline.lead_source AS lead_source,
  opportunity_pipeline.primary_product_family AS primary_product_family,
  opportunity_pipeline.fiscal_year AS fiscal_year,
  opportunity_pipeline.fiscal_quarter AS fiscal_quarter,
  DATE_TRUNC(opportunity_pipeline.opportunity_created_date, MONTH) AS opportunity_created_date,
  opportunity_pipeline.opportunity_created_year AS opportunity_created_year,
  opportunity_pipeline.opportunity_created_quarter AS opportunity_created_quarter,
  opportunity_pipeline.opportunity_created_month AS opportunity_created_month,
  DATE_TRUNC(opportunity_pipeline.opportunity_close_date, MONTH) AS opportunity_close_date,
  opportunity_pipeline.opportunity_closed_year AS opportunity_closed_year,
  opportunity_pipeline.opportunity_closed_quarter AS opportunity_closed_quarter,
  opportunity_pipeline.opportunity_closed_month AS opportunity_closed_month,
  opportunity_pipeline.currency_iso_code AS currency_iso_code,
  opportunity_pipeline.corporate_currency_code AS corporate_currency_code,
  COUNT(opportunity_pipeline.opportunity_id) AS num_of_opportunities,
  COUNTIF(NOT opportunity_pipeline.is_opportunity_closed) AS num_of_open_opportunities,
  COUNTIF(
    opportunity_pipeline.is_opportunity_closed AND opportunity_pipeline.is_opportunity_won
  ) AS num_of_won_opportunities,
  COUNTIF(
    opportunity_pipeline.is_opportunity_closed AND NOT opportunity_pipeline.is_opportunity_won
  ) AS num_of_lost_opportunities,
  ROUND(
    SAFE_DIVIDE(
      COUNTIF(
        opportunity_pipeline.is_opportunity_closed AND opportunity_pipeline.is_opportunity_won
      ),
      NULLIF(COUNTIF(opportunity_pipeline.is_opportunity_closed), 0)
    ) * 100,
    2
  ) AS opportunity_win_rate_percentage,
  COUNTIF(
    COALESCE(opportunity_pipeline.push_count, 0) > 0
    OR COALESCE(opportunity_pipeline.close_date_push_count, 0) > 0
  ) AS num_of_pushed_opportunities,
  COUNTIF(opportunity_pipeline.is_overdue_close_date) AS num_of_overdue_open_opportunities,
  COUNTIF(opportunity_pipeline.is_stalled_opportunity) AS num_of_stalled_opportunities,
  COUNTIF(opportunity_pipeline.has_overdue_task) AS num_of_opportunities_with_overdue_tasks,
  COALESCE(SUM(opportunity_pipeline.total_sale_amount_corporate_currency), 0) AS total_opportunities_value,
  COALESCE(
    SUM(
      IF(
        NOT opportunity_pipeline.is_opportunity_closed,
        opportunity_pipeline.total_sale_amount_corporate_currency,
        0
      )
    ),
    0
  ) AS total_open_opportunities_value,
  COALESCE(
    SUM(
      IF(
        opportunity_pipeline.is_opportunity_closed AND opportunity_pipeline.is_opportunity_won,
        opportunity_pipeline.total_sale_amount_corporate_currency,
        0
      )
    ),
    0
  ) AS total_won_opportunities_value,
  COALESCE(
    SUM(
      IF(
        opportunity_pipeline.is_opportunity_closed AND NOT opportunity_pipeline.is_opportunity_won,
        opportunity_pipeline.total_sale_amount_corporate_currency,
        0
      )
    ),
    0
  ) AS total_lost_opportunities_value,
  COALESCE(SUM(opportunity_pipeline.opportunity_expected_value_corporate_currency), 0) AS total_expected_value,
  COALESCE(
    SUM(
      IF(
        NOT opportunity_pipeline.is_opportunity_closed,
        opportunity_pipeline.opportunity_expected_value_corporate_currency,
        0
      )
    ),
    0
  ) AS total_open_expected_value,
  COALESCE(SUM(opportunity_pipeline.contact_role_count), 0) AS total_contact_role_count,
  AVG(opportunity_pipeline.contact_role_count) AS avg_contact_roles_per_opportunity,
  COUNTIF(opportunity_pipeline.is_single_threaded_opportunity) AS num_of_single_threaded_open_opportunities,
  COALESCE(
    SUM(
      IF(
        opportunity_pipeline.is_single_threaded_opportunity,
        opportunity_pipeline.total_sale_amount_corporate_currency,
        0
      )
    ),
    0
  ) AS total_single_threaded_open_opportunities_value,
  COUNTIF(
    NOT opportunity_pipeline.is_opportunity_closed
    AND NOT opportunity_pipeline.has_decision_maker_contact
  ) AS num_of_open_opportunities_missing_decision_maker,
  COALESCE(
    SUM(
      IF(
        NOT opportunity_pipeline.is_opportunity_closed
        AND NOT opportunity_pipeline.has_decision_maker_contact,
        opportunity_pipeline.total_sale_amount_corporate_currency,
        0
      )
    ),
    0
  ) AS total_open_opportunities_missing_decision_maker_value,
  COUNTIF(
    NOT opportunity_pipeline.is_opportunity_closed
    AND opportunity_pipeline.distinct_contact_count = 0
  ) AS num_of_open_opportunities_without_contacts,
  COALESCE(SUM(opportunity_pipeline.line_item_count), 0) AS total_line_item_count,
  COALESCE(SUM(opportunity_pipeline.total_line_item_quantity), 0) AS total_line_item_quantity,
  COALESCE(SUM(opportunity_pipeline.total_line_item_list_amount_corporate_currency), 0) AS total_list_price_value,
  COALESCE(SUM(opportunity_pipeline.total_line_item_sale_amount_corporate_currency), 0) AS total_line_item_sale_value,
  COALESCE(SUM(opportunity_pipeline.total_discount_amount_corporate_currency), 0) AS total_discount_value,
  COUNTIF(
    NOT opportunity_pipeline.is_opportunity_closed
    AND opportunity_pipeline.line_item_count = 0
  ) AS num_of_open_opportunities_without_line_items,
  COALESCE(
    SUM(
      IF(
        NOT opportunity_pipeline.is_opportunity_closed
        AND opportunity_pipeline.line_item_count = 0,
        opportunity_pipeline.total_sale_amount_corporate_currency,
        0
      )
    ),
    0
  ) AS total_unitemized_open_opportunities_value,
  COUNTIF(opportunity_pipeline.total_discount_amount_corporate_currency > 0) AS num_of_discounted_opportunities,
  COUNTIF(opportunity_pipeline.distinct_product_count > 1) AS num_of_multi_product_opportunities,
  COALESCE(SUM(opportunity_pipeline.distinct_product_count), 0) AS total_distinct_product_count,
  AVG(opportunity_pipeline.distinct_product_count) AS avg_distinct_products_per_opportunity,
  COALESCE(SUM(opportunity_pipeline.opportunity_age_days), 0) AS total_opportunity_age_days,
  AVG(opportunity_pipeline.opportunity_age_days) AS avg_opportunity_age_days,
  COALESCE(SUM(opportunity_pipeline.days_in_current_stage), 0) AS total_days_in_current_stage,
  AVG(opportunity_pipeline.days_in_current_stage) AS avg_days_in_current_stage,
  COALESCE(SUM(opportunity_pipeline.distinct_stage_count), 0) AS total_distinct_stages_visited,
  AVG(opportunity_pipeline.distinct_stage_count) AS avg_distinct_stages_visited,
  COALESCE(SUM(opportunity_pipeline.close_date_push_count), 0) AS total_close_date_pushes,
  COALESCE(SUM(opportunity_pipeline.initial_amount_corporate_currency), 0) AS total_initial_opportunities_value,
  COALESCE(
    SUM(
      GREATEST(COALESCE(opportunity_pipeline.net_amount_change_corporate_currency, 0), 0)
    ),
    0
  ) AS total_pipeline_expansion_value,
  COALESCE(
    SUM(
      LEAST(COALESCE(opportunity_pipeline.net_amount_change_corporate_currency, 0), 0)
    ),
    0
  ) AS total_pipeline_contraction_value,
  COUNTIF(opportunity_pipeline.net_amount_change_corporate_currency > 0) AS num_of_expanded_opportunities,
  COUNTIF(opportunity_pipeline.net_amount_change_corporate_currency < 0) AS num_of_contracted_opportunities,
  COALESCE(
    SUM(
      IF(
        opportunity_pipeline.is_stalled_opportunity,
        opportunity_pipeline.total_sale_amount_corporate_currency,
        0
      )
    ),
    0
  ) AS total_stalled_open_opportunities_value,
  COALESCE(
    SUM(
      IF(
        opportunity_pipeline.is_overdue_close_date,
        opportunity_pipeline.total_sale_amount_corporate_currency,
        0
      )
    ),
    0
  ) AS total_overdue_open_opportunities_value,
  MAX(opportunity_pipeline.source_last_updated_at) AS source_last_updated_at,
  CURRENT_TIMESTAMP() AS bq_loaded_at
FROM
  ${ctx.ref(moduleConfig.targetDatasetId, "opportunity_pipeline")} AS opportunity_pipeline
WHERE
  NOT COALESCE(opportunity_pipeline.is_deleted, FALSE)
GROUP BY
  overview_id,
  opportunity_pipeline.account_type,
  opportunity_pipeline.account_industry,
  opportunity_pipeline.account_billing_country,
  opportunity_pipeline.opportunity_record_type_name,
  opportunity_pipeline.opportunity_type,
  opportunity_pipeline.lead_source,
  opportunity_pipeline.primary_product_family,
  opportunity_pipeline.fiscal_year,
  opportunity_pipeline.fiscal_quarter,
  opportunity_created_date,
  opportunity_pipeline.opportunity_created_year,
  opportunity_pipeline.opportunity_created_quarter,
  opportunity_pipeline.opportunity_created_month,
  opportunity_close_date,
  opportunity_pipeline.opportunity_closed_year,
  opportunity_pipeline.opportunity_closed_quarter,
  opportunity_pipeline.opportunity_closed_month,
  opportunity_pipeline.currency_iso_code,
  opportunity_pipeline.corporate_currency_code
`
);

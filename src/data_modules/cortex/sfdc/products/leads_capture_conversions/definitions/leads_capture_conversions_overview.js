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
WITH base_leads AS (
  SELECT
    TO_HEX(
      SHA256(
        TO_JSON_STRING(
          STRUCT(
            leads_capture_conversions.lead_country AS lead_country,
            leads_capture_conversions.lead_state AS lead_state,
            leads_capture_conversions.lead_industry AS lead_industry,
            leads_capture_conversions.lead_source AS lead_source,
            leads_capture_conversions.lead_rating AS lead_rating,
            leads_capture_conversions.lead_record_type_name AS lead_record_type_name,
            DATE_TRUNC(leads_capture_conversions.lead_created_date, MONTH) AS lead_created_date,
            leads_capture_conversions.lead_created_year AS lead_created_year,
            leads_capture_conversions.lead_created_quarter AS lead_created_quarter,
            leads_capture_conversions.lead_created_month AS lead_created_month,
            leads_capture_conversions.currency_iso_code AS currency_iso_code,
            leads_capture_conversions.corporate_currency_code AS corporate_currency_code
          )
        )
      )
    ) AS overview_id,
    leads_capture_conversions.lead_id AS lead_id,
    leads_capture_conversions.lead_country AS lead_country,
    leads_capture_conversions.lead_state AS lead_state,
    leads_capture_conversions.lead_industry AS lead_industry,
    leads_capture_conversions.lead_source AS lead_source,
    leads_capture_conversions.lead_rating AS lead_rating,
    leads_capture_conversions.lead_record_type_name AS lead_record_type_name,
    DATE_TRUNC(leads_capture_conversions.lead_created_date, MONTH) AS lead_created_date,
    leads_capture_conversions.lead_created_year AS lead_created_year,
    leads_capture_conversions.lead_created_quarter AS lead_created_quarter,
    leads_capture_conversions.lead_created_month AS lead_created_month,
    leads_capture_conversions.currency_iso_code AS currency_iso_code,
    leads_capture_conversions.corporate_currency_code AS corporate_currency_code,
    leads_capture_conversions.is_converted AS is_converted,
    leads_capture_conversions.is_unread_by_owner AS is_unread_by_owner,
    leads_capture_conversions.is_hot_lead AS is_hot_lead,
    leads_capture_conversions.is_unqualified_lead AS is_unqualified_lead,
    leads_capture_conversions.is_neglected_lead AS is_neglected_lead,
    leads_capture_conversions.is_within_response_sla AS is_within_response_sla,
    leads_capture_conversions.lead_response_time_hours AS lead_response_time_hours,
    leads_capture_conversions.lead_response_time_days AS lead_response_time_days,
    leads_capture_conversions.lead_conversion_cycle_days AS lead_conversion_cycle_days,
    leads_capture_conversions.lead_age_days AS lead_age_days,
    leads_capture_conversions.days_since_lead_last_activity AS days_since_lead_last_activity,
    leads_capture_conversions.activity_count AS activity_count,
    leads_capture_conversions.completed_activity_count AS completed_activity_count,
    leads_capture_conversions.open_activity_count AS open_activity_count,
    leads_capture_conversions.overdue_activity_count AS overdue_activity_count,
    leads_capture_conversions.high_priority_activity_count AS high_priority_activity_count,
    leads_capture_conversions.owner_performed_activity_count AS owner_performed_activity_count,
    leads_capture_conversions.completed_event_count AS completed_event_count,
    leads_capture_conversions.completed_task_count AS completed_task_count,
    leads_capture_conversions.completed_call_count AS completed_call_count,
    leads_capture_conversions.completed_email_count AS completed_email_count,
    leads_capture_conversions.total_event_duration_minutes AS total_event_duration_minutes,
    leads_capture_conversions.total_call_duration_seconds AS total_call_duration_seconds,
    leads_capture_conversions.total_task_days_to_complete AS total_task_days_to_complete,
    (
      SELECT
        COUNT(act.task_days_to_complete)
      FROM
        UNNEST(leads_capture_conversions.lead_activities) AS act
    ) AS completed_task_with_dates_count,
    leads_capture_conversions.is_converted_contact_in_buying_committee AS is_converted_contact_in_buying_committee,
    leads_capture_conversions.opportunity_id AS opportunity_id,
    leads_capture_conversions.is_opportunity_closed AS is_opportunity_closed,
    leads_capture_conversions.is_opportunity_won AS is_opportunity_won,
    leads_capture_conversions.opportunity_has_decision_maker AS opportunity_has_decision_maker,
    leads_capture_conversions.is_single_threaded_opportunity AS is_single_threaded_opportunity,
    leads_capture_conversions.opportunity_contact_role_count AS opportunity_contact_role_count,
    leads_capture_conversions.total_sale_amount_corporate_currency AS total_sale_amount_corporate_currency,
    leads_capture_conversions.opportunity_expected_value_corporate_currency AS opportunity_expected_value_corporate_currency,
    leads_capture_conversions.source_last_updated_at AS source_last_updated_at
  FROM
    ${ctx.ref(moduleConfig.targetDatasetId, "leads_capture_conversions")} AS leads_capture_conversions
  WHERE
    NOT COALESCE(leads_capture_conversions.is_deleted, FALSE)
),
cohort_distinct_opportunities AS (
  SELECT
    base_leads.overview_id AS overview_id,
    base_leads.opportunity_id AS opportunity_id,
    MAX(COALESCE(base_leads.is_opportunity_closed, FALSE)) AS is_opportunity_closed,
    MAX(COALESCE(base_leads.is_opportunity_won, FALSE)) AS is_opportunity_won,
    MAX(COALESCE(base_leads.opportunity_has_decision_maker, FALSE)) AS opportunity_has_decision_maker,
    MAX(COALESCE(base_leads.is_single_threaded_opportunity, FALSE)) AS is_single_threaded_opportunity,
    MAX(base_leads.opportunity_contact_role_count) AS opportunity_contact_role_count,
    MAX(base_leads.total_sale_amount_corporate_currency) AS total_sale_amount_corporate_currency,
    MAX(base_leads.opportunity_expected_value_corporate_currency) AS opportunity_expected_value_corporate_currency
  FROM
    base_leads AS base_leads
  WHERE
    base_leads.opportunity_id IS NOT NULL
  GROUP BY
    base_leads.overview_id,
    base_leads.opportunity_id
),
cohort_opportunity_metrics AS (
  SELECT
    opp.overview_id AS overview_id,
    COUNT(opp.opportunity_id) AS num_of_converted_opportunities,
    COUNTIF(NOT opp.is_opportunity_closed) AS num_of_open_converted_opportunities,
    COUNTIF(opp.is_opportunity_closed AND opp.is_opportunity_won) AS num_of_won_converted_opportunities,
    COUNTIF(opp.is_opportunity_closed AND NOT opp.is_opportunity_won) AS num_of_lost_converted_opportunities,
    COUNTIF(opp.opportunity_has_decision_maker) AS num_of_converted_opportunities_with_decision_maker,
    COUNTIF(
      NOT opp.is_opportunity_closed AND NOT opp.opportunity_has_decision_maker
    ) AS num_of_converted_opportunities_missing_decision_maker,
    COUNTIF(opp.is_single_threaded_opportunity) AS num_of_single_threaded_converted_opportunities,
    COALESCE(SUM(opp.opportunity_contact_role_count), 0) AS total_converted_opportunity_contact_roles,
    ROUND(AVG(opp.opportunity_contact_role_count), 2) AS avg_contact_roles_per_converted_opportunity,
    COALESCE(SUM(opp.total_sale_amount_corporate_currency), 0) AS total_converted_opportunities_value,
    COALESCE(
      SUM(
        IF(
          NOT opp.is_opportunity_closed,
          opp.total_sale_amount_corporate_currency,
          0
        )
      ),
      0
    ) AS total_open_converted_opportunities_value,
    COALESCE(
      SUM(
        IF(
          opp.is_opportunity_closed AND opp.is_opportunity_won,
          opp.total_sale_amount_corporate_currency,
          0
        )
      ),
      0
    ) AS total_won_converted_opportunities_value,
    COALESCE(
      SUM(
        IF(
          opp.is_opportunity_closed AND NOT opp.is_opportunity_won,
          opp.total_sale_amount_corporate_currency,
          0
        )
      ),
      0
    ) AS total_lost_converted_opportunities_value,
    COALESCE(SUM(opp.opportunity_expected_value_corporate_currency), 0) AS total_converted_expected_value,
    ROUND(AVG(opp.total_sale_amount_corporate_currency), 2) AS avg_converted_opportunity_value,
    ROUND(
      AVG(
        IF(
          opp.is_opportunity_closed AND opp.is_opportunity_won,
          opp.total_sale_amount_corporate_currency,
          NULL
        )
      ),
      2
    ) AS avg_won_converted_opportunity_value,
    ROUND(
      SAFE_DIVIDE(
        COUNTIF(opp.is_opportunity_closed AND opp.is_opportunity_won),
        NULLIF(COUNTIF(opp.is_opportunity_closed), 0)
      ) * 100,
      2
    ) AS converted_opportunity_win_rate_percentage
  FROM
    cohort_distinct_opportunities AS opp
  GROUP BY
    opp.overview_id
),
cohort_lead_metrics AS (
  SELECT
    base_leads.overview_id AS overview_id,
    base_leads.lead_country AS lead_country,
    base_leads.lead_state AS lead_state,
    base_leads.lead_industry AS lead_industry,
    base_leads.lead_source AS lead_source,
    base_leads.lead_rating AS lead_rating,
    base_leads.lead_record_type_name AS lead_record_type_name,
    base_leads.lead_created_date AS lead_created_date,
    base_leads.lead_created_year AS lead_created_year,
    base_leads.lead_created_quarter AS lead_created_quarter,
    base_leads.lead_created_month AS lead_created_month,
    base_leads.currency_iso_code AS currency_iso_code,
    base_leads.corporate_currency_code AS corporate_currency_code,
    COUNT(base_leads.lead_id) AS num_of_leads,
    COUNTIF(base_leads.is_converted) AS num_of_converted_leads,
    COUNTIF(NOT base_leads.is_converted) AS num_of_open_leads,
    COUNTIF(base_leads.is_unread_by_owner) AS num_of_unread_leads,
    COUNTIF(base_leads.is_hot_lead) AS num_of_hot_leads,
    COUNTIF(
      base_leads.is_hot_lead AND base_leads.completed_activity_count = 0
    ) AS num_of_unworked_hot_leads,
    COUNTIF(base_leads.is_unqualified_lead) AS num_of_unqualified_leads,
    COUNTIF(base_leads.is_neglected_lead) AS num_of_neglected_leads,
    COUNTIF(base_leads.activity_count > 0) AS num_of_leads_with_activities,
    COUNTIF(
      base_leads.is_converted AND base_leads.activity_count > 0
    ) AS num_of_converted_leads_with_activities,
    COUNTIF(base_leads.activity_count = 0) AS num_of_leads_without_activities,
    COUNTIF(base_leads.overdue_activity_count > 0) AS num_of_leads_with_overdue_tasks,
    COUNTIF(base_leads.is_within_response_sla) AS num_of_leads_within_response_sla,
    COUNTIF(base_leads.is_within_response_sla IS FALSE) AS num_of_leads_breaching_response_sla,
    ROUND(
      SAFE_DIVIDE(
        COUNTIF(base_leads.is_within_response_sla),
        NULLIF(COUNTIF(base_leads.is_within_response_sla IS NOT NULL), 0)
      ) * 100,
      2
    ) AS lead_sla_compliance_percentage,
    COALESCE(ROUND(SUM(base_leads.lead_response_time_hours), 2), 0) AS total_lead_response_hours,
    ROUND(AVG(base_leads.lead_response_time_hours), 2) AS avg_lead_response_hours,
    COALESCE(SUM(base_leads.lead_response_time_days), 0) AS total_lead_response_days,
    ROUND(AVG(base_leads.lead_response_time_days), 2) AS avg_lead_response_days,
    COALESCE(SUM(base_leads.lead_conversion_cycle_days), 0) AS total_lead_conversion_cycle_days,
    ROUND(AVG(base_leads.lead_conversion_cycle_days), 2) AS avg_lead_conversion_cycle_days,
    COALESCE(
      SUM(
        IF(NOT base_leads.is_converted, base_leads.lead_age_days, 0)
      ),
      0
    ) AS total_open_lead_age_days,
    ROUND(
      AVG(IF(NOT base_leads.is_converted, base_leads.lead_age_days, NULL)),
      2
    ) AS avg_open_lead_age_days,
    COALESCE(SUM(base_leads.days_since_lead_last_activity), 0) AS total_days_since_lead_last_activity,
    ROUND(AVG(base_leads.days_since_lead_last_activity), 2) AS avg_days_since_lead_last_activity,
    ROUND(
      SAFE_DIVIDE(
        COUNTIF(base_leads.is_converted),
        NULLIF(COUNT(base_leads.lead_id), 0)
      ) * 100,
      2
    ) AS lead_conversion_rate_percentage,
    ROUND(
      SAFE_DIVIDE(
        COUNTIF(base_leads.opportunity_id IS NOT NULL),
        NULLIF(COUNT(base_leads.lead_id), 0)
      ) * 100,
      2
    ) AS lead_to_opportunity_rate_percentage,
    ROUND(
      SAFE_DIVIDE(
        COUNTIF(base_leads.is_opportunity_closed AND base_leads.is_opportunity_won),
        NULLIF(COUNT(base_leads.lead_id), 0)
      ) * 100,
      2
    ) AS lead_to_won_rate_percentage,
    ROUND(
      SAFE_DIVIDE(
        COUNTIF(base_leads.activity_count > 0),
        NULLIF(COUNT(base_leads.lead_id), 0)
      ) * 100,
      2
    ) AS lead_activity_coverage_percentage,
    COALESCE(SUM(base_leads.activity_count), 0) AS total_lead_activities,
    ROUND(AVG(base_leads.activity_count), 2) AS avg_activities_per_lead,
    COALESCE(
      SUM(
        IF(base_leads.is_converted, base_leads.activity_count, 0)
      ),
      0
    ) AS total_converted_lead_activities,
    ROUND(
      AVG(IF(base_leads.is_converted, base_leads.activity_count, NULL)),
      2
    ) AS avg_activities_per_converted_lead,
    COALESCE(SUM(base_leads.completed_activity_count), 0) AS total_completed_lead_activities,
    COALESCE(SUM(base_leads.open_activity_count), 0) AS total_open_lead_activities,
    COALESCE(SUM(base_leads.overdue_activity_count), 0) AS total_overdue_lead_activities,
    COALESCE(SUM(base_leads.high_priority_activity_count), 0) AS total_high_priority_lead_activities,
    COALESCE(SUM(base_leads.owner_performed_activity_count), 0) AS num_of_owner_performed_lead_activities,
    COALESCE(
      SUM(
        IF(
          base_leads.is_unqualified_lead,
          base_leads.activity_count,
          0
        )
      ),
      0
    ) AS num_of_activities_for_unqualified_leads,
    COALESCE(SUM(base_leads.completed_event_count), 0) AS total_completed_events,
    COALESCE(SUM(base_leads.completed_task_count), 0) AS total_completed_tasks,
    COALESCE(SUM(base_leads.completed_call_count), 0) AS total_completed_calls,
    COALESCE(SUM(base_leads.completed_email_count), 0) AS total_completed_emails,
    COALESCE(SUM(base_leads.total_event_duration_minutes), 0) AS total_event_duration_minutes,
    COALESCE(SUM(base_leads.total_call_duration_seconds), 0) AS total_call_duration_seconds,
    COALESCE(SUM(base_leads.total_task_days_to_complete), 0) AS total_lead_task_days_to_complete,
    ROUND(
      SAFE_DIVIDE(
        SUM(base_leads.total_task_days_to_complete),
        NULLIF(SUM(base_leads.completed_task_with_dates_count), 0)
      ),
      2
    ) AS avg_lead_task_days_to_complete,
    COUNTIF(base_leads.is_converted_contact_in_buying_committee) AS num_of_converted_contacts_in_buying_committee,
    MAX(base_leads.source_last_updated_at) AS source_last_updated_at
  FROM
    base_leads AS base_leads
  GROUP BY
    base_leads.overview_id,
    base_leads.lead_country,
    base_leads.lead_state,
    base_leads.lead_industry,
    base_leads.lead_source,
    base_leads.lead_rating,
    base_leads.lead_record_type_name,
    base_leads.lead_created_date,
    base_leads.lead_created_year,
    base_leads.lead_created_quarter,
    base_leads.lead_created_month,
    base_leads.currency_iso_code,
    base_leads.corporate_currency_code
)
SELECT
  lead_metrics.overview_id AS overview_id,
  lead_metrics.lead_country AS lead_country,
  lead_metrics.lead_state AS lead_state,
  lead_metrics.lead_industry AS lead_industry,
  lead_metrics.lead_source AS lead_source,
  lead_metrics.lead_rating AS lead_rating,
  lead_metrics.lead_record_type_name AS lead_record_type_name,
  lead_metrics.lead_created_date AS lead_created_date,
  lead_metrics.lead_created_year AS lead_created_year,
  lead_metrics.lead_created_quarter AS lead_created_quarter,
  lead_metrics.lead_created_month AS lead_created_month,
  lead_metrics.currency_iso_code AS currency_iso_code,
  lead_metrics.corporate_currency_code AS corporate_currency_code,
  lead_metrics.num_of_leads AS num_of_leads,
  lead_metrics.num_of_converted_leads AS num_of_converted_leads,
  lead_metrics.num_of_open_leads AS num_of_open_leads,
  lead_metrics.num_of_unread_leads AS num_of_unread_leads,
  lead_metrics.num_of_hot_leads AS num_of_hot_leads,
  lead_metrics.num_of_unworked_hot_leads AS num_of_unworked_hot_leads,
  lead_metrics.num_of_unqualified_leads AS num_of_unqualified_leads,
  lead_metrics.num_of_neglected_leads AS num_of_neglected_leads,
  lead_metrics.num_of_leads_with_activities AS num_of_leads_with_activities,
  lead_metrics.num_of_converted_leads_with_activities AS num_of_converted_leads_with_activities,
  lead_metrics.num_of_leads_without_activities AS num_of_leads_without_activities,
  lead_metrics.num_of_leads_with_overdue_tasks AS num_of_leads_with_overdue_tasks,
  lead_metrics.num_of_leads_within_response_sla AS num_of_leads_within_response_sla,
  lead_metrics.num_of_leads_breaching_response_sla AS num_of_leads_breaching_response_sla,
  lead_metrics.lead_sla_compliance_percentage AS lead_sla_compliance_percentage,
  lead_metrics.total_lead_response_hours AS total_lead_response_hours,
  lead_metrics.avg_lead_response_hours AS avg_lead_response_hours,
  lead_metrics.total_lead_response_days AS total_lead_response_days,
  lead_metrics.avg_lead_response_days AS avg_lead_response_days,
  lead_metrics.total_lead_conversion_cycle_days AS total_lead_conversion_cycle_days,
  lead_metrics.avg_lead_conversion_cycle_days AS avg_lead_conversion_cycle_days,
  lead_metrics.total_open_lead_age_days AS total_open_lead_age_days,
  lead_metrics.avg_open_lead_age_days AS avg_open_lead_age_days,
  lead_metrics.total_days_since_lead_last_activity AS total_days_since_lead_last_activity,
  lead_metrics.avg_days_since_lead_last_activity AS avg_days_since_lead_last_activity,
  lead_metrics.lead_conversion_rate_percentage AS lead_conversion_rate_percentage,
  lead_metrics.lead_to_opportunity_rate_percentage AS lead_to_opportunity_rate_percentage,
  lead_metrics.lead_to_won_rate_percentage AS lead_to_won_rate_percentage,
  opp_metrics.converted_opportunity_win_rate_percentage AS converted_opportunity_win_rate_percentage,
  lead_metrics.lead_activity_coverage_percentage AS lead_activity_coverage_percentage,
  lead_metrics.total_lead_activities AS total_lead_activities,
  lead_metrics.avg_activities_per_lead AS avg_activities_per_lead,
  lead_metrics.total_converted_lead_activities AS total_converted_lead_activities,
  lead_metrics.avg_activities_per_converted_lead AS avg_activities_per_converted_lead,
  lead_metrics.total_completed_lead_activities AS total_completed_lead_activities,
  lead_metrics.total_open_lead_activities AS total_open_lead_activities,
  lead_metrics.total_overdue_lead_activities AS total_overdue_lead_activities,
  lead_metrics.total_high_priority_lead_activities AS total_high_priority_lead_activities,
  lead_metrics.num_of_owner_performed_lead_activities AS num_of_owner_performed_lead_activities,
  lead_metrics.num_of_activities_for_unqualified_leads AS num_of_activities_for_unqualified_leads,
  lead_metrics.total_completed_events AS total_completed_events,
  lead_metrics.total_completed_tasks AS total_completed_tasks,
  lead_metrics.total_completed_calls AS total_completed_calls,
  lead_metrics.total_completed_emails AS total_completed_emails,
  lead_metrics.total_event_duration_minutes AS total_event_duration_minutes,
  lead_metrics.total_call_duration_seconds AS total_call_duration_seconds,
  lead_metrics.total_lead_task_days_to_complete AS total_lead_task_days_to_complete,
  lead_metrics.avg_lead_task_days_to_complete AS avg_lead_task_days_to_complete,
  COALESCE(opp_metrics.num_of_converted_opportunities, 0) AS num_of_converted_opportunities,
  COALESCE(opp_metrics.num_of_open_converted_opportunities, 0) AS num_of_open_converted_opportunities,
  COALESCE(opp_metrics.num_of_won_converted_opportunities, 0) AS num_of_won_converted_opportunities,
  COALESCE(opp_metrics.num_of_lost_converted_opportunities, 0) AS num_of_lost_converted_opportunities,
  lead_metrics.num_of_converted_contacts_in_buying_committee AS num_of_converted_contacts_in_buying_committee,
  COALESCE(opp_metrics.num_of_converted_opportunities_with_decision_maker, 0) AS num_of_converted_opportunities_with_decision_maker,
  COALESCE(opp_metrics.num_of_converted_opportunities_missing_decision_maker, 0) AS num_of_converted_opportunities_missing_decision_maker,
  COALESCE(opp_metrics.num_of_single_threaded_converted_opportunities, 0) AS num_of_single_threaded_converted_opportunities,
  COALESCE(opp_metrics.total_converted_opportunity_contact_roles, 0) AS total_converted_opportunity_contact_roles,
  opp_metrics.avg_contact_roles_per_converted_opportunity AS avg_contact_roles_per_converted_opportunity,
  COALESCE(opp_metrics.total_converted_opportunities_value, 0) AS total_converted_opportunities_value,
  COALESCE(opp_metrics.total_open_converted_opportunities_value, 0) AS total_open_converted_opportunities_value,
  COALESCE(opp_metrics.total_won_converted_opportunities_value, 0) AS total_won_converted_opportunities_value,
  COALESCE(opp_metrics.total_lost_converted_opportunities_value, 0) AS total_lost_converted_opportunities_value,
  COALESCE(opp_metrics.total_converted_expected_value, 0) AS total_converted_expected_value,
  opp_metrics.avg_converted_opportunity_value AS avg_converted_opportunity_value,
  opp_metrics.avg_won_converted_opportunity_value AS avg_won_converted_opportunity_value,
  ROUND(
    SAFE_DIVIDE(
      COALESCE(opp_metrics.total_won_converted_opportunities_value, 0),
      NULLIF(lead_metrics.num_of_leads, 0)
    ),
    2
  ) AS won_revenue_per_lead,
  ROUND(
    SAFE_DIVIDE(
      COALESCE(opp_metrics.total_won_converted_opportunities_value, 0),
      NULLIF(lead_metrics.num_of_converted_leads, 0)
    ),
    2
  ) AS won_revenue_per_converted_lead,
  ROUND(
    SAFE_DIVIDE(
      COALESCE(opp_metrics.total_won_converted_opportunities_value, 0),
      NULLIF(lead_metrics.total_completed_lead_activities, 0)
    ),
    2
  ) AS won_revenue_per_completed_activity,
  lead_metrics.source_last_updated_at AS source_last_updated_at,
  CURRENT_TIMESTAMP() AS bq_loaded_at
FROM
  cohort_lead_metrics AS lead_metrics
LEFT JOIN
  cohort_opportunity_metrics AS opp_metrics
  ON lead_metrics.overview_id = opp_metrics.overview_id
`
);

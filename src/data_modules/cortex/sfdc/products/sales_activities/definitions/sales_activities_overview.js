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
const sql_helper = require("includes/sql_helper.js");

const DEFAULT_DECISION_MAKER_ROLES = [
  "DECISION MAKER",
  "ECONOMIC BUYER",
  "EXECUTIVE SPONSOR",
  "ECONOMIC DECISION MAKER"
];
const DEFAULT_COMPLETED_ACTIVITY_STATUSES = ["COMPLETED"];
const DEFAULT_HOT_LEAD_RATINGS = ["HOT"];
const DEFAULT_UNQUALIFIED_LEAD_STATUSES = ["UNQUALIFIED"];

const filters = tableConfig.filters || {};
const neglectedOpportunityDaysThreshold = sql_helper.resolveFiniteNumber(
  filters.neglected_opportunity_days_threshold,
  7
);
const singleThreadedContactThreshold = sql_helper.resolveFiniteNumber(
  filters.single_threaded_contact_threshold,
  1
);
const configuredDecisionMakerRoles =
  Array.isArray(filters.decision_maker_roles) &&
  filters.decision_maker_roles.length > 0
    ? filters.decision_maker_roles
    : DEFAULT_DECISION_MAKER_ROLES;
const decisionMakerRoles = configuredDecisionMakerRoles.map((role) =>
  String(role).toUpperCase()
);
const configuredCompletedActivityStatuses =
  Array.isArray(filters.completed_activity_statuses) &&
  filters.completed_activity_statuses.length > 0
    ? filters.completed_activity_statuses
    : DEFAULT_COMPLETED_ACTIVITY_STATUSES;
const completedActivityStatuses = configuredCompletedActivityStatuses.map(
  (status) => String(status).toUpperCase()
);
const isCompletedActivity = (alias) =>
  `(${alias}.is_activity_closed AND (${alias}.activity_type = 'Event' OR UPPER(COALESCE(${alias}.activity_status, '')) IN (${sql_helper.formatFilterArray(completedActivityStatuses)})))`;
const configuredHotLeadRatings =
  Array.isArray(filters.hot_lead_ratings) &&
  filters.hot_lead_ratings.length > 0
    ? filters.hot_lead_ratings
    : DEFAULT_HOT_LEAD_RATINGS;
const hotLeadRatings = configuredHotLeadRatings.map((rating) =>
  String(rating).toUpperCase()
);
const configuredUnqualifiedLeadStatuses =
  Array.isArray(filters.unqualified_lead_statuses) &&
  filters.unqualified_lead_statuses.length > 0
    ? filters.unqualified_lead_statuses
    : DEFAULT_UNQUALIFIED_LEAD_STATUSES;
const unqualifiedLeadStatuses = configuredUnqualifiedLeadStatuses.map(
  (status) => String(status).toUpperCase()
);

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
WITH opportunity_contact_role_metrics AS (
  SELECT
    ocr.opportunity_id AS opportunity_id,
    COUNTIF(
      NOT COALESCE(ocr.is_deleted, FALSE) AND NOT COALESCE(ocr_contact.is_deleted, FALSE)
    ) AS contact_role_count,
    COUNT(
      DISTINCT IF(
        NOT COALESCE(ocr.is_deleted, FALSE) AND NOT COALESCE(ocr_contact.is_deleted, FALSE),
        ocr.contact_id,
        NULL
      )
    ) AS distinct_contact_count,
    LOGICAL_OR(
      NOT COALESCE(ocr.is_deleted, FALSE)
      AND NOT COALESCE(ocr_contact.is_deleted, FALSE)
      AND UPPER(COALESCE(ocr.role, '')) IN (${sql_helper.formatFilterArray(decisionMakerRoles)})
    ) AS has_decision_maker_contact,
    MAX(
      GREATEST(
        IFNULL(ocr.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')),
        IFNULL(ocr_contact.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00'))
      )
    ) AS source_last_updated_at
  FROM
    ${ctx.ref(moduleConfig.sources.sfdcOpportunities.datasetId, "opportunity_contact_roles")} AS ocr
  LEFT JOIN
    ${ctx.ref(moduleConfig.sources.sfdcContacts.datasetId, "contacts")} AS ocr_contact
    ON ocr.contact_id = ocr_contact.contact_id
  GROUP BY
    ocr.opportunity_id
),
opportunity_activity_metrics AS (
  SELECT
    sales_activities.opportunity_id AS opportunity_id,
    COUNTIF(
      NOT COALESCE(sales_activities.is_deleted, FALSE)
      AND ${isCompletedActivity("sales_activities")}
    ) AS completed_activity_count,
    COUNTIF(
      NOT COALESCE(sales_activities.is_deleted, FALSE)
      AND NOT sales_activities.is_activity_closed
    ) AS open_activity_count,
    COUNTIF(
      NOT COALESCE(sales_activities.is_deleted, FALSE)
      AND sales_activities.is_overdue_activity
    ) AS overdue_activity_count,
    COUNTIF(
      NOT COALESCE(sales_activities.is_deleted, FALSE)
      AND sales_activities.is_high_priority
    ) AS high_priority_activity_count,
    COUNTIF(
      NOT COALESCE(sales_activities.is_deleted, FALSE)
      AND ${isCompletedActivity("sales_activities")}
      AND sales_activities.is_meeting_activity
    ) AS completed_event_count,
    COUNTIF(
      NOT COALESCE(sales_activities.is_deleted, FALSE)
      AND ${isCompletedActivity("sales_activities")}
      AND sales_activities.activity_type = 'Task'
    ) AS completed_task_count,
    COUNTIF(
      NOT COALESCE(sales_activities.is_deleted, FALSE)
      AND ${isCompletedActivity("sales_activities")}
      AND sales_activities.is_call_activity
    ) AS completed_call_count,
    COUNTIF(
      NOT COALESCE(sales_activities.is_deleted, FALSE)
      AND ${isCompletedActivity("sales_activities")}
      AND sales_activities.is_email_activity
    ) AS completed_email_count,
    COUNTIF(
      NOT COALESCE(sales_activities.is_deleted, FALSE)
      AND ${isCompletedActivity("sales_activities")}
      AND sales_activities.is_engaged_contact_in_buying_committee
    ) AS buying_committee_activity_count,
    COUNTIF(
      NOT COALESCE(sales_activities.is_deleted, FALSE)
      AND ${isCompletedActivity("sales_activities")}
      AND sales_activities.is_activity_by_record_owner
    ) AS owner_performed_activity_count,
    SUM(
      IF(
        NOT COALESCE(sales_activities.is_deleted, FALSE)
        AND ${isCompletedActivity("sales_activities")}
        AND sales_activities.is_meeting_activity,
        COALESCE(sales_activities.duration_in_minutes, 0),
        0
      )
    ) AS total_event_duration_minutes,
    SUM(
      IF(
        NOT COALESCE(sales_activities.is_deleted, FALSE)
        AND ${isCompletedActivity("sales_activities")}
        AND sales_activities.is_call_activity,
        COALESCE(sales_activities.call_duration_in_seconds, 0),
        0
      )
    ) AS total_call_duration_seconds,
    SUM(
      IF(
        NOT COALESCE(sales_activities.is_deleted, FALSE)
        AND ${isCompletedActivity("sales_activities")}
        AND sales_activities.activity_type = 'Task',
        COALESCE(sales_activities.days_to_complete, 0),
        0
      )
    ) AS total_task_days_to_complete,
    COUNTIF(
      NOT COALESCE(sales_activities.is_deleted, FALSE)
      AND ${isCompletedActivity("sales_activities")}
      AND sales_activities.activity_type = 'Task'
      AND sales_activities.days_to_complete IS NOT NULL
    ) AS completed_with_days_count,
    MAX(sales_activities.source_last_updated_at) AS source_last_updated_at
  FROM
    ${ctx.ref(moduleConfig.targetDatasetId, "sales_activities")} AS sales_activities
  WHERE
    sales_activities.opportunity_id IS NOT NULL
  GROUP BY
    sales_activities.opportunity_id
),
opportunity_pipeline_base AS (
  SELECT
    opportunities.opportunity_id AS opportunity_id,
    COALESCE(opportunities.is_deleted, FALSE) AS is_opportunity_deleted,
    opportunities.created_date AS opportunity_created_datestamp,
    accounts.billing_country AS account_billing_country,
    accounts.industry AS account_industry,
    opportunities.owner_id AS opportunity_owner_id,
    opportunities.owner_name AS opportunity_owner_name,
    opportunities.is_closed AS is_opportunity_closed,
    opportunities.is_won AS is_opportunity_won,
    opportunities.last_activity_date AS opportunity_last_activity_date,
    opportunities.close_date AS opportunity_close_date,
    opportunities.has_overdue_task AS has_overdue_task,
    opportunities.amount_corporate_currency AS amount_corporate_currency,
    COALESCE(opportunity_contact_role_metrics.contact_role_count, 0) AS contact_role_count,
    COALESCE(opportunity_contact_role_metrics.distinct_contact_count, 0) AS distinct_contact_count,
    COALESCE(opportunity_contact_role_metrics.has_decision_maker_contact, FALSE) AS has_decision_maker_contact,
    DATE_TRUNC(DATE(opportunities.created_date), MONTH) AS opportunity_created_date,
    opportunities.month_of_created_date AS opportunity_created_month,
    opportunities.quarter_of_created_date AS opportunity_created_quarter,
    opportunities.year_of_created_date AS opportunity_created_year,
    GREATEST(
      IFNULL(opportunities.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')),
      IFNULL(accounts.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')),
      IFNULL(opportunity_contact_role_metrics.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00'))
    ) AS source_last_updated_at
  FROM
    ${ctx.ref(moduleConfig.sources.sfdcOpportunities.datasetId, "opportunities")} AS opportunities
  LEFT JOIN
    ${ctx.ref(moduleConfig.sources.sfdcAccounts.datasetId, "accounts")} AS accounts
    ON opportunities.account_id = accounts.account_id
    AND NOT COALESCE(accounts.is_deleted, FALSE)
  LEFT JOIN
    opportunity_contact_role_metrics AS opportunity_contact_role_metrics
    ON opportunities.opportunity_id = opportunity_contact_role_metrics.opportunity_id
),
lead_activity_metrics AS (
  SELECT
    lead_sales_activities.lead_id AS lead_id,
    COUNTIF(
      NOT COALESCE(lead_sales_activities.is_deleted, FALSE)
      AND ${isCompletedActivity("lead_sales_activities")}
    ) AS completed_activity_count,
    COUNTIF(
      NOT COALESCE(lead_sales_activities.is_deleted, FALSE)
      AND NOT lead_sales_activities.is_activity_closed
    ) AS open_activity_count,
    COUNTIF(
      NOT COALESCE(lead_sales_activities.is_deleted, FALSE)
      AND lead_sales_activities.is_overdue_activity
    ) AS overdue_activity_count,
    COUNTIF(
      NOT COALESCE(lead_sales_activities.is_deleted, FALSE)
      AND lead_sales_activities.is_high_priority
    ) AS high_priority_activity_count,
    COUNTIF(
      NOT COALESCE(lead_sales_activities.is_deleted, FALSE)
      AND ${isCompletedActivity("lead_sales_activities")}
      AND lead_sales_activities.is_meeting_activity
    ) AS completed_event_count,
    COUNTIF(
      NOT COALESCE(lead_sales_activities.is_deleted, FALSE)
      AND ${isCompletedActivity("lead_sales_activities")}
      AND lead_sales_activities.activity_type = 'Task'
    ) AS completed_task_count,
    COUNTIF(
      NOT COALESCE(lead_sales_activities.is_deleted, FALSE)
      AND ${isCompletedActivity("lead_sales_activities")}
      AND lead_sales_activities.is_call_activity
    ) AS completed_call_count,
    COUNTIF(
      NOT COALESCE(lead_sales_activities.is_deleted, FALSE)
      AND ${isCompletedActivity("lead_sales_activities")}
      AND lead_sales_activities.is_email_activity
    ) AS completed_email_count,
    SUM(
      IF(
        NOT COALESCE(lead_sales_activities.is_deleted, FALSE)
        AND ${isCompletedActivity("lead_sales_activities")}
        AND lead_sales_activities.is_meeting_activity,
        COALESCE(lead_sales_activities.duration_in_minutes, 0),
        0
      )
    ) AS total_event_duration_minutes,
    SUM(
      IF(
        NOT COALESCE(lead_sales_activities.is_deleted, FALSE)
        AND ${isCompletedActivity("lead_sales_activities")}
        AND lead_sales_activities.is_call_activity,
        COALESCE(lead_sales_activities.call_duration_in_seconds, 0),
        0
      )
    ) AS total_call_duration_seconds,
    SUM(
      IF(
        NOT COALESCE(lead_sales_activities.is_deleted, FALSE)
        AND ${isCompletedActivity("lead_sales_activities")}
        AND lead_sales_activities.activity_type = 'Task',
        COALESCE(lead_sales_activities.days_to_complete, 0),
        0
      )
    ) AS total_task_days_to_complete,
    COUNTIF(
      NOT COALESCE(lead_sales_activities.is_deleted, FALSE)
      AND ${isCompletedActivity("lead_sales_activities")}
      AND lead_sales_activities.activity_type = 'Task'
      AND lead_sales_activities.days_to_complete IS NOT NULL
    ) AS completed_with_days_count,
    MIN(
      IF(
        NOT COALESCE(lead_sales_activities.is_deleted, FALSE)
        AND ${isCompletedActivity("lead_sales_activities")},
        lead_sales_activities.lead_response_days,
        NULL
      )
    ) AS first_lead_response_days,
    MAX(lead_sales_activities.source_last_updated_at) AS source_last_updated_at
  FROM
    ${ctx.ref(moduleConfig.targetDatasetId, "sales_activities")} AS lead_sales_activities
  WHERE
    lead_sales_activities.lead_id IS NOT NULL
  GROUP BY
    lead_sales_activities.lead_id
),
lead_funnel_base AS (
  SELECT
    leads.lead_id AS lead_id,
    COALESCE(leads.is_deleted, FALSE) AS is_lead_deleted,
    leads.created_date AS lead_created_datestamp,
    leads.country AS lead_country,
    leads.industry AS lead_industry,
    leads.owner_id AS lead_owner_id,
    leads.owner_name AS lead_owner_name,
    leads.status AS lead_status,
    leads.rating AS lead_rating,
    leads.is_converted AS is_lead_converted,
    DATE_TRUNC(DATE(leads.created_date), MONTH) AS lead_created_date,
    leads.month_of_created_date AS lead_created_month,
    leads.quarter_of_created_date AS lead_created_quarter,
    leads.year_of_created_date AS lead_created_year,
    IFNULL(leads.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')) AS source_last_updated_at
  FROM
    ${ctx.ref(moduleConfig.sources.sfdcLeads.datasetId, "leads")} AS leads
),
active_cohorts AS (
  SELECT
    TO_HEX(
      SHA256(
        TO_JSON_STRING(
          STRUCT(
            'Opportunity' AS source_list,
            opportunity_pipeline_base.account_billing_country AS country,
            opportunity_pipeline_base.account_industry AS industry,
            opportunity_pipeline_base.opportunity_owner_id AS opportunity_owner_id,
            CAST(NULL AS STRING) AS lead_owner_id,
            opportunity_pipeline_base.opportunity_created_date AS created_date,
            opportunity_pipeline_base.opportunity_created_month AS created_month,
            opportunity_pipeline_base.opportunity_created_quarter AS created_quarter,
            opportunity_pipeline_base.opportunity_created_year AS created_year
          )
        )
      )
    ) AS overview_id,
    'Opportunity' AS source_list,
    opportunity_pipeline_base.account_billing_country AS country,
    opportunity_pipeline_base.account_industry AS industry,
    ANY_VALUE(opportunity_pipeline_base.opportunity_owner_name) AS owner_name,
    opportunity_pipeline_base.opportunity_owner_id AS opportunity_owner_id,
    CAST(NULL AS STRING) AS lead_owner_id,
    opportunity_pipeline_base.opportunity_created_date AS created_date,
    opportunity_pipeline_base.opportunity_created_month AS created_month,
    opportunity_pipeline_base.opportunity_created_quarter AS created_quarter,
    opportunity_pipeline_base.opportunity_created_year AS created_year,
    COUNT(opportunity_pipeline_base.opportunity_id) AS num_of_opportunities,
    COUNTIF(
      COALESCE(opportunity_activity_metrics.completed_activity_count, 0) > 0
    ) AS num_of_opportunities_with_activities,
    COUNTIF(
      COALESCE(opportunity_activity_metrics.completed_activity_count, 0) = 0
    ) AS num_of_opportunities_without_activities,
    COUNTIF(
      NOT opportunity_pipeline_base.is_opportunity_closed
      AND COALESCE(opportunity_activity_metrics.completed_activity_count, 0) = 0
    ) AS num_of_open_opportunities_without_activities,
    SUM(COALESCE(opportunity_activity_metrics.completed_activity_count, 0)) AS num_of_opportunity_activities,
    SUM(
      IF(
        NOT opportunity_pipeline_base.is_opportunity_closed,
        COALESCE(opportunity_activity_metrics.completed_activity_count, 0),
        0
      )
    ) AS num_of_activities_on_open_opportunities,
    COUNTIF(
      NOT opportunity_pipeline_base.is_opportunity_closed
    ) AS num_of_open_opportunities,
    SUM(
      IF(
        opportunity_pipeline_base.is_opportunity_closed
        AND opportunity_pipeline_base.is_opportunity_won,
        COALESCE(opportunity_activity_metrics.completed_activity_count, 0),
        0
      )
    ) AS num_of_activities_on_won_opportunities,
    COUNTIF(
      opportunity_pipeline_base.is_opportunity_closed
      AND opportunity_pipeline_base.is_opportunity_won
    ) AS num_of_won_opportunities,
    SUM(
      IF(
        opportunity_pipeline_base.is_opportunity_closed
        AND NOT opportunity_pipeline_base.is_opportunity_won,
        COALESCE(opportunity_activity_metrics.completed_activity_count, 0),
        0
      )
    ) AS num_of_activities_on_lost_opportunities,
    COUNTIF(
      opportunity_pipeline_base.is_opportunity_closed
      AND NOT opportunity_pipeline_base.is_opportunity_won
    ) AS num_of_lost_opportunities,
    ROUND(
      SAFE_DIVIDE(
        COUNTIF(
          opportunity_pipeline_base.is_opportunity_closed
          AND opportunity_pipeline_base.is_opportunity_won
        ),
        NULLIF(COUNTIF(opportunity_pipeline_base.is_opportunity_closed), 0)
      ) * 100,
      2
    ) AS opportunity_win_rate_percentage,
    ROUND(
      SAFE_DIVIDE(
        COUNTIF(COALESCE(opportunity_activity_metrics.completed_activity_count, 0) > 0),
        NULLIF(COUNT(opportunity_pipeline_base.opportunity_id), 0)
      ) * 100,
      2
    ) AS opportunity_activity_coverage_percentage,
    ROUND(
      SAFE_DIVIDE(
        SUM(COALESCE(opportunity_activity_metrics.completed_activity_count, 0)),
        NULLIF(COUNT(opportunity_pipeline_base.opportunity_id), 0)
      ),
      2
    ) AS avg_activities_per_opportunity,
    ROUND(
      SAFE_DIVIDE(
        SUM(
          IF(
            opportunity_pipeline_base.is_opportunity_closed
            AND opportunity_pipeline_base.is_opportunity_won,
            COALESCE(opportunity_activity_metrics.completed_activity_count, 0),
            0
          )
        ),
        NULLIF(
          COUNTIF(
            opportunity_pipeline_base.is_opportunity_closed
            AND opportunity_pipeline_base.is_opportunity_won
          ),
          0
        )
      ),
      2
    ) AS avg_activities_per_won_opportunity,
    ROUND(
      SAFE_DIVIDE(
        SUM(
          IF(
            opportunity_pipeline_base.is_opportunity_closed
            AND opportunity_pipeline_base.is_opportunity_won,
            opportunity_pipeline_base.amount_corporate_currency,
            0
          )
        ),
        NULLIF(SUM(COALESCE(opportunity_activity_metrics.completed_activity_count, 0)), 0)
      ),
      2
    ) AS won_revenue_per_completed_activity,
    COUNTIF(
      NOT opportunity_pipeline_base.is_opportunity_closed
      AND COALESCE(
        DATE_DIFF(CURRENT_DATE(), opportunity_pipeline_base.opportunity_last_activity_date, DAY),
        DATE_DIFF(CURRENT_DATE(), DATE(opportunity_pipeline_base.opportunity_created_datestamp), DAY)
      ) > ${neglectedOpportunityDaysThreshold}
    ) AS num_of_neglected_opportunities,
    COUNTIF(
      NOT opportunity_pipeline_base.is_opportunity_closed
      AND DATE_DIFF(CURRENT_DATE(), opportunity_pipeline_base.opportunity_close_date, DAY) > 0
    ) AS num_of_overdue_opportunities,
    COUNTIF(
      COALESCE(opportunity_pipeline_base.has_overdue_task, FALSE)
      OR COALESCE(opportunity_activity_metrics.overdue_activity_count, 0) > 0
    ) AS num_of_opportunities_with_overdue_tasks,
    COUNTIF(
      NOT opportunity_pipeline_base.is_opportunity_closed
      AND opportunity_pipeline_base.distinct_contact_count <= ${singleThreadedContactThreshold}
    ) AS num_of_single_threaded_open_opportunities,
    COUNTIF(
      NOT opportunity_pipeline_base.is_opportunity_closed
      AND NOT opportunity_pipeline_base.has_decision_maker_contact
    ) AS num_of_open_opportunities_missing_decision_maker,
    SUM(opportunity_pipeline_base.contact_role_count) AS total_opportunity_contact_role_count,
    AVG(opportunity_pipeline_base.contact_role_count) AS avg_contact_roles_per_opportunity,
    SUM(COALESCE(opportunity_activity_metrics.buying_committee_activity_count, 0)) AS num_of_buying_committee_activities,
    SUM(COALESCE(opportunity_activity_metrics.owner_performed_activity_count, 0)) AS num_of_owner_performed_opportunity_activities,
    SUM(COALESCE(opportunity_activity_metrics.open_activity_count, 0)) AS num_of_open_opportunity_activities,
    SUM(COALESCE(opportunity_activity_metrics.overdue_activity_count, 0)) AS num_of_overdue_opportunity_activities,
    SUM(COALESCE(opportunity_activity_metrics.high_priority_activity_count, 0)) AS num_of_high_priority_opportunity_activities,
    SUM(COALESCE(opportunity_activity_metrics.completed_event_count, 0)) AS num_of_opportunity_events,
    SUM(COALESCE(opportunity_activity_metrics.completed_task_count, 0)) AS num_of_opportunity_tasks,
    SUM(COALESCE(opportunity_activity_metrics.completed_call_count, 0)) AS num_of_opportunity_calls,
    SUM(COALESCE(opportunity_activity_metrics.completed_email_count, 0)) AS num_of_opportunity_emails,
    SUM(COALESCE(opportunity_activity_metrics.total_event_duration_minutes, 0)) AS total_opportunity_event_duration_minutes,
    SUM(COALESCE(opportunity_activity_metrics.total_call_duration_seconds, 0)) AS total_opportunity_call_duration_seconds,
    SUM(COALESCE(opportunity_activity_metrics.total_task_days_to_complete, 0)) AS total_opportunity_task_days_to_complete,
    SAFE_DIVIDE(
      SUM(COALESCE(opportunity_activity_metrics.total_task_days_to_complete, 0)),
      NULLIF(SUM(COALESCE(opportunity_activity_metrics.completed_with_days_count, 0)), 0)
    ) AS avg_opportunity_task_days_to_complete,
    SUM(opportunity_pipeline_base.amount_corporate_currency) AS total_opportunities_value,
    SUM(
      IF(
        NOT opportunity_pipeline_base.is_opportunity_closed,
        opportunity_pipeline_base.amount_corporate_currency,
        0
      )
    ) AS total_open_opportunities_value,
    SUM(
      IF(
        opportunity_pipeline_base.is_opportunity_closed
        AND opportunity_pipeline_base.is_opportunity_won,
        opportunity_pipeline_base.amount_corporate_currency,
        0
      )
    ) AS total_won_opportunities_value,
    SUM(
      IF(
        opportunity_pipeline_base.is_opportunity_closed
        AND NOT opportunity_pipeline_base.is_opportunity_won,
        opportunity_pipeline_base.amount_corporate_currency,
        0
      )
    ) AS total_lost_opportunities_value,
    SUM(
      IF(
        NOT opportunity_pipeline_base.is_opportunity_closed
        AND COALESCE(
          DATE_DIFF(CURRENT_DATE(), opportunity_pipeline_base.opportunity_last_activity_date, DAY),
          DATE_DIFF(CURRENT_DATE(), DATE(opportunity_pipeline_base.opportunity_created_datestamp), DAY)
        ) > ${neglectedOpportunityDaysThreshold},
        opportunity_pipeline_base.amount_corporate_currency,
        0
      )
    ) AS total_neglected_open_opportunities_value,
    SUM(
      IF(
        NOT opportunity_pipeline_base.is_opportunity_closed
        AND DATE_DIFF(CURRENT_DATE(), opportunity_pipeline_base.opportunity_close_date, DAY) > 0,
        opportunity_pipeline_base.amount_corporate_currency,
        0
      )
    ) AS total_overdue_open_opportunities_value,
    SUM(
      IF(
        NOT opportunity_pipeline_base.is_opportunity_closed
        AND COALESCE(opportunity_activity_metrics.completed_activity_count, 0) = 0,
        opportunity_pipeline_base.amount_corporate_currency,
        0
      )
    ) AS total_unworked_open_opportunities_value,
    SUM(
      IF(
        NOT opportunity_pipeline_base.is_opportunity_closed
        AND opportunity_pipeline_base.distinct_contact_count <= ${singleThreadedContactThreshold},
        opportunity_pipeline_base.amount_corporate_currency,
        0
      )
    ) AS total_single_threaded_open_opportunities_value,
    SUM(
      IF(
        NOT opportunity_pipeline_base.is_opportunity_closed
        AND NOT opportunity_pipeline_base.has_decision_maker_contact,
        opportunity_pipeline_base.amount_corporate_currency,
        0
      )
    ) AS total_open_opportunities_missing_decision_maker_value,
    CAST(NULL AS INT64) AS num_of_lead_activities,
    CAST(NULL AS INT64) AS num_of_leads,
    CAST(NULL AS INT64) AS num_of_leads_with_activities,
    CAST(NULL AS INT64) AS num_of_unworked_leads,
    CAST(NULL AS INT64) AS num_of_hot_leads,
    CAST(NULL AS INT64) AS num_of_unworked_hot_leads,
    CAST(NULL AS INT64) AS num_of_converted_leads,
    CAST(NULL AS INT64) AS num_of_activities_for_converted_leads,
    CAST(NULL AS INT64) AS num_of_unqualified_leads,
    CAST(NULL AS INT64) AS num_of_activities_for_unqualified_leads,
    CAST(NULL AS FLOAT64) AS lead_conversion_rate_percentage,
    CAST(NULL AS FLOAT64) AS lead_activity_coverage_percentage,
    CAST(NULL AS FLOAT64) AS avg_activities_per_lead,
    CAST(NULL AS FLOAT64) AS avg_activities_per_converted_lead,
    CAST(NULL AS INT64) AS num_of_open_lead_activities,
    CAST(NULL AS INT64) AS num_of_overdue_lead_activities,
    CAST(NULL AS INT64) AS num_of_high_priority_lead_activities,
    CAST(NULL AS INT64) AS num_of_lead_events,
    CAST(NULL AS INT64) AS num_of_lead_tasks,
    CAST(NULL AS INT64) AS num_of_lead_calls,
    CAST(NULL AS INT64) AS num_of_lead_emails,
    CAST(NULL AS INT64) AS total_lead_event_duration_minutes,
    CAST(NULL AS INT64) AS total_lead_call_duration_seconds,
    CAST(NULL AS INT64) AS total_lead_task_days_to_complete,
    CAST(NULL AS FLOAT64) AS avg_lead_task_days_to_complete,
    CAST(NULL AS INT64) AS total_lead_response_days,
    CAST(NULL AS FLOAT64) AS avg_lead_response_days,
    GREATEST(
      IFNULL(MAX(opportunity_pipeline_base.source_last_updated_at), TIMESTAMP('1900-01-01 00:00:00+00')),
      IFNULL(MAX(opportunity_activity_metrics.source_last_updated_at), TIMESTAMP('1900-01-01 00:00:00+00'))
    ) AS source_last_updated_at
  FROM
    opportunity_pipeline_base AS opportunity_pipeline_base
  LEFT JOIN
    opportunity_activity_metrics AS opportunity_activity_metrics
    ON opportunity_pipeline_base.opportunity_id = opportunity_activity_metrics.opportunity_id
  WHERE
    NOT opportunity_pipeline_base.is_opportunity_deleted
  GROUP BY
    overview_id,
    opportunity_pipeline_base.account_billing_country,
    opportunity_pipeline_base.account_industry,
    opportunity_pipeline_base.opportunity_owner_id,
    opportunity_pipeline_base.opportunity_created_date,
    opportunity_pipeline_base.opportunity_created_month,
    opportunity_pipeline_base.opportunity_created_quarter,
    opportunity_pipeline_base.opportunity_created_year
  UNION ALL
  SELECT
    TO_HEX(
      SHA256(
        TO_JSON_STRING(
          STRUCT(
            'Lead' AS source_list,
            lead_funnel_base.lead_country AS country,
            lead_funnel_base.lead_industry AS industry,
            CAST(NULL AS STRING) AS opportunity_owner_id,
            lead_funnel_base.lead_owner_id AS lead_owner_id,
            lead_funnel_base.lead_created_date AS created_date,
            lead_funnel_base.lead_created_month AS created_month,
            lead_funnel_base.lead_created_quarter AS created_quarter,
            lead_funnel_base.lead_created_year AS created_year
          )
        )
      )
    ) AS overview_id,
    'Lead' AS source_list,
    lead_funnel_base.lead_country AS country,
    lead_funnel_base.lead_industry AS industry,
    ANY_VALUE(lead_funnel_base.lead_owner_name) AS owner_name,
    CAST(NULL AS STRING) AS opportunity_owner_id,
    lead_funnel_base.lead_owner_id AS lead_owner_id,
    lead_funnel_base.lead_created_date AS created_date,
    lead_funnel_base.lead_created_month AS created_month,
    lead_funnel_base.lead_created_quarter AS created_quarter,
    lead_funnel_base.lead_created_year AS created_year,
    CAST(NULL AS INT64) AS num_of_opportunities,
    CAST(NULL AS INT64) AS num_of_opportunities_with_activities,
    CAST(NULL AS INT64) AS num_of_opportunities_without_activities,
    CAST(NULL AS INT64) AS num_of_open_opportunities_without_activities,
    CAST(NULL AS INT64) AS num_of_opportunity_activities,
    CAST(NULL AS INT64) AS num_of_activities_on_open_opportunities,
    CAST(NULL AS INT64) AS num_of_open_opportunities,
    CAST(NULL AS INT64) AS num_of_activities_on_won_opportunities,
    CAST(NULL AS INT64) AS num_of_won_opportunities,
    CAST(NULL AS INT64) AS num_of_activities_on_lost_opportunities,
    CAST(NULL AS INT64) AS num_of_lost_opportunities,
    CAST(NULL AS FLOAT64) AS opportunity_win_rate_percentage,
    CAST(NULL AS FLOAT64) AS opportunity_activity_coverage_percentage,
    CAST(NULL AS FLOAT64) AS avg_activities_per_opportunity,
    CAST(NULL AS FLOAT64) AS avg_activities_per_won_opportunity,
    CAST(NULL AS NUMERIC) AS won_revenue_per_completed_activity,
    CAST(NULL AS INT64) AS num_of_neglected_opportunities,
    CAST(NULL AS INT64) AS num_of_overdue_opportunities,
    CAST(NULL AS INT64) AS num_of_opportunities_with_overdue_tasks,
    CAST(NULL AS INT64) AS num_of_single_threaded_open_opportunities,
    CAST(NULL AS INT64) AS num_of_open_opportunities_missing_decision_maker,
    CAST(NULL AS INT64) AS total_opportunity_contact_role_count,
    CAST(NULL AS FLOAT64) AS avg_contact_roles_per_opportunity,
    CAST(NULL AS INT64) AS num_of_buying_committee_activities,
    CAST(NULL AS INT64) AS num_of_owner_performed_opportunity_activities,
    CAST(NULL AS INT64) AS num_of_open_opportunity_activities,
    CAST(NULL AS INT64) AS num_of_overdue_opportunity_activities,
    CAST(NULL AS INT64) AS num_of_high_priority_opportunity_activities,
    CAST(NULL AS INT64) AS num_of_opportunity_events,
    CAST(NULL AS INT64) AS num_of_opportunity_tasks,
    CAST(NULL AS INT64) AS num_of_opportunity_calls,
    CAST(NULL AS INT64) AS num_of_opportunity_emails,
    CAST(NULL AS INT64) AS total_opportunity_event_duration_minutes,
    CAST(NULL AS INT64) AS total_opportunity_call_duration_seconds,
    CAST(NULL AS INT64) AS total_opportunity_task_days_to_complete,
    CAST(NULL AS FLOAT64) AS avg_opportunity_task_days_to_complete,
    CAST(NULL AS NUMERIC) AS total_opportunities_value,
    CAST(NULL AS NUMERIC) AS total_open_opportunities_value,
    CAST(NULL AS NUMERIC) AS total_won_opportunities_value,
    CAST(NULL AS NUMERIC) AS total_lost_opportunities_value,
    CAST(NULL AS NUMERIC) AS total_neglected_open_opportunities_value,
    CAST(NULL AS NUMERIC) AS total_overdue_open_opportunities_value,
    CAST(NULL AS NUMERIC) AS total_unworked_open_opportunities_value,
    CAST(NULL AS NUMERIC) AS total_single_threaded_open_opportunities_value,
    CAST(NULL AS NUMERIC) AS total_open_opportunities_missing_decision_maker_value,
    SUM(COALESCE(lead_activity_metrics.completed_activity_count, 0)) AS num_of_lead_activities,
    COUNT(lead_funnel_base.lead_id) AS num_of_leads,
    COUNTIF(
      COALESCE(lead_activity_metrics.completed_activity_count, 0) > 0
    ) AS num_of_leads_with_activities,
    COUNTIF(
      COALESCE(lead_activity_metrics.completed_activity_count, 0) = 0
    ) AS num_of_unworked_leads,
    COUNTIF(
      UPPER(COALESCE(lead_funnel_base.lead_rating, '')) IN (${sql_helper.formatFilterArray(hotLeadRatings)})
    ) AS num_of_hot_leads,
    COUNTIF(
      UPPER(COALESCE(lead_funnel_base.lead_rating, '')) IN (${sql_helper.formatFilterArray(hotLeadRatings)})
      AND NOT COALESCE(lead_funnel_base.is_lead_converted, FALSE)
      AND COALESCE(lead_activity_metrics.completed_activity_count, 0) = 0
    ) AS num_of_unworked_hot_leads,
    COUNTIF(
      lead_funnel_base.is_lead_converted
    ) AS num_of_converted_leads,
    SUM(
      IF(
        lead_funnel_base.is_lead_converted,
        COALESCE(lead_activity_metrics.completed_activity_count, 0),
        0
      )
    ) AS num_of_activities_for_converted_leads,
    COUNTIF(
      UPPER(COALESCE(lead_funnel_base.lead_status, '')) IN (${sql_helper.formatFilterArray(unqualifiedLeadStatuses)})
    ) AS num_of_unqualified_leads,
    SUM(
      IF(
        UPPER(COALESCE(lead_funnel_base.lead_status, '')) IN (${sql_helper.formatFilterArray(unqualifiedLeadStatuses)}),
        COALESCE(lead_activity_metrics.completed_activity_count, 0),
        0
      )
    ) AS num_of_activities_for_unqualified_leads,
    ROUND(
      SAFE_DIVIDE(
        COUNTIF(lead_funnel_base.is_lead_converted),
        NULLIF(COUNT(lead_funnel_base.lead_id), 0)
      ) * 100,
      2
    ) AS lead_conversion_rate_percentage,
    ROUND(
      SAFE_DIVIDE(
        COUNTIF(COALESCE(lead_activity_metrics.completed_activity_count, 0) > 0),
        NULLIF(COUNT(lead_funnel_base.lead_id), 0)
      ) * 100,
      2
    ) AS lead_activity_coverage_percentage,
    ROUND(
      SAFE_DIVIDE(
        SUM(COALESCE(lead_activity_metrics.completed_activity_count, 0)),
        NULLIF(COUNT(lead_funnel_base.lead_id), 0)
      ),
      2
    ) AS avg_activities_per_lead,
    ROUND(
      SAFE_DIVIDE(
        SUM(
          IF(
            lead_funnel_base.is_lead_converted,
            COALESCE(lead_activity_metrics.completed_activity_count, 0),
            0
          )
        ),
        NULLIF(COUNTIF(lead_funnel_base.is_lead_converted), 0)
      ),
      2
    ) AS avg_activities_per_converted_lead,
    SUM(COALESCE(lead_activity_metrics.open_activity_count, 0)) AS num_of_open_lead_activities,
    SUM(COALESCE(lead_activity_metrics.overdue_activity_count, 0)) AS num_of_overdue_lead_activities,
    SUM(COALESCE(lead_activity_metrics.high_priority_activity_count, 0)) AS num_of_high_priority_lead_activities,
    SUM(COALESCE(lead_activity_metrics.completed_event_count, 0)) AS num_of_lead_events,
    SUM(COALESCE(lead_activity_metrics.completed_task_count, 0)) AS num_of_lead_tasks,
    SUM(COALESCE(lead_activity_metrics.completed_call_count, 0)) AS num_of_lead_calls,
    SUM(COALESCE(lead_activity_metrics.completed_email_count, 0)) AS num_of_lead_emails,
    SUM(COALESCE(lead_activity_metrics.total_event_duration_minutes, 0)) AS total_lead_event_duration_minutes,
    SUM(COALESCE(lead_activity_metrics.total_call_duration_seconds, 0)) AS total_lead_call_duration_seconds,
    SUM(COALESCE(lead_activity_metrics.total_task_days_to_complete, 0)) AS total_lead_task_days_to_complete,
    SAFE_DIVIDE(
      SUM(COALESCE(lead_activity_metrics.total_task_days_to_complete, 0)),
      NULLIF(SUM(COALESCE(lead_activity_metrics.completed_with_days_count, 0)), 0)
    ) AS avg_lead_task_days_to_complete,
    SUM(COALESCE(lead_activity_metrics.first_lead_response_days, 0)) AS total_lead_response_days,
    AVG(lead_activity_metrics.first_lead_response_days) AS avg_lead_response_days,
    GREATEST(
      IFNULL(MAX(lead_funnel_base.source_last_updated_at), TIMESTAMP('1900-01-01 00:00:00+00')),
      IFNULL(MAX(lead_activity_metrics.source_last_updated_at), TIMESTAMP('1900-01-01 00:00:00+00'))
    ) AS source_last_updated_at
  FROM
    lead_funnel_base AS lead_funnel_base
  LEFT JOIN
    lead_activity_metrics AS lead_activity_metrics
    ON lead_funnel_base.lead_id = lead_activity_metrics.lead_id
  WHERE
    NOT lead_funnel_base.is_lead_deleted
  GROUP BY
    overview_id,
    lead_funnel_base.lead_country,
    lead_funnel_base.lead_industry,
    lead_funnel_base.lead_owner_id,
    lead_funnel_base.lead_created_date,
    lead_funnel_base.lead_created_month,
    lead_funnel_base.lead_created_quarter,
    lead_funnel_base.lead_created_year
)
SELECT
  active_cohorts.overview_id AS overview_id,
  active_cohorts.source_list AS source_list,
  active_cohorts.country AS country,
  active_cohorts.industry AS industry,
  active_cohorts.owner_name AS owner_name,
  active_cohorts.opportunity_owner_id AS opportunity_owner_id,
  active_cohorts.lead_owner_id AS lead_owner_id,
  active_cohorts.created_date AS created_date,
  active_cohorts.created_month AS created_month,
  active_cohorts.created_quarter AS created_quarter,
  active_cohorts.created_year AS created_year,
  active_cohorts.num_of_opportunities AS num_of_opportunities,
  active_cohorts.num_of_opportunities_with_activities AS num_of_opportunities_with_activities,
  active_cohorts.num_of_opportunities_without_activities AS num_of_opportunities_without_activities,
  active_cohorts.num_of_open_opportunities_without_activities AS num_of_open_opportunities_without_activities,
  active_cohorts.num_of_opportunity_activities AS num_of_opportunity_activities,
  active_cohorts.num_of_activities_on_open_opportunities AS num_of_activities_on_open_opportunities,
  active_cohorts.num_of_open_opportunities AS num_of_open_opportunities,
  active_cohorts.num_of_activities_on_won_opportunities AS num_of_activities_on_won_opportunities,
  active_cohorts.num_of_won_opportunities AS num_of_won_opportunities,
  active_cohorts.num_of_activities_on_lost_opportunities AS num_of_activities_on_lost_opportunities,
  active_cohorts.num_of_lost_opportunities AS num_of_lost_opportunities,
  active_cohorts.opportunity_win_rate_percentage AS opportunity_win_rate_percentage,
  active_cohorts.opportunity_activity_coverage_percentage AS opportunity_activity_coverage_percentage,
  active_cohorts.avg_activities_per_opportunity AS avg_activities_per_opportunity,
  active_cohorts.avg_activities_per_won_opportunity AS avg_activities_per_won_opportunity,
  active_cohorts.won_revenue_per_completed_activity AS won_revenue_per_completed_activity,
  active_cohorts.num_of_neglected_opportunities AS num_of_neglected_opportunities,
  active_cohorts.num_of_overdue_opportunities AS num_of_overdue_opportunities,
  active_cohorts.num_of_opportunities_with_overdue_tasks AS num_of_opportunities_with_overdue_tasks,
  active_cohorts.num_of_single_threaded_open_opportunities AS num_of_single_threaded_open_opportunities,
  active_cohorts.num_of_open_opportunities_missing_decision_maker AS num_of_open_opportunities_missing_decision_maker,
  active_cohorts.total_opportunity_contact_role_count AS total_opportunity_contact_role_count,
  active_cohorts.avg_contact_roles_per_opportunity AS avg_contact_roles_per_opportunity,
  active_cohorts.num_of_buying_committee_activities AS num_of_buying_committee_activities,
  active_cohorts.num_of_owner_performed_opportunity_activities AS num_of_owner_performed_opportunity_activities,
  active_cohorts.num_of_open_opportunity_activities AS num_of_open_opportunity_activities,
  active_cohorts.num_of_overdue_opportunity_activities AS num_of_overdue_opportunity_activities,
  active_cohorts.num_of_high_priority_opportunity_activities AS num_of_high_priority_opportunity_activities,
  active_cohorts.num_of_opportunity_events AS num_of_opportunity_events,
  active_cohorts.num_of_opportunity_tasks AS num_of_opportunity_tasks,
  active_cohorts.num_of_opportunity_calls AS num_of_opportunity_calls,
  active_cohorts.num_of_opportunity_emails AS num_of_opportunity_emails,
  active_cohorts.total_opportunity_event_duration_minutes AS total_opportunity_event_duration_minutes,
  active_cohorts.total_opportunity_call_duration_seconds AS total_opportunity_call_duration_seconds,
  active_cohorts.total_opportunity_task_days_to_complete AS total_opportunity_task_days_to_complete,
  active_cohorts.avg_opportunity_task_days_to_complete AS avg_opportunity_task_days_to_complete,
  active_cohorts.total_opportunities_value AS total_opportunities_value,
  active_cohorts.total_open_opportunities_value AS total_open_opportunities_value,
  active_cohorts.total_won_opportunities_value AS total_won_opportunities_value,
  active_cohorts.total_lost_opportunities_value AS total_lost_opportunities_value,
  active_cohorts.total_neglected_open_opportunities_value AS total_neglected_open_opportunities_value,
  active_cohorts.total_overdue_open_opportunities_value AS total_overdue_open_opportunities_value,
  active_cohorts.total_unworked_open_opportunities_value AS total_unworked_open_opportunities_value,
  active_cohorts.total_single_threaded_open_opportunities_value AS total_single_threaded_open_opportunities_value,
  active_cohorts.total_open_opportunities_missing_decision_maker_value AS total_open_opportunities_missing_decision_maker_value,
  active_cohorts.num_of_lead_activities AS num_of_lead_activities,
  active_cohorts.num_of_leads AS num_of_leads,
  active_cohorts.num_of_leads_with_activities AS num_of_leads_with_activities,
  active_cohorts.num_of_unworked_leads AS num_of_unworked_leads,
  active_cohorts.num_of_hot_leads AS num_of_hot_leads,
  active_cohorts.num_of_unworked_hot_leads AS num_of_unworked_hot_leads,
  active_cohorts.num_of_converted_leads AS num_of_converted_leads,
  active_cohorts.num_of_activities_for_converted_leads AS num_of_activities_for_converted_leads,
  active_cohorts.num_of_unqualified_leads AS num_of_unqualified_leads,
  active_cohorts.num_of_activities_for_unqualified_leads AS num_of_activities_for_unqualified_leads,
  active_cohorts.lead_conversion_rate_percentage AS lead_conversion_rate_percentage,
  active_cohorts.lead_activity_coverage_percentage AS lead_activity_coverage_percentage,
  active_cohorts.avg_activities_per_lead AS avg_activities_per_lead,
  active_cohorts.avg_activities_per_converted_lead AS avg_activities_per_converted_lead,
  active_cohorts.num_of_open_lead_activities AS num_of_open_lead_activities,
  active_cohorts.num_of_overdue_lead_activities AS num_of_overdue_lead_activities,
  active_cohorts.num_of_high_priority_lead_activities AS num_of_high_priority_lead_activities,
  active_cohorts.num_of_lead_events AS num_of_lead_events,
  active_cohorts.num_of_lead_tasks AS num_of_lead_tasks,
  active_cohorts.num_of_lead_calls AS num_of_lead_calls,
  active_cohorts.num_of_lead_emails AS num_of_lead_emails,
  active_cohorts.total_lead_event_duration_minutes AS total_lead_event_duration_minutes,
  active_cohorts.total_lead_call_duration_seconds AS total_lead_call_duration_seconds,
  active_cohorts.total_lead_task_days_to_complete AS total_lead_task_days_to_complete,
  active_cohorts.avg_lead_task_days_to_complete AS avg_lead_task_days_to_complete,
  active_cohorts.total_lead_response_days AS total_lead_response_days,
  active_cohorts.avg_lead_response_days AS avg_lead_response_days,
  active_cohorts.source_last_updated_at AS source_last_updated_at,
  CURRENT_TIMESTAMP() AS bq_loaded_at
FROM
  active_cohorts AS active_cohorts
`
);

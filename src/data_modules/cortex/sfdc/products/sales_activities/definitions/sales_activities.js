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

const DEFAULT_DECISION_MAKER_ROLES = [
  "DECISION MAKER",
  "ECONOMIC BUYER",
  "EXECUTIVE SPONSOR",
  "ECONOMIC DECISION MAKER"
];
const DEFAULT_CALL_ACTIVITY_SUBTYPES = ["call"];
const DEFAULT_EMAIL_ACTIVITY_SUBTYPES = ["email", "listemail"];
const DEFAULT_COMPLETED_ACTIVITY_STATUSES = ["COMPLETED"];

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
const configuredCallActivitySubtypes =
  Array.isArray(filters.call_activity_subtypes) &&
  filters.call_activity_subtypes.length > 0
    ? filters.call_activity_subtypes
    : DEFAULT_CALL_ACTIVITY_SUBTYPES;
const callActivitySubtypes = configuredCallActivitySubtypes.map((subtype) =>
  String(subtype).toLowerCase()
);
const configuredEmailActivitySubtypes =
  Array.isArray(filters.email_activity_subtypes) &&
  filters.email_activity_subtypes.length > 0
    ? filters.email_activity_subtypes
    : DEFAULT_EMAIL_ACTIVITY_SUBTYPES;
const emailActivitySubtypes = configuredEmailActivitySubtypes.map((subtype) =>
  String(subtype).toLowerCase()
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

const buildConvertedLeadJoinPredicate = (
  leadAlias,
  oppCreatedNullExpr,
  oppCreatedCmpExpr,
  indent = "  "
) => {
  const p = indent;
  return [
    `${p}ON activities.lead_id IS NULL`,
    `${p}AND activities.contact_id = ${leadAlias}.converted_contact_id`,
    `${p}AND (`,
    `${p}  activities.what_id IS NULL`,
    `${p}  OR activities.what_id = ${leadAlias}.converted_account_id`,
    `${p}  OR (`,
    `${p}    activities.what_id = ${leadAlias}.converted_opportunity_id`,
    `${p}    AND (`,
    `${p}      ${oppCreatedNullExpr} IS NULL`,
    `${p}      OR activities.activity_created_datestamp < ${oppCreatedCmpExpr}`,
    `${p}    )`,
    `${p}  )`,
    `${p})`,
    `${p}AND (`,
    `${p}  (`,
    `${p}    activities.activity_created_datestamp IS NOT NULL`,
    `${p}    AND activities.activity_date IS NOT NULL`,
    `${p}    AND (`,
    `${p}      ${leadAlias}.lead_created_datestamp IS NULL`,
    `${p}      OR (`,
    `${p}        ${leadAlias}.converted_date IS NOT NULL`,
    `${p}        AND ${leadAlias}.converted_date < DATE_SUB(DATE(${leadAlias}.lead_created_datestamp), INTERVAL 1 DAY)`,
    `${p}      )`,
    `${p}      OR activities.activity_created_datestamp >= ${leadAlias}.lead_created_datestamp`,
    `${p}    )`,
    `${p}    AND (`,
    `${p}      ${leadAlias}.converted_date IS NULL`,
    `${p}      OR DATE(activities.activity_created_datestamp) <= DATE_ADD(${leadAlias}.converted_date, INTERVAL 1 DAY)`,
    `${p}    )`,
    `${p}    AND (`,
    `${p}      ${leadAlias}.converted_date IS NULL`,
    `${p}      OR activities.activity_date <= ${leadAlias}.converted_date`,
    `${p}    )`,
    `${p}    AND (`,
    `${p}      ${leadAlias}.prev_converted_date IS NULL`,
    `${p}      OR activities.activity_date > ${leadAlias}.prev_converted_date`,
    `${p}    )`,
    `${p}  )`,
    `${p}  OR (`,
    `${p}    activities.activity_created_datestamp IS NOT NULL`,
    `${p}    AND activities.activity_date IS NULL`,
    `${p}    AND (`,
    `${p}      ${leadAlias}.lead_created_datestamp IS NULL`,
    `${p}      OR (`,
    `${p}        ${leadAlias}.converted_date IS NOT NULL`,
    `${p}        AND ${leadAlias}.converted_date < DATE_SUB(DATE(${leadAlias}.lead_created_datestamp), INTERVAL 1 DAY)`,
    `${p}      )`,
    `${p}      OR activities.activity_created_datestamp >= ${leadAlias}.lead_created_datestamp`,
    `${p}    )`,
    `${p}    AND (`,
    `${p}      ${leadAlias}.conversion_window_end_ts IS NULL`,
    `${p}      OR activities.activity_created_datestamp < ${leadAlias}.conversion_window_end_ts`,
    `${p}    )`,
    `${p}    AND (`,
    `${p}      ${leadAlias}.prev_conversion_window_end_ts IS NULL`,
    `${p}      OR activities.activity_created_datestamp >= ${leadAlias}.prev_conversion_window_end_ts`,
    `${p}    )`,
    `${p}  )`,
    `${p}  OR (`,
    `${p}    activities.activity_created_datestamp IS NULL`,
    `${p}    AND activities.activity_date IS NOT NULL`,
    `${p}    AND (`,
    `${p}      ${leadAlias}.lead_created_datestamp IS NULL`,
    `${p}      OR ${leadAlias}.converted_date IS NULL`,
    `${p}      OR ${leadAlias}.converted_date < DATE_SUB(DATE(${leadAlias}.lead_created_datestamp), INTERVAL 1 DAY)`,
    `${p}      OR activities.activity_date >= LEAST(DATE(${leadAlias}.lead_created_datestamp), ${leadAlias}.converted_date)`,
    `${p}    )`,
    `${p}    AND (`,
    `${p}      ${leadAlias}.converted_date IS NULL`,
    `${p}      OR activities.activity_date <= ${leadAlias}.converted_date`,
    `${p}    )`,
    `${p}    AND (`,
    `${p}      ${leadAlias}.prev_converted_date IS NULL`,
    `${p}      OR activities.activity_date > ${leadAlias}.prev_converted_date`,
    `${p}    )`,
    `${p}  )`,
    `${p})`
  ].join("\n");
};

const publishConfig = publish_config.getPublishConfig(
  materializationType,
  tableConfig,
  moduleConfig,
  [
    "activity_id"
  ]
);

publisher.publish(moduleContext.moduleId + "_" + tableConfig.tableName, publishConfig).query(
  (ctx) => `
WITH activities AS (
  SELECT
    events.event_id AS activity_id,
    events.is_deleted AS is_deleted,
    'Event' AS activity_type,
    COALESCE(events.event_subtype, 'Event') AS activity_subtype,
    events.owner_id AS owner_id,
    events.owner_name AS activity_owner_name,
    events.owner_username AS activity_owner_username,
    'Normal' AS activity_priority,
    FALSE AS is_high_priority,
    events.activity_date AS activity_date,
    COALESCE(events.end_date, DATE(events.end_date_time), events.activity_date) AS activity_end_date,
    COALESCE(events.start_date_time, events.activity_date_time) AS activity_start_datestamp,
    events.end_date_time AS activity_end_datestamp,
    IF(
      (events.end_date_time IS NOT NULL AND events.end_date_time <= CURRENT_TIMESTAMP())
      OR COALESCE(events.end_date, DATE(events.end_date_time), events.activity_date) < CURRENT_DATE(),
      COALESCE(
        events.end_date_time,
        TIMESTAMP(COALESCE(events.end_date, events.activity_date))
      ),
      CAST(NULL AS TIMESTAMP)
    ) AS activity_completed_datestamp,
    events.created_date AS activity_created_datestamp,
    DATE(events.created_date) AS activity_created_date,
    EXTRACT(WEEK FROM events.created_date) AS activity_created_week,
    EXTRACT(MONTH FROM events.created_date) AS activity_created_month,
    EXTRACT(QUARTER FROM events.created_date) AS activity_created_quarter,
    EXTRACT(YEAR FROM events.created_date) AS activity_created_year,
    events.last_modified_date AS activity_last_modified_datestamp,
    events.account_id AS account_id,
    events.account_name AS account_name,
    events.subject AS activity_subject,
    events.description AS activity_description,
    CASE
      WHEN (events.end_date_time IS NOT NULL AND events.end_date_time <= CURRENT_TIMESTAMP())
        OR COALESCE(events.end_date, DATE(events.end_date_time), events.activity_date) < CURRENT_DATE()
        THEN 'Completed'
      WHEN COALESCE(events.start_date_time, events.activity_date_time) > CURRENT_TIMESTAMP()
        OR COALESCE(events.activity_date, DATE(events.start_date_time), DATE(events.activity_date_time)) > CURRENT_DATE()
        THEN 'Not Started'
      ELSE 'In Progress'
    END AS activity_status,
    CASE
      WHEN (events.end_date_time IS NOT NULL AND events.end_date_time <= CURRENT_TIMESTAMP())
        OR COALESCE(events.end_date, DATE(events.end_date_time), events.activity_date) < CURRENT_DATE()
        THEN TRUE
      ELSE FALSE
    END AS is_activity_closed,
    COALESCE(events.is_archived, FALSE) AS is_archived,
    events.duration_in_minutes AS duration_in_minutes,
    COALESCE(events.is_all_day_event, FALSE) AS is_all_day_event,
    events.location AS event_location,
    events.show_as AS event_show_as,
    COALESCE(events.is_group_event, FALSE) AS is_group_event,
    CAST(NULL AS STRING) AS call_type,
    CAST(NULL AS STRING) AS call_disposition,
    CAST(NULL AS INT64) AS call_duration_in_seconds,
    CAST(NULL AS STRING) AS call_object,
    COALESCE(events.is_recurrence, events.is_recurrence2, FALSE) AS is_recurrence,
    COALESCE(events.is_reminder_set, FALSE) AS is_reminder_set,
    events.who_id AS who_id,
    events.who_type AS who_type,
    events.contact_id AS contact_id,
    events.lead_id AS lead_id,
    events.what_id AS what_id,
    events.what_type AS what_type,
    events.opportunity_id AS opportunity_id,
    events.source_last_updated_at AS source_last_updated_at
  FROM
    ${ctx.ref(moduleConfig.sources.sfdcActivities.datasetId, "events")} AS events
  WHERE
    NOT COALESCE(events.is_child, FALSE)
  UNION ALL
  SELECT
    tasks.task_id AS activity_id,
    tasks.is_deleted AS is_deleted,
    'Task' AS activity_type,
    COALESCE(tasks.task_subtype, 'Task') AS activity_subtype,
    tasks.owner_id AS owner_id,
    tasks.owner_name AS activity_owner_name,
    tasks.owner_username AS activity_owner_username,
    tasks.priority AS activity_priority,
    COALESCE(tasks.is_high_priority, FALSE) AS is_high_priority,
    tasks.activity_date AS activity_date,
    tasks.activity_date AS activity_end_date,
    CAST(NULL AS TIMESTAMP) AS activity_start_datestamp,
    tasks.completed_date_time AS activity_end_datestamp,
    tasks.completed_date_time AS activity_completed_datestamp,
    tasks.created_date AS activity_created_datestamp,
    DATE(tasks.created_date) AS activity_created_date,
    EXTRACT(WEEK FROM tasks.created_date) AS activity_created_week,
    EXTRACT(MONTH FROM tasks.created_date) AS activity_created_month,
    EXTRACT(QUARTER FROM tasks.created_date) AS activity_created_quarter,
    EXTRACT(YEAR FROM tasks.created_date) AS activity_created_year,
    tasks.last_modified_date AS activity_last_modified_datestamp,
    tasks.account_id AS account_id,
    tasks.account_name AS account_name,
    tasks.subject AS activity_subject,
    tasks.description AS activity_description,
    tasks.status AS activity_status,
    COALESCE(tasks.is_closed, FALSE) AS is_activity_closed,
    COALESCE(tasks.is_archived, FALSE) AS is_archived,
    CAST(ROUND(SAFE_DIVIDE(tasks.call_duration_in_seconds, 60)) AS INT64) AS duration_in_minutes,
    FALSE AS is_all_day_event,
    CAST(NULL AS STRING) AS event_location,
    CAST(NULL AS STRING) AS event_show_as,
    FALSE AS is_group_event,
    tasks.call_type AS call_type,
    tasks.call_disposition AS call_disposition,
    tasks.call_duration_in_seconds AS call_duration_in_seconds,
    tasks.call_object AS call_object,
    COALESCE(tasks.is_recurrence, FALSE) AS is_recurrence,
    COALESCE(tasks.is_reminder_set, FALSE) AS is_reminder_set,
    tasks.who_id AS who_id,
    tasks.who_type AS who_type,
    tasks.contact_id AS contact_id,
    tasks.lead_id AS lead_id,
    tasks.what_id AS what_id,
    tasks.what_type AS what_type,
    tasks.opportunity_id AS opportunity_id,
    tasks.source_last_updated_at AS source_last_updated_at
  FROM
    ${ctx.ref(moduleConfig.sources.sfdcActivities.datasetId, "tasks")} AS tasks
),
dated_conversion_rates_dedup AS (
  SELECT
    raw_dcr.iso_code AS iso_code,
    raw_dcr.start_date AS start_date,
    ARRAY_AGG(
      raw_dcr.next_start_date
      ORDER BY
        raw_dcr.source_last_updated_at DESC,
        raw_dcr.dated_conversion_rate_id DESC
      LIMIT 1
    )[SAFE_OFFSET(0)] AS next_start_date,
    ARRAY_AGG(
      raw_dcr.conversion_rate
      ORDER BY
        raw_dcr.source_last_updated_at DESC,
        raw_dcr.dated_conversion_rate_id DESC
      LIMIT 1
    )[SAFE_OFFSET(0)] AS conversion_rate,
    MAX(raw_dcr.source_last_updated_at) AS source_last_updated_at
  FROM
    ${ctx.ref(moduleConfig.sources.sfdcCurrencyAndConversion.datasetId, "dated_conversion_rates")} AS raw_dcr
  WHERE
    raw_dcr.iso_code IS NOT NULL
    AND raw_dcr.start_date IS NOT NULL
  GROUP BY
    raw_dcr.iso_code,
    raw_dcr.start_date
),
dated_conversion_rates AS (
  SELECT
    dcr_dedup.iso_code AS iso_code,
    dcr_dedup.start_date AS start_date,
    LEAST(
      COALESCE(dcr_dedup.next_start_date, DATE('9999-12-31')),
      COALESCE(
        LEAD(dcr_dedup.start_date) OVER (
          PARTITION BY dcr_dedup.iso_code
          ORDER BY dcr_dedup.start_date ASC
        ),
        DATE('9999-12-31')
      )
    ) AS next_start_date,
    dcr_dedup.conversion_rate AS conversion_rate,
    dcr_dedup.source_last_updated_at AS source_last_updated_at
  FROM
    dated_conversion_rates_dedup AS dcr_dedup
),
currency_types AS (
  SELECT
    raw_ct.iso_code AS iso_code,
    ARRAY_AGG(
      raw_ct.conversion_rate
      ORDER BY
        COALESCE(raw_ct.is_active, FALSE) DESC,
        raw_ct.source_last_updated_at DESC,
        raw_ct.currency_type_id DESC
      LIMIT 1
    )[SAFE_OFFSET(0)] AS conversion_rate,
    MAX(raw_ct.source_last_updated_at) AS source_last_updated_at
  FROM
    ${ctx.ref(moduleConfig.sources.sfdcCurrencyAndConversion.datasetId, "currency_types")} AS raw_ct
  GROUP BY
    raw_ct.iso_code
),
converted_leads_dedup AS (
  SELECT
    raw_leads.converted_contact_id AS converted_contact_id,
    raw_leads.converted_date AS converted_date,
    ARRAY_AGG(
      raw_leads.lead_id
      ORDER BY
        raw_leads.source_last_updated_at DESC,
        raw_leads.lead_id DESC
      LIMIT 1
    )[SAFE_OFFSET(0)] AS lead_id,
    ARRAY_AGG(
      raw_leads.converted_account_id
      ORDER BY
        raw_leads.source_last_updated_at DESC,
        raw_leads.lead_id DESC
      LIMIT 1
    )[SAFE_OFFSET(0)] AS converted_account_id,
    ARRAY_AGG(
      raw_leads.converted_opportunity_id
      ORDER BY
        raw_leads.source_last_updated_at DESC,
        raw_leads.lead_id DESC
      LIMIT 1
    )[SAFE_OFFSET(0)] AS converted_opportunity_id,
    ARRAY_AGG(
      raw_leads.created_date
      ORDER BY
        raw_leads.source_last_updated_at DESC,
        raw_leads.lead_id DESC
      LIMIT 1
    )[SAFE_OFFSET(0)] AS lead_created_datestamp
  FROM
    ${ctx.ref(moduleConfig.sources.sfdcLeads.datasetId, "leads")} AS raw_leads
  WHERE
    COALESCE(raw_leads.is_converted, FALSE)
    AND NOT COALESCE(raw_leads.is_deleted, FALSE)
    AND raw_leads.converted_contact_id IS NOT NULL
    AND raw_leads.converted_date IS NOT NULL
  GROUP BY
    raw_leads.converted_contact_id,
    raw_leads.converted_date
),
converted_leads_windowed AS (
  SELECT
    converted_leads_dedup.converted_contact_id AS converted_contact_id,
    converted_leads_dedup.lead_id AS lead_id,
    converted_leads_dedup.converted_date AS converted_date,
    converted_leads_dedup.converted_account_id AS converted_account_id,
    converted_leads_dedup.converted_opportunity_id AS converted_opportunity_id,
    converted_leads_dedup.lead_created_datestamp AS lead_created_datestamp,
    LAG(converted_leads_dedup.converted_date) OVER (
      PARTITION BY converted_leads_dedup.converted_contact_id
      ORDER BY converted_leads_dedup.converted_date ASC
    ) AS prev_converted_date,
    LEAD(converted_leads_dedup.lead_created_datestamp) OVER (
      PARTITION BY converted_leads_dedup.converted_contact_id
      ORDER BY converted_leads_dedup.converted_date ASC
    ) AS next_lead_created_datestamp,
    LEAD(converted_leads_dedup.converted_date) OVER (
      PARTITION BY converted_leads_dedup.converted_contact_id
      ORDER BY converted_leads_dedup.converted_date ASC
    ) AS next_converted_date
  FROM
    converted_leads_dedup AS converted_leads_dedup
),
converted_leads_bounds AS (
  SELECT
    converted_leads_windowed.converted_contact_id AS converted_contact_id,
    converted_leads_windowed.lead_id AS lead_id,
    converted_leads_windowed.converted_date AS converted_date,
    converted_leads_windowed.converted_account_id AS converted_account_id,
    converted_leads_windowed.converted_opportunity_id AS converted_opportunity_id,
    converted_leads_windowed.lead_created_datestamp AS lead_created_datestamp,
    converted_leads_windowed.prev_converted_date AS prev_converted_date,
    CASE
      WHEN converted_leads_windowed.next_lead_created_datestamp IS NOT NULL
        AND converted_leads_windowed.next_lead_created_datestamp
          >= TIMESTAMP(DATE_ADD(converted_leads_windowed.converted_date, INTERVAL 1 DAY))
        AND converted_leads_windowed.next_lead_created_datestamp
          < TIMESTAMP(DATE_ADD(converted_leads_windowed.converted_date, INTERVAL 2 DAY))
        THEN converted_leads_windowed.next_lead_created_datestamp
      WHEN converted_leads_windowed.next_converted_date IS NOT NULL
        AND (
          converted_leads_windowed.next_lead_created_datestamp IS NULL
          OR converted_leads_windowed.next_lead_created_datestamp
            < TIMESTAMP(DATE_ADD(converted_leads_windowed.converted_date, INTERVAL 1 DAY))
        )
        THEN TIMESTAMP_ADD(
          TIMESTAMP(DATE_ADD(converted_leads_windowed.converted_date, INTERVAL 1 DAY)),
          INTERVAL 12 HOUR
        )
      ELSE TIMESTAMP(DATE_ADD(converted_leads_windowed.converted_date, INTERVAL 2 DAY))
    END AS conversion_window_end_ts
  FROM
    converted_leads_windowed AS converted_leads_windowed
),
converted_leads_by_contact AS (
  SELECT
    converted_leads_bounds.converted_contact_id AS converted_contact_id,
    converted_leads_bounds.lead_id AS lead_id,
    converted_leads_bounds.converted_date AS converted_date,
    converted_leads_bounds.converted_account_id AS converted_account_id,
    converted_leads_bounds.converted_opportunity_id AS converted_opportunity_id,
    converted_leads_bounds.lead_created_datestamp AS lead_created_datestamp,
    converted_leads_bounds.prev_converted_date AS prev_converted_date,
    converted_leads_bounds.conversion_window_end_ts AS conversion_window_end_ts,
    LAG(converted_leads_bounds.conversion_window_end_ts) OVER (
      PARTITION BY converted_leads_bounds.converted_contact_id
      ORDER BY converted_leads_bounds.converted_date ASC
    ) AS prev_conversion_window_end_ts
  FROM
    converted_leads_bounds AS converted_leads_bounds
),
changed_activities AS (
  ${ctx.when(
    ctx.incremental(),
    `SELECT
      activities.activity_id AS activity_id
    FROM
      activities AS activities
    WHERE
      ${incremental.getFilter(ctx, ["activities.source_last_updated_at"])}
      OR (NOT COALESCE(activities.is_activity_closed, FALSE) AND NOT COALESCE(activities.is_deleted, FALSE))
    UNION DISTINCT
    SELECT
      existing_activities.activity_id AS activity_id
    FROM
      ${ctx.self()} AS existing_activities
    WHERE
      NOT COALESCE(existing_activities.is_activity_closed, FALSE)
      AND NOT COALESCE(existing_activities.is_deleted, FALSE)
    UNION DISTINCT
    SELECT
      activities.activity_id AS activity_id
    FROM
      activities AS activities
    INNER JOIN
      ${ctx.ref(moduleConfig.sources.sfdcOpportunities.datasetId, "opportunities")} AS opportunities
      ON activities.opportunity_id = opportunities.opportunity_id
    LEFT JOIN
      ${ctx.self()} AS existing_opp_activities
      ON activities.activity_id = existing_opp_activities.activity_id
    WHERE
      ${incremental.getFilter(ctx, ["opportunities.source_last_updated_at"])}
      OR (
        NOT COALESCE(opportunities.is_closed, FALSE)
        AND NOT COALESCE(opportunities.is_deleted, FALSE)
        AND (
          existing_opp_activities.activity_id IS NULL
          OR existing_opp_activities.opportunity_id IS DISTINCT FROM opportunities.opportunity_id
          OR COALESCE(existing_opp_activities.is_opportunity_closed, FALSE)
          OR existing_opp_activities.days_since_opportunity_last_activity IS DISTINCT FROM GREATEST(
            DATE_DIFF(CURRENT_DATE(), opportunities.last_activity_date, DAY),
            0
          )
          OR COALESCE(existing_opp_activities.is_neglected_opportunity, FALSE) IS DISTINCT FROM COALESCE(
            COALESCE(
              DATE_DIFF(CURRENT_DATE(), opportunities.last_activity_date, DAY),
              DATE_DIFF(CURRENT_DATE(), DATE(opportunities.created_date), DAY)
            ) > ${neglectedOpportunityDaysThreshold},
            FALSE
          )
          OR COALESCE(existing_opp_activities.is_overdue_opportunity, FALSE) IS DISTINCT FROM COALESCE(
            opportunities.close_date < CURRENT_DATE(),
            FALSE
          )
          OR existing_opp_activities.currency_conversion_date IS DISTINCT FROM COALESCE(
            opportunities.close_date,
            CURRENT_DATE()
          )
        )
      )
    UNION DISTINCT
    SELECT
      activities.activity_id AS activity_id
    FROM
      activities AS activities
    INNER JOIN
      ${ctx.ref(moduleConfig.sources.sfdcOpportunities.datasetId, "opportunity_contact_roles")} AS ocr
      ON activities.opportunity_id = ocr.opportunity_id
    LEFT JOIN
      ${ctx.ref(moduleConfig.sources.sfdcContacts.datasetId, "contacts")} AS ocr_contact
      ON ocr.contact_id = ocr_contact.contact_id
    WHERE
      ${incremental.getFilter(ctx, ["ocr.source_last_updated_at", "ocr_contact.source_last_updated_at"])}
    UNION DISTINCT
    SELECT
      activities.activity_id AS activity_id
    FROM
      activities AS activities
    INNER JOIN
      ${ctx.ref(moduleConfig.sources.sfdcLeads.datasetId, "leads")} AS leads
      ON activities.lead_id = leads.lead_id
    WHERE
      ${incremental.getFilter(ctx, ["leads.source_last_updated_at"])}
    UNION DISTINCT
    SELECT
      activities.activity_id AS activity_id
    FROM
      activities AS activities
    INNER JOIN
      ${ctx.ref(moduleConfig.sources.sfdcLeads.datasetId, "leads")} AS leads
      ON activities.contact_id = leads.converted_contact_id
    WHERE
      activities.lead_id IS NULL
      AND ${incremental.getFilter(ctx, ["leads.source_last_updated_at"])}
    UNION DISTINCT
    SELECT
      activities.activity_id AS activity_id
    FROM
      activities AS activities
    INNER JOIN
      ${ctx.ref(moduleConfig.sources.sfdcContacts.datasetId, "contacts")} AS contacts
      ON activities.contact_id = contacts.contact_id
    WHERE
      ${incremental.getFilter(ctx, ["contacts.source_last_updated_at"])}
    UNION DISTINCT
    SELECT
      activities.activity_id AS activity_id
    FROM
      activities AS activities
    INNER JOIN
      ${ctx.ref(moduleConfig.sources.sfdcOpportunities.datasetId, "opportunities")} AS opportunities
      ON activities.opportunity_id = opportunities.opportunity_id
    INNER JOIN
      ${ctx.ref(moduleConfig.sources.sfdcContacts.datasetId, "contacts")} AS contacts
      ON opportunities.contact_id = contacts.contact_id
    WHERE
      activities.contact_id IS NULL
      AND ${incremental.getFilter(ctx, ["contacts.source_last_updated_at"])}
    UNION DISTINCT
    SELECT
      activities.activity_id AS activity_id
    FROM
      activities AS activities
    LEFT JOIN
      ${ctx.ref(moduleConfig.sources.sfdcOpportunities.datasetId, "opportunities")} AS opportunities
      ON activities.opportunity_id = opportunities.opportunity_id
      AND NOT COALESCE(opportunities.is_deleted, FALSE)
    LEFT JOIN
      ${ctx.ref(moduleConfig.sources.sfdcContacts.datasetId, "contacts")} AS contacts
      ON activities.contact_id = contacts.contact_id
      AND NOT COALESCE(contacts.is_deleted, FALSE)
    LEFT JOIN
      converted_leads_by_contact AS converted_leads_by_contact
${buildConvertedLeadJoinPredicate("converted_leads_by_contact", "opportunities.created_date", "opportunities.created_date", "      ")}
    LEFT JOIN
      ${ctx.ref(moduleConfig.sources.sfdcLeads.datasetId, "leads")} AS leads
      ON COALESCE(activities.lead_id, converted_leads_by_contact.lead_id) = leads.lead_id
      AND NOT COALESCE(leads.is_deleted, FALSE)
    INNER JOIN
      ${ctx.ref(moduleConfig.sources.sfdcAccounts.datasetId, "accounts")} AS accounts
      ON COALESCE(
        activities.account_id,
        opportunities.account_id,
        contacts.account_id,
        leads.converted_account_id
      ) = accounts.account_id
    WHERE
      ${incremental.getFilter(ctx, ["accounts.source_last_updated_at"])}
    UNION DISTINCT
    SELECT
      activities.activity_id AS activity_id
    FROM
      activities AS activities
    INNER JOIN
      ${ctx.ref(moduleConfig.sources.sfdcOpportunities.datasetId, "opportunities")} AS opportunities
      ON activities.opportunity_id = opportunities.opportunity_id
      AND NOT COALESCE(opportunities.is_deleted, FALSE)
    INNER JOIN
      dated_conversion_rates AS dated_conversion_rates
      ON opportunities.currency_iso_code = dated_conversion_rates.iso_code
      AND COALESCE(opportunities.close_date, CURRENT_DATE()) >= dated_conversion_rates.start_date
      AND COALESCE(opportunities.close_date, CURRENT_DATE()) < dated_conversion_rates.next_start_date
    WHERE
      ${incremental.getFilter(ctx, ["dated_conversion_rates.source_last_updated_at"])}
    UNION DISTINCT
    SELECT
      activities.activity_id AS activity_id
    FROM
      activities AS activities
    INNER JOIN
      ${ctx.ref(moduleConfig.sources.sfdcOpportunities.datasetId, "opportunities")} AS opportunities
      ON activities.opportunity_id = opportunities.opportunity_id
      AND NOT COALESCE(opportunities.is_deleted, FALSE)
    INNER JOIN
      currency_types AS currency_types
      ON opportunities.currency_iso_code = currency_types.iso_code
    WHERE
      ${incremental.getFilter(ctx, ["currency_types.source_last_updated_at"])}`,
    `SELECT
      activities.activity_id AS activity_id
    FROM
      activities AS activities`
  )}
),
changed_opportunities AS (
  ${ctx.when(
    ctx.incremental(),
    `SELECT DISTINCT
      activities.opportunity_id AS opportunity_id
    FROM
      activities AS activities
    INNER JOIN
      changed_activities AS changed_activities
      ON activities.activity_id = changed_activities.activity_id
    WHERE
      activities.opportunity_id IS NOT NULL`,
    `SELECT DISTINCT
      activities.opportunity_id AS opportunity_id
    FROM
      activities AS activities
    WHERE
      activities.opportunity_id IS NOT NULL`
  )}
),
contact_role_metrics AS (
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
      AND COALESCE(ocr.is_primary, FALSE)
    ) AS has_primary_contact_role,
    LOGICAL_OR(
      NOT COALESCE(ocr.is_deleted, FALSE)
      AND NOT COALESCE(ocr_contact.is_deleted, FALSE)
      AND UPPER(COALESCE(ocr.role, '')) IN (${sql_helper.formatFilterArray(decisionMakerRoles)})
    ) AS has_decision_maker_contact,
    ARRAY_AGG(
      DISTINCT IF(
        NOT COALESCE(ocr.is_deleted, FALSE) AND NOT COALESCE(ocr_contact.is_deleted, FALSE),
        ocr.contact_id,
        NULL
      ) IGNORE NULLS
    ) AS role_contact_ids,
    ARRAY_AGG(
      IF(
        NOT COALESCE(ocr.is_deleted, FALSE)
        AND NOT COALESCE(ocr_contact.is_deleted, FALSE)
        AND ocr.contact_id IS NOT NULL,
        STRUCT(
          ocr.contact_id AS id,
          ocr.contact_name AS name
        ),
        NULL
      ) IGNORE NULLS
      ORDER BY COALESCE(ocr.is_primary, FALSE) DESC, ocr.created_date ASC, ocr.opportunity_contact_role_id ASC
      LIMIT 1
    )[SAFE_OFFSET(0)].id AS primary_role_contact_id,
    ARRAY_AGG(
      IF(
        NOT COALESCE(ocr.is_deleted, FALSE)
        AND NOT COALESCE(ocr_contact.is_deleted, FALSE)
        AND ocr.contact_id IS NOT NULL,
        STRUCT(
          ocr.contact_id AS id,
          ocr.contact_name AS name
        ),
        NULL
      ) IGNORE NULLS
      ORDER BY COALESCE(ocr.is_primary, FALSE) DESC, ocr.created_date ASC, ocr.opportunity_contact_role_id ASC
      LIMIT 1
    )[SAFE_OFFSET(0)].name AS primary_role_contact_name,
    ARRAY_AGG(
      IF(
        NOT COALESCE(ocr.is_deleted, FALSE)
        AND NOT COALESCE(ocr_contact.is_deleted, FALSE)
        AND UPPER(COALESCE(ocr.role, '')) IN (${sql_helper.formatFilterArray(decisionMakerRoles)}),
        ocr.contact_name,
        NULL
      ) IGNORE NULLS
      ORDER BY COALESCE(ocr.is_primary, FALSE) DESC, ocr.created_date ASC, ocr.opportunity_contact_role_id ASC
      LIMIT 1
    )[SAFE_OFFSET(0)] AS decision_maker_contact_name,
    ARRAY_AGG(
      IF(
        NOT COALESCE(ocr.is_deleted, FALSE) AND NOT COALESCE(ocr_contact.is_deleted, FALSE),
        STRUCT(
          ocr.opportunity_contact_role_id AS opportunity_contact_role_id,
          ocr.contact_id AS contact_id,
          ocr.contact_name AS contact_name,
          ocr.role AS role,
          ocr.is_primary AS is_primary,
          ocr.currency_iso_code AS currency_iso_code,
          ocr.created_date AS created_date,
          ocr.last_modified_date AS last_modified_date,
          ocr.is_deleted AS is_deleted
        ),
        NULL
      ) IGNORE NULLS
      ORDER BY COALESCE(ocr.is_primary, FALSE) DESC, ocr.created_date ASC, ocr.opportunity_contact_role_id ASC
    ) AS opportunity_contact_roles,
    MAX(
      GREATEST(
        IFNULL(ocr.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')),
        IFNULL(ocr_contact.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00'))
      )
    ) AS source_last_updated_at
  FROM
    ${ctx.ref(moduleConfig.sources.sfdcOpportunities.datasetId, "opportunity_contact_roles")} AS ocr
  INNER JOIN
    changed_opportunities AS changed_opportunities
    ON ocr.opportunity_id = changed_opportunities.opportunity_id
  LEFT JOIN
    ${ctx.ref(moduleConfig.sources.sfdcContacts.datasetId, "contacts")} AS ocr_contact
    ON ocr.contact_id = ocr_contact.contact_id
  GROUP BY
    ocr.opportunity_id
),
raw_converted_lead_watermarks AS (
  SELECT
    raw_cl.converted_contact_id AS converted_contact_id,
    MAX(
      IFNULL(raw_cl.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00'))
    ) AS source_last_updated_at
  FROM
    ${ctx.ref(moduleConfig.sources.sfdcLeads.datasetId, "leads")} AS raw_cl
  WHERE
    raw_cl.converted_contact_id IS NOT NULL
  GROUP BY
    raw_cl.converted_contact_id
),
dimension_watermarks AS (
  SELECT
    activities.activity_id AS activity_id,
    COALESCE(raw_opp_contact.is_deleted, FALSE) AS is_opp_contact_deleted,
    GREATEST(
      IFNULL(raw_opp.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')),
      IFNULL(raw_crm.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')),
      IFNULL(raw_lead.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')),
      IFNULL(raw_conv_lead_wm.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')),
      IFNULL(raw_activity_contact.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')),
      IFNULL(raw_opp_contact.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')),
      IFNULL(raw_account.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00'))
    ) AS max_dimension_updated_at
  FROM
    activities AS activities
  INNER JOIN
    changed_activities AS changed_activities
    ON activities.activity_id = changed_activities.activity_id
  LEFT JOIN
    ${ctx.ref(moduleConfig.sources.sfdcOpportunities.datasetId, "opportunities")} AS raw_opp
    ON activities.opportunity_id = raw_opp.opportunity_id
  LEFT JOIN
    contact_role_metrics AS raw_crm
    ON activities.opportunity_id = raw_crm.opportunity_id
  LEFT JOIN
    ${ctx.ref(moduleConfig.sources.sfdcLeads.datasetId, "leads")} AS raw_lead
    ON activities.lead_id = raw_lead.lead_id
  LEFT JOIN
    raw_converted_lead_watermarks AS raw_conv_lead_wm
    ON activities.lead_id IS NULL
    AND activities.contact_id = raw_conv_lead_wm.converted_contact_id
  LEFT JOIN
    converted_leads_by_contact AS raw_conv_lead
${buildConvertedLeadJoinPredicate("raw_conv_lead", "IF(NOT COALESCE(raw_opp.is_deleted, FALSE), raw_opp.created_date, NULL)", "raw_opp.created_date", "    ")}
  LEFT JOIN
    ${ctx.ref(moduleConfig.sources.sfdcContacts.datasetId, "contacts")} AS raw_activity_contact
    ON activities.contact_id = raw_activity_contact.contact_id
  LEFT JOIN
    ${ctx.ref(moduleConfig.sources.sfdcContacts.datasetId, "contacts")} AS raw_opp_contact
    ON activities.contact_id IS NULL
    AND raw_opp.contact_id = raw_opp_contact.contact_id
  LEFT JOIN
    ${ctx.ref(moduleConfig.sources.sfdcAccounts.datasetId, "accounts")} AS raw_account
    ON COALESCE(
      activities.account_id,
      IF(NOT COALESCE(raw_opp.is_deleted, FALSE), raw_opp.account_id, NULL),
      IF(NOT COALESCE(raw_activity_contact.is_deleted, FALSE), raw_activity_contact.account_id, NULL),
      IF(NOT COALESCE(raw_lead.is_deleted, FALSE), raw_lead.converted_account_id, NULL),
      IF(activities.lead_id IS NULL, raw_conv_lead.converted_account_id, NULL)
    ) = raw_account.account_id
)
SELECT
  activities.activity_id AS activity_id,
  activities.is_deleted AS is_deleted,
  activities.activity_type AS activity_type,
  activities.activity_subtype AS activity_subtype,
  CASE
    WHEN LOWER(activities.activity_subtype) IN (${sql_helper.formatFilterArray(callActivitySubtypes)})
      OR activities.call_type IS NOT NULL
      OR COALESCE(activities.call_duration_in_seconds, 0) > 0
      THEN TRUE
    ELSE FALSE
  END AS is_call_activity,
  CASE
    WHEN LOWER(activities.activity_subtype) IN (${sql_helper.formatFilterArray(emailActivitySubtypes)})
      THEN TRUE
    ELSE FALSE
  END AS is_email_activity,
  CASE
    WHEN activities.activity_type = 'Event'
      THEN TRUE
    ELSE FALSE
  END AS is_meeting_activity,
  activities.owner_id AS owner_id,
  activities.activity_owner_name AS activity_owner_name,
  activities.activity_owner_username AS activity_owner_username,
  CASE
    WHEN activities.owner_id IS NULL OR NOT STARTS_WITH(activities.owner_id, '005')
      THEN FALSE
    WHEN opportunities.opportunity_id IS NOT NULL
      THEN COALESCE(activities.owner_id = opportunities.owner_id, FALSE)
    WHEN leads.lead_id IS NOT NULL
      THEN COALESCE(activities.owner_id = leads.owner_id, FALSE)
    WHEN contacts.contact_id IS NOT NULL
      THEN COALESCE(activities.owner_id = contacts.owner_id, FALSE)
    WHEN accounts.account_id IS NOT NULL
      THEN COALESCE(activities.owner_id = accounts.owner_id, FALSE)
    ELSE FALSE
  END AS is_activity_by_record_owner,
  activities.activity_priority AS activity_priority,
  activities.is_high_priority AS is_high_priority,
  activities.activity_date AS activity_date,
  activities.activity_end_date AS activity_end_date,
  activities.activity_start_datestamp AS activity_start_datestamp,
  activities.activity_end_datestamp AS activity_end_datestamp,
  activities.activity_completed_datestamp AS activity_completed_datestamp,
  activities.activity_created_datestamp AS activity_created_datestamp,
  activities.activity_last_modified_datestamp AS activity_last_modified_datestamp,
  accounts.account_id AS account_id,
  accounts.name AS account_name,
  accounts.type AS account_type,
  accounts.industry AS account_industry,
  accounts.billing_country AS account_billing_country,
  activities.activity_subject AS activity_subject,
  activities.activity_description AS activity_description,
  activities.activity_status AS activity_status,
  activities.is_activity_closed AS is_activity_closed,
  activities.is_archived AS is_archived,
  activities.duration_in_minutes AS duration_in_minutes,
  activities.is_all_day_event AS is_all_day_event,
  activities.event_location AS event_location,
  activities.event_show_as AS event_show_as,
  activities.is_group_event AS is_group_event,
  activities.call_type AS call_type,
  activities.call_disposition AS call_disposition,
  activities.call_duration_in_seconds AS call_duration_in_seconds,
  activities.call_object AS call_object,
  activities.is_recurrence AS is_recurrence,
  activities.is_reminder_set AS is_reminder_set,
  CASE
    WHEN NOT COALESCE(activities.is_deleted, FALSE)
      AND NOT activities.is_activity_closed
      AND activities.activity_end_date IS NOT NULL
      AND activities.activity_end_date < CURRENT_DATE()
      THEN TRUE
    ELSE FALSE
  END AS is_overdue_activity,
  CASE
    WHEN NOT COALESCE(activities.is_deleted, FALSE)
      AND NOT activities.is_activity_closed
      AND activities.activity_end_date IS NOT NULL
      AND activities.activity_end_date < CURRENT_DATE()
      THEN DATE_DIFF(CURRENT_DATE(), activities.activity_end_date, DAY)
    ELSE 0
  END AS days_overdue,
  CASE
    WHEN activities.is_activity_closed
      AND activities.activity_completed_datestamp IS NOT NULL
      THEN GREATEST(
        DATE_DIFF(
          DATE(activities.activity_completed_datestamp),
          DATE(activities.activity_created_datestamp),
          DAY
        ),
        0
      )
    ELSE NULL
  END AS days_to_complete,
  activities.who_id AS who_id,
  activities.who_type AS who_type,
  activities.what_id AS what_id,
  activities.what_type AS what_type,
  CASE
    WHEN activities.contact_id IS NOT NULL
      THEN contacts.contact_id
    ELSE COALESCE(
      IF(
        NOT COALESCE(dimension_watermarks.is_opp_contact_deleted, FALSE),
        opportunities.contact_id,
        NULL
      ),
      contact_role_metrics.primary_role_contact_id
    )
  END AS contact_id,
  CASE
    WHEN activities.contact_id IS NOT NULL
      THEN contacts.name
    ELSE COALESCE(
      IF(
        NOT COALESCE(dimension_watermarks.is_opp_contact_deleted, FALSE),
        opportunities.contact_name,
        NULL
      ),
      contact_role_metrics.primary_role_contact_name
    )
  END AS contact_name,
  contacts.title AS contact_title,
  contacts.department AS contact_department,
  contacts.email AS contact_email,
  contacts.phone AS contact_phone,
  CASE
    WHEN contacts.contact_id IS NOT NULL
      AND (
        contacts.contact_id = opportunities.contact_id
        OR contacts.contact_id IN UNNEST(contact_role_metrics.role_contact_ids)
      )
      THEN TRUE
    ELSE FALSE
  END AS is_engaged_contact_in_buying_committee,
  leads.lead_id AS lead_id,
  leads.name AS lead_name,
  leads.company AS lead_company,
  leads.title AS lead_title,
  leads.email AS lead_email,
  leads.lead_source AS lead_source,
  leads.rating AS lead_rating,
  leads.created_date AS lead_created_datestamp,
  leads.owner_id AS lead_owner_id,
  leads.owner_name AS lead_owner_name,
  leads.owner_username AS lead_owner_username,
  leads.country AS lead_country,
  leads.industry AS lead_industry,
  leads.status AS lead_status,
  leads.is_converted AS is_lead_converted,
  leads.converted_date AS lead_converted_date,
  CASE
    WHEN leads.lead_id IS NOT NULL
      AND ${isCompletedActivity("activities")}
      AND COALESCE(
        DATE(activities.activity_completed_datestamp),
        activities.activity_date
      ) IS NOT NULL
      THEN GREATEST(
        DATE_DIFF(
          COALESCE(
            DATE(activities.activity_completed_datestamp),
            activities.activity_date
          ),
          DATE(leads.created_date),
          DAY
        ),
        0
      )
    ELSE NULL
  END AS lead_response_days,
  opportunities.opportunity_id AS opportunity_id,
  opportunities.name AS opportunity_name,
  opportunities.type AS opportunity_type,
  opportunities.stage_name AS opportunity_stage_name,
  opportunities.forecast_category AS forecast_category,
  opportunities.forecast_category_name AS forecast_category_name,
  opportunities.close_date AS opportunity_close_date,
  opportunities.created_date AS opportunity_created_datestamp,
  opportunities.probability AS opportunity_probability,
  opportunities.is_won AS is_opportunity_won,
  opportunities.owner_id AS opportunity_owner_id,
  opportunities.owner_name AS opportunity_owner_name,
  opportunities.owner_username AS opportunity_owner_username,
  opportunities.account_id AS opportunity_account_id,
  opportunities.last_activity_date AS opportunity_last_activity_date,
  opportunities.is_closed AS is_opportunity_closed,
  opportunities.push_count AS opportunity_push_count,
  opportunities.has_overdue_task AS opportunity_has_overdue_task,
  CASE
    WHEN opportunities.opportunity_id IS NOT NULL
      AND NOT COALESCE(opportunities.is_closed, FALSE)
      THEN GREATEST(
        DATE_DIFF(CURRENT_DATE(), opportunities.last_activity_date, DAY),
        0
      )
    ELSE NULL
  END AS days_since_opportunity_last_activity,
  CASE
    WHEN opportunities.opportunity_id IS NOT NULL
      AND NOT COALESCE(opportunities.is_closed, FALSE)
      AND COALESCE(
        DATE_DIFF(CURRENT_DATE(), opportunities.last_activity_date, DAY),
        DATE_DIFF(CURRENT_DATE(), DATE(opportunities.created_date), DAY)
      ) > ${neglectedOpportunityDaysThreshold}
      THEN TRUE
    ELSE FALSE
  END AS is_neglected_opportunity,
  CASE
    WHEN opportunities.opportunity_id IS NOT NULL
      AND NOT COALESCE(opportunities.is_closed, FALSE)
      AND opportunities.close_date < CURRENT_DATE()
      THEN TRUE
    ELSE FALSE
  END AS is_overdue_opportunity,
  COALESCE(contact_role_metrics.contact_role_count, 0) AS opportunity_contact_role_count,
  COALESCE(contact_role_metrics.has_decision_maker_contact, FALSE) AS opportunity_has_decision_maker,
  contact_role_metrics.decision_maker_contact_name AS opportunity_decision_maker_name,
  CASE
    WHEN opportunities.opportunity_id IS NOT NULL
      AND NOT COALESCE(opportunities.is_closed, FALSE)
      AND COALESCE(contact_role_metrics.distinct_contact_count, 0) <= ${singleThreadedContactThreshold}
      THEN TRUE
    ELSE FALSE
  END AS is_single_threaded_opportunity,
  opportunities.amount AS total_sale_amount,
  opportunities.currency_iso_code AS currency_iso_code,
  opportunities.corporate_currency_code AS corporate_currency_code,
  SAFE_DIVIDE(
    1,
    COALESCE(dated_conversion_rates.conversion_rate, currency_types.conversion_rate)
  ) AS currency_exchange_rate,
  IF(
    opportunities.opportunity_id IS NOT NULL,
    COALESCE(opportunities.close_date, CURRENT_DATE()),
    NULL
  ) AS currency_conversion_date,
  opportunities.amount_corporate_currency AS total_sale_amount_corporate_currency,
  ROUND(opportunities.amount * (opportunities.probability / 100), 2) AS opportunity_expected_value,
  ROUND(
    opportunities.amount_corporate_currency * (opportunities.probability / 100),
    2
  ) AS opportunity_expected_value_corporate_currency,
  activities.activity_created_date AS activity_created_date,
  activities.activity_created_week AS activity_created_week,
  activities.activity_created_month AS activity_created_month,
  activities.activity_created_quarter AS activity_created_quarter,
  activities.activity_created_year AS activity_created_year,
  DATE(opportunities.created_date) AS opportunity_created_date,
  opportunities.week_of_created_date AS opportunity_created_week,
  opportunities.month_of_created_date AS opportunity_created_month,
  opportunities.quarter_of_created_date AS opportunity_created_quarter,
  opportunities.year_of_created_date AS opportunity_created_year,
  opportunities.week_of_close_date AS opportunity_closed_week,
  opportunities.month_of_close_date AS opportunity_closed_month,
  opportunities.quarter_of_close_date AS opportunity_closed_quarter,
  opportunities.year_of_close_date AS opportunity_closed_year,
  DATE(leads.created_date) AS lead_created_date,
  leads.week_of_created_date AS lead_created_week,
  leads.month_of_created_date AS lead_created_month,
  leads.quarter_of_created_date AS lead_created_quarter,
  leads.year_of_created_date AS lead_created_year,
  contact_role_metrics.opportunity_contact_roles AS opportunity_contact_roles,
  GREATEST(
    IFNULL(activities.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(opportunities.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(contact_role_metrics.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(leads.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(contacts.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(accounts.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(dated_conversion_rates.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(currency_types.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(dimension_watermarks.max_dimension_updated_at, TIMESTAMP('1900-01-01 00:00:00+00'))
  ) AS source_last_updated_at,
  CURRENT_TIMESTAMP() AS bq_loaded_at
FROM
  activities AS activities
INNER JOIN
  changed_activities AS changed_activities
  ON activities.activity_id = changed_activities.activity_id
LEFT JOIN
  dimension_watermarks AS dimension_watermarks
  ON activities.activity_id = dimension_watermarks.activity_id
LEFT JOIN
  ${ctx.ref(moduleConfig.sources.sfdcOpportunities.datasetId, "opportunities")} AS opportunities
  ON activities.opportunity_id = opportunities.opportunity_id
  AND NOT COALESCE(opportunities.is_deleted, FALSE)
LEFT JOIN
  contact_role_metrics AS contact_role_metrics
  ON opportunities.opportunity_id = contact_role_metrics.opportunity_id
LEFT JOIN
  converted_leads_by_contact AS converted_leads_by_contact
${buildConvertedLeadJoinPredicate("converted_leads_by_contact", "opportunities.created_date", "opportunities.created_date", "  ")}
LEFT JOIN
  ${ctx.ref(moduleConfig.sources.sfdcLeads.datasetId, "leads")} AS leads
  ON COALESCE(activities.lead_id, converted_leads_by_contact.lead_id) = leads.lead_id
  AND NOT COALESCE(leads.is_deleted, FALSE)
LEFT JOIN
  ${ctx.ref(moduleConfig.sources.sfdcContacts.datasetId, "contacts")} AS contacts
  ON activities.contact_id = contacts.contact_id
  AND NOT COALESCE(contacts.is_deleted, FALSE)
LEFT JOIN
  ${ctx.ref(moduleConfig.sources.sfdcAccounts.datasetId, "accounts")} AS accounts
  ON COALESCE(
    activities.account_id,
    opportunities.account_id,
    contacts.account_id,
    leads.converted_account_id
  ) = accounts.account_id
  AND NOT COALESCE(accounts.is_deleted, FALSE)
LEFT JOIN
  dated_conversion_rates AS dated_conversion_rates
  ON opportunities.currency_iso_code = dated_conversion_rates.iso_code
  AND COALESCE(opportunities.close_date, CURRENT_DATE()) >= dated_conversion_rates.start_date
  AND COALESCE(opportunities.close_date, CURRENT_DATE()) < dated_conversion_rates.next_start_date
LEFT JOIN
  currency_types AS currency_types
  ON opportunities.currency_iso_code = currency_types.iso_code
`
);

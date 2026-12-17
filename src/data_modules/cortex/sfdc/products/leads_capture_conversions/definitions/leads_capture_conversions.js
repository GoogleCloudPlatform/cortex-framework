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
const sfdc_lead_conversion = require("includes/sfdc_lead_conversion.js");

const DEFAULT_DECISION_MAKER_ROLES = [
  "Decision Maker",
  "Economic Buyer",
  "Executive Sponsor",
  "Economic Decision Maker"
];
const DEFAULT_CALL_ACTIVITY_SUBTYPES = ["call"];
const DEFAULT_EMAIL_ACTIVITY_SUBTYPES = ["email", "listemail"];
const DEFAULT_COMPLETED_ACTIVITY_STATUSES = ["Completed"];
const DEFAULT_HOT_LEAD_RATINGS = ["Hot"];
const DEFAULT_UNQUALIFIED_LEAD_STATUSES = ["Unqualified"];

const filters = tableConfig.filters || {};
const slaResponseHoursThreshold = sql_helper.resolveFiniteNumber(
  filters.sla_response_hours_threshold,
  24
);
const neglectedLeadDaysThreshold = sql_helper.resolveFiniteNumber(
  filters.neglected_lead_days_threshold,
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
    "lead_id"
  ]
);

publisher.publish(moduleContext.moduleId + "_" + tableConfig.tableName, publishConfig).query(
  (ctx) => `
WITH deduplicated_currency_types AS (
  SELECT
    currency_type_id,
    iso_code,
    conversion_rate,
    is_active,
    source_last_updated_at
  FROM (
    SELECT
      currency_types.currency_type_id AS currency_type_id,
      currency_types.iso_code AS iso_code,
      currency_types.conversion_rate AS conversion_rate,
      currency_types.is_active AS is_active,
      currency_types.source_last_updated_at AS source_last_updated_at,
      ROW_NUMBER() OVER (
        PARTITION BY currency_types.iso_code
        ORDER BY
          COALESCE(currency_types.is_active, FALSE) DESC,
          currency_types.source_last_updated_at DESC,
          currency_types.currency_type_id DESC
      ) AS row_num
    FROM
      ${ctx.ref(moduleConfig.sources.sfdcCurrencyAndConversion.datasetId, "currency_types")} AS currency_types
  )
  WHERE
    row_num = 1
),
deduplicated_dated_conversion_rates AS (
  SELECT
    dated_conversion_rate_id,
    iso_code,
    conversion_rate,
    start_date,
    next_start_date,
    source_last_updated_at
  FROM (
    SELECT
      dated_conversion_rates.dated_conversion_rate_id AS dated_conversion_rate_id,
      dated_conversion_rates.iso_code AS iso_code,
      dated_conversion_rates.conversion_rate AS conversion_rate,
      dated_conversion_rates.start_date AS start_date,
      dated_conversion_rates.next_start_date AS next_start_date,
      dated_conversion_rates.source_last_updated_at AS source_last_updated_at,
      ROW_NUMBER() OVER (
        PARTITION BY dated_conversion_rates.iso_code, dated_conversion_rates.start_date
        ORDER BY
          dated_conversion_rates.source_last_updated_at DESC,
          dated_conversion_rates.dated_conversion_rate_id DESC
      ) AS row_num
    FROM
      ${ctx.ref(moduleConfig.sources.sfdcCurrencyAndConversion.datasetId, "dated_conversion_rates")} AS dated_conversion_rates
  )
  WHERE
    row_num = 1
),
changed_leads AS (
  ${ctx.when(
    ctx.incremental(),
    `SELECT DISTINCT
      leads.lead_id AS lead_id
    FROM
      ${ctx.ref(moduleConfig.sources.sfdcLeads.datasetId, "leads")} AS leads
    LEFT JOIN
      ${ctx.ref(moduleConfig.sources.sfdcOpportunities.datasetId, "opportunities")} AS opportunities
      ON leads.converted_opportunity_id = opportunities.opportunity_id
    LEFT JOIN
      ${ctx.ref(moduleConfig.sources.sfdcAccounts.datasetId, "accounts")} AS accounts
      ON COALESCE(leads.converted_account_id, opportunities.account_id) = accounts.account_id
    LEFT JOIN
      ${ctx.ref(moduleConfig.sources.sfdcContacts.datasetId, "contacts")} AS contacts
      ON COALESCE(leads.converted_contact_id, opportunities.contact_id) = contacts.contact_id
    LEFT JOIN
      ${ctx.ref(moduleConfig.sources.sfdcConfiguration.datasetId, "record_types")} AS lead_record_types
      ON leads.record_type_id = lead_record_types.record_type_id
    LEFT JOIN
      ${ctx.ref(moduleConfig.sources.sfdcConfiguration.datasetId, "record_types")} AS opportunity_record_types
      ON opportunities.record_type_id = opportunity_record_types.record_type_id
    LEFT JOIN
      deduplicated_dated_conversion_rates AS dated_conversion_rates
      ON COALESCE(opportunities.currency_iso_code, leads.currency_iso_code) = dated_conversion_rates.iso_code
      AND COALESCE(opportunities.close_date, leads.converted_date, CURRENT_DATE()) >= dated_conversion_rates.start_date
      AND COALESCE(opportunities.close_date, leads.converted_date, CURRENT_DATE()) < dated_conversion_rates.next_start_date
    LEFT JOIN
      deduplicated_currency_types AS currency_types
      ON COALESCE(opportunities.currency_iso_code, leads.currency_iso_code) = currency_types.iso_code
    WHERE
      ${incremental.getFilter(ctx, [
        "leads.source_last_updated_at",
        "opportunities.source_last_updated_at",
        "accounts.source_last_updated_at",
        "contacts.source_last_updated_at",
        "lead_record_types.source_last_updated_at",
        "opportunity_record_types.source_last_updated_at",
        "dated_conversion_rates.source_last_updated_at",
        "currency_types.source_last_updated_at"
      ])}
      OR (NOT COALESCE(leads.is_converted, FALSE) AND NOT COALESCE(leads.is_deleted, FALSE))
      OR (opportunities.opportunity_id IS NOT NULL AND NOT COALESCE(opportunities.is_closed, FALSE) AND NOT COALESCE(opportunities.is_deleted, FALSE))
    UNION DISTINCT
    SELECT
      events.who_id AS lead_id
    FROM
      ${ctx.ref(moduleConfig.sources.sfdcActivities.datasetId, "events")} AS events
    WHERE
      events.who_id IS NOT NULL
      AND NOT COALESCE(events.is_child, FALSE)
      AND STARTS_WITH(events.who_id, '00Q')
      AND ${incremental.getFilter(ctx, ["events.source_last_updated_at"])}
    UNION DISTINCT
    SELECT
      leads_ev.lead_id AS lead_id
    FROM
      ${ctx.ref(moduleConfig.sources.sfdcActivities.datasetId, "events")} AS events
    INNER JOIN
      ${ctx.ref(moduleConfig.sources.sfdcLeads.datasetId, "leads")} AS leads_ev
      ON leads_ev.is_converted
      AND leads_ev.converted_contact_id = events.who_id
    WHERE
      events.who_id IS NOT NULL
      AND NOT COALESCE(events.is_child, FALSE)
      AND STARTS_WITH(events.who_id, '003')
      AND ${incremental.getFilter(ctx, ["events.source_last_updated_at"])}
    UNION DISTINCT
    SELECT
      tasks.who_id AS lead_id
    FROM
      ${ctx.ref(moduleConfig.sources.sfdcActivities.datasetId, "tasks")} AS tasks
    WHERE
      tasks.who_id IS NOT NULL
      AND STARTS_WITH(tasks.who_id, '00Q')
      AND ${incremental.getFilter(ctx, ["tasks.source_last_updated_at"])}
    UNION DISTINCT
    SELECT
      leads_tsk.lead_id AS lead_id
    FROM
      ${ctx.ref(moduleConfig.sources.sfdcActivities.datasetId, "tasks")} AS tasks
    INNER JOIN
      ${ctx.ref(moduleConfig.sources.sfdcLeads.datasetId, "leads")} AS leads_tsk
      ON leads_tsk.is_converted
      AND leads_tsk.converted_contact_id = tasks.who_id
    WHERE
      tasks.who_id IS NOT NULL
      AND STARTS_WITH(tasks.who_id, '003')
      AND ${incremental.getFilter(ctx, ["tasks.source_last_updated_at"])}
    UNION DISTINCT
    SELECT
      leads_ocr.lead_id AS lead_id
    FROM
      ${ctx.ref(moduleConfig.sources.sfdcOpportunities.datasetId, "opportunity_contact_roles")} AS ocr
    INNER JOIN
      ${ctx.ref(moduleConfig.sources.sfdcLeads.datasetId, "leads")} AS leads_ocr
      ON ocr.opportunity_id = leads_ocr.converted_opportunity_id
    WHERE
      ocr.opportunity_id IS NOT NULL
      AND ${incremental.getFilter(ctx, ["ocr.source_last_updated_at"])}
    UNION DISTINCT
    SELECT
      sibling_leads.lead_id AS lead_id
    FROM
      ${ctx.ref(moduleConfig.sources.sfdcLeads.datasetId, "leads")} AS leads
    INNER JOIN
      ${ctx.ref(moduleConfig.sources.sfdcLeads.datasetId, "leads")} AS sibling_leads
      ON leads.converted_contact_id = sibling_leads.converted_contact_id
    WHERE
      leads.converted_contact_id IS NOT NULL
      AND COALESCE(sibling_leads.is_converted, FALSE)
      AND ${incremental.getFilter(ctx, ["leads.source_last_updated_at"])}
    UNION DISTINCT
    SELECT
      existing_ev.lead_id AS lead_id
    FROM
      ${ctx.self()} AS existing_ev
    CROSS JOIN
      UNNEST(existing_ev.lead_activities) AS act_ev
    INNER JOIN
      ${ctx.ref(moduleConfig.sources.sfdcActivities.datasetId, "events")} AS events
      ON act_ev.activity_id = events.event_id
    WHERE
      act_ev.activity_type = 'Event'
      AND ${incremental.getFilter(ctx, ["events.source_last_updated_at"])}
    UNION DISTINCT
    SELECT
      existing_tsk.lead_id AS lead_id
    FROM
      ${ctx.self()} AS existing_tsk
    CROSS JOIN
      UNNEST(existing_tsk.lead_activities) AS act_tsk
    INNER JOIN
      ${ctx.ref(moduleConfig.sources.sfdcActivities.datasetId, "tasks")} AS tasks
      ON act_tsk.activity_id = tasks.task_id
    WHERE
      act_tsk.activity_type = 'Task'
      AND ${incremental.getFilter(ctx, ["tasks.source_last_updated_at"])}
    UNION DISTINCT
    SELECT
      prior_siblings.lead_id AS lead_id
    FROM
      ${ctx.self()} AS prior_lead
    INNER JOIN
      ${ctx.ref(moduleConfig.sources.sfdcLeads.datasetId, "leads")} AS leads
      ON prior_lead.lead_id = leads.lead_id
    LEFT JOIN
      ${ctx.ref(moduleConfig.sources.sfdcOpportunities.datasetId, "opportunities")} AS prior_opp
      ON prior_lead.opportunity_id = prior_opp.opportunity_id
    LEFT JOIN
      ${ctx.ref(moduleConfig.sources.sfdcContacts.datasetId, "contacts")} AS prior_contact
      ON prior_lead.converted_contact_id = prior_contact.contact_id
    INNER JOIN
      ${ctx.ref(moduleConfig.sources.sfdcLeads.datasetId, "leads")} AS prior_siblings
      ON prior_lead.converted_contact_id = prior_siblings.converted_contact_id
    WHERE
      COALESCE(prior_lead.is_converted, FALSE)
      AND NOT COALESCE(prior_lead.is_deleted, FALSE)
      AND prior_lead.lead_converted_date IS NOT NULL
      AND prior_lead.converted_contact_id IS NOT NULL
      AND (
        prior_lead.opportunity_id IS NULL
        OR COALESCE(prior_lead.is_converted_contact_in_buying_committee, FALSE)
        OR prior_contact.contact_id IS NULL
        OR (
          COALESCE(prior_contact.is_deleted, FALSE)
          AND NOT (${incremental.getFilter(ctx, ["prior_contact.source_last_updated_at"])})
        )
        OR ${incremental.getFilter(ctx, ["prior_opp.source_last_updated_at"])}
        OR (
          (
            prior_opp.contact_id IS NULL
            OR prior_lead.converted_contact_id != prior_opp.contact_id
          )
          AND NOT EXISTS (
            SELECT
              1
            FROM
              UNNEST(prior_lead.opportunity_contact_roles) AS prior_ocr
            WHERE
              prior_ocr.contact_id = prior_lead.converted_contact_id
          )
        )
      )
      AND COALESCE(prior_siblings.is_converted, FALSE)
      AND (
        leads.converted_contact_id IS DISTINCT FROM prior_lead.converted_contact_id
        OR NOT COALESCE(leads.is_converted, FALSE)
        OR COALESCE(leads.is_deleted, FALSE)
      )
      AND ${incremental.getFilter(ctx, ["leads.source_last_updated_at"])}`,
    `SELECT
      leads.lead_id AS lead_id
    FROM
      ${ctx.ref(moduleConfig.sources.sfdcLeads.datasetId, "leads")} AS leads`
  )}
),
${sfdc_lead_conversion.buildConvertedLeadsCtes(
  ctx.ref(moduleConfig.sources.sfdcLeads.datasetId, "leads")
)},
converted_contact_watermarks AS (
  SELECT
    raw_leads.converted_contact_id AS converted_contact_id,
    MAX(
      IFNULL(raw_leads.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00'))
    ) AS max_contact_lead_updated_at
  FROM
    ${ctx.ref(moduleConfig.sources.sfdcLeads.datasetId, "leads")} AS raw_leads
  WHERE
    raw_leads.converted_contact_id IS NOT NULL
  GROUP BY
    raw_leads.converted_contact_id
),
changed_leads_info AS (
  SELECT
    leads.lead_id AS lead_id,
    leads.owner_id AS lead_owner_id,
    COALESCE(leads.is_converted, FALSE) AS is_converted,
    converted_leads_by_contact.lead_id IS NOT NULL AS is_contact_fallback_eligible,
    leads.converted_account_id AS converted_account_id,
    leads.converted_contact_id AS converted_contact_id,
    leads.converted_opportunity_id AS converted_opportunity_id,
    converted_leads_by_contact.lead_created_datestamp AS lead_created_datestamp,
    leads.converted_date AS converted_date,
    leads.last_modified_date AS lead_last_modified_date,
    converted_leads_by_contact.prev_converted_date AS prev_converted_date,
    converted_leads_by_contact.conversion_window_end_ts AS conversion_window_end_ts,
    converted_leads_by_contact.prev_conversion_window_end_ts AS prev_conversion_window_end_ts,
    opportunities.created_date AS opportunity_created_date
  FROM
    ${ctx.ref(moduleConfig.sources.sfdcLeads.datasetId, "leads")} AS leads
  INNER JOIN
    changed_leads AS changed_leads
    ON leads.lead_id = changed_leads.lead_id
  LEFT JOIN
    converted_leads_by_contact AS converted_leads_by_contact
    ON leads.lead_id = converted_leads_by_contact.lead_id
  LEFT JOIN
    ${ctx.ref(moduleConfig.sources.sfdcOpportunities.datasetId, "opportunities")} AS opportunities
    ON leads.converted_opportunity_id = opportunities.opportunity_id
),
changed_converted_opportunities AS (
  SELECT DISTINCT
    leads.converted_opportunity_id AS opportunity_id
  FROM
    ${ctx.ref(moduleConfig.sources.sfdcLeads.datasetId, "leads")} AS leads
  INNER JOIN
    changed_leads AS changed_leads
    ON leads.lead_id = changed_leads.lead_id
  WHERE
    leads.converted_opportunity_id IS NOT NULL
),
lead_matched_events AS (
  SELECT
    cl.lead_id AS lead_id,
    cl.lead_owner_id AS lead_owner_id,
    events.event_id AS event_id,
    events.is_deleted AS is_deleted,
    events.event_subtype AS event_subtype,
    events.owner_id AS owner_id,
    events.owner_name AS owner_name,
    events.owner_username AS owner_username,
    events.activity_date AS activity_date,
    events.end_date AS end_date,
    events.start_date_time AS start_date_time,
    events.activity_date_time AS activity_date_time,
    events.end_date_time AS end_date_time,
    events.created_date AS created_date,
    events.last_modified_date AS last_modified_date,
    events.subject AS subject,
    events.description AS description,
    events.duration_in_minutes AS duration_in_minutes,
    events.who_id AS who_id,
    events.source_last_updated_at AS source_last_updated_at
  FROM
    ${ctx.ref(moduleConfig.sources.sfdcActivities.datasetId, "events")} AS events
  INNER JOIN
    changed_leads_info AS cl
    ON events.who_id = cl.lead_id
  WHERE
    events.who_id IS NOT NULL
    AND NOT COALESCE(events.is_child, FALSE)
  UNION ALL
  SELECT
    cl.lead_id AS lead_id,
    cl.lead_owner_id AS lead_owner_id,
    events.event_id AS event_id,
    events.is_deleted AS is_deleted,
    events.event_subtype AS event_subtype,
    events.owner_id AS owner_id,
    events.owner_name AS owner_name,
    events.owner_username AS owner_username,
    events.activity_date AS activity_date,
    events.end_date AS end_date,
    events.start_date_time AS start_date_time,
    events.activity_date_time AS activity_date_time,
    events.end_date_time AS end_date_time,
    events.created_date AS created_date,
    events.last_modified_date AS last_modified_date,
    events.subject AS subject,
    events.description AS description,
    events.duration_in_minutes AS duration_in_minutes,
    events.who_id AS who_id,
    events.source_last_updated_at AS source_last_updated_at
  FROM
    ${ctx.ref(moduleConfig.sources.sfdcActivities.datasetId, "events")} AS events
  INNER JOIN
    changed_leads_info AS cl
    ON cl.is_contact_fallback_eligible
    AND events.who_id = cl.converted_contact_id
  WHERE
    events.who_id IS NOT NULL
    AND NOT COALESCE(events.is_child, FALSE)
${sfdc_lead_conversion.buildConvertedContactActivityPredicate({
  activityCreatedExpr: "events.created_date",
  activityDateExpr: "events.activity_date",
  whatIdExpr: "events.what_id",
  leadAlias: "cl",
  oppCreatedExpr: "cl.opportunity_created_date",
  indent: "    "
})}
),
lead_matched_tasks AS (
  SELECT
    cl.lead_id AS lead_id,
    cl.lead_owner_id AS lead_owner_id,
    tasks.task_id AS task_id,
    tasks.is_deleted AS is_deleted,
    tasks.task_subtype AS task_subtype,
    tasks.owner_id AS owner_id,
    tasks.owner_name AS owner_name,
    tasks.owner_username AS owner_username,
    tasks.priority AS priority,
    tasks.is_high_priority AS is_high_priority,
    tasks.activity_date AS activity_date,
    tasks.completed_date_time AS completed_date_time,
    tasks.created_date AS created_date,
    tasks.last_modified_date AS last_modified_date,
    tasks.subject AS subject,
    tasks.description AS description,
    tasks.status AS status,
    tasks.is_closed AS is_closed,
    tasks.call_type AS call_type,
    tasks.call_disposition AS call_disposition,
    tasks.call_duration_in_seconds AS call_duration_in_seconds,
    tasks.who_id AS who_id,
    tasks.source_last_updated_at AS source_last_updated_at
  FROM
    ${ctx.ref(moduleConfig.sources.sfdcActivities.datasetId, "tasks")} AS tasks
  INNER JOIN
    changed_leads_info AS cl
    ON tasks.who_id = cl.lead_id
  WHERE
    tasks.who_id IS NOT NULL
  UNION ALL
  SELECT
    cl.lead_id AS lead_id,
    cl.lead_owner_id AS lead_owner_id,
    tasks.task_id AS task_id,
    tasks.is_deleted AS is_deleted,
    tasks.task_subtype AS task_subtype,
    tasks.owner_id AS owner_id,
    tasks.owner_name AS owner_name,
    tasks.owner_username AS owner_username,
    tasks.priority AS priority,
    tasks.is_high_priority AS is_high_priority,
    tasks.activity_date AS activity_date,
    tasks.completed_date_time AS completed_date_time,
    tasks.created_date AS created_date,
    tasks.last_modified_date AS last_modified_date,
    tasks.subject AS subject,
    tasks.description AS description,
    tasks.status AS status,
    tasks.is_closed AS is_closed,
    tasks.call_type AS call_type,
    tasks.call_disposition AS call_disposition,
    tasks.call_duration_in_seconds AS call_duration_in_seconds,
    tasks.who_id AS who_id,
    tasks.source_last_updated_at AS source_last_updated_at
  FROM
    ${ctx.ref(moduleConfig.sources.sfdcActivities.datasetId, "tasks")} AS tasks
  INNER JOIN
    changed_leads_info AS cl
    ON cl.is_contact_fallback_eligible
    AND tasks.who_id = cl.converted_contact_id
  WHERE
    tasks.who_id IS NOT NULL
${sfdc_lead_conversion.buildConvertedContactActivityPredicate({
  activityCreatedExpr: "tasks.created_date",
  activityDateExpr: "tasks.activity_date",
  whatIdExpr: "tasks.what_id",
  leadAlias: "cl",
  oppCreatedExpr: "cl.opportunity_created_date",
  indent: "    "
})}
),
lead_activities_union AS (
  SELECT
    events.lead_id AS lead_id,
    events.lead_owner_id AS lead_owner_id,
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
      COALESCE(
        events.end_date_time <= CURRENT_TIMESTAMP(),
        COALESCE(events.end_date, DATE(events.end_date_time), events.activity_date, DATE(events.activity_date_time)) < CURRENT_DATE(),
        FALSE
      ),
      COALESCE(
        events.end_date_time,
        TIMESTAMP_ADD(
          COALESCE(events.start_date_time, events.activity_date_time),
          INTERVAL COALESCE(events.duration_in_minutes, 0) MINUTE
        ),
        TIMESTAMP(COALESCE(events.end_date, events.activity_date))
      ),
      CAST(NULL AS TIMESTAMP)
    ) AS activity_completed_datestamp,
    events.created_date AS activity_created_datestamp,
    events.last_modified_date AS activity_last_modified_datestamp,
    events.subject AS activity_subject,
    events.description AS activity_description,
    CASE
      WHEN COALESCE(
        events.end_date_time <= CURRENT_TIMESTAMP(),
        COALESCE(events.end_date, DATE(events.end_date_time), events.activity_date, DATE(events.activity_date_time)) < CURRENT_DATE(),
        FALSE
      )
        THEN 'Completed'
      WHEN COALESCE(
        COALESCE(events.start_date_time, events.activity_date_time) > CURRENT_TIMESTAMP(),
        COALESCE(events.activity_date, DATE(events.activity_date_time)) > CURRENT_DATE(),
        FALSE
      )
        THEN 'Not Started'
      ELSE 'In Progress'
    END AS activity_status,
    COALESCE(
      events.end_date_time <= CURRENT_TIMESTAMP(),
      COALESCE(events.end_date, DATE(events.end_date_time), events.activity_date, DATE(events.activity_date_time)) < CURRENT_DATE(),
      FALSE
    ) AS is_activity_closed,
    events.duration_in_minutes AS duration_in_minutes,
    CAST(NULL AS STRING) AS call_type,
    CAST(NULL AS STRING) AS call_disposition,
    CAST(NULL AS INT64) AS call_duration_in_seconds,
    events.who_id AS who_id,
    events.source_last_updated_at AS source_last_updated_at
  FROM
    lead_matched_events AS events
  UNION ALL
  SELECT
    tasks.lead_id AS lead_id,
    tasks.lead_owner_id AS lead_owner_id,
    tasks.task_id AS activity_id,
    tasks.is_deleted AS is_deleted,
    'Task' AS activity_type,
    COALESCE(tasks.task_subtype, 'Task') AS activity_subtype,
    tasks.owner_id AS owner_id,
    tasks.owner_name AS activity_owner_name,
    tasks.owner_username AS activity_owner_username,
    tasks.priority AS activity_priority,
    tasks.is_high_priority AS is_high_priority,
    tasks.activity_date AS activity_date,
    COALESCE(DATE(tasks.completed_date_time), tasks.activity_date) AS activity_end_date,
    tasks.created_date AS activity_start_datestamp,
    tasks.completed_date_time AS activity_end_datestamp,
    tasks.completed_date_time AS activity_completed_datestamp,
    tasks.created_date AS activity_created_datestamp,
    tasks.last_modified_date AS activity_last_modified_datestamp,
    tasks.subject AS activity_subject,
    tasks.description AS activity_description,
    tasks.status AS activity_status,
    COALESCE(
      tasks.is_closed,
      UPPER(COALESCE(tasks.status, '')) IN (${sql_helper.formatFilterArray(completedActivityStatuses)})
    ) AS is_activity_closed,
    CAST(ROUND(SAFE_DIVIDE(tasks.call_duration_in_seconds, 60)) AS INT64) AS duration_in_minutes,
    tasks.call_type AS call_type,
    tasks.call_disposition AS call_disposition,
    tasks.call_duration_in_seconds AS call_duration_in_seconds,
    tasks.who_id AS who_id,
    tasks.source_last_updated_at AS source_last_updated_at
  FROM
    lead_matched_tasks AS tasks
),
lead_activities_enriched AS (
  SELECT
    la.lead_id AS lead_id,
    la.activity_id AS activity_id,
    la.is_deleted AS is_deleted,
    la.activity_type AS activity_type,
    la.activity_subtype AS activity_subtype,
    la.owner_id AS owner_id,
    la.activity_owner_name AS activity_owner_name,
    la.activity_owner_username AS activity_owner_username,
    CASE
      WHEN STARTS_WITH(COALESCE(la.owner_id, ''), '005')
        AND la.owner_id = la.lead_owner_id
        THEN TRUE
      ELSE FALSE
    END AS is_activity_by_lead_owner,
    la.activity_priority AS activity_priority,
    la.is_high_priority AS is_high_priority,
    la.activity_status AS activity_status,
    la.is_activity_closed AS is_activity_closed,
    CASE
      WHEN LOWER(COALESCE(la.activity_subtype, '')) IN (${sql_helper.formatFilterArray(callActivitySubtypes)})
        OR la.call_type IS NOT NULL
        OR COALESCE(la.call_duration_in_seconds, 0) > 0
        THEN TRUE
      ELSE FALSE
    END AS is_call_activity,
    CASE
      WHEN LOWER(COALESCE(la.activity_subtype, '')) IN (${sql_helper.formatFilterArray(emailActivitySubtypes)})
        THEN TRUE
      ELSE FALSE
    END AS is_email_activity,
    CASE
      WHEN la.activity_type = 'Task'
        AND NOT COALESCE(la.is_activity_closed, FALSE)
        AND la.activity_date IS NOT NULL
        AND la.activity_date < CURRENT_DATE()
        THEN TRUE
      ELSE FALSE
    END AS is_overdue_task,
    la.activity_date AS activity_date,
    la.activity_end_date AS activity_end_date,
    la.activity_start_datestamp AS activity_start_datestamp,
    la.activity_end_datestamp AS activity_end_datestamp,
    la.activity_completed_datestamp AS activity_completed_datestamp,
    la.activity_created_datestamp AS activity_created_datestamp,
    la.activity_last_modified_datestamp AS activity_last_modified_datestamp,
    la.activity_subject AS activity_subject,
    la.duration_in_minutes AS duration_in_minutes,
    la.call_type AS call_type,
    la.call_disposition AS call_disposition,
    la.call_duration_in_seconds AS call_duration_in_seconds,
    CASE
      WHEN la.activity_type = 'Task'
        AND COALESCE(la.is_activity_closed, FALSE)
        AND la.activity_completed_datestamp IS NOT NULL
        THEN GREATEST(
          DATE_DIFF(DATE(la.activity_completed_datestamp), DATE(la.activity_created_datestamp), DAY),
          0
        )
      ELSE NULL
    END AS task_days_to_complete,
    la.source_last_updated_at AS source_last_updated_at
  FROM
    lead_activities_union AS la
),
lead_activity_metrics AS (
  SELECT
    la.lead_id AS lead_id,
    COUNTIF(NOT COALESCE(la.is_deleted, FALSE)) AS activity_count,
    COUNTIF(
      NOT COALESCE(la.is_deleted, FALSE) AND COALESCE(la.is_activity_closed, FALSE)
    ) AS completed_activity_count,
    COUNTIF(
      NOT COALESCE(la.is_deleted, FALSE) AND NOT COALESCE(la.is_activity_closed, FALSE)
    ) AS open_activity_count,
    COUNTIF(
      NOT COALESCE(la.is_deleted, FALSE) AND COALESCE(la.is_overdue_task, FALSE)
    ) AS overdue_activity_count,
    COUNTIF(
      NOT COALESCE(la.is_deleted, FALSE) AND COALESCE(la.is_high_priority, FALSE)
    ) AS high_priority_activity_count,
    COUNTIF(
      NOT COALESCE(la.is_deleted, FALSE) AND COALESCE(la.is_activity_by_lead_owner, FALSE)
    ) AS owner_performed_activity_count,
    COUNTIF(
      NOT COALESCE(la.is_deleted, FALSE)
      AND la.activity_type = 'Event'
      AND COALESCE(la.is_activity_closed, FALSE)
    ) AS completed_event_count,
    COUNTIF(
      NOT COALESCE(la.is_deleted, FALSE)
      AND la.activity_type = 'Task'
      AND COALESCE(la.is_activity_closed, FALSE)
    ) AS completed_task_count,
    COUNTIF(
      NOT COALESCE(la.is_deleted, FALSE)
      AND COALESCE(la.is_call_activity, FALSE)
      AND COALESCE(la.is_activity_closed, FALSE)
    ) AS completed_call_count,
    COUNTIF(
      NOT COALESCE(la.is_deleted, FALSE)
      AND COALESCE(la.is_email_activity, FALSE)
      AND COALESCE(la.is_activity_closed, FALSE)
    ) AS completed_email_count,
    COALESCE(
      SUM(
        IF(
          NOT COALESCE(la.is_deleted, FALSE)
          AND la.activity_type = 'Event'
          AND COALESCE(la.is_activity_closed, FALSE),
          COALESCE(la.duration_in_minutes, 0),
          0
        )
      ),
      0
    ) AS total_event_duration_minutes,
    COALESCE(
      SUM(
        IF(
          NOT COALESCE(la.is_deleted, FALSE) AND COALESCE(la.is_call_activity, FALSE),
          COALESCE(la.call_duration_in_seconds, 0),
          0
        )
      ),
      0
    ) AS total_call_duration_seconds,
    COALESCE(
      SUM(
        IF(
          NOT COALESCE(la.is_deleted, FALSE),
          COALESCE(la.task_days_to_complete, 0),
          0
        )
      ),
      0
    ) AS total_task_days_to_complete,
    ROUND(
      AVG(IF(NOT COALESCE(la.is_deleted, FALSE), la.task_days_to_complete, NULL)),
      2
    ) AS avg_task_days_to_complete,
    MIN(
      IF(
        NOT COALESCE(la.is_deleted, FALSE)
        AND COALESCE(la.is_activity_closed, FALSE),
        IF(
          la.activity_type = 'Event',
          COALESCE(
            la.activity_start_datestamp,
            la.activity_completed_datestamp,
            TIMESTAMP(la.activity_date),
            la.activity_created_datestamp
          ),
          COALESCE(
            la.activity_completed_datestamp,
            TIMESTAMP(la.activity_date),
            la.activity_created_datestamp
          )
        ),
        NULL
      )
    ) AS lead_first_response_datestamp,
    MAX(
      IF(
        NOT COALESCE(la.is_deleted, FALSE)
        AND COALESCE(la.is_activity_closed, FALSE)
        AND COALESCE(
          la.activity_completed_datestamp,
          la.activity_end_datestamp,
          la.activity_start_datestamp,
          TIMESTAMP(la.activity_date)
        ) <= CURRENT_TIMESTAMP(),
        COALESCE(
          la.activity_completed_datestamp,
          la.activity_end_datestamp,
          la.activity_start_datestamp,
          TIMESTAMP(la.activity_date)
        ),
        NULL
      )
    ) AS lead_last_activity_datestamp,
    ARRAY_AGG(
      IF(
        NOT COALESCE(la.is_deleted, FALSE),
        STRUCT(
          la.activity_id AS activity_id,
          la.activity_type AS activity_type,
          la.activity_subtype AS activity_subtype,
          la.owner_id AS owner_id,
          la.activity_owner_name AS activity_owner_name,
          la.activity_owner_username AS activity_owner_username,
          la.is_activity_by_lead_owner AS is_activity_by_lead_owner,
          la.activity_priority AS activity_priority,
          la.is_high_priority AS is_high_priority,
          la.activity_status AS activity_status,
          la.is_activity_closed AS is_activity_closed,
          la.is_call_activity AS is_call_activity,
          la.is_email_activity AS is_email_activity,
          la.is_overdue_task AS is_overdue_task,
          la.activity_date AS activity_date,
          la.activity_end_date AS activity_end_date,
          la.activity_start_datestamp AS activity_start_datestamp,
          la.activity_end_datestamp AS activity_end_datestamp,
          la.activity_completed_datestamp AS activity_completed_datestamp,
          la.activity_created_datestamp AS activity_created_datestamp,
          la.activity_subject AS activity_subject,
          la.duration_in_minutes AS duration_in_minutes,
          la.call_type AS call_type,
          la.call_disposition AS call_disposition,
          la.call_duration_in_seconds AS call_duration_in_seconds,
          la.task_days_to_complete AS task_days_to_complete,
          la.is_deleted AS is_deleted
        ),
        NULL
      ) IGNORE NULLS
      ORDER BY IF(la.activity_date IS NULL, 1, 0) ASC, la.activity_date ASC, la.activity_created_datestamp ASC, la.activity_id ASC
    ) AS lead_activities,
    MAX(
      IFNULL(la.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00'))
    ) AS source_last_updated_at
  FROM
    lead_activities_enriched AS la
  GROUP BY
    la.lead_id
),
contact_role_metrics AS (
  SELECT
    ocr.opportunity_id AS opportunity_id,
    COUNTIF(NOT COALESCE(ocr.is_deleted, FALSE)) AS contact_role_count,
    COUNT(
      DISTINCT IF(NOT COALESCE(ocr.is_deleted, FALSE), ocr.contact_id, NULL)
    ) AS distinct_contact_count,
    LOGICAL_OR(
      NOT COALESCE(ocr.is_deleted, FALSE)
      AND UPPER(COALESCE(ocr.role, '')) IN (${sql_helper.formatFilterArray(decisionMakerRoles)})
    ) AS has_decision_maker_contact,
    ARRAY_AGG(
      IF(
        NOT COALESCE(ocr.is_deleted, FALSE),
        STRUCT(
          ocr.contact_id AS contact_id,
          ocr.contact_name AS contact_name,
          ocr.role AS role
        ),
        NULL
      ) IGNORE NULLS
      ORDER BY
        COALESCE(ocr.is_primary, FALSE) DESC,
        ocr.created_date ASC,
        ocr.opportunity_contact_role_id ASC
      LIMIT 1
    )[SAFE_OFFSET(0)] AS primary_role_contact,
    ARRAY_AGG(
      IF(
        NOT COALESCE(ocr.is_deleted, FALSE)
        AND UPPER(COALESCE(ocr.role, '')) IN (${sql_helper.formatFilterArray(decisionMakerRoles)}),
        STRUCT(
          ocr.contact_id AS contact_id,
          ocr.contact_name AS contact_name
        ),
        NULL
      ) IGNORE NULLS
      ORDER BY
        COALESCE(ocr.is_primary, FALSE) DESC,
        ocr.created_date ASC,
        ocr.opportunity_contact_role_id ASC
      LIMIT 1
    )[SAFE_OFFSET(0)] AS decision_maker_contact,
    ARRAY_AGG(
      DISTINCT IF(NOT COALESCE(ocr.is_deleted, FALSE), ocr.contact_id, NULL) IGNORE NULLS
    ) AS role_contact_ids,
    ARRAY_AGG(
      IF(
        NOT COALESCE(ocr.is_deleted, FALSE),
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
      IFNULL(ocr.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00'))
    ) AS source_last_updated_at
  FROM
    ${ctx.ref(moduleConfig.sources.sfdcOpportunities.datasetId, "opportunity_contact_roles")} AS ocr
  INNER JOIN
    changed_converted_opportunities AS changed_converted_opportunities
    ON ocr.opportunity_id = changed_converted_opportunities.opportunity_id
  GROUP BY
    ocr.opportunity_id
)
SELECT
  leads.lead_id AS lead_id,
  leads.is_deleted AS is_deleted,
  leads.master_record_id AS master_record_id,
  leads.salutation AS salutation,
  leads.first_name AS lead_first_name,
  leads.last_name AS lead_last_name,
  leads.name AS lead_name,
  leads.title AS title,
  leads.company AS company,
  leads.description AS lead_description,
  leads.street AS street,
  leads.city AS city,
  leads.state AS lead_state,
  leads.postal_code AS postal_code,
  leads.country AS lead_country,
  leads.latitude AS latitude,
  leads.longitude AS longitude,
  leads.geocode_accuracy AS geocode_accuracy,
  leads.phone AS phone,
  leads.email AS email,
  leads.website AS website,
  leads.photo_url AS photo_url,
  leads.email_bounced_reason AS email_bounced_reason,
  leads.email_bounced_date AS email_bounced_date,
  leads.individual_id AS individual_id,
  leads.has_privacy_hold AS has_privacy_hold,
  leads.jigsaw AS jigsaw,
  leads.jigsaw_contact_id AS jigsaw_contact_id,
  leads.lead_source AS lead_source,
  leads.status AS lead_status,
  leads.industry AS lead_industry,
  leads.rating AS lead_rating,
  CASE
    WHEN UPPER(COALESCE(leads.rating, '')) IN (${sql_helper.formatFilterArray(hotLeadRatings)})
      THEN TRUE
    ELSE FALSE
  END AS is_hot_lead,
  CASE
    WHEN UPPER(COALESCE(leads.status, '')) IN (${sql_helper.formatFilterArray(unqualifiedLeadStatuses)})
      THEN TRUE
    ELSE FALSE
  END AS is_unqualified_lead,
  leads.is_priority_record AS is_priority_record,
  leads.is_unread_by_owner AS is_unread_by_owner,
  leads.annual_revenue AS annual_revenue,
  leads.annual_revenue_corporate_currency AS annual_revenue_corporate_currency,
  leads.number_of_employees AS number_of_employees,
  leads.record_type_id AS lead_record_type_id,
  lead_record_types.name AS lead_record_type_name,
  leads.owner_id AS lead_owner_id,
  leads.owner_name AS lead_owner_name,
  leads.owner_username AS lead_owner_username,
  leads.created_by_id AS created_by_id,
  leads.last_modified_by_id AS last_modified_by_id,
  leads.created_date AS lead_created_datestamp,
  leads.last_modified_date AS lead_last_modified_datestamp,
  leads.last_activity_date AS lead_last_activity_date,
  leads.last_viewed_date AS lead_last_viewed_datestamp,
  leads.last_referenced_date AS lead_last_referenced_datestamp,
  leads.is_converted AS is_converted,
  leads.converted_date AS lead_converted_date,
  lead_activity_metrics.lead_first_response_datestamp AS lead_first_response_datestamp,
  lead_activity_metrics.lead_last_activity_datestamp AS lead_last_activity_datestamp,
  CASE
    WHEN lead_activity_metrics.lead_first_response_datestamp IS NOT NULL
      AND leads.created_date IS NOT NULL
      THEN ROUND(
        GREATEST(
          TIMESTAMP_DIFF(
            lead_activity_metrics.lead_first_response_datestamp,
            leads.created_date,
            MINUTE
          ) / 60.0,
          0
        ),
        2
      )
    ELSE NULL
  END AS lead_response_time_hours,
  CASE
    WHEN lead_activity_metrics.lead_first_response_datestamp IS NOT NULL
      AND leads.created_date IS NOT NULL
      THEN GREATEST(
        DATE_DIFF(
          DATE(lead_activity_metrics.lead_first_response_datestamp),
          DATE(leads.created_date),
          DAY
        ),
        0
      )
    ELSE NULL
  END AS lead_response_time_days,
  CASE
    WHEN lead_activity_metrics.lead_first_response_datestamp IS NOT NULL
      AND leads.created_date IS NOT NULL
      THEN GREATEST(
        TIMESTAMP_DIFF(
          lead_activity_metrics.lead_first_response_datestamp,
          leads.created_date,
          MINUTE
        ) / 60.0,
        0
      ) <= ${slaResponseHoursThreshold}
    WHEN leads.created_date IS NOT NULL
      AND NOT COALESCE(leads.is_converted, FALSE)
      AND NOT COALESCE(leads.is_deleted, FALSE)
      AND UPPER(COALESCE(leads.status, '')) NOT IN (${sql_helper.formatFilterArray(unqualifiedLeadStatuses)})
      AND TIMESTAMP_DIFF(CURRENT_TIMESTAMP(), leads.created_date, MINUTE) / 60.0 > ${slaResponseHoursThreshold}
      THEN FALSE
    ELSE CAST(NULL AS BOOL)
  END AS is_within_response_sla,
  CASE
    WHEN leads.is_converted AND leads.converted_date IS NOT NULL
      THEN GREATEST(DATE_DIFF(leads.converted_date, DATE(leads.created_date), DAY), 0)
    ELSE NULL
  END AS lead_conversion_cycle_days,
  CASE
    WHEN leads.is_converted AND leads.converted_date IS NOT NULL
      THEN GREATEST(DATE_DIFF(leads.converted_date, DATE(leads.created_date), DAY), 0)
    ELSE GREATEST(DATE_DIFF(CURRENT_DATE(), DATE(leads.created_date), DAY), 0)
  END AS lead_age_days,
  CASE
    WHEN NOT COALESCE(leads.is_converted, FALSE)
      AND UPPER(COALESCE(leads.status, '')) NOT IN (${sql_helper.formatFilterArray(unqualifiedLeadStatuses)})
      THEN GREATEST(
        DATE_DIFF(
          CURRENT_DATE(),
          COALESCE(
            DATE(lead_activity_metrics.lead_last_activity_datestamp),
            IF(leads.last_activity_date <= CURRENT_DATE(), leads.last_activity_date, NULL)
          ),
          DAY
        ),
        0
      )
    ELSE NULL
  END AS days_since_lead_last_activity,
  CASE
    WHEN NOT COALESCE(leads.is_converted, FALSE)
      AND UPPER(COALESCE(leads.status, '')) NOT IN (${sql_helper.formatFilterArray(unqualifiedLeadStatuses)})
      AND (
        COALESCE(
          DATE(lead_activity_metrics.lead_last_activity_datestamp),
          IF(leads.last_activity_date <= CURRENT_DATE(), leads.last_activity_date, NULL)
        ) IS NULL
        OR GREATEST(
          DATE_DIFF(
            CURRENT_DATE(),
            COALESCE(
              DATE(lead_activity_metrics.lead_last_activity_datestamp),
              IF(leads.last_activity_date <= CURRENT_DATE(), leads.last_activity_date, NULL)
            ),
            DAY
          ),
          0
        ) > ${neglectedLeadDaysThreshold}
      )
      AND DATE_DIFF(CURRENT_DATE(), DATE(leads.created_date), DAY) > ${neglectedLeadDaysThreshold}
      THEN TRUE
    ELSE FALSE
  END AS is_neglected_lead,
  COALESCE(lead_activity_metrics.activity_count, 0) AS activity_count,
  COALESCE(lead_activity_metrics.completed_activity_count, 0) AS completed_activity_count,
  COALESCE(lead_activity_metrics.open_activity_count, 0) AS open_activity_count,
  COALESCE(lead_activity_metrics.overdue_activity_count, 0) AS overdue_activity_count,
  COALESCE(lead_activity_metrics.high_priority_activity_count, 0) AS high_priority_activity_count,
  COALESCE(lead_activity_metrics.owner_performed_activity_count, 0) AS owner_performed_activity_count,
  COALESCE(lead_activity_metrics.completed_event_count, 0) AS completed_event_count,
  COALESCE(lead_activity_metrics.completed_task_count, 0) AS completed_task_count,
  COALESCE(lead_activity_metrics.completed_call_count, 0) AS completed_call_count,
  COALESCE(lead_activity_metrics.completed_email_count, 0) AS completed_email_count,
  COALESCE(lead_activity_metrics.total_event_duration_minutes, 0) AS total_event_duration_minutes,
  COALESCE(lead_activity_metrics.total_call_duration_seconds, 0) AS total_call_duration_seconds,
  COALESCE(lead_activity_metrics.total_task_days_to_complete, 0) AS total_task_days_to_complete,
  lead_activity_metrics.avg_task_days_to_complete AS avg_task_days_to_complete,
  COALESCE(
    leads.converted_account_id,
    IF(NOT COALESCE(opportunities.is_deleted, FALSE), opportunities.account_id, NULL)
  ) AS converted_account_id,
  IF(
    accounts.account_id IS NOT NULL AND NOT COALESCE(accounts.is_deleted, FALSE),
    COALESCE(
      accounts.name,
      leads.converted_account_name,
      IF(NOT COALESCE(opportunities.is_deleted, FALSE), opportunities.account_name, NULL)
    ),
    NULL
  ) AS converted_account_name,
  IF(NOT COALESCE(accounts.is_deleted, FALSE), accounts.type, NULL) AS converted_account_type,
  IF(NOT COALESCE(accounts.is_deleted, FALSE), accounts.industry, NULL) AS converted_account_industry,
  IF(NOT COALESCE(accounts.is_deleted, FALSE), accounts.billing_country, NULL) AS converted_account_billing_country,
  IF(NOT COALESCE(accounts.is_deleted, FALSE), accounts.owner_id, NULL) AS converted_account_owner_id,
  COALESCE(
    leads.converted_contact_id,
    IF(
      contacts.contact_id IS NOT NULL AND NOT COALESCE(contacts.is_deleted, FALSE),
      COALESCE(
        IF(NOT COALESCE(opportunities.is_deleted, FALSE), opportunities.contact_id, NULL),
        IF(
          NOT COALESCE(opportunities.is_deleted, FALSE),
          contact_role_metrics.primary_role_contact.contact_id,
          NULL
        ),
        contacts.contact_id
      ),
      NULL
    )
  ) AS converted_contact_id,
  CASE
    WHEN contacts.contact_id IS NULL OR COALESCE(contacts.is_deleted, FALSE)
      THEN NULL
    WHEN leads.converted_contact_id IS NOT NULL
      THEN COALESCE(contacts.name, leads.converted_contact_name)
    WHEN NOT COALESCE(opportunities.is_deleted, FALSE) AND opportunities.contact_id IS NOT NULL
      THEN COALESCE(contacts.name, opportunities.contact_name)
    WHEN NOT COALESCE(opportunities.is_deleted, FALSE)
      THEN COALESCE(contacts.name, contact_role_metrics.primary_role_contact.contact_name)
    ELSE contacts.name
  END AS converted_contact_name,
  IF(NOT COALESCE(contacts.is_deleted, FALSE), contacts.title, NULL) AS converted_contact_title,
  IF(NOT COALESCE(contacts.is_deleted, FALSE), contacts.department, NULL) AS converted_contact_department,
  IF(NOT COALESCE(contacts.is_deleted, FALSE), contacts.email, NULL) AS converted_contact_email,
  IF(NOT COALESCE(contacts.is_deleted, FALSE), contacts.phone, NULL) AS converted_contact_phone,
  CASE
    WHEN leads.converted_contact_id IS NOT NULL
      AND contacts.contact_id IS NOT NULL
      AND NOT COALESCE(contacts.is_deleted, FALSE)
      AND opportunities.opportunity_id IS NOT NULL
      AND NOT COALESCE(opportunities.is_deleted, FALSE)
      AND (
        leads.converted_contact_id = opportunities.contact_id
        OR leads.converted_contact_id IN UNNEST(contact_role_metrics.role_contact_ids)
      )
      THEN TRUE
    ELSE FALSE
  END AS is_converted_contact_in_buying_committee,
  IF(NOT COALESCE(opportunities.is_deleted, FALSE), opportunities.opportunity_id, NULL) AS opportunity_id,
  IF(
    opportunities.opportunity_id IS NOT NULL AND NOT COALESCE(opportunities.is_deleted, FALSE),
    COALESCE(opportunities.name, leads.converted_opportunity_name),
    NULL
  ) AS opportunity_name,
  IF(NOT COALESCE(opportunities.is_deleted, FALSE), opportunities.record_type_id, NULL) AS opportunity_record_type_id,
  IF(NOT COALESCE(opportunities.is_deleted, FALSE), opportunity_record_types.name, NULL) AS opportunity_record_type_name,
  IF(NOT COALESCE(opportunities.is_deleted, FALSE), opportunities.type, NULL) AS opportunity_type,
  IF(NOT COALESCE(opportunities.is_deleted, FALSE), opportunities.stage_name, NULL) AS opportunity_stage_name,
  IF(NOT COALESCE(opportunities.is_deleted, FALSE), opportunities.forecast_category, NULL) AS forecast_category,
  IF(NOT COALESCE(opportunities.is_deleted, FALSE), opportunities.forecast_category_name, NULL) AS forecast_category_name,
  IF(NOT COALESCE(opportunities.is_deleted, FALSE), opportunities.probability, NULL) AS opportunity_probability,
  IF(NOT COALESCE(opportunities.is_deleted, FALSE), opportunities.is_closed, NULL) AS is_opportunity_closed,
  IF(NOT COALESCE(opportunities.is_deleted, FALSE), opportunities.is_won, NULL) AS is_opportunity_won,
  IF(NOT COALESCE(opportunities.is_deleted, FALSE), opportunities.owner_id, NULL) AS opportunity_owner_id,
  IF(NOT COALESCE(opportunities.is_deleted, FALSE), opportunities.owner_name, NULL) AS opportunity_owner_name,
  IF(NOT COALESCE(opportunities.is_deleted, FALSE), opportunities.owner_username, NULL) AS opportunity_owner_username,
  IF(NOT COALESCE(opportunities.is_deleted, FALSE), opportunities.close_date, NULL) AS opportunity_close_date,
  IF(NOT COALESCE(opportunities.is_deleted, FALSE), opportunities.created_date, NULL) AS opportunity_created_datestamp,
  IF(NOT COALESCE(opportunities.is_deleted, FALSE), opportunities.last_activity_date, NULL) AS opportunity_last_activity_date,
  IF(NOT COALESCE(opportunities.is_deleted, FALSE), opportunities.push_count, NULL) AS opportunity_push_count,
  IF(NOT COALESCE(opportunities.is_deleted, FALSE), opportunities.has_overdue_task, NULL) AS opportunity_has_overdue_task,
  IF(
    NOT COALESCE(opportunities.is_deleted, FALSE),
    COALESCE(contact_role_metrics.contact_role_count, 0),
    0
  ) AS opportunity_contact_role_count,
  IF(
    NOT COALESCE(opportunities.is_deleted, FALSE),
    COALESCE(contact_role_metrics.distinct_contact_count, 0),
    0
  ) AS opportunity_distinct_contact_count,
  IF(
    NOT COALESCE(opportunities.is_deleted, FALSE),
    COALESCE(contact_role_metrics.has_decision_maker_contact, FALSE),
    FALSE
  ) AS opportunity_has_decision_maker,
  IF(
    NOT COALESCE(opportunities.is_deleted, FALSE),
    contact_role_metrics.decision_maker_contact.contact_name,
    NULL
  ) AS opportunity_decision_maker_name,
  CASE
    WHEN opportunities.opportunity_id IS NOT NULL
      AND NOT COALESCE(opportunities.is_deleted, FALSE)
      AND NOT opportunities.is_closed
      AND COALESCE(contact_role_metrics.distinct_contact_count, 0) <= ${singleThreadedContactThreshold}
      THEN TRUE
    ELSE FALSE
  END AS is_single_threaded_opportunity,
  IF(NOT COALESCE(opportunities.is_deleted, FALSE), opportunities.amount, NULL) AS total_sale_amount,
  COALESCE(
    IF(NOT COALESCE(opportunities.is_deleted, FALSE), opportunities.currency_iso_code, NULL),
    leads.currency_iso_code
  ) AS currency_iso_code,
  COALESCE(
    IF(NOT COALESCE(opportunities.is_deleted, FALSE), opportunities.corporate_currency_code, NULL),
    leads.corporate_currency_code
  ) AS corporate_currency_code,
  SAFE_DIVIDE(
    1,
    COALESCE(dated_conversion_rates.conversion_rate, currency_types.conversion_rate)
  ) AS currency_exchange_rate,
  COALESCE(
    IF(NOT COALESCE(opportunities.is_deleted, FALSE), opportunities.close_date, NULL),
    leads.converted_date,
    CURRENT_DATE()
  ) AS currency_conversion_date,
  IF(
    NOT COALESCE(opportunities.is_deleted, FALSE),
    opportunities.amount_corporate_currency,
    NULL
  ) AS total_sale_amount_corporate_currency,
  IF(
    NOT COALESCE(opportunities.is_deleted, FALSE),
    ROUND(opportunities.amount * (opportunities.probability / 100), 2),
    NULL
  ) AS opportunity_expected_value,
  IF(
    NOT COALESCE(opportunities.is_deleted, FALSE),
    ROUND(
      opportunities.amount_corporate_currency * (opportunities.probability / 100),
      2
    ),
    NULL
  ) AS opportunity_expected_value_corporate_currency,
  DATE(leads.created_date) AS lead_created_date,
  leads.week_of_created_date AS lead_created_week,
  leads.month_of_created_date AS lead_created_month,
  leads.quarter_of_created_date AS lead_created_quarter,
  leads.year_of_created_date AS lead_created_year,
  leads.week_of_converted_date AS lead_converted_week,
  leads.month_of_converted_date AS lead_converted_month,
  leads.quarter_of_converted_date AS lead_converted_quarter,
  leads.year_of_converted_date AS lead_converted_year,
  IF(NOT COALESCE(opportunities.is_deleted, FALSE), DATE(opportunities.created_date), NULL) AS opportunity_created_date,
  IF(NOT COALESCE(opportunities.is_deleted, FALSE), opportunities.week_of_created_date, NULL) AS opportunity_created_week,
  IF(NOT COALESCE(opportunities.is_deleted, FALSE), opportunities.month_of_created_date, NULL) AS opportunity_created_month,
  IF(NOT COALESCE(opportunities.is_deleted, FALSE), opportunities.quarter_of_created_date, NULL) AS opportunity_created_quarter,
  IF(NOT COALESCE(opportunities.is_deleted, FALSE), opportunities.year_of_created_date, NULL) AS opportunity_created_year,
  IF(NOT COALESCE(opportunities.is_deleted, FALSE), opportunities.week_of_close_date, NULL) AS opportunity_closed_week,
  IF(NOT COALESCE(opportunities.is_deleted, FALSE), opportunities.month_of_close_date, NULL) AS opportunity_closed_month,
  IF(NOT COALESCE(opportunities.is_deleted, FALSE), opportunities.quarter_of_close_date, NULL) AS opportunity_closed_quarter,
  IF(NOT COALESCE(opportunities.is_deleted, FALSE), opportunities.year_of_close_date, NULL) AS opportunity_closed_year,
  lead_activity_metrics.lead_activities AS lead_activities,
  IF(
    NOT COALESCE(opportunities.is_deleted, FALSE),
    contact_role_metrics.opportunity_contact_roles,
    NULL
  ) AS opportunity_contact_roles,
  GREATEST(
    IFNULL(leads.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(lead_activity_metrics.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(opportunities.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(contact_role_metrics.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(accounts.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(contacts.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(lead_record_types.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(opportunity_record_types.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(dated_conversion_rates.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(currency_types.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')),
    -- Advance recomputed siblings' source_last_updated_at when Leads join or update on the same Contact (stateless 1:1 parity with full refresh).
    IFNULL(converted_contact_watermarks.max_contact_lead_updated_at, TIMESTAMP('1900-01-01 00:00:00+00'))
  ) AS source_last_updated_at,
  CURRENT_TIMESTAMP() AS bq_loaded_at
FROM
  ${ctx.ref(moduleConfig.sources.sfdcLeads.datasetId, "leads")} AS leads
INNER JOIN
  changed_leads AS changed_leads
  ON leads.lead_id = changed_leads.lead_id
LEFT JOIN
  lead_activity_metrics AS lead_activity_metrics
  ON leads.lead_id = lead_activity_metrics.lead_id
LEFT JOIN
  converted_contact_watermarks AS converted_contact_watermarks
  ON COALESCE(leads.is_converted, FALSE)
  AND leads.converted_contact_id = converted_contact_watermarks.converted_contact_id
LEFT JOIN
  ${ctx.ref(moduleConfig.sources.sfdcOpportunities.datasetId, "opportunities")} AS opportunities
  ON leads.converted_opportunity_id = opportunities.opportunity_id
LEFT JOIN
  contact_role_metrics AS contact_role_metrics
  ON opportunities.opportunity_id = contact_role_metrics.opportunity_id
LEFT JOIN
  ${ctx.ref(moduleConfig.sources.sfdcAccounts.datasetId, "accounts")} AS accounts
  ON COALESCE(
    leads.converted_account_id,
    IF(NOT COALESCE(opportunities.is_deleted, FALSE), opportunities.account_id, NULL)
  ) = accounts.account_id
LEFT JOIN
  ${ctx.ref(moduleConfig.sources.sfdcContacts.datasetId, "contacts")} AS contacts
  ON COALESCE(
    leads.converted_contact_id,
    IF(NOT COALESCE(opportunities.is_deleted, FALSE), opportunities.contact_id, NULL),
    IF(
      NOT COALESCE(opportunities.is_deleted, FALSE),
      contact_role_metrics.primary_role_contact.contact_id,
      NULL
    )
  ) = contacts.contact_id
LEFT JOIN
  ${ctx.ref(moduleConfig.sources.sfdcConfiguration.datasetId, "record_types")} AS lead_record_types
  ON leads.record_type_id = lead_record_types.record_type_id
LEFT JOIN
  ${ctx.ref(moduleConfig.sources.sfdcConfiguration.datasetId, "record_types")} AS opportunity_record_types
  ON IF(NOT COALESCE(opportunities.is_deleted, FALSE), opportunities.record_type_id, NULL) = opportunity_record_types.record_type_id
LEFT JOIN
  deduplicated_dated_conversion_rates AS dated_conversion_rates
  ON COALESCE(
    IF(NOT COALESCE(opportunities.is_deleted, FALSE), opportunities.currency_iso_code, NULL),
    leads.currency_iso_code
  ) = dated_conversion_rates.iso_code
  AND COALESCE(
    IF(NOT COALESCE(opportunities.is_deleted, FALSE), opportunities.close_date, NULL),
    leads.converted_date,
    CURRENT_DATE()
  ) >= dated_conversion_rates.start_date
  AND COALESCE(
    IF(NOT COALESCE(opportunities.is_deleted, FALSE), opportunities.close_date, NULL),
    leads.converted_date,
    CURRENT_DATE()
  ) < dated_conversion_rates.next_start_date
LEFT JOIN
  deduplicated_currency_types AS currency_types
  ON COALESCE(
    IF(NOT COALESCE(opportunities.is_deleted, FALSE), opportunities.currency_iso_code, NULL),
    leads.currency_iso_code
  ) = currency_types.iso_code
`
);

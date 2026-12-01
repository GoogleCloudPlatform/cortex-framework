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

const DEFAULT_MEDIUM_PRIORITY_VALUES = ["MEDIUM"];
const DEFAULT_LOW_PRIORITY_VALUES = ["LOW"];

const filters = tableConfig.filters || {};
const configuredMediumPriorityValues =
  Array.isArray(filters.medium_priority_values) &&
  filters.medium_priority_values.length > 0
    ? filters.medium_priority_values
    : DEFAULT_MEDIUM_PRIORITY_VALUES;
const mediumPriorityValues = configuredMediumPriorityValues.map((v) =>
  String(v).toUpperCase()
);
const configuredLowPriorityValues =
  Array.isArray(filters.low_priority_values) &&
  filters.low_priority_values.length > 0
    ? filters.low_priority_values
    : DEFAULT_LOW_PRIORITY_VALUES;
const lowPriorityValues = configuredLowPriorityValues.map((v) =>
  String(v).toUpperCase()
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
SELECT
  TO_HEX(
    SHA256(
      TO_JSON_STRING(
        STRUCT(
          case_management.case_origin AS case_origin,
          case_management.case_priority AS case_priority,
          case_management.case_type AS case_type,
          case_management.case_reason AS case_reason,
          case_management.case_record_type_name AS case_record_type_name,
          case_management.case_owner_id AS case_owner_id,
          IF(case_management.is_agent_assigned, case_management.case_owner_id, NULL) AS case_owner_agent_id,
          case_management.account_type AS account_type,
          case_management.account_industry AS account_industry,
          case_management.account_billing_country AS account_billing_country,
          DATE_TRUNC(case_management.case_created_date, MONTH) AS case_created_date,
          case_management.case_created_month AS case_created_month,
          case_management.case_created_quarter AS case_created_quarter,
          case_management.case_created_year AS case_created_year
        )
      )
    )
  ) AS overview_id,
  case_management.case_origin AS case_origin,
  case_management.case_priority AS case_priority,
  case_management.case_type AS case_type,
  case_management.case_reason AS case_reason,
  case_management.case_record_type_name AS case_record_type_name,
  case_management.case_owner_id AS case_owner_id,
  ANY_VALUE(case_management.case_owner_name) AS case_owner_name,
  IF(case_management.is_agent_assigned, case_management.case_owner_id, NULL) AS case_owner_agent_id,
  case_management.account_type AS account_type,
  case_management.account_industry AS account_industry,
  case_management.account_billing_country AS account_billing_country,
  DATE_TRUNC(case_management.case_created_date, MONTH) AS case_created_date,
  case_management.case_created_month AS case_created_month,
  case_management.case_created_quarter AS case_created_quarter,
  case_management.case_created_year AS case_created_year,
  COUNT(case_management.case_id) AS num_of_created_cases,
  COUNTIF(case_management.is_agent_assigned) AS num_of_assigned_cases,
  COUNTIF(NOT case_management.is_case_closed) AS num_of_open_cases,
  COUNTIF(case_management.is_case_closed) AS num_of_closed_cases,
  COUNTIF(case_management.first_agent_response_datestamp IS NOT NULL) AS num_of_responded_cases,
  COUNTIF(
    NOT case_management.is_case_closed AND case_management.is_case_escalated
  ) AS num_of_open_escalated_cases,
  COUNTIF(
    NOT case_management.is_case_closed AND case_management.is_high_priority_case
  ) AS num_of_open_high_priority_cases,
  COUNTIF(
    NOT case_management.is_case_closed
    AND UPPER(COALESCE(case_management.case_priority, '')) IN (${sql_helper.formatFilterArray(mediumPriorityValues)})
  ) AS num_of_open_medium_priority_cases,
  COUNTIF(
    NOT case_management.is_case_closed
    AND UPPER(COALESCE(case_management.case_priority, '')) IN (${sql_helper.formatFilterArray(lowPriorityValues)})
  ) AS num_of_open_low_priority_cases,
  COUNTIF(
    NOT case_management.is_case_closed AND NOT case_management.is_agent_assigned
  ) AS num_of_open_unassigned_cases,
  COUNTIF(
    case_management.is_case_closed AND case_management.is_high_priority_case
  ) AS num_of_closed_high_priority_cases,
  COUNTIF(
    case_management.is_case_closed
    AND UPPER(COALESCE(case_management.case_priority, '')) IN (${sql_helper.formatFilterArray(mediumPriorityValues)})
  ) AS num_of_closed_medium_priority_cases,
  COUNTIF(
    case_management.is_case_closed
    AND UPPER(COALESCE(case_management.case_priority, '')) IN (${sql_helper.formatFilterArray(lowPriorityValues)})
  ) AS num_of_closed_low_priority_cases,
  SUM(
    IF(NOT case_management.is_case_closed, case_management.case_age_days, 0)
  ) AS total_case_age,
  SUM(
    COALESCE(case_management.case_resolution_days, 0)
  ) AS total_case_resolution_time,
  ROUND(
    SUM(COALESCE(case_management.case_resolution_hours, 0)),
    2
  ) AS total_case_resolution_hours,
  SUM(
    IF(
      case_management.is_case_closed AND case_management.is_high_priority_case,
      COALESCE(case_management.case_resolution_days, 0),
      0
    )
  ) AS total_high_priority_case_resolution_time,
  ROUND(
    SUM(
      IF(
        case_management.is_case_closed AND case_management.is_high_priority_case,
        COALESCE(case_management.case_resolution_hours, 0),
        0
      )
    ),
    2
  ) AS total_high_priority_case_resolution_hours,
  ROUND(
    SUM(COALESCE(case_management.first_response_hours, 0)),
    2
  ) AS total_first_response_hours,
  SUM(
    IF(
      case_management.is_case_closed,
      case_management.total_customer_touchpoint_count,
      0
    )
  ) AS total_closed_case_touchpoints,
  ROUND(
    SAFE_DIVIDE(
      COUNTIF(case_management.is_case_closed) * 100.0,
      NULLIF(COUNT(case_management.case_id), 0)
    ),
    2
  ) AS case_resolution_rate_percentage,
  ROUND(
    SAFE_DIVIDE(
      COUNTIF(case_management.is_first_contact_resolved) * 100.0,
      NULLIF(COUNTIF(case_management.is_case_closed), 0)
    ),
    2
  ) AS first_contact_resolution_rate_percentage,
  ROUND(
    SAFE_DIVIDE(
      COUNTIF(
        case_management.is_case_closed
        AND NOT case_management.is_resolution_sla_breached
      ) * 100.0,
      NULLIF(
        COUNTIF(
          case_management.is_case_closed
          OR case_management.is_resolution_sla_breached
        ),
        0
      )
    ),
    2
  ) AS sla_compliance_rate_percentage,
  ROUND(
    SAFE_DIVIDE(
      COUNTIF(
        case_management.first_agent_response_datestamp IS NOT NULL
        AND NOT case_management.is_first_response_sla_breached
      ) * 100.0,
      NULLIF(
        COUNTIF(
          case_management.first_agent_response_datestamp IS NOT NULL
          OR case_management.is_first_response_sla_breached
        ),
        0
      )
    ),
    2
  ) AS first_response_sla_compliance_rate_percentage,
  ROUND(
    SAFE_DIVIDE(
      COUNTIF(case_management.is_case_escalated) * 100.0,
      NULLIF(COUNT(case_management.case_id), 0)
    ),
    2
  ) AS case_escalation_rate_percentage,
  ROUND(
    SAFE_DIVIDE(
      COUNTIF(case_management.is_reopened_case) * 100.0,
      NULLIF(
        COUNTIF(
          case_management.is_case_closed
          OR case_management.is_reopened_case
        ),
        0
      )
    ),
    2
  ) AS case_reopen_rate_percentage,
  AVG(case_management.case_resolution_days) AS avg_case_resolution_days,
  AVG(case_management.case_resolution_hours) AS avg_case_resolution_hours,
  AVG(
    IF(
      case_management.is_case_closed AND case_management.is_high_priority_case,
      case_management.case_resolution_hours,
      NULL
    )
  ) AS avg_high_priority_case_resolution_hours,
  AVG(case_management.first_response_hours) AS avg_first_response_hours,
  AVG(
    IF(
      case_management.is_case_closed,
      CAST(case_management.total_customer_touchpoint_count AS NUMERIC),
      NULL
    )
  ) AS avg_touchpoints_per_closed_case,
  COUNTIF(case_management.is_first_contact_resolved) AS num_of_first_contact_resolved_cases,
  SUM(case_management.case_comment_count) AS total_case_comments,
  SUM(case_management.published_comment_count) AS total_published_case_comments,
  SUM(case_management.internal_comment_count) AS total_internal_case_comments,
  AVG(CAST(case_management.case_comment_count AS NUMERIC)) AS avg_comments_per_case,
  SUM(case_management.email_message_count) AS total_case_emails,
  SUM(case_management.inbound_email_count) AS total_inbound_case_emails,
  SUM(case_management.outbound_email_count) AS total_outbound_case_emails,
  AVG(CAST(case_management.email_message_count AS NUMERIC)) AS avg_emails_per_case,
  COUNTIF(case_management.is_awaiting_agent_reply) AS num_of_open_cases_awaiting_agent_reply,
  COUNTIF(
    NOT case_management.is_case_closed
    AND case_management.first_agent_response_datestamp IS NULL
  ) AS num_of_unresponded_open_cases,
  AVG(
    IF(
      NOT case_management.is_case_closed,
      CAST(case_management.case_age_days AS NUMERIC),
      NULL
    )
  ) AS avg_open_case_age_days,
  COUNTIF(case_management.is_stale_open_case) AS num_of_stale_open_cases,
  COUNTIF(case_management.is_first_response_sla_breached) AS num_of_first_response_sla_breached_cases,
  COUNTIF(case_management.is_resolution_sla_breached) AS num_of_resolution_sla_breached_cases,
  COUNTIF(case_management.is_reopened_case) AS num_of_reopened_cases,
  SUM(case_management.reopen_count) AS total_case_reopens,
  COUNTIF(case_management.is_reassigned_case) AS num_of_reassigned_cases,
  SUM(case_management.owner_change_count) AS total_owner_reassignments,
  MAX(case_management.source_last_updated_at) AS source_last_updated_at,
  CURRENT_TIMESTAMP() AS bq_loaded_at
FROM
  ${ctx.ref(moduleConfig.targetDatasetId, "case_management")} AS case_management
WHERE
  NOT COALESCE(case_management.is_deleted, FALSE)
GROUP BY
  overview_id,
  case_management.case_origin,
  case_management.case_priority,
  case_management.case_type,
  case_management.case_reason,
  case_management.case_record_type_name,
  case_management.case_owner_id,
  case_owner_agent_id,
  case_management.account_type,
  case_management.account_industry,
  case_management.account_billing_country,
  case_created_date,
  case_management.case_created_month,
  case_management.case_created_quarter,
  case_management.case_created_year
`
);

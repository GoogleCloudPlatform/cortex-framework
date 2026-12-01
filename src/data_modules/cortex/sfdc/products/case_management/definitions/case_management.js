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

const DEFAULT_HIGH_PRIORITY_VALUES = ["HIGH", "CRITICAL"];
const DEFAULT_ESCALATED_STATUS_VALUES = ["ESCALATED"];
const DEFAULT_CLOSED_STATUS_VALUES = ["CLOSED"];
const DEFAULT_REOPENED_STATUS_VALUES = ["REOPENED"];
const DEFAULT_WAITING_ON_CUSTOMER_STATUS_VALUES = [
  "WAITING ON CUSTOMER",
  "PENDING CUSTOMER"
];

const filters = tableConfig.filters || {};
const staleCaseDaysThreshold = sql_helper.resolveFiniteNumber(
  filters.stale_case_days_threshold,
  7
);
const firstResponseSlaHoursThreshold = sql_helper.resolveFiniteNumber(
  filters.first_response_sla_hours_threshold,
  24
);
const highPriorityResolutionSlaHoursThreshold = sql_helper.resolveFiniteNumber(
  filters.high_priority_resolution_sla_hours_threshold,
  24
);
const resolutionSlaDaysThreshold = sql_helper.resolveFiniteNumber(
  filters.resolution_sla_days_threshold,
  5
);
const configuredHighPriorityValues =
  Array.isArray(filters.high_priority_values) &&
  filters.high_priority_values.length > 0
    ? filters.high_priority_values
    : DEFAULT_HIGH_PRIORITY_VALUES;
const highPriorityValues = configuredHighPriorityValues.map((v) =>
  String(v).toUpperCase()
);
const configuredEscalatedStatusValues =
  Array.isArray(filters.escalated_status_values) &&
  filters.escalated_status_values.length > 0
    ? filters.escalated_status_values
    : DEFAULT_ESCALATED_STATUS_VALUES;
const escalatedStatusValues = configuredEscalatedStatusValues.map((v) =>
  String(v).toUpperCase()
);
const configuredClosedStatusValues =
  Array.isArray(filters.closed_status_values) &&
  filters.closed_status_values.length > 0
    ? filters.closed_status_values
    : DEFAULT_CLOSED_STATUS_VALUES;
const closedStatusValues = configuredClosedStatusValues.map((v) =>
  String(v).toUpperCase()
);
const configuredReopenedStatusValues =
  Array.isArray(filters.reopened_status_values) &&
  filters.reopened_status_values.length > 0
    ? filters.reopened_status_values
    : DEFAULT_REOPENED_STATUS_VALUES;
const reopenedStatusValues = configuredReopenedStatusValues.map((v) =>
  String(v).toUpperCase()
);
const configuredWaitingOnCustomerStatusValues =
  Array.isArray(filters.waiting_on_customer_status_values) &&
  filters.waiting_on_customer_status_values.length > 0
    ? filters.waiting_on_customer_status_values
    : DEFAULT_WAITING_ON_CUSTOMER_STATUS_VALUES;
const waitingOnCustomerStatusValues =
  configuredWaitingOnCustomerStatusValues.map((v) =>
    String(v).toUpperCase()
  );

const publishConfig = publish_config.getPublishConfig(
  materializationType,
  tableConfig,
  moduleConfig,
  [
    "case_id"
  ]
);

publisher.publish(moduleContext.moduleId + "_" + tableConfig.tableName, publishConfig).query(
  (ctx) => `
WITH changed_cases AS (
  ${ctx.when(
    ctx.incremental(),
    `SELECT DISTINCT
    cases.case_id AS case_id
  FROM
    ${ctx.ref(moduleConfig.sources.sfdcCases.datasetId, "cases")} AS cases
  LEFT JOIN
    ${ctx.ref(moduleConfig.sources.sfdcAccounts.datasetId, "accounts")} AS accounts
    ON cases.account_id = accounts.account_id
  LEFT JOIN
    ${ctx.ref(moduleConfig.sources.sfdcContacts.datasetId, "contacts")} AS contacts
    ON cases.contact_id = contacts.contact_id
  LEFT JOIN
    ${ctx.ref(moduleConfig.sources.sfdcConfiguration.datasetId, "record_types")} AS record_types
    ON cases.record_type_id = record_types.record_type_id
  LEFT JOIN
    ${ctx.ref(moduleConfig.sources.sfdcConfiguration.datasetId, "groups")} AS owner_groups
    ON cases.owner_id = owner_groups.group_id
  WHERE
    (${incremental.getFilter(ctx, [
      "cases.source_last_updated_at",
      "accounts.source_last_updated_at",
      "contacts.source_last_updated_at",
      "record_types.source_last_updated_at",
      "owner_groups.source_last_updated_at"
    ])} OR (NOT COALESCE(cases.is_closed, FALSE) AND NOT COALESCE(cases.is_deleted, FALSE)))
  UNION DISTINCT
  SELECT
    cc.parent_id AS case_id
  FROM
    ${ctx.ref(moduleConfig.sources.sfdcCases.datasetId, "case_comments")} AS cc
  LEFT JOIN
    ${ctx.ref(moduleConfig.sources.sfdcConfiguration.datasetId, "users")} AS comment_author
    ON cc.created_by_id = comment_author.user_id
  WHERE
    cc.parent_id IS NOT NULL
    AND ${incremental.getFilter(ctx, [
      "cc.source_last_updated_at",
      "comment_author.source_last_updated_at"
    ])}
  UNION DISTINCT
  SELECT
    ch.case_id AS case_id
  FROM
    ${ctx.ref(moduleConfig.sources.sfdcCases.datasetId, "cases_history")} AS ch
  WHERE
    ch.case_id IS NOT NULL
    AND ${incremental.getFilter(ctx, ["ch.source_last_updated_at"])}
  UNION DISTINCT
  SELECT
    em.parent_id AS case_id
  FROM
    ${ctx.ref(moduleConfig.sources.sfdcCases.datasetId, "email_messages")} AS em
  WHERE
    em.parent_id IS NOT NULL
    AND ${incremental.getFilter(ctx, ["em.source_last_updated_at"])}`,
    `SELECT
    cases.case_id AS case_id
  FROM
    ${ctx.ref(moduleConfig.sources.sfdcCases.datasetId, "cases")} AS cases`
  )}
),
comment_metrics AS (
  SELECT
    cc.parent_id AS case_id,
    COUNTIF(NOT COALESCE(cc.is_deleted, FALSE)) AS case_comment_count,
    COUNTIF(
      NOT COALESCE(cc.is_deleted, FALSE) AND COALESCE(cc.is_published, FALSE)
    ) AS published_comment_count,
    COUNTIF(
      NOT COALESCE(cc.is_deleted, FALSE)
      AND COALESCE(cc.is_published, FALSE)
      AND UPPER(COALESCE(comment_author.user_type, '')) = 'STANDARD'
    ) AS agent_published_comment_count,
    COUNTIF(
      NOT COALESCE(cc.is_deleted, FALSE) AND NOT COALESCE(cc.is_published, FALSE)
    ) AS internal_comment_count,
    MIN(
      IF(NOT COALESCE(cc.is_deleted, FALSE), cc.created_date, NULL)
    ) AS first_comment_datestamp,
    MIN(
      IF(
        NOT COALESCE(cc.is_deleted, FALSE)
        AND COALESCE(cc.is_published, FALSE)
        AND UPPER(COALESCE(comment_author.user_type, '')) = 'STANDARD',
        cc.created_date,
        NULL
      )
    ) AS first_published_comment_datestamp,
    MAX(
      IF(NOT COALESCE(cc.is_deleted, FALSE), cc.created_date, NULL)
    ) AS last_comment_datestamp,
    ARRAY_AGG(
      IF(
        NOT COALESCE(cc.is_deleted, FALSE),
        STRUCT(
          cc.case_comment_id AS case_comment_id,
          cc.parent_id AS case_id,
          cc.is_published AS is_published,
          cc.comment_body AS comment_body,
          cc.created_by_id AS created_by_id,
          cc.created_date AS created_date,
          cc.last_modified_date AS last_modified_date,
          cc.last_modified_by_id AS last_modified_by_id,
          cc.is_deleted AS is_deleted
        ),
        NULL
      ) IGNORE NULLS
      ORDER BY cc.created_date ASC, cc.case_comment_id ASC
    ) AS case_comments,
    MAX(
      GREATEST(
        IFNULL(cc.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')),
        IFNULL(comment_author.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00'))
      )
    ) AS source_last_updated_at
  FROM
    ${ctx.ref(moduleConfig.sources.sfdcCases.datasetId, "case_comments")} AS cc
  INNER JOIN
    changed_cases AS changed_cases
    ON cc.parent_id = changed_cases.case_id
  LEFT JOIN
    ${ctx.ref(moduleConfig.sources.sfdcConfiguration.datasetId, "users")} AS comment_author
    ON cc.created_by_id = comment_author.user_id
  GROUP BY
    cc.parent_id
),
closed_statuses AS (
  SELECT DISTINCT
    UPPER(c.status) AS status_value
  FROM
    ${ctx.ref(moduleConfig.sources.sfdcCases.datasetId, "cases")} AS c
  WHERE
    COALESCE(c.is_closed, FALSE)
    AND c.status IS NOT NULL
  UNION DISTINCT
  SELECT
    status_value
  FROM
    UNNEST([${sql_helper.formatFilterArray(closedStatusValues)}]) AS status_value
),
history_metrics AS (
  SELECT
    ch.case_id AS case_id,
    COUNTIF(NOT COALESCE(ch.is_deleted, FALSE)) AS history_event_count,
    COUNTIF(
      NOT COALESCE(ch.is_deleted, FALSE)
      AND UPPER(COALESCE(ch.field, '')) = 'STATUS'
    ) AS status_change_count,
    IF(
      COUNTIF(
        NOT COALESCE(ch.is_deleted, FALSE)
        AND UPPER(COALESCE(ch.field, '')) IN ('OWNER', 'OWNERASSIGNMENT')
        AND UPPER(COALESCE(ch.data_type, '')) = 'ENTITYID'
      ) > 0,
      COUNTIF(
        NOT COALESCE(ch.is_deleted, FALSE)
        AND UPPER(COALESCE(ch.field, '')) IN ('OWNER', 'OWNERASSIGNMENT')
        AND UPPER(COALESCE(ch.data_type, '')) = 'ENTITYID'
      ),
      COUNT(
        DISTINCT IF(
          NOT COALESCE(ch.is_deleted, FALSE)
          AND UPPER(COALESCE(ch.field, '')) IN ('OWNER', 'OWNERASSIGNMENT'),
          ch.created_date,
          NULL
        )
      )
    ) AS owner_change_count,
    COUNTIF(
      NOT COALESCE(ch.is_deleted, FALSE)
      AND UPPER(COALESCE(ch.field, '')) IN ('OWNER', 'OWNERASSIGNMENT')
      AND UPPER(COALESCE(ch.data_type, '')) = 'ENTITYID'
      AND ch.old_value LIKE '005%'
    ) AS agent_handoff_count,
    COUNTIF(
      NOT COALESCE(ch.is_deleted, FALSE)
      AND UPPER(COALESCE(ch.field, '')) = 'PRIORITY'
    ) AS priority_change_count,
    COUNT(
      DISTINCT IF(
        NOT COALESCE(ch.is_deleted, FALSE)
        AND (
          (
            UPPER(COALESCE(ch.field, '')) = 'ISESCALATED'
            AND UPPER(COALESCE(ch.new_value, '')) = 'TRUE'
          )
          OR (
            UPPER(COALESCE(ch.field, '')) = 'STATUS'
            AND UPPER(COALESCE(ch.new_value, '')) IN (${sql_helper.formatFilterArray(escalatedStatusValues)})
          )
        ),
        ch.created_date,
        NULL
      )
    ) AS escalation_event_count,
    COUNT(
      DISTINCT IF(
        NOT COALESCE(ch.is_deleted, FALSE)
        AND UPPER(COALESCE(ch.field, '')) = 'STATUS'
        AND UPPER(COALESCE(ch.data_type, '')) != 'ENTITYID'
        AND (
          (
            old_closed_status.status_value IS NOT NULL
            AND new_closed_status.status_value IS NULL
            AND COALESCE(ch.new_value, '') != ''
          )
          OR (
            UPPER(COALESCE(ch.new_value, '')) IN (${sql_helper.formatFilterArray(reopenedStatusValues)})
            AND ch.old_value IS NOT NULL
            AND TRIM(ch.old_value) != ''
            AND UPPER(COALESCE(ch.old_value, '')) != UPPER(COALESCE(ch.new_value, ''))
          )
        ),
        ch.created_date,
        NULL
      )
    ) AS reopen_count,
    MIN(
      IF(NOT COALESCE(ch.is_deleted, FALSE), ch.created_date, NULL)
    ) AS first_history_datestamp,
    MAX(
      IF(NOT COALESCE(ch.is_deleted, FALSE), ch.created_date, NULL)
    ) AS last_history_datestamp,
    ARRAY_AGG(
      IF(
        NOT COALESCE(ch.is_deleted, FALSE),
        STRUCT(
          ch.case_history_id AS case_history_id,
          ch.case_id AS case_id,
          ch.field AS field,
          ch.data_type AS data_type,
          ch.old_value AS old_value,
          ch.new_value AS new_value,
          ch.created_by_id AS created_by_id,
          ch.created_date AS created_date,
          ch.is_deleted AS is_deleted
        ),
        NULL
      ) IGNORE NULLS
      ORDER BY ch.created_date ASC, ch.case_history_id ASC
    ) AS case_history,
    MAX(
      IFNULL(ch.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00'))
    ) AS source_last_updated_at
  FROM
    ${ctx.ref(moduleConfig.sources.sfdcCases.datasetId, "cases_history")} AS ch
  INNER JOIN
    changed_cases AS changed_cases
    ON ch.case_id = changed_cases.case_id
  LEFT JOIN
    closed_statuses AS old_closed_status
    ON UPPER(COALESCE(ch.old_value, '')) = old_closed_status.status_value
  LEFT JOIN
    closed_statuses AS new_closed_status
    ON UPPER(COALESCE(ch.new_value, '')) = new_closed_status.status_value
  GROUP BY
    ch.case_id
),
email_metrics AS (
  SELECT
    em.parent_id AS case_id,
    COUNTIF(
      NOT COALESCE(em.is_deleted, FALSE) AND COALESCE(em.status, '') != '5'
    ) AS email_message_count,
    COUNTIF(
      NOT COALESCE(em.is_deleted, FALSE)
      AND COALESCE(em.incoming, FALSE)
      AND COALESCE(em.status, '') != '5'
    ) AS inbound_email_count,
    COUNTIF(
      NOT COALESCE(em.is_deleted, FALSE)
      AND NOT COALESCE(em.incoming, FALSE)
      AND COALESCE(em.status, '') != '5'
      AND COALESCE(em.is_externally_visible, TRUE)
      AND em.automation_type IS NULL
    ) AS outbound_email_count,
    COUNTIF(
      NOT COALESCE(em.is_deleted, FALSE)
      AND COALESCE(em.status, '') != '5'
      AND COALESCE(em.has_attachment, FALSE)
    ) AS email_with_attachment_count,
    COUNTIF(
      NOT COALESCE(em.is_deleted, FALSE)
      AND NOT COALESCE(em.incoming, FALSE)
      AND COALESCE(em.status, '') != '5'
      AND COALESCE(em.is_bounced, FALSE)
    ) AS bounced_email_count,
    COUNTIF(
      NOT COALESCE(em.is_deleted, FALSE)
      AND COALESCE(em.status, '') != '5'
      AND COALESCE(em.is_opened, FALSE)
    ) AS opened_email_count,
    MIN(
      IF(
        NOT COALESCE(em.is_deleted, FALSE)
        AND NOT COALESCE(em.incoming, FALSE)
        AND COALESCE(em.status, '') != '5'
        AND COALESCE(em.is_externally_visible, TRUE)
        AND em.automation_type IS NULL,
        COALESCE(em.message_date, em.created_date),
        NULL
      )
    ) AS first_outbound_email_datestamp,
    MAX(
      IF(
        NOT COALESCE(em.is_deleted, FALSE)
        AND COALESCE(em.incoming, FALSE)
        AND COALESCE(em.status, '') != '5',
        COALESCE(em.message_date, em.created_date),
        NULL
      )
    ) AS last_inbound_email_datestamp,
    MAX(
      IF(
        NOT COALESCE(em.is_deleted, FALSE)
        AND NOT COALESCE(em.incoming, FALSE)
        AND COALESCE(em.status, '') != '5'
        AND COALESCE(em.is_externally_visible, TRUE)
        AND em.automation_type IS NULL,
        COALESCE(em.message_date, em.created_date),
        NULL
      )
    ) AS last_outbound_email_datestamp,
    MAX(
      IF(
        NOT COALESCE(em.is_deleted, FALSE)
        AND COALESCE(em.status, '') != '5'
        AND em.automation_type IS NULL,
        COALESCE(em.message_date, em.created_date),
        NULL
      )
    ) AS last_email_datestamp,
    ARRAY_AGG(
      IF(
        NOT COALESCE(em.is_deleted, FALSE) AND COALESCE(em.status, '') != '5',
        STRUCT(
          em.email_message_id AS email_message_id,
          em.parent_id AS case_id,
          em.activity_id AS activity_id,
          em.subject AS subject,
          em.from_name AS from_name,
          em.from_address AS from_address,
          em.to_address AS to_address,
          em.incoming AS incoming,
          em.has_attachment AS has_attachment,
          em.status AS status,
          em.message_date AS message_date,
          em.is_externally_visible AS is_externally_visible,
          em.is_opened AS is_opened,
          em.first_opened_date AS first_opened_date,
          em.last_opened_date AS last_opened_date,
          em.is_bounced AS is_bounced,
          em.created_date AS created_date,
          em.last_modified_date AS last_modified_date,
          em.is_deleted AS is_deleted
        ),
        NULL
      ) IGNORE NULLS
      ORDER BY COALESCE(em.message_date, em.created_date) ASC, em.email_message_id ASC
    ) AS email_messages,
    MAX(
      IFNULL(em.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00'))
    ) AS source_last_updated_at
  FROM
    ${ctx.ref(moduleConfig.sources.sfdcCases.datasetId, "email_messages")} AS em
  INNER JOIN
    changed_cases AS changed_cases
    ON em.parent_id = changed_cases.case_id
  GROUP BY
    em.parent_id
),
corporate_currency_lookup AS (
  SELECT
    MAX(a.corporate_currency_code) AS corporate_currency_code
  FROM
    ${ctx.ref(moduleConfig.sources.sfdcAccounts.datasetId, "accounts")} AS a
  WHERE
    a.corporate_currency_code IS NOT NULL
    AND NOT COALESCE(a.is_deleted, FALSE)
)
SELECT
  cases.case_id AS case_id,
  cases.is_deleted AS is_deleted,
  cases.case_number AS case_number,
  cases.parent_id AS parent_case_id,
  cases.entitlement_id AS entitlement_id,
  cases.record_type_id AS case_record_type_id,
  record_types.name AS case_record_type_name,
  cases.origin AS case_origin,
  cases.priority AS case_priority,
  cases.status AS case_status,
  cases.type AS case_type,
  cases.reason AS case_reason,
  cases.language AS case_language,
  cases.subject AS case_subject,
  cases.description AS case_description,
  cases.is_closed AS is_case_closed,
  (
    COALESCE(cases.is_escalated, FALSE)
    OR UPPER(COALESCE(cases.status, '')) IN (${sql_helper.formatFilterArray(escalatedStatusValues)})
    OR COALESCE(history_metrics.escalation_event_count, 0) > 0
  ) AS is_case_escalated,
  (
    UPPER(COALESCE(cases.priority, '')) IN (${sql_helper.formatFilterArray(highPriorityValues)})
  ) AS is_high_priority_case,
  (
    NOT COALESCE(cases.is_closed, FALSE)
    AND UPPER(COALESCE(cases.status, '')) IN (${sql_helper.formatFilterArray(waitingOnCustomerStatusValues)})
  ) AS is_waiting_on_customer,
  cases.currency_iso_code AS currency_iso_code,
  cases.owner_id AS case_owner_id,
  COALESCE(cases.owner_name, owner_groups.name, owner_groups.developer_name) AS case_owner_name,
  cases.owner_username AS case_owner_username,
  STARTS_WITH(COALESCE(cases.owner_id, ''), '005') AS is_agent_assigned,
  cases.contact_id AS contact_id,
  COALESCE(
    IF(
      NOT COALESCE(contacts.is_deleted, FALSE),
      COALESCE(contacts.name, cases.contact_name),
      NULL
    ),
    cases.supplied_name
  ) AS contact_name,
  IF(NOT COALESCE(contacts.is_deleted, FALSE), contacts.title, NULL) AS contact_title,
  IF(NOT COALESCE(contacts.is_deleted, FALSE), contacts.department, NULL) AS contact_department,
  COALESCE(
    IF(
      NOT COALESCE(contacts.is_deleted, FALSE),
      COALESCE(contacts.email, cases.contact_email),
      NULL
    ),
    cases.supplied_email
  ) AS contact_email,
  COALESCE(
    IF(
      NOT COALESCE(contacts.is_deleted, FALSE),
      COALESCE(contacts.phone, cases.contact_phone),
      NULL
    ),
    cases.supplied_phone
  ) AS contact_phone,
  IF(
    NOT COALESCE(contacts.is_deleted, FALSE),
    COALESCE(contacts.mobile_phone, cases.contact_mobile),
    NULL
  ) AS contact_mobile,
  cases.supplied_company AS supplied_company,
  (
    cases.supplied_email IS NOT NULL
    OR cases.supplied_name IS NOT NULL
    OR cases.supplied_company IS NOT NULL
  ) AS is_web_or_email_supplied_case,
  cases.account_id AS account_id,
  IF(
    NOT COALESCE(accounts.is_deleted, FALSE),
    COALESCE(accounts.name, cases.account_name),
    NULL
  ) AS account_name,
  IF(NOT COALESCE(accounts.is_deleted, FALSE), accounts.type, NULL) AS account_type,
  IF(NOT COALESCE(accounts.is_deleted, FALSE), accounts.phone, NULL) AS account_phone,
  IF(NOT COALESCE(accounts.is_deleted, FALSE), accounts.owner_id, NULL) AS account_owner_id,
  IF(NOT COALESCE(accounts.is_deleted, FALSE), accounts.owner_name, NULL) AS account_owner_name,
  IF(NOT COALESCE(accounts.is_deleted, FALSE), accounts.owner_username, NULL) AS account_owner_username,
  IF(NOT COALESCE(accounts.is_deleted, FALSE), accounts.industry, NULL) AS account_industry,
  IF(NOT COALESCE(accounts.is_deleted, FALSE), accounts.billing_country, NULL) AS account_billing_country,
  IF(NOT COALESCE(accounts.is_deleted, FALSE), accounts.shipping_country, NULL) AS account_shipping_country,
  IF(NOT COALESCE(accounts.is_deleted, FALSE), accounts.created_date, NULL) AS account_created_datestamp,
  IF(
    NOT COALESCE(accounts.is_deleted, FALSE),
    accounts.annual_revenue_corporate_currency,
    NULL
  ) AS account_annual_revenue_corporate_currency,
  COALESCE(
    IF(
      NOT COALESCE(accounts.is_deleted, FALSE),
      accounts.corporate_currency_code,
      NULL
    ),
    corporate_currency_lookup.corporate_currency_code
  ) AS corporate_currency_code,
  COALESCE(comment_metrics.case_comment_count, 0) AS case_comment_count,
  COALESCE(comment_metrics.published_comment_count, 0) AS published_comment_count,
  COALESCE(comment_metrics.internal_comment_count, 0) AS internal_comment_count,
  comment_metrics.first_comment_datestamp AS first_comment_datestamp,
  comment_metrics.last_comment_datestamp AS last_comment_datestamp,
  COALESCE(email_metrics.email_message_count, 0) AS email_message_count,
  COALESCE(email_metrics.inbound_email_count, 0) AS inbound_email_count,
  COALESCE(email_metrics.outbound_email_count, 0) AS outbound_email_count,
  COALESCE(email_metrics.email_with_attachment_count, 0) AS email_with_attachment_count,
  COALESCE(email_metrics.bounced_email_count, 0) AS bounced_email_count,
  COALESCE(email_metrics.opened_email_count, 0) AS opened_email_count,
  email_metrics.first_outbound_email_datestamp AS first_outbound_email_datestamp,
  email_metrics.last_inbound_email_datestamp AS last_inbound_email_datestamp,
  email_metrics.last_outbound_email_datestamp AS last_outbound_email_datestamp,
  (
    COALESCE(comment_metrics.agent_published_comment_count, 0)
    + COALESCE(email_metrics.outbound_email_count, 0)
  ) AS total_customer_touchpoint_count,
  (
    NOT COALESCE(cases.is_closed, FALSE)
    AND email_metrics.last_inbound_email_datestamp IS NOT NULL
    AND (
      email_metrics.last_outbound_email_datestamp IS NULL
      OR email_metrics.last_inbound_email_datestamp > email_metrics.last_outbound_email_datestamp
    )
  ) AS is_awaiting_agent_reply,
  COALESCE(history_metrics.history_event_count, 0) AS history_event_count,
  COALESCE(history_metrics.status_change_count, 0) AS status_change_count,
  COALESCE(history_metrics.owner_change_count, 0) AS owner_change_count,
  COALESCE(history_metrics.priority_change_count, 0) AS priority_change_count,
  COALESCE(history_metrics.escalation_event_count, 0) AS escalation_event_count,
  COALESCE(history_metrics.reopen_count, 0) AS reopen_count,
  (
    COALESCE(history_metrics.reopen_count, 0) > 0
    OR UPPER(COALESCE(cases.status, '')) IN (${sql_helper.formatFilterArray(reopenedStatusValues)})
  ) AS is_reopened_case,
  (COALESCE(history_metrics.owner_change_count, 0) > 0) AS is_reassigned_case,
  cases.created_date AS case_created_datestamp,
  cases.closed_date AS case_closed_datestamp,
  cases.last_modified_date AS case_last_modified_datestamp,
  CASE
    WHEN email_metrics.first_outbound_email_datestamp IS NOT NULL
      AND comment_metrics.first_published_comment_datestamp IS NOT NULL
      THEN LEAST(
        email_metrics.first_outbound_email_datestamp,
        comment_metrics.first_published_comment_datestamp
      )
    ELSE COALESCE(
      email_metrics.first_outbound_email_datestamp,
      comment_metrics.first_published_comment_datestamp
    )
  END AS first_agent_response_datestamp,
  GREATEST(
    cases.created_date,
    IFNULL(comment_metrics.last_comment_datestamp, cases.created_date),
    IFNULL(email_metrics.last_email_datestamp, cases.created_date),
    IFNULL(history_metrics.last_history_datestamp, cases.created_date)
  ) AS last_interaction_datestamp,
  ROUND(
    SAFE_DIVIDE(
      GREATEST(
        0,
        TIMESTAMP_DIFF(
          CASE
            WHEN email_metrics.first_outbound_email_datestamp IS NOT NULL
              AND comment_metrics.first_published_comment_datestamp IS NOT NULL
              THEN LEAST(
                email_metrics.first_outbound_email_datestamp,
                comment_metrics.first_published_comment_datestamp
              )
            ELSE COALESCE(
              email_metrics.first_outbound_email_datestamp,
              comment_metrics.first_published_comment_datestamp
            )
          END,
          cases.created_date,
          MINUTE
        )
      ),
      60.0
    ),
    2
  ) AS first_response_hours,
  GREATEST(
    0,
    DATE_DIFF(
      COALESCE(DATE(cases.closed_date), CURRENT_DATE()),
      DATE(cases.created_date),
      DAY
    )
  ) AS case_age_days,
  IF(
    COALESCE(cases.is_closed, FALSE),
    GREATEST(
      0,
      DATE_DIFF(DATE(cases.closed_date), DATE(cases.created_date), DAY)
    ),
    NULL
  ) AS case_resolution_days,
  IF(
    COALESCE(cases.is_closed, FALSE),
    ROUND(
      SAFE_DIVIDE(
        GREATEST(
          0,
          TIMESTAMP_DIFF(cases.closed_date, cases.created_date, MINUTE)
        ),
        60.0
      ),
      2
    ),
    NULL
  ) AS case_resolution_hours,
  CASE
    WHEN NOT COALESCE(cases.is_closed, FALSE)
      THEN GREATEST(
        0,
        DATE_DIFF(
          CURRENT_DATE(),
          DATE(
            GREATEST(
              cases.created_date,
              IFNULL(comment_metrics.last_comment_datestamp, cases.created_date),
              IFNULL(email_metrics.last_email_datestamp, cases.created_date),
              IFNULL(history_metrics.last_history_datestamp, cases.created_date)
            )
          ),
          DAY
        )
      )
    ELSE NULL
  END AS days_since_last_interaction,
  (
    COALESCE(
      SAFE_DIVIDE(
        TIMESTAMP_DIFF(
          CASE
            WHEN email_metrics.first_outbound_email_datestamp IS NOT NULL
              AND comment_metrics.first_published_comment_datestamp IS NOT NULL
              THEN LEAST(
                email_metrics.first_outbound_email_datestamp,
                comment_metrics.first_published_comment_datestamp
              )
            ELSE COALESCE(
              email_metrics.first_outbound_email_datestamp,
              comment_metrics.first_published_comment_datestamp
            )
          END,
          cases.created_date,
          MINUTE
        ),
        60.0
      ) > ${firstResponseSlaHoursThreshold},
      FALSE
    )
    OR (
      email_metrics.first_outbound_email_datestamp IS NULL
      AND comment_metrics.first_published_comment_datestamp IS NULL
      AND SAFE_DIVIDE(
        TIMESTAMP_DIFF(
          COALESCE(cases.closed_date, CURRENT_TIMESTAMP()),
          cases.created_date,
          MINUTE
        ),
        60.0
      ) > ${firstResponseSlaHoursThreshold}
    )
  ) AS is_first_response_sla_breached,
  IF(
    UPPER(COALESCE(cases.priority, '')) IN (${sql_helper.formatFilterArray(highPriorityValues)}),
    SAFE_DIVIDE(
      TIMESTAMP_DIFF(
        COALESCE(cases.closed_date, CURRENT_TIMESTAMP()),
        cases.created_date,
        SECOND
      ),
      3600.0
    ) > ${highPriorityResolutionSlaHoursThreshold},
    SAFE_DIVIDE(
      TIMESTAMP_DIFF(
        COALESCE(cases.closed_date, CURRENT_TIMESTAMP()),
        cases.created_date,
        SECOND
      ),
      3600.0
    ) > ${resolutionSlaDaysThreshold} * 24.0
  ) AS is_resolution_sla_breached,
  (
    NOT COALESCE(cases.is_closed, FALSE)
    AND DATE_DIFF(
      CURRENT_DATE(),
      DATE(
        GREATEST(
          cases.created_date,
          IFNULL(comment_metrics.last_comment_datestamp, cases.created_date),
          IFNULL(email_metrics.last_email_datestamp, cases.created_date),
          IFNULL(history_metrics.last_history_datestamp, cases.created_date)
        )
      ),
      DAY
    ) > ${staleCaseDaysThreshold}
  ) AS is_stale_open_case,
  (
    COALESCE(cases.is_closed, FALSE)
    AND NOT COALESCE(cases.is_escalated, FALSE)
    AND UPPER(COALESCE(cases.status, '')) NOT IN (${sql_helper.formatFilterArray(escalatedStatusValues)})
    AND COALESCE(history_metrics.escalation_event_count, 0) = 0
    AND COALESCE(history_metrics.reopen_count, 0) = 0
    AND UPPER(COALESCE(cases.status, '')) NOT IN (${sql_helper.formatFilterArray(reopenedStatusValues)})
    AND COALESCE(history_metrics.agent_handoff_count, 0) = 0
    AND (
      COALESCE(comment_metrics.agent_published_comment_count, 0)
      + COALESCE(email_metrics.outbound_email_count, 0)
    ) = 1
  ) AS is_first_contact_resolved,
  DATE(cases.created_date) AS case_created_date,
  cases.week_of_created_date AS case_created_week,
  cases.month_of_created_date AS case_created_month,
  cases.quarter_of_created_date AS case_created_quarter,
  cases.year_of_created_date AS case_created_year,
  DATE(cases.closed_date) AS case_closed_date,
  cases.week_of_closed_date AS case_closed_week,
  cases.month_of_closed_date AS case_closed_month,
  cases.quarter_of_closed_date AS case_closed_quarter,
  cases.year_of_closed_date AS case_closed_year,
  comment_metrics.case_comments AS case_comments,
  history_metrics.case_history AS case_history,
  email_metrics.email_messages AS email_messages,
  GREATEST(
    IFNULL(cases.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(accounts.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(contacts.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(record_types.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(owner_groups.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(comment_metrics.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(history_metrics.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(email_metrics.source_last_updated_at, TIMESTAMP('1900-01-01 00:00:00+00'))
  ) AS source_last_updated_at,
  CURRENT_TIMESTAMP() AS bq_loaded_at
FROM
  ${ctx.ref(moduleConfig.sources.sfdcCases.datasetId, "cases")} AS cases
INNER JOIN
  changed_cases AS changed_cases
  ON cases.case_id = changed_cases.case_id
LEFT JOIN
  ${ctx.ref(moduleConfig.sources.sfdcAccounts.datasetId, "accounts")} AS accounts
  ON cases.account_id = accounts.account_id
LEFT JOIN
  ${ctx.ref(moduleConfig.sources.sfdcContacts.datasetId, "contacts")} AS contacts
  ON cases.contact_id = contacts.contact_id
LEFT JOIN
  ${ctx.ref(moduleConfig.sources.sfdcConfiguration.datasetId, "record_types")} AS record_types
  ON cases.record_type_id = record_types.record_type_id
LEFT JOIN
  ${ctx.ref(moduleConfig.sources.sfdcConfiguration.datasetId, "groups")} AS owner_groups
  ON cases.owner_id = owner_groups.group_id
LEFT JOIN
  comment_metrics AS comment_metrics
  ON cases.case_id = comment_metrics.case_id
LEFT JOIN
  history_metrics AS history_metrics
  ON cases.case_id = history_metrics.case_id
LEFT JOIN
  email_metrics AS email_metrics
  ON cases.case_id = email_metrics.case_id
LEFT JOIN
  corporate_currency_lookup AS corporate_currency_lookup
  ON cases.account_id IS NULL
  OR COALESCE(accounts.is_deleted, FALSE)
`
);

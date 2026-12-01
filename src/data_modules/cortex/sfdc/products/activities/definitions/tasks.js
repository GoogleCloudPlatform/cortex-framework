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
const polymorphic_helper = require("includes/polymorphic_helper.js");
const publish_config = require("includes/publish_config.js");
const publisher = require("includes/publisher.js");
const sql_helper = require("includes/sql_helper.js");
const datasetId = moduleConfig.sources.sfdcModule.datasetId;

const publishConfig = publish_config.getPublishConfig(
  materializationType,
  tableConfig,
  moduleConfig,
  [
    "task_id"
  ]
);

publisher.publish(moduleContext.moduleId + "_" + tableConfig.tableName, publishConfig).query(
  (ctx) => `
SELECT
  task.Id AS task_id,
  task.WhoId AS who_id,
  ${polymorphic_helper.resolveWhoType("task.WhoId")} AS who_type,
  ${polymorphic_helper.resolveWhoName()} AS who_name,
  ${polymorphic_helper.extractIdByPrefix("task.WhoId", polymorphic_helper.KEY_PREFIXES.CONTACT)} AS contact_id,
  ${polymorphic_helper.extractIdByPrefix("task.WhoId", polymorphic_helper.KEY_PREFIXES.LEAD)} AS lead_id,
  task.WhatId AS what_id,
  ${polymorphic_helper.resolveWhatType("task.WhatId")} AS what_type,
  ${polymorphic_helper.resolveWhatName("task.WhatId")} AS what_name,
  ${polymorphic_helper.extractIdByPrefix("task.WhatId", polymorphic_helper.KEY_PREFIXES.OPPORTUNITY)} AS opportunity_id,
  ${polymorphic_helper.extractIdByPrefix("task.WhatId", polymorphic_helper.KEY_PREFIXES.CASE)} AS case_id,
  ${polymorphic_helper.extractIdByPrefix("task.WhatId", polymorphic_helper.KEY_PREFIXES.CAMPAIGN)} AS campaign_id,
  task.Subject AS subject,
  task.ActivityDate AS activity_date,
  task.Status AS status,
  task.Priority AS priority,
  task.IsHighPriority AS is_high_priority,
  task.OwnerId AS owner_id,
  owner_user.Name AS owner_name,
  owner_user.Username AS owner_username,
  task.Description AS description,
  task.CurrencyIsoCode AS currency_iso_code,
  task.IsDeleted AS is_deleted,
  COALESCE(task.AccountId, ${polymorphic_helper.extractIdByPrefix("task.WhatId", polymorphic_helper.KEY_PREFIXES.ACCOUNT)}) AS account_id,
  parent_account.Name AS account_name,
  task.IsClosed AS is_closed,
  task.CreatedDate AS created_date,
  task.CreatedById AS created_by_id,
  task.LastModifiedDate AS last_modified_date,
  task.LastModifiedById AS last_modified_by_id,
  task.IsArchived AS is_archived,
  task.CallDurationInSeconds AS call_duration_in_seconds,
  task.CallType AS call_type,
  task.CallDisposition AS call_disposition,
  task.CallObject AS call_object,
  task.ReminderDateTime AS reminder_date_time,
  task.IsReminderSet AS is_reminder_set,
  task.RecurrenceActivityId AS recurrence_activity_id,
  task.IsRecurrence AS is_recurrence,
  task.RecurrenceStartDateOnly AS recurrence_start_date_only,
  task.RecurrenceEndDateOnly AS recurrence_end_date_only,
  task.RecurrenceTimeZoneSidKey AS recurrence_time_zone_sid_key,
  task.RecurrenceType AS recurrence_type,
  task.RecurrenceInterval AS recurrence_interval,
  task.RecurrenceDayOfWeekMask AS recurrence_day_of_week_mask,
  task.RecurrenceDayOfMonth AS recurrence_day_of_month,
  task.RecurrenceInstance AS recurrence_instance,
  task.RecurrenceMonthOfYear AS recurrence_month_of_year,
  task.RecurrenceRegeneratedType AS recurrence_regenerated_type,
  task.TaskSubtype AS task_subtype,
  task.CompletedDateTime AS completed_date_time,
  GREATEST(
    IFNULL(task.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(who_contact.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(who_lead.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(what_opportunity.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(what_case.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(what_campaign.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(parent_account.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(owner_user.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00'))
  ) AS source_last_updated_at,
  CURRENT_TIMESTAMP() AS bq_loaded_at
FROM
  ${ctx.ref(datasetId, "task")} AS task
LEFT JOIN
  ${ctx.ref(datasetId, "contact")} AS who_contact
  ON task.WhoId = who_contact.Id
LEFT JOIN
  ${ctx.ref(datasetId, "lead")} AS who_lead
  ON task.WhoId = who_lead.Id
LEFT JOIN
  ${ctx.ref(datasetId, "opportunity")} AS what_opportunity
  ON task.WhatId = what_opportunity.Id
LEFT JOIN
  ${ctx.ref(datasetId, "case")} AS what_case
  ON task.WhatId = what_case.Id
LEFT JOIN
  ${ctx.ref(datasetId, "campaign")} AS what_campaign
  ON task.WhatId = what_campaign.Id
LEFT JOIN
  ${ctx.ref(datasetId, "account")} AS parent_account
  ON COALESCE(task.AccountId, ${polymorphic_helper.extractIdByPrefix("task.WhatId", polymorphic_helper.KEY_PREFIXES.ACCOUNT)}) = parent_account.Id
LEFT JOIN
  ${ctx.ref(datasetId, "user")} AS owner_user
  ON task.OwnerId = owner_user.Id
${sql_helper.buildDynamicWhere([
  incremental.getFilter(
    ctx,
    [
      "task",
      "who_contact",
      "who_lead",
      "what_opportunity",
      "what_case",
      "what_campaign",
      "parent_account",
      "owner_user",
    ],
    "sfdc"
  )
])}
`
);

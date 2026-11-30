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
    "event_id"
  ]
);

publisher.publish(moduleContext.moduleId + "_" + tableConfig.tableName, publishConfig).query(
  (ctx) => `
SELECT
  event.Id AS event_id,
  event.WhoId AS who_id,
  ${polymorphic_helper.resolveWhoType("event.WhoId")} AS who_type,
  ${polymorphic_helper.resolveWhoName()} AS who_name,
  ${polymorphic_helper.extractIdByPrefix("event.WhoId", polymorphic_helper.KEY_PREFIXES.CONTACT)} AS contact_id,
  ${polymorphic_helper.extractIdByPrefix("event.WhoId", polymorphic_helper.KEY_PREFIXES.LEAD)} AS lead_id,
  event.WhatId AS what_id,
  ${polymorphic_helper.resolveWhatType("event.WhatId")} AS what_type,
  ${polymorphic_helper.resolveWhatName("event.WhatId")} AS what_name,
  ${polymorphic_helper.extractIdByPrefix("event.WhatId", polymorphic_helper.KEY_PREFIXES.OPPORTUNITY)} AS opportunity_id,
  ${polymorphic_helper.extractIdByPrefix("event.WhatId", polymorphic_helper.KEY_PREFIXES.CASE)} AS case_id,
  ${polymorphic_helper.extractIdByPrefix("event.WhatId", polymorphic_helper.KEY_PREFIXES.CAMPAIGN)} AS campaign_id,
  event.Subject AS subject,
  event.Location AS location,
  event.IsAllDayEvent AS is_all_day_event,
  event.ActivityDateTime AS activity_date_time,
  event.ActivityDate AS activity_date,
  event.DurationInMinutes AS duration_in_minutes,
  event.StartDateTime AS start_date_time,
  event.EndDateTime AS end_date_time,
  event.EndDate AS end_date,
  event.Description AS description,
  COALESCE(event.AccountId, ${polymorphic_helper.extractIdByPrefix("event.WhatId", polymorphic_helper.KEY_PREFIXES.ACCOUNT)}) AS account_id,
  parent_account.Name AS account_name,
  event.OwnerId AS owner_id,
  owner_user.Name AS owner_name,
  owner_user.Username AS owner_username,
  event.CurrencyIsoCode AS currency_iso_code,
  event.IsPrivate AS is_private,
  event.ShowAs AS show_as,
  event.IsDeleted AS is_deleted,
  event.IsChild AS is_child,
  event.IsGroupEvent AS is_group_event,
  event.GroupEventType AS group_event_type,
  event.CreatedDate AS created_date,
  event.CreatedById AS created_by_id,
  event.LastModifiedDate AS last_modified_date,
  event.LastModifiedById AS last_modified_by_id,
  event.IsArchived AS is_archived,
  event.RecurrenceActivityId AS recurrence_activity_id,
  event.IsRecurrence AS is_recurrence,
  event.RecurrenceStartDateTime AS recurrence_start_date_time,
  event.RecurrenceEndDateOnly AS recurrence_end_date_only,
  event.RecurrenceTimeZoneSidKey AS recurrence_time_zone_sid_key,
  event.RecurrenceType AS recurrence_type,
  event.RecurrenceInterval AS recurrence_interval,
  event.RecurrenceDayOfWeekMask AS recurrence_day_of_week_mask,
  event.RecurrenceDayOfMonth AS recurrence_day_of_month,
  event.RecurrenceInstance AS recurrence_instance,
  event.RecurrenceMonthOfYear AS recurrence_month_of_year,
  event.ReminderDateTime AS reminder_date_time,
  event.IsReminderSet AS is_reminder_set,
  event.EventSubtype AS event_subtype,
  event.IsRecurrence2Exclusion AS is_recurrence2_exclusion,
  event.Recurrence2PatternText AS recurrence2_pattern_text,
  event.Recurrence2PatternVersion AS recurrence2_pattern_version,
  event.IsRecurrence2 AS is_recurrence2,
  event.IsRecurrence2Exception AS is_recurrence2_exception,
  event.Recurrence2PatternStartDate AS recurrence2_pattern_start_date,
  event.Recurrence2PatternTimeZone AS recurrence2_pattern_time_zone,
  GREATEST(
    IFNULL(event.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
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
  ${ctx.ref(datasetId, "event")} AS event
LEFT JOIN
  ${ctx.ref(datasetId, "contact")} AS who_contact
  ON event.WhoId = who_contact.Id
LEFT JOIN
  ${ctx.ref(datasetId, "lead")} AS who_lead
  ON event.WhoId = who_lead.Id
LEFT JOIN
  ${ctx.ref(datasetId, "opportunity")} AS what_opportunity
  ON event.WhatId = what_opportunity.Id
LEFT JOIN
  ${ctx.ref(datasetId, "case")} AS what_case
  ON event.WhatId = what_case.Id
LEFT JOIN
  ${ctx.ref(datasetId, "campaign")} AS what_campaign
  ON event.WhatId = what_campaign.Id
LEFT JOIN
  ${ctx.ref(datasetId, "account")} AS parent_account
  ON COALESCE(event.AccountId, ${polymorphic_helper.extractIdByPrefix("event.WhatId", polymorphic_helper.KEY_PREFIXES.ACCOUNT)}) = parent_account.Id
LEFT JOIN
  ${ctx.ref(datasetId, "user")} AS owner_user
  ON event.OwnerId = owner_user.Id
${sql_helper.buildDynamicWhere([
  incremental.getFilter(
    ctx,
    [
      "event",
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

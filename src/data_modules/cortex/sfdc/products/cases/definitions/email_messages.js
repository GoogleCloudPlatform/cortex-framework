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
const datasetId = moduleConfig.sources.sfdcModule.datasetId;

const publishConfig = publish_config.getPublishConfig(
  materializationType,
  tableConfig,
  moduleConfig,
  [
    "email_message_id"
  ]
);

publisher.publish(moduleContext.moduleId + "_" + tableConfig.tableName, publishConfig).query(
  (ctx) => `
SELECT
  email_message.Id AS email_message_id,
  email_message.IsDeleted AS is_deleted,
  email_message.ParentId AS parent_id,
  parent_case.CaseNumber AS case_number,
  email_message.ActivityId AS activity_id,
  email_message.CreatedById AS created_by_id,
  email_message.CreatedDate AS created_date,
  email_message.LastModifiedDate AS last_modified_date,
  email_message.LastModifiedById AS last_modified_by_id,
  email_message.TextBody AS text_body,
  email_message.HtmlBody AS html_body,
  email_message.Headers AS headers,
  email_message.Subject AS subject,
  email_message.Name AS name,
  email_message.FromName AS from_name,
  email_message.FromAddress AS from_address,
  email_message.ValidatedFromAddress AS validated_from_address,
  email_message.ToAddress AS to_address,
  email_message.CcAddress AS cc_address,
  email_message.BccAddress AS bcc_address,
  email_message.Incoming AS incoming,
  email_message.HasAttachment AS has_attachment,
  email_message.Status AS status,
  email_message.MessageDate AS message_date,
  email_message.ReplyToEmailMessageId AS reply_to_email_message_id,
  email_message.IsExternallyVisible AS is_externally_visible,
  email_message.MessageIdentifier AS message_identifier,
  email_message.ThreadIdentifier AS thread_identifier,
  email_message.ClientThreadIdentifier AS client_thread_identifier,
  email_message.FromId AS from_id,
  email_message.IsClientManaged AS is_client_managed,
  email_message.AttachmentIds AS attachment_ids,
  email_message.RelatedToId AS related_to_id,
  email_message.IsTracked AS is_tracked,
  email_message.IsOpened AS is_opened,
  email_message.FirstOpenedDate AS first_opened_date,
  email_message.LastOpenedDate AS last_opened_date,
  email_message.IsBounced AS is_bounced,
  email_message.EmailTemplateId AS email_template_id,
  email_message.EmailRoutingAddressId AS email_routing_address_id,
  email_message.AutomationType AS automation_type,
  email_message.Source AS source,
  GREATEST(
    IFNULL(email_message.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00')),
    IFNULL(parent_case.SystemModstamp, TIMESTAMP('1900-01-01 00:00:00+00'))
  ) AS source_last_updated_at,
  CURRENT_TIMESTAMP() AS bq_loaded_at
FROM
  ${ctx.ref(datasetId, "email_message")} AS email_message
LEFT JOIN
  ${ctx.ref(datasetId, "case")} AS parent_case
  ON email_message.ParentId = parent_case.Id
${sql_helper.buildDynamicWhere([
  "email_message.ParentId IS NOT NULL",
  incremental.getFilter(
    ctx,
    ["email_message", "parent_case"],
    "sfdc"
  )
])}
`
);

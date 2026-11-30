-- Copyright 2026 Google LLC
--
-- Licensed under the Apache License, Version 2.0 (the "License");
-- you may not use this file except in compliance with the License.
-- You may obtain a copy of the License at
--
--     https://www.apache.org/licenses/LICENSE-2.0
--
-- Template 4: Salesforce Case Management Consumption Integrity
-- Target Models: case_management (consumption data product)
-- Salesforce Reference: Case, CaseComment, CaseHistory, and EmailMessage service lifecycle invariants,
--   polymorphic User (005) vs Queue (00G) ownership, omnichannel touchpoint arithmetic,
--   first-response/resolution SLA bounds, and First Contact Resolution (FCR) criteria.
--
-- Validates that:
--   1. is_agent_assigned matches User-owned (005%) case_owner_id, User-owned cases resolve non-null
--      case_owner_name and case_owner_username, and Queue-owned (00G%) cases resolve non-null Queue
--      case_owner_name from Group while keeping case_owner_username NULL.
--   2. case_comment_count = published_comment_count + internal_comment_count and matches active
--      case_comments array cardinality; email_message_count >= inbound_email_count + outbound_email_count
--      (accounting for automated system emails while excluding draft status = '5') and matches non-draft
--      email_messages array cardinality; history_event_count matches active case_history array cardinality;
--      and no soft-deleted rows appear in nested arrays.
--   3. first_response_hours is non-null if and only if first_agent_response_datestamp is non-null,
--      and is non-negative.
--   4. Closed cases (is_case_closed = TRUE) populate non-negative case_resolution_days/hours and
--      keep open-only staleness/reply metrics NULL/FALSE; open cases keep resolution metrics NULL
--      and is_first_contact_resolved = FALSE.
--   5. Cases flagged is_first_contact_resolved = TRUE are closed, unescalated, unreopened, and have
--      exactly 1 agent customer touchpoint (total_customer_touchpoint_count = 1).
--
-- Required Parameters:
--   entity_key_col: Primary key column on the target table (e.g. case_id)

SELECT
  t.`${entity_key_col}` AS entity_key,
  t.is_case_closed,
  t.case_owner_id,
  t.is_agent_assigned,
  t.case_comment_count,
  t.email_message_count,
  t.total_customer_touchpoint_count,
  t.is_first_contact_resolved
FROM
  ${self()} AS t
WHERE
  COALESCE(t.is_agent_assigned, FALSE) IS DISTINCT FROM STARTS_WITH(
    COALESCE(t.case_owner_id, ''),
    '005'
  )
  OR (
    STARTS_WITH(COALESCE(t.case_owner_id, ''), '005')
    AND (t.case_owner_name IS NULL OR t.case_owner_username IS NULL)
  )
  OR (
    STARTS_WITH(COALESCE(t.case_owner_id, ''), '00G')
    AND (t.case_owner_name IS NULL OR t.case_owner_username IS NOT NULL)
  )
  OR t.published_comment_count IS NULL
  OR t.internal_comment_count IS NULL
  OR t.case_comment_count IS DISTINCT FROM (
    t.published_comment_count + t.internal_comment_count
  )
  OR t.case_comment_count IS DISTINCT FROM COALESCE(ARRAY_LENGTH(t.case_comments), 0)
  OR t.email_message_count IS NULL
  OR t.inbound_email_count IS NULL
  OR t.outbound_email_count IS NULL
  OR t.email_message_count < (t.inbound_email_count + t.outbound_email_count)
  OR t.email_message_count IS DISTINCT FROM COALESCE(ARRAY_LENGTH(t.email_messages), 0)
  OR t.total_customer_touchpoint_count IS NULL
  OR t.total_customer_touchpoint_count < t.outbound_email_count
  OR t.total_customer_touchpoint_count > (
    t.published_comment_count + t.outbound_email_count
  )
  OR t.history_event_count IS DISTINCT FROM COALESCE(ARRAY_LENGTH(t.case_history), 0)
  OR EXISTS (
    SELECT 1
    FROM UNNEST(t.case_comments) AS cc
    WHERE COALESCE(cc.is_deleted, FALSE) IS TRUE
  )
  OR EXISTS (
    SELECT 1
    FROM UNNEST(t.case_history) AS ch
    WHERE COALESCE(ch.is_deleted, FALSE) IS TRUE
  )
  OR EXISTS (
    SELECT 1
    FROM UNNEST(t.email_messages) AS em
    WHERE COALESCE(em.is_deleted, FALSE) IS TRUE
      OR COALESCE(em.status, '') = '5'
  )
  OR (t.first_agent_response_datestamp IS NOT NULL) IS DISTINCT FROM (
    t.first_response_hours IS NOT NULL
  )
  OR COALESCE(t.first_response_hours, 0) < 0
  OR (
    COALESCE(t.is_case_closed, FALSE) IS TRUE
    AND (
      t.case_resolution_days IS NULL
      OR t.case_resolution_hours IS NULL
      OR t.case_resolution_days < 0
      OR t.case_resolution_hours < 0
      OR t.days_since_last_interaction IS NOT NULL
      OR COALESCE(t.is_stale_open_case, FALSE) IS TRUE
      OR COALESCE(t.is_awaiting_agent_reply, FALSE) IS TRUE
    )
  )
  OR (
    NOT COALESCE(t.is_case_closed, FALSE)
    AND (
      t.case_resolution_days IS NOT NULL
      OR t.case_resolution_hours IS NOT NULL
      OR COALESCE(t.is_first_contact_resolved, FALSE) IS TRUE
    )
  )
  OR (
    COALESCE(t.is_first_contact_resolved, FALSE) IS TRUE
    AND (
      NOT COALESCE(t.is_case_closed, FALSE)
      OR COALESCE(t.is_case_escalated, FALSE) IS TRUE
      OR COALESCE(t.escalation_event_count, 0) > 0
      OR COALESCE(t.reopen_count, 0) > 0
      OR COALESCE(t.is_reopened_case, FALSE) IS TRUE
      OR COALESCE(t.total_customer_touchpoint_count, 0) != 1
    )
  )

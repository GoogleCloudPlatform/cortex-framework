-- Copyright 2026 Google LLC
--
-- Licensed under the Apache License, Version 2.0 (the "License");
-- you may not use this file except in compliance with the License.
-- You may obtain a copy of the License at
--
--     https://www.apache.org/licenses/LICENSE-2.0
--
-- Template 4: Salesforce Leads Capture & Conversions Consumption Integrity
-- Target Models: leads_capture_conversions (consumption data product)
-- Salesforce Reference: Lead outreach cadence, speed-to-lead SLA compliance, polymorphic User (005)
--   vs Queue (00G) ownership, lead conversion lifecycle transitions, and converted opportunity
--   buying-committee handoff invariants.
--
-- Validates that:
--   1. User-owned leads (STARTS_WITH(lead_owner_id, '005')) resolve non-null lead_owner_name and
--      lead_owner_username; Queue-owned leads (STARTS_WITH(lead_owner_id, '00G')) keep lead_owner_name
--      and lead_owner_username NULL, owner_performed_activity_count = 0, and never flag nested
--      lead_activities as is_activity_by_lead_owner = TRUE.
--   2. activity_count = completed_activity_count + open_activity_count and matches active
--      lead_activities array cardinality; completed_activity_count = completed_event_count +
--      completed_task_count; overdue_activity_count <= open_activity_count; and no soft-deleted
--      rows appear in lead_activities or opportunity_contact_roles.
--   3. lead_response_time_hours and lead_response_time_days are non-null if and only if
--      lead_first_response_datestamp is non-null, and are non-negative.
--   4. Converted leads (is_converted = TRUE) populate non-null lead_converted_date and non-negative
--      lead_conversion_cycle_days while keeping open-only staleness metrics NULL/FALSE; unconverted
--      leads keep conversion and opportunity handoff metrics NULL/FALSE.
--   5. opportunity_contact_role_count matches active opportunity_contact_roles array cardinality,
--      and unpriced opportunities (total_sale_amount IS NULL) preserve NULL expected value columns.
--
-- Required Parameters:
--   entity_key_col: Primary key column on the target table (e.g. lead_id)

SELECT
  t.`${entity_key_col}` AS entity_key,
  t.is_converted,
  t.lead_owner_id,
  t.activity_count,
  t.completed_activity_count,
  t.open_activity_count,
  t.owner_performed_activity_count,
  t.opportunity_id,
  t.total_sale_amount
FROM
  ${self()} AS t
WHERE
  (
    STARTS_WITH(COALESCE(t.lead_owner_id, ''), '005')
    AND (t.lead_owner_name IS NULL OR t.lead_owner_username IS NULL)
  )
  OR (
    STARTS_WITH(COALESCE(t.lead_owner_id, ''), '00G')
    AND (
      t.lead_owner_name IS NOT NULL
      OR t.lead_owner_username IS NOT NULL
      OR COALESCE(t.owner_performed_activity_count, 0) > 0
    )
  )
  OR t.completed_activity_count IS NULL
  OR t.open_activity_count IS NULL
  OR t.completed_event_count IS NULL
  OR t.completed_task_count IS NULL
  OR t.owner_performed_activity_count IS NULL
  OR t.overdue_activity_count IS NULL
  OR t.activity_count IS DISTINCT FROM (
    t.completed_activity_count + t.open_activity_count
  )
  OR t.activity_count IS DISTINCT FROM COALESCE(ARRAY_LENGTH(t.lead_activities), 0)
  OR t.completed_activity_count IS DISTINCT FROM (
    t.completed_event_count + t.completed_task_count
  )
  OR t.owner_performed_activity_count > COALESCE(t.activity_count, 0)
  OR t.overdue_activity_count > COALESCE(t.open_activity_count, 0)
  OR EXISTS (
    SELECT 1
    FROM UNNEST(t.lead_activities) AS act
    WHERE
      COALESCE(act.is_deleted, FALSE) IS TRUE
      OR (
        (
          NOT STARTS_WITH(COALESCE(act.owner_id, ''), '005')
          OR STARTS_WITH(COALESCE(t.lead_owner_id, ''), '00G')
        )
        AND COALESCE(act.is_activity_by_lead_owner, FALSE) IS TRUE
      )
  )
  OR (t.lead_first_response_datestamp IS NOT NULL) IS DISTINCT FROM (
    t.lead_response_time_hours IS NOT NULL
  )
  OR (t.lead_first_response_datestamp IS NOT NULL) IS DISTINCT FROM (
    t.lead_response_time_days IS NOT NULL
  )
  OR COALESCE(t.lead_response_time_hours, 0) < 0
  OR COALESCE(t.lead_response_time_days, 0) < 0
  OR (
    COALESCE(t.is_converted, FALSE) IS TRUE
    AND (
      t.lead_converted_date IS NULL
      OR t.lead_conversion_cycle_days IS NULL
      OR t.lead_conversion_cycle_days < 0
      OR t.days_since_lead_last_activity IS NOT NULL
      OR COALESCE(t.is_neglected_lead, FALSE) IS TRUE
    )
  )
  OR (
    NOT COALESCE(t.is_converted, FALSE)
    AND (
      t.lead_converted_date IS NOT NULL
      OR t.lead_conversion_cycle_days IS NOT NULL
      OR t.opportunity_id IS NOT NULL
      OR COALESCE(t.is_converted_contact_in_buying_committee, FALSE) IS TRUE
    )
  )
  OR t.opportunity_contact_role_count IS DISTINCT FROM COALESCE(
    ARRAY_LENGTH(t.opportunity_contact_roles),
    0
  )
  OR EXISTS (
    SELECT 1
    FROM UNNEST(t.opportunity_contact_roles) AS cr
    WHERE COALESCE(cr.is_deleted, FALSE) IS TRUE
  )
  OR (
    (t.opportunity_id IS NULL OR COALESCE(t.is_opportunity_closed, FALSE) IS TRUE)
    AND COALESCE(t.is_single_threaded_opportunity, FALSE) IS TRUE
  )
  OR (
    t.total_sale_amount IS NULL
    AND (
      t.opportunity_expected_value IS NOT NULL
      OR t.opportunity_expected_value_corporate_currency IS NOT NULL
    )
  )

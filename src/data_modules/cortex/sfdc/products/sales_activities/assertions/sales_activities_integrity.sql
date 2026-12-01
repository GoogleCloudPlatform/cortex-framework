-- Copyright 2026 Google LLC
--
-- Licensed under the Apache License, Version 2.0 (the "License");
-- you may not use this file except in compliance with the License.
-- You may obtain a copy of the License at
--
--     https://www.apache.org/licenses/LICENSE-2.0
--
-- Template 4: Salesforce Sales Activities Consumption Integrity
-- Target Models: sales_activities (consumption data product)
-- Salesforce Reference: Task and Event activity stream invariants, polymorphic User (005) vs
--   Queue (00G on Task) vs Calendar (023 on Event) owner guards, overdue vs completion velocity
--   bounds, buying-committee engagement flags, and null-safe opportunity expected value calculations.
--
-- Validates that:
--   1. activity_type is 'Task' or 'Event', and is_meeting_activity is TRUE if and only if
--      activity_type = 'Event'.
--   2. Polymorphic OwnerId rules hold: Task owners are User (005%) or Queue (00G%), Event owners
--      are User (005%) or Public/Resource Calendar (023%), non-User (00G%/023%/NULL) owners never
--      set is_activity_by_record_owner = TRUE or populate activity_owner_username, and User (005%)
--      owners populate non-null activity_owner_name and activity_owner_username.
--   3. Closed activities (is_activity_closed = TRUE) never report is_overdue_activity = TRUE or
--      days_overdue != 0; open activities keep days_to_complete and lead_response_days NULL;
--      overdue activities report days_overdue > 0; and completion/response days are non-negative.
--   4. Activities without a resolved contact_id keep is_engaged_contact_in_buying_committee = FALSE.
--   5. Activities without an open opportunity keep open-only opportunity hygiene metrics NULL/FALSE,
--      opportunity_contact_role_count matches active opportunity_contact_roles array cardinality,
--      and unpriced opportunities (total_sale_amount IS NULL) preserve NULL expected value columns.
--
-- Required Parameters:
--   entity_key_col: Primary key column on the target table (e.g. activity_id)

SELECT
  t.`${entity_key_col}` AS entity_key,
  t.activity_type,
  t.owner_id,
  t.is_activity_by_record_owner,
  t.is_activity_closed,
  t.is_overdue_activity,
  t.days_overdue,
  t.days_to_complete
FROM
  ${self()} AS t
WHERE
  COALESCE(t.activity_type, '') NOT IN ('Task', 'Event')
  OR COALESCE(t.is_meeting_activity, FALSE) IS DISTINCT FROM (t.activity_type = 'Event')
  OR (
    t.activity_type = 'Task'
    AND t.owner_id IS NOT NULL
    AND NOT STARTS_WITH(t.owner_id, '005')
    AND NOT STARTS_WITH(t.owner_id, '00G')
  )
  OR (
    t.activity_type = 'Event'
    AND t.owner_id IS NOT NULL
    AND NOT STARTS_WITH(t.owner_id, '005')
    AND NOT STARTS_WITH(t.owner_id, '023')
  )
  OR (
    STARTS_WITH(COALESCE(t.owner_id, ''), '005')
    AND (t.activity_owner_name IS NULL OR t.activity_owner_username IS NULL)
  )
  OR (
    NOT STARTS_WITH(COALESCE(t.owner_id, ''), '005')
    AND (
      COALESCE(t.is_activity_by_record_owner, FALSE) IS TRUE
      OR t.activity_owner_name IS NOT NULL
      OR t.activity_owner_username IS NOT NULL
    )
  )
  OR (
    (
      COALESCE(t.is_activity_closed, FALSE) IS TRUE
      OR COALESCE(t.is_deleted, FALSE) IS TRUE
    )
    AND (
      COALESCE(t.is_overdue_activity, FALSE) IS TRUE
      OR COALESCE(t.days_overdue, 0) != 0
    )
  )
  OR (
    COALESCE(t.is_overdue_activity, FALSE) IS TRUE
    AND COALESCE(t.days_overdue, 0) <= 0
  )
  OR (
    NOT COALESCE(t.is_activity_closed, FALSE)
    AND (t.days_to_complete IS NOT NULL OR t.lead_response_days IS NOT NULL)
  )
  OR COALESCE(t.days_to_complete, 0) < 0
  OR COALESCE(t.lead_response_days, 0) < 0
  OR (
    t.contact_id IS NULL
    AND COALESCE(t.is_engaged_contact_in_buying_committee, FALSE) IS TRUE
  )
  OR (
    (t.opportunity_id IS NULL OR COALESCE(t.is_opportunity_closed, FALSE) IS TRUE)
    AND (
      t.days_since_opportunity_last_activity IS NOT NULL
      OR COALESCE(t.is_neglected_opportunity, FALSE) IS TRUE
      OR COALESCE(t.is_overdue_opportunity, FALSE) IS TRUE
      OR COALESCE(t.is_single_threaded_opportunity, FALSE) IS TRUE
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
    t.total_sale_amount IS NULL
    AND (
      t.opportunity_expected_value IS NOT NULL
      OR t.opportunity_expected_value_corporate_currency IS NOT NULL
    )
  )

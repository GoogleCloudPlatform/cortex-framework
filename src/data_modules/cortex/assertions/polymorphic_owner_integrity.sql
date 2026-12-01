-- Copyright 2026 Google LLC
--
-- Licensed under the Apache License, Version 2.0 (the "License");
-- you may not use this file except in compliance with the License.
-- You may obtain a copy of the License at
--
--     https://www.apache.org/licenses/LICENSE-2.0
--
-- Template 2: Salesforce Polymorphic Owner Integrity (User 005 vs. Queue 00G)
-- Target Models: cases, leads, tasks
-- Salesforce Reference: OwnerId polymorphic reference to User (key prefix '005') or Group/Queue (key prefix '00G').
--   Note: User-only SObjects (accounts, contacts, opportunities, campaigns, assets) should use a standard
--   `foreign_key` rule against `user`, and `events` (`Event.OwnerId`) uses User ('005') or Calendar ('023').
--
-- Validates that:
--   1. Every non-null owner_id starts with a valid Salesforce owner prefix ('005' for User or '00G' for Queue).
--   2. User-owned records ('005%') resolve to an existing User in the foundation `user` table with matching
--      `owner_name` and `owner_username` (`IS NOT DISTINCT FROM`).
--   3. Queue-owned records ('00G%') keep User-specific `owner_name` and `owner_username` attributes NULL.
--
-- Required Parameters:
--   entity_key_col: Primary key column on the target table (e.g. case_id, lead_id, task_id)
--   owner_id_col: Owner ID column on the target table (e.g. owner_id)
--   owner_name_col: Resolved User Name column on the target table (e.g. owner_name)
--   owner_username_col: Resolved User Username column on the target table (e.g. owner_username)

SELECT
  t.`${entity_key_col}` AS entity_key,
  t.`${owner_id_col}` AS owner_id,
  t.`${owner_name_col}` AS owner_name,
  t.`${owner_username_col}` AS owner_username,
  u.Id AS resolved_user_id
FROM
  ${self()} AS t
LEFT JOIN
  ${ref("user")} AS u
  ON t.`${owner_id_col}` = u.Id
WHERE
  t.`${owner_id_col}` IS NOT NULL
  AND (
    (
      NOT STARTS_WITH(t.`${owner_id_col}`, '005')
      AND NOT STARTS_WITH(t.`${owner_id_col}`, '00G')
    )
    OR (
      STARTS_WITH(t.`${owner_id_col}`, '005')
      AND (
        u.Id IS NULL
        OR t.`${owner_name_col}` IS DISTINCT FROM u.Name
        OR t.`${owner_username_col}` IS DISTINCT FROM u.Username
      )
    )
    OR (
      STARTS_WITH(t.`${owner_id_col}`, '00G')
      AND (
        t.`${owner_name_col}` IS NOT NULL
        OR t.`${owner_username_col}` IS NOT NULL
      )
    )
  )

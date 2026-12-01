-- Copyright 2026 Google LLC
--
-- Licensed under the Apache License, Version 2.0 (the "License");
-- you may not use this file except in compliance with the License.
-- You may obtain a copy of the License at
--
--     https://www.apache.org/licenses/LICENSE-2.0
--
-- Template 3: Salesforce Lead Conversion Lifecycle Completeness
-- Target Models: lead (foundation), leads (source-aligned), leads_capture_conversions (consumption)
-- Salesforce Reference: Lead conversion state invariants (IsConverted, ConvertedDate, ConvertedAccountId, ConvertedContactId).
--   Note: In Salesforce, `ConvertedAccountId` and `ConvertedContactId` are nullable (`nillable: true`) and are
--   cleared to NULL if the converted Account or Contact is later deleted without merge (e.g., GDPR/CCPA erasure)
--   while `IsConverted` remains TRUE and `ConvertedDate` stays populated. Keep `blocking: false` in orgs that
--   hard-delete Accounts or Contacts post-conversion.
--
-- Validates that:
--   1. Every converted lead (is_converted = TRUE) has non-null converted_date, converted_account_id,
--      and converted_contact_id.
--   2. Every unconverted lead (COALESCE(is_converted, FALSE) = FALSE) has NULL converted_date,
--      converted_account_id, and converted_contact_id.
--
-- Required Parameters:
--   entity_key_col: Primary key column on the target table (e.g. lead_id or Id)
--   is_converted_col: Boolean conversion flag column (e.g. is_converted or IsConverted)
--   converted_date_col: Conversion date column (e.g. converted_date or ConvertedDate)
--   converted_account_id_col: Converted Account ID column (e.g. converted_account_id or ConvertedAccountId)
--   converted_contact_id_col: Converted Contact ID column (e.g. converted_contact_id or ConvertedContactId)

SELECT
  t.`${entity_key_col}` AS entity_key,
  t.`${is_converted_col}` AS is_converted,
  t.`${converted_date_col}` AS converted_date,
  t.`${converted_account_id_col}` AS converted_account_id,
  t.`${converted_contact_id_col}` AS converted_contact_id
FROM
  ${self()} AS t
WHERE
  (
    COALESCE(t.`${is_converted_col}`, FALSE) IS TRUE
    AND (
      t.`${converted_date_col}` IS NULL
      OR t.`${converted_account_id_col}` IS NULL
      OR t.`${converted_contact_id_col}` IS NULL
    )
  )
  OR (
    COALESCE(t.`${is_converted_col}`, FALSE) IS FALSE
    AND (
      t.`${converted_date_col}` IS NOT NULL
      OR t.`${converted_account_id_col}` IS NOT NULL
      OR t.`${converted_contact_id_col}` IS NOT NULL
    )
  )

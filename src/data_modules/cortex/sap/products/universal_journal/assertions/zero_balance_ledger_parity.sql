-- Copyright 2026 Google LLC
--
-- Licensed under the Apache License, Version 2.0 (the "License");
-- you may not use this file except in compliance with the License.
-- You may obtain a copy of the License at
--
--     https://www.apache.org/licenses/LICENSE-2.0
--
-- Universal Journal: Zero-Balance Document Check
-- Target table: universal_journal_entry_line_items (universal_journal data product, S/4)
-- SAP Reference: ACDOCA double-entry principle
--
-- Every accounting document must balance to zero per ledger in company code currency
-- (HSL), global currency (KSL) and transaction currency (WSL). Reports each document
-- where any of the three sums exceeds the tolerance.
--
-- Always excluded: posting period 000 (balance carryforward lines, which do not balance
-- per document).
--
-- Parameters (both lists may be empty):
--   excluded_document_statuses: BSTAT values to skip. SAP domain BSTAT: V/W/Z parked,
--     S noted items, M sample document (e.g. ["V", "W", "Z", "S", "M"])
--   excluded_document_types: BLART values to skip, e.g. customer-specific statistical
--     document types (e.g. [])
--   tolerance: Maximum absolute residual per document and currency (e.g. 0.01)

SELECT
  j.client_rclnt,
  j.ledger_in_general_ledger_accounting_rldnr,
  j.company_code_rbukrs,
  j.fiscal_year_gjahr,
  j.accounting_document_number_belnr,
  ROUND(SUM(COALESCE(CAST(j.amount_in_company_code_currency_hsl AS NUMERIC), 0)), 4)
    AS company_code_currency_balance,
  ROUND(SUM(COALESCE(CAST(j.amount_in_global_currency_ksl AS NUMERIC), 0)), 4)
    AS global_currency_balance,
  ROUND(SUM(COALESCE(CAST(j.amount_in_transaction_currency_wsl AS NUMERIC), 0)), 4)
    AS transaction_currency_balance,
  COUNTIF(
    j.amount_in_company_code_currency_hsl IS NULL
    OR j.amount_in_global_currency_ksl IS NULL
    OR j.amount_in_transaction_currency_wsl IS NULL
  ) AS null_amount_line_count,
  COUNT(*) AS line_item_count
FROM ${self()} AS j
WHERE
  COALESCE(TRIM(j.document_status_bstat), '') NOT IN UNNEST(ARRAY<STRING>[${excluded_document_statuses}])
  AND COALESCE(TRIM(j.document_type_blart), '') NOT IN UNNEST(ARRAY<STRING>[${excluded_document_types}])
  AND COALESCE(SAFE_CAST(j.posting_period_poper AS INT64), -1) != 0
GROUP BY
  j.client_rclnt,
  j.ledger_in_general_ledger_accounting_rldnr,
  j.company_code_rbukrs,
  j.fiscal_year_gjahr,
  j.accounting_document_number_belnr
HAVING
  COUNTIF(
    j.amount_in_company_code_currency_hsl IS NULL
    OR j.amount_in_global_currency_ksl IS NULL
    OR j.amount_in_transaction_currency_wsl IS NULL
  ) > 0
  OR ABS(SUM(COALESCE(CAST(j.amount_in_company_code_currency_hsl AS NUMERIC), 0))) > CAST(${tolerance} AS NUMERIC)
  OR ABS(SUM(COALESCE(CAST(j.amount_in_global_currency_ksl AS NUMERIC), 0))) > CAST(${tolerance} AS NUMERIC)
  OR (
    COUNT(DISTINCT j.transaction_currency_rwcur) = 1
    AND ABS(SUM(COALESCE(CAST(j.amount_in_transaction_currency_wsl AS NUMERIC), 0))) > CAST(${tolerance} AS NUMERIC)
  )


-- Copyright 2026 Google LLC
--
-- Licensed under the Apache License, Version 2.0 (the "License");
-- you may not use this file except in compliance with the License.
-- You may obtain a copy of the License at
--
--     https://www.apache.org/licenses/LICENSE-2.0
--
-- Universal Journal: Financial Statement Version (FSV) Account Assignment Check
-- Target table: universal_journal_entry_line_items (universal_journal data product, S/4)
-- SAP Reference: T-Code F.01 / OB58 (FAGL_011ZC, FAGL_011PC)
--
-- Checks that every GL account with postings in the current fiscal year is assigned to
-- exactly one existing item of the FSV for the side of its balance. An unassigned
-- account is missing from the FSV report; an account assigned more than once is
-- counted more than once.
--
-- In FAGL_011ZC an account range can go to one item for a debit balance (XSOLL) and to
-- another for a credit balance (XHABN). Only the assignment for the side of the
-- account's balance counts. For a zero balance, an assignment on either side satisfies
-- the check unless the same side has overlapping items.
--
-- Scope: company codes whose chart of accounts (T001-KTOPL) is the FSV's chart of
-- accounts. T001 is used rather than ACDOCA-KTOPL because the journal column is not
-- reliably populated (NULL on every row of the Cortex demo data).
--
-- Balance: company code currency (HSL) per client, company code and account in the
-- configured ledger, for the latest fiscal year of each company code, including the
-- balance carryforward (period 000). Company codes are kept apart because their
-- company code currencies can differ.
--
-- Returned rows (one per failing account and company code):
--   defect_type:
--     unassigned               - no assignment for the balance side
--     overlapping_assignment   - more than one assignment for the balance side
--     assigned_to_unknown_item - assigned to an item that is not in the FSV structure
--   fsv_balance_variance: how far the FSV total is off because of this account
--     (balance * (matched_fsv_item_count - 1)).
--
-- Limitations:
--   - The group-balance flag (XVERD) is ignored. Accounts in a range marked XVERD get
--     the side of their own balance, not of the whole range.
--   - "Latest fiscal year" is the highest GJAHR with postings. Postings to a future
--     fiscal year move the check to that year.
--
-- Requires t001, fagl_011zc and fagl_011pc enabled in the bound SAP foundation module.
--
-- Parameters:
--   fsv_version: Financial Statement Version (FAGL_011ZC-VERSN)
--   chart_of_accounts: Chart of accounts of the FSV (FAGL_011ZC-KTOPL)
--   ledger: Ledger whose balances are checked (e.g. '0L')

WITH company_codes AS (
  SELECT
    t001.mandt,
    t001.bukrs
  FROM ${ref("t001")} AS t001
  WHERE t001.ktopl = '${chart_of_accounts}'
),
scoped_journal AS (
  SELECT
    j.client_rclnt,
    j.company_code_rbukrs,
    j.fiscal_year_gjahr,
    IF(
      REGEXP_CONTAINS(TRIM(j.account_number_racct), r'^[0-9]+$'),
      LPAD(TRIM(j.account_number_racct), 10, '0'),
      TRIM(j.account_number_racct)
    ) AS account_number_racct,
    j.amount_in_company_code_currency_hsl
  FROM ${self()} AS j
  INNER JOIN company_codes AS c
    ON j.client_rclnt = c.mandt
    AND j.company_code_rbukrs = c.bukrs
  WHERE j.ledger_in_general_ledger_accounting_rldnr = '${ledger}'
    AND COALESCE(TRIM(j.account_number_racct), '') != ''
    AND (
      COALESCE(TRIM(j.document_status_bstat), '') = ''
      OR (
        TRIM(j.document_status_bstat) = 'C'
        AND SAFE_CAST(j.posting_period_poper AS INT64) = 0
      )
    )
),
current_fiscal_year AS (
  SELECT
    client_rclnt,
    company_code_rbukrs,
    MAX(fiscal_year_gjahr) AS fiscal_year
  FROM scoped_journal
  GROUP BY
    client_rclnt,
    company_code_rbukrs
),
account_balances AS (
  SELECT
    j.client_rclnt,
    j.company_code_rbukrs,
    j.account_number_racct,
    SUM(COALESCE(CAST(j.amount_in_company_code_currency_hsl AS NUMERIC), 0)) AS balance
  FROM scoped_journal AS j
  INNER JOIN current_fiscal_year AS y
    ON j.client_rclnt = y.client_rclnt
    AND j.company_code_rbukrs = y.company_code_rbukrs
    AND j.fiscal_year_gjahr = y.fiscal_year
  GROUP BY
    j.client_rclnt,
    j.company_code_rbukrs,
    j.account_number_racct
),
fsv_items AS (
  SELECT DISTINCT
    s.mandt,
    s.ergsl
  FROM ${ref("fagl_011pc")} AS s
  WHERE s.versn = '${fsv_version}'
),
fsv_assignments AS (
  SELECT
    a.mandt,
    IF(REGEXP_CONTAINS(TRIM(a.vonkt), r'^[0-9]+$'), LPAD(TRIM(a.vonkt), 10, '0'), TRIM(a.vonkt)) AS vonkt,
    IF(REGEXP_CONTAINS(TRIM(a.biskt), r'^[0-9]+$'), LPAD(TRIM(a.biskt), 10, '0'), TRIM(a.biskt)) AS biskt,
    a.ergsl,
    COALESCE(a.xsoll = 'X', FALSE) AS applies_to_debit,
    COALESCE(a.xhabn = 'X', FALSE) AS applies_to_credit
  FROM ${ref("fagl_011zc")} AS a
  WHERE
    a.versn = '${fsv_version}'
    AND a.ktopl = '${chart_of_accounts}'
),
account_assignments AS (
  SELECT
    b.client_rclnt,
    b.company_code_rbukrs,
    b.account_number_racct,
    b.balance,
    CASE
      WHEN b.balance > 0 THEN 'debit'
      WHEN b.balance < 0 THEN 'credit'
      ELSE 'zero'
    END AS balance_side,
    IF(
      b.balance = 0,
      GREATEST(
        COUNTIF(i.ergsl IS NOT NULL AND a.applies_to_debit),
        COUNTIF(i.ergsl IS NOT NULL AND a.applies_to_credit)
      ),
      COUNTIF(i.ergsl IS NOT NULL)
    ) AS matched_fsv_item_count,
    COUNTIF(a.ergsl IS NOT NULL AND i.ergsl IS NULL) AS unknown_fsv_item_count,
    STRING_AGG(a.ergsl, ', ' ORDER BY a.ergsl) AS assigned_fsv_items
  FROM account_balances AS b
  LEFT JOIN fsv_assignments AS a
    ON b.client_rclnt = a.mandt
    AND b.account_number_racct BETWEEN a.vonkt AND a.biskt
    AND CASE
      WHEN b.balance > 0 THEN a.applies_to_debit
      WHEN b.balance < 0 THEN a.applies_to_credit
      ELSE (a.applies_to_debit OR a.applies_to_credit)
    END
  LEFT JOIN fsv_items AS i
    ON a.mandt = i.mandt
    AND a.ergsl = i.ergsl
  GROUP BY
    b.client_rclnt,
    b.company_code_rbukrs,
    b.account_number_racct,
    b.balance
)
SELECT
  client_rclnt,
  company_code_rbukrs,
  account_number_racct,
  balance_side,
  balance,
  matched_fsv_item_count,
  unknown_fsv_item_count,
  assigned_fsv_items,
  CASE
    WHEN matched_fsv_item_count > 1 THEN 'overlapping_assignment'
    WHEN unknown_fsv_item_count > 0 THEN 'assigned_to_unknown_item'
    ELSE 'unassigned'
  END AS defect_type,
  balance * (matched_fsv_item_count - 1) AS fsv_balance_variance
FROM account_assignments
WHERE
  matched_fsv_item_count != 1
  OR unknown_fsv_item_count > 0

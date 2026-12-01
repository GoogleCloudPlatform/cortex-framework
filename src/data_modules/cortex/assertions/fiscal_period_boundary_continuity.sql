-- Copyright 2026 Google LLC
--
-- Licensed under the Apache License, Version 2.0 (the "License");
-- you may not use this file except in compliance with the License.
-- You may obtain a copy of the License at
--
--     https://www.apache.org/licenses/LICENSE-2.0
--
-- Template 5: Temporal Boundary & SAP Special Fiscal Period Continuity (013-016)
-- Target Models: universal_journal_entry_line_items, accounts_receivable, accounts_payable
-- SAP Reference: T-Code OB29 (Fiscal Year Variants T009 / T009B) & OB52 (Posting Periods)
--
-- Validates that:
--   1. Every financial posting resolves to a non-null Fiscal Year (GJAHR) and Posting Period (POPER).
--   2. Special year-end adjustment periods (013 through 016) and carryforward period (000) are
--      retained and within the maximum posting + special periods (ANZBP + ANZSP) defined for the
--      company code's Fiscal Year Variant (T001-PERIV -> T009-PERIV).
--   3. Document Posting Dates (BUDAT) fall within valid enterprise temporal boundaries.
--
-- Required Parameters:
--   company_code_table: Upstream Company Code table (e.g. t001 or company_codes)
--   fiscal_variant_table: Upstream Fiscal Year Variant table (e.g. t009 or fiscal_year_variants)
--   client_col: Client column (e.g. client_rclnt or client_mandt)
--   company_code_col: Company code column (e.g. company_code_rbukrs or company_code_bukrs)
--   document_number_col: Document number column (e.g. accounting_document_number_belnr or document_number_belnr)
--   fiscal_year_col: Fiscal year column (e.g. fiscal_year_gjahr)
--   posting_period_col: Posting period column (e.g. posting_period_poper or fiscal_period_monat)
--   posting_date_col: Posting date column (e.g. posting_date_in_the_document_budat or posting_date_budat)
--   cc_client_col: Company code table client column (e.g. mandt or client_mandt)
--   cc_company_code_col: Company code table key column (e.g. bukrs or company_code_bukrs)
--   cc_variant_col: Company code table fiscal year variant column (e.g. periv or fiscal_year_variant_periv)
--   fv_client_col: Variant table client column (e.g. mandt or client_mandt)
--   fv_variant_col: Variant table key column (e.g. periv or fiscal_year_variant_periv)
--   fv_normal_periods_col: Variant table normal posting periods column (e.g. anzbp or number_of_posting_periods_anzbp)
--   fv_special_periods_col: Variant table special periods column (e.g. anzsp or number_of_special_periods_anzsp)
--   min_valid_date: Earliest allowed posting date in YYYY-MM-DD format (e.g. 1990-01-01)
--   max_future_days: Maximum allowed days in the future relative to CURRENT_DATE() (e.g. 365)

SELECT
  t.`${client_col}` AS client_id,
  t.`${company_code_col}` AS company_code,
  t.`${document_number_col}` AS document_number,
  t.`${fiscal_year_col}` AS fiscal_year,
  t.`${posting_period_col}` AS posting_period,
  cc.`${cc_variant_col}` AS fiscal_year_variant,
  t.`${posting_date_col}` AS posting_date,
  fv.`${fv_normal_periods_col}` AS max_normal_periods,
  fv.`${fv_special_periods_col}` AS max_special_periods
FROM ${self()} AS t
LEFT JOIN ${ref("${company_code_table}")} AS cc
  ON t.`${client_col}` = cc.`${cc_client_col}`
  AND t.`${company_code_col}` = cc.`${cc_company_code_col}`
LEFT JOIN ${ref("${fiscal_variant_table}")} AS fv
  ON t.`${client_col}` = fv.`${fv_client_col}`
  AND cc.`${cc_variant_col}` = fv.`${fv_variant_col}`
WHERE
  -- 1. Unmapped, NULL, or initial ('0000') fiscal year / posting period
  t.`${fiscal_year_col}` IS NULL
  OR TRIM(CAST(t.`${fiscal_year_col}` AS STRING)) = ''
  OR SAFE_CAST(t.`${fiscal_year_col}` AS INT64) IS NULL
  OR SAFE_CAST(t.`${fiscal_year_col}` AS INT64) <= 0
  OR t.`${posting_period_col}` IS NULL
  OR TRIM(CAST(t.`${posting_period_col}` AS STRING)) = ''
  -- 2. Missing Fiscal Year Variant definition or period outside [0, ANZBP + ANZSP]
  OR fv.`${fv_variant_col}` IS NULL
  OR SAFE_CAST(t.`${posting_period_col}` AS INT64) IS NULL
  OR SAFE_CAST(t.`${posting_period_col}` AS INT64) < 0
  OR SAFE_CAST(t.`${posting_period_col}` AS INT64) > (
    COALESCE(NULLIF(SAFE_CAST(fv.`${fv_normal_periods_col}` AS INT64), 0), 12)
    + COALESCE(SAFE_CAST(fv.`${fv_special_periods_col}` AS INT64), 4)
  )
  -- 3. Temporal boundary anomaly on non-carryforward periods (period 000 carries initial BUDAT)
  OR (
    COALESCE(SAFE_CAST(t.`${posting_period_col}` AS INT64), -1) != 0
    AND (
      SAFE_CAST(t.`${posting_date_col}` AS DATE) IS NULL
      OR SAFE_CAST(t.`${posting_date_col}` AS DATE) < DATE('${min_valid_date}')
      OR SAFE_CAST(t.`${posting_date_col}` AS DATE) > DATE_ADD(CURRENT_DATE(), INTERVAL ${max_future_days} DAY)
    )
  )


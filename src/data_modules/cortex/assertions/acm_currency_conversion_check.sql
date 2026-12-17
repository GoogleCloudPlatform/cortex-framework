-- Copyright 2026 Google LLC
--
-- Licensed under the Apache License, Version 2.0 (the "License");
-- you may not use this file except in compliance with the License.
-- You may obtain a copy of the License at
--
--     https://www.apache.org/licenses/LICENSE-2.0
--
-- Template 1: Salesforce Advanced Currency Management (ACM) Conversion Accuracy
-- Target Models: opportunities, opportunities_history
-- Salesforce Reference: DatedConversionRate ([StartDate, NextStartDate) effective window)
--   with CurrencyType static ConversionRate fallback and corporate currency DecimalPlaces rounding.
--   Prerequisite: Requires a Multi-Currency / Advanced Currency Management (ACM) Salesforce org with
--   `currency_type` and `dated_conversion_rate` deployed in `foundations/sfdc` (single-currency orgs
--   without these tables deployed must keep this assertion disabled so Dataform compilation does not
--   fail on missing table references).
--
-- Validates that corporate-currency converted amounts in the target model match
-- ROUND(SAFE_DIVIDE(transaction_amount, COALESCE(dated_rate, static_rate)), corporate_decimal_places)
-- within the specified numeric tolerance (and are NULL when transaction_amount is NULL).
--
-- Required Parameters:
--   entity_key_col: Primary key column on the target table (e.g. opportunity_id or opportunity_history_id)
--   currency_col: Transaction ISO 4217 currency code column on the target table (e.g. currency_iso_code)
--   effective_date_col: Effective date column used for DatedConversionRate lookup (e.g. close_date; note that
--     opportunities_history converts both amount and prev_amount using close_date, not prev_close_date)
--   amount_col: Transaction-currency amount column on the target table (e.g. amount, expected_revenue, prev_amount)
--   converted_amount_col: Corporate-currency converted amount column on the target table (e.g. amount_corporate_currency)
--   tolerance: Maximum allowed absolute rounding difference (e.g. 0.01)

WITH corporate_currency AS (
  SELECT
    IsoCode,
    DecimalPlaces
  FROM
    ${ref("currency_type")}
  WHERE
    IsCorporate IS TRUE
    AND IsActive IS TRUE
  ORDER BY
    IsActive DESC,
    SystemModstamp DESC,
    Id DESC
  LIMIT 1
),
source_currency AS (
  SELECT
    IsoCode,
    ConversionRate
  FROM (
    SELECT
      IsoCode,
      ConversionRate,
      ROW_NUMBER() OVER (
        PARTITION BY IsoCode
        ORDER BY IsActive DESC, SystemModstamp DESC, Id DESC
      ) AS _rn
    FROM
      ${ref("currency_type")}
  )
  WHERE
    _rn = 1
),
dated_rates AS (
  SELECT
    IsoCode,
    StartDate,
    NextStartDate,
    ConversionRate
  FROM (
    SELECT
      IsoCode,
      StartDate,
      NextStartDate,
      ConversionRate,
      ROW_NUMBER() OVER (
        PARTITION BY IsoCode, StartDate
        ORDER BY SystemModstamp DESC, Id DESC
      ) AS _rn
    FROM
      ${ref("dated_conversion_rate")}
  )
  WHERE
    _rn = 1
)
SELECT
  t.`${entity_key_col}` AS entity_key,
  t.`${currency_col}` AS currency_iso_code,
  t.`${effective_date_col}` AS effective_date,
  t.`${amount_col}` AS transaction_amount,
  t.`${converted_amount_col}` AS actual_corporate_amount,
  ROUND(
    SAFE_DIVIDE(
      t.`${amount_col}`,
      COALESCE(dcr.ConversionRate, sc.ConversionRate)
    ),
    cc.DecimalPlaces
  ) AS expected_corporate_amount
FROM
  ${self()} AS t
LEFT JOIN
  dated_rates AS dcr
  ON t.`${currency_col}` = dcr.IsoCode
  AND t.`${effective_date_col}` >= dcr.StartDate
  AND t.`${effective_date_col}` < dcr.NextStartDate
LEFT JOIN
  source_currency AS sc
  ON t.`${currency_col}` = sc.IsoCode
LEFT JOIN
  corporate_currency AS cc
  ON TRUE
WHERE
  (
    t.`${amount_col}` IS NULL
    AND t.`${converted_amount_col}` IS NOT NULL
  )
  OR (
    t.`${amount_col}` IS NOT NULL
    AND (
      t.`${converted_amount_col}` IS NULL
      OR ROUND(
        SAFE_DIVIDE(
          t.`${amount_col}`,
          COALESCE(dcr.ConversionRate, sc.ConversionRate)
        ),
        cc.DecimalPlaces
      ) IS NULL
      OR ABS(
        t.`${converted_amount_col}` - ROUND(
          SAFE_DIVIDE(
            t.`${amount_col}`,
            COALESCE(dcr.ConversionRate, sc.ConversionRate)
          ),
          cc.DecimalPlaces
        )
      ) > CAST(${tolerance} AS NUMERIC)
    )
  )

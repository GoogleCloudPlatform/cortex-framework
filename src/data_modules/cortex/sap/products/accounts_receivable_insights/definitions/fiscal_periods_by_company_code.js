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

// Fiscal period spine of the SAP Accounts Receivable Insights data product: one row per
// company code and regular fiscal period of its fiscal year variant (T001-PERIV, T009/T009B),
// from FISCAL_CALENDAR_YEARS_PAST years before the earlier of the current year and the year of
// filters.reference_date to the year after the later of the two. Covers
// calendar-year variants (XKALE), year-independent and year-dependent (XJABH) variants with
// mid-month period ends (BUTAG), shortened or extended periods (4-4-5 calendars) and any
// number of regular periods (ANZBP), including the year shift RELJR. Company codes whose
// variant has no maintained periods get calendar months. Special periods (013-016) have no
// own date range in SAP and are not part of the spine.
// The line-item details table resolves posting and clearing periods from this spine, and the
// fiscal-period views use it to show periods without activity.

const moduleConfig = config.product[moduleContext.moduleId];
const materializationType = tableConfig.materializationType || "table";
const publish_config = require("includes/publish_config.js");
const publisher = require("includes/publisher.js");

const FISCAL_CALENDAR_YEARS_PAST = 30;

/**
 * Resolves filters.reference_date (same values as accounts_receivable_insights) to SQL.
 * @param {*} value The configured filter value.
 * @return {string} A DATE SQL expression.
 */
function resolveReferenceDate(value) {
  if (value === undefined || value === null || typeof value === "function") {
    return "CURRENT_DATE()";
  }
  const text = String(value).trim();
  if (text === "" || /^CURRENT_DATE(\(\))?$/i.test(text)) {
    return "CURRENT_DATE()";
  }
  if (/^\d{4}-\d{2}-\d{2}$/.test(text)) {
    return `DATE '${text}'`;
  }
  throw new Error(
    "fiscal_periods_by_company_code: filters.reference_date must be CURRENT_DATE() or a " +
      `YYYY-MM-DD date, got '${text}'.`
  );
}

const refDate = resolveReferenceDate((tableConfig.filters || {}).reference_date);

function getFiscalPeriodsSql(
  fiscalYearVariantsRef,
  fiscalYearVariantPeriodsRef,
  startYearExpr,
  endYearExpr
) {
  return `
    WITH
      fiscal_calendar_years AS (
        SELECT calendar_year
        FROM UNNEST(GENERATE_ARRAY((${startYearExpr}) - 1, ${endYearExpr})) AS calendar_year
      ),
      fiscal_calendar_variants AS (
        SELECT
          client_mandt,
          fiscal_year_variant_periv,
          is_calendar_year,
          is_year_dependent
        FROM (
          SELECT
            client_mandt,
            fiscal_year_variant_periv,
            COALESCE(TRIM(CAST(calendar_year_xkale AS STRING)), '') = 'X' AS is_calendar_year,
            COALESCE(TRIM(CAST(year_dependent_xjabh AS STRING)), '') = 'X' AS is_year_dependent,
            ROW_NUMBER() OVER (
              PARTITION BY client_mandt, fiscal_year_variant_periv
              ORDER BY source_last_updated_at DESC
            ) AS _rn
          FROM ${fiscalYearVariantsRef}
        )
        WHERE _rn = 1
      ),
      fiscal_calendar_segment_ends AS (
        SELECT
          variants.client_mandt,
          variants.fiscal_year_variant_periv,
          years.calendar_year AS fiscal_year,
          month_number AS fiscal_period,
          LAST_DAY(DATE(years.calendar_year, month_number, 1), MONTH) AS segment_end_date
        FROM fiscal_calendar_variants AS variants
        CROSS JOIN fiscal_calendar_years AS years
        CROSS JOIN UNNEST(GENERATE_ARRAY(1, 12)) AS month_number
        WHERE variants.is_calendar_year
        UNION ALL
        SELECT
          periods.client_mandt,
          periods.fiscal_year_variant_periv,
          period_years.calendar_year
            + COALESCE(SAFE_CAST(TRIM(CAST(periods.year_shift_reljr AS STRING)) AS INT64), 0)
            AS fiscal_year,
          SAFE_CAST(periods.posting_period_poper AS INT64) AS fiscal_period,
          DATE(
            period_years.calendar_year,
            SAFE_CAST(periods.calendar_month_bumon AS INT64),
            LEAST(
              SAFE_CAST(periods.calendar_day_butag AS INT64),
              EXTRACT(DAY FROM LAST_DAY(
                DATE(period_years.calendar_year, SAFE_CAST(periods.calendar_month_bumon AS INT64), 1),
                MONTH))
            )
          ) AS segment_end_date
        FROM ${fiscalYearVariantPeriodsRef} AS periods
        LEFT JOIN fiscal_calendar_variants AS variants
          ON periods.client_mandt = variants.client_mandt
            AND periods.fiscal_year_variant_periv = variants.fiscal_year_variant_periv
        CROSS JOIN fiscal_calendar_years AS period_years
        WHERE NOT COALESCE(variants.is_calendar_year, FALSE)
          AND SAFE_CAST(periods.calendar_month_bumon AS INT64) BETWEEN 1 AND 12
          AND SAFE_CAST(periods.calendar_day_butag AS INT64) BETWEEN 1 AND 31
          AND (
            (
              COALESCE(variants.is_year_dependent, FALSE)
              AND COALESCE(SAFE_CAST(periods.year_bdatj AS INT64), 0) = period_years.calendar_year
            )
            OR (
              NOT COALESCE(variants.is_year_dependent, FALSE)
              AND COALESCE(SAFE_CAST(periods.year_bdatj AS INT64), 0) = 0
            )
          )
      ),
      fiscal_calendar_segments_unique AS (
        SELECT client_mandt, fiscal_year_variant_periv, fiscal_year, fiscal_period, segment_end_date
        FROM (
          SELECT
            *,
            ROW_NUMBER() OVER (
              PARTITION BY client_mandt, fiscal_year_variant_periv, segment_end_date
              ORDER BY fiscal_year, fiscal_period
            ) AS _rn
          FROM fiscal_calendar_segment_ends
          WHERE segment_end_date IS NOT NULL
            AND fiscal_period IS NOT NULL
        )
        WHERE _rn = 1
      ),
      fiscal_calendar_segments AS (
        SELECT
          client_mandt,
          fiscal_year_variant_periv,
          fiscal_year,
          fiscal_period,
          segment_end_date,
          COALESCE(
            DATE_ADD(
              LAG(segment_end_date) OVER (
                PARTITION BY client_mandt, fiscal_year_variant_periv
                ORDER BY segment_end_date
              ),
              INTERVAL 1 DAY
            ),
            DATE_TRUNC(segment_end_date, MONTH)
          ) AS segment_start_date
        FROM fiscal_calendar_segments_unique
      ),
      fiscal_calendar_periods AS (
        SELECT
          client_mandt,
          fiscal_year_variant_periv,
          fiscal_year,
          fiscal_period,
          MIN(segment_start_date) AS period_start_date,
          MAX(segment_end_date) AS period_end_date
        FROM fiscal_calendar_segments
        GROUP BY client_mandt, fiscal_year_variant_periv, fiscal_year, fiscal_period
      )
    SELECT
      client_mandt,
      fiscal_year_variant_periv,
      fiscal_year,
      fiscal_period,
      CONCAT(CAST(fiscal_year AS STRING), LPAD(CAST(fiscal_period AS STRING), 3, '0'))
        AS fiscal_year_period,
      period_start_date,
      period_end_date
    FROM fiscal_calendar_periods
    WHERE fiscal_year >= ${startYearExpr}
  `;
}

const publishConfig = publish_config.getPublishConfig(
  materializationType,
  tableConfig,
  moduleConfig,
  ["client_mandt", "company_code_bukrs", "fiscal_year_period"]
);

const sources = moduleConfig.sources;
const startYearExpr =
  `EXTRACT(YEAR FROM LEAST(CURRENT_DATE(), ${refDate})) - ${FISCAL_CALENDAR_YEARS_PAST}`;
const endYearExpr = `EXTRACT(YEAR FROM GREATEST(CURRENT_DATE(), ${refDate})) + 1`;

publisher.publish(moduleContext.moduleId + "_" + tableConfig.tableName, publishConfig).query(
  (ctx) => `
WITH
  company_codes AS (
    SELECT
      client_mandt,
      company_code_bukrs,
      NULLIF(TRIM(fiscal_year_variant_periv), '') AS fiscal_year_variant_periv
    FROM (
      SELECT
        *,
        ROW_NUMBER() OVER (
          PARTITION BY client_mandt, company_code_bukrs
          ORDER BY source_last_updated_at DESC
        ) AS _rn
      FROM ${ctx.ref(sources.sapGlobalSettings.datasetId, "company_codes")}
    )
    WHERE _rn = 1
  ),
  variant_periods AS (
    ${getFiscalPeriodsSql(
      ctx.ref(sources.sapFiscalYearVariants.datasetId, "fiscal_year_variants"),
      ctx.ref(sources.sapFiscalYearVariants.datasetId, "fiscal_year_variant_periods"),
      startYearExpr,
      endYearExpr
    )}
  ),
  company_variant_periods AS (
    SELECT
      company_codes.client_mandt,
      company_codes.company_code_bukrs,
      company_codes.fiscal_year_variant_periv,
      periods.fiscal_year,
      periods.fiscal_period,
      periods.fiscal_year_period,
      periods.period_start_date,
      periods.period_end_date,
      FALSE AS is_calendar_month_fallback
    FROM company_codes
    INNER JOIN variant_periods AS periods
      ON company_codes.client_mandt = periods.client_mandt
        AND company_codes.fiscal_year_variant_periv = periods.fiscal_year_variant_periv
  ),
  company_calendar_month_periods AS (
    -- Company codes without maintained fiscal periods: calendar months, as in the line-item
    -- details table's fallback.
    SELECT
      company_codes.client_mandt,
      company_codes.company_code_bukrs,
      company_codes.fiscal_year_variant_periv,
      EXTRACT(YEAR FROM month_start) AS fiscal_year,
      EXTRACT(MONTH FROM month_start) AS fiscal_period,
      FORMAT_DATE('%Y0%m', month_start) AS fiscal_year_period,
      month_start AS period_start_date,
      LAST_DAY(month_start, MONTH) AS period_end_date,
      TRUE AS is_calendar_month_fallback
    FROM company_codes
    LEFT JOIN (
      SELECT DISTINCT client_mandt, company_code_bukrs
      FROM company_variant_periods
    ) AS companies_with_periods
      ON company_codes.client_mandt = companies_with_periods.client_mandt
        AND company_codes.company_code_bukrs = companies_with_periods.company_code_bukrs
    CROSS JOIN UNNEST(
      GENERATE_DATE_ARRAY(
        DATE(${startYearExpr}, 1, 1),
        DATE(${endYearExpr}, 12, 1),
        INTERVAL 1 MONTH
      )
    ) AS month_start
    WHERE companies_with_periods.company_code_bukrs IS NULL
  ),
  spine AS (
    SELECT * FROM company_variant_periods
    UNION ALL
    SELECT * FROM company_calendar_month_periods
  )
SELECT
  spine.client_mandt AS client_mandt,
  spine.company_code_bukrs AS company_code_bukrs,
  spine.fiscal_year_variant_periv AS fiscal_year_variant_periv,
  spine.fiscal_year AS fiscal_year,
  spine.fiscal_period AS fiscal_period,
  spine.fiscal_year_period AS fiscal_year_period,
  spine.period_start_date AS period_start_date,
  spine.period_end_date AS period_end_date,
  spine.is_calendar_month_fallback AS is_calendar_month_fallback,
  CURRENT_TIMESTAMP() AS bq_loaded_at
FROM spine
`
);

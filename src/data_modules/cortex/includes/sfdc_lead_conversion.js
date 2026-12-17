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

/**
 * Shared Dataform SQL helpers for Salesforce converted-Lead attribution windows
 * and Contact-fallback activity matching across SFDC data products.
 */

/**
 * Maximum UTC attribution window after a Lead's `converted_date` `D`: `36` hours
 * (`D+1 12:00 UTC`), corresponding to `UTC-12` (the latest UTC instant of any
 * local calendar date `D` worldwide).
 *
 * Note on `Lead.ConvertedDate` `DATE`-only timezone ambiguity: Salesforce stores
 * `Lead.ConvertedDate` as an org/user-local `DATE` without timezone metadata.
 * Consequently, `D-1 UTC` APAC morning repeat Leads (created before `D 00:00 UTC`
 * on local date `D`) fall back to the `D+1 12:00 UTC` bound for the prior Lead,
 * while concurrent Americas repeat Leads created on `D` morning UTC (within
 * `[D 00:00 UTC, D+1 12:00 UTC)`) can truncate the earlier Lead's undated window
 * to the newer Lead's `created_date`.
 */
const MAX_CONVERSION_WINDOW_HOURS = 36;

const PREDICATE_OPTION_KEYS = new Set([
  "activityCreatedExpr",
  "activityDateExpr",
  "whatIdExpr",
  "leadAlias",
  "oppCreatedExpr",
  "indent",
]);

function fail(fnName, message) {
  throw new Error(`sfdc_lead_conversion.${fnName}: ${message}`);
}

/**
 * Validates that a SQL identifier or expression argument is a non-empty string.
 *
 * @param {string} fnName Calling helper name for error context.
 * @param {string} label Parameter label for error messages.
 * @param {*} value Candidate SQL string value.
 * @returns {string} Validated string value.
 */
function sqlName(fnName, label, value) {
  if (typeof value !== "string" || value.trim() === "") {
    fail(fnName, `${label} must be a non-empty string, got ${JSON.stringify(value)}.`);
  }
  return value;
}

/**
 * Emits a single top-level `converted_leads_by_contact` CTE encapsulating the
 * internal deduplication (`converted_leads_dedup`), windowing
 * (`converted_leads_windowed`), bound resolution (`converted_leads_bounds`),
 * and monotonic smoothing (`converted_leads_monotonic`) CTEs so internal CTE
 * names do not leak into callers' top-level `WITH` clauses.
 *
 * Note: `converted_leads_dedup` strictly filters `converted_date IS NOT NULL`,
 * so downstream window bounds and activity predicates can rely on a non-null
 * conversion date. Same-day groups deterministically pick the earliest-created
 * surviving Lead (`created_date ASC, lead_id ASC`) and project its
 * `created_date` (`winner.lead_created_datestamp`) as `lead_created_datestamp`,
 * scoping `what_id` to `NULL` or the surviving Lead's `converted_account_id`
 * and pre-conversion `converted_opportunity_id` (tasks reparented onto a
 * non-surviving sibling's distinct Opportunity are intentionally excluded so
 * `converted_opportunity_id` remains 1:1).
 * `converted_leads_monotonic` enforces cumulative `MAX` over
 * `raw_conversion_window_end_ts` so `[prev_conversion_window_end_ts,
 * conversion_window_end_ts)` windows remain non-overlapping across 3+ Leads
 * (collapsing dominated concurrent windows into empty `[E, E)` intervals).
 *
 * @param {string} leadsTableRef Qualified BigQuery reference to the SFDC leads table.
 * @returns {string} Single `converted_leads_by_contact AS (...)` CTE definition.
 * @throws {Error} When `leadsTableRef` is not a non-empty string.
 */
function buildConvertedLeadsCtes(leadsTableRef) {
  const tableRef = sqlName("buildConvertedLeadsCtes", "leadsTableRef", leadsTableRef);
  return `converted_leads_by_contact AS (
  WITH converted_leads_dedup AS (
    SELECT
      deduped.converted_contact_id AS converted_contact_id,
      deduped.converted_date AS converted_date,
      deduped.winner.lead_id AS lead_id,
      deduped.winner.converted_account_id AS converted_account_id,
      deduped.winner.converted_opportunity_id AS converted_opportunity_id,
      deduped.winner.lead_created_datestamp AS lead_created_datestamp
    FROM (
      SELECT
        raw_leads.converted_contact_id AS converted_contact_id,
        raw_leads.converted_date AS converted_date,
        ARRAY_AGG(
          STRUCT(
            raw_leads.lead_id AS lead_id,
            raw_leads.converted_account_id AS converted_account_id,
            raw_leads.converted_opportunity_id AS converted_opportunity_id,
            raw_leads.created_date AS lead_created_datestamp
          )
          ORDER BY
            IF(raw_leads.created_date IS NULL, 1, 0) ASC,
            raw_leads.created_date ASC,
            raw_leads.lead_id ASC
          LIMIT 1
        )[SAFE_OFFSET(0)] AS winner
      FROM
        ${tableRef} AS raw_leads
      WHERE
        COALESCE(raw_leads.is_converted, FALSE)
        AND NOT COALESCE(raw_leads.is_deleted, FALSE)
        AND raw_leads.converted_contact_id IS NOT NULL
        AND raw_leads.converted_date IS NOT NULL
      GROUP BY
        raw_leads.converted_contact_id,
        raw_leads.converted_date
    ) AS deduped
  ),
  converted_leads_windowed AS (
    SELECT
      converted_leads_dedup.converted_contact_id AS converted_contact_id,
      converted_leads_dedup.lead_id AS lead_id,
      converted_leads_dedup.converted_date AS converted_date,
      converted_leads_dedup.converted_account_id AS converted_account_id,
      converted_leads_dedup.converted_opportunity_id AS converted_opportunity_id,
      converted_leads_dedup.lead_created_datestamp AS lead_created_datestamp,
      LAG(converted_leads_dedup.converted_date) OVER (
        PARTITION BY converted_leads_dedup.converted_contact_id
        ORDER BY
          converted_leads_dedup.converted_date ASC,
          converted_leads_dedup.lead_id ASC
      ) AS prev_converted_date,
      LEAD(converted_leads_dedup.lead_created_datestamp) OVER (
        PARTITION BY converted_leads_dedup.converted_contact_id
        ORDER BY
          converted_leads_dedup.converted_date ASC,
          converted_leads_dedup.lead_id ASC
      ) AS next_lead_created_datestamp
    FROM
      converted_leads_dedup AS converted_leads_dedup
  ),
  converted_leads_bounds AS (
    SELECT
      converted_leads_windowed.converted_contact_id AS converted_contact_id,
      converted_leads_windowed.lead_id AS lead_id,
      converted_leads_windowed.converted_date AS converted_date,
      converted_leads_windowed.converted_account_id AS converted_account_id,
      converted_leads_windowed.converted_opportunity_id AS converted_opportunity_id,
      converted_leads_windowed.lead_created_datestamp AS lead_created_datestamp,
      converted_leads_windowed.prev_converted_date AS prev_converted_date,
      CASE
        WHEN converted_leads_windowed.next_lead_created_datestamp IS NOT NULL
          AND converted_leads_windowed.next_lead_created_datestamp
            >= TIMESTAMP(converted_leads_windowed.converted_date)
          AND converted_leads_windowed.next_lead_created_datestamp
            < TIMESTAMP_ADD(
              TIMESTAMP(converted_leads_windowed.converted_date),
              INTERVAL ${MAX_CONVERSION_WINDOW_HOURS} HOUR
            )
          AND (
            converted_leads_windowed.lead_created_datestamp IS NULL
            OR converted_leads_windowed.next_lead_created_datestamp
              > converted_leads_windowed.lead_created_datestamp
          )
          THEN converted_leads_windowed.next_lead_created_datestamp
        -- D+1 12:00 UTC is the last UTC instant of local calendar date D at UTC-12.
        ELSE TIMESTAMP_ADD(
          TIMESTAMP(converted_leads_windowed.converted_date),
          INTERVAL ${MAX_CONVERSION_WINDOW_HOURS} HOUR
        )
      END AS raw_conversion_window_end_ts
    FROM
      converted_leads_windowed AS converted_leads_windowed
  ),
  converted_leads_monotonic AS (
    SELECT
      converted_leads_bounds.converted_contact_id AS converted_contact_id,
      converted_leads_bounds.lead_id AS lead_id,
      converted_leads_bounds.converted_date AS converted_date,
      converted_leads_bounds.converted_account_id AS converted_account_id,
      converted_leads_bounds.converted_opportunity_id AS converted_opportunity_id,
      converted_leads_bounds.lead_created_datestamp AS lead_created_datestamp,
      converted_leads_bounds.prev_converted_date AS prev_converted_date,
      MAX(converted_leads_bounds.raw_conversion_window_end_ts) OVER (
        PARTITION BY converted_leads_bounds.converted_contact_id
        ORDER BY
          converted_leads_bounds.converted_date ASC,
          converted_leads_bounds.lead_id ASC
        ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
      ) AS conversion_window_end_ts
    FROM
      converted_leads_bounds AS converted_leads_bounds
  )
  SELECT
    converted_leads_monotonic.converted_contact_id AS converted_contact_id,
    converted_leads_monotonic.lead_id AS lead_id,
    converted_leads_monotonic.converted_date AS converted_date,
    converted_leads_monotonic.converted_account_id AS converted_account_id,
    converted_leads_monotonic.converted_opportunity_id AS converted_opportunity_id,
    converted_leads_monotonic.lead_created_datestamp AS lead_created_datestamp,
    converted_leads_monotonic.prev_converted_date AS prev_converted_date,
    converted_leads_monotonic.conversion_window_end_ts AS conversion_window_end_ts,
    LAG(converted_leads_monotonic.conversion_window_end_ts) OVER (
      PARTITION BY converted_leads_monotonic.converted_contact_id
      ORDER BY
        converted_leads_monotonic.converted_date ASC,
        converted_leads_monotonic.lead_id ASC
    ) AS prev_conversion_window_end_ts
  FROM
    converted_leads_monotonic AS converted_leads_monotonic
)`;
}

/**
 * Emits the polymorphic `what_id` and three-branch temporal predicates that
 * constrain Contact-fallback (`who_id = converted_contact_id`) activity joins.
 *
 * Eligibility guarantees `${leadAlias}.converted_date IS NOT NULL` because it
 * originates from `converted_leads_dedup`, and reads
 * `${leadAlias}.lead_created_datestamp` across all three temporal branches.
 *
 * @param {object} options SQL expression and formatting arguments.
 * @param {string} options.activityCreatedExpr SQL expression for activity creation timestamp.
 * @param {string} options.activityDateExpr SQL expression for activity due/calendar date.
 * @param {string} options.whatIdExpr SQL expression for polymorphic `what_id`.
 * @param {string} options.leadAlias Alias of the converted-Lead relation in scope.
 * @param {string} options.oppCreatedExpr SQL expression for the converted Opportunity creation timestamp.
 * @param {string} [options.indent="    "] Leading indentation for each emitted line.
 * @returns {string} Multi-line SQL predicate beginning with `AND (...)`.
 * @throws {Error} When `options` is missing/invalid, contains unknown keys, or fails argument validation.
 */
function buildConvertedContactActivityPredicate(options) {
  if (!options || typeof options !== "object" || Array.isArray(options)) {
    fail(
      "buildConvertedContactActivityPredicate",
      `options must be a non-null object, got ${JSON.stringify(options)}.`
    );
  }

  const unknownKeys = Object.keys(options).filter((key) => !PREDICATE_OPTION_KEYS.has(key));
  if (unknownKeys.length > 0) {
    fail(
      "buildConvertedContactActivityPredicate",
      `unknown option(s) ${unknownKeys.join(", ")} (known: ${[...PREDICATE_OPTION_KEYS].join(", ")}).`
    );
  }

  const activityCreatedExpr = sqlName(
    "buildConvertedContactActivityPredicate",
    "activityCreatedExpr",
    options.activityCreatedExpr
  );
  const activityDateExpr = sqlName(
    "buildConvertedContactActivityPredicate",
    "activityDateExpr",
    options.activityDateExpr
  );
  const whatIdExpr = sqlName(
    "buildConvertedContactActivityPredicate",
    "whatIdExpr",
    options.whatIdExpr
  );
  const leadAlias = sqlName(
    "buildConvertedContactActivityPredicate",
    "leadAlias",
    options.leadAlias
  );
  const oppCreatedExpr = sqlName(
    "buildConvertedContactActivityPredicate",
    "oppCreatedExpr",
    options.oppCreatedExpr
  );

  let indent = "    ";
  if (options.indent !== undefined) {
    if (typeof options.indent !== "string") {
      fail(
        "buildConvertedContactActivityPredicate",
        `indent must be a string, got ${JSON.stringify(options.indent)}.`
      );
    }
    indent = options.indent;
  }

  const p = indent;
  const leadCreatedExpr = `${leadAlias}.lead_created_datestamp`;
  return [
    `${p}AND (`,
    `${p}  ${whatIdExpr} IS NULL`,
    `${p}  OR ${whatIdExpr} = ${leadAlias}.converted_account_id`,
    `${p}  OR (`,
    `${p}    ${whatIdExpr} = ${leadAlias}.converted_opportunity_id`,
    `${p}    AND (`,
    `${p}      ${oppCreatedExpr} IS NULL`,
    `${p}      OR ${activityCreatedExpr} < ${oppCreatedExpr}`,
    `${p}    )`,
    `${p}  )`,
    `${p})`,
    `${p}-- Eligibility guarantees ${leadAlias}.converted_date IS NOT NULL via converted_leads_dedup.`,
    `${p}AND (`,
    `${p}  (`,
    `${p}    ${activityCreatedExpr} IS NOT NULL`,
    `${p}    AND ${activityDateExpr} IS NOT NULL`,
    `${p}    AND (`,
    `${p}      ${leadCreatedExpr} IS NULL`,
    `${p}      OR ${leadAlias}.converted_date < DATE_SUB(DATE(${leadCreatedExpr}), INTERVAL 1 DAY)`,
    `${p}      OR ${activityCreatedExpr} >= ${leadCreatedExpr}`,
    `${p}    )`,
    `${p}    AND ${activityCreatedExpr} < TIMESTAMP_ADD(TIMESTAMP(${leadAlias}.converted_date), INTERVAL ${MAX_CONVERSION_WINDOW_HOURS} HOUR)`,
    `${p}    AND ${activityDateExpr} <= ${leadAlias}.converted_date`,
    `${p}    AND (`,
    `${p}      ${leadAlias}.prev_converted_date IS NULL`,
    `${p}      OR ${activityDateExpr} > ${leadAlias}.prev_converted_date`,
    `${p}    )`,
    `${p}  )`,
    `${p}  OR (`,
    `${p}    ${activityCreatedExpr} IS NOT NULL`,
    `${p}    AND ${activityDateExpr} IS NULL`,
    `${p}    AND (`,
    `${p}      ${leadCreatedExpr} IS NULL`,
    `${p}      OR ${leadAlias}.converted_date < DATE_SUB(DATE(${leadCreatedExpr}), INTERVAL 1 DAY)`,
    `${p}      OR ${activityCreatedExpr} >= ${leadCreatedExpr}`,
    `${p}    )`,
    `${p}    AND ${activityCreatedExpr} < ${leadAlias}.conversion_window_end_ts`,
    `${p}    AND (`,
    `${p}      ${leadAlias}.prev_conversion_window_end_ts IS NULL`,
    `${p}      OR ${activityCreatedExpr} >= ${leadAlias}.prev_conversion_window_end_ts`,
    `${p}    )`,
    `${p}  )`,
    `${p}  OR (`,
    `${p}    ${activityCreatedExpr} IS NULL`,
    `${p}    AND ${activityDateExpr} IS NOT NULL`,
    `${p}    AND (`,
    `${p}      ${leadCreatedExpr} IS NULL`,
    `${p}      OR ${leadAlias}.converted_date < DATE_SUB(DATE(${leadCreatedExpr}), INTERVAL 1 DAY)`,
    `${p}      OR ${activityDateExpr} >= LEAST(DATE(${leadCreatedExpr}), ${leadAlias}.converted_date)`,
    `${p}    )`,
    `${p}    AND ${activityDateExpr} <= ${leadAlias}.converted_date`,
    `${p}    AND (`,
    `${p}      ${leadAlias}.prev_converted_date IS NULL`,
    `${p}      OR ${activityDateExpr} > ${leadAlias}.prev_converted_date`,
    `${p}    )`,
    `${p}  )`,
    `${p})`
  ].join("\n");
}

module.exports = {
  MAX_CONVERSION_WINDOW_HOURS,
  buildConvertedLeadsCtes,
  buildConvertedContactActivityPredicate
};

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
 * Incremental rebuild helpers for the Cortex 6 compatible stock snapshot tables
 * (stock_monthly_snapshots and stock_weekly_snapshots, ECC and S/4).
 *
 * A snapshot row holds the movements of one stock key in one period (a calendar month,
 * or a week that starts on Sunday and ends on Saturday) and the running cumulative
 * quantity and amount of that key.
 *
 * Incremental runs cannot use the period end date as a watermark: SAP posts into the
 * open MM periods (MARV current and previous period) and late entries for old posting
 * dates exist, so a new movement can belong to a period that is already written. The
 * replication timestamp is used instead. An incremental run is one BigQuery script:
 *   1. preOps: one scan of the source stores the run's cutoff (newest `recordstamp`)
 *      and the earliest period with a row replicated after the stored watermark in a
 *      session temp table, then every period from that period on is deleted (every
 *      row while a watermark is missing, e.g. on the first run after an upgrade);
 *   2. query: rebuilds every period after the latest remaining one from source rows up
 *      to the cutoff, and carries each stock key's balance forward from that key's own
 *      latest remaining row. Rows replicated after the cutoff are left for the next run;
 *   3. postOps: rows without a watermark get the run's cutoff (Dataform builds the
 *      MERGE column list from the table schema read before the preOps, so on the run
 *      that adds the column the rebuilt rows carry the cutoff instead of their own
 *      newest `recordstamp`), then the temp table is dropped.
 * Each row keeps the newest contributing `recordstamp` in source_last_updated_at.
 * Not detected: physical deletes in the source (operation_flag 'D', e.g. archiving of
 * material documents), posting date changes that move a movement to a later period
 * (the vacated period is not rebuilt), and rows that arrive with a `recordstamp` at or
 * before the stored watermark. A full refresh recalculates the tables from the current
 * source rows.
 */

/** Lower bound for missing posting dates; full and incremental runs use the same value. */
const MISSING_POSTING_DATE = "DATE '1900-01-01'";

/** Lower bound for missing replication timestamps. */
const MISSING_RECORDSTAMP = "TIMESTAMP '1900-01-01 00:00:00+00'";

/**
 * Returns the name of the session temp table with the state of an incremental run.
 *
 * @param {string} periodColumn Period end column of the snapshot table.
 * @return {string} Temp table name.
 */
function stateTable(periodColumn) {
  return `_cortex_v6_${periodColumn}_state`;
}

/**
 * Returns the SQL expression of the period end date of a posting date.
 *
 * @param {string} postingDate SQL expression of the posting date (BUDAT).
 * @param {string} granularity "MONTH" or "WEEK(SUNDAY)".
 * @return {string} SQL expression of type DATE.
 */
function periodEnd(postingDate, granularity) {
  return `LAST_DAY(COALESCE(${postingDate}, ${MISSING_POSTING_DATE}), ${granularity})`;
}

/**
 * Returns the SQL expression of the replication timestamp of a source row.
 *
 * @param {string} recordstamp SQL expression of the source `recordstamp`.
 * @return {string} SQL expression of type TIMESTAMP.
 */
function sourceTimestamp(recordstamp) {
  return `COALESCE(${recordstamp}, ${MISSING_RECORDSTAMP})`;
}

/**
 * Returns the incremental filter on new source rows (alias `src`): periods after the
 * latest remaining period, replicated up to the run's cutoff.
 *
 * @param {!Object} ctx Dataform context.
 * @param {string} postingDate SQL expression of the posting date.
 * @param {string} granularity "MONTH" or "WEEK(SUNDAY)".
 * @param {string} periodColumn Period end column of the snapshot table.
 * @return {string} SQL predicate (empty for full refreshes).
 */
function newPeriodsFilter(ctx, postingDate, granularity, periodColumn) {
  return ctx.when(
    ctx.incremental(),
    `AND ${periodEnd(postingDate, granularity)} > (
        SELECT COALESCE(MAX(${periodColumn}), DATE '0001-01-01') FROM ${ctx.self()}
      )
      AND ${sourceTimestamp("src.recordstamp")} <= (
        SELECT cutoff_recordstamp FROM ${stateTable(periodColumn)}
      )`
  );
}

/**
 * Returns the incremental preOps: add the watermark column, store the run's state and
 * delete every period that has to be rebuilt.
 *
 * @param {!Object} ctx Dataform context.
 * @param {{sourceTable: string, postingDate: string, granularity: string,
 *     periodColumn: string}} options Source table reference, posting date column of
 *     the source alias `src`, period granularity and period end column.
 * @return {!Array<string>} SQL statements (empty for full refreshes).
 */
function rebuildPreOps(ctx, options) {
  if (!ctx.incremental()) {
    return [];
  }
  const { sourceTable, postingDate, granularity, periodColumn } = options;
  const state = stateTable(periodColumn);
  const replicated = sourceTimestamp("src.recordstamp");
  return [
    `ALTER TABLE ${ctx.self()} ADD COLUMN IF NOT EXISTS source_last_updated_at TIMESTAMP`,
    `CREATE OR REPLACE TEMP TABLE ${state} AS
SELECT
  COALESCE(MAX(${replicated}), ${MISSING_RECORDSTAMP}) AS cutoff_recordstamp,
  MIN(
    IF(${replicated} > previous.watermark, ${periodEnd(`src.${postingDate}`, granularity)}, NULL)
  ) AS min_touched_period,
  MAX(previous.needs_full_rebuild) AS needs_full_rebuild
FROM (
  SELECT
    MAX(source_last_updated_at) AS watermark,
    COALESCE(MAX(IF(source_last_updated_at IS NULL, 1, 0)), 1) AS needs_full_rebuild
  FROM ${ctx.self()}
) AS previous
LEFT JOIN ${sourceTable} AS src
  ON TRUE`,
    `DELETE FROM ${ctx.self()}
WHERE (SELECT needs_full_rebuild FROM ${state}) = 1
  OR ${periodColumn} IS NULL
  OR ${periodColumn} >= (SELECT min_touched_period FROM ${state})`,
  ];
}

/**
 * Returns the incremental postOps: give rows without a watermark the run's cutoff and
 * drop the state table.
 *
 * @param {!Object} ctx Dataform context.
 * @param {string} periodColumn Period end column of the snapshot table.
 * @return {!Array<string>} SQL statements (empty for full refreshes).
 */
function watermarkPostOps(ctx, periodColumn) {
  if (!ctx.incremental()) {
    return [];
  }
  const state = stateTable(periodColumn);
  return [
    `UPDATE ${ctx.self()}
SET source_last_updated_at = (SELECT cutoff_recordstamp FROM ${state})
WHERE source_last_updated_at IS NULL`,
    `DROP TABLE IF EXISTS ${state}`,
  ];
}

/**
 * Returns the SELECT of the carried-forward balances: the latest remaining row of every
 * stock key, with blank and NULL key values combined (rows written before the keys were
 * normalized).
 *
 * @param {!Object} ctx Dataform context.
 * @param {{stockKeys: !Array<string>, periodColumn: string, calendarColumn: string,
 *     grain: string}} options Stock key columns (mandt first), period end column,
 *     calendar column (cal_month or cal_week) and grain ("monthly" or "weekly").
 * @return {string} SQL SELECT statement.
 */
function lastSnapshotsQuery(ctx, options) {
  const { stockKeys, periodColumn, calendarColumn, grain } = options;
  const normalized = stockKeys
    .map((key) => (key === "mandt" ? key : `COALESCE(${key}, '') AS ${key}`))
    .join(",\n          ");
  const keys = stockKeys.join(", ");
  return `SELECT
        ${keys},
        cal_year, ${calendarColumn},
        ${periodColumn},
        0 AS total_${grain}_movement_quantity,
        0 AS total_${grain}_movement_amount,
        start_quantity,
        start_amount
      FROM (
        SELECT
          ${keys},
          MAX(cal_year) AS cal_year,
          MAX(${calendarColumn}) AS ${calendarColumn},
          ${periodColumn},
          SUM(quantity_${grain}_cumulative) AS start_quantity,
          SUM(amount_${grain}_cumulative) AS start_amount,
          ROW_NUMBER() OVER (PARTITION BY ${keys} ORDER BY ${periodColumn} DESC) AS _rn
        FROM (
          SELECT
          ${normalized},
          cal_year, ${calendarColumn}, ${periodColumn},
          quantity_${grain}_cumulative, amount_${grain}_cumulative
          FROM ${ctx.self()}
        ) AS snapshots
        GROUP BY ${keys}, ${periodColumn}
      ) AS ranked
      WHERE _rn = 1`;
}

module.exports = {
  lastSnapshotsQuery,
  newPeriodsFilter,
  periodEnd,
  rebuildPreOps,
  sourceTimestamp,
  stateTable,
  watermarkPostOps,
};

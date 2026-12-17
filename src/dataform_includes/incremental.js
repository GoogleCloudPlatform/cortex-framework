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

const sql_helper = require("./sql_helper.js");

const SOURCE_TIMESTAMP_COLUMNS = new Map([
  ["sap", "recordstamp"],
  ["sfdc", "SystemModstamp"],
  ["salesforce", "SystemModstamp"],
]);

const DEFAULT_SOURCE_TYPE = "sap";
const DEFAULT_TARGET_COLUMN = "source_last_updated_at";
const DEFAULT_LOOKBACK_MINUTES = "30";
const EMPTY_TARGET_FALLBACK_TIMESTAMP = "1900-12-25 05:30:00+00";

const OPTION_KEYS = new Set([
  "sourceType",
  "timestampColumn",
  "targetColumn",
  "lookbackMinutes",
]);

const KNOWN_TIMESTAMP_COLS = new Set([
  "recordstamp",
  "systemmodstamp",
  "lastmodifieddate",
  "createddate",
  "source_last_updated_at",
]);

function fail(message) {
  throw new Error(`incremental.getFilter: ${message}`);
}

/**
 * Checks that a column or alias inserted into SQL is a non-empty string. BigQuery remains the
 * authority on column names.
 */
function sqlName(label, value) {
  if (typeof value !== "string" || value.trim() === "") {
    fail(`${label} must be a non-empty string, got ${JSON.stringify(value)}.`);
  }
  return value;
}

function sourceTimestampColumn(sourceType) {
  const column = typeof sourceType === "string"
    ? SOURCE_TIMESTAMP_COLUMNS.get(sourceType.toLowerCase())
    : undefined;
  if (column === undefined) {
    fail(
      `unknown sourceType ${JSON.stringify(sourceType)} ` +
      `(known: ${[...SOURCE_TIMESTAMP_COLUMNS.keys()].join(", ")}). For other sources pass ` +
      `{ timestampColumn: "<column>" } or fully qualified "alias.column" names.`
    );
  }
  return column;
}

function isTimestampColumn(col, defaultCol) {
  const lower = col.toLowerCase();
  return col.includes(".") || KNOWN_TIMESTAMP_COLS.has(lower) || lower === defaultCol.toLowerCase();
}

/**
 * Resolves options, table-level context defaults, and runtime `dataform.projectConfig.vars`
 * (`vars` > per-call `options` > table-level `ctx` lookback > defaults). Anything unrecognized
 * or invalid fails immediately at compile time.
 * @param {string|!Object} [options] Options object or source type shorthand, see getFilter().
 * @param {?Object} [ctx] Optional Dataform context carrying table-level defaults from publisher.js.
 * @returns {{targetColumn: string, defaultCol: string, watermark: ?string, lookbackMinutes: string}}
 */
function resolveOptions(options, ctx = null) {
  if (typeof options === "string") {
    if (!SOURCE_TIMESTAMP_COLUMNS.has(options.toLowerCase())) {
      fail(
        `unknown source type ${JSON.stringify(options)} ` +
        `(known: ${[...SOURCE_TIMESTAMP_COLUMNS.keys()].join(", ")}). A string is a source type; ` +
        `pass a target column as { targetColumn: ${JSON.stringify(options)} }.`
      );
    }
    options = { sourceType: options };
  }
  options = options ?? {};
  if (typeof options !== "object" || Array.isArray(options)) {
    fail(`options must be a source type string or an object, got ${JSON.stringify(options)}.`);
  }

  const unknownKeys = Object.keys(options).filter((key) => !OPTION_KEYS.has(key));
  if (unknownKeys.length > 0) {
    fail(`unknown option(s) ${unknownKeys.join(", ")} (known: ${[...OPTION_KEYS].join(", ")}).`);
  }

  const sourceType = sql_helper.ownOption(options, "sourceType");
  const timestampColumn = sql_helper.ownOption(options, "timestampColumn");
  const targetColumn = sql_helper.ownOption(options, "targetColumn");
  if (sourceType !== undefined && timestampColumn !== undefined) {
    fail("pass either 'sourceType' or 'timestampColumn', not both.");
  }

  const { watermark, lookbackMinutes } = sql_helper.resolveIncrementalOverrides(options, {
    callerLabel: "incremental.getFilter",
    defaultLookbackMinutes: DEFAULT_LOOKBACK_MINUTES,
    ctx,
  });

  return {
    targetColumn: targetColumn === undefined
      ? DEFAULT_TARGET_COLUMN
      : sqlName("'targetColumn'", targetColumn),
    defaultCol: timestampColumn === undefined
      ? sourceTimestampColumn(sourceType === undefined ? DEFAULT_SOURCE_TYPE : sourceType)
      : sqlName("'timestampColumn'", timestampColumn),
    watermark,
    lookbackMinutes,
  };
}

/**
 * Generates a condition string for incremental updates based on timestamp columns.
 * Returns an empty string if not an incremental run.
 *
 * Column resolution rules:
 * - If a column contains a dot (e.g. "acc.SystemModstamp"), is a known timestamp column, or
 *   equals the default timestamp column, it is used directly without modification.
 * - Otherwise it is treated as a table alias and the default timestamp column is appended
 *   (e.g. "acc" -> "acc.SystemModstamp").
 * - With no columns, the default timestamp column is used.
 *
 * The default timestamp column is `options.timestampColumn` when given, otherwise the column
 * of the source type ('sap' -> recordstamp, 'sfdc' -> SystemModstamp; 'sap' when omitted).
 * Single-column predicates compare the bare column (`col >= ...`) so BigQuery can apply dynamic
 * partition pruning when a source table is partitioned on that timestamp column; multi-column
 * predicates keep `GREATEST(IFNULL(...))` so outer-joined `NULL`s do not suppress updates.
 *
 * Runtime watermark and lookback overrides (`vars` > per-call `options` > table config > defaults):
 * - `vars.cortex_watermark_override`: validated at compile time as a strict ISO-8601/RFC 3339
 *   timestamp with explicit UTC (`Z`) or numeric timezone offset (`±HH` / `±HH:MM`), strictly
 *   after `1900-01-01 00:00:00+00` (use `--full-refresh`, or `--vars='cortex_full_refresh=<table>'`
 *   for governed RLS/CLS incremental models, to reload rows with `NULL` source timestamps) and
 *   not in the future. Clamps the incremental lower bound via
 *   `LEAST(TIMESTAMP('<value>'), <default_lower_bound>)` so an override can only widen the
 *   default window, never narrow it—even on quiet, lagging, or empty targets during multi-table
 *   `--tags` or `--include-dependents` runs. Pair `vars.cortex_watermark_override` with targeted
 *   backfill runs rather than persisting it in `workflow_settings.yaml`.
 * - `vars.cortex_lookback_minutes` / `options.lookbackMinutes` / table `lookbackMinutes`:
 *   integer in `0..5259600` (up to 10 years) overriding the default 30-minute lookback window
 *   (`INTERVAL <n> MINUTE`).
 *
 * @param {!Object} ctx The Dataform context object.
 * @param {string|!Array<string>} [timestampColumns] Timestamp column(s) or table alias(es).
 * @param {string|!Object} [options={}] Options object or shorthand:
 *   - string: Source type ('sap', 'sfdc', 'salesforce'), same as { sourceType: <string> }.
 *   - object: { sourceType?: 'sap' | 'sfdc', timestampColumn?: string, targetColumn?: string,
 *     lookbackMinutes?: number | string }.
 * @returns {string} The condition string or empty string.
 * @throws {Error} On an unknown source type or option, on conflicting options (`sourceType` with
 *   `timestampColumn`), on an invalid `vars.cortex_watermark_override` or non-integer/negative
 *   `lookbackMinutes`, and on a column, alias, or string option value that is not a non-empty
 *   string.
 */
function getFilter(ctx, timestampColumns, options = {}) {
  const { targetColumn, defaultCol, watermark, lookbackMinutes } = resolveOptions(options, ctx);

  const noColumns = timestampColumns === undefined || timestampColumns === null ||
    (Array.isArray(timestampColumns) && timestampColumns.length === 0);
  const columns = noColumns ? [defaultCol] : [].concat(timestampColumns);

  const resolvedCols = columns.map((entry) => {
    const col = sqlName("each timestamp column or alias", entry);
    return isTimestampColumn(col, defaultCol) ? col : `${col}.${defaultCol}`;
  });

  const lhs = resolvedCols.length > 1
    ? `GREATEST(${resolvedCols
        .map((col) => `IFNULL(${col}, TIMESTAMP('${sql_helper.NULL_SENTINEL_TIMESTAMP}'))`)
        .join(", ")})`
    : resolvedCols[0];

  const isIncremental = Boolean(ctx.incremental());
  if (!isIncremental) {
    return ctx.when(false, "", "");
  }

  const incMeta = sql_helper.getIncrementalContext(ctx);
  const selfPartitionFilter =
    incMeta &&
    typeof incMeta.selfPartitionFilter === "string" &&
    incMeta.selfPartitionFilter.trim() !== ""
      ? incMeta.selfPartitionFilter.trim()
      : "";
  const selfWhereClause = selfPartitionFilter ? `\n      WHERE ${selfPartitionFilter}` : "";

  const defaultSubquery = `(
      SELECT IF(
        MAX(${targetColumn}) IS NULL,
        TIMESTAMP("${EMPTY_TARGET_FALLBACK_TIMESTAMP}"),
        TIMESTAMP_SUB(MAX(${targetColumn}), INTERVAL ${lookbackMinutes} MINUTE)
      )
      FROM ${ctx.self()}${selfWhereClause}
    )`;

  if (watermark !== null) {
    return ctx.when(
      true,
      `${lhs} >= LEAST(\n      TIMESTAMP('${watermark}'),\n      ${defaultSubquery}\n    )`,
      ""
    );
  }

  return ctx.when(true, `${lhs} >= ${defaultSubquery}`, "");
}

/**
 * Generates a WHERE clause for incremental updates based on timestamp columns.
 * Keep for backward compatibility.
 * @param {!Object} ctx The Dataform context object.
 * @param {string|!Array<string>} [timestampColumns] Timestamp column(s) or table alias(es).
 * @param {string|!Object} [options={}] Options object or source type shorthand, see getFilter().
 * @returns {string} The WHERE clause string.
 */
function getWhere(ctx, timestampColumns, options = {}) {
  const condition = getFilter(ctx, timestampColumns, options);
  const warning = "-- Deprecation Warning: Please adjust your JS file to use the new getFilter approach.\n";
  return condition ? `${warning}WHERE ${condition}` : warning;
}

module.exports = {
  getWhere,
  getFilter,
};

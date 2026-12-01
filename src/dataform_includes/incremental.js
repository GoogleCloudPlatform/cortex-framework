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

const SOURCE_TIMESTAMP_COLUMNS = new Map([
  ["sap", "recordstamp"],
  ["sfdc", "SystemModstamp"],
  ["salesforce", "SystemModstamp"],
]);

const DEFAULT_SOURCE_TYPE = "sap";
const DEFAULT_TARGET_COLUMN = "source_last_updated_at";
const OPTION_KEYS = new Set(["sourceType", "timestampColumn", "targetColumn"]);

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
 * Checks that a value inserted into the SQL is a non-empty string. The name itself is not
 * inspected: BigQuery is the authority on column names.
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
 * Resolves the target column and the default source timestamp column from `options`.
 * Anything that is not recognised is an error; defaults apply only to what was omitted.
 * @param {string|!Object} [options] Options object or source type shorthand, see getFilter().
 * @returns {{targetColumn: string, defaultCol: string}}
 */
function resolveOptions(options) {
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

  const { sourceType, timestampColumn, targetColumn } = options;
  if (sourceType !== undefined && timestampColumn !== undefined) {
    fail("pass either 'sourceType' or 'timestampColumn', not both.");
  }

  return {
    targetColumn: targetColumn === undefined
      ? DEFAULT_TARGET_COLUMN
      : sqlName("'targetColumn'", targetColumn),
    defaultCol: timestampColumn === undefined
      ? sourceTimestampColumn(sourceType === undefined ? DEFAULT_SOURCE_TYPE : sourceType)
      : sqlName("'timestampColumn'", timestampColumn),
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
 * Column names, aliases, `timestampColumn` and `targetColumn` are inserted into the SQL as
 * given; they only have to be non-empty strings.
 *
 * @param {!Object} ctx The Dataform context object.
 * @param {string|!Array<string>} [timestampColumns] Timestamp column(s) or table alias(es).
 * @param {string|!Object} [options={}] Options object or shorthand:
 *   - string: Source type ('sap', 'sfdc', 'salesforce'), same as { sourceType: <string> }.
 *   - object: { sourceType?: 'sap' | 'sfdc', timestampColumn?: string, targetColumn?: string }.
 *     Use `timestampColumn` for any other source; it cannot be combined with `sourceType`.
 *     `targetColumn` is the timestamp column of the target table (default
 *     `source_last_updated_at`).
 * @returns {string} The condition string or empty string.
 * @throws {Error} On an unknown source type or option, on `sourceType` together with
 *   `timestampColumn`, and on a column, alias or option value that is not a non-empty string.
 */
function getFilter(ctx, timestampColumns, options = {}) {
  const { targetColumn, defaultCol } = resolveOptions(options);

  const noColumns = timestampColumns === undefined || timestampColumns === null ||
    (Array.isArray(timestampColumns) && timestampColumns.length === 0);
  const columns = noColumns ? [defaultCol] : [].concat(timestampColumns);

  const timestampChecks = columns.map((entry) => {
    const col = sqlName("each timestamp column or alias", entry);
    const fullCol = isTimestampColumn(col, defaultCol) ? col : `${col}.${defaultCol}`;
    return `IFNULL(${fullCol}, TIMESTAMP('1900-01-01 00:00:00+00'))`;
  });

  const greatestTimestamp = timestampChecks.length > 1
    ? `GREATEST(${timestampChecks.join(', ')})`
    : timestampChecks[0];

  return ctx.when(
    ctx.incremental(),
    `${greatestTimestamp} >= (
      SELECT TIMESTAMP_SUB(
        IFNULL(MAX(${targetColumn}), TIMESTAMP("1900-12-25 05:30:00+00")),
        INTERVAL 30 MINUTE
      )
      FROM ${ctx.self()}
    )`,
    ""
  );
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

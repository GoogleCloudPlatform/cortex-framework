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
 * Generates a WHERE clause from an array of conditions.
 * Filters out empty conditions and joins them with AND.
 * @param {!Array<string>} conditions The array of SQL conditions.
 * @returns {string} The WHERE clause string or empty string.
 */
function buildDynamicWhere(conditions) {
  const validConditions = conditions.filter(c => c && c.trim() !== "");

  if (validConditions.length === 0) {
    return "";
  }

  return `WHERE ${validConditions.join(" AND ")}`;
}

/**
 * Escapes a value for safe interpolation inside a single-quoted BigQuery SQL string literal.
 * Escapes backslashes before single quotes and normalizes carriage returns/newlines.
 * @param {*} val The value to escape.
 * @returns {string} The escaped string content (without surrounding single quotes).
 */
function escapeSqlStringLiteral(val) {
  return String(val)
    .replace(/\\/g, "\\\\")
    .replace(/'/g, "\\'")
    .replace(/\r/g, "\\r")
    .replace(/\n/g, "\\n");
}

/**
 * Formats an array of values for use in an SQL IN clause.
 * Returns "NULL" when the input is not a non-empty array so `IN (NULL)` compiles safely.
 * @param {!Array<string|number>} arr The array of values to format.
 * @returns {string} The formatted string for the IN clause (e.g., "'A', 'B', 'C'").
 */
function formatFilterArray(arr) {
  if (!Array.isArray(arr) || arr.length === 0) {
    return "NULL";
  }
  return arr.map(val => `'${escapeSqlStringLiteral(val)}'`).join(', ');
}

/**
 * Resolves a finite numeric configuration value, falling back to defaultValue when
 * the input is not a number/non-empty numeric string or produces NaN / Infinity.
 * @param {*} val The configured value to parse.
 * @param {number} defaultValue The finite fallback number.
 * @returns {number} A finite number safe for SQL interpolation.
 */
function resolveFiniteNumber(val, defaultValue) {
  if (
    (typeof val !== "number" && typeof val !== "string") ||
    (typeof val === "string" && val.trim() === "")
  ) {
    return defaultValue;
  }
  const parsed = Number(val);
  return Number.isFinite(parsed) ? parsed : defaultValue;
}

/**
 * Builds a BigQuery CASE expression to parse SAP validity timestamps/dates (`DEC(15,0)`,
 * 8-digit `YYYYMMDD`, full ISO timestamps, or ISO `YYYY-MM-DD`) into TIMESTAMP.
 * @param {string} fieldName The name of the field/column to parse.
 * @param {boolean} isUpperBound True for `valid_to` (open-ended sentinels and NULL on invalid input);
 *     false for `valid_from` (non-null fallback to `1900-01-01 00:00:00+00`).
 * @returns {string} The SQL CASE statement string.
 */
function buildValidityTimestampCase(fieldName, isUpperBound) {
  const strExpr = `TRIM(CAST(${fieldName} AS STRING))`;
  const intExpr = `SAFE_CAST(SAFE_CAST(${strExpr} AS NUMERIC) AS INT64)`;
  const fullIsoExpr = `COALESCE(
      SAFE.PARSE_TIMESTAMP('%Y-%m-%d %H:%M:%E*S%Ez', ${strExpr}),
      SAFE.PARSE_TIMESTAMP('%Y-%m-%dT%H:%M:%E*S%Ez', ${strExpr}),
      TIMESTAMP(SAFE.PARSE_DATETIME('%Y-%m-%d %H:%M:%E*S', ${strExpr}), 'UTC'),
      TIMESTAMP(SAFE.PARSE_DATETIME('%Y-%m-%dT%H:%M:%E*S', ${strExpr}), 'UTC')
    )`;
  const emptySentinel = isUpperBound
    ? "TIMESTAMP('9999-12-31 23:59:59+00')"
    : "TIMESTAMP('1900-01-01 00:00:00+00')";
  const upperSentinelWhen = isUpperBound
    ? `\n    WHEN ${intExpr} = 99991231235959 OR ${intExpr} = 99991231 OR REGEXP_CONTAINS(${strExpr}, r'^9999-12-31([T ]23:59:59(\\.0+)?([+-]00:?00|Z)?)?$') THEN TIMESTAMP('9999-12-31 23:59:59+00')`
    : "";
  const wrapFallback = expr =>
    isUpperBound ? expr : `COALESCE(${expr}, TIMESTAMP('1900-01-01 00:00:00+00'))`;
  const elseExpr = isUpperBound
    ? "CAST(NULL AS TIMESTAMP)"
    : "TIMESTAMP('1900-01-01 00:00:00+00')";

  return `CASE
    WHEN ${fieldName} IS NULL OR ${strExpr} = '' OR ${intExpr} = 0 THEN ${emptySentinel}${upperSentinelWhen}
    WHEN ${fullIsoExpr} IS NOT NULL THEN ${fullIsoExpr}
    WHEN REGEXP_CONTAINS(${strExpr}, r'^\\d{4}-\\d{2}-\\d{2}$') THEN ${wrapFallback(
      `TIMESTAMP(SAFE.PARSE_DATE('%Y-%m-%d', ${strExpr}))`
    )}
    WHEN ${intExpr} BETWEEN 10101 AND 99991231 THEN ${wrapFallback(
      `TIMESTAMP(SAFE.PARSE_DATE('%Y%m%d', LPAD(CAST(${intExpr} AS STRING), 8, '0')))`
    )}
    WHEN ${intExpr} BETWEEN 10101000000 AND 99991231235959 THEN ${wrapFallback(
      `SAFE.PARSE_TIMESTAMP('%Y%m%d%H%M%S', LPAD(CAST(${intExpr} AS STRING), 14, '0'))`
    )}
    ELSE ${elseExpr}
  END`;
}

/**
 * Parses a 14-digit/8-digit validity start ('from') value or ISO date/timestamp from SAP into a
 * non-null BigQuery TIMESTAMP, falling back to `1900-01-01 00:00:00+00`.
 * @param {string} fieldName The name of the field/column to parse.
 * @returns {string} The SQL CASE statement string.
 */
function parseValidityFromTimestamp(fieldName) {
  return buildValidityTimestampCase(fieldName, false);
}

/**
 * Parses a 14-digit/8-digit validity end ('to') value or ISO date/timestamp from SAP into a
 * BigQuery TIMESTAMP, mapping SAP empty/open-ended sentinels to `9999-12-31 23:59:59+00` and
 * unparseable non-empty inputs to `NULL`.
 * @param {string} fieldName The name of the field/column to parse.
 * @returns {string} The SQL CASE statement string.
 */
function parseValidityToTimestamp(fieldName) {
  return buildValidityTimestampCase(fieldName, true);
}

const DATE_PARTITION_GRAINS = new Set(["DAY", "MONTH", "YEAR"]);
const TIMESTAMP_PARTITION_GRAINS = new Set(["HOUR", "DAY", "MONTH", "YEAR"]);

/**
 * Returns the BigQuery partition expression (the part after `PARTITION BY`) for a table's
 * partition details, shared by foundations (`FoundationBuilder.resolve_partition_details`)
 * and products (`publish_config.getPublishConfig`).
 *
 * The type that decides the expression is `dataType`, the column's physical BigQuery type;
 * otherwise it falls back to `partitionType` (`DATE` when neither is given). `INT64` and
 * `INTEGER` name the same type. `timeGrain` defaults to `DAY`.
 *
 * A declared `time` names no column type. Without `dataType` the type is unknown, as for a
 * foundation whose source table does not exist yet, and a `DATE` column is assumed (a
 * `TIMESTAMP` one for `HOUR`, which a `DATE` column does not have). BigQuery accepts the
 * resulting `MONTH`, `YEAR` and `HOUR` expressions for every column type that has the grain,
 * so the assumption only decides the `DAY` grain. Where it is wrong, BigQuery rejects the
 * expression when the table is created; it cannot produce another partitioning.
 *
 * @param {?{column: string, partitionType: (string|undefined), dataType: (string|undefined),
 *     timeGrain: (string|undefined), rangeStart: (number|undefined),
 *     rangeEnd: (number|undefined), rangeInterval: (number|undefined)}} partition
 *     Partition details.
 * @returns {?string} The partition expression, or null when there is nothing to partition
 *     by: no partition details, no column, or an integer column without a complete range.
 * @throws {Error} If the deciding type, `timeGrain`, or integer range has no valid partition
 *     expression in BigQuery.
 */
function getPartitionExpression(partition) {
  if (!partition || !partition.column) {
    return null;
  }
  const column = `\`${partition.column}\``;
  const grain = String(partition.timeGrain || "DAY").toUpperCase();
  let declaredType = String(partition.partitionType || "DATE").toUpperCase();
  if (declaredType === "TIME") {
    declaredType = grain === "HOUR" ? "TIMESTAMP" : "DATE";
  }
  const type = String(partition.dataType || declaredType).toUpperCase();

  switch (type) {
    case "INT64":
    case "INTEGER": {
      // An integer column can only be partitioned through RANGE_BUCKET.
      const range = [partition.rangeStart, partition.rangeEnd, partition.rangeInterval];
      if (range.some(value => value === undefined || value === null)) {
        return null;
      }
      if (
        !range.every(value => typeof value === "number" && Number.isInteger(value)) ||
        partition.rangeStart >= partition.rangeEnd ||
        partition.rangeInterval <= 0
      ) {
        throw new Error(
          `Cannot partition column '${partition.column}' by integer range (${range.join(", ")}): ` +
            "rangeStart, rangeEnd and rangeInterval must be integers with rangeStart < rangeEnd " +
            "and rangeInterval > 0."
        );
      }
      return `RANGE_BUCKET(CAST(${column} AS INT64), GENERATE_ARRAY(${range.join(", ")}))`;
    }
    case "DATE":
      if (!DATE_PARTITION_GRAINS.has(grain)) {
        throw new Error(
          `Cannot partition column '${partition.column}' (DATE) by timeGrain '${partition.timeGrain}': ` +
            "supported grains are DAY, MONTH, YEAR."
        );
      }
      // BigQuery rejects DATE(<date column>): a DATE column is partitioned on directly.
      return grain === "DAY" ? column : `DATE_TRUNC(${column}, ${grain})`;
    case "DATETIME":
    case "TIMESTAMP":
      if (!TIMESTAMP_PARTITION_GRAINS.has(grain)) {
        throw new Error(
          `Cannot partition column '${partition.column}' (${type}) by timeGrain '${partition.timeGrain}': ` +
            "supported grains are HOUR, DAY, MONTH, YEAR."
        );
      }
      return grain === "DAY" ? `DATE(${column})` : `TIMESTAMP_TRUNC(${column}, ${grain})`;
    default:
      throw new Error(
        `Cannot partition by column '${partition.column}' of type '${type}': ` +
          "BigQuery partitions on DATE, DATETIME, TIMESTAMP or INT64 columns."
      );
  }
}

const VALID_SQL_IDENTIFIER_RE = /^[A-Za-z_][A-Za-z0-9_]*$/;

function validateSelfTableSql(selfTableSql) {
  if (typeof selfTableSql !== "string" || selfTableSql.trim().length === 0) {
    throw new Error("selfTableSql must be a non-empty string.");
  }
  return selfTableSql.trim();
}

function validateSqlIdentifiers(columns, paramName) {
  if (!Array.isArray(columns) || columns.length === 0) {
    throw new Error(`${paramName} must be a non-empty array of column names.`);
  }
  return columns.map((col) => {
    if (typeof col !== "string" || !VALID_SQL_IDENTIFIER_RE.test(col)) {
      throw new Error(`Invalid SQL identifier in ${paramName}: ${String(col)}`);
    }
    return col;
  });
}

const ALLOWED_SENTINEL_CLEANUP_OPTION_KEYS = new Set([
  "clusterBoundColumns",
  "childLookup",
  "partitionDetails",
  "bigqueryConfig",
]);

const ALLOWED_CHILD_LOOKUP_KEYS = new Set(["tableSql", "keyPairs", "nonEmptyColumns"]);

const PARTITION_WRAPPER_RE =
  /^(?:DATE|DATETIME|TIMESTAMP|DATE_TRUNC|DATETIME_TRUNC|TIMESTAMP_TRUNC|RANGE_BUCKET|CAST|TIMESTAMP_SECONDS|TIMESTAMP_MILLIS|TIMESTAMP_MICROS|UNIX_SECONDS|UNIX_MILLIS|UNIX_MICROS|UNIX_DATE)$/i;
const SQL_LITERAL_KEYWORDS = new Set([
  "NULL", "TRUE", "FALSE", "CURRENT_DATE", "CURRENT_DATETIME", "CURRENT_TIMESTAMP",
]);

const NULL_SENTINEL_TIMESTAMP = "1900-01-01 00:00:00+00";
const NULL_SENTINEL_EPOCH_MICROS = BigInt(Date.UTC(1900, 0, 1, 0, 0, 0)) * 1000n;
const WATERMARK_OVERRIDE_VAR = "cortex_watermark_override";
const LOOKBACK_MINUTES_VAR = "cortex_lookback_minutes";
// Shared with Python LookbackMinutes (10 years = 365.25 * 10 * 24 * 60 minutes).
const MAX_LOOKBACK_MINUTES = 5259600;
const STRICT_ISO_TIMESTAMP_RE =
  /^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2}):(\d{2})(?:\.(\d{1,6}))?(Z|z|[+-]\d{2}(?::\d{2})?)$/;
const INCREMENTAL_CONTEXT_SYMBOL = Symbol("cortex.incremental.context");

function unwrapPartitionExpr(expr) {
  const openIdx = expr.indexOf("(");
  if (openIdx === -1) {
    return "";
  }
  const fnName = expr.slice(0, openIdx).trim();
  if (fnName !== "" && !PARTITION_WRAPPER_RE.test(fnName)) {
    return "";
  }
  const isCast = /^CAST$/i.test(fnName);
  let depth = 0;
  let splitIdx = -1;
  let inQuote = "";
  for (let i = openIdx; i < expr.length; i += 1) {
    const ch = expr[i];
    if (inQuote) {
      if (ch === "\\" && inQuote !== "`") {
        i += 1;
      } else if (ch === inQuote) {
        inQuote = "";
      }
      continue;
    }
    if (ch === "'" || ch === '"' || ch === "`") {
      inQuote = ch;
    } else if (ch === "(") {
      depth += 1;
    } else if (ch === ")") {
      depth -= 1;
      if (depth === 0) {
        if (i !== expr.length - 1 || (isCast && splitIdx === -1)) {
          return "";
        }
        return expr.slice(openIdx + 1, splitIdx === -1 ? i : splitIdx).trim();
      }
    } else if (depth === 1 && splitIdx === -1 && fnName !== "") {
      if (!isCast && ch === ",") {
        splitIdx = i;
      } else if (isCast && !/[A-Za-z0-9_$]/.test(expr[i - 1]) && /^AS\b/i.test(expr.slice(i))) {
        splitIdx = i;
      }
    }
  }
  return "";
}

/**
 * Extracts the underlying partition column SQL identifier (or `_PARTITIONDATE` / `_PARTITIONTIME`
 * pseudo-column) from a BigQuery `PARTITION BY` expression, unwrapping nested supported wrapper
 * functions such as `DATE_TRUNC(DATE(ts), MONTH)` or `DATE(TIMESTAMP_SECONDS(ts))`.
 *
 * @param {string} rawExpr Raw BigQuery `PARTITION BY` expression.
 * @returns {string} Backticked column identifier, `_PARTITIONDATE`/`_PARTITIONTIME`, or `""`.
 */
function extractPartitionColumnFromExpression(rawExpr) {
  if (typeof rawExpr !== "string") {
    return "";
  }
  let expr = rawExpr.trim();
  for (let depth = 0; expr && depth < 16; depth += 1) {
    const isBackticked = expr.startsWith("`") && expr.endsWith("`");
    const unquoted = isBackticked ? expr.slice(1, -1) : expr;
    if (VALID_SQL_IDENTIFIER_RE.test(unquoted)) {
      const upper = unquoted.toUpperCase();
      if (upper === "_PARTITIONDATE" || upper === "_PARTITIONTIME") {
        return upper;
      }
      return !isBackticked && SQL_LITERAL_KEYWORDS.has(upper) ? "" : `\`${unquoted}\``;
    }
    expr = unwrapPartitionExpr(expr);
  }
  return "";
}

/**
 * Extracts the partition column SQL identifier (or ingestion pseudo-column) for partition-safe DML
 * and self-table watermark queries.
 *
 * @param {?Object} bigqueryConfig Dataform `config.bigquery` object.
 * @param {?Object} partitionDetails Optional `config.partitionDetails` or `config.partition`.
 * @returns {string} Backticked column identifier, `_PARTITIONDATE`/`_PARTITIONTIME`, or `""`.
 */
function extractPartitionFilterColumn(bigqueryConfig, partitionDetails) {
  const bq = bigqueryConfig && typeof bigqueryConfig === "object" ? bigqueryConfig : {};
  const rawExpr = typeof bq.partitionBy === "string" ? bq.partitionBy.trim() : "";
  if (rawExpr) {
    const parsed = extractPartitionColumnFromExpression(rawExpr);
    if (parsed) {
      return parsed;
    }
  }
  const pd = partitionDetails && typeof partitionDetails === "object" ? partitionDetails : null;
  if (pd) {
    const rawCol = pd.column || pd.field;
    if (typeof rawCol === "string" && VALID_SQL_IDENTIFIER_RE.test(rawCol.trim())) {
      return `\`${rawCol.trim()}\``;
    }
    const rawType = String(pd.partitionType || pd.partition_type || pd.type || "").toLowerCase();
    if (rawType === "ingestion_time") {
      return "_PARTITIONTIME";
    }
  }
  return "";
}

/**
 * Returns true when `requirePartitionFilter` is strictly enabled (`=== true`) on either
 * `bigqueryConfig` or `partitionDetails`.
 *
 * @param {?Object} bigqueryConfig Dataform `config.bigquery` object.
 * @param {?Object} partitionDetails Optional `config.partitionDetails` or `config.partition`.
 * @returns {boolean}
 */
function hasRequirePartitionFilter(bigqueryConfig, partitionDetails) {
  const bq = bigqueryConfig && typeof bigqueryConfig === "object" ? bigqueryConfig : null;
  const pd = partitionDetails && typeof partitionDetails === "object" ? partitionDetails : null;
  return Boolean(
    (bq && bq.requirePartitionFilter === true) ||
      (pd && (pd.requirePartitionFilter === true || pd.require_partition_filter === true))
  );
}

function resolveRequiredPartitionColumn(callerLabel, bigqueryConfig, partitionDetails) {
  if (!hasRequirePartitionFilter(bigqueryConfig, partitionDetails)) {
    return "";
  }
  const partCol = extractPartitionFilterColumn(bigqueryConfig, partitionDetails);
  if (!partCol) {
    const rawExpr =
      bigqueryConfig && typeof bigqueryConfig.partitionBy === "string"
        ? bigqueryConfig.partitionBy.trim()
        : "";
    throw new Error(
      `${callerLabel}: requirePartitionFilter is enabled, ` +
        "but no partition column could be resolved" +
        (rawExpr ? ` from bigquery.partitionBy=${JSON.stringify(rawExpr)}` : "") +
        "."
    );
  }
  return partCol;
}

/**
 * Builds an all-partitions `WHERE` predicate (`(<col> IS NOT NULL OR <col> IS NULL)`) for
 * self-table scans and `MERGE ON` clauses when `requirePartitionFilter === true`. Fails fast
 * at compile time if `requirePartitionFilter` is enabled but no partition column can be resolved.
 *
 * @param {?Object} bigqueryConfig Dataform `config.bigquery` object.
 * @param {?Object} partitionDetails Optional `config.partitionDetails` or `config.partition`.
 * @param {string=} tableAlias Optional table alias prefix (e.g., `"T"`).
 * @returns {?string} Parenthesized all-partitions predicate, or `null` when not required.
 */
function buildAllPartitionsWherePredicate(bigqueryConfig, partitionDetails, tableAlias = "") {
  const partCol = resolveRequiredPartitionColumn(
    "sql_helper.buildAllPartitionsWherePredicate",
    bigqueryConfig,
    partitionDetails
  );
  if (!partCol) {
    return null;
  }
  const qualCol = tableAlias ? `${tableAlias}.${partCol}` : partCol;
  return `(${qualCol} IS NOT NULL OR ${qualCol} IS NULL)`;
}

function ownOption(options, key) {
  return options && Object.prototype.hasOwnProperty.call(options, key) ? options[key] : undefined;
}

function getProjectVar(name) {
  const vars =
    typeof dataform !== "undefined" && dataform && dataform.projectConfig
      ? dataform.projectConfig.vars
      : null;
  if (!vars || typeof vars !== "object" || !Object.prototype.hasOwnProperty.call(vars, name)) {
    return undefined;
  }
  return vars[name] === "" ? undefined : vars[name];
}

/**
 * Parses and validates an unquoted `INTERVAL <n> MINUTE` lookback argument at compile time,
 * accepting an integer number or digit string in `[0, MAX_LOOKBACK_MINUTES]` (up to 10 years).
 *
 * @param {string} callerLabel Caller name prefix for error messages.
 * @param {string} label Option or variable label for error messages.
 * @param {*} value Raw lookback value.
 * @returns {string} Canonical integer string within `0..MAX_LOOKBACK_MINUTES`.
 */
function parseLookbackMinutes(callerLabel, label, value) {
  let parsed;
  if (typeof value === "number" && Number.isSafeInteger(value) && value >= 0) {
    parsed = value;
  } else if (typeof value === "string" && /^\s*\d+\s*$/.test(value)) {
    const normalized = value.trim().replace(/^0+(?=\d)/, "");
    const num = Number(normalized);
    if (Number.isSafeInteger(num) && String(num) === normalized) {
      parsed = num;
    }
  }
  if (parsed === undefined || parsed > MAX_LOOKBACK_MINUTES) {
    throw new Error(
      `${callerLabel}: ${label} must be an integer between 0 and ${MAX_LOOKBACK_MINUTES}, got ${JSON.stringify(value)}.`
    );
  }
  return String(parsed);
}

/**
 * Validates `vars.cortex_watermark_override` at compile time: strict ISO-8601/RFC 3339 with
 * explicit `Z` or `±HH[:MM]` offset (`±14:00`), real calendar date, `> 1900-01-01 00:00:00+00`,
 * and `<= nowMs`.
 *
 * @param {string} callerLabel Caller name prefix for error messages.
 * @param {string} label Variable label for error messages.
 * @param {*} value Raw timestamp string.
 * @param {number=} nowMs Reference wall-clock epoch milliseconds (defaults to `Date.now()`).
 * @returns {string} Validated timestamp literal safe for `TIMESTAMP('...')`.
 */
function parseWatermarkOverride(callerLabel, label, value, nowMs = Date.now()) {
  const fail = (reason) => {
    throw new Error(`${callerLabel}: ${label} ${reason}, got ${JSON.stringify(value)}.`);
  };
  if (typeof value !== "string" || value.trim() === "") {
    fail("must be a non-empty string");
  }
  const trimmed = value.trim();
  const match = trimmed.match(STRICT_ISO_TIMESTAMP_RE);
  if (!match) {
    fail("must be an ISO-8601/RFC 3339 timestamp with explicit timezone (e.g. '2025-01-01T00:00:00Z')");
  }
  const [, yr, mo, dy, hr, mi, sc, frac = "", tz] = match;
  const [year, month, day, hour, minute, second] = [yr, mo, dy, hr, mi, sc].map(Number);
  const utcDate = new Date(0);
  utcDate.setUTCFullYear(year, month - 1, day);
  utcDate.setUTCHours(hour, minute, second, 0);
  if (
    month < 1 || month > 12 || day < 1 || day > 31 || hour > 23 || minute > 59 || second > 59 ||
    utcDate.getUTCFullYear() !== year || utcDate.getUTCMonth() !== month - 1 || utcDate.getUTCDate() !== day
  ) {
    fail("is not a valid calendar timestamp");
  }
  let offsetMinutes = 0;
  if (tz !== "Z" && tz !== "z") {
    const [offHours, offMins = 0] = tz.slice(1).split(":").map(Number);
    const absOffset = offHours * 60 + offMins;
    if (offMins > 59 || absOffset > 14 * 60) {
      fail("timezone offset must be within -14:00..+14:00");
    }
    offsetMinutes = (tz[0] === "-" ? -1 : 1) * absOffset;
  }
  const utcMicros =
    (BigInt(utcDate.getTime()) - BigInt(offsetMinutes) * 60000n) * 1000n +
    BigInt(frac.padEnd(6, "0"));
  if (utcMicros <= NULL_SENTINEL_EPOCH_MICROS) {
    fail(
      `must be after ${NULL_SENTINEL_TIMESTAMP}; use --full-refresh ` +
        "(or --vars='cortex_full_refresh=<table>' for governed RLS/CLS incremental models) " +
        "to reload rows with NULL source timestamps"
    );
  }
  if (utcMicros > BigInt(nowMs) * 1000n) {
    fail("must not be in the future");
  }
  return tz === "z" ? `${trimmed.slice(0, -1)}Z` : trimmed;
}

/**
 * Attaches frozen read-only incremental action metadata to a gated Dataform context using a
 * private non-enumerable symbol.
 *
 * @param {!Object} ctx Dataform context proxy.
 * @param {?Object} metadata Metadata object (e.g., `{ selfPartitionFilter }`).
 * @returns {!Object} The same context object.
 */
function attachIncrementalContext(ctx, metadata) {
  if (!ctx || typeof ctx !== "object" || !metadata || typeof metadata !== "object") {
    return ctx;
  }
  Object.defineProperty(ctx, INCREMENTAL_CONTEXT_SYMBOL, {
    value: Object.freeze({ ...metadata }),
    enumerable: false,
    configurable: false,
    writable: false,
  });
  return ctx;
}

/**
 * Reads frozen incremental action metadata previously attached by `publisher.js`.
 *
 * @param {?Object} ctx Dataform context object.
 * @returns {?Object} Frozen metadata object, or `null` when absent.
 */
function getIncrementalContext(ctx) {
  if (!ctx || typeof ctx !== "object") {
    return null;
  }
  const meta = ctx[INCREMENTAL_CONTEXT_SYMBOL];
  return meta && typeof meta === "object" ? meta : null;
}

/**
 * Resolves a partition column SQL accessor matching `publish_config.getPublishConfig` precedence
 * (`partitionDetails` takes priority over `bigqueryConfig.partitionBy`).
 * @param {?Object} partitionDetails Optional `tableConfig.partitionDetails` object.
 * @param {?Object} bigqueryConfig Optional `tableConfig.bigquery` object.
 * @returns {?function(string): string} Alias-to-column SQL formatter, or null if unpartitioned.
 */
function resolveSentinelPartitionAccessor(partitionDetails, bigqueryConfig) {
  if (
    partitionDetails &&
    typeof partitionDetails.column === "string" &&
    partitionDetails.column.trim() !== ""
  ) {
    const partExpr = getPartitionExpression(partitionDetails);
    if (partExpr) {
      const col = validateSqlIdentifiers(
        [partitionDetails.column.trim()],
        "options.partitionDetails.column"
      )[0];
      return (alias) => `${alias}.\`${col}\``;
    }
  }

  if (bigqueryConfig && typeof bigqueryConfig.partitionBy === "string") {
    const rawExpr = bigqueryConfig.partitionBy.trim();
    if (rawExpr !== "") {
      const partCol = extractPartitionColumnFromExpression(rawExpr);
      if (partCol) {
        return (alias) => `${alias}.${partCol}`;
      }
      throw new Error(
        `Unable to extract partition column identifier from options.bigqueryConfig.partitionBy: ${rawExpr}`
      );
    }
  }

  return null;
}

/**
 * Validates an optional `childLookup` descriptor used to restrict empty-sentinel probes to rows
 * whose joined lookup key has at least one non-empty child row in the lookup source table.
 * @param {?Object} childLookup Raw `options.childLookup` object.
 * @returns {?string} Validated `EXISTS (SELECT 1 FROM ... AS child_row ...)` SQL predicate, or null.
 */
function resolveChildLookupPredicate(childLookup) {
  if (childLookup === undefined || childLookup === null) {
    return null;
  }
  if (typeof childLookup !== "object" || Array.isArray(childLookup)) {
    throw new Error("options.childLookup must be a plain object when provided.");
  }
  for (const key of Object.keys(childLookup)) {
    if (!ALLOWED_CHILD_LOOKUP_KEYS.has(key)) {
      throw new Error(`Unsupported key in options.childLookup: ${key}`);
    }
  }
  const childTableSql = validateSelfTableSql(childLookup.tableSql);
  if (!Array.isArray(childLookup.keyPairs) || childLookup.keyPairs.length === 0) {
    throw new Error("options.childLookup.keyPairs must be a non-empty array of [targetCol, childCol] pairs.");
  }
  const joinPreds = childLookup.keyPairs.map((pair, idx) => {
    if (!Array.isArray(pair) || pair.length !== 2) {
      throw new Error(
        `options.childLookup.keyPairs[${idx}] must be a 2-element [targetCol, childCol] array.`
      );
    }
    const [targetCol, childCol] = validateSqlIdentifiers(
      pair,
      `options.childLookup.keyPairs[${idx}]`
    );
    return `child_row.\`${childCol}\` = target_row.\`${targetCol}\``;
  });
  const nonEmptyCols = validateSqlIdentifiers(
    childLookup.nonEmptyColumns,
    "options.childLookup.nonEmptyColumns"
  );
  const nonEmptyPred = nonEmptyCols
    .map((col) => `(child_row.\`${col}\` IS NOT NULL AND child_row.\`${col}\` != '')`)
    .join(" OR ");
  return `EXISTS (SELECT 1 FROM ${childTableSql} AS child_row WHERE ${joinPreds.join(" AND ")} AND (${nonEmptyPred}))`;
}

/**
 * Builds a BigQuery GoogleSQL DELETE statement (or `stub_probe`-guarded BigQuery script when
 * cluster or partition options are provided) to remove stale empty-string or legacy NULL
 * sentinel rows when matching non-NULL sibling rows exist for the same parent key.
 *
 * @param {string} selfTableSql Qualified target table SQL expression (e.g., ctx.self()).
 * @param {Array<string>} parentKeyCols Base/parent unique key column names.
 * @param {Array<string>} sentinelKeyCols Left-joined unique key column names defaulted to ''.
 * @param {?Object=} options Optional cluster-bound and partition filter configuration.
 * @returns {string} BigQuery post-operation SQL statement or script.
 */
function buildSentinelCleanupPostOp(selfTableSql, parentKeyCols, sentinelKeyCols, options = {}) {
  const targetSql = validateSelfTableSql(selfTableSql);
  const parents = validateSqlIdentifiers(parentKeyCols, "parentKeyCols");
  const sentinels = validateSqlIdentifiers(sentinelKeyCols, "sentinelKeyCols");
  const parentSet = new Set(parents);

  const opts = options === undefined || options === null ? {} : options;
  if (typeof opts !== "object" || Array.isArray(opts)) {
    throw new Error("options must be a plain object.");
  }
  for (const key of Object.keys(opts)) {
    if (!ALLOWED_SENTINEL_CLEANUP_OPTION_KEYS.has(key)) {
      throw new Error(`Unsupported option in buildSentinelCleanupPostOp: ${key}`);
    }
  }

  if (
    opts.partitionDetails !== undefined &&
    opts.partitionDetails !== null &&
    (typeof opts.partitionDetails !== "object" || Array.isArray(opts.partitionDetails))
  ) {
    throw new Error("options.partitionDetails must be a plain object when provided.");
  }

  let bqClusterCols = null;
  if (opts.bigqueryConfig !== undefined && opts.bigqueryConfig !== null) {
    if (typeof opts.bigqueryConfig !== "object" || Array.isArray(opts.bigqueryConfig)) {
      throw new Error("options.bigqueryConfig must be a plain object when provided.");
    }
    if (
      opts.bigqueryConfig.requirePartitionFilter !== undefined &&
      typeof opts.bigqueryConfig.requirePartitionFilter !== "boolean"
    ) {
      throw new Error("options.bigqueryConfig.requirePartitionFilter must be a boolean.");
    }
    if (
      opts.bigqueryConfig.partitionBy !== undefined &&
      opts.bigqueryConfig.partitionBy !== null &&
      typeof opts.bigqueryConfig.partitionBy !== "string"
    ) {
      throw new Error("options.bigqueryConfig.partitionBy must be a string when provided.");
    }
    if (opts.bigqueryConfig.clusterBy !== undefined && opts.bigqueryConfig.clusterBy !== null) {
      if (!Array.isArray(opts.bigqueryConfig.clusterBy)) {
        throw new Error("options.bigqueryConfig.clusterBy must be an array when provided.");
      }
      bqClusterCols =
        opts.bigqueryConfig.clusterBy.length > 0
          ? validateSqlIdentifiers(opts.bigqueryConfig.clusterBy, "options.bigqueryConfig.clusterBy")
          : [];
    }
  }

  let fallbackClusterBoundCols = null;
  if (opts.clusterBoundColumns !== undefined && opts.clusterBoundColumns !== null) {
    fallbackClusterBoundCols = validateSqlIdentifiers(
      opts.clusterBoundColumns,
      "options.clusterBoundColumns"
    );
    for (const col of fallbackClusterBoundCols) {
      if (!parentSet.has(col)) {
        throw new Error(
          `options.clusterBoundColumns column '${col}' must belong to parentKeyCols.`
        );
      }
    }
  }

  const resolvedClusterBoundCols =
    bqClusterCols !== null
      ? [...new Set(bqClusterCols.filter((col) => parentSet.has(col)))]
      : fallbackClusterBoundCols
        ? [...new Set(fallbackClusterBoundCols)]
        : [];

  const partAccessor = resolveSentinelPartitionAccessor(
    opts.partitionDetails || null,
    opts.bigqueryConfig || null
  );
  const childLookupSql = resolveChildLookupPredicate(opts.childLookup);
  const useBoundedScript = Boolean(
    bqClusterCols !== null ||
      fallbackClusterBoundCols !== null ||
      partAccessor !== null ||
      childLookupSql !== null
  );

  const targetAllEmpty = sentinels.map((col) => `target_row.\`${col}\` = ''`).join(" AND ");
  const targetAnyNull = sentinels.map((col) => `target_row.\`${col}\` IS NULL`).join(" OR ");
  const targetEmptyCandidate = childLookupSql
    ? `(${targetAllEmpty}) AND ${childLookupSql}`
    : `${targetAllEmpty}`;
  const targetCandidateWhere = `((${targetAnyNull}) OR (${targetEmptyCandidate}))`;
  const parentMatchPredicates = parents
    .map((col) => `matched_row.\`${col}\` = target_row.\`${col}\``)
    .join(" AND ");
  const matchedAllNotNull = sentinels
    .map((col) => `matched_row.\`${col}\` IS NOT NULL`)
    .join(" AND ");
  const matchedAnyNonEmpty = sentinels.map((col) => `matched_row.\`${col}\` != ''`).join(" OR ");

  if (!useBoundedScript) {
    return [
      `DELETE FROM ${targetSql} AS target_row`,
      `WHERE ((${targetAnyNull}) OR (${targetAllEmpty}))`,
      "  AND EXISTS (",
      "    SELECT 1",
      `    FROM ${targetSql} AS matched_row`,
      `    WHERE ${parentMatchPredicates}`,
      `      AND (${matchedAllNotNull})`,
      `      AND ((${targetAnyNull}) OR (${matchedAnyNonEmpty}))`,
      "  )",
    ].join("\n");
  }

  const probeSelectFields = ["      COUNT(1) > 0 AS has_stubs"];
  resolvedClusterBoundCols.forEach((col, idx) => {
    probeSelectFields.push(`      MIN(target_row.\`${col}\`) AS min_bound_${idx}`);
    probeSelectFields.push(`      MAX(target_row.\`${col}\`) AS max_bound_${idx}`);
  });
  if (partAccessor) {
    const targetPart = partAccessor("target_row");
    probeSelectFields.push(
      `      COUNT(CASE WHEN ${targetPart} IS NULL THEN 1 END) > 0 AS has_null_part`
    );
    probeSelectFields.push(`      ARRAY_AGG(DISTINCT ${targetPart} IGNORE NULLS) AS stub_parts`);
  }

  const probeWhereLines = [`    WHERE ${targetCandidateWhere}`];
  if (partAccessor) {
    const targetPart = partAccessor("target_row");
    probeWhereLines.push(`      AND (${targetPart} IS NOT NULL OR ${targetPart} IS NULL)`);
  }

  const deleteOuterWhereLines = [`    WHERE ${targetCandidateWhere}`];
  if (partAccessor) {
    const targetPart = partAccessor("target_row");
    deleteOuterWhereLines.push(
      `      AND ((stub_probe.has_null_part AND ${targetPart} IS NULL) OR ${targetPart} IN UNNEST(stub_probe.stub_parts))`
    );
  }

  const deleteInnerPredicates = [];
  resolvedClusterBoundCols.forEach((col, idx) => {
    deleteInnerPredicates.push(
      `matched_row.\`${col}\` BETWEEN stub_probe.min_bound_${idx} AND stub_probe.max_bound_${idx}`
    );
  });
  deleteInnerPredicates.push(parentMatchPredicates);
  deleteInnerPredicates.push(`(${matchedAllNotNull})`);
  deleteInnerPredicates.push(`((${targetAnyNull}) OR (${matchedAnyNonEmpty}))`);
  if (partAccessor) {
    const matchedPart = partAccessor("matched_row");
    deleteInnerPredicates.push(`(${matchedPart} IS NOT NULL OR ${matchedPart} IS NULL)`);
  }

  const formattedInnerWhere = deleteInnerPredicates.map((pred, idx) =>
    idx === 0 ? `        WHERE ${pred}` : `          AND ${pred}`
  );

  return [
    "BEGIN",
    "  DECLARE stub_probe DEFAULT (",
    "    SELECT AS STRUCT",
    probeSelectFields.join(",\n"),
    `    FROM ${targetSql} AS target_row`,
    ...probeWhereLines,
    "  );",
    "  IF stub_probe.has_stubs THEN",
    `    DELETE FROM ${targetSql} AS target_row`,
    ...deleteOuterWhereLines,
    "      AND EXISTS (",
    "        SELECT 1",
    `        FROM ${targetSql} AS matched_row`,
    ...formattedInnerWhere,
    "      );",
    "  END IF;",
    "END;",
  ].join("\n");
}

/**
 * Builds a BigQuery GoogleSQL DELETE statement to remove shallower hierarchy stub rows
 * (containing empty-string or legacy NULL level keys) once normalized or deeper descendant rows
 * exist under the same base and matching prefix level keys.
 *
 * @param {string} selfTableSql Qualified target table SQL expression (e.g., ctx.self()).
 * @param {Array<string>} baseKeyCols Base/root unique key column names.
 * @param {Array<string>} levelKeyCols Ordered hierarchy level key column names [L2..Lk].
 * @returns {string} BigQuery DELETE post-operation SQL statement.
 */
function buildHierarchySentinelCleanupPostOp(selfTableSql, baseKeyCols, levelKeyCols) {
  const targetSql = validateSelfTableSql(selfTableSql);
  const bases = validateSqlIdentifiers(baseKeyCols, "baseKeyCols");
  const levels = validateSqlIdentifiers(levelKeyCols, "levelKeyCols");

  const targetHasEmptyLevel = levels.map((col) => `target_row.\`${col}\` = ''`).join(" OR ");
  const targetAnyNull = levels.map((col) => `target_row.\`${col}\` IS NULL`).join(" OR ");
  const baseMatchPredicates = bases
    .map((col) => `deeper_row.\`${col}\` = target_row.\`${col}\``)
    .join(" AND ");
  const deeperAllNotNull = levels.map((col) => `deeper_row.\`${col}\` IS NOT NULL`).join(" AND ");
  const nullReplacementPredicates = levels
    .map(
      (col) =>
        `(target_row.\`${col}\` IS NULL OR target_row.\`${col}\` = '' OR deeper_row.\`${col}\` = target_row.\`${col}\`)`
    )
    .join(" AND ");

  const deeperDisjuncts = levels.map((levelCol, idx) => {
    const prefixPredicates = levels
      .slice(0, idx)
      .map(
        (prefixCol) =>
          `target_row.\`${prefixCol}\` != '' AND deeper_row.\`${prefixCol}\` = target_row.\`${prefixCol}\``
      );
    const branchPredicates = [
      ...prefixPredicates,
      `target_row.\`${levelCol}\` = ''`,
      `deeper_row.\`${levelCol}\` != ''`,
    ];
    return `(${branchPredicates.join(" AND ")})`;
  });

  return [
    `DELETE FROM ${targetSql} AS target_row`,
    `WHERE ((${targetAnyNull}) OR (${targetHasEmptyLevel}))`,
    "  AND EXISTS (",
    "    SELECT 1",
    `    FROM ${targetSql} AS deeper_row`,
    `    WHERE ${baseMatchPredicates}`,
    `      AND (${deeperAllNotNull})`,
    `      AND (((${targetAnyNull}) AND ${nullReplacementPredicates}) OR (${deeperDisjuncts.join(" OR ")}))`,
    "  )",
  ].join("\n");
}

const PARTITION_FILTER_MODE_VAR = "cortex_partition_filter_mode";
const VALID_PARTITION_FILTER_MODES = new Set(["auto", "disabled", "force_enabled"]);

function hasActiveWatermarkOverrideVar() {
  const watermark = getProjectVar(WATERMARK_OVERRIDE_VAR);
  if (watermark === undefined || watermark === null) {
    return false;
  }
  if (typeof watermark === "string" && watermark.trim() === "") {
    return false;
  }
  parseWatermarkOverride(
    "sql_helper.isPartitionFilterDisabled",
    `'vars.${WATERMARK_OVERRIDE_VAR}'`,
    watermark
  );
  return true;
}

function hasActiveLookbackOverrideVar() {
  const raw = getProjectVar(LOOKBACK_MINUTES_VAR);
  if (raw === undefined || raw === null) {
    return false;
  }
  return (
    Number(
      parseLookbackMinutes(
        "sql_helper.isPartitionFilterDisabled",
        `'vars.${LOOKBACK_MINUTES_VAR}'`,
        raw
      )
    ) > 0
  );
}

/**
 * Resolves the 3-state partition filter mode from `vars.cortex_partition_filter_mode`:
 * - `"auto"` (default when unset or empty): suppresses `updatePartitionFilter` automatically
 *   when a runtime replay variable (`vars.cortex_watermark_override` or
 *   `vars.cortex_lookback_minutes` > 0) is active. Declarative steady-state `lookbackMinutes`
 *   and SFDC's default 10-minute lookback do not auto-suppress `updatePartitionFilter`.
 * - `"disabled"`: always suppresses `updatePartitionFilter` (for targeted backfills).
 * - `"force_enabled"`: keeps `updatePartitionFilter` active even during runtime replays.
 *
 * @returns {"auto"|"disabled"|"force_enabled"}
 * @throws {Error} On unrecognized values.
 */
function resolvePartitionFilterMode() {
  const raw = getProjectVar(PARTITION_FILTER_MODE_VAR);
  if (raw === undefined || raw === null) {
    return "auto";
  }
  if (typeof raw === "string") {
    const normalized = raw.trim().toLowerCase();
    if (normalized === "") {
      return "auto";
    }
    if (VALID_PARTITION_FILTER_MODES.has(normalized)) {
      return normalized;
    }
  }
  throw new Error(
    `Invalid value for vars.${PARTITION_FILTER_MODE_VAR}: expected 'auto', 'disabled', or ` +
      `'force_enabled', got ${JSON.stringify(raw)}.`
  );
}

/**
 * Returns `true` when `updatePartitionFilter` should be suppressed at compile time based on
 * `vars.cortex_partition_filter_mode` (`auto` | `disabled` | `force_enabled`) and active
 * runtime replay variables (`vars.cortex_watermark_override` or `vars.cortex_lookback_minutes` > 0).
 *
 * @returns {boolean}
 * @throws {Error} On unrecognized `vars.cortex_partition_filter_mode` or invalid
 *   `vars.cortex_watermark_override` / `vars.cortex_lookback_minutes` values.
 */
function isPartitionFilterDisabled() {
  const mode = resolvePartitionFilterMode();
  if (mode === "disabled") {
    return true;
  }
  if (mode === "force_enabled") {
    return false;
  }
  return hasActiveWatermarkOverrideVar() || hasActiveLookbackOverrideVar();
}

/**
 * Builds a BigQuery-valid all-partitions `bigquery.updatePartitionFilter` expression suitable for
 * Dataform's `AND T.${updatePartitionFilter}` expansion when a table has `requirePartitionFilter: true`
 * and no active rolling `updatePartitionFilter`. Fails fast at compile time when
 * `requirePartitionFilter === true` has no resolvable partition column.
 *
 * @param {?Object} bigqueryConfig Dataform `config.bigquery` object.
 * @param {?Object} partitionDetails Optional `config.partitionDetails` or `config.partition`.
 * @returns {string} All-partitions updatePartitionFilter expression, or `""` when not required.
 */
function buildDataformAllPartitionsUpdateFilter(bigqueryConfig, partitionDetails) {
  const partCol = resolveRequiredPartitionColumn(
    "sql_helper.buildDataformAllPartitionsUpdateFilter",
    bigqueryConfig,
    partitionDetails
  );
  if (!partCol) {
    return "";
  }
  return `${partCol} IS NOT DISTINCT FROM T.${partCol} AND (T.${partCol} IS NOT NULL OR T.${partCol} IS NULL)`;
}

/**
 * Resolves runtime `vars.cortex_watermark_override` and `lookbackMinutes` across Dataform
 * runtime variables, caller config options, optional publisher context defaults, and
 * caller-supplied default lookback (`vars` > caller `config` > `tableConfig` context > default).
 *
 * @param {?Object} config Caller options object.
 * @param {{ callerLabel?: string, defaultLookbackMinutes?: (string|number), ctx?: ?Object }=} [options]
 *   Resolution metadata.
 * @returns {{ watermark: ?string, lookbackMinutes: string }}
 */
function resolveIncrementalOverrides(config, options = {}) {
  const {
    callerLabel = "sql_helper.resolveIncrementalOverrides",
    defaultLookbackMinutes = "0",
    ctx = null,
  } = options || {};
  const cfgLookback =
    ownOption(config, "lookbackMinutes") !== undefined
      ? ownOption(config, "lookbackMinutes")
      : ownOption(config, "lookback_minutes");

  const varWatermark = getProjectVar(WATERMARK_OVERRIDE_VAR);
  const varLookback = getProjectVar(LOOKBACK_MINUTES_VAR);
  const incMeta = getIncrementalContext(ctx);
  const ctxLookback =
    incMeta && incMeta.tableLookbackMinutes !== undefined && incMeta.tableLookbackMinutes !== null
      ? incMeta.tableLookbackMinutes
      : undefined;

  const watermark =
    varWatermark === undefined
      ? null
      : parseWatermarkOverride(callerLabel, `'vars.${WATERMARK_OVERRIDE_VAR}'`, varWatermark);
  const optLookback =
    cfgLookback === undefined
      ? null
      : parseLookbackMinutes(callerLabel, "'lookbackMinutes'", cfgLookback);
  const resolvedCtxLookback =
    ctxLookback === undefined
      ? null
      : parseLookbackMinutes(callerLabel, "'tableConfig.lookbackMinutes'", ctxLookback);
  const resolvedVarLookback =
    varLookback === undefined
      ? null
      : parseLookbackMinutes(callerLabel, `'vars.${LOOKBACK_MINUTES_VAR}'`, varLookback);

  return {
    watermark,
    lookbackMinutes:
      resolvedVarLookback ?? optLookback ?? resolvedCtxLookback ?? String(defaultLookbackMinutes),
  };
}

module.exports = {
  LOOKBACK_MINUTES_VAR,
  MAX_LOOKBACK_MINUTES,
  NULL_SENTINEL_TIMESTAMP,
  PARTITION_FILTER_MODE_VAR,
  WATERMARK_OVERRIDE_VAR,
  attachIncrementalContext,
  buildAllPartitionsWherePredicate,
  buildDataformAllPartitionsUpdateFilter,
  buildDynamicWhere,
  buildHierarchySentinelCleanupPostOp,
  buildSentinelCleanupPostOp,
  escapeSqlStringLiteral,
  extractPartitionColumnFromExpression,
  extractPartitionFilterColumn,
  formatFilterArray,
  getIncrementalContext,
  getPartitionExpression,
  getProjectVar,
  hasRequirePartitionFilter,
  isPartitionFilterDisabled,
  ownOption,
  parseLookbackMinutes,
  parseValidityFromTimestamp,
  parseValidityToTimestamp,
  parseWatermarkOverride,
  resolveFiniteNumber,
  resolveIncrementalOverrides,
  resolvePartitionFilterMode,
};


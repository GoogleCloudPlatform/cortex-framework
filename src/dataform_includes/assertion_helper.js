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
 * Dataform Assertion Generator Helper for Cortex Framework.
 * 
 * Provides declarative standard and custom data quality assertion generators
 * with typed BigQuery partition pruning support.
 */


/**
 * Lazily loads the SAP currency include used by the cross_layer_parity
 * 'sap_currency_decimal_shift' conversion, which applies SAP's TCURX decimal convention.
 *
 * The require happens on first use, not at load time: SAP includes are only copied into
 * dist/includes when an SAP module is enabled, so an eager require would break every build
 * without SAP. Resolution order: 'includes/...' inside a Dataform build, a sibling file in the
 * flat dist/includes, then the repository path for unit tests run against src/.
 * @returns {!Object} The SAP currency.js module exports.
 */
// SAP table holding currency decimal places, read by the 'sap_currency_decimal_shift'
// conversion. Must stay identical to SAP_CURRENCY_DECIMAL_TABLE in
// common/schemas/table_settings_schema.py, which retains the table during foundation pruning;
// a unit test pins the two together.
const SAP_CURRENCY_DECIMAL_TABLE = "tcurx";

let sapCurrencyHelpers = null;
function loadSapCurrencyHelpers() {
  if (sapCurrencyHelpers) {
    return sapCurrencyHelpers;
  }
  try {
    sapCurrencyHelpers = require("./currency.js");
    return sapCurrencyHelpers;
  } catch (e) {
    throw new Error(
      "The cross_layer_parity conversion 'sap_currency_decimal_shift' requires the SAP currency " +
      "include (currency.js), which is only available when an SAP module is enabled. The " +
      "conversion applies SAP's TCURX decimal convention and is only valid for SAP tables. " +
      `(${e.message})`
    );
  }
}

/**
 * Resolves the Dataform assert action function across different runtime contexts.
 * In Dataform 3.x, the action function is named assert() (not assertion()).
 * Inside includes/, files run in isolated sandboxes where global is the fallback.
 * @returns {Function|undefined}
 */
function getAssertFunction() {
  if (typeof assert !== "undefined") {
    return assert;
  }
  if (typeof global !== "undefined" && typeof global.assert === "function") {
    return global.assert;
  }
  return undefined;
}

/**
 * Known timestamp column names for automatic type inference.
 */
const KNOWN_TIMESTAMP_COLS = new Set([
  "recordstamp",
  "systemmodstamp",
  "lastmodifieddate",
  "createddate",
  "source_last_updated_at",
]);

/**
 * Escapes a value for safe embedding inside a single-quoted BigQuery string literal.
 *
 * BigQuery uses backslash escape sequences, not doubled quotes. The backslash
 * replacement MUST run first: escaping quotes first would emit a backslash that
 * the subsequent backslash pass would then double, corrupting the value.
 *
 * @param {*} value Value to escape; coerced to a string.
 * @returns {string} Escaped string, without the surrounding quotes.
 */
function escapeSqlStringLiteral(value) {
  return String(value)
    .replace(/\\/g, "\\\\")
    .replace(/'/g, "\\'")
    .replace(/\n/g, "\\n")
    .replace(/\r/g, "\\r");
}

/**
 * Matches a ${self()} placeholder, tolerating internal whitespace.
 */
const SELF_PLACEHOLDER_PATTERN = /\$\{\s*self\(\s*\)\s*\}/g;

/**
 * Matches a ${ref(...)} placeholder and captures its raw argument list.
 */
const REF_PLACEHOLDER_PATTERN = /\$\{\s*ref\(([^)]*)\)\s*\}/g;

/**
 * Matches a single quoted ${ref(...)} argument.
 */
const REF_ARGUMENT_PATTERN = /^\s*(?:"([^"]*)"|'([^']*)')\s*$/;

/**
 * Parses the argument list of a ${ref(...)} placeholder into Dataform ref() arguments.
 * Only string literals are supported; Dataform accepts at most name, schema and database.
 *
 * @param {string} argumentList Raw text between the ref( and ) tokens.
 * @returns {Array<string>|null} Parsed arguments, or null if the list is not resolvable.
 */
function parseRefArguments(argumentList) {
  const parts = argumentList.split(",");
  const parsed = [];
  for (const part of parts) {
    const match = REF_ARGUMENT_PATTERN.exec(part);
    if (!match) {
      return null;
    }
    const value = match[1] !== undefined ? match[1] : match[2];
    if (!value) {
      return null;
    }
    parsed.push(value);
  }
  return (parsed.length > 0 && parsed.length <= 3) ? parsed : null;
}

/**
 * Resolves the target table reference using the module's targetDatasetId when available.
 * Qualifying with the schema prevents Dataform "Ambiguous Action name" errors when both
 * raw source declarations and foundation/product tables share the same table name.
 *
 * @param {!Object} ctx Dataform action context exposing ref().
 * @param {string|undefined} datasetId Dataset the table is published to.
 * @param {string} tableName Name of the table.
 * @param {!Object|undefined} moduleConfig Module configuration object.
 * @param {!Object|undefined} tableConfig Table configuration object.
 * @param {string|null=} selfRefOverride Optional SQL identifier override for ${self()}.
 * @returns {string} Resolved Dataform reference string.
 */
function resolveSelfRef(
  ctx,
  datasetId,
  tableName,
  moduleConfig,
  tableConfig,
  selfRefOverride = null
) {
  if (selfRefOverride) {
    return selfRefOverride;
  }
  const schema =
    datasetId ||
    (moduleConfig && moduleConfig.targetDatasetId) ||
    (tableConfig && tableConfig.targetDatasetId);
  if (schema) {
    return ctx.ref(schema, tableName);
  }
  return ctx.ref(tableName);
}

/**
 * Resolves a foreign-key parent table reference, qualifying with the upstream source dataset
 * or module targetDatasetId when parentTable is unqualified.
 *
 * @param {!Object} ctx Dataform action context exposing ref().
 * @param {string} parentTable Parent table name (optionally schema-qualified).
 * @param {!Object|undefined} moduleConfig Module configuration object.
 * @param {!Object|undefined} tableConfig Table configuration object.
 * @returns {string} Resolved Dataform reference string.
 */
function resolveParentRef(ctx, parentTable, moduleConfig, tableConfig) {
  if (parentTable.includes(".")) {
    const parts = parentTable.split(".");
    if (
      parts.length === 2 &&
      moduleConfig &&
      moduleConfig.sources &&
      moduleConfig.sources[parts[0]] &&
      moduleConfig.sources[parts[0]].datasetId
    ) {
      return ctx.ref(moduleConfig.sources[parts[0]].datasetId, parts[1]);
    }
    return ctx.ref(...parts);
  }

  const normalizedParent = String(parentTable).toLowerCase();
  if (moduleConfig && moduleConfig.sources && typeof moduleConfig.sources === "object") {
    const sourceEntries = Object.entries(moduleConfig.sources).filter(
      ([, s]) => s && s.datasetId
    );
    const hasSourceTableLists = sourceEntries.some(
      ([, s]) => Array.isArray(s.tables) && s.tables.length > 0
    );

    if (hasSourceTableLists) {
      const matchingEntries = sourceEntries.filter(
        ([, s]) =>
          Array.isArray(s.tables) &&
          s.tables.some(t => String(t).toLowerCase() === normalizedParent)
      );
      if (matchingEntries.length > 0) {
        const distinctDatasets = Array.from(
          new Set(matchingEntries.map(([, s]) => s.datasetId))
        );
        if (distinctDatasets.length > 1) {
          const matchingKeys = matchingEntries.map(([k]) => k).join(", ");
          throw new Error(
            `Ambiguous unqualified table reference '${parentTable}': found in multiple upstream ` +
            `sources (${matchingKeys}). Qualify it as '<source>.${parentTable}' (for example ` +
            `'${matchingEntries[0][0]}.${parentTable}').`
          );
        }
        return ctx.ref(distinctDatasets[0], parentTable);
      }
    } else if (sourceEntries.length > 0) {
      const uniqueDatasets = Array.from(new Set(sourceEntries.map(([, s]) => s.datasetId)));
      if (uniqueDatasets.length === 1) {
        return ctx.ref(uniqueDatasets[0], parentTable);
      }
    }
  }

  const schema =
    (moduleConfig && moduleConfig.targetDatasetId) ||
    (tableConfig && tableConfig.targetDatasetId);
  if (schema) {
    return ctx.ref(schema, parentTable);
  }
  return ctx.ref(parentTable);
}

/**
 * Resolves Dataform reference placeholders inside custom assertion SQL.
 *
 * Dataform only interpolates ${...} when it parses a .sqlx file. Custom assertion
 * SQL reaches us as a plain JavaScript string, so any placeholder left in place is
 * sent to BigQuery verbatim and fails to parse. Resolving ${ref(...)} through
 * ctx.ref() additionally registers the dependency edge in the Dataform DAG, so the
 * assertion is scheduled after the referenced table is built.
 *
 * ${self()} always resolves to the dataset-qualified table: the same table name can
 * legitimately exist in several datasets (a product deployed for ECC and S/4, or a
 * foundation and a product table sharing a name), and a name-only ref would then fail
 * compilation with Dataform's "Ambiguous Action name" error.
 *
 * @param {string} sql Custom assertion SQL.
 * @param {!Object} ctx Dataform action context exposing ref().
 * @param {string|undefined} datasetId Dataset the table is published to.
 * @param {string} tableName Name of the table the assertion is attached to.
 * @param {string} assertionName Assertion name, used for error reporting.
 * @param {!Object=} moduleConfig Optional module configuration containing targetDatasetId.
 * @param {!Object=} tableConfig Optional table configuration.
 * @param {string|null=} selfRefOverride Optional SQL identifier override for ${self()}.
 * @returns {string} SQL with all supported placeholders resolved.
 * @throws {Error} If a ${ref(...)} placeholder cannot be resolved.
 */
function resolveDataformReferences(
  sql,
  ctx,
  datasetId,
  tableName,
  assertionName,
  moduleConfig = undefined,
  tableConfig = undefined,
  selfRefOverride = null
) {
  const withSelf = sql.replace(
    SELF_PLACEHOLDER_PATTERN,
    () => resolveSelfRef(ctx, datasetId, tableName, moduleConfig, tableConfig, selfRefOverride)
  );
  return withSelf.replace(REF_PLACEHOLDER_PATTERN, (placeholder, argumentList) => {
    const args = parseRefArguments(argumentList);
    if (!args) {
      throw new Error(
        `Assertion '${assertionName}' on table '${tableName}' contains an unsupported ` +
        `reference '${placeholder}'. Use quoted string literals, for example ` +
        `\${ref("my_table")} or \${ref("my_schema", "my_table")}.`
      );
    }
    if (args.length === 1) {
      return resolveParentRef(ctx, args[0], moduleConfig, tableConfig);
    }
    if (
      args.length === 2 &&
      moduleConfig &&
      moduleConfig.sources &&
      moduleConfig.sources[args[0]] &&
      moduleConfig.sources[args[0]].datasetId
    ) {
      return ctx.ref(moduleConfig.sources[args[0]].datasetId, args[1]);
    }
    return ctx.ref(...args);
  });
}

/**
 * Returns partition boundary filter SQL based on the table's partition column type.
 * @param {!Object} tableConfig Table settings configuration.
 * @param {number} [lookbackDays=3] Number of days to inspect in the past.
 * @param {string|null} [tableAlias=null] Optional table alias prefix.
 * @returns {string} Partition filter clause (e.g. "AND `col` >= DATE_SUB(...)") or empty string.
 */
function getPartitionPruningFilter(tableConfig, lookbackDays = 3, tableAlias = null) {
  if (!tableConfig) {
    return "";
  }

  const pd = tableConfig.partitionDetails;
  let partitionCol = null;
  let partitionType = "DATE";
  // True once the type is known from configuration rather than assumed, which stops the
  // column-name heuristic below from overriding what the user actually declared.
  let partitionTypeKnown = false;

  if (pd && pd.column) {
    partitionCol = pd.column;
    // Prefer the column's actual BigQuery data type when a builder resolved it from the
    // source schema. The declared `partitionType` only describes the partitioning bucket
    // (SAP foundations declare "time"), which is not a concrete BigQuery data type.
    // If only the generic "time" bucket is declared without a resolved data type, leave
    // the concrete type unknown so well-known column heuristics (e.g. recordstamp) apply.
    const candidateType = pd.dataType || pd.partitionType;

    if (candidateType) {
      const upper = String(candidateType).toUpperCase();
      if (upper !== "TIME") {
        partitionType = upper;
        partitionTypeKnown = true;
      }
    }
  }

  if (!partitionCol) {
    return "";
  }

  // Fall back to inferring the type from well-known timestamp column names, but only when
  // the configuration did not tell us. Applying this unconditionally would silently
  // rewrite an explicitly declared DATETIME or DATE partition as a TIMESTAMP.
  if (!partitionTypeKnown && KNOWN_TIMESTAMP_COLS.has(partitionCol.toLowerCase())) {
    partitionType = "TIMESTAMP";
  }

  const colRef = tableAlias ? `${tableAlias}.\`${partitionCol}\`` : `\`${partitionCol}\``;

  if (partitionType === "TIMESTAMP") {
    return `AND ${colRef} >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL ${lookbackDays} DAY)`;
  }
  // DATETIME needs its own boundary expression: BigQuery does not implicitly coerce
  // between DATETIME and TIMESTAMP, so comparing a DATETIME column against
  // TIMESTAMP_SUB(CURRENT_TIMESTAMP(), ...) is a type error rather than a slow query.
  if (partitionType === "DATETIME") {
    return `AND ${colRef} >= DATETIME_SUB(CURRENT_DATETIME(), INTERVAL ${lookbackDays} DAY)`;
  }
  if (partitionType === "DATE" || (!partitionTypeKnown && pd.partitionType)) {
    return `AND ${colRef} >= DATE_SUB(CURRENT_DATE(), INTERVAL ${lookbackDays} DAY)`;
  }

  return "";
}

/**
 * Resolves the partition pruning lookback window in days.
 * Precedence:
 * 1. Rule-level lookbackDays
 * 2. Table-level assertions.lookbackDays
 * 3. Default: 3 days
 * @param {!Object} rule Standard rule configuration object.
 * @param {!Object} tableConfig Table configuration object.
 * @returns {number} Lookback window in days.
 */
function resolveLookbackDays(rule, tableConfig) {
  if (rule.lookbackDays !== undefined) return rule.lookbackDays;
  const tableAssertions = tableConfig && tableConfig.assertions;
  if (tableAssertions && tableAssertions.lookbackDays !== undefined) {
    return tableAssertions.lookbackDays;
  }
  return 3;
}

/**
 * Renders a structured parity filter ({column: [values]}) as ANDed IN-list predicates.
 * @param {?Object<string, !Array<*>>} filter Structured filter, or null/undefined.
 * @param {string} alias Table alias the columns belong to.
 * @returns {!Array<string>} One predicate per filtered column.
 */
function buildParityFilterPredicates(filter, alias) {
  if (!filter) {
    return [];
  }
  return Object.keys(filter).map(col => {
    const values = filter[col]
      .map(v => (typeof v === "number" ? v : `'${escapeSqlStringLiteral(v)}'`))
      .join(", ");
    return `${alias}.\`${col}\` IN (${values})`;
  });
}

/**
 * Builds one side (parent or child) of a cross_layer_parity comparison: a single scan that
 * packs every metric into an array, unnests it, and aggregates per (row key, metric).
 *
 * @param {!Object} opts Side options.
 * @param {string} opts.tableRef Resolved table reference.
 * @param {string} opts.alias Row alias.
 * @param {!Array<string>} opts.keyColumns Join-key columns on this side, in rule order.
 * @param {!Array<{valueColumn: string, currencyColumn: ?string}>} opts.metrics Metrics on
 *     this side, in rule order. currencyColumn is set only when this side applies the shift.
 * @param {function(string, string): string} opts.shiftExpression Maps (value, factorAlias)
 *     to the shifted value expression.
 * @param {!Array<string>} opts.filterPredicates Row filter predicates.
 * @returns {string} SQL SELECT for the side's CTE.
 */
function buildParitySide(opts) {
  const { tableRef, alias, keyColumns, metrics, shiftExpression, filterPredicates } = opts;
  const needsShift = metrics.some(m => m.currencyColumn);
  const rowKey = `FORMAT('%T', STRUCT(${keyColumns.map(c => `${alias}.\`${c}\``).join(", ")}))`;
  const elements = metrics
    .map(m => {
      const currency = m.currencyColumn
        ? `CAST(${alias}.\`${m.currencyColumn}\` AS STRING)`
        : "CAST(NULL AS STRING)";
      return `STRUCT(CAST(${alias}.\`${m.valueColumn}\` AS NUMERIC) AS amount, ${currency} AS currency_key)`;
    })
    .join(",\n      ");
  // A metric without a currency key never matches the join, so COALESCE in the shift
  // expression passes its value through unchanged and one join serves every metric.
  const value = needsShift ? shiftExpression("metric.amount", "cd") : "metric.amount";
  const currencyJoin = needsShift
    ? "\n  LEFT JOIN\n    currency_decimal AS cd\n  ON\n    metric.currency_key = cd.CURRKEY"
    : "";
  const where = filterPredicates.length > 0
    ? `\n  WHERE\n    ${filterPredicates.join("\n    AND ")}`
    : "";

  return `SELECT
    ${rowKey} AS row_key,
    metric_index,
    SUM(${value}) AS metric_value,
    COUNT(*) AS row_count
  FROM
    ${tableRef} AS ${alias}
  CROSS JOIN
    UNNEST([
      ${elements}
    ]) AS metric WITH OFFSET AS metric_index${currencyJoin}${where}
  GROUP BY
    row_key,
    metric_index`;
}

/**
 * Builds the defect query for a cross_layer_parity rule.
 *
 * Each side is scanned exactly once regardless of how many metrics are compared. Rows are
 * keyed by FORMAT('%T', STRUCT(key columns)) so any number of key columns works and NULL
 * key components still match; STRUCTs themselves cannot be GROUP BY keys in BigQuery.
 * The key column types must therefore agree on both sides ('10' and 10 render differently).
 *
 * A row is a defect when a key exists on only one side, when the row counts per key differ
 * (fan-out or dropped duplicates, unless compareRowCounts is false), or when the absolute
 * difference of a metric exceeds tolerance. NULL sums compare as 0.
 *
 * @param {!Object} rule Standard rule configuration (camelCase keys).
 * @param {string} selfRef Resolved reference to the child (data product) table.
 * @param {string} parentRef Resolved reference to the parent (foundation) table.
 * @param {?string} currencyRef Resolved reference to the currency decimal table; required
 *     when any metric uses conversion 'sap_currency_decimal_shift'.
 * @returns {string} SQL query returning failing rows.
 */
function buildCrossLayerParityQuery(rule, selfRef, parentRef, currencyRef) {
  const childCols = rule.columns || [];
  const parentCols = rule.parentColumns || childCols;
  const metrics = rule.metrics || [];
  const toleranceValue = rule.tolerance !== undefined && rule.tolerance !== null
    ? rule.tolerance
    : 0;
  const compareRowCounts = rule.compareRowCounts !== false;

  const normalized = metrics.map(m => ({
    name: m.name || m.column,
    column: m.column,
    parentColumn: m.parentColumn,
    isShift: (m.conversion || "none") === "sap_currency_decimal_shift",
    currencyColumn: m.currencyColumn || null,
    parentCurrencyColumn: m.parentCurrencyColumn || null,
  }));
  const usesShift = normalized.some(m => m.isShift);
  if (usesShift && !currencyRef) {
    throw new Error(
      `cross_layer_parity rule '${rule.assertionName || rule.name}' uses 'sap_currency_decimal_shift' but no ` +
      `currency decimal table reference was resolved.`
    );
  }

  const parentSide = buildParitySide({
    tableRef: parentRef,
    alias: "parent_row",
    keyColumns: parentCols,
    metrics: normalized.map(m => ({
      valueColumn: m.parentColumn,
      currencyColumn: m.isShift ? m.parentCurrencyColumn : null,
    })),
    // Wrapped so the SAP include is only loaded when this side actually shifts.
    shiftExpression: (value, alias) =>
      loadSapCurrencyHelpers().amountWithDecimalShift(value, alias),
    filterPredicates: buildParityFilterPredicates(rule.parentFilter, "parent_row"),
  });
  const childSide = buildParitySide({
    tableRef: selfRef,
    alias: "child_row",
    keyColumns: childCols,
    metrics: normalized.map(m => ({
      valueColumn: m.column,
      currencyColumn: m.isShift ? m.currencyColumn : null,
    })),
    shiftExpression: (value, alias) =>
      loadSapCurrencyHelpers().amountWithoutDecimalShift(value, alias),
    filterPredicates: buildParityFilterPredicates(rule.childFilter, "child_row"),
  });

  const currencyCte = usesShift
    ? `currency_decimal AS (${loadSapCurrencyHelpers().currencyDecimalShift(currencyRef)}),\n`
    : "";
  const metricNames = normalized.map(m => `'${escapeSqlStringLiteral(m.name)}'`).join(", ");
  const tolerance = `CAST(${Number(toleranceValue)} AS NUMERIC)`;
  const countMismatch = "parent_side.row_count != child_side.row_count";
  const countDefectCase = compareRowCounts
    ? `\n    WHEN ${countMismatch} THEN 'row_count_mismatch'`
    : "";
  const countDefectPredicate = compareRowCounts ? `\n  OR ${countMismatch}` : "";

  return `WITH
${currencyCte}parent_side AS (
  ${parentSide}
),
child_side AS (
  ${childSide}
)
SELECT
  COALESCE(parent_side.row_key, child_side.row_key) AS row_key,
  [${metricNames}][OFFSET(COALESCE(parent_side.metric_index, child_side.metric_index))] AS metric,
  parent_side.metric_value AS expected_value,
  child_side.metric_value AS actual_value,
  parent_side.row_count AS parent_row_count,
  child_side.row_count AS child_row_count,
  CASE
    WHEN child_side.row_key IS NULL THEN 'missing_in_child'
    WHEN parent_side.row_key IS NULL THEN 'missing_in_parent'${countDefectCase}
    ELSE 'value_mismatch'
  END AS defect
FROM
  parent_side
FULL OUTER JOIN
  child_side
ON
  parent_side.row_key = child_side.row_key
  AND parent_side.metric_index = child_side.metric_index
WHERE
  child_side.row_key IS NULL
  OR parent_side.row_key IS NULL${countDefectPredicate}
  OR ABS(COALESCE(parent_side.metric_value, 0) - COALESCE(child_side.metric_value, 0)) > ${tolerance}`;
}

/**
 * Builds the SQL defect query for a standard assertion rule.
 * The query must return failing rows (0 rows returned = assertion passes).
 * The asserted table is always referenced dataset-qualified; see
 * resolveDataformReferences() for why.
 *
 * @param {!Object} rule Rule configuration (normalized).
 * @param {!Object} tableConfig Table configuration object.
 * @param {!Object} ctx Dataform compilation context.
 * @param {string|undefined} datasetId Dataset the table is published to.
 * @param {?Array<string>} [modelUniqueKeys=[]] Model primary keys for unique_key inheritance.
 * @param {!Object=} moduleConfig Optional module configuration containing targetDatasetId and sources.
 * @param {string|null=} selfRefOverride Optional SQL identifier override for ${self()}.
 * @returns {string} SQL query.
 */
function buildStandardAssertionQuery(
  rule,
  tableConfig,
  ctx,
  datasetId,
  modelUniqueKeys = [],
  moduleConfig = undefined,
  selfRefOverride = null
) {
  const tableName = tableConfig.tableName;
  const selfRef = resolveSelfRef(
    ctx,
    datasetId,
    tableName,
    moduleConfig,
    tableConfig,
    selfRefOverride
  );
  const ruleType = rule.ruleType;
  const lookbackDays = resolveLookbackDays(rule, tableConfig);
  const shouldPrune = Boolean(rule.prunePartition);
  const partitionFilter = shouldPrune ? getPartitionPruningFilter(tableConfig, lookbackDays) : "";

  switch (ruleType) {
    case "non_null": {
      const rawCols = rule.columns || [];
      const nullConditions = rawCols.map(c => `\`${c}\` IS NULL`).join(" OR ");
      return `SELECT
  *
FROM
  ${selfRef}
WHERE
  (${nullConditions})
  ${partitionFilter}`;
    }

    case "unique_key": {
      let cols = rule.columns || [];
      if (cols.length === 0) {
        cols = (Array.isArray(modelUniqueKeys) && modelUniqueKeys.length > 0)
          ? modelUniqueKeys
          : (tableConfig.uniqueKeys || []);
      }
      if (!cols || cols.length === 0) {
        throw new Error(
          `Unique key assertion for table '${tableName}' requires columns or model uniqueKeys.`
        );
      }
      const colList = cols.map(c => `\`${c}\``).join(", ");
      const groupIndexes = cols.map((_, i) => i + 1).join(", ");
      const whereClause = partitionFilter ? `WHERE 1=1 ${partitionFilter}` : "";

      return `SELECT
  ${colList},
  COUNT(1) AS row_count
FROM
  ${selfRef}
${whereClause}
GROUP BY
  ${groupIndexes}
HAVING
  row_count > 1`;
    }

    case "range": {
      // The schema pins 'range' to exactly one column, so index 0 is the only column.
      const col = rule.columns ? rule.columns[0] : null;
      const minValue = rule.minValue;
      const maxValue = rule.maxValue;
      const rangeChecks = [];

      if (minValue !== null && minValue !== undefined) {
        rangeChecks.push(`\`${col}\` < ${minValue}`);
      }
      if (maxValue !== null && maxValue !== undefined) {
        rangeChecks.push(`\`${col}\` > ${maxValue}`);
      }

      const condition = rangeChecks.length > 1 ? rangeChecks.join(" OR ") : rangeChecks[0];

      return `SELECT
  *
FROM
  ${selfRef}
WHERE
  \`${col}\` IS NOT NULL
  AND (${condition})
  ${partitionFilter}`;
    }

    case "foreign_key": {
      const childCols = rule.columns || [];
      // An omitted parent list means the parent names its columns identically to the
      // child. The schema has already checked that both lists are the same length.
      const parentCols = rule.parentColumns || childCols;
      const parentTable = rule.parentTable;
      const childPartitionFilter = shouldPrune
        ? getPartitionPruningFilter(tableConfig, lookbackDays, "child")
        : "";

      const parentRef = resolveParentRef(ctx, parentTable, moduleConfig, tableConfig);

      const selectList = childCols.map(c => `child.\`${c}\``).join(",\n  ");
      const joinOn = childCols
        .map((c, i) => `child.\`${c}\` = parent.\`${parentCols[i]}\``)
        .join("\n  AND ");
      // Every component must be populated before the row counts as carrying a reference
      // at all. A partially-null composite key is a nullability defect and belongs to a
      // non_null rule; reporting it here would conflate the two and produce noise.
      const childNotNull = childCols
        .map(c => `child.\`${c}\` IS NOT NULL`)
        .join("\n  AND ");

      // After a LEFT JOIN with no match every parent column is NULL, so probing one of
      // them is enough to identify an orphan.
      return `SELECT
  ${selectList}
FROM
  ${selfRef} AS child
LEFT JOIN
  ${parentRef} AS parent
ON
  ${joinOn}
WHERE
  ${childNotNull}
  AND parent.\`${parentCols[0]}\` IS NULL
  ${childPartitionFilter}`;
    }

    case "accepted_values": {
      const cols = rule.columns || [];
      const allowedList = rule.allowedValues || [];
      const formattedValues = allowedList
        .map(v => (typeof v === "number" ? v : `'${escapeSqlStringLiteral(v)}'`))
        .join(", ");
      // Each column is checked independently against the same allow-list: a row is a
      // defect if any one of them holds a value outside it. This suits SAP's many
      // single-character flag columns that share one domain.
      const violations = cols
        .map(c => `(\`${c}\` IS NOT NULL AND \`${c}\` NOT IN (${formattedValues}))`)
        .join("\n  OR ");

      return `SELECT
  *
FROM
  ${selfRef}
WHERE
  (${violations})
  ${partitionFilter}`;
    }

    case "cross_layer_parity": {
      // Partition pruning is deliberately ignored (the schema rejects prunePartition):
      // pruning one side would make every out-of-window parent row look missing.
      const parentTable = rule.parentTable;
      const parentRef = resolveParentRef(ctx, parentTable, moduleConfig, tableConfig);
      const usesShift = (rule.metrics || []).some(m => m.conversion === "sap_currency_decimal_shift");
      const currencyRef = usesShift
        ? resolveParentRef(
          ctx, SAP_CURRENCY_DECIMAL_TABLE, moduleConfig, tableConfig
        )
        : null;
      return buildCrossLayerParityQuery(rule, selfRef, parentRef, currencyRef);
    }

    default:
      throw new Error(`Unsupported standard rule type: ${ruleType}`);
  }
}

/**
 * Builds an array of { assertionName, query } objects for all blocking assertions
 * configured on a table. Used by transactional merge scripts (such as sap_cdc.js)
 * to validate the merged state inside a BigQuery transaction and roll back on failure.
 *
 * @param {!Object} ctx Dataform compilation context.
 * @param {!Object} tableConfig Table configuration object from table_settings.
 * @param {!Object=} moduleConfig Optional module configuration containing project & dataset IDs.
 * @param {?Array<string>} [modelUniqueKeys=[]] Optional model unique keys for key inheritance.
 * @param {string|null=} selfRefOverride Optional SQL identifier for ${self()} to avoid circular ref().
 * @returns {!Array<{assertionName: string, query: string}>}
 */
function getBlockingAssertionQueries(
  ctx,
  tableConfig,
  moduleConfig = undefined,
  modelUniqueKeys = [],
  selfRefOverride = null
) {
  if (!tableConfig || !tableConfig.tableName || !tableConfig.assertions) {
    return [];
  }
  const assertionsConfig = tableConfig.assertions;
  if (assertionsConfig.enabled === false) {
    return [];
  }

  const tableName = tableConfig.tableName;
  const datasetId =
    (moduleConfig && moduleConfig.targetDatasetId) ||
    (tableConfig && tableConfig.targetDatasetId);
  const standardRules = assertionsConfig.standardRules || [];
  const customRules = assertionsConfig.customRules || [];
  const modelKeys = (Array.isArray(modelUniqueKeys) && modelUniqueKeys.length > 0)
    ? modelUniqueKeys
    : (tableConfig.uniqueKeys || []);

  const blockingChecks = [];

  standardRules.forEach(rule => {
    if (!rule.blocking || rule.enabled === false) {
      return;
    }
    const assertionName = rule.assertionName;
    if (!assertionName) {
      throw new Error(
        `Blocking standard assertion rule '${rule.ruleType}' on table '${tableName}' ` +
        `is missing required 'assertionName'.`
      );
    }
    const query = buildStandardAssertionQuery(
      rule,
      tableConfig,
      ctx,
      datasetId,
      modelKeys,
      moduleConfig,
      selfRefOverride
    );
    blockingChecks.push({ assertionName, query });
  });

  customRules.forEach(rule => {
    if (!rule.blocking || rule.enabled === false) {
      return;
    }
    const assertionName = rule.assertionName;
    if (!assertionName) {
      throw new Error(
        `Blocking custom assertion rule '${rule.name || "unnamed"}' on table '${tableName}' ` +
        `is missing required 'assertionName'.`
      );
    }
    const sql = rule.sqlExpression || "";
    const query = resolveDataformReferences(
      sql,
      ctx,
      datasetId,
      tableName,
      assertionName,
      moduleConfig,
      tableConfig,
      selfRefOverride
    );
    blockingChecks.push({ assertionName, query });
  });

  return blockingChecks;
}

/**
 * Renders the checks returned by getBlockingAssertionQueries() as BigQuery script
 * statements, one `IF EXISTS (...) THEN RAISE` per check, for use inside a merge script.
 * A check that returns rows raises `Blocking assertion failed: <assertionName>`.
 *
 * @param {?Array<{assertionName: string, query: string}>} blockingChecks Blocking checks.
 * @param {string|null=} dropOnFailureTargetRef Table to drop before raising. Pass it only
 *     where the script has just created the table (a first load outside a transaction),
 *     so a failed check does not leave unvalidated data behind.
 * @returns {string} The statements, or an empty string when there are no checks.
 */
function buildBlockingChecksSql(blockingChecks, dropOnFailureTargetRef = null) {
  if (!blockingChecks || blockingChecks.length === 0) {
    return "";
  }
  return blockingChecks
    .map(check => {
      const dropStmt = dropOnFailureTargetRef
        ? `      DROP TABLE IF EXISTS ${dropOnFailureTargetRef};\n`
        : "";
      const msg = escapeSqlStringLiteral(`Blocking assertion failed: ${check.assertionName}`);
      return `  -- Blocking Assertion Check: ${check.assertionName}
  IF EXISTS (
    SELECT 1 FROM (
${check.query}
    ) LIMIT 1
  ) THEN
${dropStmt}    RAISE USING MESSAGE = '${msg}';
  END IF;`;
    })
    .join("\n\n");
}

/**
 * Creates Dataform assertion actions for a given table based on declarative assertions.
 * 
 * @param {!Object} tableConfig Table configuration object from table_settings.
 * @param {!Object} moduleConfig Module configuration containing project & dataset IDs.
 * @param {?Array<string>} [modelUniqueKeys=[]] Optional model unique keys for key inheritance.
 */
function createTableAssertions(tableConfig, moduleConfig, modelUniqueKeys = []) {
  if (!tableConfig || !tableConfig.tableName || !tableConfig.assertions) {
    return;
  }

  const assertionsConfig = tableConfig.assertions;
  if (assertionsConfig.enabled === false) {
    return;
  }

  const assertFn = getAssertFunction();
  if (!assertFn) {
    // Reaching here means assertions are configured and enabled, so returning would
    // silently drop every assertion for this table. Dataform always provides 'assert'
    // during compilation, so this indicates the module is running outside a Dataform
    // context.
    throw new Error(
      `Cannot create assertions for table '${tableConfig.tableName}': the Dataform ` +
      `'assert' function is not available in this context.`
    );
  }

  const tableName = tableConfig.tableName;
  const database = (moduleConfig && moduleConfig.targetProjectId) || undefined;
  const datasetId = moduleConfig && moduleConfig.targetDatasetId;
  if (!datasetId) {
    // Every assertion query refs the asserted table dataset-qualified; that needs it.
    throw new Error(
      `Cannot create assertions for table '${tableName}': the module configuration has ` +
      `no targetDatasetId.`
    );
  }
  const baseTags = Array.isArray(tableConfig.tags) ? [...tableConfig.tags] : [];

  const standardRules = assertionsConfig.standardRules || [];
  const customRules = assertionsConfig.customRules || [];

  const modelKeys = (Array.isArray(modelUniqueKeys) && modelUniqueKeys.length > 0)
    ? modelUniqueKeys
    : (tableConfig.uniqueKeys || []);

  // Register Standard Rules
  standardRules.forEach(rule => {
    if (rule.enabled === false) {
      return;
    }
    const ruleType = rule.ruleType;
    let cols = rule.columns || [];
    if (ruleType === "unique_key" && cols.length === 0) {
      cols = modelKeys;
      if (!cols || cols.length === 0) {
        // Never skip silently: a blocking uniqueness rule that produces no assertion is
        // a uniqueness gate the user believes exists and does not.
        throw new Error(
          `Assertion '${rule.assertionName}' on table '${tableName}' is a unique_key rule ` +
          `with no columns to check: the rule declares none and the model has no unique keys. ` +
          `Set 'columns' on the rule, or remove the rule.`
        );
      }
    }
    // Both the action name and the severity are resolved by the Python builder. The
    // severity is always a member of the customer-configured vocabulary; no fallback is
    // applied here: an absent severity means the customer did not configure one.
    const assertionName = rule.assertionName;

    const tags = [...baseTags, "data_quality", "assertion"];
    if (rule.severity) {
      tags.push(`severity_${rule.severity}`);
    }
    if (rule.blocking) {
      tags.push("blocking_assertion");
    } else {
      tags.push("non_blocking_audit");
    }

    assertFn(assertionName, {
      database: database,
      tags: tags,
    }).query(ctx =>
      buildStandardAssertionQuery(rule, tableConfig, ctx, datasetId, modelKeys, moduleConfig)
    );
  });

  // Register Custom Rules
  customRules.forEach(rule => {
    if (rule.enabled === false) {
      return;
    }
    const assertionName = rule.assertionName;
    const ruleTags = Array.isArray(rule.tags) ? rule.tags : [];
    const tags = [...baseTags, ...ruleTags, "data_quality", "assertion"];
    if (rule.severity) {
      tags.push(`severity_${rule.severity}`);
    }
    if (rule.blocking) {
      tags.push("blocking_assertion");
    } else {
      tags.push("non_blocking_audit");
    }

    assertFn(assertionName, {
      database: database,
      tags: tags,
    }).query(ctx => {
      const sql = rule.sqlExpression || "";
      return resolveDataformReferences(
        sql,
        ctx,
        datasetId,
        tableName,
        assertionName,
        moduleConfig,
        tableConfig
      );
    });
  });
}

module.exports = {
  getAssertFunction,
  getPartitionPruningFilter,
  resolveLookbackDays,
  escapeSqlStringLiteral,
  resolveDataformReferences,
  buildStandardAssertionQuery,
  buildCrossLayerParityQuery,
  getBlockingAssertionQueries,
  buildBlockingChecksSql,
  createTableAssertions,
};

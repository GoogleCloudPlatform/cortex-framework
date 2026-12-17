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
 * Salesforce Data Foundation CDC Incremental Macro & Publish Config Generator.
 *
 * Implements native Dataform incremental lifecycle management for Salesforce DTS:
 * - Cold-start / Day-0 / Full-refresh: Dataform executes CREATE OR REPLACE TABLE natively.
 * - Incremental / Day-N: Dataform executes MERGE with watermark lookback.
 * - In-flight deduplication: ROW_NUMBER() OVER (PARTITION BY keys ORDER BY watermark DESC).
 * - Soft delete handling: Preserves soft deletes in-place (IsDeleted = TRUE updated on match).
 * - Non-CDC tables: Materialized as standard tables (type: "table").
 */

const label_helper = require("./label_helper.js");
const security_helper = require("./security_helper.js");
const sql_helper = require("./sql_helper.js");

const MAX_LABEL_VALUE_LENGTH = label_helper.MAX_LABEL_VALUE_LENGTH;
const sanitizeLabels = label_helper.sanitizeLabels;

function escapeBigQueryString(str) {
  return (str || "")
    .replace(/\\/g, "\\\\")
    .replace(/"""/g, '\\"\\"\\"');
}

/**
 * Generates the BigQuery partition expression from partition details.
 *
 * The expression itself comes from `sql_helper.getPartitionExpression`; this only maps the
 * snake_case option spellings this include accepts onto the camelCase partition details.
 *
 * @param {?Object} partition Partition details object.
 * @returns {?string} Partition expression for BigQuery.
 */
function getPartitionExpression(partition) {
  if (!partition) return null;
  return sql_helper.getPartitionExpression({
    column: partition.column,
    partitionType: partition.partitionType || partition.partition_type,
    dataType: partition.dataType || partition.data_type,
    timeGrain: partition.timeGrain || partition.time_grain,
    rangeStart: partition.rangeStart ?? partition.range_start,
    rangeEnd: partition.rangeEnd ?? partition.range_end,
    rangeInterval: partition.rangeInterval ?? partition.range_interval,
  });
}

/**
 * Generates Dataform publish configuration for a Salesforce foundation table.
 *
 * @param {!Object} config Configuration options.
 * @returns {!Object} Dataform publish configuration.
 */
function getPublishConfig(config) {
  const isCdc = config.isCdc !== undefined ? Boolean(config.isCdc) : (config.is_cdc !== undefined ? Boolean(config.is_cdc) : true);
  const tableName = config.tableName || config.target_name || config.name;
  const database = config.targetProjectId || config.database;
  const schema = config.targetDatasetId || config.schema;
  const keys = (config.keys && config.keys.length > 0) ? config.keys : (isCdc ? ["Id"] : []);
  const description = config.description || config.table_description;
  const columns =
    config.columnDescriptions ||
    config.column_descriptions ||
    (!Array.isArray(config.columns) ? config.columns : null);
  const tags = config.tags || ["sfdc", "foundation"];

  const publishConfig = {
    type: isCdc ? "incremental" : "table",
    name: tableName,
    database: database,
    schema: schema,
    tags: tags,
  };

  if (description) {
    publishConfig.description = description;
  }

  let baseColumns = columns;
  if (
    config.security &&
    config.security.enabled === false &&
    Array.isArray(config.columns) &&
    config.columns.length > 0
  ) {
    baseColumns = Object.assign({}, columns || {});
    for (const colName of config.columns) {
      if (!(colName in baseColumns)) {
        baseColumns[colName] = "";
      }
    }
  }
  const enrichedColumns = config.security
    ? security_helper.applyColumnPolicyTags(baseColumns, config.security)
    : baseColumns;

  if (enrichedColumns && Object.keys(enrichedColumns).length > 0) {
    publishConfig.columns = enrichedColumns;
  }

  if (config.security) {
    publishConfig.security = config.security;
  }

  if (isCdc) {
    publishConfig.onSchemaChange = "EXTEND";
    if (keys && keys.length > 0) {
      publishConfig.uniqueKey = keys;
    }
    const cfgLookback =
      sql_helper.ownOption(config, "lookbackMinutes") !== undefined
        ? sql_helper.ownOption(config, "lookbackMinutes")
        : sql_helper.ownOption(config, "lookback_minutes");
    if (cfgLookback !== undefined && cfgLookback !== null) {
      publishConfig.lookbackMinutes = Number(
        sql_helper.parseLookbackMinutes(
          "sfdc_cdc.getPublishConfig",
          "'lookbackMinutes'",
          cfgLookback
        )
      );
    }
  }

  // BigQuery physical settings (clustering, partitioning, updatePartitionFilter, labels)
  const bqConfig = {};
  if (config.bigquery) {
    Object.assign(bqConfig, config.bigquery);
  }
  if (config.partition) {
    const partitionExpr = getPartitionExpression(config.partition);
    if (partitionExpr) {
      bqConfig.partitionBy = partitionExpr;
    }
    if (sql_helper.hasRequirePartitionFilter(null, config.partition)) {
      bqConfig.requirePartitionFilter = true;
    }
  }
  const rawUpdatePartitionFilter =
    typeof config.updatePartitionFilter === "string" && config.updatePartitionFilter.trim() !== ""
      ? config.updatePartitionFilter.trim()
      : typeof config.update_partition_filter === "string" &&
          config.update_partition_filter.trim() !== ""
        ? config.update_partition_filter.trim()
        : typeof bqConfig.updatePartitionFilter === "string" &&
            bqConfig.updatePartitionFilter.trim() !== ""
          ? bqConfig.updatePartitionFilter.trim()
          : null;
  if ("updatePartitionFilter" in bqConfig) {
    delete bqConfig.updatePartitionFilter;
  }
  if (isCdc && rawUpdatePartitionFilter) {
    bqConfig.updatePartitionFilter = rawUpdatePartitionFilter;
  }

  if (config.cluster && config.cluster.columns && config.cluster.columns.length > 0) {
    bqConfig.clusterBy = config.cluster.columns;
  }

  const hasConfigLabels = Boolean(
    config.labels &&
      typeof config.labels === "object" &&
      !Array.isArray(config.labels) &&
      Object.keys(config.labels).length > 0
  );
  const hasBqLabels = Boolean(
    bqConfig.labels &&
      typeof bqConfig.labels === "object" &&
      !Array.isArray(bqConfig.labels) &&
      Object.keys(bqConfig.labels).length > 0
  );
  const rawBqLabels = hasBqLabels ? bqConfig.labels : null;
  if ("labels" in bqConfig) {
    delete bqConfig.labels;
  }
  if (hasConfigLabels || hasBqLabels) {
    const mergedRawLabels = Object.assign(
      {},
      rawBqLabels || {},
      hasConfigLabels ? config.labels : {}
    );
    const mergedLabels = sanitizeLabels(mergedRawLabels);
    if (Object.keys(mergedLabels).length > 0) {
      bqConfig.labels = mergedLabels;
    }
  }

  if (Object.keys(bqConfig).length > 0) {
    publishConfig.bigquery = bqConfig;
  }

  return publishConfig;
}

/**
 * Generates the SQL query for a Salesforce foundation table.
 *
 * @param {!Object} ctx Dataform context object (provides ref, self, incremental, when).
 * @param {!Object} config Query generation options.
 * @returns {string} The BigQuery SQL query.
 */
function generateFoundationQuery(ctx, config) {
  const isCdc = config.isCdc !== undefined ? Boolean(config.isCdc) : (config.is_cdc !== undefined ? Boolean(config.is_cdc) : true);
  const sourceRef = config.sourceRef || config.source_ref;
  const cols = config.columns && config.columns.length > 0 ? config.columns : ["*"];
  const formattedCols = cols.map((c) => (c === "*" ? "*" : `\`${c}\``)).join(", ");
  const keys = (config.keys && config.keys.length > 0) ? config.keys : (isCdc ? ["Id"] : []);
  const wmCol = config.watermarkColumn || config.watermark_column || "SystemModstamp";
  const rawFallbackTs =
    config.fallbackTimestamp || config.fallback_timestamp || "1980-01-01 00:00:00+00";
  const fallbackTs = sql_helper.escapeSqlStringLiteral(String(rawFallbackTs).trim());
  const { watermark, lookbackMinutes } = sql_helper.resolveIncrementalOverrides(config, {
    callerLabel: "sfdc_cdc.generateFoundationQuery",
    defaultLookbackMinutes: "10",
    ctx,
  });

  if (!isCdc) {
    if (keys && keys.length > 0) {
      const partitionKeys = keys.map((k) => `\`${k}\``).join(", ");
      return `
SELECT
  ${formattedCols}
FROM ${sourceRef}
-- Deduplication Logic
QUALIFY ROW_NUMBER() OVER (
  PARTITION BY ${partitionKeys}
) = 1
`;
    }
    return `
SELECT
  ${formattedCols}
FROM ${sourceRef}
`;
  }

  const partitionKeys = (keys && keys.length > 0 ? keys : ["Id"]).map((k) => `\`${k}\``).join(", ");

  let incrementalFilter = "";
  if (typeof ctx.when === "function" && typeof ctx.incremental === "function") {
    const isIncremental = Boolean(ctx.incremental());
    if (!isIncremental) {
      incrementalFilter = ctx.when(false, "", "");
    } else {
      const incMeta = sql_helper.getIncrementalContext(ctx);
      const ctxPartitionFilter =
        incMeta &&
        typeof incMeta.selfPartitionFilter === "string" &&
        incMeta.selfPartitionFilter.trim() !== ""
          ? incMeta.selfPartitionFilter.trim()
          : sql_helper.buildAllPartitionsWherePredicate(config.bigquery, config.partition, "");
      const selfWhereClause = ctxPartitionFilter ? `\n    WHERE ${ctxPartitionFilter}` : "";
      const defaultSubquery = `(
    SELECT
      IF(
        MAX(\`${wmCol}\`) IS NULL,
        TIMESTAMP('${fallbackTs}'),
        TIMESTAMP_SUB(MAX(\`${wmCol}\`), INTERVAL ${lookbackMinutes} MINUTE)
      )
    FROM ${ctx.self()}${selfWhereClause}
  )`;
      if (watermark !== null) {
        const clampedPredicate = `\`${wmCol}\` >= LEAST(\n    TIMESTAMP('${watermark}'),\n    ${defaultSubquery}\n  )`;
        incrementalFilter = ctx.when(true, `\n  WHERE ${clampedPredicate}`, "");
      } else {
        incrementalFilter = ctx.when(true, `\n  WHERE \`${wmCol}\` >= ${defaultSubquery}`, "");
      }
    }
  }

  return `
SELECT
  ${formattedCols}
FROM (
  -- Deduplication Logic
  SELECT
    ${formattedCols},
    ROW_NUMBER() OVER (
      PARTITION BY ${partitionKeys}
      ORDER BY \`${wmCol}\` DESC
    ) AS _dataform_row_number
  FROM ${sourceRef}${incrementalFilter}
)
WHERE _dataform_row_number = 1
`;
}

module.exports = {
  MAX_LABEL_VALUE_LENGTH,
  sanitizeLabels,
  escapeBigQueryString,
  getPartitionExpression,
  getPublishConfig,
  generateFoundationQuery,
  generateIncrementalQuery: generateFoundationQuery,
  generateIncrementalMergeScript: generateFoundationQuery,
};


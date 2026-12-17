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

const assertion_helper = require("./assertion_helper.js");
const label_helper = require("./label_helper.js");
const sql_helper = require("./sql_helper.js");
const security_helper = require("./security_helper.js");

const MAX_LABEL_VALUE_LENGTH = label_helper.MAX_LABEL_VALUE_LENGTH;
const sanitizeLabels = label_helper.sanitizeLabels;

/**
 * Generates a publish configuration object for Dataform.
 * @param {string} materializationType The materialization type (view, table, incremental).
 * @param {!Object} tableConfig The table configuration object.
 * @param {!Object} moduleConfig The module configuration object.
 * @param {?Array<string>} uniqueKeys The unique keys for incremental materialization.
 * @returns {!Object} The publish configuration object.
 * @throws {!Error} If materializationType is "incremental" without non-empty uniqueKeys.
 */
function getPublishConfig(materializationType, tableConfig, moduleConfig, uniqueKeys = []) {
  const columns =
    materializationType !== "view" && tableConfig.security
      ? security_helper.applyColumnPolicyTags(tableConfig.columns, tableConfig.security)
      : tableConfig.columns;

  const config = {
    type: materializationType,
    name: tableConfig.tableName,
    description: tableConfig.description,
    database: moduleConfig.targetProjectId,
    schema: moduleConfig.targetDatasetId,
    columns: columns,
    tags: tableConfig.tags,
  };

  if (materializationType !== "view" && tableConfig.security) {
    config.security = tableConfig.security;
  }

  const hasTopLevelLabels = Boolean(
    tableConfig.labels && typeof tableConfig.labels === "object" && !Array.isArray(tableConfig.labels)
  );
  const hasBqLabels = Boolean(
    tableConfig.bigquery &&
      tableConfig.bigquery.labels &&
      typeof tableConfig.bigquery.labels === "object" &&
      !Array.isArray(tableConfig.bigquery.labels)
  );

  let bqConfig = tableConfig.bigquery ? Object.assign({}, tableConfig.bigquery) : null;
  if (bqConfig && "labels" in bqConfig) {
    delete bqConfig.labels;
  }
  // The partition expression comes from the same helper the foundations use. The build has
  // validated `partitionDetails`; a product states the column's type in `dataType`
  // (`partitionType: integer` implies INT64). A view is not partitioned.
  const isTable = materializationType === "incremental" || materializationType === "table";
  const partitionBy = isTable
    ? sql_helper.getPartitionExpression(tableConfig.partitionDetails)
    : null;
  if (partitionBy) {
    bqConfig = bqConfig || {};
    bqConfig.partitionBy = partitionBy;
  }
  if (isTable && sql_helper.hasRequirePartitionFilter(null, tableConfig.partitionDetails)) {
    bqConfig = bqConfig || {};
    bqConfig.requirePartitionFilter = true;
  }

  const rawUpdatePartitionFilter =
    tableConfig &&
    typeof tableConfig.updatePartitionFilter === "string" &&
    tableConfig.updatePartitionFilter.trim() !== ""
      ? tableConfig.updatePartitionFilter.trim()
      : bqConfig &&
          typeof bqConfig.updatePartitionFilter === "string" &&
          bqConfig.updatePartitionFilter.trim() !== ""
        ? bqConfig.updatePartitionFilter.trim()
        : null;
  if (bqConfig && "updatePartitionFilter" in bqConfig) {
    delete bqConfig.updatePartitionFilter;
  }
  if (materializationType === "incremental" && rawUpdatePartitionFilter) {
    bqConfig = bqConfig || {};
    bqConfig.updatePartitionFilter = rawUpdatePartitionFilter;
  }
  if (hasTopLevelLabels || hasBqLabels) {
    const mergedRawLabels = Object.assign(
      {},
      hasBqLabels ? tableConfig.bigquery.labels : {},
      hasTopLevelLabels ? tableConfig.labels : {}
    );
    const mergedLabels = sanitizeLabels(mergedRawLabels);
    if (Object.keys(mergedLabels).length > 0) {
      if (hasTopLevelLabels) {
        config.labels = Object.assign({}, mergedLabels);
      }
      bqConfig = bqConfig || {};
      bqConfig.labels = mergedLabels;
    }
  }
  if (bqConfig && Object.keys(bqConfig).length === 0) {
    bqConfig = null;
  }

  if (materializationType === "incremental") {
    const hasValidUniqueKeys =
      Array.isArray(uniqueKeys) &&
      uniqueKeys.length > 0 &&
      uniqueKeys.every((key) => typeof key === "string" && key.trim().length > 0);
    if (!hasValidUniqueKeys) {
      const tableName =
        tableConfig && tableConfig.tableName ? tableConfig.tableName : "<unknown>";
      throw new Error(
        `Table '${tableName}' uses materializationType 'incremental', which requires non-empty ` +
          `uniqueKeys to prevent silent duplicate row appends. Set materializationType to ` +
          `'table' or 'view' in tableSettings, or define uniqueKeys in the model definition.`
      );
    }
    config.onSchemaChange = "EXTEND";
    config.uniqueKey = uniqueKeys;
    if (
      tableConfig &&
      tableConfig.lookbackMinutes !== undefined &&
      tableConfig.lookbackMinutes !== null
    ) {
      config.lookbackMinutes = Number(
        sql_helper.parseLookbackMinutes(
          "publish_config.getPublishConfig",
          "'tableConfig.lookbackMinutes'",
          tableConfig.lookbackMinutes
        )
      );
    }
  }

  // Register declarative assertions when configured
  assertion_helper.createTableAssertions(tableConfig, moduleConfig, uniqueKeys);

  if (isTable && bqConfig) {
    config.bigquery = bqConfig;
  } else if (materializationType === "view" && bqConfig && bqConfig.labels) {
    config.bigquery = { labels: bqConfig.labels };
  }

  return config;
}

module.exports = { getPublishConfig, sanitizeLabels, MAX_LABEL_VALUE_LENGTH };

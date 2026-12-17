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
const security_helper = require("./security_helper.js");
const sql_helper = require("./sql_helper.js");

const MAX_LABEL_VALUE_LENGTH = label_helper.MAX_LABEL_VALUE_LENGTH;
const sanitizeLabels = label_helper.sanitizeLabels;
const NULL_PK_LABEL_KEY = "cortex_null_pk_handling";
const NULL_PK_LABEL_PREFIX = "sap_initial_value";
const NULL_PK_FINGERPRINT_LENGTH = 8;

function escapeBigQueryString(str) {
  return (str || "")
    .replace(/\\/g, "\\\\")
    .replace(/"""/g, '\\"\\"\\"');
}

function buildNullPkLabelValue(normalizedKeyDefaultByLower) {
  const sortedEntries = Array.from(normalizedKeyDefaultByLower.entries()).sort((a, b) =>
    a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : 0
  );
  const canonicalPayload = JSON.stringify(sortedEntries);
  const digest = label_helper.sha256Hex(canonicalPayload).slice(0, NULL_PK_FINGERPRINT_LENGTH);
  return `${NULL_PK_LABEL_PREFIX}_${digest}`;
}

function generateIncrementalMergeScript(ctx, config) {
  const { watermark, lookbackMinutes } = sql_helper.resolveIncrementalOverrides(config, {
    callerLabel: "sap_cdc.generateIncrementalMergeScript",
    defaultLookbackMinutes: "0",
  });
  const rawUpdatePartitionFilter =
    sql_helper.ownOption(config, "update_partition_filter") !== undefined
      ? sql_helper.ownOption(config, "update_partition_filter")
      : sql_helper.ownOption(config, "updatePartitionFilter");
  const hasRawUpdatePartitionFilter =
    Boolean(config.is_cdc) &&
    typeof rawUpdatePartitionFilter === "string" &&
    rawUpdatePartitionFilter.trim() !== "";
  const allPartitionsMergePredicate = config.is_cdc
    ? sql_helper.buildAllPartitionsWherePredicate(config.bigquery, config.partition, "T")
    : null;
  let updatePartitionFilterClause = "";
  if (hasRawUpdatePartitionFilter && !sql_helper.isPartitionFilterDisabled()) {
    updatePartitionFilterClause = ` AND T.${rawUpdatePartitionFilter.trim()}`;
  } else if (allPartitionsMergePredicate) {
    updatePartitionFilterClause = ` AND ${allPartitionsMergePredicate}`;
  }
  const blockingChecks =
    assertion_helper && config.assertions
      ? assertion_helper.getBlockingAssertionQueries(
          ctx,
          {
            tableName: config.table_name,
            assertions: config.assertions,
            partitionDetails: config.partition,
          },
          config.module_config,
          config.keys,
          config.target_ref
        )
      : [];
  const hasBlockingChecks = blockingChecks.length > 0;

  const blockingChecksTxSql = assertion_helper.buildBlockingChecksSql(blockingChecks, null);
  const blockingChecksInitSql = assertion_helper.buildBlockingChecksSql(blockingChecks, config.target_ref);

  const partitionExpression = sql_helper.getPartitionExpression(config.partition);
  const partitionClause = partitionExpression ? `PARTITION BY ${partitionExpression}` : '';

  const rawNullPkHandling =
    sql_helper.ownOption(config, "null_primary_key_handling") !== undefined
      ? sql_helper.ownOption(config, "null_primary_key_handling")
      : sql_helper.ownOption(config, "nullPrimaryKeyHandling");
  let nullPrimaryKeyMode = "preserve";
  if (rawNullPkHandling !== undefined && rawNullPkHandling !== null) {
    if (typeof rawNullPkHandling === "object" && !Array.isArray(rawNullPkHandling)) {
      const modeVal = sql_helper.ownOption(rawNullPkHandling, "mode");
      if (modeVal !== undefined && modeVal !== null) {
        nullPrimaryKeyMode = String(modeVal).trim().toLowerCase();
      }
    } else {
      nullPrimaryKeyMode = String(rawNullPkHandling).trim().toLowerCase();
    }
  }
  if (nullPrimaryKeyMode !== "preserve" && nullPrimaryKeyMode !== "sap_initial_value") {
    throw new Error(
      `sap_cdc.generateIncrementalMergeScript: invalid null_primary_key_handling '${nullPrimaryKeyMode}'.`
    );
  }
  const isSapInitialValueMode = nullPrimaryKeyMode === "sap_initial_value";
  const rawNormalizedKeyDefaults =
    sql_helper.ownOption(config, "normalized_key_defaults") !== undefined
      ? sql_helper.ownOption(config, "normalized_key_defaults")
      : sql_helper.ownOption(config, "normalizedKeyDefaults");
  const hasExplicitNormalizedKeyDefaults =
    rawNormalizedKeyDefaults !== null &&
    rawNormalizedKeyDefaults !== undefined &&
    typeof rawNormalizedKeyDefaults === "object" &&
    !Array.isArray(rawNormalizedKeyDefaults);
  const explicitDefaultByLower = new Map();
  if (hasExplicitNormalizedKeyDefaults) {
    for (const [colName, defaultVal] of Object.entries(rawNormalizedKeyDefaults)) {
      if (typeof defaultVal === "string") {
        explicitDefaultByLower.set(String(colName).toLowerCase(), defaultVal);
      }
    }
  }
  const rawColumnTypes =
    sql_helper.ownOption(config, "column_types") !== undefined
      ? sql_helper.ownOption(config, "column_types")
      : sql_helper.ownOption(config, "columnTypes");
  const columnTypesByLower = new Map();
  if (rawColumnTypes && typeof rawColumnTypes === "object") {
    for (const [colName, colType] of Object.entries(rawColumnTypes)) {
      const baseType = String(colType || "")
        .split(/[<(]/, 1)[0]
        .trim()
        .toUpperCase();
      if (baseType) {
        columnTypesByLower.set(String(colName).toLowerCase(), baseType);
      }
    }
  }
  const keysList = Array.isArray(config.keys) ? config.keys : [];
  const columnsList = Array.isArray(config.columns) ? config.columns : [];
  if (isSapInitialValueMode && keysList.length > 0) {
    const missingKeyTypes = [];
    for (const k of keysList) {
      if (!columnTypesByLower.has(String(k).toLowerCase())) {
        missingKeyTypes.push(String(k));
      }
    }
    if (missingKeyTypes.length > 0) {
      throw new Error(
        `sap_cdc.generateIncrementalMergeScript: missing column_types for primary key(s) [${missingKeyTypes.join(", ")}] when null_primary_key_handling='sap_initial_value'.`
      );
    }
  }
  const normalizedStringKeys = [];
  const normalizedKeyDefaultByLower = new Map();
  if (isSapInitialValueMode) {
    for (const k of keysList) {
      const lowerK = String(k).toLowerCase();
      if (normalizedKeyDefaultByLower.has(lowerK)) continue;
      if (columnTypesByLower.get(lowerK) !== "STRING") continue;
      if (hasExplicitNormalizedKeyDefaults) {
        if (!explicitDefaultByLower.has(lowerK)) continue;
        normalizedKeyDefaultByLower.set(lowerK, explicitDefaultByLower.get(lowerK));
        normalizedStringKeys.push(k);
      } else {
        normalizedKeyDefaultByLower.set(lowerK, "");
        normalizedStringKeys.push(k);
      }
    }
  }
  const keyLowerSet = new Set(keysList.map(k => String(k).toLowerCase()));
  const isNormalizedKey = (colName) =>
    normalizedKeyDefaultByLower.has(String(colName).toLowerCase());
  const getNormalizedKeyLiteral = (colName) =>
    `'${sql_helper.escapeSqlStringLiteral(normalizedKeyDefaultByLower.get(String(colName).toLowerCase()))}'`;
  const formatPartitionKeyExpr = (k) =>
    isNormalizedKey(k) ? `COALESCE(\`${k}\`, ${getNormalizedKeyLiteral(k)})` : `\`${k}\``;
  const formatSelectColExpr = (c) =>
    isNormalizedKey(c)
      ? `COALESCE(\`${c}\`, ${getNormalizedKeyLiteral(c)}) AS \`${c}\``
      : `\`${c}\``;
  const formatMergeOnKeyExpr = (k) =>
    isNormalizedKey(k)
      ? `T.\`${k}\` = S.\`${k}\``
      : `(T.\`${k}\` = S.\`${k}\` OR (T.\`${k}\` IS NULL AND S.\`${k}\` IS NULL))`;

  // Full-reload deduplication for non-CDC tables. A table without known keys cannot be
  // deduplicated and is copied as is. `WHERE TRUE` satisfies ZetaSQL's grammar requirement
  // that `QUALIFY` appear alongside `WHERE`, `GROUP BY`, or `HAVING` without filtering NULL keys.
  const dedupPartitionKeysSql = keysList.map(formatPartitionKeyExpr).join(", ");
  const fullReloadDedup = (indent) =>
    dedupPartitionKeysSql
      ? `WHERE TRUE\n${indent}QUALIFY ROW_NUMBER() OVER (\n${indent}    PARTITION BY ${dedupPartitionKeysSql}\n${indent}) = 1`
      : "";

  const clusterClause = config.cluster
    ? `CLUSTER BY ${config.cluster.columns.map(c => `\`${c}\``).join(",")}`
    : '';

  const rawLabels =
    config.labels && typeof config.labels === "object" && !Array.isArray(config.labels)
      ? config.labels
      : {};
  const sanitizedRawLabels = sanitizeLabels(rawLabels);
  delete sanitizedRawLabels[NULL_PK_LABEL_KEY];
  const expectedNullPkLabelValue =
    normalizedStringKeys.length > 0 ? buildNullPkLabelValue(normalizedKeyDefaultByLower) : null;
  const effectiveLabelsInput =
    expectedNullPkLabelValue !== null
      ? Object.assign({}, sanitizedRawLabels, { [NULL_PK_LABEL_KEY]: expectedNullPkLabelValue })
      : Object.keys(sanitizedRawLabels).length > 0
        ? sanitizedRawLabels
        : undefined;
  const sanitizedLabels = sanitizeLabels(effectiveLabelsInput);
  const clearNullPkLabelSql = `ALTER TABLE ${config.target_ref} SET OPTIONS (labels=[]);`;
  const hasSecurity = Boolean(
    config.security && security_helper.hasSecurityConfig(config.security)
  );
  const hasActiveRls = Boolean(
    config.security && security_helper.hasActiveRls(config.security)
  );
  const hasActiveCls = Boolean(
    config.security &&
      config.security.enabled !== false &&
      config.security.columnTags &&
      typeof config.security.columnTags === "object" &&
      Object.keys(config.security.columnTags).length > 0
  );
  const validColLowerMap = new Map(
    (config.columns || []).map(colName => [String(colName).toLowerCase(), colName])
  );
  const alterTableOptionsSql = hasSecurity
    ? security_helper.buildAlterTableMetadataAndTagsSql(config.target_ref, {
        tableDescription: config.table_description,
        labels: effectiveLabelsInput,
        columns: config.columns,
        columnDescriptions: config.column_descriptions,
        security: config.security,
      })
    : `
${config.table_description ? `ALTER TABLE ${config.target_ref} SET OPTIONS (description="""${escapeBigQueryString(config.table_description)}""");` : ''}
${Object.keys(sanitizedLabels).length > 0 ? `ALTER TABLE ${config.target_ref} SET OPTIONS (labels=[${Object.entries(sanitizedLabels).map(([k, v]) => `("""${escapeBigQueryString(k)}""", """${escapeBigQueryString(v)}""")`).join(", ")}]);` : ''}
${config.column_descriptions && Object.keys(config.column_descriptions).length > 0 ? (() => {
  const seenLower = new Set();
  const clauses = [];
  for (const [c, d] of Object.entries(config.column_descriptions)) {
    const lowerC = String(c).toLowerCase();
    if (!validColLowerMap.has(lowerC) || seenLower.has(lowerC)) continue;
    seenLower.add(lowerC);
    clauses.push(`ALTER COLUMN \`${validColLowerMap.get(lowerC)}\` SET OPTIONS (description="""${escapeBigQueryString(d)}""")`);
  }
  return clauses.length > 0 ? `ALTER TABLE ${config.target_ref} ${clauses.join(',\n      ')};` : '';
})() : ''}`.trim();

  const coldStartSecurityPostOpsSql = hasSecurity
    ? security_helper
        .buildSecurityPostOpsStatements(config.target_ref, config.security, config.columns, ctx, {
          coldStart: true,
          config,
        })
        .join("\n")
    : "";
  const day2SecurityPostOpsSql = hasSecurity
    ? security_helper
        .buildSecurityPostOpsStatements(config.target_ref, config.security, config.columns, ctx, {
          gateDropsWithInfoSchema: true,
          config,
        })
        .join("\n")
    : "";
  const deleteAllStmt =
    typeof security_helper.buildDeleteAllRowsSql === "function"
      ? security_helper.buildDeleteAllRowsSql(config.target_ref, config.bigquery, config.partition)
      : `DELETE FROM ${config.target_ref} WHERE TRUE;`;
  const day2PreDmlSql =
    hasSecurity && typeof security_helper.buildFoundationDay2GovernanceSql === "function"
      ? security_helper.buildFoundationDay2GovernanceSql(config.target_ref, {
          columns: config.columns,
          keys: config.keys,
          columnTypes: config.column_types,
          onSchemaChange: config.on_schema_change || config.onSchemaChange,
          securityPostOpsSql: day2SecurityPostOpsSql,
        })
      : "";
  const metadataOnlyTail = alterTableOptionsSql || "";
  // In BigQuery, `SET OPTIONS (labels=[...])` replaces the entire label map on each statement.
  // When `sanitizedLabels` is non-empty, `metadataOnlyTail` already replaces the label map without
  // `cortex_null_pk_handling`; only emit `clearNullPkLabelSql` (`labels=[]`) when
  // `sanitizedLabels` is empty so configured labels are never wiped on full refresh.
  const needsEmptyLabelClear =
    expectedNullPkLabelValue === null && Object.keys(sanitizedLabels).length === 0;
  const fullRefreshLabelTail = [
    metadataOnlyTail,
    needsEmptyLabelClear ? clearNullPkLabelSql : "",
  ]
    .filter(Boolean)
    .join("\n\n");
  const insertColsSql = columnsList.map(c => `\`${c}\``).join(", ");
  const selectColsSql = columnsList.map(formatSelectColExpr).join(", ");

  if (!config.is_cdc) {
    if (!hasBlockingChecks && !hasActiveRls && !hasActiveCls) {
      return `
CREATE OR REPLACE TABLE ${config.target_ref}
${partitionClause}
${clusterClause}
AS
SELECT ${selectColsSql}
FROM ${config.source_ref}
${dedupPartitionKeysSql ? `-- Deduplication Logic\n${fullReloadDedup("")}` : ""};

${metadataOnlyTail}
`;
    }

    const nonCdcColdStartSql =
      hasActiveRls || hasActiveCls
        ? `CREATE TABLE ${config.target_ref}
    ${partitionClause}
    ${clusterClause}
    AS
    SELECT ${insertColsSql}
    FROM ${config.source_ref}
    WHERE FALSE;
${coldStartSecurityPostOpsSql ? `    ${coldStartSecurityPostOpsSql}\n` : ""}    INSERT INTO ${config.target_ref} (${insertColsSql})
    SELECT ${selectColsSql}
    FROM ${config.source_ref}
    ${fullReloadDedup("    ")};`
        : `CREATE OR REPLACE TABLE ${config.target_ref}
    ${partitionClause}
    ${clusterClause}
    AS
    SELECT ${selectColsSql}
    FROM ${config.source_ref}
    ${fullReloadDedup("    ")};`;

    return `
${day2PreDmlSql}${day2PreDmlSql ? "BEGIN\n" : ""}DECLARE target_exists BOOL DEFAULT FALSE;
BEGIN
  BEGIN TRANSACTION;
  ${deleteAllStmt}
  SET target_exists = TRUE;
  INSERT INTO ${config.target_ref} (${insertColsSql})
  SELECT ${selectColsSql}
  FROM ${config.source_ref}
  ${fullReloadDedup("  ")};
${hasBlockingChecks ? `\n${blockingChecksTxSql}\n` : ""}
  COMMIT TRANSACTION;
EXCEPTION WHEN ERROR THEN
  ROLLBACK TRANSACTION;
  IF NOT target_exists AND @@error.message LIKE '%Not found: Table%' THEN
    ${nonCdcColdStartSql}
${hasBlockingChecks ? `\n${blockingChecksInitSql}` : ""}
  ELSE
    RAISE USING MESSAGE = @@error.message;
  END IF;
END;${day2PreDmlSql ? "\nEND;" : ""}

${fullRefreshLabelTail}
`;
  }

  const cdcDedupSelectSql = (indent) => `SELECT ${selectColsSql}
${indent}FROM ${config.source_ref}
${indent}WHERE TRUE
${indent}-- Deduplication Logic
${indent}QUALIFY ROW_NUMBER() OVER (
${indent}    PARTITION BY ${dedupPartitionKeysSql}
${indent}    ORDER BY \`recordstamp\` DESC, IF(\`operation_flag\` = 'D', 'ZZ', \`operation_flag\`) DESC
${indent}) = 1
${indent}AND IFNULL(\`operation_flag\`, 'I') != 'D'; -- Exclude deletes on init`;

  const cdcColdStartSql =
    hasActiveRls || hasActiveCls
      ? `CREATE TABLE ${config.target_ref}
    ${partitionClause}
    ${clusterClause}
    AS
    SELECT ${insertColsSql}
    FROM ${config.source_ref}
    WHERE FALSE;
${coldStartSecurityPostOpsSql ? `    ${coldStartSecurityPostOpsSql}\n` : ""}    INSERT INTO ${config.target_ref} (${insertColsSql})
    ${cdcDedupSelectSql("    ")}`
      : `CREATE OR REPLACE TABLE ${config.target_ref}
    ${partitionClause}
    ${clusterClause}
    AS
    ${cdcDedupSelectSql("    ")}`;

  const parsedTargetForRefresh =
    typeof security_helper.parseTargetTableParts === "function"
      ? security_helper.parseTargetTableParts(config.target_ref, config)
      : { database: "", schema: "", table: "" };
  const resolvedTableName = config.table_name || parsedTargetForRefresh.table || "";
  const forceFullRefresh = Boolean(
    typeof security_helper.shouldForceGovernedFullRefresh === "function" &&
      security_helper.shouldForceGovernedFullRefresh(
        resolvedTableName,
        resolvedTableName,
        config.schema ? config : Object.assign({}, config, { schema: parsedTargetForRefresh.schema })
      )
  );
  const emptyPrecreatedSubquery =
    hasSecurity && parsedTargetForRefresh.schema && parsedTargetForRefresh.table
      ? `(SELECT COALESCE(SUM(total_rows), 0) = 0 FROM \`${
          parsedTargetForRefresh.database
            ? `${parsedTargetForRefresh.database}.${parsedTargetForRefresh.schema}`
            : parsedTargetForRefresh.schema
        }.INFORMATION_SCHEMA.PARTITIONS\` WHERE table_name = '${sql_helper.escapeSqlStringLiteral(
          parsedTargetForRefresh.table
        )}')`
      : "";
  const emptyPrecreatedPredicate = emptyPrecreatedSubquery ? `${emptyPrecreatedSubquery} OR ` : "";
  if (forceFullRefresh) {
    return `
${day2PreDmlSql}${day2PreDmlSql ? "BEGIN\n" : ""}DECLARE target_exists BOOL DEFAULT FALSE;
BEGIN
  BEGIN TRANSACTION;
  ${deleteAllStmt}
  SET target_exists = TRUE;
  INSERT INTO ${config.target_ref} (${insertColsSql})
  ${cdcDedupSelectSql("  ")}
${hasBlockingChecks ? `\n${blockingChecksTxSql}\n` : ""}
  COMMIT TRANSACTION;
EXCEPTION WHEN ERROR THEN
  ROLLBACK TRANSACTION;
  IF NOT target_exists AND @@error.message LIKE '%Not found: Table%' THEN
    ${cdcColdStartSql}
${hasBlockingChecks ? `\n${blockingChecksInitSql}` : ""}
  ELSE
    RAISE USING MESSAGE = @@error.message;
  END IF;
END;${day2PreDmlSql ? "\nEND;" : ""}${fullRefreshLabelTail ? `\n\n${fullRefreshLabelTail}` : ""}
`;
  }

  const selfPartitionFilter = sql_helper.buildAllPartitionsWherePredicate(
    config.bigquery,
    config.partition,
    ""
  );
  const selfWhereClause = selfPartitionFilter ? ` WHERE ${selfPartitionFilter}` : "";
  const defaultWatermarkSubquery =
    lookbackMinutes === "0"
      ? `(SELECT IFNULL(MAX(\`recordstamp\`), TIMESTAMP('1940-12-25 05:30:00+00')) FROM ${config.target_ref}${selfWhereClause})`
      : `(SELECT IF(MAX(\`recordstamp\`) IS NULL, TIMESTAMP('1940-12-25 05:30:00+00'), TIMESTAMP_SUB(MAX(\`recordstamp\`), INTERVAL ${lookbackMinutes} MINUTE)) FROM ${config.target_ref}${selfWhereClause})`;
  const watermarkPredicateSql =
    watermark !== null
      ? `\`recordstamp\` >= LEAST(TIMESTAMP('${watermark}'), ${defaultWatermarkSubquery})`
      : `\`recordstamp\` >= ${defaultWatermarkSubquery}`;

  const scenarioBSourceSelectExpr =
    normalizedStringKeys.length > 0
      ? `* REPLACE (${normalizedStringKeys
          .map(k => `COALESCE(\`${k}\`, ${getNormalizedKeyLiteral(k)}) AS \`${k}\``)
          .join(", ")})`
      : "*";
  const updateSetCols = normalizedStringKeys.length > 0
    ? columnsList.filter(c => !keyLowerSet.has(String(c).toLowerCase()))
    : columnsList.filter(c => !keysList.includes(c));
  const qualTargetSchema = parsedTargetForRefresh.schema
    ? (parsedTargetForRefresh.database
        ? `${parsedTargetForRefresh.database}.${parsedTargetForRefresh.schema}`
        : parsedTargetForRefresh.schema)
    : "";
  const escapedGuardTable = parsedTargetForRefresh.table
    ? sql_helper.escapeSqlStringLiteral(parsedTargetForRefresh.table)
    : "";
  const nonEmptyPrecreatedGuard = emptyPrecreatedSubquery
    ? ` AND NOT ${emptyPrecreatedSubquery}`
    : "";
  const nullPkGuardSql =
    qualTargetSchema && escapedGuardTable
      ? expectedNullPkLabelValue !== null
        ? `IF EXISTS (
  SELECT 1
  FROM \`${qualTargetSchema}.INFORMATION_SCHEMA.TABLES\`
  WHERE table_name = '${escapedGuardTable}'
)${nonEmptyPrecreatedGuard} AND NOT EXISTS (
  SELECT 1
  FROM \`${qualTargetSchema}.INFORMATION_SCHEMA.TABLE_OPTIONS\`
  WHERE table_name = '${escapedGuardTable}'
    AND option_name = 'labels'
    AND REGEXP_CONTAINS(option_value, r'STRUCT\\(\\s*[\\x22\\x27]${NULL_PK_LABEL_KEY}[\\x22\\x27]\\s*,\\s*[\\x22\\x27]${expectedNullPkLabelValue}[\\x22\\x27]\\s*\\)')
) THEN
  RAISE USING MESSAGE = 'Cortex SAP table ${escapedGuardTable} exists without matching label ${NULL_PK_LABEL_KEY}=${expectedNullPkLabelValue} (mode enabled or normalized key defaults changed). Run with --vars="cortex_full_refresh=true" (or table list) and refresh downstream incremental SAP products before running incremental MERGE.';
END IF;\n`
        : `IF EXISTS (
  SELECT 1
  FROM \`${qualTargetSchema}.INFORMATION_SCHEMA.TABLE_OPTIONS\`
  WHERE table_name = '${escapedGuardTable}'
    AND option_name = 'labels'
    AND REGEXP_CONTAINS(option_value, r'STRUCT\\(\\s*[\\x22\\x27]${NULL_PK_LABEL_KEY}[\\x22\\x27]\\s*,\\s*[\\x22\\x27]${NULL_PK_LABEL_PREFIX}(?:_[0-9a-f]+)?[\\x22\\x27]\\s*\\)')
) THEN
  RAISE USING MESSAGE = 'Cortex SAP table ${escapedGuardTable} carries label ${NULL_PK_LABEL_KEY}=${NULL_PK_LABEL_PREFIX}* from a prior normalized run while current mode is preserve (or 0 normalized keys). Run with --vars="cortex_full_refresh=true" (or table list) to clear the label and reload before running incremental MERGE.';
END IF;\n`
      : "";

  // 1. Check if Target Table exists
  // Non-normalized keys use `(T.k = S.k OR (T.k IS NULL AND S.k IS NULL))` rather than
  // `IS NOT DISTINCT FROM` so BigQuery plans `LEFT OUTER HASH JOIN` instead of `CROSS EACH WITH EACH`.
  // Normalized STRING keys (CHAR -> '', NUMC(L) -> '0'*L) emit clean steady-state `T.\`k\` = S.\`k\``
  // to preserve BigQuery cluster pruning, skip PK rewrites in UPDATE SET, and rely on the zero-scan
  // `INFORMATION_SCHEMA.TABLE_OPTIONS` label check above to require full refresh on opt-in.
  return `
${day2PreDmlSql}${hasBlockingChecks ? `${day2PreDmlSql ? "BEGIN\n" : ""}DECLARE target_exists BOOL DEFAULT FALSE;\n` : ""}${nullPkGuardSql}BEGIN
  -- SCENARIO B: INCREMENTAL MERGE
  -- This will fail and jump to EXCEPTION if the table doesn't exist
  ${hasBlockingChecks ? "BEGIN TRANSACTION;\n  " : ""}MERGE ${config.target_ref} T
  USING (
     SELECT * FROM (
       -- Deduplication Logic for Incremental
       SELECT ${scenarioBSourceSelectExpr},
         ROW_NUMBER() OVER (
             PARTITION BY ${dedupPartitionKeysSql}
             ORDER BY \`recordstamp\` DESC, IF(\`operation_flag\` = 'D', 'ZZ', \`operation_flag\`) DESC
         ) as rn
       FROM ${config.source_ref}
       WHERE (${emptyPrecreatedPredicate}${watermarkPredicateSql})
     ) WHERE rn = 1
  ) S
  ON ${keysList.map(formatMergeOnKeyExpr).join(" AND ")}${updatePartitionFilterClause}

  -- 3. Handle Deletes
  WHEN MATCHED AND S.\`operation_flag\` = 'D' THEN DELETE

  -- 4. Handle Updates
  WHEN MATCHED AND S.\`operation_flag\` IN ('I','U','L') THEN UPDATE SET
    ${updateSetCols.map(c => `\`${c}\` = S.\`${c}\``).join(",\n    ")}

  -- 5. Handle Inserts
  WHEN NOT MATCHED AND IFNULL(S.\`operation_flag\`, 'I') != 'D' THEN INSERT (
    ${columnsList.map(k => `\`${k}\``).join(", ")}
  ) VALUES (
    ${columnsList.map(k => `S.\`${k}\``).join(", ")}
  );
${hasBlockingChecks ? `\n  SET target_exists = TRUE;\n\n${blockingChecksTxSql}\n\n  COMMIT TRANSACTION;` : ""}
EXCEPTION WHEN ERROR THEN
  ${hasBlockingChecks ? "ROLLBACK TRANSACTION;" : ""}
  IF ${hasBlockingChecks ? "NOT target_exists AND " : ""}@@error.message LIKE '%Not found: Table%' THEN
    -- SCENARIO A: INITIAL LOAD
    ${cdcColdStartSql}

    ${!hasSecurity ? alterTableOptionsSql : ""}
${hasBlockingChecks ? `\n${blockingChecksInitSql}` : ""}
  ELSE
    RAISE USING MESSAGE = @@error.message;
  END IF;
END;${hasBlockingChecks && day2PreDmlSql ? "\nEND;" : ""}${hasSecurity && metadataOnlyTail ? `\n\n${metadataOnlyTail}` : ""}
  `;
}

module.exports = {
  MAX_LABEL_VALUE_LENGTH,
  sanitizeLabels,
  generateIncrementalMergeScript,
  escapeBigQueryString,
};

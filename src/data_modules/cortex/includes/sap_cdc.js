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

function escapeBigQueryString(str) {
  return (str || "")
    .replace(/\\/g, "\\\\")
    .replace(/"""/g, '\\"\\"\\"');
}

function generateIncrementalMergeScript(ctx, config) {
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

  // Full-reload deduplication for non-CDC tables. A table without known keys cannot be
  // deduplicated and is copied as is. `WHERE TRUE` satisfies ZetaSQL's grammar requirement
  // that `QUALIFY` appear alongside `WHERE`, `GROUP BY`, or `HAVING` without filtering NULL keys.
  const keyList = (config.keys || []).map(k => `\`${k}\``).join(", ");
  const fullReloadDedup = (indent) =>
    keyList
      ? `WHERE TRUE\n${indent}QUALIFY ROW_NUMBER() OVER (\n${indent}    PARTITION BY ${keyList}\n${indent}) = 1`
      : "";

  const clusterClause = config.cluster
    ? `CLUSTER BY ${config.cluster.columns.map(c => `\`${c}\``).join(",")}`
    : '';

  const sanitizedLabels = sanitizeLabels(config.labels);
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
        labels: config.labels,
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
  const formattedColsSql = (config.columns || []).map(c => `\`${c}\``).join(", ");

  if (!config.is_cdc) {
    if (!hasBlockingChecks && !hasActiveRls && !hasActiveCls) {
      return `
CREATE OR REPLACE TABLE ${config.target_ref}
${partitionClause}
${clusterClause}
AS
SELECT ${formattedColsSql}
FROM ${config.source_ref}
${keyList ? `-- Deduplication Logic\n${fullReloadDedup("")}` : ""};

${metadataOnlyTail}
`;
    }

    const nonCdcColdStartSql =
      hasActiveRls || hasActiveCls
        ? `CREATE TABLE ${config.target_ref}
    ${partitionClause}
    ${clusterClause}
    AS
    SELECT ${formattedColsSql}
    FROM ${config.source_ref}
    WHERE FALSE;
${coldStartSecurityPostOpsSql ? `    ${coldStartSecurityPostOpsSql}\n` : ""}    INSERT INTO ${config.target_ref} (${formattedColsSql})
    SELECT ${formattedColsSql}
    FROM ${config.source_ref}
    ${fullReloadDedup("    ")};`
        : `CREATE OR REPLACE TABLE ${config.target_ref}
    ${partitionClause}
    ${clusterClause}
    AS
    SELECT ${formattedColsSql}
    FROM ${config.source_ref}
    ${fullReloadDedup("    ")};`;

    return `
${day2PreDmlSql}${day2PreDmlSql ? "BEGIN\n" : ""}DECLARE target_exists BOOL DEFAULT FALSE;
BEGIN
  BEGIN TRANSACTION;
  ${deleteAllStmt}
  SET target_exists = TRUE;
  INSERT INTO ${config.target_ref} (${formattedColsSql})
  SELECT ${formattedColsSql}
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

${metadataOnlyTail}
`;
  }

  const cdcDedupSelectSql = (indent) => `SELECT ${formattedColsSql}
${indent}FROM ${config.source_ref}
${indent}WHERE TRUE
${indent}-- Deduplication Logic
${indent}QUALIFY ROW_NUMBER() OVER (
${indent}    PARTITION BY ${config.keys.map(k => `\`${k}\``).join(", ")}
${indent}    ORDER BY \`recordstamp\` DESC, IF(\`operation_flag\` = 'D', 'ZZ', \`operation_flag\`) DESC
${indent}) = 1
${indent}AND IFNULL(\`operation_flag\`, 'I') != 'D'; -- Exclude deletes on init`;

  const cdcColdStartSql =
    hasActiveRls || hasActiveCls
      ? `CREATE TABLE ${config.target_ref}
    ${partitionClause}
    ${clusterClause}
    AS
    SELECT ${formattedColsSql}
    FROM ${config.source_ref}
    WHERE FALSE;
${coldStartSecurityPostOpsSql ? `    ${coldStartSecurityPostOpsSql}\n` : ""}    INSERT INTO ${config.target_ref} (${formattedColsSql})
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
  const emptyPrecreatedPredicate =
    hasSecurity && parsedTargetForRefresh.schema && parsedTargetForRefresh.table
      ? `(SELECT COALESCE(SUM(total_rows), 0) = 0 FROM \`${
          parsedTargetForRefresh.database
            ? `${parsedTargetForRefresh.database}.${parsedTargetForRefresh.schema}`
            : parsedTargetForRefresh.schema
        }.INFORMATION_SCHEMA.PARTITIONS\` WHERE table_name = '${String(
          parsedTargetForRefresh.table
        )
          .replace(/\\/g, "\\\\")
          .replace(/'/g, "\\'")}') OR `
      : "";
  if (forceFullRefresh) {
    return `
${day2PreDmlSql}${day2PreDmlSql ? "BEGIN\n" : ""}DECLARE target_exists BOOL DEFAULT FALSE;
BEGIN
  BEGIN TRANSACTION;
  ${deleteAllStmt}
  SET target_exists = TRUE;
  INSERT INTO ${config.target_ref} (${formattedColsSql})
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
END;${day2PreDmlSql ? "\nEND;" : ""}${metadataOnlyTail ? `\n\n${metadataOnlyTail}` : ""}
`;
  }

  // 1. Check if Target Table exists
  // Null-safe key equality is written as `(T.k = S.k OR (T.k IS NULL AND S.k IS NULL))` rather
  // than `IS NOT DISTINCT FROM` so BigQuery plans `LEFT OUTER HASH JOIN` instead of `CROSS EACH WITH EACH`
  // while preserving `T.\`k\` = S.\`k\`` key extraction in metadata extractors.
  return `
${day2PreDmlSql}${hasBlockingChecks ? `${day2PreDmlSql ? "BEGIN\n" : ""}DECLARE target_exists BOOL DEFAULT FALSE;\n` : ""}BEGIN
  -- SCENARIO B: INCREMENTAL MERGE
  -- This will fail and jump to EXCEPTION if the table doesn't exist
  ${hasBlockingChecks ? "BEGIN TRANSACTION;" : ""}
  MERGE ${config.target_ref} T
  USING (
     SELECT * FROM (
       -- Deduplication Logic for Incremental
       SELECT *,
         ROW_NUMBER() OVER (
             PARTITION BY ${config.keys.map(k => `\`${k}\``).join(", ")}
             ORDER BY \`recordstamp\` DESC, IF(\`operation_flag\` = 'D', 'ZZ', \`operation_flag\`) DESC
         ) as rn
       FROM ${config.source_ref}
       WHERE (${emptyPrecreatedPredicate}\`recordstamp\` >= (SELECT IFNULL(MAX(\`recordstamp\`), TIMESTAMP('1940-12-25 05:30:00+00')) FROM ${config.target_ref}))
     ) WHERE rn = 1
  ) S
  ON ${config.keys.map(k => `(T.\`${k}\` = S.\`${k}\` OR (T.\`${k}\` IS NULL AND S.\`${k}\` IS NULL))`).join(" AND ")}

  -- 3. Handle Deletes
  WHEN MATCHED AND S.\`operation_flag\` = 'D' THEN DELETE

  -- 4. Handle Updates
  WHEN MATCHED AND S.\`operation_flag\` IN ('I','U','L') THEN UPDATE SET
    ${config.columns.filter(c => !config.keys.includes(c)).map(c => `\`${c}\` = S.\`${c}\``).join(",\n    ")}

  -- 5. Handle Inserts
  WHEN NOT MATCHED AND IFNULL(S.\`operation_flag\`, 'I') != 'D' THEN INSERT (
    ${config.columns.map(k => `\`${k}\``).join(", ")}
  ) VALUES (
    ${config.columns.map(k => `S.\`${k}\``).join(", ")}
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

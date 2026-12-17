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

const test = require("node:test");
const assert = require("node:assert/strict");

const sqlHelper = require("../../src/dataform_includes/sql_helper.js");

test("escapeSqlStringLiteral escapes backslashes, single quotes, and newlines in order", () => {
  assert.equal(sqlHelper.escapeSqlStringLiteral("Decision Maker"), "Decision Maker");
  assert.equal(sqlHelper.escapeSqlStringLiteral("Buyer's Representative"), "Buyer\\'s Representative");
  assert.equal(sqlHelper.escapeSqlStringLiteral("Role\\"), "Role\\\\");
  assert.equal(sqlHelper.escapeSqlStringLiteral("Role\\'"), "Role\\\\\\'");
  assert.equal(sqlHelper.escapeSqlStringLiteral("Line1\r\nLine2"), "Line1\\r\\nLine2");
});

test("formatFilterArray safely formats string and numeric values for SQL IN clauses", () => {
  assert.equal(
    sqlHelper.formatFilterArray(["DECISION MAKER", "BUYER'S REP", "TRAILING\\"]),
    "'DECISION MAKER', 'BUYER\\'S REP', 'TRAILING\\\\'"
  );
  assert.equal(sqlHelper.formatFilterArray([]), "NULL");
  assert.equal(sqlHelper.formatFilterArray(null), "NULL");
  assert.equal(sqlHelper.formatFilterArray(undefined), "NULL");
});

test("resolveFiniteNumber returns finite numbers and falls back on non-finite or empty values", () => {
  assert.equal(sqlHelper.resolveFiniteNumber(3, 1), 3);
  assert.equal(sqlHelper.resolveFiniteNumber("5", 1), 5);
  assert.equal(sqlHelper.resolveFiniteNumber(0, 14), 0);
  assert.equal(sqlHelper.resolveFiniteNumber(null, 14), 14);
  assert.equal(sqlHelper.resolveFiniteNumber(undefined, 14), 14);
  assert.equal(sqlHelper.resolveFiniteNumber("", 14), 14);
  assert.equal(sqlHelper.resolveFiniteNumber("   ", 14), 14);
  assert.equal(sqlHelper.resolveFiniteNumber("abc", 14), 14);
  assert.equal(sqlHelper.resolveFiniteNumber(true, 14), 14);
  assert.equal(sqlHelper.resolveFiniteNumber(false, 14), 14);
  assert.equal(sqlHelper.resolveFiniteNumber([], 14), 14);
  assert.equal(sqlHelper.resolveFiniteNumber([5], 14), 14);
  assert.equal(sqlHelper.resolveFiniteNumber(NaN, 14), 14);
  assert.equal(sqlHelper.resolveFiniteNumber(Infinity, 14), 14);
});

test("getPartitionExpression follows the column's physical dataType for each type and grain", () => {
  const expr = (dataType, timeGrain) =>
    sqlHelper.getPartitionExpression({
      column: "c",
      // Declared differently on purpose: the physical type must win.
      partitionType: dataType === "DATE" ? "TIMESTAMP" : "DATE",
      dataType,
      ...(timeGrain ? { timeGrain } : {}),
    });

  // BigQuery rejects DATE(<date column>): a DATE column is partitioned on directly.
  assert.equal(expr("DATE"), "`c`");
  assert.equal(expr("DATE", "day"), "`c`");
  assert.equal(expr("DATE", "month"), "DATE_TRUNC(`c`, MONTH)");
  assert.equal(expr("DATE", "YEAR"), "DATE_TRUNC(`c`, YEAR)");

  for (const type of ["TIMESTAMP", "DATETIME", "timestamp"]) {
    assert.equal(expr(type), "DATE(`c`)");
    assert.equal(expr(type, "DAY"), "DATE(`c`)");
    assert.equal(expr(type, "hour"), "TIMESTAMP_TRUNC(`c`, HOUR)");
    assert.equal(expr(type, "MONTH"), "TIMESTAMP_TRUNC(`c`, MONTH)");
    assert.equal(expr(type, "year"), "TIMESTAMP_TRUNC(`c`, YEAR)");
  }
});

test("getPartitionExpression uses the declared partitionType when dataType is absent", () => {
  const expr = (partitionType, timeGrain) =>
    sqlHelper.getPartitionExpression({ column: "c", partitionType, ...(timeGrain ? { timeGrain } : {}) });

  // A declared DATE is treated exactly like a physical DATE: the bare column for day grain.
  assert.equal(expr("DATE"), "`c`");
  assert.equal(expr("DATE", "DAY"), "`c`");
  assert.equal(expr("DATE", "MONTH"), "DATE_TRUNC(`c`, MONTH)");
  assert.equal(expr("TIMESTAMP"), "DATE(`c`)");
  assert.equal(expr("TIMESTAMP", "HOUR"), "TIMESTAMP_TRUNC(`c`, HOUR)");
  assert.equal(expr("DATETIME"), "DATE(`c`)");
  assert.equal(expr("DATETIME", "MONTH"), "TIMESTAMP_TRUNC(`c`, MONTH)");
  // No type at all keeps the DATE default the foundation scripts always had.
  assert.equal(expr(undefined), "`c`");
  assert.equal(expr(undefined, "year"), "DATE_TRUNC(`c`, YEAR)");
});

test("getPartitionExpression partitions an integer column through RANGE_BUCKET only with a complete range", () => {
  const range = { rangeStart: 1990, rangeEnd: 2100, rangeInterval: 10 };
  const bucket = "RANGE_BUCKET(CAST(`gjahr` AS INT64), GENERATE_ARRAY(1990, 2100, 10))";

  // INFORMATION_SCHEMA reports INT64, the BigQuery API reports INTEGER, settings declare 'integer'.
  for (const dataType of ["INT64", "INTEGER"]) {
    assert.equal(
      sqlHelper.getPartitionExpression({ column: "gjahr", partitionType: "integer", dataType, ...range }),
      bucket
    );
  }
  assert.equal(sqlHelper.getPartitionExpression({ column: "gjahr", partitionType: "integer", ...range }), bucket);
  // The physical type wins over a declared time type, and a time grain plays no role.
  assert.equal(
    sqlHelper.getPartitionExpression({
      column: "gjahr",
      partitionType: "DATE",
      dataType: "INT64",
      timeGrain: "MONTH",
      ...range,
    }),
    bucket
  );
  // A range starting at 0 is complete.
  assert.equal(
    sqlHelper.getPartitionExpression({
      column: "seq",
      partitionType: "integer",
      rangeStart: 0,
      rangeEnd: 100,
      rangeInterval: 10,
    }),
    "RANGE_BUCKET(CAST(`seq` AS INT64), GENERATE_ARRAY(0, 100, 10))"
  );

  // A bare integer column is rejected by BigQuery, so without a complete range nothing is emitted.
  assert.equal(sqlHelper.getPartitionExpression({ column: "gjahr", partitionType: "integer", dataType: "INT64" }), null);
  assert.equal(sqlHelper.getPartitionExpression({ column: "gjahr", partitionType: "integer" }), null);
  for (const missing of ["rangeStart", "rangeEnd", "rangeInterval"]) {
    const partial = { column: "gjahr", partitionType: "integer", dataType: "INT64", ...range };
    delete partial[missing];
    assert.equal(sqlHelper.getPartitionExpression(partial), null, missing);
    assert.equal(sqlHelper.getPartitionExpression({ ...partial, [missing]: null }), null, missing);
  }
});

test("getPartitionExpression returns null without partition details or column", () => {
  assert.equal(sqlHelper.getPartitionExpression(undefined), null);
  assert.equal(sqlHelper.getPartitionExpression(null), null);
  assert.equal(sqlHelper.getPartitionExpression({ partitionType: "DATE" }), null);
});

test("getPartitionExpression throws for a type BigQuery cannot partition on", () => {
  for (const dataType of ["STRING", "NUMERIC", "FLOAT64", "BOOL", "TIME"]) {
    for (const timeGrain of [undefined, "DAY", "MONTH"]) {
      assert.throws(
        () => sqlHelper.getPartitionExpression({ column: "budat", partitionType: "DATE", dataType, timeGrain }),
        new RegExp(`Cannot partition by column 'budat' of type '${dataType}'`)
      );
    }
  }
});

test("getPartitionExpression partitions a declared time by the column's dataType", () => {
  const expr = (dataType, timeGrain) =>
    sqlHelper.getPartitionExpression({ column: "c", partitionType: "time", dataType, timeGrain });

  assert.equal(expr("DATE"), "`c`");
  assert.equal(expr("DATE", "month"), "DATE_TRUNC(`c`, MONTH)");
  assert.equal(expr("TIMESTAMP", "day"), "DATE(`c`)");
  assert.equal(expr("TIMESTAMP", "month"), "TIMESTAMP_TRUNC(`c`, MONTH)");
  assert.equal(expr("DATETIME", "HOUR"), "TIMESTAMP_TRUNC(`c`, HOUR)");

  // 'time' names no column type. Without dataType a DATE column is assumed, and a TIMESTAMP
  // one for the hour grain, which a DATE column does not have.
  for (const partitionType of ["time", "TIME"]) {
    const assumed = timeGrain =>
      sqlHelper.getPartitionExpression({ column: "budat", partitionType, timeGrain });
    assert.equal(assumed(undefined), "`budat`");
    assert.equal(assumed("day"), "`budat`");
    assert.equal(assumed("month"), "DATE_TRUNC(`budat`, MONTH)");
    assert.equal(assumed("YEAR"), "DATE_TRUNC(`budat`, YEAR)");
    assert.equal(assumed("hour"), "TIMESTAMP_TRUNC(`budat`, HOUR)");
  }

  // Unsupported timeGrain or SQL injection payloads are rejected in JS as well.
  for (const badGrain of ["WEEK", "HOUR", "MONTH); DROP TABLE x; --"]) {
    assert.throws(
      () => sqlHelper.getPartitionExpression({ column: "c", partitionType: "time", dataType: "DATE", timeGrain: badGrain }),
      /supported grains are DAY, MONTH, YEAR/
    );
  }
  for (const badGrain of ["WEEK", "MINUTE", "DAY); DROP TABLE x; --"]) {
    assert.throws(
      () => sqlHelper.getPartitionExpression({ column: "c", partitionType: "time", dataType: "TIMESTAMP", timeGrain: badGrain }),
      /supported grains are HOUR, DAY, MONTH, YEAR/
    );
  }

  // Invalid integer range bounds or non-positive intervals are rejected in JS as well.
  for (const badRange of [
    { rangeStart: 100, rangeEnd: 100, rangeInterval: 10 },
    { rangeStart: 200, rangeEnd: 100, rangeInterval: 10 },
    { rangeStart: 0, rangeEnd: 100, rangeInterval: 0 },
    { rangeStart: 0, rangeEnd: 100, rangeInterval: -5 },
  ]) {
    assert.throws(
      () => sqlHelper.getPartitionExpression({ column: "c", partitionType: "integer", ...badRange }),
      /rangeStart < rangeEnd and rangeInterval > 0/
    );
  }
});

test("sap_cdc and sfdc_cdc partition foundation tables with getPartitionExpression", () => {
  require("./include_test_resolver.js");
  const sapCdc = require("../../src/data_modules/cortex/includes/sap_cdc.js");
  const sfdcCdc = require("../../src/data_modules/cortex/includes/sfdc_cdc.js");

  const sapScript = partition =>
    sapCdc.generateIncrementalMergeScript(
      {},
      { keys: ["mandt"], columns: ["mandt", "c"], is_cdc: false, target_ref: "`t`", source_ref: "`s`", partition }
    );
  const sfdcPartitionBy = partition => (sfdcCdc.getPublishConfig({ tableName: "t", partition }).bigquery || {}).partitionBy;

  const range = { rangeStart: 0, rangeEnd: 100, rangeInterval: 10 };
  const partitioned = [
    // The one input the two scripts used to render differently: declared DATE, type unknown.
    { column: "c", partitionType: "DATE" },
    { column: "c", partitionType: "DATE", dataType: "DATE", timeGrain: "month" },
    { column: "c", partitionType: "DATE", dataType: "TIMESTAMP" },
    { column: "c", partitionType: "DATETIME", timeGrain: "HOUR" },
    { column: "c", partitionType: "integer", dataType: "INT64", ...range },
  ];
  for (const partition of partitioned) {
    const expression = sqlHelper.getPartitionExpression(partition);
    assert.ok(expression, JSON.stringify(partition));
    assert.ok(
      sapScript(partition).includes(`CREATE OR REPLACE TABLE \`t\`\nPARTITION BY ${expression}\n`),
      JSON.stringify(partition)
    );
    assert.equal(sfdcPartitionBy(partition), expression, JSON.stringify(partition));
  }

  // No expression: SAP emits no table-level clause (only the key window) and Salesforce no partitionBy.
  const unpartitioned = { column: "c", partitionType: "integer", dataType: "INT64" };
  assert.ok(sapScript(unpartitioned).includes("CREATE OR REPLACE TABLE `t`\n\n"));
  assert.equal(sfdcPartitionBy(unpartitioned), undefined);

  // A type without a partition expression fails compilation instead of producing a script.
  const unpartitionable = { column: "c", partitionType: "DATE", dataType: "STRING" };
  assert.throws(() => sapScript(unpartitionable), /Cannot partition by column 'c' of type 'STRING'/);
  assert.throws(() => sfdcPartitionBy(unpartitionable), /Cannot partition by column 'c' of type 'STRING'/);
});

test("parseValidityFromTimestamp and parseValidityToTimestamp emit ordered BigQuery CASE branches and interpolate fields", () => {
  const fromSql = sqlHelper.parseValidityFromTimestamp("but020.addr_valid_from");
  assert.equal(typeof fromSql, "string");
  assert.match(fromSql, /^CASE\b[\s\S]*\bEND$/);
  assert.match(fromSql, /WHEN but020\.addr_valid_from IS NULL OR TRIM\(CAST\(but020\.addr_valid_from AS STRING\)\) = ''/);
  assert.match(fromSql, /SAFE_CAST\(SAFE_CAST\(TRIM\(CAST\(but020\.addr_valid_from AS STRING\)\) AS NUMERIC\) AS INT64\)/);
  assert.match(fromSql, /SAFE\.PARSE_TIMESTAMP\('%Y-%m-%d %H:%M:%E\*S%Ez'/);
  assert.match(fromSql, /SAFE\.PARSE_TIMESTAMP\('%Y-%m-%dT%H:%M:%E\*S%Ez'/);
  assert.match(fromSql, /SAFE\.PARSE_DATETIME\('%Y-%m-%d %H:%M:%E\*S'/);
  assert.match(fromSql, /SAFE\.PARSE_DATETIME\('%Y-%m-%dT%H:%M:%E\*S'/);
  assert.match(fromSql, /SAFE\.PARSE_DATE\('%Y-%m-%d'/);
  assert.match(fromSql, /BETWEEN 10101 AND 99991231/);
  assert.match(fromSql, /SAFE\.PARSE_DATE\('%Y%m%d', LPAD\(CAST\(SAFE_CAST\(SAFE_CAST\(TRIM\(CAST\(but020\.addr_valid_from AS STRING\)\) AS NUMERIC\) AS INT64\) AS STRING\), 8, '0'\)\)/);
  assert.match(fromSql, /BETWEEN 10101000000 AND 99991231235959/);
  assert.match(fromSql, /LPAD\(CAST\(SAFE_CAST\(SAFE_CAST\(TRIM\(CAST\(but020\.addr_valid_from AS STRING\)\) AS NUMERIC\) AS INT64\) AS STRING\), 14, '0'\)/);
  assert.match(fromSql, /ELSE TIMESTAMP\('1900-01-01 00:00:00\+00'\)/);
  assert.ok(fromSql.indexOf("IS NULL") < fromSql.indexOf("PARSE_TIMESTAMP('%Y-%m-%d %H:%M:%E*S%Ez'"));
  assert.ok(fromSql.indexOf("PARSE_TIMESTAMP('%Y-%m-%d %H:%M:%E*S%Ez'") < fromSql.indexOf("PARSE_DATE('%Y-%m-%d'"));
  assert.ok(fromSql.indexOf("PARSE_DATE('%Y-%m-%d'") < fromSql.indexOf("PARSE_DATE('%Y%m%d'"));
  assert.ok(fromSql.indexOf("PARSE_DATE('%Y%m%d'") < fromSql.indexOf("PARSE_TIMESTAMP('%Y%m%d%H%M%S'"));

  const toSql = sqlHelper.parseValidityToTimestamp("but020.addr_valid_to");
  assert.equal(typeof toSql, "string");
  assert.match(toSql, /^CASE\b[\s\S]*\bEND$/);
  assert.match(toSql, /SAFE_CAST\(SAFE_CAST\(TRIM\(CAST\(but020\.addr_valid_to AS STRING\)\) AS NUMERIC\) AS INT64\) = 99991231235959/);
  assert.match(toSql, /SAFE_CAST\(SAFE_CAST\(TRIM\(CAST\(but020\.addr_valid_to AS STRING\)\) AS NUMERIC\) AS INT64\) = 99991231/);
  assert.match(toSql, /\^9999-12-31/);
  assert.match(toSql, /TIMESTAMP\('9999-12-31 23:59:59\+00'\)/);
  assert.match(toSql, /ELSE CAST\(NULL AS TIMESTAMP\)/);
  assert.ok(toSql.indexOf("99991231235959") < toSql.indexOf("PARSE_TIMESTAMP('%Y-%m-%d %H:%M:%E*S%Ez'"));
  assert.ok(toSql.indexOf("PARSE_TIMESTAMP('%Y-%m-%d %H:%M:%E*S%Ez'") < toSql.indexOf("PARSE_DATE('%Y-%m-%d'"));
  assert.ok(toSql.indexOf("PARSE_DATE('%Y-%m-%d'") < toSql.indexOf("PARSE_DATE('%Y%m%d'"));
  assert.ok(toSql.indexOf("PARSE_DATE('%Y%m%d'") < toSql.indexOf("PARSE_TIMESTAMP('%Y%m%d%H%M%S'"));

  const bankFromSql = sqlHelper.parseValidityFromTimestamp("but0bk.bk_valid_from");
  const bankToSql = sqlHelper.parseValidityToTimestamp("but0bk.bk_valid_to");
  assert.match(bankFromSql, /but0bk\.bk_valid_from/);
  assert.doesNotMatch(bankFromSql, /but020\./);
  assert.match(bankToSql, /but0bk\.bk_valid_to/);
  assert.doesNotMatch(bankToSql, /but020\./);
});

test("buildSentinelCleanupPostOp builds single-sentinel DELETE SQL", () => {
  const sql = sqlHelper.buildSentinelCleanupPostOp(
    "`proj.ds.materials`",
    ["client_mandt", "material_number_matnr"],
    ["language_spras"]
  );
  assert.equal(
    sql,
    [
      "DELETE FROM `proj.ds.materials` AS target_row",
      "WHERE ((target_row.`language_spras` IS NULL) OR (target_row.`language_spras` = ''))",
      "  AND EXISTS (",
      "    SELECT 1",
      "    FROM `proj.ds.materials` AS matched_row",
      "    WHERE matched_row.`client_mandt` = target_row.`client_mandt` AND matched_row.`material_number_matnr` = target_row.`material_number_matnr`",
      "      AND (matched_row.`language_spras` IS NOT NULL)",
      "      AND ((target_row.`language_spras` IS NULL) OR (matched_row.`language_spras` != ''))",
      "  )",
    ].join("\n")
  );
});

test("buildSentinelCleanupPostOp builds multi-sentinel DELETE SQL", () => {
  const sql = sqlHelper.buildSentinelCleanupPostOp(
    "`proj.ds.material_movement_types`",
    ["client_mandt", "movement_type_bwart"],
    [
      "language_spras",
      "special_stock_indicator_sobkz",
      "movement_indicator_kzbew",
      "receipt_indicator_kzzug",
      "consumption_posting_kzvbr",
    ]
  );
  assert.match(
    sql,
    /WHERE \(\(target_row\.`language_spras` IS NULL OR target_row\.`special_stock_indicator_sobkz` IS NULL OR target_row\.`movement_indicator_kzbew` IS NULL OR target_row\.`receipt_indicator_kzzug` IS NULL OR target_row\.`consumption_posting_kzvbr` IS NULL\) OR \(target_row\.`language_spras` = '' AND target_row\.`special_stock_indicator_sobkz` = '' AND target_row\.`movement_indicator_kzbew` = '' AND target_row\.`receipt_indicator_kzzug` = '' AND target_row\.`consumption_posting_kzvbr` = ''\)\)/
  );
  assert.match(
    sql,
    /AND \(matched_row\.`language_spras` IS NOT NULL AND matched_row\.`special_stock_indicator_sobkz` IS NOT NULL AND matched_row\.`movement_indicator_kzbew` IS NOT NULL AND matched_row\.`receipt_indicator_kzzug` IS NOT NULL AND matched_row\.`consumption_posting_kzvbr` IS NOT NULL\)/
  );
  assert.match(
    sql,
    /AND \(\(target_row\.`language_spras` IS NULL OR target_row\.`special_stock_indicator_sobkz` IS NULL OR target_row\.`movement_indicator_kzbew` IS NULL OR target_row\.`receipt_indicator_kzzug` IS NULL OR target_row\.`consumption_posting_kzvbr` IS NULL\) OR \(matched_row\.`language_spras` != '' OR matched_row\.`special_stock_indicator_sobkz` != '' OR matched_row\.`movement_indicator_kzbew` != '' OR matched_row\.`receipt_indicator_kzzug` != '' OR matched_row\.`consumption_posting_kzvbr` != ''\)\)/
  );
});

test("buildSentinelCleanupPostOp builds stub_probe script for cluster and partition options", () => {
  const boundedDefaultSql = sqlHelper.buildSentinelCleanupPostOp(
    "`proj.ds.group_journal_entries`",
    ["rclnt", "rldnr", "ryear", "docnr", "docln"],
    ["langu"],
    {
      clusterBoundColumns: ["ryear", "docnr"],
      partitionDetails: {
        column: "posting_date_budat",
        partitionType: "time",
        dataType: "DATE",
        timeGrain: "MONTH",
      },
      bigqueryConfig: { requirePartitionFilter: true },
    }
  );
  assert.match(boundedDefaultSql, /^BEGIN\n  DECLARE stub_probe DEFAULT \(/);
  assert.match(boundedDefaultSql, /MIN\(target_row\.`ryear`\) AS min_bound_0/);
  assert.match(boundedDefaultSql, /MAX\(target_row\.`docnr`\) AS max_bound_1/);
  assert.match(
    boundedDefaultSql,
    /ARRAY_AGG\(DISTINCT target_row\.`posting_date_budat` IGNORE NULLS\) AS stub_parts/
  );
  assert.match(
    boundedDefaultSql,
    /AND \(\(stub_probe\.has_null_part AND target_row\.`posting_date_budat` IS NULL\) OR target_row\.`posting_date_budat` IN UNNEST\(stub_probe\.stub_parts\)\)/
  );
  assert.match(
    boundedDefaultSql,
    /matched_row\.`ryear` BETWEEN stub_probe\.min_bound_0 AND stub_probe\.max_bound_0/
  );
  assert.match(
    boundedDefaultSql,
    /AND \(matched_row\.`posting_date_budat` IS NOT NULL OR matched_row\.`posting_date_budat` IS NULL\)/
  );
  assert.doesNotMatch(
    boundedDefaultSql,
    /matched_row\.`posting_date_budat` = target_row\.`posting_date_budat`/
  );

  // Explicit bigqueryConfig.clusterBy + bigqueryConfig.partitionBy overrides
  const rawBqPartitionSql = sqlHelper.buildSentinelCleanupPostOp(
    "`proj.ds.group_journal_entries`",
    ["rclnt", "ryear", "docnr"],
    ["langu"],
    {
      clusterBoundColumns: ["ryear", "docnr"],
      bigqueryConfig: {
        partitionBy: "DATE(`posting_date_budat`)",
        clusterBy: ["langu", "rclnt", "non_parent_col"],
        requirePartitionFilter: true,
      },
    }
  );
  assert.match(rawBqPartitionSql, /MIN\(target_row\.`rclnt`\) AS min_bound_0/);
  assert.doesNotMatch(rawBqPartitionSql, /min_bound_1/);
  assert.match(
    rawBqPartitionSql,
    /target_row\.`posting_date_budat` IN UNNEST\(stub_probe\.stub_parts\)/
  );

  // partitionDetails takes precedence over bigqueryConfig.partitionBy (matching publish_config.js)
  const precedenceAndLookupSql = sqlHelper.buildSentinelCleanupPostOp(
    "`proj.ds.group_journal_entries`",
    ["rclnt", "ryear", "docnr"],
    ["langu"],
    {
      childLookup: {
        tableSql: "`proj.raw.tf201`",
        keyPairs: [
          ["rclnt", "mandt"],
          ["rvers", "rvers"],
        ],
        nonEmptyColumns: ["langu"],
      },
      partitionDetails: {
        column: "posting_date_budat",
        partitionType: "time",
        dataType: "DATE",
        timeGrain: "MONTH",
      },
      bigqueryConfig: {
        partitionBy: "DATE(`bq_loaded_at`)",
        requirePartitionFilter: true,
      },
    }
  );
  assert.match(
    precedenceAndLookupSql,
    /target_row\.`posting_date_budat` IN UNNEST\(stub_probe\.stub_parts\)/
  );
  assert.doesNotMatch(precedenceAndLookupSql, /`bq_loaded_at`/);
  assert.match(
    precedenceAndLookupSql,
    /EXISTS \(SELECT 1 FROM `proj\.raw\.tf201` AS child_row WHERE child_row\.`mandt` = target_row\.`rclnt` AND child_row\.`rvers` = target_row\.`rvers` AND \(\(child_row\.`langu` IS NOT NULL AND child_row\.`langu` != ''\)\)\)/
  );

  // Raw bigqueryConfig.partitionBy pseudo-column when partitionDetails is absent
  const pseudoPartitionSql = sqlHelper.buildSentinelCleanupPostOp(
    "`proj.ds.group_journal_entries`",
    ["rclnt", "docnr"],
    ["langu"],
    {
      bigqueryConfig: { partitionBy: "_PARTITIONTIME", requirePartitionFilter: true },
    }
  );
  assert.match(pseudoPartitionSql, /target_row\._PARTITIONTIME IN UNNEST\(stub_probe\.stub_parts\)/);
  assert.match(
    pseudoPartitionSql,
    /matched_row\._PARTITIONTIME IS NOT NULL OR matched_row\._PARTITIONTIME IS NULL/
  );
});

test("buildHierarchySentinelCleanupPostOp builds multi-level hierarchy cleanup SQL", () => {
  const sql = sqlHelper.buildHierarchySentinelCleanupPostOp(
    "`proj.ds.flattened_product_hierarchies`",
    ["client_mandt", "language_key_spras", "product_hierarchy_l1_prodh1"],
    [
      "product_hierarchy_l2_prodh2",
      "product_hierarchy_l3_prodh3",
      "product_hierarchy_l4_prodh4",
    ]
  );
  assert.match(sql, /^DELETE FROM `proj\.ds\.flattened_product_hierarchies` AS target_row/);
  assert.match(
    sql,
    /WHERE \(\(target_row\.`product_hierarchy_l2_prodh2` IS NULL OR target_row\.`product_hierarchy_l3_prodh3` IS NULL OR target_row\.`product_hierarchy_l4_prodh4` IS NULL\) OR \(target_row\.`product_hierarchy_l2_prodh2` = '' OR target_row\.`product_hierarchy_l3_prodh3` = '' OR target_row\.`product_hierarchy_l4_prodh4` = ''\)\)/
  );
  assert.match(
    sql,
    /WHERE deeper_row\.`client_mandt` = target_row\.`client_mandt` AND deeper_row\.`language_key_spras` = target_row\.`language_key_spras` AND deeper_row\.`product_hierarchy_l1_prodh1` = target_row\.`product_hierarchy_l1_prodh1`/
  );
  assert.match(
    sql,
    /AND \(deeper_row\.`product_hierarchy_l2_prodh2` IS NOT NULL AND deeper_row\.`product_hierarchy_l3_prodh3` IS NOT NULL AND deeper_row\.`product_hierarchy_l4_prodh4` IS NOT NULL\)/
  );
  assert.match(
    sql,
    /\(target_row\.`product_hierarchy_l2_prodh2` = '' AND deeper_row\.`product_hierarchy_l2_prodh2` != ''\)/
  );
  assert.match(
    sql,
    /\(target_row\.`product_hierarchy_l2_prodh2` != '' AND deeper_row\.`product_hierarchy_l2_prodh2` = target_row\.`product_hierarchy_l2_prodh2` AND target_row\.`product_hierarchy_l3_prodh3` = '' AND deeper_row\.`product_hierarchy_l3_prodh3` != ''\)/
  );
  assert.match(
    sql,
    /\(target_row\.`product_hierarchy_l2_prodh2` != '' AND deeper_row\.`product_hierarchy_l2_prodh2` = target_row\.`product_hierarchy_l2_prodh2` AND target_row\.`product_hierarchy_l3_prodh3` != '' AND deeper_row\.`product_hierarchy_l3_prodh3` = target_row\.`product_hierarchy_l3_prodh3` AND target_row\.`product_hierarchy_l4_prodh4` = '' AND deeper_row\.`product_hierarchy_l4_prodh4` != ''\)/
  );
});

test("buildSentinelCleanupPostOp and buildHierarchySentinelCleanupPostOp reject invalid inputs", () => {
  assert.throws(() => sqlHelper.buildSentinelCleanupPostOp("", ["a"], ["b"]), Error);
  assert.throws(() => sqlHelper.buildSentinelCleanupPostOp("   ", ["a"], ["b"]), Error);
  assert.throws(() => sqlHelper.buildSentinelCleanupPostOp("`t`", [], ["b"]), Error);
  assert.throws(() => sqlHelper.buildSentinelCleanupPostOp("`t`", ["a"], []), Error);
  assert.throws(() => sqlHelper.buildSentinelCleanupPostOp("`t`", ["a-b"], ["c"]), Error);
  assert.throws(() => sqlHelper.buildSentinelCleanupPostOp("`t`", ["a"], ["1col"]), Error);
  assert.throws(() => sqlHelper.buildSentinelCleanupPostOp("`t`", ["a"], ["c;DROP"]), Error);
  assert.throws(
    () => sqlHelper.buildSentinelCleanupPostOp("`t`", ["a"], ["b"], { badOption: true }),
    Error
  );
  assert.throws(
    () => sqlHelper.buildSentinelCleanupPostOp("`t`", ["a"], ["b"], []),
    Error
  );
  assert.throws(
    () =>
      sqlHelper.buildSentinelCleanupPostOp("`t`", ["a"], ["b"], {
        clusterBoundColumns: ["not_in_parent"],
      }),
    Error
  );
  assert.throws(
    () =>
      sqlHelper.buildSentinelCleanupPostOp("`t`", ["a"], ["b"], {
        bigqueryConfig: { requirePartitionFilter: "yes" },
      }),
    Error
  );
  assert.throws(
    () =>
      sqlHelper.buildSentinelCleanupPostOp("`t`", ["a"], ["b"], {
        bigqueryConfig: { partitionBy: "123_bad_expr()" },
      }),
    Error
  );
  assert.throws(
    () =>
      sqlHelper.buildSentinelCleanupPostOp("`t`", ["a"], ["b"], {
        childLookup: { tableSql: "`c`", keyPairs: [["a"]], nonEmptyColumns: ["x"] },
      }),
    Error
  );

  assert.throws(() => sqlHelper.buildHierarchySentinelCleanupPostOp("", ["a"], ["l2"]), Error);
  assert.throws(() => sqlHelper.buildHierarchySentinelCleanupPostOp("`t`", [], ["l2"]), Error);
  assert.throws(() => sqlHelper.buildHierarchySentinelCleanupPostOp("`t`", ["a"], []), Error);
  assert.throws(
    () => sqlHelper.buildHierarchySentinelCleanupPostOp("`t`", ["a"], ["l2`bad"]),
    Error
  );
});

test("extractPartitionFilterColumn handles nested BigQuery wrappers and rejects non-column expressions", () => {
  assert.equal(
    sqlHelper.extractPartitionFilterColumn({ partitionBy: "posting_date" }, null),
    "`posting_date`"
  );
  assert.equal(
    sqlHelper.extractPartitionFilterColumn({ partitionBy: "`posting_date`" }, null),
    "`posting_date`"
  );
  assert.equal(
    sqlHelper.extractPartitionFilterColumn({ partitionBy: "_partitiondate" }, null),
    "_PARTITIONDATE"
  );
  assert.equal(
    sqlHelper.extractPartitionFilterColumn({ partitionBy: "DATE(_PARTITIONTIME)" }, null),
    "_PARTITIONTIME"
  );
  assert.equal(
    sqlHelper.extractPartitionFilterColumn({ partitionBy: "DATE_TRUNC(DATE(ts), MONTH)" }, null),
    "`ts`"
  );
  assert.equal(
    sqlHelper.extractPartitionFilterColumn({ partitionBy: "DATE(TIMESTAMP_SECONDS(ts))" }, null),
    "`ts`"
  );
  assert.equal(
    sqlHelper.extractPartitionFilterColumn(
      { partitionBy: "TIMESTAMP_TRUNC(CAST(`event_ts` AS TIMESTAMP), DAY)" },
      null
    ),
    "`event_ts`"
  );
  assert.equal(
    sqlHelper.extractPartitionFilterColumn(
      { partitionBy: "RANGE_BUCKET(CAST(`customer_id` AS INT64), GENERATE_ARRAY(0, 1000, 100))" },
      null
    ),
    "`customer_id`"
  );
  assert.equal(
    sqlHelper.extractPartitionFilterColumn({ partitionBy: "DATE(ts, 'UTC')" }, null),
    "`ts`"
  );
  assert.equal(
    sqlHelper.extractPartitionFilterColumn({ partitionBy: "DATE((ts))" }, null),
    "`ts`"
  );
  assert.equal(
    sqlHelper.extractPartitionFilterColumn(null, { column: "budat", partitionType: "DATE" }),
    "`budat`"
  );
  assert.equal(
    sqlHelper.extractPartitionFilterColumn(null, { partitionType: "ingestion_time" }),
    "_PARTITIONTIME"
  );

  for (const badExpr of [
    "DATE(CURRENT_TIMESTAMP())",
    "DATE(NULL)",
    "COALESCE(a, b)",
    "DATE(a + b)",
    "DATE(ts) + 1",
    "123_bad_expr()",
    "DATE(123)",
  ]) {
    assert.equal(
      sqlHelper.extractPartitionFilterColumn({ partitionBy: badExpr }, null),
      "",
      badExpr
    );
  }
});

test("hasRequirePartitionFilter, buildAllPartitionsWherePredicate, and buildDataformAllPartitionsUpdateFilter enforce strict boolean and fail fast", () => {
  assert.equal(sqlHelper.hasRequirePartitionFilter({ requirePartitionFilter: true }, null), true);
  assert.equal(sqlHelper.hasRequirePartitionFilter({ requirePartitionFilter: false }, null), false);
  assert.equal(sqlHelper.hasRequirePartitionFilter({ requirePartitionFilter: "true" }, null), false);
  assert.equal(sqlHelper.hasRequirePartitionFilter(null, { requirePartitionFilter: true }), true);
  assert.equal(sqlHelper.hasRequirePartitionFilter(null, { require_partition_filter: true }), true);
  assert.equal(sqlHelper.hasRequirePartitionFilter(null, { requirePartitionFilter: "yes" }), false);

  assert.equal(
    sqlHelper.buildAllPartitionsWherePredicate(
      { partitionBy: "DATE_TRUNC(DATE(posting_date), MONTH)", requirePartitionFilter: true },
      null
    ),
    "(`posting_date` IS NOT NULL OR `posting_date` IS NULL)"
  );
  assert.equal(
    sqlHelper.buildAllPartitionsWherePredicate(
      { partitionBy: "DATE(event_ts)", requirePartitionFilter: true },
      null,
      "T"
    ),
    "(T.`event_ts` IS NOT NULL OR T.`event_ts` IS NULL)"
  );
  assert.equal(
    sqlHelper.buildAllPartitionsWherePredicate(
      { partitionBy: "_PARTITIONTIME", requirePartitionFilter: true },
      null,
      "T"
    ),
    "(T._PARTITIONTIME IS NOT NULL OR T._PARTITIONTIME IS NULL)"
  );
  assert.equal(
    sqlHelper.buildAllPartitionsWherePredicate(
      { partitionBy: "_PARTITIONDATE", requirePartitionFilter: true },
      null,
      ""
    ),
    "(_PARTITIONDATE IS NOT NULL OR _PARTITIONDATE IS NULL)"
  );
  assert.equal(
    sqlHelper.buildDataformAllPartitionsUpdateFilter(
      { partitionBy: "DATE(TIMESTAMP_SECONDS(event_ts))", requirePartitionFilter: true },
      null
    ),
    "`event_ts` IS NOT DISTINCT FROM T.`event_ts` AND (T.`event_ts` IS NOT NULL OR T.`event_ts` IS NULL)"
  );
  assert.equal(
    sqlHelper.buildDataformAllPartitionsUpdateFilter(
      { partitionBy: "_PARTITIONTIME", requirePartitionFilter: true },
      null
    ),
    "_PARTITIONTIME IS NOT DISTINCT FROM T._PARTITIONTIME AND (T._PARTITIONTIME IS NOT NULL OR T._PARTITIONTIME IS NULL)"
  );

  assert.throws(
    () =>
      sqlHelper.buildAllPartitionsWherePredicate(
        { partitionBy: "DATE(CURRENT_TIMESTAMP())", requirePartitionFilter: true },
        null
      ),
    /requirePartitionFilter is enabled, but no partition column could be resolved/
  );
  assert.throws(
    () =>
      sqlHelper.buildDataformAllPartitionsUpdateFilter(
        { partitionBy: "DATE(CURRENT_TIMESTAMP())", requirePartitionFilter: true },
        null
      ),
    /requirePartitionFilter is enabled, but no partition column could be resolved/
  );
});

test("parseWatermarkOverride validates strict ISO-8601 format, calendar dates, epoch, and future bounds", () => {
  const fixedNow = Date.parse("2026-06-01T12:00:00Z");

  assert.equal(
    sqlHelper.parseWatermarkOverride("test", "wm", "  2025-01-01T00:00:00Z  ", fixedNow),
    "2025-01-01T00:00:00Z"
  );
  assert.equal(
    sqlHelper.parseWatermarkOverride("test", "wm", "2025-01-01T00:00:00z", fixedNow),
    "2025-01-01T00:00:00Z"
  );
  assert.equal(
    sqlHelper.parseWatermarkOverride("test", "wm", "2025-01-01 00:00:00+00", fixedNow),
    "2025-01-01 00:00:00+00"
  );
  assert.equal(
    sqlHelper.parseWatermarkOverride("test", "wm", "2024-02-29T23:59:59.123456-05:30", fixedNow),
    "2024-02-29T23:59:59.123456-05:30"
  );
  assert.equal(
    sqlHelper.parseWatermarkOverride("test", "wm", "1900-01-01T00:00:00.000001Z", fixedNow),
    "1900-01-01T00:00:00.000001Z"
  );

  for (const bad of [
    "",
    "  ",
    null,
    123,
    "2025-01-01",
    "2025-01-01T00:00:00",
    "2025-01-01 00:00:00 Europe/Berlin",
    "2025-01-01T00:00:00+0200",
    "2025-01-01T00:00:00.1234567Z",
    "2025-01-01') OR 1=1 --",
    "2025-02-29T00:00:00Z",
    "2025-02-30T00:00:00Z",
    "2025-01-01T00:00:00+14:01",
  ]) {
    assert.throws(
      () => sqlHelper.parseWatermarkOverride("test", "wm", bad, fixedNow),
      Error,
      String(bad)
    );
  }

  for (const epochBad of [
    "1900-01-01T00:00:00Z",
    "1900-01-01T01:00:00+02:00",
    "1899-12-31T23:59:59Z",
  ]) {
    assert.throws(
      () => sqlHelper.parseWatermarkOverride("test", "wm", epochBad, fixedNow),
      /--full-refresh.*cortex_full_refresh/,
      epochBad
    );
  }

  for (const futureBad of ["2026-06-01T12:00:00.001Z", "2099-01-01T00:00:00Z"]) {
    assert.throws(
      () => sqlHelper.parseWatermarkOverride("test", "wm", futureBad, fixedNow),
      /must not be in the future/,
      futureBad
    );
  }
});

test("parseLookbackMinutes enforces 0..5259600 and isPartitionFilterDisabled validates runtime replay vars", () => {
  assert.equal(sqlHelper.MAX_LOOKBACK_MINUTES, 5259600);
  assert.equal(sqlHelper.parseLookbackMinutes("test", "lb", 0), "0");
  assert.equal(sqlHelper.parseLookbackMinutes("test", "lb", 600000), "600000");
  assert.equal(sqlHelper.parseLookbackMinutes("test", "lb", 5259600), "5259600");
  assert.equal(sqlHelper.parseLookbackMinutes("test", "lb", "5259600"), "5259600");

  for (const bad of [
    "",
    "  ",
    null,
    true,
    -1,
    1.5,
    NaN,
    Infinity,
    5259601,
    "5259601",
    "99999999999999999999999999",
  ]) {
    assert.throws(
      () => sqlHelper.parseLookbackMinutes("test", "lb", bad),
      /must be an integer between 0 and 5259600/
    );
  }

  const hadDataform = Object.prototype.hasOwnProperty.call(global, "dataform");
  const prevDataform = global.dataform;
  try {
    delete global.dataform;
    assert.equal(sqlHelper.isPartitionFilterDisabled(), false);

    global.dataform = { projectConfig: { vars: { cortex_lookback_minutes: "0" } } };
    assert.equal(sqlHelper.isPartitionFilterDisabled(), false);

    global.dataform = { projectConfig: { vars: { cortex_lookback_minutes: "60" } } };
    assert.equal(sqlHelper.isPartitionFilterDisabled(), true);

    global.dataform = {
      projectConfig: {
        vars: { cortex_lookback_minutes: "60", cortex_partition_filter_mode: "force_enabled" },
      },
    };
    assert.equal(sqlHelper.isPartitionFilterDisabled(), false);

    global.dataform = { projectConfig: { vars: { cortex_lookback_minutes: "-1" } } };
    assert.throws(
      () => sqlHelper.isPartitionFilterDisabled(),
      /must be an integer between 0 and 5259600/
    );

    global.dataform = { projectConfig: { vars: { cortex_lookback_minutes: "5259601" } } };
    assert.throws(
      () => sqlHelper.isPartitionFilterDisabled(),
      /must be an integer between 0 and 5259600/
    );

    global.dataform = {
      projectConfig: { vars: { cortex_watermark_override: "2025-01-01T00:00:00Z" } },
    };
    assert.equal(sqlHelper.isPartitionFilterDisabled(), true);

    for (const emptyWm of [null, "", "   "]) {
      global.dataform = { projectConfig: { vars: { cortex_watermark_override: emptyWm } } };
      assert.equal(sqlHelper.isPartitionFilterDisabled(), false);
    }

    for (const badWm of [
      "not-a-timestamp",
      "2025-01-01",
      "1900-01-01T00:00:00Z",
      "2099-01-01T00:00:00Z",
      123,
    ]) {
      global.dataform = { projectConfig: { vars: { cortex_watermark_override: badWm } } };
      assert.throws(
        () => sqlHelper.isPartitionFilterDisabled(),
        /sql_helper\.isPartitionFilterDisabled: 'vars\.cortex_watermark_override'/,
        String(badWm)
      );
    }
  } finally {
    if (hadDataform) {
      global.dataform = prevDataform;
    } else {
      delete global.dataform;
    }
  }
});

test("attachIncrementalContext and getIncrementalContext freeze read-only metadata across prototypes", () => {
  const base = {};
  sqlHelper.attachIncrementalContext(base, {
    selfPartitionFilter: "(`dt` IS NOT NULL OR `dt` IS NULL)",
    tableLookbackMinutes: 1440,
  });
  assert.deepEqual(Object.keys(base), [], "attached context must be non-enumerable");
  const child = Object.create(base);
  const meta = sqlHelper.getIncrementalContext(child);
  assert.equal(meta.selfPartitionFilter, "(`dt` IS NOT NULL OR `dt` IS NULL)");
  assert.equal(meta.tableLookbackMinutes, 1440);
  assert.equal(Object.isFrozen(meta), true);
  assert.equal(sqlHelper.getIncrementalContext({}), null);
  assert.equal(sqlHelper.getIncrementalContext(null), null);
});

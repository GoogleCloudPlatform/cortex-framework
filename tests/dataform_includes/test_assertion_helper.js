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

require("./include_test_resolver.js");

const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");

const assertionHelper = require("../../src/dataform_includes/assertion_helper.js");

// Renders a ref the way Dataform would, for both (name) and (schema, name) calls.
const renderRef = (...args) => `\`${["mock_project", ...args].join(".")}\``;

test("getPartitionPruningFilter returns empty string when table is unpartitioned", () => {
  assert.equal(assertionHelper.getPartitionPruningFilter({}), "");
  assert.equal(assertionHelper.getPartitionPruningFilter(null), "");
});

test("getPartitionPruningFilter generates DATE_SUB for DATE partitions", () => {
  const tableConfig = {
    partitionDetails: {
      column: "record_date",
      partitionType: "DATE",
    },
  };
  const filter = assertionHelper.getPartitionPruningFilter(tableConfig, 7);
  assert.equal(filter, "AND `record_date` >= DATE_SUB(CURRENT_DATE(), INTERVAL 7 DAY)");
});

test("getPartitionPruningFilter generates TIMESTAMP_SUB for TIMESTAMP partitions", () => {
  const tableConfig = {
    partitionDetails: {
      column: "updated_at",
      partitionType: "TIMESTAMP",
    },
  };
  const filter = assertionHelper.getPartitionPruningFilter(tableConfig, 3);
  assert.equal(filter, "AND `updated_at` >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 3 DAY)");
});

test("getPartitionPruningFilter auto-infers TIMESTAMP for recordstamp and systemmodstamp", () => {
  const tableConfigSap = {
    partitionDetails: { column: "recordstamp" },
  };
  const filterSap = assertionHelper.getPartitionPruningFilter(tableConfigSap, 2);
  assert.equal(filterSap, "AND `recordstamp` >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 2 DAY)");

  const tableConfigSfdc = {
    partitionDetails: { column: "SystemModstamp" },
  };
  const filterSfdc = assertionHelper.getPartitionPruningFilter(tableConfigSfdc, 1);
  assert.equal(filterSfdc, "AND `SystemModstamp` >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 1 DAY)");
});

test("getPartitionPruningFilter generates DATETIME_SUB for DATETIME partitions", () => {
  // BigQuery does not coerce between DATETIME and TIMESTAMP, so comparing a DATETIME
  // column against TIMESTAMP_SUB(CURRENT_TIMESTAMP(), ...) is a type error.
  const tableConfig = {
    partitionDetails: {
      column: "posting_datetime",
      partitionType: "DATETIME",
    },
  };
  const filter = assertionHelper.getPartitionPruningFilter(tableConfig, 5);
  assert.equal(
    filter,
    "AND `posting_datetime` >= DATETIME_SUB(CURRENT_DATETIME(), INTERVAL 5 DAY)"
  );
});

test("getPartitionPruningFilter does not let the name heuristic override a declared type", () => {
  // 'recordstamp' is in KNOWN_TIMESTAMP_COLS, but the config says DATETIME. Honouring the
  // heuristic here would emit a TIMESTAMP boundary against a DATETIME column.
  const declaredDatetime = {
    partitionDetails: { column: "recordstamp", partitionType: "DATETIME" },
  };
  assert.equal(
    assertionHelper.getPartitionPruningFilter(declaredDatetime, 4),
    "AND `recordstamp` >= DATETIME_SUB(CURRENT_DATETIME(), INTERVAL 4 DAY)"
  );

  const declaredDate = {
    partitionDetails: { column: "recordstamp", partitionType: "DATE" },
  };
  assert.equal(
    assertionHelper.getPartitionPruningFilter(declaredDate, 4),
    "AND `recordstamp` >= DATE_SUB(CURRENT_DATE(), INTERVAL 4 DAY)"
  );
});

test("getPartitionPruningFilter prefers the resolved column dataType over partitionType", () => {
  // SAP foundations declare partitionType "time", which describes the partitioning bucket
  // rather than the column type. When dataType is explicitly provided alongside partitionType,
  // dataType wins over partitionType.
  const sapTimestamp = {
    partitionDetails: { column: "recordstamp", partitionType: "time", dataType: "TIMESTAMP" },
  };
  assert.equal(
    assertionHelper.getPartitionPruningFilter(sapTimestamp, 3),
    "AND `recordstamp` >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 3 DAY)"
  );

  const sapDatetime = {
    partitionDetails: { column: "erdat", partitionType: "time", dataType: "DATETIME" },
  };
  assert.equal(
    assertionHelper.getPartitionPruningFilter(sapDatetime, 3),
    "AND `erdat` >= DATETIME_SUB(CURRENT_DATETIME(), INTERVAL 3 DAY)"
  );

  const explicitOverride = {
    partitionDetails: { column: "erdat", partitionType: "DATE", dataType: "TIMESTAMP" },
  };
  assert.equal(
    assertionHelper.getPartitionPruningFilter(explicitOverride, 3),
    "AND `erdat` >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 3 DAY)"
  );

  // The SFDC builder overwrites partitionType with the resolved type, so that path is
  // unaffected by the preference order.
  const sfdc = {
    partitionDetails: { column: "systemmodstamp", partitionType: "TIMESTAMP" },
  };
  assert.equal(
    assertionHelper.getPartitionPruningFilter(sfdc, 3),
    "AND `systemmodstamp` >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 3 DAY)"
  );
});

test("getPartitionPruningFilter falls back to KNOWN_TIMESTAMP_COLS when partitionType is generic 'time' and data_type is unset", () => {
  // When running offline or without metadata inspection, SAP foundation tables carry
  // partitionType: "time" without a resolved data_type. The generic "time" bucket must
  // not prevent the KNOWN_TIMESTAMP_COLS heuristic from identifying TIMESTAMP columns.
  const sapOfflineTimestamp = {
    partitionDetails: { column: "recordstamp", partitionType: "time" },
  };
  assert.equal(
    assertionHelper.getPartitionPruningFilter(sapOfflineTimestamp, 3),
    "AND `recordstamp` >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 3 DAY)"
  );

  // An unrecognized column under the generic "time" bucket defaults to DATE.
  const sapOfflineGeneric = {
    partitionDetails: { column: "unknown_time_col", partitionType: "time" },
  };
  assert.equal(
    assertionHelper.getPartitionPruningFilter(sapOfflineGeneric, 3),
    "AND `unknown_time_col` >= DATE_SUB(CURRENT_DATE(), INTERVAL 3 DAY)"
  );
});

test("getPartitionPruningFilter emits no filter for INTEGER range partitions", () => {
  // An integer range partition has no temporal boundary, and 'gjahr' must not be compared
  // against CURRENT_DATE().
  const structured = {
    partitionDetails: { column: "gjahr", partitionType: "integer" },
  };
  assert.equal(assertionHelper.getPartitionPruningFilter(structured, 3), "");
});

test("getPartitionPruningFilter ignores bigquery.partitionBy", () => {
  // Every builder that produces a tableConfig emits structured partitionDetails, so the
  // partitionBy expression is never the source of truth. Re-deriving a column and a type
  // from generated SQL is lossy, and a half-complete parser silently disables pruning for
  // whichever expression shapes it fails to recognise.
  const expressionOnly = {
    bigquery: { partitionBy: "DATE_TRUNC(erdat, MONTH)" },
  };
  assert.equal(assertionHelper.getPartitionPruningFilter(expressionOnly, 3), "");
});

test("getPartitionPruningFilter handles tableAlias prefix", () => {
  const tableConfig = {
    partitionDetails: {
      column: "post_date",
      partitionType: "DATE",
    },
  };
  const filter = assertionHelper.getPartitionPruningFilter(tableConfig, 4, "child");
  assert.equal(filter, "AND child.`post_date` >= DATE_SUB(CURRENT_DATE(), INTERVAL 4 DAY)");
});

test("buildStandardAssertionQuery generates non_null query with partition pruning", () => {
  const tableConfig = {
    tableName: "sales_orders",
    partitionDetails: { column: "order_date", partitionType: "DATE" },
  };
  const mockCtx = {
    ref: (...parts) => `\`project.${parts.join(".")}\``,
  };

  const querySingle = assertionHelper.buildStandardAssertionQuery(
    { ruleType: "non_null", columns: ["customer_id"], lookbackDays: 2, prunePartition: true },
    tableConfig,
    mockCtx,
    "dataset"
  );
  assert.match(querySingle, /SELECT\s+\*\s+FROM\s+`project\.dataset\.sales_orders`/);
  assert.match(querySingle, /`customer_id` IS NULL/);
  assert.match(querySingle, /AND `order_date` >= DATE_SUB\(CURRENT_DATE\(\), INTERVAL 2 DAY\)/);

  const queryMultiple = assertionHelper.buildStandardAssertionQuery(
    { ruleType: "non_null", columns: ["mandt", "vbeln"] },
    tableConfig,
    mockCtx,
    "dataset"
  );
  assert.match(queryMultiple, /`mandt` IS NULL OR `vbeln` IS NULL/);
});

test("buildStandardAssertionQuery generates unique_key query with group by indices", () => {
  const tableConfig = {
    tableName: "customers",
  };
  const mockCtx = {
    ref: (...parts) => `\`project.${parts.join(".")}\``,
  };

  const query = assertionHelper.buildStandardAssertionQuery(
    { ruleType: "unique_key", columns: ["client_mandt", "customer_id"] },
    tableConfig,
    mockCtx,
    "dataset"
  );
  assert.match(query, /SELECT\s+`client_mandt`, `customer_id`,\s+COUNT\(1\) AS row_count/);
  assert.match(query, /GROUP BY\s+1, 2/);
  assert.match(query, /HAVING\s+row_count > 1/);
});

test("buildStandardAssertionQuery generates range query for bounds", () => {
  const tableConfig = { tableName: "orders" };
  const mockCtx = { ref: (...parts) => `\`${parts.join(".")}\`` };

  const queryBoth = assertionHelper.buildStandardAssertionQuery(
    { ruleType: "range", columns: ["amount"], minValue: 0, maxValue: 1000 },
    tableConfig,
    mockCtx,
    "dataset"
  );
  assert.match(queryBoth, /`amount` IS NOT NULL\s+AND \(`amount` < 0 OR `amount` > 1000\)/);

  const queryMinOnly = assertionHelper.buildStandardAssertionQuery(
    { ruleType: "range", columns: ["amount"], minValue: 10 },
    tableConfig,
    mockCtx,
    "dataset"
  );
  assert.match(queryMinOnly, /`amount` IS NOT NULL\s+AND \(`amount` < 10\)/);
});

test("buildStandardAssertionQuery generates foreign_key join query", () => {
  const tableConfig = { tableName: "order_items" };
  const mockCtx = {
    ref: (...args) => args.length === 1 ? `\`${args[0]}\`` : `\`${args.join(".")}\``,
  };

  const query = assertionHelper.buildStandardAssertionQuery(
    { ruleType: "foreign_key", columns: ["order_id"], parentTable: "orders", parentColumns: ["id"] },
    tableConfig,
    mockCtx,
    "dataset"
  );
  assert.match(query, /FROM\s+`dataset\.order_items` AS child/);
  assert.match(query, /LEFT JOIN\s+`orders` AS parent/);
  assert.match(query, /ON\s+child\.`order_id` = parent\.`id`/);
  assert.match(query, /WHERE\s+child\.`order_id` IS NOT NULL\s+AND parent\.`id` IS NULL/);
});

test("buildStandardAssertionQuery generates accepted_values query", () => {
  const tableConfig = { tableName: "accounts" };
  const mockCtx = { ref: (...parts) => `\`${parts.join(".")}\`` };

  const query = assertionHelper.buildStandardAssertionQuery(
    { ruleType: "accepted_values", columns: ["status"], allowedValues: ["ACTIVE", "PENDING"] },
    tableConfig,
    mockCtx,
    "dataset"
  );
  assert.match(query, /`status` IS NOT NULL\s+AND `status` NOT IN \('ACTIVE', 'PENDING'\)/);
});

test("buildStandardAssertionQuery joins composite foreign keys positionally", () => {
  // SAP tables are client-dependent, so the real relationship is (mandt, vbeln).
  const tableConfig = { tableName: "lips" };
  const mockCtx = {
    ref: (...args) => args.length === 1 ? `\`${args[0]}\`` : `\`${args.join(".")}\``,
  };

  const query = assertionHelper.buildStandardAssertionQuery(
    { ruleType: "foreign_key", columns: ["mandt", "vbeln"], parentTable: "likp" },
    tableConfig,
    mockCtx,
    "dataset"
  );
  assert.match(query, /ON\s+child\.`mandt` = parent\.`mandt`\s+AND child\.`vbeln` = parent\.`vbeln`/);
  // Every component must be populated before the row counts as carrying a reference.
  assert.match(query, /WHERE\s+child\.`mandt` IS NOT NULL\s+AND child\.`vbeln` IS NOT NULL/);
  // One parent probe is enough: an unmatched LEFT JOIN nulls every parent column.
  assert.match(query, /AND parent\.`mandt` IS NULL/);
  assert.match(query, /SELECT\s+child\.`mandt`,\s+child\.`vbeln`/);
});

test("buildStandardAssertionQuery maps composite parent columns by position", () => {
  const tableConfig = { tableName: "lips" };
  const mockCtx = { ref: (...args) => `\`${args.join(".")}\`` };

  const query = assertionHelper.buildStandardAssertionQuery(
    {
      ruleType: "foreign_key",
      columns: ["mandt", "delivery_id"],
      parentTable: "likp",
      parentColumns: ["mandt", "vbeln"],
    },
    tableConfig,
    mockCtx,
    "dataset"
  );
  assert.match(query, /child\.`delivery_id` = parent\.`vbeln`/);
});

test("buildStandardAssertionQuery spreads a dotted parentTable into ref()", () => {
  const tableConfig = { tableName: "lips" };
  const refCalls = [];
  const mockCtx = {
    ref: (...args) => {
      refCalls.push(args);
      return `\`${args.join(".")}\``;
    },
  };

  assertionHelper.buildStandardAssertionQuery(
    { ruleType: "foreign_key", columns: ["vbeln"], parentTable: "my_schema.likp" },
    tableConfig,
    mockCtx,
    "dataset"
  );
  // The child ref is resolved last, inside the template literal, so search rather than
  // assuming a position.
  assert.ok(
    refCalls.some(args => args.length === 2 && args[0] === "my_schema" && args[1] === "likp"),
    `expected a ref("my_schema", "likp") call, got ${JSON.stringify(refCalls)}`
  );
});

test("buildStandardAssertionQuery checks every column in a multi-column accepted_values", () => {
  // SAP carries many single-character flag columns that share one domain.
  const tableConfig = { tableName: "ekpo" };
  const mockCtx = { ref: (...parts) => `\`${parts.join(".")}\`` };

  const query = assertionHelper.buildStandardAssertionQuery(
    { ruleType: "accepted_values", columns: ["loekz", "elikz"], allowedValues: ["X", ""] },
    tableConfig,
    mockCtx,
    "dataset"
  );
  assert.match(query, /\(`loekz` IS NOT NULL AND `loekz` NOT IN \('X', ''\)\)/);
  assert.match(query, /OR \(`elikz` IS NOT NULL AND `elikz` NOT IN \('X', ''\)\)/);
});

test("createTableAssertions compiles standard and custom rules into Dataform assert calls", () => {
  const registeredAssertions = [];

  // Mock global.assert
  global.assert = (name, options) => {
    const entry = { name, options, queryFn: null };
    registeredAssertions.push(entry);
    return {
      query: (fn) => {
        entry.queryFn = fn;
        return entry;
      },
    };
  };

  const mockCtx = { ref: renderRef };

  const tableConfig = {
    tableName: "sales_invoices",
    tags: ["sales", "sap"],
    partitionDetails: { column: "invoice_date", partitionType: "DATE" },
    assertions: {
      enabled: true,
      standardRules: [
        {
          ruleType: "non_null",
          columns: ["invoice_id"],
          blocking: true,
          severity: "P0",
          assertionName: "sales_invoices_assert_non_null_invoice_id",
        },
        {
          ruleType: "range",
          columns: ["net_amount"],
          minValue: 0,
          blocking: false,
          severity: "P1",
          assertionName: "sales_invoices_assert_range_net_amount",
        },
      ],
      customRules: [
        {
          name: "tax_consistency",
          assertionName: "sales_invoices_assert_tax_consistency",
          sqlExpression: "SELECT * FROM ${self()} WHERE tax_amount < 0",
          blocking: true,
          severity: "P0",
          tags: ["tax"],
        },
      ],
    },
  };

  const moduleConfig = {
    targetProjectId: "cortex-analytics",
    targetDatasetId: "sales_mart",
  };

  assertionHelper.createTableAssertions(tableConfig, moduleConfig);

  assert.equal(registeredAssertions.length, 3);

  // 1. non_null assertion
  const nn = registeredAssertions.find(a => a.name === "sales_invoices_assert_non_null_invoice_id");
  assert.ok(nn);
  assert.equal(nn.options.database, "cortex-analytics");
  assert.equal(nn.options.schema, undefined);
  assert.deepEqual(nn.options.tags, ["sales", "sap", "data_quality", "assertion", "severity_P0", "blocking_assertion"]);
  const nnSql = nn.queryFn(mockCtx);
  assert.match(nnSql, /`invoice_id` IS NULL/);
  // The self ref is qualified with the module's dataset so that a table name shared
  // across datasets never produces an ambiguous ref.
  assert.match(nnSql, /FROM\n  `mock_project\.sales_mart\.sales_invoices`/);

  // 2. range assertion
  const range = registeredAssertions.find(a => a.name === "sales_invoices_assert_range_net_amount");
  assert.ok(range);
  assert.deepEqual(range.options.tags, ["sales", "sap", "data_quality", "assertion", "severity_P1", "non_blocking_audit"]);

  // 3. custom assertion with ${self()} replacement qualified by targetDatasetId
  const custom = registeredAssertions.find(a => a.name === "sales_invoices_assert_tax_consistency");
  assert.ok(custom);
  assert.deepEqual(custom.options.tags, ["sales", "sap", "tax", "data_quality", "assertion", "severity_P0", "blocking_assertion"]);
  const customSql = custom.queryFn(mockCtx);
  assert.equal(customSql, "SELECT * FROM `mock_project.sales_mart.sales_invoices` WHERE tax_amount < 0");

  // Which assertions block a table is not decided here: the Python build writes that map
  // into includes/config.js and the blocking-assertion lookup reads it (see its tests).

  // Clean up global mock
  delete global.assert;
});

test("createTableAssertions rejects any assertion when the module has no targetDatasetId", () => {
  // Every assertion query refs its table dataset-qualified, so even a non-blocking
  // audit cannot be created without the dataset.
  global.assert = () => ({ query: () => ({}) });

  assert.throws(
    () =>
      assertionHelper.createTableAssertions(
        {
          tableName: "orders",
          assertions: {
            standardRules: [
              { ruleType: "non_null", columns: ["id"], blocking: false, assertionName: "orders_assert_non_null_id" },
            ],
          },
        },
        { targetProjectId: "proj" }
      ),
    /no targetDatasetId/
  );
  delete global.assert;
});

test("createTableAssertions ignores when assertions.enabled is false", () => {
  const registeredAssertions = [];
  global.assert = (name, options) => {
    registeredAssertions.push(name);
    return { query: () => {} };
  };

  assertionHelper.createTableAssertions({
    tableName: "disabled_table",
    assertions: { enabled: false, standardRules: [{ ruleType: "non_null", columns: ["id"] }] },
  }, {});

  assert.equal(registeredAssertions.length, 0);
  delete global.assert;
});

test("createTableAssertions does nothing when tableConfig.assertions is not defined", () => {
  const registeredAssertions = [];
  global.assert = (name) => {
    registeredAssertions.push(name);
    return { query: () => {} };
  };

  const tableConfig = {
    tableName: "table_without_assertions",
    tags: ["cdc"],
  };
  const moduleConfig = {
    targetProjectId: "proj",
    targetDatasetId: "dataset",
  };

  assertionHelper.createTableAssertions(tableConfig, moduleConfig);

  assert.equal(registeredAssertions.length, 0);
  delete global.assert;
});

test("createTableAssertions throws when the Dataform assert function is unavailable", () => {
  // Assertions are configured and enabled here, so returning quietly would drop all of
  // them while the Python builder has already injected their names downstream.
  delete global.assert;

  const tableConfig = {
    tableName: "orders",
    assertions: {
      enabled: true,
      standardRules: [
        {
          ruleType: "non_null",
          columns: ["order_id"],
          assertionName: "orders_assert_non_null_order_id",
        },
      ],
    },
  };
  const moduleConfig = { targetProjectId: "proj", targetDatasetId: "ds" };

  assert.throws(
    () => assertionHelper.createTableAssertions(tableConfig, moduleConfig),
    /orders.*'assert' function is not available/s
  );
});

test("createTableAssertions still returns quietly for tables that opt out entirely", () => {
  // The no-op paths run before the assert lookup, so opting out never needs the global.
  delete global.assert;

  const moduleConfig = { targetProjectId: "proj", targetDatasetId: "ds" };

  assert.doesNotThrow(() =>
    assertionHelper.createTableAssertions({ tableName: "no_assertions" }, moduleConfig)
  );
  assert.doesNotThrow(() =>
    assertionHelper.createTableAssertions(
      { tableName: "disabled", assertions: { enabled: false } },
      moduleConfig
    )
  );
});

test("buildStandardAssertionQuery generates unique_key query with inherited modelUniqueKeys when columns omitted", () => {
  const tableConfig = { tableName: "orders" };
  const mockCtx = { ref: (...parts) => `\`project.${parts.join(".")}\`` };

  const query = assertionHelper.buildStandardAssertionQuery(
    { ruleType: "unique_key" },
    tableConfig,
    mockCtx,
    "dataset",
    ["client_mandt", "order_id"]
  );
  assert.match(query, /SELECT\s+`client_mandt`, `order_id`,\s+COUNT\(1\) AS row_count/);
  assert.match(query, /GROUP BY\s+1, 2/);
  assert.match(query, /HAVING\s+row_count > 1/);
});

test("createTableAssertions inherits modelUniqueKeys for unique_key rule when columns omitted", () => {
  const registeredAssertions = [];
  global.assert = (name, options) => {
    const entry = { name, options, queryFn: null };
    registeredAssertions.push(entry);
    return { query: (fn) => { entry.queryFn = fn; return entry; } };
  };

  const tableConfig = {
    tableName: "supplier_spend",
    assertions: {
      enabled: true,
      standardRules: [
        {
          ruleType: "unique_key",
          blocking: true,
          severity: "P0",
          // Columns are inherited from the model, so the builder derives a bare suffix.
          assertionName: "supplier_spend_assert_unique_key",
        },
      ],
    },
  };
  const moduleConfig = { targetProjectId: "proj", targetDatasetId: "ds" };
  const modelUniqueKeys = ["client_mandt", "ebeln", "ebelp"];

  assertionHelper.createTableAssertions(tableConfig, moduleConfig, modelUniqueKeys);

  assert.equal(registeredAssertions.length, 1);
  const assertion = registeredAssertions[0];
  assert.equal(assertion.name, "supplier_spend_assert_unique_key");
  assert.deepEqual(assertion.options.tags, ["data_quality", "assertion", "severity_P0", "blocking_assertion"]);

  const mockCtx = { ref: (n) => `\`${n}\`` };
  const sql = assertion.queryFn(mockCtx);
  assert.match(sql, /`client_mandt`, `ebeln`, `ebelp`/);
  assert.match(sql, /GROUP BY\s+1, 2, 3/);

  delete global.assert;
});

test("createTableAssertions omits the severity tag when the rule carries no severity", () => {
  // The Python builder only emits 'severity' when the customer configured a vocabulary,
  // so the helper must not invent one; the assertion is still tagged and still blocking.
  const registeredAssertions = [];
  global.assert = (name, options) => {
    const entry = { name, options, queryFn: null };
    registeredAssertions.push(entry);
    return { query: (fn) => { entry.queryFn = fn; return entry; } };
  };

  const tableConfig = {
    tableName: "orders",
    assertions: {
      enabled: true,
      standardRules: [
        {
          ruleType: "non_null",
          columns: ["order_id"],
          blocking: true,
          assertionName: "orders_assert_non_null_order_id",
        },
      ],
      customRules: [
        {
          name: "no_future_dates",
          assertionName: "orders_assert_no_future_dates",
          sqlExpression: "SELECT * FROM ${self()} WHERE order_date > CURRENT_DATE()",
          blocking: false,
        },
      ],
    },
  };
  const moduleConfig = { targetProjectId: "proj", targetDatasetId: "ds" };

  assertionHelper.createTableAssertions(tableConfig, moduleConfig);

  assert.equal(registeredAssertions.length, 2);
  const standard = registeredAssertions.find(a => a.name === "orders_assert_non_null_order_id");
  assert.deepEqual(standard.options.tags, ["data_quality", "assertion", "blocking_assertion"]);
  const custom = registeredAssertions.find(a => a.name === "orders_assert_no_future_dates");
  assert.deepEqual(custom.options.tags, ["data_quality", "assertion", "non_blocking_audit"]);

  delete global.assert;
});

test("createTableAssertions prefers explicit columns over modelUniqueKeys for unique_key rule", () => {
  const registeredAssertions = [];
  global.assert = (name, options) => {
    const entry = { name, options, queryFn: null };
    registeredAssertions.push(entry);
    return { query: (fn) => { entry.queryFn = fn; return entry; } };
  };

  const tableConfig = {
    tableName: "accounts",
    assertions: {
      enabled: true,
      standardRules: [
        {
          ruleType: "unique_key",
          columns: ["account_number"],
          assertionName: "accounts_assert_unique_key_account_number",
        },
      ],
    },
  };
  const moduleConfig = { targetProjectId: "proj", targetDatasetId: "ds" };
  const modelUniqueKeys = ["id", "partition_date"];

  assertionHelper.createTableAssertions(tableConfig, moduleConfig, modelUniqueKeys);

  assert.equal(registeredAssertions.length, 1);
  const assertion = registeredAssertions[0];
  assert.equal(assertion.name, "accounts_assert_unique_key_account_number");

  const mockCtx = { ref: (n) => `\`${n}\`` };
  const sql = assertion.queryFn(mockCtx);
  assert.match(sql, /`account_number`/);
  assert.doesNotMatch(sql, /`partition_date`/);

  delete global.assert;
});

test("createTableAssertions throws when a unique_key rule has no columns and no modelUniqueKeys", () => {
  // Previously this was skipped silently, which left Dataform depending on an action
  // that was never created. See the throw in assertion_helper.createTableAssertions.
  const registeredAssertions = [];
  global.assert = (name) => {
    registeredAssertions.push(name);
    return { query: () => {} };
  };

  const tableConfig = {
    tableName: "view_without_keys",
    assertions: {
      enabled: true,
      standardRules: [
        {
          ruleType: "unique_key",
          blocking: true,
          assertionName: "view_without_keys_assert_unique_key",
        },
      ],
    },
  };
  const moduleConfig = { targetProjectId: "proj", targetDatasetId: "ds" };

  assert.throws(
    () => assertionHelper.createTableAssertions(tableConfig, moduleConfig, []),
    /view_without_keys_assert_unique_key.*no columns to check/s
  );
  assert.equal(registeredAssertions.length, 0);
  delete global.assert;
});

test("createTableAssertions throws for an unresolvable unique_key rule even when non-blocking", () => {
  // A non-blocking rule creates no dangling dependency, but the user still asked for a
  // uniqueness check and would otherwise silently receive none.
  global.assert = (name) => ({ query: () => {} });

  const tableConfig = {
    tableName: "audit_only",
    assertions: {
      enabled: true,
      standardRules: [
        {
          ruleType: "unique_key",
          blocking: false,
          assertionName: "audit_only_assert_unique_key",
        },
      ],
    },
  };
  const moduleConfig = { targetProjectId: "proj", targetDatasetId: "ds" };

  assert.throws(
    () => assertionHelper.createTableAssertions(tableConfig, moduleConfig, []),
    /audit_only_assert_unique_key.*no columns to check/s
  );
  delete global.assert;
});

test("createTableAssertions never sets options.schema, delegating to defaultAssertionDataset", () => {
  const registeredAssertions = [];
  global.assert = (name, options) => {
    const entry = { name, options };
    registeredAssertions.push(entry);
    return { query: () => entry };
  };

  const tableConfig = {
    tableName: "orders",
    assertions: {
      enabled: true,
      standardRules: [
        {
          ruleType: "non_null",
          columns: ["id"],
          assertionName: "orders_assert_non_null_id",
        },
      ],
    },
  };
  const moduleConfig = { targetProjectId: "proj-tgt", targetDatasetId: "ds-prod" };

  assertionHelper.createTableAssertions(tableConfig, moduleConfig);

  assert.equal(registeredAssertions.length, 1);
  assert.equal(registeredAssertions[0].options.database, "proj-tgt");
  assert.equal(registeredAssertions[0].options.schema, undefined);

  delete global.assert;
});

test("resolveLookbackDays handles precedence correctly", () => {
  // 1. Rule level takes top precedence
  assert.equal(assertionHelper.resolveLookbackDays({ lookbackDays: 7 }, { assertions: { lookbackDays: 5 } }), 7);
  assert.equal(assertionHelper.resolveLookbackDays({ lookbackDays: 10 }, {}), 10);

  // 2. Table level fallback
  assert.equal(assertionHelper.resolveLookbackDays({}, { assertions: { lookbackDays: 5 } }), 5);

  // 3. Global default
  assert.equal(assertionHelper.resolveLookbackDays({}, {}), 3);
  assert.equal(assertionHelper.resolveLookbackDays({}, null), 3);
});

test("createTableAssertions tags non-blocking rules with non_blocking_audit", () => {
  const registeredAssertions = [];
  global.assert = (name, options) => {
    const entry = { name, options };
    registeredAssertions.push(entry);
    return { query: () => entry };
  };

  const tableConfig = {
    tableName: "audit_events",
    assertions: {
      enabled: true,
      standardRules: [
        {
          ruleType: "non_null",
          columns: ["event_id"],
          blocking: false,
          severity: "P2",
          assertionName: "audit_events_assert_non_null_event_id",
        },
      ],
      customRules: [
        {
          name: "event_checksum",
          assertionName: "audit_events_assert_event_checksum",
          sqlExpression: "SELECT 1",
          blocking: false,
          severity: "P1",
        },
      ],
    },
  };

  assertionHelper.createTableAssertions(tableConfig, { targetDatasetId: "ds" });

  assert.equal(registeredAssertions.length, 2);
  const std = registeredAssertions.find(a => a.name === "audit_events_assert_non_null_event_id");
  assert.ok(std);
  assert.ok(std.options.tags.includes("non_blocking_audit"));
  assert.ok(!std.options.tags.includes("blocking_assertion"));

  const custom = registeredAssertions.find(a => a.name === "audit_events_assert_event_checksum");
  assert.ok(custom);
  assert.ok(custom.options.tags.includes("non_blocking_audit"));
  assert.ok(!custom.options.tags.includes("blocking_assertion"));

  delete global.assert;
});

test("escapeSqlStringLiteral escapes single quotes using BigQuery backslash syntax", () => {
  assert.equal(assertionHelper.escapeSqlStringLiteral("O'Brien"), "O\\'Brien");
});

test("escapeSqlStringLiteral escapes backslashes before quotes", () => {
  // Input is a literal backslash followed by a literal apostrophe.
  // Escaping quotes first would yield "\\\\'" and corrupt the value.
  assert.equal(assertionHelper.escapeSqlStringLiteral("\\'"), "\\\\\\'");
  assert.equal(assertionHelper.escapeSqlStringLiteral("C:\\temp"), "C:\\\\temp");
});

test("escapeSqlStringLiteral escapes newlines and carriage returns", () => {
  assert.equal(assertionHelper.escapeSqlStringLiteral("a\nb\rc"), "a\\nb\\rc");
});

test("escapeSqlStringLiteral leaves ordinary values untouched", () => {
  assert.equal(assertionHelper.escapeSqlStringLiteral("ACTIVE"), "ACTIVE");
  assert.equal(assertionHelper.escapeSqlStringLiteral(42), "42");
});

test("buildStandardAssertionQuery escapes quotes in accepted_values", () => {
  const tableConfig = { tableName: "accounts" };
  const mockCtx = { ref: (...parts) => `\`${parts.join(".")}\`` };

  const query = assertionHelper.buildStandardAssertionQuery(
    { ruleType: "accepted_values", columns: ["owner"], allowedValues: ["O'Brien", "Smith"] },
    tableConfig,
    mockCtx,
    "dataset"
  );
  assert.match(query, /NOT IN \('O\\'Brien', 'Smith'\)/);
});

test("resolveDataformReferences resolves ${self()} to the owning table", () => {
  const mockCtx = { ref: (...parts) => `\`${parts.join(".")}\`` };
  const sql = assertionHelper.resolveDataformReferences(
    "SELECT * FROM ${self()} WHERE amount < 0",
    mockCtx,
    "ds",
    "invoices",
    "invoices_assert_negative_amount"
  );
  assert.equal(sql, "SELECT * FROM `ds.invoices` WHERE amount < 0");
});

test("resolveDataformReferences resolves single-argument ${ref(...)}", () => {
  const refCalls = [];
  const mockCtx = {
    ref: (...parts) => {
      refCalls.push(parts);
      return `\`${parts.join(".")}\``;
    },
  };
  const sql = assertionHelper.resolveDataformReferences(
    'SELECT * FROM ${self()} AS c JOIN ${ref("customers")} AS p USING (id)',
    mockCtx,
    "ds",
    "orders",
    "orders_assert_customer_link"
  );
  assert.equal(sql, "SELECT * FROM `ds.orders` AS c JOIN `customers` AS p USING (id)");
  // ctx.ref() must actually be invoked so Dataform records the dependency edge.
  assert.deepEqual(refCalls, [["ds", "orders"], ["customers"]]);
});

test("resolveDataformReferences resolves multi-argument and single-quoted ${ref(...)}", () => {
  const mockCtx = { ref: (...parts) => `\`${parts.join(".")}\`` };
  const sql = assertionHelper.resolveDataformReferences(
    "SELECT * FROM ${ref(\"my_schema\", \"customers\")}, ${ref('other')}",
    mockCtx,
    "ds",
    "orders",
    "orders_assert_multi"
  );
  assert.equal(sql, "SELECT * FROM `my_schema.customers`, `other`");
});

test("resolveDataformReferences tolerates whitespace inside placeholders", () => {
  const mockCtx = { ref: (...parts) => `\`${parts.join(".")}\`` };
  const sql = assertionHelper.resolveDataformReferences(
    'SELECT * FROM ${ self( ) } JOIN ${ ref( "customers" ) }',
    mockCtx,
    "ds",
    "orders",
    "orders_assert_ws"
  );
  assert.equal(sql, "SELECT * FROM `ds.orders` JOIN `customers`");
});

test("resolveDataformReferences throws on an unquoted ${ref(...)} argument", () => {
  const mockCtx = { ref: (...parts) => `\`${parts.join(".")}\`` };
  assert.throws(
    () => assertionHelper.resolveDataformReferences(
      "SELECT * FROM ${ref(someVariable)}",
      mockCtx,
      "ds",
      "orders",
      "orders_assert_bad_ref"
    ),
    /orders_assert_bad_ref.*unsupported reference/s
  );
});

test("resolveDataformReferences throws on an empty ${ref()}", () => {
  const mockCtx = { ref: (...parts) => `\`${parts.join(".")}\`` };
  assert.throws(
    () => assertionHelper.resolveDataformReferences(
      "SELECT * FROM ${ref()}",
      mockCtx,
      "ds",
      "orders",
      "orders_assert_empty_ref"
    ),
    /unsupported reference/
  );
});

test("createTableAssertions resolves ${ref(...)} in custom rule SQL", () => {
  const registeredAssertions = [];
  global.assert = (name, options) => {
    const entry = { name, options, queryFn: null };
    registeredAssertions.push(entry);
    return {
      query: (fn) => {
        entry.queryFn = fn;
        return entry;
      },
    };
  };

  const refCalls = [];
  const mockCtx = {
    ref: (...parts) => {
      refCalls.push(parts);
      return `\`mock_project.${parts.join(".")}\``;
    },
  };

  const tableConfig = {
    tableName: "orders",
    assertions: {
      enabled: true,
      customRules: [
        {
          name: "orphan_customers",
          assertionName: "orders_assert_orphan_customers",
          sqlExpression:
            'SELECT o.id FROM ${self()} AS o LEFT JOIN ${ref("customers")} AS c ' +
            "ON o.customer_id = c.id WHERE c.id IS NULL",
        },
      ],
    },
  };

  assertionHelper.createTableAssertions(tableConfig, { targetDatasetId: "mock_dataset" });

  assert.equal(registeredAssertions.length, 1);
  const sql = registeredAssertions[0].queryFn(mockCtx);
  assert.match(sql, /`mock_project\.mock_dataset\.orders` AS o/);
  assert.match(sql, /`mock_project\.mock_dataset\.customers` AS c/);
  assert.deepEqual(refCalls, [["mock_dataset", "orders"], ["mock_dataset", "customers"]]);

  delete global.assert;
});

test("getBlockingAssertionQueries returns only blocking rules and uses selfRefOverride", () => {
  const refCalls = [];
  const mockCtx = {
    ref: (...parts) => {
      refCalls.push(parts);
      return `\`mock_project.${parts.join(".")}\``;
    },
  };

  const tableConfig = {
    tableName: "vbak",
    assertions: {
      enabled: true,
      standardRules: [
        {
          assertionName: "vbak_assert_unique_key",
          ruleType: "unique_key",
          blocking: false,
        },
        {
          assertionName: "vbak_assert_non_null_mandt_vbeln",
          ruleType: "non_null",
          columns: ["mandt", "vbeln"],
          blocking: true,
        },
      ],
      customRules: [
        {
          name: "non_negative_netwr",
          assertionName: "vbak_assert_non_negative_netwr",
          sqlExpression: "SELECT * FROM ${self()} WHERE netwr < 0",
          blocking: false,
        },
        {
          name: "blocking_custom",
          assertionName: "vbak_assert_blocking_custom",
          sqlExpression: 'SELECT * FROM ${self()} JOIN ${ref("tcurx")} ON 1=1',
          blocking: true,
        },
      ],
    },
  };

  const checks = assertionHelper.getBlockingAssertionQueries(
    mockCtx,
    tableConfig,
    { targetDatasetId: "foundation_ds" },
    ["mandt", "vbeln"],
    "`proj.foundation_ds.vbak`"
  );

  assert.equal(checks.length, 2);
  assert.equal(checks[0].assertionName, "vbak_assert_non_null_mandt_vbeln");
  assert.match(checks[0].query, /FROM\s+`proj\.foundation_ds\.vbak`/);
  assert.match(checks[0].query, /\(`mandt` IS NULL OR `vbeln` IS NULL\)/);

  assert.equal(checks[1].assertionName, "vbak_assert_blocking_custom");
  assert.match(checks[1].query, /FROM `proj\.foundation_ds\.vbak` JOIN `mock_project\.foundation_ds\.tcurx`/);
  // Ensure selfRefOverride avoided calling ctx.ref for vbak itself, only calling ref for parent tcurx
  assert.deepEqual(refCalls, [["foundation_ds", "tcurx"]]);
});

test("resolveDataformReferences and resolveParentRef support multi-module dependencyBindings and sibling tables", () => {
  const registeredAssertions = [];
  global.assert = (name, options) => {
    const entry = { name, options, queryFn: null };
    registeredAssertions.push(entry);
    return {
      query: (fn) => {
        entry.queryFn = fn;
        return entry;
      },
    };
  };

  const mockCtx = {
    ref: (...parts) => `\`proj.${parts.join(".")}\``,
  };

  const moduleConfig = {
    targetProjectId: "proj",
    targetDatasetId: "s4_dp_finance",
    sources: {
      sapModule: {
        projectId: "proj",
        datasetId: "s4_cdc",
        tables: ["acdoca", "tcurx", "t009"],
      },
      fsvModule: {
        projectId: "proj",
        datasetId: "s4_dp_fsv",
        tables: ["financial_statement_version_assignments", "financial_statement_structure_items"],
      },
    },
  };

  const tableConfig = {
    tableName: "universal_journal_entry_line_items",
    assertions: {
      enabled: true,
      standardRules: [
        {
          ruleType: "foreign_key",
          name: "fk_fsv_explicit_binding",
          assertionName: "uj_assert_fk_fsv_explicit_binding",
          parentTable: "fsvModule.financial_statement_version_assignments",
          columns: ["chart_of_accounts_ktopl"],
          parentColumns: ["chart_of_accounts_ktopl"],
          blocking: true,
        },
        {
          ruleType: "foreign_key",
          name: "fk_sibling_table",
          assertionName: "uj_assert_fk_sibling_table",
          parentTable: "accounting_documents_header",
          columns: ["accounting_document_number_belnr"],
          parentColumns: ["document_number_belnr"],
          blocking: false,
        },
      ],
      customRules: [
        {
          name: "multi_source_reconciliation",
          assertionName: "uj_assert_multi_source_reconciliation",
          sqlExpression:
            'SELECT * FROM ${self()} j ' +
            'JOIN ${ref("tcurx")} fx ON 1=1 ' +
            'JOIN ${ref("financial_statement_version_assignments")} fsv ON 1=1 ' +
            'JOIN ${ref("fsvModule", "financial_statement_structure_items")} struct ON 1=1 ' +
            'JOIN ${ref("accounting_documents_header")} hdr ON 1=1',
          blocking: true,
        },
      ],
    },
  };

  assertionHelper.createTableAssertions(tableConfig, moduleConfig);

  assert.equal(registeredAssertions.length, 3);

  const fkExplicit = registeredAssertions.find(a => a.name === "uj_assert_fk_fsv_explicit_binding");
  assert.match(fkExplicit.queryFn(mockCtx), /`proj\.s4_dp_fsv\.financial_statement_version_assignments`/);

  const fkSibling = registeredAssertions.find(a => a.name === "uj_assert_fk_sibling_table");
  assert.match(fkSibling.queryFn(mockCtx), /`proj\.s4_dp_finance\.accounting_documents_header`/);

  const customMulti = registeredAssertions.find(a => a.name === "uj_assert_multi_source_reconciliation");
  const customSql = customMulti.queryFn(mockCtx);
  assert.match(customSql, /`proj\.s4_dp_finance\.universal_journal_entry_line_items`/);
  assert.match(customSql, /`proj\.s4_cdc\.tcurx`/);
  assert.match(customSql, /`proj\.s4_dp_fsv\.financial_statement_version_assignments`/);
  assert.match(customSql, /`proj\.s4_dp_fsv\.financial_statement_structure_items`/);
  assert.match(customSql, /`proj\.s4_dp_finance\.accounting_documents_header`/);

  delete global.assert;
});

// ---------------------------------------------------------------------------
// cross_layer_parity
// ---------------------------------------------------------------------------

const sapCurrency = require("../../src/data_modules/cortex/includes/currency.js");

const PARITY_MODULE_CONFIG = {
  targetProjectId: "proj",
  targetDatasetId: "s4_dp_ar",
  sources: {
    sapModule: {
      projectId: "proj",
      datasetId: "s4_cdc",
      tables: ["acdoca", "tcurx", "ekpo"],
    },
  },
};
const PARITY_CTX = { ref: (...parts) => `\`proj.${parts.join(".")}\`` };

function normalizeSql(sql) {
  return sql.replace(/\s+/g, " ").trim();
}

function parityRule(overrides = {}) {
  return {
    ruleType: "cross_layer_parity",
    assertionName: "accounts_receivable_assert_cross_layer_parity_to_acdoca",
    parentTable: "acdoca",
    columns: ["client_mandt", "document_number_belnr", "line_item_docln"],
    parentColumns: ["rclnt", "belnr", "docln"],
    compareRowCounts: true,
    metrics: [
      {
        name: "amount_company_currency",
        column: "amount_hsl",
        parentColumn: "hsl",
        conversion: "sap_currency_decimal_shift",
        parentCurrencyColumn: "rhcur",
      },
      { column: "quantity_msl", parentColumn: "msl", conversion: "none" },
    ],
    ...overrides,
  };
}

function buildParity(rule) {
  return assertionHelper.buildStandardAssertionQuery(
    rule,
    { tableName: "accounts_receivable" },
    PARITY_CTX,
    "s4_dp_ar",
    [],
    PARITY_MODULE_CONFIG
  );
}

test("cross_layer_parity scans each side once and resolves parent and tcurx via sources", () => {
  const sql = buildParity(parityRule());
  assert.equal(sql.match(/`proj\.s4_cdc\.acdoca`/g).length, 1);
  assert.equal(sql.match(/`proj\.s4_dp_ar\.accounts_receivable`/g).length, 1);
  assert.equal(sql.match(/`proj\.s4_cdc\.tcurx`/g).length, 1);
  assert.match(sql, /FORMAT\('%T', STRUCT\(parent_row\.`rclnt`, parent_row\.`belnr`, parent_row\.`docln`\)\)/);
  assert.match(sql, /FORMAT\('%T', STRUCT\(child_row\.`client_mandt`, child_row\.`document_number_belnr`, child_row\.`line_item_docln`\)\)/);
  assert.match(sql, /\['amount_company_currency', 'quantity_msl'\]\[OFFSET\(/);
  assert.match(sql, /FULL OUTER JOIN/);
});

test("cross_layer_parity supports a single key column and many key columns", () => {
  const one = buildParity(parityRule({ columns: ["id"], parentColumns: ["id"] }));
  assert.match(one, /STRUCT\(parent_row\.`id`\)/);
  const cols = ["a", "b", "c", "d", "e", "f"];
  const six = buildParity(parityRule({ columns: cols, parentColumns: cols }));
  assert.match(six, /STRUCT\(child_row\.`a`, child_row\.`b`, child_row\.`c`, child_row\.`d`, child_row\.`e`, child_row\.`f`\)/);
});

test("cross_layer_parity defaults parentColumns to columns", () => {
  const sql = buildParity(parityRule({ parentColumns: undefined, columns: ["mandt", "belnr"] }));
  assert.match(sql, /STRUCT\(parent_row\.`mandt`, parent_row\.`belnr`\)/);
});

test("cross_layer_parity source-side shift multiplies the parent value; child is untouched", () => {
  const sql = normalizeSql(buildParity(parityRule()));
  assert.match(sql, /CAST\(parent_row\.`rhcur` AS STRING\) AS currency_key/);
  assert.match(sql, /SUM\(COALESCE\(metric\.amount \* cd\.CURRFIX, metric\.amount\)\)/);
  // The child side applies no shift, so it neither joins currency_decimal nor divides.
  const childSide = sql.split("child_side AS (")[1];
  assert.doesNotMatch(childSide.split(")SELECT")[0], /currency_decimal/);
  assert.doesNotMatch(sql, /\/ cd\.CURRFIX/);
});

test("cross_layer_parity target-side shift divides the child value by its own currency", () => {
  const rule = parityRule({
    parentTable: "ekpo",
    metrics: [
      {
        column: "net_price_netpr",
        parentColumn: "netpr",
        conversion: "sap_currency_decimal_shift",
        currencyColumn: "currency_waers",
      },
    ],
  });
  const sql = normalizeSql(buildParity(rule));
  const [parentPart, childPart] = sql.split("child_side AS (");
  assert.doesNotMatch(parentPart.split("parent_side AS (")[1], /LEFT JOIN currency_decimal/);
  assert.match(childPart, /CAST\(child_row\.`currency_waers` AS STRING\) AS currency_key/);
  assert.match(childPart, /SUM\(COALESCE\(metric\.amount \/ cd\.CURRFIX, metric\.amount\)\)/);
  assert.match(childPart, /LEFT JOIN currency_decimal AS cd ON metric\.currency_key = cd\.CURRKEY/);
});

test("cross_layer_parity omits the tcurx CTE when no metric uses sap_currency_decimal_shift", () => {
  const rule = parityRule({
    metrics: [{ column: "quantity_msl", parentColumn: "msl", conversion: "none" }],
  });
  const sql = buildParity(rule);
  assert.doesNotMatch(sql, /tcurx/);
  assert.doesNotMatch(sql, /currency_decimal/);
});

test("cross_layer_parity pins the TCURX formula to the SAP currency.js helpers", () => {
  // Parity must convert exactly like the data products do, or it reports false defects.
  const sql = normalizeSql(buildParity(parityRule()));
  const expectedCte = normalizeSql(
    `currency_decimal AS (${sapCurrency.currencyDecimalShift("`proj.s4_cdc.tcurx`")})`
  );
  assert.ok(sql.includes(expectedCte), `Expected CTE:\n${expectedCte}\nin:\n${sql}`);
  assert.ok(sql.includes(sapCurrency.amountWithDecimalShift("metric.amount", "cd")));
  // COALESCE wraps the product, not the factor: a currency missing from TCURX keeps its value.
  assert.equal(
    sapCurrency.amountWithDecimalShift("x", "cd"),
    "COALESCE(x * cd.CURRFIX, x)"
  );
  assert.match(
    normalizeSql(sapCurrency.currencyDecimalShift("t")),
    /CAST\(POWER\(10, 2 - COALESCE\(tcurx\.CURRDEC, 0\)\) AS NUMERIC\) AS CURRFIX/
  );
});

test("cross_layer_parity renders structured filters with escaping on both sides", () => {
  const sql = normalizeSql(buildParity(parityRule({
    parentFilter: { koart: ["D"], bstat: ["", "it's"] },
    childFilter: { account_type_koart: ["D"] },
  })));
  assert.match(sql, /WHERE parent_row\.`koart` IN \('D'\) AND parent_row\.`bstat` IN \('', 'it\\'s'\)/);
  assert.match(sql, /WHERE child_row\.`account_type_koart` IN \('D'\)/);
});

test("cross_layer_parity drops the row-count check when compareRowCounts is false", () => {
  const withCounts = buildParity(parityRule());
  assert.match(withCounts, /parent_side\.row_count != child_side\.row_count/);
  const without = buildParity(parityRule({ compareRowCounts: false }));
  assert.doesNotMatch(without, /row_count != /);
  assert.doesNotMatch(without, /row_count_mismatch/);
});

test("cross_layer_parity applies tolerance as NUMERIC and treats NULL sums as zero", () => {
  const sql = buildParity(parityRule({ tolerance: 0.01 }));
  assert.match(sql, /ABS\(COALESCE\(parent_side\.metric_value, 0\) - COALESCE\(child_side\.metric_value, 0\)\) > CAST\(0\.01 AS NUMERIC\)/);
  assert.match(buildParity(parityRule()), /> CAST\(0 AS NUMERIC\)/);
});

test("cross_layer_parity ignores prunePartition and never emits a partition filter", () => {
  const sql = assertionHelper.buildStandardAssertionQuery(
    parityRule({ prunePartition: true }),
    { tableName: "accounts_receivable", partitionDetails: { column: "recordstamp" } },
    PARITY_CTX,
    "s4_dp_ar",
    [],
    PARITY_MODULE_CONFIG
  );
  assert.doesNotMatch(sql, /TIMESTAMP_SUB/);
});

test("buildCrossLayerParityQuery throws when sap_currency_decimal_shift is used without a currency ref", () => {
  assert.throws(
    () => assertionHelper.buildCrossLayerParityQuery(parityRule(), "`c`", "`p`", null),
    /uses 'sap_currency_decimal_shift' but no currency decimal table reference was resolved/
  );
});

test("cross_layer_parity without sap_currency_decimal_shift never loads the SAP currency include", () => {
  // Non-SAP builds have no currency.js in dist/includes, so a rule using only 'none'
  // conversions must not touch it. Simulate that by making every require of it fail.
  const Module = require("node:module");
  const originalLoad = Module._load;
  const helperPath = require.resolve("../../src/dataform_includes/assertion_helper.js");
  delete require.cache[helperPath];
  Module._load = function (request, ...rest) {
    if (/currency\.js$/.test(request)) {
      throw new Error(`blocked ${request}`);
    }
    return originalLoad.call(this, request, ...rest);
  };
  try {
    const freshHelper = require("../../src/dataform_includes/assertion_helper.js");
    const rule = parityRule({
      metrics: [{ column: "quantity_msl", parentColumn: "msl", conversion: "none" }],
    });
    const sql = freshHelper.buildStandardAssertionQuery(
      rule, { tableName: "accounts_receivable" }, PARITY_CTX, "s4_dp_ar", [], PARITY_MODULE_CONFIG
    );
    assert.doesNotMatch(sql, /currency_decimal/);
    assert.throws(
      () => freshHelper.buildStandardAssertionQuery(
        parityRule(), { tableName: "accounts_receivable" }, PARITY_CTX, "s4_dp_ar", [], PARITY_MODULE_CONFIG
      ),
      /requires the SAP currency include \(currency\.js\)/
    );
  } finally {
    Module._load = originalLoad;
    delete require.cache[helperPath];
  }
});

test("createTableAssertions and getBlockingAssertionQueries skip rules with enabled: false", () => {
  const registeredAssertions = [];
  global.assert = (name, options) => {
    const entry = { name, options, queryFn: null };
    registeredAssertions.push(entry);
    return {
      query: (fn) => {
        entry.queryFn = fn;
        return entry;
      },
    };
  };

  const mockCtx = { ref: (...parts) => `\`proj.${parts.join(".")}\`` };
  const moduleConfig = { moduleId: "mod", targetDatasetId: "ds" };
  const tableConfig = {
    tableName: "orders",
    assertions: {
      enabled: true,
      standardRules: [
        {
          assertionName: "mod_orders_assert_non_null_id",
          ruleType: "non_null",
          columns: ["id"],
          blocking: true,
          enabled: true,
        },
        {
          assertionName: "mod_orders_assert_unique_key",
          ruleType: "unique_key",
          columns: ["id"],
          blocking: true,
          enabled: false,
        },
      ],
      customRules: [
        {
          name: "active_custom",
          assertionName: "mod_orders_assert_active_custom",
          sqlExpression: "SELECT 1",
          blocking: true,
        },
        {
          name: "disabled_custom",
          assertionName: "mod_orders_assert_disabled_custom",
          sqlExpression: "SELECT 1",
          blocking: true,
          enabled: false,
        },
      ],
    },
  };

  try {
    assertionHelper.createTableAssertions(tableConfig, moduleConfig);
    assert.deepEqual(
      registeredAssertions.map(a => a.name),
      ["mod_orders_assert_non_null_id", "mod_orders_assert_active_custom"]
    );

    const blocking = assertionHelper.getBlockingAssertionQueries(
      mockCtx,
      tableConfig,
      moduleConfig,
      ["id"]
    );
    assert.deepEqual(
      blocking.map(b => b.assertionName),
      ["mod_orders_assert_non_null_id", "mod_orders_assert_active_custom"]
    );
  } finally {
    delete global.assert;
  }
});

test("sap_cdc.generateIncrementalMergeScript preserves nullable composite DDIC keys across all load branches and uses hash-joinable null-safe MERGE ON", () => {
  const sapCdc = require("../../src/data_modules/cortex/includes/sap_cdc.js");
  const mockCtx = { ref: (...parts) => `\`proj.${parts.join(".")}\`` };
  const bsikKeys = [
    "mandt",
    "bukrs",
    "lifnr",
    "umsks",
    "umskz",
    "augdt",
    "augbl",
    "zuonr",
    "gjahr",
    "belnr",
    "buzei",
  ];
  const baseConfig = {
    table_name: "bsik",
    target_ref: "`proj.cdc.bsik`",
    source_ref: "`proj.raw.bsik`",
    keys: bsikKeys,
    columns: [...bsikKeys, "wrbtr", "recordstamp", "operation_flag"],
    module_config: { targetDatasetId: "cdc" },
  };

  const expectedJoinOn =
    "ON " +
    bsikKeys
      .map(k => `(T.\`${k}\` = S.\`${k}\` OR (T.\`${k}\` IS NULL AND S.\`${k}\` IS NULL))`)
      .join(" AND ");
  const keyNotNullPreFilter = new RegExp(
    `\\b(?:WHERE|AND)\\s+\`(?:${bsikKeys.join("|")})\`\\s+IS\\s+NOT\\s+NULL\\b`
  );
  const whereTrueBeforeQualify = /WHERE TRUE\s+(?:-- Deduplication Logic\s+)?QUALIFY ROW_NUMBER\(\) OVER \(/;

  // 1. CDC default (no assertions) and disabled blocking rule: no IS NOT NULL key filter, null-safe MERGE ON
  for (const assertions of [
    undefined,
    {
      enabled: true,
      standardRules: [
        {
          assertionName: "erp_bsik_assert_non_null_mandt",
          ruleType: "non_null",
          columns: ["mandt"],
          blocking: true,
          enabled: false,
        },
      ],
    },
  ]) {
    const cdcScript = sapCdc.generateIncrementalMergeScript(mockCtx, {
      ...baseConfig,
      is_cdc: true,
      assertions,
    });
    assert.ok(cdcScript.includes(expectedJoinOn));
    assert.doesNotMatch(cdcScript, /\bON\s+T\.`mandt`\s*=\s*S\.`mandt`/);
    assert.doesNotMatch(cdcScript, /\bIS\s+NOT\s+DISTINCT\s+FROM\b/i);
    assert.doesNotMatch(cdcScript, keyNotNullPreFilter);
    assert.match(cdcScript, whereTrueBeforeQualify);
    assert.doesNotMatch(cdcScript, /Blocking Assertion Check:/);
  }

  // 2. CDC with enabled blocking non_null rule: rows reach target without pre-filtering so transaction check raises
  const enabledBlockingScript = sapCdc.generateIncrementalMergeScript(mockCtx, {
    ...baseConfig,
    is_cdc: true,
    assertions: {
      enabled: true,
      standardRules: [
        {
          assertionName: "erp_bsik_assert_non_null_mandt",
          ruleType: "non_null",
          columns: ["mandt"],
          blocking: true,
          enabled: true,
        },
      ],
    },
  });
  assert.ok(enabledBlockingScript.includes(expectedJoinOn));
  assert.doesNotMatch(enabledBlockingScript, keyNotNullPreFilter);
  assert.match(enabledBlockingScript, whereTrueBeforeQualify);
  assert.match(enabledBlockingScript, /Blocking Assertion Check: erp_bsik_assert_non_null_mandt/);

  // 3. CDC with active RLS (Day-2 MERGE + cold-start INSERT INTO) and governed fullRefresh (DELETE + INSERT)
  const rlsSecurity = {
    enabled: true,
    rowAccessPolicies: [
      {
        name: "rls_bukrs",
        filterPredicate: "bukrs = '1000'",
        grantees: ["group:fin@example.com"],
      },
    ],
  };
  const cdcRlsScript = sapCdc.generateIncrementalMergeScript(mockCtx, {
    ...baseConfig,
    is_cdc: true,
    security: rlsSecurity,
  });
  assert.ok(cdcRlsScript.includes(expectedJoinOn));
  assert.doesNotMatch(cdcRlsScript, /\bON\s+T\.`mandt`\s*=\s*S\.`mandt`/);
  assert.doesNotMatch(cdcRlsScript, keyNotNullPreFilter);
  assert.match(cdcRlsScript, whereTrueBeforeQualify);

  const cdcForceFullRefreshScript = sapCdc.generateIncrementalMergeScript(mockCtx, {
    ...baseConfig,
    is_cdc: true,
    fullRefresh: true,
    security: rlsSecurity,
  });
  assert.match(cdcForceFullRefreshScript, /DELETE FROM `proj\.cdc\.bsik` WHERE TRUE;/);
  assert.doesNotMatch(cdcForceFullRefreshScript, keyNotNullPreFilter);
  assert.match(cdcForceFullRefreshScript, whereTrueBeforeQualify);

  // 4. Full-reload (!is_cdc) across simple, blocking-assertion transactional, and RLS branches
  for (const extra of [
    {},
    {
      assertions: {
        enabled: true,
        standardRules: [
          {
            assertionName: "erp_bsik_assert_non_null_mandt",
            ruleType: "non_null",
            columns: ["mandt"],
            blocking: true,
            enabled: true,
          },
        ],
      },
    },
    { security: rlsSecurity },
  ]) {
    const nonCdcScript = sapCdc.generateIncrementalMergeScript(mockCtx, {
      ...baseConfig,
      is_cdc: false,
      ...extra,
    });
    assert.doesNotMatch(nonCdcScript, keyNotNullPreFilter);
    assert.match(nonCdcScript, whereTrueBeforeQualify);
    assert.match(nonCdcScript, /QUALIFY ROW_NUMBER\(\) OVER \(\s+PARTITION BY `mandt`, `bukrs`/);
  }
});

test("sap_cdc.generateIncrementalMergeScript guards initial-load fallback with target_exists and emits alterTableOptionsSql after END for non-CDC", () => {
  const sapCdc = require("../../src/data_modules/cortex/includes/sap_cdc.js");
  const mockCtx = { ref: (...parts) => `\`proj.${parts.join(".")}\`` };
  const baseConfig = {
    table_name: "vbak",
    target_ref: "`proj.cdc.vbak`",
    source_ref: "`proj.raw.vbak`",
    keys: ["mandt", "vbeln"],
    columns: ["mandt", "vbeln", "erdat"],
    non_key_columns: ["erdat"],
    recordstamp_column: "recordstamp",
    operation_flag_column: "operation_flag",
    is_deleted_column: "is_deleted",
    table_description: "Sales Header",
    module_config: { targetDatasetId: "cdc" },
    assertions: {
      enabled: true,
      standardRules: [
        {
          assertionName: "erp_vbak_assert_non_null_vbeln",
          ruleType: "non_null",
          columns: ["vbeln"],
          blocking: true,
          enabled: true,
        },
      ],
    },
  };

  const cdcScript = sapCdc.generateIncrementalMergeScript(mockCtx, {
    ...baseConfig,
    is_cdc: true,
  });
  assert.match(cdcScript, /DECLARE target_exists BOOL DEFAULT FALSE;/);
  assert.match(cdcScript, /SET target_exists = TRUE;\s+-- Blocking Assertion Check:/);
  assert.match(cdcScript, /IF NOT target_exists AND @@error\.message LIKE '%Not found: Table%' THEN/);

  const nonCdcScript = sapCdc.generateIncrementalMergeScript(mockCtx, {
    ...baseConfig,
    is_cdc: false,
  });
  assert.match(nonCdcScript, /DECLARE target_exists BOOL DEFAULT FALSE;/);
  assert.match(nonCdcScript, /DELETE FROM `proj\.cdc\.vbak` WHERE TRUE;\s+SET target_exists = TRUE;/);
  assert.match(nonCdcScript, /IF NOT target_exists AND @@error\.message LIKE '%Not found: Table%' THEN/);
  assert.match(nonCdcScript, /END;\s+ALTER TABLE `proj\.cdc\.vbak` SET OPTIONS \(description="""Sales Header"""\);/);
});

test("resolveParentRef throws on ambiguous unqualified table across distinct upstream datasets", () => {
  const mockCtx = { ref: (...parts) => `\`proj.${parts.join(".")}\`` };
  const collidingModuleConfig = {
    targetProjectId: "proj",
    targetDatasetId: "dp_cross_erp",
    sources: {
      sapEcc: { projectId: "proj", datasetId: "ecc_cdc", tables: ["vbak", "t001"] },
      sapS4: { projectId: "proj", datasetId: "s4_cdc", tables: ["vbak", "t001"] },
    },
  };
  const fkRule = {
    ruleType: "foreign_key",
    assertionName: "orders_assert_fk_t001",
    parentTable: "t001",
    columns: ["bukrs"],
    parentColumns: ["bukrs"],
  };

  assert.throws(
    () =>
      assertionHelper.buildStandardAssertionQuery(
        fkRule,
        { tableName: "orders" },
        mockCtx,
        "dp_cross_erp",
        [],
        collidingModuleConfig
      ),
    /Ambiguous unqualified table reference 't001': found in multiple upstream sources \(sapEcc, sapS4\)/
  );

  // Two dependency keys bound to the SAME datasetId are unambiguous and succeed.
  const sharedDatasetConfig = {
    targetProjectId: "proj",
    targetDatasetId: "dp_cross_erp",
    sources: {
      sapCore: { projectId: "proj", datasetId: "s4_cdc", tables: ["t001"] },
      sapFinance: { projectId: "proj", datasetId: "s4_cdc", tables: ["t001", "acdoca"] },
    },
  };
  const sql = assertionHelper.buildStandardAssertionQuery(
    fkRule,
    { tableName: "orders" },
    mockCtx,
    "dp_cross_erp",
    [],
    sharedDatasetConfig
  );
  assert.match(sql, /`proj\.s4_cdc\.t001`/);
});

test("getBlockingAssertionQueries requires assertionName on blocking rules", () => {
  const mockCtx = { ref: (...parts) => `\`proj.${parts.join(".")}\`` };
  assert.throws(
    () =>
      assertionHelper.getBlockingAssertionQueries(
        mockCtx,
        {
          tableName: "vbak",
          assertions: {
            enabled: true,
            standardRules: [{ ruleType: "non_null", columns: ["vbeln"], blocking: true }],
          },
        },
        { targetDatasetId: "cdc" }
      ),
    /missing required 'assertionName'/
  );
});

test("sap_cdc.generateIncrementalMergeScript runs full reload on ungoverned CDC tables when cortex_full_refresh matches", () => {
  const sapCdc = require("../../src/data_modules/cortex/includes/sap_cdc.js");
  const mockCtx = { ref: (...parts) => `\`proj.${parts.join(".")}\`` };
  const baseConfig = {
    table_name: "bsad",
    target_ref: "`proj.cdc.bsad`",
    source_ref: "`proj.raw.bsad`",
    keys: ["mandt", "bukrs", "kunnr", "umsks", "umskz", "augdt", "augbl", "zuonr", "gjahr", "belnr", "buzei"],
    columns: ["mandt", "bukrs", "kunnr", "umsks", "umskz", "augdt", "augbl", "zuonr", "gjahr", "belnr", "buzei", "dmbtr"],
    is_cdc: true,
    table_description: "Customer Cleared Items",
  };

  const prevDataform = globalThis.dataform;
  try {
    // 1. Default ungoverned Day-2 run executes incremental MERGE
    delete globalThis.dataform;
    const defaultSql = sapCdc.generateIncrementalMergeScript(mockCtx, baseConfig);
    assert.match(defaultSql, /\bMERGE\s+`proj\.cdc\.bsad`\s+T\b/);
    assert.doesNotMatch(defaultSql, /DELETE\s+FROM\s+`proj\.cdc\.bsad`\s+WHERE\s+TRUE/i);

    // 2. Global `--vars=cortex_full_refresh=true` triggers transactional full reload on ungoverned table
    globalThis.dataform = { projectConfig: { vars: { cortex_full_refresh: "true" } } };
    const globalRefreshSql = sapCdc.generateIncrementalMergeScript(mockCtx, baseConfig);
    assert.doesNotMatch(globalRefreshSql, /\bMERGE\s+`proj\.cdc\.bsad`\s+T\b/);
    assert.match(globalRefreshSql, /DELETE\s+FROM\s+`proj\.cdc\.bsad`\s+WHERE\s+TRUE;/);
    assert.match(globalRefreshSql, /INSERT\s+INTO\s+`proj\.cdc\.bsad`/);
    assert.match(globalRefreshSql, /CREATE\s+OR\s+REPLACE\s+TABLE\s+`proj\.cdc\.bsad`/);
    assert.match(globalRefreshSql, /ALTER\s+TABLE\s+`proj\.cdc\.bsad`\s+SET\s+OPTIONS/);

    // 3. Table-scoped `--vars=cortex_full_refresh=ekko;bsad` reloads `bsad` while leaving `vbak` on MERGE
    globalThis.dataform = { projectConfig: { vars: { cortex_full_refresh: "ekko;bsad" } } };
    const scopedMatchSql = sapCdc.generateIncrementalMergeScript(mockCtx, baseConfig);
    assert.doesNotMatch(scopedMatchSql, /\bMERGE\s+`proj\.cdc\.bsad`\s+T\b/);
    assert.match(scopedMatchSql, /DELETE\s+FROM\s+`proj\.cdc\.bsad`\s+WHERE\s+TRUE;/);

    const scopedNonMatchSql = sapCdc.generateIncrementalMergeScript(mockCtx, {
      ...baseConfig,
      table_name: "vbak",
      target_ref: "`proj.cdc.vbak`",
      source_ref: "`proj.raw.vbak`",
    });
    assert.match(scopedNonMatchSql, /\bMERGE\s+`proj\.cdc\.vbak`\s+T\b/);
  } finally {
    if (prevDataform === undefined) {
      delete globalThis.dataform;
    } else {
      globalThis.dataform = prevDataform;
    }
  }
});

test("buildBlockingChecksSql renders one raising check per blocking assertion", () => {
  const checks = [
    { assertionName: "erp_vbak_assert_non_null_vbeln", query: "SELECT * FROM `t` WHERE `vbeln` IS NULL" },
    { assertionName: "erp_vbak_assert_it's\\custom", query: "SELECT 1" },
  ];

  // Without a drop target (inside a transaction, where a rollback undoes the load).
  assert.equal(
    assertionHelper.buildBlockingChecksSql(checks),
    [
      "  -- Blocking Assertion Check: erp_vbak_assert_non_null_vbeln",
      "  IF EXISTS (",
      "    SELECT 1 FROM (",
      "SELECT * FROM `t` WHERE `vbeln` IS NULL",
      "    ) LIMIT 1",
      "  ) THEN",
      "    RAISE USING MESSAGE = 'Blocking assertion failed: erp_vbak_assert_non_null_vbeln';",
      "  END IF;",
      "",
      "  -- Blocking Assertion Check: erp_vbak_assert_it's\\custom",
      "  IF EXISTS (",
      "    SELECT 1 FROM (",
      "SELECT 1",
      "    ) LIMIT 1",
      "  ) THEN",
      // The message is a single-quoted literal: backslash and quote are escaped.
      "    RAISE USING MESSAGE = 'Blocking assertion failed: erp_vbak_assert_it\\'s\\\\custom';",
      "  END IF;",
    ].join("\n")
  );
  assert.equal(assertionHelper.buildBlockingChecksSql(checks, null), assertionHelper.buildBlockingChecksSql(checks));

  // With a drop-on-failure target (a first load that created the table outside a transaction).
  assert.equal(
    assertionHelper.buildBlockingChecksSql(checks.slice(0, 1), "`proj.cdc.vbak`"),
    [
      "  -- Blocking Assertion Check: erp_vbak_assert_non_null_vbeln",
      "  IF EXISTS (",
      "    SELECT 1 FROM (",
      "SELECT * FROM `t` WHERE `vbeln` IS NULL",
      "    ) LIMIT 1",
      "  ) THEN",
      "      DROP TABLE IF EXISTS `proj.cdc.vbak`;",
      "    RAISE USING MESSAGE = 'Blocking assertion failed: erp_vbak_assert_non_null_vbeln';",
      "  END IF;",
    ].join("\n")
  );

  assert.equal(assertionHelper.buildBlockingChecksSql([]), "");
  assert.equal(assertionHelper.buildBlockingChecksSql(null, "`proj.cdc.vbak`"), "");
  assert.equal(assertionHelper.buildBlockingChecksSql(undefined), "");
});

test("sap_cdc.generateIncrementalMergeScript renders its blocking checks with buildBlockingChecksSql", () => {
  const sapCdc = require("../../src/data_modules/cortex/includes/sap_cdc.js");
  const mockCtx = { ref: (...parts) => `\`proj.${parts.join(".")}\`` };
  const assertions = {
    enabled: true,
    standardRules: [
      { assertionName: "erp_vbak_assert_non_null_vbeln", ruleType: "non_null", columns: ["vbeln"], blocking: true },
    ],
  };
  const config = {
    table_name: "vbak",
    target_ref: "`proj.cdc.vbak`",
    source_ref: "`proj.raw.vbak`",
    keys: ["mandt", "vbeln"],
    columns: ["mandt", "vbeln", "erdat"],
    module_config: { targetDatasetId: "cdc" },
    assertions,
  };
  const checks = assertionHelper.getBlockingAssertionQueries(
    mockCtx,
    { tableName: "vbak", assertions },
    config.module_config,
    config.keys,
    config.target_ref
  );
  assert.equal(checks.length, 1);

  for (const isCdc of [true, false]) {
    const script = sapCdc.generateIncrementalMergeScript(mockCtx, { ...config, is_cdc: isCdc });
    // Inside the transaction the check only raises; on the first load it also drops the table.
    assert.ok(script.includes(`${assertionHelper.buildBlockingChecksSql(checks)}\n\n  COMMIT TRANSACTION;`), `cdc=${isCdc}`);
    assert.ok(script.includes(`${assertionHelper.buildBlockingChecksSql(checks, "`proj.cdc.vbak`")}\n  ELSE`), `cdc=${isCdc}`);
  }
});

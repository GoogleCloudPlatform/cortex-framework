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

const publisher = require("../../src/dataform_includes/publisher.js");
const blocking_assertions = require("../../src/dataform_includes/blocking_assertions.js");
const incremental = require("../../src/dataform_includes/incremental.js");

/**
 * Minimal stand-in for a Dataform table context: records ref() and dependencies()
 * calls and exposes a few of the other context methods so inheritance through the
 * gate's Object.create(ctx) proxy can be checked.
 */
function fakeContext() {
  const ctx = {
    refs: [],
    deps: [],
    ref(...args) {
      this.refs.push(args);
      return `\`${args.join(".")}\``;
    },
    dependencies(value) {
      this.deps.push(value);
      return "";
    },
    self() {
      return "`proj.ds.me`";
    },
    incremental() {
      return true;
    },
    when(cond, a, b = "") {
      return cond ? a : b;
    },
  };
  return ctx;
}

/**
 * Minimal stand-in for a Dataform OperationContext (`operate()`): omits `incremental()`
 * matching `@dataform/core` 3.0.59 `OperationContext`.
 */
function fakeOperationContext() {
  return {
    refs: [],
    deps: [],
    ref(...args) {
      this.refs.push(args);
      return `\`${args.join(".")}\``;
    },
    dependencies(value) {
      this.deps.push(value);
      return "";
    },
    self() {
      return "`proj.ds.me`";
    },
    when(cond, a, b = "") {
      return cond ? a : b;
    },
  };
}


/** config.js-shaped object from [dataset, table, assertionName] triples (see test_blocking_assertions.js). */
function configWith(triples) {
  const config = { product: {}, blockingAssertions: [] };
  for (const [datasetId, tableName, assertionName] of triples) {
    const moduleId = `module_${datasetId}`;
    config.product[moduleId] = { targetDatasetId: datasetId };
    let record = config.blockingAssertions.find(
      (r) => r.moduleId === moduleId && r.tableName === tableName
    );
    if (!record) {
      record = { category: "product", moduleId, tableName, assertionNames: [] };
      config.blockingAssertions.push(record);
    }
    record.assertionNames.push(assertionName);
  }
  return config;
}

// Start every test from an empty map: the gate is under test here, not the config.js load.
test.beforeEach(() => blocking_assertions.load({}));
test.afterEach(() => {
  blocking_assertions.reset();
  delete global.publish;
  delete global.operate;
});

// --- gate ------------------------------------------------------------------------------

test("gate returns non-function queries unchanged", () => {
  assert.equal(publisher.gate("SELECT 1"), "SELECT 1");
  assert.equal(publisher.gate(undefined), undefined);
});

test("gate runs the blocking-assertion hook for every ref and keeps the SQL", () => {
  blocking_assertions.load(
    configWith([
      ["ds_found", "vbak", "vbak_assert_non_null_vbeln"],
      ["ds_found", "vbak", "vbak_assert_unique_key"],
      ["ds_found", "vbap", "vbap_assert_non_null_posnr"],
    ])
  );

  const ctx = fakeContext();
  const sql = publisher.gate(
    (c) => `SELECT * FROM ${c.ref("ds_found", "vbak")} JOIN ${c.ref("ds_found", "likp")}`
  )(ctx);

  assert.equal(sql, "SELECT * FROM `ds_found.vbak` JOIN `ds_found.likp`");
  assert.deepEqual(ctx.refs, [["ds_found", "vbak"], ["ds_found", "likp"]]);
  assert.deepEqual(ctx.deps, ["vbak_assert_non_null_vbeln", "vbak_assert_unique_key"]);
});

test("gate leaves tables without blocking assertions alone", () => {
  const ctx = fakeContext();
  publisher.gate((c) => c.ref("ds", "plain"))(ctx);
  assert.deepEqual(ctx.deps, []);
});

test("gated context inherits every other context method from the real context", () => {
  const ctx = fakeContext();
  const sql = publisher.gate(
    (c) => `${c.self()} ${c.incremental()} ${c.when(c.incremental(), "INC", "FULL")}`
  )(ctx);
  assert.equal(sql, "`proj.ds.me` true INC");
});

test("gate calls the real ctx.ref so Dataform still records the table dependency itself", () => {
  const ctx = fakeContext();
  let seen;
  publisher.gate((c) => {
    seen = c;
    return c.ref("ds", "t");
  })(ctx);

  assert.notEqual(seen, ctx);
  assert.equal(Object.getPrototypeOf(seen), ctx);
  assert.deepEqual(ctx.refs, [["ds", "t"]]);
});

test("gate passes the real context and the raw ref arguments to the hooks", () => {
  blocking_assertions.load(configWith([["ds", "orders", "orders_assert_a"]]));
  const ctx = fakeContext();

  publisher.gate((c) => c.ref({ schema: "ds", name: "orders" }))(ctx);

  // The hook resolved the object-form ref and declared the dependency on the real ctx.
  assert.deepEqual(ctx.deps, ["orders_assert_a"]);
});

// --- publish wrapper ---------------------------------------------------------------------

/** Fake Dataform publish(): returns a chainable action that stores contextables. */
function installFakePublish(log) {
  global.publish = (name, config) => {
    const action = {
      name,
      config,
      stored: {},
      query(q) {
        this.stored.query = q;
        return this;
      },
      preOps(q) {
        this.stored.preOps = q;
        return this;
      },
      postOps(q) {
        this.stored.postOps = q;
        return this;
      },
    };
    log.push({ name, config });
    if (typeof config === "function") {
      action.query(config);
    }
    return action;
  };
}

test("publish forwards name and config to Dataform's publish unchanged and returns the action", () => {
  const log = [];
  installFakePublish(log);
  const config = { type: "table", schema: "ds", name: "orders" };

  const action = publisher.publish("mod_orders", config);

  assert.deepEqual(log, [{ name: "mod_orders", config }]);
  assert.equal(action.name, "mod_orders");
  assert.equal(action.config, config);
  assert.equal(action.query(() => ""), action, "query() keeps chaining");
  assert.equal(action.preOps(() => ""), action, "preOps() keeps chaining");
  assert.equal(action.postOps(() => ""), action, "postOps() keeps chaining");
});

test("publish gates query, preOps and postOps", () => {
  installFakePublish([]);
  blocking_assertions.load(configWith([["ds", "parent", "parent_assert_a"]]));

  const action = publisher
    .publish("child", { type: "table" })
    .preOps((c) => `DECLARE x DEFAULT (SELECT 1 FROM ${c.ref("ds", "parent")})`)
    .query((c) => `SELECT * FROM ${c.ref("ds", "parent")}`)
    .postOps((c) => `DELETE FROM ${c.ref("ds", "parent")} WHERE FALSE`);

  for (const method of ["preOps", "query", "postOps"]) {
    const ctx = fakeContext();
    const out = action.stored[method](ctx);
    assert.match(out, /`ds\.parent`/, `${method} SQL still rendered`);
    assert.deepEqual(ctx.deps, ["parent_assert_a"], `${method} gated`);
  }
});

test("publish gates a query handed directly as the second argument", () => {
  installFakePublish([]);
  blocking_assertions.load(configWith([["ds", "parent", "parent_assert_a"]]));

  const action = publisher.publish("child_view", (c) => `SELECT * FROM ${c.ref("ds", "parent")}`);
  const ctx = fakeContext();
  assert.equal(action.stored.query(ctx), "SELECT * FROM `ds.parent`");
  assert.deepEqual(ctx.deps, ["parent_assert_a"]);
});

test("publish passes a plain SQL string through to query() untouched", () => {
  installFakePublish([]);
  const action = publisher.publish("static", { type: "view" }).query("SELECT 1");
  assert.equal(action.stored.query, "SELECT 1");
});

test("publish fails loudly when Dataform's publish is unavailable", () => {
  delete global.publish;
  assert.throws(() => publisher.publish("x", { type: "table" }), /publish\(\) function is not available/);
});

// --- operate wrapper ---------------------------------------------------------------------

/** Fake Dataform operate(): returns a chainable Operation action that stores queries. */
function installFakeOperate(log) {
  global.operate = (name, config) => {
    const action = {
      name,
      config,
      stored: {},
      queries(q) {
        this.stored.queries = q;
        return this;
      },
      hasOutput(val) {
        this.stored.hasOutput = val;
        return this;
      },
      database(val) {
        this.stored.database = val;
        return this;
      },
      schema(val) {
        this.stored.schema = val;
        return this;
      },
      tags(val) {
        this.stored.tags = val;
        return this;
      },
      columns(val) {
        if (!Array.isArray(val)) {
          throw new TypeError("e.map is not a function");
        }
        this.stored.columns = val;
        return this;
      },
      dependencies(val) {
        this.stored.dependencies = [...(this.stored.dependencies || []), ...(Array.isArray(val) ? val : [val])];
        return this;
      },
    };
    log.push({ name, config });
    if (config !== undefined && (typeof config !== "object" || config === null)) {
      action.queries(config);
    }
    return action;
  };
}

test("operate forwards name and config to Dataform's operate unchanged and returns the action", () => {
  const log = [];
  installFakeOperate(log);
  const config = {
    type: "operations",
    hasOutput: true,
    database: "proj",
    schema: "ds",
    tags: ["sap", "ecc"],
  };

  const action = publisher.operate("mara", config);

  assert.deepEqual(log, [{ name: "mara", config }]);
  assert.equal(action.name, "mara");
  assert.equal(action.config, config);
  assert.equal(action.queries(() => ""), action, "queries() keeps chaining");
  assert.equal(action.hasOutput(true), action, "hasOutput() keeps chaining");
});

test("operate gates queries() across chained calls and multi-statement arrays", () => {
  installFakeOperate([]);
  blocking_assertions.load(configWith([["ds_raw", "parent", "parent_assert_a"]]));

  const action = publisher
    .operate("mara", { type: "operations", hasOutput: true, schema: "ds" })
    .queries((c) => [
      `CREATE OR REPLACE TABLE ${c.self()} AS SELECT * FROM ${c.ref("ds_raw", "parent")}`,
      `ALTER TABLE ${c.self()} SET OPTIONS (description="MARA")`,
    ]);

  const ctx = fakeOperationContext();
  const out = action.stored.queries(ctx);
  assert.deepEqual(out, [
    "CREATE OR REPLACE TABLE `proj.ds.me` AS SELECT * FROM `ds_raw.parent`",
    'ALTER TABLE `proj.ds.me` SET OPTIONS (description="MARA")',
  ]);
  assert.deepEqual(ctx.deps, ["parent_assert_a"]);
});

test("operate gates a contextable query handed directly as the second argument", () => {
  installFakeOperate([]);
  blocking_assertions.load(configWith([["ds", "parent", "parent_assert_a"]]));

  const action = publisher.operate(
    "cleanup_op",
    (c) => `DELETE FROM ${c.ref("ds", "parent")} WHERE FALSE`
  );
  const ctx = fakeOperationContext();
  assert.equal(action.stored.queries(ctx), "DELETE FROM `ds.parent` WHERE FALSE");
  assert.deepEqual(ctx.deps, ["parent_assert_a"]);
});

test("operate passes static SQL string and array inputs through to queries() untouched", () => {
  const log = [];
  installFakeOperate(log);

  const strAction = publisher.operate("static_str", "SELECT 1");
  assert.equal(strAction.stored.queries, "SELECT 1");

  const arrAction = publisher.operate("static_arr", ["SELECT 1", "SELECT 2"]);
  assert.deepEqual(arrAction.stored.queries, ["SELECT 1", "SELECT 2"]);
  // Neither static string nor static array is forwarded as an OperationConfig object.
  assert.deepEqual(log, [
    { name: "static_str", config: undefined },
    { name: "static_arr", config: undefined },
  ]);
});

test("operate fails loudly when Dataform's operate is unavailable", () => {
  delete global.operate;
  assert.throws(
    () => publisher.operate("x", { type: "operations", hasOutput: true }),
    /operate\(\) function is not available/
  );
});

test("publisher exposes only the entry points, not feature internals", () => {
  assert.deepEqual(Object.keys(publisher).sort(), ["gate", "operate", "publish"]);
});

test("publish intercepts RLS-governed type: 'table' models via operate().hasOutput(true) for zero-fail-open refresh", () => {
  const opLog = [];
  installFakeOperate(opLog);
  blocking_assertions.load(configWith([["ds", "entitlements", "ent_assert_1"]]));

  const tagUri = "projects/p/locations/us/taxonomies/1/policyTags/2";
  const action = publisher
    .publish("mod_sales_orders", {
      type: "table",
      name: "sales_orders",
      schema: "rep_ds",
      database: "rep_proj",
      description: 'Sales Orders "VIP"',
      columns: {
        vbeln: "Order",
        smtp_addr: "Email",
      },
      bigquery: {
        partitionBy: "DATE(erdat)",
        clusterBy: ["vkorg"],
      },
      security: {
        columnTags: {
          smtp_addr: tagUri,
        },
        clearedColumnTags: ["vbeln"],
        rowAccessPolicies: [
          {
            name: "vkorg_policy",
            grantees: ["group:emea@example.com", "serviceAccount:sa@proj.iam.gserviceaccount.com"],
            filterPredicate: 'vkorg IN (SELECT vkorg FROM ${ref("ds", "entitlements")})',
          },
        ],
        droppedRowAccessPolicies: ["old_policy"],
      },
    })
    .preOps(() => ["SELECT 'pre_1';", "SELECT 'pre_2';"])
    .query(
      (ctx) =>
        `SELECT * FROM ${ctx.ref("ds", "vbak")}${ctx.when(ctx.incremental(), " WHERE FALSE", "")}`
    )
    .postOps(() => "SELECT 'user_post';");

  assert.equal(opLog.length, 1);
  assert.equal(opLog[0].name, "sales_orders");
  assert.deepEqual(opLog[0].config.columns, {
    vbeln: { description: "Order", bigqueryPolicyTags: [] },
    smtp_addr: { description: "Email", bigqueryPolicyTags: [tagUri] },
  });

  const ctx = fakeOperationContext();
  assert.equal("incremental" in ctx, false, "OperationContext omits incremental()");
  const script = action.stored.queries(ctx);

  assert.equal(script.includes("policy_tags"), false);
  const preIdx = script.indexOf("SELECT 'pre_1';\n\nSELECT 'pre_2';");
  const declareIdx = script.indexOf("BEGIN\n  DECLARE _cortex_target_type STRING DEFAULT NULL;");
  assert.ok(preIdx >= 0);
  assert.ok(declareIdx > preIdx, "Main refresh BEGIN block must execute after preOps");
  assert.ok(script.includes("DROP VIEW IF EXISTS `proj.ds.me`;"), "view->table migration drops view");
  assert.ok(script.includes("GENERATE_UUID()"), "schema probe must be uniquely named per invocation");

  // Day-0 cold start creates 0-row WHERE FALSE table, attaches RLS policies, then INSERTs
  const coldCreateIdx = script.indexOf("CREATE TABLE `proj.ds.me`");
  const coldWhereFalseIdx = script.indexOf(") WHERE FALSE;");
  const coldPolicyIdx = script.indexOf("CREATE OR REPLACE ROW ACCESS POLICY `vkorg_policy`");
  const coldInsertIdx = script.indexOf("INSERT INTO `proj.ds.me`\n    SELECT * FROM `ds.vbak`;");
  assert.ok(coldCreateIdx > declareIdx);
  assert.ok(coldWhereFalseIdx > coldCreateIdx);
  assert.ok(coldPolicyIdx > coldWhereFalseIdx, "Day-0 RLS policy must attach before initial INSERT");
  assert.ok(coldInsertIdx > coldPolicyIdx);
  assert.ok(script.includes("PARTITION BY DATE(erdat)\n    CLUSTER BY `vkorg`"));

  // Day-2+ syncs schema via INFORMATION_SCHEMA.COLUMNS and inserts by explicit column name
  assert.ok(
    script.includes("CREATE TEMP TABLE _cortex_refresh_staging AS\n        SELECT * FROM `ds.vbak`;")
  );
  assert.ok(script.includes('ADD COLUMN IF NOT EXISTS `%s` %s'));
  assert.ok(script.includes('DROP COLUMN IF EXISTS `%s`'));
  assert.ok(script.includes("BEGIN TRANSACTION;\n          DELETE FROM `proj.ds.me` WHERE TRUE;"));
  assert.ok(
    script.includes(
      '"INSERT INTO `proj.ds.me` (%s) SELECT %s FROM _cortex_refresh_staging",\n            _cortex_col_list,\n            _cortex_col_list'
    )
  );
  assert.equal(/EXCEPTION\s+WHEN\s+ERROR\s+THEN\s+DECLARE\b/i.test(script), false);
  assert.equal(script.includes("@@in_transaction"), false);
  assert.ok(script.includes('description="""Sales Orders \\"VIP\\""""'));
  assert.ok(script.includes('ALTER COLUMN `smtp_addr` SET OPTIONS (description="""Email""")'));
  assert.ok(script.includes('ALTER COLUMN `vbeln` SET OPTIONS (description="""Order""")'));
  const day2CreateIdx = script.lastIndexOf("CREATE OR REPLACE ROW ACCESS POLICY `vkorg_policy`");
  const day2DropIdx = script.lastIndexOf("DROP ROW ACCESS POLICY IF EXISTS `old_policy`");
  const day2DropColIdx = script.indexOf('DROP COLUMN IF EXISTS `%s`');
  const alterIdx = script.indexOf('ALTER TABLE `proj.ds.me` SET OPTIONS (description=');
  const userPostIdx = script.indexOf("SELECT 'user_post';");
  assert.ok(day2CreateIdx > coldInsertIdx);
  assert.ok(day2DropIdx > day2CreateIdx, "Active RLS policy must be created BEFORE stale policy is dropped");
  assert.ok(day2DropColIdx > day2DropIdx, "Stale RLS policies must drop before removed columns are dropped");
  assert.ok(alterIdx > day2DropColIdx, "RLS DDL must execute BEFORE non-security ALTER TABLE metadata");
  assert.ok(userPostIdx > alterIdx);
  // `${ref("ds", "entitlements")}` inside the RLS predicate is resolved via gated ctx.ref()
  assert.deepEqual(ctx.deps, ["ent_assert_1"]);
  assert.ok(action);
});

test("publish intercepts CLS-only type: 'table' and governed type: 'incremental' models via operate().hasOutput(true)", () => {
  const pubLog = [];
  const opLog = [];
  installFakePublish(pubLog);
  installFakeOperate(opLog);
  blocking_assertions.load(configWith([["sfdc_raw", "Account", "acc_assert_1"]]));

  const tagUri = "projects/p/locations/us/taxonomies/1/policyTags/2";

  // 1. CLS-only type: "table" is routed through operate().hasOutput(true) to preserve policyTags
  const clsTableOp = publisher
    .publish("cls_only_table", {
      type: "table",
      schema: "rep_ds",
      database: "rep_proj",
      columns: { Email: "Contact Email" },
      security: {
        columnTags: { Email: tagUri },
      },
    })
    .query((ctx) => `SELECT Email FROM ${ctx.ref("sfdc_raw", "Account")}`);

  // 2. Governed type: "incremental" is routed through operate().hasOutput(true) with EXTEND + MERGE
  const incRlsOp = publisher
    .publish("sfdc_account", {
      type: "incremental",
      schema: "sfdc_cdc",
      database: "rep_proj",
      onSchemaChange: "EXTEND",
      uniqueKey: ["Id"],
      columns: { Id: "Account ID", Email: "Contact Email" },
      security: {
        columnTags: { Email: tagUri },
        rowAccessPolicies: [
          {
            name: "region_rls",
            grantees: ["group:amer@example.com"],
            filterPredicate: "Region__c = 'AMER'",
          },
        ],
      },
    })
    .query(
      (ctx) =>
        `SELECT Id, Email FROM ${ctx.ref("sfdc_raw", "Account")}${ctx.when(
          ctx.incremental(),
          ` WHERE SystemModstamp >= (SELECT MAX(SystemModstamp) FROM ${ctx.self()})`,
          ""
        )}`
    )
    .postOps(() => "SELECT 'custom_after_inc';");

  assert.equal(pubLog.length, 0, "governed table & incremental models must not hit native publish()");
  assert.equal(opLog.length, 2);

  const clsScript = clsTableOp.stored.queries(fakeOperationContext());
  assert.ok(clsScript.includes("DELETE FROM `proj.ds.me` WHERE TRUE;"));

  const incCtx = fakeOperationContext();
  const incScript = incRlsOp.stored.queries(incCtx);
  assert.equal(incScript.includes("CREATE OR REPLACE TABLE `proj.ds.me`"), false);
  // Cold start uses non-incremental query (no SystemModstamp watermark filter) and attaches RLS before INSERT
  const coldSection = incScript.slice(0, incScript.indexOf("\n  ELSE\n"));
  assert.equal(coldSection.includes("SystemModstamp >="), false);
  assert.ok(
    coldSection.indexOf("CREATE TABLE `proj.ds.me`") <
      coldSection.indexOf("CREATE OR REPLACE ROW ACCESS POLICY `region_rls`")
  );
  assert.ok(
    coldSection.indexOf("CREATE OR REPLACE ROW ACCESS POLICY `region_rls`") <
      coldSection.indexOf("INSERT INTO `proj.ds.me`")
  );
  // Day-2+ incremental branch runs RLS BEFORE MERGE, uses watermark filter, and enforces EXTEND
  const day2Section = incScript.slice(incScript.indexOf("\n  ELSE\n"));
  assert.ok(day2Section.includes("WHERE SystemModstamp >= (SELECT MAX(SystemModstamp) FROM `proj.ds.me`)"));
  assert.ok(day2Section.includes("Column removals are not allowed when onSchemaChange = 'EXTEND'"));
  const day2RlsIdx = day2Section.indexOf("CREATE OR REPLACE ROW ACCESS POLICY `region_rls`");
  const day2MergeIdx = day2Section.indexOf(
    "MERGE `proj.ds.me` T USING _cortex_refresh_staging S ON T.`Id` = S.`Id`"
  );
  assert.ok(day2RlsIdx > 0 && day2RlsIdx < day2MergeIdx, "Day-2 RLS must attach BEFORE MERGE commits");
  assert.ok(incScript.includes("SELECT 'custom_after_inc';"));
  assert.deepEqual(incCtx.deps, ["acc_assert_1"], "duplicate ctx.ref across cold/inc passes must deduplicate");

  // 3. onSchemaChange: 'IGNORE' filters MERGE/INSERT columns to existing target columns;
  //    branch preOps see incremental() === false on cold start and true on Day 2;
  //    requirePartitionFilter + partitionExpirationDays emit OPTIONS and partition-safe DELETE.
  const ignoreOp = publisher
    .publish("custom_ignore_inc", {
      type: "incremental",
      schema: "rep_ds",
      uniqueKey: ["id"],
      bigquery: {
        partitionBy: "DATE(event_ts)",
        requirePartitionFilter: true,
        partitionExpirationDays: 60,
      },
      security: { columnTags: { email: tagUri } },
    })
    .preOps((c) =>
      c.when(
        c.incremental(),
        `DECLARE wm TIMESTAMP DEFAULT (SELECT MAX(event_ts) FROM ${c.self()});`,
        "DECLARE wm TIMESTAMP DEFAULT TIMESTAMP('1970-01-01');"
      )
    )
    .query(() => "SELECT id, email, event_ts FROM `raw.events`");
  const ignoreSql = ignoreOp.stored.queries(fakeOperationContext());
  assert.ok(
    ignoreSql.includes("WHERE LOWER(c.column_name) IN UNNEST(_cortex_target_cols)"),
    "IGNORE mode must intersect staged columns with existing target columns"
  );
  assert.ok(ignoreSql.includes("require_partition_filter = TRUE, partition_expiration_days = 60"));
  const ignoreCold = ignoreSql.slice(0, ignoreSql.indexOf("\n  ELSE\n"));
  const ignoreDay2 = ignoreSql.slice(ignoreSql.indexOf("\n  ELSE\n"));
  assert.ok(ignoreCold.includes("TIMESTAMP('1970-01-01')"));
  assert.equal(ignoreCold.includes("SELECT MAX(event_ts)"), false);
  assert.ok(ignoreDay2.includes("SELECT MAX(event_ts) FROM `proj.ds.me`"));

  // 4. cortex_full_refresh variable triggers zero-fail-open full rebuild on governed incremental
  const fullRebuildOp = publisher
    .publish("sfdc_contact", {
      type: "incremental",
      schema: "sfdc_cdc",
      uniqueKey: ["Id"],
      onSchemaChange: "EXTEND",
      vars: { cortex_full_refresh: "other_tbl;sfdc_contact" },
      bigquery: { partitionBy: "DATE(SystemModstamp)", requirePartitionFilter: true },
      security: { columnTags: { Email: tagUri } },
    })
    .query(
      (c) =>
        `SELECT Id, Email, SystemModstamp FROM \`raw.Contact\`${c.when(
          c.incremental(),
          " WHERE SystemModstamp >= TIMESTAMP('2025-01-01')",
          ""
        )}`
    );
  const fullRebuildSql = fullRebuildOp.stored.queries(fakeOperationContext());
  assert.equal(fullRebuildSql.includes("2025-01-01"), false, "full refresh uses non-incremental query");
  assert.ok(
    fullRebuildSql.includes(
      "DELETE FROM `proj.ds.me` WHERE `SystemModstamp` IS NOT NULL OR `SystemModstamp` IS NULL;"
    )
  );
  assert.ok(fullRebuildSql.includes("DROP COLUMN IF EXISTS `%s`"));
});

test("publish attaches teardown postOps and chains user postOps on un-governed teardown incremental models", () => {
  const pubLog = [];
  installFakePublish(pubLog);
  blocking_assertions.load({});

  const action = publisher
    .publish("sfdc_account_teardown", {
      type: "incremental",
      schema: "sfdc_cdc",
      columns: {
        Id: "Account ID",
        Email: "Contact Email",
      },
      security: {
        droppedRowAccessPolicies: ["legacy_rls"],
        clearedColumnTags: ["Email"],
      },
    })
    .query(() => "SELECT Id, Email FROM raw.Account")
    .postOps(() => "SELECT 'custom_after_security';");

  const ctx = fakeContext();
  assert.equal("security" in pubLog[0].config, false, "security must be stripped before Dataform publish()");
  const postOpsStmts = action.stored.postOps(ctx);
  assert.ok(Array.isArray(postOpsStmts), "attachSecurityPostOps must return Array<string>");
  const postOpsJoined = postOpsStmts.join("\n");
  assert.ok(
    postOpsJoined.includes("DROP ALL ROW ACCESS POLICIES ON `proj.ds.me`;"),
    "Transitioning to zero active RLS policies must emit DROP ALL ROW ACCESS POLICIES directly"
  );
  assert.equal(postOpsJoined.includes("DROP ROW ACCESS POLICY IF EXISTS `legacy_rls`"), false);
  assert.equal(postOpsJoined.includes("policy_tags"), false);
  assert.ok(postOpsStmts.includes("SELECT 'custom_after_security';"));
});

test("publish skips table security interception and strips security on default and explicit views", () => {
  const pubLog = [];
  const opLog = [];
  installFakePublish(pubLog);
  installFakeOperate(opLog);
  blocking_assertions.load({});

  const security = {
    columnTags: { Email: "projects/p/locations/us/taxonomies/1/policyTags/2" },
    rowAccessPolicies: [
      {
        name: "region_rls",
        grantees: ["group:amer@example.com"],
        filterPredicate: "Region__c = 'AMER'",
      },
    ],
  };

  const implicitView = publisher
    .publish("implicit_view", {
      schema: "ds",
      columns: { Email: "Email addr" },
      security,
    })
    .query(() => "SELECT Email FROM raw.Users");

  const explicitView = publisher
    .publish("explicit_view", {
      type: "view",
      schema: "ds",
      columns: { Email: "Email addr" },
      security,
    })
    .query(() => "SELECT Email FROM raw.Users");

  assert.equal(opLog.length, 0, "views must never convert to operate()");
  assert.equal(pubLog.length, 2);
  for (const entry of pubLog) {
    assert.equal("security" in entry.config, false, "security must be stripped on views");
    assert.equal(entry.config.columns.Email, "Email addr", "view columns must not receive table policy tags");
  }
  assert.equal(implicitView.stored.postOps, undefined, "implicit view must not attach table RLS postOps");
  assert.equal(explicitView.stored.postOps, undefined, "explicit view must not attach table RLS postOps");
});

test("publish ensures trailing semicolons on preOps and postOps statements", () => {
  const pubLog = [];
  const opLog = [];
  installFakePublish(pubLog);
  installFakeOperate(opLog);
  blocking_assertions.load({});

  const rlsOp = publisher
    .publish("rls_table_no_semi", {
      type: "table",
      schema: "ds",
      security: {
        rowAccessPolicies: [
          {
            name: "rls_pol",
            grantees: ["group:all@example.com"],
            filterPredicate: "TRUE",
          },
        ],
      },
    })
    .preOps(() => ["SELECT 'pre_1'", "SELECT 'pre_2';"])
    .query(() => "SELECT 1 AS id")
    .postOps(() => "SELECT 'post_no_semi'");

  const opScript = rlsOp.stored.queries(fakeOperationContext());
  assert.ok(opScript.includes("SELECT 'pre_1';"));
  assert.ok(opScript.includes("SELECT 'pre_2';"));
  assert.ok(opScript.includes("SELECT 'post_no_semi';"));

  const incAction = publisher
    .publish("inc_table_no_semi", {
      type: "incremental",
      schema: "ds",
      security: {
        droppedRowAccessPolicies: ["old_rls"],
      },
    })
    .query(() => "SELECT 1 AS id")
    .postOps(() => ["SELECT 'inc_post_1'", "SELECT 'inc_post_2';"]);

  const incStmts = incAction.stored.postOps(fakeContext());
  assert.ok(Array.isArray(incStmts));
  assert.ok(incStmts.every(s => s.endsWith(";")), "every postOps statement must end with ';'");
  assert.ok(incStmts.includes("SELECT 'inc_post_1';"));
  assert.ok(incStmts.includes("SELECT 'inc_post_2';"));
});

test("governed and native incremental MERGE honor cortex_partition_filter_mode, lookbackMinutes, and requirePartitionFilter", () => {
  const publish_config = require("../../src/dataform_includes/publish_config.js");
  installFakePublish([]);
  installFakeOperate([]);
  const hadDataform = Object.prototype.hasOwnProperty.call(global, "dataform");
  const prevDataform = global.dataform;

  const moduleCfg = { targetProjectId: "proj", targetDatasetId: "ds" };
  const baseTableCfg = {
    tableName: "gov_pruned",
    partitionDetails: { column: "budat", partitionType: "time", dataType: "DATE" },
    lookbackMinutes: 720,
    bigquery: {
      updatePartitionFilter: "budat >= DATE '2026-01-01'\nAND T.budat <= DATE '2026-12-31'",
    },
    security: {
      rowAccessPolicies: [
        {
          name: "rls_pol",
          grantees: ["group:all@example.com"],
          filterPredicate: "TRUE",
        },
      ],
    },
  };

  try {
    delete global.dataform;
    const enabledCfg = publish_config.getPublishConfig("incremental", baseTableCfg, moduleCfg, ["id"]);
    const enabledOp = publisher
      .publish("mod_gov_pruned", enabledCfg)
      .query(
        (ctx) =>
          `SELECT 1 AS id, DATE '2026-01-02' AS budat, '1000' AS bukrs FROM src ` +
          `${ctx.when(ctx.incremental(), `WHERE ${incremental.getFilter(ctx, ["src"])}`, "")}`
      );
    const enabledScript = enabledOp.stored.queries(fakeOperationContext());
    assert.match(
      enabledScript,
      /AND T\.budat >= DATE '2026-01-01'\\nAND T\.budat <= DATE '2026-12-31'/,
      "governed MERGE should include updatePartitionFilter with escaped newline inside FORMAT literal"
    );
    assert.match(enabledScript, /INTERVAL 720 MINUTE/, "tableConfig.lookbackMinutes propagated");

    // Runtime vars.cortex_lookback_minutes > 0 auto-suppresses updatePartitionFilter on governed models.
    global.dataform = { projectConfig: { vars: { cortex_lookback_minutes: "10080" } } };
    const lbSuppressedCfg = publish_config.getPublishConfig("incremental", baseTableCfg, moduleCfg, ["id"]);
    const lbSuppressedOp = publisher
      .publish("mod_gov_lb_suppressed", lbSuppressedCfg)
      .query(
        (ctx) =>
          `SELECT 1 AS id, DATE '2026-01-02' AS budat, '1000' AS bukrs FROM src ` +
          `${ctx.when(ctx.incremental(), `WHERE ${incremental.getFilter(ctx, ["src"])}`, "")}`
      );
    const lbSuppressedScript = lbSuppressedOp.stored.queries(fakeOperationContext());
    assert.doesNotMatch(lbSuppressedScript, /AND T\.budat >= DATE '2026-01-01'/);
    assert.match(lbSuppressedScript, /INTERVAL 10080 MINUTE/);

    global.dataform = { projectConfig: { vars: { cortex_partition_filter_mode: "disabled" } } };
    const disabledCfg = publish_config.getPublishConfig("incremental", baseTableCfg, moduleCfg, ["id"]);
    const disabledOp = publisher
      .publish("mod_gov_pruned_disabled", disabledCfg)
      .query(() => "SELECT 1 AS id, DATE '2026-01-02' AS budat, '1000' AS bukrs");
    const disabledScript = disabledOp.stored.queries(fakeOperationContext());
    assert.doesNotMatch(disabledScript, /AND T\.budat >= DATE '2026-01-01'/);

    // Governed incremental with requirePartitionFilter: true emits all-partitions MERGE ON
    // and self-table MAX WHERE filter when updatePartitionFilter is suppressed.
    const rpfGovTableCfg = Object.assign({}, baseTableCfg, {
      bigquery: {
        requirePartitionFilter: true,
        updatePartitionFilter: "budat >= DATE '2026-01-01'",
      },
    });
    const rpfGovCfg = publish_config.getPublishConfig(
      "incremental",
      rpfGovTableCfg,
      moduleCfg,
      ["id"]
    );
    const rpfGovOp = publisher
      .publish("mod_gov_rpf_disabled", rpfGovCfg)
      .query(
        (ctx) =>
          `SELECT 1 AS id, DATE '2026-01-02' AS budat FROM src ` +
          `${ctx.when(ctx.incremental(), `WHERE ${incremental.getFilter(ctx, ["src"])}`, "")}`
      );
    const rpfGovScript = rpfGovOp.stored.queries(fakeOperationContext());
    assert.doesNotMatch(rpfGovScript, /AND T\.budat >= DATE '2026-01-01'/);
    assert.ok(
      rpfGovScript.includes("AND (T.`budat` IS NOT NULL OR T.`budat` IS NULL)"),
      "governed MERGE must satisfy requirePartitionFilter when updatePartitionFilter is suppressed"
    );
    assert.ok(
      rpfGovScript.includes("WHERE (`budat` IS NOT NULL OR `budat` IS NULL)"),
      "incremental.getFilter MAX subquery must satisfy requirePartitionFilter"
    );

    // Direct publisher.publish() callers (bypassing publish_config.js) also strip
    // bigquery.updatePartitionFilter (or substitute all-partitions when requirePartitionFilter is true)
    // under vars.cortex_watermark_override or vars.cortex_partition_filter_mode=disabled without mutating config.
    const pubLog = [];
    installFakePublish(pubLog);
    global.dataform = {
      projectConfig: { vars: { cortex_watermark_override: "2025-01-01T00:00:00Z" } },
    };
    const directNativeCfg = {
      type: "incremental",
      uniqueKey: ["id"],
      lookbackMinutes: 1440,
      bigquery: { updatePartitionFilter: "budat >= DATE '2026-01-01'" },
    };
    const directNativeSnap = JSON.stringify(directNativeCfg);
    const directNativeAction = publisher
      .publish("direct_native", directNativeCfg)
      .query((ctx) => `SELECT 1 AS id FROM src WHERE ${incremental.getFilter(ctx, "recordstamp")}`);
    assert.equal(JSON.stringify(directNativeCfg), directNativeSnap);
    assert.equal("bigquery" in pubLog[0].config, false);
    assert.equal("lookbackMinutes" in pubLog[0].config, false);
    const directNativeSql = directNativeAction.stored.query(fakeContext());
    assert.match(directNativeSql, /LEAST\(\s*TIMESTAMP\('2025-01-01T00:00:00Z'\),/);
    assert.match(directNativeSql, /INTERVAL 1440 MINUTE/);

    // Direct native caller with requirePartitionFilter: true gets all-partitions fallback.
    const directRpfNativeCfg = {
      type: "incremental",
      uniqueKey: ["id"],
      bigquery: {
        partitionBy: "DATE_TRUNC(DATE(budat), MONTH)",
        requirePartitionFilter: true,
        updatePartitionFilter: "budat >= DATE '2026-01-01'",
      },
    };
    const directRpfAction = publisher
      .publish("direct_rpf_native", directRpfNativeCfg)
      .query((ctx) => `SELECT 1 AS id FROM src WHERE ${incremental.getFilter(ctx, "recordstamp")}`);
    assert.equal(
      pubLog[1].config.bigquery.updatePartitionFilter,
      "`budat` IS NOT DISTINCT FROM T.`budat` AND (T.`budat` IS NOT NULL OR T.`budat` IS NULL)"
    );
    const directRpfSql = directRpfAction.stored.query(fakeContext());
    assert.ok(directRpfSql.includes("WHERE (`budat` IS NOT NULL OR `budat` IS NULL)"));

    // Native incremental with requirePartitionFilter: true and NO updatePartitionFilter also gets
    // the all-partitions fallback automatically so BI consumer guardrails do not block ETL merges.
    delete global.dataform;
    const rpfNoUpfCfg = {
      type: "incremental",
      uniqueKey: ["id"],
      bigquery: {
        partitionBy: "DATE_TRUNC(DATE(budat), MONTH)",
        requirePartitionFilter: true,
      },
    };
    const rpfNoUpfSnap = JSON.stringify(rpfNoUpfCfg);
    publisher.publish("rpf_no_upf_native", rpfNoUpfCfg);
    assert.equal(JSON.stringify(rpfNoUpfCfg), rpfNoUpfSnap);
    assert.equal(
      pubLog[2].config.bigquery.updatePartitionFilter,
      "`budat` IS NOT DISTINCT FROM T.`budat` AND (T.`budat` IS NOT NULL OR T.`budat` IS NULL)"
    );

    // Invalid cortex_partition_filter_mode and invalid watermark override fail closed on opted-in
    // incremental tables, while views/tables and un-filtered incremental tables skip mode evaluation.
    for (const badVal of ["true", "false", "yes", true]) {
      global.dataform = { projectConfig: { vars: { cortex_partition_filter_mode: badVal } } };
      assert.throws(
        () => publisher.publish("bad_mode_inc", directNativeCfg),
        /cortex_partition_filter_mode/
      );
      assert.doesNotThrow(() =>
        publisher.publish("bad_mode_view", { type: "view", bigquery: directNativeCfg.bigquery })
      );
    }
    global.dataform = { projectConfig: { vars: { cortex_watermark_override: "not-a-timestamp" } } };
    assert.throws(
      () => publisher.publish("bad_wm_inc", directNativeCfg),
      /'vars\.cortex_watermark_override'/
    );

    // Invalid lookbackMinutes and unparseable partitionBy with requirePartitionFilter fail fast up front.
    delete global.dataform;
    assert.throws(
      () => publisher.publish("bad_lb", { type: "incremental", lookbackMinutes: -5 }),
      /must be an integer between 0 and 5259600/
    );
    assert.throws(
      () => publisher.publish("bad_lb_cap", { type: "incremental", lookbackMinutes: 5259601 }),
      /must be an integer between 0 and 5259600/
    );
    // Non-incremental tables and views ignore lookbackMinutes (do not parse or attach
    // incrementalMeta) while still stripping lookbackMinutes before Dataform publish().
    const nonIncPubLog = [];
    installFakePublish(nonIncPubLog);
    for (const nonIncType of ["table", "view"]) {
      assert.doesNotThrow(() =>
        publisher
          .publish(`non_inc_${nonIncType}`, { type: nonIncType, lookbackMinutes: -5 })
          .query(() => "SELECT 1 AS id")
      );
      assert.equal(
        "lookbackMinutes" in nonIncPubLog[nonIncPubLog.length - 1].config,
        false,
        `lookbackMinutes must be stripped for type=${nonIncType}`
      );
    }
    installFakePublish(pubLog);
    assert.throws(
      () =>
        publisher.publish("bad_rpf", {
          type: "incremental",
          bigquery: { partitionBy: "DATE(CURRENT_TIMESTAMP())", requirePartitionFilter: true },
        }),
      /requirePartitionFilter is enabled, but no partition column could be resolved/
    );

    const directGovCfg = {
      type: "incremental",
      name: "direct_gov",
      database: "proj",
      schema: "ds",
      uniqueKey: ["id"],
      bigquery: { updatePartitionFilter: "budat >= DATE '2026-01-01'" },
      security: baseTableCfg.security,
    };
    global.dataform = { projectConfig: { vars: { cortex_partition_filter_mode: "disabled" } } };
    const directGovOp = publisher
      .publish("direct_gov", directGovCfg)
      .query(() => "SELECT 1 AS id, DATE '2026-01-02' AS budat");
    assert.doesNotMatch(directGovOp.stored.queries(fakeOperationContext()), /AND T\.budat/);

    // ctx.ref() inside incremental .preOps() invokes REF_HOOKS exactly once.
    blocking_assertions.load(configWith([["ds", "parent", "parent_assert_a"]]));
    const refPreOpAction = publisher
      .publish("ref_preop_inc", { type: "incremental", schema: "ds" })
      .preOps((c) => `SELECT * FROM ${c.ref("ds", "parent")}`)
      .query(() => "SELECT 1 AS id");
    const refCtx = fakeContext();
    refPreOpAction.stored.preOps(refCtx);
    assert.deepEqual(refCtx.deps, ["parent_assert_a"]);
  } finally {
    if (hadDataform) {
      global.dataform = prevDataform;
    } else {
      delete global.dataform;
    }
  }
});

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

require("./include_test_resolver.js");
const blocking_assertions = require("../../src/dataform_includes/blocking_assertions.js");
const publisher = require("../../src/dataform_includes/publisher.js");
const sfdc_cdc = require("../../src/data_modules/cortex/includes/sfdc_cdc.js");

blocking_assertions.load({});

function withVars(vars, fn) {
  const hadDataform = Object.prototype.hasOwnProperty.call(global, "dataform");
  const prevDataform = global.dataform;
  try {
    if (vars === undefined) {
      delete global.dataform;
    } else {
      global.dataform = { projectConfig: { vars } };
    }
    return fn();
  } finally {
    if (hadDataform) {
      global.dataform = prevDataform;
    } else {
      delete global.dataform;
    }
  }
}

function makeFakeAction(name, cfg) {
  const stored = { name, config: cfg, query: null, queries: null, preOps: null, postOps: null };
  return {
    stored,
    config(c) {
      stored.config = c;
      return this;
    },
    query(fn) {
      stored.query = fn;
      return this;
    },
    queries(fn) {
      stored.queries = fn;
      return this;
    },
    preOps(fn) {
      stored.preOps = fn;
      return this;
    },
    postOps(fn) {
      stored.postOps = fn;
      return this;
    },
    hasOutput() {
      return this;
    },
    dependencies() {
      return this;
    },
  };
}

function fakeCtx(incremental = true) {
  return {
    ref: (ds, tbl) => `\`proj.${ds}.${tbl}\``,
    self: () => "`proj.sfdc_cdc.opportunity`",
    incremental: () => incremental,
    when: (cond, t, f = "") => (cond ? t : f),
    dependencies: () => {},
  };
}

test("getPublishConfig forwards updatePartitionFilter and lookbackMinutes on CDC and strips on non-CDC, while publisher.publish enforces cortex_partition_filter_mode", () => {
  const baseCfg = {
    tableName: "opportunity",
    targetProjectId: "proj",
    targetDatasetId: "sfdc_cdc",
    isCdc: true,
    keys: ["Id"],
    partition: { column: "CloseDate", partitionType: "time", dataType: "DATE" },
    updatePartitionFilter: "`CloseDate` >= DATE_SUB(CURRENT_DATE('UTC'), INTERVAL 365 DAY)",
  };
  const rpfCfg = Object.assign({}, baseCfg, {
    bigquery: { requirePartitionFilter: true },
  });
  const expectedAllPartitionsFilter =
    "`CloseDate` IS NOT DISTINCT FROM T.`CloseDate` AND (T.`CloseDate` IS NOT NULL OR T.`CloseDate` IS NULL)";

  const prevPublish = global.publish;
  global.publish = (name, cfg) => makeFakeAction(name, cfg);

  try {
    withVars(undefined, () => {
      const out = sfdc_cdc.getPublishConfig(Object.assign({}, baseCfg, { lookbackMinutes: 120 }));
      assert.equal(out.type, "incremental");
      assert.equal(out.lookbackMinutes, 120);
      assert.equal(
        out.bigquery.updatePartitionFilter,
        "`CloseDate` >= DATE_SUB(CURRENT_DATE('UTC'), INTERVAL 365 DAY)"
      );
    });

    // Non-CDC strips updatePartitionFilter and lookbackMinutes.
    withVars(undefined, () => {
      const out = sfdc_cdc.getPublishConfig(
        Object.assign({}, baseCfg, { isCdc: false, lookbackMinutes: 120 })
      );
      assert.equal(out.type, "table");
      assert.equal("updatePartitionFilter" in (out.bigquery || {}), false);
      assert.equal("lookbackMinutes" in out, false);
    });

    // getPublishConfig stays pure (runtime suppression is applied in publisher.publish()).
    withVars({ cortex_partition_filter_mode: "disabled" }, () => {
      const pureOut = sfdc_cdc.getPublishConfig(baseCfg);
      assert.equal(
        pureOut.bigquery.updatePartitionFilter,
        "`CloseDate` >= DATE_SUB(CURRENT_DATE('UTC'), INTERVAL 365 DAY)"
      );
    });

    const publishWithSfdc = (cfg) => publisher.publish("opportunity", sfdc_cdc.getPublishConfig(cfg));

    // cortex_partition_filter_mode=disabled strips updatePartitionFilter (or substitutes all-partitions when requirePartitionFilter is true).
    for (const mode of ["disabled", "DISABLED", " disabled "]) {
      withVars({ cortex_partition_filter_mode: mode }, () => {
        const action = publishWithSfdc(baseCfg);
        assert.equal("updatePartitionFilter" in (action.stored.config.bigquery || {}), false);

        const rpfAction = publishWithSfdc(rpfCfg);
        assert.equal(
          rpfAction.stored.config.bigquery.updatePartitionFilter,
          expectedAllPartitionsFilter
        );
      });
    }

    // Watermark override and positive runtime lookback auto-suppress updatePartitionFilter unless force_enabled.
    for (const replayVars of [
      { cortex_watermark_override: "2025-01-01T00:00:00Z" },
      { cortex_lookback_minutes: "120" },
      { cortex_lookback_minutes: "600000" },
    ]) {
      withVars(replayVars, () => {
        const action = publishWithSfdc(baseCfg);
        assert.equal("updatePartitionFilter" in (action.stored.config.bigquery || {}), false);

        const rpfAction = publishWithSfdc(rpfCfg);
        assert.equal(
          rpfAction.stored.config.bigquery.updatePartitionFilter,
          expectedAllPartitionsFilter
        );
      });
      withVars(Object.assign({}, replayVars, { cortex_partition_filter_mode: "force_enabled" }), () => {
        const action = publishWithSfdc(baseCfg);
        assert.equal(
          action.stored.config.bigquery.updatePartitionFilter,
          "`CloseDate` >= DATE_SUB(CURRENT_DATE('UTC'), INTERVAL 365 DAY)"
        );
      });
    }

    // Explicit vars.cortex_lookback_minutes=0 and declarative static lookbackMinutes preserve pruning.
    withVars({ cortex_lookback_minutes: "0" }, () => {
      const action = publishWithSfdc(baseCfg);
      assert.equal(
        action.stored.config.bigquery.updatePartitionFilter,
        "`CloseDate` >= DATE_SUB(CURRENT_DATE('UTC'), INTERVAL 365 DAY)"
      );
    });
    withVars(undefined, () => {
      for (const staticLookback of [10, 60, 600000]) {
        const action = publishWithSfdc(
          Object.assign({}, baseCfg, { lookbackMinutes: staticLookback })
        );
        assert.equal(
          action.stored.config.bigquery.updatePartitionFilter,
          "`CloseDate` >= DATE_SUB(CURRENT_DATE('UTC'), INTERVAL 365 DAY)"
        );
      }
    });

    // Invalid cortex_partition_filter_mode fails closed on opted-in CDC tables, and skips non-CDC.
    for (const bad of ["true", "false", "yes", true]) {
      withVars({ cortex_partition_filter_mode: bad }, () => {
        assert.throws(() => publishWithSfdc(baseCfg), /cortex_partition_filter_mode/);
        assert.doesNotThrow(() => publishWithSfdc(Object.assign({}, baseCfg, { isCdc: false })));
      });
    }
  } finally {
    global.publish = prevPublish;
  }
});

test("generateFoundationQuery uses IF(MAX IS NULL, ...), preserves 10m default, and escapes fallbackTimestamp", () => {
  withVars(undefined, () => {
    const sql = sfdc_cdc.generateFoundationQuery(fakeCtx(true), {
      sourceRef: "`proj.sfdc_raw.Opportunity`",
      columns: ["Id", "SystemModstamp"],
      keys: ["Id"],
      watermarkColumn: "SystemModstamp",
      isCdc: true,
    });
    assert.match(sql, /WHERE `SystemModstamp` >= \(/);
    assert.match(
      sql,
      /IF\(\s*MAX\(`SystemModstamp`\) IS NULL,\s*TIMESTAMP\('1980-01-01 00:00:00\+00'\),\s*TIMESTAMP_SUB\(MAX\(`SystemModstamp`\), INTERVAL 10 MINUTE\)\s*\)/
    );

    const escapedSql = sfdc_cdc.generateFoundationQuery(fakeCtx(true), {
      sourceRef: "`proj.sfdc_raw.Opportunity`",
      columns: ["Id", "SystemModstamp"],
      keys: ["Id"],
      watermarkColumn: "SystemModstamp",
      fallbackTimestamp: "1980-01-01') OR 1=1 --",
      isCdc: true,
    });
    assert.match(escapedSql, /TIMESTAMP\('1980-01-01\\'\) OR 1=1 --'\)/);
  });
});

test("generateFoundationQuery honors vars.cortex_lookback_minutes and compile-time validated vars.cortex_watermark_override", () => {
  withVars({ cortex_lookback_minutes: "45" }, () => {
    const sql = sfdc_cdc.generateFoundationQuery(fakeCtx(true), {
      sourceRef: "`proj.sfdc_raw.Opportunity`",
      columns: ["Id", "SystemModstamp"],
      keys: ["Id"],
      watermarkColumn: "SystemModstamp",
      lookbackMinutes: 10,
      isCdc: true,
    });
    assert.match(sql, /INTERVAL 45 MINUTE/);
  });

  withVars({ cortex_watermark_override: "2026-01-01T00:00:00Z" }, () => {
    const sql = sfdc_cdc.generateFoundationQuery(fakeCtx(true), {
      sourceRef: "`proj.sfdc_raw.Opportunity`",
      columns: ["Id", "SystemModstamp"],
      keys: ["Id"],
      watermarkColumn: "SystemModstamp",
      isCdc: true,
    });
    assert.match(sql, /WHERE `SystemModstamp` >= LEAST\(\s*TIMESTAMP\('2026-01-01T00:00:00Z'\),/);
    assert.doesNotMatch(sql, /ERROR\(/);
    assert.match(sql, /INTERVAL 10 MINUTE/);
  });

  // Invalid, epoch, or future watermark overrides fail at compile time on both incremental and cold-start runs.
  for (const bad of ["2026-01-01", "1900-01-01T00:00:00Z", "2099-01-01T00:00:00Z"]) {
    withVars({ cortex_watermark_override: bad }, () => {
      for (const isInc of [true, false]) {
        assert.throws(
          () =>
            sfdc_cdc.generateFoundationQuery(fakeCtx(isInc), {
              sourceRef: "`proj.sfdc_raw.Opportunity`",
              columns: ["Id", "SystemModstamp"],
              keys: ["Id"],
              watermarkColumn: "SystemModstamp",
              isCdc: true,
            }),
          /sfdc_cdc\.generateFoundationQuery: 'vars\.cortex_watermark_override'/
        );
      }
    });
  }

  // Cold start (incremental() === false) emits no filter and does not call ctx.self().
  withVars({ cortex_watermark_override: "2026-01-01T00:00:00Z" }, () => {
    let selfCalled = false;
    const ctx = Object.assign(fakeCtx(false), {
      self: () => {
        selfCalled = true;
        return "`proj.sfdc_cdc.opportunity`";
      },
    });
    const sql = sfdc_cdc.generateFoundationQuery(ctx, {
      sourceRef: "`proj.sfdc_raw.Opportunity`",
      columns: ["Id", "SystemModstamp"],
      keys: ["Id"],
      watermarkColumn: "SystemModstamp",
      isCdc: true,
    });
    assert.equal(selfCalled, false);
    assert.doesNotMatch(sql, /WHERE `SystemModstamp`/);
    assert.doesNotMatch(sql, /LEAST\(/);
  });
});

test("publisher.publish wires sfdc_cdc context metadata on standard and governed RLS/CLS tables", () => {
  const prevPublish = global.publish;
  const prevOperate = global.operate;
  global.publish = (name, cfg) => makeFakeAction(name, cfg);
  global.operate = (name, cfg) => makeFakeAction(name, cfg);

  try {
    // 1. Standard (ungoverned) SFDC CDC table: LEAST-clamped filter, table lookbackMinutes, and
    //    custom-JS requirePartitionFilter propagate via publisher.publish().
    withVars({ cortex_watermark_override: "2026-01-01T00:00:00Z" }, () => {
      const pubCfg = sfdc_cdc.getPublishConfig({
        tableName: "opportunity",
        targetProjectId: "proj",
        targetDatasetId: "sfdc_cdc",
        isCdc: true,
        keys: ["Id"],
        lookbackMinutes: 120,
        partition: { column: "CloseDate", partitionType: "time", dataType: "DATE" },
        bigquery: { requirePartitionFilter: true },
        updatePartitionFilter: "CloseDate >= DATE '2026-01-01'",
      });
      const action = publisher
        .publish("opportunity", pubCfg)
        .query((ctx) =>
          sfdc_cdc.generateFoundationQuery(ctx, {
            sourceRef: ctx.ref("sfdc_raw", "Opportunity"),
            columns: ["Id", "CloseDate", "SystemModstamp"],
            keys: ["Id"],
            watermarkColumn: "SystemModstamp",
            isCdc: true,
          })
        );

      const querySql = action.stored.query(fakeCtx(true));
      assert.match(
        querySql,
        /WHERE `SystemModstamp` >= LEAST\(\s*TIMESTAMP\('2026-01-01T00:00:00Z'\),/
      );
      assert.match(querySql, /INTERVAL 120 MINUTE/);
      assert.ok(querySql.includes("WHERE (`CloseDate` IS NOT NULL OR `CloseDate` IS NULL)"));
      assert.doesNotMatch(querySql, /ERROR\(/);
      assert.equal(
        action.stored.config.bigquery.updatePartitionFilter,
        "`CloseDate` IS NOT DISTINCT FROM T.`CloseDate` AND (T.`CloseDate` IS NOT NULL OR T.`CloseDate` IS NULL)"
      );
      assert.equal("lookbackMinutes" in action.stored.config, false);
    });

    // 2. Governed RLS/CLS SFDC CDC table: scheduled run emits updatePartitionFilter in MERGE ON.
    const governedInput = {
      tableName: "opportunity",
      targetProjectId: "proj",
      targetDatasetId: "sfdc_cdc",
      isCdc: true,
      keys: ["Id"],
      partition: { column: "CloseDate", partitionType: "time", dataType: "DATE" },
      updatePartitionFilter: "CloseDate >= DATE '2026-01-01'",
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
    const renderGovernedScript = () => {
      const govCfg = sfdc_cdc.getPublishConfig(governedInput);
      const op = publisher
        .publish("opportunity", govCfg)
        .query((ctx) =>
          sfdc_cdc.generateFoundationQuery(ctx, {
            sourceRef: ctx.ref("sfdc_raw", "Opportunity"),
            columns: ["Id", "CloseDate", "SystemModstamp"],
            keys: ["Id"],
            watermarkColumn: "SystemModstamp",
            isCdc: true,
          })
        );
      return op.stored.queries({
        ref: (ds, tbl) => `\`proj.${ds}.${tbl}\``,
        self: () => "`proj.sfdc_cdc.opportunity`",
        dependencies: () => {},
      });
    };

    withVars(undefined, () => {
      const script = renderGovernedScript();
      assert.match(script, /AND T\.CloseDate >= DATE '2026-01-01'/);
      assert.doesNotMatch(script, /LEAST\(/);
    });

    // 3. Governed SFDC CDC with watermark override or runtime lookback > 0 auto-suppresses
    //    updatePartitionFilter so historical replays cannot duplicate PKs.
    withVars({ cortex_watermark_override: "2026-01-01T00:00:00Z" }, () => {
      const script = renderGovernedScript();
      const elseIdx = script.indexOf("ELSE", script.indexOf("IF _cortex_target_empty THEN"));
      const mergeIdx = script.indexOf(
        "MERGE `proj.sfdc_cdc.opportunity` T USING _cortex_refresh_staging S"
      );
      assert.ok(elseIdx > 0 && mergeIdx > elseIdx);
      assert.match(script.slice(elseIdx, mergeIdx), /LEAST\(\s*TIMESTAMP\('2026-01-01T00:00:00Z'\)/);
      assert.doesNotMatch(script, /AND T\.CloseDate/);
    });
    withVars({ cortex_lookback_minutes: "1440" }, () => {
      const script = renderGovernedScript();
      assert.match(script, /INTERVAL 1440 MINUTE/);
      assert.doesNotMatch(script, /AND T\.CloseDate/);
    });

    // 4. Governed SFDC CDC with watermark override + explicit cortex_partition_filter_mode=force_enabled
    //    retains both LEAST clamping and updatePartitionFilter in MERGE ON.
    withVars(
      {
        cortex_watermark_override: "2026-01-01T00:00:00Z",
        cortex_partition_filter_mode: "force_enabled",
      },
      () => {
        const script = renderGovernedScript();
        assert.match(script, /LEAST\(\s*TIMESTAMP\('2026-01-01T00:00:00Z'\)/);
        assert.match(script, /AND T\.CloseDate >= DATE '2026-01-01'/);
      }
    );
  } finally {
    global.publish = prevPublish;
    global.operate = prevOperate;
  }
});

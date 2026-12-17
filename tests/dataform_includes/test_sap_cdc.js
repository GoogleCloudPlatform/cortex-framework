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
const sap_cdc = require("../../src/data_modules/cortex/includes/sap_cdc.js");

function makeCtx() {
  return {
    ref: (ds, tbl) => `\`${ds}.${tbl}\``,
    self: () => "`proj.sap_cdc.acdoca`",
  };
}

function makeBaseConfig(overrides = {}) {
  return Object.assign(
    {
      keys: ["mandt", "belnr", "docln"],
      columns: ["mandt", "belnr", "docln", "budat", "recordstamp", "operation_flag"],
      is_cdc: true,
      table_description: "Universal Journal",
      column_descriptions: {},
      target_ref: "`proj.sap_cdc.acdoca`",
      source_ref: "`proj.sap_raw.acdoca`",
      partition: { column: "budat", partitionType: "time", dataType: "DATE" },
    },
    overrides
  );
}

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

test("default CDC script preserves 7.0 watermark, null-safe keys, and omits updatePartitionFilter when unset", () => {
  withVars(undefined, () => {
    const sql = sap_cdc.generateIncrementalMergeScript(makeCtx(), makeBaseConfig());
    assert.match(
      sql,
      /WHERE \(`recordstamp` >= \(SELECT IFNULL\(MAX\(`recordstamp`\), TIMESTAMP\('1940-12-25 05:30:00\+00'\)\) FROM `proj\.sap_cdc\.acdoca`\)\)/
    );
    assert.doesNotMatch(sql, /TIMESTAMP_SUB/);
    assert.match(
      sql,
      /ON \(T\.`mandt` = S\.`mandt` OR \(T\.`mandt` IS NULL AND S\.`mandt` IS NULL\)\) AND \(T\.`belnr` = S\.`belnr` OR \(T\.`belnr` IS NULL AND S\.`belnr` IS NULL\)\) AND \(T\.`docln` = S\.`docln` OR \(T\.`docln` IS NULL AND S\.`docln` IS NULL\)\)\n/
    );
    assert.match(sql, /@@error\.message LIKE '%Not found: Table%'/);
  });
});

test("update_partition_filter appends AND T.<filter> in MERGE ON and honors cortex_partition_filter_mode, runtime replay vars, and requirePartitionFilter", () => {
  const cfg = makeBaseConfig({
    update_partition_filter: "budat >= DATE_SUB(CURRENT_DATE(), INTERVAL 365 DAY)",
  });

  withVars(undefined, () => {
    const sql = sap_cdc.generateIncrementalMergeScript(makeCtx(), cfg);
    assert.match(
      sql,
      /ON \(T\.`mandt` = S\.`mandt` OR \(T\.`mandt` IS NULL AND S\.`mandt` IS NULL\)\) AND \(T\.`belnr` = S\.`belnr` OR \(T\.`belnr` IS NULL AND S\.`belnr` IS NULL\)\) AND \(T\.`docln` = S\.`docln` OR \(T\.`docln` IS NULL AND S\.`docln` IS NULL\)\) AND T\.budat >= DATE_SUB\(CURRENT_DATE\(\), INTERVAL 365 DAY\)/
    );
    // SCENARIO A cold start must not contain the target partition filter.
    const scenarioA = sql.slice(sql.indexOf("-- SCENARIO A: INITIAL LOAD"));
    assert.doesNotMatch(scenarioA, /AND T\.budat/);
  });

  for (const mode of ["disabled", "DISABLED", " disabled "]) {
    withVars({ cortex_partition_filter_mode: mode }, () => {
      const sql = sap_cdc.generateIncrementalMergeScript(makeCtx(), cfg);
      assert.doesNotMatch(sql, /AND T\.budat/);
    });
  }

  // Active vars.cortex_watermark_override or vars.cortex_lookback_minutes > 0 auto-suppresses
  // update_partition_filter unless force_enabled.
  withVars({ cortex_watermark_override: "2025-01-01 00:00:00+00" }, () => {
    const sql = sap_cdc.generateIncrementalMergeScript(makeCtx(), cfg);
    assert.doesNotMatch(sql, /AND T\.budat/);
  });
  withVars({ cortex_lookback_minutes: "600000" }, () => {
    const sql = sap_cdc.generateIncrementalMergeScript(makeCtx(), cfg);
    assert.match(sql, /INTERVAL 600000 MINUTE/);
    assert.doesNotMatch(sql, /AND T\.budat/);
  });
  withVars(
    {
      cortex_watermark_override: "2025-01-01 00:00:00+00",
      cortex_partition_filter_mode: "force_enabled",
    },
    () => {
      const sql = sap_cdc.generateIncrementalMergeScript(makeCtx(), cfg);
      assert.match(sql, /AND T\.budat >= DATE_SUB\(CURRENT_DATE\(\), INTERVAL 365 DAY\)/);
    }
  );
  withVars(
    {
      cortex_lookback_minutes: "1440",
      cortex_partition_filter_mode: "force_enabled",
    },
    () => {
      const sql = sap_cdc.generateIncrementalMergeScript(makeCtx(), cfg);
      assert.match(sql, /INTERVAL 1440 MINUTE/);
      assert.match(sql, /AND T\.budat >= DATE_SUB\(CURRENT_DATE\(\), INTERVAL 365 DAY\)/);
    }
  );

  // Explicit vars.cortex_lookback_minutes=0 and declarative static lookbackMinutes preserve pruning.
  withVars({ cortex_lookback_minutes: "0" }, () => {
    const sql = sap_cdc.generateIncrementalMergeScript(makeCtx(), cfg);
    assert.match(sql, /AND T\.budat >= DATE_SUB\(CURRENT_DATE\(\), INTERVAL 365 DAY\)/);
  });
  withVars(undefined, () => {
    const sql = sap_cdc.generateIncrementalMergeScript(
      makeCtx(),
      Object.assign({}, cfg, { lookbackMinutes: 60 })
    );
    assert.match(sql, /INTERVAL 60 MINUTE/);
    assert.match(sql, /AND T\.budat >= DATE_SUB\(CURRENT_DATE\(\), INTERVAL 365 DAY\)/);
  });

  // Custom-JS requirePartitionFilter: true injects WHERE into MAX(recordstamp) subquery and emits
  // all-partitions MERGE ON when update_partition_filter is suppressed.
  const rpfCfg = makeBaseConfig({
    bigquery: { requirePartitionFilter: true },
    update_partition_filter: "budat >= DATE_SUB(CURRENT_DATE(), INTERVAL 365 DAY)",
  });
  withVars({ cortex_watermark_override: "2025-01-01 00:00:00+00" }, () => {
    const sql = sap_cdc.generateIncrementalMergeScript(makeCtx(), rpfCfg);
    assert.ok(
      sql.includes("FROM `proj.sap_cdc.acdoca` WHERE (`budat` IS NOT NULL OR `budat` IS NULL)"),
      "MAX(recordstamp) subquery must include all-partitions WHERE when requirePartitionFilter is true"
    );
    assert.ok(
      sql.includes("AND (T.`budat` IS NOT NULL OR T.`budat` IS NULL)"),
      "suppressed MERGE ON must include all-partitions filter when requirePartitionFilter is true"
    );
  });

  for (const bad of ["true", "false", "yes", true]) {
    withVars({ cortex_partition_filter_mode: bad }, () => {
      assert.throws(
        () => sap_cdc.generateIncrementalMergeScript(makeCtx(), cfg),
        /cortex_partition_filter_mode/
      );
      assert.doesNotThrow(() =>
        sap_cdc.generateIncrementalMergeScript(makeCtx(), makeBaseConfig())
      );
    });
  }
});

test("vars.cortex_lookback_minutes widens default SAP watermark via IF(MAX IS NULL, ...) and respects precedence", () => {
  withVars({ cortex_lookback_minutes: "60" }, () => {
    const sql = sap_cdc.generateIncrementalMergeScript(makeCtx(), makeBaseConfig());
    assert.match(
      sql,
      /WHERE \(`recordstamp` >= \(SELECT IF\(MAX\(`recordstamp`\) IS NULL, TIMESTAMP\('1940-12-25 05:30:00\+00'\), TIMESTAMP_SUB\(MAX\(`recordstamp`\), INTERVAL 60 MINUTE\)\) FROM `proj\.sap_cdc\.acdoca`\)\)/
    );
  });

  // Explicit 0 emits exact legacy form without TIMESTAMP_SUB.
  withVars({ cortex_lookback_minutes: "0" }, () => {
    const sql = sap_cdc.generateIncrementalMergeScript(
      makeCtx(),
      makeBaseConfig({ lookbackMinutes: 30 })
    );
    assert.doesNotMatch(sql, /TIMESTAMP_SUB/);
  });

  // Negative, out-of-range (>10 years), or non-integer lookback fails closed.
  for (const bad of ["-1", "5259601", "10; DROP TABLE x", "99999999999999999999999999"]) {
    withVars({ cortex_lookback_minutes: bad }, () => {
      assert.throws(
        () => sap_cdc.generateIncrementalMergeScript(makeCtx(), makeBaseConfig()),
        /integer between 0 and 5259600/
      );
    });
  }
});

test("vars.cortex_watermark_override validates at compile time and clamps via LEAST", () => {
  withVars({ cortex_watermark_override: "2026-01-01 00:00:00+00" }, () => {
    const sql = sap_cdc.generateIncrementalMergeScript(makeCtx(), makeBaseConfig());
    assert.doesNotMatch(sql, /ERROR\(/);
    assert.match(
      sql,
      /WHERE \(`recordstamp` >= LEAST\(TIMESTAMP\('2026-01-01 00:00:00\+00'\), \(SELECT IFNULL\(MAX\(`recordstamp`\), TIMESTAMP\('1940-12-25 05:30:00\+00'\)\) FROM `proj\.sap_cdc\.acdoca`\)\)\)/
    );
  });

  // Combines declarative lookback_minutes with runtime vars.cortex_watermark_override inside LEAST.
  withVars({ cortex_watermark_override: "2026-01-01 00:00:00+00" }, () => {
    const sql = sap_cdc.generateIncrementalMergeScript(
      makeCtx(),
      makeBaseConfig({ lookback_minutes: 60 })
    );
    assert.match(
      sql,
      /LEAST\(TIMESTAMP\('2026-01-01 00:00:00\+00'\), \(SELECT IF\(MAX\(`recordstamp`\) IS NULL, TIMESTAMP\('1940-12-25 05:30:00\+00'\), TIMESTAMP_SUB\(MAX\(`recordstamp`\), INTERVAL 60 MINUTE\)\) FROM `proj\.sap_cdc\.acdoca`\)\)/
    );
  });

  // Invalid format, injection, epoch, and future overrides fail fast at compile time.
  for (const bad of [
    "2026-01-01') OR 1=1 --",
    "2026-01-01",
    "2025-02-30T00:00:00Z",
    "1900-01-01T00:00:00Z",
    "2099-01-01T00:00:00Z",
  ]) {
    withVars({ cortex_watermark_override: bad }, () => {
      assert.throws(
        () => sap_cdc.generateIncrementalMergeScript(makeCtx(), makeBaseConfig()),
        /sap_cdc\.generateIncrementalMergeScript: 'vars\.cortex_watermark_override'/,
        bad
      );
    });
  }
});

test("blocking assertions keep BEGIN TRANSACTION before MERGE under vars.cortex_watermark_override", () => {
  const cfg = makeBaseConfig({
    table_name: "acdoca",
    module_config: { targetProjectId: "proj", targetDatasetId: "sap_cdc" },
    assertions: {
      enabled: true,
      standardRules: [
        {
          ruleType: "non_null",
          assertionName: "acdoca_non_null_mandt",
          columns: ["mandt"],
          blocking: true,
        },
      ],
    },
  });

  withVars({ cortex_watermark_override: "2026-01-01T00:00:00Z" }, () => {
    const sql = sap_cdc.generateIncrementalMergeScript(makeCtx(), cfg);
    const txIdx = sql.indexOf("BEGIN TRANSACTION;");
    const mergeIdx = sql.indexOf("MERGE `proj.sap_cdc.acdoca` T");
    const setExistsIdx = sql.indexOf("SET target_exists = TRUE;");
    assert.ok(txIdx > 0, "blocking checks must open transaction");
    assert.ok(txIdx < mergeIdx, "MERGE must run inside transaction");
    assert.ok(mergeIdx < setExistsIdx, "target_exists must flip only after MERGE");
  });
});

test("governed pre-created 0-row table keeps empty-table predicate and preserves forceFullRefresh / non-CDC", () => {
  const security = {
    rowAccessPolicies: [
      {
        name: "rls_pol",
        grantees: ["group:all@example.com"],
        filterPredicate: "TRUE",
      },
    ],
  };

  withVars({ cortex_watermark_override: "2026-01-01T00:00:00Z" }, () => {
    const sql = sap_cdc.generateIncrementalMergeScript(
      makeCtx(),
      makeBaseConfig({
        table_name: "acdoca",
        security,
        column_types: { mandt: "STRING", belnr: "STRING", docln: "STRING", budat: "DATE", recordstamp: "TIMESTAMP", operation_flag: "STRING" },
      })
    );
    assert.doesNotMatch(sql, /ERROR\(/);
    assert.match(
      sql,
      /WHERE \(\(SELECT COALESCE\(SUM\(total_rows\), 0\) = 0 FROM `proj\.sap_cdc\.INFORMATION_SCHEMA\.PARTITIONS` WHERE table_name = 'acdoca'\) OR `recordstamp` >= LEAST\(TIMESTAMP\('2026-01-01T00:00:00Z'\),/
    );
  });

  // forceFullRefresh bypasses incremental MERGE, watermark override, and updatePartitionFilter.
  withVars(
    {
      cortex_full_refresh: "acdoca",
      cortex_watermark_override: "2026-01-01T00:00:00Z",
    },
    () => {
      const sql = sap_cdc.generateIncrementalMergeScript(
        makeCtx(),
        makeBaseConfig({
          table_name: "acdoca",
          security,
          update_partition_filter: "budat >= DATE '2026-01-01'",
        })
      );
      assert.doesNotMatch(sql, /MERGE `proj\.sap_cdc\.acdoca` T/);
      assert.doesNotMatch(sql, /AND T\.budat/);
    }
  );

  // Non-CDC ignores watermark override and updatePartitionFilter.
  withVars({ cortex_watermark_override: "2026-01-01T00:00:00Z" }, () => {
    const sql = sap_cdc.generateIncrementalMergeScript(
      makeCtx(),
      makeBaseConfig({
        is_cdc: false,
        update_partition_filter: "budat >= DATE '2026-01-01'",
      })
    );
    assert.match(sql, /CREATE OR REPLACE TABLE/);
    assert.doesNotMatch(sql, /AND T\.budat/);
    assert.doesNotMatch(sql, /LEAST\(/);
  });
});

test("default-off preserves null-safe MERGE ON, unnormalized SELECT, and case-sensitive UPDATE SET exclusion", () => {
  withVars(undefined, () => {
    const sql = sap_cdc.generateIncrementalMergeScript(
      makeCtx(),
      makeBaseConfig({
        keys: ["MANDT", "BELNR"],
        columns: ["mandt", "belnr", "budat", "recordstamp", "operation_flag"],
        column_types: { mandt: "STRING", belnr: "STRING", budat: "DATE" },
      })
    );
    assert.doesNotMatch(sql, /COALESCE\(`(?:MANDT|mandt|BELNR|belnr)`, ''\)/);
    assert.match(sql, /`mandt` = S\.`mandt`/);
  });
});

test("nullPrimaryKeyHandling sap_initial_value normalizes STRING/STRING(N) PKs with sargable MERGE, PK-free UPDATE SET, guard, and label", () => {
  const security = {
    rowAccessPolicies: [
      {
        name: "rls_pol",
        grantees: ["group:all@example.com"],
        filterPredicate: "TRUE",
      },
    ],
  };

  withVars(undefined, () => {
    const sql = sap_cdc.generateIncrementalMergeScript(
      makeCtx(),
      makeBaseConfig({
        table_name: "fdsb",
        keys: ["mandt", "bukrs", "MANDT", "avdat", "budat"],
        columns: [
          "mandt",
          "bukrs",
          "avdat",
          "budat",
          "wrshb",
          "tags",
          "recordstamp",
          "operation_flag",
        ],
        columnTypes: {
          MANDT: "STRING(3)",
          bukrs: "string",
          avdat: "DATE",
          budat: "DATE",
          wrshb: "NUMERIC",
          tags: "ARRAY<STRING>",
        },
        nullPrimaryKeyHandling: "sap_initial_value",
        target_ref: "`proj.sap_cdc.fdsb`",
        source_ref: "`proj.sap_raw.fdsb`",
      })
    );
    assert.match(
      sql,
      /SELECT \* REPLACE \(COALESCE\(`mandt`, ''\) AS `mandt`, COALESCE\(`bukrs`, ''\) AS `bukrs`\),/
    );
    assert.match(
      sql,
      /PARTITION BY COALESCE\(`mandt`, ''\), COALESCE\(`bukrs`, ''\), COALESCE\(`MANDT`, ''\), `avdat`, `budat`/
    );
    assert.match(
      sql,
      /ON T\.`mandt` = S\.`mandt` AND T\.`bukrs` = S\.`bukrs` AND T\.`MANDT` = S\.`MANDT` AND \(T\.`avdat` = S\.`avdat` OR \(T\.`avdat` IS NULL AND S\.`avdat` IS NULL\)\) AND \(T\.`budat` = S\.`budat` OR \(T\.`budat` IS NULL AND S\.`budat` IS NULL\)\)/
    );
    assert.doesNotMatch(sql, /COALESCE\(T\.`(?:mandt|bukrs|MANDT)`,/);
    assert.doesNotMatch(sql, /COALESCE\(`avdat`, ''\)/);
    assert.doesNotMatch(sql, /COALESCE\(`budat`, ''\)/);
    assert.doesNotMatch(sql, /COALESCE\(`wrshb`, ''\)/);
    assert.doesNotMatch(sql, /COALESCE\(`tags`, ''\)/);
    const updateMatch = sql.match(/THEN UPDATE SET([\s\S]*?)WHEN NOT MATCHED/);
    assert.ok(updateMatch, "expected UPDATE SET clause in normalized CDC MERGE");
    const updateClause = updateMatch[1];
    assert.doesNotMatch(updateClause, /`mandt` = S\.`mandt`/);
    assert.doesNotMatch(updateClause, /`bukrs` = S\.`bukrs`/);
    assert.doesNotMatch(updateClause, /`avdat` = S\.`avdat`/);
    assert.doesNotMatch(updateClause, /`budat` = S\.`budat`/);
    assert.match(updateClause, /`wrshb` = S\.`wrshb`/);
    assert.match(updateClause, /`tags` = S\.`tags`/);
    assert.match(sql, /INFORMATION_SCHEMA\.TABLE_OPTIONS/);
    assert.match(sql, /"""cortex_null_pk_handling""", """sap_initial_value_[0-9a-f]{8}"""/);
    // Deterministic fingerprint changes when normalized_key_defaults change (e.g., '' -> '000000').
    const labelMatch = sql.match(/"""cortex_null_pk_handling""", """(sap_initial_value_[0-9a-f]{8})"""/);
    assert.ok(labelMatch, "expected fingerprinted cortex_null_pk_handling label");
    assert.ok(
      sql.includes(labelMatch[1]),
      "expected guard to match the exact fingerprinted label value"
    );
    // Cold-start CREATE OR REPLACE also normalizes STRING keys.
    const scenarioA = sql.slice(sql.indexOf("-- SCENARIO A: INITIAL LOAD"));
    assert.match(
      scenarioA,
      /SELECT COALESCE\(`mandt`, ''\) AS `mandt`, COALESCE\(`bukrs`, ''\) AS `bukrs`, `avdat`, `budat`, `wrshb`, `tags`/
    );
    // Ungoverned (!hasSecurity) tables apply ALTER TABLE metadata inside Scenario A only (no trailing
    // DDL on every incremental Scenario B run).
    const labelIdx = sql.indexOf(`"""${labelMatch[1]}"""`);
    const scenarioAIdx = sql.indexOf("-- SCENARIO A: INITIAL LOAD");
    const lastEndIdx = sql.lastIndexOf("END;");
    assert.ok(
      labelIdx > scenarioAIdx && labelIdx < lastEndIdx,
      "expected ungoverned ALTER TABLE metadata inside Scenario A before END;"
    );

    // Governed (hasSecurity) tables gate the forward guard with AND NOT emptyPrecreatedSubquery so
    // pre-created 0-row tables load on Day 1, and keep trailing metadataOnlyTail after END;.
    const governedSql = sap_cdc.generateIncrementalMergeScript(
      makeCtx(),
      makeBaseConfig({
        table_name: "fdsb",
        keys: ["mandt", "bukrs"],
        columns: ["mandt", "bukrs", "wrshb", "recordstamp", "operation_flag"],
        column_types: { mandt: "STRING", bukrs: "STRING", wrshb: "NUMERIC" },
        null_primary_key_handling: "sap_initial_value",
        security,
        target_ref: "`proj.sap_cdc.fdsb`",
        source_ref: "`proj.sap_raw.fdsb`",
      })
    );
    assert.match(
      governedSql,
      /INFORMATION_SCHEMA\.TABLES[\s\S]*?AND NOT \(SELECT COALESCE\(SUM\(total_rows\), 0\) = 0 FROM `proj\.sap_cdc\.INFORMATION_SCHEMA\.PARTITIONS` WHERE table_name = 'fdsb'\) AND NOT EXISTS \(/
    );
    assert.ok(
      governedSql.indexOf(`"""${labelMatch[1]}"""`) > governedSql.lastIndexOf("END;"),
      "expected governed ALTER TABLE metadata tail after END; block"
    );

    // Default preserve mode emits the reverse TABLE_OPTIONS guard (blocking stale sap_initial_value* tables
    // without cortex_full_refresh) and omits any sap_initial_value label stamp.
    const preserveSql = sap_cdc.generateIncrementalMergeScript(
      makeCtx(),
      makeBaseConfig({
        table_name: "fdsb",
        keys: ["mandt", "avdat"],
        columns: ["mandt", "avdat", "wrshb", "recordstamp", "operation_flag"],
        columnTypes: { mandt: "STRING", avdat: "DATE", wrshb: "NUMERIC" },
        nullPrimaryKeyHandling: "preserve",
        target_ref: "`proj.sap_cdc.fdsb`",
        source_ref: "`proj.sap_raw.fdsb`",
      })
    );
    assert.match(preserveSql, /INFORMATION_SCHEMA\.TABLE_OPTIONS/);
    assert.match(preserveSql, /carries label cortex_null_pk_handling=sap_initial_value\*/);
    assert.doesNotMatch(preserveSql, /"""cortex_null_pk_handling""", """sap_initial_value/);
  });

  // preserve mode + cortex_full_refresh clears stale cortex_null_pk_handling when config.labels is empty,
  // and preserves configured labels (without emitting a trailing label-wiping statement) when non-empty.
  withVars({ cortex_full_refresh: "fdsb" }, () => {
    const preserveRefreshSql = sap_cdc.generateIncrementalMergeScript(
      makeCtx(),
      makeBaseConfig({
        table_name: "fdsb",
        keys: ["mandt", "avdat"],
        columns: ["mandt", "avdat", "recordstamp", "operation_flag"],
        column_types: { mandt: "STRING", avdat: "DATE" },
        null_primary_key_handling: "preserve",
      })
    );
    assert.match(
      preserveRefreshSql,
      /ALTER TABLE `proj\.sap_cdc\.acdoca` SET OPTIONS \(labels=\[\]\);/
    );

    const preserveRefreshWithLabelsSql = sap_cdc.generateIncrementalMergeScript(
      makeCtx(),
      makeBaseConfig({
        table_name: "fdsb",
        keys: ["mandt", "avdat"],
        columns: ["mandt", "avdat", "recordstamp", "operation_flag"],
        column_types: { mandt: "STRING", avdat: "DATE" },
        labels: { env: "prod", cortex_null_pk_handling: "sap_initial_value_deadbeef" },
        null_primary_key_handling: "preserve",
      })
    );
    assert.match(
      preserveRefreshWithLabelsSql,
      /SET OPTIONS \(labels=\[\("""env""", """prod"""\)\]\);/
    );
    assert.doesNotMatch(preserveRefreshWithLabelsSql, /labels=\[\]/);
    assert.doesNotMatch(preserveRefreshWithLabelsSql, /cortex_null_pk_handling/);
  });

  // CDC forceFullRefresh + RLS uses plain insert column names while projecting COALESCE in SELECT.
  withVars({ cortex_full_refresh: "fdsb" }, () => {
    const sql = sap_cdc.generateIncrementalMergeScript(
      makeCtx(),
      makeBaseConfig({
        table_name: "fdsb",
        keys: ["mandt", "avdat"],
        columns: ["mandt", "avdat", "recordstamp", "operation_flag"],
        column_types: { mandt: "STRING", avdat: "DATE" },
        null_primary_key_handling: "sap_initial_value",
        security,
      })
    );
    assert.match(
      sql,
      /INSERT INTO `proj\.sap_cdc\.acdoca` \(`mandt`, `avdat`, `recordstamp`, `operation_flag`\)\n  SELECT COALESCE\(`mandt`, ''\) AS `mandt`, `avdat`, `recordstamp`, `operation_flag`/
    );
    assert.match(sql, /PARTITION BY COALESCE\(`mandt`, ''\), `avdat`/);
    assert.match(
      sql,
      /CREATE TABLE `proj\.sap_cdc\.acdoca`[\s\S]*SELECT `mandt`, `avdat`, `recordstamp`, `operation_flag`[\s\S]*WHERE FALSE;/
    );
  });
});

test("null_primary_key_handling handles non-CDC branches, fails closed on missing column_types, and skips empty keys", () => {
  const blockingAssertions = {
    enabled: true,
    standardRules: [
      {
        assertionName: "dd03l_assert_non_null_tabname",
        ruleType: "non_null",
        columns: ["tabname"],
        blocking: true,
        enabled: true,
      },
    ],
  };
  const rlsSecurity = {
    rowAccessPolicies: [
      {
        name: "rls_pol",
        grantees: ["group:all@example.com"],
        filterPredicate: "TRUE",
      },
    ],
  };

  withVars(undefined, () => {
    // 1. Non-CDC blocking-only cold-start else branch (CREATE OR REPLACE TABLE)
    const blockingOnlySql = sap_cdc.generateIncrementalMergeScript(
      makeCtx(),
      makeBaseConfig({
        is_cdc: false,
        table_name: "dd03l",
        keys: ["tabname", "fieldname"],
        columns: ["tabname", "fieldname", "position"],
        column_types: { tabname: "STRING", fieldname: "STRING", position: "INT64" },
        null_primary_key_handling: "sap_initial_value",
        assertions: blockingAssertions,
        partition: null,
      })
    );
    assert.match(
      blockingOnlySql,
      /INSERT INTO `proj\.sap_cdc\.acdoca` \(`tabname`, `fieldname`, `position`\)\n  SELECT COALESCE\(`tabname`, ''\) AS `tabname`, COALESCE\(`fieldname`, ''\) AS `fieldname`, `position`/
    );
    assert.match(
      blockingOnlySql,
      /CREATE OR REPLACE TABLE `proj\.sap_cdc\.acdoca`[\s\S]*SELECT COALESCE\(`tabname`, ''\) AS `tabname`, COALESCE\(`fieldname`, ''\) AS `fieldname`, `position`[\s\S]*PARTITION BY COALESCE\(`tabname`, ''\), COALESCE\(`fieldname`, ''\)/
    );

    // 2. Non-CDC RLS cold-start (WHERE FALSE keeps raw column list, INSERT selects COALESCE)
    const rlsNonCdcSql = sap_cdc.generateIncrementalMergeScript(
      makeCtx(),
      makeBaseConfig({
        is_cdc: false,
        table_name: "dd03l",
        keys: ["tabname", "fieldname"],
        columns: ["tabname", "fieldname", "position"],
        column_types: { tabname: "STRING", fieldname: "STRING", position: "INT64" },
        null_primary_key_handling: "sap_initial_value",
        security: rlsSecurity,
        partition: null,
      })
    );
    assert.match(
      rlsNonCdcSql,
      /CREATE TABLE `proj\.sap_cdc\.acdoca`[\s\S]*SELECT `tabname`, `fieldname`, `position`[\s\S]*WHERE FALSE;/
    );
    assert.match(
      rlsNonCdcSql,
      /INSERT INTO `proj\.sap_cdc\.acdoca` \(`tabname`, `fieldname`, `position`\)\n    SELECT COALESCE\(`tabname`, ''\) AS `tabname`, COALESCE\(`fieldname`, ''\) AS `fieldname`, `position`/
    );

    // 3. Missing column_types fails closed when sap_initial_value is active, while preserve remains allowed.
    assert.throws(
      () =>
        sap_cdc.generateIncrementalMergeScript(
          makeCtx(),
          makeBaseConfig({
            null_primary_key_handling: "sap_initial_value",
          })
        ),
      /column_types/
    );
    const noTypesPreserveSql = sap_cdc.generateIncrementalMergeScript(
      makeCtx(),
      makeBaseConfig({
        null_primary_key_handling: "preserve",
      })
    );
    assert.doesNotMatch(noTypesPreserveSql, /COALESCE\(`/);
    assert.match(noTypesPreserveSql, /INFORMATION_SCHEMA\.TABLE_OPTIONS/);
    assert.match(noTypesPreserveSql, /carries label cortex_null_pk_handling=sap_initial_value\*/);
    assert.match(
      noTypesPreserveSql,
      /ON \(T\.`mandt` = S\.`mandt` OR \(T\.`mandt` IS NULL AND S\.`mandt` IS NULL\)\)/
    );

    // 4. Non-CDC with empty keys is a safe no-op without guard or label
    const noKeysSql = sap_cdc.generateIncrementalMergeScript(
      makeCtx(),
      makeBaseConfig({
        is_cdc: false,
        keys: [],
        columns: ["mandt", "bukrs"],
        column_types: { mandt: "STRING", bukrs: "STRING" },
        null_primary_key_handling: "sap_initial_value",
        partition: null,
      })
    );
    assert.doesNotMatch(noKeysSql, /COALESCE\(`/);
    assert.doesNotMatch(noKeysSql, /QUALIFY/);
    assert.doesNotMatch(noKeysSql, /INFORMATION_SCHEMA\.TABLE_OPTIONS/);
    assert.doesNotMatch(noKeysSql, /cortex_null_pk_handling/);
  });
});

test("normalized_key_defaults applies DDIC CHAR ('') and NUMC(L) ('0'*L) defaults safely", () => {
  withVars(undefined, () => {
    const sql = sap_cdc.generateIncrementalMergeScript(
      makeCtx(),
      makeBaseConfig({
        table_name: "vbpa",
        keys: ["mandt", "vbeln", "posnr", "budat"],
        columns: ["mandt", "vbeln", "posnr", "budat", "kunnr", "recordstamp", "operation_flag"],
        column_types: {
          mandt: "STRING",
          vbeln: "STRING",
          posnr: "STRING",
          budat: "DATE",
          kunnr: "STRING",
        },
        null_primary_key_handling: "sap_initial_value",
        normalized_key_defaults: {
          mandt: "",
          vbeln: "",
          posnr: "000000",
          budat: "",
        },
        target_ref: "`proj.sap_cdc.vbpa`",
        source_ref: "`proj.sap_raw.vbpa`",
      })
    );
    assert.match(
      sql,
      /SELECT \* REPLACE \(COALESCE\(`mandt`, ''\) AS `mandt`, COALESCE\(`vbeln`, ''\) AS `vbeln`, COALESCE\(`posnr`, '000000'\) AS `posnr`\),/
    );
    assert.match(
      sql,
      /PARTITION BY COALESCE\(`mandt`, ''\), COALESCE\(`vbeln`, ''\), COALESCE\(`posnr`, '000000'\), `budat`/
    );
    assert.match(
      sql,
      /ON T\.`mandt` = S\.`mandt` AND T\.`vbeln` = S\.`vbeln` AND T\.`posnr` = S\.`posnr` AND \(T\.`budat` = S\.`budat` OR \(T\.`budat` IS NULL AND S\.`budat` IS NULL\)\)/
    );
    const updateMatch = sql.match(/THEN UPDATE SET([\s\S]*?)WHEN NOT MATCHED/);
    assert.ok(updateMatch);
    assert.doesNotMatch(updateMatch[1], /`posnr` = S\.`posnr`/);
    assert.doesNotMatch(updateMatch[1], /`budat` = S\.`budat`/);
    assert.match(updateMatch[1], /`kunnr` = S\.`kunnr`/);
    assert.match(sql, /INFORMATION_SCHEMA\.TABLE_OPTIONS/);
    assert.match(sql, /cortex_null_pk_handling/);
    const scenarioA = sql.slice(sql.indexOf("-- SCENARIO A: INITIAL LOAD"));
    assert.match(
      scenarioA,
      /SELECT COALESCE\(`mandt`, ''\) AS `mandt`, COALESCE\(`vbeln`, ''\) AS `vbeln`, COALESCE\(`posnr`, '000000'\) AS `posnr`, `budat`, `kunnr`/
    );

    // Explicit empty normalized_key_defaults ({}) disables normalization for unmapped keys and uses reverse guard.
    const emptyMapSql = sap_cdc.generateIncrementalMergeScript(
      makeCtx(),
      makeBaseConfig({
        table_name: "t009b",
        keys: ["mandt", "bdatj"],
        columns: ["mandt", "bdatj", "recordstamp", "operation_flag"],
        column_types: { mandt: "STRING", bdatj: "STRING" },
        null_primary_key_handling: "sap_initial_value",
        normalized_key_defaults: {},
      })
    );
    assert.doesNotMatch(emptyMapSql, /COALESCE\(`/);
    assert.match(emptyMapSql, /INFORMATION_SCHEMA\.TABLE_OPTIONS/);
    assert.match(emptyMapSql, /carries label cortex_null_pk_handling=sap_initial_value\*/);
    assert.doesNotMatch(emptyMapSql, /"""cortex_null_pk_handling""", """sap_initial_value/);
    assert.match(emptyMapSql, /\(T\.`bdatj` = S\.`bdatj` OR \(T\.`bdatj` IS NULL AND S\.`bdatj` IS NULL\)\)/);

    // Changing a single key default changes the fingerprint hash so DD03L upgrades require full refresh.
    const vbpaEmptyFallbackSql = sap_cdc.generateIncrementalMergeScript(
      makeCtx(),
      makeBaseConfig({
        table_name: "vbpa",
        keys: ["mandt", "vbeln", "posnr", "budat"],
        columns: ["mandt", "vbeln", "posnr", "budat", "kunnr", "recordstamp", "operation_flag"],
        column_types: {
          mandt: "STRING",
          vbeln: "STRING",
          posnr: "STRING",
          budat: "DATE",
          kunnr: "STRING",
        },
        null_primary_key_handling: "sap_initial_value",
        normalized_key_defaults: { mandt: "", vbeln: "", posnr: "" },
      })
    );
    const numcLabel = sql.match(/"""cortex_null_pk_handling""", """(sap_initial_value_[0-9a-f]{8})"""/)[1];
    const fallbackLabel = vbpaEmptyFallbackSql.match(
      /"""cortex_null_pk_handling""", """(sap_initial_value_[0-9a-f]{8})"""/
    )[1];
    assert.notEqual(numcLabel, fallbackLabel);
  });
});

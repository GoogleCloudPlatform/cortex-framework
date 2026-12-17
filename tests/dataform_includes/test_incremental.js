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

const incremental = require("../../src/dataform_includes/incremental.js");
const sql_helper = require("../../src/dataform_includes/sql_helper.js");

const SELF = "`proj.ds.tbl`";

function withProjectVars(vars, fn) {
  const hadDataform = Object.prototype.hasOwnProperty.call(global, "dataform");
  const prevDataform = global.dataform;
  try {
    global.dataform = { projectConfig: { vars } };
    return fn();
  } finally {
    if (hadDataform) {
      global.dataform = prevDataform;
    } else {
      delete global.dataform;
    }
  }
}

function ctx(isIncremental = true) {
  return {
    when: (condition, ifTrue, ifFalse) => (condition ? ifTrue : ifFalse),
    incremental: () => isIncremental,
    self: () => SELF,
  };
}

// Expected filter for a list of fully resolved source columns, target column, and lookback minutes.
function expectedSubquery(
  targetColumn = "source_last_updated_at",
  lookbackMinutes = 30,
  selfPartitionFilter = ""
) {
  const whereClause = selfPartitionFilter ? `\n      WHERE ${selfPartitionFilter}` : "";
  return `(
      SELECT IF(
        MAX(${targetColumn}) IS NULL,
        TIMESTAMP("1900-12-25 05:30:00+00"),
        TIMESTAMP_SUB(MAX(${targetColumn}), INTERVAL ${lookbackMinutes} MINUTE)
      )
      FROM ${SELF}${whereClause}
    )`;
}

function expectedLhs(columns) {
  if (columns.length === 1) {
    return columns[0];
  }
  const checks = columns.map((col) => `IFNULL(${col}, TIMESTAMP('1900-01-01 00:00:00+00'))`);
  return `GREATEST(${checks.join(", ")})`;
}

function expected(
  columns,
  targetColumn = "source_last_updated_at",
  lookbackMinutes = 30,
  selfPartitionFilter = ""
) {
  return `${expectedLhs(columns)} >= ${expectedSubquery(
    targetColumn,
    lookbackMinutes,
    selfPartitionFilter
  )}`;
}

function expectedOverride(
  columns,
  watermark,
  targetColumn = "source_last_updated_at",
  lookbackMinutes = 30,
  selfPartitionFilter = ""
) {
  const defaultSubquery = expectedSubquery(targetColumn, lookbackMinutes, selfPartitionFilter);
  return `${expectedLhs(columns)} >= LEAST(\n      TIMESTAMP('${watermark}'),\n      ${defaultSubquery}\n    )`;
}

test("existing SAP and Salesforce forms emit bare single-column predicates and GREATEST multi-column predicates", () => {
  assert.equal(incremental.getFilter(ctx()), expected(["recordstamp"]));
  assert.equal(
    incremental.getFilter(ctx(), ["bseg", "bkpf"]),
    expected(["bseg.recordstamp", "bkpf.recordstamp"])
  );
  assert.equal(incremental.getFilter(ctx(), "fdsb"), expected(["fdsb.recordstamp"]));
  assert.equal(
    incremental.getFilter(ctx(), ["opp", "acc"], "sfdc"),
    expected(["opp.SystemModstamp", "acc.SystemModstamp"])
  );
  assert.equal(
    incremental.getFilter(ctx(), ["opp"], { sourceType: "SFDC" }),
    expected(["opp.SystemModstamp"])
  );
  assert.equal(
    incremental.getFilter(ctx(), ["a.updated_at", "b.recordstamp"]),
    expected(["a.updated_at", "b.recordstamp"])
  );
  assert.equal(
    incremental.getFilter(ctx(), ["t"], { targetColumn: "last_change_ts" }),
    expected(["t.recordstamp"], "last_change_ts")
  );
  assert.equal(incremental.getFilter(ctx(), ["t"], null), expected(["t.recordstamp"]));
  assert.equal(incremental.getFilter(ctx(), undefined, "sfdc"), expected(["SystemModstamp"]));
  assert.equal(incremental.getFilter(ctx(), null, "salesforce"), expected(["SystemModstamp"]));
});

test("returns an empty string outside incremental runs without calling ctx.self()", () => {
  const nonIncCtx = {
    when: (condition, ifTrue, ifFalse) => (condition ? ifTrue : ifFalse),
    incremental: () => false,
    self: () => {
      throw new Error("ctx.self() must not be evaluated outside incremental runs");
    },
  };
  assert.equal(incremental.getFilter(nonIncCtx, ["bseg"]), "");
  assert.equal(incremental.getFilter(nonIncCtx, ["src"], { timestampColumn: "changed_at" }), "");
  withProjectVars({ cortex_watermark_override: "2025-01-01T00:00:00Z" }, () => {
    assert.equal(incremental.getFilter(nonIncCtx, ["src"]), "");
  });
});

test("timestampColumn supplies the default column for any source", () => {
  const options = { timestampColumn: "changed_at" };
  assert.equal(
    incremental.getFilter(ctx(), ["orders", "items"], options),
    expected(["orders.changed_at", "items.changed_at"])
  );
  assert.equal(incremental.getFilter(ctx(), "changed_at", options), expected(["changed_at"]));
  assert.equal(incremental.getFilter(ctx(), "CHANGED_AT", options), expected(["CHANGED_AT"]));
  assert.equal(incremental.getFilter(ctx(), undefined, options), expected(["changed_at"]));
  assert.equal(incremental.getFilter(ctx(), [], options), expected(["changed_at"]));
  assert.equal(
    incremental.getFilter(ctx(), ["orders", "sap_tbl.recordstamp"], {
      timestampColumn: "changed_at",
      targetColumn: "last_change_ts",
    }),
    expected(["orders.changed_at", "sap_tbl.recordstamp"], "last_change_ts")
  );
});

test("lookbackMinutes accepts any non-negative integer number or digit string including large windows", () => {
  assert.equal(
    incremental.getFilter(ctx(), ["acdoca"], { lookbackMinutes: 120 }),
    expected(["acdoca.recordstamp"], "source_last_updated_at", 120)
  );
  assert.equal(
    incremental.getFilter(ctx(), ["acdoca"], { lookbackMinutes: " 045 " }),
    expected(["acdoca.recordstamp"], "source_last_updated_at", 45)
  );
  assert.equal(
    incremental.getFilter(ctx(), ["acdoca"], { lookbackMinutes: 0 }),
    expected(["acdoca.recordstamp"], "source_last_updated_at", 0)
  );
  assert.equal(
    incremental.getFilter(ctx(), ["acdoca"], { lookbackMinutes: "00" }),
    expected(["acdoca.recordstamp"], "source_last_updated_at", 0)
  );
  assert.equal(
    incremental.getFilter(ctx(), ["acdoca"], { lookbackMinutes: 600000 }),
    expected(["acdoca.recordstamp"], "source_last_updated_at", 600000)
  );
  assert.equal(
    incremental.getFilter(ctx(), ["acdoca"], { lookbackMinutes: "1051200" }),
    expected(["acdoca.recordstamp"], "source_last_updated_at", 1051200)
  );
});

test("dataform.projectConfig.vars override per-call options, clamp via LEAST, and ignore empty strings", () => {
  withProjectVars(
    {
      cortex_watermark_override: "  2026-02-01T00:00:00Z  ",
      cortex_lookback_minutes: "240",
    },
    () => {
      assert.equal(
        incremental.getFilter(ctx(), ["acdoca"], { lookbackMinutes: 15 }),
        expectedOverride(["acdoca.recordstamp"], "2026-02-01T00:00:00Z", "source_last_updated_at", 240)
      );
      assert.equal(
        incremental.getFilter(ctx(), ["bseg", "bkpf"]),
        expectedOverride(
          ["bseg.recordstamp", "bkpf.recordstamp"],
          "2026-02-01T00:00:00Z",
          "source_last_updated_at",
          240
        )
      );
    }
  );

  withProjectVars({ cortex_watermark_override: "2025-06-15 08:00:00+02:00" }, () => {
    assert.equal(
      incremental.getFilter(ctx(), "opp", {
        sourceType: "sfdc",
        targetColumn: "last_change_ts",
        lookbackMinutes: 1440,
      }),
      expectedOverride(["opp.SystemModstamp"], "2025-06-15 08:00:00+02:00", "last_change_ts", 1440)
    );
  });

  withProjectVars({ cortex_lookback_minutes: "1440" }, () => {
    assert.equal(
      incremental.getFilter(ctx(), ["acdoca"], { lookbackMinutes: 10 }),
      expected(["acdoca.recordstamp"], "source_last_updated_at", 1440)
    );
  });

  withProjectVars({ cortex_watermark_override: "", cortex_lookback_minutes: "" }, () => {
    assert.equal(
      incremental.getFilter(ctx(), ["acdoca"], { lookbackMinutes: 15 }),
      expected(["acdoca.recordstamp"], "source_last_updated_at", 15)
    );
  });

  const protoVars = Object.create({
    cortex_watermark_override: "2099-01-01T00:00:00Z",
    cortex_lookback_minutes: "999",
  });
  withProjectVars(protoVars, () => {
    assert.equal(incremental.getFilter(ctx(), ["acdoca"]), expected(["acdoca.recordstamp"]));
  });

  const protoOptions = Object.create({
    lookbackMinutes: 999,
    targetColumn: "inherited_target",
    sourceType: "sfdc",
    timestampColumn: "inherited_ts",
  });
  assert.equal(
    incremental.getFilter(ctx(), ["acdoca"], protoOptions),
    expected(["acdoca.recordstamp"])
  );
});

function assertRejected(columns, options, ...fragments) {
  for (const isIncremental of [true, false]) {
    assert.throws(
      () => incremental.getFilter(ctx(isIncremental), columns, options),
      (err) =>
        err.message.startsWith("incremental.getFilter: ") &&
        fragments.every((fragment) => err.message.includes(fragment))
    );
  }
}

test("validates vars.cortex_watermark_override and lookbackMinutes at compile time", () => {
  for (const badWatermark of [
    "   ",
    123,
    "2025-01-01",
    "2025-01-01T00:00:00",
    "2025-01-01 00:00:00 Europe/Berlin",
    "2025-02-30T00:00:00Z",
    "2025-01-01') OR 1=1 --",
    "1900-01-01T00:00:00Z",
    "1899-12-31T23:59:59Z",
    "2099-01-01T00:00:00Z",
  ]) {
    withProjectVars({ cortex_watermark_override: badWatermark }, () => {
      assertRejected(["o"], {}, "'vars.cortex_watermark_override'");
    });
  }

  withProjectVars({ cortex_watermark_override: "1900-01-01T00:00:00Z" }, () => {
    assertRejected(["o"], {}, "--full-refresh", "cortex_full_refresh");
  });

  withProjectVars({ cortex_watermark_override: "2099-01-01T00:00:00Z" }, () => {
    assertRejected(["o"], {}, "must not be in the future");
  });

  withProjectVars({ cortex_watermark_override: "1900-01-01T00:00:00.000001Z" }, () => {
    assert.equal(
      incremental.getFilter(ctx(), ["o"]),
      expectedOverride(["o.recordstamp"], "1900-01-01T00:00:00.000001Z")
    );
  });

  for (const bad of [
    "",
    "  ",
    null,
    true,
    -5,
    1.5,
    NaN,
    Infinity,
    5259601,
    "5259601",
    "99999999999999999999999999",
    "30 MINUTE",
    "30 MINUTE) FROM x; --",
    "1; DROP TABLE t",
  ]) {
    assertRejected(
      ["o"],
      { lookbackMinutes: bad },
      "'lookbackMinutes' must be an integer between 0 and 5259600"
    );
  }

  withProjectVars({ cortex_lookback_minutes: "10 MINUTE) OR TRUE --" }, () => {
    assertRejected(["o"], {}, "'vars.cortex_lookback_minutes' must be an integer between 0 and 5259600");
  });
  withProjectVars({ cortex_lookback_minutes: "5259601" }, () => {
    assertRejected(["o"], {}, "'vars.cortex_lookback_minutes' must be an integer between 0 and 5259600");
  });
  withProjectVars({ cortex_lookback_minutes: "5259600" }, () => {
    assert.equal(
      incremental.getFilter(ctx(), ["o"]),
      expected(["o.recordstamp"], "source_last_updated_at", 5259600)
    );
  });
});

test("an unknown sourceType fails instead of falling back to the SAP column", () => {
  assertRejected(
    ["orders"],
    { sourceType: "oracle" },
    'unknown sourceType "oracle"',
    "known: sap, sfdc, salesforce",
    "timestampColumn"
  );
  for (const sourceType of ["constructor", "__proto__", "toString", "", null, 42]) {
    assertRejected(["orders"], { sourceType }, "unknown sourceType");
  }
});

test("a string option is a source type and nothing else", () => {
  assertRejected(["opp"], "sdfc", 'unknown source type "sdfc"', '{ targetColumn: "sdfc" }');
  assertRejected(["t"], "last_change_ts", '{ targetColumn: "last_change_ts" }');
  assertRejected(["t"], "constructor", "unknown source type");
});

test("unknown option keys (including removed watermarkOverride) and unsupported option types fail", () => {
  assertRejected(["o"], { watermarkOverride: "2025-01-01T00:00:00Z" }, "unknown option(s) watermarkOverride");
  assertRejected(["o"], { timestampColum: "changed_at" }, "unknown option(s) timestampColum");
  assertRejected(["o"], { source_type: "sfdc" }, "unknown option(s) source_type");
  assertRejected(["o"], { lookbackInterval: "30 MINUTE" }, "unknown option(s) lookbackInterval");
  assertRejected(["o"], ["sfdc"], "options must be");
  assertRejected(["o"], 5, "options must be");
});

test("sourceType and timestampColumn cannot be combined", () => {
  assertRejected(["o"], { timestampColumn: "changed_at", sourceType: "sfdc" }, "not both");
  assertRejected(["o"], { timestampColumn: "changed_at", sourceType: "oracle" }, "not both");
});

test("a given string option value must be a non-empty string", () => {
  for (const bad of ["", "  ", null, 0, 42]) {
    assertRejected(["o"], { timestampColumn: bad }, "'timestampColumn' must be a non-empty string");
    assertRejected(["o"], { targetColumn: bad }, "'targetColumn' must be a non-empty string");
  }
});

test("each column or alias must be a non-empty string", () => {
  for (const bad of [[42], ["", "o"], ["o", null], "", 0, {}]) {
    assertRejected(bad, {}, "must be a non-empty string");
  }
});

test("timestampColumn is inserted as given, like every other column and alias", () => {
  assert.equal(
    incremental.getFilter(ctx(), ["orders"], { timestampColumn: "`changed-at`" }),
    expected(["orders.`changed-at`"])
  );
  assert.equal(
    incremental.getFilter(ctx(), ["orders"], { timestampColumn: "meta.changed_at" }),
    expected(["orders.meta.changed_at"])
  );
});

test("getWhere wraps getFilter and accepts the same options", () => {
  const warning = "-- Deprecation Warning: Please adjust your JS file to use the new getFilter approach.\n";
  assert.equal(
    incremental.getWhere(ctx(), "Table1.recordstamp"),
    `${warning}WHERE ${expected(["Table1.recordstamp"])}`
  );
  assert.equal(
    incremental.getWhere(ctx(), ["orders"], { timestampColumn: "changed_at" }),
    `${warning}WHERE ${expected(["orders.changed_at"])}`
  );
  withProjectVars({ cortex_watermark_override: "2025-05-01T00:00:00Z" }, () => {
    assert.equal(
      incremental.getWhere(ctx(), ["orders"]),
      `${warning}WHERE ${expectedOverride(["orders.recordstamp"], "2025-05-01T00:00:00Z")}`
    );
  });
  assert.equal(incremental.getWhere(ctx(false), ["orders"]), warning);
});

test("table-level lookbackMinutes incremental context follows vars > options > tableConfig > default", () => {
  const tableCtx = sql_helper.attachIncrementalContext(ctx(true), {
    tableLookbackMinutes: 1440,
  });

  assert.equal(
    incremental.getFilter(tableCtx, ["acdoca"]),
    expected(["acdoca.recordstamp"], "source_last_updated_at", 1440)
  );
  assert.equal(
    incremental.getFilter(tableCtx, ["acdoca"], { lookbackMinutes: 60 }),
    expected(["acdoca.recordstamp"], "source_last_updated_at", 60)
  );
  withProjectVars({ cortex_watermark_override: "2025-01-01T00:00:00Z" }, () => {
    assert.equal(
      incremental.getFilter(tableCtx, ["acdoca"]),
      expectedOverride(["acdoca.recordstamp"], "2025-01-01T00:00:00Z", "source_last_updated_at", 1440)
    );
  });
  withProjectVars({ cortex_lookback_minutes: "90" }, () => {
    assert.equal(
      incremental.getFilter(tableCtx, ["acdoca"], { lookbackMinutes: 60 }),
      expected(["acdoca.recordstamp"], "source_last_updated_at", 90)
    );
  });

  const badTableCtx = sql_helper.attachIncrementalContext(ctx(false), {
    tableLookbackMinutes: -5,
  });
  assert.throws(
    () => incremental.getFilter(badTableCtx, ["acdoca"]),
    /'tableConfig\.lookbackMinutes' must be an integer between 0 and 5259600/
  );
});

test("selfPartitionFilter incremental context injects WHERE predicate into self-table MAX subqueries", () => {
  const partFilter = "(`posting_date` IS NOT NULL OR `posting_date` IS NULL)";
  const rpfCtx = sql_helper.attachIncrementalContext(ctx(true), {
    selfPartitionFilter: partFilter,
  });

  assert.equal(
    incremental.getFilter(rpfCtx, ["acdoca"]),
    expected(["acdoca.recordstamp"], "source_last_updated_at", 30, partFilter)
  );
  withProjectVars({ cortex_watermark_override: "2025-01-01T00:00:00Z" }, () => {
    assert.equal(
      incremental.getFilter(rpfCtx, ["acdoca"]),
      expectedOverride(
        ["acdoca.recordstamp"],
        "2025-01-01T00:00:00Z",
        "source_last_updated_at",
        30,
        partFilter
      )
    );
  });
});

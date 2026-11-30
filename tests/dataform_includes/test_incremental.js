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

const SELF = "`proj.ds.tbl`";

function ctx(isIncremental = true) {
  return {
    when: (condition, ifTrue, ifFalse) => (condition ? ifTrue : ifFalse),
    incremental: () => isIncremental,
    self: () => SELF,
  };
}

// Expected filter for a list of fully resolved source columns and a target column.
function expected(columns, targetColumn = "source_last_updated_at") {
  const checks = columns.map((col) => `IFNULL(${col}, TIMESTAMP('1900-01-01 00:00:00+00'))`);
  const greatest = checks.length > 1 ? `GREATEST(${checks.join(", ")})` : checks[0];
  return `${greatest} >= (
      SELECT TIMESTAMP_SUB(
        IFNULL(MAX(${targetColumn}), TIMESTAMP("1900-12-25 05:30:00+00")),
        INTERVAL 30 MINUTE
      )
      FROM ${SELF}
    )`;
}

test("existing SAP and Salesforce forms are unchanged", () => {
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
  // The target column is set with the targetColumn option.
  assert.equal(
    incremental.getFilter(ctx(), ["t"], { targetColumn: "last_change_ts" }),
    expected(["t.recordstamp"], "last_change_ts")
  );
  // Omitted and null options both mean the defaults.
  assert.equal(incremental.getFilter(ctx(), ["t"], null), expected(["t.recordstamp"]));
  // With no columns, the default column of the source type is used.
  assert.equal(incremental.getFilter(ctx(), undefined, "sfdc"), expected(["SystemModstamp"]));
  assert.equal(incremental.getFilter(ctx(), null, "salesforce"), expected(["SystemModstamp"]));
});

test("returns an empty string outside incremental runs", () => {
  assert.equal(incremental.getFilter(ctx(false), ["bseg"]), "");
  assert.equal(incremental.getFilter(ctx(false), ["src"], { timestampColumn: "changed_at" }), "");
});

test("timestampColumn supplies the default column for any source", () => {
  const options = { timestampColumn: "changed_at" };
  // Aliases expand with the custom column.
  assert.equal(
    incremental.getFilter(ctx(), ["orders", "items"], options),
    expected(["orders.changed_at", "items.changed_at"])
  );
  // The column itself, passed without an alias, is used as a column and not as an alias.
  assert.equal(incremental.getFilter(ctx(), "changed_at", options), expected(["changed_at"]));
  assert.equal(incremental.getFilter(ctx(), "CHANGED_AT", options), expected(["CHANGED_AT"]));
  // With no columns, the custom column is the default.
  assert.equal(incremental.getFilter(ctx(), undefined, options), expected(["changed_at"]));
  assert.equal(incremental.getFilter(ctx(), [], options), expected(["changed_at"]));
  // Qualified columns are still used as given, and targetColumn still applies.
  assert.equal(
    incremental.getFilter(ctx(), ["orders", "sap_tbl.recordstamp"], {
      timestampColumn: "changed_at",
      targetColumn: "last_change_ts",
    }),
    expected(["orders.changed_at", "sap_tbl.recordstamp"], "last_change_ts")
  );
});

// Asserts that the call throws an incremental.getFilter error containing every given fragment.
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

test("an unknown sourceType fails instead of falling back to the SAP column", () => {
  // Rejected on non-incremental runs too, so the mistake is caught on the first build.
  assertRejected(
    ["orders"],
    { sourceType: "oracle" },
    'unknown sourceType "oracle"',
    "known: sap, sfdc, salesforce",
    "timestampColumn"
  );
  // Inherited Object properties are not source types.
  for (const sourceType of ["constructor", "__proto__", "toString", "", null, 42]) {
    assertRejected(["orders"], { sourceType }, "unknown sourceType");
  }
});

test("a string option is a source type and nothing else", () => {
  // A typo is an error, not a silently accepted target column.
  assertRejected(["opp"], "sdfc", 'unknown source type "sdfc"', '{ targetColumn: "sdfc" }');
  assertRejected(["t"], "last_change_ts", '{ targetColumn: "last_change_ts" }');
  assertRejected(["t"], "constructor", "unknown source type");
});

test("unknown option keys and unsupported option types fail", () => {
  assertRejected(["o"], { timestampColum: "changed_at" }, "unknown option(s) timestampColum");
  assertRejected(["o"], { source_type: "sfdc" }, "unknown option(s) source_type");
  assertRejected(["o"], ["sfdc"], "options must be");
  assertRejected(["o"], 5, "options must be");
});

test("sourceType and timestampColumn cannot be combined", () => {
  assertRejected(["o"], { timestampColumn: "changed_at", sourceType: "sfdc" }, "not both");
  assertRejected(["o"], { timestampColumn: "changed_at", sourceType: "oracle" }, "not both");
});

test("a given option value must be a non-empty string", () => {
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
  // A quoted BigQuery column name is valid SQL and must not be rejected or altered.
  assert.equal(
    incremental.getFilter(ctx(), ["orders"], { timestampColumn: "`changed-at`" }),
    expected(["orders.`changed-at`"])
  );
  // A nested field path works the same way.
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
  assert.equal(incremental.getWhere(ctx(false), ["orders"]), warning);
});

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

const dateInclude = require("../../src/dataform_includes/date.js");

test("module.exports exposes only getDateDimension", () => {
  assert.deepEqual(Object.keys(dateInclude), ["getDateDimension"]);
  assert.equal(typeof dateInclude.getDateDimension, "function");
});

test("getDateDimension emits fixed SQL expressions and omits defective patterns", () => {
  const sql = dateInclude.getDateDimension();

  assert.match(sql, /LPAD\(CAST\(EXTRACT\(WEEK FROM dt\) AS STRING\), 2, '0'\) as cal_week_str,/);
  assert.match(
    sql,
    /DATE_DIFF\(dt, DATE_ADD\(DATE_TRUNC\(dt, YEAR\), INTERVAL 6 MONTH\), DAY\) \+ 1\s*\n\s*\) as day_of_semester,/
  );
  assert.match(sql, /\(EXTRACT\(ISOWEEK FROM LAST_DAY\(dt, ISOYEAR\)\) = 53\) as has_53_weeks/);
  assert.match(
    sql,
    /DATE_SUB\(\s*\n\s*DATE_TRUNC\(CURRENT_DATE\(\), YEAR\), INTERVAL 20 YEAR\),/
  );
  assert.match(
    sql,
    /LAST_DAY\(DATE_ADD\(CURRENT_DATE\(\), INTERVAL 20 YEAR\), YEAR\),/
  );

  assert.doesNotMatch(sql, /'0'\s*\|\|\s*\(EXTRACT\(WEEK/);
  assert.doesNotMatch(sql, /DATE_SUB\(dt, INTERVAL 3 MONTH\)/);
  assert.doesNotMatch(sql, /EXTRACT\(WEEK FROM LAST_DAY\(dt, ISOYEAR\)\)/);
});

test("getDateDimension accepts undefined/null defaults and non-negative base-10 integer offsets", () => {
  const validCases = [
    [undefined, undefined, "INTERVAL 20 YEAR", "INTERVAL 20 YEAR"],
    [null, null, "INTERVAL 20 YEAR", "INTERVAL 20 YEAR"],
    [undefined, 5, "INTERVAL 20 YEAR", "INTERVAL 5 YEAR"],
    [3, null, "INTERVAL 3 YEAR", "INTERVAL 20 YEAR"],
    [0, 0, "INTERVAL 0 YEAR", "INTERVAL 0 YEAR"],
    [1, 5, "INTERVAL 1 YEAR", "INTERVAL 5 YEAR"],
    [1000, 1000, "INTERVAL 1000 YEAR", "INTERVAL 1000 YEAR"],
    ["5", " 05 ", "INTERVAL 5 YEAR", "INTERVAL 5 YEAR"],
    ["0", "00", "INTERVAL 0 YEAR", "INTERVAL 0 YEAR"],
    ["10", "1000", "INTERVAL 10 YEAR", "INTERVAL 1000 YEAR"],
  ];

  for (const [startYearsPast, endYearsFuture, expectedPast, expectedFuture] of validCases) {
    const sql = dateInclude.getDateDimension(startYearsPast, endYearsFuture);
    assert.match(
      sql,
      new RegExp(`DATE_TRUNC\\(CURRENT_DATE\\(\\), YEAR\\), ${expectedPast}\\)`),
      `startYearsPast=${JSON.stringify(startYearsPast)}`
    );
    assert.match(
      sql,
      new RegExp(`LAST_DAY\\(DATE_ADD\\(CURRENT_DATE\\(\\), ${expectedFuture}\\), YEAR\\)`),
      `endYearsFuture=${JSON.stringify(endYearsFuture)}`
    );
  }
});

test("getDateDimension fails fast on invalid, non-base-10, negative, fractional, or out-of-range offsets", () => {
  const invalidValues = [
    "",
    "   ",
    "abc",
    "1e2",
    "0x10",
    "0b10",
    "0o10",
    "+5",
    "-0",
    -0,
    true,
    false,
    [],
    [5],
    {},
    NaN,
    Infinity,
    -Infinity,
    -1,
    1.5,
    1001,
    "1001",
    1e21,
    "99999999999999999999999999",
    "1 YEAR); DROP TABLE x; --",
  ];

  for (const invalid of invalidValues) {
    assert.throws(
      () => dateInclude.getDateDimension(invalid, 20),
      /date\.getDateDimension: 'startYearsPast' must be an integer between 0 and 1000/,
      `startYearsPast=${String(invalid)}`
    );
    assert.throws(
      () => dateInclude.getDateDimension(20, invalid),
      /date\.getDateDimension: 'endYearsFuture' must be an integer between 0 and 1000/,
      `endYearsFuture=${String(invalid)}`
    );
  }

  // Ensure non-JSON-distinct numeric values report their actual value rather than 0 or null.
  assert.throws(() => dateInclude.getDateDimension(-0, 20), /got -0\./);
  assert.throws(() => dateInclude.getDateDimension(NaN, 20), /got NaN\./);
  assert.throws(() => dateInclude.getDateDimension(20, Infinity), /got Infinity\./);
});

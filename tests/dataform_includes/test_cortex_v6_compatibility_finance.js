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

/**
 * Unit tests for the due-date SQL helpers in
 * src/data_modules/cortex_v6_compatibility/includes/finance.js.
 *
 * The helpers generate BigQuery SQL that mirrors the SAP function module
 * DETERMINE_DUE_DATE (SAPLFREP):
 *   - net due date: baseline + ZBD3T, else ZBD2T, else ZBD1T, where a day field
 *     (DEC 3) is initial when 0;
 *   - SK1DT: baseline + ZBD1T if ZBD1T or ZBD2T is not initial, else NETDT;
 *   - SK2DT: baseline + ZBD2T if ZBD2T is not initial, else NETDT;
 *   - baseline: ZFBDT, or BLDAT when ZFBDT is initial;
 *   - unreferenced customer credit memo (SHKZG 'H', REBZG initial): due
 *     immediately, SK1DT = SK2DT = NETDT;
 *   - all date arithmetic uses SAFE.DATE_ADD so placeholder baseline dates
 *     near 9999-12-31 yield NULL instead of "Overflow in DATE + INT64".
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const Module = require("node:module");
const path = require("node:path");

const COMPAT_INCLUDES = path.resolve(
  __dirname, "..", "..", "src", "data_modules", "cortex_v6_compatibility", "includes"
);

// Dataform resolves `includes/<name>.js` from the flattened dist/includes
// directory; map it to the compatibility include sources for this test.
const originalResolveFilename = Module._resolveFilename;
Module._resolveFilename = function resolveCompatIncludes(request, parent, isMain, options) {
  if (request.startsWith("includes/")) {
    const candidate = path.join(COMPAT_INCLUDES, request.slice("includes/".length));
    if (fs.existsSync(candidate)) {
      return originalResolveFilename.call(this, candidate, parent, isMain, options);
    }
  }
  return originalResolveFilename.call(this, request, parent, isMain, options);
};

const finance = require(path.join(COMPAT_INCLUDES, "finance.js"));

const ARGS = ["KOART", "ZFBDT", "BLDAT", "SHKZG", "REBZG", "ZBD3T", "ZBD2T", "ZBD1T"];
const BASELINE = "IF(KOART = 'D' AND ZFBDT IS NULL, BLDAT, ZFBDT)";
const CREDIT_MEMO = "(KOART = 'D' AND SHKZG = 'H' AND COALESCE(TRIM(REBZG), '') = '')";

/** Collapses whitespace so assertions do not depend on SQL formatting. */
function norm(sql) {
  return sql.replace(/\s+/g, " ").trim();
}

const netSql = norm(finance.netDueDate(...ARGS));
const sk1Sql = norm(finance.dueDateForCashDiscount1(...ARGS));
const sk2Sql = norm(finance.dueDateForCashDiscount2(...ARGS));

test("netDueDate evaluates ZBD3T -> ZBD2T -> ZBD1T with 0 treated as initial", () => {
  const i3 = netSql.indexOf("COALESCE(ZBD3T, 0) <> 0 THEN ZBD3T");
  const i2 = netSql.indexOf("COALESCE(ZBD2T, 0) <> 0 THEN ZBD2T");
  const i1 = netSql.indexOf("WHEN KOART = 'D' THEN COALESCE(ZBD1T, 0)");
  assert.ok(i3 >= 0 && i2 > i3 && i1 > i2, netSql);
});

test("no helper treats a zero day field as set (no IS NOT NULL on ZBD fields)", () => {
  for (const sql of [netSql, sk1Sql, sk2Sql]) {
    assert.doesNotMatch(sql, /ZBD[123]T IS NOT NULL/, sql);
  }
});

test("all helpers use the same baseline date with the BLDAT fallback", () => {
  assert.ok(netSql.includes(`SAFE.DATE_ADD( ${BASELINE},`), netSql);
  assert.ok(sk1Sql.includes(`SAFE.DATE_ADD(${BASELINE}, INTERVAL CAST(COALESCE(ZBD1T, 0) AS INT64) DAY)`), sk1Sql);
  assert.ok(sk2Sql.includes(`SAFE.DATE_ADD(${BASELINE}, INTERVAL CAST(ZBD2T AS INT64) DAY)`), sk2Sql);
  // The raw baseline column must not be used without the fallback.
  for (const sql of [sk1Sql, sk2Sql]) {
    assert.doesNotMatch(sql, /DATE_ADD\(ZFBDT,/, sql);
  }
});

test("all date arithmetic is overflow-safe (SAFE.DATE_ADD only)", () => {
  for (const sql of [netSql, sk1Sql, sk2Sql]) {
    assert.ok(sql.includes("SAFE.DATE_ADD("), sql);
    // Every DATE_ADD must be the SAFE variant; a plain DATE_ADD fails the whole
    // query with "Overflow in DATE + INT64" for baselines near 9999-12-31.
    assert.doesNotMatch(sql, /(?<!SAFE\.)DATE_ADD\(/, sql);
    assert.doesNotMatch(sql, /(?<!SAFE\.)DATE_SUB\(/, sql);
  }
});

test("unreferenced customer credit memos are due immediately in all helpers", () => {
  assert.ok(netSql.includes(`IF(${CREDIT_MEMO}, 0,`), netSql);
  // SK1DT/SK2DT fall back to the net due date for credit memos (first branch).
  for (const sql of [sk1Sql, sk2Sql]) {
    const caseStart = sql.indexOf("CASE WHEN ");
    assert.equal(sql.indexOf(`WHEN ${CREDIT_MEMO} THEN SAFE.DATE_ADD(`), caseStart + "CASE ".length, sql);
  }
});

test("cash discount helpers apply the same KOART 'D' guard as netDueDate", () => {
  assert.ok(
    sk1Sql.includes("WHEN KOART = 'D' AND (COALESCE(ZBD1T, 0) <> 0 OR COALESCE(ZBD2T, 0) <> 0) THEN"),
    sk1Sql
  );
  assert.ok(sk2Sql.includes("WHEN KOART = 'D' AND COALESCE(ZBD2T, 0) <> 0 THEN"), sk2Sql);
  // Everything else (incl. vendor items) uses the net due date, like netDueDate.
  for (const sql of [sk1Sql, sk2Sql]) {
    assert.ok(sql.endsWith(`ELSE ${netSql} END`), sql);
  }
});

test("helpers interpolate the given column expressions only", () => {
  const custom = norm(finance.dueDateForCashDiscount2(
    "B.KOART", "B.ZFBDT", "K.BLDAT", "B.SHKZG", "B.REBZG", "B.ZBD3T", "B.ZBD2T", "B.ZBD1T"
  ));
  assert.ok(custom.includes("IF(B.KOART = 'D' AND B.ZFBDT IS NULL, K.BLDAT, B.ZFBDT)"), custom);
  assert.doesNotMatch(custom, /\bKOART\b(?<!B\.KOART)/, custom);
});

test("accounts_payable vendor NetDueDate uses SAFE.DATE_ADD", () => {
  const ap = fs.readFileSync(path.resolve(
    __dirname, "..", "..", "src", "data_modules", "cortex_v6_compatibility", "sap", "products",
    "accounts_payable", "definitions", "accounts_payable.js"
  ), "utf8");
  const end = ap.indexOf(") AS NetDueDate");
  assert.ok(end > 0, "NetDueDate expression not found");
  const start = ap.lastIndexOf("DATE_ADD(", end);
  assert.ok(start > 0, "NetDueDate DATE_ADD not found");
  assert.equal(ap.slice(start - "SAFE.".length, start), "SAFE.", ap.slice(start - 40, start + 20));
});

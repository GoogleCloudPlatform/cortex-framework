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

const poHelper = require("../../src/data_modules/cortex/includes/po_helper.js");

test("getOpenQuantity preserves 3-argument backward-compatible SQL with NULL-safe COALESCE and exact 'X' check", () => {
  const expr = poHelper.getOpenQuantity("eket.menge", "eket.wemng", "ekpo.elikz");

  assert.equal(
    expr,
    [
      "IF(",
      "    COALESCE(TRIM(CAST(ekpo.elikz AS STRING)), '') = 'X'",
      "      OR (COALESCE(eket.menge, 0) - COALESCE(eket.wemng, 0)) <= 0,",
      "    0,",
      "    COALESCE(eket.menge, 0) - COALESCE(eket.wemng, 0)",
      "  )",
    ].join("\n")
  );
  assert.doesNotMatch(expr, /UPPER\s*\(/i);
  assert.doesNotMatch(expr, /!=\s*''/);
});

test("getOpenQuantity appends COALESCE(TRIM(CAST(... AS STRING)), '') != '' checks for zeroingFlags", () => {
  const expr = poHelper.getOpenQuantity(
    "eket.menge",
    "eket.wemng",
    "ekpo.elikz",
    ["ekpo.loekz", "ekko.loekz", "ekpo.stapo"]
  );

  assert.equal(
    expr,
    [
      "IF(",
      "    COALESCE(TRIM(CAST(ekpo.elikz AS STRING)), '') = 'X'",
      "      OR COALESCE(TRIM(CAST(ekpo.loekz AS STRING)), '') != ''",
      "      OR COALESCE(TRIM(CAST(ekko.loekz AS STRING)), '') != ''",
      "      OR COALESCE(TRIM(CAST(ekpo.stapo AS STRING)), '') != ''",
      "      OR (COALESCE(eket.menge, 0) - COALESCE(eket.wemng, 0)) <= 0,",
      "    0,",
      "    COALESCE(eket.menge, 0) - COALESCE(eket.wemng, 0)",
      "  )",
    ].join("\n")
  );
  assert.doesNotMatch(expr, /UPPER\s*\(/i);
});

test("getOpenQuantity accepts explicit empty zeroingFlags array", () => {
  const exprDefault = poHelper.getOpenQuantity("a.menge", "a.wemng", "a.elikz");
  const exprEmpty = poHelper.getOpenQuantity("a.menge", "a.wemng", "a.elikz", []);

  assert.equal(exprEmpty, exprDefault);
});

test("getOpenQuantity fails fast when zeroingFlags is not an array or has blank or non-string entries", () => {
  const expectedMessage =
    /getOpenQuantity: zeroingFlags must be an array of non-blank SQL expressions/;

  for (const invalid of [
    "ekpo.loekz",
    null,
    123,
    {},
    [""],
    ["   "],
    ["ekpo.loekz", ""],
    ["ekpo.loekz", " \t\n "],
    [null],
    [undefined],
    [42],
  ]) {
    assert.throws(
      () => poHelper.getOpenQuantity("eket.menge", "eket.wemng", "ekpo.elikz", invalid),
      expectedMessage
    );
  }
});

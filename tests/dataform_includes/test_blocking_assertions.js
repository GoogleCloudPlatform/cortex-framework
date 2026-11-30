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

const blocking_assertions = require("../../src/dataform_includes/blocking_assertions.js");

test.beforeEach(() => blocking_assertions.reset());
test.afterEach(() => blocking_assertions.reset());

/**
 * Builds a config.js-shaped object from [dataset, table, assertionName] triples, the way
 * the Python build writes it: datasets under config.<category>.<moduleId>, one
 * blockingAssertions record per table.
 */
function configWith(triples, category = "product") {
  const config = { [category]: {}, blockingAssertions: [] };
  for (const [datasetId, tableName, assertionName] of triples) {
    const moduleId = `module_${datasetId}`;
    config[category][moduleId] = { targetDatasetId: datasetId };
    let record = config.blockingAssertions.find(
      (r) => r.moduleId === moduleId && r.tableName === tableName
    );
    if (!record) {
      record = { category, moduleId, tableName, assertionNames: [] };
      config.blockingAssertions.push(record);
    }
    record.assertionNames.push(assertionName);
  }
  return config;
}

// --- loading from config.js ------------------------------------------------------------

test("load keys every table under its module's targetDatasetId, across categories", () => {
  blocking_assertions.load({
    foundation: { erp_s4: { targetDatasetId: "ds_found" } },
    product: { sap_customers: { targetDatasetId: "ds_prod" } },
    blockingAssertions: [
      {
        category: "foundation",
        moduleId: "erp_s4",
        tableName: "vbak",
        assertionNames: ["erp_s4_vbak_assert_non_null_vbeln"],
      },
      {
        category: "product",
        moduleId: "sap_customers",
        tableName: "customers",
        assertionNames: [
          "sap_customers_customers_assert_non_null_client_mandt_customer_number_kunnr",
          "sap_customers_customers_assert_unique_key",
        ],
      },
    ],
  });

  assert.deepEqual(blocking_assertions.forRef(["ds_found", "vbak"]), [
    "erp_s4_vbak_assert_non_null_vbeln",
  ]);
  assert.deepEqual(blocking_assertions.forRef(["ds_prod", "customers"]), [
    "sap_customers_customers_assert_non_null_client_mandt_customer_number_kunnr",
    "sap_customers_customers_assert_unique_key",
  ]);
});

test("load tolerates a config without blockingAssertions", () => {
  blocking_assertions.load({ product: { m: { targetDatasetId: "ds" } } });
  assert.deepEqual(blocking_assertions.forRef(["ds", "orders"]), []);
});

test("load fails when an entry names a module config.js does not define", () => {
  assert.throws(
    () =>
      blocking_assertions.load({
        product: {},
        blockingAssertions: [
          { category: "product", moduleId: "ghost", tableName: "orders", assertionNames: ["ghost_orders_assert_a"] },
        ],
      }),
    /lists product\.ghost\.orders, but config\.product\.ghost\.targetDatasetId is not defined/
  );
});

test("the map is read from includes/config.js when nothing was loaded", () => {
  // No config.js exists next to the source module; the lazy load must surface that
  // rather than silently answer "no blocking assertions".
  assert.throws(() => blocking_assertions.forRef(["ds", "orders"]), /config\.js/);
});

test("forRef returns a copy, never the loaded array itself", () => {
  blocking_assertions.load(configWith([["ds", "orders", "orders_assert_a"]]));
  const first = blocking_assertions.forRef(["ds", "orders"]);
  first.push("tampered");
  assert.deepEqual(blocking_assertions.forRef(["ds", "orders"]), ["orders_assert_a"]);
});

// --- ref argument shapes ------------------------------------------------------------------

test("forRef understands every ctx.ref() argument shape", () => {
  blocking_assertions.load(configWith([["ds", "orders", "orders_assert_a"]]));

  assert.deepEqual(blocking_assertions.forRef(["ds", "orders"]), ["orders_assert_a"]);
  assert.deepEqual(blocking_assertions.forRef(["proj", "ds", "orders"]), ["orders_assert_a"]);
  assert.deepEqual(blocking_assertions.forRef([["ds", "orders"]]), ["orders_assert_a"]);
  assert.deepEqual(blocking_assertions.forRef([{ schema: "ds", name: "orders" }]), ["orders_assert_a"]);
  assert.deepEqual(blocking_assertions.forRef([{ dataset: "ds", name: "orders" }]), ["orders_assert_a"]);
  // Name-only ref: unique across listed datasets, so it resolves.
  assert.deepEqual(blocking_assertions.forRef(["orders"]), ["orders_assert_a"]);
  assert.deepEqual(blocking_assertions.forRef([{ name: "orders" }]), ["orders_assert_a"]);
});

test("forRef matches exactly and case-sensitively, like Dataform", () => {
  blocking_assertions.load(configWith([["ds", "Orders", "orders_assert_a"]]));

  assert.deepEqual(blocking_assertions.forRef(["ds", "orders"]), []);
  assert.deepEqual(blocking_assertions.forRef(["DS", "Orders"]), []);
  assert.deepEqual(blocking_assertions.forRef(["ds", "Orders"]), ["orders_assert_a"]);
});

test("forRef ignores unknown tables and malformed arguments", () => {
  blocking_assertions.load(configWith([["ds", "orders", "orders_assert_a"]]));

  assert.deepEqual(blocking_assertions.forRef(["ds", "customers"]), []);
  assert.deepEqual(blocking_assertions.forRef(["other_ds", "orders"]), []);
  assert.deepEqual(blocking_assertions.forRef([]), []);
  assert.deepEqual(blocking_assertions.forRef(undefined), []);
  assert.deepEqual(blocking_assertions.forRef([42]), []);
  assert.deepEqual(blocking_assertions.forRef([{ schema: "ds" }]), []);
  assert.deepEqual(blocking_assertions.forRef(["a", "b", "c", "d"]), []);
});

test("a name-only ref that matches several datasets adds nothing (Dataform reports the ambiguity)", () => {
  blocking_assertions.load(
    configWith([
      ["ds_found", "prcd_elements", "erp_prcd_elements_assert_nn"],
      ["ds_prod", "prcd_elements", "v6_prcd_elements_assert_uk"],
    ])
  );

  assert.deepEqual(blocking_assertions.forRef(["prcd_elements"]), []);
  assert.deepEqual(blocking_assertions.forRef(["ds_found", "prcd_elements"]), ["erp_prcd_elements_assert_nn"]);
  assert.deepEqual(blocking_assertions.forRef(["ds_prod", "prcd_elements"]), ["v6_prcd_elements_assert_uk"]);
});

test("a name-only ref does not match a longer table name with the same suffix", () => {
  blocking_assertions.load(configWith([["ds", "sales_orders", "sales_orders_assert_a"]]));

  assert.deepEqual(blocking_assertions.forRef(["orders"]), []);
});

// --- ref hook --------------------------------------------------------------------------

test("addDependencies declares one dependency per listed assertion, in list order", () => {
  blocking_assertions.load(
    configWith(
      [
        ["ds_found", "vbak", "erp_s4_vbak_assert_non_null_vbeln"],
        ["ds_found", "vbak", "erp_s4_vbak_assert_unique_key"],
      ],
      "foundation"
    )
  );
  const ctx = { deps: [], dependencies(value) { this.deps.push(value); } };

  blocking_assertions.addDependencies(ctx, ["ds_found", "vbak"]);

  assert.deepEqual(ctx.deps, ["erp_s4_vbak_assert_non_null_vbeln", "erp_s4_vbak_assert_unique_key"]);
});

test("addDependencies does nothing for tables without blocking assertions", () => {
  blocking_assertions.load(configWith([["ds_found", "vbak", "erp_s4_vbak_assert_non_null_vbeln"]]));
  const ctx = { deps: [], dependencies(value) { this.deps.push(value); } };

  blocking_assertions.addDependencies(ctx, ["ds_found", "likp"]);
  blocking_assertions.addDependencies(ctx, []);

  assert.deepEqual(ctx.deps, []);
});
